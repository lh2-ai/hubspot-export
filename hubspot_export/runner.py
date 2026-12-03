"""Runs export steps as a dependency graph with bounded step parallelism."""
from __future__ import annotations

import asyncio
import fnmatch
import logging
import os
import re
import signal
import sys
import time
import traceback
from datetime import datetime, timezone

from .config import Config
from .http import AuthenticationFailed, DailyLimitReached, Forbidden, HubSpotClient, HubSpotError, NotFound
from .storage import StateStore, make_storage, utcnow
from .steps.base import Context, Step, StepSkipped

log = logging.getLogger("runner")

DONE_STATES = {"done", "skipped", "skipped_forbidden", "skipped_unavailable"}

EXIT_OK, EXIT_FAILURES, EXIT_FATAL, EXIT_PAUSED, EXIT_STOPPED = 0, 1, 2, 3, 130
LOCK_STALE_SEC = 600
# 400/402 bodies HubSpot returns when the portal's plan lacks a feature
PLAN_LIMIT = re.compile(r"(doesn.t|does not) have access|not available (for|on|in) (this|your) (account|portal|plan)|"
                        r"requires .*(hub|subscription|tier)|upgrade", re.I)


def all_steps(ctx: Context) -> list[Step]:
    from .steps import analytics, cms, conversations, crm, crm_extras, events, files, marketing, sales, settings

    steps: list[Step] = []
    steps += crm.build_crm_steps(ctx)
    steps += crm_extras.build_meta_steps(ctx)
    steps += crm_extras.build_activity_steps(ctx)
    steps += sales.build_steps(ctx)
    steps += analytics.build_steps(ctx)
    steps += settings.build_steps(ctx)
    steps += files.build_steps(ctx)
    steps += conversations.build_steps(ctx)
    steps += cms.build_steps(ctx)
    steps += marketing.build_steps(ctx)
    steps += events.build_steps(ctx)
    ids = [s.id for s in steps]
    dupes = {i for i in ids if ids.count(i) > 1}
    if dupes:
        raise RuntimeError(f"duplicate step ids: {dupes}")
    return steps


def select(steps: list[Step], only: list[str], skip: list[str]) -> list[Step]:
    def match(sid: str, pats: list[str]) -> bool:
        return any(fnmatch.fnmatch(sid, p) for p in pats)

    out = [s for s in steps if (not only or match(s.id, only)) and not match(s.id, skip)]
    return out


async def build_context(cfg: Config, storage=None) -> Context:
    from .steps import crm

    storage = storage or make_storage(cfg)
    client = HubSpotClient(cfg)
    ctx = Context(cfg=cfg, client=client, storage=storage, state=StateStore(storage))
    try:
        await check_credential(ctx)
        include = [t.strip() for t in os.environ.get("CRM_OBJECT_TYPES", "").split(",") if t.strip()] or None
        await crm.discover_object_types(ctx, include)
    except BaseException:
        await client.close()
        raise
    return ctx


async def check_credential(ctx: Context) -> None:
    """One cheap call before anything else, so a wrong key stops the run immediately.

    401 raises AuthenticationFailed (fatal). A 403 only means this key lacks the
    account-info scope, which is fine.
    """
    try:
        info = await ctx.client.get("/account-info/v3/details") or {}
        log.info("HubSpot key accepted: portal %s, time zone %s (daily limit resets at midnight there)",
                 info.get("portalId"), info.get("timeZone"))
    except HubSpotError as exc:
        log.info("HubSpot key accepted (account details not readable: %s)", exc.status)


class Runner:
    def __init__(self, ctx: Context, steps: list[Step], force_lock: bool = False):
        self.ctx = ctx
        self.steps = steps
        self.by_id = {s.id: s for s in steps}
        self.force_lock = force_lock
        self.stop = asyncio.Event()
        self.stop_reason = ""
        self.running: dict[str, asyncio.Task] = {}
        self.results: dict[str, str] = {}
        self.fatal: str | None = None
        self.mismatches: dict[str, str] = {}

    # ---------------------------------------------------------------- lock

    async def acquire_lock(self) -> None:
        lock = await self.ctx.storage.get_json("_state/_lock.json")
        me = {"host": self.ctx.cfg.host, "pid": os.getpid()}
        if lock and not lock.get("released") and not self.force_lock:
            age = time.time() - lock.get("heartbeat_ts", 0)
            if age < LOCK_STALE_SEC and (lock.get("host"), lock.get("pid")) != (me["host"], me["pid"]):
                raise SystemExit(
                    f"Run {self.ctx.cfg.run_id} looks active on {lock.get('host')} (pid {lock.get('pid')}, "
                    f"heartbeat {int(age)}s ago). Use --force-lock if that process is dead.")
        await self._write_lock(released=False)

    async def _write_lock(self, released: bool) -> None:
        await self.ctx.storage.put_json("_state/_lock.json", {
            "host": self.ctx.cfg.host, "pid": os.getpid(), "heartbeat": utcnow(), "heartbeat_ts": time.time(),
            "released": released})

    # ------------------------------------------------------------ schedule

    async def _dep_ok(self, dep: str) -> bool | None:
        """True = satisfied, False = can never be satisfied this run, None = wait."""
        st = (await self.ctx.state.load(dep)).get("status")
        if st in DONE_STATES:
            return True
        if dep in self.by_id:
            if self.results.get(dep) in ("failed", "blocked", "paused"):
                return False
            return None
        # Dep is not part of this run; it must already be complete.
        return False

    async def _run_step(self, step: Step) -> None:
        st = self.ctx.state
        state = dict(await st.load(step.id))
        attempt = state.get("attempts", 0) + 1
        await st.update(step.id, status="in_progress", started_at=utcnow(), attempts=attempt,
                        host=self.ctx.cfg.host, error=None)
        t0 = time.monotonic()
        log.info("START %s (attempt %d)%s", step.id, attempt, " — resuming from checkpoint" if state.get("next_part") or state.get("cursor") or state.get("done_parents") else "")
        try:
            summary = await step.run(self.ctx, await st.load(step.id)) or {}
            await st.update(step.id, status="done", finished_at=utcnow(),
                            duration_sec=round(time.monotonic() - t0, 1), **summary)
            self.results[step.id] = "done"
            log.info("DONE  %s in %.0fs %s", step.id, time.monotonic() - t0,
                     {k: v for k, v in summary.items() if k in ("records", "parts", "files", "bytes")})
        except StepSkipped as exc:
            await st.update(step.id, status=exc.status, reason=exc.reason, missing_scopes=exc.missing_scopes or None,
                            finished_at=utcnow())
            self.results[step.id] = exc.status
            if exc.missing_scopes:
                log.warning("SKIP  %s: missing scope %s", step.id, " or ".join(exc.missing_scopes))
            else:
                log.warning("SKIP  %s: %s", step.id, exc.reason)
        except Forbidden as exc:
            scopes = exc.missing_scopes
            await st.update(step.id, status="skipped_forbidden", reason=str(exc)[:1000], missing_scopes=scopes or None,
                            finished_at=utcnow())
            self.results[step.id] = "skipped_forbidden"
            if scopes:
                log.warning("SKIP  %s: missing scope %s (%s %s)", step.id, " or ".join(scopes), exc.method, exc.path)
            else:
                log.warning("SKIP  %s: forbidden, HubSpot named no scope (plan limit or not grantable): %s",
                            step.id, str(exc)[:300])
        except NotFound as exc:
            await st.update(step.id, status="skipped_unavailable", reason=str(exc)[:500], finished_at=utcnow())
            self.results[step.id] = "skipped_unavailable"
            log.warning("SKIP  %s: endpoint not found: %s", step.id, str(exc)[:300])
        except HubSpotError as exc:
            if exc.status not in (400, 402) or not PLAN_LIMIT.search(exc.body):
                await self._fail(step, exc)
                return
            await st.update(step.id, status="skipped_unavailable", reason=str(exc)[:500], finished_at=utcnow())
            self.results[step.id] = "skipped_unavailable"
            log.warning("SKIP  %s: not available on this HubSpot plan: %s", step.id, exc.body[:200])
        except DailyLimitReached as exc:
            await st.update(step.id, status="paused", error=str(exc))
            self.results[step.id] = "paused"
            self._request_stop(f"daily API limit: {exc}")
        except AuthenticationFailed as exc:
            await st.update(step.id, status="failed", error=str(exc), finished_at=utcnow())
            self.results[step.id] = "failed"
            self.fatal = str(exc)
            log.critical("FATAL %s: %s", step.id, exc)
            self._request_stop("HubSpot rejected the API key (401); stopping every step")
        except asyncio.CancelledError:
            await asyncio.shield(st.update(step.id, status="paused", error="interrupted"))
            self.results[step.id] = "paused"
            raise
        except Exception as exc:  # noqa: BLE001
            await self._fail(step, exc)

    async def _fail(self, step: Step, exc: Exception) -> None:
        await self.ctx.state.update(step.id, status="failed", error=f"{type(exc).__name__}: {exc}"[:2000],
                                    traceback=traceback.format_exc()[-4000:], finished_at=utcnow())
        self.results[step.id] = "failed"
        log.error("FAIL  %s: %s", step.id, exc, exc_info=True)

    def _request_stop(self, reason: str) -> None:
        if not self.stop.is_set():
            self.stop_reason = reason
            log.warning("Stopping: %s. Re-run with the same RUN_ID to resume.", reason)
            self.stop.set()

    async def run(self) -> int:
        await self.acquire_lock()
        loop = asyncio.get_running_loop()
        for sig in (signal.SIGINT, signal.SIGTERM):
            try:
                loop.add_signal_handler(sig, self._on_signal, sig)
            except NotImplementedError:
                pass
        hb = asyncio.create_task(self._heartbeat())

        pending: list[Step] = []
        for s in self.steps:
            status = (await self.ctx.state.load(s.id)).get("status")
            if status in DONE_STATES:
                self.results[s.id] = status
            else:
                pending.append(s)
        log.info("%d steps selected, %d already complete, %d to run", len(self.steps),
                 len(self.steps) - len(pending), len(pending))

        stop_task = asyncio.create_task(self.stop.wait())
        try:
            while (pending or self.running) and not self.stop.is_set():
                started = False
                for s in list(pending):
                    if len(self.running) >= self.ctx.cfg.step_concurrency:
                        break
                    oks = [await self._dep_ok(d) for d in s.deps]
                    if any(o is False for o in oks):
                        pending.remove(s)
                        self.results[s.id] = "blocked"
                        await self.ctx.state.update(s.id, status="blocked",
                                                    reason=f"dependency not complete: {[d for d, o in zip(s.deps, oks) if o is False]}")
                        log.warning("BLOCK %s: dependency failed or not run", s.id)
                        continue
                    if all(o is True for o in oks):
                        pending.remove(s)
                        self.running[s.id] = asyncio.create_task(self._run_step(s))
                        started = True
                if not self.running:
                    if pending and not started:
                        # Nothing running and nothing startable: remaining deps can't resolve.
                        for s in pending:
                            self.results[s.id] = "blocked"
                        break
                    continue
                await asyncio.wait(list(self.running.values()) + [stop_task], return_when=asyncio.FIRST_COMPLETED)
                for sid, t in list(self.running.items()):
                    if t.done():
                        del self.running[sid]
            if self.stop.is_set() and self.running:
                log.info("Waiting for %d running steps to stop", len(self.running))
                for t in self.running.values():
                    t.cancel()
                await asyncio.gather(*self.running.values(), return_exceptions=True)
        finally:
            hb.cancel()
            stop_task.cancel()
            await self._write_manifest()
            await self._write_lock(released=True)
        code = self._exit_code(pending)
        self._final_line(code)
        return code

    def _on_signal(self, sig: signal.Signals) -> None:
        self._request_stop(f"received {sig.name}")

    async def _heartbeat(self) -> None:
        while True:
            await asyncio.sleep(60)
            try:
                await self._write_lock(released=False)
                log.info("progress: running=%s api=%s", sorted(self.running), self.ctx.client.stats())
            except Exception as exc:  # noqa: BLE001
                log.warning("heartbeat failed: %s", exc)

    async def _write_manifest(self) -> None:
        states = await self.ctx.state.all()
        counts: dict[str, int] = {}
        for s in states.values():
            counts[s.get("status", "?")] = counts.get(s.get("status", "?"), 0) + 1
        manifest = {
            "run_id": self.ctx.cfg.run_id,
            "written_at": utcnow(),
            "host": self.ctx.cfg.host,
            "stop_reason": self.stop_reason or None,
            "status_counts": counts,
            "api": self.ctx.client.stats(),
            "object_types": self.ctx.object_types,
            "count_mismatches": self._mismatches(states),
            "missing_scopes": self._missing_scopes(states),
            "steps": {k: {f: v.get(f) for f in ("status", "records", "parts", "files", "bytes", "count_check",
                                               "reason", "missing_scopes", "error", "attempts", "duration_sec",
                                               "updated_at")}
                      for k, v in sorted(states.items())},
        }
        await self.ctx.storage.put_json("_manifest.json", manifest)
        self.mismatches = manifest["count_mismatches"]
        log.info("Status: %s", counts)
        checked = [k for k, v in states.items() if isinstance(v.get("count_check"), dict)]
        if manifest["count_mismatches"]:
            log.warning("COUNT CHECK: %d of %d checked steps differ from HubSpot's totals: %s", len(manifest["count_mismatches"]),
                        len(checked), "; ".join(f"{k} {v}" for k, v in manifest["count_mismatches"].items()))
        elif checked:
            log.info("COUNT CHECK: all %d steps with a HubSpot total match it", len(checked))
        self._log_missing_scopes(manifest["missing_scopes"])
        log.info("Manifest: %s", self.ctx.storage.uri("_manifest.json"))

    @staticmethod
    def _missing_scopes(states: dict[str, dict]) -> dict:
        """Group steps skipped for a scope: {"scope a | scope b": [steps]}. Steps refused
        with no scope named (plan limit, not grantable) go under "no_scope_named"."""
        by_scope: dict[str, list[str]] = {}
        unnamed: list[str] = []
        for sid, st in sorted(states.items()):
            if st.get("status") != "skipped_forbidden":
                continue
            scopes = st.get("missing_scopes") or []
            if scopes:
                by_scope.setdefault(" | ".join(scopes), []).append(sid)
            else:
                unnamed.append(sid)
        return {"scopes": by_scope, "no_scope_named": unnamed}

    @staticmethod
    def _log_missing_scopes(missing: dict) -> None:
        by_scope, unnamed = missing.get("scopes") or {}, missing.get("no_scope_named") or []
        if not by_scope and not unnamed:
            log.info("MISSING SCOPES: none, every step the key was allowed to run")
            return
        n = sum(len(v) for v in by_scope.values()) + len(unnamed)
        log.warning("MISSING SCOPES: %d step(s) skipped. Add these scopes to the Service Key, then run "
                    "'run --retry-skipped' with the same RUN_ID:", n)
        for scopes, sids in by_scope.items():
            log.warning("  %-55s -> %s", scopes.replace(" | ", " or "), ", ".join(sids))
        if unnamed:
            log.warning("  %-55s -> %s", "(no scope named: plan limit or not grantable)", ", ".join(unnamed))

    @staticmethod
    def _mismatches(states: dict[str, dict]) -> dict[str, str]:
        out = {}
        for k, v in sorted(states.items()):
            c = v.get("count_check")
            if isinstance(c, dict) and not c.get("ok", True):
                if "expected" in c:
                    out[k] = f"HubSpot {c['expected']} vs exported {c['exported']}"
                else:
                    out[k] = f"{c.get('mismatched_parents')} of {c.get('parents_checked')} parents differ"
        return out

    def _exit_code(self, pending: list[Step]) -> int:
        vals = set(self.results.values())
        if self.fatal:
            return EXIT_FATAL
        if self.stop.is_set():
            return EXIT_STOPPED if self.stop_reason.startswith("received") else EXIT_PAUSED
        if "failed" in vals or "blocked" in vals or pending:
            return EXIT_FAILURES
        return EXIT_OK

    def _final_line(self, code: int) -> None:
        bad = sorted(k for k, v in self.results.items() if v in ("failed", "blocked"))
        if code == EXIT_FATAL:
            log.critical("FINISHED WITH A FATAL ERROR: %s. Fix HUBSPOT_API_KEY in .env, then run the same "
                         "command again; finished steps will be skipped.", self.fatal)
        elif code == EXIT_PAUSED:
            log.warning("PAUSED: %s. Run the same command again after the daily limit resets.", self.stop_reason)
        elif code == EXIT_STOPPED:
            log.warning("STOPPED: %s. Run the same command again to resume.", self.stop_reason)
        elif code == EXIT_FAILURES:
            log.error("FINISHED WITH FAILURES: %d step(s) failed or blocked: %s. Run the same command again "
                      "to retry them (see `python -m hubspot_export status`).", len(bad), ", ".join(bad))
        elif self.mismatches:
            log.warning("FINISHED: everything exported, but %d step(s) differ from HubSpot's own counts (see COUNT "
                        "CHECK above). If HubSpot didn't change during the run, reset those steps and run again: "
                        "python -m hubspot_export reset %s", len(self.mismatches), " ".join(sorted(self.mismatches)))
        else:
            log.info("FINISHED: everything exported.")


def setup_logging(cfg: Config) -> str:
    os.makedirs(cfg.log_dir, exist_ok=True)
    ts = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    path = os.path.join(cfg.log_dir, f"hubspot-export-{cfg.run_id}-{cfg.host}-{ts}.log")
    fmt = logging.Formatter("%(asctime)s %(levelname)-7s %(name)s: %(message)s", "%Y-%m-%dT%H:%M:%S%z")
    root = logging.getLogger()
    root.setLevel(cfg.log_level)
    root.handlers.clear()
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    fh = logging.FileHandler(path)
    fh.setFormatter(fmt)
    root.addHandler(sh)
    root.addHandler(fh)
    for noisy in ("httpx", "httpcore", "botocore", "boto3", "urllib3", "s3transfer"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return path


async def upload_log_periodically(storage, cfg: Config, path: str) -> None:
    while True:
        await asyncio.sleep(cfg.log_upload_interval_sec)
        await upload_log(storage, path)


async def upload_log(storage, path: str) -> None:
    rel = f"_logs/{os.path.basename(path)}"
    try:
        await storage.put_file(rel, path, "text/plain")
    except Exception as exc:  # noqa: BLE001
        log.warning("log upload failed: %s", exc)
        print(f"log upload to {storage.uri(rel)} failed: {exc}", file=sys.stderr)

"""CLI.

    python -m hubspot_export run    [--only GLOB ...] [--skip GLOB ...] [--force-lock]
    python -m hubspot_export status
    python -m hubspot_export steps  [--only GLOB ...] [--skip GLOB ...]
    python -m hubspot_export reset  GLOB [GLOB ...]       # re-export these steps next run

Exit codes for `run`:
    0    everything exported (or skipped as not available on this portal)
    1    finished, but some steps failed or were blocked -> run again to retry them
    2    fatal: HubSpot rejected the API key, or the exporter crashed -> fix, then run again
    3    paused at the daily API limit -> run again after the limit resets
    130  stopped by Ctrl+C / SIGTERM -> run again to resume
Re-running with the same RUN_ID always resumes; finished steps are skipped.
"""
from __future__ import annotations

import argparse
import asyncio
import fnmatch
import json
import logging
import sys

from .config import Config, load_dotenv
from .http import AuthenticationFailed
from .runner import (EXIT_FATAL, Runner, all_steps, build_context, select, setup_logging, upload_log,
                     upload_log_periodically)
from .storage import make_storage

log = logging.getLogger("main")


def parse() -> argparse.Namespace:
    p = argparse.ArgumentParser(prog="hubspot_export", description="Full HubSpot account export to S3")
    sub = p.add_subparsers(dest="cmd", required=True)
    for name in ("run", "steps"):
        sp = sub.add_parser(name)
        sp.add_argument("--only", nargs="*", default=[], help="step id globs to include, e.g. 'crm.*' 'files*'")
        sp.add_argument("--skip", nargs="*", default=[], help="step id globs to exclude")
        if name == "run":
            sp.add_argument("--force-lock", action="store_true", help="ignore another instance's lock")
            sp.add_argument("--retry-failed-only", action="store_true",
                            help="only run steps whose last status is failed/blocked/paused/in_progress")
            sp.add_argument("--retry-skipped", action="store_true",
                            help="re-run steps skipped for a missing scope or plan limit (after adding scopes)")
    sub.add_parser("status")
    r = sub.add_parser("reset")
    r.add_argument("patterns", nargs="+")
    return p.parse_args()


async def main() -> int:
    args = parse()
    env_file = load_dotenv()
    cfg = Config.from_env()
    log_path = setup_logging(cfg)
    log.info("settings loaded from %s", env_file or "environment only (no .env found)")
    log.info("HubSpot export run_id=%s destination=%s", cfg.run_id,
             f"s3://{cfg.s3_bucket}/" + f"{cfg.s3_prefix}/{cfg.run_id}/".lstrip("/") if cfg.storage == "s3" else cfg.local_output_dir)
    log.info("config: %s", json.dumps(cfg.redacted(), default=str))

    storage = make_storage(cfg)
    log_task = asyncio.create_task(upload_log_periodically(storage, cfg, log_path))
    ctx = None
    try:
        ctx = await build_context(cfg, storage)
        steps = all_steps(ctx)
        if args.cmd == "steps":
            for s in select(steps, args.only, args.skip):
                deps = f"  (after: {', '.join(s.deps)})" if s.deps else ""
                print(f"{s.id}{deps}")
            return 0

        if args.cmd == "status":
            states = await ctx.state.all()
            known = {s.id for s in steps}
            for sid in sorted(known | set(states)):
                st = states.get(sid, {"status": "pending"})
                extra = (("missing scope " + " or ".join(st["missing_scopes"])) if st.get("missing_scopes")
                         else st.get("reason") or st.get("error") or "")
                print(f"{st.get('status', '?'):<20} {sid:<55} records={st.get('records', '')} {str(extra)[:120]}")
            return 0

        if args.cmd == "reset":
            ids = {s.id for s in steps} | set(await ctx.state.all())
            targets = sorted(i for i in ids if any(fnmatch.fnmatch(i, p) for p in args.patterns))
            for sid in targets:
                await ctx.state.reset(sid)
                print(f"reset {sid}")
            return 0

        selected = select(steps, args.only, args.skip)
        if getattr(args, "retry_skipped", False):
            for s in selected:
                if (await ctx.state.load(s.id)).get("status") in ("skipped_forbidden", "skipped_unavailable"):
                    await ctx.state.reset(s.id)
                    log.info("retrying %s (was skipped for scope/plan)", s.id)
        if args.retry_failed_only:
            keep = []
            for s in selected:
                if (await ctx.state.load(s.id)).get("status") in ("failed", "blocked", "paused", "in_progress"):
                    keep.append(s)
            selected = keep
        runner = Runner(ctx, selected, force_lock=args.force_lock)
        return await runner.run()
    except AuthenticationFailed as exc:
        log.critical("FATAL: %s", exc)
        log.critical("Stopped: nothing more can be exported with this key. Fix HUBSPOT_API_KEY in .env "
                     "(or create a new Service Key), then run the same command again.")
        return EXIT_FATAL
    except Exception:  # noqa: BLE001 - a bug: make sure the traceback reaches the log file
        log.critical("FATAL: the exporter crashed. Progress up to the last checkpoint is saved; "
                     "run the same command again to resume.", exc_info=True)
        return EXIT_FATAL
    finally:
        log_task.cancel()
        if ctx is not None:
            log.info("api stats: %s", ctx.client.stats())
            await ctx.client.close()
        await upload_log(storage, log_path)


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

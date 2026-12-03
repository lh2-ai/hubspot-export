"""Step framework and generic step types.

A step is one retryable unit of work (e.g. "crm.contacts", "files", "audit.logins").
Steps checkpoint their progress (cursor + next part number) after every part they
write, so a crashed or stopped run continues where it left off when re-run with the
same RUN_ID. Finished steps are skipped on re-run unless reset.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Callable, Awaitable

from ..config import Config
from ..http import HubSpotClient
from ..storage import PartWriter, StateStore, Storage

log = logging.getLogger("steps")


@dataclass
class Context:
    cfg: Config
    client: HubSpotClient
    storage: Storage
    state: StateStore
    # Filled in by discovery: object type id -> info dict
    object_types: dict[str, dict] = field(default_factory=dict)


class StepSkipped(Exception):
    """Raise to mark a step skipped (e.g. the feature isn't available on this portal)."""

    def __init__(self, reason: str, status: str = "skipped", missing_scopes: list[str] | None = None):
        self.reason = reason
        self.status = status
        self.missing_scopes = missing_scopes or []
        super().__init__(reason)


class Step:
    id: str = ""
    deps: tuple[str, ...] = ()
    description: str = ""

    def __init__(self, step_id: str | None = None, deps: tuple[str, ...] | list[str] = (), description: str = ""):
        if step_id:
            self.id = step_id
        if deps:
            self.deps = tuple(deps)
        if description:
            self.description = description
        self.log = logging.getLogger(f"step.{self.id}")

    async def run(self, ctx: Context, state: dict) -> dict:
        """Do the work. `state` is the last checkpoint. Return summary fields for the final state."""
        raise NotImplementedError

    async def checkpoint(self, ctx: Context, **fields: Any) -> dict:
        return await ctx.state.update(self.id, **fields)

    def __repr__(self) -> str:
        return f"<Step {self.id}>"


# ------------------------------------------------------------------- helpers

def count_check(step: "Step", expected: int | None, exported: int, what: str = "records") -> dict | None:
    """Compare what we exported with the total HubSpot reported, and log the result.

    A mismatch is a WARNING (records can be created or deleted while the export runs),
    recorded in the step state and listed again at the end of the run.
    """
    if expected is None:
        return None
    ok = expected == exported
    if ok:
        step.log.info("%s: count check OK, %d of %d %s", step.id, exported, expected, what)
    else:
        step.log.warning("%s: COUNT MISMATCH, HubSpot reports %d %s but %d were exported (%+d). "
                         "If nothing changed in HubSpot during the run, reset this step and run again.",
                         step.id, expected, what, exported, exported - expected)
    return {"expected": expected, "exported": exported, "ok": ok, "what": what}


async def iter_part_records(ctx: Context, base: str, start_part: int = 0) -> AsyncIterator[tuple[int, list[dict]]]:
    """Yield (part_index, records) for each part file under `base`, in order."""
    keys = [k for k in await ctx.storage.list(base.rstrip("/") + "/") if k.endswith(".jsonl.gz")]
    # Only direct children named part-NNNNN.jsonl.gz
    keys = [k for k in keys if k.rsplit("/", 1)[0] == base.rstrip("/")]
    for idx, key in enumerate(keys):
        if idx < start_part:
            continue
        yield idx, await ctx.storage.read_jsonl_gz(key)


async def gather_limited(coros: list[Awaitable[Any]], limit: int) -> list[Any]:
    sem = asyncio.Semaphore(limit)

    async def wrap(c: Awaitable[Any]) -> Any:
        async with sem:
            return await c

    return await asyncio.gather(*(wrap(c) for c in coros))


def chunks(seq: list, n: int) -> list[list]:
    return [seq[i:i + n] for i in range(0, len(seq), n)]


# ------------------------------------------------------------- generic steps

class JsonStep(Step):
    """Single GET (no paging) saved as one JSON file."""

    def __init__(self, step_id: str, path: str, out: str, params: dict | None = None, deps=(), description: str = ""):
        super().__init__(step_id, deps, description)
        self.path = path
        self.out = out
        self.params = params

    async def run(self, ctx: Context, state: dict) -> dict:
        data = await ctx.client.get(self.path, self.params)
        await ctx.storage.put_json(self.out, data)
        n = len(data.get("results", [])) if isinstance(data, dict) and isinstance(data.get("results"), list) else None
        return {"records": n}


class PagedListStep(Step):
    """Cursor-paged list endpoint -> numbered .jsonl.gz parts under `out`.

    paging="after"  : GET ...?limit&after, next cursor at paging.next.after
    paging="offset" : POST body {count, offset}, response {hasMore, offset} (Lists API)

    `path` may be a list of alternative paths (HubSpot documents some endpoints under two
    spellings); the first one that doesn't return 404 is used and remembered.
    """

    def __init__(
        self,
        step_id: str,
        path: str | list[str],
        out: str,
        *,
        params: dict | None = None,
        results_key: str = "results",
        limit: int = 100,
        paging: str = "after",
        body: dict | None = None,
        deps=(),
        description: str = "",
        transform: Callable[[dict], dict] | None = None,
    ):
        super().__init__(step_id, deps, description)
        self.paths = [path] if isinstance(path, str) else list(path)
        self.out = out
        self.params = params or {}
        self.results_key = results_key
        self.limit = limit
        self.paging = paging
        self.body = body or {}
        self.transform = transform

    async def run(self, ctx: Context, state: dict) -> dict:
        from ..http import NotFound

        writer = PartWriter(ctx.storage, self.out, ctx.cfg.records_per_part, state.get("next_part", 0))
        total = state.get("records", 0)
        cursor = state.get("cursor")
        if state.get("pages_done") and cursor is None:
            return {"records": total}
        paths = [state["path"]] if state.get("path") in self.paths else self.paths
        for i, path in enumerate(paths):
            try:
                return await self._run_path(ctx, path, writer, total, cursor)
            except NotFound:
                if i == len(paths) - 1 or writer.written or writer.next_part:
                    raise
                self.log.info("%s: %s not found, trying %s", self.id, path, paths[i + 1])
        raise AssertionError("unreachable")

    async def _run_path(self, ctx: Context, path: str, writer: PartWriter, total: int, cursor: Any) -> dict:
        meta: dict = {}
        expected = (await ctx.state.load(self.id)).get("expected")
        async for records, cursor in self._pages(ctx, path, cursor, meta):
            if self.transform:
                records = [self.transform(r) for r in records]
            writer.add(records)
            if "total" in meta:
                expected = meta["total"]
            if writer.full or cursor is None:
                total += await writer.flush()
                await self.checkpoint(ctx, cursor=cursor, next_part=writer.next_part, records=total,
                                      pages_done=cursor is None, path=path, expected=expected)
                self.log.info("%s: %d records so far", self.id, total)
        return {"records": total, "parts": writer.next_part, "count_check": count_check(self, expected, total)}

    async def _pages(self, ctx: Context, path: str, cursor: Any, meta: dict) -> AsyncIterator[tuple[list[dict], Any]]:
        from ..http import results_of

        client = ctx.client
        if self.paging == "after":
            async for records, after in client.paginate_after(path, self.params, results_key=self.results_key,
                                                              start_after=cursor, limit=self.limit, meta=meta):
                yield records, after
        elif self.paging == "offset":
            offset = cursor or 0
            while True:
                body = dict(self.body)
                body.update({"count": self.limit, "offset": offset})
                data = await client.post(path, body, params=self.params)
                records = results_of(data, self.results_key, "POST", path)
                if isinstance(data.get("total"), int):
                    meta["total"] = data["total"]
                has_more = bool(data.get("hasMore")) and bool(records)
                offset = data.get("offset", offset + len(records))
                yield records, (offset if has_more else None)
                if not has_more:
                    return
        else:
            raise ValueError(self.paging)


class PerParentStep(Step):
    """For each parent id (read from another step's output), page a child endpoint.

    Output goes to `<out>/<parent_id>/part-NNNNN.jsonl.gz`. Checkpoint tracks finished
    parents and the cursor of parents in progress. Several parents run concurrently.
    Use for children that can be large (list memberships, form submissions, HubDB rows).
    """

    def __init__(
        self,
        step_id: str,
        out: str,
        parents: Callable[[Context], Awaitable[list[str]]],
        child_path: Callable[[str], str],
        *,
        params: dict | Callable[[str], dict] | None = None,
        results_key: str = "results",
        limit: int = 100,
        parent_concurrency: int = 4,
        deps=(),
        description: str = "",
        tolerate_statuses: tuple[int, ...] = (404,),
    ):
        super().__init__(step_id, deps, description)
        self.out = out
        self.parents = parents
        self.child_path = child_path
        self.params = params
        self.results_key = results_key
        self.limit = limit
        self.parent_concurrency = parent_concurrency
        self.tolerate_statuses = tolerate_statuses

    async def run(self, ctx: Context, state: dict) -> dict:
        from ..http import HubSpotError

        parent_ids = await self.parents(ctx)
        done: set[str] = set(state.get("done_parents", []))
        inprog: dict[str, dict] = dict(state.get("in_progress", {}))
        total = state.get("records", 0)
        lock = asyncio.Lock()
        todo = [p for p in parent_ids if str(p) not in done]
        self.log.info("%s: %d parents (%d already done)", self.id, len(parent_ids), len(parent_ids) - len(todo))

        mismatches: dict[str, dict] = dict(state.get("count_mismatches", {}))
        checked = state.get("parents_count_checked", 0)

        async def save() -> None:
            await self.checkpoint(ctx, done_parents=sorted(done), in_progress=inprog, records=total,
                                  parents_total=len(parent_ids), count_mismatches=mismatches,
                                  parents_count_checked=checked)

        async def one(pid: str) -> None:
            nonlocal total, checked
            pid = str(pid)
            prev = inprog.get(pid, {})
            got = prev.get("records", 0)
            meta: dict = {"total": prev["expected"]} if prev.get("expected") is not None else {}
            writer = PartWriter(ctx.storage, f"{self.out}/{pid}", ctx.cfg.records_per_part, prev.get("next_part", 0))
            params = self.params(pid) if callable(self.params) else (self.params or {})
            try:
                async for records, after in ctx.client.paginate_after(self.child_path(pid), params,
                                                                      results_key=self.results_key,
                                                                      start_after=prev.get("cursor"), limit=self.limit,
                                                                      meta=meta):
                    writer.add(records)
                    if writer.full or after is None:
                        n = await writer.flush()
                        got += n
                        async with lock:
                            total += n
                            inprog[pid] = {"cursor": after, "next_part": writer.next_part, "records": got,
                                           "expected": meta.get("total")}
                            await save()
            except HubSpotError as exc:
                if exc.status not in self.tolerate_statuses:
                    raise
                self.log.warning("%s: parent %s returned %s, skipping it: %s", self.id, pid, exc.status, exc.body[:200])
                meta.pop("total", None)
            async with lock:
                if meta.get("total") is not None:
                    checked += 1
                    if meta["total"] != got:
                        mismatches[pid] = {"expected": meta["total"], "exported": got}
                        self.log.warning("%s: COUNT MISMATCH for %s, HubSpot reports %d but %d were exported (%+d)",
                                         self.id, pid, meta["total"], got, got - meta["total"])
                done.add(pid)
                inprog.pop(pid, None)
                await save()

        await gather_limited([one(p) for p in todo], self.parent_concurrency)
        check = None
        if checked:
            check = {"ok": not mismatches, "parents_checked": checked, "mismatched_parents": len(mismatches),
                     "what": "records per parent"}
            if mismatches:
                self.log.warning("%s: COUNT MISMATCH in %d of %d parents (details in the step state)",
                                 self.id, len(mismatches), checked)
            else:
                self.log.info("%s: count check OK for all %d parents that report a total", self.id, checked)
        return {"records": total, "parents_total": len(parent_ids), "done_parents": sorted(done), "in_progress": {},
                "count_check": check}


async def ids_from_parts(ctx: Context, base: str, id_key: str = "id") -> list[str]:
    ids: list[str] = []
    async for _, recs in iter_part_records(ctx, base):
        ids.extend(str(r[id_key]) for r in recs if r.get(id_key) is not None)
    return ids

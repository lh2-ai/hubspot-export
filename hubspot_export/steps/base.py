"""Step framework and generic step types.

A step is one retryable unit of work (e.g. "crm.contacts", "files", "events.types").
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
        keep: Callable[[dict], bool] | None = None,
    ):
        super().__init__(step_id, deps, description)
        self.keep = keep  # filter; when set, HubSpot's total no longer applies, so no count check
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
            if self.keep:
                records = [r for r in records if self.keep(r)]
            writer.add(records)
            if "total" in meta and not self.keep:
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
        elif self.paging == "offset_get":
            # Legacy GET endpoints. Two flavours: {hasMore, offset: <next token>} (email events,
            # email campaigns) or {total, offset: <this page's offset>} (COS v2 content APIs).
            offset = cursor
            while True:
                params = {**self.params, "limit": self.limit}
                if offset is not None:
                    params["offset"] = offset
                data = await client.get(path, params)
                records = results_of(data, self.results_key, "GET", path)
                if "hasMore" in data:
                    nxt = data.get("offset")
                    has_more = bool(data.get("hasMore")) and nxt is not None and nxt != offset
                else:
                    total_n = data.get("total")
                    if isinstance(total_n, int):
                        meta["total"] = total_n
                    nxt = int(data.get("offset") or offset or 0) + len(records)
                    has_more = bool(records) and isinstance(total_n, int) and nxt < total_n
                offset = nxt if has_more else None
                yield records, offset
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

        parent_ids = list(dict.fromkeys(str(p) for p in await self.parents(ctx)))  # de-duplicated, in order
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


async def ids_where(ctx: Context, base: str, pred: Callable[[dict], Any], key: Callable[[dict], Any] | None = None
                    ) -> list[str]:
    """Ids (or `key(record)`) of the records in `base` for which `pred(record)` is truthy."""
    out: list[str] = []
    async for _, recs in iter_part_records(ctx, base):
        for r in recs:
            if pred(r):
                v = key(r) if key else r.get("id")
                if v not in (None, ""):
                    out.append(str(v))
    return out


def prop(rec: dict, name: str) -> Any:
    """A CRM record property value (None, "" and "false" count as empty)."""
    v = (rec.get("properties") or {}).get(name)
    return None if v in (None, "", "false") else v


class PerIdJsonStep(Step):
    """One GET per id (read from another step's output); responses saved as records.

    Each record is the response object plus `_parentId`, or {"_parentId", "data"} when the
    response isn't an object. Ids are processed in order, `records_per_part` per part, and
    the checkpoint is the index of the next id, so a retry continues where it stopped.
    Statuses in `tolerate` (e.g. 404 "this record has no recap") are counted and skipped.
    The first 403 stops the step (missing scope / plan), like any other step.
    """

    def __init__(self, step_id: str, out: str, ids: Callable[[Context], Awaitable[list[str]]],
                 path: Callable[[str], str], *, params: Callable[[str], dict] | dict | None = None,
                 tolerate: tuple[int, ...] = (404,), deps=(), description: str = "", concurrency: int = 8):
        super().__init__(step_id, deps, description)
        self.out, self.ids, self.path, self.params = out, ids, path, params
        self.tolerate, self.concurrency = tolerate, concurrency

    async def run(self, ctx: Context, state: dict) -> dict:
        from ..http import HubSpotError

        all_ids = sorted(set(await self.ids(ctx)), key=lambda x: (len(x), x))
        start = state.get("next_index", 0)
        total, missing = state.get("records", 0), state.get("not_found", 0)
        writer = PartWriter(ctx.storage, self.out, 10**9, state.get("next_part", 0))
        self.log.info("%s: %d ids (%d already done)", self.id, len(all_ids), min(start, len(all_ids)))

        async def one(i: str) -> dict | None:
            params = self.params(i) if callable(self.params) else self.params
            try:
                data = await ctx.client.get(self.path(i), params)
            except HubSpotError as exc:
                if exc.status in self.tolerate:
                    return None
                raise
            return {"_parentId": i, **data} if isinstance(data, dict) else {"_parentId": i, "data": data}

        n = ctx.cfg.records_per_part
        for lo in range(start, len(all_ids), n):
            got = await gather_limited([one(i) for i in all_ids[lo:lo + n]], self.concurrency)
            recs = [g for g in got if g is not None]
            missing += len(got) - len(recs)
            if recs:
                writer.add(recs)
                total += await writer.flush()
            await self.checkpoint(ctx, next_index=lo + n, next_part=writer.next_part, records=total,
                                  not_found=missing, ids_total=len(all_ids))
        return {"records": total, "ids_total": len(all_ids), "not_found": missing}


class MultiJsonStep(Step):
    """Several GETs saved as `<out_dir>/<name>.json`, for small related endpoints.

    `items` is a list of (name, path, params) or a coroutine function returning one.
    Statuses in `tolerate` skip that item (noted in the result). A 403 before anything is
    saved skips the whole step as forbidden; a 403 after that skips only that item. Any
    other error fails the step.
    Items already saved are not fetched again on retry.
    """

    def __init__(self, step_id: str, out_dir: str, items, *, tolerate: tuple[int, ...] = (400, 404), deps=(),
                 description: str = ""):
        super().__init__(step_id, deps, description)
        self.out_dir, self.items, self.tolerate = out_dir, items, tolerate

    async def run(self, ctx: Context, state: dict) -> dict:
        from ..http import Forbidden, HubSpotError

        items = await self.items(ctx) if callable(self.items) else self.items
        saved: list[str] = list(state.get("saved", []))
        skipped: dict[str, int] = dict(state.get("skipped_items", {}))
        forbidden: Forbidden | None = None
        for name, path, params in items:
            if name in saved:
                continue
            try:
                data = await ctx.client.get(path, params)
            except Forbidden as exc:
                if not saved:  # first item forbidden: the key lacks this scope, don't try the rest
                    raise
                forbidden = forbidden or exc
                skipped[name] = 403
                continue
            except HubSpotError as exc:
                if exc.status not in self.tolerate:
                    raise
                skipped[name] = exc.status
                self.log.warning("%s: %s skipped, HubSpot returned %s: %s", self.id, name, exc.status, exc.body[:200])
                continue
            await ctx.storage.put_json(f"{self.out_dir}/{name}.json", data)
            saved.append(name)
            await self.checkpoint(ctx, saved=saved, skipped_items=skipped)
        if forbidden is not None and not saved:
            raise forbidden
        return {"records": len(saved), "saved": saved, "skipped_items": skipped}

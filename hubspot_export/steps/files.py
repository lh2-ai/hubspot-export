"""File Manager: folder tree, file metadata, and the file contents themselves.

Binary files are copied to   files/blobs/<fileId>/<name>.<ext>
Metadata (with the S3 key added as `_export`) goes to   files/metadata/part-*.jsonl.gz

Each blob key is deterministic, so a retried page skips files already in the bucket
with the expected size. A second step picks up CRM attachments (hs_attachment_ids on
engagements) that are not in the File Manager listing.
"""
from __future__ import annotations

import asyncio
import logging
import mimetypes
import re
import tempfile
from datetime import datetime, timedelta, timezone

from ..http import Forbidden, HubSpotError, NotFound
from ..storage import PartWriter
from .base import Context, PagedListStep, Step, gather_limited, iter_part_records
from .crm import ENGAGEMENT_OBJECTS, obj_dir

log = logging.getLogger("files")

SEARCH_PAGE = 100
_SAFE = re.compile(r"[^A-Za-z0-9._ -]+")


def blob_rel(meta: dict) -> str:
    name = _SAFE.sub("_", str(meta.get("name") or meta["id"])).strip() or str(meta["id"])
    ext = meta.get("extension")
    if ext and not name.lower().endswith("." + ext.lower()):
        name = f"{name}.{ext}"
    return f"files/blobs/{meta['id']}/{name[:200]}"


async def copy_file(ctx: Context, meta: dict) -> dict:
    """Ensure the blob for `meta` is in storage. Returns export info for the metadata record."""
    rel = blob_rel(meta)
    expected = meta.get("size")
    existing = await ctx.storage.size(rel)
    if existing is not None and (expected is None or int(expected) == existing):
        return {"key": ctx.storage.uri(rel), "status": "exists", "bytes": existing}
    try:
        # Always download via a signed URL: it serves the original bytes. The public
        # CDN url (meta["url"]) can serve a re-compressed image or even an HTML page,
        # so it is only a fallback when HubSpot won't sign the file.
        url, source = None, "signed"
        try:
            signed = await ctx.client.get(f"/files/v3/files/{meta['id']}/signed-url")
            url = (signed or {}).get("url")
        except (NotFound, Forbidden) as exc:
            if not meta.get("url"):
                raise
            log.warning("file %s: no signed URL (%s), using the public URL", meta.get("id"), exc.status)
        if not url and meta.get("url"):
            url, source = meta["url"], "public"
        if not url:
            return {"status": "no_url"}
        with tempfile.NamedTemporaryFile(prefix="hsfile-", dir=None) as tmp:
            size = await ctx.client.download_to_file(url, tmp)
            ctype = mimetypes.guess_type(rel)[0] or "application/octet-stream"
            await ctx.storage.put_file(rel, tmp.name, ctype)
        res = {"key": ctx.storage.uri(rel), "status": "copied", "bytes": size, "source": source}
        if expected is not None and int(expected) != size:
            log.warning("file %s: SIZE MISMATCH, HubSpot reports %s bytes but %d were downloaded (%s URL)",
                        meta.get("id"), expected, size, source)
            res.update(status="size_mismatch", expected_bytes=int(expected))
        return res
    except NotFound:
        return {"status": "not_found"}
    except HubSpotError as exc:
        log.warning("file %s: %s", meta.get("id"), exc)
        return {"status": f"error_{exc.status}", "error": exc.body[:300]}


class FilesStep(Step):
    """File Manager files + contents.

    The search endpoint stops at offset 10,000, so files are listed in createdAt
    windows: one window to start with, split in half whenever a window holds 10,000+ files. The window
    plan, current window and cursor are all part of the checkpoint.
    """

    def __init__(self) -> None:
        super().__init__("files", description="File Manager metadata + file contents")

    async def run(self, ctx: Context, state: dict) -> dict:
        writer = PartWriter(ctx.storage, "files/metadata", ctx.cfg.records_per_part, state.get("next_part", 0))
        total = state.get("records", 0)
        nbytes = state.get("bytes", 0)
        failed = state.get("failed", 0)
        size_mismatches = state.get("size_mismatches", 0)
        windows: list[list[int]] = state.get("windows") or _initial_windows(ctx.cfg.files_start_year)
        wi = state.get("window_index", 0)
        cursor = state.get("cursor")
        conc = ctx.cfg.file_download_concurrency * 2

        while wi < len(windows):
            lo, hi = windows[wi]
            params = {"createdAtGte": _iso(lo), "createdAtLte": _iso(hi - 1)}
            if cursor is None and hi - lo > 1000 and await self._over_cap(ctx, params):
                mid = lo + (hi - lo) // 2
                windows[wi:wi + 1] = [[lo, mid], [mid, hi]]
                self.log.info("files: window %s..%s has 10k+ files, splitting", _iso(lo), _iso(hi))
                continue
            async for page, cursor in ctx.client.paginate_after("/files/v3/files/search", params,
                                                                start_after=cursor, limit=SEARCH_PAGE):
                results = await gather_limited([copy_file(ctx, m) for m in page], conc)
                for meta, res in zip(page, results):
                    meta["_export"] = res
                    status = res.get("status")
                    nbytes += res.get("bytes", 0) if status in ("copied", "size_mismatch") else 0
                    size_mismatches += status == "size_mismatch"
                    failed += 0 if status in ("copied", "exists", "size_mismatch") else 1
                writer.add(page)
                last = cursor is None and wi == len(windows) - 1
                if writer.full or last:
                    total += await writer.flush()
                    # If this window is finished, the checkpoint points at the next one.
                    await self.checkpoint(ctx, windows=windows, window_index=wi if cursor else wi + 1,
                                          cursor=cursor, next_part=writer.next_part, records=total,
                                          bytes=nbytes, failed=failed, size_mismatches=size_mismatches)
                    self.log.info("files: %d files (%d MB copied, %d not copied)", total, nbytes // 2**20, failed)
            wi += 1
            cursor = None
        if writer.buffer:
            total += await writer.flush()
        await self.checkpoint(ctx, windows=windows, window_index=wi, cursor=None, next_part=writer.next_part,
                              records=total, bytes=nbytes, failed=failed, size_mismatches=size_mismatches)
        if size_mismatches:
            self.log.warning("files: %d files differ in size from what HubSpot reports (see SIZE MISMATCH lines)",
                             size_mismatches)
        return {"records": total, "bytes": nbytes, "failed": failed, "size_mismatches": size_mismatches}

    async def _over_cap(self, ctx: Context, params: dict) -> bool:
        try:
            data = await ctx.client.get("/files/v3/files/search", {**params, "limit": 1, "after": "9999"})
        except HubSpotError as exc:
            if exc.status == 400:
                return False
            raise
        return bool((data or {}).get("results"))


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _initial_windows(start_year: int) -> list[list[int]]:
    """One window from start_year to now; it is halved only while it holds 10k+ files.

    HubSpot rejects date filters in the future, so the window ends at the current time
    (files uploaded after the run starts are picked up by the next run)."""
    start = datetime(start_year, 1, 1, tzinfo=timezone.utc)
    end = datetime.now(timezone.utc) - timedelta(seconds=5)
    return [[int(start.timestamp() * 1000), int(end.timestamp() * 1000)]]


class AttachmentFilesStep(Step):
    """Files referenced by engagements (hs_attachment_ids) that weren't already copied."""

    def __init__(self, engagement_types: list[str]):
        deps = ("files",) + tuple(f"crm.{e}" for e in engagement_types)
        super().__init__("files.attachments", deps=deps, description="CRM engagement attachments")
        self.types = engagement_types

    async def run(self, ctx: Context, state: dict) -> dict:
        done_types = set(state.get("done_types", []))
        total = state.get("records", 0)
        missing = state.get("missing", 0)
        for etype in self.types:
            if etype in done_types:
                continue
            writer = PartWriter(ctx.storage, f"files/attachments/{etype}", 10**9, 0)
            start = state.get("progress", {}).get(etype, 0)
            async for idx, recs in iter_part_records(ctx, f"{obj_dir(etype)}/records", start_part=start):
                ids: set[str] = set()
                for r in recs:
                    raw = (r.get("properties") or {}).get("hs_attachment_ids")
                    if raw:
                        ids.update(x.strip() for x in str(raw).split(";") if x.strip())
                metas = await gather_limited([self._one(ctx, fid) for fid in sorted(ids)], ctx.cfg.file_download_concurrency * 2)
                metas = [m for m in metas if m]
                missing += sum(1 for m in metas if m["_export"].get("status") not in ("copied", "exists", "size_mismatch"))
                writer.next_part = idx
                writer.add(metas)
                total += await writer.flush()
                progress = dict(state.get("progress", {}))
                progress[etype] = idx + 1
                state = await self.checkpoint(ctx, progress=progress, records=total, missing=missing)
            done_types.add(etype)
            state = await self.checkpoint(ctx, done_types=sorted(done_types))
        return {"records": total, "missing": missing}

    async def _one(self, ctx: Context, fid: str) -> dict | None:
        # Already copied by the File Manager step (or an earlier attachment)?
        if await ctx.storage.list(f"files/blobs/{fid}/"):
            return None
        try:
            meta = await ctx.client.get(f"/files/v3/files/{fid}")
        except NotFound:
            return {"id": fid, "_export": {"status": "not_found"}}
        except HubSpotError as exc:  # hidden files need the files.ui_hidden.read scope
            return {"id": fid, "_export": {"status": f"error_{exc.status}", "error": exc.body[:300]}}
        meta["_export"] = await copy_file(ctx, meta)
        return meta


def build_steps(ctx: Context) -> list[Step]:
    engagements = [e for e in ENGAGEMENT_OBJECTS if e in ctx.object_types]
    return [
        PagedListStep("files.folders", "/files/v3/folders/search", "files/folders", limit=100),
        FilesStep(),
        AttachmentFilesStep(engagements),
    ]

"""Website: Design Manager source code (themes/templates/modules), pages, blogs, HubDB,
redirects, domains."""
from __future__ import annotations

import asyncio
from urllib.parse import quote

from ..http import AuthenticationFailed, HubSpotError, NotFound
from .base import Context, PagedListStep, PerParentStep, Step, StepSkipped, ids_from_parts

SRC = "/cms/v3/source-code"


class SourceCodeStep(Step):
    """Walks the Design Manager tree via the Source Code API and copies every file.

    Files land at cms/source/<environment>/<path>. Already-copied files are skipped on
    retry, so the step is safe to re-run.
    """

    def __init__(self, environment: str):
        super().__init__(f"cms.source.{environment}", description=f"Design Manager files ({environment})")
        self.env = environment

    def _url(self, kind: str, path: str) -> str:
        path = path.strip("/")
        return f"{SRC}/{self.env}/{kind}/{quote(path, safe='/')}" if path else f"{SRC}/{self.env}/{kind}/"

    async def run(self, ctx: Context, state: dict) -> dict:
        queue: asyncio.Queue[str] = asyncio.Queue()
        tree: list[dict] = []
        counters = {"files": 0, "skipped": 0, "bytes": 0, "errors": 0}
        roots = await self._roots(ctx)
        for r in roots:
            await queue.put(r)

        async def worker() -> None:
            while True:
                path = await queue.get()
                try:
                    await self._visit(ctx, path, queue, tree, counters)
                except AuthenticationFailed:
                    raise
                except Exception as exc:  # noqa: BLE001 - one bad file shouldn't kill the walk
                    counters["errors"] += 1
                    self.log.warning("%s: %s failed: %s", self.id, path or "/", exc)
                    if path in roots and len(roots) == 1:
                        raise
                finally:
                    queue.task_done()

        workers = [asyncio.create_task(worker()) for _ in range(8)]
        try:
            join = asyncio.create_task(queue.join())
            done, _ = await asyncio.wait([join, *workers], return_when=asyncio.FIRST_COMPLETED)
            for t in done:
                if t is not join and t.exception():
                    raise t.exception()  # type: ignore[misc]
        finally:
            for w in workers:
                w.cancel()
        await ctx.storage.put_json(f"cms/source/{self.env}/_tree.json", tree)
        if counters["errors"]:
            self.log.warning("%s: %d paths failed (see log); re-run the step to retry them", self.id, counters["errors"])
        return {"records": len(tree), **counters}

    async def _roots(self, ctx: Context) -> list[str]:
        """Top-level folders to walk. The root is listed via the special path "@root"
        (verified live; not in the docs); CMS_SOURCE_ROOT_FOLDERS is the fallback."""
        if ctx.cfg.cms_source_root_folders:
            return [f.strip("/") for f in ctx.cfg.cms_source_root_folders]
        for candidate in (f"{SRC}/{self.env}/metadata/@root", self._url("metadata", "")):
            try:
                meta = await ctx.client.get(candidate)
                if meta and meta.get("folder"):
                    return [c.strip("/") for c in meta.get("children") or []]
            except HubSpotError as exc:
                if exc.status not in (400, 404):
                    raise
        raise StepSkipped("Source Code API would not list the root folder. Set CMS_SOURCE_ROOT_FOLDERS to your "
                          "top-level Design Manager folders (e.g. your theme folder names), or use the HubSpot "
                          "CLI fallback in the README.", status="skipped_unavailable")

    async def _visit(self, ctx: Context, path: str, queue: asyncio.Queue, tree: list, counters: dict) -> None:
        meta = await ctx.client.get(self._url("metadata", path))
        tree.append({k: v for k, v in (meta or {}).items() if k != "children"} | {"path": path})
        if (meta or {}).get("folder"):
            for child in meta.get("children") or []:
                await queue.put(f"{path}/{child}".strip("/"))
            return
        rel = f"cms/source/{self.env}/{path}"
        if await ctx.storage.size(rel) is not None:
            counters["skipped"] += 1
            return
        data = await ctx.client.request("GET", self._url("content", path), raw=True,
                                        headers={"Accept": "application/octet-stream"})
        await ctx.storage.put_bytes(rel, data or b"")
        counters["files"] += 1
        counters["bytes"] += len(data or b"")


async def _hubdb_table_ids(ctx: Context) -> list[str]:
    return await ids_from_parts(ctx, "cms/hubdb/tables")


def build_steps(ctx: Context) -> list[Step]:
    steps: list[Step] = [SourceCodeStep(env) for env in ctx.cfg.cms_source_environments]
    lists = [
        ("cms.site_pages", "/cms/v3/pages/site-pages", "cms/site_pages"),
        ("cms.landing_pages", "/cms/v3/pages/landing-pages", "cms/landing_pages"),
        ("cms.landing_page_folders", "/cms/v3/pages/landing-pages/folders", "cms/landing_page_folders"),
        ("cms.blog_posts", "/cms/v3/blogs/posts", "cms/blog_posts"),
        ("cms.blog_authors", "/cms/v3/blogs/authors", "cms/blog_authors"),
        ("cms.blog_tags", "/cms/v3/blogs/tags", "cms/blog_tags"),
    ]
    for sid, path, out in lists:
        steps.append(PagedListStep(sid, path, f"{out}/active", limit=100))
        if ctx.cfg.export_archived:
            steps.append(PagedListStep(f"{sid}.archived", path, f"{out}/archived", params={"archived": True}, limit=100))
    steps += [
        PagedListStep("cms.blogs", "/cms/v3/blog-settings/settings", "cms/blogs", limit=100),
        PagedListStep("cms.url_redirects", ["/cms/v3/url-redirects", "/cms/url-redirects/v3"], "cms/url_redirects",
                      limit=100),
        PagedListStep("cms.domains", "/cms/v3/domains", "cms/domains", limit=100),
        PagedListStep("cms.hubdb.tables", "/cms/v3/hubdb/tables", "cms/hubdb/tables", limit=100),
        PagedListStep("cms.hubdb.tables_draft", "/cms/v3/hubdb/tables/draft", "cms/hubdb/tables_draft", limit=100),
        PerParentStep("cms.hubdb.rows", "cms/hubdb/rows", _hubdb_table_ids,
                      lambda tid: f"/cms/v3/hubdb/tables/{tid}/rows", deps=("cms.hubdb.tables",), limit=100),
        PerParentStep("cms.hubdb.rows_draft", "cms/hubdb/rows_draft", _hubdb_table_ids,
                      lambda tid: f"/cms/v3/hubdb/tables/{tid}/rows/draft", deps=("cms.hubdb.tables",), limit=100),
    ]
    return steps

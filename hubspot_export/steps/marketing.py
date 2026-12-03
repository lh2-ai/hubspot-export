"""Marketing: emails (content + stats), campaigns, forms + submissions, lists + memberships,
marketing events, workflows."""
from __future__ import annotations

from ..http import NotFound
from ..storage import PartWriter
from .base import Context, PagedListStep, PerParentStep, Step, gather_limited, ids_from_parts, iter_part_records


class FlowDetailsStep(Step):
    """Full workflow definitions (the list endpoint only returns summaries)."""

    def __init__(self) -> None:
        super().__init__("marketing.workflows.details", deps=("marketing.workflows",),
                         description="workflow definitions")

    async def run(self, ctx: Context, state: dict) -> dict:
        total = state.get("records", 0)
        start = state.get("next_src_part", 0)
        async for idx, recs in iter_part_records(ctx, "marketing/workflows/list", start_part=start):
            async def one(fid: str) -> dict | None:
                try:
                    return await ctx.client.get(f"/automation/v4/flows/{fid}")
                except NotFound:
                    return None
            flows = [f for f in await gather_limited([one(str(r["id"])) for r in recs], 16) if f]
            w = PartWriter(ctx.storage, "marketing/workflows/details", 10**9, next_part=idx)
            w.add(flows)
            total += await w.flush()
            await self.checkpoint(ctx, next_src_part=idx + 1, records=total)
        return {"records": total}


async def _form_ids(ctx: Context) -> list[str]:
    return await ids_from_parts(ctx, "marketing/forms/active") + await ids_from_parts(ctx, "marketing/forms/archived")


async def _list_ids(ctx: Context) -> list[str]:
    return await ids_from_parts(ctx, "marketing/lists/definitions", id_key="listId")


def build_steps(ctx: Context) -> list[Step]:
    arch = ctx.cfg.export_archived
    steps: list[Step] = [
        PagedListStep("marketing.emails", "/marketing/v3/emails", "marketing/emails/active",
                      params={"includeStats": True}, limit=100),
        PagedListStep("marketing.campaigns", "/marketing/v3/campaigns", "marketing/campaigns", limit=100),
        PagedListStep("marketing.forms", "/marketing/v3/forms", "marketing/forms/active",
                      params={"formTypes": "all"}, limit=100),
        PagedListStep("marketing.lists", "/crm/v3/lists/search", "marketing/lists/definitions",
                      results_key="lists", paging="offset", limit=500, body={"additionalProperties": []}),
        PagedListStep("marketing.events", ["/marketing/v3/marketing-events", "/marketing/marketing-events/v3"],
                      "marketing/marketing_events", limit=100),
        PagedListStep("marketing.workflows", "/automation/v4/flows", "marketing/workflows/list", limit=100),
        FlowDetailsStep(),
        PerParentStep("marketing.form_submissions", "marketing/form_submissions", _form_ids,
                      lambda fid: f"/form-integrations/v1/submissions/forms/{fid}",
                      deps=("marketing.forms",) + (("marketing.forms.archived",) if arch else ()), limit=50),
        PerParentStep("marketing.list_memberships", "marketing/lists/memberships", _list_ids,
                      lambda lid: f"/crm/v3/lists/{lid}/memberships", deps=("marketing.lists",), limit=250),
    ]
    if arch:
        steps += [
            PagedListStep("marketing.emails.archived", "/marketing/v3/emails", "marketing/emails/archived",
                          params={"includeStats": True, "archived": True}, limit=100),
            PagedListStep("marketing.forms.archived", "/marketing/v3/forms", "marketing/forms/archived",
                          params={"formTypes": "all", "archived": True}, limit=100),
        ]
    return steps

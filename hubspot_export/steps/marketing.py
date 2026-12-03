"""Marketing: emails (content, stats, revisions, drafts, A/B variants, statistics over time),
email events per recipient, campaigns, forms + submissions, lists + memberships, marketing
events + participations, per-contact subscription status, social, workflows."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from urllib.parse import quote

from ..http import Forbidden, HubSpotError, NotFound, results_of
from ..storage import PartWriter
from .base import (Context, JsonStep, MultiJsonStep, PagedListStep, PerIdJsonStep, PerParentStep, Step,
                   gather_limited, ids_from_parts, ids_where, iter_part_records, prop)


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


async def _email_ids(ctx: Context) -> list[str]:
    return await ids_from_parts(ctx, "marketing/emails/active") + await ids_from_parts(ctx, "marketing/emails/archived")


async def _ab_email_ids(ctx: Context) -> list[str]:
    return (await ids_where(ctx, "marketing/emails/active", lambda r: r.get("isAb"))
            + await ids_where(ctx, "marketing/emails/archived", lambda r: r.get("isAb")))


async def _marketing_event_ids(ctx: Context) -> list[str]:
    return await ids_from_parts(ctx, "marketing/marketing_events", id_key="objectId")


async def _email_campaign_ids(ctx: Context) -> list[str]:
    return await ids_from_parts(ctx, "marketing/email_campaigns/list")


def _windows(start_year: int, days: int) -> list[tuple[datetime, datetime]]:
    """[start, end) windows of at most `days` days from Jan 1 of start_year until now."""
    now = datetime.now(timezone.utc).replace(microsecond=0)
    lo, out = datetime(start_year, 1, 1, tzinfo=timezone.utc), []
    while lo < now:
        hi = min(lo + timedelta(days=days), now)
        out.append((lo, hi))
        lo = hi
    return out


def _iso(d: datetime) -> str:
    return d.strftime("%Y-%m-%dT%H:%M:%SZ")


CAMPAIGN_ASSET_TYPES = [
    "AD_CAMPAIGN", "AUTOMATION_PLATFORM_FLOW", "BLOG_POST", "CALL", "CASE_STUDY", "CTA", "EMAIL", "EXTERNAL_WEB_URL",
    "FEEDBACK_SURVEY", "FILE_MANAGER_FILE", "FORM", "KNOWLEDGE_ARTICLE", "LANDING_PAGE", "MARKETING_EMAIL",
    "MARKETING_EVENT", "MARKETING_SMS", "MEDIA", "MEETING_EVENT", "OBJECT_LIST", "PLAYBOOK", "PODCAST_EPISODE",
    "SALES_DOCUMENT", "SEQUENCE", "SITE_PAGE", "SOCIAL_BROADCAST", "WEB_INTERACTIVE"]


class CampaignDetailsStep(Step):
    """For each campaign: its assets (every asset type), budget totals, metrics and
    revenue report, saved as marketing/campaigns/details/<campaignGuid>.json."""

    def __init__(self) -> None:
        super().__init__("marketing.campaign_details", deps=("marketing.campaigns",),
                         description="campaign assets, budget, metrics and revenue")

    async def run(self, ctx: Context, state: dict) -> dict:
        done: list[str] = list(state.get("done", []))
        for cid in await ids_from_parts(ctx, "marketing/campaigns"):
            if cid in done:
                continue
            base = f"/marketing/v3/campaigns/{cid}"
            out: dict = {"campaignGuid": cid, "assets": {}}
            for t in CAMPAIGN_ASSET_TYPES:
                rows: list[dict] = []
                try:
                    async for page, _ in ctx.client.paginate_after(f"{base}/assets/{t}", {}, limit=100):
                        rows += page
                except HubSpotError as exc:
                    if exc.status not in (400, 404):
                        raise
                if rows:
                    out["assets"][t] = rows
            for key, path in (("budget", f"{base}/budget/totals"), ("metrics", f"{base}/reports/metrics"),
                              ("revenue", f"{base}/reports/revenue")):
                try:
                    out[key] = await ctx.client.get(path)
                except (Forbidden, HubSpotError) as exc:
                    if exc.status not in (400, 403, 404):
                        raise
                    out[key] = {"_unavailable": exc.status}
            await ctx.storage.put_json(f"marketing/campaigns/details/{cid}.json", out)
            done.append(cid)
            await self.checkpoint(ctx, done=done, records=len(done))
        return {"records": len(done)}


class SubscriptionStatusStep(Step):
    """Email subscription (consent) status of every contact with an email address.

    Uses the batch API (Marketing Hub Enterprise); if the key or plan can't use it, falls
    back to one call per contact (needs EXPORT_PER_CONTACT=true). Output part N matches
    contacts part N, so the checkpoint is the next contacts part.
    """

    def __init__(self, deps: tuple[str, ...]):
        super().__init__("marketing.subscription_statuses", deps=deps,
                         description="per-contact email subscription status")

    async def run(self, ctx: Context, state: dict) -> dict:
        mode = state.get("mode") or "batch"
        total = state.get("records", 0)
        start = state.get("next_src_part", 0)
        batch_path = "/communication-preferences/v4/statuses/batch/read"

        async def per_contact(email: str) -> dict | None:
            try:
                return await ctx.client.get(f"/communication-preferences/v3/status/email/{quote(email, safe='')}")
            except HubSpotError as exc:
                if exc.status in (400, 404):
                    return None
                raise

        async for idx, recs in iter_part_records(ctx, "crm/objects/contacts/records", start_part=start):
            emails = sorted({prop(r, "email") for r in recs if prop(r, "email")})
            rows: list[dict] = []
            if mode == "batch":
                try:
                    for i in range(0, len(emails), 100):
                        data = await ctx.client.post(batch_path, {"inputs": emails[i:i + 100]}, params={"channel": "EMAIL"})
                        rows += results_of(data, "results", "POST", batch_path)
                except Forbidden as exc:
                    if not ctx.cfg.export_per_contact:
                        raise
                    self.log.info("%s: batch API not available (%s); reading one contact at a time",
                                  self.id, exc.status)
                    mode, rows = "per_contact", []
                    await self.checkpoint(ctx, mode=mode)
            if mode == "per_contact":
                rows = [r for r in await gather_limited([per_contact(e) for e in emails], 8) if r]
            w = PartWriter(ctx.storage, "marketing/subscription_statuses", 10**9, next_part=idx)
            w.add(rows)
            total += await w.flush()
            await self.checkpoint(ctx, next_src_part=idx + 1, records=total, mode=mode)
        return {"records": total, "mode": mode}


class SocialPostsStep(Step):
    """Published / scheduled social posts (legacy broadcast API, offset + count paging)."""

    def __init__(self) -> None:
        super().__init__("marketing.social_posts", description="social posts")

    async def run(self, ctx: Context, state: dict) -> dict:
        offset, total = state.get("offset", 0), state.get("records", 0)
        part = state.get("next_part", 0)
        while True:
            data = await ctx.client.get("/broadcast/v1/broadcasts", {"count": 100, "offset": offset})
            posts = data if isinstance(data, list) else results_of(data, "results", "GET", "/broadcast/v1/broadcasts")
            if posts:
                w = PartWriter(ctx.storage, "marketing/social/posts", 10**9, next_part=part)
                w.add(posts)
                total += await w.flush()
                part = w.next_part
            offset += len(posts)
            await self.checkpoint(ctx, offset=offset, records=total, next_part=part)
            if len(posts) < 100:
                return {"records": total}


def build_steps(ctx: Context) -> list[Step]:
    arch = ctx.cfg.export_archived
    aeo = "/marketing/aeo/2027-03-beta"
    email_deps = ("marketing.emails",) + (("marketing.emails.archived",) if arch else ())
    contact_deps = ("crm.contacts",) if "contacts" in ctx.object_types else ()

    async def stats_items(c: Context):
        items = []
        for lo, hi in _windows(c.cfg.history_start_year, 729):
            span = {"startTimestamp": _iso(lo), "endTimestamp": _iso(hi)}
            items.append((f"histogram_{lo:%Y%m%d}", "/marketing/v3/emails/statistics/histogram",
                          {"interval": "DAY", **span}))
            items.append((f"per_email_{lo:%Y%m%d}", "/marketing/v3/emails/statistics/list", span))
        return items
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
        # Legacy contact workflows (v3): some portals still have workflows only visible here
        PagedListStep("marketing.workflows_v3", "/automation/v3/workflows", "marketing/workflows_v3/list",
                      results_key="workflows", limit=100),
        PerIdJsonStep("marketing.workflows_v3.details", "marketing/workflows_v3/details",
                      lambda c: ids_from_parts(c, "marketing/workflows_v3/list"),
                      lambda wid: f"/automation/v3/workflows/{wid}", deps=("marketing.workflows_v3",),
                      description="legacy workflow definitions"),
        PerParentStep("marketing.form_submissions", "marketing/form_submissions", _form_ids,
                      lambda fid: f"/form-integrations/v1/submissions/forms/{fid}",
                      deps=("marketing.forms",) + (("marketing.forms.archived",) if arch else ()), limit=50),
        PerParentStep("marketing.list_memberships", "marketing/lists/memberships", _list_ids,
                      lambda lid: f"/crm/v3/lists/{lid}/memberships", deps=("marketing.lists",), limit=250),
        # Email history beyond the current version
        PerParentStep("marketing.email_revisions", "marketing/emails/revisions", _email_ids,
                      lambda eid: f"/marketing/v3/emails/{eid}/revisions", deps=email_deps, limit=100),
        PerIdJsonStep("marketing.email_drafts", "marketing/emails/drafts", _email_ids,
                      lambda eid: f"/marketing/v3/emails/{eid}/draft", deps=email_deps,
                      description="unpublished draft of each marketing email"),
        PerIdJsonStep("marketing.email_ab_variants", "marketing/emails/ab_variants", _ab_email_ids,
                      lambda eid: f"/marketing/v3/emails/{eid}/ab-test/get-variation", deps=email_deps,
                      tolerate=(400, 404), description="the B version of A/B test emails"),
        MultiJsonStep("marketing.email_statistics", "marketing/emails/statistics", stats_items,
                      description="email statistics over time (daily histogram + per-email totals)"),
        # Per-recipient email events and the email campaigns they belong to (legacy v1 API)
        PagedListStep("marketing.email_events", "/email/public/v1/events", "marketing/email_events",
                      results_key="events", paging="offset_get", limit=1000),
        PagedListStep("marketing.email_campaigns", "/email/public/v1/campaigns/by-id",
                      "marketing/email_campaigns/list", results_key="campaigns", paging="offset_get", limit=1000),
        PerIdJsonStep("marketing.email_campaign_details", "marketing/email_campaigns/details", _email_campaign_ids,
                      lambda cid: f"/email/public/v1/campaigns/{cid}", deps=("marketing.email_campaigns",),
                      description="email campaign details and counters"),
        SubscriptionStatusStep(contact_deps),
        PerParentStep("marketing.event_participations", "marketing/marketing_events/participations",
                      _marketing_event_ids, lambda oid: f"/marketing/v3/marketing-events/participations/{oid}/breakdown",
                      deps=("marketing.events",), limit=100),
        CampaignDetailsStep(),
        PagedListStep("marketing.aeo.groups", f"{aeo}/groups", "marketing/aeo/groups", limit=100),
        PagedListStep("marketing.aeo.prompts", f"{aeo}/prompts", "marketing/aeo/prompts", limit=100),
        PerParentStep("marketing.aeo.prompt_runs", "marketing/aeo/prompt_runs",
                      lambda c: ids_from_parts(c, "marketing/aeo/prompts"), lambda pid: f"{aeo}/prompts/{pid}/runs",
                      deps=("marketing.aeo.prompts",), limit=100),
        PagedListStep("marketing.aeo.recommendations", f"{aeo}/recommendations", "marketing/aeo/recommendations",
                      limit=100),
        JsonStep("marketing.lead_scoring", "/marketing/lead-scoring/2027-03-beta/scores",
                 "marketing/lead_scoring.json"),
        PerParentStep("marketing.workflows.revisions", "marketing/workflows/revisions",
                      lambda c: ids_from_parts(c, "marketing/workflows/list"),
                      lambda fid: f"/automation/workflows/2027-03-beta/workflows/{fid}/revisions",
                      deps=("marketing.workflows",), limit=25, tolerate_statuses=(400, 404)),
        JsonStep("marketing.social_channels", "/broadcast/v1/channels/setting/publish/current",
                 "marketing/social/channels.json"),
        SocialPostsStep(),
    ]
    if arch:
        steps += [
            PagedListStep("marketing.emails.archived", "/marketing/v3/emails", "marketing/emails/archived",
                          params={"includeStats": True, "archived": True}, limit=100),
            PagedListStep("marketing.forms.archived", "/marketing/v3/forms", "marketing/forms/archived",
                          params={"formTypes": "all", "archived": True}, limit=100),
        ]
    return steps

"""Web analytics (traffic sources, sessions, content), reports and dashboards (beta),
commerce settings (tax rates, payment links), brands, currencies."""
from __future__ import annotations

from datetime import datetime, timezone

from ..http import HubSpotError
from .base import Context, MultiJsonStep, PagedListStep, PerIdJsonStep, Step, ids_from_parts
from .sales import owner_user_ids

CUR = "/settings/currencies/2026-09"
DATA_SYNC = "/developers/data-sync/2027-03-beta/connections"

WEB_BREAKDOWNS = ["totals", "sessions", "sources", "geolocation", "utm-campaigns", "utm-contents", "utm-mediums",
                  "utm-sources", "utm-terms", "landing-pages", "standard-pages", "blog-posts", "listing-pages",
                  "knowledge-articles"]


class WebAnalyticsStep(Step):
    """Monthly web analytics for each breakdown (analytics v2). Rows are offset-paged
    within each response; every page is saved as analytics/web/<breakdown>/page-NNNN.json."""

    def __init__(self) -> None:
        super().__init__("analytics.web", description="website traffic analytics by month (sources, pages, UTM)")

    async def run(self, ctx: Context, state: dict) -> dict:
        done: list[str] = list(state.get("done", []))
        pages = state.get("records", 0)
        span = {"start": f"{ctx.cfg.history_start_year}0101", "end": datetime.now(timezone.utc).strftime("%Y%m%d")}
        for b in WEB_BREAKDOWNS:
            if b in done:
                continue
            offset, n = 0, 0
            while True:
                try:
                    data = await ctx.client.get(f"/analytics/v2/reports/{b}/monthly",
                                                {**span, "limit": 350, "offset": offset})
                except HubSpotError as exc:
                    if exc.status in (400, 404) and n == 0:  # breakdown not available on this portal
                        self.log.info("%s: %s not available (%s)", self.id, b, exc.status)
                        break
                    raise
                await ctx.storage.put_json(f"analytics/web/{b}/page-{n:04d}.json", data)
                n += 1
                nxt = data.get("offset") if isinstance(data, dict) else None
                if not isinstance(nxt, int) or nxt <= offset or not data.get("total") or nxt >= data["total"]:
                    break
                offset = nxt
            pages += n
            done.append(b)
            await self.checkpoint(ctx, done=done, records=pages)
        return {"records": pages, "done": done}


def build_steps(ctx: Context) -> list[Step]:
    rep = "/analytics/reporting/2027-03-beta"
    return [
        WebAnalyticsStep(),
        PagedListStep("analytics.reports", f"{rep}/reports", "analytics/reports", limit=100),
        PagedListStep("analytics.dashboards", f"{rep}/dashboards", "analytics/dashboards", limit=100),
        PagedListStep("analytics.report_tags", f"{rep}/tags", "analytics/report_tags", limit=100),
        PagedListStep("commerce.tax_rates", "/tax-rates/v1/tax-rates", "commerce/tax_rates", limit=100),
        PagedListStep("commerce.payment_links", "/commerce/payment-links/2026-09/payment-links",
                      "commerce/payment_links", limit=100),
        MultiJsonStep("settings.currencies", "settings/currencies", [
            ("company_currency", f"{CUR}/company-currency", None), ("codes", f"{CUR}/codes", None),
            ("exchange_rates_current", f"{CUR}/exchange-rates/current", None),
            ("central_fx_rates", f"{CUR}/central-fx-rates/information", None)],
                      description="company currency, currencies in use, current exchange rates"),
        PagedListStep("settings.exchange_rate_history", f"{CUR}/exchange-rates", "settings/currencies/exchange_rates",
                      limit=100),
        PagedListStep("settings.data_sync", DATA_SYNC, "settings/data_sync/connections", limit=100),
        PerIdJsonStep("settings.data_sync_mappings", "settings/data_sync/field_mappings",
                      lambda c: ids_from_parts(c, "settings/data_sync/connections"),
                      lambda cid: f"{DATA_SYNC}/{cid}/field-mappings", deps=("settings.data_sync",),
                      description="field mappings of each data sync connection"),
        PerIdJsonStep("settings.business_units", "settings/business_units", owner_user_ids,
                      lambda uid: f"/business-units/v3/business-units/user/{uid}", deps=("crm.owners",),
                      description="brands (business units) each user belongs to"),
    ]

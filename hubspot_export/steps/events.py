"""Behavioral events (custom + HubSpot-defined event types) and account audit logs."""
from __future__ import annotations

from ..http import results_of
from .base import Context, JsonStep, PagedListStep, PerParentStep, Step, StepSkipped


async def _event_types(ctx: Context) -> list[str]:
    types_state = await ctx.state.load("events.types")
    if str(types_state.get("status", "")).startswith("skipped"):
        raise StepSkipped(f"event types couldn't be read: {str(types_state.get('reason'))[:200]}",
                          status=types_state["status"], missing_scopes=types_state.get("missing_scopes"))
    data = await ctx.storage.get_json("events/event_types.json")
    return [str(t) for t in results_of(data, "eventTypes", "GET", "/events/v3/events/event-types")]


def build_steps(ctx: Context) -> list[Step]:
    params: dict = {}
    if ctx.cfg.events_occurred_after:
        params["occurredAfter"] = ctx.cfg.events_occurred_after
    return [
        PagedListStep("events.definitions", "/events/v3/event-definitions", "events/definitions", limit=100),
        JsonStep("events.types", "/events/v3/events/event-types", "events/event_types.json"),
        PerParentStep("events.occurrences", "events/occurrences", _event_types,
                      lambda _t: "/events/v3/events/", params=lambda t: {"eventType": t, **params},
                      deps=("events.types",), limit=100, tolerate_statuses=(400, 403, 404)),
        # Account activity (Enterprise only; others will show as skipped_forbidden)
        PagedListStep("audit.audit_logs", "/account-info/v3/activity/audit-logs", "audit/audit_logs", limit=100),
        PagedListStep("audit.login_activity", "/account-info/v3/activity/login", "audit/login_activity", limit=100),
        PagedListStep("audit.security_activity", "/account-info/v3/activity/security", "audit/security_activity",
                      limit=100),
    ]

"""CRM metadata beyond records and properties, plus per-activity extras.

Metadata: property validation rules, pipeline + stage audit history, association
configurations, object activation status, object tags, list folders, imports (+ errors),
CRM limits and usage.

Activities: call dispositions, call / meeting recordings (audio), call transcripts,
Notetaker recaps for calls and meetings, recurring task series.
"""
from __future__ import annotations

import mimetypes
import os
import tempfile
from datetime import datetime, timezone
from urllib.parse import urlparse

from ..http import HubSpotError, results_of
from ..storage import PartWriter
from .base import (Context, JsonStep, MultiJsonStep, PagedListStep, PerIdJsonStep, PerParentStep, Step,
                   chunks, gather_limited, ids_from_parts, ids_where, iter_part_records, prop)
from .crm import obj_dir

# objectTypeIds of standard objects (the newer, date-versioned APIs want ids, not names).
OBJECT_TYPE_IDS = {
    "contacts": "0-1", "companies": "0-2", "deals": "0-3", "tickets": "0-5", "products": "0-7",
    "line_items": "0-8", "quotes": "0-14", "feedback_submissions": "0-19", "calls": "0-48",
    "emails": "0-49", "meetings": "0-47", "notes": "0-46", "tasks": "0-27", "communications": "0-18",
    "postal_mail": "0-116", "leads": "0-136", "invoices": "0-53", "subscriptions": "0-69",
    "commerce_payments": "0-101", "orders": "0-123", "carts": "0-142", "discounts": "0-84", "fees": "0-85",
    "taxes": "0-86", "goal_targets": "0-74", "appointments": "0-421", "courses": "0-410", "listings": "0-420",
    "services": "0-162", "projects": "0-970", "users": "0-115", "quote_templates": "0-64",
}

LIMITS = ["records", "custom-properties", "calculated-properties", "pipelines", "custom-object-types",
          "associations/labels"]


def type_id(name: str, info: dict) -> str:
    return info["type"] if info.get("custom") else OBJECT_TYPE_IDS.get(name, info["type"])


# ------------------------------------------------------------------ metadata

class PipelineAuditStep(Step):
    """Audit history of every pipeline and stage, for each object type that has pipelines.

    Saved as crm/meta/pipeline_audit/<object>.json:
    {pipelineId: {"pipeline": [...events], "stages": {stageId: [...events]}}}
    """

    def __init__(self) -> None:
        super().__init__("crm.meta.pipeline_audit", description="pipeline and stage audit history")

    async def run(self, ctx: Context, state: dict) -> dict:
        done: list[str] = list(state.get("done_types", []))
        events = state.get("records", 0)
        for name, info in ctx.object_types.items():
            if name in done:
                continue
            try:
                pipes = results_of(await ctx.client.get(f"/crm/v3/pipelines/{info['type']}"), "results", "GET",
                                   f"/crm/v3/pipelines/{info['type']}")
            except HubSpotError as exc:
                if exc.status not in (400, 403, 404):  # most objects have no pipelines
                    raise
                pipes = []
            out: dict = {}
            for p in pipes:
                base = f"/crm/v3/pipelines/{info['type']}/{p['id']}"
                audit = results_of(await ctx.client.get(f"{base}/audit"), "results", "GET", f"{base}/audit")
                stages = {}
                for s in p.get("stages") or []:
                    path = f"{base}/stages/{s['id']}/audit"
                    stages[s["id"]] = results_of(await ctx.client.get(path), "results", "GET", path)
                out[p["id"]] = {"pipeline": audit, "stages": stages}
                events += len(audit) + sum(len(v) for v in stages.values())
            if out:
                await ctx.storage.put_json(f"crm/meta/pipeline_audit/{name}.json", out)
            done.append(name)
            await self.checkpoint(ctx, done_types=done, records=events)
        return {"records": events, "done_types": done}


async def _import_ids(ctx: Context) -> list[str]:
    return await ids_from_parts(ctx, "crm/meta/imports/list")


async def _list_ids(ctx: Context) -> list[str]:
    return await ids_from_parts(ctx, "marketing/lists/definitions", id_key="listId")


class DealSplitsStep(Step):
    """Deal splits (Sales Hub Enterprise), batch-read 100 deals at a time. Output part N
    matches deals part N, so the checkpoint is the next deals part."""

    def __init__(self, deps: tuple[str, ...]):
        super().__init__("crm.deal_splits", deps=deps, description="deal splits")

    async def run(self, ctx: Context, state: dict) -> dict:
        path = "/crm/v3/objects/deals/splits/batch/read"
        total = state.get("records", 0)
        async for idx, recs in iter_part_records(ctx, f"{obj_dir('deals')}/records",
                                                 start_part=state.get("next_src_part", 0)):
            rows: list[dict] = []
            for ids in chunks([str(r["id"]) for r in recs], 100):
                data = await ctx.client.post(path, {"inputs": [{"id": i} for i in ids]})
                rows += results_of(data, "results", "POST", path)
            w = PartWriter(ctx.storage, "crm/deal_splits", 10**9, next_part=idx)
            w.add(rows)
            total += await w.flush()
            await self.checkpoint(ctx, next_src_part=idx + 1, records=total)
        return {"records": total}


def build_meta_steps(ctx: Context) -> list[Step]:
    types = ctx.object_types

    async def validations(_ctx: Context):
        return [(n, f"/crm/v3/property-validations/{type_id(n, i)}", None) for n, i in types.items()]

    async def object_tags(_ctx: Context):
        return [(n, f"/crm/object-tags/2026-09/{type_id(n, i)}", None) for n, i in types.items()]

    async def pipeline_rules(c: Context):
        items = []
        for n, i in types.items():
            try:
                pipes = (await c.client.get(f"/crm/v3/pipelines/{i['type']}")).get("results") or []
            except HubSpotError as exc:
                if exc.status not in (400, 403, 404):
                    raise
                continue
            for p in pipes:
                base = f"/crm/pipelines-rules/2026-09/{type_id(n, i)}/{p['id']}"
                items += [(f"{n}_{p['id']}_rules", base, None),
                          (f"{n}_{p['id']}_stage_edit_permissions", f"{base}/stage-edit-permissions", None)]
        return items

    async def auto_associations(_c: Context):
        return [("defaults", "/crm/auto-associations/2027-03-beta/defaults", None)] + [
            (n, f"/crm/auto-associations/2027-03-beta/{type_id(n, i)}", None) for n, i in types.items()]

    dq = "/crm/data-quality/objects/2027-03-beta/duplicates"
    return [
        PerIdJsonStep("crm.meta.list_size_history", "crm/meta/list_size_history", _list_ids,
                      lambda lid: f"/crm/v3/lists/{lid}/size-and-edits-history/between", deps=("marketing.lists",),
                      params={"startDate": f"{ctx.cfg.history_start_year}-01-01T00:00:00Z",  # required, ISO only
                              "endDate": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")},
                      description="size and edit history of each list"),
        MultiJsonStep("crm.meta.pipeline_rules", "crm/meta/pipeline_rules", pipeline_rules,
                      description="pipeline rules and stage edit permissions"),
        PagedListStep("crm.meta.duplicates", f"{dq}/default", "crm/meta/duplicates/pairs", limit=100),
        JsonStep("crm.meta.duplicate_rules", f"{dq}/custom-rules", "crm/meta/duplicates/custom_rules.json"),
        MultiJsonStep("crm.meta.auto_associations", "crm/meta/auto_associations", auto_associations,
                      description="auto-association settings"),
        JsonStep("crm.forecast_types", "/forecast-settings/2026-09/forecast-types", "crm/forecasts/forecast_types.json"),
        PagedListStep("crm.forecast_submissions", "/forecast-submissions/2026-09/events",
                      "crm/forecasts/submission_events", limit=100),
        DealSplitsStep(("crm.deals",) if "deals" in types else ()),
        MultiJsonStep("crm.meta.property_validations", "crm/meta/property_validations", validations,
                      description="property validation rules per object"),
        PipelineAuditStep(),
        PagedListStep("crm.meta.association_configs", "/crm/v4/associations/definitions/configurations/all",
                      "crm/meta/association_configs", limit=100),
        JsonStep("crm.meta.object_enablement", "/crm/object-library/2026-09/enablement",
                 "crm/meta/object_enablement.json"),
        MultiJsonStep("crm.meta.object_tags", "crm/meta/object_tags", object_tags,
                      description="object tag definitions per object"),
        JsonStep("crm.meta.list_folders", "/crm/v3/lists/folders", "crm/meta/list_folders.json"),
        PagedListStep("crm.meta.imports", "/crm/v3/imports", "crm/meta/imports/list", limit=100),
        PerParentStep("crm.meta.import_errors", "crm/meta/imports/errors", _import_ids,
                      lambda iid: f"/crm/v3/imports/{iid}/errors", deps=("crm.meta.imports",), limit=500),
        MultiJsonStep("crm.meta.limits", "crm/meta/limits",
                      [(n.replace("/", "_"), f"/crm/v3/limits/{n}", None) for n in LIMITS],
                      description="CRM limits and current usage"),
    ]


# ---------------------------------------------------------------- activities

class RecordingsStep(Step):
    """Downloads call and meeting recordings named in hs_call_recording_url /
    hs_meeting_recording_url to activities/recordings/<object>/<id>.<ext>.

    HubSpot-hosted URLs are fetched with the key; third-party URLs (the calling provider's)
    without it. An index of every recording and its outcome goes to
    activities/recordings/index/part-*.jsonl.gz. Recordings already in storage are kept.
    """

    def __init__(self, deps: tuple[str, ...]):
        super().__init__("activities.recordings", deps=deps, description="call and meeting recordings (audio)")

    async def run(self, ctx: Context, state: dict) -> dict:
        todo: list[tuple[str, str, str]] = []
        for obj, field in (("calls", "hs_call_recording_url"), ("meetings", "hs_meeting_recording_url")):
            async for _, recs in iter_part_records(ctx, f"{obj_dir(obj)}/records"):
                todo += [(obj, str(r["id"]), prop(r, field)) for r in recs if prop(r, field)]
        start = state.get("next_index", 0)
        counts = dict(state.get("counts", {}))
        writer = PartWriter(ctx.storage, "activities/recordings/index", 10**9, state.get("next_part", 0))
        self.log.info("%s: %d recordings (%d already done)", self.id, len(todo), min(start, len(todo)))

        async def one(obj: str, rid: str, url: str) -> dict:
            host = (urlparse(url).hostname or "").lower()
            hubspot = host.endswith(("hubspot.com", "hubapi.com", "hubspotusercontent.com", "hs-sites.com"))
            ext = os.path.splitext(urlparse(url).path)[1][:6] or ".audio"
            rel = f"activities/recordings/{obj}/{rid}{ext}"
            rec = {"object": obj, "id": rid, "host": host}
            if await ctx.storage.size(rel) is not None:
                return {**rec, "status": "exists", "key": ctx.storage.uri(rel)}
            try:
                with tempfile.NamedTemporaryFile(prefix="hsrec-") as tmp:
                    size = await ctx.client.download_to_file(url, tmp, authenticated=hubspot)
                    await ctx.storage.put_file(rel, tmp.name, mimetypes.guess_type(rel)[0] or "application/octet-stream")
                return {**rec, "status": "copied", "bytes": size, "key": ctx.storage.uri(rel)}
            except HubSpotError as exc:
                return {**rec, "status": f"error_{exc.status}"}

        n = ctx.cfg.records_per_part
        for lo in range(start, len(todo), n):
            got = await gather_limited([one(*t) for t in todo[lo:lo + n]], ctx.cfg.file_download_concurrency)
            for g in got:
                counts[g["status"]] = counts.get(g["status"], 0) + 1
            writer.add(got)
            await writer.flush()
            await self.checkpoint(ctx, next_index=lo + n, next_part=writer.next_part, counts=counts)
        failed = sum(v for k, v in counts.items() if k.startswith("error"))
        if failed:
            self.log.warning("%s: %d recordings could not be downloaded (see the index for each status)",
                             self.id, failed)
        return {"records": len(todo), "counts": counts}


def build_activity_steps(ctx: Context) -> list[Step]:
    present = ctx.object_types
    dep = lambda *objs: tuple(f"crm.{o}" for o in objs if o in present)  # noqa: E731

    async def transcript_ids(c: Context) -> list[str]:
        return await ids_where(c, f"{obj_dir('calls')}/records", lambda r: prop(r, "hs_call_transcription_id"),
                               key=lambda r: prop(r, "hs_call_transcription_id"))

    async def recap_calls(c: Context) -> list[str]:
        return await ids_where(c, f"{obj_dir('calls')}/records",
                               lambda r: prop(r, "hs_call_has_transcript") or prop(r, "hs_call_transcription_id"))

    async def recap_meetings(c: Context) -> list[str]:
        return await ids_where(c, f"{obj_dir('meetings')}/records",
                               lambda r: prop(r, "hs_has_meeting_transcript")
                               or prop(r, "hs_has_associated_notetaker_call_transcript"))

    async def series_tasks(c: Context) -> list[str]:
        return await ids_where(c, f"{obj_dir('tasks')}/records", lambda r: prop(r, "hs_repeat_status"))

    return [
        JsonStep("activities.call_dispositions", "/calling/v1/dispositions", "activities/call_dispositions.json"),
        RecordingsStep(dep("calls", "meetings")),
        PerIdJsonStep("activities.call_transcripts", "activities/call_transcripts", transcript_ids,
                      lambda tid: f"/crm/extensions/calling/2026-09/transcripts/{tid}", deps=dep("calls"),
                      description="call transcripts (Conversation Intelligence)"),
        PerIdJsonStep("activities.call_recaps", "activities/recaps/calls", recap_calls,
                      lambda cid: f"/notetaker/2026-09/conversation/recap/0-48/{cid}", deps=dep("calls"),
                      description="Notetaker recaps of calls"),
        PerIdJsonStep("activities.meeting_recaps", "activities/recaps/meetings", recap_meetings,
                      lambda mid: f"/notetaker/2026-09/conversation/recap/0-47/{mid}", deps=dep("meetings"),
                      description="Notetaker recaps of meetings"),
        PerIdJsonStep("activities.task_series", "activities/task_series", series_tasks,
                      lambda tid: f"/crm/task-series/2026-09/{tid}", deps=dep("tasks"),
                      description="recurring task series"),
    ]

"""CRM: object schemas, properties, pipelines, records (all properties), associations."""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from ..http import Forbidden, HubSpotError, NotFound, results_of
from ..storage import PartWriter
from .base import Context, PagedListStep, Step, StepSkipped, chunks, count_check, iter_part_records

# Standard objects. Ones the portal doesn't have (tier / hub not purchased) are detected
# when their properties can't be read, and the step is marked skipped.
CORE_OBJECTS = [
    "companies", "contacts", "deals", "tickets", "leads", "quotes", "line_items", "products",
    "invoices", "subscriptions", "commerce_payments", "orders", "carts", "discounts", "fees", "taxes",
    "appointments", "courses", "listings", "services", "goal_targets", "feedback_submissions",
    "contracts", "price_books", "price_book_items", "quote_templates", "projects", "users",
    "partner_clients", "partner_services", "forecasts",
]
log = logging.getLogger("crm")

ENGAGEMENT_OBJECTS = ["calls", "emails", "meetings", "notes", "tasks", "communications", "postal_mail"]

# Association pairs are only exported between "primary" objects and from engagements to
# primary objects (associations are bidirectional, so one direction is enough).
ASSOCIATION_PRIMARY = ["companies", "contacts", "deals", "tickets", "leads", "quotes", "line_items",
                       "products", "invoices", "subscriptions", "commerce_payments", "orders", "carts",
                       "appointments", "courses", "listings", "services", "feedback_submissions",
                       "contracts", "projects", "partner_clients", "partner_services"]

LIST_PAGE = 100          # max page size for /crm/v3/objects/{type}
BATCH_READ = 100         # max inputs for /crm/v3/objects/{type}/batch/read
BATCH_READ_HISTORY = 50  # max inputs when propertiesWithHistory is requested
ASSOC_BATCH = 1000       # max inputs for /crm/v4/associations/{from}/{to}/batch/read


def obj_dir(name: str) -> str:
    return f"crm/objects/{name}"


async def discover_object_types(ctx: Context, include: list[str] | None = None) -> dict[str, dict]:
    """Return {name: {"type": api_type, "custom": bool, "engagement": bool}} and save schemas."""
    types: dict[str, dict] = {}
    for n in CORE_OBJECTS:
        types[n] = {"type": n, "custom": False, "engagement": False}
    for n in ENGAGEMENT_OBJECTS:
        types[n] = {"type": n, "custom": False, "engagement": True}
    try:
        schemas = await ctx.client.get("/crm/v3/schemas", {"archived": False})
        await ctx.storage.put_json("crm/schemas/custom_objects.json", schemas)
        for s in results_of(schemas, "results", "GET", "/crm/v3/schemas"):
            name = s.get("fullyQualifiedName") or s.get("name") or s["objectTypeId"]
            safe = "custom_" + "".join(c if c.isalnum() or c in "-_" else "_" for c in s.get("name", name))
            types[safe] = {"type": s["objectTypeId"], "custom": True, "engagement": False, "schema_name": name}
    except (Forbidden, NotFound) as exc:
        log.warning("Cannot read custom object schemas (%s); custom objects will not be exported", exc.status)
    if include:
        types = {k: v for k, v in types.items() if k in include or v["type"] in include}
    ctx.object_types = types
    return types


class CrmObjectStep(Step):
    """Exports every record of one object type with every property.

    Per part: list ids (cheap, sequential cursor) while batch-reading full records
    concurrently; write part; checkpoint (list cursor + part number).
    """

    def __init__(self, name: str, api_type: str, archived: bool = False):
        sid = f"crm.{name}" + (".archived" if archived else "")
        super().__init__(sid, description=f"{'Archived ' if archived else ''}{name} records + properties + pipelines")
        self.name = name
        self.api_type = api_type
        self.archived = archived

    async def _metadata(self, ctx: Context) -> list[str]:
        client = ctx.client
        try:
            props = await client.get(f"/crm/v3/properties/{self.api_type}", {"archived": False})
        except Forbidden as exc:
            raise StepSkipped(f"token lacks scope for this object, or the plan doesn't include it ({exc.body[:300]})",
                              status="skipped_forbidden", missing_scopes=exc.missing_scopes)
        except NotFound as exc:
            raise StepSkipped(f"object not available on this portal ({exc.status})")
        except HubSpotError as exc:
            if exc.status == 400:
                raise StepSkipped(f"object type not recognised ({exc.body[:120]})")
            raise
        names = [p["name"] for p in results_of(props, "results", "GET", f"/crm/v3/properties/{self.api_type}")]
        if not self.archived:
            await ctx.storage.put_json(f"{obj_dir(self.name)}/properties.json", props)
            for rel, path, params in (
                ("properties_archived.json", f"/crm/v3/properties/{self.api_type}", {"archived": True}),
                ("property_groups.json", f"/crm/v3/properties/{self.api_type}/groups", None),
                ("pipelines.json", f"/crm/v3/pipelines/{self.api_type}", None),
            ):
                try:
                    data = await client.get(path, params)
                    await ctx.storage.put_json(f"{obj_dir(self.name)}/{rel}", data)
                except HubSpotError as exc:  # pipelines don't exist for most objects
                    if exc.status not in (400, 403, 404):
                        raise
        return names

    async def run(self, ctx: Context, state: dict) -> dict:
        prop_names = await self._metadata(ctx)
        history = ctx.cfg.export_property_history and not self.archived
        batch_size = BATCH_READ_HISTORY if history else BATCH_READ
        out = f"{obj_dir(self.name)}/{'archived' if self.archived else 'records'}"
        writer = PartWriter(ctx.storage, out, ctx.cfg.records_per_part, state.get("next_part", 0))
        total = state.get("records", 0)
        listed = state.get("listed", 0)
        cursor = state.get("cursor")
        if state.get("pages_done"):
            return {"records": total}
        # HubSpot's own count of (active) records, taken once when the step starts.
        expected = state.get("expected")
        if not self.archived and "expected" not in state:
            expected = await self._hubspot_total(ctx)
            await self.checkpoint(ctx, expected=expected)

        batch_path = f"/crm/v3/objects/{self.api_type}/batch/read"

        async def batch_read(ids: list[str]) -> list[dict]:
            body: dict[str, Any] = {"inputs": [{"id": i} for i in ids], "properties": prop_names}
            if history:
                body["propertiesWithHistory"] = prop_names
            data = await ctx.client.post(batch_path, body, params={"archived": self.archived})
            results = results_of(data, "results", "POST", batch_path)
            if data.get("errors"):
                self.log.warning("%s batch read errors: %s", self.id, str(data["errors"])[:500])
            if len(results) != len(ids):
                self.log.warning("%s: asked for %d records, batch read returned %d (deleted in between?)",
                                 self.id, len(ids), len(results))
            return results

        list_params = {"properties": "hs_object_id", "archived": self.archived}
        pending: list[asyncio.Task] = []
        listed_in_part = 0
        try:
            if self.archived and not state.get("cursor"):
                try:  # some types (meetings, communications) can't list deleted records
                    await ctx.client.get(f"/crm/v3/objects/{self.api_type}", {**list_params, "limit": 1})
                except HubSpotError as exc:
                    if exc.status == 400 and "not yet supported" in exc.body:
                        raise StepSkipped("HubSpot can't list archived records for this object type")
                    raise
            async for page, cursor in ctx.client.paginate_after(f"/crm/v3/objects/{self.api_type}", list_params,
                                                                start_after=cursor, limit=LIST_PAGE):
                ids = [r["id"] for r in page]
                listed += len(ids)
                for chunk in chunks(ids, batch_size):
                    pending.append(asyncio.create_task(batch_read(chunk)))
                listed_in_part += len(ids)
                if listed_in_part >= ctx.cfg.records_per_part or cursor is None:
                    for result in await asyncio.gather(*pending):
                        writer.add(sorted(result, key=_id_key))
                    pending, listed_in_part = [], 0
                    total += await writer.flush()
                    await self.checkpoint(ctx, cursor=cursor, next_part=writer.next_part, records=total,
                                          listed=listed, pages_done=cursor is None)
                    self.log.info("%s: %d records exported", self.id, total)
        finally:
            for t in pending:  # on failure, don't leave batch reads running in the background
                t.cancel()
        if listed != total:
            self.log.warning("%s: %d ids listed but %d records read in full", self.id, listed, total)
        return {"records": total, "listed": listed, "parts": writer.next_part, "properties": len(prop_names),
                "count_check": count_check(self, expected, total)}

    async def _hubspot_total(self, ctx: Context) -> int | None:
        """Record count from the search API (the list endpoint doesn't report one)."""
        path = f"/crm/v3/objects/{self.api_type}/search"
        try:
            data = await ctx.client.post(path, {"limit": 1, "properties": ["hs_object_id"]})
        except HubSpotError as exc:
            self.log.info("%s: HubSpot gives no record count for this type (%s); count check skipped",
                          self.id, exc.status)
            return None
        total = data.get("total") if isinstance(data, dict) else None
        if not isinstance(total, int):
            self.log.warning("%s: search response has no 'total'; count check skipped", self.id)
            return None
        self.log.info("%s: HubSpot reports %d records", self.id, total)
        return total


class AssociationStep(Step):
    """Associations (with labels) from every exported record of `src` to `dst`.

    Reads ids from the src records' part files, so part N of the output corresponds to
    part N of the source records and the checkpoint is just the next source part.
    """

    def __init__(self, src: str, src_type: str, dst: str, dst_type: str):
        super().__init__(f"assoc.{src}.{dst}", deps=(f"crm.{src}",),
                         description=f"associations {src} -> {dst}")
        self.src, self.src_type, self.dst, self.dst_type = src, src_type, dst, dst_type

    async def run(self, ctx: Context, state: dict) -> dict:
        client = ctx.client
        base = f"crm/associations/{self.src}__{self.dst}"
        labels = None
        for path in (f"/crm/associations/v4/{self.src_type}/{self.dst_type}/labels",
                     f"/crm/v4/associations/{self.src_type}/{self.dst_type}/labels"):
            try:
                labels = await client.get(path)
                break
            except NotFound:
                continue
            except HubSpotError as exc:
                if exc.status in (400, 403):
                    raise StepSkipped(f"no association definition between {self.src} and {self.dst} ({exc.status})")
                raise
        if not (labels or {}).get("results"):
            raise StepSkipped(f"no association types between {self.src} and {self.dst}")
        await ctx.storage.put_json(f"{base}/labels.json", labels)

        total = state.get("records", 0)
        start = state.get("next_src_part", 0)

        async def more_for(from_id: str, after: str) -> list[dict]:
            rows = []
            async for page, _ in client.paginate_after(f"/crm/v4/objects/{self.src_type}/{from_id}/associations/{self.dst_type}",
                                                       start_after=after, limit=500):
                rows.extend(page)
            return rows

        async def batch(ids: list[str]) -> list[dict]:
            path = f"/crm/v4/associations/{self.src_type}/{self.dst_type}/batch/read"
            data = await client.post(path, {"inputs": [{"id": i} for i in ids]})
            out = []
            for res in results_of(data, "results", "POST", path):
                fid = str(res["from"]["id"])
                to = list(res.get("to") or [])
                nxt = ((res.get("paging") or {}).get("next") or {}).get("after")
                if nxt:
                    to.extend(await more_for(fid, nxt))
                for t in to:
                    out.append({"fromId": fid, "toId": str(t["toObjectId"]),
                                "associationTypes": t.get("associationTypes", [])})
            return out

        async for idx, recs in iter_part_records(ctx, f"{obj_dir(self.src)}/records", start_part=start):
            ids = [str(r["id"]) for r in recs]
            writer = PartWriter(ctx.storage, f"{base}/records", 10**9, next_part=idx)
            for rows in await asyncio.gather(*(batch(c) for c in chunks(ids, ASSOC_BATCH))):
                writer.add(rows)
            total += await writer.flush()
            await self.checkpoint(ctx, next_src_part=idx + 1, records=total)
        if total:
            self.log.info("%s: %d associations", self.id, total)
        return {"records": total}


def build_crm_steps(ctx: Context) -> list[Step]:
    steps: list[Step] = []
    for name, info in ctx.object_types.items():
        steps.append(CrmObjectStep(name, info["type"]))
        if ctx.cfg.export_archived:
            steps.append(CrmObjectStep(name, info["type"], archived=True))

    present = ctx.object_types
    primary = [n for n in ASSOCIATION_PRIMARY if n in present] + [n for n, i in present.items() if i["custom"]]
    engagements = [n for n in ENGAGEMENT_OBJECTS if n in present]
    for i, a in enumerate(primary):
        for b in primary[i + 1:]:
            steps.append(AssociationStep(a, present[a]["type"], b, present[b]["type"]))
    for e in engagements:
        for p in primary:
            steps.append(AssociationStep(e, present[e]["type"], p, present[p]["type"]))

    steps += [
        PagedListStep("crm.owners", "/crm/v3/owners", "crm/owners/active", limit=100),
        PagedListStep("crm.owners.archived", "/crm/v3/owners", "crm/owners/archived", params={"archived": True}, limit=100),
    ]
    return steps


def _id_key(rec: dict) -> tuple[int, str]:
    rid = str(rec.get("id", ""))
    return (int(rid), "") if rid.isdigit() else (0, rid)

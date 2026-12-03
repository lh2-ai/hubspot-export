"""Fill a HubSpot test portal with realistic mock data so every export step has something to export.

    python3 -m seed            # seed everything the credential allows
    python3 -m seed --only crm files
    python3 -m seed --list     # list sections

Safety:
* Refuses to run unless the credential's portal id equals SEED_PORTAL_ID.
* Emails use the reserved example.com domain; nothing is sent, published or enabled
  (marketing emails, blog posts, pages are drafts; the workflow is disabled).
* Everything is tagged: names start with "[MOCK]" and CRM records carry mock_seed_batch.
* Every created id is written to seed/created/<portal>-<timestamp>.json.

Credential: SEED_API_KEY, else HUBSPOT_API_KEY (Service Key / private app token), else
HUBSPOT_PERSONAL_ACCESS_KEY. Sections the credential has no scope for are reported as
skipped with the reason, and the rest carry on.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import random
import struct
import sys
import time
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Awaitable, Callable

from hubspot_export.config import Config, load_dotenv
from hubspot_export.http import Forbidden, HubSpotClient, HubSpotError, NotFound

log = logging.getLogger("seed")
R = random.Random(42)
NOW = datetime.now(timezone.utc)
BATCH = f"seed-{NOW.strftime('%Y%m%d%H%M%S')}"

FIRST = ["Ava", "Liam", "Maya", "Noah", "Zara", "Ethan", "Priya", "Lucas", "Chloe", "Arjun", "Mia", "Omar",
         "Sofia", "Kenji", "Elena", "Mateo", "Isla", "Ravi", "Hana", "Leo", "Nora", "Diego", "Aisha", "Felix"]
LAST = ["Patel", "Nguyen", "Garcia", "Smith", "Kim", "Okafor", "Rossi", "Silva", "Cohen", "Muller", "Sato",
        "Khan", "Lopez", "Brown", "Iyer", "Novak", "Haddad", "Larsen", "Dubois", "Moreau"]
CITIES = [("Austin", "TX", "United States"), ("Boston", "MA", "United States"), ("Toronto", "ON", "Canada"),
          ("London", "", "United Kingdom"), ("Bengaluru", "KA", "India"), ("Berlin", "", "Germany"),
          ("Sydney", "NSW", "Australia"), ("Denver", "CO", "United States")]
CO_WORDS = ["Acme", "Globex", "Initech", "Umbrella", "Stark", "Wayne", "Hooli", "Vandelay", "Soylent", "Tyrell",
            "Cyberdyne", "Wonka", "Gringotts", "Monarch", "Aperture", "Black Mesa", "Massive Dynamic", "Pied Piper"]
CO_SUFFIX = ["Labs", "Systems", "Media", "Holdings", "Analytics", "Foods", "Robotics", "Logistics"]
TITLES = ["CEO", "CTO", "VP Marketing", "Head of Sales", "Product Manager", "Data Engineer", "Ops Lead", "Designer"]
LIFECYCLE = ["subscriber", "lead", "marketingqualifiedlead", "salesqualifiedlead", "opportunity", "customer"]


def ms(dt: datetime) -> str:
    return str(int(dt.timestamp() * 1000))


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec="milliseconds").replace("+00:00", "Z")


def past(days: int = 365) -> datetime:
    return NOW - timedelta(days=R.randint(1, days), hours=R.randint(0, 23), minutes=R.randint(0, 59))


def chunks(seq: list, n: int) -> list[list]:
    return [seq[i:i + n] for i in range(0, len(seq), n)]


class Seeder:
    def __init__(self, client: HubSpotClient, portal_id: int, scale: float):
        self.c = client
        self.portal = portal_id
        self.scale = scale
        self.created: dict[str, list] = {}
        self.ids: dict[str, list[str]] = {}       # object type -> created ids (for associations)
        self.results: list[tuple[str, str, str]] = []

    def n(self, base: int) -> int:
        return max(1, int(base * self.scale))

    def record(self, kind: str, items: list) -> None:
        self.created.setdefault(kind, []).extend(items)

    # ------------------------------------------------------------- helpers

    async def batch_create(self, obj: str, inputs: list[dict]) -> list[str]:
        ids: list[str] = []
        for chunk in chunks(inputs, 100):
            data = await self.c.post(f"/crm/v3/objects/{obj}/batch/create", {"inputs": chunk})
            ids += [r["id"] for r in (data or {}).get("results", [])]
        self.ids.setdefault(obj, []).extend(ids)
        self.record(f"crm.{obj}", ids)
        log.info("created %d %s", len(ids), obj)
        return ids

    async def associate(self, frm: str, to: str, pairs: list[tuple[str, str]]) -> int:
        n = 0
        for chunk in chunks(pairs, 100):
            await self.c.post(f"/crm/v4/associations/{frm}/{to}/batch/associate/default",
                              {"inputs": [{"from": {"id": a}, "to": {"id": b}} for a, b in chunk]})
            n += len(chunk)
        return n

    def spread(self, frm: str, to: str, k: int = 1) -> list[tuple[str, str]]:
        a, b = self.ids.get(frm, []), self.ids.get(to, [])
        if not a or not b:
            return []
        return [(x, R.choice(b)) for x in a for _ in range(k)]

    async def ensure(self, coro: Awaitable[Any]) -> Any:
        """Run a create call; a 409 (already exists) is fine on re-runs."""
        try:
            return await coro
        except HubSpotError as exc:
            if exc.status == 409:
                return None
            raise

    # ---------------------------------------------------------------- CRM

    async def properties(self) -> str:
        for obj in ("contacts", "companies", "deals"):
            await self.ensure(self.c.post(f"/crm/v3/properties/{obj}/groups", {"name": "mock_seed", "label": "Mock seed"}))
            await self.ensure(self.c.post(f"/crm/v3/properties/{obj}", {
                "name": "mock_seed_batch", "label": "Mock seed batch", "type": "string", "fieldType": "text",
                "groupName": "mock_seed"}))
        await self.ensure(self.c.post("/crm/v3/properties/contacts", {
            "name": "mock_favorite_color", "label": "Favorite color", "type": "enumeration", "fieldType": "select",
            "groupName": "mock_seed", "options": [{"label": c.title(), "value": c, "displayOrder": i}
                                                  for i, c in enumerate(["red", "green", "blue", "purple"])]}))
        await self.ensure(self.c.post("/crm/v3/properties/contacts", {
            "name": "mock_loyalty_score", "label": "Loyalty score", "type": "number", "fieldType": "number",
            "groupName": "mock_seed"}))
        await self.ensure(self.c.post("/crm/v3/properties/contacts", {
            "name": "mock_signup_date", "label": "Signup date", "type": "date", "fieldType": "date",
            "groupName": "mock_seed"}))
        return "property group + 6 custom properties"

    async def companies(self) -> str:
        inputs = []
        for i in range(self.n(40)):
            city, state, country = R.choice(CITIES)
            name = f"{R.choice(CO_WORDS)} {R.choice(CO_SUFFIX)} {i + 1}"
            slug = name.lower().replace(" ", "-")
            inputs.append({"properties": {
                "name": f"[MOCK] {name}", "domain": f"{slug}.example.com", "website": f"https://{slug}.example.com",
                "city": city, "state": state, "country": country, "phone": f"+1-555-01{i:02d}",
                "numberofemployees": str(R.choice([5, 25, 120, 800, 5000])),
                "annualrevenue": str(R.choice([250000, 1200000, 9000000, 50000000])),
                "description": f"Mock company #{i + 1} for export testing.",
                "lifecyclestage": R.choice(["lead", "opportunity", "customer"]),
                "mock_seed_batch": BATCH}})
        ids = await self.batch_create("companies", inputs)
        return f"{len(ids)} companies"

    async def contacts(self) -> str:
        inputs = []
        for i in range(self.n(220)):
            f, l = R.choice(FIRST), R.choice(LAST)
            city, state, country = R.choice(CITIES)
            inputs.append({"properties": {
                "firstname": f, "lastname": l, "email": f"{f.lower()}.{l.lower()}.{i}@example.com",
                "phone": f"+1-555-02{i % 100:02d}", "jobtitle": R.choice(TITLES), "city": city, "state": state,
                "country": country, "company": f"{R.choice(CO_WORDS)} {R.choice(CO_SUFFIX)}",
                "lifecyclestage": R.choice(LIFECYCLE), "mock_seed_batch": BATCH,
                "mock_favorite_color": R.choice(["red", "green", "blue", "purple"]),
                "mock_loyalty_score": str(R.randint(1, 100)),
                "mock_signup_date": past(700).strftime("%Y-%m-%d")}})
        try:
            ids = await self.batch_create("contacts", inputs)
        except HubSpotError as exc:
            if exc.status != 400 or "mock_" not in exc.body:
                raise
            for inp in inputs:  # custom properties missing (properties section skipped) -> retry without
                inp["properties"] = {k: v for k, v in inp["properties"].items() if not k.startswith("mock_")}
            ids = await self.batch_create("contacts", inputs)
        n = await self.associate("contacts", "companies", self.spread("contacts", "companies"))
        return f"{len(ids)} contacts, {n} contact-company associations"

    async def _stages(self, obj: str) -> tuple[str, list[str]]:
        data = await self.c.get(f"/crm/v3/pipelines/{obj}")
        p = (data or {}).get("results", [])[0]
        return p["id"], [s["id"] for s in p["stages"]]

    async def deals(self) -> str:
        try:
            pipe = await self.c.post("/crm/v3/pipelines/deals", {
                "label": "[MOCK] Partner pipeline", "displayOrder": 9,
                "stages": [{"label": s, "displayOrder": i, "metadata": {"probability": str(p)}}
                           for i, (s, p) in enumerate([("Discovery", 0.1), ("Proposal", 0.5),
                                                       ("Closed won", 1.0), ("Closed lost", 0.0)])]})
            self.record("pipelines.deals", [pipe["id"]])
            extra = "+ custom pipeline"
        except HubSpotError as exc:
            extra = f"(custom pipeline not allowed: {exc.status})"
        pid, stages = await self._stages("deals")
        inputs = [{"properties": {
            "dealname": f"[MOCK] Deal {i + 1} - {R.choice(CO_WORDS)}", "amount": str(R.randint(5, 500) * 100),
            "pipeline": pid, "dealstage": R.choice(stages), "closedate": iso(NOW + timedelta(days=R.randint(-90, 120))),
            "description": "Mock deal", "mock_seed_batch": BATCH}} for i in range(self.n(60))]
        ids = await self.batch_create("deals", inputs)
        n = await self.associate("deals", "companies", self.spread("deals", "companies"))
        n += await self.associate("deals", "contacts", self.spread("deals", "contacts", 2))
        return f"{len(ids)} deals, {n} associations {extra}"

    async def tickets(self) -> str:
        pid, stages = await self._stages("tickets")
        inputs = [{"properties": {
            "subject": f"[MOCK] Ticket {i + 1}: {R.choice(['Login issue', 'Billing question', 'Bug report', 'Feature request'])}",
            "content": "Customer reported an issue (mock data).", "hs_pipeline": pid, "hs_pipeline_stage": R.choice(stages),
            "hs_ticket_priority": R.choice(["LOW", "MEDIUM", "HIGH"])}} for i in range(self.n(30))]
        ids = await self.batch_create("tickets", inputs)
        n = await self.associate("tickets", "contacts", self.spread("tickets", "contacts"))
        n += await self.associate("tickets", "companies", self.spread("tickets", "companies"))
        return f"{len(ids)} tickets, {n} associations"

    async def products(self) -> str:
        names = ["Starter plan", "Growth plan", "Enterprise plan", "Onboarding", "Training day", "Support add-on",
                 "API add-on", "Extra seats", "Data migration", "Consulting hour", "Hardware kit", "Annual license"]
        ids = await self.batch_create("products", [{"properties": {
            "name": f"[MOCK] {n}", "price": str(R.choice([49, 99, 499, 1500, 2500])), "hs_sku": f"MOCK-{i:03d}",
            "description": f"Mock product: {n}"}} for i, n in enumerate(names[:self.n(12)])])
        deals = self.ids.get("deals", [])[: self.n(30)]
        li_inputs = []
        for d in deals:
            for _ in range(R.randint(1, 3)):
                li_inputs.append({"properties": {"hs_product_id": R.choice(ids), "quantity": str(R.randint(1, 10)),
                                                 "price": str(R.choice([49, 99, 499]))},
                                  "_deal": d})
        deal_of = [x.pop("_deal") for x in li_inputs]
        li_ids = await self.batch_create("line_items", li_inputs) if li_inputs else []
        n = await self.associate("line_items", "deals", list(zip(li_ids, deal_of))) if li_ids else 0
        return f"{len(ids)} products, {len(li_ids)} line items on {len(deals)} deals ({n} assoc)"

    async def quotes(self) -> str:
        tmpl = await self.c.get("/crm/v3/objects/quote_template", {"properties": "hs_name", "limit": 10})
        tids = [t["id"] for t in (tmpl or {}).get("results", [])]
        if not tids:
            return "no quote templates in portal"
        made = 0
        for d in self.ids.get("deals", [])[: self.n(5)]:
            q = await self.c.post("/crm/v3/objects/quotes", {"properties": {
                "hs_title": f"[MOCK] Quote for deal {d}", "hs_expiration_date": (NOW + timedelta(days=30)).strftime("%Y-%m-%d"),
                "hs_status": "DRAFT", "hs_currency": "USD", "hs_language": "en"}})
            self.record("crm.quotes", [q["id"]])
            await self.associate("quotes", "deals", [(q["id"], d)])
            await self.associate("quotes", "quote_template", [(q["id"], tids[0])])
            made += 1
        return f"{made} draft quotes"

    async def leads(self) -> str:
        contacts = self.ids.get("contacts", [])[: self.n(15)]
        if not contacts:
            return "skipped: leads must be attached to contacts, and none were created"
        inputs = [{"properties": {"hs_lead_name": f"[MOCK] Lead {i + 1}"},
                   "associations": [{"to": {"id": c}, "types": [{"associationCategory": "HUBSPOT_DEFINED",
                                                                 "associationTypeId": 578}]}]}
                  for i, c in enumerate(contacts)]
        ids = await self.batch_create("leads", inputs)
        return f"{len(ids)} leads"

    async def engagements(self) -> str:
        att = self.created.get("files.uploaded_ids", [])
        specs: dict[str, Callable[[int], dict]] = {
            "notes": lambda i: {"hs_timestamp": ms(past()), "hs_note_body": f"<p>[MOCK] Note {i}: follow up on pricing.</p>",
                                **({"hs_attachment_ids": str(R.choice(att))} if att and i % 4 == 0 else {})},
            "tasks": lambda i: {"hs_timestamp": ms(NOW + timedelta(days=R.randint(-30, 30))),
                                "hs_task_subject": f"[MOCK] Task {i}", "hs_task_body": "Prepare proposal",
                                "hs_task_status": R.choice(["NOT_STARTED", "COMPLETED"]),
                                "hs_task_priority": R.choice(["LOW", "MEDIUM", "HIGH"]),
                                "hs_task_type": R.choice(["TODO", "CALL", "EMAIL"])},
            "calls": lambda i: {"hs_timestamp": ms(past()), "hs_call_title": f"[MOCK] Call {i}",
                                "hs_call_body": "Discussed renewal.", "hs_call_duration": str(R.randint(60, 3600) * 1000),
                                "hs_call_direction": R.choice(["INBOUND", "OUTBOUND"]), "hs_call_status": "COMPLETED"},
            "meetings": lambda i: (lambda t: {"hs_timestamp": ms(t), "hs_meeting_title": f"[MOCK] Meeting {i}",
                                              "hs_meeting_body": "Quarterly review", "hs_meeting_start_time": iso(t),
                                              "hs_meeting_end_time": iso(t + timedelta(minutes=30)),
                                              "hs_meeting_outcome": R.choice(["SCHEDULED", "COMPLETED"])})(past()),
            "emails": lambda i: {"hs_timestamp": ms(past()), "hs_email_direction": "EMAIL", "hs_email_status": "SENT",
                                 "hs_email_subject": f"[MOCK] Re: proposal #{i}",
                                 "hs_email_text": "Thanks for the call today (logged mock email, never sent).",
                                 "hs_email_headers": json.dumps({"from": {"email": "rep@example.com"},
                                                                 "to": [{"email": f"buyer{i}@example.com"}]})},
            "communications": lambda i: {"hs_timestamp": ms(past()),
                                         "hs_communication_channel_type": R.choice(["SMS", "WHATS_APP", "LINKEDIN_MESSAGE"]),
                                         "hs_communication_logged_from": "CRM",
                                         "hs_communication_body": f"[MOCK] message {i}"},
            "postal_mail": lambda i: {"hs_timestamp": ms(past()), "hs_postal_mail_body": f"[MOCK] Sent welcome kit #{i}"},
        }
        counts = {"notes": 120, "tasks": 40, "calls": 40, "meetings": 25, "emails": 40, "communications": 20,
                  "postal_mail": 10}
        out, errors = [], []
        for obj, fn in specs.items():
            try:
                ids = await self.batch_create(obj, [{"properties": fn(i + 1)} for i in range(self.n(counts[obj]))])
                n = await self.associate(obj, "contacts", self.spread(obj, "contacts"))
                if obj in ("notes", "calls", "emails"):
                    n += await self.associate(obj, "companies", self.spread(obj, "companies"))
                    n += await self.associate(obj, "deals", self.spread(obj, "deals")[: len(ids) // 2])
                out.append(f"{len(ids)} {obj}")
            except HubSpotError as exc:
                errors.append(f"{obj}: {exc.status}")
                if isinstance(exc, Forbidden) and not out:
                    raise
        return ", ".join(out) + (f" | failed: {', '.join(errors)}" if errors else "")

    async def association_labels(self) -> str:
        data = await self.ensure(self.c.post("/crm/v4/associations/contacts/companies/labels",
                                             {"label": "[MOCK] Advisor", "name": "mock_advisor"}))
        if data is None:
            labels = await self.c.get("/crm/v4/associations/contacts/companies/labels")
            data = {"results": [r for r in labels.get("results", []) if r.get("label") == "[MOCK] Advisor"]}
        tid = next(r["typeId"] for r in data["results"] if r.get("category") == "USER_DEFINED")
        pairs = self.spread("contacts", "companies")[: self.n(25)]
        for chunk in chunks(pairs, 100):
            await self.c.post("/crm/v4/associations/contacts/companies/batch/create", {"inputs": [
                {"from": {"id": a}, "to": {"id": b}, "types": [{"associationCategory": "USER_DEFINED",
                                                                "associationTypeId": tid}]} for a, b in chunk]})
        return f"label typeId {tid}, {len(pairs)} labelled associations"

    async def custom_object(self) -> str:
        schema = await self.ensure(self.c.post("/crm/v3/schemas", {
            "name": "mock_pets", "labels": {"singular": "Mock Pet", "plural": "Mock Pets"},
            "primaryDisplayProperty": "pet_name", "requiredProperties": ["pet_name"],
            "properties": [{"name": "pet_name", "label": "Pet name", "type": "string", "fieldType": "text"},
                           {"name": "species", "label": "Species", "type": "string", "fieldType": "text"}],
            "associatedObjects": ["CONTACT"]}))
        if schema is None:
            all_s = await self.c.get("/crm/v3/schemas")
            schema = next(s for s in all_s["results"] if s["name"] == "mock_pets")
        otid = schema["objectTypeId"]
        ids = await self.batch_create(otid, [{"properties": {"pet_name": f"[MOCK] Pet {i}",
                                                             "species": R.choice(["dog", "cat", "parrot"])}}
                                            for i in range(self.n(20))])
        n = await self.associate(otid, "contacts", [(x, R.choice(self.ids["contacts"])) for x in ids]) \
            if self.ids.get("contacts") else 0
        return f"schema {otid}, {len(ids)} records, {n} associations"

    async def archived(self) -> str:
        out = []
        for obj, k in (("contacts", 5), ("companies", 2), ("deals", 3)):
            ids = self.ids.get(obj, [])[-k:]
            if ids:
                await self.c.post(f"/crm/v3/objects/{obj}/batch/archive", {"inputs": [{"id": i} for i in ids]})
                self.record(f"archived.{obj}", ids)
                out.append(f"{len(ids)} {obj}")
        return "archived (recycle bin, restorable): " + ", ".join(out) if out else "nothing to archive"

    async def lists(self) -> str:
        contacts = self.ids.get("contacts", [])
        static = await self.c.post("/crm/v3/lists", {"name": f"[MOCK] Static list {BATCH}", "objectTypeId": "0-1",
                                                     "processingType": "MANUAL"})
        lid = static["list"]["listId"]
        if contacts:
            await self.c.request("PUT", f"/crm/v3/lists/{lid}/memberships/add", json_body=contacts[: self.n(120)])
        self.record("lists", [lid])
        out = [f"static list {lid}"]
        try:
            dyn = await self.c.post("/crm/v3/lists", {
                "name": f"[MOCK] Customers {BATCH}", "objectTypeId": "0-1", "processingType": "DYNAMIC",
                "filterBranch": {"filterBranchType": "OR", "filters": [], "filterBranches": [{
                    "filterBranchType": "AND", "filterBranches": [], "filters": [{
                        "filterType": "PROPERTY", "property": "lifecyclestage",
                        "operation": {"operationType": "ENUMERATION", "operator": "IS_ANY_OF", "values": ["customer"]}}]}]}})
            self.record("lists", [dyn["list"]["listId"]])
            out.append(f"active list {dyn['list']['listId']}")
        except HubSpotError as exc:
            out.append(f"active list failed ({exc.status}: {exc.body[:120]})")
        if self.ids.get("companies"):
            cl = await self.c.post("/crm/v3/lists", {"name": f"[MOCK] Company list {BATCH}", "objectTypeId": "0-2",
                                                     "processingType": "MANUAL"})
            clid = cl["list"]["listId"]
            await self.c.request("PUT", f"/crm/v3/lists/{clid}/memberships/add", json_body=self.ids["companies"][:20])
            self.record("lists", [clid])
            out.append(f"company list {clid}")
        return ", ".join(out)

    # ---------------------------------------------------------------- files

    async def files(self) -> str:
        folder = "/mock-seed"
        made = []
        samples = _sample_files()
        for i, (name, mime, content, access, sub) in enumerate(samples):
            opts = {"access": access, "overwrite": True, "duplicateValidationStrategy": "NONE",
                    "duplicateValidationScope": "EXACT_FOLDER"}
            data = await self.c.request("POST", "/files/v3/files", files={"file": (name, content, mime)},
                                        data={"folderPath": f"{folder}/{sub}", "options": json.dumps(opts),
                                              "fileName": name.rsplit(".", 1)[0]})
            made.append(str(data["id"]))
        self.record("files.uploaded_ids", made)
        return f"{len(made)} files in {folder}/ (public + private; txt, csv, json, md, html, png, svg, pdf)"

    # ------------------------------------------------------------ website

    async def source_code(self) -> str:
        n = 0
        files = _theme_files()
        # Field/meta definitions first: HubSpot validates module.html and templates against them.
        order = sorted(files, key=lambda p: (0 if p.endswith(("meta.json", "fields.json", "theme.json")) else 1, p))
        for env in ("draft", "published"):
            for path in order:
                content = files[path]
                await self.c.request("PUT", f"/cms/v3/source-code/{env}/content/{path}",
                                     files={"file": (path.rsplit("/", 1)[-1], content.encode(), "application/octet-stream")})
                n += 1
        self.record("cms.source", list(_theme_files()))
        return f"theme 'mock-seed-theme' ({len(_theme_files())} files) uploaded to draft + published"

    async def pages(self) -> str:
        out = []
        for kind in ("landing-pages", "site-pages"):
            ids = []
            for i in range(self.n(3)):
                try:
                    p = await self.c.post(f"/cms/v3/pages/{kind}", {
                        "name": f"[MOCK] {kind} {i + 1}", "slug": f"mock-{kind}-{BATCH}-{i + 1}",
                        "htmlTitle": f"Mock {kind} {i + 1}", "metaDescription": "Mock page for export testing",
                        "templatePath": "mock-seed-theme/templates/home.html"})
                    ids.append(p["id"])
                except HubSpotError as exc:
                    out.append(f"{kind} failed ({exc.status}: {exc.body[:100]})")
                    break
            if ids:
                self.record(f"cms.{kind}", ids)
                out.append(f"{len(ids)} draft {kind}")
        if out and all("failed" in o for o in out):
            raise HubSpotError(403 if "403" in out[0] else 400, "POST", "/cms/v3/pages", "; ".join(out))
        return ", ".join(out)

    async def blog(self) -> str:
        blogs = (await self.c.get("/cms/v3/blog-settings/settings") or {}).get("results", [])
        if not blogs:
            return "no blog exists in the portal (create one in Settings > Content > Blog first)"
        gid = blogs[0]["id"]
        author = await self.c.post("/cms/v3/blogs/authors", {"fullName": "[MOCK] Jane Writer", "email": "jane@example.com",
                                                            "displayName": "Jane Writer", "bio": "Mock author"})
        tags = [await self.c.post("/cms/v3/blogs/tags", {"name": f"mock-{t}-{BATCH[-6:]}"}) for t in ("news", "howto")]
        ids = []
        for i in range(self.n(5)):
            p = await self.c.post("/cms/v3/blogs/posts", {
                "name": f"[MOCK] Post {i + 1}", "contentGroupId": gid, "slug": f"mock-post-{BATCH}-{i + 1}",
                "blogAuthorId": author["id"], "tagIds": [int(t["id"]) for t in tags],
                "postBody": f"<p>Mock blog post {i + 1} body.</p>", "metaDescription": "Mock post"})
            ids.append(p["id"])
        self.record("cms.blog_posts", ids)
        return f"{len(ids)} draft posts, 1 author, {len(tags)} tags"

    async def hubdb(self) -> str:
        t = await self.ensure(self.c.post("/cms/v3/hubdb/tables", {
            "name": "mock_products", "label": "[MOCK] Products", "useForPages": False,
            "columns": [{"name": "name", "label": "Name", "type": "TEXT"}, {"name": "price", "label": "Price", "type": "NUMBER"},
                        {"name": "in_stock", "label": "In stock", "type": "BOOLEAN"}]}))
        tid = t["id"] if t else "mock_products"
        rows = [{"values": {"name": f"Item {i}", "price": R.randint(5, 500), "in_stock": bool(i % 2)}} for i in range(self.n(150))]
        for chunk in chunks(rows, 100):
            await self.c.post(f"/cms/v3/hubdb/tables/{tid}/rows/draft/batch/create", {"inputs": chunk})
        await self.c.post(f"/cms/v3/hubdb/tables/{tid}/draft/publish", {})
        self.record("cms.hubdb_tables", [tid])
        return f"table {tid} with {len(rows)} rows (published)"

    async def redirects(self) -> str:
        ids = []
        for i in range(self.n(5)):
            r = await self.ensure(self.c.post("/cms/v3/url-redirects", {
                "routePrefix": f"/mock-old-{i + 1}", "destination": f"/mock-new-{i + 1}", "redirectStyle": 301}))
            if r:
                ids.append(r["id"])
        self.record("cms.url_redirects", ids)
        return f"{len(ids)} URL redirects"

    # ---------------------------------------------------------- marketing

    async def forms(self) -> str:
        body = {
            "name": f"[MOCK] Contact us {BATCH}", "formType": "hubspot", "archived": False,
            "createdAt": iso(NOW), "updatedAt": iso(NOW),
            "fieldGroups": [{"groupType": "default_group", "richTextType": "text", "fields": [
                {"objectTypeId": "0-1", "name": n, "label": lbl, "required": n == "email", "hidden": False,
                 "fieldType": ft, **({"validation": {"blockedEmailDomains": [], "useDefaultBlockList": False}}
                                     if ft == "email" else {})}
                for n, lbl, ft in (("email", "Email", "email"), ("firstname", "First name", "single_line_text"),
                                   ("lastname", "Last name", "single_line_text"))]}],
            "configuration": {"language": "en", "cloneable": True, "editable": True, "archivable": True,
                              "recaptchaEnabled": False, "notifyContactOwner": False, "notifyRecipients": [],
                              "createNewContactForNewEmail": True, "prePopulateKnownValues": True,
                              "allowLinkToResetKnownValues": False, "lifecycleStages": [],
                              "postSubmitAction": {"type": "thank_you", "value": "Thanks!"}},
            "displayOptions": {"renderRawHtml": False, "theme": "default_style", "submitButtonText": "Submit",
                               "style": {}},
            "legalConsentOptions": {"type": "none"}}
        form = await self.c.post("/marketing/v3/forms", body)
        guid = form["id"]
        self.record("forms", [guid])
        n = 0
        for i in range(self.n(25)):
            f, l = R.choice(FIRST), R.choice(LAST)
            await self.c.post(f"https://api.hsforms.com/submissions/v3/integration/secure/submit/{self.portal}/{guid}", {
                "fields": [{"objectTypeId": "0-1", "name": "email", "value": f"form.{f.lower()}.{i}@example.com"},
                           {"objectTypeId": "0-1", "name": "firstname", "value": f},
                           {"objectTypeId": "0-1", "name": "lastname", "value": l}],
                "context": {"pageUri": "https://example.com/mock-contact", "pageName": "Mock contact page"}})
            n += 1
        return (f"form {guid}; {n} submissions accepted by HubSpot (on some portals they are never stored "
                f"for API-created forms; submit once from the form preview if the export shows 0)")

    async def marketing_emails(self) -> str:
        ids = []
        for i in range(self.n(3)):
            e = await self.c.post("/marketing/v3/emails", {"name": f"[MOCK] Newsletter {i + 1}",
                                                           "subject": f"Mock newsletter #{i + 1}"})
            ids.append(e["id"])
        self.record("marketing.emails", ids)
        return f"{len(ids)} draft marketing emails (not sent)"

    async def campaigns(self) -> str:
        c = await self.c.post("/marketing/v3/campaigns", {"properties": {
            "hs_name": f"[MOCK] Q1 launch {BATCH}", "hs_start_date": NOW.strftime("%Y-%m-%d"),
            "hs_end_date": (NOW + timedelta(days=60)).strftime("%Y-%m-%d"), "hs_notes": "Mock campaign"}})
        self.record("marketing.campaigns", [c.get("id")])
        return f"campaign {c.get('id')}"

    async def marketing_events(self) -> str:
        made = 0
        for i in range(self.n(2)):
            ext = f"mock-webinar-{BATCH}-{i + 1}"
            start = NOW + timedelta(days=7 * (i + 1))
            await self.c.post("/marketing/v3/marketing-events/events", {
                "externalAccountId": "mock-seed", "externalEventId": ext, "eventName": f"[MOCK] Webinar {i + 1}",
                "eventOrganizer": "Mock Org", "eventType": "WEBINAR", "startDateTime": iso(start),
                "endDateTime": iso(start + timedelta(hours=1)), "eventDescription": "Mock webinar",
                "eventUrl": "https://example.com/webinar", "eventCancelled": False, "customProperties": []})
            emails = [f"{R.choice(FIRST).lower()}.{R.choice(LAST).lower()}.{k}@example.com" for k in range(5)]
            await self.ensure(self.c.post(f"/marketing/v3/marketing-events/attendance/{ext}/register/email-create",
                                          {"inputs": [{"email": e, "interactionDateTime": iso(NOW)} for e in emails]},
                                          params={"externalAccountId": "mock-seed"}))
            self.record("marketing.events", [ext])
            made += 1
        return f"{made} marketing events with registrations"

    async def behavioral_events(self) -> str:
        d = await self.ensure(self.c.post("/events/v3/event-definitions", {
            "label": "[MOCK] Signed up", "name": "mock_signed_up", "primaryObject": "CONTACT",
            "propertyDefinitions": [{"name": "plan", "label": "Plan", "type": "string"}]}))
        if d is None:
            defs = await self.c.get("/events/v3/event-definitions", {"searchString": "mock_signed_up"})
            d = defs["results"][0]
        fqn = d["fullyQualifiedName"]
        n = 0
        for i in range(self.n(40)):
            await self.c.post("/events/v3/send", {"eventName": fqn, "email": f"event.user{i}@example.com",
                                                  "occurredAt": iso(past(60)),
                                                  "properties": {"plan": R.choice(["free", "pro"])}})
            n += 1
        return f"event {fqn} with {n} occurrences"

    async def workflow(self) -> str:
        wf = await self.c.post("/automation/v4/flows", {
            "isEnabled": False, "flowType": "WORKFLOW", "name": f"[MOCK] Disabled workflow {BATCH}",
            "type": "CONTACT_FLOW", "objectTypeId": "0-1", "startActionId": "1", "nextAvailableActionId": "2",
            "actions": [{"type": "SINGLE_CONNECTION", "actionId": "1", "actionTypeVersion": 0,
                         "actionTypeId": "0-1", "fields": {"delta": "1440", "time_unit": "MINUTES"}}],
            "enrollmentCriteria": {"shouldReEnroll": False, "type": "MANUAL"},
            "timeWindows": [], "blockedDates": [], "customProperties": {}, "dataSources": [],
            "suppressionListIds": [], "canEnrollFromSalesforce": False})
        self.record("workflows", [wf.get("id")])
        return f"disabled workflow {wf.get('id')}"


# ------------------------------------------------------------- sample content

def _png(w: int = 32, h: int = 32, rgb=(30, 120, 220)) -> bytes:
    raw = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))
    def chunk(t: bytes, d: bytes) -> bytes:
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)) + \
        chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b"")


def _pdf(text: str) -> bytes:
    stream = f"BT /F1 18 Tf 72 720 Td ({text}) Tj ET".encode()
    objs = [b"<< /Type /Catalog /Pages 2 0 R >>", b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>",
            b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
            b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>"]
    out, offs = bytearray(b"%PDF-1.4\n"), []
    for i, o in enumerate(objs, 1):
        offs.append(len(out))
        out += b"%d 0 obj\n" % i + o + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1) + b"".join(b"%010d 00000 n \n" % o for o in offs)
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, xref)
    return bytes(out)


def _sample_files() -> list[tuple[str, str, bytes, str, str]]:
    rows = "id,name,amount\n" + "".join(f"{i},Item {i},{R.randint(1, 999)}\n" for i in range(50))
    files = [
        ("mock-readme.txt", "text/plain", b"Mock seed file for HubSpot export testing.\n", "PUBLIC_NOT_INDEXABLE", "docs"),
        ("mock-data.csv", "text/csv", rows.encode(), "PRIVATE", "docs"),
        ("mock-config.json", "application/json", json.dumps({"mock": True, "batch": BATCH}).encode(), "PRIVATE", "docs"),
        ("mock-notes.md", "text/markdown", b"# Mock notes\n\n- one\n- two\n", "PUBLIC_NOT_INDEXABLE", "docs"),
        ("mock-page.html", "text/html", b"<html><body><h1>Mock</h1></body></html>", "PUBLIC_NOT_INDEXABLE", "docs"),
        ("mock-contract.pdf", "application/pdf", _pdf("Mock contract - not a real document"), "PRIVATE", "docs"),
        ("mock-invoice.pdf", "application/pdf", _pdf("Mock invoice #0001"), "PRIVATE", "docs"),
        ("mock-logo.svg", "image/svg+xml", b'<svg xmlns="http://www.w3.org/2000/svg" width="64" height="64">'
                                           b'<circle cx="32" cy="32" r="28" fill="#1e78dc"/></svg>', "PUBLIC_NOT_INDEXABLE", "images"),
    ]
    for i, rgb in enumerate([(30, 120, 220), (220, 60, 60), (40, 170, 90), (240, 180, 20)]):
        files.append((f"mock-image-{i + 1}.png", "image/png", _png(rgb=rgb),
                      "PUBLIC_NOT_INDEXABLE" if i % 2 == 0 else "PRIVATE", "images"))
    return files


def _theme_files() -> dict[str, str]:
    base = "mock-seed-theme"
    page = """<!--
  templateType: page
  label: {label}
  isAvailableForNewContent: true
-->
<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <title>{{{{ content.html_title }}}}</title>
  {{{{ require_css(get_asset_url("../css/main.css")) }}}}
  {{{{ standard_header_includes }}}}
</head>
<body>
  <h1>{label}</h1>
  {{% dnd_area "main" label="Main" %}}
    {{% dnd_section %}}
      {{% dnd_module path="../modules/mock-card.module" %}}{{% end_dnd_module %}}
    {{% end_dnd_section %}}
  {{% end_dnd_area %}}
  {{{{ require_js(get_asset_url("../js/main.js")) }}}}
  {{{{ standard_footer_includes }}}}
</body>
</html>
"""
    return {
        f"{base}/css/main.css": "body { font-family: system-ui, sans-serif; margin: 2rem; }\n.mock-card { padding: 1rem; border: 1px solid #ccc; }\n",
        f"{base}/js/main.js": "console.log('mock-seed-theme loaded');\n",
        f"{base}/modules/mock-card.module/module.html": '<div class="mock-card"><h2>{{ module.title }}</h2><p>{{ module.text }}</p></div>\n',
        f"{base}/modules/mock-card.module/module.css": ".mock-card h2 { color: #1e78dc; }\n",
        f"{base}/modules/mock-card.module/module.js": "// mock card module\n",
        f"{base}/modules/mock-card.module/fields.json": json.dumps([
            {"name": "title", "label": "Title", "type": "text", "default": "Mock card"},
            {"name": "text", "label": "Text", "type": "text", "default": "Mock body text"}], indent=2),
        f"{base}/modules/mock-card.module/meta.json": json.dumps({
            "label": "Mock card", "css_assets": [], "external_js": [], "global": False, "help_text": "",
            "host_template_types": ["PAGE", "BLOG_POST", "BLOG_LISTING"], "js_assets": [], "other_assets": [],
            "smart_type": "NOT_SMART", "tags": [], "is_available_for_new_content": True}, indent=2),
        f"{base}/templates/home.html": page.format(label="Mock Home"),
        f"{base}/templates/about.html": page.format(label="Mock About"),
        f"{base}/fields.json": json.dumps([{"name": "brand_color", "label": "Brand color", "type": "color",
                                            "default": {"color": "#1e78dc", "opacity": 100}}], indent=2),
        f"{base}/theme.json": json.dumps({"label": "Mock Seed Theme", "preview_path": "./templates/home.html",
                                          "author": {"name": "Mock", "email": "mock@example.com"},
                                          "version": "1.0"}, indent=2),
    }


# ------------------------------------------------------------------ runner

SECTIONS = [
    ("files", "files"),                      # first: notes attach these files
    ("properties", "properties"),
    ("companies", "companies"),
    ("contacts", "contacts"),
    ("deals", "deals"),
    ("tickets", "tickets"),
    ("products", "products"),
    ("quotes", "quotes"),
    ("leads", "leads"),
    ("engagements", "engagements"),
    ("association_labels", "association_labels"),
    ("custom_object", "custom_object"),
    ("lists", "lists"),
    ("forms", "forms"),
    ("marketing_emails", "marketing_emails"),
    ("campaigns", "campaigns"),
    ("marketing_events", "marketing_events"),
    ("behavioral_events", "behavioral_events"),
    ("workflow", "workflow"),
    ("source_code", "source_code"),
    ("pages", "pages"),
    ("blog", "blog"),
    ("hubdb", "hubdb"),
    ("redirects", "redirects"),
    ("archived", "archived"),               # last: archives a few of the records made above
]


async def main() -> int:
    ap = argparse.ArgumentParser(prog="seed")
    ap.add_argument("--only", nargs="*", default=[])
    ap.add_argument("--skip", nargs="*", default=[])
    ap.add_argument("--scale", type=float, default=float(os.environ.get("SEED_SCALE", "1")))
    ap.add_argument("--list", action="store_true")
    args = ap.parse_args()
    if args.list:
        print("\n".join(s for s, _ in SECTIONS))
        return 0

    load_dotenv()
    if os.environ.get("SEED_API_KEY"):
        os.environ["HUBSPOT_API_KEY"] = os.environ["SEED_API_KEY"]
    os.environ["STORAGE"] = "local"
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)-7s %(name)s: %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    cfg = Config.from_env()
    client = HubSpotClient(cfg)
    try:
        details = await client.get("/account-info/v3/details")
        portal = int(details["portalId"])
        want = os.environ.get("SEED_PORTAL_ID")
        if not want or int(want) != portal:
            print(f"Refusing to seed: credential is for portal {portal}, SEED_PORTAL_ID={want!r}.")
            return 3
        log.info("Seeding portal %s (%s) batch=%s scale=%s", portal, details.get("accountType"), BATCH, args.scale)
        s = Seeder(client, portal, args.scale)
        for name, method in SECTIONS:
            if (args.only and name not in args.only) or name in args.skip:
                continue
            t0 = time.monotonic()
            try:
                msg = await getattr(s, method)()
                s.results.append((name, "ok", msg))
            except Forbidden as exc:
                s.results.append((name, "no access", _why(exc)))
            except NotFound as exc:
                s.results.append((name, "not available", exc.body[:160]))
            except HubSpotError as exc:
                s.results.append((name, f"error {exc.status}", exc.body[:200]))
            except Exception as exc:  # noqa: BLE001
                s.results.append((name, "error", f"{type(exc).__name__}: {exc}"[:200]))
            log.info("%-20s %-14s %s (%.1fs)", name, s.results[-1][1], s.results[-1][2], time.monotonic() - t0)

        out = Path(__file__).parent / "created" / f"{portal}-{BATCH}.json"
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps({"portal": portal, "batch": BATCH, "created": s.created,
                                   "results": s.results}, indent=1))
        print("\n=== Seed summary ===")
        for name, status, msg in s.results:
            print(f"{name:<20} {status:<14} {msg}")
        print(f"\nCreated ids saved to {out}")
        print(f"API calls: {client.stats()['calls']}")
        return 0
    finally:
        await client.close()


def _why(exc: Forbidden) -> str:
    try:
        body = json.loads(exc.body)
    except ValueError:
        return exc.body[:160]
    scopes = ((body.get("errors") or [{}])[0].get("context") or {}).get("requiredGranularScopes") or \
        (body.get("context") or {}).get("requiredGranularScopes")
    if scopes:
        return "missing scope: " + ", ".join(scopes)
    return (body.get("message") or exc.body)[:160]


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))

"""Make the mock tickets realistic: fill gaps on the existing ones and add varied new ones.

    python3 -m seed.tickets            # apply (safe to re-run)
    python3 -m seed.tickets --dry-run  # show what would change

What it does
  * Existing tickets: sets category (from the subject), source, a resolution on closed
    ones, a few URGENT priorities, and a real description where it is still the stub.
  * New tickets (skipped if a ticket with the same subject exists): every stage, category,
    priority and source; created over the last ~90 days, closed ones with a close date
    and resolution; linked to an existing contact and its company, some to a deal; many
    with a note, email and/or call on the timeline, and a task when still open.
  * A second ticket pipeline "[MOCK] Onboarding" (skipped if the plan doesn't allow it)
    with tickets for the won deals.
  * Owners: tickets are spread round-robin across all HubSpot owners (every 5th left
    unassigned), so adding users later and re-running with --reassign spreads them out.
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hubspot_export.config import load_dotenv
from seed.deals_tasks import Api, assoc, find_deal

NOW = datetime.now(timezone.utc).replace(microsecond=0)
T_CONTACT, T_COMPANY_PRIMARY, T_DEAL = 16, 26, 28
NOTE_T, EMAIL_T, CALL_T, TASK_T = 228, 224, 220, 230
NOTE_C, EMAIL_C, CALL_C, TASK_C = 202, 198, 194, 204  # engagement -> contact


def ts(days_ago: float, hour: int = 11) -> str:
    return (NOW - timedelta(days=days_ago)).replace(hour=hour, minute=0, second=0).isoformat().replace("+00:00", "Z")


CATEGORY_BY_SUBJECT = {"Billing question": "BILLING_ISSUE", "Bug report": "PRODUCT_ISSUE",
                       "Login issue": "PRODUCT_ISSUE", "Feature request": "FEATURE_REQUEST"}
RESOLUTION_BY_CATEGORY = {"BILLING_ISSUE": "REFUND_APPLIED", "PRODUCT_ISSUE": "ISSUE_FIXED",
                          "FEATURE_REQUEST": "FEATURE_REQUEST_TRACKED", "GENERAL_INQUIRY": "SENT_KNOWLEDGE_DOCUMENT_LINK"}
SOURCES = ["EMAIL", "CHAT", "PHONE", "FORM", "SMS"]
STUB_TEXT = {
    "Billing question": "Customer was charged twice for the November invoice and wants the duplicate refunded.",
    "Bug report": "Export to CSV fails with a timeout when the report has more than 10,000 rows.",
    "Login issue": "User can't log in after the SSO change; gets 'invalid redirect URI'.",
    "Feature request": "Customer asked for a dark mode and keyboard shortcuts in the inbox.",
}

# New support tickets:
# (subject, category, priority, source, stage label, created days ago, closed after N days or None,
#  description, deal name to link or None, timeline items)
NEW_TICKETS = [
    ("Invoice shows wrong VAT number", "BILLING_ISSUE", "MEDIUM", "EMAIL", "new", 1, None,
     "The VAT number on invoice INV-2291 belongs to the old entity.", "Acme Corp - Website redesign", ["email"]),
    ("Card declined on renewal", "BILLING_ISSUE", "URGENT", "PHONE", "waiting on us", 2, None,
     "Auto-renewal failed; customer's account goes read-only in 3 days.", "Soylent Foods - Annual license", ["call", "note"]),
    ("Request for annual billing", "BILLING_ISSUE", "LOW", "FORM", "waiting on contact", 9, None,
     "Wants to switch from monthly to annual billing; waiting for PO number.", None, ["email"]),
    ("Refund for unused seats", "BILLING_ISSUE", "MEDIUM", "EMAIL", "closed", 40, 3,
     "Asked for a pro-rated refund for 5 unused seats.", "Initech - Seat expansion", ["email", "note"]),
    ("Dashboard charts not loading", "PRODUCT_ISSUE", "HIGH", "CHAT", "waiting on us", 3, None,
     "Charts spin forever on Safari 18; fine in Chrome.", None, ["note"]),
    ("API returns 502 intermittently", "PRODUCT_ISSUE", "URGENT", "EMAIL", "new", 0, None,
     "Integration sees 502s on POST /orders about 5% of the time since this morning.", "Hooli - Data pipeline renewal", ["email"]),
    ("Password reset email never arrives", "PRODUCT_ISSUE", "HIGH", "CHAT", "waiting on contact", 6, None,
     "Reset emails don't arrive for @globex.example addresses; asked them to check spam filtering.",
     "Globex - Support desk migration", ["email", "note"]),
    ("Mobile app crashes on upload", "PRODUCT_ISSUE", "HIGH", "PHONE", "closed", 25, 4,
     "Android 15 app crashed when uploading photos over 10 MB.", None, ["call", "note"]),
    ("Duplicate contacts after import", "PRODUCT_ISSUE", "MEDIUM", "FORM", "closed", 60, 2,
     "CSV import created duplicates because the email column had trailing spaces.", None, ["note"]),
    ("Webhook retries flooding endpoint", "PRODUCT_ISSUE", "MEDIUM", "EMAIL", "waiting on us", 12, None,
     "Webhook retries every second instead of backing off.", "Stark Logistics - Fleet tracking add-on", ["email"]),
    ("SSO setup with Okta", "GENERAL_INQUIRY", "MEDIUM", "EMAIL", "waiting on contact", 4, None,
     "Needs the SAML metadata and help mapping groups.", "Wayne Enterprises - Security suite", ["email", "call"]),
    ("Data residency question", "GENERAL_INQUIRY", "LOW", "FORM", "closed", 33, 1,
     "Asked whether data can be hosted in the EU.", "Umbrella Health - Patient portal", ["email"]),
    ("How to export all reports", "GENERAL_INQUIRY", "LOW", "CHAT", "closed", 75, 1,
     "Wanted to export every saved report at once.", None, []),
    ("Training session for new hires", "GENERAL_INQUIRY", "LOW", "SMS", "new", 2, None,
     "Wants a 1-hour training for 6 new team members next week.", None, []),
    ("Audit log retention", "GENERAL_INQUIRY", "MEDIUM", "PHONE", "waiting on us", 8, None,
     "Compliance team asks how long audit logs are kept.", None, ["call"]),
    ("Add Slack notifications for deals", "FEATURE_REQUEST", "LOW", "FORM", "new", 5, None,
     "Wants a Slack message when a deal moves to Contract Sent.", None, []),
    ("Bulk edit for custom fields", "FEATURE_REQUEST", "MEDIUM", "EMAIL", "closed", 50, 6,
     "Asked to bulk edit custom fields; logged on the roadmap.", None, ["email"]),
    ("Custom fiscal year in reports", "FEATURE_REQUEST", "MEDIUM", "CHAT", "waiting on contact", 15, None,
     "Their fiscal year starts in April; asked which reports need it.", "Massive Dynamic - Upsell analytics", ["note"]),
    ("Two-factor via hardware keys", "FEATURE_REQUEST", "HIGH", "EMAIL", "waiting on us", 20, None,
     "Security team requires FIDO2 keys for admins.", "Wayne Enterprises - Security suite", ["email", "note"]),
    ("Cancel account - moving to competitor", "BILLING_ISSUE", "HIGH", "PHONE", "closed", 18, 2,
     "Customer cancelled; cited price. Retention offer declined.", "Oceanic Air - CRM replacement", ["call", "note"]),
    ("Slow search on large accounts", "PRODUCT_ISSUE", "MEDIUM", "CHAT", "closed", 85, 10,
     "Search took 8-10s on accounts with 1M+ records; fixed by index rebuild.", None, ["note"]),
    ("Pilot feedback and next steps", "GENERAL_INQUIRY", "LOW", "EMAIL", "closed", 16, 1,
     "Pilot ended; customer chose not to continue.", "Vandelay Industries - Pilot", ["email"]),
]

ONBOARDING_STAGES = [("Kickoff", False), ("Configuration", False), ("Training", False), ("Live", True)]
# Used when the plan allows only one ticket pipeline.
ONBOARDING_FALLBACK = {"Kickoff": "new", "Configuration": "waiting on us", "Training": "waiting on contact",
                       "Live": "closed"}
# (subject, stage, priority, created days ago, deal)
ONBOARDING_TICKETS = [
    ("Onboarding: Cyberdyne", "Configuration", "HIGH", 6, "Cyberdyne - Onboarding package"),
    ("Onboarding: Massive Dynamic analytics", "Live", "MEDIUM", 12, "Massive Dynamic - Upsell analytics"),
    ("Onboarding: Acme Corp website", "Kickoff", "MEDIUM", 0, "Acme Corp - Website redesign"),
]

OPEN_TASK = {
    "new": ("Triage and reply", "TODO", "HIGH", 1),
    "waiting on contact": ("Chase customer for details", "EMAIL", "MEDIUM", 2),
    "waiting on us": ("Investigate and send fix", "TODO", "HIGH", -1),  # overdue on purpose
}


class Seeder:
    def __init__(self, api: Api, dry: bool, reassign: bool):
        self.api, self.dry, self.reassign = api, dry, reassign
        self.created: dict[str, list] = {"tickets": [], "notes": [], "emails": [], "calls": [], "tasks": [],
                                         "pipelines": [], "updated_tickets": []}
        self.owners = [o["id"] for o in api.call("GET", "/crm/v3/owners", params={"limit": 100})["results"]]
        self.n = 0

    def next_owner(self) -> str | None:
        self.n += 1
        return None if self.n % 5 == 0 or not self.owners else self.owners[self.n % len(self.owners)]

    # ----------------------------------------------------------------- lookups
    def stage_map(self, pipeline_id: str) -> dict[str, str]:
        p = self.api.call("GET", f"/crm/v3/pipelines/tickets/{pipeline_id}")
        return {s["label"].lower(): s["id"] for s in p["stages"]}

    def ticket_by_subject(self, subject: str) -> str | None:
        r = self.api.call("POST", "/crm/v3/objects/tickets/search", json={
            "filterGroups": [{"filters": [{"propertyName": "subject", "operator": "EQ", "value": subject}]}], "limit": 1})
        return r["results"][0]["id"] if r.get("results") else None

    def deal_people(self, deal: str) -> tuple[str | None, str | None]:
        out = []
        for to in ("contacts", "companies"):
            r = self.api.call("GET", f"/crm/v4/objects/deals/{deal}/associations/{to}").get("results") or []
            out.append(str(r[0]["toObjectId"]) if r else None)
        return out[0], out[1]

    def contact_pool(self) -> list[tuple[str, str | None]]:
        r = self.api.call("GET", "/crm/v3/objects/contacts", params={"limit": 100, "associations": "companies",
                                                                      "properties": "firstname,lastname,email"})
        pool = []
        for c in r.get("results", []):
            comps = ((c.get("associations") or {}).get("companies") or {}).get("results") or []
            pool.append((c["id"], comps[0]["id"] if comps else None))
        return pool

    # ---------------------------------------------------------------- creating
    def engagement(self, kind: str, ticket: str, contact: str | None, subject: str, when: str, owner: str | None,
                   inbound: bool) -> None:
        if kind == "note":
            props = {"hs_note_body": f"<p>Internal note: {subject}. Reproduced and shared with the product team.</p>",
                     "hs_timestamp": when}
            obj, t1, t2 = "notes", NOTE_T, NOTE_C
        elif kind == "email":
            props = {"hs_email_subject": f"Re: {subject}", "hs_timestamp": when, "hs_email_status": "SENT",
                     "hs_email_direction": "INCOMING_EMAIL" if inbound else "EMAIL",
                     "hs_email_text": ("Hi team, following up on this - any update?" if inbound else
                                       "Thanks for reaching out. We're looking into this and will update you shortly.")}
            obj, t1, t2 = "emails", EMAIL_T, EMAIL_C
        else:
            props = {"hs_call_title": f"Call: {subject}", "hs_timestamp": when, "hs_call_status": "COMPLETED",
                     "hs_call_direction": "INBOUND" if inbound else "OUTBOUND", "hs_call_duration": "420000",
                     "hs_call_body": "Walked through the issue and agreed next steps."}
            obj, t1, t2 = "calls", CALL_T, CALL_C
        if owner:
            props["hubspot_owner_id"] = owner
        r = self.api.call("POST", f"/crm/v3/objects/{obj}", json={
            "properties": props, "associations": assoc(ticket, t1) + assoc(contact, t2)})
        self.created[obj].append(r["id"])

    def task(self, ticket: str, contact: str | None, spec: tuple, subject: str, owner: str | None) -> None:
        name, ttype, prio, due = spec
        props = {"hs_task_subject": f"{name}: {subject}", "hs_task_type": ttype, "hs_task_priority": prio,
                 "hs_task_status": "NOT_STARTED", "hs_timestamp": ts(-due, 10)}
        if owner:
            props["hubspot_owner_id"] = owner
        r = self.api.call("POST", "/crm/v3/objects/tasks", json={
            "properties": props, "associations": assoc(ticket, TASK_T) + assoc(contact, TASK_C)})
        self.created["tasks"].append(r["id"])

    def create_ticket(self, props: dict, contact: str | None, company: str | None, deal: str | None) -> str:
        r = self.api.call("POST", "/crm/v3/objects/tickets", json={
            "properties": props,
            "associations": assoc(contact, T_CONTACT) + assoc(company, T_COMPANY_PRIMARY) + assoc(deal, T_DEAL)})
        self.created["tickets"].append(r["id"])
        return r["id"]

    # ------------------------------------------------------------------- steps
    def enrich_existing(self) -> None:
        props = ["subject", "content", "hs_pipeline", "hs_pipeline_stage", "hs_ticket_category", "source_type",
                 "hs_resolution", "hs_ticket_priority", "hubspot_owner_id"]
        r = self.api.call("GET", "/crm/v3/objects/tickets", params={"limit": 100, "properties": ",".join(props)})
        updates = []
        for i, t in enumerate(x for x in r["results"] if x["properties"]["subject"].startswith("[MOCK] Ticket")):
            p = t["properties"]
            kind = p["subject"].split(": ", 1)[-1]
            cat = CATEGORY_BY_SUBJECT.get(kind, "GENERAL_INQUIRY")
            new = {}
            if not p.get("hs_ticket_category"):
                new["hs_ticket_category"] = cat
            if not p.get("source_type"):
                new["source_type"] = SOURCES[i % len(SOURCES)]
            if p.get("hs_pipeline_stage") == "4" and not p.get("hs_resolution"):
                new["hs_resolution"] = RESOLUTION_BY_CATEGORY[cat]
            first_pass = (p.get("content") or "").startswith("Customer reported an issue (mock data)")
            if first_pass:
                new["content"] = STUB_TEXT.get(kind, p["content"])
                if i % 7 == 0 and p.get("hs_pipeline_stage") != "4":
                    new["hs_ticket_priority"] = "URGENT"
            if self.reassign or first_pass:
                owner = self.next_owner()
                if owner != p.get("hubspot_owner_id"):
                    new["hubspot_owner_id"] = owner or ""
            if new:
                updates.append({"id": t["id"], "properties": new})
        print(f"existing tickets: {len(updates)} to update")
        if updates and not self.dry:
            for i in range(0, len(updates), 100):
                self.api.call("POST", "/crm/v3/objects/tickets/batch/update", json={"inputs": updates[i:i + 100]})
            self.created["updated_tickets"] += [u["id"] for u in updates]

    def add_support_tickets(self) -> None:
        stages = self.stage_map("0")
        pool = self.contact_pool()
        made = 0
        for i, (subject, cat, prio, source, stage, ago, closed_after, text, deal_name, items) in enumerate(NEW_TICKETS):
            if self.ticket_by_subject(subject):
                continue
            made += 1
            if self.dry:
                continue
            deal = find_deal(self.api, deal_name) if deal_name else None
            contact, company = self.deal_people(deal) if deal else pool[(i * 7) % len(pool)]
            owner = self.next_owner()
            props = {"subject": subject, "content": text, "hs_pipeline": "0", "hs_pipeline_stage": stages[stage],
                     "hs_ticket_category": cat, "hs_ticket_priority": prio, "source_type": source,
                     "createdate": ts(ago, 9)}
            if owner:
                props["hubspot_owner_id"] = owner
            if stage == "closed":
                props["closed_date"] = ts(ago - closed_after, 16)
                props["hs_resolution"] = RESOLUTION_BY_CATEGORY[cat]
            ticket = self.create_ticket(props, contact, company, deal)
            for j, kind in enumerate(items):
                self.engagement(kind, ticket, contact, subject, ts(max(ago - j, 0), 12 + j), owner, inbound=(j == 0))
            if stage in OPEN_TASK:
                self.task(ticket, contact, OPEN_TASK[stage], subject, owner)
        print(f"support tickets: {made} {'would be ' if self.dry else ''}created")

    def onboarding(self) -> None:
        if all(self.ticket_by_subject(t[0]) for t in ONBOARDING_TICKETS):
            print("onboarding tickets: all exist")
            return
        pipes = self.api.call("GET", "/crm/v3/pipelines/tickets")["results"]
        pipe = next((p for p in pipes if p["label"] == "[MOCK] Onboarding"), None)
        if not pipe:
            if self.dry:
                print("onboarding pipeline: would be created")
                return
            try:
                pipe = self.api.call("POST", "/crm/v3/pipelines/tickets", json={
                    "label": "[MOCK] Onboarding", "displayOrder": 1,
                    "stages": [{"label": l, "displayOrder": i, "metadata": {"ticketState": "CLOSED" if closed else "OPEN"}}
                               for i, (l, closed) in enumerate(ONBOARDING_STAGES)]})
            except SystemExit as exc:  # plan limit on ticket pipelines: use the Support pipeline
                print(f"onboarding pipeline: not created ({str(exc)[90:150]}); using the Support pipeline")
                pipe = None
            if pipe:
                self.created["pipelines"].append(pipe["id"])
        if pipe:
            pipe_id, stages = pipe["id"], {s["label"]: s["id"] for s in pipe["stages"]}
        else:
            support = self.stage_map("0")
            pipe_id, stages = "0", {l: support[ONBOARDING_FALLBACK[l]] for l, _ in ONBOARDING_STAGES}
        made = 0
        for subject, stage, prio, ago, deal_name in ONBOARDING_TICKETS:
            if self.ticket_by_subject(subject):
                continue
            made += 1
            if self.dry:
                continue
            deal = find_deal(self.api, deal_name)
            contact, company = self.deal_people(deal) if deal else (None, None)
            owner = self.next_owner()
            props = {"subject": subject, "content": f"Onboarding for {deal_name}.", "hs_pipeline": pipe_id,
                     "hs_pipeline_stage": stages[stage], "hs_ticket_category": "GENERAL_INQUIRY",
                     "hs_ticket_priority": prio, "source_type": "EMAIL", "createdate": ts(ago, 9)}
            if owner:
                props["hubspot_owner_id"] = owner
            if stage == "Live":
                props["closed_date"] = ts(max(ago - 5, 0), 15)
            ticket = self.create_ticket(props, contact, company, deal)
            self.engagement("call", ticket, contact, subject, ts(ago, 14), owner, inbound=False)
            if stage != "Live":
                self.task(ticket, contact, ("Book next onboarding session", "CALL", "MEDIUM", 3), subject, owner)
        print(f"onboarding tickets: {made} {'would be ' if self.dry else ''}created")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--reassign", action="store_true", help="re-spread existing tickets across all current owners")
    args = ap.parse_args()
    load_dotenv()
    token = os.environ.get("SEED_API_KEY") or os.environ.get("HUBSPOT_API_KEY")
    api = Api(token)
    portal = str(api.call("GET", "/account-info/v3/details").get("portalId"))
    if os.environ.get("SEED_PORTAL_ID") != portal:
        raise SystemExit(f"SEED_PORTAL_ID must be set to this token's portal ({portal}) to write mock data")
    s = Seeder(api, args.dry_run, args.reassign)
    print(f"owners available: {len(s.owners)}")
    s.enrich_existing()
    s.add_support_tickets()
    s.onboarding()
    if not args.dry_run:
        out = Path(__file__).parent / "created" / f"{portal}-tickets-{NOW.strftime('%Y%m%dT%H%M%SZ')}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(s.created, indent=1))
        print("created:", {k: len(v) for k, v in s.created.items()}, "ids in", out.name)


if __name__ == "__main__":
    main()

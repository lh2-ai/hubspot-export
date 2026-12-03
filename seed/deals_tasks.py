"""Create mock deals in every stage of the default Sales Pipeline, each with tasks, and
add a task to every ticket that has none.

    python3 -m seed.deals_tasks            # create (skips deals whose name already exists)
    python3 -m seed.deals_tasks --dry-run  # show what would be created

Deals and tasks are owned by the portal's owner (or SEED_OWNER_ID), so they appear on a
board filtered to "My deals". Each deal is linked to a contact and its company, and each
task is linked to the deal, contact and company. Created ids go to seed/created/.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

from hubspot_export.config import load_dotenv

# HubSpot-defined association type ids
DEAL_TO_CONTACT, DEAL_TO_COMPANY_PRIMARY = 3, 5
TASK_TO_CONTACT, TASK_TO_COMPANY, TASK_TO_DEAL, TASK_TO_TICKET = 204, 192, 216, 230

NOW = datetime.now(timezone.utc).replace(microsecond=0)


def at(days: int, hour: int = 10) -> str:
    return (NOW + timedelta(days=days)).replace(hour=hour, minute=0, second=0).isoformat().replace("+00:00", "Z")


# stage -> deals: (name, amount, close in N days, deal type, priority, tasks)
# task: (subject, type, priority, due in N days, completed?, body)
PLAN: dict[str, list[tuple]] = {
    "appointmentscheduled": [
        ("Northwind Traders - Analytics rollout", 18000, 60, "newbusiness", "medium", [
            ("Confirm discovery call agenda", "EMAIL", "MEDIUM", 1, False, "Send the agenda and attendee list."),
            ("Research Northwind's current BI stack", "TODO", "LOW", -1, True, "Notes in the company record."),
        ]),
    ],
    "qualifiedtobuy": [
        ("Globex - Support desk migration", 24500, 45, "newbusiness", "high", [
            ("Qualification call with IT lead", "CALL", "HIGH", 2, False, "Cover budget, timeline and decision process."),
            ("Send case study pack", "EMAIL", "MEDIUM", -2, True, "Sent the two SaaS migration case studies."),
        ]),
        ("Initech - Seat expansion", 9600, 30, "existingbusiness", "medium", [
            ("Pull current seat usage report", "TODO", "MEDIUM", 3, False, "Usage per team for the last 90 days."),
        ]),
    ],
    "presentationscheduled": [
        ("Umbrella Health - Patient portal", 52000, 40, "newbusiness", "high", [
            ("Prepare demo environment", "TODO", "HIGH", 1, False, "Load the healthcare sample data set."),
            ("Product demo with stakeholders", "CALL", "HIGH", 4, False, "Demo for the CTO and two team leads."),
        ]),
        ("Stark Logistics - Fleet tracking add-on", 15000, 35, "existingbusiness", "medium", [
            ("Send demo invite", "EMAIL", "MEDIUM", -1, True, "Invite accepted by all attendees."),
            ("Tailor deck to logistics use cases", "TODO", "MEDIUM", 2, False, ""),
        ]),
    ],
    "decisionmakerboughtin": [
        ("Wayne Enterprises - Security suite", 87000, 25, "newbusiness", "high", [
            ("Security questionnaire review", "TODO", "HIGH", 3, False, "Answer the vendor security questionnaire."),
            ("Call with CFO about pricing", "CALL", "HIGH", 5, False, "Discuss multi-year discount options."),
        ]),
        ("Hooli - Data pipeline renewal", 31000, 20, "existingbusiness", "medium", [
            ("Share renewal proposal draft", "EMAIL", "MEDIUM", 1, False, "Include the usage-based tier."),
        ]),
    ],
    "contractsent": [
        ("Acme Corp - Website redesign", 42000, 10, "newbusiness", "high", [
            ("Follow up on signed contract", "CALL", "HIGH", 2, False, "Check whether legal has any redlines."),
            ("Send contract via e-sign", "EMAIL", "HIGH", -1, True, "Contract sent to the procurement contact."),
        ]),
        ("Soylent Foods - Annual license", 12500, 7, "existingbusiness", "medium", [
            ("Answer legal redlines", "TODO", "HIGH", 1, False, "Two clauses on liability caps."),
        ]),
    ],
    "closedwon": [
        ("Cyberdyne - Onboarding package", 28000, -6, "newbusiness", "medium", [
            ("Schedule onboarding kickoff", "EMAIL", "HIGH", 3, False, "Hand over to the onboarding team."),
            ("Countersign contract", "TODO", "HIGH", -6, True, "Signed copy saved to the deal."),
        ]),
        ("Massive Dynamic - Upsell analytics", 16000, -12, "existingbusiness", "low", [
            ("Send thank-you and invoice", "EMAIL", "MEDIUM", -10, True, "Invoice sent from billing."),
        ]),
    ],
    "closedlost": [
        ("Oceanic Air - CRM replacement", 64000, -9, "newbusiness", "medium", [
            ("Log loss reason and feedback", "TODO", "MEDIUM", -8, True, "Lost on price to an incumbent."),
            ("Check back in next quarter", "CALL", "LOW", 90, False, "Their contract with the incumbent ends in Q2."),
        ]),
        ("Vandelay Industries - Pilot", 7000, -15, "newbusiness", "low", [
            ("Send loss survey", "EMAIL", "LOW", -14, True, ""),
        ]),
    ],
}
# A task for the deal the user created by hand, so its card shows an upcoming task too.
EXISTING_DEAL_TASKS = {"Deal1": [("Intro call to scope requirements", "CALL", "MEDIUM", 2, False,
                                  "Agree on scope and next steps.")]}


class Api:
    def __init__(self, token: str):
        self.c = httpx.Client(base_url="https://api.hubapi.com", headers={"Authorization": f"Bearer {token}"},
                              timeout=60)

    def call(self, method: str, path: str, **kw) -> dict:
        for attempt in range(6):
            try:
                r = self.c.request(method, path, **kw)
            except httpx.TransportError:  # dropped connection, timeout: retry
                time.sleep(min(2 ** attempt, 20))
                continue
            if r.status_code == 429 or r.status_code >= 500:
                time.sleep(min(2 ** attempt, 20))
                continue
            if r.status_code >= 400:
                raise SystemExit(f"{method} {path} -> {r.status_code}: {r.text[:500]}")
            return r.json() if r.content else {}
        raise SystemExit(f"{method} {path}: gave up after retries")


def find_deal(api: Api, name: str) -> str | None:
    r = api.call("POST", "/crm/v3/objects/deals/search", json={
        "filterGroups": [{"filters": [{"propertyName": "dealname", "operator": "EQ", "value": name}]}],
        "limit": 1})
    return r["results"][0]["id"] if r.get("results") else None


def contact_company_pairs(api: Api, n: int) -> list[tuple[str, str | None]]:
    r = api.call("GET", "/crm/v3/objects/contacts", params={"limit": 100, "associations": "companies"})
    pairs = []
    for c in r.get("results", []):
        comps = ((c.get("associations") or {}).get("companies") or {}).get("results") or []
        if comps:
            pairs.append((c["id"], comps[0]["id"]))
    if not pairs:
        pairs = [(c["id"], None) for c in r.get("results", [])]
    if not pairs:
        raise SystemExit("No contacts in the portal to link deals to; run python3 -m seed first.")
    return [pairs[i % len(pairs)] for i in range(n)]


def assoc(to_id: str | None, type_id: int) -> list[dict]:
    if not to_id:
        return []
    return [{"to": {"id": to_id}, "types": [{"associationCategory": "HUBSPOT_DEFINED", "associationTypeId": type_id}]}]


def create_task(api: Api, owner: str, task: tuple, deal: str | None, contact: str | None, company: str | None,
                ticket: str | None = None) -> str:
    subject, ttype, prio, due, done, body = task
    props = {"hs_task_subject": subject, "hs_task_body": body, "hs_task_type": ttype, "hs_task_priority": prio,
             "hs_timestamp": at(due), "hs_task_status": "COMPLETED" if done else "NOT_STARTED",
             "hubspot_owner_id": owner}
    r = api.call("POST", "/crm/v3/objects/tasks", json={
        "properties": props,
        "associations": assoc(deal, TASK_TO_DEAL) + assoc(contact, TASK_TO_CONTACT) + assoc(company, TASK_TO_COMPANY)
                        + assoc(ticket, TASK_TO_TICKET)})
    return r["id"]


def task_subjects(api: Api, obj: str, oid: str) -> set[str]:
    linked = api.call("GET", f"/crm/v4/objects/{obj}/{oid}/associations/tasks").get("results") or []
    if not linked:
        return set()
    r = api.call("POST", "/crm/v3/objects/tasks/batch/read", json={
        "properties": ["hs_task_subject"], "inputs": [{"id": str(x["toObjectId"])} for x in linked]})
    return {t["properties"].get("hs_task_subject") for t in r.get("results", [])}


# ticket stage label -> task (subject prefix, type, priority, due in N days, completed?, body)
TICKET_TASKS = {
    "new": ("Triage and reply", "TODO", "HIGH", 1, False, "Acknowledge the ticket and set its priority."),
    "waiting on contact": ("Chase customer for details", "EMAIL", "MEDIUM", 2, False,
                           "Ask for the screenshots and steps to reproduce."),
    "waiting on us": ("Investigate and send fix", "TODO", "HIGH", 1, False, "Reproduce, fix and reply."),
    "closed": ("Send satisfaction survey", "EMAIL", "LOW", -2, True, "CSAT survey sent after closing."),
}


def seed_ticket_tasks(api: Api, owner: str, dry_run: bool, created: dict) -> None:
    labels = {(p["id"], s["id"]): s["label"].lower() for p in api.call("GET", "/crm/v3/pipelines/tickets")["results"]
              for s in p["stages"]}
    tickets, after = [], None
    while True:
        params = {"limit": 100, "properties": "subject,hs_pipeline,hs_pipeline_stage"}
        if after:
            params["after"] = after
        r = api.call("GET", "/crm/v3/objects/tickets", params=params)
        tickets += r.get("results", [])
        after = ((r.get("paging") or {}).get("next") or {}).get("after")
        if not after:
            break
    if not tickets:
        return
    ids = [{"id": t["id"]} for t in tickets]
    has_task = {x["from"]["id"] for x in api.call("POST", "/crm/v4/associations/tickets/tasks/batch/read",
                                                  json={"inputs": ids}).get("results", []) if x.get("to")}
    contacts = {x["from"]["id"]: str(x["to"][0]["toObjectId"]) for x in api.call(
        "POST", "/crm/v4/associations/tickets/contacts/batch/read", json={"inputs": ids}).get("results", []) if x.get("to")}
    companies = {x["from"]["id"]: str(x["to"][0]["toObjectId"]) for x in api.call(
        "POST", "/crm/v4/associations/tickets/companies/batch/read", json={"inputs": ids}).get("results", []) if x.get("to")}
    added = 0
    for t in tickets:
        p = t["properties"]
        label = labels.get((p.get("hs_pipeline"), p.get("hs_pipeline_stage")), "")
        spec = TICKET_TASKS.get(label)
        if t["id"] in has_task or not spec:
            continue
        subject = f"{spec[0]}: {(p.get('subject') or '').replace('[MOCK] ', '')}"[:200]
        if dry_run:
            added += 1
            continue
        created["tasks"].append(create_task(api, owner, (subject, *spec[1:]), None, contacts.get(t["id"]),
                                            companies.get(t["id"]), ticket=t["id"]))
        added += 1
    verb = "would add" if dry_run else "added"
    print(f"tickets: {verb} {added} task(s); {len(has_task)} of {len(tickets)} tickets already had tasks")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    load_dotenv()
    token = os.environ.get("SEED_API_KEY") or os.environ.get("HUBSPOT_API_KEY")
    if not token:
        raise SystemExit("Set SEED_API_KEY (or API_KEY) in .env")
    api = Api(token)

    portal = str(api.call("GET", "/account-info/v3/details").get("portalId"))
    want = os.environ.get("SEED_PORTAL_ID")
    if not want or want != portal:
        raise SystemExit(f"SEED_PORTAL_ID must be set to this token's portal ({portal}) to write mock data")
    stages = {s["id"]: s["label"] for p in api.call("GET", "/crm/v3/pipelines/deals")["results"]
              if p["id"] == "default" for s in p["stages"]}
    missing = set(PLAN) - set(stages)
    if missing:
        raise SystemExit(f"Default pipeline has no stage(s) {sorted(missing)}; found {sorted(stages)}")
    owner = os.environ.get("SEED_OWNER_ID") or api.call("GET", "/crm/v3/owners", params={"limit": 1})["results"][0]["id"]

    deals = [(stage, d) for stage, ds in PLAN.items() for d in ds]
    pairs = contact_company_pairs(api, len(deals))
    created: dict[str, list] = {"deals": [], "tasks": [], "skipped": []}

    for (stage, (name, amount, close_in, dtype, prio, tasks)), (contact, company) in zip(deals, pairs):
        existing = find_deal(api, name)
        if existing:
            # An earlier run may have stopped between creating the deal and its tasks.
            have = task_subjects(api, "deals", existing)
            todo = [t for t in tasks if t[0] not in have]
            if not todo or args.dry_run:
                created["skipped"].append(name)
                print(f"skip   {stages[stage]:<26} {name} (already exists, {len(have)} task(s))")
                continue
            task_ids = [create_task(api, owner, t, existing, contact, company) for t in todo]
            created["tasks"] += task_ids
            print(f"tasks  {stages[stage]:<26} {name} (deal {existing}, added {len(task_ids)} missing task(s))")
            continue
        if args.dry_run:
            print(f"create {stages[stage]:<26} {name} + {len(tasks)} task(s)")
            continue
        props = {"dealname": name, "pipeline": "default", "dealstage": stage, "amount": str(amount),
                 "closedate": at(close_in), "dealtype": dtype, "hs_priority": prio, "hubspot_owner_id": owner,
                 "description": "[MOCK] created by seed.deals_tasks"}
        if stage == "closedlost":
            props["closed_lost_reason"] = "Chose a competitor on price"
        if stage == "closedwon":
            props["closed_won_reason"] = "Best fit for their workflow"
        deal = api.call("POST", "/crm/v3/objects/deals", json={
            "properties": props,
            "associations": assoc(contact, DEAL_TO_CONTACT) + assoc(company, DEAL_TO_COMPANY_PRIMARY)})["id"]
        task_ids = [create_task(api, owner, t, deal, contact, company) for t in tasks]
        created["deals"].append({"id": deal, "name": name, "stage": stage})
        created["tasks"] += task_ids
        print(f"create {stages[stage]:<26} {name} (deal {deal}, {len(task_ids)} task(s))")

    for name, tasks in EXISTING_DEAL_TASKS.items():
        deal = find_deal(api, name)
        if not deal:
            continue
        linked = api.call("GET", f"/crm/v4/objects/deals/{deal}/associations/tasks").get("results") or []
        if linked:
            print(f"skip   tasks for {name} (it already has {len(linked)})")
            continue
        if args.dry_run:
            print(f"create {len(tasks)} task(s) on existing deal {name}")
            continue
        contacts = api.call("GET", f"/crm/v4/objects/deals/{deal}/associations/contacts").get("results") or []
        comps = api.call("GET", f"/crm/v4/objects/deals/{deal}/associations/companies").get("results") or []
        cid = str(contacts[0]["toObjectId"]) if contacts else None
        coid = str(comps[0]["toObjectId"]) if comps else None
        ids = [create_task(api, owner, t, deal, cid, coid) for t in tasks]
        created["tasks"] += ids
        print(f"create {len(ids)} task(s) on existing deal {name} ({deal})")

    seed_ticket_tasks(api, owner, args.dry_run, created)

    if not args.dry_run:
        out = Path(__file__).parent / "created" / f"{portal}-deals-tasks-{NOW.strftime('%Y%m%dT%H%M%SZ')}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(created, indent=1))
        print(f"\n{len(created['deals'])} deals and {len(created['tasks'])} tasks created; ids in {out.name}")


if __name__ == "__main__":
    sys.exit(main())

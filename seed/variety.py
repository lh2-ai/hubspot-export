"""Add variety to the older mock deals and tasks so boards, filters and reports have data.

    python3 -m seed.variety            # apply (safe to re-run; only touches records once)
    python3 -m seed.variety --dry-run
    python3 -m seed.variety --reassign # after adding HubSpot users: spread owners again

Older "[MOCK] Deal N" deals (all in the Partner pipeline, no type/priority/owner/tasks):
  * every other one moves into the default Sales Pipeline, spread over its stages
  * deal type and priority filled in; won/lost deals get a close date in the past
  * owners spread round-robin across HubSpot owners (every 6th left unassigned)
  * every other deal gets 1-2 tasks with varied status, type, priority and due date
The first seed's 42 contact-only tasks get owners and a mix of statuses and priorities.
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

from hubspot_export.config import load_dotenv
from seed.deals_tasks import Api, assoc

NOW = datetime.now(timezone.utc).replace(microsecond=0)
TASK_TO_DEAL, TASK_TO_CONTACT = 216, 204
PARTNER_TO_SALES = {  # Partner stage label -> Sales Pipeline stages to rotate through
    "discovery": ["appointmentscheduled", "qualifiedtobuy", "presentationscheduled"],
    "proposal": ["decisionmakerboughtin", "contractsent"],
    "closed won": ["closedwon"],
    "closed lost": ["closedlost"],
}
TASK_VARIETY = [  # (subject, type, priority, status, due in N days)
    ("Follow up on proposal", "EMAIL", "HIGH", "NOT_STARTED", -3),        # overdue
    ("Call to confirm budget", "CALL", "MEDIUM", "IN_PROGRESS", 0),       # due today
    ("Prepare pricing options", "TODO", "MEDIUM", "WAITING", 2),
    ("Send updated quote", "EMAIL", "HIGH", "NOT_STARTED", 5),
    ("Quarterly check-in", "CALL", "LOW", "DEFERRED", 30),
    ("Log meeting notes", "TODO", "LOW", "COMPLETED", -7),
    ("Connect on LinkedIn with champion", "LINKED_IN_CONNECT", "LOW", "NOT_STARTED", 1),
    ("Review contract redlines", "TODO", "HIGH", "IN_PROGRESS", -1),      # overdue, in progress
]
CONTACT_TASK_MIX = [("NOT_STARTED", "HIGH"), ("IN_PROGRESS", "MEDIUM"), ("WAITING", "LOW"),
                    ("COMPLETED", "MEDIUM"), ("DEFERRED", "LOW"), ("NOT_STARTED", "MEDIUM")]


def at(days: int, hour: int = 10) -> str:
    return (NOW + timedelta(days=days)).replace(hour=hour, minute=0, second=0).isoformat().replace("+00:00", "Z")


def all_records(api: Api, obj: str, props: str) -> list[dict]:
    out, after = [], None
    while True:
        params = {"limit": 100, "properties": props}
        if after:
            params["after"] = after
        r = api.call("GET", f"/crm/v3/objects/{obj}", params=params)
        out += r.get("results", [])
        after = ((r.get("paging") or {}).get("next") or {}).get("after")
        if not after:
            return out


def links(api: Api, frm: str, to: str, ids: list[str]) -> dict[str, list[str]]:
    out: dict[str, list[str]] = {}
    for i in range(0, len(ids), 1000):
        r = api.call("POST", f"/crm/v4/associations/{frm}/{to}/batch/read",
                     json={"inputs": [{"id": x} for x in ids[i:i + 1000]]})
        for x in r.get("results", []):
            out[x["from"]["id"]] = [str(t["toObjectId"]) for t in x.get("to", [])]
    return out


def batch_update(api: Api, obj: str, updates: list[dict]) -> None:
    for i in range(0, len(updates), 100):
        api.call("POST", f"/crm/v3/objects/{obj}/batch/update", json={"inputs": updates[i:i + 100]})


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--reassign", action="store_true")
    args = ap.parse_args()
    load_dotenv()
    api = Api(os.environ.get("SEED_API_KEY") or os.environ.get("HUBSPOT_API_KEY"))
    portal = str(api.call("GET", "/account-info/v3/details").get("portalId"))
    if os.environ.get("SEED_PORTAL_ID") != portal:
        raise SystemExit(f"SEED_PORTAL_ID must be set to this token's portal ({portal}) to write mock data")
    owners = [o["id"] for o in api.call("GET", "/crm/v3/owners", params={"limit": 100})["results"]]
    print(f"owners available: {len(owners)}")

    def owner_for(i: int) -> str:
        return "" if i % 6 == 5 or not owners else owners[i % len(owners)]

    pipes = {p["id"]: p for p in api.call("GET", "/crm/v3/pipelines/deals")["results"]}
    partner = next(p for p in pipes.values() if p["label"] == "[MOCK] Partner pipeline")
    partner_label = {s["id"]: s["label"].lower() for s in partner["stages"]}
    created = {"deal_updates": [], "tasks": [], "task_updates": []}

    # ------------------------------------------------------------ older deals
    deals = [d for d in all_records(api, "deals", "dealname,pipeline,dealstage,closedate,dealtype,hs_priority,hubspot_owner_id")
             if d["properties"]["dealname"].startswith("[MOCK] Deal ")]
    deals.sort(key=lambda d: int(d["id"]))
    rotation: dict[str, int] = {}
    updates, task_plan = [], []
    for i, d in enumerate(deals):
        p = d["properties"]
        first_pass = not p.get("dealtype")
        new: dict[str, str] = {}
        if first_pass:
            new["dealtype"] = "newbusiness" if i % 3 else "existingbusiness"
            new["hs_priority"] = ["low", "medium", "high"][i % 3]
            label = partner_label.get(p.get("dealstage"), "")
            if i % 2 == 0 and p.get("pipeline") == partner["id"] and label in PARTNER_TO_SALES:
                options = PARTNER_TO_SALES[label]
                k = rotation.get(label, 0)
                rotation[label] = k + 1
                new["pipeline"], new["dealstage"] = "default", options[k % len(options)]
            if label in ("closed won", "closed lost") and (p.get("closedate") or "9999") > at(0):
                new["closedate"] = at(-(5 + (i * 7) % 80))
        if i % 2 == 1:
            task_plan.append((d, i))  # skipped later if the deal already has tasks
        if first_pass or args.reassign:
            owner = owner_for(i)
            if owner != (p.get("hubspot_owner_id") or ""):
                new["hubspot_owner_id"] = owner
        if new:
            updates.append({"id": d["id"], "properties": new})
    moved = sum(1 for u in updates if u["properties"].get("pipeline") == "default")
    print(f"older deals: {len(updates)} to update ({moved} move to the Sales Pipeline)")
    if not args.dry_run and updates:
        batch_update(api, "deals", updates)
        created["deal_updates"] = [u["id"] for u in updates]

    # ---------------------------------------------------- tasks on older deals
    if task_plan:
        ids = [d["id"] for d, _ in task_plan]
        have = links(api, "deals", "tasks", ids)
        contacts = links(api, "deals", "contacts", ids)
        owner_of = {u["id"]: u["properties"].get("hubspot_owner_id") for u in updates}
        inputs = []
        todo = [(d, i) for d, i in task_plan if not have.get(d["id"])]
        if args.dry_run:
            print(f"tasks on older deals: {len(todo)} deals would get tasks")
            todo = []
        for d, i in todo:
            owner = owner_of.get(d["id"], d["properties"].get("hubspot_owner_id")) or ""
            contact = (contacts.get(d["id"]) or [None])[0]
            for j in range(1 + i % 2):
                subj, ttype, prio, status, due = TASK_VARIETY[(i + j * 3) % len(TASK_VARIETY)]
                props = {"hs_task_subject": f"{subj} - {d['properties']['dealname'].split(' - ')[-1]}",
                         "hs_task_type": ttype, "hs_task_priority": prio, "hs_task_status": status,
                         "hs_timestamp": at(due)}
                if owner:
                    props["hubspot_owner_id"] = owner
                inputs.append({"properties": props,
                               "associations": assoc(d["id"], TASK_TO_DEAL) + assoc(contact, TASK_TO_CONTACT)})
        for k in range(0, len(inputs), 100):
            r = api.call("POST", "/crm/v3/objects/tasks/batch/create", json={"inputs": inputs[k:k + 100]})
            created["tasks"] += [t["id"] for t in r.get("results", [])]
        if not args.dry_run:
            print(f"tasks on older deals: {len(created['tasks'])} created on {len(todo)} deals")

    # --------------------------------------------- the first seed's contact tasks
    tasks = all_records(api, "tasks", "hs_task_subject,hs_task_status,hs_task_priority,hubspot_owner_id")
    deal_linked = links(api, "tasks", "deals", [t["id"] for t in tasks])
    ticket_linked = links(api, "tasks", "tickets", [t["id"] for t in tasks])
    loose = [t for t in tasks if not deal_linked.get(t["id"]) and not ticket_linked.get(t["id"])]
    loose.sort(key=lambda t: int(t["id"]))
    tupd = []
    for i, t in enumerate(loose):
        p = t["properties"]
        new = {}
        if not p.get("hubspot_owner_id") or args.reassign:
            owner = owner_for(i)
            if owner != (p.get("hubspot_owner_id") or ""):
                new["hubspot_owner_id"] = owner
            if not p.get("hubspot_owner_id"):  # first pass: vary status and priority too
                status, prio = CONTACT_TASK_MIX[i % len(CONTACT_TASK_MIX)]
                if (p.get("hs_task_status"), p.get("hs_task_priority")) != (status, prio):
                    new["hs_task_status"], new["hs_task_priority"] = status, prio
        if new:
            tupd.append({"id": t["id"], "properties": new})
    print(f"contact-only tasks: {len(tupd)} of {len(loose)} to update")
    if tupd and not args.dry_run:
        batch_update(api, "tasks", tupd)
        created["task_updates"] = [u["id"] for u in tupd]

    if not args.dry_run:
        out = Path(__file__).parent / "created" / f"{portal}-variety-{NOW.strftime('%Y%m%dT%H%M%SZ')}.json"
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(created, indent=1))
        print("done:", {k: len(v) for k, v in created.items()}, "ids in", out.name)


if __name__ == "__main__":
    main()

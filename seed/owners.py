"""Spread ownership across all HubSpot owners and keep related records consistent.

    python3 -m seed.owners [--dry-run]

Run after seed.tickets --reassign and seed.variety --reassign (or on its own):
  * the seed.deals_tasks deals: in each stage the first deal stays with the portal's first
    owner (so "My deals" still shows every stage); later deals rotate through the others
  * contacts, companies and tickets: owners rotated, every 6th left unassigned
  * every task, note, email and call linked to a deal or ticket takes that record's owner
    (records with no owner leave their activities as they are)
"""
from __future__ import annotations

import argparse
import os
from collections import defaultdict

from hubspot_export.config import load_dotenv
from seed.deals_tasks import PLAN, Api, find_deal
from seed.variety import all_records, batch_update, links


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    load_dotenv()
    api = Api(os.environ.get("SEED_API_KEY") or os.environ.get("HUBSPOT_API_KEY"))
    portal = str(api.call("GET", "/account-info/v3/details").get("portalId"))
    if os.environ.get("SEED_PORTAL_ID") != portal:
        raise SystemExit(f"SEED_PORTAL_ID must be set to this token's portal ({portal}) to write mock data")
    owners = [o["id"] for o in api.call("GET", "/crm/v3/owners", params={"limit": 100})["results"]]
    print(f"owners: {len(owners)}")
    if len(owners) < 2:
        raise SystemExit("Only one owner; create users first (python3 -m seed.users)")

    def apply(obj: str, updates: list[dict], what: str) -> None:
        print(f"{what}: {len(updates)} to update")
        if updates and not args.dry_run:
            batch_update(api, obj, updates)

    # 1. seed.deals_tasks deals: first per stage stays with owner 0, the rest rotate
    ups = []
    for stage, deals in PLAN.items():
        for j, d in enumerate(deals):
            did = find_deal(api, d[0])
            if not did:
                continue
            want = owners[0] if j == 0 else owners[1 + (j - 1) % (len(owners) - 1)]
            cur = api.call("GET", f"/crm/v3/objects/deals/{did}", params={"properties": "hubspot_owner_id"})
            if cur["properties"].get("hubspot_owner_id") != want:
                ups.append({"id": did, "properties": {"hubspot_owner_id": want}})
    apply("deals", ups, "newer deals")

    # 2. contacts, companies and all tickets
    for obj in ("contacts", "companies", "tickets"):
        recs = sorted(all_records(api, obj, "hubspot_owner_id"), key=lambda r: int(r["id"]))
        ups = []
        for i, r in enumerate(recs):
            want = "" if i % 6 == 5 else owners[i % len(owners)]
            if (r["properties"].get("hubspot_owner_id") or "") != want:
                ups.append({"id": r["id"], "properties": {"hubspot_owner_id": want}})
        apply(obj, ups, obj)

    # 3. activities follow their deal or ticket
    owner_of: dict[tuple[str, str], str] = {}
    for obj in ("deals", "tickets"):
        for r in all_records(api, obj, "hubspot_owner_id"):
            if r["properties"].get("hubspot_owner_id"):
                owner_of[(obj, r["id"])] = r["properties"]["hubspot_owner_id"]
    for act in ("tasks", "notes", "emails", "calls"):
        recs = all_records(api, act, "hubspot_owner_id")
        ids = [r["id"] for r in recs]
        parent: dict[str, str] = {}
        for obj in ("tickets", "deals"):  # deal wins when linked to both
            for aid, targets in links(api, act, obj, ids).items():
                for t in targets:
                    if (obj, t) in owner_of:
                        parent[aid] = owner_of[(obj, t)]
                        break
        ups = [{"id": r["id"], "properties": {"hubspot_owner_id": parent[r["id"]]}} for r in recs
               if r["id"] in parent and r["properties"].get("hubspot_owner_id") != parent[r["id"]]]
        apply(act, ups, f"{act} on deals/tickets")


if __name__ == "__main__":
    main()

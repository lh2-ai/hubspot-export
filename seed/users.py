"""Create the 4 mock users (example.com, no welcome email) so records can have several owners.

    python3 -m seed.users

Needs settings.users.write on the Service Key. Users who already exist are skipped.
"""
from __future__ import annotations

import os
import time

import httpx

from hubspot_export.config import load_dotenv

PEOPLE = [("Priya", "Sharma"), ("Arjun", "Mehta"), ("Sara", "Khan"), ("Dev", "Patel")]


def main() -> None:
    load_dotenv()
    c = httpx.Client(base_url="https://api.hubapi.com", timeout=60,
                     headers={"Authorization": f"Bearer {os.environ.get('SEED_API_KEY') or os.environ['API_KEY']}"})
    portal = str(c.get("/account-info/v3/details").json()["portalId"])
    if os.environ.get("SEED_PORTAL_ID") != portal:
        raise SystemExit(f"SEED_PORTAL_ID must be set to this token's portal ({portal}) to write mock data")
    existing = {u["email"] for u in c.get("/settings/v3/users", params={"limit": 100}).json()["results"]}
    for first, last in PEOPLE:
        email = f"{first.lower()}.{last.lower()}@example.com"
        if email in existing:
            print("exists ", email)
            continue
        r = c.post("/settings/v3/users", json={"email": email, "firstName": first, "lastName": last,
                                               "sendWelcomeEmail": False})
        if r.status_code == 400 and "No seat available" in r.text:
            print(f"stopped at {email}: no free seat left on this HubSpot plan (add seats to create more users)")
            break
        if r.status_code >= 400:
            need = (r.json().get("errors") or [{}])[0].get("context", {}).get("requiredGranularScopes")
            raise SystemExit(f"could not create {email}: {r.status_code} "
                             f"{'missing scope ' + ' or '.join(need) if need else r.text[:200]}")
        print("created", email)
    for _ in range(12):  # owners appear a few seconds after users
        owners = c.get("/crm/v3/owners", params={"limit": 100}).json()["results"]
        users = c.get("/settings/v3/users", params={"limit": 100}).json()["results"]
        if len(owners) >= len(users):
            break
        time.sleep(5)
    print("owners:", ", ".join(f"{o.get('firstName')} {o.get('lastName')}" for o in owners))


if __name__ == "__main__":
    main()

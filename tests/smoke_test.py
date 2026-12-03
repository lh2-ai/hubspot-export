"""Offline end-to-end test: fake HubSpot API (httpx.MockTransport) + local storage.

Checks: every area runs, 429/500 are retried, a crash mid-export is resumed from the
checkpoint on the next run without duplicate or missing records.

    python -m tests.smoke_test
"""
from __future__ import annotations

import asyncio
import gzip
import json
import os
import shutil
import sys
import tempfile
from pathlib import Path

import httpx

N_CONTACTS = 1234
N_COMPANIES = 260
N_NOTES = 150
N_FILES = 230
FILE_SIZE = 64
N_THREADS = 30
N_EMAIL_EVENTS = 2500
N_COMMENTS = 250

state = {"fail_contacts_after_lists": None, "list_calls": 0, "sent_429": False, "sent_500": False}


def page(items: list, req: httpx.Request, key: str = "results", default_limit: int = 100) -> dict:
    limit = int(req.url.params.get("limit", default_limit))
    after = int(req.url.params.get("after", 0) or 0)
    chunk = items[after:after + limit]
    out = {key: chunk}
    if after + limit < len(items):
        out["paging"] = {"next": {"after": str(after + limit)}}
    return out


def handler(req: httpx.Request) -> httpx.Response:
    path = req.url.path
    p = req.url.params
    j = lambda data, status=200, headers=None: httpx.Response(status, json=data, headers=headers or {
        "X-HubSpot-RateLimit-Remaining": "150", "X-HubSpot-RateLimit-Daily-Remaining": "500000"})

    if req.url.host == "cdn.example.com":
        # Like the real CDN: signed URLs serve the original file; the public URL can
        # serve something else (a re-compressed image, or an HTML page).
        if path.startswith("/signed/"):
            return httpx.Response(200, content=f"original {path}".encode().ljust(FILE_SIZE, b"."))
        return httpx.Response(200, content=b"<!DOCTYPE html><html>not the file</html>")

    # Rejected key: at startup ("bad-token"), or revoked part-way through a run
    unauthorized = j({"status": "error", "category": "INVALID_AUTHENTICATION",
                      "message": "Authentication credentials not found."}, 401)
    if req.headers.get("authorization") == "Bearer bad-token":
        return unauthorized
    if state.get("revoke_after") is not None:
        state["api_calls"] = state.get("api_calls", 0) + 1
        if state["api_calls"] > state["revoke_after"]:
            return unauthorized

    if path == "/account-info/v3/details":
        return j({"portalId": 123, "timeZone": "US/Eastern"})
    # Malformed response (no "results") on the first campaigns call only
    if path == "/marketing/v3/campaigns" and not state.get("sent_malformed"):
        state["sent_malformed"] = True
        return j({"data": []})

    # Inject one 429 and one 500 to exercise retry paths
    if path == "/crm/v3/objects/companies" and not state["sent_429"]:
        state["sent_429"] = True
        return httpx.Response(429, json={"policyName": "TEN_SECONDLY_ROLLING"}, headers={"Retry-After": "1"})
    if path == "/crm/v3/objects/notes" and not state["sent_500"]:
        state["sent_500"] = True
        return httpx.Response(502, text="bad gateway")

    if path == "/crm/v3/schemas":
        return j({"results": [{"objectTypeId": "2-999", "name": "pets", "fullyQualifiedName": "p_pets"}]})

    objects = {"contacts": N_CONTACTS, "companies": N_COMPANIES, "notes": N_NOTES, "2-999": 5}
    if path.startswith("/crm/v3/properties/"):
        t = path.split("/")[4]
        if t not in objects:
            return j({"message": "Unable to infer object type"}, 400)
        if path.endswith("/groups"):
            return j({"results": [{"name": "info"}]})
        props = ["firstname", "email", "hs_attachment_ids"] if t == "notes" else ["name", "email"]
        return j({"results": [{"name": n} for n in props]})
    if path.startswith("/crm/v3/pipelines/"):
        return j({"message": "nope"}, 404)

    if path.startswith("/crm/v3/objects/") and path.endswith("/search"):
        t = path.split("/")[4]
        # custom object: HubSpot says 6, list returns 5 -> count mismatch expected
        return j({"total": 6 if t == "2-999" else objects.get(t, 0), "results": []})
    if path.startswith("/crm/v3/objects/"):
        parts = path.split("/")
        t = parts[4]
        n = objects.get(t, 0)
        archived = p.get("archived") == "true"
        if archived:
            n = 3 if t == "contacts" else 0
        if path.endswith("/batch/read"):
            body = json.loads(req.content)
            res = []
            for i in body["inputs"]:
                props = {k: f"{k}-{i['id']}" for k in body["properties"]}
                if t == "notes":
                    props["hs_attachment_ids"] = f"{9000 + int(i['id']) % 3}"
                res.append({"id": i["id"], "properties": props, "archived": archived})
            return j({"status": "COMPLETE", "results": res})
        if t == "contacts" and not archived:
            state["list_calls"] += 1
            if state["fail_contacts_after_lists"] and state["list_calls"] > state["fail_contacts_after_lists"]:
                state["fail_contacts_after_lists"] = None
                return httpx.Response(400, json={"message": "simulated hard failure"})
        ids = [{"id": str(i + (100000 if archived else 1))} for i in range(n)]
        return j(page(ids, req))

    if "/labels" in path and ("/crm/associations/v4/" in path):
        a, b = path.split("/")[4], path.split("/")[5]
        if {a, b} <= {"contacts", "companies", "notes"}:
            return j({"results": [{"category": "HUBSPOT_DEFINED", "typeId": 1, "label": None}]})
        return j({"results": []})
    if path.startswith("/crm/v4/associations/") and path.endswith("/batch/read"):
        body = json.loads(req.content)
        res = []
        for i in body["inputs"]:
            iid = int(i["id"])
            if iid % 2:
                res.append({"from": {"id": i["id"]}, "to": [{"toObjectId": iid % 50 + 1,
                                                              "associationTypes": [{"typeId": 1}]}]})
        return j({"status": "COMPLETE", "results": res})

    if path == "/crm/v3/owners":
        return j(page([{"id": str(i)} for i in range(7)], req))

    # Files
    if path == "/files/v3/files/search":
        lo, hi = p.get("createdAtGte"), p.get("createdAtLte")
        files = [{"id": str(i), "name": f"file {i}", "extension": "txt", "access": "PRIVATE" if i % 2 else "PUBLIC_INDEXABLE",
                  "url": f"https://cdn.example.com/f/{i}.txt", "size": FILE_SIZE, "createdAt": "2024-03-05T00:00:00.000Z"}
                 for i in range(N_FILES)]
        files = [f for f in files if lo <= f["createdAt"] <= hi]
        if p.get("after") == "9999":
            return j({"results": []})
        return j(page(files, req))
    if path.startswith("/files/v3/files/") and path.endswith("/signed-url"):
        fid = path.split("/")[4]
        return j({"url": f"https://cdn.example.com/signed/{fid}?sig=abc"})
    if path.startswith("/files/v3/files/"):
        fid = path.split("/")[4]
        return j({"id": fid, "name": f"attach {fid}", "extension": "pdf", "access": "HIDDEN_PRIVATE",
                  "size": FILE_SIZE})
    if path == "/files/v3/folders/search":
        return j({"results": [{"id": "1", "name": "root"}]})

    # Conversations
    if path == "/conversations/v3/conversations/threads":
        if p.get("archived") == "true":  # HubSpot's real behaviour: empty page, same cursor forever
            return j({"results": [], "paging": {"next": {"after": "MA=="}}})
        return j(page([{"id": str(i)} for i in range(N_THREADS)], req))
    if path.startswith("/conversations/v3/conversations/threads/"):
        tid = path.split("/")[5]
        return j(page([{"id": f"{tid}-m{k}", "text": "hi"} for k in range(3)], req))
    if path.startswith("/conversations/v3/conversations/"):
        return j({"results": [{"id": "1"}]})

    # CMS source code
    if path.startswith("/cms/v3/source-code/published/metadata"):
        sub = path[len("/cms/v3/source-code/published/metadata"):].strip("/")
        if sub == "":
            return j({"message": "not found"}, 404)
        tree = {"@root": ["my-theme"], "my-theme": ["templates", "theme.json"], "my-theme/templates": ["home.html"]}
        if sub in tree:
            return j({"id": sub, "folder": True, "children": tree[sub]})
        return j({"id": sub, "folder": False})
    if path.startswith("/cms/v3/source-code/published/content/"):
        return httpx.Response(200, content=b"<html>" + path.encode() + b"</html>")
    if path.startswith("/cms/v3/source-code/draft/"):
        return j({"message": "not found"}, 404)

    if path == "/crm/v3/lists/search":
        body = json.loads(req.content)
        lists = [{"listId": str(i), "name": f"list {i}"} for i in range(3)]
        return j({"lists": lists[body["offset"]:body["offset"] + body["count"]], "hasMore": False, "offset": 3})
    if path.startswith("/crm/v3/lists/") and path.endswith("/memberships"):
        resp = page([{"recordId": str(i)} for i in range(260)], req)
        resp["total"] = 261 if path.split("/")[4] == "2" else 260  # list 2 -> mismatch expected
        return j(resp)
    if path == "/marketing/v3/forms":
        if p.get("archived") == "true":
            return j({"results": []})
        return j(page([{"id": "f1"}, {"id": "f2"}], req))
    if path.startswith("/form-integrations/v1/submissions/forms/"):
        return j(page([{"conversionId": str(i)} for i in range(120)], req))
    if path == "/automation/v4/flows":
        return j(page([{"id": str(i)} for i in range(4)], req))
    if path.startswith("/automation/v4/flows/"):
        return j({"id": path.split("/")[-1], "actions": []})
    if path == "/marketing/v3/marketing-events":
        return j({"message": "moved"}, 404)
    if path == "/marketing/marketing-events/v3":
        return j(page([{"objectId": "e1"}], req))
    if path == "/events/v3/events/event-types":
        return j({"eventTypes": ["e_visited_page", "pe123_signup", "e_forbidden"]})
    if path == "/events/v3/events/":
        if p.get("eventType") == "e_forbidden":
            return j({"message": "no access"}, 403)
        return j(page([{"id": f"{p.get('eventType')}-{i}"} for i in range(250)], req))
    if path == "/cms/v3/hubdb/tables":
        return j({"status": "error", "message": "This app hasn't been granted all required scopes",
                  "errors": [{"message": "One or more of the following scopes are required.",
                              "context": {"requiredGranularScopes": ["hubdb.tables.read", "hubdb.rows.read"]}}]},
                 403)

    # Legacy email events: token paging ({hasMore, offset: next token})
    if path == "/email/public/v1/events":
        start = int(p.get("offset", "0") or 0)
        lim = int(p.get("limit", "100"))
        evs = [{"id": f"ev{i}", "type": "OPEN"} for i in range(start, min(start + lim, N_EMAIL_EVENTS))]
        more = start + lim < N_EMAIL_EVENTS
        return j({"events": evs, "hasMore": more, "offset": str(start + lim) if more else "end"})
    if path == "/email/public/v1/campaigns/by-id":
        return j({"campaigns": [{"id": 11}, {"id": 12}], "hasMore": False, "offset": "x"})
    # COS v2 style: {objects, total, offset: this page's offset}
    if path in ("/comments/v3/comments", "/content/api/v4/custom_widgets"):
        n = N_COMMENTS if path.startswith("/comments") else 2
        off, lim = int(p.get("offset", "0")), int(p.get("limit", "20"))
        return j({"objects": [{"id": i} for i in range(off, min(off + lim, n))], "total": n, "offset": off, "limit": lim})
    # Marketing emails (one A/B test), drafts (one email has none), A/B variant
    if path == "/marketing/v3/emails":
        if p.get("archived") == "true":
            return j({"results": []})
        return j(page([{"id": "m1", "isAb": False}, {"id": "m2", "isAb": True}, {"id": "m3", "isAb": False}], req))
    if path.startswith("/marketing/v3/emails/") and path.endswith("/draft"):
        if "/m3/" in path:
            return j({"message": "no draft"}, 404)
        return j({"id": path.split("/")[4], "content": {}})
    if path.endswith("/ab-test/get-variation"):
        return j({"id": "m2-b"})
    # Subscription status: batch API not on the plan -> one call per contact
    if path == "/communication-preferences/v4/statuses/batch/read":
        return j({"status": "error", "message": "This app hasn't been granted all required scopes",
                  "errors": [{"context": {"requiredGranularScopes": ["communication_preferences.statuses.batch.read"]}}]},
                 403)
    if path.startswith("/communication-preferences/v3/status/email/"):
        return j({"recipient": path.rsplit("/", 1)[1], "subscriptionStatuses": []})
    # Not offered to Service Keys at all
    if path.startswith("/crm/object-tags/"):
        return j({"status": "error", "message": "The scope needed for this API call isn't available for public use."},
                 403)
    # Like HubSpot: the CMS pages API ignores archived=true and returns live pages too
    if path == "/cms/v3/pages/site-pages":
        return j(page([{"id": "p1", "archivedAt": "1970-01-01T00:00:00Z"}, {"id": "p2", "archivedAt": "1970-01-01T00:00:00Z"},
                       {"id": "p3", "archivedAt": "2025-05-01T10:00:00Z", "archivedInDashboard": True}], req))
    if path.startswith("/cms/v3/pages/site-pages/") and path.endswith("/revisions"):
        resp = page([{"id": f"r{i}"} for i in range(30)], req)
        resp["total"] = 30
        return j(resp)
    if path == "/automation/v3/workflows":
        return j({"workflows": [{"id": 1}, {"id": 2}]})

    # Everything else: empty list
    return j({"results": []})


def read_parts(root: Path, rel: str) -> list[dict]:
    out = []
    for f in sorted((root / rel).glob("part-*.jsonl.gz")):
        out += [json.loads(line) for line in gzip.decompress(f.read_bytes()).decode().splitlines()]
    return out


async def run_once(args: list[str]) -> int:
    from hubspot_export import __main__ as cli
    from hubspot_export import http as hs_http

    orig_init = hs_http.HubSpotClient.__init__

    def patched_init(self, cfg):
        orig_init(self, cfg)
        transport = httpx.MockTransport(handler)
        self.client = httpx.AsyncClient(base_url=self.base, transport=transport, headers=self.client.headers)
        self.download_client = httpx.AsyncClient(transport=transport)

    hs_http.HubSpotClient.__init__ = patched_init
    sys.argv = ["hubspot_export", *args]
    try:
        return await cli.main()
    finally:
        hs_http.HubSpotClient.__init__ = orig_init


def main() -> None:
    tmp = Path(tempfile.mkdtemp(prefix="hs-smoke-"))
    os.environ.update({
        "HUBSPOT_API_KEY": "test-token", "ENV_FILE": "/nonexistent", "STORAGE": "local", "LOCAL_OUTPUT_DIR": str(tmp / "out"),
        "LOG_DIR": str(tmp / "logs"), "RUN_ID": "smoke", "RECORDS_PER_PART": "500",
        "HUBSPOT_REQUESTS_PER_10S": "100000", "FILES_START_YEAR": "2024", "LOG_LEVEL": "INFO",
        "CRM_OBJECT_TYPES": "contacts,companies,notes,custom_pets",
    })
    root = tmp / "out" / "hubspot-export" / "smoke"

    def log_text() -> str:
        return "".join(p.read_text() for p in sorted((tmp / "logs").glob("*.log")))

    # Run 0: HubSpot rejects the key at startup -> fatal, exit 2, nothing marked skipped
    os.environ["HUBSPOT_API_KEY"] = "bad-token"
    rc0 = asyncio.run(run_once(["run"]))
    os.environ["HUBSPOT_API_KEY"] = "test-token"
    print(f"\nrun 0 (bad key) exit={rc0}")
    assert rc0 == 2, rc0
    assert "FATAL: HubSpot rejected the API key (401)" in log_text()
    assert not list((root / "_state").glob("crm.*.json")), "no step may run with a rejected key"

    # Run 1: contacts fails hard after 7 list pages (i.e. after part 0 is checkpointed);
    # campaigns gets a response without "results" -> must fail, not export 0 records
    state["fail_contacts_after_lists"] = 7
    rc1 = asyncio.run(run_once(["run"]))
    st = json.loads((root / "_state" / "crm.contacts.json").read_text())
    print(f"run 1 exit={rc1}; crm.contacts status={st['status']} next_part={st.get('next_part')} records={st.get('records')}")
    assert rc1 == 1 and st["status"] == "failed" and st["next_part"] == 1, st
    camp = json.loads((root / "_state" / "marketing.campaigns.json").read_text())
    assert camp["status"] == "failed" and "expected a 'results' list" in camp["error"], camp

    # Run B: key revoked part-way through -> every step stops, exit 2, nothing marked skipped
    state["revoke_after"], state["api_calls"] = 15, 0
    rcb = asyncio.run(run_once(["run"]))
    state["revoke_after"] = None
    sts = {p.stem: json.loads(p.read_text()) for p in (root / "_state").glob("*.json") if not p.stem.startswith("_")}
    print(f"run B (key revoked mid-run) exit={rcb}")
    assert rcb == 2, rcb
    assert any("rejected the API key" in str(v.get("error")) for v in sts.values())
    assert not any("401" in str(v.get("reason")) for v in sts.values() if v["status"].startswith("skipped"))
    assert "FINISHED WITH A FATAL ERROR" in log_text()

    # Run 2: resumes only what's not done
    rc2 = asyncio.run(run_once(["run"]))
    print(f"run 2 exit={rc2}")
    asyncio.run(run_once(["status"]))

    contacts = read_parts(root, "crm/objects/contacts/records")
    ids = [c["id"] for c in contacts]
    assert len(ids) == N_CONTACTS == len(set(ids)), (len(ids), len(set(ids)))
    assert contacts[0]["properties"]["email"] == "email-1"
    assert len(read_parts(root, "crm/objects/contacts/archived")) == 3
    assert len(read_parts(root, "crm/objects/companies/records")) == N_COMPANIES
    assert len(read_parts(root, "crm/objects/custom_pets/records")) == 5
    assoc = read_parts(root, "crm/associations/companies__contacts/records")
    assert len(assoc) == N_COMPANIES // 2, len(assoc)
    files_meta = read_parts(root, "files/metadata")
    assert len(files_meta) == N_FILES and all(f["_export"]["status"] == "copied" for f in files_meta)
    blobs = [f for f in (root / "files" / "blobs").rglob("*") if f.is_file()]
    assert len(blobs) == N_FILES + 3, len(blobs)  # + 3 hidden attachments
    assert all(b.stat().st_size == FILE_SIZE and b.read_bytes().startswith(b"original") for b in blobs), \
        "file contents must come from the signed URL (original bytes), not the public CDN url"
    msgs = read_parts(root, "conversations/messages/active")
    assert len(msgs) == N_THREADS * 3
    assert (root / "cms/source/published/my-theme/templates/home.html").exists()
    assert len(read_parts(root, "marketing/lists/memberships/0")) == 260
    assert len(read_parts(root, "marketing/form_submissions/f1")) == 120
    assert len(read_parts(root, "marketing/marketing_events")) == 1
    assert len(read_parts(root, "events/occurrences/pe123_signup")) == 250
    events = read_parts(root, "marketing/email_events")
    assert len(events) == N_EMAIL_EVENTS == len({e["id"] for e in events}), len(events)
    comments = read_parts(root, "cms/blog_comments")
    assert len(comments) == N_COMMENTS == len({c["id"] for c in comments}), len(comments)
    assert len(read_parts(root, "cms/legacy_modules")) == 2
    assert [r["id"] for r in read_parts(root, "cms/site_pages/archived")] == ["p3"], "only really archived pages"
    for pid in ("p1", "p2", "p3"):  # p3 is listed as active and archived: revisions read once, all 30
        revs = read_parts(root, f"cms/site_pages/revisions/{pid}")
        assert len(revs) == 30 == len({r["id"] for r in revs}), (pid, len(revs))
    subs = read_parts(root, "marketing/subscription_statuses")
    assert len(subs) == N_CONTACTS, len(subs)  # fell back to one call per contact
    drafts = read_parts(root, "marketing/emails/drafts")
    assert sorted(d["_parentId"] for d in drafts) == ["m1", "m2"], drafts
    assert [v["_parentId"] for v in read_parts(root, "marketing/emails/ab_variants")] == ["m2"]
    assert len(read_parts(root, "marketing/workflows_v3/details")) == 2
    assert len(read_parts(root, "marketing/email_campaigns/details")) == 2
    assert sorted(f.name for f in (root / "crm/meta/limits").glob("*.json")) == sorted(
        f"{n.replace('/', '_')}.json" for n in ["records", "custom-properties", "calculated-properties", "pipelines",
                                                  "custom-object-types", "associations/labels"])
    assert len(list((root / "crm/meta/property_validations").glob("*.json"))) == 4
    states = {p.stem: json.loads(p.read_text())["status"] for p in (root / "_state").glob("*.json") if not p.stem.startswith("_")}
    assert states["crm.meta.object_tags"] == "skipped_forbidden", states["crm.meta.object_tags"]
    sub_state = json.loads((root / "_state" / "marketing.subscription_statuses.json").read_text())
    assert sub_state["mode"] == "per_contact", sub_state
    assert states["cms.hubdb.tables"] == "skipped_forbidden"
    assert states["cms.source.draft"] in ("skipped_unavailable",), states["cms.source.draft"]
    assert rc2 == 0, rc2
    manifest = json.loads((root / "_manifest.json").read_text())
    print("manifest status counts:", manifest["status_counts"])
    print("count mismatches:", manifest["count_mismatches"])
    print("missing scopes:", manifest["missing_scopes"])
    assert manifest["missing_scopes"]["scopes"].get("hubdb.tables.read | hubdb.rows.read") == \
        ["cms.hubdb.tables"], manifest["missing_scopes"]
    assert manifest["steps"]["cms.hubdb.tables"]["missing_scopes"] == ["hubdb.tables.read", "hubdb.rows.read"]
    assert "MISSING SCOPES:" in log_text() and "hubdb.tables.read or hubdb.rows.read" in log_text()
    assert not any(k.startswith(("audit.", "settings.users", "settings.teams", "settings.roles", "settings.account"))
                   for k in states), "account and security data must not be exported"
    assert not (root / "audit").exists()
    assert set(manifest["count_mismatches"]) == {"crm.custom_pets", "marketing.list_memberships"}, manifest["count_mismatches"]
    full = {p.stem: json.loads(p.read_text()) for p in (root / "_state").glob("*.json") if not p.stem.startswith("_")}
    assert full["crm.contacts"]["count_check"] == {"expected": N_CONTACTS, "exported": N_CONTACTS, "ok": True,
                                                   "what": "records"}, full["crm.contacts"]["count_check"]
    assert full["conversations.inboxes"]["count_check"] is None or full["conversations.inboxes"]["count_check"]["ok"]
    assert "FINISHED: everything exported, but 2 step(s) differ from HubSpot's own counts" in log_text()
    print("logs uploaded:", [p.name for p in (root / "_logs").iterdir()])

    # Run 3: everything done -> nothing to do, exit 0
    assert asyncio.run(run_once(["run"])) == 0
    print(f"\nALL CHECKS PASSED  (output in {tmp})")
    shutil.rmtree(tmp)


if __name__ == "__main__":
    main()

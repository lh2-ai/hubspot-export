# HubSpot export: data checklist

What one export run should contain, where each item lands in S3, and how to check it.
All paths are under `<S3_URI>/<RUN_ID>/`. Record files are `part-NNNNN.jsonl.gz`
(gzip, one JSON record per line).

**Test column:** the result for the test portal (248225225, free plan) in run
`readonly-key-2026-12-03`, using the read-only Service Key. A 0 means the step ran but the
portal has none. "skipped" means the plan or key doesn't allow that data.

**Scope column:** the Service Key scope the item needs. The full list is in README → Setup → 1.

---

## 0. Run-level checks (do these first)

- [ ] `_manifest.json` exists, and `stop_reason` is `null`
- [ ] `status_counts` contains no `failed`, `blocked`, `paused` or `in_progress`
- [ ] `count_mismatches` is empty. Each step that HubSpot gives a total for was compared with it.
- [ ] `missing_scopes` lists only items the customer's plan doesn't have (see section 10)
- [ ] The log ends with `MISSING SCOPES: none`, or only with plan-limited items
- [ ] `_logs/` contains the run log
- [ ] `_state/_lock.json` shows `"released": true`
- [ ] Re-running the same `RUN_ID` makes about 1 API call and changes nothing (resume works)

Test run: 271 done, 109 skipped (no data or no definition), 9 skipped for scope or plan,
1 unavailable on plan. Exit code 0.

---

## 1. CRM records

Each object type has a folder `crm/objects/<type>/` containing:

- [ ] `records/part-*.jsonl.gz`: every record, with **all** properties
- [ ] `archived/part-*.jsonl.gz`: deleted records still in the recycle bin (30-day window)
- [ ] `properties.json`, `properties_archived.json`, `property_groups.json`: field definitions
- [ ] `pipelines.json`: pipelines and stages (deals, tickets and other pipeline objects)

| Object | Scope | Test |
|---|---|---|
| [ ] Contacts | `crm.objects.contacts.read` (+ sensitive scopes) | 227 (+5 archived) |
| [ ] Companies | `crm.objects.companies.read` | 40 (+2 archived) |
| [ ] Deals | `crm.objects.deals.read` | 71 (+3 archived), 2 pipelines |
| [ ] Tickets | `crm.objects.tickets.read` | 55, 1 pipeline |
| [ ] Line items | `crm.objects.line_items.read` | 59 |
| [ ] Products | `crm.objects.products.read` | 12 |
| [ ] Quotes | `crm.objects.quotes.read` | 5 |
| [ ] Leads | `crm.objects.leads.read` (Sales Pro+) | skipped: not on plan |
| [ ] Goals | `crm.objects.goals.read` (Pro+) | skipped: not on plan |
| [ ] Feedback submissions | `crm.objects.feedback_submissions.read` (Service Pro+) | skipped: not on plan |
| [ ] Invoices, subscriptions, payments, orders, carts, discounts, fees, taxes | `crm.objects.<type>.read` | 0 each |
| [ ] Appointments, courses, listings, services | `crm.objects.<type>.read` | 0 each |
| [ ] Custom objects (each one) | `crm.objects.custom.read`, `crm.schemas.custom.read` | none defined (`crm/schemas/custom_objects.json`) |
| [ ] Owners | `crm.objects.owners.read` | 2 (`crm/owners/`) |

**Activities (engagements):** these use the same `crm/objects/<type>/` layout.

| Activity | Test |
|---|---|
| [ ] Notes | 130 |
| [ ] Tasks | 175 |
| [ ] Emails (bodies need `sales-email-read`) | 53 |
| [ ] Calls | 50 |
| [ ] Meetings | 27 |
| [ ] Communications (SMS, WhatsApp, LinkedIn) | 20 |
| [ ] Postal mail | 10 |

Checks:
- [ ] Every contact, company, deal and ticket id appears once in `records/` (no duplicates)
- [ ] Counts match HubSpot's totals. The exporter checks this and records it as `count_check` in each step's state.
- [ ] Custom properties appear in `properties.json` and on records (test: 6 custom properties)

## 2. Associations (links between records)

Each pair of linked types has a folder `crm/associations/<from>__<to>/`:
- [ ] `records/part-*.jsonl.gz`: each record's links, including association **labels**
- [ ] `labels.json`: label definitions, including custom labels

Test: 279 type pairs checked, 29 with links, 1,937 link rows. Spot-check these pairs:
- [ ] contacts ↔ companies
- [ ] deals ↔ contacts and companies
- [ ] tickets ↔ contacts, companies and deals
- [ ] tasks, notes, emails and calls ↔ their records
- [ ] deals ↔ line items

## 3. Files

| Item | Where | Scope | Test |
|---|---|---|---|
| [ ] File metadata (name, folder, size, access, URL) | `files/metadata/` | `files.read` | 12 |
| [ ] The files themselves | `files/blobs/<fileId>/<name>` | `files.read` | 12 blobs |
| [ ] Folder tree | `files/folders/` | `files.read` | 3 |
| [ ] Attachments on activities that aren't in File Manager | `files/attachments/<type>/` | `files.ui_hidden.read` | 0 |

- [ ] The number of blobs equals the number of metadata rows with `_export.status` `copied` or `exists`
- [ ] Each blob's size matches `size` in its metadata

## 4. Conversations (inbox)

| Item | Where | Scope | Test |
|---|---|---|---|
| [ ] Inboxes | `conversations/inboxes/` | `conversations.read` | 2 |
| [ ] Channels and channel accounts | `conversations/channels/`, `channel_accounts/` | `conversations.read` | 6 / 2 |
| [ ] Threads (open and archived) | `conversations/threads/` | `conversations.read` | 0 (no chats on test portal) |
| [ ] Messages for each thread | `conversations/messages/` | `conversations.read` | 0 |

## 5. Website / CMS

| Item | Where | Scope | Test |
|---|---|---|---|
| [ ] Design Manager source (themes, templates, modules, CSS, JS) | `cms/source/published/`, `cms/source/draft/`, plus `_tree.json` | `cms.source_code.read` | 18 files each |
| [ ] Site pages (live and archived) | `cms/site_pages/` | `cms.pages.site_pages.read` | 3 / 3 |
| [ ] Landing pages (+ folders) | `cms/landing_pages/` | `cms.pages.landing_pages.read` | 3 / 3 |
| [ ] Blog posts, authors, tags, blog settings | `cms/blog_*`, `cms/blogs/` | `cms.blogs.*.read` | 0 (no blog) |
| [ ] Domains | `cms/domains/` | `cms.domains.read` | 2 |
| [ ] HubDB tables and rows (live and draft) | `cms/hubdb/` | `hubdb.tables.read`, `hubdb.rows.read` | skipped: not on plan |
| [ ] URL redirects | `cms/url_redirects/` | `cms.url_redirects.read` | skipped: not on plan |

## 6. Marketing

| Item | Where | Scope | Test |
|---|---|---|---|
| [ ] Marketing emails, with content and stats (live and archived) | `marketing/emails/` | `marketing.email.read` | 4 |
| [ ] Forms, with fields (live and archived) | `marketing/forms/` | `forms` | 1 |
| [ ] Form submissions for each form | `marketing/form_submissions/<formId>/` | `forms` | 0 (HubSpot didn't store test submissions) |
| [ ] Lists: definitions and filters | `marketing/lists/definitions/` | `crm.lists.read` | 3 |
| [ ] List memberships for each list | `marketing/lists/memberships/<listId>/` | `crm.lists.read` | 185 |
| [ ] Marketing events | `marketing/marketing_events/` | `crm.objects.marketing_events.read` | 2 |
| [ ] Campaigns | `marketing/campaigns/` | `marketing.campaigns.read` | skipped: not on plan |
| [ ] Workflows, with full definitions | `marketing/workflows/list/`, `marketing/workflows/details/` | `workflows.all.read` | skipped: not on plan |
| [ ] Subscription types | `settings/subscription_types.json` | `communication_preferences.read` | ✓ |

## 7. Events and analytics

| Item | Where | Scope | Test |
|---|---|---|---|
| [ ] Custom behavioral event definitions | `events/definitions/` | `behavioral_events.event_definitions.read_write` (Enterprise) | skipped |
| [ ] Event types and occurrences | `events/event_types.json`, `events/occurrences/<type>/` | `event-detail-read` (not offered for Service Keys) | skipped |

## 8. Account, users and security

| Item | Where | Scope | Test |
|---|---|---|---|
| [ ] Account details (portal id, time zone, currency, data center) | `settings/account_details.json` | none | ✓ |
| [ ] Users | `settings/users/` | `settings.users.read` | 2 |
| [ ] Teams | `settings/teams.json` | `settings.users.teams.read` | 0 |
| [ ] Roles | `settings/roles.json` | `settings.users.read` (Enterprise) | unavailable on plan |
| [ ] Login activity | `audit/login_activity/` | `account-info.security.read` | 1 |
| [ ] Security activity | `audit/security_activity/` | `account-info.security.read` | 33 |
| [ ] Audit logs | `audit/audit_logs/` | `account.audit_logs.read` (Enterprise) | skipped |

## 9. Run files

- [ ] `_manifest.json`: status, records, missing scopes and count checks for every step
- [ ] `_state/<step>.json`: checkpoint and result for each step (used to resume)
- [ ] `_logs/*.log`: full run log

## 10. Not expected (no API, or plan-limited)

These will be missing, and that's expected. Tell the customer.

- [ ] Plan-limited items above (leads, goals, feedback, HubDB, redirects, campaigns, workflows,
      behavioral events, roles, audit logs) on portals without the needed plan
- [ ] Event occurrences: no scope is available to Service Keys
- [ ] Reports and dashboards, chatflows, sequences content, snippets, templates' usage history,
      and the full analytics history: no public read API (export from the HubSpot UI if needed)
- [ ] Records deleted more than 30 days ago: HubSpot no longer keeps them
- [ ] Property history is off by default. Set `EXPORT_PROPERTY_HISTORY=true` to include it (slower).

See `HUBSPOT_DATA_INVENTORY.md` for the full list of HubSpot data and API coverage.

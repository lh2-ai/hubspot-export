# HubSpot full export → S3

Exports a whole HubSpot account through the public APIs and writes it straight to S3.
Every step checkpoints its progress, so any run can be stopped or crash and then resume
where it left off. All API calls share one rate limiter that is set from your portal's limits.

## What gets exported

| Area | Step ids | Output (under `$S3_URI/hubspot/$RUN_ID/`) |
|---|---|---|
| CRM records, all properties: contacts, companies, deals, tickets, leads, quotes, line items, products, commerce objects, custom objects | `crm.<type>`, `crm.<type>.archived` | `crm/objects/<type>/records/part-*.jsonl.gz`, `.../archived/` |
| Engagements: calls, emails, meetings, notes, tasks, communications, postal mail | `crm.<type>` | same as above |
| Property definitions, property groups, pipelines | part of `crm.<type>` | `crm/objects/<type>/properties.json`, `property_groups.json`, `pipelines.json` |
| Custom object schemas | at startup | `crm/schemas/custom_objects.json` |
| Associations, with labels | `assoc.<from>.<to>` | `crm/associations/<from>__<to>/records/`, `labels.json` |
| Owners and subscription types | `crm.owners*`, `settings.subscription_types` | `crm/owners/`, `settings/` |
| Conversations: inboxes, channels, threads, every message | `conversations.*` | `conversations/threads/`, `conversations/messages/` |
| Files: File Manager metadata and file contents, CRM attachments | `files`, `files.folders`, `files.attachments` | `files/blobs/<id>/<name>`, `files/metadata/`, `files/attachments/` |
| Website source: themes, templates, modules, CSS/JS | `cms.source.<env>` | `cms/source/<published\|draft>/<path>` |
| Website content: pages, landing pages, blog posts/authors/tags, HubDB tables and rows, redirects, domains | `cms.*` | `cms/...` |
| Marketing emails (content + stats), campaigns, forms + submissions, lists + memberships, marketing events, workflows | `marketing.*` | `marketing/...` |
| Email history: revisions, drafts, A/B variants, statistics over time, per-recipient email events, email campaigns | `marketing.email_*` | `marketing/emails/...`, `marketing/email_events/`, `marketing/email_campaigns/` |
| Per-contact subscription (consent) status, marketing event participations, campaign assets/budget/reports, AEO, lead scoring, social | `marketing.*` | `marketing/...` |
| Behavioral events: every event type, with occurrences | `events.*` | `events/occurrences/<eventType>/` |
| More CRM objects: contracts, price books + items, quote templates, projects, CRM users, partner clients/services, forecasts, deal splits | `crm.<type>`, `crm.forecast_*`, `crm.deal_splits` | `crm/objects/<type>/`, `crm/forecasts/`, `crm/deal_splits/` |
| CRM metadata: property validations, pipeline audit history + rules, association configs, object activation, object tags, list folders + size history, imports + errors, duplicates, auto-associations, limits | `crm.meta.*` | `crm/meta/...` |
| Activity extras: call and meeting recordings (audio), call transcripts, Notetaker recaps, call dispositions, recurring task series | `activities.*` | `activities/...` |
| Sales tools: sequences, sequence enrollments, sales email templates, meeting links | `sales.*` | `sales/...` |
| Website extras: page and post revisions + drafts, blog comments, legacy modules, URL mappings, knowledge base | `cms.*` | `cms/...` |
| Web analytics, reports and dashboards; tax rates, payment links; brands, currencies, data sync | `analytics.*`, `commerce.*`, `settings.*` | `analytics/`, `commerce/`, `settings/` |

Format: `.jsonl.gz` is gzip-compressed JSON Lines, one API record per line, exactly as
HubSpot returned it. Run `python3 -m hubspot_export steps` to list every step.

Not exported by choice: account and security data (account details, users, teams, roles,
seats, team members, API usage, login activity, security activity, audit logs, CMS content
audit log) and SMTP tokens.

Not exported, because HubSpot has no API for it: chatflow definitions, workflow enrollment
history, snippets, documents, playbooks and the other items marked 🚫 in
[HUBSPOT_DATA_INVENTORY.md](HUBSPOT_DATA_INVENTORY.md). That file lists every kind of
HubSpot data, the step that exports it and the scope or plan it needs.

## How it works

- **Steps.** Each data area is one or more steps that run as a dependency graph. For
  example, `assoc.contacts.deals` waits for `crm.contacts`. `STEP_CONCURRENCY` sets how
  many steps run at once.
- **Retries.** Each step writes numbered part files to deterministic keys. After each part
  it saves a checkpoint to `_state/<step>.json` in S3, holding the API cursor and the next
  part number.
  - A crash, a failed step or a stopped instance resumes from the last checkpoint on the
    next run with the same `RUN_ID`. A re-written part overwrites the same key, so no
    duplicates are created.
  - Because the state lives in S3, the run can resume on a different EC2 instance.
  - Finished steps are skipped on re-run.
  - File and source-code copies check S3 first and skip anything already there.
- **Rate limits.**
  - All steps share one sliding 10-second window, sized at
    `HUBSPOT_REQUESTS_PER_10S × HUBSPOT_RATE_LIMIT_SAFETY`.
  - In-flight requests are capped at `HUBSPOT_MAX_CONCURRENCY` (derived from the window
    if 0).
  - A 429 pauses all requests (honouring `Retry-After` if sent).
  - The client reads `X-HubSpot-RateLimit-*` headers to slow down when other
    integrations are using the same quota.
  - When the daily quota drops below `HUBSPOT_DAILY_RESERVE`, the run stops cleanly with
    exit code 3. Re-run it after the quota resets, at midnight in the account's time zone
    (the time zone is logged at startup).
- **Network errors.** 5xx and network errors are retried with exponential backoff and
  jitter, up to `HUBSPOT_MAX_RETRIES` times.
- **Rejected key (401) stops the run.** The key is checked with one call before anything
  else runs. If HubSpot rejects it then, or at any point later (key revoked or expired
  mid-run), every step stops, the step that hit it is marked `failed`, and the log ends with
  a `FATAL` line naming the request. Exit code 2. Nothing is marked skipped, so after fixing
  `HUBSPOT_API_KEY` the same command resumes where it stopped.
- **Unavailable features.** A missing scope or a feature your tier doesn't include
  (403) marks the step `skipped_forbidden` and records the scope HubSpot asked for. The run
  ends with a `MISSING SCOPES` summary (also in `_manifest.json`). An unknown object type or endpoint marks
  it `skipped`/`skipped_unavailable`. Neither stops the rest of the run.
- **Malformed responses fail.** A 2xx response without the documented list of records
  (e.g. no `results`) fails the step with the response's keys in the error. It is never
  counted as "0 records".
- **Count checks.** Wherever HubSpot reports a total, the exported count is compared with it:
  - CRM objects: HubSpot's count from the search API, taken when the step starts.
  - Endpoints whose responses include `total` (lists, list memberships per list, CMS
    pages, blog posts, HubDB, marketing emails, inboxes, ...).
  - Each result goes into the step's state as `count_check`. A mismatch is logged as a
    `COUNT MISMATCH` warning, listed under `count_mismatches` in `_manifest.json`, and
    repeated in the run's last log line with the `reset` command to re-export those steps.
  - A mismatch doesn't fail the run: records created or deleted in HubSpot while the
    export runs change the numbers legitimately.
- **Logs.**
  - Written to stdout and `LOG_DIR`.
  - Uploaded to `_logs/` every `LOG_UPLOAD_INTERVAL_SEC` and at exit.
  - A progress line with API call rates is logged every minute.
  - `_manifest.json` summarises every step after each run.
  - The last line says how the run ended and what to do next: `FINISHED: everything
    exported.`, `FINISHED WITH FAILURES: ...`, `PAUSED: ...`, `STOPPED: ...` or
    `FINISHED WITH A FATAL ERROR: ...`.
  - A crash outside a step is logged with its traceback (exit code 2).

## Setup

### 1. HubSpot API credential (Service Key)

In HubSpot, go to **Development → Keys → Service Keys** (also under Settings → Integrations →
Service Keys) and create a key with the read scopes below. Put its token in `.env` as
`HUBSPOT_API_KEY`. The script sends it as a Bearer token.

- An existing **legacy private app** token also works (Development → Legacy apps → your app →
  Auth tab). New legacy private apps can no longer be created after Oct 26, 2026.
- The **Personal access key** and **Developer API key** on the same page are *not* for this.
  The personal access key is only for the HubSpot CLI (the optional `hs fetch` fallback for
  website source below); the developer API key is for app-developer accounts.

#### Scopes to tick

All scopes are read-only except `forms`. HubSpot only offers forms access as one
read-and-write scope, and the exporter needs it to read forms and their submissions.
The exporter never writes to HubSpot. These are the scopes to ask each customer for.

Tested on 2026-12-03 with a Service Key holding the scopes below. The full export finished
with exit code 0. Compared step by step with a full-access key on the same data, every step
and record count matched except workflows (see the note below).

#### 1. Required: tick all of these (83)

**CRM records** (`crm.objects.*`)

```
crm.objects.contacts.read            crm.objects.companies.read          crm.objects.deals.read
crm.objects.tickets.read             crm.objects.owners.read
crm.objects.line_items.read          crm.objects.products.read           crm.objects.quotes.read
crm.objects.quote_templates.read     crm.objects.leads.read              crm.objects.goals.read
crm.objects.custom.read              crm.objects.marketing_events.read   crm.objects.feedback_submissions.read
crm.objects.invoices.read            crm.objects.subscriptions.read      crm.objects.commercepayments.read
crm.objects.orders.read              crm.objects.carts.read              crm.objects.appointments.read
crm.objects.courses.read             crm.objects.listings.read           crm.objects.services.read
crm.objects.projects.read            crm.objects.contracts.read          crm.objects.partner-clients.read
crm.objects.partner-services.read
```

**Sensitive properties.** Without these scopes, properties marked sensitive come back empty.

```
crm.objects.contacts.sensitive.read      crm.objects.contacts.highly_sensitive.read
crm.objects.companies.sensitive.read     crm.objects.companies.highly_sensitive.read
crm.objects.deals.sensitive.read         crm.objects.deals.highly_sensitive.read
crm.objects.custom.sensitive.read        crm.objects.custom.highly_sensitive.read
crm.objects.appointments.sensitive.read
```

**CRM schemas, properties and pipelines** (`crm.schemas.*`)

```
crm.schemas.contacts.read      crm.schemas.companies.read     crm.schemas.deals.read
crm.schemas.tickets.read       crm.schemas.custom.read        crm.schemas.line_items.read
crm.schemas.quotes.read        crm.schemas.invoices.read      crm.schemas.subscriptions.read
crm.schemas.commercepayments.read   crm.schemas.orders.read   crm.schemas.carts.read
crm.schemas.appointments.read  crm.schemas.courses.read       crm.schemas.listings.read
crm.schemas.services.read      crm.schemas.projects.read      crm.schemas.contracts.read
crm.pipelines.orders.read
```

**Other CRM data**

```
crm.lists.read                         lists and list memberships
crm.record_images.read                 record images
crm.extensions_calling_transcripts.read   call transcripts
sales-email-read                       body text of logged and sent emails
timeline.read                          timeline events
```

**Files**

```
files.read   files.ui_hidden.read   files.sensitive.read   forms-uploaded-files
```

`files.ui_hidden.read` covers attachments that don't show in the File Manager.
`forms-uploaded-files` covers files uploaded through forms.

**Website / CMS**

```
cms.source_code.read            Design Manager themes, templates, modules
cms.pages.site_pages.read       cms.pages.landing_pages.read
cms.blogs.blog_posts.read       cms.blogs.authors.read      cms.blogs.tags.read
cms.blogs.comments.read         cms.blogs.listing_pages.read   cms.blogs.settings.read
cms.domains.read                cms.site_settings.settings.read   cms.sitemaps.read
```

**Marketing, conversations, other**

```
marketing.email.read            marketing emails (with stats)
forms                           forms and form submissions (read+write: HubSpot offers no read-only forms scope)
communication_preferences.read  subscription types
conversations.read              inboxes, channels, threads, messages
scheduler.meetings.meeting-link.read   commerce.payment_links.read   tax_rates.read
```

**Workflows** (`/automation/v4/flows`) need `workflows.all.read`, or the legacy `automation`
scope. On the test portal (free plan), `workflows.all.read` is greyed out, and HubSpot no
longer lets new keys pick `automation`. So with a new key the workflows step is skipped
there. A key created before the scopes changed, with `automation`, could still read them.
On paid plans, tick `workflows.all.read`.

#### 2. Also tick these if the customer's plan offers them

These were greyed out on the test portal (free plan). The related export steps were
skipped there and marked `skipped_forbidden`. On Starter, Professional or Enterprise
portals, add any that can be ticked.

| Scope | What it exports | Usually needs |
|---|---|---|
| `hubdb.tables.read`, `hubdb.rows.read` | HubDB tables and rows | Content Hub Pro+ |
| `marketing.campaigns.read` (+ `marketing.campaigns.revenue.read`) | Campaigns | Marketing Hub Pro+ |
| `cms.url_redirects.read` | URL redirects | Content Hub Starter+ |
| `behavioral_events.event_definitions.read_write` | Custom behavioral event definitions | Enterprise |
| `workflows.all.read` | Workflows (required; the exporter can't read them without it) | Pro+ |
| `crm.objects.forecasts.read`, `crm.schemas.forecasts.read` | Forecasts | Sales Hub Pro+ |
| `crm.objects.deal_splits.read` | Deal splits | Sales Hub Enterprise |
| `conversations.custom_channels.read` | Custom channel messages | Pro+ |
| `crm.import` | Imports history and import errors | any plan (missing on the test key) |
| `crm.pipelines.governance.read` (+ `crm.pipelines.stage_permissions.read`) | Pipeline rules, stage edit permissions | Pro+ |
| `automation.sequences.read` | Sequences and sequence enrollments | Sales / Service Hub Pro+ |
| `communication_preferences.statuses.batch.read` | Subscription status in batches (otherwise one call per contact) | Marketing Hub Enterprise |
| `marketing.aeo.read` | AEO prompts, runs, recommendations (beta) | — |
| `cms.knowledge_base.articles.read` | Knowledge base articles, categories, tags (beta) | Service Hub Pro+ |
| `business-intelligence` | Web analytics (sources, pages, UTM) | Marketing / Content Hub Pro+ |
| `reporting.full.read` | Reports, dashboards (beta) | Pro+ |
| `social` | Social channels and posts (legacy API) | Marketing Hub Pro+ |
| `data_sync.read` | Data sync connections and field mappings (beta) | Data Hub / Operations Hub |
| `business_units_view.read` | Brands (business units) | Brands add-on |
| `settings.currencies.read` | Company currency, exchange rates | multi-currency on |
| `crm.objects.partner-clients.read`, `crm.objects.partner-services.read` | Partner clients and services | Solutions Partners |

#### 3. Data that no Service Key scope can export

- **Event occurrences** (`/events/v3/events`) need `event-detail-read` or
  `web-analytics-api-access`. HubSpot doesn't offer these scopes for Service Keys, so the
  step is skipped. They would need a public OAuth app.
- **Roles**: `/settings/v3/users/roles` returns "Account doesn't have access to roles" below
  Enterprise.
- **"Not available for public use".** HubSpot refuses these to every Service Key today, so
  their steps end as `skipped_forbidden` with no scope named: price books, forecasts (+ types
  and submissions), deal splits, object tags, duplicates, auto-associations, lead scoring,
  sales email templates, URL mappings and URL redirects. The steps stay in place and start
  working if HubSpot opens the scopes.
- Anything without a public read API (chatflows, snippets, documents, playbooks, workflow
  enrollment history) is not covered by the exporter.

#### If a scope is missing

Every skipped step records the scope HubSpot asked for. Each run ends with a
`MISSING SCOPES` summary in the log, listing each scope and the steps it skipped.
`_manifest.json` has the same list under `missing_scopes`, and `python3 -m hubspot_export status`
shows it per step. Steps that HubSpot refused without naming a scope (plan limits, or
endpoints that are "not available for public use") are listed under `no_scope_named`.


Run a full export. Then look in `_manifest.json` for steps with status `skipped_forbidden`.
Each one's `reason` contains HubSpot's `requiredGranularScopes`, which is the exact scope
to add (`python3 -m hubspot_export status` lists them too). Add the missing scopes to the
key, then run:

    python3 -m hubspot_export run --retry-skipped

With the same `RUN_ID`, only the steps skipped for a scope or plan limit run again.
Everything already exported is kept.

### 2. S3 and EC2

- Create the bucket.
- Give the EC2 instance an **IAM role** with `s3:PutObject`, `s3:GetObject` and
  `s3:ListBucket` on the bucket and prefix. Add `kms:GenerateDataKey` if you use SSE-KMS.
  With an instance role you don't need access keys in `.env`.
- For an S3-compatible store (MinIO, R2, Wasabi), set `S3_ENDPOINT_URL` and the
  `AWS_ACCESS_KEY_ID`/`AWS_SECRET_ACCESS_KEY` variables.
- **S3 access points** work too:
  `S3_URI=s3://arn:aws:s3:<region>:<account>:accesspoint/<name>[/prefix]`. The region
  comes from the ARN. The IAM identity needs `s3:PutObject`, `s3:GetObject` and
  `s3:ListBucket` on both `arn:aws:s3:<region>:<account>:accesspoint/<name>` and
  `.../accesspoint/<name>/object/*`. The access point policy must allow the same, and the
  bucket policy must delegate access to access points.
- All data goes into a **`hubspot/` folder** inside whatever `S3_URI` points at (bucket root,
  a prefix or an access point): `<S3_URI>/hubspot/<RUN_ID>/`. Change the folder name with
  `S3_FOLDER`. It isn't added twice if `S3_URI` already ends with it.
- Off EC2 you can use a named profile from `~/.aws` with `AWS_PROFILE=<name>` in `.env`.
- Instance size: 2 vCPU / 4–8 GB RAM is enough. Downloaded files stream through `/tmp`,
  so it needs free disk at least as large as your biggest file × `FILE_DOWNLOAD_CONCURRENCY`.

```bash
sudo dnf install -y python3.11 python3.11-pip   # Amazon Linux 2023 (or apt on Ubuntu)
```

```bash
python3.11 -m pip install --user -r requirements.txt
```

Then fill in `.env` (it's in the folder already, `chmod 600`). The two required values:

```dotenv
HUBSPOT_API_KEY=pat-na1-...              # HubSpot Service Key token
S3_URI=s3://your-bucket                  # output goes to <S3_URI>/hubspot/<RUN_ID>/
```

Also set `HUBSPOT_REQUESTS_PER_10S` / `HUBSPOT_DAILY_LIMIT` to your tier and `S3_REGION`.
The script loads `.env` itself (from the current folder, the project folder, or the path in
`ENV_FILE`). Real environment variables take precedence over `.env`.

### 3. Run

Use `tmux` (or the systemd unit below) so the run survives SSH disconnects. `run.sh`
loads `.env` and loops until the export finishes. It resumes after daily-limit pauses
and retries failed steps.

```bash
tmux new -s hubspot-export
```

```bash
./run.sh
```

Other commands (each reads `.env` the same way):

```bash
python3 -m hubspot_export steps --only 'crm.*'
```

```bash
python3 -m hubspot_export status
```

```bash
python3 -m hubspot_export run --only 'crm.contacts' 'assoc.contacts.*'
```

```bash
python3 -m hubspot_export run --skip 'events.*' 'files*'
```

```bash
python3 -m hubspot_export reset 'cms.hubdb.*'
```

```bash
python3 -m hubspot_export run --retry-failed-only
```

`RUN_ID` defaults to today's UTC date. Re-using a `RUN_ID` resumes that export. A new
`RUN_ID` starts a fresh full export under a new prefix. `run.sh` pins the `RUN_ID` for
its whole loop, so set it explicitly if a resume could cross midnight UTC.

Exit codes:

| Code | Meaning | What to do |
|---|---|---|
| `0` | Everything exported (or skipped as not available on this portal) | Nothing |
| `1` | Some steps failed or were blocked | Run again; failed steps resume (`run.sh` retries automatically) |
| `2` | Fatal: HubSpot rejected the API key, or the exporter crashed | Fix the key (or report the traceback), then run again |
| `3` | Paused at the daily API limit | Run again after the limit resets (`run.sh` waits and resumes) |
| `130` | Stopped with Ctrl+C / SIGTERM | Run again to resume |

Only one instance should work on a given `RUN_ID`. A heartbeat lock in `_state/_lock.json`
refuses a second instance. Pass `--force-lock` only if the other process is dead.

### systemd (optional)

```ini
# /etc/systemd/system/hubspot-export.service
[Unit]
Description=HubSpot export
After=network-online.target

[Service]
User=ec2-user
WorkingDirectory=/opt/hubspot-export
ExecStart=/opt/hubspot-export/run.sh
Restart=on-failure
KillSignal=SIGTERM
TimeoutStopSec=120

[Install]
WantedBy=multi-user.target
```

## Choosing rate-limit settings

| Tier (private app) | `HUBSPOT_REQUESTS_PER_10S` | `HUBSPOT_DAILY_LIMIT` |
|---|---|---|
| Free / Starter | 100 | 250000 |
| Professional | 190 | 625000 |
| Enterprise | 190 | 1000000 |
| + API limit increase | 250 | +1000000 per increase |

The daily limit is shared by **every** app in the account. Leave `HUBSPOT_DAILY_RESERVE`
high enough for your live integrations, and lower `HUBSPOT_RATE_LIMIT_SAFETY` if other
integrations use the same private app.

Rough call cost:

- **CRM records:** about 2 calls per 100 records (one list page plus one batch read).
  `EXPORT_PROPERTY_HISTORY=true` roughly doubles that.
- **Associations:** about 1 call per 1,000 source records per object pair.
- **Files:** 1 signed-URL call per file (public files too: their public CDN URL can serve a re-compressed image, so contents always come from a signed URL). The download itself isn't counted
  against the API limit.
- **Conversations:** 1 call per thread for its messages.
- **Per contact** (`EXPORT_PER_CONTACT=true`): subscription status costs 1 call per contact
  when the batch API isn't on the plan (1 call per 100 contacts with it), and sequence
  enrollments 1 call per contact. On a portal with 1M contacts that's up to 2M calls, so
  several days on a Professional daily limit; set `EXPORT_PER_CONTACT=false` to skip them.
- **Per record extras:** 1 call per email, page or post for drafts and revisions; 1 call
  per call/meeting that has a transcript, for transcripts and recaps.

1M contacts at 190/10s works out to about 20k calls, roughly 20 minutes. Files and
conversations are usually what take longest.

## Notes and known limits

- **File Manager search stops at 10,000 results per query.** Files are listed by
  `createdAt`, in one window that is split in half whenever it holds 10k+ files. Files
  uploaded after the run starts are picked up by the next run.
- **Hidden files** (CRM attachments) are not in the File Manager listing.
  `files.attachments` collects `hs_attachment_ids` from engagements and fetches those files
  by ID. This needs the `files.ui_hidden.read` scope.
- **Website source.** The top-level Design Manager folder is listed through the path
  `@root`. That path isn't in HubSpot's docs but works on a live portal. If it ever stops
  working, set `CMS_SOURCE_ROOT_FOLDERS`, otherwise the step is marked
  `skipped_unavailable`. As an alternative, the HubSpot CLI can fetch
  the whole Design Manager with a personal access key:

  ```bash
  npx @hubspot/cli fetch / ./design-manager
  ```

  ```bash
  aws s3 sync ./design-manager "$S3_URI/hubspot/$RUN_ID/cms/source/cli/"
  ```
- **Event types.** `events.types` lists every event type HubSpot defines, including ones
  the account can't use. Types that return 400/403/404 are skipped individually and noted
  in the log. Set `EVENTS_OCCURRED_AFTER` to bound the export.
- **Point in time.** The export reflects HubSpot at the moment each step ran; it is not a
  single snapshot. Records created during the run may or may not be included.
- **Unconfirmed paths.** Some endpoints are documented under two spellings (users, URL
  redirects, marketing events, association labels). The step tries both.

## Mock data for a test portal (`seed/`)

`python3 -m seed` fills a test portal with tagged mock data across every area:

- custom properties, companies, contacts, deals (plus a custom pipeline), tickets, products,
  line items, quotes, leads
- every engagement type, with file attachments on notes
- a custom association label, a custom object, a few archived records
- static, active and company lists; a form with submissions; draft marketing emails;
  campaigns; marketing events with registrations; behavioral events; a disabled workflow
- files (public and private); a theme in the Design Manager; draft pages and blog posts;
  a HubDB table; URL redirects

Safety rules the script follows:

- It runs only when the credential's portal id equals `SEED_PORTAL_ID`.
- All emails use `example.com`.
- Nothing is sent, published or enabled.
- Every name starts with `[MOCK]`.
- Created ids are written to `seed/created/`.

Three follow-up scripts make the data realistic for testing boards, filters and reports.
Each takes `--dry-run`, and each is safe to re-run because it only adds what is missing:

- `python3 -m seed.deals_tasks`: 2 deals in every stage of the default Sales Pipeline,
  each with tasks linked to the deal, contact and company. It also adds a task to every
  ticket that has none.
- `python3 -m seed.tickets`: fills in missing category, source, resolution and description
  on tickets. It adds varied tickets that cover every stage, priority, category and source.
  Their creation dates are spread over 90 days, some are linked to deals, and they have
  notes, emails and calls on the timeline.
- `python3 -m seed.variety`: moves half the Partner-pipeline deals into the Sales Pipeline
  and fills in their deal type and priority. It adds tasks of varied status, type and due
  date (including overdue ones).

Records are spread across all HubSpot owners. After adding users, run
`seed.tickets --reassign` and `seed.variety --reassign` to spread records across the new
owners. Creating users needs `settings.users.write` on the Service Key.

Sections the key has no scope for are reported with the missing scope, and the rest still
run. For a full seed, use a Service Key with **write** scopes in `SEED_API_KEY`.

A personal access key (`HUBSPOT_PERSONAL_ACCESS_KEY`) also works for both tools: it is
exchanged for a short-lived token, which is refreshed automatically. Its scopes are
developer scopes only: CRM is read-only for contacts, companies and deals, plus files
and Design Manager source.

## Testing

`tests/smoke_test.py` runs the whole pipeline offline against a fake HubSpot API with
local storage (`STORAGE=local`). It checks the following:

- 429 and 502 responses are retried.
- A step that crashes mid-export resumes from its checkpoint, with no duplicate or
  missing records.
- Forbidden and unavailable features are skipped.
- A re-run after completion does nothing.

```bash
python3 -m tests.smoke_test
```

Before the first real run, do a small live trial:

```bash
CRM_OBJECT_TYPES=companies RUN_ID=trial python3 -m hubspot_export run --only 'crm.companies' 'settings.*'
```

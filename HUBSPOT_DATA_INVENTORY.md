# HubSpot data inventory

Everything a HubSpot account holds, whether HubSpot exposes it through an API, and whether
our export script (`hubspot_export`) exports it today. Checked against developers.hubspot.com
and knowledge.hubspot.com on 2026-12-02. Updated 2026-12-03: every item with a usable API now
has an export step.

**Script column:**
- ✅ exported (the step runs on every portal; it is skipped where the plan or key lacks access, see the end)
- ⚠️ partly exported
- 🚫 no public API (UI export only, or no export at all)
- ⛔ deliberately not exported (account and security data)

**API versions.**
- Current stable API is `2026-09`. `2027-03-beta` is in preview.
- v1–v4 are "legacy" and lose support in **September 2027**.
- The script mostly uses legacy v1–v4 paths, so it works today but needs migrating before then.
  Endpoints that only exist in the new versions use `2026-09` or `2027-03-beta` paths.
- "beta" below means the only API is `2027-03-beta`.

---

## 1. CRM records (objects)

| Data | objectTypeId / API name | Tier / hub | Script |
|---|---|---|---|
| Contacts | 0-1 `contacts` | All | ✅ |
| Companies | 0-2 `companies` | All | ✅ |
| Deals | 0-3 `deals` | All | ✅ |
| Tickets | 0-5 `tickets` | All | ✅ |
| Leads | 0-136 `leads` | Sales Pro+ | ✅ |
| Products | 0-7 `products` | All | ✅ |
| Line items | 0-8 `line_items` | All | ✅ |
| Quotes | 0-14 `quotes` | Revenue Hub Pro | ✅ |
| Quote templates | 0-64 `quote_templates` (ID unconfirmed) | Revenue Hub | ✅ `crm.quote_templates` |
| Invoices | 0-53 `invoices` | Commerce | ✅ |
| Subscriptions (commerce) | 0-69 `subscriptions` | HubSpot payments / Stripe | ✅ |
| Payments | 0-101 `commerce_payments` | HubSpot payments / Stripe | ✅ |
| Orders | 0-123 `orders` | All | ✅ |
| Carts | 0-142 `carts` | All | ✅ |
| Discounts / fees / taxes | 0-84 / 0-85 / 0-86 | All | ✅ |
| Contracts | `contracts` | Revenue Hub Pro | ✅ `crm.contracts` |
| Price books, price book items | `price_books`, `price_book_items` | Revenue Hub Pro | ✅ `crm.price_books`, `crm.price_book_items` (HubSpot gates them behind `price-book-read`, which Service Keys can't select today) |
| Goals | 0-74 `goal_targets` | Sales Starter / Service Pro | ✅ |
| Forecasts (+ submission history, forecast types) | `forecasts`; `/forecast-submissions/.../events` | Sales/Service Pro | ✅ `crm.forecasts`, `crm.forecast_types`, `crm.forecast_submissions` (needs `crm.objects.forecasts.read`; refused as "not available for public use" on the test portal) |
| Deal splits | `/deal-splits/2026-09/batch/read` (per deal) | Sales Enterprise | ✅ `crm.deal_splits` (needs `crm.objects.deal_splits.read` + Sales Enterprise) |
| Feedback submissions (survey responses) | 0-19 `feedback_submissions` | Service Pro | ✅ |
| Appointments / courses / listings / services | 0-421 / 0-410 / 0-420 / 0-162 | All, must be activated | ✅ |
| Projects | 0-970 `projects` | All, must be activated | ✅ `crm.projects` |
| Users (CRM object) | 0-115 `users` | All | ✅ `crm.users` (the CRM user records; the settings Users list stays excluded) |
| Partner clients / partner services | `partner_clients`, `partner_services` | Solutions Partners only | ✅ `crm.partner_clients`, `crm.partner_services` (Solutions Partners only) |
| Marketing events | 0-54, own API | All | ✅ (marketing events API) |
| Custom objects | 2-xxx, from schemas API | Enterprise | ✅ |
| Archived (deleted, restorable for 90 days) | `archived=true` | All | ✅ |
| GDPR-deleted / permanently deleted | — | — | 🚫 gone |

## 2. Activities and engagements

| Data | API | Tier | Script |
|---|---|---|---|
| Calls, emails (1:1), meetings, notes, tasks | 0-48, 0-49, 0-47, 0-46, 0-27 | All | ✅ |
| WhatsApp / LinkedIn / SMS logged messages | 0-18 `communications` | All | ✅ |
| Postal mail | 0-116 `postal_mail` | All | ✅ |
| Email bodies (`hs_email_html/text`) | properties on emails | All | ✅ |
| Attachments on activities | `hs_attachment_ids` → Files API | All | ✅ (files.attachments) |
| Call recordings (audio) | `hs_call_recording_url` property | All | ✅ `activities.recordings` (call and meeting audio files) |
| Call transcripts | `/crm/extensions/calling/2026-09/transcripts/{id}` (by ID) | Conversation Intelligence | ✅ `activities.call_transcripts` (for calls with `hs_call_transcription_id`) |
| Meeting / call AI recap (summary, action items) | `/notetaker/2026-09/conversation/recap/{type}/{id}` | Sales/Service Pro | ✅ `activities.call_recaps`, `activities.meeting_recaps` |
| Call dispositions (outcome labels) | legacy `/calling/v1/dispositions` | All | ✅ `activities.call_dispositions` |
| Recurring task series | `/crm/task-series/2026-09/{taskId}` | Sales/Service Starter | ✅ `activities.task_series` (tasks with `hs_repeat_status`) |
| Legacy engagements view | `/engagements/v1/engagements/paged` | All | — (same data as above) |

## 3. CRM structure and metadata

| Data | API | Script |
|---|---|---|
| Properties + property groups | properties API | ✅ |
| **Sensitive / highly sensitive property values** | needs `dataSensitivity=sensitive` + `*.sensitive.read.v2` scopes (Enterprise) | ⚠️ **silently omitted today** |
| Property value history | `propertiesWithHistory` | ✅ optional (`EXPORT_PROPERTY_HISTORY`) |
| Property validation rules | `/crm/property-validations/2026-09/{objectTypeId}` | ✅ `crm.meta.property_validations` |
| Pipelines + stages | pipelines API | ✅ |
| Pipeline / stage audit history | `.../{pipelineId}/audit` | ✅ `crm.meta.pipeline_audit` |
| Pipeline rules, approvals, stage permissions | `/crm/pipelines-rules/2026-09/...` | ✅ `crm.meta.pipeline_rules` (rules + stage edit permissions; needs `crm.pipelines.governance.read`). Approvals are per record and not exported. |
| Associations between records (+ labels) | associations v4 | ✅ |
| Association definitions / limits config | `/crm/associations/2026-09/definitions/configurations/all` | ✅ `crm.meta.association_configs` |
| Custom object schemas | schemas API | ✅ |
| Object activation status | `/crm/object-library/2026-09/enablement` | ✅ `crm.meta.object_enablement` |
| Object tags (tag definitions) | `/crm/object-tags/2026-09/{objectTypeId}` | ✅ `crm.meta.object_tags` ("not available for public use" for Service Keys today) |
| Owners (active + deactivated) | owners API | ✅ |
| Lists / segments + memberships | lists API | ✅ |
| List folders, list size history | lists API | ✅ `crm.meta.list_folders`, `crm.meta.list_size_history` |
| Imports history + errors | `/crm/imports/2026-09` (only imports made by the same app) | ✅ `crm.meta.imports`, `crm.meta.import_errors` (needs `crm.import`) |
| Duplicates + dedupe rules | data quality API (beta) | ✅ `crm.meta.duplicates`, `crm.meta.duplicate_rules` (beta; "not available for public use" on the test portal) |
| Limits & usage | `/crm/limits/2026-09/...` | ✅ `crm.meta.limits` |
| Auto-association settings | beta | ✅ `crm.meta.auto_associations` (beta; "not available for public use" on the test portal) |
| Merge history | `hs_merged_object_ids` property only | ⚠️ via properties |
| Saved views / filters | — | 🚫 |
| Record timeline as a whole | — | 🚫 (rebuild from activities, events, history) |

## 4. Marketing

| Data | API | Tier | Script |
|---|---|---|---|
| Marketing emails (content, settings, stats) | `/marketing/v3/emails?includeStats` | Marketing | ✅ |
| Email revisions, drafts, A/B variants | marketing emails 2026-09 | Marketing | ✅ `marketing.email_revisions`, `marketing.email_drafts`, `marketing.email_ab_variants` |
| Email statistics over time (histogram) | `/marketing/emails/2026-09/statistics/...` | Marketing | ✅ `marketing.email_statistics` (daily, in 729-day windows from `HISTORY_START_YEAR`) |
| **Email events** (sent / delivered / open / click / bounce / unsubscribe per recipient) | legacy `/email/public/v1/events` | Marketing | ✅ `marketing.email_events`, plus `marketing.email_campaigns` / `marketing.email_campaign_details` |
| Subscription types | communication preferences definitions | All | ✅ |
| **Per-contact subscription / consent status** | `/communication-preferences/.../statuses/batch/read` (batch: Marketing Ent; otherwise per contact) | Marketing | ✅ `marketing.subscription_statuses` (batch API on Marketing Enterprise, otherwise one call per contact) |
| Campaigns | campaigns API | Marketing Pro | ✅ |
| Campaign assets, budget, spend, revenue/contacts reports | campaigns 2026-09 | Marketing Pro | ✅ `marketing.campaign_details` (assets of every type, budget totals, metrics, revenue) |
| Forms (definitions) + submissions | forms v3 + form-integrations v1 | All | ✅ |
| Marketing events + participations | marketing events API | All | ✅ `marketing.events`, `marketing.event_participations` |
| Lead / contact scoring configs | lead-scoring (beta) | Pro | ✅ `marketing.lead_scoring` (beta; "not available for public use" today). Score values are exported as properties. |
| AEO prompts / runs / recommendations | `/marketing/aeo/2027-03-beta` | — | ✅ `marketing.aeo.*` (needs `marketing.aeo.read`) |
| Transactional email SMTP tokens | transactional API | add-on | ⛔ credentials, deliberately not exported |
| Social posts / channels | legacy `/broadcast/v1` (deprecated) | Marketing | ✅ `marketing.social_channels`, `marketing.social_posts` (legacy API; needs the `social` scope, Marketing Pro) |
| Ads (accounts, campaigns, audiences) | — | Marketing | 🚫 UI export |
| SEO recommendations | — | Content | 🚫 UI export |
| CTAs (new + legacy) | — (JS SDK only) | Marketing | 🚫 UI export |
| Marketing SMS | — | Marketing | 🚫 UI export |
| UTM / tracking URLs | — | — | 🚫 |
| Buyer intent signals | — (MCP only) | — | 🚫 |

## 5. Sales tools

| Data | API | Tier | Script |
|---|---|---|---|
| Sequences (definitions, steps) | `/automation/sequences/2026-09/...` | Sales/Service Pro | ✅ `sales.sequences` (needs `automation.sequences.read`, Sales/Service Pro) |
| Sequence enrollments | per contact, current status only | Sales/Service Pro | ✅ `sales.sequence_enrollments` (one call per contact; `EXPORT_PER_CONTACT`) |
| Sales email templates + folders | `/automation/email-templates/2026-09` | — | ✅ `sales.email_templates` ("not available for public use" for Service Keys today) |
| Meeting scheduling links | `/scheduler/2026-09/meetings/meeting-links` | All | ✅ `sales.meeting_links` |
| Snippets | — | — | 🚫 |
| Documents (+ views) | — | — | 🚫 UI only |
| Playbooks | — | — | 🚫 |
| Coaching playlists, sales workspace, prospects | — | — | 🚫 |

## 6. Service

| Data | API | Tier | Script |
|---|---|---|---|
| Inbox conversations (threads, messages, inboxes, channels) | conversations API | Service | ✅ |
| Knowledge base (articles, categories, tags, drafts) | `/cms/knowledge-base/2027-03-beta` | Service Pro | ✅ `cms.knowledge_base.*` (beta; needs `cms.knowledge_base.articles.read`, Service Pro) |
| Survey responses | `feedback_submissions` | Service Pro | ✅ |
| Survey definitions (NPS/CSAT/CES) | — | Service Pro | 🚫 |
| Chatflows / bots | — | — | 🚫 |
| SLAs, help desk settings, customer portal | — | — | 🚫 |
| Breeze customer agent config + knowledge sources | — | — | 🚫 |

## 7. Website / CMS

| Data | API | Script |
|---|---|---|
| Themes, templates, modules, CSS/JS (Design Manager) | source code API | ✅ |
| Site pages, landing pages, folders | pages API | ✅ |
| Blog posts, authors, tags, blog settings | blogs API | ✅ |
| Page / post revisions, drafts, language variants, A/B tests | pages & blogs 2026-09 | ✅ `cms.*.revisions`, `cms.*.drafts`. Language and A/B variants are separate pages in the page lists. |
| HubDB tables + rows (published + draft) | HubDB API | ✅ |
| URL redirects, domains | ✅ | ✅ |
| URL mappings | `/cms/url-mappings/2026-09` | ✅ `cms.url_mappings` ("not available for public use" on the test portal) |
| Blog comments | legacy `/comments/v3/comments` | ✅ `cms.blog_comments` |
| CMS content audit log | `/cms/audit-logs/2026-09` (Content Ent) | ⛔ audit log, deliberately not exported |
| Legacy (v4) modules | legacy `/content/api/v4/custom_widgets` | ✅ `cms.legacy_modules` |
| Media Bridge objects | Media Bridge API | ⚠️ exported as custom objects if HubSpot lists their schemas; the Media Bridge API itself is per app |
| Design-manager serverless functions | source code API (unconfirmed) | ⚠️ (stop running 2027-02-01) |
| Navigation menus, site settings, sitemap | — | 🚫 |
| Memberships / private content activity | — | 🚫 UI export |
| Podcasts, video, case studies | unconfirmed (video files likely in File Manager) | ⚠️ via files |

## 8. Files

| Data | API | Script |
|---|---|---|
| File Manager files + folders (metadata + contents) | files API | ✅ |
| Hidden files (CRM attachments) | files API by ID (`files.ui_hidden.read`) | ✅ |

## 9. Automation

| Data | API | Script |
|---|---|---|
| Workflows (definitions) | legacy v4 flows; new beta Workflows API | ✅ (legacy v4) |
| Workflow revisions | beta | ✅ `marketing.workflows.revisions` (beta path unconfirmed; needs `workflows.all.read`) |
| Contact workflows v3 + performance | legacy v3 | ✅ `marketing.workflows_v3` (+ details; needs the `automation` scope). Performance stats not exported. |
| Workflow enrollment / run history | beta `workflows-reporting`; legacy v2 per contact (current only) | 🚫 no API lists enrollment history (only current runs per record) |
| Custom workflow action definitions (apps) | `automation/actions/v4` (app-scoped) | 🚫 readable only by the app that defined them |
| Data quality automation | — | 🚫 |

## 10. Analytics, events and reporting

| Data | API | Script |
|---|---|---|
| Behavioral event occurrences (page views `e_visited_page`, custom events, etc.) | events API | ✅ |
| Custom event definitions | event definitions API | ✅ |
| Web / traffic analytics (sources, pages, totals) | legacy `/analytics/v2/reports` | ✅ `analytics.web` (monthly, 14 breakdowns; needs `business-intelligence`) |
| Reports & dashboards (metadata + data export) | `/analytics/reporting/2027-03-beta` | ✅ `analytics.reports`, `analytics.dashboards`, `analytics.report_tags` (beta; needs `reporting.full.read`) |
| Attribution reports | — (campaign revenue report only) | 🚫 / ⚠️ |
| Datasets | — | 🚫 |
| Ad-hoc SQL (HubSQL) | beta | — (query tool, not data) |

## 11. Commerce settings

| Data | API | Script |
|---|---|---|
| Payment links | `/commerce/payment-links/2026-09` | ✅ `commerce.payment_links` |
| Tax rates | `/tax-rates/2026-09` | ✅ `commerce.tax_rates` |
| Payment settings / checkout config | beta | 🚫 no confirmed public read API |
| Payout reports, credit memos, invoice templates | — | 🚫 |

## 12. Account, users and security

| Data | API | Script |
|---|---|---|
| Users, teams, roles (permission sets) | settings API | ⛔ |
| Seats | `/settings/users/2026-09/seats` | ⛔ account data, deliberately not exported |
| Team members | `/settings/teams/2026-09/{id}/members` | ⛔ account data, deliberately not exported |
| Brands (business units) | per user | ✅ `settings.business_units` (needs `business_units_view.read`, Brands add-on) |
| Currencies + exchange rates (incl. historical) | `/settings/currencies/2026-09` | ✅ `settings.currencies`, `settings.exchange_rate_history` |
| Account details | `/account-info/v3/details` | ⛔ |
| Audit logs, login activity, security activity | account activity API (audit logs: Enterprise) | ⛔ |
| API usage | `/account-info/.../api-usage` | ⛔ account data, deliberately not exported |
| Data sync connections + field mappings | beta (Data Hub) | ✅ `settings.data_sync`, `settings.data_sync_mappings` (beta; needs `data_sync.read`) |
| Webhook subscriptions | per app only | 🚫 account-wide |
| Connected apps, private apps / service keys, email sending domains, IP/security settings, approvals, tracking code, consent banner | — | 🚫 |
| Sandboxes | — | 🚫 |

## 13. AI

| Data | API | Script |
|---|---|---|
| Call / meeting summaries | notetaker API, `hs_call_summary` property | ⚠️ property only |
| Breeze agents, knowledge sources, AI-generated content | — | 🚫 |

---

## Why a step can still be skipped

Every item above with an API now has an export step. Whether a step gets data depends on
the customer's portal and key, and the run says which applies to each skipped step
(`MISSING SCOPES` at the end of the log, `missing_scopes` in `_manifest.json`):

1. **Missing scope (fixable).** HubSpot answers "This app hasn't been granted all required
   scopes" or names the scope. Tick that scope on the Service Key and run
   `run --retry-skipped` with the same `RUN_ID`.
2. **Plan doesn't include it.** The scope is greyed out on the key screen, or HubSpot says
   "This portal does not have access to …". Nothing to fix on our side; the data doesn't
   exist on that plan.
3. **Not offered to Service Keys.** HubSpot answers "The scope needed for this API call
   isn't available for public use". No key setting fixes this; only HubSpot can.

**Test portal results** (free plan, read-only Service Key, run of 2026-12-03):

| Result | Steps |
|---|---|
| Exported | CRM users, quote templates, contracts, projects; property validations, pipeline audit history, association configs, object activation, list folders, list size history, CRM limits; call dispositions; email revisions, drafts, statistics, events, campaigns; subscription status for every contact; marketing event participations; page revisions and drafts; legacy modules; blog comments; meeting links; tax rates; payment links; currencies |
| 1 · Missing scope on the key | imports (`crm.import`), sequences + enrollments (`automation.sequences.read`), pipeline rules (`crm.pipelines.governance.read`), AEO (`marketing.aeo.read`), data sync (`data_sync.read`), brands (`business_units_view.read`) |
| 2 · Not on the free plan | leads, goals, feedback submissions, partner clients/services, HubDB, campaigns, workflows (v4 and v3), behavioral events, social, knowledge base, web analytics, reports & dashboards, Notetaker recaps |
| 3 · Not offered to Service Keys | price books, forecasts (+ types, submissions), deal splits, object tags, duplicates, auto-associations, lead scoring, sales email templates, URL mappings and URL redirects, event occurrences |

A step with no data on the portal (e.g. no recurring tasks, no transcripts) finishes as
`done` with 0 records.

No API at all (UI export or nothing): ads, SEO, CTAs, marketing SMS, documents, snippets, playbooks, survey definitions, chatflows, SLAs, menus/site settings, saved views, datasets, connected apps and most account settings.

# HubSpot data inventory

Everything a HubSpot account holds, whether HubSpot exposes it through an API, and whether
our export script (`hubspot_export`) exports it today. Checked against developers.hubspot.com
and knowledge.hubspot.com on 2026-12-02.

**Script column:**
- ✅ exported
- ⚠️ partly exported
- ❌ API exists, script doesn't export it yet
- 🚫 no public API (UI export only, or no export at all)
- ⛔ deliberately not exported (account and security data)

**API versions.**
- Current stable API is `2026-09`. `2027-03-beta` is in preview.
- v1–v4 are "legacy" and lose support in **September 2027**.
- The script currently uses legacy v3/v4 paths, so it works today but needs migrating before then.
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
| Quote templates | 0-64 `quote_templates` (ID unconfirmed) | Revenue Hub | ❌ |
| Invoices | 0-53 `invoices` | Commerce | ✅ |
| Subscriptions (commerce) | 0-69 `subscriptions` | HubSpot payments / Stripe | ✅ |
| Payments | 0-101 `commerce_payments` | HubSpot payments / Stripe | ✅ |
| Orders | 0-123 `orders` | All | ✅ |
| Carts | 0-142 `carts` | All | ✅ |
| Discounts / fees / taxes | 0-84 / 0-85 / 0-86 | All | ✅ |
| Contracts | `contracts` | Revenue Hub Pro | ❌ |
| Price books, price book items | `price_books`, `price_book_items` | Revenue Hub Pro | ❌ |
| Goals | 0-74 `goal_targets` | Sales Starter / Service Pro | ✅ |
| Forecasts (+ submission history, forecast types) | `forecasts`; `/forecast-submissions/.../events` | Sales/Service Pro | ❌ |
| Deal splits | `/deal-splits/2026-09/batch/read` (per deal) | Sales Enterprise | ❌ |
| Feedback submissions (survey responses) | 0-19 `feedback_submissions` | Service Pro | ✅ |
| Appointments / courses / listings / services | 0-421 / 0-410 / 0-420 / 0-162 | All, must be activated | ✅ |
| Projects | 0-970 `projects` | All, must be activated | ❌ |
| Users (CRM object) | 0-115 `users` | All | ❌ |
| Partner clients / partner services | `partner_clients`, `partner_services` | Solutions Partners only | ❌ |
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
| Call recordings (audio) | `hs_call_recording_url` property | All | ⚠️ URL only, audio not downloaded |
| Call transcripts | `/crm/extensions/calling/2026-09/transcripts/{id}` (by ID) | Conversation Intelligence | ❌ |
| Meeting / call AI recap (summary, action items) | `/notetaker/2026-09/conversation/recap/{type}/{id}` | Sales/Service Pro | ❌ |
| Call dispositions (outcome labels) | legacy `/calling/v1/dispositions` | All | ❌ |
| Recurring task series | `/crm/task-series/2026-09/{taskId}` | Sales/Service Starter | ❌ |
| Legacy engagements view | `/engagements/v1/engagements/paged` | All | — (same data as above) |

## 3. CRM structure and metadata

| Data | API | Script |
|---|---|---|
| Properties + property groups | properties API | ✅ |
| **Sensitive / highly sensitive property values** | needs `dataSensitivity=sensitive` + `*.sensitive.read.v2` scopes (Enterprise) | ⚠️ **silently omitted today** |
| Property value history | `propertiesWithHistory` | ✅ optional (`EXPORT_PROPERTY_HISTORY`) |
| Property validation rules | `/crm/property-validations/2026-09/{objectTypeId}` | ❌ |
| Pipelines + stages | pipelines API | ✅ |
| Pipeline / stage audit history | `.../{pipelineId}/audit` | ❌ |
| Pipeline rules, approvals, stage permissions | `/crm/pipelines-rules/2026-09/...` | ❌ |
| Associations between records (+ labels) | associations v4 | ✅ |
| Association definitions / limits config | `/crm/associations/2026-09/definitions/configurations/all` | ❌ |
| Custom object schemas | schemas API | ✅ |
| Object activation status | `/crm/object-library/2026-09/enablement` | ❌ (script skips unactivated objects by error instead) |
| Object tags (tag definitions) | `/crm/object-tags/2026-09/{objectTypeId}` | ❌ |
| Owners (active + deactivated) | owners API | ✅ |
| Lists / segments + memberships | lists API | ✅ |
| List folders, list size history | lists API | ❌ |
| Imports history + errors | `/crm/imports/2026-09` (only imports made by the same app) | ❌ |
| Duplicates + dedupe rules | data quality API (beta) | ❌ |
| Limits & usage | `/crm/limits/2026-09/...` | ❌ |
| Auto-association settings | beta | ❌ |
| Merge history | `hs_merged_object_ids` property only | ⚠️ via properties |
| Saved views / filters | — | 🚫 |
| Record timeline as a whole | — | 🚫 (rebuild from activities, events, history) |

## 4. Marketing

| Data | API | Tier | Script |
|---|---|---|---|
| Marketing emails (content, settings, stats) | `/marketing/v3/emails?includeStats` | Marketing | ✅ |
| Email revisions, drafts, A/B variants | marketing emails 2026-09 | Marketing | ❌ |
| Email statistics over time (histogram) | `/marketing/emails/2026-09/statistics/...` | Marketing | ❌ |
| **Email events** (sent / delivered / open / click / bounce / unsubscribe per recipient) | legacy `/email/public/v1/events` | Marketing | ❌ **biggest gap** |
| Subscription types | communication preferences definitions | All | ✅ |
| **Per-contact subscription / consent status** | `/communication-preferences/.../statuses/batch/read` (batch: Marketing Ent; otherwise per contact) | Marketing | ❌ |
| Campaigns | campaigns API | Marketing Pro | ✅ |
| Campaign assets, budget, spend, revenue/contacts reports | campaigns 2026-09 | Marketing Pro | ❌ |
| Forms (definitions) + submissions | forms v3 + form-integrations v1 | All | ✅ |
| Marketing events + participations | marketing events API | All | ⚠️ events yes, participations no |
| Lead / contact scoring configs | lead-scoring (beta) | Pro | ❌ (score values are exported as properties) |
| AEO prompts / runs / recommendations | `/marketing/aeo/2027-03-beta` | — | ❌ |
| Transactional email SMTP tokens | transactional API | add-on | ❌ |
| Social posts / channels | legacy `/broadcast/v1` (deprecated) | Marketing | ❌ |
| Ads (accounts, campaigns, audiences) | — | Marketing | 🚫 UI export |
| SEO recommendations | — | Content | 🚫 UI export |
| CTAs (new + legacy) | — (JS SDK only) | Marketing | 🚫 UI export |
| Marketing SMS | — | Marketing | 🚫 UI export |
| UTM / tracking URLs | — | — | 🚫 |
| Buyer intent signals | — (MCP only) | — | 🚫 |

## 5. Sales tools

| Data | API | Tier | Script |
|---|---|---|---|
| Sequences (definitions, steps) | `/automation/sequences/2026-09/...` | Sales/Service Pro | ❌ |
| Sequence enrollments | per contact, current status only | Sales/Service Pro | ❌ |
| Sales email templates + folders | `/automation/email-templates/2026-09` | — | ❌ |
| Meeting scheduling links | `/scheduler/2026-09/meetings/meeting-links` | All | ❌ |
| Snippets | — | — | 🚫 |
| Documents (+ views) | — | — | 🚫 UI only |
| Playbooks | — | — | 🚫 |
| Coaching playlists, sales workspace, prospects | — | — | 🚫 |

## 6. Service

| Data | API | Tier | Script |
|---|---|---|---|
| Inbox conversations (threads, messages, inboxes, channels) | conversations API | Service | ✅ |
| Knowledge base (articles, categories, tags, drafts) | `/cms/knowledge-base/2027-03-beta` | Service Pro | ❌ |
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
| Page / post revisions, drafts, language variants, A/B tests | pages & blogs 2026-09 | ❌ (current version only) |
| HubDB tables + rows (published + draft) | HubDB API | ✅ |
| URL redirects, domains | ✅ | ✅ |
| URL mappings | `/cms/url-mappings/2026-09` | ❌ |
| Blog comments | legacy `/comments/v3/comments` | ❌ |
| CMS content audit log | `/cms/audit-logs/2026-09` (Content Ent) | ❌ |
| Legacy (v4) modules | legacy `/content/api/v4/custom_widgets` | ❌ |
| Media Bridge objects | Media Bridge API | ❌ |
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
| Workflow revisions | beta | ❌ |
| Contact workflows v3 + performance | legacy v3 | ❌ |
| Workflow enrollment / run history | beta `workflows-reporting`; legacy v2 per contact (current only) | ❌ (UI keeps 180 days of logs) |
| Custom workflow action definitions (apps) | `automation/actions/v4` (app-scoped) | ❌ |
| Data quality automation | — | 🚫 |

## 10. Analytics, events and reporting

| Data | API | Script |
|---|---|---|
| Behavioral event occurrences (page views `e_visited_page`, custom events, etc.) | events API | ✅ |
| Custom event definitions | event definitions API | ✅ |
| Web / traffic analytics (sources, pages, totals) | legacy `/analytics/v2/reports` | ❌ |
| Reports & dashboards (metadata + data export) | `/analytics/reporting/2027-03-beta` | ❌ |
| Attribution reports | — (campaign revenue report only) | 🚫 / ⚠️ |
| Datasets | — | 🚫 |
| Ad-hoc SQL (HubSQL) | beta | — (query tool, not data) |

## 11. Commerce settings

| Data | API | Script |
|---|---|---|
| Payment links | `/commerce/payment-links/2026-09` | ❌ |
| Tax rates | `/tax-rates/2026-09` | ❌ |
| Payment settings / checkout config | beta | ❌ |
| Payout reports, credit memos, invoice templates | — | 🚫 |

## 12. Account, users and security

| Data | API | Script |
|---|---|---|
| Users, teams, roles (permission sets) | settings API | ⛔ |
| Seats | `/settings/users/2026-09/seats` | ❌ |
| Team members | `/settings/teams/2026-09/{id}/members` | ❌ |
| Brands (business units) | per user | ❌ |
| Currencies + exchange rates (incl. historical) | `/settings/currencies/2026-09` | ❌ |
| Account details | `/account-info/v3/details` | ⛔ |
| Audit logs, login activity, security activity | account activity API (audit logs: Enterprise) | ⛔ |
| API usage | `/account-info/.../api-usage` | ❌ |
| Data sync connections + field mappings | beta (Data Hub) | ❌ |
| Webhook subscriptions | per app only | 🚫 account-wide |
| Connected apps, private apps / service keys, email sending domains, IP/security settings, approvals, tracking code, consent banner | — | 🚫 |
| Sandboxes | — | 🚫 |

## 13. AI

| Data | API | Script |
|---|---|---|
| Call / meeting summaries | notetaker API, `hs_call_summary` property | ⚠️ property only |
| Breeze agents, knowledge sources, AI-generated content | — | 🚫 |

---

## Biggest gaps in the script, by value

1. **Email events.** Marketing email events (opens, clicks, bounces, unsubscribes) per recipient. This is the only source of that history; legacy v1 only.
2. **Per-contact subscription/consent status.** Legally important if you migrate off HubSpot.
3. **Sensitive property values.** These are silently missing unless the key has the sensitive-data scopes and the script requests them.
4. **Missing CRM objects:** projects, users (0-115), contracts, price books, quote templates, forecasts, deal splits, partner clients/services.
5. **Sales tools:** sequences, email templates, meeting links.
6. **Knowledge base articles** (beta API).
7. **Web analytics v2, blog comments, page/post revisions, URL mappings, content audit.**
8. **Smaller metadata:** currencies, property validations, pipeline audit/rules, object tags, imports history, seats, team members, payment links, tax rates.
9. **Beta-only areas:** reports & dashboards metadata, workflow revisions/run history, lead scoring, duplicates, data sync.

No API at all (UI export or nothing): ads, SEO, CTAs, marketing SMS, documents, snippets, playbooks, survey definitions, chatflows, SLAs, menus/site settings, saved views, datasets, connected apps and most account settings.

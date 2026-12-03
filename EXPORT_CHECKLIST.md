# Export checklist

After an export runs for a customer, tick off each item once it's present in
`<S3_URI>/hubspot/<RUN_ID>/`. Items marked *(plan)* exist only if the customer's HubSpot plan includes
them. Items marked *(not offered)* are refused to every Service Key today ("not available for
public use"); expect them to be missing.

## CRM records
- [ ] Contacts
- [ ] Companies
- [ ] Deals
- [ ] Tickets
- [ ] Leads *(plan)*
- [ ] Products
- [ ] Line items
- [ ] Quotes
- [ ] Invoices, subscriptions, payments, orders, carts *(plan)*
- [ ] Goals *(plan)*
- [ ] Feedback submissions *(plan)*
- [ ] Appointments, courses, listings, services *(plan)*
- [ ] Custom objects (each one) *(plan)*
- [ ] Contracts *(plan)*
- [ ] Quote templates
- [ ] Projects *(plan)*
- [ ] CRM users
- [ ] Partner clients, partner services *(plan)*
- [ ] Price books, price book items *(not offered)*
- [ ] Forecasts, forecast types, forecast submissions *(not offered)*
- [ ] Deal splits *(not offered)*
- [ ] Deleted records still in the recycle bin
- [ ] Owners

## Activities
- [ ] Notes
- [ ] Tasks
- [ ] Emails
- [ ] Calls
- [ ] Meetings
- [ ] Communications (SMS, WhatsApp, LinkedIn)
- [ ] Postal mail
- [ ] Call and meeting recordings (audio)
- [ ] Call transcripts *(plan)*
- [ ] Call and meeting recaps *(plan)*
- [ ] Call dispositions
- [ ] Recurring task series

## Properties and pipelines
- [ ] Property definitions for each object (including custom properties)
- [ ] Property groups
- [ ] Pipelines and stages (deals, tickets, other objects)
- [ ] Property validation rules
- [ ] Pipeline and stage audit history
- [ ] Pipeline rules and stage edit permissions *(plan)*
- [ ] Object activation status
- [ ] Object tags *(not offered)*
- [ ] CRM limits and usage

## CRM data management
- [ ] List folders and list size history
- [ ] Imports and import errors
- [ ] Duplicates and dedupe rules *(not offered)*
- [ ] Auto-association settings *(not offered)*

## Associations
- [ ] Links between records (contacts ↔ companies, deals, tickets; activities ↔ records)
- [ ] Association labels, including custom labels
- [ ] Association configurations (limits)

## Files
- [ ] File Manager files (the files themselves)
- [ ] File details (name, folder, size, access)
- [ ] Folder structure
- [ ] Attachments on activities

## Conversations
- [ ] Inboxes
- [ ] Channels and channel accounts
- [ ] Threads (open and archived)
- [ ] Messages

## Website / CMS
- [ ] Design Manager source (themes, templates, modules, CSS, JS)
- [ ] Site pages
- [ ] Landing pages
- [ ] Blog posts, authors, tags
- [ ] Domains
- [ ] Page and blog post revisions and drafts
- [ ] Blog comments
- [ ] Legacy modules
- [ ] HubDB tables and rows *(plan)*
- [ ] URL redirects, URL mappings *(not offered)*
- [ ] Knowledge base articles, categories, tags *(plan)*

## Marketing
- [ ] Marketing emails
- [ ] Email revisions, drafts, A/B variants
- [ ] Email statistics over time
- [ ] Email events per recipient (sent, opened, clicked, bounced, unsubscribed)
- [ ] Email campaigns
- [ ] Subscription status of every contact
- [ ] Forms
- [ ] Form submissions
- [ ] Lists and list members
- [ ] Marketing events and participations
- [ ] Campaigns, with assets, budget and reports *(plan)*
- [ ] Workflows, with revisions, and legacy workflows *(plan)*
- [ ] Subscription types
- [ ] Social channels and posts *(plan)*
- [ ] AEO prompts, runs, recommendations *(plan)*
- [ ] Lead scoring *(not offered)*

## Sales tools
- [ ] Sequences and sequence enrollments *(plan)*
- [ ] Meeting scheduling links
- [ ] Sales email templates *(not offered)*

## Events and analytics
- [ ] Custom behavioral event definitions *(plan)*
- [ ] Web analytics (traffic sources, pages, UTM) *(plan)*
- [ ] Reports and dashboards *(plan)*

## Commerce and settings
- [ ] Tax rates
- [ ] Payment links
- [ ] Currencies and exchange rates
- [ ] Brands (business units) *(plan)*
- [ ] Data sync connections and field mappings *(plan)*

## Run
- [ ] `_manifest.json` (export summary)
- [ ] Run log in `_logs/`

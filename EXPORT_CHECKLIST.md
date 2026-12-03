# Export checklist

After an export runs for a customer, tick off each item once it's present in
`<S3_URI>/<RUN_ID>/`. Items marked *(plan)* exist only if the customer's HubSpot plan includes
them.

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

## Properties and pipelines
- [ ] Property definitions for each object (including custom properties)
- [ ] Property groups
- [ ] Pipelines and stages (deals, tickets, other objects)

## Associations
- [ ] Links between records (contacts ↔ companies, deals, tickets; activities ↔ records)
- [ ] Association labels, including custom labels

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
- [ ] HubDB tables and rows *(plan)*
- [ ] URL redirects *(plan)*

## Marketing
- [ ] Marketing emails
- [ ] Forms
- [ ] Form submissions
- [ ] Lists and list members
- [ ] Marketing events
- [ ] Campaigns *(plan)*
- [ ] Workflows *(plan)*
- [ ] Subscription types

## Events
- [ ] Custom behavioral event definitions *(plan)*

## Account and security
- [ ] Account details
- [ ] Users
- [ ] Teams
- [ ] Roles *(plan)*
- [ ] Login activity
- [ ] Security activity
- [ ] Audit logs *(plan)*

## Run
- [ ] `_manifest.json` (export summary)
- [ ] Run log in `_logs/`

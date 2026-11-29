# Changelog

## 2026-11-29 — Faster fee collection
- Student fee accounts now show batch membership, joining date, billing terms, paid/pending history and a direct Collect fee action for unpaid bills.
- Added a dated, reasoned pre-billing tuition waiver for an agreed joining concession; corrected billing-term locking after a waiver or invoice.
- Fee-student, invoice, people and public-centre searches now refresh results while typing. The office invoice form defaults to the outstanding amount and Cash.

## 2026-11-29 — Student fee collection and test gateway
- Added student fee search and period account pages, monthly/two-month/quarterly schedules, idempotent due-invoice generation and batch links to overall student fee balances.
- Added per-centre encrypted Razorpay test settings, office/public hosted test checkout, QR, signed webhook and provider-status verification. Partial cash then test online collection is supported against one invoice; unresolved provider attempts block duplicate collection.
- Documented supported provider, researched alternatives, local setup and production limits in `docs/PAYMENT_GATEWAYS.md`.

## 2026-11-29 — Configurable daily attendance
- Added list and responsive card views with optional photos/details, four one-tap status choices, color-coded states, visible-roster bulk present/absent, and undo before save.
- Saved display choices per member and institute with Reset format. View changes do not write attendance; photos use a private route and binary data is omitted from roster queries.

## 2026-11-29 — Clearer assignment controls
- Replaced the large native multi-select boxes in Add/Edit person and Add/Edit batch with compact scrollable lists. Each batch, additional teacher and student has a labeled on/off control; current selections remain visible when editing. The lead teacher is hidden from the additional-teacher list.

## Unreleased — 2026-11-28
- Started CentreDesk Django multi-tenant education-management MVP.
- Added domain models, permission gates, transactional services and workflow handlers.
- Added maintained agent instructions, implementation plan, architecture decisions, verification record and resumable handoff.
- Completed responsive dashboard, records, batches, schedule, attendance, invoice/receipt, team, subscription and activity pages.
- Added migrations, repeat-safe local demo seed, startup/check scripts, Docker examples and SQLite/PostgreSQL CI configuration.
- Added 48 tests; final PostgreSQL suite passes all 48, SQLite passes 46 with 2 deliberate concurrency skips.
- Fixed stale subscription entitlement caching, default attendance date submission, and direct-service tenant reassignment.
- Verified selected desktop/mobile browser workflows and documented exact verification limits.
- Added setup, architecture, deployment and integration guides; refreshed plan and agent handoff.
- Created the private krishna-chaitanya29/centredesk GitHub repository at the user’s request; prepared source and maintained Markdown documentation for version control.
- Pushed all 67 source/documentation files to private GitHub main; verified remote revision and successful PostgreSQL/SQLite GitHub Actions checks.
- Added a guarded private SSH-tunnel staging mode for an Oracle deployment without a domain, and recorded OCI setup state.
- Switched current deployment plan to local app plus private OCI Object Storage backups. Added encrypted backup and separate-file restore scripts; verified upload, download, decryption and SQLite integrity.
- Connected the user's Desktop/centredesk folder to the private GitHub main branch, updated it to current source, preserved local instrument files, and migrated ignored Oracle backup settings.
- Preserved prior successful local Docker Compose verification in the testing record.
- Added centre-specific QR payment links and a public, read-only fee lookup; checkout awaits a verified payment gateway.
- Made attendance student-first with quick search, bulk marking that preserves existing statuses, progress count and mobile rows.
- Bundled Impeccable and Hallmark design skills for future coding agents and recorded the public-portal decisions.
- Added optional per-centre manual WhatsApp number, recipient opt-in, receipt and one-person announcement drafts, plus a public contact link. No messages are sent by the app; automatic API and OTP delivery remain future work.
- Replaced public code/phone lookup with name, roll or full-phone search and a phone-confirmed student profile showing pending invoices and payment history. Added optional father name and processed private photo upload.
- Installed the Impeccable Codex design hook and committed its project configuration; the setup doctor now reports no findings.
- Added sequential centre-prefixed person codes, optional batch assignments for students/teachers/staff, agreed student fee, one required guardian field, optional school roll and Aadhaar last four digits, active/inactive history, and compressed camera/upload photos.
- Added multiple teachers and student selection in batch editing, removed seat capacity, and added teacher daily status to batch and schedule views.
- Added centre, batch and person attendance history with weekly/monthly views; moved WhatsApp permission management to the WhatsApp page.

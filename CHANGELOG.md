## 2026-12-01 — Clearer records, fee ledger and batch deletion
- Added batch names and colored active status to compact People rows; refined schedule metadata, attendance controls, table separators and fee-batch interaction states.
- Made invoice ledger mobile-first with student, balance, due date, state and collection action visible without horizontal scrolling; moved the student name ahead of invoice number in the desktop table.
- Added a guarded Delete batch action on Edit batch. Batches with enrollments or class sessions remain protected.

## 2026-12-01 — Grindgram-inspired visual polish
- Refined the existing application with a dark navigation frame, blue/violet emphasis, a distinct overview hero, clearer headings, and restrained interaction feedback. Kept all current workflows and routes.
- Checked owner navigation, forms, finance and public payment layouts on phone and desktop; widened the Fees heading at medium desktop widths.

## 2026-12-01 — Responsive UI and dark mode
- Added browser-saved light/dark appearance across workspace, finance, public, authentication and platform templates.
- Added compact People and Schedule records on narrow screens, preserving details and actions; improved Fees tablet heading, checkbox/toggle rows, and public fee header privacy.
- Replaced a fixed 30-day attendance test expectation with the selected month length.

# Changelog

## 2026-12-01 — Pre-production security and operations pass

- Gate public student fee details, photos and online-payment routes behind a short-lived registered-phone check; hide guardian details in public search and throttle failed verification.
- Stop repeating new operator-set passwords in success messages.
- Add `/health/ready/`, a read-only `preproduction_check` command, and a six-area release-gate record in `docs/PREPRODUCTION.md`.


## Unreleased — 2026-12-01, operator-managed public pages

- Superusers can edit the five footer pages from Platform → Public pages. The current public text remains until an operator publishes an override; saved text is rendered safely as paragraphs.
- Contact email, phone and address can be updated with the page content. The editor records who last changed a page and when.
- Reordered operator home around institute review and quick tasks, added mobile institute/team/activity records and a compact account menu; desktop tables remain.

## Unreleased — 2026-12-01, cross-page color hierarchy

- Added semantic blue, violet, green, amber and rose emphasis to metrics, financial balances, record identities, attendance summaries and setup panels. Text labels retain meaning without relying on color alone.
- Gave subscription tiers, team access, WhatsApp, gateway, billing and collection panels distinct but restrained cues in light and dark modes. No backend, payment or permission behavior changed.

## Unreleased — 2026-11-30 (activity and mobile header)
- Replaced the narrow-screen account bar with a three-line account menu containing password, institute switch and sign-out actions.
- Made centre Activity log rows load only after an explicit request, with a close action to return to the quiet landing state.

## Unreleased — 2026-11-30
- Completed attendance rosters now reopen as saved summaries with status totals, individual marks and an Edit attendance action; partial rosters remain editable.
- Mobile navigation shows the current page and keeps its active section in view, including related detail and record forms.

## 2026-11-30 — Cross-page product design refinement
- Changed fee batch summaries, batch roster and student payment history from repeated standalone cards to quieter row groups; made student search results a contiguous list.
- Strengthened monetary and table hierarchy, increased button tap targets, and gave the overview's empty schedule a direct action. Preserved existing routes and business logic.
- Removed the Hallmark and Impeccable skill packs and Impeccable hook. Future interface work uses only UI/UX Pro Max; see `docs/DESIGN_AUDIT.md`.

## 2026-11-29 — Precision UI redesign (Impeccable Operate craft pass) & dedicated super-admin login
- Rebuilt `static/app.css` into a structured, token-driven design system (`ui-ux-pro-max` Trust Blue `#2563eb`, Slate `#f8fafc`/`#0f172a`, `Plus Jakarta Sans`, `backdrop-filter` sticky topbar, `tabular-nums` for financial/tabular data, `overflow-x: clip`, `prefers-reduced-motion`, `.break-word`, `max-width: 100%` on file inputs, and 16px mobile input sizing).
- Replaced all Unicode sidebar icons in `templates/base.html` with consistent 1.75px-stroke inline SVG icons; added sticky topbar with subtle backdrop blur and horizontal scrollable pill navigation on tablet/mobile (`<= 1024px`).
- Removed `.eyebrow` kickers and AI-style filler blocks across `login.html`, `home.html`, `dashboard.html`, and all operational templates.
- Added dedicated super-admin login route `/platform/login/` (`PlatformLoginView`) so superusers sign in cleanly without colliding with institute owner sessions.

## 2026-11-29 — Student search batch/fee badges, 1-step public portal & full super-admin centre detail
- Updated `fees.html` `Find a student` results to display each student's assigned batch names, paid/pending totals, and fee status badge (`Paid`, `₹X due`, `No bills`).
- Simplified `/pay/<slug>/` to a fast 1-step lookup without phone verification so families go straight from student search to their fee account and payment link.
- Added `Subscription.custom_student_limit` and `Subscription.offered_note` (migration `0011`), displayed on both the super-admin console and the institute's `/i/<slug>/subscription/` page.
- Added `/platform/institute/<pk>/` (`platform_institute_detail`) showing complete centre details: active/inactive people breakdown, exact photo storage (`KB`/`MB`), DB record counts, revenue totals, gateway/WhatsApp status, team logins (`username`, `email`, `role`, `last_login`, inline password reset), subscription editor, and recent audit log.

## 2026-11-29 — Public policy pages for Razorpay KYC & Safari portal CSRF fix
- Added public, unauthenticated `/terms/`, `/privacy/`, `/shipping/`, `/refunds/`, and `/contact/` pages (`policy_page`, `templates/core/policy.html`) linked in `base.html` footer and configurable via `SUPPORT_EMAIL`, `SUPPORT_PHONE`, and `BUSINESS_ADDRESS`.
- Fixed Safari/WebKit `Origin: null` CSRF rejection on `/pay/<slug>/` by switching `_private_portal_response` `Referrer-Policy` from `no-referrer` to `same-origin`.
- Added regression test for all 5 public policy routes (81 total tests).

## 2026-11-29 — White-label co-branding, zero-SMTP operator provisioning & Docker gateway key
- Updated `base.html` and `app.css` so tenant pages show `<Institute Name>` as the primary navbar/topbar brand with `powered by CentreDesk` underneath.
- Added `provision_institute_for_owner`, `manage.py provision_institute`, and a superuser-only `/platform/` operator console to provision institutes/branches with preferred owner passwords, extend subscriptions (+30 days), and reset passwords without SMTP.
- Added a default local-demo `GATEWAY_ENCRYPTION_KEY` in `compose.yaml` (overridable via environment) so Razorpay test-mode credentials can be saved and tested immediately in Docker.
- Added regression tests covering co-branded navbar rendering, `/platform/` access control/provisioning/password reset, and `provision_institute` CLI (80 total tests).

## 2026-11-29 — Fee operations hub, batch-wise breakdown, split cash+online & controlled confirmation
- Redesigned `fees.html` as an institute fee operations hub with KPI summary cards (total billed, confirmed collected by cash/online/other, outstanding/overdue, pending admin confirmation) and a clickable **Batch-wise fee collection** overview with collection progress bars.
- Added `/i/<slug>/fees/batch/<pk>/` (`batch_fees`) showing student-by-student fee schedules, billed/paid/pending totals, statuses, and direct Collect/Account links.
- Added **Controlled admin confirmation** (`Institute.require_admin_payment_confirmation`, `Payment.status` `confirmed`/`pending_confirmation`/`rejected`, migration `0010`): owners can toggle centre-wide admin confirmation for staff offline collections or staff can hold individual entries; owners confirm/reject from the Fees hub or Invoice page before an official receipt is issued.
- Reworked `invoice.html` (`collect_split_payment` + `PaymentForm`) with **Full cash** and **Split: Cash + Online** presets that record the offline portion and immediately generate a Razorpay test checkout link in one flow.
- Added 3 regression tests (79 total tests: 77 passed on SQLite, 2 PostgreSQL-only).

## 2026-11-29 — Real-time reliability, gateway cancel/reconcile & choice-list search
- Added office cancellation/unlocking for pending or stuck (`creating`/`reconcile`) online payment attempts (`cancel_online_attempt` + `/i/<slug>/online/<token>/cancel/`), and surfaced `creating`/`reconcile` states on the invoice page so staff are not shown a blocked cash form without context.
- Separated public payment portal live-search throttling (60/15m) from strict phone-verification throttling (10/15m), deduplicated identical live queries in `static/app.js`, and added proxy-aware `_client_ip` (honoring `X-Forwarded-For` only when `TRUST_PROXY=1`).
- Hardened person, batch, and waiver integrity in `save_record`: blocked deactivating lead teachers or batches with future sessions, blocked changing `Person.kind` when a `BillingSchedule` or `Attendance` record exists, and blocked moving `joined_on` past an existing `BillingWaiver`.
- Added live client-side search/find filters (`data-choice-filter`) above the toggle lists for **Batches** (Add/Edit person) and **Other teachers** / **Enrolled students** (Add/Edit batch).
- Added 5 regression tests and updated throttling coverage (76 total tests: 74 passed, 2 PostgreSQL-only skipped on SQLite).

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

- Reordered batch fee rows so status and collection actions remain visible on mobile, with financial detail under the student.
- Added semantic dashboard finance accents, shared navigation icon color, and delayed live-search progress feedback without changing server-side search or payment behavior.

- Refined shared text color hierarchy across institute pages: section headings, form labels, table headings, supporting copy and attendance review states now have distinct, readable emphasis in both themes.

- Separated each batch into its own responsive panel and added task-specific SVG icon colors and teacher attendance status colors on the Batches page.

- Removed the obsolete tracked Impeccable hook configuration; UI/UX Pro Max remains the sole project design skill.

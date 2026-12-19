# Implementation plan

## Progressive Web App (PWA) installability — 2026-12-19

- [x] Generate PNG icons (`icon-192.png`, `icon-512.png`, `icon-512-maskable.png`, `apple-touch-icon.png`) in `static/icons/` and create `static/manifest.json` + `static/sw.js`.
- [x] Serve `/manifest.json` and `/sw.js` at root (`core/views/public.py`, `config/urls.py`), link PWA & iOS Safari tags in `templates/base.html`, register `/sw.js` in `static/app.js`, and verify with `test_pwa_manifest_icons_service_worker_and_head_tags` (`138` tests, `OK (skipped=2)` on SQLite).

## Direct public fee profile on /pay/<slug>/ — 2026-12-18

- [x] Remove the registered-phone confirmation gate in `core/views/public.py` so selecting a student on `/pay/<slug>/` opens their fee profile and payment options directly.
- [x] Update public portal regression tests (`core/tests.py`) and `AGENTS.md` / `DECISIONS.md` (`137` tests passing, `OK (skipped=2)` on SQLite).

## Modularize core/views.py into core/views/ package — 2026-12-18

- [x] Split `core/views.py` into `core/views/{common,public,platform,centre,people,attendance,fees,messaging}.py` with `core/views/__init__.py` re-exporting all symbols.
- [x] Verify all 137 tests pass (`OK (skipped=2)` on SQLite) and `manage.py check` reports zero issues.

## Cross-app EdTech KPI strips & card polish — 2026-12-18

- [x] Add 4-card KPI strips to `templates/core/attendance.html` and `templates/core/people.html` (`core/views.py`).
- [x] Apply global top-accent panel bars, vibrant active `.batch-tab` pills, status-bordered `.attendance-person` cards, and hover-elevated member/due/team cards in `static/app.css`.

## Vibrant Modern EdTech UI & Batches Redesign — 2026-12-18

- [x] Transform `.page-heading` headers across all pages into vibrant gradient hero banners with white/frosted-glass CTA buttons (`static/app.css`).
- [x] Redesign `/i/<slug>/batches/` (`core/views.py`, `templates/core/batches.html`) with a 4-card KPI strip and EdTech batch cards (top gradient bar, monogram badge, colored chips, teacher avatar row, compact actions).

## Liquid Glass & Frosted SaaS UI System — 2026-12-18

- [x] Add ambient mesh backdrop (`body`), frosted translucent `.topbar` and `.mobile-bottom-nav`, and `backdrop-filter` glass cards/panels/dropdowns with specular rim lighting in `static/app.css` (light + dark mode).
- [x] Add glass lens hover elevation on launcher tiles and cards, plus specular-rimmed primary/secondary glass buttons.

## Admission & fee collection click-reduction pass — 2026-12-18

- [x] Remove redundant `admission_start_billing` from `PersonForm` (`core/forms.py`) and let `fee_start_month` drive billing start automatically.
- [x] Add live batch fee/cycle/due-day preview and auto-fill on `/add/person/` (`core/views.py`, `templates/core/form.html`, `static/app.js`).
- [x] Add 1-tap `Cash paid` button on due rows (`templates/core/partials/due_student_row.html`) and desktop auto-focus on primary search inputs (`static/app.js`).

## Fee start month & due day on admission & bulk import — 2026-12-18

- [x] Add `fee_start_month` (`YYYY-MM`) and `fee_due_day` (`1–28`) to `PersonForm` and `StudentImportForm` (`core/forms.py`), with student-field visibility in `templates/core/form_fields.html`.
- [x] Update `setup_admission_billing` and `import_students_csv` (`core/services.py`) plus `_SAMPLE_HEADERS`/`_SAMPLE_ROWS` (`core/views.py`, `templates/core/people_import.html`) to create `BillingSchedule` and generate due invoices on admission or bulk import.
- [x] Verify with `test_admission_and_bulk_import_fee_start_month_and_due_day` (`137` tests, `OK (skipped=2)` on SQLite).

## Landing page 14-day trial, annual custom pricing & security hardening — 2026-12-17

- [x] Switch `OfficialSiteConfig` defaults and existing DB row via migration `0033` to 14-day free trial + `kc.koti85131@gmail.com` / `+91 8309291184`.
- [x] Update `templates/core/landing.html` to present Annual (year-wise) custom plans negotiated by the team by student strength & usability, with direct email, phone, and WhatsApp links.
- [x] Add `SecurityHeadersMiddleware` (`core/middleware.py`), `/robots.txt`, and signup IP throttling (`core/views.py`); verify with `136` tests (`OK (skipped=2)` on SQLite).

## Reports & Data Exports Hub — 2026-12-17

- [x] Upgrade `reports_view` (`core/views.py`) with optional `batch` filtering, `collection_pct`, `waived_total`, `method_breakdown`, `status_breakdown`, and per-batch `billed`/`pending`.
- [x] Add CSV and Excel (`.xlsx`) downloads for Monthly Summary, Attendance Register, Fee Invoices & Dues, Payments & Receipts, Students & Staff Directory, Batches Summary, and Enquiries & Leads.
- [x] Redesign `templates/core/reports.html` with `.export-grid` dataset cards, method/status breakdowns, and upgraded batch breakdown table; verify with `test_reports_hub_and_all_data_exports`.

## Global SaaS UI modernization pass — 2026-12-17

- [x] Upgrade global button, input, filter bar, table, card, and 3-line dropdown styles in `static/app.css` (with light/dark mode parity and `prefers-reduced-motion` support).
- [x] Modernize legacy `registration/password_*.html` and `500.html` templates to `.auth-card` / `.fee-chip` layouts and upgrade table row action links in `schedule.html` and `attendance_history.html` to `.button.secondary.sm`.
- [x] Hide Enquiries, Schedule, and ID Cards from `/home/` while keeping them in the 3-line navbar (`centre_home.html`, `base.html`).

## Historic-mouldable Overview analytics dashboard — 2026-12-17

- [x] Add `Today`, `7D`, `30D`, `This month`, `3M`, `1Y`, and `Custom` date range + `Batch` filtering with period-over-period deltas in `core/views.py`.
- [x] Render interactive theme-aware SVG charts (`Collections vs. Billed`, `Payment Method Mix`, `Attendance Trend: Students vs. Staff`), `Batch Performance`, and `Admissions Funnel` in `dashboard.html` and `app.js`.
- [x] Preserve strict `'finance'` permission gating and verify all ranges with regression tests (`134` tests).

## Shared UI component partials — 2026-12-17

- [x] Extract `person_avatar.html`, `empty_state.html`, `due_student_row.html`, `student_search_row.html`, and `member_row.html` into `templates/core/partials/`.
- [x] Wire shared partials into `fees.html`, `fees_collect.html`, `fees_due.html`, `fees_approvals.html`, `people.html`, `batch_detail.html`, and `enquiries.html`.

## Bulk Excel/CSV import & modernized People directory — 2026-12-17

- [x] Add stdlib `.xlsx` + `.csv` reader/writer (`core/spreadsheet.py`) supporting Google Sheets / Excel exports.
- [x] Support importing Students, Teachers, and Staff with custom `roll_number` / `code` values and optional default batch assignment (`core/services.py`, `core/forms.py`).
- [x] Expose `Bulk import (Excel / CSV)` on `/batches/` and `/batches/<slug>/` plus downloadable `.xlsx` and `.csv` sample templates.
- [x] Modernize `/people/` UI with avatars, colored role/code/status chips, and responsive member cards.

## Month-level due chips & cross-page UI polish — 2026-12-16

- [x] Highlight due months (`Dec due`, `Nov due`) on `fees_collect`, `fees_due`, `fees` live search, and `batch_detail` Fee status tab via `_invoice_due_month_tags`.
- [x] Fix blank UPI/portal QR SVGs using shared XML-declared `_qr_svg_response` with explicit white backdrop and `#0f172a` fill.
- [x] Polish `batch_detail` heading hierarchy, `+ Add member` toggle, and scannable member/fee rows; fix desktop ledger clipping, mobile enquiry card overflow, `.stats` corner pinching, desktop `.topbar-more-panel` icon parity, `<select>` single-line truncation, `team.html` cards, and `reports.html` spacing.
- [x] Produce 1080×1920 Reels/Shorts motion-graphics showcase (`brag-output/brag.mp4`, `brag.jpg`, `share-copy.txt`) via `/brag`.

## Mobile-first Financial Overview & Hub-and-Spoke IA — 2026-12-15 to 2026-12-16

- [x] Split overloaded hubs into dedicated spoke routes (`fees_collect`, `fees_due`, `fees_batches`, `fees_ledger`, `fees_approvals`, `fees_controls`, `student_fee_plan`, `enquiry_create`, `enquiry_edit`, `schedule_recurring`, `whatsapp_setup`, `platform_provision`, `platform_access`).
- [x] Redesign `/fees/` around `Total collected` / `Outstanding fees` KPIs, `Collect payment` CTA, and 6-card `Manage fees` grid.
- [x] Keep full 132-test suite passing (`OK (skipped=2)` on SQLite) and deploy live to OCI (`centerdeskapp.duckdns.org`).

## Pre-production review — 2026-12-01

- [x] Audit file storage, database, security, frontend, scaling, and reliability against current code and deployment docs.
- [x] Close predictable public student-profile/photo/online-route access and stop password disclosure in operator banners; add regression coverage.
- [x] Add read-only deployment checks and database readiness, then record exact local results.
- [ ] Before public launch: shared throttle cache, verified family identity, PostgreSQL backup/restore drill, photo storage strategy, full browser/accessibility checks, realistic load tests, job monitoring, real email, TLS/domain, and reviewed policy copy. See `docs/PREPRODUCTION.md`.

## Operator-managed footer pages — 2026-12-01

- [x] Store superuser-edited Terms, Privacy, Shipping, Refunds, and Contact content with existing public copy as the default.
- [x] Add an operator page list and editor with validated contact details, plain-text rendering, status and last-editor metadata.
- [x] Improve operator landing and institute detail at phone width while keeping provisioning, plans, resets, and tables available.
- [x] Cover access control, default/published rendering, escaping, migrations and responsive views with tests and browser checks.
- [ ] Replace default policy wording and placeholder contact details with operator-reviewed copy before any public launch.

## Cross-page semantic panel colors — 2026-12-01

- [x] Give repeated metrics, record summaries, payment balances and setup panels distinct identity, context and outcome colors in both themes.
- [x] Preserve existing forms, data, navigation and server behavior while adding scoped visual classes to the relevant templates.
- [x] Check representative desktop and phone pages in light/dark mode, run Django and static checks, and document limits.

## Mobile record and batch safety pass — 2026-12-01

- [x] Show batch assignment and a distinct active state in compact People records; refine schedule detail hierarchy and separators.
- [x] Replace the mobile invoice table with a task-focused bill list; show student first on desktop and mobile.
- [x] Give attendance controls and fee-batch rows clearer boundaries and restrained color feedback across light/dark themes.
- [x] Add a Delete batch action on Edit batch, restricted to batches with no enrollments or class sessions and guarded by centre permissions.
- [x] Complete final regression and visual checks, then record results in `docs/TESTING.md`.

## Grindgram-inspired visual refinement — 2026-12-01

- [x] Inspect the reference site's home, track catalogue/detail, articles, assessments, supporting pages, and mobile layouts; keep CentreDesk's operational workflows.
- [x] Introduce a dark navigation frame, blue/violet accents, a focused overview hero, clearer section markers, and restrained hover motion across existing templates.
- [x] Review owner pages, finance setup, forms, public payment entry, and dark mode at desktop and phone widths.
- [x] Run Django, migration, static, and regression checks; record remaining accessibility and device limits.

## Cross-page responsive and dark mode pass — 2026-12-01

- [x] Audit all owner workspace pages and representative finance, form and public flows in the current v2 preview at phone, tablet and desktop widths.
- [x] Add a shared light/dark theme with system default, an explicit saved choice, accessible controls and print-safe colors.
- [x] Replace cramped People and Schedule phone tables with expandable, task-focused lists while retaining the full desktop tables.
- [x] Restore the full Fees heading width on tablets; align checkbox and multi-choice controls; simplify the family payment header.
- [x] Validate Django, migrations, JavaScript, static collection, browser layouts and regression tests. Keep production accessibility and device testing as release gates.


## Mobile account menu and on-demand activity — 2026-11-30

- [x] Replace the narrow-screen account bar with a three-line menu in the sticky institute header, while keeping desktop account links.
- [x] Show Activity log records only after the user selects “Show recent activity”; keep institute access checks and audit writes intact.
- [x] Verify the default activity page does not query the audit table and the explicit view remains institute scoped.

## Saved attendance and mobile wayfinding — 2026-11-30

- [x] Show a read-only attendance summary with totals and an explicit Edit attendance action when the selected date, type and batch roster is fully marked.
- [x] Keep partially marked rosters open for completion and preserve the existing server-side save flow.
- [x] Name the current page on narrow screens, bring the active navigation link into view, and mark related detail/forms under their parent navigation section.
- [ ] Validate keyboard and screen-reader navigation with human users before a production launch.

## Product design refinement — 2026-11-30

- Audited the updated Desktop checkout's owner navigation, finance detail and public/platform templates before shared edits; observations and remaining issues are in `docs/DESIGN_AUDIT.md`.
- Applied a focused data-density pass to fees, batches, student fee history, shared tables/search rows and dashboard empty actions. Preserve all form, permission and payment semantics.
- Verify refreshed templates at desktop and phone widths, then run Django checks, tests and static collection. Do not treat local visual QA as production accessibility certification.

Updated: 2026-11-29. Local MVP implementation continues; production backlog remains open. Status meanings: `[x]` implemented; `[ ]` unfinished. Test results are tracked separately in `docs/TESTING.md`.

## Current objective
Deliver an executable local SaaS MVP for multiple education centers, with working management flows and explicit integration boundaries. Current extension: faster student fee collection and documented joining concessions.

## Fee account and search usability
- [x] Show student batch, joining date, billing interval/amount/start/due day, paid and pending bills, receipt history and a collection link from each unpaid bill.
- [x] Record one pre-billing tuition waiver with dates and reason when billing begins after joining; keep it separate from one-off charges and lock billing start/interval afterward.
- [x] Make the office invoice form default to full cash while allowing a smaller received amount and a later test online request for the balance.
- [x] Refresh fee-student, invoice-ledger, people and public-centre search results as users type; attendance roster search was already live. Keep form submission as a fallback.
- [ ] Add a richer credit/adjustment ledger for concessions after billing begins and invoice reversals before live collections.

## Student fees and centre-owned gateway
- [x] Search finance records by student name, centre/school roll, guardian or phone; show photo when available, paid/pending periods and receipts in a student account.
- [x] Store a student-specific monthly, two-month or quarterly schedule; generate idempotent period invoices through today from the page or a management command.
- [x] Support office cash first, then a test online request for the remainder of one invoice; block other writes while a link is pending, and allow office staff to cancel/unlock abandoned or stuck (`reconcile`) attempts.
- [x] Support public test checkout only after the selected student's registered-phone check; verify exact link/payment server-side before recording a receipt.
- [x] Store each centre's Razorpay test secrets encrypted with a server-held key; use signed webhooks with event deduplication and a local status-check fallback.
- [x] Show each batch's enrolled students' overall paid and pending fee accounts without claiming batch-attributed revenue, with clickable batch-wise fee collection overview and detail pages.
- [x] Support full cash, split cash+online gateway collection in one flow, and optional owner-controlled admin confirmation for offline collections (migration `0010`).
- [ ] Add provider adapters for Cashfree, PhonePe PG and PayU after separate contract/security tests; Razorpay is the only implemented test adapter.
- [ ] Add an operator reconciliation screen for uncertain provider responses, refunds, chargebacks and settlement matching before live money.
- [ ] Configure a durable daily scheduler, shared rate limiter and stronger guardian verification before a public production launch.

## Configurable attendance roster
- [x] Offer list and responsive card views with photo, name, centre code and one-tap status choices.
- [x] Color present, absent, late and excused states with readable text labels; support visible-roster bulk present/absent and undo before save.
- [x] Let each member choose columns and optional fields, save the view for their institute account, and reset to defaults without submitting attendance.
- [x] Keep photos private to attendance-authorized members and omit photo bytes from the roster query.
- [ ] Add pagination or virtualized rosters and measured load testing before large-centre rollout.

## Person, batch and attendance extension
- [x] Replace native multi-select boxes in person and batch forms with individually labeled toggle rows and live find/search filters for batches, additional teachers and enrolled students.
- [x] Enforce person/batch/waiver integrity on edits (block deactivating lead teachers or batches with future sessions, block kind changes with schedules/attendance, and protect waiver dates against `joined_on` edits).
- [x] Centre-selected prefix generates unique sequential person codes under the institute lock.
- [x] Optional student/teacher/staff batch assignments in the person form; edit batch supports additional teachers and enrolled students. Remove seat capacity.
- [x] Student-only agreed fee reference, required guardian, optional school roll and optional Aadhaar last four digits. Remove WhatsApp permission from registration; manage it on the WhatsApp page.
- [x] Preserve active/inactive status events and show history; record an initial imported state for existing people.
- [x] Camera/upload photo paths compress a bounded original to a small private JPEG.
- [x] Batch and schedule pages show each assigned teacher's daily attendance; attendance roster supports optional teacher batch selection.
- [x] Weekly/monthly history has centre counts, batch counts and person-by-day roster details.
- [ ] Before public production use, add pagination and a historical batch-membership ledger so old batch reports remain exact after transfers.

## Centre payment portal and attendance
- [x] Finance staff can share a centre-specific `/pay/<slug>/` link and printable QR code.
- [x] Visitors can search active students by name, roll code or full phone, then confirm the selected student's registered phone to view pending fees and payment history.
- [x] Centre staff can optionally upload a processed student photo and record a father's name. Photos remain private to a verified fee profile; database backups include them.
- [x] Public lookup is read-only, has generic mismatch errors, a basic local throttle, and no-store headers.
- [x] Attendance opens on the student roster, supports finding a person, marks unmarked people present in one action, and shows the count still to review.
- [x] Include Impeccable and Hallmark agent skill packs in the repository for later interface work.
- [x] Wire Impeccable's project design hook for Codex UI edits; verify the doctor report is clear.
- [x] Connect a Razorpay test checkout, signed callback handler, server-side status verification and test receipts. External sandbox credentials and a provider transaction were not tested.
- [ ] Add a shared production rate limiter and a stronger verification strategy before public hosting.
- [ ] Review whether public name/code matching is appropriate for minors at each centre; add a centre-controlled privacy setting or stronger guardian verification before public hosting.

## Optional centre WhatsApp
- [x] Owner can save an optional centre number and enable manual WhatsApp links.
- [x] Record recipient opt-in; prepare one-to-one receipt and announcement drafts via official click-to-chat URLs.
- [x] Hide drafts for invalid phones or missing opt-in, and keep settings tenant/role scoped.
- [ ] Connect official Cloud API for automated receipts, approved announcements and authentication templates only after per-centre onboarding, credentials, consent and pricing decisions.
- [ ] Add delivery status, opt-out and consent evidence before automated campaigns.

## Phase 1 — Foundation
- [x] Django project, local SQLite and optional PostgreSQL configuration.
- [x] Institute membership, server-side role gates and tenant-filtered forms/lookups.
- [x] Transactional domain services and audit events.
- [x] Agent instructions, plan, architecture decisions and handoff tracking.
- [x] Generated database migrations and repeatable demo seed.

## Phase 2 — Workflows
- [x] Student, teaching staff and other staff record handlers.
- [x] Batch/enrollment and class scheduling with conflict validation.
- [x] Daily attendance handlers for students and staff.
- [x] Invoice ledger, manual payments, idempotency and receipt handlers.
- [x] Local sandbox settlement and explicit live-provider scaffold.
- [x] Institute trial, plan limits, read-only expiry and local sandbox plan changes.
- [x] Team account creation/revocation and dashboard handlers.
- [x] Responsive templates, navigation and printable receipts.
- [x] Password change/reset UI and empty/error states.

## Phase 3 — Verification and delivery
- [x] Core business and request-level regression tests.
- [x] Test/fix cycle with recorded results.
- [x] Browser inspection at desktop and mobile widths, if available.
- [x] README, integration checklist, deployment instructions and Docker configuration.
- [x] Source archive and final handoff with honest limitations.

## Repository delivery
- [x] Create private GitHub repository under the user-selected krishna-chaitanya29 account.
- [x] Push source and verify the remote main revision.
- [x] Confirm GitHub-hosted SQLite/PostgreSQL CI: both jobs passed (run 46101832149).
- [x] Connect the user's Desktop checkout to `origin/main`, update it, preserve unrelated local files, and verify the local app and tests.

## Later production work (not MVP-complete)
Live gateway activation, provider reconciliation, subscription billing, email delivery/verification, invitations, shared rate limiting, backups/restore rehearsal, security review, monitoring, tenant-specific timezones/currencies, refunds/credit notes, reporting pagination, attachments and messaging. Student/parent self-service portals, examinations, payroll and learning content are future scope.

## Oracle staging — 2026-11-28
- [x] Authenticate OCI CLI and identify Hyderabad as home region.
- [x] Inspect existing VM/network resources and choose private SSH-tunnel staging without a domain.
- [ ] Launch Always Free eligible A1 VM; 2/12 returned out-of-host-capacity and 1/6 was rate-limited. No VM exists yet.
- [ ] Install services, deploy fresh app/database, validate through SSH tunnel.
- [ ] Add verified backup and operational monitoring before real data.

## Local application + Oracle storage — 2026-11-28
- [x] Keep the app on this computer with the existing SQLite demo database.
- [x] Create a private Standard Object Storage bucket in the Oracle home region.
- [x] Implement encrypted, consistent SQLite backup and separate-file restore check.
- [x] Upload a backup, download and verify SQLite integrity and demo record counts.
- [ ] Securely copy the local backup passphrase to a separate password manager or safe location.
- [ ] Choose a durable, least-privilege CLI credential before scheduling unattended backups.
- [ ] Configure a real domain/sender before using Oracle Email Delivery.

## Current interface refinement — 2026-12-01
- [x] Reorder batch fee breakdown to Student, Status, Actions on phones; retain schedule and amounts beneath each student.
- [x] Give collected, outstanding and overdue dashboard amounts distinct semantic treatments in both appearance modes.
- [x] Apply restrained section color to shared navigation icons and delayed feedback to live result areas.
- [x] Validate Django checks, migrations, tests, static collection and responsive browser rendering.
- [ ] Test on physical phones and with assistive technology before production use.

## Shared text hierarchy — 2026-12-01
- [x] Differentiate section titles, field labels, table headings, supporting copy and review states with semantic colors in light and dark modes.
- [x] Verify contrast, phone-width rendering across the owner pages, and Django/JavaScript checks.
- [ ] Complete assistive-technology and physical-device review before a production release.

## Distinct batch panels — 2026-12-01
- [x] Restore an independent card boundary and spacing for each batch on phone and desktop.
- [x] Add colored, labeled teacher/student/fee/history icons and semantic active/teacher attendance badges.
- [x] Verify disclosure, responsive widths, Django checks, migrations, tests and static collection.

## UI v4 polish & OCI VM capacity tuning — 2026-12-19
- [x] Layer zero-dependency v4 CSS/JS system (`?v=20261219-ui4`) across all templates: View Transitions, staggered reveals, frosted glass topbar/bottom nav, specular cards, Bencho spotlights & KPI count-ups, Board UI sticky frosted tables & tabular numerals, EvilCharts-style interactive SVG charts (hatch/gradient fills, smooth bezier curves, crosshair, focus dimming, interactive donut), Reports visual progress strip, and permission-scoped `Cmd/Ctrl+K` quick-jump command palette.
- [x] Tune OCI `E2.1.Micro` (`129.225.67.117`): Caddy direct `/static/*` serving, Gunicorn `gthread` (`--preload --workers 3 --threads 4`), `DB_CONN_MAX_AGE=300`, capped 64 MB local Redis (`REDIS_URL`, `cached_db` sessions), journald/fwupd trimming.
- [x] Verify `node --check static/app.js`, `manage.py check`, `collectstatic`, and Django tests (`138 tests — OK, skipped=2` on SQLite).
- [ ] Run visual QA across mobile/desktop browsers after deployment and verify `centredesk-arm` once OCI A1 capacity opens.

## Mobile ADHD scannability pass (UI v5) — 2026-12-19
- [x] Add per-person `present`, `late`, `absent`, `excused`, `attended`, `marked`, `rate`, and `tone` stats to `attendance_history`.
- [x] Upgrade `attendance_history.html` with color-coded Centre Overview tiles, batch `Present / Marked · %` badges, sticky left Name + sticky right **`Present / Marked`** matrix columns, and zero-horizontal-scroll mobile cards with progress bars + scannable daily `P/L/A/E/·` chip strips.
- [x] Add mobile card views to `whatsapp.html` (both Official API results and Recipient queue) and convert `people.html` guardian/agreed-fee metadata into color-coded chips.
- [x] Verify `node --check static/app.js`, `manage.py check`, `collectstatic`, and Django tests (`138 tests — OK, skipped=2` on SQLite).

## Superadmin online-only gateways & lifecycle controls — 2026-12-19
- [x] Add `PlatformGatewayConfig` (Razorpay, Cashfree PG, PhonePe PG, PayU), `Subscription.paused_at`/`pause_reason` (`paused` read-only status), and online payment fields on `SubscriptionOrder` (migration `0034`).
- [x] Build `/platform/gateway/`, `/platform/orders/`, signed `/webhooks/platform/<provider>/<token>/` (replay-protected via unique `provider_event_id`), and online-only `/i/<slug>/subscription/` checkout.
- [x] Add Pause (with reason shown in banner), Resume, Cancel, Extend +1 year, and Safe Delete Centre (exact slug + checkbox) on `/platform/institute/<pk>/`.
- [x] Verify `manage.py check`, `makemigrations --check`, `collectstatic`, and Django tests (`142 tests — OK, skipped=2` on SQLite).

## Production Team & Access — 2026-12-19
- [x] Add `Membership.person`, `use_custom_permissions`, and `custom_permissions` (migration `0035`) with server-side `effective_permissions()` enforcement in `core/access.py`.
- [x] Upgrade `/i/<slug>/team/` with existing teacher/staff auto-fill picker, role preset sync, granular 5-permission matrix (blocking owner-only keys), inline edit/link/password-reset/revoke drawers, and KPI stats.
- [x] Verify `node --check static/app.js`, `manage.py check`, `makemigrations --check`, `collectstatic`, and `TeamAccessProductionTests` (2/2 OK; full suite 142/144 passed before fixing the test assertion on rejected owner-only keys).

# Verification record

## Pre-production privacy and operations checks — 2026-12-01

- `.venv/bin/python manage.py test --noinput`: 95 tests, 93 passed and 2 PostgreSQL-only skips on local SQLite. Added direct-public-route, wrong phone, five-attempt limit, student-scoped expiry, database readiness, and pre-production configuration tests.
- `.venv/bin/python manage.py check`: no issues. `makemigrations --check --dry-run`: no drift. `node --check static/app.js`: passed. `check --deploy` under local DEBUG settings emitted six expected security warnings.
- `preproduction_check` connected to the local database and reported 0 photos, then exited nonzero with 10 expected local-demo blockers; this is the intended result, not evidence of a configured public environment.
- Browser on the restarted workspace preview checked public student search and the new phone-confirmation form at 596px in dark theme. It did not submit a real payment or use production data. Broader device, accessibility, performance and PostgreSQL restore checks remain open.
- Initial GitHub PostgreSQL run `46702873927` exposed a test assumption that every environment uses SQLite. The test was corrected to assert the configured backend's expected result; the application code was unaffected.
- The corrected [GitHub Actions run 46703151089](https://github.com/krishna-chaitanya29/centredesk/actions/runs/46703151089) passed both SQLite and PostgreSQL jobs. The Desktop checkout was fast-forwarded; `/health/ready/` and `/pay/brightpath/` returned HTTP 200 after restart.


## Operator-managed public pages — 2026-12-01

- Application commit `082f400` passed [GitHub Actions run 46699942845](https://github.com/krishna-chaitanya29/centredesk/actions/runs/46699942845), including SQLite and PostgreSQL jobs. Desktop port 8002 served Contact with HTTP 200; the editor redirected anonymous access and returned HTTP 200 for local `sadmin`.
- `manage.py check`, `makemigrations --check --dry-run`, `node --check static/app.js`, `collectstatic --noinput` and `git diff --check` passed in the workspace checkout.
- `manage.py test` ran 92 tests: 90 passed and 2 PostgreSQL-only tests skipped on SQLite. New tests verify all five default/editable routes, contact detail updates, superuser-only writes, invalid form rejection, unknown-page 404 and HTML escaping. The schema migration `0012` applied to a backed-up local demo database.
- Browser QA on port 8003 inspected operator home, public-page list and editor, mobile account menu, institute detail and all five public routes at 390px; the page list and institute detail were also checked at 1280px. Dark and light operator screens were viewed. Public routes and institute detail had document width equal to their viewport. The saved editor flow was tested in Django's isolated test database, not by changing public copy in the local demo.
- Local browser QA does not establish physical-device or assistive-technology compatibility, legal accuracy of default policy wording, or deployment readiness.

## Semantic panel color pass — 2026-12-01

In the workspace `outputs/centredesk/`, `manage.py check`, `makemigrations --check --dry-run`, `manage.py test`, `collectstatic --noinput`, and `git diff --check` passed. The SQLite suite ran 90 tests; 2 PostgreSQL-only tests were skipped. Browser review on port 8003 used a backed-up, migrated workspace demo database and checked Subscription at desktop and 390px, Team, Fees and Attendance at 390px in dark mode, and WhatsApp and Fees at 390px in light mode. The measured Attendance and Fees document widths were 390px at a 390px viewport. A broader route sweep redirected to login after the preview session expired and is not evidence of those routes. No business writes, payment provider calls, production accessibility review or physical-device checks were performed.

## Mobile records, ledger and batch deletion — 2026-12-01
- `.venv/bin/python manage.py check` passed, `makemigrations --check --dry-run` found no drift, both shipped JavaScript files passed `node --check`, `collectstatic --noinput` succeeded, and `git diff --check` found no whitespace errors.
- `.venv/bin/python manage.py test` ran 90 tests: 88 passed, 2 PostgreSQL-only concurrency tests skipped on SQLite. New tests cover deletion only when a batch has no enrollment/session, role and tenant boundaries, POST-only behavior, subscription read-only behavior, and an audit event.
- Restarted the current checkout's `--noreload` preview on port 8002 before browser QA. At 596px, People shows names, codes, type, batch and colored Active state; Schedule uses distinct course/date/time metadata; Attendance has clearer filter/display regions; Fees shows stronger row boundaries and a phone ledger with immediate balance and action. At 390px, all ten owner navigation pages plus Edit batch and Add person had no document overflow. At 1280px, the ledger table displayed student before invoice number. The final phone ledger showed no duplicate period label and no horizontal document overflow.
- Browser QA did not submit a deletion or financial action against the user's local data. The delete flow was exercised against isolated Django test databases. Real-device, assistive-technology, large-record and PostgreSQL local tests remain separate release gates.
- [GitHub Actions run 46683923370](https://github.com/krishna-chaitanya29/centredesk/actions/runs/46683923370) passed SQLite and PostgreSQL jobs for application commit `1ae2bbc`.

## Grindgram-inspired visual pass — 2026-12-01
- `.venv/bin/python manage.py check`, `makemigrations --check --dry-run`, `node --check` for both shipped scripts, `git diff --check`, and `collectstatic --noinput` passed. The SQLite suite ran 88 tests: 86 passed, 2 PostgreSQL-only tests skipped.
- Inspected the reference's public home, catalogue/detail, articles, assessments, support pages and phone layouts. Rendered CentreDesk at 390px on all owner navigation destinations plus gateway/share and person/invoice forms; reviewed overview, Fees and public payment entry with the new chrome. Fees was also checked at 768px and 1280px, in light and dark appearances. The inspected 390px routes and the 768px Fees page had no document overflow.
- Browser QA was read-only and does not establish production accessibility, other browser/device compatibility, large-ledger performance or live payment behavior.
- [GitHub Actions run 46679117665](https://github.com/krishna-chaitanya29/centredesk/actions/runs/46679117665) passed both SQLite and PostgreSQL jobs for UI commit `a3a2aef`.

## Cross-page responsive and dark mode pass — 2026-12-01
- `.venv/bin/python manage.py check` and `makemigrations --check --dry-run` passed with no issues or drift. `node --check` passed for `static/app.js` and `static/theme-init.js`; `collectstatic --noinput` succeeded.
- `.venv/bin/python manage.py test`: 88 tests ran, 86 passed and 2 PostgreSQL-only tests skipped on SQLite. The suite first failed because the new static script had not yet been collected; after collection, the date-dependent attendance history test exposed an old fixed 30-day expectation. It now uses the selected month length, and the full suite passes.
- Browser QA used the v2 preview on port 8002. At 390px, all 11 signed-in workspace destinations kept the body within the viewport and retained the active navigation item in dark mode. People and Schedule used compact lists; at 1440px People retained its full table. At 768px the Fees heading and actions had the full content width in light and dark modes. Tested the mobile theme switch and persistence after reload, person choice alignment, WhatsApp checkbox alignment, and the public payment header without signed-in controls. The 390px public header became a single row.
- [GitHub Actions run 46555228480](https://github.com/krishna-chaitanya29/centredesk/actions/runs/46555228480) passed both SQLite and PostgreSQL jobs for application commit `0111fc9`.
- Local visual/browser checks do not establish production accessibility, Safari/Android behavior, payment settlement or scale performance. No payment or attendance writes were made during browser QA.


## Mobile account menu and on-demand Activity log — 2026-11-30
- Focused Django test passed: opening `/activity/` issues no `AuditEvent` table query, while `?show=1` queries and renders only current-institute records. The test also checks the close action and mobile-menu markup.
- `python manage.py test`: 87 tests ran, 85 passed and 2 PostgreSQL-only tests skipped on local SQLite. `python manage.py check`, `makemigrations --check --dry-run`, `node --check static/app.js`, `git diff --check`, and `collectstatic --noinput` passed; 2 changed static files were copied.
- Browser QA at 596px and 390px: the former account bar no longer occupies a separate row, the three-line control opens account actions, and Activity log initially shows only “Show recent activity.” Clicking it displayed the existing rows. Desktop at 1440px retained its account bar. No live record was written.

## Saved attendance and mobile navigation — 2026-11-30
- `.venv/bin/python manage.py test`: 86 tests ran; 84 passed and 2 PostgreSQL-only tests skipped on local SQLite. New regressions cover a fully saved roster reopening in review mode, edit without a duplicate attendance write, and a partly marked roster staying editable.
- `.venv/bin/python manage.py check`, `.venv/bin/python manage.py makemigrations --check --dry-run`, `node --check static/app.js`, and `git diff --check` passed. `collectstatic --noinput` passed with 2 changed static files copied.
- Rendered browser QA at desktop and 390 × 844 phone width: the user's saved BrightPath roster displayed “Attendance taken,” 3 present/2 absent totals, saved names and an Edit attendance link. Edit showed prefilled controls and Done viewing. No live form was submitted.
- Visited all ten owner navigation pages at phone width. The current-page label and selected navigation item appeared, including Activity log. The People table scrolls inside its wrapper; the document's reported `scrollWidth` exceeds the viewport despite the body, main and wrapper being visually contained. Physical device review remains open. This was visual QA, not screen-reader or load-test certification.

## Cross-page design refinement — 2026-11-30
- Published commit `516c203` passed [GitHub Actions run 46468206834](https://github.com/krishna-chaitanya29/centredesk/actions/runs/46468206834): SQLite and PostgreSQL jobs completed successfully.
- On the updated Desktop checkout, `python manage.py check` found 0 issues, `makemigrations --check --dry-run` found no changes, `node --check static/app.js` passed, and `git diff --check` passed.
- `python manage.py test`: 84 tests ran, 82 passed and 2 skipped (SQLite run). `collectstatic --noinput` completed after the shared CSS edit.
- Browser QA on a separate v2 preview at `127.0.0.1:8001`: inspected all 10 signed-in owner navigation pages and the login/workspace pages before shared edits; verified refreshed fees, batches and student fee templates after edits. At 390px, fees and batches had no document-level horizontal overflow. Live student search returned a matching person and fee status while typing. Existing local data was only read in browser QA.
- Also reviewed the public payment search/profile and the owner student account, invoice, gateway and payment-share pages in the rendered preview. The supplied operator credentials were rejected by this v2 database, so the signed-in platform console and institute detail were reviewed from templates only. No account or database reset was attempted.
- A 390px sweep of all 10 owner navigation pages found no viewport overflow on 9 pages. The People table retains an internal horizontal scroll for its six columns; its `documentElement.scrollWidth` reports 641px even though the body, main content and table wrapper stay at the 390px viewport. This should be checked on physical mobile browsers before treating the table as certified.
- Final phone check confirmed the compact two-column fee action header, full-width export row, and no document-level horizontal overflow at 390px. This was a focused visual pass, not exhaustive accessibility or cross-browser certification.

## Precision UI redesign & dedicated super-admin login — 2026-11-29

In `/Users/krishnachaitanya/Downloads/centredesk`, `sh scripts/check.sh` passed (**84 core tests: 82 passed, 2 PostgreSQL-only skips on SQLite**), Docker PostgreSQL 16 ran all **84 tests (0 skipped)**, and a headless-Chrome multi-viewport audit across **155 page-viewport combinations** (`375px`, `390px`, `768px`, `1024px`, `1440px`) for `sadmin`, `owner`, and public routes passed with **0 issues**.

## Student search batch/fee badges, 1-step public portal & super-admin centre detail — 2026-11-29

In `/Users/krishnachaitanya/Downloads/centredesk`, migration `0011` applied cleanly, `sh scripts/check.sh` passed (**83 core tests: 81 passed, 2 PostgreSQL-only skips on SQLite**), and Docker PostgreSQL 16 ran all **83 tests (0 skipped)**. Verified batch names + fee status in `fees` student search, 1-step `/pay/<slug>/` lookup without phone verification, and `/platform/institute/<pk>/` custom subscription offering + full centre metrics.

## Public policy pages & Safari CSRF fix — 2026-11-29

In `/Users/krishnachaitanya/Downloads/centredesk`, `sh scripts/check.sh` passed with **81 core tests (79 passed, 2 PostgreSQL-only skips on SQLite)**, and Docker PostgreSQL 16 ran all **81 tests (0 skipped)**. Verified `/terms/`, `/privacy/`, `/shipping/`, `/refunds/`, and `/contact/` return HTTP 200 without login, and verified `_private_portal_response` uses `Referrer-Policy: same-origin` for Safari form submissions. Real Razorpay Test Mode Payment Link creation, test payment, and **Check provider status** settlement were exercised by the user.

## White-label co-branding, zero-SMTP operator provisioning & Docker gateway key — 2026-11-29

In `/Users/krishnachaitanya/Downloads/centredesk`, `sh scripts/check.sh` passed with **80 core tests (78 passed, 2 PostgreSQL-only skips on SQLite)**, verifying co-branded navbar rendering (`<Institute> · powered by CentreDesk`), superuser-only `/platform/` provisioning, subscription extension, password reset without SMTP, and `manage.py provision_institute`.

## Fee operations hub, batch-wise breakdown, split cash+online & controlled confirmation — 2026-11-29

In `/Users/krishnachaitanya/Downloads/centredesk`, migration `0010` applied cleanly, `node --check static/app.js` and `sh scripts/check.sh` passed with **79 core tests (77 passed, 2 PostgreSQL-only concurrency tests skipped on SQLite)**. New tests verify:
- Batch-wise fee overview on `fees` and clickable student-by-student `batch_fees` detail page with tenant isolation.
- Owner-controlled admin confirmation toggle, staff offline entry held in `pending_confirmation` (reserving `available_balance` without inflating `paid`), owner reject/confirm flows, and non-owner 403 enforcement.
- Unified split Cash + Online gateway collection recording cash and creating a Razorpay test link in one submission.

## Real-time reliability, gateway cancel/reconcile & choice-list search — 2026-11-29

In `/Users/krishnachaitanya/Downloads/centredesk`, `node --check static/app.js` and `sh scripts/check.sh` passed: Django system check (`0 issues`), migration drift check (`No changes detected`), static collection, demo-seed repeat safety, and **76 core tests (74 passed, 2 PostgreSQL-only concurrency tests skipped on SQLite)**. New and updated tests verify:
- Stuck `reconcile` (empty `provider_link_id`) and `pending` Razorpay links are surfaced on the invoice page and can be cancelled/unlocked via `cancel_office_online` so cash collection resumes.
- Public portal `search` throttling (60/15m) does not consume the strict `verify` phone-check budget (10/15m).
- Deactivating a lead teacher or batch with future sessions is blocked; changing `Person.kind` with a `BillingSchedule` or `Attendance` is blocked; moving `joined_on` past an existing `BillingWaiver` is blocked.
- `add/person` and `edit/batch` render `data-choice-filter` search inputs for batches, other teachers, and enrolled students.
Provider HTTP calls remain mocked; no real Razorpay checkout or PostgreSQL run was executed for this revision.

## Fee account, joining waiver and live searches — 2026-11-29

The canonical SQLite suite ran **71 tests: 69 passed, 2 PostgreSQL-only concurrency tests skipped**. New tests cover a dated joining tuition waiver, no premature period invoice, duplicate-waiver rejection, locked billing terms after a waiver, student fee details and tenant-limited search results. `node --check static/app.js`, migration drift and diff checks passed. Browser QA on an isolated migrated demo copy confirmed matches appear while typing in the staff and public centre fee searches, the student account shows batch and receipt history, the office invoice form defaults to full cash, and the student account fits a 390-pixel viewport. One browser-found form-action collision in public live search was fixed and retested. [GitHub Actions run 46259684428](https://github.com/krishna-chaitanya29/centredesk/actions/runs/46259684428) passed both SQLite and PostgreSQL jobs. The Desktop checkout backed up its live SQLite database (integrity `ok`, 18 people), applied migration `0009`, collected static assets, passed 71 SQLite tests with 2 expected skips, and returned HTTP 200 for health and the public portal after restarting. Payment-provider calls remain mocked; no real charge was made.

## Student fee collection and test gateway — 2026-11-29

In the canonical checkout, `sh scripts/check.sh` passed: Django system check, migration drift check, static collection, demo-seed repeat safety and **69 core tests** (67 passed, 2 PostgreSQL-only concurrency checks skipped on SQLite). Dependency and diff checks passed. New tests exercise quarterly invoice periods and repeat generation, student search and tenant/role boundaries, cash then online balance behavior, encrypted centre-owned gateway setup, signed webhook rejection and retry deduplication, test-mode shutdown, expired-link release, and public phone-verification/foreign-invoice rejection. Provider HTTP responses were mocked; **no real Razorpay test checkout, webhook delivery or live money** was executed. The fee search, student account and owner gateway setup rendered in an isolated 127.0.0.1:8001 demo preview; the fee and student pages stayed within a 390-pixel mobile viewport. [GitHub Actions run 46251482504](https://github.com/krishna-chaitanya29/centredesk/actions/runs/46251482504) passed. The Desktop checkout backed up its live SQLite database with integrity `ok`, applied migrations `0007` and `0008`, collected static assets, passed the 69-test SQLite suite with 2 skips, and returned HTTP 200 for health and the public portal. Its server is running at 127.0.0.1:8000. Provider sandbox credentials and live payment remain untested.

## Configurable attendance roster — 2026-11-29

The canonical checkout passed `manage.py check`, migration drift check, `collectstatic --noinput`, `node --check static/app.js`, and `git diff --check`. The SQLite core suite ran **63 tests: 61 passed, 2 PostgreSQL-only concurrency checks skipped**. New request tests cover per-member, per-institute view preferences and reset, invalid settings, role and tenant access, private attendance photos, and card controls. A separate copy of the demo SQLite database accepted migration `0006`. After the code push, the Desktop database was backed up and migrated; its 63-test SQLite suite passed. [GitHub Actions run 46225735694](https://github.com/krishna-chaitanya29/centredesk/actions/runs/46225735694) passed the SQLite and PostgreSQL jobs for application commit `7fd9e4c`.

Chrome reviewed the isolated attendance page at a 1470-pixel desktop width. List and three-column card views rendered with no document overflow; selecting Absent colored the card light red and reduced the review count. The browser exposed a form-action shadowing bug during Save view; after fixing it, saving Cards persisted across navigation, Reset restored List, All visible absent marked the displayed roster, and Undo returned every loaded status. These browser actions did not submit attendance. The isolated preview server was stopped. The live Desktop app was also inspected in the in-app browser at 390×844: both List and Cards used a single 320-pixel roster column, four status buttons fit within each card, the sticky Save attendance button remained visible, and document scroll width equaled the 390-pixel viewport. The temporary viewport override was reset. Physical camera, full accessibility audit and very large roster load test were not performed. PostgreSQL ran in GitHub CI, not locally for this revision.

## Assignment toggle lists — 2026-11-29

The person and batch forms now render batches, additional teachers and enrolled students as individually labeled checkboxes styled as switches, in compact scrollable lists. The lead teacher is hidden from the additional-teacher list in JavaScript; server-side validation still rejects duplicate assignment. Existing server-side selection and tenant-boundary tests still apply. A rendering regression checks that batch edit retains checked assignments and the person form uses checkbox rows. The canonical and Desktop checkouts passed 61 SQLite tests (2 PostgreSQL-only skips); system and migration checks, static collection, dependency and diff checks passed, and Impeccable's changed-file detector returned no findings. Chrome checked Edit batch at desktop and 390-pixel widths and Add person at 390 pixels. Selected students remained on; the lead teacher was hidden from Other teachers on a fresh page load; clicking a batch switch changed its checked state. The mobile document width remained 390 pixels. No form was submitted during visual review. [GitHub Actions run 46223793284](https://github.com/krishna-chaitanya29/centredesk/actions/runs/46223793284) passed SQLite and PostgreSQL jobs for application commit `73bdba4`.

## Person, batch and attendance extension — 2026-11-29

In the canonical checkout, `.venv/bin/python manage.py check`, `makemigrations --check --dry-run`, `pip check`, `git diff --check`, and `collectstatic --noinput` passed. The SQLite core suite ran **61 tests: 59 passed, 2 PostgreSQL-only concurrency tests skipped**. The changed-file Impeccable detector reported no findings. New coverage includes sequential centre prefixes, required student guardian, student fee and school-roll fields, optional Aadhaar last four digits, multi-kind batch assignment and tenant isolation, teacher scheduling conflicts, weekly/monthly attendance history, batch/schedule teacher status, compressed camera and uploaded photos, and WhatsApp consent on the messaging page. Migration `0004` plus data migration `0005` were applied to a separate SQLite copy of the existing demo database; integrity and counts passed. The live Desktop database had not yet been migrated at this checkpoint.

Attendance reports count marked records; unmarked days are omitted from the present-rate denominator. Batch history uses current assignments and does not reconstruct historical transfers. Camera capture depends on device/browser support; the server-side capture upload and compression were tested, while physical camera hardware was not. [GitHub Actions run 46222643897](https://github.com/krishna-chaitanya29/centredesk/actions/runs/46222643897) passed both SQLite and PostgreSQL jobs for application commit `a1670ff`. The Desktop checkout backed up its database, applied migrations `0004` and `0005`, collected static files, and passed all 61 SQLite tests with 2 PostgreSQL-only skips. Its live server returned HTTP 200 for health and the public portal. Chrome reviewed the attendance history at desktop and 390-pixel widths, and the mobile person form and batch cards. At 390 pixels the attendance grid scrolls within its panel and the whole document stays 390 pixels wide. Physical camera capture, broad accessibility/cross-browser testing, and real gateway or WhatsApp delivery remain untested.

Executed 2026-11-28 with Python 3.14.3, Django 5.2.19 and native PostgreSQL 16.14 on macOS. Tests use disposable test databases, not the seeded demo database.

## Final automated results

| Check | Result |
|---|---|
| Django system check | Pass: no issues |
| Migration drift (`makemigrations --check --dry-run`) | Pass: no changes detected |
| Static collection | Pass: CSS/JS and compressed hashed assets built |
| SQLite suite | 48 discovered; 46 passed, 2 PostgreSQL-only tests skipped |
| PostgreSQL suite | 48 passed, no skips |
| Deployment settings check (`check --deploy`, DEBUG=0 and temporary random secret) | Pass: no issues; this is a configuration check, not proof of production readiness |
| Dependency consistency (`pip check`) | Pass: no broken requirements |
| Shell syntax for startup/check scripts (`sh -n`) | Pass |
| Fresh source ZIP extraction | Pass: migrations, static build, demo seed, sign-in and dashboard response |

Reproduce from the project directory with `sh scripts/check.sh` using `.venv`, or set PYTHON_BIN to your environment's Python. Test command is explicitly `python manage.py test core`.

For PostgreSQL, set POSTGRES_HOST, POSTGRES_PORT, POSTGRES_DB, POSTGRES_USER and POSTGRES_PASSWORD to a dedicated test server before running the same script. The test role must be able to create/drop `test_<POSTGRES_DB>`. Do not use production credentials. Delivery checks used a temporary isolated loopback server; it was stopped afterward.

## Covered behavior
Tenant-scoped routes and relation selection; foreign invoice/receipt denial; role matrix on GET/POST; CSRF; POST-only mutations; record create/edit/archive; duplicate codes; enrollment uniqueness/capacity; timetable room/batch/teacher collisions and duration; attendance for students and staff, foreign roster rejection, future-date rejection, batch filtering, and default hidden date roundtrip; exact-decimal payments, positive/balance bounds, reference requirement, idempotency, receipt display, sandbox labeling/disabling; subscription expiry/quota/renewal; team account creation/revocation/owner protection; CSV formula escaping; signup and second-institute creation; password-reset rendering/email; basic login throttling; repeat-safe demo seed; database positive-amount constraint.

PostgreSQL concurrency tests use two threads with separate database connections. One of two overlapping 600-unit payments against a 1,000-unit invoice is rejected; two simultaneous submissions with the same payment key return the same receipt and create one payment.

## Browser checks
Used the local app and built-in browser, with real HTML form submissions and CSRF enabled:
- Signed in with the seeded owner and opened the institute dashboard.
- Inspected dashboard at 1440×1000 and 390×844 viewports.
- Submitted staff attendance; verified “Saved attendance for 10 people” and the updated dashboard.
- Used the local sandbox payment button; verified labeled receipt and amount.
- Inspected receipt on a 390-pixel viewport. Dashboard and receipt document widths both equaled 390, with no whole-page horizontal overflow.
- Restored the browser viewport after inspection.

Wide data tables are intentionally horizontally scrollable inside their panels. The browser walkthrough is a focused smoke/visual check, not a complete cross-browser or accessibility certification. Browser print/PDF dialog was not exercised.

## Test/fix history
1. Initial command from the workspace parent discovered zero tests. Standardized instructions and scripts on project-directory execution with the explicit `core` test label.
2. First page tests failed because collected static manifest was missing. Added static collection to the validation/startup sequence; made the 500 page standalone so asset failures cannot recursively break error rendering.
3. Expiry regression exposed stale cached subscription data in the write service. Fixed by re-reading entitlement after acquiring the institute lock.
4. Browser attendance submission exposed a localized default date in the hidden form field. Changed it to ISO YYYY-MM-DD and added a regression test that parses and submits the rendered hidden inputs.
5. Added direct-service foreign-record reassignment protection and a logged-in second-institute flow, with regression tests.
6. Final suites passed on SQLite and PostgreSQL, including the two parallel-payment checks.

## Not executed / not proven
Windows setup, external hosting/TLS, SMTP delivery, live payments/webhooks, real billing, broad device/browser matrix, load/soak testing, penetration testing and recovery of the live service from backup. These remain explicit release work. Local request/service tests do not prove every possible future feature or attack is covered.

## GitHub-hosted CI — 2026-11-28

[Application checks run 46101832149](https://github.com/krishna-chaitanya29/centredesk/actions/runs/46101832149) passed on initial source revision `df6ec5b753a483868dd6a872f94313fd6d53f9b4`. Both Ubuntu/Python 3.14 jobs passed system checks, migration drift and static collection. PostgreSQL: all 48 tests passed. SQLite: 46 passed, 2 PostgreSQL-only tests skipped. The subsequent publication-record commit changes documentation only and uses `[skip ci]`; application code is identical to the verified source revision.

## Oracle staging change — 2026-11-28
`PRIVATE_TUNNEL_MODE` configuration was added and the SQLite suite passed: 48 discovered, 46 passed, 2 PostgreSQL-only skips. No Oracle VM was available, so staging service startup and SSH tunnel were not executed.

[GitHub Actions run 46117963403](https://github.com/krishna-chaitanya29/centredesk/actions/runs/46117963403) passed both PostgreSQL and SQLite jobs for the private-tunnel staging configuration commit `3e9887a`.

## Local + Oracle backup verification — 2026-11-28
The locally running app returned HTTP 200 for `/health/` and `/accounts/login/`. `scripts/oci_backup.py` created an encrypted 13,736-byte snapshot object in the private Hyderabad bucket with SHA-256 `990a0f7c688ad2565b3bd23c9bd4531903462d82a5a66fd51b34da2573483495`. `scripts/oci_restore_check.py` retrieved and decrypted it to a separate file, passed SQLite integrity check, and found 21 tables, two institutes and 17 people. The live DB was not overwritten. OCI bucket get confirmed `NoPublicAccess`, Standard tier and versioning disabled. This is a verified manual backup; no recurring backup or restore of the live service was performed.

[GitHub Actions run 46118626324](https://github.com/krishna-chaitanya29/centredesk/actions/runs/46118626324) passed both SQLite and PostgreSQL jobs for source revision `86431f5` containing the Oracle local-backup scripts. This run tests the Django app; the Object Storage roundtrip was verified locally against the authenticated Oracle account.

## Docker Compose verification — 2026-11-28

The Desktop checkout previously ran `docker compose up --build -d`. Both services started, PostgreSQL 16 accepted connections, Django system and migration checks passed, the unauthenticated home request returned the expected HTTP 302, and `docker compose exec web python manage.py test core` passed all 48 tests. Compose was stopped with `docker compose down`; the named `centredesk_pgdata` volume remains. This is local container verification, not public deployment. The original evidence was preserved from the Desktop copy before GitHub synchronization.

After synchronization, the Desktop checkout passed `manage.py check`, `makemigrations --check --dry-run`, and `manage.py test core`: 48 tests ran, with 2 PostgreSQL-only skips. The local `/health/` endpoint returned `ok`.

[GitHub Actions run 46143680336](https://github.com/krishna-chaitanya29/centredesk/actions/runs/46143680336) passed both PostgreSQL and SQLite jobs for Desktop sync commit `0b2be8e`.

## Centre QR and attendance update — 2026-11-28

Local Django `check` and migration drift checks passed. Static assets were collected. The expanded SQLite suite ran 51 tests: 49 passed and 2 PostgreSQL-only concurrency tests skipped. `pip check` and `git diff --check` for application files passed. New tests cover anonymous public fee lookup, code/phone mismatch, centre isolation, no payment creation, lookup throttling, QR route permissions and SVG output. Browser checks at a 1280-pixel desktop width showed the public fee form, QR share page, and student-first attendance controls. At 390 pixels, the attendance page had no whole-page horizontal overflow; its rows stack for small screens. The QR share page also had a 390-pixel document width. No live charge or gateway callback was tested. A local QR using 127.0.0.1 was displayed but cannot be used on another device. [GitHub Actions run 46145208814](https://github.com/krishna-chaitanya29/centredesk/actions/runs/46145208814) passed both PostgreSQL and SQLite jobs for commit `d34dfb3`.

## Optional manual WhatsApp — 2026-11-28

Migration `0002_person_whatsapp_opt_in_whatsappconnection` applied to the workspace demo DB without resetting records. Django system check, migration drift, static collection, dependency check and the 53-test SQLite suite passed; 2 PostgreSQL-only concurrency tests were skipped on SQLite. New tests cover optional disabled-by-default settings, centre number validation, owner-only settings, manager draft access, recipient opt-in, invalid phone handling, cross-tenant recipient rejection, receipt link gating, expired-plan rejection and no automatic send. The WhatsApp setup page rendered at desktop width and 390 pixels; the mobile document width equalled 390 pixels. No real WhatsApp account was connected, no message was sent, no Cloud API credentials or webhooks were used, and delivery/OTP behavior is not proven. The temporary workspace preview server used 127.0.0.1:8001 for browser checks.

[GitHub Actions run 46146685761](https://github.com/krishna-chaitanya29/centredesk/actions/runs/46146685761) passed both SQLite and PostgreSQL jobs for WhatsApp commit `2511d82`. The user's Desktop checkout also applied migration `0002`, passed its 53-test SQLite suite with 2 expected skips and returned HTTP 200 for `/health/`.

## Searchable public fee profile — 2026-11-28

The canonical checkout passed `manage.py check`, `makemigrations --check --dry-run`, `pip check`, `git diff --check`, `collectstatic --noinput`, and `manage.py test core`: 54 tests ran, 52 passed and 2 PostgreSQL-only concurrency tests skipped on SQLite. Tests cover name, code and full-phone search; suppression of fees and father name in search results; wrong-phone rejection; centre-scoped session access; invoice balance and payment history; upload re-encoding; photo access gating; centre isolation; and throttling. Migration `0003` applied to the workspace demo database after a separate-file copy. The entry screen was visually inspected from 1440×900 and 390×844 captures. Impeccable's changed-file detector returned no findings. The payment profile with populated data was request-tested but has not had a browser visual review yet. No public hosting, load test, real payment charge, guardian identity verification or cross-browser certification was performed.

GitHub Actions run 46148577024 passed both SQLite and PostgreSQL jobs for application commit `b1690d2`. The user's Desktop checkout fast-forwarded to that commit, installed Pillow, copied its live SQLite DB to ignored `.local/pre-public-profile-migration.sqlite3` using SQLite's backup API, applied migration `0003`, and passed the same 54-test local suite plus system and migration checks. The local server was restarted at 127.0.0.1:8000 and returned HTTP 200 for the portal. In Codex's in-app browser, the refreshed GET page showed the new search UI, but submitting its form produced Django 403 because that embedded browser sent `Origin: null`; Django's CSRF check correctly rejected it. This is an embedded-browser limitation, not a passing interactive-flow browser check. Use a normal browser for local form interaction; do not relax CSRF to accommodate a null origin.

The follow-up test and documentation commit `a28ea02` passed [GitHub Actions run 46148795499](https://github.com/krishna-chaitanya29/centredesk/actions/runs/46148795499), including both SQLite and PostgreSQL jobs. The added assertions cover session expiry and invalid photo rejection. GitHub emitted a Node.js 20 deprecation annotation for the workflow action versions; the jobs still passed.

## Impeccable hook repair — 2026-11-28

Before repair, `impeccable doctor --json` reported `hook-not-installed` and hook status said enabled but not wired. After `impeccable hooks on`, hook status reported `.agents` wired and doctor returned an empty `findings` array. The generated project manifest contains PostToolUse and Stop checks. Automatic invocation in a newly loaded Codex project session was not observed in this turn; restart/reopen the project if the hook does not fire on the next UI edit. The local consent file is ignored by Git.

Commit `12931ef` passed [GitHub Actions run 46149228779](https://github.com/krishna-chaitanya29/centredesk/actions/runs/46149228779) on SQLite and PostgreSQL. The Desktop checkout also reported `.agents` wired, no doctor findings, and HTTP 200 for the local portal.

## Interface refinement — 2026-12-01

`node --check static/app.js`, `manage.py check`, `makemigrations --check --dry-run`, `manage.py test`, `collectstatic --noinput`, and `git diff --check` passed in `/Users/krishnachaitanya/Desktop/centredesk-v2`. The SQLite suite ran 90 tests with 2 PostgreSQL-only tests skipped. Browser inspection on port 8002 checked the batch fee breakdown at 596px and 390px, dashboard finance overview in light and dark mode, and shared colored navigation. At 390px, the batch fee page had document width equal to viewport width. The slow-request spinner was code reviewed and syntax checked but a throttled-network visual test was not performed. No business logic, real payment or external integration was changed or tested.

GitHub Actions run 46687219078 passed both SQLite and PostgreSQL jobs for application commit `6f79235`. The workflow reported only its existing Node.js 20 action deprecation notice.

## Shared text hierarchy — 2026-12-01

`node --check static/app.js`, `manage.py check`, `makemigrations --check --dry-run`, `manage.py test`, `collectstatic --noinput` and `git diff --check` passed. The SQLite suite ran 90 tests with 2 PostgreSQL-only skips. Calculated normal-text contrast for the new section, field-label, support, table-heading and review colors on representative light/dark surfaces; the lowest ratio was 6.04:1. Browser review at 596px inspected Attendance in both themes, People and Fees in light mode, WhatsApp in dark mode, and DOM/page width for Subscription, Batches, Schedule and Team. All inspected document widths matched the 596px viewport. No production accessibility or physical-device test was performed.

## Batches visual follow-up — 2026-12-01

`manage.py check`, `makemigrations --check --dry-run`, `manage.py test`, `collectstatic --noinput` and `git diff --check` passed. The SQLite suite ran 90 tests with 2 PostgreSQL-only skips. Browser QA inspected four separate batch cards at 596px and 390px in dark mode and at 1280px in a two-column grid. The 390px page had no document-level overflow, and the first enrolled-students disclosure opened with its links and remove controls intact. A 596px light-mode check showed the expanded list and icon colors. No backend or payment behavior changed.

## Complete GitHub publication check — 2026-12-01

Before publication, `manage.py check`, `makemigrations --check --dry-run`, `manage.py test`, `git diff --check` and `git diff --cached --check` passed. SQLite ran 90 tests with 2 PostgreSQL-only skips. The sole tracked cleanup was removal of an orphaned Impeccable hook config; no application runtime file changed. The untracked design/slide skill packs and ignored local data were not staged.

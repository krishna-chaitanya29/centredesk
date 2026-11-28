# Agent handoff

Updated: 2026-11-28. Local MVP delivered; production integration work remains.

## Current state
CentreDesk is a runnable Django application with responsive templates, database migrations, local demo seed, transactional workflows, a 53-test current suite, pinned requirements, startup/check scripts, Docker examples and a GitHub CI workflow. GitHub repository: https://github.com/krishna-chaitanya29/centredesk (private, main branch). An Oracle Cloud account is connected, but no application hosting resource has been created. No live charges or messages were sent.

Read `AGENTS.md` first, then `README.md`, `PLAN.md`, `DECISIONS.md`, and `docs/TESTING.md`. Keep these Markdown files maintained as requested by the user. Do not interpret completed MVP checkboxes as production readiness.

## Latest verification
- SQLite: 48 discovered, 46 passed and 2 PostgreSQL concurrency checks skipped.
- PostgreSQL 16.14: all 48 passed, including simultaneous overpayment and duplicate-request checks.
- System check, migration drift, static build, deployment settings check and dependency consistency all passed.
- Source archive was extracted into a fresh directory; migrations, static collection, demo seed, sign-in and dashboard smoke check passed.
- Browser verified demo sign-in, dashboard, staff attendance save, sandbox receipt and desktop/mobile rendering. See TESTING.md for exact limits.

## Local environment and running processes
Delivery used Python 3.14.3 and a verification environment at workspace `work/venv`; project startup creates its own `.venv` and does not depend on that path. The temporary preview server and isolated PostgreSQL test server were stopped after verification. Start the app with `sh scripts/dev.sh --demo` from the project directory.

The local project directory contains a seeded SQLite demo database; the source ZIP excludes databases, virtual environments, generated static output, caches and secrets. Browser QA added attendance for Kiran Das and one sandbox settlement for demo invoice INV-00001. These are fictional local records. Seeding again preserves them. For a fresh demo, extract the source ZIP into a new directory and run the startup script.

The user authorized pushing this project to GitHub under krishna-chaitanya29. Source, migrations, tests, setup scripts and agent documentation are versioned at the repository root. Local databases, secrets, virtual environments, caches and generated static files are excluded. GitHub Actions runs the SQLite/PostgreSQL matrix on pushes. Hosted CI run 46101832149 passed both SQLite and PostgreSQL jobs on source revision df6ec5b753a483868dd6a872f94313fd6d53f9b4. The publication-record follow-up is documentation-only and skips repeated CI. No application deployment has been performed.

## Important corrections already made
Subscription writes re-fetch entitlement after the institute lock; stale relation caches must not authorize expired access. Default attendance hidden date uses ISO format, with rendered-form regression coverage. Payment retries return the original receipt; conflicting key reuse is rejected. Direct service calls cannot transplant an existing foreign-tenant record. The generic 500 page does not depend on static assets or context.

## Next recommended work
1. Choose gateway and billing provider, implement durable order/event models plus verified, idempotent webhooks; add sandbox reconciliation tests before live activation.
2. Add verified email ownership, invitation workflow, shared rate limiting for auth/signup/reset and production SMTP.
3. Add pagination and larger-data performance tests; specify refunds, credit notes and financial audit requirements.
4. Provision staging, use real deployment settings, run Docker/CI, verify backups/restores and monitoring, then commission security review.
5. Scope student/parent portal, per-session attendance, recurring schedules, messaging and attachments separately; do not silently claim them as implemented.

## Known limitations
Canonical list: README.md and PLAN.md. Tenant isolation is application-level; direct ORM/SQL can bypass service validations. Teachers can see institute-wide people records and mark institute-wide attendance; there is no assignment-limited teacher scope. Local login rate limiting is process-local. Sandbox records affect local ledger totals. No live gateway, recurring subscription collection, tax invoices or refunds. Container build and public deployment are not validated.

## GitHub publication
User selected krishna-chaitanya29. Private repository: https://github.com/krishna-chaitanya29/centredesk. Initial source revision: df6ec5b753a483868dd6a872f94313fd6d53f9b4. Local main tracks origin/main. This checkout uses the GitHub CLI credential helper (no token stored in the repository); the active CLI account is krishna-chaitanya29.

GitHub verification: https://github.com/krishna-chaitanya29/centredesk/actions/runs/46101832149 — success for both jobs. PostgreSQL 48/48; SQLite 46 passed plus 2 expected skips.

## Oracle staging attempt — 2026-11-28
User explicitly requested the full OCI setup. CLI session works in home region `ap-hyderabad-1`. One old E2 Micro instance and boot volume are terminated. Three VCNs and public subnets already exist; the selected existing subnet is `subnet-20261116-2222` with internet route and SSH ingress. No running instance was found. An A1 2 OCPU/12 GB, 50 GB boot, Ubuntu 24.04 launch was attempted: first tenant rate limiting, then `Out of host capacity`. A smaller 1 OCPU/6 GB attempt returned tenant rate limiting. No VM, database, app deployment or public access was created. No domain is available; staging design is private over SSH tunnel. See docs/ORACLE_STAGING.md and ADR-009. OCI CLI lives in workspace work/oci-cli-venv, with authenticated DEFAULT security-token profile. Temporary SSH private key is work/oracle-keys/centredesk-oci (0600), not in Git. Never print CLI `--debug` output because it can contain authorization data. Wait for Oracle capacity/rate limit before another single launch attempt; check for an existing instance before retrying.

Oracle staging configuration commit `3e9887a` passed GitHub Actions run 46117963403 (SQLite and PostgreSQL jobs). No VM exists because Oracle returned out-of-host-capacity and tenant rate limiting.

## Current deployment choice — 2026-11-28
User reports A1 has been unavailable for about two weeks and chose local application deployment with other needed Oracle services. CentreDesk is running locally on 127.0.0.1:8000 from `sh scripts/dev.sh --demo`; the process should be checked if resuming later. Private OCI Object Storage bucket `centredesk-local-backups-1a361814` in home region `ap-hyderabad-1` is configured. Local `.local/oci-backup.json` and `.local/backup-passphrase` are ignored by Git and must never be committed. An encrypted demo SQLite backup was uploaded and successfully restored/checked separately; see docs/ORACLE_LOCAL.md and docs/TESTING.md. The user still needs an independent secure copy of the passphrase for disaster recovery. No scheduled backup, public app, domain, email service or OCI VM exists. Keep the existing A1 staging plan as future work only.

GitHub Actions run 46118626324 passed both jobs for backup workflow source revision `86431f5`. Current local server responded 200 for health and login checks.

## Desktop checkout synchronization — 2026-11-28
The user's active folder is `/Users/krishnachaitanya/Desktop/centredesk`. It was an extracted source copy without `.git`. It now tracks `krishna-chaitanya29/centredesk` `origin/main` using the GitHub CLI credential helper; old tracked files were replaced with the current repository contents after comparison to the initial GitHub source. The user's `instrument_master.csv` and timestamp file were preserved untouched and excluded locally via `.git/info/exclude` (they are unrelated to CentreDesk). The Desktop checkout has a fresh local SQLite demo database and `.venv`; `sh scripts/dev.sh --demo` launched the app on 127.0.0.1:8000 during this task. The ignored `.local` OCI backup config and passphrase were copied from the previous project checkout so existing backups remain decryptable. The original Docker Compose verification notes were carried into docs/TESTING.md. The existing `centredesk_pgdata` Docker volume remains; Compose services are stopped.

Desktop checkout checks: Django system check and migration drift passed, SQLite core suite ran 48 tests with 2 PostgreSQL-only skips, and `/health/` returned `ok`. A fresh Oracle upload attempt reached the CLI but was rejected because the security-token session expired. Refresh the Oracle CLI session interactively before the next backup; the existing encrypted backup remains in Object Storage. Do not confuse the new Desktop demo DB with the previous checkout's demo DB when choosing a backup or restore source.

The Desktop checkout and workspace `outputs/centredesk` checkout were both aligned to GitHub commit `0b2be8e` before this documentation-only follow-up; GitHub Actions run 46143680336 passed the SQLite and PostgreSQL jobs.

## Current extension — centre QR and attendance, 2026-11-28
The workspace checkout now has a finance-role share page at `/i/<slug>/fees/share/` with an SVG QR for the public `/pay/<slug>/` fee page. Anonymous visitors enter student code and registered phone to see only that student's outstanding invoices. Matching accepts local 10-digit, leading-zero or +91 phone formats. A generic mismatch error, process-local 10-per-15-minute throttle, no-store and noindex headers reduce casual enumeration; this is not a strong identity check. Public checkout and receipt creation are deliberately absent until a real gateway provides verified settlement. On local loopback, the QR works only on the host computer.

Attendance now defaults to students, has name/code search and a remaining-to-review count. Bulk marking fills only blank statuses; unchanged statuses skip writes. A 390-pixel browser check showed mobile layout without whole-page overflow. The local suite runs 51 tests with 2 PostgreSQL-only skips; system check, migration drift, static collection and dependency check passed. GitHub Actions run 46145208814 passed SQLite and PostgreSQL jobs for commit `d34dfb3`. The temporary workspace preview server on 127.0.0.1:8001 was stopped after browser review. The user's Desktop checkout at `/Users/krishnachaitanya/Desktop/centredesk` was pulled and its `.venv` gained qrcode; the existing local 127.0.0.1:8000 server returned HTTP 200 for health and public fee portal. Impeccable and Hallmark skill packs are included under `.agents/skills/` for future agents, with upstream licences.

## Current extension — optional manual WhatsApp, 2026-11-28
The workspace checkout has migration `0002` for per-person WhatsApp opt-in and a per-centre optional manual number. Owners configure the number at `/i/<slug>/whatsapp/`; owners/managers prepare one-recipient announcements, and finance users see receipt drafts for opted-in students with valid phone numbers. The public fee page shows a contact link only when enabled. All links use official `wa.me` click-to-chat; CentreDesk does not send or verify delivery. Do not mistake this for an automated API integration, OTP flow or free bulk messaging. Read docs/WHATSAPP.md and ADR-013 before extension. An unofficial WhatsApp Web library was deliberately not installed. Local checks and 53-test SQLite suite passed with two PostgreSQL-only skips. Browser desktop and 390-pixel checks passed for the new screen, with no horizontal document overflow. The workspace preview server at 127.0.0.1:8001 was stopped. GitHub Actions run 46146685761 passed SQLite and PostgreSQL for commit `2511d82`. The user's Desktop checkout pulled that commit, copied its SQLite DB to ignored `.local/pre-whatsapp-migration.sqlite3` before migration, applied migration `0002`, passed 53 SQLite tests with 2 skips, and returned HTTP 200 for `/health/` on the running 127.0.0.1:8000 server. No centre WhatsApp number, external account, API token or recipient was connected/sent to during verification.

## Current extension — searchable public fee profiles, 2026-11-28
The centre `/pay/<slug>/` page now searches active students by name, exact roll code or full registered phone. Search lists up to ten names and roll codes; it does not show photos, parent details or fee amounts. Selecting a record and matching its registered phone opens a centre- and student-scoped profile for 15 minutes. The profile shows an optional photo, father/guardian details, all invoices, pending amounts and recorded payment receipts. No checkout or public payment write exists. The phone match is a weak shared-secret check and public name/code exposure needs a stronger privacy design before real minors' data is hosted. Photos are size/dimension/format checked, re-encoded to JPEG and stored in the database so existing encrypted SQLite snapshots include them. Migration `0003` adds father name and photo fields; `Pillow==13.0.0` is a new dependency. The workspace DB was copied to ignored `.local/pre-public-profile-migration.sqlite3` before applying `0003`. The canonical checkout ran 54 SQLite tests with 2 expected PostgreSQL-only skips, `check`, migration drift, dependency check, static collection and diff check. The public search entry screen was captured at desktop and 390-pixel widths. See ADR-014 and docs/TESTING.md. The preview server may still be running at 127.0.0.1:8001; check before reusing that port.

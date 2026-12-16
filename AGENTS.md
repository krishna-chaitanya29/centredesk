# Agent instructions

## Start here
1. Read `README.md`, `PLAN.md`, `DECISIONS.md`, `docs/HANDOFF.md`, and `docs/TESTING.md`.
2. Inspect the working tree before edits. Do not overwrite user changes or reset a database.
3. Keep `AGENTS.md`, `PLAN.md`, `DECISIONS.md`, and `docs/HANDOFF.md` current on every code or architecture change before committing. Record architectural changes in `DECISIONS.md` and meaningful changes in `CHANGELOG.md`.
4. Distinguish implemented, tested, and planned. Never imply production readiness from local tests.
5. For interface work, use only `.agents/skills/ui-ux-pro-max/SKILL.md`. Keep the existing CentreDesk UI and product facts as the source of truth; refine pages instead of generating a replacement design system. See `docs/DESIGN_AUDIT.md` for the page inventory and open design issues.

## Scope and architecture
CentreDesk is a multi-tenant education/coaching/tuition management SaaS. Django templates provide responsive Hub-and-Spoke UI (`config/urls.py`, `core/views.py`); Django ORM supports SQLite locally and MySQL/PostgreSQL for deployment, with OCI Object Storage for person photos. The source of truth for permissions is `core/access.py`; transactional business writes are in `core/services.py`.

## Invariants
- Every tenant route resolves membership from the authenticated user. Never trust a submitted institute ID.
- Filter every record lookup and form relation by the current institute. Inaccessible tenant IDs return 404; forbidden actions return 403.
- Apply permissions on the server, even when a button is hidden. No money or team actions for teachers/viewers.
- Keep money as Decimal; invoices/payments are immutable through UI. Lock writes, enforce positive amounts and outstanding balance, and preserve payment idempotency.
- Billing schedules belong to one student and generate period invoices idempotently. Manual cash may precede a test online request; reserve the invoice while an online request is pending. Never issue a gateway receipt from a browser redirect or QR display. Require a signed provider event or authenticated server-side fetch matching the exact centre, link, reference, INR amount and captured payment; deduplicate events. Uncertain provider results stay blocked for reconciliation.
- A joining concession is one immutable pre-billing tuition-waiver record per schedule, bounded by student joining and the first billing date. It does not cancel or refund a one-off invoice. Once bills or a waiver exist, lock the schedule's start and interval; updating its amount only affects future invoices. Search results may update while typing but must keep tenant, role, public privacy and throttle rules.
- Preserve CSRF protection. State changes must be POST. Do not add public payment settlement endpoints without signed provider verification and replay protection.
- The public `/pay/<centre-slug>/` route requires no account login. Name, roll code or full phone search can show limited matching student names and codes. Require the selected student's registered phone before showing their photo, parent details, invoices or payments; keep that access short-lived and centre scoped. The QR/share route is finance-role-only. Public pages must not write payments before a verified gateway integration exists.
- Keep the public profile, photo, online-start, and online-status endpoints behind the same student-scoped verification. This registered-phone check is a local MVP control, not OTP-grade identity proof. Use a shared cache before public exposure so throttles work across workers.
- WhatsApp supports Official Meta WhatsApp Cloud API (`graph.facebook.com/v21.0`) with encrypted per-institute tokens as well as manual click-to-chat fallback links. Never use unofficial WhatsApp Web automation, commit API tokens to Git, or treat manual drafts as OTP verification.
- Sandbox payments/subscriptions must be visibly labeled and disabled when DEBUG=0. Never request real credentials for basic local use or commit secrets.
- Only Razorpay test Payment Links have an adapter. Cashfree, PhonePe PG and PayU are researched, not working choices. Keep the centre's provider secrets encrypted with a server-held `GATEWAY_ENCRYPTION_KEY` outside Git. Do not infer production readiness from mocked gateway tests.
- Log business mutations without storing passwords, payment secrets, or unnecessary personal information in audit logs.
- The five public footer pages use shipped default copy until a superuser saves a `PlatformPage` override. Only `/platform/pages/` may edit these global pages. Render stored text with template autoescaping; contact details are separately validated. These are platform-wide pages, not per-institute policies.
- New people receive a centre-scoped, sequential prefix code under the institute write lock. Batch membership can be changed from person or batch forms; keep lead teacher, additional teachers, staff assignments and student enrollments tenant scoped and transactional.
- Do not collect or display Aadhaar numbers in Person forms or tables. Photos are decoded, resized, re-encoded as stripped JPEGs, and stored in private Object Storage (with DB blob fallback migrated via `migrate_photos_to_object_storage`). Existing status history starts with the state recorded during migration; do not claim earlier transitions were recovered.
- Attendance display choices are per institute and member (List, Cards, and Quick Grid: 1 click Present / double click Absent). Saving/resetting a display must not write attendance. Attendance history separates Students and Teachers/Staff rosters. Keep photo access restricted to members with attendance permission and avoid loading photo bytes for the full roster.
- Subscription expiry allows reads but prevents operational writes. Owner sandbox renewal is deliberately local-only.
- The current local database backup uses a private Oracle Object Storage bucket. Never commit `.local/`, the GPG passphrase, OCI CLI sessions, or database copies. Always restore to a separate file and verify integrity before any recovery of the live database. Keep backup object retention within the account's free allowance.

## Validation
Run `python manage.py check`, `python manage.py makemigrations --check --dry-run`, and `python manage.py test`. Run `collectstatic --noinput` for static changes. Add regression tests for tenant boundaries, role bypasses, money errors, and data integrity changes. Record exact results and untested environments in `docs/TESTING.md`. Use browser QA for significant UI changes when available.
For public deployment work, also run the read-only `python manage.py preproduction_check` and consult `docs/PREPRODUCTION.md`; local-demo blockers are expected.

## Working conventions
Use focused functions and explicit validations. Avoid adding a second frontend or services without a documented need. Do not publish, enable live charges, provision paid services or send external messages as part of routine development. A future hosted rollout needs its own concrete configuration and authorization.

## Handoff contract
At every stopping point and before every commit, update `AGENTS.md`, `DECISIONS.md`, `PLAN.md`, and `docs/HANDOFF.md` with current state, architectural rationale, latest commands/results, known bugs/limits, and next steps. Never write credentials into tracking files except clearly public local-demo credentials.

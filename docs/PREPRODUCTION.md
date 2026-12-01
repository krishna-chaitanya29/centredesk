# Pre-production review — 2026-12-01

This is a release gate for a **public** CentreDesk service. The current Desktop demo is local and is not approved for production. Run `python manage.py preproduction_check` with the proposed deployment environment and database. The command reads configuration, checks database connectivity and migrations, and reports photo bytes in the database. It exits nonzero for automated blockers and does not change data. Run `python manage.py check --deploy` too. Neither command replaces the manual checks below.

## File storage

- **Current:** student/staff photos are re-encoded as JPEG (at most 350 KB each) and stored in `Person.photo_jpeg` inside the database. Static files are built with WhiteNoise. There is no user-upload bucket or storage migration.
- **Gate:** before large-scale rollout, choose private object storage, use unguessable keys and short-lived authorized delivery, migrate existing photos, and verify access across tenants. Include photo objects in backup/restore tests. Do not put photos in a public static bucket. The pre-production command reports current photo count and bytes to size this work.

## Database

- **Current:** SQLite is the local default; PostgreSQL is tested in CI. The new readiness route `/health/ready/` runs `SELECT 1` and returns 503 when the database is unavailable. `/health/` remains process liveness only. The pre-production command blocks SQLite and pending migrations for public deployment.
- **Gate:** provision a dedicated PostgreSQL role and database, test the actual deployment connection and migrations, define retention/RPO/RTO, take encrypted backups, restore into a separate database, and compare tenant counts plus invoice/payment balances. Never run CI tests against production. Existing fee/dashboard/operator views materialize whole ledgers or people/photo rows; profile and load-test these with realistic tenant sizes before a 10,000-user claim.

## Security

- **Fixed in this pass:** public profile, photo, checkout creation, and payment-status routes now require a registered-phone match in a centre-and-student-scoped session for 15 minutes. Verification is throttled. Public search results show name and centre code without guardian data. Operator success banners no longer repeat new passwords. Tests cover direct URL access, incorrect phone, expiry, per-student scope, and attempt limit.
- **Gate:** a known phone number is weak proof of identity; add OTP or another verified family access method before exposing sensitive records at scale. Configure a shared cache for login/lookup throttles, then test abuse from multiple workers. Enforce HTTPS, secure cookies, HSTS, explicit hosts/origins, secret management and credential rotation; run an independent security/privacy review. Do not expose the seeded demo or local operator password publicly. Review the five public policy pages and replace placeholder contact details.

## Frontend

- **Current:** the phone-confirmation page was inspected in the browser at narrow width and dark theme. Existing owner/operator flows have earlier desktop/phone review. Forms retain CSRF and labels.
- **Gate:** test the full public payment, attendance, record, and finance journeys on real phones and desktop browsers, keyboard and screen readers. Check loading/error/empty states, zoom and color contrast in light and dark themes. No accessibility certification or automated end-to-end browser suite is claimed.

## Backend and scaling

- **Current:** tenant membership and service-layer money writes are tested. PostgreSQL jobs run in GitHub Actions. The app has a two-worker Gunicorn example, but no measured throughput or 10,000-concurrent-user evidence. Institute-level write locks intentionally serialize operations per tenant; list and ledger views are not uniformly paginated.
- **Gate:** create production-like load data, measure p95 latency, database CPU, memory, connection count and query count for search, attendance, fee ledger, operator overview and public checkout; add pagination/aggregations where measurements show pressure. Set worker and connection limits to fit the actual server and database. Confirm webhook idempotency under retries and concurrent requests against the chosen provider's test environment.

## Reliability and operations

- **Current:** liveness and database readiness are separate. Local SQLite-to-Oracle Object Storage scripts exist, but they do not back up a future PostgreSQL deployment. No production scheduler, monitoring/alerting or incident runbook is configured. `generate_due_fees` must run daily when recurring schedules are used.
- **Gate:** automate encrypted PostgreSQL backups and isolated restore drills; schedule fee generation with failure alerts; monitor availability, readiness, errors, queue/job outcomes, database capacity, gateway reconciliation and backup age. Practice rollback for a migration and define incident ownership. Do not reuse development Compose settings or demo credentials.

## Evidence and next decision

On the local workspace, `preproduction_check` connected to SQLite and deliberately exited nonzero with 10 configuration blockers: DEBUG, SQLite, default secret, hosts, HTTPS origins/cookies/redirect/HSTS, per-process cache, console email, and sandbox mode. `check --deploy` reported six expected warnings under local DEBUG settings. This is a **measurement of the current demo**, not a failed public deployment. See `docs/TESTING.md` for tests. Public launch remains blocked until the applicable gates are implemented and verified on the actual target environment.

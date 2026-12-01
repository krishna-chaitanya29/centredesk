# Deployment guide

For the current six-area release audit and open gates, see [Pre-production review](PREPRODUCTION.md). Run `python manage.py preproduction_check` against the proposed deployment environment; it exits nonzero when automated blockers remain and does not modify data. `/health/ready/` tests database readiness; `/health/` tests process liveness.

## Local SQLite
Run `sh scripts/dev.sh --demo`. Records persist in `db.sqlite3` in this project directory; source archives exclude it. The seed is repeat-safe. To start blank, use a separate checkout/directory and omit the seed; do not delete a database containing records you need.

## Native PostgreSQL
Create a database and a dedicated application role, then export POSTGRES_HOST, POSTGRES_PORT, POSTGRES_DB, POSTGRES_USER and POSTGRES_PASSWORD as shown in `.env.example`. The app reads environment variables directly; it does not auto-load `.env`. Run migrate, collectstatic, and the app with the same variables.

Tests create/drop `test_<POSTGRES_DB>` and need a dedicated role allowed to create test databases. Never point test settings at a production account. The concurrency tests execute only on PostgreSQL; SQLite reports them as skipped.

## Production preparation

1. Deploy the source via your chosen repository/hosting service. Do not include local demo DB, `.env`, or virtual environment. Use an empty production database.
2. Set DEBUG=0, a random SECRET_KEY of at least 50 characters, ALLOWED_HOSTS, PostgreSQL credentials and CSRF_TRUSTED_ORIGINS. Sandbox actions become unavailable. Keep secrets in the host's secret manager.
3. Terminate TLS at a trusted reverse proxy. Set TRUST_PROXY=1 only if that proxy strips incoming spoofed forwarded-protocol headers and supplies its own X-Forwarded-Proto. Otherwise leave it unset and configure the hosting environment appropriately. HTTP redirects and secure cookies are enabled with DEBUG=0.
4. Run `python manage.py migrate --noinput` once as a release step and `python manage.py collectstatic --noinput` during build. Do not race migrations across workers. Run `python manage.py check --deploy` with deployment settings.
5. Start `gunicorn config.wsgi:application --bind 0.0.0.0:8000 --workers 2`. Serve only behind the configured HTTPS proxy. `/health/` is a process liveness check, not database readiness.
6. Before opening registrations publicly, implement a shared rate limiter for login, signup and password-reset endpoints, verify email ownership/invitation flow, configure delivery, add monitoring, backups and security review. Default login throttling is per-process and unsuitable as the only public abuse control.
7. Complete payment/subscription integration acceptance tests before charging customers. Do not change DEBUG to work around missing billing functionality.

The Dockerfile and Compose example are included as a starting point. Compose binds the web port to loopback and uses openly documented local-only credentials. Its startup seed and development settings must not be carried into production. Docker image build/hosting deployment has not been exercised in this delivery.

## Backups and recovery
For production, use managed PostgreSQL backups plus periodic `pg_dump` to encrypted private storage. Record retention/RPO/RTO, test `pg_restore` into an isolated database, run tenant/ledger smoke tests against the restored copy and document recovery evidence. For a local SQLite demo, stop the server before copying `db.sqlite3`. No automated backup job is configured.

## Current deployment gates
Shared abuse protection, real billing lifecycle, email verification/delivery, operational monitoring/backup restore test, load testing and independent security/privacy review remain open. Data isolation has request-level tests, but there is no database RLS, formal penetration test or claim of regulatory certification.

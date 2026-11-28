# Architecture and data flow

## Request boundary
Django sessions authenticate the user. A tenant URL `/i/<slug>/...` resolves an Institute only through that user's Membership. `tenant_view` places the tenant and permission set on the request. Every lookup and relation form is filtered to that tenant. The public `/pay/<slug>/` route searches limited student identity fields within one institute and uses a separate 15-minute phone-confirmed session check before showing the selected student's photo and ledger. Photos are processed JPEG bytes in the database and served only through that checked route. There is no public JSON API yet; templates submit CSRF-protected HTML forms.

## Data model
Institute has Memberships and one Subscription. A Person is a student, teacher or other staff member; it is not an authentication account. A Batch belongs to a teacher and has Enrollment rows referencing students. ClassSession defines explicit start/end/room values. Attendance uniquely identifies person/date. Invoice references a student; Payment references an invoice and immutable idempotency key. AuditEvent records actor/action/type/id for business mutations.

## Mutations
`save_record` locks the institute, re-reads current subscription entitlement, validates tenant relations, checks student quota/batch capacity/session conflicts, validates the model, saves and logs in one transaction. `record_payment` locks the same institute and target invoice, verifies duplicate submission keys, amount and remaining balance, saves and logs atomically. UI write permissions are checked before invoking services. Services are internal and do not replace a caller's role checks.

Institute-level locking serializes operational writes per tenant. This prioritizes correctness at MVP scale over maximum concurrent throughput. PostgreSQL concurrent overpayment and idempotent retry behavior has dedicated tests. SQLite uses IMMEDIATE transactions because it has no row-level select-for-update support.

Model `clean()` protects related tenant boundaries when validation is invoked. Raw ORM `save()`, `bulk_create()` and direct SQL can bypass model validation; future imports, APIs and background jobs must explicitly use the service layer and appropriate role checks. Database constraints independently enforce core uniqueness and positive amounts, but do not enforce every cross-table tenant rule.

## UI
Responsive CSS uses a sidebar on desktop and horizontally scrollable navigation on phones. Wide tables scroll inside their panels. Forms have visible labels, error messages, focus indicators and CSRF tokens. JavaScript only supports mark-all-present, confirmation prompts and receipt printing; primary workflows use ordinary server forms.

## Integration boundary
`core/gateways.py` specifies checkout and webhook verification entry points. Sandbox checkout creates no external request; the authenticated route records a labeled simulation payment. LiveGateway raises NotImplementedError. Do not wire an unverified client success callback directly to `record_payment`. Implement durable provider-order mapping and a verified, replay-safe webhook service first.

## Deployment boundaries
Gunicorn serves Django; WhiteNoise serves collected static assets. Use a managed PostgreSQL database, HTTPS reverse proxy, shared cache/rate limiting, secret storage and real email provider for a future public deployment. The included Docker Compose is a local demonstration, not an audited production topology.

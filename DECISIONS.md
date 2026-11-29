# Architecture decisions

## ADR-001 — Django monolith with server-rendered UI (accepted 2026-11-28)
The user allowed Next.js/Django or an appropriate stack and prioritized executable, validated functionality. Use Django 5.2 LTS, templates, CSS and small progressive enhancements. This avoids maintaining two authentication stacks and a separate API for the MVP. Revisit an API/Next.js frontend when offline/mobile-app requirements justify it.

## ADR-002 — SQLite locally, PostgreSQL deployment configuration (accepted 2026-11-28)
Basic local use needs no credentials or database service. SQLite uses IMMEDIATE transactions and a busy timeout. PostgreSQL uses row locks for writes. SQLite cannot prove PostgreSQL concurrency behavior; integration validation against PostgreSQL is a separate release gate.
Reference: https://docs.djangoproject.com/en/5.2/ref/databases/

## ADR-003 — Shared schema, explicit institute scoping (accepted 2026-11-28)
Tenant models carry an institute foreign key. URL slugs resolve only for current memberships, relation querysets are scoped, model validation prevents foreign-tenant links, and permission gates run server-side. This is application-level isolation, not PostgreSQL row-level security. Future APIs/jobs must use the same explicit boundaries.

## ADR-004 — Immutable fee entries and transactional payment service (accepted 2026-11-28)
Money uses Decimal. Invoice balances are derived from payment rows. Positive amounts, balance limits, unique request keys and tenant locks prevent normal duplicate/overpayment paths. Existing entries are not edited/deleted through the product. Refunds/credit notes need a later append-only design.

## ADR-005 — No external charges in MVP (accepted 2026-11-28)
Manual payments represent already received/verified funds. Sandbox checkout is an authenticated simulation, visibly labeled; it writes demo ledger entries. LiveGateway fails closed until implemented. Subscription upgrades are local-only simulation. DEBUG=0 disables both simulations. No keys are required locally.

## ADR-006 — Daily attendance and explicit dated sessions (accepted 2026-11-28)
One attendance status per person/day, filterable by batch. This is daily institute attendance, not per-class attendance. Timetable entries are explicit dated sessions with room/teacher/batch collision checks; recurring rules and exceptions are future work. Use IST and INR for this MVP and label them in the UI.

## ADR-007 — Markdown is the agent handoff contract (accepted 2026-11-28)
AGENTS.md contains durable rules, PLAN.md progress, DECISIONS.md rationale, CHANGELOG.md outcomes, docs/TESTING.md evidence, and docs/HANDOFF.md the latest resumable state. Keep facts in their canonical file rather than duplicating detailed status throughout the repository. User explicitly requested maintained agent/plan/decision Markdown files.

## ADR-008 — Validate production database semantics locally (accepted 2026-11-28)
An isolated native PostgreSQL 16 server was available, so the full suite was run against PostgreSQL rather than relying only on SQLite. Two parallel-payment tests verify row-lock serialization and idempotency. All 48 tests pass there; SQLite skips those two checks. Docker/hosted infrastructure validation remains a separate gate.

## ADR-009 — Private Oracle staging over SSH tunnel (accepted 2026-11-28)
No domain is available yet. Deploy the first Oracle copy with DEBUG=0 and PRIVATE_TUNNEL_MODE=1, bind Gunicorn to loopback, keep application port closed publicly, and use an SSH tunnel for browser checks. This is encrypted in transit by SSH but lacks public-domain TLS and secure-cookie flags; never expose the tunnel endpoint to a public network. Switch off this mode when a domain, HTTPS proxy and production controls are in place.

## ADR-010 — Local app with private Oracle backups (accepted 2026-11-28)
Oracle A1 capacity has been unavailable for weeks, according to the user, and launch attempts returned out-of-host-capacity. Keep CentreDesk local with SQLite while using a private home-region Object Storage bucket for encrypted snapshots. Avoid an Oracle database migration, VCN changes, and public app exposure without a demonstrated need. Use the CLI security-token session for manual backups; scheduled backups require a separate credential design. Backup encryption uses a locally generated passphrase ignored by Git, which must be copied independently for disaster recovery.

## ADR-011 — Public centre QR entry with read-only fee lookup (accepted 2026-11-28)
Each existing institute slug gives one stable `/pay/<slug>/` URL and QR code; the finance role controls sharing. Visitors need no CentreDesk account. Require both a roll code and registered phone number to disclose outstanding dues; name-only lookup is too easy to guess. Return a generic mismatch error, avoid caching or indexing lookup results, and apply a basic local throttle. This is identification for lookup, not strong authentication. Never create a payment or receipt from the public browser before a provider confirms settlement through a verified, replay-safe webhook. A local loopback QR is useful for testing only; families need a public HTTPS address.

## ADR-012 — Student-first daily attendance (accepted 2026-11-28)
Show active students by default because teachers take that roster most often. Keep date, type and batch filters; provide quick name/code search and a bulk action that fills only unmarked statuses so existing absences are not overwritten. Show remaining unmarked count, retain server-side roster checks, and skip unchanged database writes. Mobile rows stack into cards while keeping the same accessible form controls.

## ADR-013 — Optional manual WhatsApp before paid automation (accepted 2026-11-28)
Centres can enable their own WhatsApp Business phone number without an API credential. Use WhatsApp's official click-to-chat links to prepare one-at-a-time receipt and announcement drafts; a staff member must review and send inside WhatsApp. Do not infer delivery from opening a link. Store a recipient opt-in flag (default false), and restrict configuration to owners and announcements to owners/managers. A phone number alone cannot power automatic sends or OTPs. Meta's Cloud API is the future supported automation path, but its category/market pricing and business onboarding apply. Do not use unofficial WhatsApp Web libraries as a production shortcut for a multi-centre SaaS. See docs/WHATSAPP.md for source links and known limits.

## ADR-014 — Searchable public student fee profile (accepted 2026-11-28)
The user requested name, phone or roll search with a matching list, optional photo and father name, plus a selected student's pending and paid history. Public search returns at most ten active students from one centre and shows names and roll codes only. Selecting a student requires the exact registered phone; a centre-scoped session expires after 15 minutes before photo, family details or ledger are available. This is a weak shared-secret check, not guardian authentication. Search and verification share the existing process-local throttle; no public financial write is allowed. Optional uploads are checked for format, byte size and dimensions, re-encoded as JPEG to strip ancillary metadata, then stored in the database so the existing encrypted SQLite backup includes photos. This adds database size and should move to private object storage with backup policy at scale. A centre privacy setting and stronger guardian verification are needed before a public launch involving real minors.

## ADR-015 — Person codes, batch assignments and attendance history (accepted 2026-11-29)
The centre chooses a letter prefix on person creation; the service allocates its next three-or-more digit number while locking the institute, and saves the prefix as that centre's next default. Existing codes remain stable. A batch keeps a lead teacher and can have additional teachers, staff and unlimited student enrollments. Student/teacher/staff batch choices on the person form and teacher/student choices on the batch form save in one transaction. Changing teachers on a batch with future sessions is blocked; adding a teacher through the person form rechecks future schedule conflicts. An agreed student fee is reference data and does not create an invoice. A student requires one guardian field; the old father_name column is retained only for legacy data and copied into an empty guardian field on migration. WhatsApp permission moves to the owner-controlled WhatsApp page. Status events begin with the imported current state, since earlier changes cannot be reconstructed. History reports use current batch membership and daily institute-wide attendance, so old batch comparisons may change after a transfer; a dated membership ledger is future work. Photos accept bounded camera/upload originals, then strip metadata and store a JPEG of at most 350 KB. Full Aadhaar numbers are deliberately rejected; only the optional last four digits are stored in Person. UIDAI's [Aadhaar Data Vault FAQ](https://uidai.gov.in/images/FAQs_Aadhaar_Data_Vault_03112025_v10.pdf) describes separate controls for full Aadhaar storage, which this MVP does not implement.

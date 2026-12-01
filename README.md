# CentreDesk

Source repository: https://github.com/krishna-chaitanya29/centredesk (private).

An executable multi-tenant education/coaching/tuition management MVP. Includes responsive desktop/mobile pages, records, attendance, dated class scheduling, fee ledger, manual receipts, sandbox payment flow, optional manual WhatsApp drafts, institute plans, roles and audit history. Built with Django 5.2 LTS and Python; SQLite is the credential-free local default, PostgreSQL is supported and tested.

This is a working local MVP, not a complete commercial ERP or a production launch. Razorpay test-mode Payment Links are available per centre when the operator supplies an encryption key and that centre supplies test credentials. Live payment collection and subscription billing remain disabled.

Before any public launch, use the [pre-production review](docs/PREPRODUCTION.md) and run `python manage.py preproduction_check` with the real deployment settings. Its local-demo failure is intentional. The public fee account now asks for the registered phone before showing a student's private details; a verified OTP or family login remains a production privacy gate.

## Quick start — macOS / Linux

Requires Python 3.12–3.15 (validated locally on 3.14.3 and 3.15). From this project directory:

```sh
sh scripts/dev.sh --demo
```

Open http://127.0.0.1:8000. The script creates `.venv`, installs pinned dependencies, migrates the database, collects assets, seeds demo data once and starts the app. First installation requires internet access. Stop with Ctrl+C. Subsequent runs preserve records.

Use a normal browser for local form submissions. Codex's in-app browser may send `Origin: null`, which Django correctly rejects with CSRF 403; CentreDesk does not disable that protection.

Demo login: **owner / DemoPass!2026**. Other roles: `manager`, `teacher`, `accountant`, `viewer`, all with the same local demo password. `otherowner` opens the isolated Northstar institute. All seeded names, emails, fees and transactions are fictitious. Never expose a demo database publicly.

Run without `--demo` for a clean workspace and use **Create a workspace**. A signed-in user can create another institute under the same account. `seed_demo` never resets existing data/passwords and refuses to run when DEBUG=0.

### Manual setup / Windows

```sh
python -m venv .venv
# macOS/Linux: source .venv/bin/activate
# Windows PowerShell: .venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python manage.py migrate
python manage.py collectstatic --noinput
python manage.py seed_demo
python manage.py runserver
```

Omit the seed command for a blank database. Windows setup is documented but not executed in this delivery. Existing workspace verification used an environment under `work/venv`; the delivered project has no dependency on that path.

## Try the workflows

1. Sign in as `owner`, open BrightPath and inspect the overview.
2. **People → Add person**: choose a centre code prefix such as `BG`; CentreDesk assigns `BG001`, `BG002`, and so on. Select optional batches after choosing student, teacher or staff. Students require one father/mother/guardian name and can have an agreed fee independent of batch, school/college roll number, and optional Aadhaar last four digits. The agreed fee is a reference, not an invoice. Use **Take photo** on a supported phone or **Upload photo**; originals up to 12 MB are resized to a private JPEG of at most 350 KB. Both active and inactive people remain visible with recorded status history. Existing records have an imported starting state; earlier changes cannot be reconstructed.
3. **Batches → Add/Edit batch**: choose a lead teacher, then toggle optional additional teachers and enrolled students in the lists. Teacher choices show current batch assignments. There is no seat limit. Batch cards show each teacher's attendance for today and the enrolled-student list.
4. **Schedule → Schedule class**: add explicit date/time sessions. Overlapping batch, room or assigned-teacher bookings are rejected. The schedule shows each assigned teacher's daily attendance on the session date. Times are IST; multi-day sessions show the ending date.
5. **Attendance**: students load first. Choose a date/type/batch and search by name or code. Switch between List and Cards, choose optional photo/code/type/school-roll/guardian/phone details and 2–4 desktop card columns, then **Save view** for your account or **Reset format**. Tap Present, Absent, Late or Leave on each person, or use **All visible present/absent** for the current search; **Undo unsaved changes** restores the loaded statuses. Then **Save attendance** to write the marks. View settings and attendance save are separate. Teacher rosters show all teachers until a batch is selected. **View attendance history** shows centre counts, batch counts and a person-by-day roster for a week or month. Daily attendance is institute-wide, not per-class; past batch reports use current assignments. Future dates are rejected.
6. **Fees & payments**: search as you type by student name, centre/school roll, guardian or phone; open the student's account to see their batch, joining date, billing terms, paid/pending bills and receipts. Set a student-specific monthly, two-month or quarterly amount and first billing month, then generate due periods. If billing starts after joining, record an agreed tuition-free joining period with dates and a reason. This leaves any separate one-off invoice untouched. Select **Collect fee for this bill** on an unpaid bill. Full cash is prefilled; enter a smaller amount for part cash, save it, then request the balance online if a test gateway is connected. Non-cash manual entries require a reference. Print a receipt or save it as PDF using the browser print dialog. Run `python manage.py generate_due_fees` daily if you use schedules; no job runner is bundled.
7. **Simulate gateway success** settles the remaining demo balance and creates a receipt explicitly marked SANDBOX. It makes no external call or charge. Sandbox entries affect local dashboard totals.
8. **Subscription**: simulate a Starter/Growth/Scale plan. Active-student limits and expired-plan read-only behavior are implemented; pricing and recurring charges are not. Sandbox controls are disabled with DEBUG=0.
9. **Team & access**: create a role account or revoke its institute membership. Users can change their passwords. Password-reset emails print in the local server terminal until SMTP is configured.
10. Export the fee ledger as CSV and inspect **Activity log** for recorded changes.
11. **Fees & payments → Share payment link**: download or print the centre QR code. The `/pay/<centre-slug>/` page opens without sign-in; visitors search by student name, centre/school roll, guardian or registered phone. They select a match and confirm that student's registered phone to view photo, guardian, paid/pending periods and receipts. With a centre-owned Razorpay test connection, they can open a hosted test checkout for a selected invoice. A QR containing `127.0.0.1` works only on the computer running CentreDesk. Fresh demo data uses **Aarav Kumar / S-001 / 9876543210**; on an existing demo database, add a phone through **People → Edit**.
12. **Fees & payments → Payment gateway**: an owner can enter that centre's Razorpay **test** key and webhook secret after the server operator sets `GATEWAY_ENCRYPTION_KEY`. An office user can create a test checkout link and show its QR; a receipt is recorded only after signed webhook or server-side provider confirmation. Without a public HTTPS webhook endpoint, the **Check provider status** button supports local testing. See [fee collection and gateway setup](docs/PAYMENT_GATEWAYS.md). Cashfree, PhonePe PG and PayU are researched but not implemented.
13. **WhatsApp (optional)**: the owner enters the centre's international WhatsApp number and enables manual links. Record a person's phone in **People**, then their permission under **WhatsApp → Recipient permission**. Finance users can open a receipt draft; owners/managers can prepare a one-person announcement draft. A staff member sends it from the centre's signed-in WhatsApp app. This is not automatic sending, PDF delivery or OTP verification. See [WhatsApp setup and cost choices](docs/WHATSAPP.md).

## Platform public pages

Sign in at `/platform/login/` with a Django superuser, open **Platform → Public pages**, and choose **Edit page** for Terms, Privacy, Shipping, Refunds, or Contact. Enter a title and plain-text paragraphs separated by blank lines; the Contact editor also accepts support email, phone, and address. **Save and publish** updates the public URL immediately. Until a page is saved, it uses the copy shipped with the application. The list shows default/customized state and the last editor/time. Institute owners cannot edit these platform-wide pages. Review the default policy statements and placeholder contact details before publishing a live service.

Create an operator account locally with `python manage.py createsuperuser` if none exists. Do not use a demo or shared password on a public deployment.

## Permissions

All authenticated institute members can view overview, people, batches and schedules. Viewer and teacher visibility includes institute contact records; this is not a student portal or teacher-assigned-only privacy model.

| Capability | Owner | Manager | Teacher | Accountant | Viewer |
|---|---|---|---|---|---|
| Manage records, enrollments, sessions | Yes | Yes | No | No | No |
| Record institute-wide attendance | Yes | Yes | Yes | No | No |
| Invoices, payments, receipts, exports | Yes | Yes | No | Yes | No |
| Configure centre test gateway credentials | Yes | No | No | No | No |
| View audit log | Yes | Yes | No | No | No |
| Create/revoke team logins | Yes | No | No | No | No |
| Change subscription sandbox plan | Yes | No | No | No | No |
| Configure centre WhatsApp number | Yes | No | No | No | No |
| Prepare announcement drafts | Yes | Yes | No | No | No |
| Open receipt WhatsApp draft | Yes | Yes | No | Yes | No |

## Tests

```sh
sh scripts/check.sh
```

Or, in an activated environment: `python manage.py collectstatic --noinput` then `python manage.py test core`. Run commands from the project directory. The `core` label is explicit to avoid accidental zero-test discovery from a parent folder. See [verification evidence](docs/TESTING.md).

## PostgreSQL and Docker

A local Docker Compose example is included:

```sh
docker compose up --build
# Run tests against the Compose PostgreSQL database:
docker compose exec web python manage.py test core
# Stop without deleting the named data volume:
docker compose down
```

Docker Compose was tested locally on 2026-11-28: PostgreSQL became healthy, the web service started, and all 48 core tests passed. See the verification record. Do not use the demo Compose password or DEBUG setting on a public server. See [deployment instructions](docs/DEPLOYMENT.md).

## Oracle backup for local use

The current local copy has an encrypted backup in a private Oracle Object Storage bucket. Run `python3 scripts/oci_backup.py` from the project directory while your Oracle CLI session is valid. See [Oracle local backup guide](docs/ORACLE_LOCAL.md) for setup, restore verification and the separate passphrase you must retain. No Oracle VM is running.

## Connections required later

Nothing external is required after installing dependencies for basic local operation. For a real hosted service, connect a repository/CI account, hosting and managed PostgreSQL, your domain/TLS, a payment gateway, email, and optional messaging/object storage. See [integration checklist](docs/INTEGRATIONS.md) for exact status and responsibilities. No keys are bundled or requested for local testing.

## Repository map and AI handoff

- `AGENTS.md`: durable coding-agent rules and invariants.
- `PLAN.md`: current implementation and production backlog.
- `DECISIONS.md`: architecture rationale and tradeoffs.
- `CHANGELOG.md`: meaningful implementation changes.
- `docs/HANDOFF.md`: latest resumable state and next steps.
- `docs/TESTING.md`: executed checks and limitations.
- `docs/ARCHITECTURE.md`: data flow and extension points.
- `docs/WHATSAPP.md`: optional manual setup, cost tradeoffs and automation backlog.
- `docs/PAYMENT_GATEWAYS.md`: office/public fee collection flow, test connection, provider research and limits.
- `.agents/skills/ui-ux-pro-max/`: the interface review skill for future coding agents. Use it to refine existing screens without replacing CentreDesk's established UI.
- `config/`: settings, routes and WSGI entry point.
- `core/`: models, forms, permissions, services, views, tests and migrations.
- `templates/`, `static/`: responsive UI and print styles.

## Explicit limits

No live gateway, live subscription billing, automatic WhatsApp delivery or WhatsApp OTP, refunds/credit notes, tax invoice logic, email verification/invitations, general attachments, full parent/student portals, exams, payroll, recurring timetable rules or bulk import. Student fee schedules generate invoices through a staff action or daily command; a production scheduler is not configured. Razorpay test requests are mocked in automated tests; no real provider payment was executed. Registered-phone matching is a weak check, not strong identity verification. Search exposes student names and roll codes to anyone with the centre link; do not put real minors' data on a publicly reachable server without a stronger privacy design. Photos are stored in the database and increase backup size. Full Aadhaar numbers are not stored; the optional last four digits are only a reference. Daily attendance has no per-class history, and historical batch reports use current assignments. Lists are not paginated. Application-level tenant isolation is tested but does not replace a production security review. Login and public lookup throttling use process-local cache; deploy a shared limiter before multi-worker public operation. There is no broad load, accessibility, cross-browser or backup-recovery certification. Audit records identify actor/action/record, without field-by-field history or tamper-evident storage.

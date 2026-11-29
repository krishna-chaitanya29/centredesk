# Integration checklist

No credentials are needed for local MVP workflows. Supply credentials through the deployment provider's secret manager, never chat, source control or Markdown logs.

| Connection | Needed for | Current state | User/operator action |
|---|---|---|---|
| GitHub or another Git host | Source history, reviews and CI | Private krishna-chaitanya29/centredesk repository connected; source pushed and CI triggered | Use the repository for changes and review Actions results |
| Hosting + PostgreSQL | Shared hosted app and durable data | Gunicorn/Docker configuration supplied; native PostgreSQL tests executed | Select account/region, provision database, set env, deploy, run migrations |
| Domain + TLS | Trusted public address | Not connected | Supply domain, configure DNS and HTTPS, allowed hosts and CSRF origins |
| Payment gateway | Actual online student fees | Per-centre Razorpay **test** Payment Links, signed webhook and server-side fetch implemented; no live calls or provider test transaction executed | Operator sets `GATEWAY_ENCRYPTION_KEY`; each owner enters their Razorpay test key/secret and webhook secret; test in the provider sandbox, then complete reconciliation/security review before any separate live implementation. See `docs/PAYMENT_GATEWAYS.md` |
| SaaS billing provider | Recurring institute subscriptions | Local trial/entitlements and simulated renewal only | Define pricing and lifecycle, implement verified subscription webhooks and grace/cancellation policy |
| Email / SMTP | Password reset and future notifications | Console backend locally; SMTP settings available | Verify sender/domain, configure SMTP env and delivery monitoring |
| WhatsApp | Manual receipt and one-recipient announcement drafts | Optional centre number and opt-in flag; official click-to-chat links, no API send or delivery status | Use the centre's signed-in WhatsApp Business app for manual sends; see docs/WHATSAPP.md |
| Automated messaging / OTP | Scheduled receipts, bulk announcements and verification | Not implemented | Select the official Cloud API account model, per-centre credentials and approved templates; implement consent, queue, billing controls and verified delivery webhooks |
| Object storage | Future attachments and large private media | Person photos are processed and stored privately in the database; Oracle Object Storage is used for encrypted local database backups | Choose scoped private storage and upload validation before moving photos or adding attachments |
| Monitoring and backups | Production operations | Health URL and stdout logs only | Configure alerts, log retention, encrypted backups and restore rehearsals |

## Payment implementation acceptance criteria

1. Persist provider checkout/order ID with institute, invoice, amount in minor units, currency and lifecycle state. Never trust browser-submitted amounts.
2. Use sandbox keys first. Encrypt each centre's credentials with a server-held key outside Git. A browser “success” is not proof of settlement.
3. Verify raw-body webhook signature with the official SDK/spec, compare exact order/amount/INR mapping and accepted terminal state, reject replay or conflicting settlement, and make processing idempotent.
4. Separate failed/pending/captured/refunded states. Model refund and credit-note entries before supporting money reversal. Reconcile provider records independently.
5. Test duplicate/out-of-order webhooks, invalid signature, wrong tenant/order/currency/amount, timeout retry and simultaneous manual/payment-provider settlement.
6. Enable live charging only after operator approval and provider account activation. Remove simulation data from the production database.

The public URL is `/pay/<centre-slug>/`; the finance-role share page is `/i/<centre-slug>/fees/share/`. QR codes must be regenerated from the hosted HTTPS origin after deployment. The public lookup accepts name, roll, guardian or full phone, then requires the selected student's registered phone before showing private details or enabling test checkout. This is not strong identity verification. Never turn a checkout redirect into a payment success without provider verification.

## Subscription extension
Only a trusted operator or verified billing event should change real entitlements. There is no production self-service renewal endpoint or operator UI yet. Existing local sandbox activation is deliberately disabled when DEBUG=0; do not enable DEBUG to renew real customers.

# Fee collection and gateway setup

Updated 2026-11-29. CentreDesk implements **Razorpay test-mode Payment Links** for the first provider. The model can hold other provider choices, but Cashfree, PhonePe PG and PayU adapters are not implemented. Real-money checkout is disabled. Provider fees, eligibility, settlement timing and live onboarding are determined by each centre's agreement with its provider; CentreDesk does not quote or set them.

## Optimized collection flow

1. Find a student in **Fees & payments** by name, centre/school roll code, guardian name or phone. Staff see photo (if uploaded), guardian, and the complete fee account. The public centre page can be searched by those values, but requires the selected student's registered phone before showing photo, guardian and payment history. This remains a weak shared-secret check for a future public release involving minors.
2. Set a student-specific amount and **Monthly**, **Every 2 months**, or **Quarterly** schedule. The first billing month is the first day of a month; the due day is 1–28. Generate periods through today from the student page, or run `python manage.py generate_due_fees` daily. Generation is idempotent. Old invoice amounts are preserved when the schedule amount changes. A schedule's start and interval cannot be changed after it has generated invoices.
   If a student joined before the first billing month and the centre agreed to waive tuition for those joining days, record the dates and reason in **Joining concession** on the student fee account. The waiver is separate from payments and one-off bills; it also locks the schedule's start and interval.
3. Select the specific invoice/period. Record already-received cash (full or partial) in the office. For cash plus online, record cash **first**, then create an online request for any amount from ₹1 through the remaining balance. The QR encodes the gateway-hosted link for this **one student and invoice**; it is not an unverified UPI QR. The customer sees the student/code and invoice before opening checkout.
4. The link is a request, not proof of payment. A signed `payment_link.paid` webhook, or the **Check provider status** button, fetches the exact link using that centre's API credentials. CentreDesk requires matching link ID, amount, INR currency, unique reference, paid status and a captured provider payment before adding one immutable ledger entry. The same event/retry cannot create another receipt.
5. While a link is pending, additional manual payments for that invoice are blocked. A provider-confirmed expired/cancelled link with zero paid amount releases the invoice. If link creation has an uncertain result or provider money exceeds the current invoice balance, the attempt is flagged **Needs reconciliation** and no receipt is issued automatically. Resolve against the provider dashboard before taking more money.
6. Batch cards show each enrolled student's overall paid/pending periods and link to the student fee account. A student can belong to multiple batches; those amounts are labelled as the student's overall account and are not double-counted as batch revenue.

## Connect Razorpay test mode

A CentreDesk server operator must generate a persistent Fernet key, keep it outside Git, and start the app with it:

```sh
.venv/bin/python -c 'from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())'
export GATEWAY_ENCRYPTION_KEY='<generated value>'
sh scripts/dev.sh --demo
```

Do not use the demo key for real credentials. Back up this key separately; without it, stored centre credentials cannot be decrypted. Use a private server secret manager for hosted deployment. Centre owners then open **Fees & payments → Payment gateway**, choose their own Razorpay **test** key ID and secret, set a separate test webhook secret in Razorpay, and enable test checkout. CentreDesk encrypts both secrets in the database and never displays them again. They can use a centre-specific public HTTPS webhook URL shown on the setup page and subscribe to `payment_link.paid`. A `127.0.0.1` URL cannot receive provider webhooks. For local office testing, use **Check provider status** after checkout; it verifies through Razorpay's API without a public webhook. Test checkout cannot use live `rzp_live_` keys.

The QR shown to office staff is a QR of the provider's hosted **test** checkout URL. Razorpay's test-mode UPI-specific Payment Link is not available according to its API documentation, so CentreDesk creates a standard Payment Link instead. A QR scan opens that hosted test page. This is not a real UPI collection until a live provider connection is separately built and approved.

## Provider research and extension points

| Provider | Official starting point | CentreDesk status |
|---|---|---|
| Razorpay | [Payment Links](https://razorpay.com/docs/payments/payment-links/), [create API](https://razorpay.com/docs/api/payments/payment-links/create-standard/), [webhook validation](https://razorpay.com/docs/webhooks/validate-test/) | Test adapter, encrypted centre settings, hosted link, QR, signed webhook and server-side fetch |
| Cashfree | [Payments overview](https://www.cashfree.com/docs/payments/overview), [Payment Links](https://www.cashfree.com/payment-links/) | Research only; needs its own auth, order/link, webhook and fetch adapter |
| PhonePe PG | [Payment Gateway docs](https://developer.phonepe.com/payment-gateway) | Research only; uses a different checkout and status contract |
| PayU | [Payment Links docs](https://docs.payu.in/docs/payment-links), [API reference](https://docs.payu.in/docs/payment-links-apis) | Research only; Payment Links APIs use OAuth2 credentials according to PayU's docs |

Provider contracts are intentionally separate. Do not treat one provider's callback, signature, reference or status shape as another's. A future adapter must pass the same tenant, invoice, exact-amount, capture, retry and reconciliation tests before it appears as an enabled centre choice. Live launch also needs public HTTPS, real gateway account onboarding, refunds/chargebacks, settlement reconciliation, a privacy review, monitoring and recovery checks.

## Current limits

- No live charges, live subscription billing, refunds, credit notes or payment-provider reconciliation UI.
- The local process cache throttles public searches and status checks, but a shared limiter is required at scale.
- The public phone check is not strong identity verification. Do not publish minors' details or enable live payments on the local demo.
- Due invoice generation is a repeatable command or staff action, not a configured background scheduler. A production job runner must run it daily.
- Provider test credentials and a public HTTPS domain are **not** bundled. No provider API call or real webhook was made in the automated suite; network calls were mocked.

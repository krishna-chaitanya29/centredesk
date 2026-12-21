"""Global superadmin payment gateway configuration and online-only subscription billing.

Completely separate from per-centre PaymentGatewayConnection (which collects student fees
into each centre's own bank/UPI account). PlatformGatewayConfig collects SaaS subscription
payments into CentreDesk's platform account via online checkout only.
"""
import base64
import hashlib
import hmac
import json
import os
import re
from datetime import timedelta
from decimal import Decimal
from urllib.error import HTTPError, URLError
from urllib.parse import urlparse
from urllib.request import Request, urlopen

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.utils import timezone

from .models import AuditEvent, Institute, PlatformGatewayConfig, Subscription, SubscriptionOrder
from .online_gateway import decrypt_config, decrypt_secret, encrypt_config, encrypt_secret, verify_payu_response_hash, verify_payu_transaction

PLATFORM_PROVIDER_SPECS = {
    'razorpay': {
        'label': 'Razorpay',
        'adapter_status': 'ready',
        'status_label': 'Payment Link + Webhook ready',
        'summary': 'Auto-verified payment links & HMAC-SHA256 webhooks (test & live).',
        'what_it_is': 'Collects CentreDesk SaaS subscription payments from institute owners via Razorpay Payment Links (UPI, cards, netbanking) directly into your CentreDesk account.',
        'where_to_get': 'Razorpay Dashboard → Account & Settings → API Keys (Key ID & Key Secret) and Webhooks → Add New Webhook.',
        'url_label': 'Platform Razorpay Webhook URL',
        'webhook_event': 'Paste this URL in Razorpay → Webhooks → Add New Webhook and tick payment_link.paid (optionally also payment_link.expired & payment_link.cancelled). Extra events you tick are safely ignored without error.',
        'fields': [
            {'name': 'key_id', 'label': 'Key ID', 'required': True, 'secret': False, 'placeholder': 'rzp_test_... or rzp_live_...', 'help': 'Public Razorpay API Key ID from Account & Settings → API Keys (starts with rzp_live_ or rzp_test_).'},
            {'name': 'key_secret', 'label': 'Key Secret', 'required': True, 'secret': True, 'placeholder': 'Razorpay Key Secret', 'help': 'Private API Secret paired with Key ID (encrypted with Fernet at rest).'},
            {'name': 'webhook_secret', 'label': 'Webhook Secret', 'required': True, 'secret': True, 'placeholder': 'Razorpay Webhook Secret', 'help': 'Any strong secret string — must match Razorpay Dashboard → Webhooks → Secret so signatures verify.'},
        ],
    },
    'cashfree': {
        'label': 'Cashfree PG',
        'adapter_status': 'ready',
        'status_label': 'Payment Link + Webhook ready',
        'summary': 'Auto-verified Cashfree Payment Links (sandbox & production).',
        'what_it_is': 'Collects CentreDesk SaaS subscription payments via Cashfree Payment Links with automatic signature verification.',
        'where_to_get': 'Cashfree Merchant Dashboard → Developers → API Keys (App ID & Secret Key) and Developers → Webhooks.',
        'url_label': 'Platform Cashfree Webhook URL',
        'webhook_event': 'Configure this endpoint in Cashfree Developers → Webhooks and enable PAYMENT_LINK_EVENT (CentreDesk also passes notify_url automatically and handles PAID, EXPIRED, and CANCELLED).',
        'fields': [
            {'name': 'app_id', 'label': 'App ID (Client ID)', 'required': True, 'secret': False, 'placeholder': 'CF...', 'help': 'Cashfree x-client-id / App ID from Developers → API Keys.'},
            {'name': 'secret_key', 'label': 'Secret Key', 'required': True, 'secret': True, 'placeholder': 'cfsk_...', 'help': 'Cashfree x-client-secret generated alongside App ID.'},
            {'name': 'webhook_secret', 'label': 'Webhook Secret', 'required': False, 'secret': True, 'placeholder': 'Optional webhook secret', 'help': 'Used to validate Cashfree x-webhook-signature (defaults to Secret Key if blank).'},
        ],
    },
    'phonepe': {
        'label': 'PhonePe PG',
        'adapter_status': 'ready',
        'status_label': 'Checkout + X-VERIFY ready',
        'summary': 'PhonePe PG v1 checkout with SHA-256 X-VERIFY callback validation.',
        'what_it_is': 'Collects CentreDesk SaaS subscription payments via PhonePe PG v1 Pay Page with server-to-server SHA-256 X-VERIFY verification.',
        'where_to_get': 'PhonePe Business Dashboard → Developer Settings / Production or UAT Credentials.',
        'url_label': 'Platform PhonePe S2S Callback URL',
        'webhook_event': 'Automatic: CentreDesk sends this exact URL as callbackUrl on every PhonePe checkout and normalizes COMPLETED / FAILED responses via X-VERIFY.',
        'fields': [
            {'name': 'merchant_id', 'label': 'Merchant ID', 'required': True, 'secret': False, 'placeholder': 'PGTESTPAYUAT or live MID', 'help': 'PhonePe Merchant ID (MID) issued for UAT sandbox or Production.'},
            {'name': 'salt_key', 'label': 'Salt Key', 'required': True, 'secret': True, 'placeholder': 'PhonePe Salt Key', 'help': 'PhonePe API Salt Key used to sign checkout payloads and verify callbacks.'},
            {'name': 'salt_index', 'label': 'Salt Index', 'required': True, 'secret': False, 'placeholder': '1', 'help': 'Key index number shown next to your active Salt Key in PhonePe (usually 1).'},
        ],
    },
    'payu': {
        'label': 'PayU',
        'adapter_status': 'ready',
        'status_label': 'Hosted Checkout + Verify API ready',
        'summary': 'PayU Hosted Checkout with SHA-512 hash verification and Verify API.',
        'what_it_is': 'Collects CentreDesk SaaS subscription payments via PayU Hosted Checkout (UPI, cards, netbanking) with SHA-512 callback and status verification.',
        'where_to_get': 'PayU Dashboard → Profile / Integration Details → Key & Salt.',
        'url_label': 'Platform PayU Webhook / Callback URL',
        'webhook_event': 'Paste this URL in PayU Dashboard → Settings → Webhooks. CentreDesk also verifies SHA-512 hash automatically on checkout return.',
        'fields': [
            {'name': 'merchant_key', 'label': 'Merchant Key', 'required': True, 'secret': False, 'placeholder': 'PayU Merchant Key', 'help': '6–12 character PayU Merchant Key from Integration Details.'},
            {'name': 'merchant_salt', 'label': 'Merchant Salt', 'required': True, 'secret': True, 'placeholder': 'PayU Merchant Salt', 'help': 'PayU Merchant Salt used for SHA-512 transaction hash verification.'},
        ],
    },
    'upi_direct': {
        'label': 'Direct UPI ID / QR (0% fee)',
        'adapter_status': 'ready',
        'kind': 'manual_qr',
        'status_label': '0% fee UPI QR ready',
        'summary': 'Show your UPI ID & amount-locked QR code on every centre’s Subscription page.',
        'what_it_is': 'Lets institute admins scan a dynamically amount-locked UPI QR code (or tap Pay in UPI app) to send your subscription fee with 0% gateway charges, then submit their UTR for 1-click verification.',
        'where_to_get': 'Use your bank or merchant VPA (e.g. GPay Business, PhonePe Business, Paytm Business, or bank UPI ID).',
        'url_label': 'How clients pay with this setup',
        'webhook_event': 'No webhook needed — each centre sees your UPI QR & Pay button inside /i/<centre>/subscription/ and submits their 12-digit UTR.',
        'fields': [
            {'name': 'upi_id', 'label': 'Your UPI ID (VPA)', 'required': True, 'secret': False, 'placeholder': 'kc@okicici', 'help': 'Merchant or personal bank UPI ID where subscription payments arrive.'},
            {'name': 'payee_name', 'label': 'Payee / Business Name', 'required': True, 'secret': False, 'placeholder': 'CentreDesk', 'help': 'Name displayed inside the customer’s UPI app.'},
        ],
    },
    'custom_link': {
        'label': 'Custom Payment Link',
        'adapter_status': 'ready',
        'kind': 'manual_link',
        'status_label': 'External payment link ready',
        'summary': 'Use any external payment page (Razorpay.me, PayU, Instamojo, Stripe, Paytm) with reference verification.',
        'what_it_is': 'Displays your external HTTPS payment link alongside each institute’s subscription amount due, letting center admins pay there and submit their transaction reference.',
        'where_to_get': 'Copy your HTTPS payment link from Razorpay Pages/Me, PayU, Instamojo, Paytm Payment Links, or bank portal.',
        'url_label': 'How clients pay with this setup',
        'webhook_event': 'No webhook needed — clients open your link from /i/<centre>/subscription/ and enter their payment reference.',
        'fields': [
            {'name': 'payment_url', 'label': 'Payment Page URL (https://)', 'required': True, 'secret': False, 'placeholder': 'https://rzp.io/l/centredesk', 'help': 'Must start with https:// — clients open this link to pay.'},
            {'name': 'instructions', 'label': 'Payment Instructions (optional)', 'required': False, 'secret': False, 'placeholder': 'Pay the exact subscription amount shown and enter your transaction reference below.', 'help': 'Short guidance displayed next to your payment button.'},
        ],
    },
}

RAZORPAY_LINKS_URL = 'https://api.razorpay.com/v1/payment_links'


API_PLATFORM_PROVIDERS = ('razorpay', 'cashfree', 'phonepe', 'payu')


def get_active_platform_gateway():
    if not os.environ.get('GATEWAY_ENCRYPTION_KEY'):
        return None
    return PlatformGatewayConfig.objects.filter(enabled=True, provider__in=API_PLATFORM_PROVIDERS).order_by('-updated_at').first()


def get_platform_payment_setups():
    """Return all payment setups currently enabled by Superadmin (API gateway, Direct UPI, Custom Link)."""
    api_gw = get_active_platform_gateway()
    upi_cfg = None
    upi_data = None
    custom_cfg = None
    custom_data = None
    if os.environ.get('GATEWAY_ENCRYPTION_KEY'):
        upi_cfg = PlatformGatewayConfig.objects.filter(provider='upi_direct', enabled=True).first()
        if upi_cfg and upi_cfg.encrypted_config:
            try:
                loaded = decrypt_config(upi_cfg)
                if loaded.get('upi_id'):
                    upi_data = {'cfg': upi_cfg, 'upi_id': loaded['upi_id'], 'payee_name': loaded.get('payee_name') or 'CentreDesk SaaS'}
            except ValidationError:
                upi_data = None
        custom_cfg = PlatformGatewayConfig.objects.filter(provider='custom_link', enabled=True).first()
        if custom_cfg and custom_cfg.encrypted_config:
            try:
                loaded = decrypt_config(custom_cfg)
                if loaded.get('payment_url'):
                    custom_data = {'cfg': custom_cfg, 'payment_url': loaded['payment_url'], 'instructions': loaded.get('instructions') or ''}
            except ValidationError:
                custom_data = None
    active_labels = []
    if api_gw:
        active_labels.append(f"{api_gw.get_provider_display()} ({'Test' if api_gw.test_mode else 'Live'})")
    if upi_data:
        active_labels.append(f"Direct UPI QR ({upi_data['upi_id']})")
    if custom_data:
        active_labels.append('Custom Payment Link')
    return {
        'api_gateway': api_gw,
        'upi': upi_data,
        'custom_link': custom_data,
        'has_any': bool(api_gw or upi_data or custom_data),
        'active_labels': active_labels,
    }


def save_platform_gateway_config(provider, *, enabled, test_mode, posted_data):
    if provider not in PLATFORM_PROVIDER_SPECS:
        raise ValidationError('Unknown payment gateway provider.')
    spec = PLATFORM_PROVIDER_SPECS[provider]
    obj, _ = PlatformGatewayConfig.objects.get_or_create(provider=provider)
    existing_cfg = {}
    if obj.encrypted_config:
        try:
            existing_cfg = decrypt_config(obj)
        except ValidationError:
            existing_cfg = {}

    new_cfg = dict(existing_cfg)
    for field in spec['fields']:
        fname = field['name']
        val = (posted_data.get(fname) or '').strip()
        if field['secret']:
            if val:
                new_cfg[fname] = val
                if fname in ('key_secret', 'secret_key', 'salt_key', 'merchant_salt'):
                    obj.encrypted_key_secret = encrypt_secret(val)
                elif fname == 'webhook_secret':
                    obj.encrypted_webhook_secret = encrypt_secret(val)
            elif field['required'] and not new_cfg.get(fname):
                raise ValidationError(f"{field['label']} is required to save {spec['label']}.")
        else:
            if val:
                if provider == 'custom_link' and fname == 'payment_url' and not val.startswith('https://'):
                    raise ValidationError('Custom Payment Page URL must start with https://')
                new_cfg[fname] = val
                if fname in ('key_id', 'app_id', 'merchant_id', 'merchant_key', 'upi_id', 'payment_url'):
                    obj.key_id = val[:160]
            elif field['required'] and not new_cfg.get(fname):
                raise ValidationError(f"{field['label']} is required to save {spec['label']}.")

    if new_cfg:
        obj.encrypted_config = encrypt_config(new_cfg)
    obj.test_mode = False if spec.get('kind') in ('manual_qr', 'manual_link') else bool(test_mode)
    obj.enabled = bool(enabled)

    with transaction.atomic():
        if obj.enabled and provider in API_PLATFORM_PROVIDERS:
            PlatformGatewayConfig.objects.filter(provider__in=API_PLATFORM_PROVIDERS).exclude(provider=provider).update(enabled=False)
        obj.save()
    return obj


def _http_json(url, *, method='POST', headers=None, payload=None):
    body = json.dumps(payload).encode() if payload is not None else None
    req = Request(url, data=body, method=method, headers=headers or {'Content-Type': 'application/json'})
    try:
        with urlopen(req, timeout=12) as resp:
            result = json.load(resp)
    except (HTTPError, URLError, TimeoutError, ValueError) as exc:
        raise ValidationError('Payment provider did not complete the request. Verify credentials and try again.') from exc
    if not isinstance(result, dict):
        raise ValidationError('Payment provider returned an invalid response.')
    return result


def create_platform_checkout_link(config, order, return_url='', callback_url='', payu_url=''):
    """Create a hosted online payment link for a SubscriptionOrder using CentreDesk's platform gateway."""
    if not config or not config.enabled:
        raise ValidationError('Online subscription gateway is not enabled by the platform admin.')

    amount_inr = int(order.amount_inr)
    paise = amount_inr * 100
    description = f'CentreDesk {order.get_plan_display()} ({order.get_billing_cycle_display()}) - {order.institute.slug}'

    if config.provider == 'razorpay':
        secret = decrypt_secret(config.encrypted_key_secret)
        auth = base64.b64encode(f'{config.key_id}:{secret}'.encode()).decode()
        payload = {
            'amount': paise,
            'currency': 'INR',
            'accept_partial': False,
            'reference_id': order.token.hex,
            'description': description[:240],
            'expire_by': int((timezone.now() + timedelta(minutes=45)).timestamp()),
            'notify': {'sms': False, 'email': False},
        }
        if return_url and return_url.startswith('https://'):
            payload['callback_url'] = return_url
            payload['callback_method'] = 'get'
        res = _http_json(
            RAZORPAY_LINKS_URL,
            method='POST',
            headers={'Authorization': f'Basic {auth}', 'Content-Type': 'application/json'},
            payload=payload,
        )
        link_id = res.get('id', '')
        url = res.get('short_url', '')
        parsed = urlparse(url)
        if (
            not isinstance(link_id, str)
            or not re.fullmatch(r'plink_[A-Za-z0-9]+', link_id)
            or parsed.scheme != 'https'
            or parsed.hostname not in ('rzp.io', 'razorpay.com', 'pages.razorpay.com')
            or res.get('amount') != paise
            or res.get('currency') != 'INR'
            or res.get('reference_id') != order.token.hex
        ):
            raise ValidationError('Razorpay returned a payment link that does not match this subscription order.')
        return link_id, url

    cfg = decrypt_config(config)
    if config.provider == 'cashfree':
        base_url = 'https://sandbox.cashfree.com/pg/links' if config.test_mode else 'https://api.cashfree.com/pg/links'
        phone = (order.institute.contact_phone or '9999999999')
        digits = ''.join(ch for ch in phone if ch.isdigit())[-10:] or '9999999999'
        payload = {
            'link_id': order.token.hex,
            'link_amount': float(amount_inr),
            'link_currency': 'INR',
            'link_purpose': description[:180],
            'customer_details': {'customer_phone': digits},
            'link_partial_payments': False,
        }
        link_meta = {}
        if return_url and return_url.startswith('https://'):
            link_meta['return_url'] = return_url
        if callback_url and callback_url.startswith('https://'):
            link_meta['notify_url'] = callback_url
        if link_meta:
            payload['link_meta'] = link_meta
        res = _http_json(
            base_url,
            method='POST',
            headers={
                'x-client-id': cfg.get('app_id', ''),
                'x-client-secret': cfg.get('secret_key', ''),
                'x-api-version': '2023-08-01',
                'Content-Type': 'application/json',
            },
            payload=payload,
        )
        link_id = str(res.get('cf_link_id') or res.get('link_id') or '')
        url = str(res.get('link_url') or '')
        if not link_id or not url.startswith('https://'):
            raise ValidationError('Cashfree did not return a valid payment link.')
        return link_id, url

    if config.provider == 'phonepe':
        base_url = (
            'https://api-preprod.phonepe.com/apis/pg-sandbox/pg/v1/pay'
            if config.test_mode
            else 'https://api.phonepe.com/apis/hermes/pg/v1/pay'
        )
        mid = cfg.get('merchant_id', '')
        salt_key = cfg.get('salt_key', '')
        salt_index = str(cfg.get('salt_index', '1'))
        payload_obj = {
            'merchantId': mid,
            'merchantTransactionId': order.token.hex,
            'amount': paise,
            'redirectUrl': return_url or 'https://centerdeskapp.duckdns.org/',
            'redirectMode': 'REDIRECT',
            'paymentInstrument': {'type': 'PAY_PAGE'},
        }
        if callback_url and callback_url.startswith('https://'):
            payload_obj['callbackUrl'] = callback_url
        b64 = base64.b64encode(json.dumps(payload_obj).encode()).decode()
        checksum = hashlib.sha256(f'{b64}/pg/v1/pay{salt_key}'.encode()).hexdigest() + f'###{salt_index}'
        res = _http_json(
            base_url,
            method='POST',
            headers={'Content-Type': 'application/json', 'X-VERIFY': checksum},
            payload={'request': b64},
        )
        data = res.get('data') or {}
        url = (((data.get('instrumentResponse') or {}).get('redirectInfo') or {}).get('url') or '')
        if not res.get('success') or not url.startswith('https://'):
            raise ValidationError('PhonePe did not return a valid payment URL.')
        return order.token.hex, url

    if config.provider == 'payu':
        key = cfg.get('merchant_key', '') or config.key_id
        salt = cfg.get('merchant_salt', '') or (decrypt_secret(config.encrypted_key_secret) if config.encrypted_key_secret else '')
        if not key or not salt:
            raise ValidationError('PayU Merchant Key and Salt must be configured first.')
        checkout_target = payu_url or return_url or ('https://test.payu.in/_payment' if config.test_mode else 'https://secure.payu.in/_payment')
        return order.token.hex, checkout_target

    raise ValidationError('Unsupported platform payment provider.')


def verify_platform_razorpay_signature(config, raw_body, signature):
    secret = decrypt_secret(config.encrypted_webhook_secret)
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    if not signature or not hmac.compare_digest(expected, signature):
        raise ValidationError('Invalid platform webhook signature.')
    try:
        payload = json.loads(raw_body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValidationError('Invalid webhook payload.') from exc
    if not isinstance(payload, dict):
        raise ValidationError('Invalid webhook payload.')
    return payload


def verify_platform_cashfree_signature(config, raw_body, timestamp, signature):
    if not config.encrypted_webhook_secret:
        raise ValidationError('Cashfree webhook secret is not configured.')
    secret = decrypt_secret(config.encrypted_webhook_secret)
    signed = f'{timestamp}'.encode() + raw_body
    expected = base64.b64encode(hmac.new(secret.encode(), signed, hashlib.sha256).digest()).decode()
    if not signature or not hmac.compare_digest(expected, signature):
        raise ValidationError('Invalid Cashfree webhook signature.')
    try:
        payload = json.loads(raw_body)
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValidationError('Invalid Cashfree webhook payload.') from exc
    return payload


def verify_platform_phonepe_signature(config, response_b64, x_verify):
    cfg = decrypt_config(config)
    salt_key = cfg.get('salt_key', '')
    salt_index = str(cfg.get('salt_index', '1'))
    expected = hashlib.sha256(f'{response_b64}{salt_key}'.encode()).hexdigest() + f'###{salt_index}'
    if not response_b64 or not x_verify or not hmac.compare_digest(expected, x_verify):
        raise ValidationError('Invalid PhonePe webhook signature.')
    try:
        return json.loads(base64.b64decode(response_b64))
    except (ValueError, UnicodeDecodeError) as exc:
        raise ValidationError('Invalid PhonePe response payload.') from exc


def activate_paid_subscription_order(order_id, *, provider_payment_id, event_id=None, paid_amount_inr=None, actor=None):
    """Idempotently mark a SubscriptionOrder as paid and extend the centre's Subscription atomically."""
    if event_id and SubscriptionOrder.objects.filter(provider_event_id=event_id).exists():
        return SubscriptionOrder.objects.get(provider_event_id=event_id), False

    try:
        with transaction.atomic():
            order = SubscriptionOrder.objects.select_for_update().select_related('institute').get(pk=order_id)
            if order.status == 'paid':
                return order, False
            if paid_amount_inr is not None and Decimal(str(paid_amount_inr)) != Decimal(str(order.amount_inr)):
                raise ValidationError('Paid amount does not match the subscription order amount.')

            Institute.objects.select_for_update().get(pk=order.institute_id)
            sub = Subscription.objects.select_for_update().get(institute=order.institute)
            days = 365 if order.billing_cycle == 'annual' else 30
            now = timezone.now()

            order.status = 'paid'
            order.provider_payment_id = provider_payment_id or order.provider_payment_id
            if event_id:
                order.provider_event_id = event_id
            order.paid_at = now
            order.verified_at = now
            order.save()

            sub.plan = order.plan
            sub.status = 'active'
            sub.sandbox = bool(order.test_mode)
            sub.paused_at = None
            sub.pause_reason = ''
            if (sub.offered_note or '').startswith('Auto-granted by system:'):
                sub.offered_note = ''
            sub.valid_until = max(sub.valid_until, timezone.localdate()) + timedelta(days=days)
            sub.save()

            # Close older abandoned pending links so an already-activated client is not prompted to pay old attempts.
            SubscriptionOrder.objects.filter(
                institute=order.institute,
                status='pending',
                pk__lt=order.pk,
            ).update(status='cancelled')

            AuditEvent.objects.create(
                institute=order.institute,
                actor=actor,
                action=f'subscription paid online ({order.provider or "gateway"}) · {order.number}',
                object_type='SubscriptionOrder',
                object_id=order.pk,
            )
            return order, True
    except IntegrityError:
        if event_id:
            existing = SubscriptionOrder.objects.filter(provider_event_id=event_id).first()
            if existing:
                return existing, False
        raise


def verify_platform_razorpay_callback(config, institute, params, *, actor=None):
    """Verify Razorpay Payment Link GET callback signature and activate matching SubscriptionOrder."""
    if not config or not config.enabled or config.provider != 'razorpay':
        raise ValidationError('Platform Razorpay gateway is not active.')
    payment_id = (params.get('razorpay_payment_id') or '').strip()
    link_id = (params.get('razorpay_payment_link_id') or '').strip()
    ref_id = (params.get('razorpay_payment_link_reference_id') or '').strip()
    link_status = (params.get('razorpay_payment_link_status') or '').strip()
    signature = (params.get('razorpay_signature') or '').strip()
    if not (payment_id and link_id and link_status and signature):
        raise ValidationError('Incomplete Razorpay callback parameters.')
    secret = decrypt_secret(config.encrypted_key_secret)
    signed_payload = f'{link_id}|{ref_id}|{link_status}|{payment_id}'
    expected = hmac.new(secret.encode(), signed_payload.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected, signature):
        raise ValidationError('Invalid Razorpay return signature.')
    if link_status != 'paid':
        return None, False
    order = SubscriptionOrder.objects.filter(
        institute=institute,
        provider='razorpay',
        provider_order_id=link_id,
    ).first()
    if not order:
        raise ValidationError('Matching subscription payment link was not found.')
    if ref_id and order.token.hex != ref_id:
        raise ValidationError('Subscription reference mismatch.')
    return activate_paid_subscription_order(
        order.pk,
        provider_payment_id=payment_id,
        event_id=f'cb:{payment_id}'[:120],
        actor=actor,
    )


def verify_platform_payu_callback(config, institute, params, *, actor=None):
    """Verify PayU POST return callback SHA-512 signature and activate SubscriptionOrder if paid."""
    if not config or not config.enabled or config.provider != 'payu':
        raise ValidationError('Platform PayU gateway is not active.')
    cfg = decrypt_config(config)
    key = cfg.get('merchant_key', '') or config.key_id
    salt = cfg.get('merchant_salt', '') or (decrypt_secret(config.encrypted_key_secret) if config.encrypted_key_secret else '')
    if not key or not salt:
        raise ValidationError('Platform PayU credentials are incomplete.')
    if not verify_payu_response_hash(key, salt, params):
        raise ValidationError('Invalid PayU return signature.')
    txnid = (params.get('txnid') or '').strip()
    status_str = (params.get('status') or '').strip().lower()
    mihpayid = (params.get('mihpayid') or txnid).strip()
    amt_raw = (params.get('amount') or '').strip()
    order = SubscriptionOrder.objects.filter(institute=institute, provider='payu', provider_order_id=txnid).first()
    if not order and txnid:
        try:
            import uuid as _uuid
            order = SubscriptionOrder.objects.filter(institute=institute, token=_uuid.UUID(txnid)).first()
        except ValueError:
            order = None
    if not order:
        raise ValidationError('Matching PayU subscription order was not found.')
    if status_str != 'success':
        if order.status == 'pending' and status_str in ('failure', 'failed', 'cancelled'):
            order.status = 'failed'
            order.save(update_fields=['status'])
        return order, False
    paid_inr = Decimal(amt_raw) if amt_raw else None
    return activate_paid_subscription_order(
        order.pk,
        provider_payment_id=mihpayid[:120],
        event_id=f'payu-cb:{mihpayid}'[:120],
        paid_amount_inr=paid_inr,
        actor=actor,
    )


def sync_platform_order(config, order, *, actor=None):
    """Fetch live payment status from Razorpay, Cashfree, PhonePe, or PayU and activate SubscriptionOrder if paid."""
    if not config or not config.enabled or config.provider != order.provider or not order.provider_order_id:
        raise ValidationError('Cannot verify gateway status for this subscription order.')
    if config.provider == 'razorpay':
        secret = decrypt_secret(config.encrypted_key_secret)
        auth = base64.b64encode(f'{config.key_id}:{secret}'.encode()).decode()
        res = _http_json(
            f'{RAZORPAY_LINKS_URL}/{order.provider_order_id}',
            method='GET',
            headers={'Authorization': f'Basic {auth}', 'Content-Type': 'application/json'},
        )
        if res.get('status') != 'paid':
            return order, False
        payments = res.get('payments') or []
        payment_id = str((payments[0] or {}).get('payment_id') or order.provider_order_id)[:120] if payments else order.provider_order_id
        paid_paise = res.get('amount_paid')
        paid_inr = Decimal(str(paid_paise)) / Decimal('100') if paid_paise is not None else None
        return activate_paid_subscription_order(
            order.pk,
            provider_payment_id=payment_id,
            event_id=f'sync:{payment_id}'[:120],
            paid_amount_inr=paid_inr,
            actor=actor,
        )
    cfg = decrypt_config(config)
    if config.provider == 'cashfree':
        link_id = order.token.hex
        base_url = f"https://sandbox.cashfree.com/pg/links/{link_id}" if config.test_mode else f"https://api.cashfree.com/pg/links/{link_id}"
        res = _http_json(
            base_url,
            method='GET',
            headers={
                'x-client-id': cfg.get('app_id', ''),
                'x-client-secret': cfg.get('secret_key', ''),
                'x-api-version': '2023-08-01',
                'Content-Type': 'application/json',
            },
        )
        status_val = str(res.get('link_status') or '').upper()
        if status_val != 'PAID':
            return order, False
        amt_paid = res.get('link_amount_paid') or res.get('link_amount')
        paid_inr = Decimal(str(amt_paid)) if amt_paid is not None else None
        pay_id = str(res.get('cf_link_id') or link_id)[:120]
        return activate_paid_subscription_order(
            order.pk,
            provider_payment_id=pay_id,
            event_id=f'cf-sync:{pay_id}'[:120],
            paid_amount_inr=paid_inr,
            actor=actor,
        )
    if config.provider == 'phonepe':
        mid = cfg.get('merchant_id', '')
        salt_key = cfg.get('salt_key', '')
        salt_index = str(cfg.get('salt_index', '1'))
        tx_id = order.provider_order_id or order.token.hex
        path = f'/pg/v1/status/{mid}/{tx_id}'
        base_url = ('https://api-preprod.phonepe.com/apis/pg-sandbox' if config.test_mode else 'https://api.phonepe.com/apis/hermes') + path
        x_verify = hashlib.sha256(f'{path}{salt_key}'.encode()).hexdigest() + f'###{salt_index}'
        res = _http_json(base_url, method='GET', headers={'Content-Type': 'application/json', 'X-VERIFY': x_verify, 'X-MERCHANT-ID': mid})
        data = res.get('data') or {}
        state = str(data.get('state') or '').upper()
        code = str(res.get('code') or '').upper()
        if code != 'PAYMENT_SUCCESS' and not (res.get('success') and state == 'COMPLETED'):
            return order, False
        paise = data.get('amount')
        paid_inr = Decimal(paise) / Decimal('100') if paise is not None else None
        pay_id = str(data.get('transactionId') or tx_id)[:120]
        return activate_paid_subscription_order(
            order.pk,
            provider_payment_id=pay_id,
            event_id=f'pp-sync:{pay_id}'[:120],
            paid_amount_inr=paid_inr,
            actor=actor,
        )
    if config.provider == 'payu':
        key = cfg.get('merchant_key', '') or config.key_id
        salt = cfg.get('merchant_salt', '') or (decrypt_secret(config.encrypted_key_secret) if config.encrypted_key_secret else '')
        st = verify_payu_transaction(key=key, salt=salt, test_mode=config.test_mode, txnid=order.provider_order_id or order.token.hex, expected_amount=order.amount_inr)
        if st['outcome'] != 'paid':
            return order, False
        return activate_paid_subscription_order(
            order.pk,
            provider_payment_id=st['payment_id'],
            event_id=f"payu-sync:{st['payment_id']}"[:120],
            paid_amount_inr=st['amount_inr'],
            actor=actor,
        )
    raise ValidationError('Unsupported gateway provider for status verification.')


def sync_platform_razorpay_order(config, order, *, actor=None):
    return sync_platform_order(config, order, actor=actor)

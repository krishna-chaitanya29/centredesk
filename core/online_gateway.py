"""Pluggable payment gateway adapters (Razorpay, Cashfree, PhonePe PG, Direct UPI QR, Custom Link)."""
import base64
import hashlib
import hmac
import json
import os
import re
from datetime import timedelta
from decimal import Decimal
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from cryptography.fernet import Fernet, InvalidToken
from django.core.exceptions import ValidationError
from django.utils import timezone

API_ROOT = 'https://api.razorpay.com/v1/payment_links'

PROVIDER_SPECS = {
    'razorpay': {
        'label': 'Razorpay',
        'kind': 'api',
        'summary': 'Auto-verified payment links & webhooks via Razorpay.',
        'what_it_is': 'Generates Razorpay Payment Links for student fee invoices (UPI, cards, netbanking) and automatically marks invoices Paid once Razorpay confirms the webhook.',
        'where_to_get': 'Razorpay Dashboard → Account & Settings → API Keys (Key ID & Key Secret) and Webhooks → Add New Webhook.',
        'url_label': 'Centre Razorpay Webhook URL',
        'webhook_event': 'Tick payment_link.paid (optionally also payment_link.expired & payment_link.cancelled) in Razorpay Dashboard → Webhooks. Extra ticked events are safely ignored.',
        'supports_webhook': True,
        'supports_test_mode': True,
        'fields': [
            {'name': 'key_id', 'label': 'Key ID', 'required': True, 'secret': False, 'placeholder': 'rzp_test_... or rzp_live_...', 'help': 'Starts with rzp_live_ for real student fees or rzp_test_ for sandbox testing.'},
            {'name': 'key_secret', 'label': 'Key Secret', 'required': True, 'secret': True, 'placeholder': 'Razorpay key secret', 'help': 'Private API Secret paired with Key ID.'},
            {'name': 'webhook_secret', 'label': 'Webhook Secret', 'required': True, 'secret': True, 'placeholder': 'Razorpay webhook secret', 'help': 'Must match Razorpay Dashboard → Webhooks → Secret.'},
        ],
    },
    'cashfree': {
        'label': 'Cashfree PG',
        'kind': 'api',
        'summary': 'Auto-verified payment links & webhooks via Cashfree.',
        'what_it_is': 'Creates Cashfree Payment Links for student fee invoices and auto-confirms payments via signed webhooks.',
        'where_to_get': 'Cashfree Merchant Dashboard → Developers → API Keys (App ID & Secret Key) and Developers → Webhooks.',
        'url_label': 'Centre Cashfree Webhook URL',
        'webhook_event': 'Paste in Cashfree Developers → Webhooks and enable PAYMENT_LINK_EVENT (CentreDesk also sends notify_url per link and handles PAID, EXPIRED, and CANCELLED).',
        'supports_webhook': True,
        'supports_test_mode': True,
        'fields': [
            {'name': 'app_id', 'label': 'App ID (Client ID)', 'required': True, 'secret': False, 'placeholder': 'CF...', 'help': 'Cashfree x-client-id / App ID from Developers → API Keys.'},
            {'name': 'secret_key', 'label': 'Secret Key', 'required': True, 'secret': True, 'placeholder': 'cfsk_...', 'help': 'Cashfree x-client-secret paired with App ID.'},
            {'name': 'webhook_secret', 'label': 'Webhook Secret', 'required': False, 'secret': True, 'placeholder': 'Optional webhook secret', 'help': 'Optional separate webhook signing secret (uses Secret Key if blank).'},
        ],
    },
    'phonepe': {
        'label': 'PhonePe PG',
        'kind': 'api',
        'summary': 'PhonePe Payment Gateway checkout & callback verification.',
        'what_it_is': 'Redirects parents/students to PhonePe PG v1 checkout for student fee invoices and validates payment completion with SHA-256 X-VERIFY callbacks.',
        'where_to_get': 'PhonePe Business Dashboard → Developer Settings / UAT or Production Credentials.',
        'url_label': 'Centre PhonePe S2S Callback URL',
        'webhook_event': 'Automatic: CentreDesk sends this exact URL as callbackUrl on every PhonePe payment and verifies COMPLETED / FAILED via X-VERIFY.',
        'supports_webhook': True,
        'supports_test_mode': True,
        'fields': [
            {'name': 'merchant_id', 'label': 'Merchant ID', 'required': True, 'secret': False, 'placeholder': 'PGTESTPAYUAT or live MID', 'help': 'PhonePe Merchant ID (MID) for UAT or Production.'},
            {'name': 'salt_key', 'label': 'Salt Key', 'required': True, 'secret': True, 'placeholder': 'PhonePe salt key', 'help': 'Salt Key used to compute SHA-256 X-VERIFY signatures.'},
            {'name': 'salt_index', 'label': 'Salt Index', 'required': True, 'secret': False, 'placeholder': '1', 'help': 'Key index number displayed beside your Salt Key in PhonePe (usually 1).'},
        ],
    },
    'upi_direct': {
        'label': 'Direct UPI ID / QR (0% fee)',
        'kind': 'manual_qr',
        'summary': 'Generate amount-locked UPI QR codes for your bank UPI ID. Parents submit UTR for admin confirmation.',
        'what_it_is': 'Zero-MDR collection directly into your institute bank UPI ID. Generates an amount-locked upi://pay QR code per invoice; parents pay via GPay/PhonePe/Paytm and submit their 12-digit UTR for quick admin verification.',
        'where_to_get': 'Copy your verified merchant or institute bank UPI ID (VPA) from your banking app (e.g. Google Pay for Business, PhonePe Business, HDFC/ICICI merchant QR).',
        'url_label': 'Student UPI Pay Portal URL',
        'webhook_event': 'No webhook required — parents open your Student Fee Portal link below to scan the invoice-locked QR.',
        'supports_webhook': False,
        'supports_test_mode': False,
        'fields': [
            {'name': 'upi_id', 'label': 'UPI ID (VPA)', 'required': True, 'secret': False, 'placeholder': 'academy@icici', 'help': 'Bank or merchant VPA that receives student fee transfers.'},
            {'name': 'payee_name', 'label': 'Payee / Institute Name', 'required': True, 'secret': False, 'placeholder': 'BrightPath Academy', 'help': 'Display name shown inside the parent’s UPI app before paying.'},
        ],
    },
    'custom_link': {
        'label': 'Custom Payment Link',
        'kind': 'manual_link',
        'summary': 'Use any external payment page (PayU, Paytm, Instamojo, Razorpay.me) with reference/UTR confirmation.',
        'what_it_is': 'Displays your existing external payment page link alongside the student’s pending invoice amount on the Fee Portal, and collects the payer’s transaction reference/UTR for staff verification.',
        'where_to_get': 'Copy your HTTPS payment page link from PayU, Paytm Payment Links, Instamojo, Razorpay.me, or your bank.',
        'url_label': 'Student Fee Portal URL',
        'webhook_event': 'No webhook required — share your Student Fee Portal URL below so parents pay and submit their transaction reference.',
        'supports_webhook': False,
        'supports_test_mode': False,
        'fields': [
            {'name': 'payment_url', 'label': 'Payment Page URL (https://)', 'required': True, 'secret': False, 'placeholder': 'https://pay.example.com/institute', 'help': 'Your full HTTPS external payment page URL where parents pay.'},
            {'name': 'instructions', 'label': 'Payment Instructions (optional)', 'required': False, 'secret': False, 'placeholder': 'Pay and enter your transaction reference ID below.', 'help': 'Short note shown next to the external link on the parent payment screen.'},
        ],
    },
}

def _cipher():
    key = os.environ.get('GATEWAY_ENCRYPTION_KEY', '')
    if not key:
        raise ValidationError('The server owner must configure GATEWAY_ENCRYPTION_KEY before gateway credentials can be saved.')
    try: return Fernet(key.encode())
    except (ValueError, TypeError) as error: raise ValidationError('GATEWAY_ENCRYPTION_KEY is invalid.') from error

def encrypt_secret(value):
    return _cipher().encrypt(value.encode()).decode()

def decrypt_secret(value):
    try: return _cipher().decrypt(value.encode()).decode()
    except InvalidToken as error: raise ValidationError('Gateway credentials cannot be decrypted. Restore the original encryption key.') from error

def encrypt_config(data):
    return encrypt_secret(json.dumps(data or {}))

def decrypt_config(connection):
    if not connection:
        return {}
    config = {}
    if getattr(connection, 'encrypted_config', ''):
        try:
            loaded = json.loads(decrypt_secret(connection.encrypted_config))
            if isinstance(loaded, dict):
                config.update(loaded)
        except (ValueError, ValidationError):
            pass
    if connection.provider == 'razorpay':
        if connection.key_id and 'key_id' not in config:
            config['key_id'] = connection.key_id
    return config

def get_active_connection(institute):
    qs = institute.paymentgatewayconnection_set.filter(enabled=True)
    return qs.filter(is_default=True).first() or qs.first()

def is_connection_ready(connection):
    if not connection or not connection.enabled:
        return False
    if connection.provider == 'razorpay':
        return bool(connection.key_id and connection.encrypted_key_secret and connection.encrypted_webhook_secret and os.environ.get('GATEWAY_ENCRYPTION_KEY'))
    spec = PROVIDER_SPECS.get(connection.provider)
    if not spec:
        return False
    if spec['kind'] == 'api' and not os.environ.get('GATEWAY_ENCRYPTION_KEY'):
        return False
    cfg = decrypt_config(connection)
    for f in spec['fields']:
        if f['required'] and not str(cfg.get(f['name'], '')).strip():
            return False
    return True

def build_upi_uri(connection, amount, note):
    cfg = decrypt_config(connection)
    upi_id = str(cfg.get('upi_id', '')).strip()
    payee_name = str(cfg.get('payee_name', '')).strip() or connection.institute.name
    if not upi_id:
        raise ValidationError('UPI ID is not configured.')
    amt = f'{Decimal(amount):.2f}'
    return f"upi://pay?pa={quote(upi_id, safe='@._-')}&pn={quote(payee_name)}&am={amt}&cu=INR&tn={quote(note[:50])}"

def gateway_ready(connection):
    return bool(connection and connection.provider == 'razorpay' and connection.enabled and connection.key_id and connection.encrypted_key_secret and connection.encrypted_webhook_secret and os.environ.get('GATEWAY_ENCRYPTION_KEY'))

def connection_usable_in_runtime(connection, sandbox_enabled):
    if not is_connection_ready(connection):
        return False
    if connection.test_mode and not sandbox_enabled:
        return False
    return True

def verify_cashfree_webhook(connection, raw_body, signature, timestamp):
    cfg = decrypt_config(connection)
    secret = cfg.get('webhook_secret') or cfg.get('secret_key', '')
    if not secret or not signature or not timestamp:
        raise ValidationError('Invalid Cashfree webhook signature.')
    signed_payload = timestamp.encode() + raw_body
    expected = base64.b64encode(hmac.new(secret.encode(), signed_payload, hashlib.sha256).digest()).decode()
    if not hmac.compare_digest(expected, signature):
        raise ValidationError('Invalid Cashfree webhook signature.')
    try:
        payload = json.loads(raw_body)
    except (ValueError, UnicodeDecodeError) as error:
        raise ValidationError('Invalid Cashfree webhook payload.') from error
    if not isinstance(payload, dict):
        raise ValidationError('Invalid Cashfree webhook payload.')
    return payload

def verify_phonepe_webhook(connection, raw_body, x_verify):
    cfg = decrypt_config(connection)
    salt_key = cfg.get('salt_key', '')
    salt_index = str(cfg.get('salt_index', '1'))
    if not salt_key or not x_verify or '###' not in x_verify:
        raise ValidationError('Invalid PhonePe webhook signature.')
    try:
        payload = json.loads(raw_body)
    except (ValueError, UnicodeDecodeError) as error:
        raise ValidationError('Invalid PhonePe webhook payload.') from error
    response_b64 = payload.get('response', '') if isinstance(payload, dict) else ''
    expected = hashlib.sha256(f'{response_b64}{salt_key}'.encode()).hexdigest() + f'###{salt_index}'
    if not response_b64 or not hmac.compare_digest(expected, x_verify):
        raise ValidationError('Invalid PhonePe webhook signature.')
    try:
        decoded = json.loads(base64.b64decode(response_b64))
    except (ValueError, UnicodeDecodeError) as error:
        raise ValidationError('Invalid PhonePe response payload.') from error
    return decoded

def _request(connection, method, suffix='', payload=None):
    secret = decrypt_secret(connection.encrypted_key_secret)
    auth = base64.b64encode(f'{connection.key_id}:{secret}'.encode()).decode()
    body = json.dumps(payload).encode() if payload is not None else None
    request = Request(API_ROOT + suffix, data=body, method=method, headers={'Authorization': f'Basic {auth}', 'Content-Type': 'application/json'})
    try:
        with urlopen(request, timeout=10) as response:
            result = json.load(response)
    except (HTTPError, URLError, TimeoutError, ValueError) as error:
        raise ValidationError('The payment provider did not complete the request. Check its dashboard and try again.') from error
    if not isinstance(result, dict): raise ValidationError('The payment provider returned an invalid response.')
    return result

def create_payment_link(connection, attempt):
    if not gateway_ready(connection): raise ValidationError('An active Razorpay connection is required.')
    paise = int(attempt.amount * 100)
    result = _request(connection, 'POST', payload={
        'amount': paise, 'currency': 'INR', 'accept_partial': False,
        'reference_id': attempt.token.hex, 'description': f'{attempt.invoice.number} · {attempt.invoice.student.code}',
        'expire_by': int((timezone.now() + timedelta(minutes=30)).timestamp()),
        'notify': {'sms': False, 'email': False},
    })
    url, link_id = result.get('short_url', ''), result.get('id', '')
    parsed = urlparse(url)
    if (not isinstance(link_id, str) or not re.fullmatch(r'plink_[A-Za-z0-9]+', link_id) or parsed.scheme != 'https' or parsed.hostname not in ('rzp.io', 'razorpay.com', 'pages.razorpay.com') or result.get('amount') != paise or result.get('currency') != 'INR' or result.get('reference_id') != attempt.token.hex):
        raise ValidationError('The payment provider returned a link that does not match this request.')
    return link_id, url

def verify_webhook(connection, raw_body, signature):
    secret = decrypt_secret(connection.encrypted_webhook_secret)
    expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
    if not signature or not hmac.compare_digest(expected, signature):
        raise ValidationError('Invalid gateway signature.')
    try: payload = json.loads(raw_body)
    except (ValueError, UnicodeDecodeError) as error: raise ValidationError('Invalid gateway event.') from error
    if not isinstance(payload, dict): raise ValidationError('Invalid gateway event.')
    return payload

def fetch_paid_link(connection, link_id, expected_amount, reference_id):
    if not re.fullmatch(r'plink_[A-Za-z0-9]+', link_id): raise ValidationError('Invalid payment link.')
    result = _request(connection, 'GET', '/' + link_id)
    paise = int(Decimal(expected_amount) * 100)
    if (result.get('id'), result.get('status'), result.get('amount'), result.get('amount_paid'), result.get('currency'), result.get('reference_id')) != (link_id, 'paid', paise, paise, 'INR', reference_id):
        raise ValidationError('The provider has not confirmed this exact payment.')
    payments = result.get('payments') or []
    if not any(p.get('status') == 'captured' and p.get('amount') == paise and str(p.get('payment_id', '')).startswith('pay_') for p in payments if isinstance(p, dict)):
        raise ValidationError('The provider did not return a captured payment for this link.')
    return next(p['payment_id'] for p in payments if isinstance(p, dict) and p.get('status') == 'captured' and p.get('amount') == paise)

def fetch_closed_link(connection, link_id, expected_amount, reference_id):
    if not re.fullmatch(r'plink_[A-Za-z0-9]+', link_id): raise ValidationError('Invalid payment link.')
    result = _request(connection, 'GET', '/' + link_id)
    paise = int(Decimal(expected_amount) * 100)
    return (result.get('id'), result.get('amount'), result.get('amount_paid'), result.get('currency'), result.get('reference_id')) == (link_id, paise, 0, 'INR', reference_id) and result.get('status') in ('expired', 'cancelled')

def cancel_payment_link(connection, link_id, expected_amount, reference_id):
    if not re.fullmatch(r'plink_[A-Za-z0-9]+', link_id): raise ValidationError('Invalid payment link.')
    if fetch_closed_link(connection, link_id, expected_amount, reference_id):
        return True
    result = _request(connection, 'POST', '/' + link_id + '/cancel', payload={})
    paise = int(Decimal(expected_amount) * 100)
    return (result.get('id'), result.get('amount'), result.get('amount_paid'), result.get('currency'), result.get('reference_id')) == (link_id, paise, 0, 'INR', reference_id) and result.get('status') in ('expired', 'cancelled')

def normalize_gateway_webhook_event(provider, connection_or_cfg, raw_body, headers, *, is_platform=False):
    """Verify signature and map Razorpay/Cashfree/PhonePe webhooks into one canonical event contract."""
    if provider == 'razorpay':
        sig = headers.get('X-Razorpay-Signature', '')
        event_id = headers.get('X-Razorpay-Event-Id', '') or None
        if is_platform:
            secret = decrypt_secret(connection_or_cfg.encrypted_webhook_secret)
            expected = hmac.new(secret.encode(), raw_body, hashlib.sha256).hexdigest()
            if not sig or not hmac.compare_digest(expected, sig):
                raise ValidationError('Invalid platform webhook signature.')
            try:
                payload = json.loads(raw_body)
            except (ValueError, UnicodeDecodeError) as error:
                raise ValidationError('Invalid webhook payload.') from error
            if not isinstance(payload, dict):
                raise ValidationError('Invalid webhook payload.')
        else:
            payload = verify_webhook(connection_or_cfg, raw_body, sig)
        event_type = payload.get('event', '')
        link_entity = ((payload.get('payload') or {}).get('payment_link') or {}).get('entity') or {}
        pay_entity = ((payload.get('payload') or {}).get('payment') or {}).get('entity') or {}
        if event_type == 'payment_link.paid':
            if is_platform and (link_entity.get('currency') != 'INR' or pay_entity.get('status') != 'captured'):
                raise ValidationError('Unverified payment')
            paise = link_entity.get('amount_paid') or pay_entity.get('amount')
            return {
                'outcome': 'paid',
                'reference_id': str(link_entity.get('reference_id') or ''),
                'provider_link_id': str(link_entity.get('id') or ''),
                'payment_id': str(pay_entity.get('id') or ''),
                'amount_inr': Decimal(paise) / Decimal('100') if paise is not None else None,
                'event_id': event_id,
            }
        if event_type in ('payment_link.expired', 'payment_link.cancelled'):
            return {
                'outcome': 'cancelled',
                'reference_id': str(link_entity.get('reference_id') or ''),
                'provider_link_id': str(link_entity.get('id') or ''),
                'payment_id': '',
                'amount_inr': None,
                'event_id': event_id,
            }
        return {'outcome': 'ignored', 'reference_id': '', 'provider_link_id': '', 'payment_id': '', 'amount_inr': None, 'event_id': event_id}

    if provider == 'cashfree':
        ts = headers.get('x-webhook-timestamp', '')
        sig = headers.get('x-webhook-signature', '')
        if is_platform:
            if not getattr(connection_or_cfg, 'encrypted_webhook_secret', ''):
                raise ValidationError('Cashfree webhook secret is not configured.')
            secret = decrypt_secret(connection_or_cfg.encrypted_webhook_secret)
            signed = f'{ts}'.encode() + raw_body
            expected = base64.b64encode(hmac.new(secret.encode(), signed, hashlib.sha256).digest()).decode()
            if not sig or not hmac.compare_digest(expected, sig):
                raise ValidationError('Invalid Cashfree webhook signature.')
            try:
                payload = json.loads(raw_body)
            except (ValueError, UnicodeDecodeError) as error:
                raise ValidationError('Invalid Cashfree webhook payload.') from error
        else:
            payload = verify_cashfree_webhook(connection_or_cfg, raw_body, sig, ts)
        data = payload.get('data') or {}
        link_data = data.get('link') or data
        status = str(link_data.get('link_status') or '').upper()
        link_id = str(link_data.get('link_id') or '')
        if status == 'PAID':
            amt = link_data.get('link_amount_paid') or link_data.get('link_amount')
            return {
                'outcome': 'paid',
                'reference_id': link_id,
                'provider_link_id': link_id,
                'payment_id': str(data.get('cf_payment_id') or data.get('order_id') or link_data.get('cf_link_id') or link_id),
                'amount_inr': Decimal(str(amt)) if amt is not None else None,
                'event_id': headers.get('x-webhook-id') or (f"cf:{link_data.get('cf_link_id')}" if link_data.get('cf_link_id') else None),
            }
        if status in ('EXPIRED', 'CANCELLED', 'TERMINATED'):
            return {
                'outcome': 'cancelled',
                'reference_id': link_id,
                'provider_link_id': link_id,
                'payment_id': '',
                'amount_inr': None,
                'event_id': headers.get('x-webhook-id') or None,
            }
        return {'outcome': 'ignored', 'reference_id': link_id, 'provider_link_id': link_id, 'payment_id': '', 'amount_inr': None, 'event_id': None}

    if provider == 'phonepe':
        x_verify = headers.get('X-VERIFY', '')
        if is_platform:
            cfg = decrypt_config(connection_or_cfg)
            salt_key = cfg.get('salt_key', '')
            salt_index = str(cfg.get('salt_index', '1'))
            try:
                body_json = json.loads(raw_body)
            except (ValueError, UnicodeDecodeError) as error:
                raise ValidationError('Invalid PhonePe webhook payload.') from error
            response_b64 = body_json.get('response', '') if isinstance(body_json, dict) else ''
            expected = hashlib.sha256(f'{response_b64}{salt_key}'.encode()).hexdigest() + f'###{salt_index}'
            if not response_b64 or not x_verify or not hmac.compare_digest(expected, x_verify):
                raise ValidationError('Invalid PhonePe webhook signature.')
            decoded = json.loads(base64.b64decode(response_b64))
        else:
            decoded = verify_phonepe_webhook(connection_or_cfg, raw_body, x_verify)
        data = decoded.get('data') or {}
        state = str(data.get('state') or '').upper()
        code = str(decoded.get('code') or '').upper()
        tx_id = str(data.get('merchantTransactionId') or '')
        pay_id = str(data.get('transactionId') or tx_id)
        paise = data.get('amount')
        if code == 'PAYMENT_SUCCESS' or (decoded.get('success') and state == 'COMPLETED'):
            return {
                'outcome': 'paid',
                'reference_id': tx_id,
                'provider_link_id': tx_id,
                'payment_id': pay_id,
                'amount_inr': Decimal(paise) / Decimal('100') if paise is not None else None,
                'event_id': f'pp:{pay_id}' if pay_id else None,
            }
        if code in ('PAYMENT_ERROR', 'PAYMENT_DECLINED', 'PAYMENT_CANCELLED', 'TIMED_OUT') or state in ('FAILED', 'CANCELLED', 'DECLINED'):
            return {
                'outcome': 'failed',
                'reference_id': tx_id,
                'provider_link_id': tx_id,
                'payment_id': '',
                'amount_inr': None,
                'event_id': None,
            }
        return {'outcome': 'ignored', 'reference_id': tx_id, 'provider_link_id': tx_id, 'payment_id': '', 'amount_inr': None, 'event_id': None}

    raise ValidationError('Unsupported payment gateway provider.')


def create_checkout(connection, attempt, *, return_url='', callback_url=''):
    """Unified checkout link creator across API providers (Razorpay, Cashfree, PhonePe)."""
    if connection.provider == 'razorpay':
        return create_payment_link(connection, attempt)
    cfg = decrypt_config(connection)
    if connection.provider == 'cashfree':
        base_url = 'https://sandbox.cashfree.com/pg/links' if connection.test_mode else 'https://api.cashfree.com/pg/links'
        payload = {
            'link_id': attempt.token.hex,
            'link_amount': float(attempt.amount),
            'link_currency': 'INR',
            'link_purpose': f'{attempt.invoice.number} · {attempt.invoice.student.code}',
            'customer_details': {'customer_phone': (attempt.invoice.student.phone or '9999999999')[-10:]},
            'link_partial_payments': False,
        }
        link_meta = {}
        if return_url and return_url.startswith('https://'):
            link_meta['return_url'] = return_url
        if callback_url and callback_url.startswith('https://'):
            link_meta['notify_url'] = callback_url
        if link_meta:
            payload['link_meta'] = link_meta
        req = Request(
            base_url,
            data=json.dumps(payload).encode(),
            method='POST',
            headers={
                'x-client-id': cfg.get('app_id', ''),
                'x-client-secret': cfg.get('secret_key', ''),
                'x-api-version': '2023-08-01',
                'Content-Type': 'application/json',
            },
        )
        try:
            with urlopen(req, timeout=10) as resp:
                data = json.load(resp)
        except (HTTPError, URLError, TimeoutError, ValueError) as error:
            raise ValidationError('Cashfree did not complete the checkout request.') from error
        link_url = data.get('link_url', '')
        link_id = data.get('link_id', attempt.token.hex)
        if not link_url.startswith('https://'):
            raise ValidationError('Cashfree returned an invalid payment link.')
        return link_id, link_url
    if connection.provider == 'phonepe':
        base_url = 'https://api-preprod.phonepe.com/apis/pg-sandbox/pg/v1/pay' if connection.test_mode else 'https://api.phonepe.com/apis/hermes/pg/v1/pay'
        body_dict = {
            'merchantId': cfg.get('merchant_id', ''),
            'merchantTransactionId': attempt.token.hex,
            'amount': int(attempt.amount * 100),
            'redirectMode': 'REDIRECT',
            'paymentInstrument': {'type': 'PAY_PAGE'},
        }
        if return_url and return_url.startswith('https://'):
            body_dict['redirectUrl'] = return_url
        if callback_url and callback_url.startswith('https://'):
            body_dict['callbackUrl'] = callback_url
        encoded = base64.b64encode(json.dumps(body_dict).encode()).decode()
        checksum_raw = f'{encoded}/pg/v1/pay{cfg.get("salt_key", "")}'
        checksum = hashlib.sha256(checksum_raw.encode()).hexdigest() + f'###{cfg.get("salt_index", "1")}'
        req = Request(
            base_url,
            data=json.dumps({'request': encoded}).encode(),
            method='POST',
            headers={'Content-Type': 'application/json', 'X-VERIFY': checksum},
        )
        try:
            with urlopen(req, timeout=10) as resp:
                data = json.load(resp)
        except (HTTPError, URLError, TimeoutError, ValueError) as error:
            raise ValidationError('PhonePe PG did not complete the checkout request.') from error
        url = ((data.get('data') or {}).get('instrumentResponse') or {}).get('redirectInfo', {}).get('url', '')
        if not url.startswith('https://'):
            raise ValidationError('PhonePe PG returned an invalid redirect URL.')
        return attempt.token.hex, url
    raise ValidationError('Selected payment provider does not support hosted API checkout links.')

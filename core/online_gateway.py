"""Razorpay test Payment Links. Live activation and other adapters remain separate gates."""
import base64
import hashlib
import hmac
import json
import os
import re
from datetime import timedelta
from decimal import Decimal
from urllib.parse import urlparse
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from cryptography.fernet import Fernet, InvalidToken
from django.core.exceptions import ValidationError
from django.utils import timezone

API_ROOT = 'https://api.razorpay.com/v1/payment_links'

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

def gateway_ready(connection):
    return bool(connection and connection.provider == 'razorpay' and connection.test_mode and connection.enabled and connection.key_id and connection.encrypted_key_secret and connection.encrypted_webhook_secret and os.environ.get('GATEWAY_ENCRYPTION_KEY'))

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
    if not gateway_ready(connection): raise ValidationError('A Razorpay test connection is required.')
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

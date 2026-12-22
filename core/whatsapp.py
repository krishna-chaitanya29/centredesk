"""Official WhatsApp Cloud API (Meta) & click-to-chat helpers."""
import json
import urllib.error
import urllib.request
from decimal import Decimal
from urllib.parse import quote
from django.core.exceptions import ValidationError
from .online_gateway import decrypt_secret

PACING_PRESETS = {
    'safe': {'min_delay': 5, 'max_delay': 9, 'pause_every': 20, 'pause_sec': 45, 'label': 'Safe (5–9s + 45s break every 20)'},
    'balanced': {'min_delay': 3, 'max_delay': 6, 'pause_every': 25, 'pause_sec': 30, 'label': 'Balanced (3–6s + 30s break every 25)'},
}

def whatsapp_digits(value):
    digits = ''.join(char for char in value if char.isdigit())
    if len(digits) == 10:
        digits = '91' + digits  # CentreDesk currently uses INR and India-local numbers.
    elif len(digits) == 11 and digits.startswith('0'):
        digits = '91' + digits[1:]
    if not 8 <= len(digits) <= 15 or digits.startswith('0'):
        raise ValidationError('Enter a valid WhatsApp number with country code.')
    return digits

def click_to_chat(phone, message=''):
    url = f'https://wa.me/{whatsapp_digits(phone)}'
    return f'{url}?text={quote(message, safe="")}' if message else url

def _fmt_money(val):
    if val is None:
        return '0.00'
    return f'{Decimal(val):.2f}'


def _fmt_date(dt, fallback='immediately'):
    return dt.strftime('%d %b %Y') if dt else fallback


def format_personalized_message(template_text, *, person, institute, amount=None, due_date=None, portal_url='', dues=None):
    dues = dues or {}
    replacements = {
        '{name}': person.name,
        '{code}': person.code,
        '{institute}': institute.name,
        '{amount}': _fmt_money(amount),
        '{due_date}': _fmt_date(due_date, 'immediately'),
        '{payable_now}': _fmt_money(dues.get('payable_now_amount', amount)),
        '{overdue_amount}': _fmt_money(dues.get('overdue_amount')),
        '{due_today_amount}': _fmt_money(dues.get('due_today_amount')),
        '{upcoming_amount}': _fmt_money(dues.get('upcoming_amount')),
        '{total_outstanding}': _fmt_money(dues.get('total_outstanding', amount)),
        '{next_installment_amount}': _fmt_money(dues.get('next_installment_amount')),
        '{next_installment_date}': _fmt_date(dues.get('next_installment_date'), 'no upcoming date'),
        '{portal_url}': portal_url or '',
    }
    text = template_text
    for token, value in replacements.items():
        text = text.replace(token, value)
    return text.strip()

def build_whatsapp_queue(people, *, institute, template_text, fee_map=None, portal_base_url=''):
    queue = []
    skipped = []
    seen_digits = set()
    seen_pks = set()
    for person in people:
        if person.pk in seen_pks:
            continue
        seen_pks.add(person.pk)
        try:
            digits = whatsapp_digits(person.phone or '')
        except ValidationError:
            skipped.append({'name': person.name, 'code': person.code, 'reason': 'Missing or invalid phone'})
            continue
        if digits in seen_digits:
            skipped.append({'name': person.name, 'code': person.code, 'reason': 'Duplicate phone number'})
            continue
        seen_digits.add(digits)
        fee_info = (fee_map or {}).get(person.pk, {})
        amount = fee_info.get('amount')
        due_date = fee_info.get('due_date')
        dues = fee_info.get('dues') or fee_info
        portal_url = f'{portal_base_url.rstrip("/")}/pay/{institute.slug}/student/{person.pk}/' if portal_base_url else ''
        rendered = format_personalized_message(
            template_text,
            person=person,
            institute=institute,
            amount=amount,
            due_date=due_date,
            portal_url=portal_url,
            dues=dues,
        )
        queue.append({
            'id': person.pk,
            'name': person.name,
            'code': person.code,
            'kind': person.get_kind_display(),
            'phone': person.phone,
            'wa_number': digits,
            'amount': f'{amount:.2f}' if amount is not None else '',
            'due_date': due_date.strftime('%d %b %Y') if due_date else '',
            'message': rendered,
            'url': f'https://wa.me/{digits}?text={quote(rendered, safe="")}',
        })
    return queue, skipped

def send_official_whatsapp_message(connection, *, to_phone, message_text, template_name='', template_lang='en_US'):
    if not connection or not connection.has_official_api:
        return False, 'Official WhatsApp Cloud API is not configured.'
    try:
        to_digits = whatsapp_digits(to_phone)
        token = decrypt_secret(connection.access_token_encrypted)
    except ValidationError as error:
        return False, '; '.join(error.messages)
    phone_number_id = connection.phone_number_id.strip()
    url = f'https://graph.facebook.com/v21.0/{phone_number_id}/messages'
    tpl = (template_name or connection.default_template_name or '').strip()
    lang = (template_lang or connection.default_template_lang or 'en_US').strip()
    if tpl:
        template_obj = {'name': tpl, 'language': {'code': lang}}
        if tpl != 'hello_world':
            template_obj['components'] = [{'type': 'body', 'parameters': [{'type': 'text', 'text': message_text[:1024]}]}]
        payload = {
            'messaging_product': 'whatsapp',
            'to': to_digits,
            'type': 'template',
            'template': template_obj,
        }
    else:
        payload = {
            'messaging_product': 'whatsapp',
            'recipient_type': 'individual',
            'to': to_digits,
            'type': 'text',
            'text': {'preview_url': False, 'body': message_text[:4096]},
        }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode('utf-8'),
        headers={'Authorization': f'Bearer {token}', 'Content-Type': 'application/json'},
        method='POST',
    )
    try:
        with urllib.request.urlopen(req, timeout=12) as resp:
            body = json.loads(resp.read().decode('utf-8'))
            msg_id = ((body.get('messages') or [{}])[0]).get('id', 'sent')
            return True, msg_id
    except urllib.error.HTTPError as err:
        try:
            err_body = json.loads(err.read().decode('utf-8'))
            err_msg = (err_body.get('error') or {}).get('message') or f'HTTP {err.code}'
        except Exception:
            err_msg = f'HTTP {err.code}'
        return False, err_msg
    except Exception as exc:
        return False, str(exc)

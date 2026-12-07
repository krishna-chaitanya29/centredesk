"""Official click-to-chat links and anti-ban queue helpers. Opening a link never sends a message by itself."""
from decimal import Decimal
from urllib.parse import quote
from django.core.exceptions import ValidationError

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

def format_personalized_message(template_text, *, person, institute, amount=None, due_date=None, portal_url=''):
    replacements = {
        '{name}': person.name,
        '{code}': person.code,
        '{institute}': institute.name,
        '{amount}': f'{amount:.2f}' if amount is not None else '0.00',
        '{due_date}': due_date.strftime('%d %b %Y') if due_date else 'immediately',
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
        portal_url = f'{portal_base_url.rstrip("/")}/pay/{institute.slug}/student/{person.pk}/' if portal_base_url else ''
        rendered = format_personalized_message(
            template_text,
            person=person,
            institute=institute,
            amount=amount,
            due_date=due_date,
            portal_url=portal_url,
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

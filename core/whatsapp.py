"""Official click-to-chat links. Opening a link never sends a message by itself."""
from urllib.parse import quote
from django.core.exceptions import ValidationError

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

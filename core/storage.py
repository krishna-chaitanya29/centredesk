from io import BytesIO
import os
import urllib.error
import urllib.request
import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.files.base import ContentFile
from django.core.files.storage import default_storage


def _par_base_url() -> str:
    url = getattr(settings, 'OCI_MEDIA_PAR_URL', '') or os.getenv('OCI_MEDIA_PAR_URL', '')
    url = url.strip()
    if url and not url.endswith('/'):
        url += '/'
    return url


def build_person_photo_key(person) -> str:
    return f"photos/inst-{person.institute_id}/person-{person.pk}-{uuid.uuid4().hex[:12]}.jpg"


def upload_photo_bytes(key: str, data: bytes) -> None:
    par_base = _par_base_url()
    if par_base:
        req = urllib.request.Request(
            f'{par_base}{key}',
            data=data,
            method='PUT',
            headers={'Content-Type': 'image/jpeg'},
        )
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                if resp.status not in (200, 201):
                    raise ValidationError('Could not upload photo to object storage.')
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ValidationError('Could not upload photo to object storage. Please try again.') from exc
        return

    if default_storage.exists(key):
        default_storage.delete(key)
    default_storage.save(key, ContentFile(data))


def download_photo_bytes(key: str) -> bytes | None:
    if not key:
        return None
    par_base = _par_base_url()
    if par_base:
        req = urllib.request.Request(f'{par_base}{key}', method='GET')
        try:
            with urllib.request.urlopen(req, timeout=20) as resp:
                return resp.read()
        except urllib.error.HTTPError as exc:
            if exc.code == 404:
                return None
            raise
    if not default_storage.exists(key):
        return None
    with default_storage.open(key, 'rb') as fh:
        return fh.read()


def delete_local_photo_key(key: str) -> None:
    if not key or _par_base_url():
        return
    if default_storage.exists(key):
        default_storage.delete(key)


def save_person_photo(person, data: bytes) -> str:
    old_key = person.photo_object_key
    new_key = build_person_photo_key(person)
    upload_photo_bytes(new_key, data)
    person.photo_object_key = new_key
    person.photo_size_bytes = len(data)
    person.photo_jpeg = None
    person.save(update_fields=['photo_object_key', 'photo_size_bytes', 'photo_jpeg'])
    if old_key and old_key != new_key:
        delete_local_photo_key(old_key)
    return new_key


def clear_person_photo(person) -> None:
    old_key = person.photo_object_key
    person.photo_object_key = ''
    person.photo_size_bytes = 0
    person.photo_jpeg = None
    person.save(update_fields=['photo_object_key', 'photo_size_bytes', 'photo_jpeg'])
    if old_key:
        delete_local_photo_key(old_key)


def apply_pending_person_photo(person) -> None:
    photo_bytes = getattr(person, '_pending_photo_bytes', None)
    remove_photo = bool(getattr(person, '_pending_remove_photo', False))
    if hasattr(person, '_pending_photo_bytes'):
        delattr(person, '_pending_photo_bytes')
    if hasattr(person, '_pending_remove_photo'):
        delattr(person, '_pending_remove_photo')
    if photo_bytes:
        save_person_photo(person, photo_bytes)
    elif remove_photo:
        clear_person_photo(person)


def read_person_photo(person) -> bytes | None:
    if person.photo_object_key:
        data = download_photo_bytes(person.photo_object_key)
        if data:
            return data
    if person.photo_jpeg:
        return bytes(person.photo_jpeg)
    return None

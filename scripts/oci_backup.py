#!/usr/bin/env python3
"""Create an encrypted, consistent SQLite snapshot in private OCI Object Storage."""
import gzip
import hashlib
import json
import os
import secrets
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
SETTINGS = ROOT / '.local' / 'oci-backup.json'
KEY = ROOT / '.local' / 'backup-passphrase'
DB = ROOT / 'db.sqlite3'

def command(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True)

def settings():
    if not SETTINGS.exists(): raise SystemExit('Missing .local/oci-backup.json. See docs/ORACLE_LOCAL.md.')
    return json.loads(SETTINGS.read_text())

def cli(config, *args):
    return command(config['oci_bin'], *args, '--auth', 'security_token', '--region', config['region'])

def check_key():
    KEY.parent.mkdir(mode=0o700, exist_ok=True)
    if not KEY.exists():
        fd = os.open(KEY, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(fd, 'w') as f: f.write(secrets.token_urlsafe(48) + '\n')
    if KEY.stat().st_mode & 0o077: raise SystemExit('Backup key permissions must be 0600.')


def main():
    if not DB.exists(): raise SystemExit('No local db.sqlite3 found. Run migrations first.')
    config = settings(); check_key()
    name = 'sqlite/centredesk-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ') + '-' + secrets.token_hex(4) + '.sqlite3.gz.gpg'
    with tempfile.TemporaryDirectory() as d:
        d = Path(d); snapshot = d / 'snapshot.sqlite3'; zipped = d / 'snapshot.sqlite3.gz'; encrypted = d / 'snapshot.sqlite3.gz.gpg'
        src = sqlite3.connect(f'file:{DB}?mode=ro', uri=True)
        try:
            dst = sqlite3.connect(snapshot)
            try: src.backup(dst)
            finally: dst.close()
        finally: src.close()
        with sqlite3.connect(snapshot) as conn:
            if conn.execute('PRAGMA integrity_check').fetchone()[0] != 'ok': raise SystemExit('Local snapshot failed integrity check.')
        with snapshot.open('rb') as source, gzip.open(zipped, 'wb') as target: shutil.copyfileobj(source, target)
        command('gpg', '--batch', '--yes', '--pinentry-mode', 'loopback', '--symmetric', '--cipher-algo', 'AES256', '--passphrase-file', str(KEY), '--output', str(encrypted), str(zipped))
        digest = hashlib.sha256(encrypted.read_bytes()).hexdigest()
        cli(config, 'os', 'object', 'put', '--namespace-name', config['namespace'], '--bucket-name', config['bucket'], '--name', name, '--file', str(encrypted), '--no-overwrite', '--verify-checksum')
        print(json.dumps({'object': name, 'encrypted_bytes': encrypted.stat().st_size, 'sha256': digest, 'key_file': str(KEY)}))

if __name__ == '__main__': main()

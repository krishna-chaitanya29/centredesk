#!/usr/bin/env python3
"""Download, decrypt and check an OCI backup into a separate local file."""
import gzip
import json
import shutil
import sqlite3
import subprocess
import sys
import tempfile
from pathlib import Path
ROOT = Path(__file__).resolve().parent.parent
SETTINGS = ROOT / '.local' / 'oci-backup.json'
KEY = ROOT / '.local' / 'backup-passphrase'

def main():
    if len(sys.argv) != 3: raise SystemExit('Usage: python scripts/oci_restore_check.py OBJECT_NAME OUTPUT_SQLITE_PATH')
    name, output = sys.argv[1], Path(sys.argv[2]).resolve()
    if output.exists(): raise SystemExit('Output file already exists; choose a new path.')
    if output == (ROOT / 'db.sqlite3').resolve(): raise SystemExit('Cannot overwrite the live database.')
    cfg = json.loads(SETTINGS.read_text())
    if not KEY.exists(): raise SystemExit('Backup passphrase file is missing; restore requires the original key.')
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as d:
        encrypted=Path(d)/'backup.gpg'; zipped=Path(d)/'backup.gz'
        subprocess.run([cfg['oci_bin'],'os','object','get','--namespace-name',cfg['namespace'],'--bucket-name',cfg['bucket'],'--name',name,'--file',str(encrypted),'--auth','security_token','--region',cfg['region']],check=True,capture_output=True,text=True)
        subprocess.run(['gpg','--batch','--yes','--pinentry-mode','loopback','--decrypt','--passphrase-file',str(KEY),'--output',str(zipped),str(encrypted)],check=True,capture_output=True,text=True)
        with gzip.open(zipped,'rb') as source, output.open('xb') as target: shutil.copyfileobj(source,target)
    with sqlite3.connect(f'file:{output}?mode=ro',uri=True) as conn:
        if conn.execute('PRAGMA integrity_check').fetchone()[0]!='ok':
            output.unlink();raise SystemExit('Restored database failed integrity check.')
        tables=conn.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]
    print(json.dumps({'restored_to':str(output),'tables':tables,'integrity':'ok'}))

if __name__=='__main__':main()

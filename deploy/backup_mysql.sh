#!/usr/bin/env bash
set -euo pipefail
# Daily OCI MySQL HeatWave logical dump to OCI Always Free Object Storage (centerdeskobjstorage)
# (Complements OCI MySQL HeatWave's built-in 50 GB automated daily backups.)
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
if [ -f "$ROOT_DIR/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT_DIR/.env"
  set +a
fi

: "${DATABASE_URL:?DATABASE_URL must be set}"
BUCKET="${OCI_BACKUP_BUCKET:-centerdeskobjstorage}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OBJ_NAME="mysql/centredesk-${STAMP}.sql.gz"
OUT="/tmp/centredesk-mysql-${STAMP}.sql.gz"
MYCNF="$(mktemp /tmp/cd-mycnf.XXXXXX)"
chmod 600 "$MYCNF"
trap 'rm -f "$OUT" "$MYCNF"' EXIT

"$ROOT_DIR/.venv/bin/python" - "$MYCNF" <<'PY'
import os, sys
from urllib.parse import unquote, urlparse
u = urlparse(os.environ['DATABASE_URL'])
with open(sys.argv[1], 'w', encoding='utf-8') as fh:
    fh.write('[client]\n')
    fh.write(f"host={u.hostname or ''}\n")
    fh.write(f"port={u.port or 3306}\n")
    fh.write(f"user={unquote(u.username or '')}\n")
    fh.write(f"password={unquote(u.password or '')}\n")
    fh.write("default-character-set=utf8mb4\n")
    fh.write("ssl-mode=REQUIRED\n")
PY

DB_NAME="$("$ROOT_DIR/.venv/bin/python" -c "import os; from urllib.parse import unquote, urlparse; print(unquote(urlparse(os.environ['DATABASE_URL']).path.lstrip('/')) or 'centredesk')")"

mysqldump --defaults-extra-file="$MYCNF" \
  --single-transaction --routines --triggers --no-tablespaces --set-gtid-purged=OFF \
  "$DB_NAME" | gzip -9 > "$OUT"

if [ -n "${OCI_BACKUP_PAR_URL:-}" ]; then
  PAR_BASE="${OCI_BACKUP_PAR_URL%/}/"
  curl -fsS -X PUT --upload-file "$OUT" "${PAR_BASE}${OBJ_NAME}" >/dev/null
  echo "Uploaded ${OBJ_NAME} to OCI Object Storage via PAR ($(wc -c < "$OUT" | tr -d ' ') bytes)"
else
  oci os object put \
    --bucket-name "$BUCKET" \
    --name "$OBJ_NAME" \
    --file "$OUT" \
    --auth "${OCI_AUTH_MODE:-instance_principal}" \
    --force
  echo "Uploaded ${OBJ_NAME} to ${BUCKET}"
fi

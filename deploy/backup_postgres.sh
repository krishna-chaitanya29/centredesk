#!/usr/bin/env bash
set -euo pipefail
# Daily Aiven PostgreSQL backup to OCI Always Free Object Storage
# Requires: pg_dump, gzip, oci CLI (instance_principal or configured auth), and DATABASE_URL in .env
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(dirname "$SCRIPT_DIR")"
if [ -f "$ROOT_DIR/.env" ]; then
  set -a
  # shellcheck disable=SC1091
  source "$ROOT_DIR/.env"
  set +a
fi

: "${DATABASE_URL:?DATABASE_URL must be set}"
BUCKET="${OCI_BACKUP_BUCKET:-centredesk-local-backups-1a361814}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
OUT="/tmp/centredesk-${STAMP}.sql.gz"
trap 'rm -f "$OUT"' EXIT

pg_dump "$DATABASE_URL" --no-owner --no-acl | gzip -9 > "$OUT"
oci os object put \
  --bucket-name "$BUCKET" \
  --name "postgres/centredesk-${STAMP}.sql.gz" \
  --file "$OUT" \
  --auth "${OCI_AUTH_MODE:-instance_principal}" \
  --force
echo "Uploaded postgres/centredesk-${STAMP}.sql.gz to $BUCKET"

#!/usr/bin/env sh
set -eu
cd "$(dirname "$0")/.."
if [ ! -d .venv ]; then python3 -m venv .venv; fi
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python manage.py migrate --noinput
.venv/bin/python manage.py collectstatic --noinput
if [ "${1:-}" = "--demo" ]; then .venv/bin/python manage.py seed_demo; fi
exec .venv/bin/python manage.py runserver 127.0.0.1:8000

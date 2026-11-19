#!/usr/bin/env sh
set -eu

if [ "${DJANGO_MIGRATE_ON_START:-0}" = "1" ]; then
  find . -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
  echo "[entrypoint] Applying migrations..."
  python manage.py migrate --noinput
fi

exec "$@"

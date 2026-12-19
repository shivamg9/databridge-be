#!/bin/sh
# Every step is safe to run on each start: migrations, role grants and the seed are idempotent.
set -e

python manage.py migrate --noinput
python manage.py grant_jobs_role
if [ "${SEED_ON_START:-true}" = "true" ]; then
  python manage.py seed
fi

exec gunicorn config.wsgi:application \
  --bind "0.0.0.0:${BACKEND_PORT:-8000}" \
  --workers "${GUNICORN_WORKERS:-3}" \
  --timeout "${GUNICORN_TIMEOUT:-60}" \
  --access-logfile - \
  --access-logformat '%(h)s "%(r)s" %(s)s %(b)s %(M)sms'

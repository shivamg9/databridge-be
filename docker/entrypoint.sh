#!/bin/sh
# Starts the API. With MIGRATE_ON_START=true (the default, for docker compose) the release steps run first
# (docker/release.sh). Kubernetes sets it to false: there a Helm hook Job runs them once per release.
set -e

if [ "${MIGRATE_ON_START:-true}" = "true" ]; then
  /app/docker/release.sh
fi

exec gunicorn config.wsgi:application \
  --bind "0.0.0.0:${BACKEND_PORT:-8000}" \
  --workers "${GUNICORN_WORKERS:-3}" \
  --timeout "${GUNICORN_TIMEOUT:-60}" \
  --access-logfile - \
  --access-logformat '%(h)s "%(r)s" %(s)s %(b)s %(M)sms'

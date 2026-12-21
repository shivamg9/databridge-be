#!/bin/sh
# Release steps: migrations, the jobs role's grants, and the seed. Each is idempotent, so this is safe to run on
# every start (docker compose) or once per release (the Helm pre-install/pre-upgrade Job in databridge-deploy).
set -e

python manage.py migrate --noinput
python manage.py grant_jobs_role
if [ "${SEED_ON_START:-true}" = "true" ]; then
  python manage.py seed
fi

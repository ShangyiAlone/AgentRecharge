#!/usr/bin/env bash
# Run on the application host, inside the existing Compose checkout.
set -euo pipefail
umask 077
cd "$(dirname "$0")/.."
if [[ ! -f .env || ! -d .git ]]; then
  echo 'Run from a configured Git checkout with its existing .env.' >&2
  exit 1
fi
if ! git diff --quiet || ! git diff --cached --quiet; then
  echo 'Tracked server changes exist; review them before deploying.' >&2
  exit 1
fi
deploy_stamp="$(date -u +%Y%m%dT%H%M%SZ)"
deploy_backup="${DEPLOY_BACKUP_ROOT:-/var/backups/agentrecharge}/$deploy_stamp"
mkdir -p "$deploy_backup"
chmod 700 "$deploy_backup"
git rev-parse HEAD > "$deploy_backup/previous-commit"
git archive HEAD | gzip > "$deploy_backup/source.tar.gz"
cp .env "$deploy_backup/environment"
if [[ -f deploy/Caddyfile.server ]]; then
  cp deploy/Caddyfile.server "$deploy_backup/Caddyfile.server"
fi
docker compose exec -T db pg_dump -U recharge_owner -d recharge -Fc > "$deploy_backup/database.dump"
test -s "$deploy_backup/database.dump"
docker image inspect agentrecharge-app --format '{{.Id}}' > "$deploy_backup/previous-image"
docker image tag agentrecharge-app "agentrecharge-app:rollback-$deploy_stamp"
echo "Backup ready: $deploy_backup"
git fetch origin main
git merge --ff-only origin/main
docker compose config --quiet
docker compose config --format json | python3 scripts/check_production_config.py
docker compose build --build-arg "PIP_INDEX_URL=${DEPLOY_PIP_INDEX_URL:-https://pypi.org/simple}" app migrate
docker compose run --rm --no-deps caddy caddy validate --config /etc/caddy/Caddyfile
docker compose run --rm --no-deps migrate
docker compose up -d --no-deps app
if docker compose config --services | grep -Fxq usdt-worker; then
  docker compose up -d --no-deps usdt-worker
fi
# Recreate to remount the updated single-file bind mount after git checkout.
docker compose up -d --no-deps --force-recreate caddy
docker compose exec -T app python manage.py check --deploy --fail-level WARNING
docker compose exec -T app python manage.py showmigrations recharge
git rev-parse HEAD
docker compose ps
echo "Verify the public HTTPS endpoint. Rollback image: agentrecharge-app:rollback-$deploy_stamp"

#!/usr/bin/env bash
# Pull-deploy this repository on a host (home server or public VPS).
#
# Run by systemd timer (see deploy/ptcg-autodeploy.timer): every minute it
# checks origin/main; when the SHA changes it dumps the DB, resets the
# checkout, rebuilds the production compose stack and waits for /api/ready.
#
# Config comes from /etc/ptcg-autodeploy.env (EnvironmentFile), e.g.:
#   DEPLOY_DIR=/opt/ptcg
#   READY_URL=http://127.0.0.1:5577/api/ready
#   STATE_DIR=/var/lib/ptcg-autodeploy
#   BRANCH=main
set -euo pipefail

DEPLOY_DIR="${DEPLOY_DIR:-/opt/ptcg}"
BRANCH="${BRANCH:-main}"
REMOTE="${REMOTE:-origin}"
STATE_DIR="${STATE_DIR:-/var/lib/ptcg-autodeploy}"
READY_URL="${READY_URL:-http://127.0.0.1:5577/api/ready}"
COMPOSE_ARGS=(--env-file .env.production -f docker-compose.prod.yml -f docker-compose.prod.local.yml)

log() { echo "$(date -Is) $*"; }

mkdir -p "$STATE_DIR"
exec 9>"$STATE_DIR/lock"
if ! flock -n 9; then
  log "another auto-deploy is running; skipping"
  exit 0
fi

cd "$DEPLOY_DIR"
if [ ! -f .env.production ]; then
  log "missing .env.production in $DEPLOY_DIR; refusing to deploy"
  exit 1
fi

git fetch --quiet "$REMOTE" "$BRANCH"
target=$(git rev-parse "$REMOTE/$BRANCH")
current=$(git rev-parse HEAD)

if [ "$target" = "$current" ]; then
  exit 0
fi

# A commit that failed readiness is not retried until main moves again.
if [ -f "$STATE_DIR/failed_sha" ] && [ "$(cat "$STATE_DIR/failed_sha")" = "$target" ]; then
  exit 0
fi

log "deploying $current -> $target"

# Safety dump of the live database before switching code (keeps last 3).
if docker ps --format '{{.Names}}' | grep -qx ptcg_db; then
  mkdir -p data/backups
  dump="data/backups/pre_deploy_$(date +%Y%m%dT%H%M%S).dump"
  if docker exec ptcg_db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$dump"; then
    # shellcheck disable=SC2012
    ls -1t data/backups/pre_deploy_*.dump | tail -n +4 | xargs -r rm -f
  else
    log "database backup failed; aborting deploy"
    rm -f "$dump"
    exit 1
  fi
fi

git checkout -B "$BRANCH" "$target" >/dev/null 2>&1
git reset --hard --quiet "$target"

docker compose "${COMPOSE_ARGS[@]}" up -d --build db ptcg-web

for i in $(seq 1 90); do
  if curl --max-time 8 -fsS "$READY_URL" >/dev/null 2>&1; then
    log "ready after $((i * 2))s; deployed $target"
    rm -f "$STATE_DIR/failed_sha"
    echo "$target" > "$STATE_DIR/deployed_sha"
    exit 0
  fi
  sleep 2
done

log "API readiness failed for $target"
echo "$target" > "$STATE_DIR/failed_sha"
docker compose "${COMPOSE_ARGS[@]}" ps || true
docker compose "${COMPOSE_ARGS[@]}" logs --tail=120 ptcg-web || true
exit 1

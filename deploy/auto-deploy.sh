#!/usr/bin/env bash
# Pull-deploy this repository on a host (home server or public VPS).
#
# Run by systemd timer (see deploy/ptcg-autodeploy.timer): every minute it
# checks origin/main; when origin/main differs from the last successfully
# deployed SHA it dumps the DB, resets the checkout, rebuilds the production
# compose stack and waits for /api/ready.
#
# The gate is $STATE_DIR/deployed_sha (written only after /api/ready succeeds),
# never git HEAD: a fresh clone already sits at origin/main and a failed build
# has already moved HEAD, so a HEAD-based gate would skip those deploys forever.
# A failed attempt is retried after RETRY_AFTER seconds (default 300).
#
# Config comes from /etc/ptcg-autodeploy.env (EnvironmentFile), e.g.:
#   DEPLOY_DIR=/opt/ptcg
#   READY_URL=http://127.0.0.1:5577/api/ready
#   STATE_DIR=/var/lib/ptcg-autodeploy
#   BRANCH=main
set -Eeuo pipefail

DEPLOY_DIR="${DEPLOY_DIR:-/opt/ptcg}"
BRANCH="${BRANCH:-main}"
REMOTE="${REMOTE:-origin}"
STATE_DIR="${STATE_DIR:-/var/lib/ptcg-autodeploy}"
READY_URL="${READY_URL:-http://127.0.0.1:5577/api/ready}"
RETRY_AFTER="${RETRY_AFTER:-300}"
INSTALL_PATH="${INSTALL_PATH:-/usr/local/bin/ptcg-autodeploy}"
COMPOSE_ARGS=(--env-file .env.production -f docker-compose.prod.yml -f docker-compose.prod.local.yml)

DEPLOYED_FILE="$STATE_DIR/deployed_sha"
FAILED_SHA_FILE="$STATE_DIR/failed_sha"
FAILED_AT_FILE="$STATE_DIR/failed_at"

log() { echo "$(date -Is) $*"; }

mark_failed() {
  # $1 = sha
  echo "$1" > "$FAILED_SHA_FILE" 2>/dev/null || true
  date +%s > "$FAILED_AT_FILE" 2>/dev/null || true
}

current_target=""
on_err() {
  rc=$?
  if [ -n "$current_target" ]; then
    mark_failed "$current_target"
    log "deploy of $current_target failed (exit $rc); retrying after ${RETRY_AFTER}s"
  fi
  exit "$rc"
}
trap on_err ERR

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
deployed=$(cat "$DEPLOYED_FILE" 2>/dev/null || true)

# Already deployed this commit successfully.
if [ "$target" = "$deployed" ]; then
  exit 0
fi

# Retry the same failed commit only after a cooldown, so a broken build does
# not rebuild every minute.
if [ -f "$FAILED_SHA_FILE" ] && [ "$(cat "$FAILED_SHA_FILE" 2>/dev/null || true)" = "$target" ] \
   && [ -f "$FAILED_AT_FILE" ]; then
  failed_at=$(cat "$FAILED_AT_FILE" 2>/dev/null || echo 0)
  case "$failed_at" in ''|*[!0-9]*) failed_at=0 ;; esac
  now=$(date +%s)
  if [ $((now - failed_at)) -lt "$RETRY_AFTER" ]; then
    exit 0
  fi
fi

current_target="$target"
log "deploying ${deployed:-none} -> $target"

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
    printf '%s\n' "$target" > "$DEPLOYED_FILE.tmp.$$"
    mv -f "$DEPLOYED_FILE.tmp.$$" "$DEPLOYED_FILE"
    rm -f "$FAILED_SHA_FILE" "$FAILED_AT_FILE"
    current_target=""   # success: nothing below may mark this deploy as failed
    # Keep the installed copy (systemd ExecStart) in sync with the repo.
    src="$DEPLOY_DIR/deploy/auto-deploy.sh"
    if [ -f "$src" ] && [ "$INSTALL_PATH" != "$src" ] && ! cmp -s "$src" "$INSTALL_PATH"; then
      if cp "$src" "${INSTALL_PATH}.new.$$" && chmod 755 "${INSTALL_PATH}.new.$$" \
         && mv -f "${INSTALL_PATH}.new.$$" "$INSTALL_PATH"; then
        log "updated installed script $INSTALL_PATH"
      else
        rm -f "${INSTALL_PATH}.new.$$"
        log "warning: could not update $INSTALL_PATH"
      fi
    fi
    exit 0
  fi
  sleep 2
done

log "API readiness failed for $target"
mark_failed "$target"
docker compose "${COMPOSE_ARGS[@]}" ps || true
docker compose "${COMPOSE_ARGS[@]}" logs --tail=120 ptcg-web || true
exit 1

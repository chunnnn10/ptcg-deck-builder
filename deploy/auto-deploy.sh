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
# Failed attempts cool down for RETRY_AFTER seconds (default 300). An
# unresolved web switch blocks retries until an operator checks the site.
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
RETRY_AFTER="${RETRY_AFTER:-300}"
INSTALL_PATH="${INSTALL_PATH:-/usr/local/bin/ptcg-autodeploy}"
COMPOSE_ARGS=(--env-file .env.production -f docker-compose.prod.yml -f docker-compose.prod.local.yml)

DEPLOYED_FILE="$STATE_DIR/deployed_sha"
FAILED_SHA_FILE="$STATE_DIR/failed_sha"
FAILED_AT_FILE="$STATE_DIR/failed_at"
PENDING="$STATE_DIR/rollback_pending"

log() { echo "$(date -Is) $*"; }

mark_failed() {
  # $1 = sha
  echo "$1" > "$FAILED_SHA_FILE" || log "cannot record failed SHA"
  date +%s > "$FAILED_AT_FILE" || log "cannot record retry time"
}

compose() { docker compose "${COMPOSE_ARGS[@]}" "$@"; }

wait_ready() {
  local reply i deadline=$((SECONDS + 180))
  for ((i=0; i<90 && SECONDS<deadline; i++)); do
    if reply=$(curl --max-time 8 -fsS -w '\n%{http_code}' "$READY_URL" 2>/dev/null) &&
       [[ ${reply//[[:space:]]/} == '{"ready":true}200' ]]; then
      return 0
    fi
    sleep 2
  done
  return 1
}

current_target=""
previous=""
old_image=""
rollback() {
  git checkout -B "$BRANCH" "$previous" || return 1
  if [[ -f $PENDING ]]; then
    # Use the pinned local image, not the tag overwritten by the failed build.
    # The database and bind mounts stay in place; never replay a dump here.
    compose -f - up -d --no-build --no-deps --pull never ptcg-web \
      <<< $'services:\n  ptcg-web:\n    image: ptcg-web:rollback' || return 1
    [[ $(docker inspect --format '{{.Image}}' ptcg_web) == "$old_image" ]] || return 1
    wait_ready || return 1
    rm -f "$PENDING" || return 1
    log "restored $previous; previous web image ready"
  fi
}

on_exit() {
  local rc=$?
  if [[ $rc != 0 && -n $current_target ]]; then
    mark_failed "$current_target"
    log "deploy of $current_target failed (exit $rc)"
    if [[ -n $previous ]] && ! rollback; then
      log "CRITICAL: rollback failed; operator intervention required"
    fi
  fi
  exit "$rc"
}
trap on_exit EXIT
trap 'exit 143' TERM
trap 'exit 130' INT

mkdir -p "$STATE_DIR"
exec 9>"$STATE_DIR/lock"
if ! flock -n 9; then
  log "another auto-deploy is running; skipping"
  exit 0
fi

if [[ -e $PENDING ]]; then
  log "unresolved web switch ($PENDING); refusing to replace rollback image"
  exit 1
fi

cd "$DEPLOY_DIR"
if [ ! -f .env.production ]; then
  log "missing .env.production in $DEPLOY_DIR; refusing to deploy"
  exit 1
fi

git fetch --quiet "$REMOTE" "$BRANCH"
target=$(git rev-parse "$REMOTE/$BRANCH")
deployed=""
if [[ -e $DEPLOYED_FILE ]]; then deployed=$(cat "$DEPLOYED_FILE"); fi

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

# Do not reset a locally edited checkout or allow tracked files to replace
# the host's configuration or bind mounts.
git diff --quiet HEAD -- || { log "dirty deployment checkout"; exit 1; }
base=${deployed:-$(git rev-parse HEAD)}
for rev in HEAD "$base" "$target"; do
  protected=$(git ls-tree --name-only "$rev" -- data .env .env.production)
  [[ -z $protected ]] || { log "protected deployment paths tracked in $rev"; exit 1; }
done

# A failed listing is NOT a fresh install. Never upgrade an existing site
# without a verified pre-switch dump. pg_restore writes SQL only to /dev/null.
running=$(docker ps --format '{{.Names}}')
services=(db ptcg-web)
dump=""
if grep -qx ptcg_db <<< "$running"; then
  services=(--no-deps ptcg-web)
  mkdir -p data/backups
  tmp=$(mktemp "data/backups/pre_deploy_$(date +%Y%m%dT%H%M%S)_XXXXXX")
  if ! docker exec ptcg_db sh -c 'pg_dump -U "$POSTGRES_USER" -d "$POSTGRES_DB" -Fc' > "$tmp" ||
     [[ ! -s $tmp ]] || ! docker exec -i ptcg_db pg_restore --exit-on-error --file=/dev/null < "$tmp"; then
    log "database backup or archive verification failed; aborting deploy"
    rm -f "$tmp"
    exit 1
  fi
  dump="$tmp.dump"
  mv -f "$tmp" data/backups/pre_deploy_pending.dump
else
  # Include stopped containers when distinguishing a new host from an outage.
  containers=$(docker ps -a --format '{{.Names}}')
  if [[ -n $deployed || -e data/pgdata ]] || grep -Eqx 'ptcg_(db|web)' <<< "$containers"; then
    log "existing deployment without running database; refusing to upgrade"
    exit 1
  fi
fi

if grep -qx ptcg_web <<< "$running"; then
  old_image=$(docker inspect --format '{{.Image}}' ptcg_web)
  [[ $old_image =~ ^sha256:[a-f0-9]{64}$ ]] || exit 1
  docker image tag "$old_image" ptcg-web:rollback
elif [[ -n $deployed ]]; then
  log "no running web image to roll back to; refusing to upgrade"
  exit 1
fi

previous=$base
git checkout -B "$BRANCH" "$target"
git reset --hard --quiet "$target"
compose build ptcg-web
if [[ -n $old_image ]]; then
  printf '%s %s\n' "$previous" "$old_image" > "$PENDING"
fi
compose up -d --no-build "${services[@]}"
if ! wait_ready; then
  log "API readiness failed for $target"
  exit 1
fi

printf '%s\n' "$target" > "$DEPLOYED_FILE.tmp.$$"
mv -f "$DEPLOYED_FILE.tmp.$$" "$DEPLOYED_FILE"
current_target=""
rm -f "$PENDING" "$FAILED_SHA_FILE" "$FAILED_AT_FILE"
log "ready; deployed $target"
if [[ -n $dump ]]; then
  mv data/backups/pre_deploy_pending.dump "$dump"
  # Only rotate after success. Repeated failures retain one verified pending
  # archive in addition to the three previous successful deployment backups.
  # Timestamp prefixes sort oldest first. Never split names into shell words.
  backups=(data/backups/pre_deploy_[0-9]*.dump)
  if (( ${#backups[@]} > 3 )); then
    rm -f -- "${backups[@]:0:${#backups[@]}-3}"
  fi
fi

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

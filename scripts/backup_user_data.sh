#!/usr/bin/env bash
# Optional host cron: a six-table SQL archive, NOT a full pre-deployment dump.
# For the in-app v2 snapshots and the safer restore path see docs/BACKUP_RESTORE.md.
set -euo pipefail
umask 077
BACKUP_DIR="${BACKUP_DIR:-/opt/ptcg/data/backups}"
DB_CONTAINER="${DB_CONTAINER:-ptcg_db}"
TABLES=(users user_workspace user_workspace_timeline decks deck_releases workspace_requests)
mkdir -p "$BACKUP_DIR"
LOG_FILE="$BACKUP_DIR/backup.log"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
TMP=$(mktemp "$BACKUP_DIR/.snapshot.XXXXXXXX")
trap 'rm -f -- "$TMP"' EXIT
OUT="$BACKUP_DIR/ptcg_user_backup_workspace-010_${STAMP}_${TMP##*.}.sql.gz"
log() { echo "[$(date -u +%Y-%m-%dT%H:%M:%SZ)] $*" >> "$LOG_FILE"; }
TABLE_ARGS=()
for t in "${TABLES[@]}"; do TABLE_ARGS+=(--table="public.$t"); done
# Require every table in one database snapshot, and never put a password on the command line.
if ! docker exec "$DB_CONTAINER" sh -ec '
    exec pg_dump -U "${POSTGRES_USER:?}" -d "${POSTGRES_DB:?}" --strict-names \
        --no-owner --no-privileges "$@"' sh "${TABLE_ARGS[@]}" 2>>"$LOG_FILE" | gzip > "$TMP"; then
    log '備份失敗，保留現存檔案'
    exit 1
fi
gzip -t "$TMP"
ln -- "$TMP" "$OUT"
log "已完成六表備份：$OUT"
find "$BACKUP_DIR" -maxdepth 1 -type f -name 'ptcg_user_backup_workspace-010_*.sql.gz' -mtime +7 -delete

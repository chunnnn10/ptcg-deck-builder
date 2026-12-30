#!/bin/sh
set -eu
# Run once per container, before forking web workers. A database xact lock
# also serializes simultaneous deploys from multiple containers.
[ "$(python backend/migration_bundle.py)" = "$(cat /app/migrations.sha256)" ] || exit 1
python backend/init_db.py
export PTCG_SCHEMA_MIGRATED=1
exec "$@"

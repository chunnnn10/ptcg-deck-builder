#!/bin/sh
set -eu
# Run once per container, before forking web workers. A database xact lock
# also serializes simultaneous deploys from multiple containers.
# Test separately: two failed substitutions can otherwise compare equal.
bundle=$(python backend/migration_bundle.py)
expected=$(cat /app/migrations.sha256)
if [ -z "$bundle" ] || [ "$bundle" != "$expected" ]; then
  echo "Invalid migration bundle; refusing startup" >&2
  exit 1
fi
python backend/init_db.py
python backend/catalog_seed.py ingest-if-configured
export PTCG_SCHEMA_MIGRATED=1
case "${PTCG_BATTLE_CONTRACT_AUTO_EXPORT:-1}" in
  0|false|FALSE|no|NO|off|OFF) ;;
  *)
    python backend/export_battle_contract.py --skip-if-empty \
      || echo "WARNING: battle contract auto-export failed; continuing startup" >&2
    ;;
esac
exec "$@"

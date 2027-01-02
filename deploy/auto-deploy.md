# Auto-deploy on push (pull-deploy)

**Existing sites:** the timer runs the **installed** script. Its self-update
only happens **after success**. Have the operator verify the reviewed script is
installed **before** the first protected rollout; a merge alone cannot protect
that attempt. Keep `.env.production` (especially the signing keys, salt and DB
settings) unchanged, and confirm the last successful SHA matches the live site.

Each host checks `origin/main` once a minute. For a new target the timer:

1. Checks the deployment checkout, then makes a private `pg_dump -Fc` and
   reads it through `pg_restore --file=/dev/null` (no database writes). A failed
   check stops the upgrade. Allow space for three successful pre-deploy dumps,
   one `data/backups/pre_deploy_pending.dump` and the next temporary dump. Only
   verified dumps replace pending; successful deployments rotate the last three.
2. Tags the running image locally as `ptcg-web:rollback`, switches the checkout
   and builds `ptcg-web` before replacing it. Upgrades leave `db` running. Only
   a fresh installation with no DB starts both services without a prior dump.
3. Checks `http://127.0.0.1:5577/api/ready` for HTTP 200 and `{"ready":true}`
   (180s polling budget). A redirect or successful HTML response is not ready.

The timer gates on `$STATE_DIR/deployed_sha` (written only after `/api/ready`
returns OK), never on git HEAD: a fresh clone already sits at `origin/main` and
a failed build has already moved HEAD, so a HEAD-based gate would skip those
deploys forever. On success the script also atomically refreshes
`/usr/local/bin/ptcg-autodeploy` from `deploy/auto-deploy.sh` when they differ,
so the systemd copy stays in sync with the repo.

Failures record `$STATE_DIR/failed_sha` and `failed_at` and return nonzero.
A failed build reverts the checkout without replacing web. A failed switch
or readiness timeout also recreates web from the pinned image without pulling,
building or restarting DB, then checks the image ID and readiness. There is no
web fallback on an empty host. Normal retries cool down for `RETRY_AFTER` (300s).

If `rollback_pending` remains in the state directory (failed recovery or interrupted
switch), further switches are blocked. Preserve the recorded SHA/image ID and
pending dump. An operator must reconcile the live image, checkout, schema, readiness
and `deployed_sha` before archiving the marker outside that path. **Never restore
over live user writes as part of code rollback.** Archive parsing is not a restore
test. Verify recovery separately on an isolated copy. Check the previous image
can use the new schema before deployment; a changed migration set can prevent
the previous worker starting. Daily user-only archives are not full DB backups.

## One-time host setup

```bash
# repo checkout (public repo, anonymous HTTPS is enough)
git clone https://github.com/chunnnn10/ptcg-deck-builder.git /opt/ptcg   # or the existing deploy dir
cd /opt/ptcg
test -e .env.production || install -m 600 .env.example .env.production
# New installation only: add POSTGRES_USER, POSTGRES_PASSWORD, POSTGRES_DB and
# replace both Flask placeholders before continuing. Do not source this file.

install -m 755 deploy/auto-deploy.sh /usr/local/bin/ptcg-autodeploy
install -m 644 deploy/ptcg-autodeploy.service /etc/systemd/system/
install -m 644 deploy/ptcg-autodeploy.timer /etc/systemd/system/

cat > /etc/ptcg-autodeploy.env <<'EOF'
DEPLOY_DIR=/opt/ptcg
READY_URL=http://127.0.0.1:5577/api/ready
STATE_DIR=/var/lib/ptcg-autodeploy
BRANCH=main
EOF

systemctl daemon-reload
systemctl enable --now ptcg-autodeploy.timer
systemctl start ptcg-autodeploy.service   # deploy immediately once
journalctl -u ptcg-autodeploy -n 50 --no-pager
```

The production stack publishes only `127.0.0.1:5577` (`docker-compose.prod.local.yml`);
point the reverse proxy at that port.

## Verify a deploy

```bash
journalctl -u ptcg-autodeploy -n 30 --no-pager
cat "$(sed -n 's/^STATE_DIR=//p' /etc/ptcg-autodeploy.env)/deployed_sha"
curl -sS http://127.0.0.1:5577/api/battle/demo-decks | python3 -c "import json,sys; d=json.load(sys.stdin); print(d['match_store'], d['catalog'])"
```

## Notes

- `.env.production` must define `POSTGRES_USER`, `POSTGRES_PASSWORD`,
  `POSTGRES_DB` (used both by the `db` service and by `DATABASE_URL`), plus
  `SECRET_KEY` and `SECURITY_PASSWORD_SALT`.
- `ptcg-web` automatically exports the battle card contract from PostgreSQL on
  startup into `PTCG_BATTLE_CONTRACT_DIR` (defaults to
  `/app/data/battle-contract/ptcg-hub-v1`). Verify `source='contract'` and
  `is_fallback_fixture=False` above; to force a manual re-export after an
  out-of-band DB change, run `docker exec ptcg_web python scripts/export_battle_contract.py`
  (workers hot-reload when `cards-manifest.json` changes).
- Keep `PTCG_ALLOW_FIRST_ADMIN` and `PTCG_DEV_INSECURE_TOKEN_ECHO` unset/false
  in production.
- The old GitHub Actions workflow that rsynced over SSH to the (now deleted)
  Singapore VPS was removed with this change.

## Studio cut-over checks

- Verify `APP_BASE_URL` is the public **HTTPS origin** for this host (no path,
  user info, query or fragment), or set `SERVER_NAME=host[:port]` with HTTPS.
  Verification/reset mail does not use the incoming Host or forwarded headers;
  without a valid configured origin, **account mail will not be sent**. Share
  links then use a relative path. Test with an operator-controlled mailbox.
- Existing accounts and roles are not re-created. New signups are ordinary
  users by default. For an **empty, access-restricted** installation only, set
  `PTCG_ALLOW_FIRST_ADMIN=true` temporarily, start the web service without
  public ingress, register and verify the operator, disable the flag and
  recreate the web service with the same keys before opening public access.
  If any account already exists the flag does not promote anyone.
- Follow the [backup and restore guide](../docs/BACKUP_RESTORE.md). Verify an
  actual restore in isolation, not just the archive read check. Confirm existing
  catalogues, images and active user data survive before enabling the timer.

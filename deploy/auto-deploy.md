# Auto-deploy on push (pull-deploy)

Each host (home server, public VPS) checks `origin/main` once a minute with a
systemd timer. When `origin/main` moves it:

1. dumps the running Postgres database to `data/backups/pre_deploy_*.dump`
   (keeps the last 3),
2. `git checkout -B main <sha>` + `git reset --hard` (untracked `.env*` and
   `data/` are left alone),
3. `docker compose --env-file .env.production -f docker-compose.prod.yml -f docker-compose.prod.local.yml up -d --build db ptcg-web`,
4. waits up to 180s for `http://127.0.0.1:5577/api/ready`.

The timer gates on `$STATE_DIR/deployed_sha` (written only after `/api/ready`
returns OK), never on git HEAD: a fresh clone already sits at `origin/main` and
a failed build has already moved HEAD, so a HEAD-based gate would skip those
deploys forever. On success the script also atomically refreshes
`/usr/local/bin/ptcg-autodeploy` from `deploy/auto-deploy.sh` when they differ,
so the systemd copy stays in sync with the repo.

Any failure (DB backup, `docker compose up --build`, or readiness timeout)
records the commit in `$STATE_DIR/failed_sha` + `$STATE_DIR/failed_at` and
retries the same commit after `RETRY_AFTER` seconds (default 300) instead of
giving up until `main` moves again.

## One-time host setup

```bash
# repo checkout (public repo, anonymous HTTPS is enough)
git clone https://github.com/chunnnn10/ptcg-deck-builder.git /opt/ptcg   # or the existing deploy dir
cd /opt/ptcg
cp .env.example .env.production   # fill in POSTGRES_*, SECRET_KEY, SECURITY_PASSWORD_SALT, ...
chmod 600 .env.production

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

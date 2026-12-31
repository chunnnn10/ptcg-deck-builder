# Auto-deploy on push (pull-deploy)

Each host (home server, public VPS) checks `origin/main` once a minute with a
systemd timer. When `origin/main` moves it:

1. dumps the running Postgres database to `data/backups/pre_deploy_*.dump`
   (keeps the last 3),
2. `git checkout -B main <sha>` + `git reset --hard` (untracked `.env*` and
   `data/` are left alone),
3. `docker compose --env-file .env.production -f docker-compose.prod.yml -f docker-compose.prod.local.yml up -d --build db ptcg-web`,
4. waits up to 180s for `http://127.0.0.1:5577/api/ready`.

A commit that fails readiness is recorded in `$STATE_DIR/failed_sha` and not
retried until `main` moves again.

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
```

## Notes

- `.env.production` must define `POSTGRES_USER`, `POSTGRES_PASSWORD`,
  `POSTGRES_DB` (used both by the `db` service and by `DATABASE_URL`), plus
  `SECRET_KEY` and `SECURITY_PASSWORD_SALT`.
- Keep `PTCG_ALLOW_FIRST_ADMIN` and `PTCG_DEV_INSECURE_TOKEN_ECHO` unset/false
  in production.
- The old GitHub Actions workflow that rsynced over SSH to the (now deleted)
  Singapore VPS was removed with this change.

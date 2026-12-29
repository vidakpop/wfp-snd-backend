# WFP SND Backend — VPS Deployment Runbook

Target: a VPS already running nginx (shared with rgo). The API runs as a
systemd service behind nginx; the PostgreSQL database is **Neon** (no local
Postgres needed). The admin portal stays on Vercel and calls the API at
`https://api.wfpsnd.tathmini.africa`.

## 0. DNS (before anything else)

Point these records at the VPS:

| Record | Name | Value |
|---|---|---|
| A | `api.wfpsnd` | `<VPS-IP>` |
| CNAME | `wfpsnd` | `cname.vercel-dns.com` (portal stays on Vercel) |

## 1. One-time server setup (run once on the VPS)

```bash
# System packages
sudo apt update && sudo apt install -y python3.12 python3.12-venv nginx git

# Dedicated system user + code location
sudo useradd --system --home /srv/wfp-snd-backend --shell /usr/sbin/nologin wfp-snd
sudo mkdir -p /srv/wfp-snd-backend && sudo chown -R wfp-snd:wfp-snd /srv/wfp-snd-backend

# Clone (as your own admin user, then fix ownership)
sudo -u wfp-snd git clone https://github.com/vidakpop/wfp-snd-backend.git /srv/wfp-snd-backend
cd /srv/wfp-snd-backend

# Python environment
sudo -u wfp-snd python3.12 -m venv .venv
sudo -u wfp-snd .venv/bin/pip install -r requirements.txt

# Environment file — copy from .env.example and fill in:
#   DATABASE_URL          (the Neon connection string)
#   ADMIN_JWT_SECRET / DEVICE_JWT_SECRET   (fresh: `openssl rand -hex 32` each)
#   INITIAL_ADMIN_EMAIL / INITIAL_ADMIN_PASSWORD
#   CORS_ORIGINS          (see step 3)
sudo -u wfp-snd cp .env.example .env
sudo -u wfp-snd nano .env

# Bootstrap the admin account + run migrations
sudo -u wfp-snd .venv/bin/python -m alembic upgrade head
sudo -u wfp-snd .venv/bin/python -m app.tools.bootstrap_admin
```

## 2. Service + nginx + TLS

```bash
sudo cp deploy/wfp-snd-api.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now wfp-snd-api

sudo cp deploy/nginx-api.conf /etc/nginx/sites-available/wfp-snd-api
sudo ln -s /etc/nginx/sites-available/wfp-snd-api /etc/nginx/sites-enabled/
sudo nginx -t && sudo systemctl reload nginx

# TLS certificate
sudo apt install -y certbot python3-certbot-nginx
sudo certbot --nginx -d api.wfpsnd.tathmini.africa
```

Verify: `curl https://api.wfpsnd.tathmini.africa/api/v1/health` → `{"status":"ok",...}`

## 3. CORS — the exact list the API must allow

Set `CORS_ORIGINS` in `/srv/wfp-snd-backend/.env` to:

```
CORS_ORIGINS=https://wfpsnd.tathmini.africa,https://www.wfpsnd.tathmini.africa,https://wfp-snd-admin.vercel.app,http://localhost:3000,http://localhost:3100
```

Then `sudo systemctl restart wfp-snd-api`.

## 4. Continuous deployment (GitHub → VPS, hands-off)

The repo ships `.github/workflows/deploy.yml`: every push to `main` SSHes to
the VPS, pulls, installs deps, runs `alembic upgrade head`, and restarts the
service. Add these **repo secrets** (Settings → Secrets and variables →
Actions) and it goes live:

| Secret | Example |
|---|---|
| `VPS_HOST` | `api.wfpsnd.tathmini.africa` (or the VPS IP) |
| `VPS_USER` | your sudo-capable deploy user (not `wfp-snd` — it is nologin) |
| `VPS_SSH_KEY` | contents of a dedicated `~/.ssh/wfp_snd_deploy` key |
| `VPS_DEPLOY_PATH` | `/srv/wfp-snd-backend` |
| `VPS_SERVICE` | `wfp-snd-api` |

The deploy user needs passwordless sudo for exactly one command:

```bash
sudo visudo -f /etc/sudoers.d/wfp-snd-deploy
#   <deploy-user> ALL=(root) NOPASSWD: /bin/systemctl restart wfp-snd-api
```

## 5. Portal side (Vercel)

1. Vercel → wfp-snd-admin → Settings → Domains → add `wfpsnd.tathmini.africa`
   (the CNAME from step 0 makes it resolve).
2. Settings → Environment Variables → add for Production:
   `NEXT_PUBLIC_API_BASE_URL = https://api.wfpsnd.tathmini.africa`
3. Redeploy. The portal now shows the real login and live data
   ("Project admin • Live data").

## 6. Day-2 operations

- Logs: `journalctl -u wfp-snd-api -f`
- Restart: `sudo systemctl restart wfp-snd-api`
- Manual deploy: Actions tab → backend-deploy → Run workflow
- Rollback: `cd /srv/wfp-snd-backend && sudo -u wfp-snd git reset --hard <sha> && sudo systemctl restart wfp-snd-api`

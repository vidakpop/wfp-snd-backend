# wfp-snd-backend

FastAPI backend, sync ingest and reporting engine for the **WFP Samburu Offline SBCC Learning Platform** (RCT Arm 4 — Digital SBCC & Financial Literacy, WFP / SND / MSC / OneLensMedia).

Samburu field tablets stay offline for **14–30+ days**. This service exists to ingest their queued records **idempotently** (duplicate uploads produce zero duplicate rows), reconcile **dead-battery clock drift** (tablets whose clock reset to 1970), and export the WFP & M&E Excel workbooks.

## Stack

Python 3.12+ · FastAPI · Pydantic v2 · Async SQLAlchemy 2.0 (`asyncpg`) · PostgreSQL 16 (Neon) · Alembic · orjson · openpyxl/pandas

## Quickstart

```bash
python3.12 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env            # then edit values (see below)
alembic upgrade head            # apply migrations to your DATABASE_URL
python -m app.tools.bootstrap_admin   # one-time first ADMIN user
uvicorn app.main:app --reload   # http://localhost:8000/docs
```

## Tests

```bash
pytest            # local: in-memory SQLite (dialect-portable paths)
ruff check .
```

CI runs the full suite against a real **PostgreSQL 16 service container** and applies Alembic migrations first — proving the `INSERT ... ON CONFLICT (entity_uuid) DO NOTHING` path on the production dialect.

## Environment variables

Copy `.env.example` → `.env`. Required in production:

| Variable | Purpose |
|---|---|
| `DATABASE_URL` | Neon PostgreSQL URL (`postgresql://…?sslmode=require`); asyncpg driver is applied automatically |
| `DEVICE_JWT_SECRET` | Signs per-device tablet tokens |
| `ADMIN_JWT_SECRET` | Signs admin / M&E tokens |
| `SYNC_ACK_SECRET` | HMAC secret for signed sync ack receipts |
| `INITIAL_ADMIN_EMAIL` / `INITIAL_ADMIN_PASSWORD` | One-time bootstrap admin |
| `APP_ENV`, `CORS_ORIGINS`, `REPORT_TIMEZONE` | Runtime configuration |
| `MSISDN_HASH_SALT` | Salted SHA-256 IVR join key (Phase 3) |
| `USB_EXPORT_AES_KEY` | AES-256-GCM key for USB OTG bundle decryption (Phase 3) |
| `ENABLE_POSTHOG_S2S`, `POSTHOG_API_KEY`, `POSTHOG_HOST` | Optional server-to-server PostHog forwarder (off by default) |

## API surface (`/api/v1`)

| Endpoint | Status | Notes |
|---|---|---|
| `GET /health` | ✅ | Liveness + contract version |
| `POST /auth/device-check` | ✅ | Device token + revocation (`401_REVOKED` locks a lost tablet) |
| `POST /sync/batch` | ✅ | Idempotent **gzip** batch ingest, clock-skew reconciliation, signed ACK |
| `POST /sync/usb-upload` | 501 | Phase 3 — AES-256-GCM USB bundle ingest |
| `GET /packages/latest` | 501 | Phase 1B — signed content packages |
| `GET /reports/wfp-simplified.xlsx` | 501 | Phase 1B — 2-tab WFP participant metrics |
| `GET /reports/me-comprehensive.xlsx` | 501 | Phase 1B — full M&E workbook |
| `POST /admin/devices` · `/revoke` | 501 | Phase 1B/3 — provisioning & revocation |
| `POST /ivr/import-usage` | 501 | Phase 3 — Safaricom usage reconciliation |

## Contracts

`contracts/` is the **canonical source** of the shared v1.0.0 JSON Schemas (`content-manifest`, `game-deck`, `sync-batch`). The mobile repo pins identical snapshots in its own `contracts/`. Evolution is **additive-only** while older APKs roam the field; breaking changes require `/api/v2` while `/api/v1` stays live.

## Deployment

`docker-compose.yml` runs the API behind PostgreSQL 16 with an automated encrypted daily backup cron. CI builds and pushes the image to GHCR; the deploy workflow ships tagged releases to the VPS over SSH (see `.github/workflows/deploy.yml`).

## Guardrails

- Never rename/narrow/delete a synced JSON field (additive-only).
- Never store participant names, raw MSISDNs or free-text clinical notes.
- Phase stubs return `501` with their milestone — no silent fake success.

## Security posture — accepted tradeoffs (documented deliberately)

- **Admin JWTs are stateless with a 12h TTL** and are stored in the browser's
  `localStorage` by the admin portal. There is no server-side session kill
  switch: an XSS compromise of the portal yields a working admin token for up
  to 12h. Accepted for now because the portal surface is small (no
  user-rendered HTML, pinned deps); revisit with httpOnly cookies or a
  `revoked_admin_tokens` table before internet-wide production hardening.
- **Role changes lag up to token expiry** — `require_admin_role` validates the
  JWT signature + role claim and does not re-read `admin_users`, so a demoted
  admin keeps their powers until the token expires (≤12h).
- **Lockout is per-email by design** — five failed logins lock *that account*
  for 15 minutes. This is deliberately not IP-based (field deployments share
  connections), which means a known admin email can be denial-of-serviced by
  an attacker. Accepted; the lock auto-expires.
- **The 423 lock response is an account-existence oracle** (needed for lockout
  UX). Password verification timing is equalised for unknown emails
  (`verify_unknown_account_password`), so timing no longer leaks existence;
  the lock state itself still does.
- **MFA challenge tokens are live for 5 minutes and are replayable** until
  consumed (single-use consumption is tracked in the Notion security ticket);
  failed MFA attempts count into the same 5-fail/15-min lockout as password
  failures.

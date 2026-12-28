# AGENTS.md — wfp-snd-backend (active lane)

[LANE: wfp-snd-backend]
- **Scope:** FastAPI + PostgreSQL backend, sync ingest, clock reconciliation, Excel reporting and admin RBAC for the WFP Samburu offline learning platform ONLY. NEVER generate React Native / Expo / TypeScript app code in this repository.
- **Own the canonical contracts:** `contracts/*.schema.json` + `contracts/CONTRACT_VERSION` are the single source of truth. Any synced-field change requires an additive-only contract bump and a matching pinned snapshot update in the mobile repo. Flag before changing, never guess.
- **Additive-only evolution:** NEVER rename, delete or narrow the type of an existing synced JSON field while older APKs are deployed. New fields MUST be optional with safe server defaults. Breaking changes go to `/api/v2` while `/api/v1` stays live.
- **Idempotency is sacred:** every ingest path (HTTPS sync, USB upload, hotspot) funnels through the same `entity_uuid` upsert-dedupe pipeline. A duplicate upload MUST produce zero duplicate rows. Never mark a batch accepted without a matching signed ack token.
- **Clock reality:** preserve `timestamp_local` verbatim forever; reconcile via `monotonic_ms` + `boot_sequence_id`; flag 1970 resets (>300s skew or year <2026). Never overwrite raw local timestamps.
- **Privacy (KDPA 2019):** no participant names, raw MSISDNs, GPS, photos, real M-PESA PINs or free-text clinical/safeguarding notes ever enter this database. IVR joins use `rct_participant_id` / salted `msisdn_hash` only.
- **No invented domain content:** health/nutrition messaging, ANC/IFAS schedules, Samburu translations and curriculum copy come ONLY from approved versioned manifests. Engineering never authors clinical text.
- **Honest stubs:** unimplemented Phase 1B/3 endpoints return 501 naming their milestone. No fake success, no silent catches.
- **Verification before "done":** `ruff check .` and `pytest` must pass; CI additionally proves the PostgreSQL `ON CONFLICT DO NOTHING` path. Map work to acceptance criteria A01–A11 where applicable.
- **Current sprint:** Phase 1B — Husbands pathway manifests, sync client wiring, package registry, dual Excel exports.

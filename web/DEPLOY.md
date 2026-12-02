# Netra Review — deployed INSIDE voc-control-tower (app.example.org/netra)

> Mounted as a service in VOC CT's stack. Reuses VOC CT's **auth-gate** (Google OAuth,
> ORG-domain) and **RBAC** — no separate OAuth/login/session in this app. Own Postgres
> (`netra-db`) for data isolation. Served at **app.example.org/netra**.

## Auth + roles (reuse VOC CT)

- VOC CT's nginx `auth_request /auth/check` gates every `/netra/*` route. Unauthed → VOC CT
  login. The app never does its own OAuth — it trusts the `X-Auth-Email` header nginx forwards.
- **Role: `audit_reviewer`** — the tier allowed to mark reviews + adjudicate. Resolved from
  VOC CT's `rbac.user_role` table (same DB the auth-gate reads), OR the `NETRA_REVIEWER_EMAILS`
  env list for the simple single-reviewer case. Everyone admitted by the gate can VIEW the
  dashboard + archive; only `audit_reviewer` (or `rbac_admin`) can WRITE.
  - To grant: add the user with tier `audit_reviewer` in VOC CT's RBAC admin
    (app.example.org/admin/rbac), or set `NETRA_REVIEWER_EMAILS=staff2@ops.example.org,...`.

## One-time setup (on the VPS, in /opt/voc-control-tower)

1. **Clone the netra repo** as a sibling: `/opt/netra` (the compose build context is `../netra`).
2. **Secrets** → add to `/opt/voc-control-tower/.env`:
   ```
   NETRA_PG_PASSWORD=<generate>
   NETRA_REVIEWER_EMAILS=staff2@ops.example.org        # or grant via RBAC admin
   ```
3. **Compose**: merge `web/deploy/voc-ct-netra.compose.yml`'s two services (netra-db, netra-app)
   into VOC CT's docker-compose.yml (or include with `-f`).
4. **nginx**: paste `web/deploy/voc-ct-netra.nginx.conf` into VOC CT's
   `ops/nginx/app.example.org.conf` (inside the 443 server block), reload nginx.
   No new cert / DNS — it's under the existing app.example.org.

## Deploy

From /opt/voc-control-tower on the VPS:
```bash
docker compose -f docker-compose.yml -f /opt/netra/web/deploy/voc-ct-netra.compose.yml up -d netra-db
sleep 4
docker compose ... run --rm netra-app python -m web.dbmig.migrate      # apply schema
docker compose ... up -d --build netra-app
docker restart nginx-proxy   # FULL restart — nginx caches upstream DNS at startup (gotchas-docker-vps)
```
V-gate: `curl -s https://app.example.org/netra/healthz` → `{"ok":true,...,"build":"<sha>"}`.

## Wire the scorer's dual-write

In Netra's batch env (the scheduled scoring job):
```
NETRA_DUAL_WRITE=1
NETRA_DATABASE_URL=postgresql://netra_app:<pw>@netra-db:5432/netra   # or host:5435 if external
```
`web.dual_write.write_submission(...)` runs per submission (fail-soft — PG outage never breaks scoring).

## Daily jobs (systemd timers on the VPS)

- **Sampler** (after the scoring batch): `python -m web.sample_day` → selects the 4 buckets for
  the day (2% PASS, 100% FAIL, 100% indeterminate, 1% historical) and inserts review_item rows.
  Idempotent + deterministic per day (re-run safe).
- **Calibration** (day close ~23:30 IST): `python -m web.calibrate` → records agreement %, sidelane
  accuracy, false-negative rate, drift, cost.

The scorer's batch dual-writes each scored submission to netra-db automatically when
`NETRA_DUAL_WRITE=1` + a DSN are set in its env (one hook in `run_batch`, fail-soft).

## Verify after deploy

- `https://app.example.org/netra` → VOC CT login if not signed in; external blocked.
- A `audit_reviewer` sees Review + Adjudicate tabs + can submit; a viewer sees only Dashboard + Archive.
- Dashboard renders volumes + agreement % + cost.

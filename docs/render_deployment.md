# NIRNAY — Free Deployment Guide (Render Option B, ₹0)

> **Architecture:** Single same-origin **Render Free Docker Web Service** (`React + Vite dist` served by WhiteNoise + `Django/Gunicorn` + private `osrm-routed` on `127.0.0.1:5000`) + **Render Free PostgreSQL**.
> **Cost:** **₹0** — no credit or debit card required. All operational data remains **`SIMULATED`**.

---

## 1. Resource & Security Design

| Component | Visibility | Config |
|---|---|---|
| **Web Service (`nirnay`)** | Public HTTPS | `plan: free` (`512 MB RAM`, `0.1 CPU`, ephemeral disk, sleeps after `15 min` idle) |
| **PostgreSQL (`nirnay-db`)** | Private (`DATABASE_URL`) | `plan: free` (`256 MB RAM`, `1 GB` disk, **expires 30 days after creation**, no backups) |
| **`osrm-routed` (MLD v5.27.1)** | **Private loopback only** (`127.0.0.1:5000`) | Inside container; `OSRM_THREADS=1`; never exposed publicly |
| **React SPA & `/api`** | **Same origin** | WhiteNoise serves `/static/` and `frontend/dist/assets/*`; Django serves `index.html` for SPA routes and `/api/*` natively (zero CORS changes) |
| **Gunicorn** | Container `0.0.0.0:$PORT` | `GUNICORN_WORKERS=1`, `GUNICORN_THREADS=4`, `--timeout 120` |

**Measured local RAM budget (before deploy):**
- `osrm-routed` peak under 24 full-geometry Mumbai routes: **`~96.8 MiB`** (cgroup peak)
- Single Django + DRF + `matching` process: **`55.36 MiB`** RSS (`~90–130 MiB` est. with Gunicorn)
- Expected combined steady state: **`~200–245 MiB`** inside Render's `512 MB` limit. Verify actual peak RAM in Render Metrics after first deploy.

**Process supervision (`docker/entrypoint.sh`):**
1. Fails fast if `Bombay.osrm.mldgr`, `DJANGO_SECRET_KEY`, or `DATABASE_URL` is missing when `DJANGO_DEBUG=false`.
2. Starts `osrm-routed` bound to `127.0.0.1:5000` and waits (up to `60 s`) until `/nearest` responds.
3. Runs `manage.py migrate --noinput` and (when `AUTO_SEED_DEMO=true`) idempotent `manage.py seed_demo`.
4. Starts Gunicorn, traps `SIGTERM`/`SIGINT` to stop both cleanly, and exits non-zero if either child dies so Render restarts the container.

---

## 2. Exact Render Environment Variables

| Variable | Source / Value | Required | Purpose |
|---|---|---|---|
| `DATABASE_URL` | Linked from `nirnay-db` (`connectionString`) | Yes | PostgreSQL connection (parsed in `settings.py`; keeps `POSTGRES_*` working locally) |
| `DJANGO_DEBUG` | `"false"` | Yes | Disables debug mode and disables the local demo-password fallback |
| `DJANGO_SECRET_KEY` | Auto-generated (`generateValue: true`) | Yes | Cryptographic signing key |
| `DEMO_USER_PASSWORD` | Set manually in Render Dashboard (`sync: false`) | Yes | Shared public demo password for `dispatcher`, `crew`, `hospital_H01`, `hospital_H02` only |
| `ADMIN_USER_PASSWORD` | Set manually in Render Dashboard (`sync: false`) | Yes | Private password (≥ 12 chars, ≠ `DEMO_USER_PASSWORD`) for `admin`; startup fails fast if missing/invalid |
| `OSRM_DATA_URL` | Public GitHub Release asset URL (`sync: false`) | Yes | Build arg downloaded during Docker Stage 2 |
| `OSRM_DATA_SHA256` | Exact 64-char SHA-256 hex digest (`sync: false`) | Yes | Verified with `sha256sum -c` before extracting; build fails on mismatch |
| `OSRM_BASE_URL` | `http://127.0.0.1:5000` | Yes | Private loopback routing endpoint |
| `OSRM_THREADS` | `"1"` | Optional | Keeps OSRM memory/CPU gentle on `0.1 CPU` |
| `GUNICORN_WORKERS` | `"1"` | Optional | Keeps combined RAM safely under `512 MB` |
| `GUNICORN_THREADS` | `"4"` | Optional | Handles concurrent `2.5 s` REST polls without extra worker RAM |
| `AUTO_SEED_DEMO` | `"true"` | Optional | Runs idempotent `seed_demo` on boot (set `"false"` after initial seed if desired) |
| `DJANGO_ALLOWED_HOSTS` | Optional override (auto-includes `RENDER_EXTERNAL_HOSTNAME`) | No | Comma-separated host allowlist |
| `CSRF_TRUSTED_ORIGINS` | Optional override (auto-includes `RENDER_EXTERNAL_URL`) | No | Comma-separated HTTPS origin allowlist |

*Render passes service environment variables to Docker builds as build args (`ARG`). Do not share the `admin` account credentials in a public presentation.*

---

## 3. Step-by-Step Deployment Checklist

### Step A — Package & upload the runtime OSRM archive (outside Git)

Run the packager script (bundles only the `131.96 MB` `Bombay.osrm.*` runtime files — excludes raw `.pbf`, `.poly`, and `CHECKSUM.txt`):

```powershell
# Windows (PowerShell)
.\scripts\package_osrm.ps1
```

```bash
# macOS / Linux (bash)
bash scripts/package_osrm.sh
```

Note the printed **`OSRM_DATA_SHA256`** and upload `bombay-osrm-v5.27.1-mld.tar.gz` as a **GitHub Release asset** on your repository (free, well under GitHub's 2 GB per-asset limit, zero Git history bloat). Copy the asset's direct download URL.

### Step B — Deploy Blueprint on Render (Free Tier)

1. Push the reviewed deployment files to `main` (only after reviewing them!).
2. In Render Dashboard → **New → Blueprint** → connect `jiyathakur-30/nirnay`.
3. Render reads `render.yaml` (`plan: free` for both `nirnay` and `nirnay-db` — **no card required**).
4. Fill the 3 prompted secret/config values:
   - `DEMO_USER_PASSWORD` (strong demo password you choose)
   - `OSRM_DATA_URL` (GitHub Release asset URL)
   - `OSRM_DATA_SHA256` (exact SHA-256 printed in Step A)
5. Trigger deploy and wait for `/healthz/` to return `200 {"status": "ok"}`.

### Step C — Verify after first deploy

1. Open `https://<your-service>.onrender.com/healthz/` → `{"status": "ok"}`.
2. Open `https://<your-service>.onrender.com/` → Sign-In screen loads cleanly with `SIMULATED DATA` notice.
3. Log in as `dispatcher`, create a Dadar case (`19.0176, 72.8428`), rank hospitals → confirm `H01` Plan A, `H02` Plan B, `H03`/`H05` excluded, and OSRM route geometry renders.
4. Refresh a sub-route (e.g., `/dashboard`) → confirms SPA `index.html` fallback returns `200`.
5. Check `https://<your-service>.onrender.com/api/nonexistent/` → returns `404` (not `index.html`).
6. Confirm Render Metrics show memory comfortably below `512 MB`.

---

## 4. Presentation-Day Checklist & Limitations

- **15-minute idle sleep:** Open the deployed URL **5 minutes before your turn**. Cold start takes **`~1–1.5 min`** on `0.1 CPU`. Once signed in, the `2.5 s` REST polling keeps the service awake during your demo.
- **30-day PostgreSQL expiry:** Free Render Postgres expires 30 days after creation (+14-day grace period, no backups). Recreate `nirnay-db` if needed after day 30; `entrypoint.sh` automatically runs `migrate` and `seed_demo`.
- **Ephemeral disk:** Anything written to container disk disappears on sleep/restart. Persistent state lives in Postgres; `Bombay.osrm.*` is baked into the Docker image and survives restarts.
- **Zero-cost local backup (still self-hosted OSRM):** If Render experiences a slow cold start or build issue during presentation day, expose your local Docker stack via `cloudflared tunnel --url http://127.0.0.1:5173` (₹0, no card). Never swap in the public `router.project-osrm.org` server.

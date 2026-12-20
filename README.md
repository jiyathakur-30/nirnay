# NIRNAY — Golden-Hour Ambulance Routing & Hospital Pre-Alert (Mumbai MVP)

Screenshots: [docs/screenshots/](docs/screenshots/)

> *“Nearest nahi, ready hospital.”*

NIRNAY is a dispatcher-centred ambulance destination decision-support hackathon prototype for Mumbai (**12 manually verified hospitals**). It separates static clinical capabilities from dynamic operational readiness, uses a self-hosted OSRM road graph for static ETA estimates, keeps Plan A/B selection explainable and human-controlled, and preserves an application-level append-only audit trail.

---

## Data & Safety Notice

- **Hospital names & locations:** manually verified from OpenStreetMap and cross-checked with Wikipedia/Wikidata on `2026-12-20` ([data_sources.md](docs/data_sources.md), [data/hospitals.json](data/hospitals.json)).
- **Road network & ETAs:** computed by a self-hosted OSRM instance (`v5.27.1`, MLD) over a BBBike `Bombay` OpenStreetMap extract. **Attribution:** `© OpenStreetMap contributors` ([ODbL](https://www.openstreetmap.org/copyright)). These are static free-flow estimates — **no live traffic**, weather, or waterlogging feeds.
- **Capabilities, readiness, priors, responses, cases, vitals & ambulance movement:** strictly **`SIMULATED`** for hackathon demonstration.
- **Not a clinically validated medical system.** No AI/ML predictions, no live GPS, no automatic Plan B contact or destination switching, and no claim of DPDP compliance or production readiness. The dispatcher retains final destination authority; crew clinical judgement is never blocked.

---

## How ranking works

First, NIRNAY filters out hospitals that lack required static capabilities (or have a fresh report explicitly marking a required resource unavailable); stale or missing readiness never silently excludes a hospital. Next, each eligible hospital is scored by expected time: static road ETA plus a refusal penalty weighted by how unlikely the hospital is to accept. That acceptance score blends the hospital's reported readiness (discounted as it ages) with its simulated historical acceptance prior. All parameters and prototype assumptions are documented in [docs/phase0_decisions.md](docs/phase0_decisions.md).

---

## Architecture & Technology Stack

See [docs/architecture.md](docs/architecture.md) for the full Mermaid component diagram and layer boundaries.

| Layer | Stack | Role |
|---|---|---|
| **Frontend** | React 18 + Vite + Leaflet (`frontend/`) | Dispatcher console, hospital inbox/readiness portal, crew heavy-bleeding view; **`2.5 s` REST polling** (no WebSockets) |
| **Backend API** | Django 5.2 + DRF (`backend/`) | Token auth, object-level RBAC, idempotency keys, lazy `60 s` pre-alert expiry (`NO_REPLY`), append-only audit log, feedback flags, advisory soft-hold |
| **Decision Core** | Pure Python stdlib (`matching/`) | Deterministic capability filter, freshness decay, weakest-link `p_reported`, Laplace `p_prior`, `E[T]`, Plan A/B, soft corridor preference, 3-min switch margin, `heavy_bleeding` ICU rule |
| **Database** | PostgreSQL 16 (`127.0.0.1:5434`, plain `lat`/`lon`, **no PostGIS**) | Persistent workflow records, readiness history, snapshots, audit events |
| **Routing** | Self-hosted OSRM `v5.27.1` MLD (`127.0.0.1:5000`) | Mumbai road ETA & route geometry; outage returns explicit `503 OSRM_UNAVAILABLE` |
| **Evaluation** | Django-free harness (`sim/`) | Reproducible comparison of B1–B3 vs NIRNAY across 40 seeded scenarios & 480 cached OSRM routes |

No PostGIS, Celery, Redis, or WebSockets are used.

---

## Quick start

Prerequisites: **Python 3.12**, **Node 20+**, **Docker** (with Compose v2). Build the OSRM dataset once first — see [Build OSRM data](#build-osrm-data).

**macOS / Linux (bash)**

```bash
git clone https://github.com/jiyathakur-30/nirnay.git && cd nirnay
cp .env.example .env
python3.12 -m venv .venv && source .venv/bin/activate
pip install -r backend/requirements.txt
bash scripts/build_osrm.sh
docker compose up -d
python backend/manage.py migrate
python backend/manage.py seed_demo
python backend/manage.py runserver 127.0.0.1:8000                # Terminal 1
cd frontend && npm install && npm run dev -- --host 127.0.0.1 --port 5173   # Terminal 2
```

**Windows (PowerShell)**

```powershell
git clone https://github.com/jiyathakur-30/nirnay.git; Set-Location nirnay
Copy-Item .env.example .env
py -3.12 -m venv .venv; .venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt
.\scripts\build_osrm.ps1
docker compose up -d
python backend\manage.py migrate
python backend\manage.py seed_demo
python backend\manage.py runserver 127.0.0.1:8000                # Terminal 1
Set-Location frontend; npm install; npm run dev -- --host 127.0.0.1 --port 5173   # Terminal 2
```

See [Build OSRM data](#build-osrm-data) and [Prerequisites & Local Setup](#prerequisites--local-setup) below for environment variables and reset commands.

---

## Prerequisites & Local Setup

- **Python 3.12** (with virtual environment `.venv/` in the repository root)
- **Node.js 20+** and `npm`
- **Docker** (Desktop or Engine) with Compose v2 (preprocessed OSRM files live under gitignored `data/osrm/`)

### 1. Environment variables

Copy `.env.example` to `.env` (gitignored) and set a local PostgreSQL password:

```env
POSTGRES_DB=nirnay
POSTGRES_USER=nirnay
POSTGRES_PASSWORD=change_me_local_dev_only
POSTGRES_HOST=127.0.0.1
POSTGRES_PORT=5434
OSRM_BASE_URL=http://127.0.0.1:5000
```

Optional local/configurable variables (defaults shown from [backend/config/settings.py](backend/config/settings.py)):
- `DJANGO_SECRET_KEY` (override outside local dev)
- `DJANGO_DEBUG` (defaults to `false`; set explicitly to `true` in local `.env` only)
- `DEMO_USER_PASSWORD` (required when `DJANGO_DEBUG` is not `true`; local-only fallback `nirnay-local-demo-only` applies only when `DJANGO_DEBUG=true`)
- `OSRM_TIMEOUT_SECONDS` (default `5.0`)
- `CAPACITY_FLAG_THRESHOLD` (default `2`), `CAPACITY_FLAG_WINDOW_MINUTES` (default `30`), `SOFT_HOLD_ADVISORY_THRESHOLD` (default `1`)

### Build OSRM data

Because preprocessed OSRM files (`data/osrm/`, `~157.5 MB`) are gitignored, build them once from a fresh clone using Docker (`ghcr.io/project-osrm/osrm-backend:v5.27.1`, MLD). Both scripts download `Bombay.osm.pbf` from BBBike, verify its documented MD5 (`0647ff75a526df9df6371e6719f3a739`), and run `osrm-extract`, `osrm-partition`, and `osrm-customize`:

```bash
# macOS / Linux (bash) — untested on macOS/Linux; only build_osrm.ps1 was verified end to end
bash scripts/build_osrm.sh
```

```powershell
# Windows (PowerShell)
.\scripts\build_osrm.ps1
```

*Verified from an empty `data/osrm/` directory on Windows (`~50 s` total including download and MLD build). If BBBike refreshes its weekly extract and the MD5 changes, check `CHECKSUM.txt` and [docs/data_sources.md](docs/data_sources.md) before updating the checksum.*

### 2. Full setup & run commands

#### macOS / Linux (bash)

```bash
# Python environment (covers backend, matching, sim, and pytest)
python3.12 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt

# Environment file & isolated infrastructure (Postgres 16 on 5434, OSRM on 5000)
cp .env.example .env   # then edit POSTGRES_PASSWORD if desired
docker compose up -d

# Database migrations & seed (seed_demo is idempotent)
python backend/manage.py migrate
python backend/manage.py seed_demo

# Optional: reset ONLY NIRNAY demo workflow records and re-seed
python backend/manage.py reset_demo --confirm-reset-demo

# Terminal 1 — Django REST API (http://127.0.0.1:8000)
python backend/manage.py runserver 127.0.0.1:8000

# Terminal 2 — React + Vite UI (http://127.0.0.1:5173, proxies /api -> 8000)
cd frontend
npm install
npm run dev -- --host 127.0.0.1 --port 5173
```

#### Windows (PowerShell)

```powershell
# Python environment (covers backend, matching, sim, and pytest)
py -3.12 -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt

# Environment file & isolated infrastructure (Postgres 16 on 5434, OSRM on 5000)
Copy-Item .env.example .env   # then edit POSTGRES_PASSWORD if desired
docker compose up -d

# Database migrations & seed (seed_demo is idempotent)
python backend\manage.py migrate
python backend\manage.py seed_demo

# Optional: reset ONLY NIRNAY demo workflow records and re-seed
python backend\manage.py reset_demo --confirm-reset-demo

# Terminal 1 — Django REST API (http://127.0.0.1:8000)
python backend\manage.py runserver 127.0.0.1:8000

# Terminal 2 — React + Vite UI (http://127.0.0.1:5173, proxies /api -> 8000)
Set-Location frontend
npm install
npm run dev -- --host 127.0.0.1 --port 5173
```

NIRNAY binds PostgreSQL to `127.0.0.1:5434` and OSRM to `127.0.0.1:5000` to avoid conflicts with other local services. See [docs/demo_runbook.md](docs/demo_runbook.md) for the exact list of tables cleared and restored by `reset_demo`.

---

## Demo Access (Public Judge Login)

All four public demo accounts are **non-admin** (`is_staff=False`, `is_superuser=False`) with role-scoped access to **`SIMULATED`** data only.

- **Shared public demo password:** `NirnayDemo!2026` *(dedicated public demo credential — not a secret)*

| Username | Role | Dashboard & Scope |
|---|---|---|
| `dispatcher` | `DISPATCHER` | All cases, ranking, Plan A confirm, Plan B approval, simulated ambulance movement, alerts |
| `crew` | `CREW` | Assigned `AMB-01` — manual heavy-bleeding & clinical diversion events |
| `hospital_H01` | `HOSPITAL` | **KEM Hospital (`H01`) only** — own pre-alert inbox & readiness self-update |
| `hospital_H02` | `HOSPITAL` | **Sion Hospital (`H02`) only** — own pre-alert inbox & readiness self-update |

*Security note:* `admin` uses a separate private password (`ADMIN_USER_PASSWORD`, never published). Hospital accounts `hospital_H03`–`hospital_H12` are excluded from public login and cannot authenticate with the public demo password.

### Local Setup Note

Local demo password = the `DEMO_USER_PASSWORD` value in your `.env` (copied from `.env.example`). Copy `.env.example` to `.env`: `seed_demo` creates all 15 accounts using `DEMO_USER_PASSWORD`. With `DJANGO_DEBUG=true` and no `DEMO_USER_PASSWORD` set, the local-only fallback (`nirnay-local-demo-only`) is used. To enforce the public judge lockdown on a deployed database, set both `DEMO_USER_PASSWORD` and a private `ADMIN_USER_PASSWORD` and run `python backend/manage.py configure_demo_access` (automatically executed by `docker/entrypoint.sh` when `ADMIN_USER_PASSWORD` is set).

---

## API Overview (`/api/`)

All endpoints except `auth/login/` require `Authorization: Token <token>` (or session auth) and enforce role + object-level permissions.

| Group | Key Endpoints |
|---|---|
| **Auth** | `POST auth/login/` · `POST auth/logout/` · `GET auth/me/` |
| **Config & Reference** | `GET config/version/` · `GET hospitals/` · `GET hospitals/<code>/` · `GET ambulances/` |
| **Cases & Ranking** | `POST cases/` · `GET cases/<case_id>/` · `POST cases/<case_id>/rank/` · `GET cases/<case_id>/ranked-hospitals/` · `GET cases/<case_id>/audit/` |
| **Pre-Alerts & Fallback** | `POST cases/<case_id>/confirm-plan-a/` · `GET cases/<case_id>/pre-alerts/` · `POST pre-alerts/<id>/respond/` · `GET cases/<case_id>/fallback/` · `POST cases/<case_id>/fallback/prepare/` · `POST fallback/<id>/decide/` · `GET dispatch/alerts/` |
| **Crew & Movement** | `GET crew/active-case/` · `GET/POST cases/<case_id>/crew-events/` · `POST cases/<case_id>/material-update/` · `GET cases/<case_id>/ambulance/` · `POST cases/<case_id>/ambulance/advance/` |
| **Hospital Portal & Flags** | `GET hospital/inbox/` · `GET/POST hospital/readiness/` · `GET dispatch/readiness-overview/` · `GET hospitals/<code>/feedback-flags/` · `POST feedback-flags/<id>/resolve/` · `GET hospitals/<code>/reliability/` |

---

## Demo Workflow & Screenshots

Follow the complete 10-step script in [docs/demo_runbook.md](docs/demo_runbook.md) (login & intake, ranking & exclusions, Plan A accept, capacity decline & approved Plan B fallback, crew heavy-bleeding event with `Unknown` vitals, event re-ranking, simulated ambulance movement, hospital readiness self-update, `VERIFY_GREEN_CAPACITY` flag & advisory soft-hold, audit timeline & evaluation report).

Actual UI screenshots captured from `http://127.0.0.1:5173` (`1440×900`, real backend + Postgres + OSRM):

| Screen | Capture |
|---|---|
| Sign-In (`SIMULATED DATA` notice) | ![Login screen](docs/screenshots/01_login.png) |
| Dispatcher Console — Ranked Map, Plan A/B & Exclusions | ![Dispatcher ranked view](docs/screenshots/02_dispatcher_ranked.png) |
| Dispatcher Console — Active Plan A Pre-Alert & Simulated `AMB-01` Controls | ![Active pre-alert view](docs/screenshots/03_dispatcher_prealert_active.png) |
| Hospital Portal (`hospital_H01`) — Own Inbox & Readiness Self-Update | ![Hospital portal](docs/screenshots/04_hospital_inbox_readiness.png) |
| Crew View (`AMB-01`) — Manual Heavy-Bleeding Event (`Unknown`-safe vitals) | ![Crew view](docs/screenshots/05_crew_heavy_bleeding.png) |

---

## Evaluation Summary (`SIMULATED`, Phase 7)

Full report: [sim/results/evaluation_report.md](sim/results/evaluation_report.md) (`seed = 20261220`, **40 seeded Mumbai scenarios**, `12` heavy-bleeding escalations, `default_v1` `a1b53280a886`, penalty `8.0 min`, 480 cached real OSRM routes).

| Method | Median (min) | P90 (min) | Non-capable 1st dispatch | Redirects / case | Top-1 stability (`±30%` ETA) |
|---|---:|---:|---:|---:|---:|
| **B1** (road distance) | 22.16 | 75.10 | 25.0% | 2.450 | 100.0% |
| **B2** (OSRM ETA) | 21.99 | 75.10 | 25.0% | 2.375 | 75.0% |
| **B3** (capable ETA-only) | 19.37 | 68.41 | 5.0% | 2.000 | 75.0% |
| **NIRNAY** (`default_v1`) | **15.02** | **60.41** | **2.5%** | **1.625** | **82.5%** |

*B1 top-1 stability is 100% by construction (deterministic road-distance ranking).*

Head-to-head vs **B3**: `12` wins, `23` ties, **`5` losses** (`S14 +8.00 m`, `S27 +8.00 m`, `S28 +8.00 m`, `S18 +1.75 m`, `S09 +0.57 m`).
*Disclosure:* 40 synthetic scenarios illustrate prototype behavior and failure modes — **not** statistically conclusive, and **not** a claim of real-world time savings or mortality reduction.

---

## Test Summary (Latest Verified Run)

- `pytest matching/tests sim/tests -v` → **`32 passed`** (`1.14 s`)
- `manage.py check` & `manage.py makemigrations --check --dry-run` → **`0 issues / No changes detected`**
- `manage.py test dispatch -v 2` → **`27 tests passed`** (`128.46 s`; `25` Phases 2–8 + `2` Phase 9 `reset_demo` tests)
- `frontend`: `npm run build` → **succeeded** (`3.10 s`)
- `python -m sim.evaluate` (`seed = 20261220`) → **byte-for-byte identical** to [sim/results/evaluation_report.md](sim/results/evaluation_report.md)
- Local `.env` login check (`DJANGO_DEBUG=true`) → **`15/15` demo accounts logged in**; `DJANGO_DEBUG` defaults to `False` when unset
- End-to-end live verification (`DEMO1` & `DEMO2`, real Postgres + real OSRM, prior run) → **both runs passed identically** (`Plan A H01`, `Plan B H02`, excluded `H03`/`H05`, `H04` stale kept eligible, `VERIFY_GREEN_CAPACITY` flag, `NO_REPLY` timeout isolation, `Unknown` vitals, `503` OSRM outage error)

See [docs/spec_acceptance_checklist.md](docs/spec_acceptance_checklist.md) for the complete Spec §19 matrix.

---

## Data Provenance & Attribution

- Map tiles & road network: `© OpenStreetMap contributors` ([ODbL](https://www.openstreetmap.org/copyright)).
- OSM extract: BBBike `Bombay.osm.pbf` (`26,776,086` bytes, MD5 `0647ff75a526df9df6371e6719f3a739`, downloaded `2026-12-20`, OSM timestamp `2026-12-19T00:00:00Z`).
- 12 verified Mumbai hospitals: 12/12 inside `Bombay.poly`, 12/12 snapped in OSRM (`max 113.14 m` at `H01` KEM). Notable corrections (`H09` OSM name mismatch, `H10` building polygon vs blood bank) are documented in [docs/data_sources.md](docs/data_sources.md).

---

## Limitations & Future Scope

- **No real-time feeds:** No live traffic, weather/monsoon waterlogging, live GPS, or hospital HIS/bed-management integration.
- **Illustrative evaluation only:** The reported evaluation gain depends on the assumed 8-minute refusal penalty and the 40 seeded scenarios, so results are illustrative only (including the 5 losses against B3).
- **Desktop-first UI:** Desktop-first layout (`1440×900` screenshots); mobile layout has not been verified.
- **Uncalibrated parameters:** All weights, decay constants, penalty (`8 min`), switch margin (`3 min`), readiness mappings, and `heavy_bleeding` escalation rules in [config/default_v1.json](config/default_v1.json) are configurable prototype assumptions ([docs/phase0_decisions.md](docs/phase0_decisions.md)).
- **Pre-pilot governance gates:** Real patient data ingestion requires configurable retention, legal/DPDP review, TLS/production secret management, hospital MOUs, clinical governance, and empirical calibration on historical dispatch records.
- **Future scope (P2):** Additional deterioration scenarios, multi-corridor calibration with empirical Mumbai travel times, external push notifications, and clinician-reviewed capability profiles.

---

## Repository Layout

- `matching/` — Pure-Python deterministic hospital matching engine & unit tests
- `backend/` — Django + DRF API, models, migrations, `seed_demo`, `reset_demo`, & tests
- `frontend/` — React + Vite + Leaflet UI (`dispatcher`, `hospital`, `crew`)
- `sim/` — Independent Phase 7 simulation harness, cached OSRM ETAs & reports
- `config/` — Versioned matching config (`default_v1.json`)
- `data/` — Verified 12-hospital dataset (`data/osrm/` is gitignored)
- `docs/` — Architecture, decision sheet, data provenance, runbook, checklist & screenshots

---

## License

MIT. Map data and road network are © OpenStreetMap contributors under ODbL and are not covered by this license.

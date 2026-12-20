# NIRNAY — Demo Runbook & Reset Guide

> **Safety reminder:** All operational data (capabilities, readiness reports, priors, pre-alert responses, cases, vitals, ambulance movement) is **SIMULATED**. Road ETAs are static free-flow OSM estimates (**no live traffic**, **no live GPS**). Do not enter real patient information.

## 1. Local Demo Accounts & Credential Setup

Demo users are created by `seed_demo` / `reset_demo` with roles enforced server-side:

| Username | Role | Scope | Purpose in Demo |
|---|---|---|---|
| `dispatcher` | `DISPATCHER` | All demo hospitals/cases | Intake, ranking, Plan A confirm, Plan B fallback decision, ambulance advance, alerts |
| `hospital_H01` .. `hospital_H12` | `HOSPITAL` | **Own hospital only** | Pre-alert inbox (`Accept` / `Decline – Capacity` / `Decline – Capability`), readiness self-update |
| `crew` | `CREW` | Assigned `AMB-01` | Structured `HEAVY_BLEEDING` event submission with `Unknown`-safe vitals |
| `admin` | `ADMIN` | All demo records | Audit timeline inspection and Django admin |

**Password configuration (local-only, never committed to Git):**
- Optional: set `DEMO_USER_PASSWORD` in your local `.env` (or shell environment) before running `seed_demo`.
- Required when `DJANGO_DEBUG=false`.
- When `DJANGO_DEBUG=true` and `DEMO_USER_PASSWORD` is unset, `seed_demo` uses the local-only default: `nirnay-local-demo-only`.
- Note: `seed_demo` preserves existing password hashes on re-runs; it only sets the password when creating a new user.

## 2. Clean Start & Repeatable Reset

Start isolated infrastructure (`nirnay_postgres` on `127.0.0.1:5434`, `nirnay_osrm` on `127.0.0.1:5000`):

```powershell
Set-Location D:\nirnay
docker compose up -d
```

Reset **only** NIRNAY demo workflow records and restore the exact clean baseline:

```powershell
Set-Location D:\nirnay\backend
& D:\nirnay\.venv\Scripts\python.exe manage.py migrate
& D:\nirnay\.venv\Scripts\python.exe manage.py reset_demo --confirm-reset-demo
```

**What `reset_demo --confirm-reset-demo` changes (and does NOT change):**
- **Deletes** rows inside a single transaction from: `FallbackProposal`, `CrewEvent`, `HospitalReliabilityOutcome`, `ReadinessFeedbackFlag`, `PreAlert`, `DispatchDecision`, `DispatchCandidate`, `AuditEvent` (via QuerySet delete inside the guarded command; instance-level `AuditEvent.delete()` still raises `PermissionError`), `RankingSnapshot`, `EmergencyCase`, `ReadinessReport`.
- **Resets** all demo `Ambulance` rows (`AMB-01`, `AMB-02`, `AMB-03`) to `IDLE` with empty `route_geometry`, `route_progress_index = 0`, `route_progress_pct = 0.0`, `route_destination = None`.
- **Restores** via `seed_demo`: active `ConfigVersion` (`default_v1`), 12 verified hospitals from `data/hospitals.json`, 60 simulated capabilities (`H05` missing `trauma_surgery`, `H12` missing `icu`), 11 simulated readiness reports (`H10` omitted for `UNVERIFIED`, `H03` fresh `Unavailable`, `H04` stale `Unavailable`, `H09` `240 min` old `UNVERIFIED`), simulated priors (`H10` cold start `0/0`), 3 ambulances, RBAC users/tokens, and 1 `DEMO_DATA_SEEDED` audit event.
- **Never** drops tables/databases, never deletes `auth_user` rows or passwords, and never touches unrelated Docker projects or databases.
- Calling `reset_demo` without `--confirm-reset-demo` aborts immediately with `CommandError`.

Start the backend and frontend (two separate terminals):

```powershell
# Terminal 1 — Django API (127.0.0.1:8000)
Set-Location D:\nirnay\backend
& D:\nirnay\.venv\Scripts\python.exe manage.py runserver 127.0.0.1:8000

# Terminal 2 — Vite React UI (127.0.0.1:5173, proxies /api -> 127.0.0.1:8000)
Set-Location D:\nirnay\frontend
npm run dev -- --host 127.0.0.1 --port 5173
```

Open `http://127.0.0.1:5173`.

## 3. End-to-End 10-Step Demo Script

| # | Step | Role / Screen | Action | Expected Result |
|---|---|---|---|---|
| **1** | Dispatcher login & intake | `dispatcher` / Intake Form | Log in; keep or enter Dadar pickup (`19.0176, 72.8428`), condition `Trauma`, age band `18–39`, ambulance `AMB-01`. Click **Find Hospitals**. | Case created (`SIMULATED` label visible). No patient PII requested. |
| **2** | Ranking, Plan A/B & exclusions | `dispatcher` / Map & Ranking | Inspect ranked list, gold OSRM route line, `Why this hospital?` panel, and excluded hospitals. | Plan A: **`H01` KEM** (`ETA ~3.02 min`, `E[T] ~3.81 min`). Plan B: **`H02` Sion** (`E[T] ~7.31 min`). **`H03`** excluded (fresh `Unavailable` specialist); **`H05`** excluded (simulated missing `trauma_surgery`). Stale **`H04`** stays eligible with warning. |
| **3** | Plan A pre-alert & accept | `dispatcher` → `hospital_H01` | Dispatcher clicks **Confirm Plan A**. Switch to `hospital_H01`, open inbox, click **Accept**. | Exactly one minimal-payload pre-alert created. Only `hospital_H01` sees it. `H01` `prior_successes` increments by 1. Ambulance remains unblocked. |
| **4** | Capacity decline & Plan B fallback | `dispatcher` → `hospital_H01` → `dispatcher` | Create a second case at Dadar (`AMB-02`), rank, confirm Plan A (`H01`). As `hospital_H01`, select **Decline – Capacity**. Return to `dispatcher`. | Plan B (`H02`) is **proposed**, NOT contacted yet. Dispatcher explicitly clicks **Approve** with a reason → old Plan A pre-alert marked `superseded`, `H02` receives new pre-alert, active destination updates to `H02`. |
| **5** | Heavy-bleeding crew event | `crew` / Crew View | Log in as `crew` (`AMB-01`). Select **Heavy Bleeding**, enter `SBP = 84`, leave `HR`, `SpO₂`, `AVPU` blank, set bleeding control `Not Controlled`, tourniquet `Yes`. Submit. | Missing vitals stay **`Unknown`** (never fabricated). Duplicate submit with same idempotency key returns existing event. |
| **6** | Event-triggered re-ranking & approval | `dispatcher` | Refresh/watch `2.5 s` poll on Case 1. | Escalation profile adds required static capability `icu` (`H12` becomes excluded). If current Plan A stays eligible, 3-min switch margin applies; if ineligible, dispatcher is prompted immediately. No auto-switch. |
| **7** | Simulated ambulance movement | `dispatcher` / Map & Movement | Click **Advance Ambulance** on Case 1 (`step_fraction = 0.25`). | Ambulance marker advances along real OSRM geometry (`~24.7%` per step), clearly labelled **`SIMULATED`**. |
| **8** | Hospital readiness self-update | `hospital_H09` → `dispatcher` | Log in as `hospital_H09` (seeded `240 min` old `UNVERIFIED`). Submit `ICU = Green`, `Specialist = Available`. Check dispatcher overview. | `updated_by = hospital_H09`, fresh `reported_at`, previous report retained in history, freshness flips **`UNVERIFIED` → `LIVE`**. |
| **9** | Feedback flags & advisory soft-hold | `hospital_H01` → `dispatcher` | Create a third case at Dadar, confirm `H01` (currently `Green`), decline capacity a **2nd time within 30 min**. View dispatcher readiness overview. | **`VERIFY_GREEN_CAPACITY`** flag appears (`2` declines while reported `Green`). `Decline – Capability` raises `REVIEW_CAPABILITY_PROFILE`; `No Reply` timeout never increments prior failures or flags. Active concurrent case shows advisory soft-hold without downgrading own suitability. |
| **10** | Audit timeline & evaluation report | `admin` / Terminal | Open `/api/cases/<case_id>/audit/` (or Console audit view) and open `sim/results/evaluation_report.md`. | Complete chronological append-only event chain. Evaluation report shows **SIMULATED** 40-scenario comparison (`B1`–`B3` vs `NIRNAY`, incl. 5 losses vs `B3`). |

*Optional timeout demo:* Pre-alerts default to `60 s` (`pre_alert_timeout_sec`). Leave a pending pre-alert unanswered for 60 seconds and let the `2.5 s` poll hit `/api/cases/<id>/` or `/api/hospital/inbox/`; it lazily transitions to **`NO_REPLY`** without incrementing capacity decline counts or blocking the ambulance.

## 4. Verification & Evaluation Commands

```powershell
# Pure-Python matching + Phase 7 simulation tests (32 tests)
Set-Location D:\nirnay
& D:\nirnay\.venv\Scripts\python.exe -m pytest matching/tests sim/tests -v

# Backend Django check, migrations check, and full API/RBAC/workflow tests (27 tests)
Set-Location D:\nirnay\backend
& D:\nirnay\.venv\Scripts\python.exe manage.py check
& D:\nirnay\.venv\Scripts\python.exe manage.py makemigrations --check --dry-run
& D:\nirnay\.venv\Scripts\python.exe manage.py test dispatch -v 2

# Frontend production build
Set-Location D:\nirnay\frontend
npm run build

# Reproduce Phase 7 simulation evaluation report (seed 20261220, cached OSRM)
Set-Location D:\nirnay
& D:\nirnay\.venv\Scripts\python.exe -m sim.evaluate
```

## 5. Known Limitations & Troubleshooting

- **`OSRM_UNAVAILABLE (503)` when ranking:** Confirm `nirnay_osrm` is running (`docker compose ps`) and responds on `http://127.0.0.1:5000/nearest/v1/driving/72.8428,19.0176`. NIRNAY intentionally refuses to fabricate straight-line ETAs when OSRM is down.
- **PostgreSQL connection refused on `127.0.0.1:5434`:** Run `docker compose up -d db` and verify `.env` `POSTGRES_PASSWORD` matches the container. (NIRNAY uses port `5434` specifically to stay isolated from any default `5432` Postgres instance.)
- **Map tiles look blank:** Leaflet pulls OpenStreetMap base tiles from the internet (`tile.openstreetmap.org`). Hospital markers and OSRM route geometry still render even if tiles are slow or offline.
- **Login fails with `401`:** Verify `DEMO_USER_PASSWORD` matches what was set when the user was first created (`seed_demo` preserves existing passwords). In local dev with `DEBUG=true`, default is `nirnay-local-demo-only`.
- **No `celery` / `redis` / WebSockets:** All updates use `2.5 s` REST polling while relevant screens are active.
- **Pre-alert timeout only fires on poll/read:** Because there is no background broker, lazy expiry runs on every relevant API read (`cases/<id>`, `pre-alerts`, `inbox`, `alerts`, `fallback`, `audit`).
- **Pre-pilot governance gates:** Real patient data, live hospital feeds, DPDP legal review, retention policies, TLS/production secrets, and clinical validation are **not** part of this hackathon MVP.

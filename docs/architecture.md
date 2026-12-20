# NIRNAY — System Architecture

> **Prototype scope:** Dispatcher-centred decision-support prototype for Mumbai (`12` verified hospitals). Operational data, readiness reports, acceptance priors, responses, cases, and ambulance movement are **SIMULATED**. Static free-flow road estimates come from a self-hosted OSRM instance (`© OpenStreetMap contributors`, no live traffic).

## Component Architecture

```mermaid
flowchart LR
    subgraph Client["Browser Client (React 18 + Vite + Leaflet)"]
        DISP["Dispatcher Console\n(map, intake, ranking, Plan A/B,\nfallback approval, alerts, flags)"]
        HOSP["Hospital Portal\n(own-hospital inbox, readiness form)"]
        CREW["Crew / Attendant View\n(heavy-bleeding event, vitals/Unknown)"]
    end

    subgraph API["Backend API (Django 5.2 + DRF, 127.0.0.1:8000)"]
        AUTH["Token Auth & Object-Level RBAC\n(DISPATCHER / HOSPITAL / CREW / ADMIN)"]
        SVC["Dispatch & Pre-Alert Services\n(lazy timeout expiry, idempotency,\naudit, feedback flags, soft-hold)"]
        OSRM_C["OSRM Client\n(explicit 503 on outage;\nno straight-line fallback)"]
    end

    subgraph Core["Pure-Python Decision Core (matching/)"]
        MATCH["Deterministic Matcher\n(capability filter, freshness w,\np_reported, Laplace p_prior, E[T],\nPlan A/B + soft corridor pref)"]
        CFG["Versioned Config\n(config/default_v1.json)"]
    end

    subgraph Infra["Local Infrastructure (Docker Compose)"]
        PG[("PostgreSQL 16\n127.0.0.1:5434\nplain lat/lon, no PostGIS")]
        OSRM[("Self-Hosted OSRM v5.27.1 MLD\n127.0.0.1:5000\nBBBike Bombay OSM extract")]
    end

    subgraph Eval["Independent Harness (sim/)"]
        SIM["40 Seeded Scenarios\nB1 / B2 / B3 vs NIRNAY\n(hidden ground truth isolated)"]
        CACHE["Cached OSRM ETAs\n(480 real routes)"]
    end

    DISP -->|"REST + 2.5s polling\n(no WebSockets)"| AUTH
    HOSP -->|"REST + 2.5s polling\n(own hospital only)"| AUTH
    CREW -->|"REST + 2.5s polling"| AUTH
    AUTH --> SVC
    SVC --> PG
    SVC --> OSRM_C
    OSRM_C --> OSRM
    SVC --> MATCH
    CFG --> MATCH
    SIM --> MATCH
    SIM --> CACHE
    CACHE -.->|"generated offline"| OSRM
```

## Key Architectural Decisions & Boundaries

| Layer | Responsibility | Explicit Non-Goals / Boundaries |
|---|---|---|
| **Frontend (`frontend/`)** | Displays server-computed rankings, OSRM route geometry, `SIMULATED` labels, `© OpenStreetMap contributors`, `2.5 s` REST polling on active views. | Never computes hospital ranking client-side; no WebSockets; no secrets hardcoded. |
| **Backend (`backend/`)** | Auth (`TokenAuthentication`), RBAC/object-level isolation, idempotency keys, minimum pre-alert payload, lazy `60 s` timeout expiry (`NO_REPLY`), append-only app-level audit log, `VERIFY_GREEN_CAPACITY` & `REVIEW_CAPABILITY_PROFILE` flags, advisory soft-hold. | No Celery, Redis, WebSockets, PostGIS, or live hospital integrations. |
| **Decision Core (`matching/`)** | Pure stdlib deterministic logic: hard capability filter, freshness decay `w(age)`, weakest-link `p_reported`, Laplace `p_prior`, `p`, `E[T]`, Plan A/B, soft corridor preference, 3-minute switch margin, `heavy_bleeding` ICU escalation rule. | Zero Django, DB, network, random, or wall-clock (`datetime.now()`) calls. |
| **Routing (`nirnay_osrm`)** | Free-flow Mumbai car-profile routes & snapping (`data/osrm/Bombay.osrm`). | Static OSM estimates only; no live traffic, weather, or waterlogging. |
| **Storage (`nirnay_postgres`)** | Persistent cases, snapshots, capabilities, readiness history, pre-alerts, fallback proposals, crew events, reliability outcomes, feedback flags, audit events. | Plain `lat`/`lon` floats; isolated on host port `5434`. |
| **Evaluation (`sim/`)** | Django-free reproducible comparison of B1, B2, B3, and NIRNAY on 40 seeded scenarios with isolated hidden ground truth. | `SIMULATED` outcomes; initial demonstration, not statistically conclusive. |

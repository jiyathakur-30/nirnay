# NIRNAY — Golden-Hour Ambulance Routing & Hospital Pre-Alert (Mumbai MVP)

> *“Nearest nahi, ready hospital.”*

NIRNAY is a dispatcher-centred ambulance destination decision-support hackathon prototype for Mumbai (12 verified hospitals).

## Data & Safety Notice
- **Hospital names & locations:** real only after manual verification with recorded source and date (stored under `data/`).
- **Road network & ETAs:** derived from a self-hosted OSRM instance using a cropped Mumbai OpenStreetMap extract (static network estimates, no live traffic).
- **Capabilities, readiness, acceptance history, responses, cases & ambulance movement:** **SIMULATED** for demonstration purposes.
- **Not a clinically validated medical system.** The dispatcher retains final destination authority; no automatic Plan B contact or destination switching.

## Repository Layout
- `matching/` — Pure Python deterministic matching module (no Django, DB, or wall-clock I/O).
- `backend/` — Django + Django REST Framework API.
- `frontend/` — React + Vite + Leaflet UI.
- `sim/` — Independent evaluation & simulation harness (Phase 7).
- `config/` — Versioned JSON configuration packs.
- `data/` — Verified hospital dataset and helper scripts (`data/osrm/` is gitignored).
- `docs/` — Phase 0 decision sheet and provenance notes.

## Current Phase
**Phase 0 — Foundations and de-risking** (in progress).

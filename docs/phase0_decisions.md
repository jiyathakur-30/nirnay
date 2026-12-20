# NIRNAY Phase 0 Decision Sheet

> **Status:** Approved Phase 0 baseline (`2026-12-20`) · **Config target:** `config/default_v1.json` (to be materialized in Phase 1).
>
> **Important disclaimer (Spec §8.3, §8.6, §16):** All numerical parameters and mappings below are **prototype assumptions for hackathon demonstration**, not clinically validated medical thresholds, calibrated probabilities, or observed Mumbai operating statistics. Heuristic scores (`p_reported`, `p_prior`, `p`, `E[T]`) must never be presented as clinical certainty or real-world survival/acceptance rates.

This sheet reconciles every open item in **Final MVP Specification §21** plus the Roadmap's Phase 0 decisions, separating **Confirmed Specification Requirements** from **Proposed Implementation Assumptions**.

---

## A. Confirmed Specification Requirements (Locked Baseline)

| Area | Locked requirement | Spec reference |
|---|---|---|
| **Architecture & stack** | React + Leaflet + OpenStreetMap tiles · Django + DRF · PostgreSQL (plain `lat`/`lon`, **no PostGIS**) · Self-hosted OSRM (Mumbai extract) · Pure Python `matching` module (no Django, DB, or wall-clock I/O; current time passed in) | §11.1, §11.2 |
| **Live updates / polling** | **REST polling every 2–3 seconds** · **No WebSockets** (confirmed architecture requirement) | §11.2 |
| **Hospital dataset** | 12 manually verified Mumbai hospitals with recorded source and date (`data/hospitals.json`, verified `2026-12-20`, all 12 snapped in OSRM; 6 public / 6 private-or-trust) | §5.1, §14, §21 |
| **Static capability vs. dynamic readiness** | Separate concepts. Missing required **static** capability = hard exclusion with explicit reason. **Stale/missing** dynamic readiness reduces confidence (`w`) and shows warning — **never** silently excludes a hospital. A **fresh** report explicitly marking a required resource `Unavailable` may exclude that hospital for the current case. | §7.2, §8.1 |
| **Readiness representation** | `ICU readiness`: `Green` / `Amber` / `Red` (operational indicator, not a bed count). `Specialist` & other required resources: `Available` / `Unavailable` / `Unknown`. Includes `reported_at` and `updated_by`. | §7.1 |
| **Freshness states** | `LIVE`, `STALE`, `UNVERIFIED`, `CONFIRMED`, `DECLINED` | §7.2 |
| **Freshness weight formula** | Continuous decay after fresh window: `w(age) = 1` for `age <= 30`; `w(age) = max(0.2, exp(-(age - 30) / 90))` for `age > 30` (tunable demo parameters) | §8.2 |
| **Acceptance score & expected time** | `p = w * p_reported + (1 - w) * p_prior` (Laplace smoothing suggested for `p_prior`) · `E[T] = ETA + (1 - p) * Penalty` (all terms in minutes) | §8.3, §8.4 |
| **Plan A / Plan B authority** | Lowest `E[T]` = Plan A; next lowest = Plan B. Dispatcher confirms Plan A before pre-alert. **No automatic Plan B contact or destination switch.** Ambulance never waits for hospital acceptance. | §5.1, §6, §9, §15.1 |
| **Hospital response states** | `Accept`, `Decline – Capacity`, `Decline – Capability`, `No Reply` (timeout). Decline requires a valid reason; `No Reply` must **never** be classified as a capacity decline. | §5.1, §9, §13.1 |
| **Minimum pre-alert payload** | Pseudonymous case ID, condition category/severity, age band (no full DOB), structured vitals, capability/need flags, ETA & ambulance/case ref. No patient name, phone, Aadhaar, or unnecessary free-text notes. | §9.1 |
| **Heavy-bleeding event (locked P1 must-ship)** | Crew/attendant structured input (heavy bleeding, available vitals with missing values staying `unknown`, bleeding control status, optional tourniquet yes/no/unknown). No automatic vitals polling or deterioration detection. Re-ranks and requires dispatcher approval for destination change. | §10 |
| **Security & audit** | Backend role and object-level permissions enforced in DRF (hospital users strictly own-hospital only). Append-only audit log at application/workflow level (do not call it tamper-evident/immutable). Idempotency keys on important writes. | §4, §12, §13.1, §15.2 |
| **Degraded mode** | If OSRM or matching fails, return an explicit error state — never silently substitute straight-line distance or fabricated rankings. | §15.3 |
| **OSM & simulated disclosures** | Display `© OpenStreetMap contributors` wherever a map renders. Label capabilities, readiness, priors, responses, cases, and ambulance movement `SIMULATED`. Never call ETA "live traffic" or ambulance movement "live GPS". | §14 |

---

## B. Open Decisions (§21 & Roadmap) — Approved Implementation Assumptions

Every row below is a **configurable, simulated, or uncalibrated prototype assumption** (not a clinical standard), approved on `2026-12-20` for storage in versioned config rather than hardcoded.

| # | Decision (Spec §21 / Roadmap) | Approved P0/MVP Default | Status / Rationale |
|---|---|---|---|
| **1** | **Freshness parameters** (§7.2, §8.2) | `fresh_window_min = 30`, `stale_horizon_min = 180`, `decay_tau_min = 90`, `w_min = 0.2` | **Approved** (configurable spec initial assumptions, uncalibrated). After 180 min (or no report), state displays `UNVERIFIED` and `w` floors at `0.2`. |
| **2** | **Readiness → `p_reported` mapping** (§21) | **ICU status:** `Green = 0.90`, `Amber = 0.55`, `Red = 0.15`, `Unknown/missing = 0.40`<br>**Specialist / resource:** `Available = 0.90`, `Unavailable = 0.10` (if **fresh**, excludes hospital per §7.2; if **stale**, kept as `0.10` signal), `Unknown = 0.40`<br>**Case-level `p_reported`:** minimum (**conservative weakest-link**) score across required readiness resources for that case. | **Approved** (configurable, uncalibrated heuristic assumption — not a clinical probability). |
| **3** | **Historical prior `p_prior` cohort & minimum sample handling** (§21; §8.3 ambiguity) | **P0:** Seed fixed `(successes, trials)` per hospital (clearly labelled `SIMULATED`).<br>**Smoothing:** Laplace smoothing `p_prior = (successes + 1) / (trials + 2)` (never `0` or `1`).<br>**Default cold-start cohort:** `(0, 0)` → `0.50` prior if no history exists.<br>**P1 upgrade (Phase 8):** Update `(successes, trials)` from simulated handover/acceptance outcomes (excluding `No Reply`). Cohort = all simulated trauma cases for that hospital. | **Approved** (simulated/configurable resolution of the P0/P1 spec ambiguity; matches §8.3). |
| **4** | **Refusal / fallback `Penalty` value** (§21) | Constant `Penalty = 8.0` minutes in P0 (matches §8.5 illustrative example: `14 + (1 - 0.85)*8 = 15.2 min`, `12 + (1 - 0.50)*8 = 16.0 min`). Sensitivity-tested in Phase 7 (e.g., `4, 8, 12, 16 min`). | **Approved** (configurable spec illustration, not an empirically measured Mumbai detour time). |
| **5** | **Switch-improvement margin** (§21) | `switch_margin_min = 3.0` minutes. Only applies if **current Plan A remains eligible** after a material event; if Plan A becomes ineligible/declines/times out, prompt dispatcher immediately regardless of margin. | **Approved** (configurable spec §8.4 initial assumption). |
| **6** | **Pre-alert response timeout** (§21) | `pre_alert_timeout_sec = 60` (demo default, visible to dispatcher; never halts ambulance movement). | **Approved** (configurable spec §9 demo default, not an operational standard). |
| **7** | **12-hospital list & verification source** (§21) | **LOCKED & VERIFIED** in [hospitals.json](file:///D:/nirnay/data/hospitals.json) and [data_sources.md](file:///D:/nirnay/docs/data_sources.md) (`2026-12-20`, 12/12 inside `Bombay.poly`, 12/12 snapped in OSRM). | **Completed in Task 3** (real verified names/locations; simulated operational data). |
| **8** | **Readiness fields in P0 UI vs. P1 self-update form** (§21) | **P0 dispatcher UI (read-only seeded):** `ICU` (`Green`/`Amber`/`Red`), `specialist` (`Available`/`Unavailable`/`Unknown`), `reported_at`, `updated_by`, freshness badge (`LIVE`/`STALE`/`UNVERIFIED`), `SIMULATED` label.<br>**P1 hospital self-update form (Phase 8):** same fields (`ICU`, `specialist`, optional `blood_bank`/`OT` operational flag if configured) + auto-stamped `updated_by` and `reported_at`. | **Approved** (aligned with §7.1 and §12). |
| **9** | **Required static capabilities (trauma + heavy-bleeding escalation)** (Roadmap) | **Baseline trauma case (P0):** `emergency_dept`, `trauma_surgery`, `blood_bank`, `operation_theatre`.<br>**Heavy-bleeding escalation (Phase 6, defined in config in Phase 1):** adds `icu` required capability (and requires ICU readiness in `p_reported`). | **Approved** (proposed **demo rule only**, not a clinically validated protocol, per §10). |
| **10** | **Plan A `UNVERIFIED` confirmation acknowledgement** (Roadmap) | Require explicit dispatcher checkbox/acknowledgement before confirming Plan A if its freshness state is `UNVERIFIED`. | **Approved** (safety guard matching §7.2 warning intent). |
| **11** | **Auth & timeout mechanism** (Roadmap) | **Auth:** DRF TokenAuthentication with seeded demo accounts (`dispatcher`, `hospital_H01`..`hospital_H12`, `crew`, `admin`) and strict object-level permissions.<br>**Timeouts:** lightweight lazy-expiry check on read + optional simple ticker command (no Celery, no Redis, no WebSockets). | **Approved** (implementation choice for solo developer; satisfies §4 and §11.2). |
| **12** | **Different-corridor preference for Plan B** (§21) | **Soft P0 preference for Plan B** (configurable, route-overlap check on OSRM geometry). Must **never** override eligibility (hard capability filter / fresh unavailability) and must **never** select a candidate with a materially worse `E[T]` (bounded by a configurable tolerance to be finalized in Phase 1 config). If no eligible different-corridor candidate qualifies within tolerance, select the next-best eligible candidate by `E[T]` and **explicitly explain why**. | **Approved with modification** (keeps Plan B resilience consideration in P0 without distorting eligibility or `E[T]` transparency). |
| **13** | **Retention & legal review before real patient data** (§21) | **Out of MVP runtime scope (hackathon uses synthetic data only).** Document as a pre-pilot governance gate: configurable retention period, explicit legal/DPDP review, encryption/access controls, and hospital MOUs required before any real patient or live hospital data is ingested. Do **not** claim DPDP compliance. | **Approved** (matches §15.2 honestly). |

---

## C. Sign-Off Record (`2026-12-20`)

- **Rows 1–11 and 13:** Approved as specified above. All numerical scoring values remain configurable, simulated, or uncalibrated assumptions.
- **Row 2 (`p_reported`):** Confirmed conservative weakest-link (`min`) across required resources.
- **Row 9 (heavy bleeding):** Confirmed adding `icu` as a proposed demo rule, not a clinical protocol.
- **Row 10 (`UNVERIFIED` Plan A):** Confirmed explicit dispatcher acknowledgement checkbox.
- **Row 12 (Plan B corridor preference):** Updated from deferred-to-P2 to a **soft P0 preference** bounded by eligibility and expected-time tolerance, with explicit fallback explanation.
- **REST polling (2–3 s, no WebSockets):** Confirmed as a locked architecture requirement in Section A.

# NIRNAY Phase 7 — Simulated Evaluation Report

> **Status:** `SIMULATED` — initial demonstration on **40 seeded Mumbai scenarios** (seed `20261220`). **Not statistically conclusive** and not clinically validated.
> **Config:** `default_v1` (`a1b53280a886`) · **ETAs:** cached real self-hosted OSRM static free-flow estimates (`no live traffic`).
> **Heavy-bleeding escalation scenarios:** `12` / `40` · **Shared redirect penalty:** `8.0 min`.

## 1. Main Comparison (All Methods on Identical Scenarios & Hidden Ground Truth)

| Method | Median time (min) | P90 time (min) | Mean time (min) | Non-capable 1st dispatch (%) | Redirects / case | Pre-alert lead (min) |
|---|---:|---:|---:|---:|---:|---:|
| **B1** | 22.16 | 75.10 | 28.10 | 25.0% | 2.450 | 4.14 |
| **B2** | 21.99 | 75.10 | 27.50 | 25.0% | 2.375 | 4.08 |
| **B3** | 19.37 | 68.41 | 24.50 | 5.0% | 2.000 | 4.58 |
| **NIRNAY** | 15.02 | 60.41 | 21.56 | 2.5% | 1.625 | 5.21 |

## 2. Head-to-Head: NIRNAY vs. Baselines (Total Time to Accepting, Capable Hospital)

| Baseline | NIRNAY Wins | Ties | NIRNAY Losses |
|---|---:|---:|---:|
| B1 | 19 | 18 | 3 |
| B2 | 17 | 18 | 5 |
| B3 | 12 | 23 | 5 |

### Scenarios where NIRNAY performed worse than B3 (Capable ETA-only)
- **S14:** NIRNAY `30.66 min` (H07, 3 redir) vs. B3 `22.66 min` (H01, 2 redir) — delta `+8.00 min`.
- **S27:** NIRNAY `32.33 min` (H10, 3 redir) vs. B3 `24.33 min` (H10, 2 redir) — delta `+8.00 min`.
- **S28:** NIRNAY `15.03 min` (H08, 1 redir) vs. B3 `7.03 min` (H02, 0 redir) — delta `+8.00 min`.
- **S18:** NIRNAY `32.52 min` (H07, 3 redir) vs. B3 `30.77 min` (H01, 3 redir) — delta `+1.75 min`.
- **S09:** NIRNAY `3.48 min` (H03, 0 redir) vs. B3 `2.90 min` (H04, 0 redir) — delta `+0.57 min`.

## 3. Results Grouped by Readiness Staleness (NIRNAY Plan A Freshness)

| Bucket | Cases | B1 med / P90 | B2 med / P90 | B3 med / P90 | NIRNAY med / P90 |
|---|---:|---:|---:|---:|---:|
| LIVE | 16 | 14.38 / 32.81 | 14.38 / 28.81 | 14.38 / 28.81 | 7.69 / 31.50 |
| STALE | 15 | 23.69 / 94.10 | 23.69 / 97.32 | 23.69 / 78.12 | 22.89 / 65.32 |
| UNVERIFIED | 9 | 23.16 / 75.19 | 23.16 / 75.19 | 15.15 / 69.30 | 15.15 / 61.30 |

## 4. Sensitivity Analysis

### Refusal / redirect penalty sweep
| Penalty (min) | B1 med / P90 | B2 med / P90 | B3 med / P90 | NIRNAY med / P90 | NIRNAY redir/case |
|---:|---:|---:|---:|---:|---:|
| 4 | 14.30 / 47.10 | 14.13 / 47.10 | 13.23 / 44.01 | 11.02 / 40.01 | 1.725 |
| 8 | 22.16 / 75.10 | 21.99 / 75.10 | 19.37 / 68.41 | 15.02 / 60.41 | 1.625 |
| 12 | 28.50 / 103.10 | 29.23 / 103.10 | 24.64 / 92.81 | 19.02 / 80.81 | 1.600 |
| 16 | 34.50 / 131.10 | 37.23 / 131.10 | 28.64 / 117.21 | 24.03 / 80.53 | 1.600 |

### Freshness decay constant (`decay_tau_min`) sweep — NIRNAY
| `decay_tau_min` | Median (min) | P90 (min) | Mean (min) | Redirects / case |
|---:|---:|---:|---:|---:|
| 30 | 15.02 | 60.41 | 21.97 | 1.675 |
| 60 | 15.02 | 60.41 | 21.96 | 1.675 |
| 90 | 15.02 | 60.41 | 21.56 | 1.625 |
| 180 | 14.95 | 60.41 | 21.01 | 1.550 |

### Rank stability under `±30%` ETA perturbations
| Method | Top-1 (Plan A) unchanged (%) |
|---|---:|
| **B1** | 100.0% |
| **B2** | 75.0% |
| **B3** | 75.0% |
| **NIRNAY** | 82.5% |

## 5. Limitations & Disclosures
- **All operational outcomes are SIMULATED** under assumed load/drift/reliability distributions; real Mumbai acceptance rates are unknown.
- **40 seeded scenarios** illustrate behavior and edge cases — **not** statistically conclusive.
- **B1** selects by shortest OSRM road distance; **B2** by fastest OSRM ETA; **B3** by static-capability-filtered fastest OSRM ETA; **NIRNAY** uses unmodified `matching.rank_hospitals` (`default_v1`).
- Hidden ground truth is strictly isolated inside `sim/scenarios.py` and `sim/outcomes.py`; the matching engine never receives it.

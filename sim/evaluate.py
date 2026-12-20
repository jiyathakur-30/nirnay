"""Evaluation runner, sensitivity sweeps, and honest Markdown report generator."""

from __future__ import annotations

import hashlib
import json
import random
from dataclasses import replace
from pathlib import Path
from typing import Any

from matching import MatchingConfig, RouteEstimate, config_from_dict, load_config
from sim.baselines import (
    select_b1_nearest_distance,
    select_b2_fastest_eta,
    select_b3_capable_eta_only,
    select_nirnay,
)
from sim.outcomes import OutcomeResult, simulate_outcome
from sim.scenarios import FullScenario, VisibleScenario, generate_scenarios, serialize_scenarios

RESULTS_DIR = Path(__file__).resolve().parent / "results"
DEFAULT_SEED = 20261220
DEFAULT_COUNT = 40
METHODS = ("B1", "B2", "B3", "NIRNAY")


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    k = (len(s) - 1) * (p / 100.0)
    lo = int(k)
    hi = min(len(s) - 1, lo + 1)
    frac = k - lo
    return s[lo] + (s[hi] - s[lo]) * frac


def _summarize(outcomes: list[OutcomeResult]) -> dict[str, Any]:
    times = [o.time_to_accepting_capable_min for o in outcomes]
    leads = [o.pre_alert_lead_time_min for o in outcomes]
    n = len(outcomes)
    return {
        "count": n,
        "median_time_min": round(_percentile(times, 50), 2),
        "p90_time_min": round(_percentile(times, 90), 2),
        "mean_time_min": round(sum(times) / n, 2) if n else 0.0,
        "non_capable_dispatch_rate_pct": round(
            100.0 * sum(1 for o in outcomes if o.first_was_non_capable) / n, 1
        )
        if n
        else 0.0,
        "mean_redirects_per_case": round(sum(o.redirects for o in outcomes) / n, 3) if n else 0.0,
        "mean_pre_alert_lead_time_min": round(sum(leads) / n, 2) if n else 0.0,
        "unresolved_count": sum(1 for o in outcomes if not o.resolved),
    }


def _run_all_methods(
    scenarios: list[FullScenario],
    cfg: MatchingConfig,
    *,
    redirect_penalty_min: float,
) -> dict[str, list[OutcomeResult]]:
    per_method: dict[str, list[OutcomeResult]] = {m: [] for m in METHODS}
    for s in scenarios:
        # IMPORTANT: Only `s.visible` is passed to B1, B2, B3, and NIRNAY.
        vis = s.visible
        routes_by_id = {r.hospital_id: r for r in vis.routes}
        selections = {
            "B1": select_b1_nearest_distance(vis),
            "B2": select_b2_fastest_eta(vis),
            "B3": select_b3_capable_eta_only(vis),
            "NIRNAY": select_nirnay(vis, cfg),
        }
        for method in METHODS:
            per_method[method].append(
                simulate_outcome(
                    scenario_id=vis.scenario_id,
                    method=method,
                    ranked_hospital_ids=selections[method],
                    routes_by_id=routes_by_id,
                    hidden_by_id=s.hidden_by_hospital,
                    redirect_penalty_min=redirect_penalty_min,
                )
            )
    return per_method


def _head_to_head(
    nirnay_outcomes: list[OutcomeResult],
    baseline_outcomes: list[OutcomeResult],
) -> dict[str, Any]:
    wins = ties = losses = 0
    loss_cases: list[dict[str, Any]] = []
    for n_out, b_out in zip(nirnay_outcomes, baseline_outcomes):
        diff = round(n_out.time_to_accepting_capable_min - b_out.time_to_accepting_capable_min, 4)
        if diff < -1e-6:
            wins += 1
        elif diff > 1e-6:
            losses += 1
            loss_cases.append(
                {
                    "scenario_id": n_out.scenario_id,
                    "nirnay_time_min": n_out.time_to_accepting_capable_min,
                    "baseline_time_min": b_out.time_to_accepting_capable_min,
                    "delta_min": round(diff, 2),
                    "nirnay_first": n_out.first_hospital_id,
                    "baseline_first": b_out.first_hospital_id,
                    "nirnay_redirects": n_out.redirects,
                    "baseline_redirects": b_out.redirects,
                }
            )
        else:
            ties += 1
    loss_cases.sort(key=lambda x: -x["delta_min"])
    return {"wins": wins, "ties": ties, "losses": losses, "worst_losses": loss_cases[:5]}


def _eta_perturbation_stability(
    scenarios: list[FullScenario],
    cfg: MatchingConfig,
    *,
    seed: int,
    jitter: float = 0.30,
) -> dict[str, Any]:
    """Measure Plan A stability under seeded ±30% multiplicative ETA perturbations."""
    rng = random.Random(seed + 999)
    stable = {m: 0 for m in METHODS}
    total = len(scenarios)

    for s in scenarios:
        vis = s.visible
        perturbed_routes = tuple(
            RouteEstimate(
                hospital_id=r.hospital_id,
                eta_minutes=round(r.eta_minutes * rng.uniform(1.0 - jitter, 1.0 + jitter), 4),
                distance_meters=r.distance_meters,
            )
            for r in vis.routes
        )
        p_vis = VisibleScenario(
            scenario_id=vis.scenario_id,
            label=vis.label,
            pickup_lat=vis.pickup_lat,
            pickup_lon=vis.pickup_lon,
            condition=vis.condition,
            active_events=vis.active_events,
            required_static_capabilities=vis.required_static_capabilities,
            now=vis.now,
            hospitals=vis.hospitals,
            routes=perturbed_routes,
        )
        pairs = {
            "B1": (select_b1_nearest_distance(vis)[0], select_b1_nearest_distance(p_vis)[0]),
            "B2": (select_b2_fastest_eta(vis)[0], select_b2_fastest_eta(p_vis)[0]),
            "B3": (select_b3_capable_eta_only(vis)[0], select_b3_capable_eta_only(p_vis)[0]),
            "NIRNAY": (select_nirnay(vis, cfg)[0], select_nirnay(p_vis, cfg)[0]),
        }
        for m, (orig, pert) in pairs.items():
            if orig == pert:
                stable[m] += 1

    return {
        "perturbation": f"±{int(jitter * 100)}%",
        "top1_stability_pct": {m: round(100.0 * stable[m] / total, 1) for m in METHODS},
    }


def _config_with_overrides(
    base_cfg: MatchingConfig,
    *,
    penalty_min: float | None = None,
    decay_tau_min: float | None = None,
) -> MatchingConfig:
    new_et = (
        replace(base_cfg.expected_time, refusal_penalty_min=penalty_min)
        if penalty_min is not None
        else base_cfg.expected_time
    )
    new_fresh = (
        replace(base_cfg.freshness, decay_tau_min=decay_tau_min)
        if decay_tau_min is not None
        else base_cfg.freshness
    )
    return replace(base_cfg, expected_time=new_et, freshness=new_fresh)


def run_evaluation(
    *,
    seed: int = DEFAULT_SEED,
    count: int = DEFAULT_COUNT,
    base_cfg: MatchingConfig | None = None,
    cfg_path: Path | None = None,
) -> dict[str, Any]:
    if base_cfg is None:
        if cfg_path is not None:
            raw_text = cfg_path.read_text(encoding="utf-8")
            base_cfg = config_from_dict(json.loads(raw_text))
            cfg_sha = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
        else:
            default_path = Path(__file__).resolve().parent.parent / "config" / "default_v1.json"
            raw_text = default_path.read_text(encoding="utf-8")
            base_cfg = load_config(default_path)
            cfg_sha = hashlib.sha256(raw_text.encode("utf-8")).hexdigest()
    else:
        cfg_sha = "override"

    scenarios = generate_scenarios(seed=seed, count=count)
    default_penalty = base_cfg.expected_time.refusal_penalty_min
    base_outcomes = _run_all_methods(scenarios, base_cfg, redirect_penalty_min=default_penalty)

    metrics = {m: _summarize(base_outcomes[m]) for m in METHODS}

    # Split metrics by the freshness bucket of NIRNAY's first selected hospital.
    staleness_split: dict[str, dict[str, Any]] = {}
    for bucket in ("LIVE", "STALE", "UNVERIFIED"):
        idxs = [
            i for i, o in enumerate(base_outcomes["NIRNAY"]) if o.first_freshness_bucket == bucket
        ]
        if not idxs:
            staleness_split[bucket] = {"count": 0}
            continue
        staleness_split[bucket] = {
            "count": len(idxs),
            "methods": {
                m: _summarize([base_outcomes[m][i] for i in idxs]) for m in METHODS
            },
        }

    head_to_head = {
        b: _head_to_head(base_outcomes["NIRNAY"], base_outcomes[b]) for b in ("B1", "B2", "B3")
    }

    # Sensitivity sweep 1: refusal penalty (4, 8, 12, 16 min) — applied symmetrically to both
    # NIRNAY's config AND the shared outcome simulator's redirect penalty.
    penalty_sweep = []
    for pen in (4.0, 8.0, 12.0, 16.0):
        cfg_p = _config_with_overrides(base_cfg, penalty_min=pen)
        out_p = _run_all_methods(scenarios, cfg_p, redirect_penalty_min=pen)
        penalty_sweep.append(
            {
                "penalty_min": pen,
                "methods": {m: _summarize(out_p[m]) for m in METHODS},
            }
        )

    # Sensitivity sweep 2: freshness decay tau (30, 60, 90, 180 min)
    decay_sweep = []
    for tau in (30.0, 60.0, 90.0, 180.0):
        cfg_t = _config_with_overrides(base_cfg, decay_tau_min=tau)
        out_t = _run_all_methods(scenarios, cfg_t, redirect_penalty_min=default_penalty)
        decay_sweep.append(
            {
                "decay_tau_min": tau,
                "NIRNAY": _summarize(out_t["NIRNAY"]),
            }
        )

    stability = _eta_perturbation_stability(scenarios, base_cfg, seed=seed, jitter=0.30)

    return {
        "status": "SIMULATED_DEMONSTRATION_NOT_STATISTICALLY_CONCLUSIVE",
        "disclaimer": (
            "All readiness reports, acceptance probabilities, drift events, and outcomes are SIMULATED. "
            f"{count} seeded scenarios represent an initial demonstration, not statistically conclusive "
            "or clinically validated evidence."
        ),
        "seed": seed,
        "scenario_count": count,
        "heavy_bleeding_scenarios": sum(1 for s in scenarios if "heavy_bleeding" in s.visible.active_events),
        "config_version": base_cfg.version,
        "config_sha256": cfg_sha,
        "default_redirect_penalty_min": default_penalty,
        "metrics": metrics,
        "staleness_breakdown": staleness_split,
        "head_to_head_nirnay_vs": head_to_head,
        "sensitivity": {
            "refusal_penalty_sweep": penalty_sweep,
            "freshness_decay_tau_sweep": decay_sweep,
            "eta_perturbation_stability": stability,
        },
        "scenarios_saved_count": len(scenarios),
    }


def render_markdown_report(results: dict[str, Any]) -> str:
    lines = [
        "# NIRNAY Phase 7 — Simulated Evaluation Report",
        "",
        f"> **Status:** `SIMULATED` — initial demonstration on **{results['scenario_count']} seeded Mumbai scenarios** (seed `{results['seed']}`). **Not statistically conclusive** and not clinically validated.",
        f"> **Config:** `{results['config_version']}` (`{results['config_sha256'][:12]}`) · **ETAs:** cached real self-hosted OSRM static free-flow estimates (`no live traffic`).",
        f"> **Heavy-bleeding escalation scenarios:** `{results['heavy_bleeding_scenarios']}` / `{results['scenario_count']}` · **Shared redirect penalty:** `{results['default_redirect_penalty_min']:.1f} min`.",
        "",
        "## 1. Main Comparison (All Methods on Identical Scenarios & Hidden Ground Truth)",
        "",
        "| Method | Median time (min) | P90 time (min) | Mean time (min) | Non-capable 1st dispatch (%) | Redirects / case | Pre-alert lead (min) |",
        "|---|---:|---:|---:|---:|---:|---:|",
    ]
    for m in METHODS:
        d = results["metrics"][m]
        lines.append(
            f"| **{m}** | {d['median_time_min']:.2f} | {d['p90_time_min']:.2f} | "
            f"{d['mean_time_min']:.2f} | {d['non_capable_dispatch_rate_pct']:.1f}% | "
            f"{d['mean_redirects_per_case']:.3f} | {d['mean_pre_alert_lead_time_min']:.2f} |"
        )

    lines += [
        "",
        "## 2. Head-to-Head: NIRNAY vs. Baselines (Total Time to Accepting, Capable Hospital)",
        "",
        "| Baseline | NIRNAY Wins | Ties | NIRNAY Losses |",
        "|---|---:|---:|---:|",
    ]
    for b in ("B1", "B2", "B3"):
        h = results["head_to_head_nirnay_vs"][b]
        lines.append(f"| {b} | {h['wins']} | {h['ties']} | {h['losses']} |")

    worst_b3 = results["head_to_head_nirnay_vs"]["B3"]["worst_losses"]
    lines += ["", "### Scenarios where NIRNAY performed worse than B3 (Capable ETA-only)"]
    if not worst_b3:
        lines.append("- None in this seed.")
    else:
        for row in worst_b3:
            lines.append(
                f"- **{row['scenario_id']}:** NIRNAY `{row['nirnay_time_min']:.2f} min` "
                f"({row['nirnay_first']}, {row['nirnay_redirects']} redir) vs. B3 "
                f"`{row['baseline_time_min']:.2f} min` ({row['baseline_first']}, "
                f"{row['baseline_redirects']} redir) — delta `+{row['delta_min']:.2f} min`."
            )

    lines += [
        "",
        "## 3. Results Grouped by Readiness Staleness (NIRNAY Plan A Freshness)",
        "",
        "| Bucket | Cases | B1 med / P90 | B2 med / P90 | B3 med / P90 | NIRNAY med / P90 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for bucket in ("LIVE", "STALE", "UNVERIFIED"):
        info = results["staleness_breakdown"][bucket]
        if info["count"] == 0:
            lines.append(f"| {bucket} | 0 | — | — | — | — |")
            continue
        mm = info["methods"]
        lines.append(
            f"| {bucket} | {info['count']} | "
            f"{mm['B1']['median_time_min']:.2f} / {mm['B1']['p90_time_min']:.2f} | "
            f"{mm['B2']['median_time_min']:.2f} / {mm['B2']['p90_time_min']:.2f} | "
            f"{mm['B3']['median_time_min']:.2f} / {mm['B3']['p90_time_min']:.2f} | "
            f"{mm['NIRNAY']['median_time_min']:.2f} / {mm['NIRNAY']['p90_time_min']:.2f} |"
        )

    lines += [
        "",
        "## 4. Sensitivity Analysis",
        "",
        "### Refusal / redirect penalty sweep",
        "| Penalty (min) | B1 med / P90 | B2 med / P90 | B3 med / P90 | NIRNAY med / P90 | NIRNAY redir/case |",
        "|---:|---:|---:|---:|---:|---:|",
    ]
    for row in results["sensitivity"]["refusal_penalty_sweep"]:
        mm = row["methods"]
        lines.append(
            f"| {row['penalty_min']:.0f} | "
            f"{mm['B1']['median_time_min']:.2f} / {mm['B1']['p90_time_min']:.2f} | "
            f"{mm['B2']['median_time_min']:.2f} / {mm['B2']['p90_time_min']:.2f} | "
            f"{mm['B3']['median_time_min']:.2f} / {mm['B3']['p90_time_min']:.2f} | "
            f"{mm['NIRNAY']['median_time_min']:.2f} / {mm['NIRNAY']['p90_time_min']:.2f} | "
            f"{mm['NIRNAY']['mean_redirects_per_case']:.3f} |"
        )

    lines += [
        "",
        "### Freshness decay constant (`decay_tau_min`) sweep — NIRNAY",
        "| `decay_tau_min` | Median (min) | P90 (min) | Mean (min) | Redirects / case |",
        "|---:|---:|---:|---:|---:|",
    ]
    for row in results["sensitivity"]["freshness_decay_tau_sweep"]:
        d = row["NIRNAY"]
        lines.append(
            f"| {row['decay_tau_min']:.0f} | {d['median_time_min']:.2f} | "
            f"{d['p90_time_min']:.2f} | {d['mean_time_min']:.2f} | {d['mean_redirects_per_case']:.3f} |"
        )

    stab = results["sensitivity"]["eta_perturbation_stability"]
    lines += [
        "",
        f"### Rank stability under `{stab['perturbation']}` ETA perturbations",
        "| Method | Top-1 (Plan A) unchanged (%) |",
        "|---|---:|",
    ]
    for m in METHODS:
        lines.append(f"| **{m}** | {stab['top1_stability_pct'][m]:.1f}% |")

    lines += [
        "",
        "## 5. Limitations & Disclosures",
        "- **All operational outcomes are SIMULATED** under assumed load/drift/reliability distributions; real Mumbai acceptance rates are unknown.",
        "- **40 seeded scenarios** illustrate behavior and edge cases — **not** statistically conclusive.",
        "- **B1** selects by shortest OSRM road distance; **B2** by fastest OSRM ETA; **B3** by static-capability-filtered fastest OSRM ETA; **NIRNAY** uses unmodified `matching.rank_hospitals` (`default_v1`).",
        "- Hidden ground truth is strictly isolated inside `sim/scenarios.py` and `sim/outcomes.py`; the matching engine never receives it.",
    ]
    return "\n".join(lines) + "\n"


def save_outputs(
    *,
    seed: int = DEFAULT_SEED,
    count: int = DEFAULT_COUNT,
    out_dir: Path = RESULTS_DIR,
) -> dict[str, Any]:
    out_dir.mkdir(parents=True, exist_ok=True)
    scenarios = generate_scenarios(seed=seed, count=count)
    results = run_evaluation(seed=seed, count=count)

    (out_dir / f"scenarios_seed_{seed}.json").write_text(
        json.dumps(serialize_scenarios(scenarios), indent=2), encoding="utf-8"
    )
    (out_dir / "evaluation_results.json").write_text(
        json.dumps(results, indent=2), encoding="utf-8"
    )
    (out_dir / "evaluation_report.md").write_text(
        render_markdown_report(results), encoding="utf-8"
    )
    return results


if __name__ == "__main__":
    res = save_outputs()
    print(render_markdown_report(res))

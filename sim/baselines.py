"""Selection baselines (B1–B3) and NIRNAY wrapper (visible inputs ONLY)."""

from __future__ import annotations

from matching import CaseInput, MatchingConfig, rank_hospitals
from sim.scenarios import VisibleScenario


def select_b1_nearest_distance(visible: VisibleScenario) -> list[str]:
    """B1: Nearest hospital by OSRM road distance (no capability/readiness filter)."""
    ordered = sorted(
        visible.routes,
        key=lambda r: (
            r.distance_meters if r.distance_meters is not None else float("inf"),
            r.eta_minutes,
            r.hospital_id,
        ),
    )
    return [r.hospital_id for r in ordered]


def select_b2_fastest_eta(visible: VisibleScenario) -> list[str]:
    """B2: Fastest OSRM road ETA only (no capability/readiness filter)."""
    ordered = sorted(visible.routes, key=lambda r: (r.eta_minutes, r.hospital_id))
    return [r.hospital_id for r in ordered]


def select_b3_capable_eta_only(visible: VisibleScenario) -> list[str]:
    """B3: Static capability filter + fastest OSRM ETA (ablation without freshness/p)."""
    routes_by_id = {r.hospital_id: r for r in visible.routes}
    eligible = [
        h.hospital_id
        for h in visible.hospitals
        if visible.required_static_capabilities.issubset(h.static_capabilities)
    ]
    eligible.sort(key=lambda hid: (routes_by_id[hid].eta_minutes, hid))
    return eligible


def select_nirnay(visible: VisibleScenario, config: MatchingConfig) -> list[str]:
    """NIRNAY: Unmodified Phase 1 pure-Python matching engine."""
    case = CaseInput(
        case_id=visible.scenario_id,
        condition=visible.condition,
        now=visible.now,
        active_events=visible.active_events,
    )
    result = rank_hospitals(
        case=case,
        hospitals=visible.hospitals,
        routes=visible.routes,
        config=config,
    )
    ordered = [c.hospital_id for c in result.candidates]
    # If all eligible hospitals are refused during simulation, fall back deterministically
    # to excluded hospitals by ETA (only after exhausting eligible candidates) so the
    # shared outcome model can finish comparing total time fairly.
    if not ordered:
        return [r.hospital_id for r in sorted(visible.routes, key=lambda r: (r.eta_minutes, r.hospital_id))]
    return ordered

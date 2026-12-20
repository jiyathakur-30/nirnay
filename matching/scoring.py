"""Pure mathematical scoring functions for NIRNAY matching (Spec §7.2, §8.2–§8.4).

All scores are uncalibrated prototype heuristics, not clinical or real-world
probabilities. Current time (`now`) is always passed in explicitly.
"""

from __future__ import annotations

import math
from datetime import datetime
from typing import Sequence

from matching.config import AcceptanceConfig, FreshnessConfig
from matching.models import (
    AcceptancePrior,
    FreshnessResult,
    FreshnessState,
    ReadinessReport,
    ReportedScoreResult,
    RouteEstimate,
)


def compute_freshness(
    readiness: ReadinessReport | None,
    now: datetime,
    cfg: FreshnessConfig,
) -> FreshnessResult:
    """Compute report age (minutes), freshness state, and continuous decay weight."""
    if now.tzinfo is None or now.utcoffset() is None:
        raise ValueError("`now` must be timezone-aware.")

    if readiness is None:
        return FreshnessResult(
            state=FreshnessState.UNVERIFIED,
            age_minutes=None,
            weight=cfg.w_min,
            warnings=("missing_readiness_report",),
        )

    raw_age_min = (now - readiness.reported_at).total_seconds() / 60.0
    warnings: list[str] = []
    if raw_age_min < 0:
        age_min = 0.0
        warnings.append("future_report_timestamp_clamped")
    else:
        age_min = raw_age_min

    if age_min <= cfg.fresh_window_min:
        state = FreshnessState.LIVE
        weight = 1.0
    elif age_min <= cfg.stale_horizon_min:
        state = FreshnessState.STALE
        weight = max(cfg.w_min, math.exp(-(age_min - cfg.fresh_window_min) / cfg.decay_tau_min))
        warnings.append("stale_readiness_report")
    else:
        state = FreshnessState.UNVERIFIED
        weight = max(cfg.w_min, math.exp(-(age_min - cfg.fresh_window_min) / cfg.decay_tau_min))
        warnings.append("unverified_stale_readiness_report")

    return FreshnessResult(
        state=state,
        age_minutes=age_min,
        weight=weight,
        warnings=tuple(warnings),
    )


def compute_p_reported(
    readiness: ReadinessReport | None,
    required_resources: Sequence[str],
    include_icu_readiness: bool,
    cfg: AcceptanceConfig,
) -> ReportedScoreResult:
    """Map readiness fields to a heuristic `p_reported` using weakest-link (`min`)."""
    components: dict[str, float] = {}
    unknowns: list[str] = []

    if readiness is None:
        if include_icu_readiness:
            components["icu"] = cfg.missing_readiness_score
            unknowns.append("icu")
        for resource in required_resources:
            components[resource] = cfg.missing_readiness_score
            unknowns.append(resource)
        if not components:
            return ReportedScoreResult(
                p_reported=cfg.missing_readiness_score,
                component_scores={"default": cfg.missing_readiness_score},
                limiting_resource="default",
                unknown_resources=("readiness",),
            )
        limiting = sorted(components.keys())[0]
        return ReportedScoreResult(
            p_reported=cfg.missing_readiness_score,
            component_scores=components,
            limiting_resource=limiting,
            unknown_resources=tuple(unknowns),
        )

    if include_icu_readiness:
        icu_key = readiness.icu_status.value
        components["icu"] = cfg.icu_scores.get(icu_key, cfg.icu_scores["Unknown"])
        if icu_key == "Unknown":
            unknowns.append("icu")

    for resource in required_resources:
        status = readiness.get_resource_status(resource)
        status_key = status.value
        components[resource] = cfg.resource_scores.get(status_key, cfg.resource_scores["Unknown"])
        if status_key == "Unknown":
            unknowns.append(resource)

    if not components:
        return ReportedScoreResult(
            p_reported=cfg.missing_readiness_score,
            component_scores={"default": cfg.missing_readiness_score},
            limiting_resource="default",
            unknown_resources=(),
        )

    # Deterministic tie-break on resource name when multiple share the minimum score.
    limiting_resource, min_score = min(
        components.items(),
        key=lambda item: (item[1], item[0]),
    )
    return ReportedScoreResult(
        p_reported=min_score,
        component_scores=components,
        limiting_resource=limiting_resource,
        unknown_resources=tuple(unknowns),
    )


def compute_p_prior(
    prior: AcceptancePrior | None,
    cfg: AcceptanceConfig,
) -> tuple[float, int, int]:
    """Compute Laplace-smoothed acceptance prior: (successes + alpha) / (trials + beta)."""
    if prior is None:
        successes = cfg.cold_start_successes
        trials = cfg.cold_start_trials
    else:
        successes = prior.successes
        trials = prior.trials
    p_prior = (successes + cfg.prior_laplace_alpha) / (trials + cfg.prior_laplace_beta)
    return p_prior, successes, trials


def compute_acceptance_score(
    weight: float,
    p_reported: float,
    p_prior: float,
) -> float:
    """Blend reported readiness score and prior using freshness weight `w` (Spec §8.3)."""
    if not (0.0 <= weight <= 1.0):
        raise ValueError("weight must be in [0, 1].")
    return weight * p_reported + (1.0 - weight) * p_prior


def compute_expected_time(
    eta_minutes: float,
    p_acceptance: float,
    penalty_min: float,
) -> float:
    """Compute expected time to an accepting capable hospital (Spec §8.4)."""
    if eta_minutes < 0:
        raise ValueError("eta_minutes must be >= 0.")
    if penalty_min < 0:
        raise ValueError("penalty_min must be >= 0.")
    return eta_minutes + (1.0 - p_acceptance) * penalty_min


def compute_route_overlap_ratio(
    route_a: RouteEstimate,
    route_b: RouteEstimate,
    grid_precision_deg: int = 3,
) -> tuple[float | None, bool | None]:
    """Estimate corridor overlap between two routes without external GIS libs.

    Returns `(overlap_ratio, is_different_corridor_hint)`:
    - If both routes supply explicit `corridor_id` strings, compares them directly
      (same id -> overlap 1.0; different id -> overlap 0.0).
    - Otherwise, if both supply route geometry with >= 2 points, hashes vertices
      to rounded grid cells (`grid_precision_deg`, 3 ≈ 110 m in Mumbai) and
      computes `|A ∩ B| / min(|A|, |B|)` so shared arterial trunks are detected
      even when one route is longer.
    - Otherwise returns `(None, None)` when corridor info is unavailable.
    """
    if route_a.corridor_id is not None and route_b.corridor_id is not None:
        if route_a.corridor_id == route_b.corridor_id:
            return 1.0, False
        return 0.0, True

    if len(route_a.geometry) < 2 or len(route_b.geometry) < 2:
        return None, None

    def _cells(geom: tuple[tuple[float, float], ...]) -> set[tuple[int, int]]:
        scale = 10 ** grid_precision_deg
        return {(round(lat * scale), round(lon * scale)) for lon, lat in geom}

    cells_a = _cells(route_a.geometry)
    cells_b = _cells(route_b.geometry)
    denom = min(len(cells_a), len(cells_b))
    if denom == 0:
        return None, None
    overlap = len(cells_a & cells_b) / denom
    return overlap, None

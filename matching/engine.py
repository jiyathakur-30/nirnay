"""Deterministic hospital matching engine for NIRNAY (Phase 1 pure Python).

No Django imports, no database/network/OSRM calls, and no wall-clock access.
All heuristic values are uncalibrated prototype assumptions (Spec §8.3, §8.6).
"""

from __future__ import annotations

from dataclasses import replace
from typing import Mapping, Sequence

from matching.config import MatchingConfig, load_config
from matching.models import (
    CandidateResult,
    CaseInput,
    CorridorSelectionNote,
    ExcludedHospital,
    FreshnessState,
    HospitalRecord,
    RankingResult,
    ResourceStatus,
    RouteEstimate,
    SwitchAction,
    SwitchRecommendation,
)
from matching.scoring import (
    compute_acceptance_score,
    compute_expected_time,
    compute_freshness,
    compute_p_prior,
    compute_p_reported,
    compute_route_overlap_ratio,
)

HEURISTIC_DISCLAIMER = (
    "Heuristic ranking scores (p_reported, p_prior, p, E[T]) are uncalibrated "
    "prototype estimates derived from configured assumptions and simulated data — "
    "not clinically validated recommendations or measured acceptance probabilities."
)


def _resolve_requirements(
    case: CaseInput,
    cfg: MatchingConfig,
) -> tuple[tuple[str, ...], tuple[str, ...], bool, tuple[str, ...]]:
    """Merge base condition requirements with configured event escalations."""
    if case.condition not in cfg.conditions:
        raise ValueError(f"Unknown condition '{case.condition}' for config '{cfg.version}'.")

    base = cfg.conditions[case.condition]
    static_caps = set(base.required_static_capabilities)
    readiness_resources = set(base.required_readiness_resources)
    include_icu = base.include_icu_readiness
    added_caps: set[str] = set()

    for event_name in sorted(set(case.active_events)):
        if event_name not in cfg.event_escalations:
            raise ValueError(f"Unknown event escalation '{event_name}' for config '{cfg.version}'.")
        esc = cfg.event_escalations[event_name]
        for cap in esc.add_static_capabilities:
            if cap not in static_caps:
                added_caps.add(cap)
            static_caps.add(cap)
        readiness_resources.update(esc.add_readiness_resources)
        include_icu = include_icu or esc.include_icu_readiness

    return (
        tuple(sorted(static_caps)),
        tuple(sorted(readiness_resources)),
        include_icu,
        tuple(sorted(added_caps)),
    )


def _format_candidate_explanation(
    candidate_name: str,
    eta_minutes: float,
    freshness_state: FreshnessState,
    age_minutes: float | None,
    weight: float,
    p_reported: float,
    limiting_resource: str,
    p_prior: float,
    p_acceptance: float,
    penalty_min: float,
    expected_time_min: float,
) -> str:
    age_text = "no report" if age_minutes is None else f"{age_minutes:.1f} min old"
    return (
        f"{candidate_name}: ETA {eta_minutes:.1f} min (static road estimate); "
        f"readiness {freshness_state.value} ({age_text}, w={weight:.2f}); "
        f"heuristic p_reported={p_reported:.2f} (limiting: {limiting_resource}), "
        f"p_prior={p_prior:.2f} -> p={p_acceptance:.2f}; "
        f"E[T] = {eta_minutes:.1f} + (1 - {p_acceptance:.2f}) * {penalty_min:.1f} = "
        f"{expected_time_min:.1f} min (uncalibrated heuristic)."
    )


def _select_plan_b(
    ranked: list[CandidateResult],
    routes_by_id: Mapping[str, RouteEstimate],
    cfg: MatchingConfig,
) -> tuple[CandidateResult | None, CorridorSelectionNote | None]:
    """Select Plan B, applying the soft different-corridor preference within tolerance."""
    if len(ranked) < 2:
        return None, None

    plan_a = ranked[0]
    baseline_b = ranked[1]
    corr_cfg = cfg.corridor_preference

    if not corr_cfg.enabled:
        return baseline_b, CorridorSelectionNote(
            enabled=False,
            preferred_different_corridor=False,
            overlap_ratio=None,
            expected_time_delta_min=0.0,
            reason="Different-corridor preference disabled in configuration; selected next-best E[T] candidate.",
        )

    route_a = routes_by_id[plan_a.hospital_id]
    saw_corridor_info = False

    def _check_corridor(candidate: CandidateResult) -> tuple[float | None, bool | None]:
        nonlocal saw_corridor_info
        route_cand = routes_by_id[candidate.hospital_id]
        overlap, hint = compute_route_overlap_ratio(
            route_a,
            route_cand,
            grid_precision_deg=corr_cfg.grid_cell_precision_deg,
        )
        if overlap is None:
            return None, None
        saw_corridor_info = True
        if hint is not None:
            return overlap, hint
        return overlap, overlap <= corr_cfg.max_overlap_ratio

    baseline_overlap, baseline_diff = _check_corridor(baseline_b)
    if baseline_diff is True:
        return baseline_b, CorridorSelectionNote(
            enabled=True,
            preferred_different_corridor=True,
            overlap_ratio=baseline_overlap,
            expected_time_delta_min=0.0,
            reason=(
                f"Next-best eligible candidate {baseline_b.hospital_id} already uses a different "
                f"corridor from {plan_a.hospital_id} (overlap={baseline_overlap:.2f} "
                f"<= {corr_cfg.max_overlap_ratio:.2f})."
            ),
        )

    # Search other eligible candidates within the allowed E[T] delta tolerance.
    for cand in ranked[2:]:
        delta = cand.expected_time_min - baseline_b.expected_time_min
        if delta > corr_cfg.max_expected_time_delta_min:
            # `ranked` is sorted by E[T] ascending, so later candidates also exceed tolerance.
            break
        overlap, is_diff = _check_corridor(cand)
        if is_diff is True:
            return cand, CorridorSelectionNote(
                enabled=True,
                preferred_different_corridor=True,
                overlap_ratio=overlap,
                expected_time_delta_min=delta,
                reason=(
                    f"Preferred {cand.hospital_id} over {baseline_b.hospital_id} as Plan B "
                    f"for corridor diversity (overlap={overlap:.2f} <= {corr_cfg.max_overlap_ratio:.2f}, "
                    f"ΔE[T]=+{delta:.2f} min within {corr_cfg.max_expected_time_delta_min:.2f} min tolerance)."
                ),
            )

    if not saw_corridor_info:
        reason = (
            "Route geometry/corridor identifiers unavailable for Plan B corridor comparison; "
            f"selected next-best eligible candidate {baseline_b.hospital_id} by E[T]."
        )
    else:
        reason = (
            f"No eligible different-corridor candidate found within "
            f"{corr_cfg.max_expected_time_delta_min:.2f} min E[T] tolerance "
            f"(overlap threshold {corr_cfg.max_overlap_ratio:.2f}); "
            f"selected next-best eligible candidate {baseline_b.hospital_id} by E[T]."
        )
    return baseline_b, CorridorSelectionNote(
        enabled=True,
        preferred_different_corridor=False,
        overlap_ratio=baseline_overlap,
        expected_time_delta_min=0.0,
        reason=reason,
    )


def _evaluate_switch(
    current_plan_a_id: str | None,
    ranked: list[CandidateResult],
    excluded_by_id: Mapping[str, ExcludedHospital],
    switch_margin_min: float,
) -> SwitchRecommendation:
    """Apply the switch-improvement margin rule when re-ranking an active case."""
    if not ranked:
        return SwitchRecommendation(
            action=SwitchAction.NO_ELIGIBLE_HOSPITAL,
            should_prompt_dispatcher=current_plan_a_id is not None,
            current_plan_a_id=current_plan_a_id,
            suggested_hospital_id=None,
            improvement_min=None,
            switch_margin_min=switch_margin_min,
            reason="No eligible hospitals remain; escalate to dispatcher manual decision.",
        )

    best = ranked[0]
    if current_plan_a_id is None:
        return SwitchRecommendation(
            action=SwitchAction.INITIAL_RANKING,
            should_prompt_dispatcher=False,
            current_plan_a_id=None,
            suggested_hospital_id=best.hospital_id,
            improvement_min=None,
            switch_margin_min=switch_margin_min,
            reason=f"Initial ranking recommends {best.hospital_id} as Plan A for dispatcher confirmation.",
        )

    current = next((c for c in ranked if c.hospital_id == current_plan_a_id), None)
    if current is None:
        excl = excluded_by_id.get(current_plan_a_id)
        why = "; ".join(excl.reasons) if excl is not None else "no longer in eligible candidate set"
        return SwitchRecommendation(
            action=SwitchAction.PROMPT_IMMEDIATE_SWITCH,
            should_prompt_dispatcher=True,
            current_plan_a_id=current_plan_a_id,
            suggested_hospital_id=best.hospital_id,
            improvement_min=None,
            switch_margin_min=switch_margin_min,
            reason=(
                f"Current Plan A ({current_plan_a_id}) is ineligible ({why}); "
                f"prompt dispatcher immediately to review {best.hospital_id} (margin does not apply)."
            ),
        )

    if current.hospital_id == best.hospital_id:
        return SwitchRecommendation(
            action=SwitchAction.KEEP_CURRENT,
            should_prompt_dispatcher=False,
            current_plan_a_id=current_plan_a_id,
            suggested_hospital_id=current_plan_a_id,
            improvement_min=0.0,
            switch_margin_min=switch_margin_min,
            reason=f"Current Plan A ({current_plan_a_id}) remains the lowest-E[T] eligible hospital.",
        )

    improvement = current.expected_time_min - best.expected_time_min
    if improvement >= switch_margin_min:
        return SwitchRecommendation(
            action=SwitchAction.SUGGEST_SWITCH,
            should_prompt_dispatcher=True,
            current_plan_a_id=current_plan_a_id,
            suggested_hospital_id=best.hospital_id,
            improvement_min=improvement,
            switch_margin_min=switch_margin_min,
            reason=(
                f"Candidate {best.hospital_id} improves E[T] by {improvement:.2f} min over "
                f"current Plan A ({current_plan_a_id}), meeting the {switch_margin_min:.2f} min "
                f"switch margin. Dispatcher approval required."
            ),
        )

    return SwitchRecommendation(
        action=SwitchAction.KEEP_CURRENT,
        should_prompt_dispatcher=False,
        current_plan_a_id=current_plan_a_id,
        suggested_hospital_id=current_plan_a_id,
        improvement_min=improvement,
        switch_margin_min=switch_margin_min,
        reason=(
            f"Candidate {best.hospital_id} improves E[T] by only {improvement:.2f} min over "
            f"current Plan A ({current_plan_a_id}), below the {switch_margin_min:.2f} min "
            f"switch margin; keep current destination unless dispatcher chooses otherwise."
        ),
    )


def _format_plan_a_vs_b(
    plan_a: CandidateResult | None,
    plan_b: CandidateResult | None,
    corridor_note: CorridorSelectionNote | None,
) -> str:
    if plan_a is None:
        return "No eligible hospital available; escalate to dispatcher manual decision."
    if plan_b is None:
        return (
            f"Plan A is {plan_a.hospital_id} (E[T] {plan_a.expected_time_min:.1f} min). "
            "No second eligible hospital is available for Plan B."
        )
    diff = plan_b.expected_time_min - plan_a.expected_time_min
    base = (
        f"Plan A ({plan_a.hospital_id}, E[T] {plan_a.expected_time_min:.1f} min, "
        f"ETA {plan_a.eta_minutes:.1f} min, heuristic p={plan_a.p_acceptance:.2f}) ranks ahead of "
        f"Plan B ({plan_b.hospital_id}, E[T] {plan_b.expected_time_min:.1f} min, "
        f"ETA {plan_b.eta_minutes:.1f} min, heuristic p={plan_b.p_acceptance:.2f}) "
        f"by {diff:.1f} min lower expected time under configured prototype assumptions."
    )
    if corridor_note is not None and corridor_note.preferred_different_corridor:
        return f"{base} Corridor note: {corridor_note.reason}"
    return base


def rank_hospitals(
    case: CaseInput,
    hospitals: Sequence[HospitalRecord],
    routes: Sequence[RouteEstimate],
    config: MatchingConfig | None = None,
) -> RankingResult:
    """Deterministically filter and rank hospitals for a case using explicit inputs."""
    cfg = config if config is not None else load_config()
    (
        required_caps,
        required_resources,
        include_icu,
        added_caps,
    ) = _resolve_requirements(case, cfg)

    routes_by_id = {r.hospital_id: r for r in routes}
    penalty_min = cfg.expected_time.refusal_penalty_min

    # Sort input hospitals by hospital_id so output is completely independent of input ordering.
    sorted_hospitals = sorted(hospitals, key=lambda h: h.hospital_id)

    excluded: list[ExcludedHospital] = []
    excluded_by_id: dict[str, ExcludedHospital] = {}
    scored: list[CandidateResult] = []

    for hosp in sorted_hospitals:
        codes: list[str] = []
        reasons: list[str] = []

        if hosp.hospital_id in case.excluded_hospital_ids or hosp.hospital_id in case.hospital_exclusion_reasons:
            reason_key = case.hospital_exclusion_reasons.get(hosp.hospital_id)
            if reason_key == "no_reply_timeout":
                codes.append("excluded_no_reply_timeout")
                reasons.append(
                    "excluded for this case after No Reply / timeout "
                    "(not classified as a capacity decline)"
                )
            elif reason_key == "decline_capacity":
                codes.append("excluded_decline_capacity")
                reasons.append("excluded for this case after Decline - Capacity")
            elif reason_key == "decline_capability":
                codes.append("excluded_decline_capability")
                reasons.append("excluded for this case after Decline - Capability")
            else:
                codes.append("excluded_for_case")
                reasons.append("excluded for this case by caller-supplied prior response")

        missing_caps = sorted(set(required_caps) - hosp.static_capabilities)
        if missing_caps:
            codes.append("missing_static_capability")
            reasons.append(f"missing required static capability: {', '.join(missing_caps)}")

        route = routes_by_id.get(hosp.hospital_id)
        if route is None:
            codes.append("missing_route_estimate")
            reasons.append("missing precomputed OSRM route/ETA estimate")

        freshness = compute_freshness(hosp.readiness, case.now, cfg.freshness)

        # Fresh explicit unavailability of a required resource excludes for this case (Spec §7.2).
        # Stale or unverified reports NEVER exclude solely due to age or stale status.
        if freshness.state == FreshnessState.LIVE and hosp.readiness is not None:
            for resource in required_resources:
                if hosp.readiness.get_resource_status(resource) == ResourceStatus.UNAVAILABLE:
                    codes.append(f"fresh_unavailable:{resource}")
                    reasons.append(
                        f"fresh report ({freshness.age_minutes:.1f} min old) marks required "
                        f"resource '{resource}' Unavailable"
                    )

        if codes:
            excl = ExcludedHospital(
                hospital_id=hosp.hospital_id,
                hospital_name=hosp.name,
                exclusion_codes=tuple(codes),
                reasons=tuple(reasons),
            )
            excluded.append(excl)
            excluded_by_id[hosp.hospital_id] = excl
            continue

        assert route is not None  # guaranteed by codes check above
        reported = compute_p_reported(hosp.readiness, required_resources, include_icu, cfg.acceptance)
        p_prior, prior_succ, prior_trials = compute_p_prior(hosp.prior, cfg.acceptance)
        p_acc = compute_acceptance_score(freshness.weight, reported.p_reported, p_prior)
        expected_time = compute_expected_time(route.eta_minutes, p_acc, penalty_min)

        warnings = list(freshness.warnings)
        for unknown_res in reported.unknown_resources:
            warn = f"unknown_readiness:{unknown_res}"
            if warn not in warnings:
                warnings.append(warn)

        simulated_used = (
            hosp.capabilities_simulated
            or (hosp.readiness.simulated if hosp.readiness is not None else True)
            or (hosp.prior.simulated if hosp.prior is not None else True)
        )

        explanation = _format_candidate_explanation(
            candidate_name=hosp.name,
            eta_minutes=route.eta_minutes,
            freshness_state=freshness.state,
            age_minutes=freshness.age_minutes,
            weight=freshness.weight,
            p_reported=reported.p_reported,
            limiting_resource=reported.limiting_resource,
            p_prior=p_prior,
            p_acceptance=p_acc,
            penalty_min=penalty_min,
            expected_time_min=expected_time,
        )

        scored.append(
            CandidateResult(
                hospital_id=hosp.hospital_id,
                hospital_name=hosp.name,
                rank=0,  # filled after deterministic sorting
                plan_role=None,
                eta_minutes=route.eta_minutes,
                distance_meters=route.distance_meters,
                freshness_state=freshness.state,
                report_age_minutes=freshness.age_minutes,
                freshness_weight=freshness.weight,
                p_reported=reported.p_reported,
                p_reported_components=reported.component_scores,
                limiting_resource=reported.limiting_resource,
                p_prior=p_prior,
                prior_successes=prior_succ,
                prior_trials=prior_trials,
                p_acceptance=p_acc,
                penalty_min=penalty_min,
                expected_time_min=expected_time,
                matched_capabilities=required_caps,
                warnings=tuple(warnings),
                explanation=explanation,
                simulated_data_used=simulated_used,
            )
        )

    scored.sort(key=lambda c: (c.expected_time_min, c.eta_minutes, c.hospital_id))
    ranked = [replace(c, rank=idx + 1) for idx, c in enumerate(scored)]

    plan_a_raw = ranked[0] if ranked else None
    plan_b_raw, corridor_note = _select_plan_b(ranked, routes_by_id, cfg)

    plan_a_id = plan_a_raw.hospital_id if plan_a_raw is not None else None
    plan_b_id = plan_b_raw.hospital_id if plan_b_raw is not None else None

    final_candidates: list[CandidateResult] = []
    final_plan_a: CandidateResult | None = None
    final_plan_b: CandidateResult | None = None
    for c in ranked:
        role: str | None = None
        if c.hospital_id == plan_a_id:
            role = "Plan A"
        elif c.hospital_id == plan_b_id:
            role = "Plan B"
        updated = replace(c, plan_role=role) if role is not None else c
        final_candidates.append(updated)
        if role == "Plan A":
            final_plan_a = updated
        elif role == "Plan B":
            final_plan_b = updated

    switch_rec = _evaluate_switch(
        current_plan_a_id=case.current_plan_a_id,
        ranked=final_candidates,
        excluded_by_id=excluded_by_id,
        switch_margin_min=cfg.expected_time.switch_margin_min,
    )

    return RankingResult(
        case_id=case.case_id,
        condition=case.condition,
        active_events=tuple(sorted(set(case.active_events))),
        config_version=cfg.version,
        evaluated_at=case.now,
        required_static_capabilities=required_caps,
        required_readiness_resources=required_resources,
        include_icu_readiness=include_icu,
        added_capabilities_from_events=added_caps,
        candidates=tuple(final_candidates),
        excluded=tuple(excluded),
        plan_a=final_plan_a,
        plan_b=final_plan_b,
        plan_a_vs_b_explanation=_format_plan_a_vs_b(final_plan_a, final_plan_b, corridor_note),
        plan_b_corridor_note=corridor_note,
        switch_recommendation=switch_rec,
        heuristic_disclaimer=HEURISTIC_DISCLAIMER,
    )

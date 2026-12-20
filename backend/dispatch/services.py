"""Application service layer connecting Django models, OSRM, and matching core.

Never duplicates or rewrites matching formulas: always calls `matching.rank_hospitals`
with an explicit timezone-aware timestamp, versioned config, and OSRM RouteEstimates.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime
from typing import Mapping

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from dispatch.models import (
    AuditEvent,
    ConfigVersion,
    DispatchCandidate,
    EmergencyCase,
    Hospital,
    RankingSnapshot,
    ReadinessReport,
)
from dispatch.osrm import OSRMClient, OSRMUnavailableError
from matching import (
    AcceptancePrior,
    CaseInput,
    HospitalRecord,
    IcuStatus,
    ReadinessReport as MatchingReadinessReport,
    ResourceStatus,
    RouteEstimate,
    config_from_dict,
    rank_hospitals,
)


class ActiveConfigMissingError(RuntimeError):
    """Raised when no active ConfigVersion exists in PostgreSQL."""


def _map_icu_status(value: str) -> IcuStatus:
    return IcuStatus(value) if value in IcuStatus._value2member_map_ else IcuStatus.UNKNOWN


def _map_resource_status(value: str) -> ResourceStatus:
    return ResourceStatus(value) if value in ResourceStatus._value2member_map_ else ResourceStatus.UNKNOWN


def _latest_readiness(hospital: Hospital) -> ReadinessReport | None:
    return hospital.readiness_reports.order_by("-reported_at", "-id").first()


def get_active_config_version() -> ConfigVersion:
    cfg = ConfigVersion.objects.filter(is_active=True).order_by("-created_at", "-id").first()
    if cfg is None:
        raise ActiveConfigMissingError(
            "No active ConfigVersion found. Run `python manage.py seed_demo` first."
        )
    return cfg


def _get_default_osrm_client() -> OSRMClient:
    return OSRMClient(
        base_url=settings.OSRM_BASE_URL,
        timeout_seconds=settings.OSRM_TIMEOUT_SECONDS,
    )


def run_case_ranking(
    case: EmergencyCase,
    actor,
    *,
    now: datetime | None = None,
    idempotency_key: str | None = None,
    osrm_client: OSRMClient | None = None,
) -> tuple[RankingSnapshot, bool]:
    """Run ranking for `case` via the pure-Python matcher and persist snapshot + audit.

    Returns `(snapshot, created)` where `created=False` when replaying an idempotency key.
    Raises `OSRMUnavailableError` without fabricating any ranking if routing fails.
    """
    if idempotency_key:
        existing = (
            RankingSnapshot.objects.filter(idempotency_key=idempotency_key, case=case)
            .select_related("config_version", "plan_a_hospital", "plan_b_hospital")
            .first()
        )
        if existing is not None:
            return existing, False

    eval_time = now if now is not None else timezone.now()
    if eval_time.tzinfo is None or eval_time.utcoffset() is None:
        raise ValueError("Ranking evaluation timestamp must be timezone-aware.")

    config_obj = get_active_config_version()
    matching_cfg = config_from_dict(config_obj.payload)

    hospitals = list(
        Hospital.objects.filter(active=True)
        .prefetch_related("capabilities", "readiness_reports")
        .order_by("code")
    )
    hospitals_by_code = {h.code: h for h in hospitals}

    client = osrm_client if osrm_client is not None else _get_default_osrm_client()
    try:
        osrm_routes = client.fetch_routes_for_hospitals(
            origin_lat=case.pickup_lat,
            origin_lon=case.pickup_lon,
            hospitals=hospitals,
        )
    except OSRMUnavailableError as exc:
        with transaction.atomic():
            case.status = EmergencyCase.Status.ROUTING_ERROR
            case.save(update_fields=["status", "updated_at"])
            AuditEvent.objects.create(
                event_type="RANKING_FAILED_OSRM_UNAVAILABLE",
                actor=actor if getattr(actor, "is_authenticated", False) else None,
                actor_label=getattr(actor, "username", "system"),
                case=case,
                object_type="EmergencyCase",
                object_id=case.case_id,
                timestamp=eval_time,
                payload={
                    "error_code": "OSRM_UNAVAILABLE",
                    "detail": str(exc),
                    "config_version": config_obj.version,
                },
            )
        raise

    hospital_records: list[HospitalRecord] = []
    route_estimates: list[RouteEstimate] = []
    input_hospitals_snapshot: list[dict] = []

    for hosp in hospitals:
        static_caps = frozenset(
            cap.capability_code for cap in hosp.capabilities.all() if cap.is_available
        )
        latest = _latest_readiness(hosp)
        matching_readiness = None
        readiness_snap = None
        if latest is not None:
            res_map = {
                str(k): _map_resource_status(str(v))
                for k, v in (latest.resource_statuses or {}).items()
            }
            matching_readiness = MatchingReadinessReport(
                reported_at=latest.reported_at,
                updated_by=latest.updated_by,
                icu_status=_map_icu_status(latest.icu_status),
                specialist_status=_map_resource_status(latest.specialist_status),
                resource_statuses=res_map,
                simulated=latest.simulated,
            )
            readiness_snap = {
                "report_id": latest.pk,
                "icu_status": latest.icu_status,
                "specialist_status": latest.specialist_status,
                "resource_statuses": dict(latest.resource_statuses or {}),
                "reported_at": latest.reported_at.isoformat(),
                "updated_by": latest.updated_by,
                "simulated": latest.simulated,
            }

        prior = AcceptancePrior(
            successes=hosp.prior_successes,
            trials=hosp.prior_trials,
            simulated=hosp.prior_simulated,
        )
        route = osrm_routes[hosp.code]

        hospital_records.append(
            HospitalRecord(
                hospital_id=hosp.code,
                name=hosp.name,
                lat=hosp.lat,
                lon=hosp.lon,
                static_capabilities=static_caps,
                readiness=matching_readiness,
                prior=prior,
                capabilities_simulated=True,
            )
        )
        route_estimates.append(
            RouteEstimate(
                hospital_id=hosp.code,
                eta_minutes=route.eta_minutes,
                distance_meters=route.distance_meters,
                geometry=route.geometry,
            )
        )
        input_hospitals_snapshot.append(
            {
                "hospital_code": hosp.code,
                "static_capabilities": sorted(static_caps),
                "readiness": readiness_snap,
                "prior": {
                    "successes": hosp.prior_successes,
                    "trials": hosp.prior_trials,
                    "simulated": hosp.prior_simulated,
                },
                "osrm_route": {
                    "eta_minutes": route.eta_minutes,
                    "distance_meters": route.distance_meters,
                    "geometry_point_count": len(route.geometry),
                },
            }
        )

    case_input = CaseInput(
        case_id=case.case_id,
        condition=case.condition,
        now=eval_time,
        active_events=tuple(case.active_events or []),
        current_plan_a_id=case.selected_hospital.code if case.selected_hospital_id else None,
        excluded_hospital_ids=frozenset(case.excluded_hospital_ids or []),
        hospital_exclusion_reasons=dict(case.hospital_exclusion_reasons or {}),
    )

    result = rank_hospitals(
        case=case_input,
        hospitals=hospital_records,
        routes=route_estimates,
        config=matching_cfg,
    )

    input_snapshot = {
        "evaluated_at": eval_time.isoformat(),
        "pickup_lat": case.pickup_lat,
        "pickup_lon": case.pickup_lon,
        "condition": case.condition,
        "active_events": list(result.active_events),
        "excluded_hospital_ids": sorted(case_input.excluded_hospital_ids),
        "hospital_exclusion_reasons": dict(case_input.hospital_exclusion_reasons),
        "config_version": config_obj.version,
        "config_sha256": config_obj.sha256,
        "eta_source": "self-hosted OSRM static free-flow OSM network (no live traffic)",
        "hospitals": input_hospitals_snapshot,
    }

    plan_a_hosp = hospitals_by_code[result.plan_a.hospital_id] if result.plan_a else None
    plan_b_hosp = hospitals_by_code[result.plan_b.hospital_id] if result.plan_b else None
    corridor_note_dict = (
        asdict(result.plan_b_corridor_note) if result.plan_b_corridor_note is not None else None
    )
    switch_dict: Mapping = {
        **asdict(result.switch_recommendation),
        "action": result.switch_recommendation.action.value,
    }

    with transaction.atomic():
        snapshot = RankingSnapshot.objects.create(
            case=case,
            config_version=config_obj,
            evaluated_at=eval_time,
            plan_a_hospital=plan_a_hosp,
            plan_b_hospital=plan_b_hosp,
            plan_a_vs_b_explanation=result.plan_a_vs_b_explanation,
            plan_b_corridor_note=corridor_note_dict,
            switch_recommendation=dict(switch_dict),
            required_static_capabilities=list(result.required_static_capabilities),
            required_readiness_resources=list(result.required_readiness_resources),
            added_capabilities_from_events=list(result.added_capabilities_from_events),
            input_snapshot=input_snapshot,
            heuristic_disclaimer=result.heuristic_disclaimer,
            idempotency_key=idempotency_key,
            created_by=actor if getattr(actor, "is_authenticated", False) else None,
        )

        candidate_rows: list[DispatchCandidate] = []
        for cand in result.candidates:
            route = osrm_routes[cand.hospital_id]
            candidate_rows.append(
                DispatchCandidate(
                    snapshot=snapshot,
                    hospital=hospitals_by_code[cand.hospital_id],
                    is_eligible=True,
                    rank=cand.rank,
                    plan_role=cand.plan_role or "",
                    eta_minutes=cand.eta_minutes,
                    distance_meters=cand.distance_meters,
                    route_geometry=[list(pt) for pt in route.geometry],
                    freshness_state=cand.freshness_state.value,
                    report_age_minutes=cand.report_age_minutes,
                    freshness_weight=cand.freshness_weight,
                    p_reported=cand.p_reported,
                    p_reported_components=dict(cand.p_reported_components),
                    limiting_resource=cand.limiting_resource,
                    p_prior=cand.p_prior,
                    prior_successes=cand.prior_successes,
                    prior_trials=cand.prior_trials,
                    p_acceptance=cand.p_acceptance,
                    penalty_min=cand.penalty_min,
                    expected_time_min=cand.expected_time_min,
                    matched_capabilities=list(cand.matched_capabilities),
                    warnings=list(cand.warnings),
                    explanation=cand.explanation,
                    simulated_data_used=cand.simulated_data_used,
                )
            )
        for excl in result.excluded:
            route = osrm_routes.get(excl.hospital_id)
            candidate_rows.append(
                DispatchCandidate(
                    snapshot=snapshot,
                    hospital=hospitals_by_code[excl.hospital_id],
                    is_eligible=False,
                    rank=None,
                    plan_role="",
                    exclusion_codes=list(excl.exclusion_codes),
                    exclusion_reasons=list(excl.reasons),
                    eta_minutes=route.eta_minutes if route is not None else None,
                    distance_meters=route.distance_meters if route is not None else None,
                    route_geometry=[list(pt) for pt in route.geometry] if route is not None else [],
                    simulated_data_used=True,
                )
            )
        DispatchCandidate.objects.bulk_create(candidate_rows)

        case.status = (
            EmergencyCase.Status.RANKED
            if result.plan_a is not None
            else EmergencyCase.Status.NO_ELIGIBLE_HOSPITAL
        )
        case.save(update_fields=["status", "updated_at"])

        AuditEvent.objects.create(
            event_type="RANKING_COMPLETED",
            actor=actor if getattr(actor, "is_authenticated", False) else None,
            actor_label=getattr(actor, "username", "system"),
            case=case,
            object_type="RankingSnapshot",
            object_id=str(snapshot.pk),
            timestamp=eval_time,
            idempotency_key=f"audit:rank:{idempotency_key}" if idempotency_key else None,
            payload={
                "config_version": config_obj.version,
                "config_sha256": config_obj.sha256,
                "eligible_count": len(result.candidates),
                "excluded_count": len(result.excluded),
                "plan_a": plan_a_hosp.code if plan_a_hosp else None,
                "plan_b": plan_b_hosp.code if plan_b_hosp else None,
                "switch_action": result.switch_recommendation.action.value,
            },
        )

    return snapshot, True

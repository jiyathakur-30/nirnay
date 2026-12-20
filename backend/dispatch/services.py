"""Application service layer connecting Django models, OSRM, and matching core.

Never duplicates or rewrites matching formulas: always calls `matching.rank_hospitals`
with an explicit timezone-aware timestamp, versioned config, and OSRM RouteEstimates.
"""

from __future__ import annotations

from dataclasses import asdict
from datetime import datetime, timedelta
from typing import Mapping

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from dispatch.models import (
    AuditEvent,
    ConfigVersion,
    CrewEvent,
    DispatchCandidate,
    DispatchDecision,
    EmergencyCase,
    FallbackProposal,
    Hospital,
    HospitalReliabilityOutcome,
    PreAlert,
    RankingSnapshot,
    ReadinessFeedbackFlag,
    ReadinessReport,
    UserProfile,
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
    compute_p_prior,
    config_from_dict,
    rank_hospitals,
)


class ActiveConfigMissingError(RuntimeError):
    """Raised when no active ConfigVersion exists in PostgreSQL."""


class PreAlertWorkflowError(RuntimeError):
    """Structured workflow error carrying an HTTP-friendly code and status."""

    def __init__(self, code: str, message: str, http_status: int = 400) -> None:
        super().__init__(message)
        self.code = code
        self.message = message
        self.http_status = http_status


# Strict Spec §9.1 minimum pre-alert payload whitelist (zero patient PII).
MINIMUM_PRE_ALERT_KEYS = frozenset(
    {
        "case_id",
        "condition",
        "severity",
        "age_band",
        "structured_vitals",
        "required_capabilities",
        "eta_minutes",
        "ambulance_ref",
        "case_ref",
    }
)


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
    origin_lat: float | None = None,
    origin_lon: float | None = None,
    origin_source: str = "pickup",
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

    eval_origin_lat = float(origin_lat) if origin_lat is not None else case.pickup_lat
    eval_origin_lon = float(origin_lon) if origin_lon is not None else case.pickup_lon

    client = osrm_client if osrm_client is not None else _get_default_osrm_client()
    try:
        osrm_routes = client.fetch_routes_for_hospitals(
            origin_lat=eval_origin_lat,
            origin_lon=eval_origin_lon,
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
        "origin_source": origin_source,
        "origin_lat": eval_origin_lat,
        "origin_lon": eval_origin_lon,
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


def _build_minimum_pre_alert_payload(
    case: EmergencyCase,
    snapshot: RankingSnapshot,
    plan_a_candidate: DispatchCandidate,
) -> dict:
    """Build strictly minimal pre-alert payload per Spec §9.1 (no PII fields)."""
    payload = {
        "case_id": case.case_id,
        "condition": case.condition,
        "severity": case.severity,
        "age_band": case.age_band,
        "structured_vitals": dict(case.structured_vitals or {}),
        "required_capabilities": list(snapshot.required_static_capabilities or []),
        "eta_minutes": (
            round(float(plan_a_candidate.eta_minutes), 2)
            if plan_a_candidate.eta_minutes is not None
            else None
        ),
        "ambulance_ref": case.ambulance.call_sign if case.ambulance_id else None,
        "case_ref": case.case_id,
    }
    extra = set(payload.keys()) - MINIMUM_PRE_ALERT_KEYS
    if extra:
        raise PreAlertWorkflowError("INVALID_PAYLOAD", f"Disallowed payload keys: {sorted(extra)}", 500)
    return payload


def expire_overdue_pre_alerts(
    *,
    now: datetime | None = None,
    case: EmergencyCase | None = None,
    hospital: Hospital | None = None,
) -> list[PreAlert]:
    """Lazy-expiry timeout sweep (no Celery/Redis/WebSockets).

    Transitions overdue PENDING pre-alerts to NO_REPLY without classifying them
    as capacity declines, without switching destinations, and without altering
    ambulance movement/status.
    """
    check_time = now if now is not None else timezone.now()
    expired: list[PreAlert] = []
    with transaction.atomic():
        qs = PreAlert.objects.select_for_update(of=("self",)).select_related("case", "hospital").filter(
            response_state=PreAlert.ResponseState.PENDING,
            timeout_at__lte=check_time,
        )
        if case is not None:
            qs = qs.filter(case=case)
        if hospital is not None:
            qs = qs.filter(hospital=hospital)

        for alert in qs:
            alert.response_state = PreAlert.ResponseState.NO_REPLY
            alert.response_reason = ""
            alert.responded_at = check_time
            alert.save(update_fields=["response_state", "response_reason", "responded_at", "updated_at"])

            # Never alter ambulance status or selected_hospital on timeout!
            parent_case = alert.case
            if parent_case.status == EmergencyCase.Status.PRE_ALERT_SENT:
                parent_case.status = EmergencyCase.Status.NO_REPLY
                parent_case.save(update_fields=["status", "updated_at"])

            AuditEvent.objects.get_or_create(
                idempotency_key=f"audit:timeout:{alert.pk}",
                defaults={
                    "event_type": "PRE_ALERT_TIMED_OUT_NO_REPLY",
                    "actor": None,
                    "actor_label": "system_timeout",
                    "case": parent_case,
                    "object_type": "PreAlert",
                    "object_id": str(alert.pk),
                    "timestamp": check_time,
                    "payload": {
                        "hospital_code": alert.hospital.code,
                        "plan_role": alert.plan_role,
                        "response_state": PreAlert.ResponseState.NO_REPLY,
                        "classified_as_capacity_decline": False,
                        "destination_changed": False,
                        "ambulance_held": False,
                        "timeout_seconds": alert.timeout_seconds,
                    },
                },
            )
            expired.append(alert)

    # After NO_REPLY is durably saved, prepare a dispatcher-reviewable Plan B proposal
    # without contacting Plan B, changing destination, or holding the ambulance.
    for alert in expired:
        try:
            _trigger_fallback_proposal(alert, actor=None, now=check_time)
        except OSRMUnavailableError:
            pass
    return expired


def confirm_plan_a(
    case: EmergencyCase,
    actor,
    *,
    acknowledge_unverified: bool = False,
    idempotency_key: str | None = None,
    now: datetime | None = None,
) -> tuple[PreAlert, bool]:
    """Dispatcher confirms Plan A and creates exactly one Plan A PreAlert.

    Never alters ambulance movement/status and never contacts Plan B.
    """
    if idempotency_key:
        existing_by_key = (
            PreAlert.objects.filter(idempotency_key=idempotency_key)
            .select_related("case", "hospital", "snapshot")
            .first()
        )
        if existing_by_key is not None:
            if existing_by_key.case_id != case.pk:
                raise PreAlertWorkflowError(
                    "IDEMPOTENCY_KEY_CONFLICT",
                    "Idempotency key already used for a different case.",
                    409,
                )
            return existing_by_key, False

    eval_time = now if now is not None else timezone.now()
    with transaction.atomic():
        locked_case = EmergencyCase.objects.select_for_update(of=("self",)).select_related("ambulance").get(pk=case.pk)

        existing_plan_a = (
            PreAlert.objects.filter(case=locked_case, plan_role="Plan A")
            .select_related("case", "hospital", "snapshot")
            .first()
        )
        if existing_plan_a is not None:
            return existing_plan_a, False

        snapshot = (
            RankingSnapshot.objects.filter(case=locked_case)
            .select_related("config_version", "plan_a_hospital")
            .order_by("-created_at", "-id")
            .first()
        )
        if snapshot is None or snapshot.plan_a_hospital_id is None:
            raise PreAlertWorkflowError(
                "NO_PLAN_A",
                "Cannot confirm Plan A: no ranked eligible hospital exists for this case.",
                400,
            )

        plan_a_cand = (
            DispatchCandidate.objects.filter(snapshot=snapshot, hospital=snapshot.plan_a_hospital)
            .select_related("hospital")
            .first()
        )
        if plan_a_cand is None:
            raise PreAlertWorkflowError("NO_PLAN_A", "Plan A candidate record missing.", 500)

        if plan_a_cand.freshness_state == "UNVERIFIED" and not acknowledge_unverified:
            raise PreAlertWorkflowError(
                "UNVERIFIED_ACK_REQUIRED",
                "Plan A readiness is UNVERIFIED. Explicit acknowledgement is required before confirmation.",
                400,
            )

        workflow_cfg = snapshot.config_version.payload.get("workflow", {})
        timeout_seconds = int(workflow_cfg.get("pre_alert_timeout_sec", 60))
        timeout_at = eval_time + timedelta(seconds=timeout_seconds)

        payload = _build_minimum_pre_alert_payload(locked_case, snapshot, plan_a_cand)

        decision = DispatchDecision.objects.create(
            case=locked_case,
            selected_hospital=snapshot.plan_a_hospital,
            decision_type=DispatchDecision.DecisionType.CONFIRM_PLAN_A,
            dispatcher=actor,
            unverified_acknowledged=bool(acknowledge_unverified),
            timestamp=eval_time,
            idempotency_key=f"decision:{idempotency_key}" if idempotency_key else None,
        )

        pre_alert = PreAlert.objects.create(
            case=locked_case,
            hospital=snapshot.plan_a_hospital,
            snapshot=snapshot,
            plan_role="Plan A",
            payload=payload,
            sent_at=eval_time,
            timeout_at=timeout_at,
            timeout_seconds=timeout_seconds,
            response_state=PreAlert.ResponseState.PENDING,
            unverified_acknowledged=bool(acknowledge_unverified),
            idempotency_key=idempotency_key,
            simulated=True,
        )

        # Assign selected_hospital & case status ONLY — ambulance status is strictly untouched!
        locked_case.selected_hospital = snapshot.plan_a_hospital
        locked_case.status = EmergencyCase.Status.PRE_ALERT_SENT
        locked_case.save(update_fields=["selected_hospital", "status", "updated_at"])

        # Seed simulated ambulance route geometry from the actual OSRM Plan A route (never changes status).
        if locked_case.ambulance_id and plan_a_cand.route_geometry:
            amb = locked_case.ambulance
            geom = list(plan_a_cand.route_geometry)
            amb.route_geometry = geom
            amb.route_destination = snapshot.plan_a_hospital
            amb.route_progress_index = 0
            amb.route_progress_pct = 0.0
            amb.current_lon = float(geom[0][0])
            amb.current_lat = float(geom[0][1])
            amb.save(
                update_fields=[
                    "route_geometry",
                    "route_destination",
                    "route_progress_index",
                    "route_progress_pct",
                    "current_lon",
                    "current_lat",
                    "updated_at",
                ]
            )

        AuditEvent.objects.create(
            event_type="PLAN_A_CONFIRMED",
            actor=actor,
            actor_label=actor.username,
            case=locked_case,
            object_type="DispatchDecision",
            object_id=str(decision.pk),
            timestamp=eval_time,
            idempotency_key=f"audit:confirm:{idempotency_key}" if idempotency_key else None,
            payload={
                "hospital_code": snapshot.plan_a_hospital.code,
                "snapshot_id": snapshot.pk,
                "unverified_acknowledged": bool(acknowledge_unverified),
                "ambulance_held": False,
            },
        )
        AuditEvent.objects.create(
            event_type="PRE_ALERT_CREATED",
            actor=actor,
            actor_label=actor.username,
            case=locked_case,
            object_type="PreAlert",
            object_id=str(pre_alert.pk),
            timestamp=eval_time,
            idempotency_key=f"audit:prealert:{idempotency_key}" if idempotency_key else None,
            payload={
                "hospital_code": snapshot.plan_a_hospital.code,
                "plan_role": "Plan A",
                "timeout_seconds": timeout_seconds,
                "timeout_at": timeout_at.isoformat(),
                "payload_keys": sorted(payload.keys()),
                "simulated": True,
            },
        )

    return pre_alert, True


def respond_to_pre_alert(
    pre_alert_id: int,
    actor,
    *,
    action: str,
    reason: str | None = None,
    note: str = "",
    idempotency_key: str | None = None,
    now: datetime | None = None,
) -> tuple[PreAlert, bool]:
    """Record an authorised hospital's Accept or Decline response.

    Enforces hospital ownership, blocks manual NO_REPLY, requires CAPACITY/CAPABILITY
    reason for Decline, rejects duplicate or post-timeout responses, and never alters
    ambulance status or destination.
    """
    eval_time = now if now is not None else timezone.now()
    # First sweep overdue pre-alerts so timed-out alerts cannot be answered late.
    expire_overdue_pre_alerts(now=eval_time)

    try:
        profile = actor.profile
    except UserProfile.DoesNotExist:
        profile = None

    if profile is None or profile.role != UserProfile.Role.HOSPITAL or profile.hospital_id is None:
        raise PreAlertWorkflowError("FORBIDDEN", "Only assigned hospital users may respond to pre-alerts.", 403)

    norm_action = (action or "").strip().upper()
    norm_reason = (reason or "").strip().upper()

    if norm_action == "NO_REPLY":
        raise PreAlertWorkflowError(
            "MANUAL_NO_REPLY_FORBIDDEN",
            "No Reply is a system timeout state and cannot be submitted manually.",
            400,
        )
    if norm_action not in {"ACCEPT", "DECLINE"}:
        raise PreAlertWorkflowError(
            "INVALID_ACTION",
            "Action must be ACCEPT or DECLINE.",
            400,
        )
    if norm_action == "DECLINE" and norm_reason not in {"CAPACITY", "CAPABILITY"}:
        raise PreAlertWorkflowError(
            "INVALID_DECLINE_REASON",
            "Decline requires a valid reason: CAPACITY or CAPABILITY.",
            400,
        )

    with transaction.atomic():
        alert = (
            PreAlert.objects.select_for_update(of=("self",))
            .select_related("case", "hospital", "snapshot")
            .filter(pk=pre_alert_id)
            .first()
        )
        if alert is None:
            raise PreAlertWorkflowError("NOT_FOUND", "Pre-alert not found.", 404)

        if alert.hospital_id != profile.hospital_id:
            raise PreAlertWorkflowError(
                "WRONG_HOSPITAL",
                "You cannot respond to a pre-alert assigned to another hospital.",
                403,
            )

        # Idempotent replay if the same key was already recorded for this response
        if idempotency_key:
            replayed = AuditEvent.objects.filter(
                idempotency_key=f"audit:response:{idempotency_key}",
                object_type="PreAlert",
                object_id=str(alert.pk),
            ).exists()
            if replayed:
                return alert, False

        if alert.response_state == PreAlert.ResponseState.NO_REPLY:
            raise PreAlertWorkflowError(
                "PRE_ALERT_TIMED_OUT",
                "This pre-alert has timed out (No Reply) and can no longer be answered.",
                409,
            )
        if alert.response_state != PreAlert.ResponseState.PENDING:
            raise PreAlertWorkflowError(
                "ALREADY_RESPONDED",
                f"This pre-alert already has a recorded response ({alert.response_state}).",
                409,
            )

        clean_note = (note or "").strip()[:240]
        if norm_action == "ACCEPT":
            new_state = PreAlert.ResponseState.ACCEPTED
            stored_reason = ""
            case_status = EmergencyCase.Status.ACCEPTED
            event_type = "HOSPITAL_ACCEPTED"
        elif norm_reason == "CAPACITY":
            new_state = PreAlert.ResponseState.DECLINED_CAPACITY
            stored_reason = "CAPACITY"
            case_status = EmergencyCase.Status.DECLINED_CAPACITY
            event_type = "HOSPITAL_DECLINED_CAPACITY"
        else:
            new_state = PreAlert.ResponseState.DECLINED_CAPABILITY
            stored_reason = "CAPABILITY"
            case_status = EmergencyCase.Status.DECLINED_CAPABILITY
            event_type = "HOSPITAL_DECLINED_CAPABILITY"

        alert.response_state = new_state
        alert.response_reason = stored_reason
        alert.response_note = clean_note
        alert.responded_by = actor
        alert.responded_at = eval_time
        alert.save(
            update_fields=[
                "response_state",
                "response_reason",
                "response_note",
                "responded_by",
                "responded_at",
                "updated_at",
            ]
        )

        # Never modify ambulance status or auto-switch selected_hospital!
        parent_case = alert.case
        parent_case.status = case_status
        parent_case.save(update_fields=["status", "updated_at"])

        AuditEvent.objects.create(
            event_type=event_type,
            actor=actor,
            actor_label=actor.username,
            case=parent_case,
            object_type="PreAlert",
            object_id=str(alert.pk),
            timestamp=eval_time,
            idempotency_key=f"audit:response:{idempotency_key}" if idempotency_key else None,
            payload={
                "hospital_code": alert.hospital.code,
                "plan_role": alert.plan_role,
                "response_state": new_state,
                "response_reason": stored_reason or None,
                "response_note": clean_note or None,
                "destination_changed": False,
                "ambulance_held": False,
            },
        )

    # Record simulated reliability outcome & feedback flags (NEVER on NO_REPLY timeout).
    _record_feedback_and_outcome_for_response(alert, actor=actor, now=eval_time)

    # After recording a decline, prepare a dispatcher-reviewable Plan B proposal
    # without contacting Plan B, changing destination, or holding the ambulance.
    if new_state in {
        PreAlert.ResponseState.DECLINED_CAPACITY,
        PreAlert.ResponseState.DECLINED_CAPABILITY,
    }:
        try:
            _trigger_fallback_proposal(alert, actor=actor, now=eval_time)
        except OSRMUnavailableError:
            pass

    return alert, True


_EXCLUSION_KEY_BY_RESPONSE_STATE = {
    PreAlert.ResponseState.DECLINED_CAPACITY: "decline_capacity",
    PreAlert.ResponseState.DECLINED_CAPABILITY: "decline_capability",
    PreAlert.ResponseState.NO_REPLY: "no_reply_timeout",
}

_TRIGGER_LABEL_BY_STATE = {
    PreAlert.ResponseState.DECLINED_CAPACITY: "declined for capacity",
    PreAlert.ResponseState.DECLINED_CAPABILITY: "declined for capability",
    PreAlert.ResponseState.NO_REPLY: "did not reply before timeout (not classified as a capacity decline)",
}


def _trigger_fallback_proposal(
    trigger_alert: PreAlert,
    *,
    actor=None,
    now: datetime | None = None,
    osrm_client: OSRMClient | None = None,
) -> FallbackProposal:
    """Re-rank without the declined/timed-out hospital and persist a PENDING proposal.

    Never contacts Plan B, never changes `case.selected_hospital`, and never alters
    ambulance status. Safe to call repeatedly (idempotent per `trigger_alert`).
    """
    existing = (
        FallbackProposal.objects.filter(trigger_pre_alert=trigger_alert)
        .select_related(
            "case",
            "previous_hospital",
            "proposed_hospital",
            "previous_snapshot",
            "reranked_snapshot",
        )
        .first()
    )
    if existing is not None:
        return existing

    if trigger_alert.response_state not in _EXCLUSION_KEY_BY_RESPONSE_STATE:
        raise PreAlertWorkflowError(
            "NOT_FALLBACK_TRIGGER",
            f"Pre-alert state '{trigger_alert.response_state}' does not trigger a fallback proposal.",
            400,
        )

    eval_time = now if now is not None else timezone.now()
    excl_key = _EXCLUSION_KEY_BY_RESPONSE_STATE[trigger_alert.response_state]
    trigger_label = _TRIGGER_LABEL_BY_STATE[trigger_alert.response_state]
    prev_hosp = trigger_alert.hospital
    prev_snapshot = trigger_alert.snapshot
    parent_case = trigger_alert.case

    # Record per-case exclusion with exact typed reason BEFORE calling the matcher.
    excluded_ids = list(parent_case.excluded_hospital_ids or [])
    if prev_hosp.code not in excluded_ids:
        excluded_ids.append(prev_hosp.code)
    exclusion_reasons = dict(parent_case.hospital_exclusion_reasons or {})
    exclusion_reasons[prev_hosp.code] = excl_key
    parent_case.excluded_hospital_ids = sorted(set(excluded_ids))
    parent_case.hospital_exclusion_reasons = exclusion_reasons
    parent_case.save(update_fields=["excluded_hospital_ids", "hospital_exclusion_reasons", "updated_at"])

    # Remember pre-rerank status so re-ranking preserves DECLINED_*/NO_REPLY until dispatcher decides.
    pre_rerank_status = parent_case.status

    try:
        reranked_snapshot, _ = run_case_ranking(
            case=parent_case,
            actor=actor,
            now=eval_time,
            idempotency_key=f"fallback-rank:alert:{trigger_alert.pk}",
            osrm_client=osrm_client,
        )
    except OSRMUnavailableError as exc:
        AuditEvent.objects.get_or_create(
            idempotency_key=f"audit:fallback_osrm_fail:{trigger_alert.pk}",
            defaults={
                "event_type": "FALLBACK_RERANK_FAILED_OSRM_UNAVAILABLE",
                "actor": actor if getattr(actor, "is_authenticated", False) else None,
                "actor_label": getattr(actor, "username", "system_fallback"),
                "case": parent_case,
                "object_type": "PreAlert",
                "object_id": str(trigger_alert.pk),
                "timestamp": eval_time,
                "payload": {
                    "previous_hospital_code": prev_hosp.code,
                    "trigger_state": trigger_alert.response_state,
                    "detail": str(exc),
                },
            },
        )
        raise

    # Restore exact pre-rerank case status so the UI still clearly shows DECLINED_*/NO_REPLY
    # until the dispatcher explicitly approves or rejects the fallback proposal.
    if parent_case.status != pre_rerank_status and reranked_snapshot.plan_a_hospital_id is not None:
        parent_case.status = pre_rerank_status
        parent_case.save(update_fields=["status", "updated_at"])

    proposed_hosp = reranked_snapshot.plan_a_hospital
    proposed_cand = None
    if proposed_hosp is not None:
        proposed_cand = (
            DispatchCandidate.objects.filter(snapshot=reranked_snapshot, hospital=proposed_hosp)
            .first()
        )

    prev_plan_a = prev_snapshot.plan_a_hospital.code if (prev_snapshot and prev_snapshot.plan_a_hospital_id) else None
    prev_plan_b = prev_snapshot.plan_b_hospital.code if (prev_snapshot and prev_snapshot.plan_b_hospital_id) else None
    new_plan_a = proposed_hosp.code if proposed_hosp else None
    new_plan_b = reranked_snapshot.plan_b_hospital.code if reranked_snapshot.plan_b_hospital_id else None

    if proposed_hosp is not None and proposed_cand is not None:
        reason_text = (
            f"{prev_hosp.short_name} {trigger_label}. "
            f"{proposed_hosp.short_name} is proposed next at "
            f"{proposed_cand.expected_time_min:.1f} min expected "
            f"(ETA {proposed_cand.eta_minutes:.1f} min static, {proposed_cand.freshness_state}). "
            f"Awaiting dispatcher approval before contact."
        )
        prop_status = FallbackProposal.Status.PENDING
    else:
        reason_text = (
            f"{prev_hosp.short_name} {trigger_label}. "
            "No eligible backup hospital remains; manual dispatcher decision required."
        )
        prop_status = FallbackProposal.Status.NO_ELIGIBLE_HOSPITAL

    change_summary = {
        "excluded_hospital_code": prev_hosp.code,
        "exclusion_reason_key": excl_key,
        "previous_plan_a": prev_plan_a,
        "previous_plan_b": prev_plan_b,
        "new_plan_a": new_plan_a,
        "new_plan_b": new_plan_b,
        "classified_as_capacity_decline": trigger_alert.response_state == PreAlert.ResponseState.DECLINED_CAPACITY,
    }

    with transaction.atomic():
        proposal, created = FallbackProposal.objects.get_or_create(
            trigger_pre_alert=trigger_alert,
            defaults={
                "case": parent_case,
                "trigger_state": trigger_alert.response_state,
                "previous_hospital": prev_hosp,
                "proposed_hospital": proposed_hosp,
                "previous_snapshot": prev_snapshot,
                "reranked_snapshot": reranked_snapshot,
                "proposed_eta_minutes": proposed_cand.eta_minutes if proposed_cand else None,
                "proposed_expected_time_min": proposed_cand.expected_time_min if proposed_cand else None,
                "proposed_freshness_state": proposed_cand.freshness_state if proposed_cand else "",
                "reason": reason_text,
                "change_summary": change_summary,
                "status": prop_status,
            },
        )
        if created:
            AuditEvent.objects.create(
                event_type="PLAN_B_PROPOSED",
                actor=actor if getattr(actor, "is_authenticated", False) else None,
                actor_label=getattr(actor, "username", "system_fallback"),
                case=parent_case,
                object_type="FallbackProposal",
                object_id=str(proposal.pk),
                timestamp=eval_time,
                idempotency_key=f"audit:plan_b_proposed:{trigger_alert.pk}",
                payload={
                    "trigger_pre_alert_id": trigger_alert.pk,
                    "trigger_state": trigger_alert.response_state,
                    "previous_hospital_code": prev_hosp.code,
                    "proposed_hospital_code": new_plan_a,
                    "proposed_eta_minutes": proposal.proposed_eta_minutes,
                    "proposed_expected_time_min": proposal.proposed_expected_time_min,
                    "reranked_snapshot_id": reranked_snapshot.pk,
                    "change_summary": change_summary,
                    "contacted_plan_b": False,
                    "destination_changed": False,
                    "ambulance_held": False,
                },
            )
    return proposal


def prepare_fallback_for_case(
    case: EmergencyCase,
    actor,
    *,
    now: datetime | None = None,
    osrm_client: OSRMClient | None = None,
) -> FallbackProposal:
    """Explicit retry endpoint if a decline/timeout happened during an OSRM outage."""
    eval_time = now if now is not None else timezone.now()
    expire_overdue_pre_alerts(now=eval_time, case=case)

    latest_trigger = (
        PreAlert.objects.filter(
            case=case,
            is_superseded=False,
            response_state__in=list(_EXCLUSION_KEY_BY_RESPONSE_STATE.keys()),
        )
        .select_related("case", "hospital", "snapshot")
        .order_by("-sent_at", "-id")
        .first()
    )
    if latest_trigger is None:
        raise PreAlertWorkflowError(
            "NO_FALLBACK_TRIGGER",
            "No declined or timed-out active pre-alert requires fallback.",
            400,
        )
    return _trigger_fallback_proposal(
        latest_trigger,
        actor=actor,
        now=eval_time,
        osrm_client=osrm_client,
    )


def decide_fallback_proposal(
    proposal_id: int,
    actor,
    *,
    decision: str,
    reason: str = "",
    acknowledge_unverified: bool = False,
    idempotency_key: str | None = None,
    now: datetime | None = None,
) -> tuple[FallbackProposal, bool]:
    """Explicit dispatcher Approve or Reject decision for a Plan B fallback proposal.

    - Plan B is contacted and destination changes ONLY on explicit APPROVE with a reason.
    - Previous pre-alert is marked superseded without deleting its historical response.
    - Reject preserves current destination and records the rejection.
    - Ambulance status is never modified.
    """
    eval_time = now if now is not None else timezone.now()
    norm_decision = (decision or "").strip().upper()
    clean_reason = (reason or "").strip()[:240]

    if norm_decision not in {"APPROVE", "REJECT"}:
        raise PreAlertWorkflowError(
            "INVALID_DECISION",
            "Decision must be APPROVE or REJECT.",
            400,
        )
    if norm_decision == "APPROVE" and not clean_reason:
        raise PreAlertWorkflowError(
            "DECISION_REASON_REQUIRED",
            "A reason is required to approve a destination change.",
            400,
        )

    with transaction.atomic():
        proposal = (
            FallbackProposal.objects.select_for_update(of=("self",))
            .select_related(
                "case",
                "trigger_pre_alert",
                "previous_hospital",
                "proposed_hospital",
                "reranked_snapshot",
                "reranked_snapshot__config_version",
                "resulting_pre_alert",
            )
            .filter(pk=proposal_id)
            .first()
        )
        if proposal is None:
            raise PreAlertWorkflowError("NOT_FOUND", "Fallback proposal not found.", 404)

        if idempotency_key:
            replayed = AuditEvent.objects.filter(
                idempotency_key=f"audit:fallback_decision:{idempotency_key}",
                object_type="FallbackProposal",
                object_id=str(proposal.pk),
            ).exists()
            if replayed:
                return proposal, False

        if proposal.status != FallbackProposal.Status.PENDING:
            raise PreAlertWorkflowError(
                "PROPOSAL_ALREADY_DECIDED",
                f"Fallback proposal has already been resolved ({proposal.status}).",
                409,
            )

        parent_case = EmergencyCase.objects.select_for_update(of=("self",)).get(pk=proposal.case_id)

        if norm_decision == "REJECT":
            proposal.status = FallbackProposal.Status.REJECTED
            proposal.dispatcher_decision_reason = clean_reason
            proposal.decided_by = actor
            proposal.decided_at = eval_time
            proposal.save(
                update_fields=[
                    "status",
                    "dispatcher_decision_reason",
                    "decided_by",
                    "decided_at",
                    "updated_at",
                ]
            )
            DispatchDecision.objects.create(
                case=parent_case,
                selected_hospital=parent_case.selected_hospital or proposal.previous_hospital,
                decision_type=DispatchDecision.DecisionType.REJECT_FALLBACK,
                dispatcher=actor,
                reason=clean_reason,
                timestamp=eval_time,
                idempotency_key=f"decision:fallback:{idempotency_key}" if idempotency_key else None,
            )
            AuditEvent.objects.create(
                event_type="FALLBACK_REJECTED",
                actor=actor,
                actor_label=actor.username,
                case=parent_case,
                object_type="FallbackProposal",
                object_id=str(proposal.pk),
                timestamp=eval_time,
                idempotency_key=f"audit:fallback_decision:{idempotency_key}" if idempotency_key else None,
                payload={
                    "previous_hospital_code": proposal.previous_hospital.code,
                    "proposed_hospital_code": (
                        proposal.proposed_hospital.code if proposal.proposed_hospital_id else None
                    ),
                    "reason": clean_reason or None,
                    "destination_changed": False,
                    "ambulance_held": False,
                },
            )
            return proposal, True

        # ---- APPROVE path ----
        if proposal.proposed_hospital_id is None:
            raise PreAlertWorkflowError(
                "NO_PROPOSED_HOSPITAL",
                "No eligible backup hospital exists to approve.",
                400,
            )
        if proposal.proposed_freshness_state == "UNVERIFIED" and not acknowledge_unverified:
            raise PreAlertWorkflowError(
                "UNVERIFIED_ACK_REQUIRED",
                "Proposed Plan B readiness is UNVERIFIED. Explicit acknowledgement is required.",
                400,
            )

        proposed_cand = DispatchCandidate.objects.filter(
            snapshot=proposal.reranked_snapshot,
            hospital=proposal.proposed_hospital,
        ).first()
        if proposed_cand is None:
            raise PreAlertWorkflowError("CANDIDATE_MISSING", "Proposed candidate record missing.", 500)

        workflow_cfg = proposal.reranked_snapshot.config_version.payload.get("workflow", {})
        timeout_seconds = int(workflow_cfg.get("pre_alert_timeout_sec", 60))
        timeout_at = eval_time + timedelta(seconds=timeout_seconds)

        payload = _build_minimum_pre_alert_payload(
            parent_case, proposal.reranked_snapshot, proposed_cand
        )

        new_alert = PreAlert.objects.create(
            case=parent_case,
            hospital=proposal.proposed_hospital,
            snapshot=proposal.reranked_snapshot,
            plan_role="Plan B",
            payload=payload,
            sent_at=eval_time,
            timeout_at=timeout_at,
            timeout_seconds=timeout_seconds,
            response_state=PreAlert.ResponseState.PENDING,
            unverified_acknowledged=bool(acknowledge_unverified),
            idempotency_key=f"prealert:fallback:{proposal.pk}",
            simulated=True,
        )

        # Supersede previous active pre-alert WITHOUT overwriting its historical response_state!
        prev_alert = proposal.trigger_pre_alert
        if prev_alert is None:
            prev_alert = (
                PreAlert.objects.filter(case=parent_case, is_superseded=False)
                .exclude(pk=new_alert.pk)
                .order_by("-sent_at", "-id")
                .first()
            )
        if prev_alert is not None:
            prev_alert.is_superseded = True
            prev_alert.superseded_at = eval_time
            prev_alert.superseded_by = new_alert
            prev_alert.save(update_fields=["is_superseded", "superseded_at", "superseded_by", "updated_at"])

        # Update destination & case status ONLY — ambulance status strictly untouched!
        old_dest_code = parent_case.selected_hospital.code if parent_case.selected_hospital_id else None
        parent_case.selected_hospital = proposal.proposed_hospital
        parent_case.status = EmergencyCase.Status.PRE_ALERT_SENT
        parent_case.save(update_fields=["selected_hospital", "status", "updated_at"])

        # Update ambulance route geometry to approved destination using actual OSRM geometry (never status).
        if parent_case.ambulance_id and proposed_cand.route_geometry:
            amb = parent_case.ambulance
            geom = list(proposed_cand.route_geometry)
            amb.route_geometry = geom
            amb.route_destination = proposal.proposed_hospital
            amb.route_progress_index = 0
            amb.route_progress_pct = 0.0
            amb.current_lon = float(geom[0][0])
            amb.current_lat = float(geom[0][1])
            amb.save(
                update_fields=[
                    "route_geometry",
                    "route_destination",
                    "route_progress_index",
                    "route_progress_pct",
                    "current_lon",
                    "current_lat",
                    "updated_at",
                ]
            )

        proposal.status = FallbackProposal.Status.APPROVED
        proposal.dispatcher_decision_reason = clean_reason
        proposal.decided_by = actor
        proposal.decided_at = eval_time
        proposal.resulting_pre_alert = new_alert
        proposal.save(
            update_fields=[
                "status",
                "dispatcher_decision_reason",
                "decided_by",
                "decided_at",
                "resulting_pre_alert",
                "updated_at",
            ]
        )

        DispatchDecision.objects.create(
            case=parent_case,
            selected_hospital=proposal.proposed_hospital,
            decision_type=DispatchDecision.DecisionType.APPROVE_FALLBACK,
            dispatcher=actor,
            reason=clean_reason,
            unverified_acknowledged=bool(acknowledge_unverified),
            timestamp=eval_time,
            idempotency_key=f"decision:fallback:{idempotency_key}" if idempotency_key else None,
        )

        AuditEvent.objects.create(
            event_type="FALLBACK_APPROVED",
            actor=actor,
            actor_label=actor.username,
            case=parent_case,
            object_type="FallbackProposal",
            object_id=str(proposal.pk),
            timestamp=eval_time,
            idempotency_key=f"audit:fallback_decision:{idempotency_key}" if idempotency_key else None,
            payload={
                "previous_hospital_code": proposal.previous_hospital.code,
                "approved_hospital_code": proposal.proposed_hospital.code,
                "reason": clean_reason,
                "unverified_acknowledged": bool(acknowledge_unverified),
                "ambulance_held": False,
            },
        )
        AuditEvent.objects.create(
            event_type="DESTINATION_CHANGED",
            actor=actor,
            actor_label=actor.username,
            case=parent_case,
            object_type="EmergencyCase",
            object_id=parent_case.case_id,
            timestamp=eval_time,
            payload={
                "from_hospital_code": old_dest_code,
                "to_hospital_code": proposal.proposed_hospital.code,
                "reason": clean_reason,
                "approved_by": actor.username,
            },
        )
        if prev_alert is not None:
            AuditEvent.objects.create(
                event_type="PRE_ALERT_SUPERSEDED",
                actor=actor,
                actor_label=actor.username,
                case=parent_case,
                object_type="PreAlert",
                object_id=str(prev_alert.pk),
                timestamp=eval_time,
                payload={
                    "superseded_pre_alert_id": prev_alert.pk,
                    "preserved_response_state": prev_alert.response_state,
                    "superseded_by_pre_alert_id": new_alert.pk,
                },
            )
        AuditEvent.objects.create(
            event_type="PRE_ALERT_CREATED",
            actor=actor,
            actor_label=actor.username,
            case=parent_case,
            object_type="PreAlert",
            object_id=str(new_alert.pk),
            timestamp=eval_time,
            payload={
                "hospital_code": proposal.proposed_hospital.code,
                "plan_role": "Plan B",
                "timeout_seconds": timeout_seconds,
                "timeout_at": timeout_at.isoformat(),
                "payload_keys": sorted(payload.keys()),
                "simulated": True,
            },
        )

    return proposal, True


# ---- Phase 6: Crew Heavy-Bleeding Event, Rate-Limited Updates & Simulated Movement ----

ALLOWED_VITAL_KEYS = ("systolic_bp", "hr", "spo2", "avpu")


def _normalize_vitals(raw_vitals: Mapping | None) -> dict:
    """Ensure missing vitals are explicitly stored as 'Unknown' — never fabricated."""
    raw = dict(raw_vitals or {})
    normalized: dict = {}
    for key in ALLOWED_VITAL_KEYS:
        val = raw.get(key)
        if val is None or (isinstance(val, str) and val.strip() in {"", "Unknown", "unknown"}):
            normalized[key] = "Unknown"
        else:
            normalized[key] = val
    return normalized


def submit_crew_event(
    case: EmergencyCase,
    actor,
    *,
    event_type: str,
    vitals: Mapping | None = None,
    bleeding_control: str = "Unknown",
    tourniquet: str = "Unknown",
    crew_suggestion: str = "",
    idempotency_key: str | None = None,
    now: datetime | None = None,
    osrm_client: OSRMClient | None = None,
) -> tuple[CrewEvent, bool]:
    """Handle explicit crew-submitted Heavy Bleeding or Clinical Diversion event.

    - Only CREW users assigned to the case's ambulance may submit (never driver while driving).
    - Missing vitals stay explicitly 'Unknown'.
    - Duplicate submissions with the same idempotency key create only one event.
    - HEAVY_BLEEDING triggers re-ranking from the simulated current ambulance position
      via the Phase 1 pure-Python matcher and reuses FallbackProposal for dispatcher approval.
    - CLINICAL_DIVERSION records crew judgement without blocking or auto-switching.
    """
    try:
        profile = actor.profile
    except UserProfile.DoesNotExist:
        profile = None

    if profile is None or profile.role != UserProfile.Role.CREW:
        raise PreAlertWorkflowError("FORBIDDEN", "Only crew/attendant users may submit crew events.", 403)
    if profile.ambulance_id and case.ambulance_id and profile.ambulance_id != case.ambulance_id:
        raise PreAlertWorkflowError(
            "WRONG_AMBULANCE",
            "Crew account is not assigned to this case's ambulance.",
            403,
        )

    if idempotency_key:
        existing = (
            CrewEvent.objects.filter(idempotency_key=idempotency_key)
            .select_related("case", "ambulance", "previous_snapshot", "reranked_snapshot")
            .first()
        )
        if existing is not None:
            if existing.case_id != case.pk:
                raise PreAlertWorkflowError(
                    "IDEMPOTENCY_KEY_CONFLICT",
                    "Idempotency key already used for a different case.",
                    409,
                )
            return existing, False

    norm_type = (event_type or "").strip().upper()
    if norm_type not in {CrewEvent.EventType.HEAVY_BLEEDING, CrewEvent.EventType.CLINICAL_DIVERSION}:
        raise PreAlertWorkflowError(
            "INVALID_EVENT_TYPE",
            "Only HEAVY_BLEEDING or CLINICAL_DIVERSION events are supported.",
            400,
        )

    if bleeding_control not in {"Controlled", "Not Controlled", "Unknown"}:
        bleeding_control = "Unknown"
    if tourniquet not in {"Yes", "No", "Unknown"}:
        tourniquet = "Unknown"

    eval_time = now if now is not None else timezone.now()
    clean_vitals = _normalize_vitals(vitals)
    clean_suggestion = (crew_suggestion or "").strip()[:240]

    # Record-only clinical diversion (never blocks crew clinical judgement)
    if norm_type == CrewEvent.EventType.CLINICAL_DIVERSION:
        with transaction.atomic():
            locked_case = EmergencyCase.objects.select_for_update(of=("self",)).get(pk=case.pk)
            evt = CrewEvent.objects.create(
                case=locked_case,
                ambulance=locked_case.ambulance,
                submitted_by=actor,
                event_type=norm_type,
                vitals=clean_vitals,
                bleeding_control=bleeding_control,
                tourniquet=tourniquet,
                crew_suggestion=clean_suggestion,
                is_material=False,
                idempotency_key=idempotency_key,
                simulated=True,
            )
            if clean_suggestion:
                locked_case.clinical_diversion_note = clean_suggestion
                locked_case.save(update_fields=["clinical_diversion_note", "updated_at"])
            AuditEvent.objects.create(
                event_type="CREW_CLINICAL_DIVERSION_RECORDED",
                actor=actor,
                actor_label=actor.username,
                case=locked_case,
                object_type="CrewEvent",
                object_id=str(evt.pk),
                timestamp=eval_time,
                idempotency_key=f"audit:crew:{idempotency_key}" if idempotency_key else None,
                payload={
                    "vitals": clean_vitals,
                    "bleeding_control": bleeding_control,
                    "tourniquet": tourniquet,
                    "crew_suggestion": clean_suggestion or None,
                    "simulated": True,
                },
            )
        return evt, True

    # ---- HEAVY_BLEEDING material deterioration event ----
    with transaction.atomic():
        locked_case = EmergencyCase.objects.select_for_update(of=("self",)).select_related(
            "ambulance", "selected_hospital"
        ).get(pk=case.pk)
        prev_snapshot = (
            RankingSnapshot.objects.filter(case=locked_case)
            .select_related("plan_a_hospital", "plan_b_hospital")
            .order_by("-created_at", "-id")
            .first()
        )
        prev_status = locked_case.status
        active_events = list(locked_case.active_events or [])
        if "heavy_bleeding" not in active_events:
            active_events.append("heavy_bleeding")
        locked_case.active_events = active_events
        locked_case.save(update_fields=["active_events", "updated_at"])

        crew_evt = CrewEvent.objects.create(
            case=locked_case,
            ambulance=locked_case.ambulance,
            submitted_by=actor,
            event_type=norm_type,
            vitals=clean_vitals,
            bleeding_control=bleeding_control,
            tourniquet=tourniquet,
            crew_suggestion=clean_suggestion,
            is_material=True,
            previous_snapshot=prev_snapshot,
            idempotency_key=idempotency_key,
            simulated=True,
        )
        AuditEvent.objects.create(
            event_type="CREW_EVENT_SUBMITTED",
            actor=actor,
            actor_label=actor.username,
            case=locked_case,
            object_type="CrewEvent",
            object_id=str(crew_evt.pk),
            timestamp=eval_time,
            idempotency_key=f"audit:crew:{idempotency_key}" if idempotency_key else None,
            payload={
                "event_type": norm_type,
                "vitals": clean_vitals,
                "bleeding_control": bleeding_control,
                "tourniquet": tourniquet,
                "crew_suggestion": clean_suggestion or None,
                "simulated": True,
                "automatic_detection": False,
            },
        )

    # Re-rank from simulated current ambulance position (if linked) using Phase 1 matcher.
    if locked_case.ambulance_id:
        origin_lat = locked_case.ambulance.current_lat
        origin_lon = locked_case.ambulance.current_lon
        origin_source = "simulated_ambulance_position"
    else:
        origin_lat = locked_case.pickup_lat
        origin_lon = locked_case.pickup_lon
        origin_source = "pickup"

    reranked_snapshot, _ = run_case_ranking(
        case=locked_case,
        actor=actor,
        now=eval_time,
        idempotency_key=f"crew-event-rank:{crew_evt.pk}",
        osrm_client=osrm_client,
        origin_lat=origin_lat,
        origin_lon=origin_lon,
        origin_source=origin_source,
    )

    # Preserve active destination and prior case status — NEVER auto-switch destination!
    if locked_case.selected_hospital_id and locked_case.status != prev_status and reranked_snapshot.plan_a_hospital_id:
        locked_case.status = prev_status
        locked_case.save(update_fields=["status", "updated_at"])

    switch_rec = reranked_snapshot.switch_recommendation or {}
    switch_action = switch_rec.get("action")
    improvement_min = switch_rec.get("improvement_min")
    added_caps = list(reranked_snapshot.added_capabilities_from_events or [])
    prev_plan_a = prev_snapshot.plan_a_hospital.code if (prev_snapshot and prev_snapshot.plan_a_hospital_id) else None
    new_plan_a = reranked_snapshot.plan_a_hospital.code if reranked_snapshot.plan_a_hospital_id else None
    prev_plan_b = prev_snapshot.plan_b_hospital.code if (prev_snapshot and prev_snapshot.plan_b_hospital_id) else None
    new_plan_b = reranked_snapshot.plan_b_hospital.code if reranked_snapshot.plan_b_hospital_id else None

    change_summary = {
        "event_type": norm_type,
        "origin_source": origin_source,
        "origin_lat": origin_lat,
        "origin_lon": origin_lon,
        "added_capabilities": added_caps,
        "previous_plan_a": prev_plan_a,
        "new_plan_a": new_plan_a,
        "previous_plan_b": prev_plan_b,
        "new_plan_b": new_plan_b,
        "switch_action": switch_action,
        "improvement_min": improvement_min,
        "reason": switch_rec.get("reason", ""),
    }

    with transaction.atomic():
        crew_evt.reranked_snapshot = reranked_snapshot
        crew_evt.change_summary = change_summary
        crew_evt.save(update_fields=["reranked_snapshot", "change_summary"])

        AuditEvent.objects.create(
            event_type="CREW_EVENT_RERANKED",
            actor=actor,
            actor_label=actor.username,
            case=locked_case,
            object_type="RankingSnapshot",
            object_id=str(reranked_snapshot.pk),
            timestamp=eval_time,
            idempotency_key=f"audit:crew_rerank:{crew_evt.pk}",
            payload={
                "crew_event_id": crew_evt.pk,
                "previous_snapshot_id": prev_snapshot.pk if prev_snapshot else None,
                "reranked_snapshot_id": reranked_snapshot.pk,
                "change_summary": change_summary,
                "destination_changed": False,
            },
        )

        # Reuse Phase 5 FallbackProposal approval workflow when a switch should be reviewed.
        if switch_action in {"PROMPT_IMMEDIATE_SWITCH", "SUGGEST_SWITCH", "NO_ELIGIBLE_HOSPITAL"}:
            prev_hosp = locked_case.selected_hospital or (
                prev_snapshot.plan_a_hospital if prev_snapshot else None
            )
            proposed_hosp = reranked_snapshot.plan_a_hospital
            proposed_cand = (
                DispatchCandidate.objects.filter(snapshot=reranked_snapshot, hospital=proposed_hosp).first()
                if proposed_hosp is not None
                else None
            )
            if switch_action == "PROMPT_IMMEDIATE_SWITCH":
                trig_state = "HEAVY_BLEEDING_INELIGIBLE"
                prop_status = FallbackProposal.Status.PENDING
                caps_note = f" Added required: {', '.join(added_caps)}." if added_caps else ""
                prop_reason = (
                    f"Heavy bleeding reported. Current destination "
                    f"{prev_hosp.short_name if prev_hosp else '—'} is no longer eligible.{caps_note} "
                    f"{proposed_hosp.short_name if proposed_hosp else 'No hospital'} is proposed next."
                )
            elif switch_action == "SUGGEST_SWITCH":
                trig_state = "HEAVY_BLEEDING_IMPROVED"
                prop_status = FallbackProposal.Status.PENDING
                prop_reason = (
                    f"Heavy bleeding reported. {proposed_hosp.short_name} improves expected time "
                    f"by {float(improvement_min or 0):.1f} min (meets switch margin). "
                    "Awaiting dispatcher approval."
                )
            else:
                trig_state = "HEAVY_BLEEDING_INELIGIBLE"
                prop_status = FallbackProposal.Status.NO_ELIGIBLE_HOSPITAL
                prop_reason = (
                    "Heavy bleeding reported. No eligible hospital satisfies updated requirements; "
                    "manual dispatcher decision required."
                )

            if prev_hosp is not None:
                prop, prop_created = FallbackProposal.objects.get_or_create(
                    trigger_crew_event=crew_evt,
                    defaults={
                        "case": locked_case,
                        "trigger_state": trig_state,
                        "previous_hospital": prev_hosp,
                        "proposed_hospital": proposed_hosp,
                        "previous_snapshot": prev_snapshot,
                        "reranked_snapshot": reranked_snapshot,
                        "proposed_eta_minutes": proposed_cand.eta_minutes if proposed_cand else None,
                        "proposed_expected_time_min": proposed_cand.expected_time_min if proposed_cand else None,
                        "proposed_freshness_state": proposed_cand.freshness_state if proposed_cand else "",
                        "reason": prop_reason,
                        "change_summary": change_summary,
                        "status": prop_status,
                    },
                )
                if prop_created:
                    AuditEvent.objects.create(
                        event_type="PLAN_B_PROPOSED",
                        actor=actor,
                        actor_label=actor.username,
                        case=locked_case,
                        object_type="FallbackProposal",
                        object_id=str(prop.pk),
                        timestamp=eval_time,
                        idempotency_key=f"audit:crew_proposal:{crew_evt.pk}",
                        payload={
                            "trigger_crew_event_id": crew_evt.pk,
                            "trigger_state": trig_state,
                            "previous_hospital_code": prev_hosp.code,
                            "proposed_hospital_code": proposed_hosp.code if proposed_hosp else None,
                            "contacted_proposed_hospital": False,
                            "destination_changed": False,
                        },
                    )

    return crew_evt, True


def send_material_pre_alert_update(
    case: EmergencyCase,
    actor,
    *,
    idempotency_key: str | None = None,
    now: datetime | None = None,
) -> tuple[PreAlert, bool]:
    """Send a rate-limited material-change update ONLY to the current active hospital."""
    eval_time = now if now is not None else timezone.now()
    if not case.selected_hospital_id:
        raise PreAlertWorkflowError(
            "NO_ACTIVE_HOSPITAL",
            "No active destination hospital has been confirmed for this case.",
            400,
        )

    cfg_obj = get_active_config_version()
    rate_limit_sec = int(cfg_obj.payload.get("workflow", {}).get("material_update_rate_limit_sec", 60))

    with transaction.atomic():
        locked_case = EmergencyCase.objects.select_for_update(of=("self",)).select_related(
            "selected_hospital", "ambulance"
        ).get(pk=case.pk)

        if idempotency_key:
            existing = PreAlert.objects.filter(idempotency_key=idempotency_key).first()
            if existing is not None:
                return existing, False

        latest_to_current = (
            PreAlert.objects.filter(case=locked_case, hospital=locked_case.selected_hospital)
            .order_by("-sent_at", "-id")
            .first()
        )
        if latest_to_current is not None:
            elapsed = (eval_time - latest_to_current.sent_at).total_seconds()
            if elapsed < rate_limit_sec:
                retry_after = max(1, int(rate_limit_sec - elapsed))
                AuditEvent.objects.create(
                    event_type="MATERIAL_PRE_ALERT_UPDATE_RATE_LIMITED",
                    actor=actor,
                    actor_label=actor.username,
                    case=locked_case,
                    object_type="Hospital",
                    object_id=locked_case.selected_hospital.code,
                    timestamp=eval_time,
                    payload={
                        "elapsed_seconds": round(elapsed, 1),
                        "rate_limit_seconds": rate_limit_sec,
                        "retry_after_seconds": retry_after,
                    },
                )
                err = PreAlertWorkflowError(
                    "RATE_LIMITED",
                    f"Material update rate-limited: wait {retry_after}s before sending another update to {locked_case.selected_hospital.short_name}.",
                    429,
                )
                err.retry_after_seconds = retry_after
                raise err

        latest_snap = (
            RankingSnapshot.objects.filter(case=locked_case)
            .order_by("-created_at", "-id")
            .first()
        )
        cand = (
            DispatchCandidate.objects.filter(snapshot=latest_snap, hospital=locked_case.selected_hospital).first()
            if latest_snap is not None
            else None
        )
        if latest_snap is None or cand is None:
            raise PreAlertWorkflowError("SNAPSHOT_MISSING", "No ranking snapshot available for update.", 400)

        payload = _build_minimum_pre_alert_payload(locked_case, latest_snap, cand)
        timeout_seconds = int(cfg_obj.payload.get("workflow", {}).get("pre_alert_timeout_sec", 60))
        update_alert = PreAlert.objects.create(
            case=locked_case,
            hospital=locked_case.selected_hospital,
            snapshot=latest_snap,
            plan_role="Update",
            payload=payload,
            sent_at=eval_time,
            timeout_at=eval_time + timedelta(seconds=timeout_seconds),
            timeout_seconds=timeout_seconds,
            response_state=PreAlert.ResponseState.PENDING,
            is_material_update=True,
            idempotency_key=idempotency_key,
            simulated=True,
        )
        AuditEvent.objects.create(
            event_type="MATERIAL_PRE_ALERT_UPDATE_SENT",
            actor=actor,
            actor_label=actor.username,
            case=locked_case,
            object_type="PreAlert",
            object_id=str(update_alert.pk),
            timestamp=eval_time,
            idempotency_key=f"audit:mat_update:{idempotency_key}" if idempotency_key else None,
            payload={
                "hospital_code": locked_case.selected_hospital.code,
                "active_events": list(locked_case.active_events or []),
                "rate_limit_seconds": rate_limit_sec,
                "simulated": True,
            },
        )
    return update_alert, True


def advance_ambulance_route(
    case: EmergencyCase,
    actor,
    *,
    step_fraction: float = 0.25,
    now: datetime | None = None,
):
    """Advance simulated ambulance position along its actual OSRM route geometry.

    Never uses straight-line interpolation, live GPS, or live traffic.
    Never blocks on hospital response or fallback approval.
    """
    eval_time = now if now is not None else timezone.now()
    if not case.ambulance_id:
        raise PreAlertWorkflowError("NO_AMBULANCE", "No ambulance is assigned to this case.", 400)

    frac = max(0.05, min(1.0, float(step_fraction)))
    with transaction.atomic():
        amb = case.ambulance.__class__.objects.select_for_update().get(pk=case.ambulance_id)
        geom = list(amb.route_geometry or [])
        if len(geom) < 2:
            raise PreAlertWorkflowError(
                "NO_ROUTE_GEOMETRY",
                "No OSRM route geometry assigned to this ambulance yet. Confirm a destination first.",
                400,
            )

        last_idx = len(geom) - 1
        step_pts = max(1, round(last_idx * frac))
        new_idx = min(last_idx, amb.route_progress_index + step_pts)
        lon, lat = geom[new_idx]
        pct = round((new_idx / last_idx) * 100.0, 1)

        amb.route_progress_index = new_idx
        amb.route_progress_pct = pct
        amb.current_lon = float(lon)
        amb.current_lat = float(lat)
        amb.status = "ARRIVED_SIMULATED" if new_idx >= last_idx else "EN_ROUTE"
        amb.save(
            update_fields=[
                "route_progress_index",
                "route_progress_pct",
                "current_lon",
                "current_lat",
                "status",
                "updated_at",
            ]
        )

        AuditEvent.objects.create(
            event_type="AMBULANCE_SIMULATED_PROGRESS",
            actor=actor if getattr(actor, "is_authenticated", False) else None,
            actor_label=getattr(actor, "username", "system"),
            case=case,
            object_type="Ambulance",
            object_id=amb.call_sign,
            timestamp=eval_time,
            payload={
                "lat": amb.current_lat,
                "lon": amb.current_lon,
                "progress_index": new_idx,
                "geometry_points": len(geom),
                "progress_pct": pct,
                "status": amb.status,
                "simulated": True,
                "live_gps": False,
            },
        )
    return amb


# ---- Phase 8: Hospital Readiness Self-Update, Reliability Prior, Feedback Flags & Soft-Hold ----


def submit_hospital_readiness_report(
    actor,
    *,
    icu_status: str,
    specialist_status: str,
    resource_statuses: Mapping | None = None,
    target_hospital_code: str | None = None,
    now: datetime | None = None,
) -> ReadinessReport:
    """Append a new simulated readiness report for the authenticated hospital user's own hospital.

    Previous reports are always preserved for audit/history. Rejects cross-hospital updates.
    """
    try:
        profile = actor.profile
    except UserProfile.DoesNotExist:
        profile = None

    if profile is None or profile.role != UserProfile.Role.HOSPITAL or profile.hospital_id is None:
        raise PreAlertWorkflowError("FORBIDDEN", "Only assigned hospital users may update readiness.", 403)

    if target_hospital_code and target_hospital_code.strip() != profile.hospital.code:
        raise PreAlertWorkflowError(
            "WRONG_HOSPITAL",
            "Hospital users can only update readiness for their own hospital.",
            403,
        )

    valid_icu = {c.value for c in ReadinessReport.IcuStatus}
    valid_res = {c.value for c in ReadinessReport.ResourceStatus}
    if icu_status not in valid_icu:
        raise PreAlertWorkflowError(
            "INVALID_ICU_STATUS",
            f"ICU status must be one of {sorted(valid_icu)}.",
            400,
        )
    if specialist_status not in valid_res:
        raise PreAlertWorkflowError(
            "INVALID_SPECIALIST_STATUS",
            f"Specialist status must be one of {sorted(valid_res)}.",
            400,
        )

    clean_resources: dict[str, str] = {}
    for k, v in (resource_statuses or {}).items():
        sv = str(v)
        if sv not in valid_res:
            raise PreAlertWorkflowError(
                "INVALID_RESOURCE_STATUS",
                f"Status for '{k}' must be one of {sorted(valid_res)}.",
                400,
            )
        clean_resources[str(k)] = sv

    eval_time = now if now is not None else timezone.now()
    with transaction.atomic():
        report = ReadinessReport.objects.create(
            hospital=profile.hospital,
            icu_status=icu_status,
            specialist_status=specialist_status,
            resource_statuses=clean_resources,
            reported_at=eval_time,
            updated_by=actor.username,
            simulated=True,
        )
        AuditEvent.objects.create(
            event_type="READINESS_REPORT_UPDATED",
            actor=actor,
            actor_label=actor.username,
            case=None,
            object_type="Hospital",
            object_id=profile.hospital.code,
            timestamp=eval_time,
            payload={
                "report_id": report.pk,
                "icu_status": icu_status,
                "specialist_status": specialist_status,
                "resource_statuses": clean_resources,
                "reported_at": eval_time.isoformat(),
                "updated_by": actor.username,
                "simulated": True,
            },
        )
    return report


def record_reliability_outcome(
    hospital: Hospital,
    *,
    outcome_type: str,
    case: EmergencyCase | None = None,
    pre_alert: PreAlert | None = None,
    handover_confirmed: bool = True,
    reported_icu_at_response: str = "",
    actor=None,
    note: str = "",
    now: datetime | None = None,
) -> HospitalReliabilityOutcome:
    """Record a simulated acceptance/capacity outcome and update Laplace prior counts.

    NO_REPLY and CAPABILITY_DECLINED are strictly excluded from capacity prior updates.
    """
    norm_type = (outcome_type or "").strip().upper()
    if norm_type not in {
        HospitalReliabilityOutcome.OutcomeType.ACCEPTED,
        HospitalReliabilityOutcome.OutcomeType.CAPACITY_DECLINED,
    }:
        raise PreAlertWorkflowError(
            "INVALID_OUTCOME_TYPE",
            "Only ACCEPTED or CAPACITY_DECLINED outcomes update capacity reliability priors.",
            400,
        )

    eval_time = now if now is not None else timezone.now()
    cfg_obj = get_active_config_version()
    matching_cfg = config_from_dict(cfg_obj.payload)

    with transaction.atomic():
        locked_hosp = Hospital.objects.select_for_update().get(pk=hospital.pk)
        old_s = locked_hosp.prior_successes
        old_t = locked_hosp.prior_trials
        old_p, _, _ = compute_p_prior(
            AcceptancePrior(successes=old_s, trials=old_t, simulated=True),
            matching_cfg.acceptance,
        )

        outcome = HospitalReliabilityOutcome.objects.create(
            hospital=locked_hosp,
            case=case,
            pre_alert=pre_alert,
            outcome_type=norm_type,
            handover_confirmed=bool(handover_confirmed) if norm_type == "ACCEPTED" else False,
            reported_icu_at_response=reported_icu_at_response,
            note=(note or "").strip()[:240],
            recorded_by=actor if getattr(actor, "is_authenticated", False) else None,
            recorded_at=eval_time,
            simulated=True,
        )

        new_t = old_t + 1
        new_s = old_s + (1 if (norm_type == "ACCEPTED" and handover_confirmed) else 0)
        locked_hosp.prior_successes = new_s
        locked_hosp.prior_trials = new_t
        locked_hosp.prior_simulated = True
        locked_hosp.save(update_fields=["prior_successes", "prior_trials", "prior_simulated"])

        new_p, _, _ = compute_p_prior(
            AcceptancePrior(successes=new_s, trials=new_t, simulated=True),
            matching_cfg.acceptance,
        )

        AuditEvent.objects.create(
            event_type="RELIABILITY_PRIOR_UPDATED",
            actor=actor if getattr(actor, "is_authenticated", False) else None,
            actor_label=getattr(actor, "username", "system"),
            case=case,
            object_type="Hospital",
            object_id=locked_hosp.code,
            timestamp=eval_time,
            payload={
                "outcome_id": outcome.pk,
                "outcome_type": norm_type,
                "handover_confirmed": outcome.handover_confirmed,
                "old_successes": old_s,
                "old_trials": old_t,
                "old_p_prior": round(old_p, 4),
                "new_successes": new_s,
                "new_trials": new_t,
                "new_p_prior": round(new_p, 4),
                "config_version": cfg_obj.version,
                "simulated": True,
            },
        )
    return outcome


def _record_feedback_and_outcome_for_response(
    alert: PreAlert,
    *,
    actor,
    now: datetime,
) -> None:
    """Update simulated priors & evaluate advisory feedback flags after hospital response.

    Never invoked on NO_REPLY timeouts. Never silently alters reported readiness.
    """
    if alert.response_state == PreAlert.ResponseState.ACCEPTED:
        record_reliability_outcome(
            alert.hospital,
            outcome_type=HospitalReliabilityOutcome.OutcomeType.ACCEPTED,
            case=alert.case,
            pre_alert=alert,
            handover_confirmed=True,
            actor=actor,
            note="Simulated acceptance from hospital pre-alert response",
            now=now,
        )
        return

    if alert.response_state == PreAlert.ResponseState.DECLINED_CAPACITY:
        latest_readiness = _latest_readiness(alert.hospital)
        current_icu = latest_readiness.icu_status if latest_readiness is not None else "Unknown"
        record_reliability_outcome(
            alert.hospital,
            outcome_type=HospitalReliabilityOutcome.OutcomeType.CAPACITY_DECLINED,
            case=alert.case,
            pre_alert=alert,
            handover_confirmed=False,
            reported_icu_at_response=current_icu,
            actor=actor,
            note="Simulated capacity decline from hospital pre-alert response",
            now=now,
        )
        if latest_readiness is not None and current_icu == "Green":
            window_min = int(getattr(settings, "CAPACITY_FLAG_WINDOW_MINUTES", 30))
            threshold = int(getattr(settings, "CAPACITY_FLAG_THRESHOLD", 2))
            window_start = now - timedelta(minutes=window_min)
            # Count ONLY capacity declines that occurred while readiness was actually Green.
            recent_green_declines = HospitalReliabilityOutcome.objects.filter(
                hospital=alert.hospital,
                outcome_type=HospitalReliabilityOutcome.OutcomeType.CAPACITY_DECLINED,
                reported_icu_at_response="Green",
                recorded_at__gte=window_start,
                recorded_at__lte=now,
            ).count()
            if recent_green_declines >= threshold:
                existing_open = ReadinessFeedbackFlag.objects.filter(
                    hospital=alert.hospital,
                    flag_type=ReadinessFeedbackFlag.FlagType.VERIFY_GREEN_CAPACITY,
                    status=ReadinessFeedbackFlag.Status.OPEN,
                ).exists()
                if not existing_open:
                    flag = ReadinessFeedbackFlag.objects.create(
                        hospital=alert.hospital,
                        case=alert.case,
                        flag_type=ReadinessFeedbackFlag.FlagType.VERIFY_GREEN_CAPACITY,
                        reason=(
                            f"{recent_green_declines} capacity declines recorded against Green readiness "
                            f"within {window_min} min. Verify readiness with hospital."
                        ),
                        evidence={
                            "recent_capacity_declines": recent_green_declines,
                            "window_minutes": window_min,
                            "threshold": threshold,
                            "reported_icu_status": current_icu,
                            "readiness_report_id": latest_readiness.pk,
                            "readiness_auto_modified": False,
                        },
                    )
                    AuditEvent.objects.create(
                        event_type="READINESS_FEEDBACK_FLAG_CREATED",
                        actor=actor,
                        actor_label=actor.username,
                        case=alert.case,
                        object_type="ReadinessFeedbackFlag",
                        object_id=str(flag.pk),
                        timestamp=now,
                        payload={
                            "hospital_code": alert.hospital.code,
                            "flag_type": flag.flag_type,
                            "recent_capacity_declines": recent_green_declines,
                            "readiness_auto_modified": False,
                        },
                    )
        return

    if alert.response_state == PreAlert.ResponseState.DECLINED_CAPABILITY:
        # Never count capability decline as a capacity failure in reliability prior!
        flag = ReadinessFeedbackFlag.objects.create(
            hospital=alert.hospital,
            case=alert.case,
            flag_type=ReadinessFeedbackFlag.FlagType.REVIEW_CAPABILITY_PROFILE,
            reason=(
                f"{alert.hospital.short_name} declined for capability. "
                "Flagged static capability profile for admin review."
            ),
            evidence={
                "pre_alert_id": alert.pk,
                "case_id": alert.case.case_id,
                "note": alert.response_note or None,
                "counted_as_capacity_failure": False,
                "profile_auto_modified": False,
            },
        )
        AuditEvent.objects.create(
            event_type="CAPABILITY_PROFILE_FLAG_CREATED",
            actor=actor,
            actor_label=actor.username,
            case=alert.case,
            object_type="ReadinessFeedbackFlag",
            object_id=str(flag.pk),
            timestamp=now,
            payload={
                "hospital_code": alert.hospital.code,
                "flag_type": flag.flag_type,
                "counted_as_capacity_failure": False,
                "profile_auto_modified": False,
            },
        )


def get_advisory_soft_holds(*, exclude_case: EmergencyCase | None = None) -> dict[str, dict]:
    """Compute advisory concurrent-case soft-holds without blocking or altering suitability.

    Always excludes `exclude_case` so a case can NEVER downgrade its own suitability.
    """
    threshold = int(getattr(settings, "SOFT_HOLD_ADVISORY_THRESHOLD", 1))
    qs = PreAlert.objects.select_related("hospital", "case").filter(
        response_state__in=[PreAlert.ResponseState.PENDING, PreAlert.ResponseState.ACCEPTED],
        is_superseded=False,
        is_material_update=False,
    )
    if exclude_case is not None:
        qs = qs.exclude(case=exclude_case)

    grouped: dict[str, list[str]] = {}
    for alert in qs:
        code = alert.hospital.code
        cid = alert.case.case_id
        lst = grouped.setdefault(code, [])
        if cid not in lst:
            lst.append(cid)

    out: dict[str, dict] = {}
    for code, cids in grouped.items():
        if len(cids) >= threshold:
            out[code] = {
                "concurrent_active_cases": len(cids),
                "case_ids": sorted(cids),
                "advisory": True,
                "simulated": True,
                "blocks_capacity": False,
                "changes_eligibility": False,
            }
    return out


def resolve_feedback_flag(
    flag_id: int,
    actor,
    *,
    new_status: str = "RESOLVED",
    now: datetime | None = None,
) -> ReadinessFeedbackFlag:
    norm = (new_status or "RESOLVED").strip().upper()
    if norm not in {
        ReadinessFeedbackFlag.Status.ACKNOWLEDGED,
        ReadinessFeedbackFlag.Status.RESOLVED,
    }:
        raise PreAlertWorkflowError(
            "INVALID_FLAG_STATUS",
            "Status must be ACKNOWLEDGED or RESOLVED.",
            400,
        )
    eval_time = now if now is not None else timezone.now()
    with transaction.atomic():
        flag = ReadinessFeedbackFlag.objects.select_for_update(of=("self",)).select_related("hospital").filter(pk=flag_id).first()
        if flag is None:
            raise PreAlertWorkflowError("NOT_FOUND", "Feedback flag not found.", 404)
        flag.status = norm
        if norm == ReadinessFeedbackFlag.Status.RESOLVED:
            flag.resolved_at = eval_time
            flag.resolved_by = actor
        flag.save(update_fields=["status", "resolved_at", "resolved_by"])
        AuditEvent.objects.create(
            event_type="READINESS_FEEDBACK_FLAG_UPDATED",
            actor=actor,
            actor_label=actor.username,
            case=flag.case,
            object_type="ReadinessFeedbackFlag",
            object_id=str(flag.pk),
            timestamp=eval_time,
            payload={"hospital_code": flag.hospital.code, "status": norm},
        )
    return flag

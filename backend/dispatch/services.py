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
    DispatchCandidate,
    DispatchDecision,
    EmergencyCase,
    FallbackProposal,
    Hospital,
    PreAlert,
    RankingSnapshot,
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

        # Supersede previous pre-alert WITHOUT overwriting its historical response_state!
        prev_alert = proposal.trigger_pre_alert
        prev_alert.is_superseded = True
        prev_alert.superseded_at = eval_time
        prev_alert.superseded_by = new_alert
        prev_alert.save(update_fields=["is_superseded", "superseded_at", "superseded_by", "updated_at"])

        # Update destination & case status ONLY — ambulance status strictly untouched!
        old_dest_code = parent_case.selected_hospital.code if parent_case.selected_hospital_id else None
        parent_case.selected_hospital = proposal.proposed_hospital
        parent_case.status = EmergencyCase.Status.PRE_ALERT_SENT
        parent_case.save(update_fields=["selected_hospital", "status", "updated_at"])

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

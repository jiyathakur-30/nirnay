"""REST API views for NIRNAY Phase 2 backend core."""

from __future__ import annotations

from django.contrib.auth import authenticate
from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.authtoken.models import Token
from rest_framework.permissions import AllowAny, IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from django.utils import timezone
from dispatch.models import (
    Ambulance,
    AuditEvent,
    CrewEvent,
    EmergencyCase,
    FallbackProposal,
    Hospital,
    HospitalReliabilityOutcome,
    PreAlert,
    RankingSnapshot,
    ReadinessFeedbackFlag,
    ReadinessReport,
)
from dispatch.osrm import OSRMUnavailableError
from dispatch.permissions import (
    CanAccessCase,
    CanAccessHospital,
    IsCrewUser,
    IsDispatcherAdminOrCrew,
    IsDispatcherOrAdmin,
    IsHospitalUser,
    get_user_profile,
)
from dispatch.serializers import (
    AmbulanceStateSerializer,
    AuditEventSerializer,
    CaseCreateSerializer,
    CaseDetailSerializer,
    ConfigVersionSerializer,
    ConfirmPlanASerializer,
    CrewEventCreateSerializer,
    CrewEventSerializer,
    FallbackDecisionSerializer,
    FallbackProposalSerializer,
    HospitalDetailSerializer,
    HospitalReliabilityOutcomeSerializer,
    PreAlertRespondSerializer,
    PreAlertSerializer,
    RankingSnapshotSerializer,
    ReadinessFeedbackFlagSerializer,
    ReadinessReportSerializer,
    ReadinessUpdateInputSerializer,
)
from dispatch.services import (
    ActiveConfigMissingError,
    PreAlertWorkflowError,
    advance_ambulance_route,
    confirm_plan_a,
    decide_fallback_proposal,
    expire_overdue_pre_alerts,
    get_active_config_version,
    get_advisory_soft_holds,
    prepare_fallback_for_case,
    resolve_feedback_flag,
    respond_to_pre_alert,
    run_case_ranking,
    send_material_pre_alert_update,
    submit_crew_event,
    submit_hospital_readiness_report,
)
from matching import AcceptancePrior, compute_freshness, compute_p_prior, config_from_dict


def _extract_idempotency_key(request) -> str | None:
    header_val = request.headers.get("Idempotency-Key")
    if header_val:
        return header_val.strip() or None
    body_val = request.data.get("idempotency_key") if isinstance(request.data, dict) else None
    if isinstance(body_val, str) and body_val.strip():
        return body_val.strip()
    return None


class CaseCreateView(APIView):
    """POST /api/cases/ — create a synthetic emergency case (Dispatcher/Admin only)."""

    permission_classes = [IsAuthenticated, IsDispatcherOrAdmin]

    def post(self, request):
        idem_key = _extract_idempotency_key(request)
        if idem_key:
            existing = EmergencyCase.objects.filter(idempotency_key=idem_key).first()
            if existing is not None:
                data = CaseDetailSerializer(existing).data
                data["idempotent_replay"] = True
                return Response(data, status=status.HTTP_200_OK)

        serializer = CaseCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        case = serializer.save(
            created_by=request.user,
            idempotency_key=idem_key,
            simulated=True,
        )
        AuditEvent.objects.create(
            event_type="CASE_CREATED",
            actor=request.user,
            actor_label=request.user.username,
            case=case,
            object_type="EmergencyCase",
            object_id=case.case_id,
            idempotency_key=f"audit:case:{idem_key}" if idem_key else None,
            payload={
                "condition": case.condition,
                "age_band": case.age_band,
                "severity": case.severity,
                "pickup_lat": case.pickup_lat,
                "pickup_lon": case.pickup_lon,
                "simulated": True,
            },
        )
        return Response(CaseDetailSerializer(case).data, status=status.HTTP_201_CREATED)


class CaseDetailView(APIView):
    """GET /api/cases/{case_id}/ — object-scoped case retrieval."""

    permission_classes = [IsAuthenticated, CanAccessCase]

    def get(self, request, case_id: str):
        case = get_object_or_404(EmergencyCase, case_id=case_id)
        self.check_object_permissions(request, case)
        expire_overdue_pre_alerts(case=case)
        case.refresh_from_db()
        return Response(CaseDetailSerializer(case).data)


class CaseRankView(APIView):
    """POST /api/cases/{case_id}/rank/ — run OSRM + pure-Python matcher and persist snapshot."""

    permission_classes = [IsAuthenticated, IsDispatcherOrAdmin]

    def post(self, request, case_id: str):
        case = get_object_or_404(EmergencyCase, case_id=case_id)
        idem_key = _extract_idempotency_key(request)
        try:
            snapshot, created = run_case_ranking(
                case=case,
                actor=request.user,
                idempotency_key=idem_key,
            )
        except ActiveConfigMissingError as exc:
            return Response(
                {"error_code": "CONFIG_MISSING", "detail": str(exc)},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except OSRMUnavailableError as exc:
            return Response(
                {
                    "error_code": "OSRM_UNAVAILABLE",
                    "detail": (
                        "Routing service is unavailable; no ranking or straight-line ETA "
                        f"was substituted. ({exc})"
                    ),
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except ValueError as exc:
            return Response(
                {"error_code": "MATCHING_VALIDATION_ERROR", "detail": str(exc)},
                status=status.HTTP_400_BAD_REQUEST,
            )

        data = RankingSnapshotSerializer(snapshot).data
        data["idempotent_replay"] = not created
        return Response(
            data,
            status=status.HTTP_201_CREATED if created else status.HTTP_200_OK,
        )


class CaseRankedHospitalsView(APIView):
    """GET /api/cases/{case_id}/ranked-hospitals/ — latest persisted ranking snapshot."""

    permission_classes = [IsAuthenticated, IsDispatcherOrAdmin]

    def get(self, request, case_id: str):
        case = get_object_or_404(EmergencyCase, case_id=case_id)
        snapshot = (
            RankingSnapshot.objects.filter(case=case)
            .select_related("config_version", "plan_a_hospital", "plan_b_hospital")
            .order_by("-created_at", "-id")
            .first()
        )
        if snapshot is None:
            return Response(
                {"error_code": "NO_RANKING_SNAPSHOT", "detail": "Case has not been ranked yet."},
                status=status.HTTP_404_NOT_FOUND,
            )
        return Response(RankingSnapshotSerializer(snapshot).data)


class CaseAuditView(APIView):
    """GET /api/cases/{case_id}/audit/ — chronological append-only audit timeline."""

    permission_classes = [IsAuthenticated, IsDispatcherOrAdmin]

    def get(self, request, case_id: str):
        case = get_object_or_404(EmergencyCase, case_id=case_id)
        expire_overdue_pre_alerts(case=case)
        events = AuditEvent.objects.filter(case=case).order_by("timestamp", "id")
        return Response(
            {
                "case_id": case.case_id,
                "audit_policy": "append_only_application_level",
                "events": AuditEventSerializer(events, many=True).data,
            }
        )


class ConfigVersionView(APIView):
    """GET /api/config/version/ — expose active config version and parameter provenance."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        try:
            cfg = get_active_config_version()
        except ActiveConfigMissingError as exc:
            return Response(
                {"error_code": "CONFIG_MISSING", "detail": str(exc)},
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        return Response(ConfigVersionSerializer(cfg).data)


class HospitalDetailView(APIView):
    """GET /api/hospitals/{code}/ — object-scoped hospital record retrieval."""

    permission_classes = [IsAuthenticated, CanAccessHospital]

    def get(self, request, code: str):
        hospital = get_object_or_404(Hospital, code=code)
        self.check_object_permissions(request, hospital)
        return Response(HospitalDetailSerializer(hospital).data)


class HospitalListView(APIView):
    """GET /api/hospitals/ — Dispatchers/Admins get all active hospitals; Hospital users only own."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        profile = get_user_profile(request.user)
        qs = (
            Hospital.objects.filter(active=True)
            .prefetch_related("capabilities", "readiness_reports")
            .order_by("code")
        )
        if not request.user.is_superuser and profile is not None and profile.role == "HOSPITAL":
            qs = qs.filter(pk=profile.hospital_id)
        elif not request.user.is_superuser and (
            profile is None or profile.role not in {"DISPATCHER", "ADMIN"}
        ):
            return Response(
                {"detail": "You do not have permission to list hospitals."},
                status=status.HTTP_403_FORBIDDEN,
            )
        return Response(HospitalDetailSerializer(qs, many=True).data)


class AmbulanceListView(APIView):
    """GET /api/ambulances/ — demo simulated ambulances for dispatcher intake."""

    permission_classes = [IsAuthenticated, IsDispatcherOrAdmin]

    def get(self, request):
        rows = [
            {
                "call_sign": a.call_sign,
                "current_lat": a.current_lat,
                "current_lon": a.current_lon,
                "status": a.status,
                "simulated": a.simulated,
            }
            for a in Ambulance.objects.order_by("call_sign")
        ]
        return Response(rows)


def _serialize_auth_user(user) -> dict:
    profile = get_user_profile(user)
    return {
        "username": user.username,
        "role": profile.role if profile is not None else ("ADMIN" if user.is_superuser else "UNKNOWN"),
        "hospital_code": profile.hospital.code if (profile and profile.hospital_id) else None,
        "ambulance_call_sign": profile.ambulance.call_sign if (profile and profile.ambulance_id) else None,
    }


class AuthLoginView(APIView):
    """POST /api/auth/login/ — issue a DRF token for valid credentials."""

    permission_classes = [AllowAny]

    def post(self, request):
        username = request.data.get("username") if isinstance(request.data, dict) else None
        password = request.data.get("password") if isinstance(request.data, dict) else None
        if not username or not password:
            return Response(
                {"detail": "Username and password are required."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        user = authenticate(request, username=str(username).strip(), password=str(password))
        if user is None:
            return Response(
                {"detail": "Invalid username or password."},
                status=status.HTTP_401_UNAUTHORIZED,
            )
        token, _ = Token.objects.get_or_create(user=user)
        return Response(
            {
                "token": token.key,
                "user": _serialize_auth_user(user),
            }
        )


class AuthLogoutView(APIView):
    """POST /api/auth/logout/ — revoke the caller's DRF auth token."""

    permission_classes = [IsAuthenticated]

    def post(self, request):
        if isinstance(request.auth, Token):
            request.auth.delete()
        return Response({"detail": "Signed out."})


class AuthMeView(APIView):
    """GET /api/auth/me/ — return the authenticated user's role/scope."""

    permission_classes = [IsAuthenticated]

    def get(self, request):
        return Response(_serialize_auth_user(request.user))


class CaseConfirmPlanAView(APIView):
    """POST /api/cases/{case_id}/confirm-plan-a/ — explicit dispatcher confirmation."""

    permission_classes = [IsAuthenticated, IsDispatcherOrAdmin]

    def post(self, request, case_id: str):
        case = get_object_or_404(EmergencyCase, case_id=case_id)
        serializer = ConfirmPlanASerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        idem_key = _extract_idempotency_key(request)
        try:
            pre_alert, created = confirm_plan_a(
                case=case,
                actor=request.user,
                acknowledge_unverified=serializer.validated_data["acknowledge_unverified"],
                idempotency_key=idem_key,
            )
        except PreAlertWorkflowError as exc:
            return Response(
                {"error_code": exc.code, "detail": exc.message},
                status=exc.http_status,
            )
        data = PreAlertSerializer(pre_alert).data
        data["idempotent_replay"] = not created
        return Response(data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class CasePreAlertsView(APIView):
    """GET /api/cases/{case_id}/pre-alerts/ — dispatcher view of pre-alerts for a case."""

    permission_classes = [IsAuthenticated, IsDispatcherOrAdmin]

    def get(self, request, case_id: str):
        case = get_object_or_404(EmergencyCase, case_id=case_id)
        expire_overdue_pre_alerts(case=case)
        alerts = (
            PreAlert.objects.filter(case=case)
            .select_related("case", "hospital", "responded_by")
            .order_by("-sent_at", "-id")
        )
        return Response(PreAlertSerializer(alerts, many=True).data)


class HospitalInboxView(APIView):
    """GET /api/hospital/inbox/ — hospital user sees strictly their own pre-alerts."""

    permission_classes = [IsAuthenticated, IsHospitalUser]

    def get(self, request):
        profile = get_user_profile(request.user)
        expire_overdue_pre_alerts(hospital=profile.hospital)
        alerts = (
            PreAlert.objects.filter(hospital_id=profile.hospital_id)
            .select_related("case", "hospital", "responded_by")
            .order_by("-sent_at", "-id")
        )
        return Response(
            {
                "hospital_code": profile.hospital.code,
                "hospital_name": profile.hospital.name,
                "pre_alerts": PreAlertSerializer(alerts, many=True).data,
            }
        )


class PreAlertRespondView(APIView):
    """POST /api/pre-alerts/{pre_alert_id}/respond/ — hospital Accept / Decline action."""

    permission_classes = [IsAuthenticated, IsHospitalUser]

    def post(self, request, pre_alert_id: int):
        serializer = PreAlertRespondSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        idem_key = _extract_idempotency_key(request)
        try:
            alert, created = respond_to_pre_alert(
                pre_alert_id=pre_alert_id,
                actor=request.user,
                action=serializer.validated_data["action"],
                reason=serializer.validated_data.get("reason", ""),
                note=serializer.validated_data.get("note", ""),
                idempotency_key=idem_key,
            )
        except PreAlertWorkflowError as exc:
            return Response(
                {"error_code": exc.code, "detail": exc.message},
                status=exc.http_status,
            )
        data = PreAlertSerializer(alert).data
        data["idempotent_replay"] = not created
        return Response(data, status=status.HTTP_200_OK)


class DispatchAlertsView(APIView):
    """GET /api/dispatch/alerts/ — dispatcher feed of recent responses & timeouts."""

    permission_classes = [IsAuthenticated, IsDispatcherOrAdmin]

    def get(self, request):
        expire_overdue_pre_alerts()
        recent = (
            AuditEvent.objects.filter(
                event_type__in=[
                    "PRE_ALERT_CREATED",
                    "HOSPITAL_ACCEPTED",
                    "HOSPITAL_DECLINED_CAPACITY",
                    "HOSPITAL_DECLINED_CAPABILITY",
                    "PRE_ALERT_TIMED_OUT_NO_REPLY",
                    "PLAN_B_PROPOSED",
                    "FALLBACK_APPROVED",
                    "FALLBACK_REJECTED",
                    "DESTINATION_CHANGED",
                    "PRE_ALERT_SUPERSEDED",
                    "CREW_EVENT_SUBMITTED",
                    "CREW_EVENT_RERANKED",
                    "MATERIAL_PRE_ALERT_UPDATE_SENT",
                ]
            )
            .select_related("case")
            .order_by("-timestamp", "-id")[:25]
        )
        return Response({"alerts": AuditEventSerializer(recent, many=True).data})


class CaseFallbackListView(APIView):
    """GET /api/cases/{case_id}/fallback/ — list fallback proposals for a case."""

    permission_classes = [IsAuthenticated, IsDispatcherOrAdmin]

    def get(self, request, case_id: str):
        case = get_object_or_404(EmergencyCase, case_id=case_id)
        expire_overdue_pre_alerts(case=case)
        proposals = (
            FallbackProposal.objects.filter(case=case)
            .select_related(
                "case",
                "previous_hospital",
                "proposed_hospital",
                "decided_by",
                "resulting_pre_alert",
            )
            .order_by("-created_at", "-id")
        )
        return Response(FallbackProposalSerializer(proposals, many=True).data)


class CaseFallbackPrepareView(APIView):
    """POST /api/cases/{case_id}/fallback/prepare/ — idempotent retry to build proposal."""

    permission_classes = [IsAuthenticated, IsDispatcherOrAdmin]

    def post(self, request, case_id: str):
        case = get_object_or_404(EmergencyCase, case_id=case_id)
        try:
            proposal = prepare_fallback_for_case(case=case, actor=request.user)
        except OSRMUnavailableError as exc:
            return Response(
                {
                    "error_code": "OSRM_UNAVAILABLE",
                    "detail": f"Routing unavailable; fallback ranking not fabricated. ({exc})",
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except PreAlertWorkflowError as exc:
            return Response(
                {"error_code": exc.code, "detail": exc.message},
                status=exc.http_status,
            )
        return Response(FallbackProposalSerializer(proposal).data)


class FallbackDecideView(APIView):
    """POST /api/fallback/{proposal_id}/decide/ — explicit dispatcher Approve / Reject."""

    permission_classes = [IsAuthenticated, IsDispatcherOrAdmin]

    def post(self, request, proposal_id: int):
        serializer = FallbackDecisionSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        idem_key = _extract_idempotency_key(request)
        try:
            proposal, created = decide_fallback_proposal(
                proposal_id=proposal_id,
                actor=request.user,
                decision=serializer.validated_data["decision"],
                reason=serializer.validated_data.get("reason", ""),
                acknowledge_unverified=serializer.validated_data["acknowledge_unverified"],
                idempotency_key=idem_key,
            )
        except PreAlertWorkflowError as exc:
            return Response(
                {"error_code": exc.code, "detail": exc.message},
                status=exc.http_status,
            )
        data = FallbackProposalSerializer(proposal).data
        data["idempotent_replay"] = not created
        return Response(data, status=status.HTTP_200_OK)


class CrewActiveCaseView(APIView):
    """GET /api/crew/active-case/ — assigned ambulance & latest active case for crew."""

    permission_classes = [IsAuthenticated, IsCrewUser]

    def get(self, request):
        profile = get_user_profile(request.user)
        amb = profile.ambulance if profile else None
        qs = EmergencyCase.objects.select_related("ambulance", "selected_hospital")
        if amb is not None:
            active = qs.filter(ambulance=amb).order_by("-created_at", "-id").first()
        else:
            active = qs.order_by("-created_at", "-id").first()
        return Response(
            {
                "ambulance": AmbulanceStateSerializer(amb).data if amb else None,
                "case": CaseDetailSerializer(active).data if active else None,
            }
        )


class CaseCrewEventsView(APIView):
    """GET/POST /api/cases/{case_id}/crew-events/ — structured crew event submission & history."""

    def get_permissions(self):
        if self.request.method == "POST":
            return [IsAuthenticated(), IsCrewUser()]
        return [IsAuthenticated(), IsDispatcherAdminOrCrew()]

    def get(self, request, case_id: str):
        case = get_object_or_404(EmergencyCase, case_id=case_id)
        events = (
            CrewEvent.objects.filter(case=case)
            .select_related("case", "ambulance", "submitted_by")
            .order_by("-created_at", "-id")
        )
        return Response(CrewEventSerializer(events, many=True).data)

    def post(self, request, case_id: str):
        case = get_object_or_404(EmergencyCase, case_id=case_id)
        serializer = CrewEventCreateSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        idem_key = _extract_idempotency_key(request)
        try:
            evt, created = submit_crew_event(
                case=case,
                actor=request.user,
                event_type=serializer.validated_data["event_type"],
                vitals=serializer.validated_data.get("vitals", {}),
                bleeding_control=serializer.validated_data.get("bleeding_control", "Unknown"),
                tourniquet=serializer.validated_data.get("tourniquet", "Unknown"),
                crew_suggestion=serializer.validated_data.get("crew_suggestion", ""),
                idempotency_key=idem_key,
            )
        except OSRMUnavailableError as exc:
            return Response(
                {
                    "error_code": "OSRM_UNAVAILABLE",
                    "detail": f"Event recorded, but routing unavailable for re-ranking. ({exc})",
                },
                status=status.HTTP_503_SERVICE_UNAVAILABLE,
            )
        except PreAlertWorkflowError as exc:
            return Response(
                {"error_code": exc.code, "detail": exc.message},
                status=exc.http_status,
            )
        data = CrewEventSerializer(evt).data
        data["idempotent_replay"] = not created
        return Response(data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class CaseMaterialUpdateView(APIView):
    """POST /api/cases/{case_id}/material-update/ — rate-limited update to current hospital."""

    permission_classes = [IsAuthenticated, IsDispatcherOrAdmin]

    def post(self, request, case_id: str):
        case = get_object_or_404(EmergencyCase, case_id=case_id)
        idem_key = _extract_idempotency_key(request)
        try:
            alert, created = send_material_pre_alert_update(
                case=case,
                actor=request.user,
                idempotency_key=idem_key,
            )
        except PreAlertWorkflowError as exc:
            body = {"error_code": exc.code, "detail": exc.message}
            if hasattr(exc, "retry_after_seconds"):
                body["retry_after_seconds"] = exc.retry_after_seconds
            return Response(body, status=exc.http_status)
        data = PreAlertSerializer(alert).data
        data["idempotent_replay"] = not created
        return Response(data, status=status.HTTP_201_CREATED if created else status.HTTP_200_OK)


class CaseAmbulanceView(APIView):
    """GET /api/cases/{case_id}/ambulance/ — simulated ambulance position & route progress."""

    permission_classes = [IsAuthenticated, IsDispatcherAdminOrCrew]

    def get(self, request, case_id: str):
        case = get_object_or_404(EmergencyCase.objects.select_related("ambulance"), case_id=case_id)
        if case.ambulance is None:
            return Response({"ambulance": None})
        return Response({"ambulance": AmbulanceStateSerializer(case.ambulance).data})


class CaseAmbulanceAdvanceView(APIView):
    """POST /api/cases/{case_id}/ambulance/advance/ — step simulated ambulance along OSRM route."""

    permission_classes = [IsAuthenticated, IsDispatcherOrAdmin]

    def post(self, request, case_id: str):
        case = get_object_or_404(EmergencyCase.objects.select_related("ambulance"), case_id=case_id)
        raw_step = request.data.get("step_fraction", 0.25) if isinstance(request.data, dict) else 0.25
        try:
            step = float(raw_step)
        except (TypeError, ValueError):
            step = 0.25
        try:
            amb = advance_ambulance_route(case=case, actor=request.user, step_fraction=step)
        except PreAlertWorkflowError as exc:
            return Response(
                {"error_code": exc.code, "detail": exc.message},
                status=exc.http_status,
            )
        return Response({"ambulance": AmbulanceStateSerializer(amb).data})


class HospitalReadinessView(APIView):
    """GET/POST /api/hospital/readiness/ — own-hospital readiness view & self-update form."""

    permission_classes = [IsAuthenticated, IsHospitalUser]

    def get(self, request):
        profile = get_user_profile(request.user)
        hosp = profile.hospital
        reports = ReadinessReport.objects.filter(hospital=hosp).order_by("-reported_at", "-id")[:10]
        flags = ReadinessFeedbackFlag.objects.filter(
            hospital=hosp, status=ReadinessFeedbackFlag.Status.OPEN
        ).order_by("-created_at", "-id")
        return Response(
            {
                "hospital_code": hosp.code,
                "hospital_name": hosp.name,
                "simulated": True,
                "latest": ReadinessReportSerializer(reports[0]).data if reports else None,
                "history": ReadinessReportSerializer(reports, many=True).data,
                "open_flags": ReadinessFeedbackFlagSerializer(flags, many=True).data,
            }
        )

    def post(self, request):
        serializer = ReadinessUpdateInputSerializer(data=request.data)
        serializer.is_valid(raise_exception=True)
        try:
            report = submit_hospital_readiness_report(
                actor=request.user,
                icu_status=serializer.validated_data["icu_status"],
                specialist_status=serializer.validated_data["specialist_status"],
                resource_statuses=serializer.validated_data.get("resource_statuses", {}),
                target_hospital_code=serializer.validated_data.get("hospital_code") or None,
            )
        except PreAlertWorkflowError as exc:
            return Response(
                {"error_code": exc.code, "detail": exc.message},
                status=exc.http_status,
            )
        return Response(ReadinessReportSerializer(report).data, status=status.HTTP_201_CREATED)


class DispatchReadinessOverviewView(APIView):
    """GET /api/dispatch/readiness-overview/ — readiness, priors, flags & advisory soft-holds."""

    permission_classes = [IsAuthenticated, IsDispatcherOrAdmin]

    def get(self, request):
        exclude_case_id = request.query_params.get("exclude_case_id", "").strip()
        exclude_case = (
            EmergencyCase.objects.filter(case_id=exclude_case_id).first()
            if exclude_case_id
            else None
        )
        soft_holds = get_advisory_soft_holds(exclude_case=exclude_case)
        now = timezone.now()
        cfg_obj = get_active_config_version()
        matching_cfg = config_from_dict(cfg_obj.payload)

        rows = []
        hospitals = (
            Hospital.objects.filter(active=True)
            .prefetch_related("readiness_reports", "feedback_flags")
            .order_by("code")
        )
        for hosp in hospitals:
            latest = hosp.readiness_reports.order_by("-reported_at", "-id").first()
            from matching import ReadinessReport as MatchingRR, IcuStatus as MIcu, ResourceStatus as MRes

            m_rr = (
                MatchingRR(
                    reported_at=latest.reported_at,
                    updated_by=latest.updated_by,
                    icu_status=MIcu(latest.icu_status),
                    specialist_status=MRes(latest.specialist_status),
                    simulated=True,
                )
                if latest
                else None
            )
            fresh = compute_freshness(m_rr, now, matching_cfg.freshness)
            p_prior, succ, trials = compute_p_prior(
                AcceptancePrior(successes=hosp.prior_successes, trials=hosp.prior_trials, simulated=True),
                matching_cfg.acceptance,
            )
            open_flags = [
                f for f in hosp.feedback_flags.all() if f.status == ReadinessFeedbackFlag.Status.OPEN
            ]
            rows.append(
                {
                    "hospital_code": hosp.code,
                    "short_name": hosp.short_name,
                    "latest_readiness": ReadinessReportSerializer(latest).data if latest else None,
                    "freshness_state": fresh.state.value,
                    "report_age_minutes": round(fresh.age_minutes, 1) if fresh.age_minutes is not None else None,
                    "prior_successes": succ,
                    "prior_trials": trials,
                    "p_prior_heuristic": round(p_prior, 3),
                    "prior_simulated": hosp.prior_simulated,
                    "open_flags": ReadinessFeedbackFlagSerializer(open_flags, many=True).data,
                    "advisory_soft_hold": soft_holds.get(hosp.code),
                }
            )
        return Response(
            {
                "evaluated_at": now.isoformat(),
                "excluded_case_id": exclude_case.case_id if exclude_case else None,
                "simulated": True,
                "hospitals": rows,
            }
        )


class HospitalFeedbackFlagsView(APIView):
    """GET /api/hospitals/{code}/feedback-flags/ — object-scoped feedback flags."""

    permission_classes = [IsAuthenticated, CanAccessHospital]

    def get(self, request, code: str):
        hospital = get_object_or_404(Hospital, code=code)
        self.check_object_permissions(request, hospital)
        flags = ReadinessFeedbackFlag.objects.filter(hospital=hospital).order_by("-created_at", "-id")
        return Response(ReadinessFeedbackFlagSerializer(flags, many=True).data)


class FeedbackFlagResolveView(APIView):
    """POST /api/feedback-flags/{flag_id}/resolve/ — acknowledge or resolve a feedback flag."""

    permission_classes = [IsAuthenticated, IsDispatcherOrAdmin]

    def post(self, request, flag_id: int):
        new_status = (
            request.data.get("status", "RESOLVED") if isinstance(request.data, dict) else "RESOLVED"
        )
        try:
            flag = resolve_feedback_flag(flag_id=flag_id, actor=request.user, new_status=new_status)
        except PreAlertWorkflowError as exc:
            return Response(
                {"error_code": exc.code, "detail": exc.message},
                status=exc.http_status,
            )
        return Response(ReadinessFeedbackFlagSerializer(flag).data)


class HospitalReliabilityView(APIView):
    """GET /api/hospitals/{code}/reliability/ — object-scoped simulated outcome history."""

    permission_classes = [IsAuthenticated, CanAccessHospital]

    def get(self, request, code: str):
        hospital = get_object_or_404(Hospital, code=code)
        self.check_object_permissions(request, hospital)
        outcomes = HospitalReliabilityOutcome.objects.filter(hospital=hospital).order_by("-recorded_at", "-id")
        return Response(
            {
                "hospital_code": hospital.code,
                "prior_successes": hospital.prior_successes,
                "prior_trials": hospital.prior_trials,
                "prior_simulated": hospital.prior_simulated,
                "outcomes": HospitalReliabilityOutcomeSerializer(outcomes, many=True).data,
            }
        )

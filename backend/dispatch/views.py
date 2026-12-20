"""REST API views for NIRNAY Phase 2 backend core."""

from __future__ import annotations

from django.shortcuts import get_object_or_404
from rest_framework import status
from rest_framework.permissions import IsAuthenticated
from rest_framework.response import Response
from rest_framework.views import APIView

from dispatch.models import AuditEvent, EmergencyCase, Hospital, RankingSnapshot
from dispatch.osrm import OSRMUnavailableError
from dispatch.permissions import CanAccessCase, CanAccessHospital, IsDispatcherOrAdmin
from dispatch.serializers import (
    AuditEventSerializer,
    CaseCreateSerializer,
    CaseDetailSerializer,
    ConfigVersionSerializer,
    HospitalDetailSerializer,
    RankingSnapshotSerializer,
)
from dispatch.services import (
    ActiveConfigMissingError,
    get_active_config_version,
    run_case_ranking,
)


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

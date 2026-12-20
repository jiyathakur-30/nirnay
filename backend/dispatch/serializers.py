"""DRF serializers for NIRNAY Phase 2 REST API."""

from __future__ import annotations

from rest_framework import serializers

from dispatch.models import (
    Ambulance,
    AuditEvent,
    ConfigVersion,
    CrewEvent,
    DispatchCandidate,
    EmergencyCase,
    FallbackProposal,
    Hospital,
    HospitalReliabilityOutcome,
    PreAlert,
    RankingSnapshot,
    ReadinessFeedbackFlag,
    ReadinessReport,
)

FORBIDDEN_PII_FIELDS = {"patient_name", "name", "phone", "aadhaar", "dob", "date_of_birth"}


class CaseCreateSerializer(serializers.ModelSerializer):
    ambulance_call_sign = serializers.CharField(write_only=True, required=False, allow_blank=True)

    class Meta:
        model = EmergencyCase
        fields = [
            "case_id",
            "pickup_lat",
            "pickup_lon",
            "condition",
            "age_band",
            "severity",
            "structured_vitals",
            "ambulance_call_sign",
            "idempotency_key",
        ]
        extra_kwargs = {
            "idempotency_key": {"required": False, "allow_null": True},
            "structured_vitals": {"required": False},
        }

    def validate(self, attrs):
        unexpected_pii = FORBIDDEN_PII_FIELDS.intersection(self.initial_data.keys())
        if unexpected_pii:
            raise serializers.ValidationError(
                f"Patient PII fields are not allowed in MVP pre-alert/case intake: {sorted(unexpected_pii)}"
            )
        lat = attrs.get("pickup_lat")
        lon = attrs.get("pickup_lon")
        if lat is None or not (-90.0 <= lat <= 90.0):
            raise serializers.ValidationError({"pickup_lat": "Must be between -90 and 90."})
        if lon is None or not (-180.0 <= lon <= 180.0):
            raise serializers.ValidationError({"pickup_lon": "Must be between -180 and 180."})
        call_sign = attrs.pop("ambulance_call_sign", "")
        if call_sign:
            try:
                attrs["ambulance"] = Ambulance.objects.get(call_sign=call_sign)
            except Ambulance.DoesNotExist as exc:
                raise serializers.ValidationError(
                    {"ambulance_call_sign": f"Unknown ambulance '{call_sign}'."}
                ) from exc
        return attrs


class CaseDetailSerializer(serializers.ModelSerializer):
    ambulance_call_sign = serializers.CharField(source="ambulance.call_sign", read_only=True, default=None)
    selected_hospital_code = serializers.CharField(
        source="selected_hospital.code", read_only=True, default=None
    )

    class Meta:
        model = EmergencyCase
        fields = [
            "case_id",
            "pickup_lat",
            "pickup_lon",
            "condition",
            "age_band",
            "severity",
            "structured_vitals",
            "active_events",
            "status",
            "ambulance_call_sign",
            "selected_hospital_code",
            "excluded_hospital_ids",
            "hospital_exclusion_reasons",
            "clinical_diversion_note",
            "simulated",
            "created_at",
            "updated_at",
        ]


class DispatchCandidateSerializer(serializers.ModelSerializer):
    hospital_code = serializers.CharField(source="hospital.code", read_only=True)
    hospital_name = serializers.CharField(source="hospital.name", read_only=True)
    hospital_short_name = serializers.CharField(source="hospital.short_name", read_only=True)
    lat = serializers.FloatField(source="hospital.lat", read_only=True)
    lon = serializers.FloatField(source="hospital.lon", read_only=True)

    class Meta:
        model = DispatchCandidate
        fields = [
            "hospital_code",
            "hospital_name",
            "hospital_short_name",
            "lat",
            "lon",
            "is_eligible",
            "rank",
            "plan_role",
            "exclusion_codes",
            "exclusion_reasons",
            "eta_minutes",
            "distance_meters",
            "route_geometry",
            "freshness_state",
            "report_age_minutes",
            "freshness_weight",
            "p_reported",
            "p_reported_components",
            "limiting_resource",
            "p_prior",
            "prior_successes",
            "prior_trials",
            "p_acceptance",
            "penalty_min",
            "expected_time_min",
            "matched_capabilities",
            "warnings",
            "explanation",
            "simulated_data_used",
        ]


class RankingSnapshotSerializer(serializers.ModelSerializer):
    case_id = serializers.CharField(source="case.case_id", read_only=True)
    config_version = serializers.CharField(source="config_version.version", read_only=True)
    config_sha256 = serializers.CharField(source="config_version.sha256", read_only=True)
    plan_a = serializers.SerializerMethodField()
    plan_b = serializers.SerializerMethodField()
    eligible = serializers.SerializerMethodField()
    excluded = serializers.SerializerMethodField()
    eta_disclaimer = serializers.SerializerMethodField()

    class Meta:
        model = RankingSnapshot
        fields = [
            "id",
            "case_id",
            "config_version",
            "config_sha256",
            "evaluated_at",
            "required_static_capabilities",
            "required_readiness_resources",
            "added_capabilities_from_events",
            "plan_a",
            "plan_b",
            "plan_a_vs_b_explanation",
            "plan_b_corridor_note",
            "switch_recommendation",
            "eligible",
            "excluded",
            "input_snapshot",
            "heuristic_disclaimer",
            "eta_disclaimer",
            "created_at",
        ]

    def _ordered_candidates(self, obj: RankingSnapshot, *, eligible: bool):
        qs = obj.candidates.select_related("hospital").filter(is_eligible=eligible)
        if eligible:
            qs = qs.order_by("rank", "hospital__code")
        else:
            qs = qs.order_by("hospital__code")
        return DispatchCandidateSerializer(qs, many=True).data

    def get_plan_a(self, obj: RankingSnapshot):
        cand = obj.candidates.select_related("hospital").filter(plan_role="Plan A").first()
        return DispatchCandidateSerializer(cand).data if cand else None

    def get_plan_b(self, obj: RankingSnapshot):
        cand = obj.candidates.select_related("hospital").filter(plan_role="Plan B").first()
        return DispatchCandidateSerializer(cand).data if cand else None

    def get_eligible(self, obj: RankingSnapshot):
        return self._ordered_candidates(obj, eligible=True)

    def get_excluded(self, obj: RankingSnapshot):
        return self._ordered_candidates(obj, eligible=False)

    def get_eta_disclaimer(self, obj: RankingSnapshot) -> str:
        return "ETAs are static free-flow OpenStreetMap road estimates from self-hosted OSRM (no live traffic)."


class AuditEventSerializer(serializers.ModelSerializer):
    case_id = serializers.CharField(source="case.case_id", read_only=True, default=None)

    class Meta:
        model = AuditEvent
        fields = [
            "id",
            "event_type",
            "actor_label",
            "case_id",
            "object_type",
            "object_id",
            "timestamp",
            "payload",
        ]


class ConfigVersionSerializer(serializers.ModelSerializer):
    class Meta:
        model = ConfigVersion
        fields = [
            "version",
            "status",
            "sha256",
            "is_active",
            "payload",
            "created_at",
        ]


class HospitalDetailSerializer(serializers.ModelSerializer):
    capabilities = serializers.SerializerMethodField()
    latest_readiness = serializers.SerializerMethodField()

    class Meta:
        model = Hospital
        fields = [
            "code",
            "name",
            "short_name",
            "sector",
            "area",
            "ward",
            "pincode",
            "lat",
            "lon",
            "location_source",
            "verified_date",
            "active",
            "prior_successes",
            "prior_trials",
            "prior_simulated",
            "capabilities",
            "latest_readiness",
        ]

    def get_capabilities(self, obj: Hospital):
        return [
            {
                "capability_code": cap.capability_code,
                "is_available": cap.is_available,
                "source": cap.source,
                "simulated": cap.simulated,
            }
            for cap in obj.capabilities.order_by("capability_code")
        ]

    def get_latest_readiness(self, obj: Hospital):
        latest = obj.readiness_reports.order_by("-reported_at", "-id").first()
        if latest is None:
            return None
        return {
            "icu_status": latest.icu_status,
            "specialist_status": latest.specialist_status,
            "resource_statuses": latest.resource_statuses,
            "reported_at": latest.reported_at,
            "updated_by": latest.updated_by,
            "simulated": latest.simulated,
        }


class ConfirmPlanASerializer(serializers.Serializer):
    acknowledge_unverified = serializers.BooleanField(required=False, default=False)


class PreAlertRespondSerializer(serializers.Serializer):
    action = serializers.CharField(max_length=16)
    reason = serializers.CharField(max_length=32, required=False, allow_blank=True, default="")
    note = serializers.CharField(max_length=240, required=False, allow_blank=True, default="")


class PreAlertSerializer(serializers.ModelSerializer):
    case_id = serializers.CharField(source="case.case_id", read_only=True)
    hospital_code = serializers.CharField(source="hospital.code", read_only=True)
    hospital_name = serializers.CharField(source="hospital.name", read_only=True)
    hospital_short_name = serializers.CharField(source="hospital.short_name", read_only=True)
    responded_by_username = serializers.CharField(
        source="responded_by.username", read_only=True, default=None
    )

    class Meta:
        model = PreAlert
        fields = [
            "id",
            "case_id",
            "hospital_code",
            "hospital_name",
            "hospital_short_name",
            "plan_role",
            "payload",
            "sent_at",
            "timeout_at",
            "timeout_seconds",
            "response_state",
            "response_reason",
            "response_note",
            "responded_by_username",
            "responded_at",
            "unverified_acknowledged",
            "is_material_update",
            "is_superseded",
            "superseded_at",
            "superseded_by_id",
            "simulated",
        ]


class FallbackDecisionSerializer(serializers.Serializer):
    decision = serializers.CharField(max_length=16)
    reason = serializers.CharField(max_length=240, required=False, allow_blank=True, default="")
    acknowledge_unverified = serializers.BooleanField(required=False, default=False)


class FallbackProposalSerializer(serializers.ModelSerializer):
    case_id = serializers.CharField(source="case.case_id", read_only=True)
    previous_hospital_code = serializers.CharField(source="previous_hospital.code", read_only=True)
    previous_hospital_short_name = serializers.CharField(
        source="previous_hospital.short_name", read_only=True
    )
    proposed_hospital_code = serializers.CharField(
        source="proposed_hospital.code", read_only=True, default=None
    )
    proposed_hospital_short_name = serializers.CharField(
        source="proposed_hospital.short_name", read_only=True, default=None
    )
    decided_by_username = serializers.CharField(
        source="decided_by.username", read_only=True, default=None
    )
    resulting_pre_alert_id = serializers.IntegerField(
        source="resulting_pre_alert.pk", read_only=True, default=None
    )

    class Meta:
        model = FallbackProposal
        fields = [
            "id",
            "case_id",
            "trigger_pre_alert_id",
            "trigger_crew_event_id",
            "trigger_state",
            "previous_hospital_code",
            "previous_hospital_short_name",
            "proposed_hospital_code",
            "proposed_hospital_short_name",
            "previous_snapshot_id",
            "reranked_snapshot_id",
            "proposed_eta_minutes",
            "proposed_expected_time_min",
            "proposed_freshness_state",
            "reason",
            "change_summary",
            "status",
            "dispatcher_decision_reason",
            "decided_by_username",
            "decided_at",
            "resulting_pre_alert_id",
            "created_at",
        ]


class AmbulanceStateSerializer(serializers.ModelSerializer):
    route_destination_code = serializers.CharField(
        source="route_destination.code", read_only=True, default=None
    )
    route_destination_short_name = serializers.CharField(
        source="route_destination.short_name", read_only=True, default=None
    )

    class Meta:
        model = Ambulance
        fields = [
            "call_sign",
            "current_lat",
            "current_lon",
            "status",
            "route_destination_code",
            "route_destination_short_name",
            "route_geometry",
            "route_progress_index",
            "route_progress_pct",
            "simulated",
            "updated_at",
        ]


class CrewEventCreateSerializer(serializers.Serializer):
    event_type = serializers.CharField(max_length=32)
    vitals = serializers.DictField(required=False, default=dict)
    bleeding_control = serializers.CharField(max_length=24, required=False, default="Unknown")
    tourniquet = serializers.CharField(max_length=16, required=False, default="Unknown")
    crew_suggestion = serializers.CharField(max_length=240, required=False, allow_blank=True, default="")


class CrewEventSerializer(serializers.ModelSerializer):
    case_id = serializers.CharField(source="case.case_id", read_only=True)
    ambulance_call_sign = serializers.CharField(
        source="ambulance.call_sign", read_only=True, default=None
    )
    submitted_by_username = serializers.CharField(
        source="submitted_by.username", read_only=True
    )

    class Meta:
        model = CrewEvent
        fields = [
            "id",
            "case_id",
            "ambulance_call_sign",
            "submitted_by_username",
            "event_type",
            "vitals",
            "bleeding_control",
            "tourniquet",
            "crew_suggestion",
            "is_material",
            "previous_snapshot_id",
            "reranked_snapshot_id",
            "change_summary",
            "simulated",
            "created_at",
        ]


class ReadinessReportSerializer(serializers.ModelSerializer):
    hospital_code = serializers.CharField(source="hospital.code", read_only=True)

    class Meta:
        model = ReadinessReport
        fields = [
            "id",
            "hospital_code",
            "icu_status",
            "specialist_status",
            "resource_statuses",
            "reported_at",
            "updated_by",
            "simulated",
            "created_at",
        ]


class ReadinessUpdateInputSerializer(serializers.Serializer):
    icu_status = serializers.CharField(max_length=16)
    specialist_status = serializers.CharField(max_length=16)
    resource_statuses = serializers.DictField(required=False, default=dict)
    hospital_code = serializers.CharField(max_length=16, required=False, allow_blank=True, default="")


class HospitalReliabilityOutcomeSerializer(serializers.ModelSerializer):
    hospital_code = serializers.CharField(source="hospital.code", read_only=True)
    case_id = serializers.CharField(source="case.case_id", read_only=True, default=None)

    class Meta:
        model = HospitalReliabilityOutcome
        fields = [
            "id",
            "hospital_code",
            "case_id",
            "pre_alert_id",
            "outcome_type",
            "handover_confirmed",
            "note",
            "recorded_at",
            "simulated",
        ]


class ReadinessFeedbackFlagSerializer(serializers.ModelSerializer):
    hospital_code = serializers.CharField(source="hospital.code", read_only=True)
    hospital_short_name = serializers.CharField(source="hospital.short_name", read_only=True)
    case_id = serializers.CharField(source="case.case_id", read_only=True, default=None)

    class Meta:
        model = ReadinessFeedbackFlag
        fields = [
            "id",
            "hospital_code",
            "hospital_short_name",
            "case_id",
            "flag_type",
            "status",
            "reason",
            "evidence",
            "created_at",
            "resolved_at",
        ]

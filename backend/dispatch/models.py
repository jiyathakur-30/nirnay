"""Database models for NIRNAY backend core (plain lat/lon, no PostGIS).

Static hospital capabilities are kept strictly separate from dynamic readiness
reports. Operational data is marked `simulated=True` for hackathon provenance.
"""

from __future__ import annotations

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models
from django.utils import timezone


class ConfigVersion(models.Model):
    """Versioned matching configuration snapshot stored in PostgreSQL."""

    version = models.CharField(max_length=64, unique=True)
    status = models.CharField(max_length=128)
    payload = models.JSONField()
    sha256 = models.CharField(max_length=64)
    is_active = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.version} ({'active' if self.is_active else 'inactive'})"


class Hospital(models.Model):
    """Verified Mumbai hospital identity/location plus simulated acceptance prior."""

    code = models.CharField(max_length=16, unique=True)
    name = models.CharField(max_length=255)
    short_name = models.CharField(max_length=120)
    sector = models.CharField(max_length=64)
    area = models.CharField(max_length=120)
    ward = models.CharField(max_length=32, blank=True)
    pincode = models.CharField(max_length=16, blank=True)
    address = models.CharField(max_length=255, blank=True)
    lat = models.FloatField()
    lon = models.FloatField()
    er_contact_demo = models.CharField(max_length=64, blank=True)
    location_source = models.TextField()
    verified_date = models.DateField()
    active = models.BooleanField(default=True)

    # Simulated acceptance-prior counts used by the pure-Python matcher (Laplace smoothing).
    prior_successes = models.PositiveIntegerField(default=0)
    prior_trials = models.PositiveIntegerField(default=0)
    prior_simulated = models.BooleanField(default=True)

    class Meta:
        ordering = ["code"]

    def clean(self) -> None:
        if self.prior_successes > self.prior_trials:
            raise ValidationError("prior_successes cannot exceed prior_trials.")

    def __str__(self) -> str:
        return f"{self.code} — {self.short_name}"


class UserProfile(models.Model):
    """Role assignment and optional hospital scope for backend RBAC/object permissions."""

    class Role(models.TextChoices):
        DISPATCHER = "DISPATCHER", "Dispatcher"
        HOSPITAL = "HOSPITAL", "Hospital User"
        CREW = "CREW", "Crew / Attendant"
        ADMIN = "ADMIN", "Admin"

    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="profile",
    )
    role = models.CharField(max_length=20, choices=Role.choices)
    hospital = models.ForeignKey(
        Hospital,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="staff_profiles",
    )
    ambulance = models.ForeignKey(
        "Ambulance",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="crew_profiles",
    )

    def clean(self) -> None:
        if self.role == self.Role.HOSPITAL and self.hospital_id is None:
            raise ValidationError("Hospital users must be assigned to a hospital.")
        if self.role != self.Role.HOSPITAL and self.hospital_id is not None:
            raise ValidationError("Only hospital users should be scoped to a single hospital.")

    def __str__(self) -> str:
        scope = f" [{self.hospital.code}]" if self.hospital_id else ""
        return f"{self.user.username} ({self.role}{scope})"


class HospitalCapability(models.Model):
    """Static clinical capability profile (strictly separate from dynamic readiness)."""

    hospital = models.ForeignKey(
        Hospital,
        on_delete=models.CASCADE,
        related_name="capabilities",
    )
    capability_code = models.CharField(max_length=64)
    is_available = models.BooleanField(default=True)
    source = models.CharField(max_length=64, default="SIMULATED_SEED")
    config_version = models.CharField(max_length=64, default="default_v1")
    simulated = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        unique_together = [("hospital", "capability_code")]
        ordering = ["hospital__code", "capability_code"]

    def __str__(self) -> str:
        state = "YES" if self.is_available else "NO"
        return f"{self.hospital.code}:{self.capability_code}={state} (SIMULATED={self.simulated})"


class ReadinessReport(models.Model):
    """Dynamic operational readiness report (ICU Green/Amber/Red, specialist status)."""

    class IcuStatus(models.TextChoices):
        GREEN = "Green", "Green"
        AMBER = "Amber", "Amber"
        RED = "Red", "Red"
        UNKNOWN = "Unknown", "Unknown"

    class ResourceStatus(models.TextChoices):
        AVAILABLE = "Available", "Available"
        UNAVAILABLE = "Unavailable", "Unavailable"
        UNKNOWN = "Unknown", "Unknown"

    hospital = models.ForeignKey(
        Hospital,
        on_delete=models.CASCADE,
        related_name="readiness_reports",
    )
    icu_status = models.CharField(
        max_length=16,
        choices=IcuStatus.choices,
        default=IcuStatus.UNKNOWN,
    )
    specialist_status = models.CharField(
        max_length=16,
        choices=ResourceStatus.choices,
        default=ResourceStatus.UNKNOWN,
    )
    resource_statuses = models.JSONField(default=dict, blank=True)
    reported_at = models.DateTimeField(default=timezone.now)
    updated_by = models.CharField(max_length=120)
    simulated = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-reported_at", "-id"]

    def __str__(self) -> str:
        return f"{self.hospital.code} readiness @ {self.reported_at.isoformat()} (ICU={self.icu_status})"


class Ambulance(models.Model):
    """Demo ambulance entity (simulated position; never labelled live GPS)."""

    call_sign = models.CharField(max_length=32, unique=True)
    current_lat = models.FloatField()
    current_lon = models.FloatField()
    status = models.CharField(max_length=32, default="IDLE")
    route_geometry = models.JSONField(default=list, blank=True)
    route_progress_index = models.PositiveIntegerField(default=0)
    route_progress_pct = models.FloatField(default=0.0)
    route_destination = models.ForeignKey(
        Hospital,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="inbound_ambulances",
    )
    simulated = models.BooleanField(default=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["call_sign"]

    def __str__(self) -> str:
        return f"{self.call_sign} ({self.status})"


class EmergencyCase(models.Model):
    """Pseudonymous synthetic emergency case (no patient PII fields)."""

    class Status(models.TextChoices):
        CREATED = "CREATED", "Created"
        RANKED = "RANKED", "Ranked"
        PRE_ALERT_SENT = "PRE_ALERT_SENT", "Pre-Alert Sent"
        ACCEPTED = "ACCEPTED", "Accepted"
        DECLINED_CAPACITY = "DECLINED_CAPACITY", "Declined - Capacity"
        DECLINED_CAPABILITY = "DECLINED_CAPABILITY", "Declined - Capability"
        NO_REPLY = "NO_REPLY", "No Reply / Timed Out"
        NO_ELIGIBLE_HOSPITAL = "NO_ELIGIBLE_HOSPITAL", "No Eligible Hospital"
        ROUTING_ERROR = "ROUTING_ERROR", "Routing Error"

    case_id = models.CharField(max_length=64, unique=True)
    pickup_lat = models.FloatField()
    pickup_lon = models.FloatField()
    condition = models.CharField(max_length=64, default="trauma")
    age_band = models.CharField(max_length=32)
    severity = models.CharField(max_length=32, default="high")
    structured_vitals = models.JSONField(default=dict, blank=True)
    active_events = models.JSONField(default=list, blank=True)
    status = models.CharField(
        max_length=32,
        choices=Status.choices,
        default=Status.CREATED,
    )
    ambulance = models.ForeignKey(
        Ambulance,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="cases",
    )
    selected_hospital = models.ForeignKey(
        Hospital,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="assigned_cases",
    )
    excluded_hospital_ids = models.JSONField(default=list, blank=True)
    hospital_exclusion_reasons = models.JSONField(default=dict, blank=True)
    clinical_diversion_note = models.CharField(max_length=240, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_cases",
    )
    idempotency_key = models.CharField(max_length=128, unique=True, null=True, blank=True)
    simulated = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.case_id} ({self.condition}, {self.status})"


class RankingSnapshot(models.Model):
    """Persisted output and input provenance for a single ranking invocation."""

    case = models.ForeignKey(
        EmergencyCase,
        on_delete=models.CASCADE,
        related_name="ranking_snapshots",
    )
    config_version = models.ForeignKey(
        ConfigVersion,
        on_delete=models.PROTECT,
        related_name="ranking_snapshots",
    )
    evaluated_at = models.DateTimeField()
    plan_a_hospital = models.ForeignKey(
        Hospital,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="plan_a_snapshots",
    )
    plan_b_hospital = models.ForeignKey(
        Hospital,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="plan_b_snapshots",
    )
    plan_a_vs_b_explanation = models.TextField()
    plan_b_corridor_note = models.JSONField(null=True, blank=True)
    switch_recommendation = models.JSONField(default=dict)
    required_static_capabilities = models.JSONField(default=list)
    required_readiness_resources = models.JSONField(default=list)
    added_capabilities_from_events = models.JSONField(default=list)
    input_snapshot = models.JSONField(default=dict)
    heuristic_disclaimer = models.TextField()
    idempotency_key = models.CharField(max_length=128, unique=True, null=True, blank=True)
    created_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="ranking_snapshots",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"Snapshot#{self.pk} for {self.case.case_id} ({self.config_version.version})"


class DispatchCandidate(models.Model):
    """Per-hospital eligible or excluded outcome linked to a RankingSnapshot."""

    snapshot = models.ForeignKey(
        RankingSnapshot,
        on_delete=models.CASCADE,
        related_name="candidates",
    )
    hospital = models.ForeignKey(
        Hospital,
        on_delete=models.PROTECT,
        related_name="dispatch_candidates",
    )
    is_eligible = models.BooleanField()
    rank = models.PositiveIntegerField(null=True, blank=True)
    plan_role = models.CharField(max_length=16, blank=True)
    exclusion_codes = models.JSONField(default=list, blank=True)
    exclusion_reasons = models.JSONField(default=list, blank=True)

    eta_minutes = models.FloatField(null=True, blank=True)
    distance_meters = models.FloatField(null=True, blank=True)
    route_geometry = models.JSONField(default=list, blank=True)
    freshness_state = models.CharField(max_length=16, blank=True)
    report_age_minutes = models.FloatField(null=True, blank=True)
    freshness_weight = models.FloatField(null=True, blank=True)
    p_reported = models.FloatField(null=True, blank=True)
    p_reported_components = models.JSONField(default=dict, blank=True)
    limiting_resource = models.CharField(max_length=64, blank=True)
    p_prior = models.FloatField(null=True, blank=True)
    prior_successes = models.PositiveIntegerField(null=True, blank=True)
    prior_trials = models.PositiveIntegerField(null=True, blank=True)
    p_acceptance = models.FloatField(null=True, blank=True)
    penalty_min = models.FloatField(null=True, blank=True)
    expected_time_min = models.FloatField(null=True, blank=True)
    matched_capabilities = models.JSONField(default=list, blank=True)
    warnings = models.JSONField(default=list, blank=True)
    explanation = models.TextField(blank=True)
    simulated_data_used = models.BooleanField(default=True)

    class Meta:
        unique_together = [("snapshot", "hospital")]
        ordering = ["-is_eligible", "rank", "hospital__code"]

    def __str__(self) -> str:
        status = f"Rank {self.rank}" if self.is_eligible else "Excluded"
        return f"{self.hospital.code} ({status})"


class PreAlert(models.Model):
    """Hospital pre-alert containing the minimum structured payload (Spec §9.1)."""

    class ResponseState(models.TextChoices):
        PENDING = "PENDING", "Pending"
        ACCEPTED = "ACCEPTED", "Accepted"
        DECLINED_CAPACITY = "DECLINED_CAPACITY", "Declined - Capacity"
        DECLINED_CAPABILITY = "DECLINED_CAPABILITY", "Declined - Capability"
        NO_REPLY = "NO_REPLY", "No Reply / Timed Out"

    case = models.ForeignKey(
        EmergencyCase,
        on_delete=models.CASCADE,
        related_name="pre_alerts",
    )
    hospital = models.ForeignKey(
        Hospital,
        on_delete=models.PROTECT,
        related_name="pre_alerts",
    )
    snapshot = models.ForeignKey(
        RankingSnapshot,
        on_delete=models.PROTECT,
        related_name="pre_alerts",
    )
    plan_role = models.CharField(max_length=16, default="Plan A")
    payload = models.JSONField(default=dict)
    sent_at = models.DateTimeField(default=timezone.now)
    timeout_at = models.DateTimeField()
    timeout_seconds = models.PositiveIntegerField(default=60)
    response_state = models.CharField(
        max_length=32,
        choices=ResponseState.choices,
        default=ResponseState.PENDING,
    )
    response_reason = models.CharField(max_length=32, blank=True)
    response_note = models.CharField(max_length=240, blank=True)
    responded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="pre_alert_responses",
    )
    responded_at = models.DateTimeField(null=True, blank=True)
    unverified_acknowledged = models.BooleanField(default=False)
    is_material_update = models.BooleanField(default=False)
    is_superseded = models.BooleanField(default=False)
    superseded_at = models.DateTimeField(null=True, blank=True)
    superseded_by = models.ForeignKey(
        "self",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="supersedes",
    )
    idempotency_key = models.CharField(max_length=128, unique=True, null=True, blank=True)
    simulated = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-sent_at", "-id"]

    def __str__(self) -> str:
        return f"PreAlert#{self.pk} {self.case.case_id} -> {self.hospital.code} ({self.response_state})"


class DispatchDecision(models.Model):
    """Explicit dispatcher confirmation / authority decision record."""

    class DecisionType(models.TextChoices):
        CONFIRM_PLAN_A = "CONFIRM_PLAN_A", "Confirm Plan A"
        APPROVE_FALLBACK = "APPROVE_FALLBACK", "Approve Plan B Fallback"
        REJECT_FALLBACK = "REJECT_FALLBACK", "Reject Plan B Fallback"

    case = models.ForeignKey(
        EmergencyCase,
        on_delete=models.CASCADE,
        related_name="decisions",
    )
    selected_hospital = models.ForeignKey(
        Hospital,
        on_delete=models.PROTECT,
        related_name="dispatch_decisions",
    )
    decision_type = models.CharField(max_length=32, choices=DecisionType.choices)
    dispatcher = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="dispatch_decisions",
    )
    reason = models.CharField(max_length=240, blank=True)
    unverified_acknowledged = models.BooleanField(default=False)
    timestamp = models.DateTimeField(default=timezone.now)
    idempotency_key = models.CharField(max_length=128, unique=True, null=True, blank=True)

    class Meta:
        ordering = ["timestamp", "id"]

    def __str__(self) -> str:
        return f"{self.decision_type} {self.case.case_id} -> {self.selected_hospital.code}"


class FallbackProposal(models.Model):
    """Dispatcher-reviewable Plan B fallback proposal after decline or timeout."""

    class Status(models.TextChoices):
        PENDING = "PENDING", "Pending Dispatcher Decision"
        APPROVED = "APPROVED", "Approved"
        REJECTED = "REJECTED", "Rejected"
        NO_ELIGIBLE_HOSPITAL = "NO_ELIGIBLE_HOSPITAL", "No Eligible Hospital"

    case = models.ForeignKey(
        EmergencyCase,
        on_delete=models.CASCADE,
        related_name="fallback_proposals",
    )
    trigger_pre_alert = models.OneToOneField(
        PreAlert,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="fallback_proposal",
    )
    trigger_crew_event = models.OneToOneField(
        "CrewEvent",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="fallback_proposal",
    )
    trigger_state = models.CharField(max_length=32)
    previous_hospital = models.ForeignKey(
        Hospital,
        on_delete=models.PROTECT,
        related_name="fallback_from_proposals",
    )
    proposed_hospital = models.ForeignKey(
        Hospital,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="fallback_to_proposals",
    )
    previous_snapshot = models.ForeignKey(
        RankingSnapshot,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="previous_for_proposals",
    )
    reranked_snapshot = models.ForeignKey(
        RankingSnapshot,
        on_delete=models.PROTECT,
        related_name="reranked_for_proposals",
    )
    proposed_eta_minutes = models.FloatField(null=True, blank=True)
    proposed_expected_time_min = models.FloatField(null=True, blank=True)
    proposed_freshness_state = models.CharField(max_length=16, blank=True)
    reason = models.TextField()
    change_summary = models.JSONField(default=dict, blank=True)
    status = models.CharField(
        max_length=32,
        choices=Status.choices,
        default=Status.PENDING,
    )
    dispatcher_decision_reason = models.CharField(max_length=240, blank=True)
    decided_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="decided_fallbacks",
    )
    decided_at = models.DateTimeField(null=True, blank=True)
    resulting_pre_alert = models.ForeignKey(
        PreAlert,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="approved_from_proposal",
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        target = self.proposed_hospital.code if self.proposed_hospital_id else "NONE"
        return f"Fallback#{self.pk} {self.case.case_id}: {self.previous_hospital.code} -> {target} ({self.status})"


class CrewEvent(models.Model):
    """Structured crew/attendant event (heavy bleeding or clinical diversion)."""

    class EventType(models.TextChoices):
        HEAVY_BLEEDING = "HEAVY_BLEEDING", "Heavy Bleeding"
        CLINICAL_DIVERSION = "CLINICAL_DIVERSION", "Clinical Diversion"

    class BleedingControl(models.TextChoices):
        CONTROLLED = "Controlled", "Controlled"
        NOT_CONTROLLED = "Not Controlled", "Not Controlled"
        UNKNOWN = "Unknown", "Unknown"

    class Tourniquet(models.TextChoices):
        YES = "Yes", "Yes"
        NO = "No", "No"
        UNKNOWN = "Unknown", "Unknown"

    case = models.ForeignKey(
        EmergencyCase,
        on_delete=models.CASCADE,
        related_name="crew_events",
    )
    ambulance = models.ForeignKey(
        Ambulance,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="crew_events",
    )
    submitted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="crew_events",
    )
    event_type = models.CharField(max_length=32, choices=EventType.choices)
    vitals = models.JSONField(default=dict, blank=True)
    bleeding_control = models.CharField(
        max_length=24,
        choices=BleedingControl.choices,
        default=BleedingControl.UNKNOWN,
    )
    tourniquet = models.CharField(
        max_length=16,
        choices=Tourniquet.choices,
        default=Tourniquet.UNKNOWN,
    )
    crew_suggestion = models.CharField(max_length=240, blank=True)
    is_material = models.BooleanField(default=True)
    previous_snapshot = models.ForeignKey(
        RankingSnapshot,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="before_crew_events",
    )
    reranked_snapshot = models.ForeignKey(
        RankingSnapshot,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="after_crew_events",
    )
    change_summary = models.JSONField(default=dict, blank=True)
    idempotency_key = models.CharField(max_length=128, unique=True, null=True, blank=True)
    simulated = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"CrewEvent#{self.pk} {self.case.case_id} ({self.event_type})"


class HospitalReliabilityOutcome(models.Model):
    """Historical simulated acceptance/handover outcome used to update reliability priors.

    No Reply / Timeout and Capability Declines are strictly excluded from capacity prior counts.
    """

    class OutcomeType(models.TextChoices):
        ACCEPTED = "ACCEPTED", "Accepted / Handover Confirmed"
        CAPACITY_DECLINED = "CAPACITY_DECLINED", "Declined - Capacity"

    hospital = models.ForeignKey(
        Hospital,
        on_delete=models.CASCADE,
        related_name="reliability_outcomes",
    )
    case = models.ForeignKey(
        EmergencyCase,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reliability_outcomes",
    )
    pre_alert = models.ForeignKey(
        PreAlert,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="reliability_outcomes",
    )
    outcome_type = models.CharField(max_length=32, choices=OutcomeType.choices)
    handover_confirmed = models.BooleanField(default=True)
    reported_icu_at_response = models.CharField(max_length=16, blank=True)
    note = models.CharField(max_length=240, blank=True)
    recorded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="recorded_outcomes",
    )
    recorded_at = models.DateTimeField(default=timezone.now)
    simulated = models.BooleanField(default=True)

    class Meta:
        ordering = ["-recorded_at", "-id"]

    def __str__(self) -> str:
        return f"{self.hospital.code} {self.outcome_type} @ {self.recorded_at.isoformat()}"


class ReadinessFeedbackFlag(models.Model):
    """Advisory feedback flags surfaced to dispatchers/admins without silently altering readiness."""

    class FlagType(models.TextChoices):
        VERIFY_GREEN_CAPACITY = "VERIFY_GREEN_CAPACITY", "Verify Green Capacity Report"
        REVIEW_CAPABILITY_PROFILE = "REVIEW_CAPABILITY_PROFILE", "Review Static Capability Profile"

    class Status(models.TextChoices):
        OPEN = "OPEN", "Open"
        ACKNOWLEDGED = "ACKNOWLEDGED", "Acknowledged"
        RESOLVED = "RESOLVED", "Resolved"

    hospital = models.ForeignKey(
        Hospital,
        on_delete=models.CASCADE,
        related_name="feedback_flags",
    )
    case = models.ForeignKey(
        EmergencyCase,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="feedback_flags",
    )
    flag_type = models.CharField(max_length=40, choices=FlagType.choices)
    status = models.CharField(max_length=20, choices=Status.choices, default=Status.OPEN)
    reason = models.TextField()
    evidence = models.JSONField(default=dict, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    resolved_at = models.DateTimeField(null=True, blank=True)
    resolved_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="resolved_feedback_flags",
    )

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self) -> str:
        return f"{self.hospital.code} {self.flag_type} ({self.status})"


class AuditEvent(models.Model):
    """Append-only application-level audit event (not claimed DB-immutable/tamper-evident)."""

    event_type = models.CharField(max_length=64)
    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="audit_events",
    )
    actor_label = models.CharField(max_length=120, blank=True)
    case = models.ForeignKey(
        EmergencyCase,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="audit_events",
    )
    object_type = models.CharField(max_length=64)
    object_id = models.CharField(max_length=128)
    timestamp = models.DateTimeField(default=timezone.now)
    payload = models.JSONField(default=dict, blank=True)
    idempotency_key = models.CharField(max_length=128, unique=True, null=True, blank=True)

    class Meta:
        ordering = ["timestamp", "id"]

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise ValueError("AuditEvent is append-only at the application level and cannot be updated.")
        super().save(*args, **kwargs)

    def delete(self, *args, **kwargs):
        raise PermissionError("AuditEvent is append-only at the application level and cannot be deleted.")

    def __str__(self) -> str:
        return f"{self.event_type} [{self.object_type}:{self.object_id}]"

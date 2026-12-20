from django.contrib import admin

from dispatch.models import (
    Ambulance,
    AuditEvent,
    ConfigVersion,
    CrewEvent,
    DispatchCandidate,
    DispatchDecision,
    EmergencyCase,
    FallbackProposal,
    Hospital,
    HospitalCapability,
    HospitalReliabilityOutcome,
    PreAlert,
    RankingSnapshot,
    ReadinessFeedbackFlag,
    ReadinessReport,
    UserProfile,
)


@admin.register(AuditEvent)
class AuditEventAdmin(admin.ModelAdmin):
    list_display = ("timestamp", "event_type", "actor_label", "case", "object_type", "object_id")
    readonly_fields = [f.name for f in AuditEvent._meta.fields]

    def has_change_permission(self, request, obj=None) -> bool:
        return False

    def has_delete_permission(self, request, obj=None) -> bool:
        return False


admin.site.register(ConfigVersion)
admin.site.register(Hospital)
admin.site.register(UserProfile)
admin.site.register(HospitalCapability)
admin.site.register(ReadinessReport)
admin.site.register(Ambulance)
admin.site.register(EmergencyCase)
admin.site.register(RankingSnapshot)
admin.site.register(DispatchCandidate)
admin.site.register(PreAlert)
admin.site.register(DispatchDecision)
admin.site.register(FallbackProposal)
admin.site.register(CrewEvent)
admin.site.register(HospitalReliabilityOutcome)
admin.site.register(ReadinessFeedbackFlag)

from django.urls import path

from dispatch.views import (
    AmbulanceListView,
    AuthLoginView,
    AuthLogoutView,
    AuthMeView,
    CaseAuditView,
    CaseConfirmPlanAView,
    CaseCreateView,
    CaseDetailView,
    CasePreAlertsView,
    CaseRankedHospitalsView,
    CaseRankView,
    ConfigVersionView,
    DispatchAlertsView,
    HospitalDetailView,
    HospitalInboxView,
    HospitalListView,
    PreAlertRespondView,
)

urlpatterns = [
    path("auth/login/", AuthLoginView.as_view(), name="auth-login"),
    path("auth/logout/", AuthLogoutView.as_view(), name="auth-logout"),
    path("auth/me/", AuthMeView.as_view(), name="auth-me"),
    path("cases/", CaseCreateView.as_view(), name="case-create"),
    path("cases/<str:case_id>/", CaseDetailView.as_view(), name="case-detail"),
    path("cases/<str:case_id>/rank/", CaseRankView.as_view(), name="case-rank"),
    path(
        "cases/<str:case_id>/ranked-hospitals/",
        CaseRankedHospitalsView.as_view(),
        name="case-ranked-hospitals",
    ),
    path(
        "cases/<str:case_id>/confirm-plan-a/",
        CaseConfirmPlanAView.as_view(),
        name="case-confirm-plan-a",
    ),
    path(
        "cases/<str:case_id>/pre-alerts/",
        CasePreAlertsView.as_view(),
        name="case-pre-alerts",
    ),
    path("cases/<str:case_id>/audit/", CaseAuditView.as_view(), name="case-audit"),
    path("hospital/inbox/", HospitalInboxView.as_view(), name="hospital-inbox"),
    path(
        "pre-alerts/<int:pre_alert_id>/respond/",
        PreAlertRespondView.as_view(),
        name="pre-alert-respond",
    ),
    path("dispatch/alerts/", DispatchAlertsView.as_view(), name="dispatch-alerts"),
    path("config/version/", ConfigVersionView.as_view(), name="config-version"),
    path("hospitals/", HospitalListView.as_view(), name="hospital-list"),
    path("hospitals/<str:code>/", HospitalDetailView.as_view(), name="hospital-detail"),
    path("ambulances/", AmbulanceListView.as_view(), name="ambulance-list"),
]

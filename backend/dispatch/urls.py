from django.urls import path

from dispatch.views import (
    AmbulanceListView,
    AuthLoginView,
    AuthLogoutView,
    AuthMeView,
    CaseAuditView,
    CaseCreateView,
    CaseDetailView,
    CaseRankedHospitalsView,
    CaseRankView,
    ConfigVersionView,
    HospitalDetailView,
    HospitalListView,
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
    path("cases/<str:case_id>/audit/", CaseAuditView.as_view(), name="case-audit"),
    path("config/version/", ConfigVersionView.as_view(), name="config-version"),
    path("hospitals/", HospitalListView.as_view(), name="hospital-list"),
    path("hospitals/<str:code>/", HospitalDetailView.as_view(), name="hospital-detail"),
    path("ambulances/", AmbulanceListView.as_view(), name="ambulance-list"),
]

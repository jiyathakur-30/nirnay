from django.urls import path

from dispatch.views import (
    CaseAuditView,
    CaseCreateView,
    CaseDetailView,
    CaseRankedHospitalsView,
    CaseRankView,
    ConfigVersionView,
    HospitalDetailView,
)

urlpatterns = [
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
    path("hospitals/<str:code>/", HospitalDetailView.as_view(), name="hospital-detail"),
]

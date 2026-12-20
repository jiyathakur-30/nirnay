"""Automated tests for NIRNAY Phase 2 backend core."""

from __future__ import annotations

import io
import json
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.test import TestCase
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from dispatch.models import (
    Ambulance,
    AuditEvent,
    ConfigVersion,
    EmergencyCase,
    Hospital,
    HospitalCapability,
    RankingSnapshot,
    ReadinessReport,
)
from dispatch.osrm import OSRMClient, OSRMRoute, OSRMUnavailableError


def _fake_routes_for_hospitals(origin_lat, origin_lon, hospitals):
    """Deterministic fake OSRM routes for isolated unit/API tests."""
    out = {}
    base_eta = 8.0
    for idx, hosp in enumerate(sorted(hospitals, key=lambda h: h.code)):
        eta = base_eta + idx * 1.2
        # Give alternating geometry corridors so soft corridor logic is exercised deterministically
        if idx % 2 == 0:
            geom = ((72.830, 19.000), (72.830, 19.015), (hosp.lon, hosp.lat))
        else:
            geom = ((72.830, 19.000), (72.880, 19.010), (hosp.lon, hosp.lat))
        out[hosp.code] = OSRMRoute(
            eta_minutes=eta,
            distance_meters=eta * 500.0,
            geometry=geom,
        )
    return out


class Phase2BackendTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        with patch.dict("os.environ", {"DEMO_USER_PASSWORD": "test-only-demo-password"}):
            call_command("seed_demo", stdout=io.StringIO())
        user_model = get_user_model()
        cls.dispatcher = user_model.objects.get(username="dispatcher")
        cls.admin = user_model.objects.get(username="admin")
        cls.hospital_h01 = user_model.objects.get(username="hospital_H01")
        cls.hospital_h02 = user_model.objects.get(username="hospital_H02")

        cls.dispatcher_token = Token.objects.get(user=cls.dispatcher).key
        cls.h01_token = Token.objects.get(user=cls.hospital_h01).key
        cls.h02_token = Token.objects.get(user=cls.hospital_h02).key

    def _client(self, token: str | None = None) -> APIClient:
        client = APIClient()
        if token:
            client.credentials(HTTP_AUTHORIZATION=f"Token {token}")
        return client

    def _create_case(self, client: APIClient, case_id: str = "CASE-T01", idem_key: str | None = None):
        headers = {"HTTP_IDEMPOTENCY_KEY": idem_key} if idem_key else {}
        return client.post(
            "/api/cases/",
            {
                "case_id": case_id,
                "pickup_lat": 19.0176,
                "pickup_lon": 72.8428,
                "condition": "trauma",
                "age_band": "18-39",
                "severity": "high",
                "structured_vitals": {"hr": 118, "spo2": 95},
                "ambulance_call_sign": "AMB-01",
            },
            format="json",
            **headers,
        )

    def test_seed_demo_is_idempotent(self):
        with patch.dict("os.environ", {"DEMO_USER_PASSWORD": "test-only-demo-password"}):
            call_command("seed_demo", stdout=io.StringIO())
        self.assertEqual(ConfigVersion.objects.filter(is_active=True).count(), 1)
        self.assertEqual(Hospital.objects.count(), 12)
        self.assertEqual(HospitalCapability.objects.count(), 60)  # 12 * 5
        self.assertEqual(ReadinessReport.objects.count(), 11)     # H10 intentionally omitted
        self.assertEqual(Ambulance.objects.count(), 3)
        self.assertEqual(AuditEvent.objects.filter(event_type="DEMO_DATA_SEEDED").count(), 1)
        self.assertTrue(all(h.prior_simulated for h in Hospital.objects.all()))
        self.assertTrue(all(c.simulated for c in HospitalCapability.objects.all()))
        self.assertTrue(all(r.simulated for r in ReadinessReport.objects.all()))

    def test_unauthenticated_requests_rejected(self):
        anon = self._client()
        self.assertEqual(anon.get("/api/config/version/").status_code, 401)
        self.assertEqual(anon.post("/api/cases/", {}, format="json").status_code, 401)
        self.assertEqual(anon.get("/api/cases/CASE-X/").status_code, 401)
        self.assertEqual(anon.post("/api/cases/CASE-X/rank/", {}, format="json").status_code, 401)
        self.assertEqual(anon.get("/api/cases/CASE-X/ranked-hospitals/").status_code, 401)
        self.assertEqual(anon.get("/api/cases/CASE-X/audit/").status_code, 401)
        self.assertEqual(anon.get("/api/hospitals/H01/").status_code, 401)

    def test_config_version_endpoint(self):
        resp = self._client(self.dispatcher_token).get("/api/config/version/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.data["version"], "default_v1")
        self.assertTrue(resp.data["is_active"])
        self.assertEqual(len(resp.data["sha256"]), 64)
        self.assertEqual(resp.data["payload"]["expected_time"]["refusal_penalty_min"], 8.0)

        # Authenticated hospital user can read active config provenance too
        h_resp = self._client(self.h01_token).get("/api/config/version/")
        self.assertEqual(h_resp.status_code, 200)

    def test_case_creation_rejects_pii_and_supports_idempotency(self):
        client = self._client(self.dispatcher_token)

        pii_resp = client.post(
            "/api/cases/",
            {
                "case_id": "CASE-PII",
                "pickup_lat": 19.01,
                "pickup_lon": 72.84,
                "condition": "trauma",
                "age_band": "18-39",
                "patient_name": "Should Reject",
            },
            format="json",
        )
        self.assertEqual(pii_resp.status_code, 400)

        first = self._create_case(client, case_id="CASE-IDEM", idem_key="idem-case-1")
        second = self._create_case(client, case_id="CASE-IDEM", idem_key="idem-case-1")
        self.assertEqual(first.status_code, 201)
        self.assertEqual(second.status_code, 200)
        self.assertTrue(second.data["idempotent_replay"])
        self.assertEqual(EmergencyCase.objects.filter(case_id="CASE-IDEM").count(), 1)
        self.assertEqual(
            AuditEvent.objects.filter(case__case_id="CASE-IDEM", event_type="CASE_CREATED").count(),
            1,
        )

    @patch(
        "dispatch.osrm.OSRMClient.fetch_routes_for_hospitals",
        side_effect=lambda origin_lat, origin_lon, hospitals: _fake_routes_for_hospitals(
            origin_lat, origin_lon, hospitals
        ),
    )
    def test_ranking_persists_snapshot_uses_matcher_and_preserves_exclusions(self, _mock_osrm):
        client = self._client(self.dispatcher_token)
        create_resp = self._create_case(client, case_id="CASE-RANK1")
        self.assertEqual(create_resp.status_code, 201)

        rank_resp = client.post(
            "/api/cases/CASE-RANK1/rank/",
            {},
            format="json",
            HTTP_IDEMPOTENCY_KEY="idem-rank-1",
        )
        self.assertEqual(rank_resp.status_code, 201)
        self.assertEqual(rank_resp.data["config_version"], "default_v1")
        self.assertEqual(len(rank_resp.data["config_sha256"]), 64)
        self.assertIsNotNone(rank_resp.data["plan_a"])
        self.assertIsNotNone(rank_resp.data["plan_b"])
        self.assertIn("static free-flow", rank_resp.data["eta_disclaimer"])
        self.assertIn("uncalibrated", rank_resp.data["heuristic_disclaimer"])

        # Exclusions must include H05 (missing static trauma_surgery) and H03 (fresh Unavailable specialist)
        excl_map = {e["hospital_code"]: e for e in rank_resp.data["excluded"]}
        self.assertIn("H05", excl_map)
        self.assertIn("missing_static_capability", excl_map["H05"]["exclusion_codes"])
        self.assertIn("H03", excl_map)
        self.assertIn("fresh_unavailable:specialist", excl_map["H03"]["exclusion_codes"])

        # Stale/unverified must NOT be excluded: H04 (stale Unavail), H09 (>180m), H10 (missing)
        elig_map = {e["hospital_code"]: e for e in rank_resp.data["eligible"]}
        self.assertIn("H04", elig_map)
        self.assertEqual(elig_map["H04"]["freshness_state"], "STALE")
        self.assertIn("H09", elig_map)
        self.assertEqual(elig_map["H09"]["freshness_state"], "UNVERIFIED")
        self.assertIn("H10", elig_map)
        self.assertEqual(elig_map["H10"]["freshness_state"], "UNVERIFIED")
        self.assertEqual(elig_map["H10"]["p_prior"], 0.5)  # cold start (0,0)

        # Input provenance snapshot retained
        self.assertEqual(len(rank_resp.data["input_snapshot"]["hospitals"]), 12)

        # Idempotent replay returns same snapshot without duplication
        replay = client.post(
            "/api/cases/CASE-RANK1/rank/",
            {},
            format="json",
            HTTP_IDEMPOTENCY_KEY="idem-rank-1",
        )
        self.assertEqual(replay.status_code, 200)
        self.assertTrue(replay.data["idempotent_replay"])
        self.assertEqual(replay.data["id"], rank_resp.data["id"])
        self.assertEqual(RankingSnapshot.objects.filter(case__case_id="CASE-RANK1").count(), 1)

        # GET ranked-hospitals returns same persisted snapshot
        get_ranked = client.get("/api/cases/CASE-RANK1/ranked-hospitals/")
        self.assertEqual(get_ranked.status_code, 200)
        self.assertEqual(get_ranked.data["id"], rank_resp.data["id"])

        # Audit timeline records creation and ranking
        audit_resp = client.get("/api/cases/CASE-RANK1/audit/")
        self.assertEqual(audit_resp.status_code, 200)
        event_types = [e["event_type"] for e in audit_resp.data["events"]]
        self.assertEqual(event_types, ["CASE_CREATED", "RANKING_COMPLETED"])

    def test_hospital_user_object_level_isolation(self):
        disp = self._client(self.dispatcher_token)
        self._create_case(disp, case_id="CASE-H01")
        self._create_case(disp, case_id="CASE-H02")
        h01_obj = Hospital.objects.get(code="H01")
        h02_obj = Hospital.objects.get(code="H02")
        EmergencyCase.objects.filter(case_id="CASE-H01").update(selected_hospital=h01_obj)
        EmergencyCase.objects.filter(case_id="CASE-H02").update(selected_hospital=h02_obj)

        h01_client = self._client(self.h01_token)
        # Own hospital and assigned case allowed
        self.assertEqual(h01_client.get("/api/hospitals/H01/").status_code, 200)
        self.assertEqual(h01_client.get("/api/cases/CASE-H01/").status_code, 200)

        # Other hospital record & other hospital's case MUST be denied (403)
        self.assertEqual(h01_client.get("/api/hospitals/H02/").status_code, 403)
        self.assertEqual(h01_client.get("/api/cases/CASE-H02/").status_code, 403)

        # Hospital users cannot create cases, rank, read ranked-hospitals, or read audit
        self.assertEqual(self._create_case(h01_client, case_id="CASE-DENY").status_code, 403)
        self.assertEqual(h01_client.post("/api/cases/CASE-H01/rank/", {}, format="json").status_code, 403)
        self.assertEqual(h01_client.get("/api/cases/CASE-H01/ranked-hospitals/").status_code, 403)
        self.assertEqual(h01_client.get("/api/cases/CASE-H01/audit/").status_code, 403)

    @patch(
        "dispatch.osrm.OSRMClient.fetch_routes_for_hospitals",
        side_effect=OSRMUnavailableError("connection refused"),
    )
    def test_osrm_outage_returns_explicit_error_and_never_fabricates_ranking(self, _mock_osrm):
        client = self._client(self.dispatcher_token)
        self._create_case(client, case_id="CASE-OSRM-DOWN")

        rank_resp = client.post("/api/cases/CASE-OSRM-DOWN/rank/", {}, format="json")
        self.assertEqual(rank_resp.status_code, 503)
        self.assertEqual(rank_resp.data["error_code"], "OSRM_UNAVAILABLE")
        self.assertEqual(RankingSnapshot.objects.filter(case__case_id="CASE-OSRM-DOWN").count(), 0)

        case = EmergencyCase.objects.get(case_id="CASE-OSRM-DOWN")
        self.assertEqual(case.status, EmergencyCase.Status.ROUTING_ERROR)
        self.assertTrue(
            AuditEvent.objects.filter(
                case=case, event_type="RANKING_FAILED_OSRM_UNAVAILABLE"
            ).exists()
        )

    def test_osrm_client_rejects_bad_payloads(self):
        client = OSRMClient("http://127.0.0.1:5000", timeout_seconds=1.0)

        class _FakeResp:
            status = 200

            def __init__(self, body: str):
                self._body = body

            def read(self):
                return self._body.encode("utf-8")

            def __enter__(self):
                return self

            def __exit__(self, *args):
                return False

        with patch("urllib.request.urlopen", return_value=_FakeResp(json.dumps({"code": "NoRoute"}))):
            with self.assertRaises(OSRMUnavailableError):
                client.fetch_route(19.0, 72.84, 19.05, 72.83)

        with patch("urllib.request.urlopen", return_value=_FakeResp("not-json")):
            with self.assertRaises(OSRMUnavailableError):
                client.fetch_route(19.0, 72.84, 19.05, 72.83)

    def test_audit_event_is_append_only_at_application_level(self):
        evt = AuditEvent.objects.create(
            event_type="TEST_EVENT",
            actor=self.dispatcher,
            actor_label="dispatcher",
            object_type="System",
            object_id="test",
            payload={},
        )
        evt.event_type = "TAMPERED"
        with self.assertRaises(ValueError):
            evt.save()
        with self.assertRaises(PermissionError):
            evt.delete()

    def test_auth_login_me_logout_and_scoped_hospital_list(self):
        anon = self._client()
        bad_login = anon.post(
            "/api/auth/login/",
            {"username": "dispatcher", "password": "wrong-password"},
            format="json",
        )
        self.assertEqual(bad_login.status_code, 401)

        ok_login = anon.post(
            "/api/auth/login/",
            {"username": "dispatcher", "password": "test-only-demo-password"},
            format="json",
        )
        self.assertEqual(ok_login.status_code, 200)
        token = ok_login.data["token"]
        self.assertEqual(ok_login.data["user"]["role"], "DISPATCHER")

        disp = self._client(token)
        self.assertEqual(disp.get("/api/auth/me/").data["username"], "dispatcher")
        self.assertEqual(len(disp.get("/api/hospitals/").data), 12)
        self.assertEqual(len(disp.get("/api/ambulances/").data), 3)

        # Hospital user list is strictly scoped to own hospital (1 row)
        h01 = self._client(self.h01_token)
        h_list = h01.get("/api/hospitals/")
        self.assertEqual(h_list.status_code, 200)
        self.assertEqual([h["code"] for h in h_list.data], ["H01"])
        self.assertEqual(h01.get("/api/ambulances/").status_code, 403)

        # Logout revokes token
        self.assertEqual(disp.post("/api/auth/logout/").status_code, 200)
        self.assertEqual(disp.get("/api/auth/me/").status_code, 401)

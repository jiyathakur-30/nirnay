"""Automated tests for NIRNAY Phase 2 backend core."""

from __future__ import annotations

import io
import json
from datetime import timedelta
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.management import CommandError, call_command
from django.test import TestCase
from django.utils import timezone
from rest_framework.authtoken.models import Token
from rest_framework.test import APIClient

from dispatch.models import (
    Ambulance,
    AuditEvent,
    ConfigVersion,
    CrewEvent,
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
)
from dispatch.osrm import OSRMClient, OSRMRoute, OSRMUnavailableError
from dispatch.services import MINIMUM_PRE_ALERT_KEYS, expire_overdue_pre_alerts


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


class Phase4PreAlertLoopTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        with patch.dict("os.environ", {"DEMO_USER_PASSWORD": "test-only-demo-password"}):
            call_command("seed_demo", stdout=io.StringIO())
        user_model = get_user_model()
        cls.dispatcher = user_model.objects.get(username="dispatcher")
        cls.h01_user = user_model.objects.get(username="hospital_H01")
        cls.h02_user = user_model.objects.get(username="hospital_H02")
        cls.disp_token = Token.objects.get(user=cls.dispatcher).key
        cls.h01_token = Token.objects.get(user=cls.h01_user).key
        cls.h02_token = Token.objects.get(user=cls.h02_user).key

    def _client(self, token: str | None = None) -> APIClient:
        c = APIClient()
        if token:
            c.credentials(HTTP_AUTHORIZATION=f"Token {token}")
        return c

    def _create_and_rank(self, case_id: str = "CASE-P4-1"):
        disp = self._client(self.disp_token)
        r_create = disp.post(
            "/api/cases/",
            {
                "case_id": case_id,
                "pickup_lat": 19.0176,
                "pickup_lon": 72.8428,
                "condition": "trauma",
                "age_band": "18-39",
                "severity": "high",
                "structured_vitals": {"hr": 115, "spo2": 94},
                "ambulance_call_sign": "AMB-01",
            },
            format="json",
        )
        self.assertEqual(r_create.status_code, 201)
        with patch(
            "dispatch.osrm.OSRMClient.fetch_routes_for_hospitals",
            side_effect=lambda origin_lat, origin_lon, hospitals: _fake_routes_for_hospitals(
                origin_lat, origin_lon, hospitals
            ),
        ):
            r_rank = disp.post(f"/api/cases/{case_id}/rank/", {}, format="json")
        self.assertEqual(r_rank.status_code, 201)
        return disp, r_rank.data

    def test_confirm_plan_a_creates_single_minimal_pre_alert_and_keeps_ambulance_free(self):
        amb = Ambulance.objects.get(call_sign="AMB-01")
        amb.status = "EN_ROUTE"
        amb.save(update_fields=["status"])

        disp, rank_data = self._create_and_rank("CASE-P4-CONFIRM")
        plan_a_code = rank_data["plan_a"]["hospital_code"]

        # First confirm creates exactly 1 PreAlert & 1 DispatchDecision
        r1 = disp.post(
            "/api/cases/CASE-P4-CONFIRM/confirm-plan-a/",
            {},
            format="json",
            HTTP_IDEMPOTENCY_KEY="idem-confirm-1",
        )
        # Replaying same key AND calling without key both keep count == 1
        r2 = disp.post(
            "/api/cases/CASE-P4-CONFIRM/confirm-plan-a/",
            {},
            format="json",
            HTTP_IDEMPOTENCY_KEY="idem-confirm-1",
        )
        r3 = disp.post("/api/cases/CASE-P4-CONFIRM/confirm-plan-a/", {}, format="json")

        self.assertEqual(r1.status_code, 201)
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.data["idempotent_replay"])
        self.assertEqual(r3.status_code, 200)
        self.assertEqual(PreAlert.objects.filter(case__case_id="CASE-P4-CONFIRM").count(), 1)
        self.assertEqual(DispatchDecision.objects.filter(case__case_id="CASE-P4-CONFIRM").count(), 1)

        # Minimum payload check (Spec §9.1: zero PII keys)
        payload = r1.data["payload"]
        self.assertEqual(set(payload.keys()), MINIMUM_PRE_ALERT_KEYS)
        self.assertEqual(r1.data["hospital_code"], plan_a_code)
        self.assertEqual(r1.data["response_state"], "PENDING")
        self.assertEqual(r1.data["timeout_seconds"], 60)

        # Ambulance status untouched
        amb.refresh_from_db()
        self.assertEqual(amb.status, "EN_ROUTE")

        # Audit records PLAN_A_CONFIRMED and PRE_ALERT_CREATED
        events = list(
            AuditEvent.objects.filter(case__case_id="CASE-P4-CONFIRM").values_list("event_type", flat=True)
        )
        self.assertIn("PLAN_A_CONFIRMED", events)
        self.assertIn("PRE_ALERT_CREATED", events)

    def test_unverified_plan_a_requires_acknowledgement(self):
        disp, _ = self._create_and_rank("CASE-P4-UNV")
        snap = RankingSnapshot.objects.get(case__case_id="CASE-P4-UNV")
        # Mark Plan A candidate snapshot row UNVERIFIED
        snap.candidates.filter(plan_role="Plan A").update(freshness_state="UNVERIFIED")

        blocked = disp.post(
            "/api/cases/CASE-P4-UNV/confirm-plan-a/",
            {"acknowledge_unverified": False},
            format="json",
        )
        self.assertEqual(blocked.status_code, 400)
        self.assertEqual(blocked.data["error_code"], "UNVERIFIED_ACK_REQUIRED")
        self.assertEqual(PreAlert.objects.filter(case__case_id="CASE-P4-UNV").count(), 0)

        allowed = disp.post(
            "/api/cases/CASE-P4-UNV/confirm-plan-a/",
            {"acknowledge_unverified": True},
            format="json",
        )
        self.assertEqual(allowed.status_code, 201)
        self.assertTrue(allowed.data["unverified_acknowledged"])

    def test_hospital_inbox_isolation_accept_and_decline_validations(self):
        disp, rank_data = self._create_and_rank("CASE-P4-RESP")
        self.assertEqual(rank_data["plan_a"]["hospital_code"], "H01")
        created = disp.post("/api/cases/CASE-P4-RESP/confirm-plan-a/", {}, format="json")
        alert_id = created.data["id"]

        h01 = self._client(self.h01_token)
        h02 = self._client(self.h02_token)

        # H01 sees only its pre-alert; H02 sees empty inbox; Dispatcher forbidden from hospital inbox
        self.assertEqual(len(h01.get("/api/hospital/inbox/").data["pre_alerts"]), 1)
        self.assertEqual(len(h02.get("/api/hospital/inbox/").data["pre_alerts"]), 0)
        self.assertEqual(disp.get("/api/hospital/inbox/").status_code, 403)

        # Wrong hospital rejected (403)
        wrong_h = h02.post(f"/api/pre-alerts/{alert_id}/respond/", {"action": "ACCEPT"}, format="json")
        self.assertEqual(wrong_h.status_code, 403)

        # Manual NO_REPLY rejected (400)
        manual_nr = h01.post(f"/api/pre-alerts/{alert_id}/respond/", {"action": "NO_REPLY"}, format="json")
        self.assertEqual(manual_nr.status_code, 400)

        # Decline without valid reason rejected (400)
        bad_decline = h01.post(
            f"/api/pre-alerts/{alert_id}/respond/", {"action": "DECLINE", "reason": ""}, format="json"
        )
        self.assertEqual(bad_decline.status_code, 400)

        # Accept works, duplicate response rejected (409), ambulance unchanged
        amb_before = Ambulance.objects.get(call_sign="AMB-01").status
        accept = h01.post(
            f"/api/pre-alerts/{alert_id}/respond/",
            {"action": "ACCEPT", "note": "Trauma bay ready"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="resp-accept-1",
        )
        self.assertEqual(accept.status_code, 200)
        self.assertEqual(accept.data["response_state"], "ACCEPTED")
        self.assertEqual(Ambulance.objects.get(call_sign="AMB-01").status, amb_before)

        dup = h01.post(f"/api/pre-alerts/{alert_id}/respond/", {"action": "DECLINE", "reason": "CAPACITY"}, format="json")
        self.assertEqual(dup.status_code, 409)

        # Both decline reasons work on separate cases & never auto-contact Plan B
        for cid, reason, expected_state, expected_event in [
            ("CASE-P4-DCAP", "CAPACITY", "DECLINED_CAPACITY", "HOSPITAL_DECLINED_CAPACITY"),
            ("CASE-P4-DCAB", "CAPABILITY", "DECLINED_CAPABILITY", "HOSPITAL_DECLINED_CAPABILITY"),
        ]:
            self._create_and_rank(cid)
            pa = disp.post(f"/api/cases/{cid}/confirm-plan-a/", {}, format="json").data
            resp = h01.post(
                f"/api/pre-alerts/{pa['id']}/respond/",
                {"action": "DECLINE", "reason": reason},
                format="json",
            )
            self.assertEqual(resp.status_code, 200)
            self.assertEqual(resp.data["response_state"], expected_state)
            self.assertEqual(PreAlert.objects.filter(case__case_id=cid).count(), 1)  # no Plan B pre-alert
            self.assertEqual(EmergencyCase.objects.get(case_id=cid).selected_hospital.code, "H01")  # no auto switch
            self.assertTrue(AuditEvent.objects.filter(case__case_id=cid, event_type=expected_event).exists())

    def test_timeout_becomes_no_reply_not_capacity_decline_and_ambulance_unchanged(self):
        amb = Ambulance.objects.get(call_sign="AMB-01")
        amb.status = "EN_ROUTE"
        amb.save(update_fields=["status"])

        disp, _ = self._create_and_rank("CASE-P4-TIMEOUT")
        pa = disp.post("/api/cases/CASE-P4-TIMEOUT/confirm-plan-a/", {}, format="json").data
        alert_id = pa["id"]

        # Simulate elapsed timeout (>60s) without sleeping
        future_time = timezone.now() + timedelta(seconds=61)
        expired = expire_overdue_pre_alerts(now=future_time)
        self.assertEqual([a.pk for a in expired], [alert_id])

        alert = PreAlert.objects.get(pk=alert_id)
        self.assertEqual(alert.response_state, PreAlert.ResponseState.NO_REPLY)
        self.assertNotEqual(alert.response_state, PreAlert.ResponseState.DECLINED_CAPACITY)
        self.assertEqual(alert.response_reason, "")

        # Late response rejected (409)
        h01 = self._client(self.h01_token)
        late = h01.post(f"/api/pre-alerts/{alert_id}/respond/", {"action": "ACCEPT"}, format="json")
        self.assertEqual(late.status_code, 409)

        # Ambulance & destination unchanged; no Plan B contacted
        amb.refresh_from_db()
        self.assertEqual(amb.status, "EN_ROUTE")
        parent_case = EmergencyCase.objects.get(case_id="CASE-P4-TIMEOUT")
        self.assertEqual(parent_case.status, EmergencyCase.Status.NO_REPLY)
        self.assertEqual(parent_case.selected_hospital.code, "H01")
        self.assertEqual(PreAlert.objects.filter(case=parent_case).count(), 1)

        # Audit event explicitly marks not classified as capacity decline
        evt = AuditEvent.objects.get(case=parent_case, event_type="PRE_ALERT_TIMED_OUT_NO_REPLY")
        self.assertFalse(evt.payload["classified_as_capacity_decline"])

        # Dispatcher alerts feed includes timeout event
        feed = disp.get("/api/dispatch/alerts/")
        self.assertEqual(feed.status_code, 200)
        self.assertTrue(any(e["event_type"] == "PRE_ALERT_TIMED_OUT_NO_REPLY" for e in feed.data["alerts"]))


class Phase5FallbackWorkflowTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        with patch.dict("os.environ", {"DEMO_USER_PASSWORD": "test-only-demo-password"}):
            call_command("seed_demo", stdout=io.StringIO())
        user_model = get_user_model()
        cls.dispatcher = user_model.objects.get(username="dispatcher")
        cls.h01_user = user_model.objects.get(username="hospital_H01")
        cls.h02_user = user_model.objects.get(username="hospital_H02")
        cls.disp_token = Token.objects.get(user=cls.dispatcher).key
        cls.h01_token = Token.objects.get(user=cls.h01_user).key
        cls.h02_token = Token.objects.get(user=cls.h02_user).key

    def _client(self, token: str | None = None) -> APIClient:
        c = APIClient()
        if token:
            c.credentials(HTTP_AUTHORIZATION=f"Token {token}")
        return c

    def _setup_sent_plan_a(self, case_id: str):
        amb = Ambulance.objects.get(call_sign="AMB-01")
        amb.status = "EN_ROUTE"
        amb.save(update_fields=["status"])

        disp = self._client(self.disp_token)
        disp.post(
            "/api/cases/",
            {
                "case_id": case_id,
                "pickup_lat": 19.0176,
                "pickup_lon": 72.8428,
                "condition": "trauma",
                "age_band": "18-39",
                "severity": "high",
                "structured_vitals": {"hr": 120, "spo2": 93},
                "ambulance_call_sign": "AMB-01",
            },
            format="json",
        )
        with patch(
            "dispatch.osrm.OSRMClient.fetch_routes_for_hospitals",
            side_effect=lambda origin_lat, origin_lon, hospitals: _fake_routes_for_hospitals(
                origin_lat, origin_lon, hospitals
            ),
        ):
            r_rank = disp.post(f"/api/cases/{case_id}/rank/", {}, format="json")
        self.assertEqual(r_rank.data["plan_a"]["hospital_code"], "H01")
        pa = disp.post(f"/api/cases/{case_id}/confirm-plan-a/", {}, format="json").data
        return disp, pa

    @patch(
        "dispatch.osrm.OSRMClient.fetch_routes_for_hospitals",
        side_effect=lambda origin_lat, origin_lon, hospitals: _fake_routes_for_hospitals(
            origin_lat, origin_lon, hospitals
        ),
    )
    def test_capacity_decline_proposals_approval_supersession_and_plan_b_inbox(self, _mock_osrm):
        disp, pa = self._setup_sent_plan_a("CASE-P5-CAP")
        h01 = self._client(self.h01_token)
        h02 = self._client(self.h02_token)

        # Capacity decline triggers Plan B proposal WITHOUT contacting Plan B or switching destination
        resp = h01.post(
            f"/api/pre-alerts/{pa['id']}/respond/",
            {"action": "DECLINE", "reason": "CAPACITY"},
            format="json",
        )
        self.assertEqual(resp.status_code, 200)

        proposals = disp.get("/api/cases/CASE-P5-CAP/fallback/").data
        self.assertEqual(len(proposals), 1)
        prop = proposals[0]
        self.assertEqual(prop["status"], "PENDING")
        self.assertEqual(prop["trigger_state"], "DECLINED_CAPACITY")
        self.assertEqual(prop["previous_hospital_code"], "H01")
        self.assertEqual(prop["proposed_hospital_code"], "H02")
        self.assertEqual(prop["change_summary"]["exclusion_reason_key"], "decline_capacity")

        # Plan B NOT contacted yet; destination still H01; ambulance still EN_ROUTE
        self.assertEqual(len(h02.get("/api/hospital/inbox/").data["pre_alerts"]), 0)
        self.assertEqual(PreAlert.objects.filter(case__case_id="CASE-P5-CAP").count(), 1)
        self.assertEqual(EmergencyCase.objects.get(case_id="CASE-P5-CAP").selected_hospital.code, "H01")
        self.assertEqual(Ambulance.objects.get(call_sign="AMB-01").status, "EN_ROUTE")

        # Hospital user cannot approve fallback (403); approval without reason rejected (400)
        self.assertEqual(
            h02.post(f"/api/fallback/{prop['id']}/decide/", {"decision": "APPROVE", "reason": "x"}, format="json").status_code,
            403,
        )
        self.assertEqual(
            disp.post(f"/api/fallback/{prop['id']}/decide/", {"decision": "APPROVE", "reason": ""}, format="json").status_code,
            400,
        )

        # Approve with reason (idempotent)
        app1 = disp.post(
            f"/api/fallback/{prop['id']}/decide/",
            {"decision": "APPROVE", "reason": "H01 capacity decline; switch to H02"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="idem-fb-approve-1",
        )
        app2 = disp.post(
            f"/api/fallback/{prop['id']}/decide/",
            {"decision": "APPROVE", "reason": "H01 capacity decline; switch to H02"},
            format="json",
            HTTP_IDEMPOTENCY_KEY="idem-fb-approve-1",
        )
        self.assertEqual(app1.status_code, 200)
        self.assertEqual(app1.data["status"], "APPROVED")
        self.assertEqual(app2.status_code, 200)
        self.assertTrue(app2.data["idempotent_replay"])

        # Duplicate decision with new key rejected (409)
        dup = disp.post(
            f"/api/fallback/{prop['id']}/decide/",
            {"decision": "REJECT", "reason": "Too late"},
            format="json",
        )
        self.assertEqual(dup.status_code, 409)

        # Exactly 1 new Plan B pre-alert created with minimum payload; Plan A superseded & preserved
        alerts = list(PreAlert.objects.filter(case__case_id="CASE-P5-CAP").order_by("id"))
        self.assertEqual(len(alerts), 2)
        old_a, new_b = alerts
        self.assertTrue(old_a.is_superseded)
        self.assertEqual(old_a.response_state, "DECLINED_CAPACITY")
        self.assertEqual(old_a.superseded_by_id, new_b.pk)
        self.assertEqual(new_b.hospital.code, "H02")
        self.assertEqual(new_b.plan_role, "Plan B")
        self.assertEqual(set(new_b.payload.keys()), MINIMUM_PRE_ALERT_KEYS)

        # Destination updated to H02; ambulance untouched; H02 inbox receives alert
        self.assertEqual(EmergencyCase.objects.get(case_id="CASE-P5-CAP").selected_hospital.code, "H02")
        self.assertEqual(Ambulance.objects.get(call_sign="AMB-01").status, "EN_ROUTE")
        h02_inbox = h02.get("/api/hospital/inbox/").data["pre_alerts"]
        self.assertEqual(len(h02_inbox), 1)
        self.assertEqual(h02_inbox[0]["id"], new_b.pk)

        # Plan B can reuse Phase 4 respond endpoint
        acc = h02.post(f"/api/pre-alerts/{new_b.pk}/respond/", {"action": "ACCEPT"}, format="json")
        self.assertEqual(acc.status_code, 200)
        self.assertEqual(acc.data["response_state"], "ACCEPTED")

        # Full audit chain intact
        event_types = list(
            AuditEvent.objects.filter(case__case_id="CASE-P5-CAP").values_list("event_type", flat=True)
        )
        for required in [
            "HOSPITAL_DECLINED_CAPACITY",
            "PLAN_B_PROPOSED",
            "FALLBACK_APPROVED",
            "DESTINATION_CHANGED",
            "PRE_ALERT_SUPERSEDED",
            "PRE_ALERT_CREATED",
            "HOSPITAL_ACCEPTED",
        ]:
            self.assertIn(required, event_types)

    @patch(
        "dispatch.osrm.OSRMClient.fetch_routes_for_hospitals",
        side_effect=lambda origin_lat, origin_lon, hospitals: _fake_routes_for_hospitals(
            origin_lat, origin_lon, hospitals
        ),
    )
    def test_capability_decline_and_rejection_preserve_destination(self, _mock_osrm):
        disp, pa = self._setup_sent_plan_a("CASE-P5-CAPAB")
        h01 = self._client(self.h01_token)
        h02 = self._client(self.h02_token)

        h01.post(
            f"/api/pre-alerts/{pa['id']}/respond/",
            {"action": "DECLINE", "reason": "CAPABILITY"},
            format="json",
        )
        prop = disp.get("/api/cases/CASE-P5-CAPAB/fallback/").data[0]
        self.assertEqual(prop["trigger_state"], "DECLINED_CAPABILITY")
        self.assertEqual(prop["change_summary"]["exclusion_reason_key"], "decline_capability")

        rej = disp.post(
            f"/api/fallback/{prop['id']}/decide/",
            {"decision": "REJECT", "reason": "Manual dispatcher override"},
            format="json",
        )
        self.assertEqual(rej.status_code, 200)
        self.assertEqual(rej.data["status"], "REJECTED")
        self.assertEqual(EmergencyCase.objects.get(case_id="CASE-P5-CAPAB").selected_hospital.code, "H01")
        self.assertEqual(PreAlert.objects.filter(case__case_id="CASE-P5-CAPAB").count(), 1)
        self.assertEqual(len(h02.get("/api/hospital/inbox/").data["pre_alerts"]), 0)
        self.assertTrue(
            AuditEvent.objects.filter(case__case_id="CASE-P5-CAPAB", event_type="FALLBACK_REJECTED").exists()
        )

    @patch(
        "dispatch.osrm.OSRMClient.fetch_routes_for_hospitals",
        side_effect=lambda origin_lat, origin_lon, hospitals: _fake_routes_for_hospitals(
            origin_lat, origin_lon, hospitals
        ),
    )
    def test_no_reply_timeout_triggers_fallback_without_capacity_decline(self, _mock_osrm):
        disp, pa = self._setup_sent_plan_a("CASE-P5-TIMEOUT")
        h02 = self._client(self.h02_token)

        expire_overdue_pre_alerts(now=timezone.now() + timedelta(seconds=61))
        props = disp.get("/api/cases/CASE-P5-TIMEOUT/fallback/").data
        self.assertEqual(len(props), 1)
        prop = props[0]
        self.assertEqual(prop["trigger_state"], "NO_REPLY")
        self.assertEqual(prop["change_summary"]["exclusion_reason_key"], "no_reply_timeout")
        self.assertFalse(prop["change_summary"]["classified_as_capacity_decline"])
        self.assertEqual(prop["proposed_hospital_code"], "H02")
        self.assertEqual(len(h02.get("/api/hospital/inbox/").data["pre_alerts"]), 0)
        self.assertEqual(EmergencyCase.objects.get(case_id="CASE-P5-TIMEOUT").selected_hospital.code, "H01")
        self.assertEqual(Ambulance.objects.get(call_sign="AMB-01").status, "EN_ROUTE")


class Phase6HeavyBleedingAndMovementTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        with patch.dict("os.environ", {"DEMO_USER_PASSWORD": "test-only-demo-password"}):
            call_command("seed_demo", stdout=io.StringIO())
        user_model = get_user_model()
        cls.dispatcher = user_model.objects.get(username="dispatcher")
        cls.crew = user_model.objects.get(username="crew")
        cls.h01_user = user_model.objects.get(username="hospital_H01")
        cls.disp_token = Token.objects.get(user=cls.dispatcher).key
        cls.crew_token = Token.objects.get(user=cls.crew).key
        cls.h01_token = Token.objects.get(user=cls.h01_user).key

    def _client(self, token: str | None = None) -> APIClient:
        c = APIClient()
        if token:
            c.credentials(HTTP_AUTHORIZATION=f"Token {token}")
        return c

    def _setup_case_and_confirm(self, case_id: str, route_fn=_fake_routes_for_hospitals):
        disp = self._client(self.disp_token)
        disp.post(
            "/api/cases/",
            {
                "case_id": case_id,
                "pickup_lat": 19.0176,
                "pickup_lon": 72.8428,
                "condition": "trauma",
                "age_band": "18-39",
                "severity": "high",
                "structured_vitals": {"hr": 110},
                "ambulance_call_sign": "AMB-01",
            },
            format="json",
        )
        with patch(
            "dispatch.osrm.OSRMClient.fetch_routes_for_hospitals",
            side_effect=route_fn,
        ):
            r_rank = disp.post(f"/api/cases/{case_id}/rank/", {}, format="json")
        self.assertEqual(r_rank.status_code, 201)
        pa = disp.post(f"/api/cases/{case_id}/confirm-plan-a/", {}, format="json").data
        return disp, r_rank.data, pa

    @patch(
        "dispatch.osrm.OSRMClient.fetch_routes_for_hospitals",
        side_effect=lambda origin_lat, origin_lon, hospitals: _fake_routes_for_hospitals(
            origin_lat, origin_lon, hospitals
        ),
    )
    def test_heavy_bleeding_unknown_vitals_idempotency_and_ineligible_prompt(self, _mock_osrm):
        disp, rank_data, pa = self._setup_case_and_confirm("CASE-P6-BLEED")
        plan_a_code = rank_data["plan_a"]["hospital_code"]
        self.assertEqual(plan_a_code, "H01")

        # Temporarily remove static ICU from H01 (simulates non-ICU hospital) to test ineligible escalation
        HospitalCapability.objects.filter(hospital__code="H01", capability_code="icu").update(is_available=False)

        crew = self._client(self.crew_token)
        # Non-crew forbidden (403)
        self.assertEqual(
            disp.post("/api/cases/CASE-P6-BLEED/crew-events/", {"event_type": "HEAVY_BLEEDING"}, format="json").status_code,
            403,
        )

        # Submit with missing vitals -> must remain "Unknown"
        r1 = crew.post(
            "/api/cases/CASE-P6-BLEED/crew-events/",
            {
                "event_type": "HEAVY_BLEEDING",
                "vitals": {"hr": 136},  # systolic_bp, spo2, avpu omitted
                "bleeding_control": "Not Controlled",
                "tourniquet": "Yes",
                "crew_suggestion": "Request ICU trauma bay",
            },
            format="json",
            HTTP_IDEMPOTENCY_KEY="idem-hb-1",
        )
        # Duplicate idempotent submission creates only ONE event
        r2 = crew.post(
            "/api/cases/CASE-P6-BLEED/crew-events/",
            {"event_type": "HEAVY_BLEEDING", "vitals": {"hr": 136}},
            format="json",
            HTTP_IDEMPOTENCY_KEY="idem-hb-1",
        )
        self.assertEqual(r1.status_code, 201)
        self.assertEqual(r2.status_code, 200)
        self.assertTrue(r2.data["idempotent_replay"])
        self.assertEqual(CrewEvent.objects.filter(case__case_id="CASE-P6-BLEED").count(), 1)

        # Missing vitals explicitly stored as "Unknown"
        self.assertEqual(r1.data["vitals"]["hr"], 136)
        self.assertEqual(r1.data["vitals"]["systolic_bp"], "Unknown")
        self.assertEqual(r1.data["vitals"]["spo2"], "Unknown")
        self.assertEqual(r1.data["vitals"]["avpu"], "Unknown")
        self.assertEqual(r1.data["bleeding_control"], "Not Controlled")
        self.assertEqual(r1.data["tourniquet"], "Yes")

        # Event triggered re-ranking and added ICU capability requirement
        self.assertEqual(r1.data["change_summary"]["added_capabilities"], ["icu"])
        self.assertEqual(r1.data["change_summary"]["switch_action"], "PROMPT_IMMEDIATE_SWITCH")

        # Destination NOT switched automatically; proposed hospital NOT contacted yet
        self.assertEqual(EmergencyCase.objects.get(case_id="CASE-P6-BLEED").selected_hospital.code, "H01")
        self.assertEqual(PreAlert.objects.filter(case__case_id="CASE-P6-BLEED").count(), 1)

        # Phase 5 FallbackProposal created for dispatcher approval
        props = disp.get("/api/cases/CASE-P6-BLEED/fallback/").data
        self.assertEqual(len(props), 1)
        self.assertEqual(props[0]["trigger_state"], "HEAVY_BLEEDING_INELIGIBLE")
        self.assertEqual(props[0]["status"], "PENDING")

        # Clinical diversion record-only never blocks crew judgement
        div = crew.post(
            "/api/cases/CASE-P6-BLEED/crew-events/",
            {"event_type": "CLINICAL_DIVERSION", "crew_suggestion": "Proceeding on clinical judgement"},
            format="json",
        )
        self.assertEqual(div.status_code, 201)
        self.assertEqual(
            EmergencyCase.objects.get(case_id="CASE-P6-BLEED").clinical_diversion_note,
            "Proceeding on clinical judgement",
        )

    def test_heavy_bleeding_respects_3_min_switch_margin_when_plan_a_stays_eligible(self):
        def _close_routes(origin_lat, origin_lon, hospitals):
            # H01 has 10.0 min; H02 has 8.0 min -> improvement only 2.0 min (< 3.0 min margin)
            # Wait: give H01 10.0 min and H06 10.5 min initially; then after event H06 is 7.5 min (3.0+ min better)
            return {
                h.code: OSRMRoute(
                    eta_minutes=10.0 if h.code == "H01" else 14.0,
                    distance_meters=5000.0,
                    geometry=((72.83, 19.01), (h.lon, h.lat)),
                )
                for h in hospitals
            }

        disp, _, _ = self._setup_case_and_confirm("CASE-P6-MARGIN", route_fn=_close_routes)
        crew = self._client(self.crew_token)

        # Move simulated ambulance to a point where H06 is only 1.0 min better than H01 (< 3 min margin)
        def _small_gain_routes(origin_lat, origin_lon, hospitals):
            return {
                h.code: OSRMRoute(
                    eta_minutes=10.0 if h.code == "H01" else (9.0 if h.code == "H06" else 18.0),
                    distance_meters=4000.0,
                    geometry=((72.83, 19.01), (h.lon, h.lat)),
                )
                for h in hospitals
            }

        with patch("dispatch.osrm.OSRMClient.fetch_routes_for_hospitals", side_effect=_small_gain_routes):
            ev_hold = crew.post(
                "/api/cases/CASE-P6-MARGIN/crew-events/",
                {"event_type": "HEAVY_BLEEDING", "vitals": {"spo2": 91}},
                format="json",
            )
        self.assertEqual(ev_hold.status_code, 201)
        self.assertEqual(ev_hold.data["change_summary"]["switch_action"], "KEEP_CURRENT")
        self.assertEqual(FallbackProposal.objects.filter(case__case_id="CASE-P6-MARGIN").count(), 0)

    def test_simulated_ambulance_movement_and_rate_limited_material_updates(self):
        disp, _, _ = self._setup_case_and_confirm("CASE-P6-MOVE")

        # Advance ambulance along actual OSRM geometry points
        step1 = disp.post("/api/cases/CASE-P6-MOVE/ambulance/advance/", {"step_fraction": 0.5}, format="json")
        self.assertEqual(step1.status_code, 200)
        amb = step1.data["ambulance"]
        self.assertTrue(amb["simulated"])
        self.assertEqual(amb["status"], "EN_ROUTE")
        self.assertGreater(amb["route_progress_pct"], 0)
        # Position matches an exact vertex from route_geometry (never straight-line fabricated)
        idx = amb["route_progress_index"]
        self.assertAlmostEqual(amb["current_lon"], amb["route_geometry"][idx][0], places=6)
        self.assertAlmostEqual(amb["current_lat"], amb["route_geometry"][idx][1], places=6)

        # Complete simulated arrival
        step2 = disp.post("/api/cases/CASE-P6-MOVE/ambulance/advance/", {"step_fraction": 1.0}, format="json")
        self.assertEqual(step2.data["ambulance"]["status"], "ARRIVED_SIMULATED")
        self.assertEqual(step2.data["ambulance"]["route_progress_pct"], 100.0)

        # Material pre-alert update right after Plan A confirmation (<60s) must be rate-limited (429)
        throttled = disp.post("/api/cases/CASE-P6-MOVE/material-update/", {}, format="json")
        self.assertEqual(throttled.status_code, 429)
        self.assertEqual(throttled.data["error_code"], "RATE_LIMITED")
        self.assertGreaterEqual(throttled.data["retry_after_seconds"], 1)

        # Age last pre-alert > 60s -> update succeeds to current hospital only
        PreAlert.objects.filter(case__case_id="CASE-P6-MOVE").update(
            sent_at=timezone.now() - timedelta(seconds=65)
        )
        ok_upd = disp.post("/api/cases/CASE-P6-MOVE/material-update/", {}, format="json")
        self.assertEqual(ok_upd.status_code, 201)
        self.assertTrue(ok_upd.data["is_material_update"])
        self.assertEqual(ok_upd.data["hospital_code"], "H01")
        self.assertTrue(
            AuditEvent.objects.filter(
                case__case_id="CASE-P6-MOVE", event_type="MATERIAL_PRE_ALERT_UPDATE_SENT"
            ).exists()
        )
        self.assertTrue(
            AuditEvent.objects.filter(
                case__case_id="CASE-P6-MOVE", event_type="AMBULANCE_SIMULATED_PROGRESS"
            ).exists()
        )


class Phase8ReadinessRealismTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        with patch.dict("os.environ", {"DEMO_USER_PASSWORD": "test-only-demo-password"}):
            call_command("seed_demo", stdout=io.StringIO())
        user_model = get_user_model()
        cls.dispatcher = user_model.objects.get(username="dispatcher")
        cls.h01_user = user_model.objects.get(username="hospital_H01")
        cls.h02_user = user_model.objects.get(username="hospital_H02")
        cls.disp_token = Token.objects.get(user=cls.dispatcher).key
        cls.h01_token = Token.objects.get(user=cls.h01_user).key
        cls.h02_token = Token.objects.get(user=cls.h02_user).key

    def _client(self, token: str | None = None) -> APIClient:
        c = APIClient()
        if token:
            c.credentials(HTTP_AUTHORIZATION=f"Token {token}")
        return c

    def _create_rank_confirm(self, case_id: str):
        disp = self._client(self.disp_token)
        disp.post(
            "/api/cases/",
            {
                "case_id": case_id,
                "pickup_lat": 19.0176,
                "pickup_lon": 72.8428,
                "condition": "trauma",
                "age_band": "18-39",
                "severity": "high",
                "ambulance_call_sign": "AMB-01",
            },
            format="json",
        )
        with patch(
            "dispatch.osrm.OSRMClient.fetch_routes_for_hospitals",
            side_effect=lambda origin_lat, origin_lon, hospitals: _fake_routes_for_hospitals(
                origin_lat, origin_lon, hospitals
            ),
        ):
            r_rank = disp.post(f"/api/cases/{case_id}/rank/", {}, format="json")
        pa = disp.post(f"/api/cases/{case_id}/confirm-plan-a/", {}, format="json").data
        return disp, r_rank.data, pa

    def test_hospital_readiness_self_update_scoping_history_and_freshness(self):
        h01 = self._client(self.h01_token)
        disp = self._client(self.disp_token)

        # Make H09 stale/UNVERIFIED check? Better: age H01's seeded report to >180 min first
        ReadinessReport.objects.filter(hospital__code="H01").update(
            reported_at=timezone.now() - timedelta(minutes=240)
        )
        before_ov = disp.get("/api/dispatch/readiness-overview/").data
        h01_before = next(r for r in before_ov["hospitals"] if r["hospital_code"] == "H01")
        self.assertEqual(h01_before["freshness_state"], "UNVERIFIED")
        before_count = ReadinessReport.objects.filter(hospital__code="H01").count()

        # Cross-hospital update rejected (403); dispatcher rejected (403)
        self.assertEqual(
            h01.post(
                "/api/hospital/readiness/",
                {"hospital_code": "H02", "icu_status": "Amber", "specialist_status": "Available"},
                format="json",
            ).status_code,
            403,
        )
        self.assertEqual(
            disp.post(
                "/api/hospital/readiness/",
                {"icu_status": "Amber", "specialist_status": "Available"},
                format="json",
            ).status_code,
            403,
        )

        # Own-hospital update appends report, records actor/timestamp, preserves previous report, refreshes LIVE
        upd = h01.post(
            "/api/hospital/readiness/",
            {"icu_status": "Amber", "specialist_status": "Available"},
            format="json",
        )
        self.assertEqual(upd.status_code, 201)
        self.assertEqual(upd.data["updated_by"], "hospital_H01")
        self.assertTrue(upd.data["simulated"])
        self.assertEqual(
            ReadinessReport.objects.filter(hospital__code="H01").count(),
            before_count + 1,
        )

        after_ov = disp.get("/api/dispatch/readiness-overview/").data
        h01_after = next(r for r in after_ov["hospitals"] if r["hospital_code"] == "H01")
        self.assertEqual(h01_after["freshness_state"], "LIVE")
        self.assertEqual(h01_after["latest_readiness"]["icu_status"], "Amber")
        self.assertTrue(
            AuditEvent.objects.filter(event_type="READINESS_REPORT_UPDATED", object_id="H01").exists()
        )

    def test_reliability_prior_updates_from_accept_and_excludes_no_reply_and_capability(self):
        h01_obj = Hospital.objects.get(code="H01")
        start_s, start_t = h01_obj.prior_successes, h01_obj.prior_trials

        # 1. Accepted pre-alert increments both successes and trials
        disp, _, pa1 = self._create_rank_confirm("CASE-P8-ACC")
        h01 = self._client(self.h01_token)
        h01.post(f"/api/pre-alerts/{pa1['id']}/respond/", {"action": "ACCEPT"}, format="json")
        h01_obj.refresh_from_db()
        self.assertEqual((h01_obj.prior_successes, h01_obj.prior_trials), (start_s + 1, start_t + 1))

        # 2. No Reply timeout must NOT change prior counts
        _, _, pa2 = self._create_rank_confirm("CASE-P8-NR")
        expire_overdue_pre_alerts(now=timezone.now() + timedelta(seconds=61))
        h01_obj.refresh_from_db()
        self.assertEqual((h01_obj.prior_successes, h01_obj.prior_trials), (start_s + 1, start_t + 1))

        # 3. Capability decline must NOT alter capacity prior counts, MUST create profile review flag
        _, _, pa3 = self._create_rank_confirm("CASE-P8-CAPAB")
        h01.post(
            f"/api/pre-alerts/{pa3['id']}/respond/",
            {"action": "DECLINE", "reason": "CAPABILITY", "note": "CT offline"},
            format="json",
        )
        h01_obj.refresh_from_db()
        self.assertEqual((h01_obj.prior_successes, h01_obj.prior_trials), (start_s + 1, start_t + 1))
        cap_flag = ReadinessFeedbackFlag.objects.filter(
            hospital=h01_obj, flag_type=ReadinessFeedbackFlag.FlagType.REVIEW_CAPABILITY_PROFILE
        ).first()
        self.assertIsNotNone(cap_flag)
        self.assertFalse(cap_flag.evidence["counted_as_capacity_failure"])

        # Reliability endpoint scoped to own hospital (H02 denied 403)
        self.assertEqual(self._client(self.h02_token).get("/api/hospitals/H01/reliability/").status_code, 403)
        rel = h01.get("/api/hospitals/H01/reliability/")
        self.assertEqual(rel.status_code, 200)
        self.assertEqual(len(rel.data["outcomes"]), 1)

    def test_repeated_capacity_declines_against_green_trigger_verification_flag(self):
        h01 = self._client(self.h01_token)
        # Ensure latest readiness is Green
        h01.post(
            "/api/hospital/readiness/",
            {"icu_status": "Green", "specialist_status": "Available"},
            format="json",
        )
        h01_obj = Hospital.objects.get(code="H01")
        start_s, start_t = h01_obj.prior_successes, h01_obj.prior_trials

        # Decline #1 -> updates prior (trial +1, success +0), below threshold=2 (no flag yet)
        disp, _, pa1 = self._create_rank_confirm("CASE-P8-CD1")
        h01.post(f"/api/pre-alerts/{pa1['id']}/respond/", {"action": "DECLINE", "reason": "CAPACITY"}, format="json")
        self.assertFalse(
            ReadinessFeedbackFlag.objects.filter(
                hospital=h01_obj, flag_type=ReadinessFeedbackFlag.FlagType.VERIFY_GREEN_CAPACITY
            ).exists()
        )

        # Decline #2 within 30 min -> triggers VERIFY_GREEN_CAPACITY WITHOUT silently changing readiness
        _, _, pa2 = self._create_rank_confirm("CASE-P8-CD2")
        h01.post(f"/api/pre-alerts/{pa2['id']}/respond/", {"action": "DECLINE", "reason": "CAPACITY"}, format="json")
        h01_obj.refresh_from_db()
        self.assertEqual((h01_obj.prior_successes, h01_obj.prior_trials), (start_s, start_t + 2))
        self.assertEqual(
            ReadinessReport.objects.filter(hospital=h01_obj).order_by("-reported_at", "-id").first().icu_status,
            "Green",
        )
        flag = ReadinessFeedbackFlag.objects.get(
            hospital=h01_obj, flag_type=ReadinessFeedbackFlag.FlagType.VERIFY_GREEN_CAPACITY
        )
        self.assertEqual(flag.status, ReadinessFeedbackFlag.Status.OPEN)
        self.assertFalse(flag.evidence["readiness_auto_modified"])

        # Dispatcher can resolve flag cleanly
        res = disp.post(f"/api/feedback-flags/{flag.pk}/resolve/", {"status": "RESOLVED"}, format="json")
        self.assertEqual(res.status_code, 200)
        self.assertEqual(res.data["status"], "RESOLVED")

    def test_two_case_advisory_soft_hold_never_downgrades_own_case(self):
        # Case A sends pre-alert to H01
        disp, rank_a, _ = self._create_rank_confirm("CASE-P8-CONC-A")
        self.assertEqual(rank_a["plan_a"]["hospital_code"], "H01")

        # Case A viewing overview MUST exclude itself -> NO soft-hold advisory on H01 for Case A!
        ov_a = disp.get("/api/dispatch/readiness-overview/?exclude_case_id=CASE-P8-CONC-A").data
        h01_for_a = next(r for r in ov_a["hospitals"] if r["hospital_code"] == "H01")
        self.assertIsNone(h01_for_a["advisory_soft_hold"])

        # Concurrent Case B MUST see advisory soft-hold on H01 (1 concurrent case), without changing eligibility!
        ov_b = disp.get("/api/dispatch/readiness-overview/?exclude_case_id=CASE-P8-CONC-B").data
        h01_for_b = next(r for r in ov_b["hospitals"] if r["hospital_code"] == "H01")
        self.assertIsNotNone(h01_for_b["advisory_soft_hold"])
        self.assertEqual(h01_for_b["advisory_soft_hold"]["concurrent_active_cases"], 1)
        self.assertTrue(h01_for_b["advisory_soft_hold"]["advisory"])
        self.assertFalse(h01_for_b["advisory_soft_hold"]["blocks_capacity"])
        self.assertFalse(h01_for_b["advisory_soft_hold"]["changes_eligibility"])

        # Case B ranking still treats H01 as eligible (soft-hold never alters suitability/scoring!)
        disp.post(
            "/api/cases/",
            {
                "case_id": "CASE-P8-CONC-B",
                "pickup_lat": 19.0176,
                "pickup_lon": 72.8428,
                "condition": "trauma",
                "age_band": "40-59",
                "severity": "high",
            },
            format="json",
        )
        with patch(
            "dispatch.osrm.OSRMClient.fetch_routes_for_hospitals",
            side_effect=lambda origin_lat, origin_lon, hospitals: _fake_routes_for_hospitals(
                origin_lat, origin_lon, hospitals
            ),
        ):
            rank_b = disp.post("/api/cases/CASE-P8-CONC-B/rank/", {}, format="json").data
        self.assertEqual(rank_b["plan_a"]["hospital_code"], "H01")

    def test_amber_decline_followed_by_green_update_does_not_retroactively_trigger_flag(self):
        h01 = self._client(self.h01_token)
        h01_obj = Hospital.objects.get(code="H01")

        # 1. Report Amber -> capacity decline #1 (must NOT count against Green)
        h01.post(
            "/api/hospital/readiness/",
            {"icu_status": "Amber", "specialist_status": "Available"},
            format="json",
        )
        # Ensure H01 stays Plan A in _create_rank_confirm (use higher prior briefly? No, check actual Plan A!)
        # Actually use explicit confirm_plan_a after ranking where H01 is Plan A with lowest ETA (8.0 vs 9.2+)
        _, rank1, pa1 = self._create_rank_confirm("CASE-P8-RETRO-1")
        self.assertEqual(rank1["plan_a"]["hospital_code"], "H01")
        h01.post(f"/api/pre-alerts/{pa1['id']}/respond/", {"action": "DECLINE", "reason": "CAPACITY"}, format="json")

        # 2. Update readiness to Green -> capacity decline #2 (only 1 decline against Green so far -> NO flag)
        h01.post(
            "/api/hospital/readiness/",
            {"icu_status": "Green", "specialist_status": "Available"},
            format="json",
        )
        _, _, pa2 = self._create_rank_confirm("CASE-P8-RETRO-2")
        h01.post(f"/api/pre-alerts/{pa2['id']}/respond/", {"action": "DECLINE", "reason": "CAPACITY"}, format="json")
        self.assertFalse(
            ReadinessFeedbackFlag.objects.filter(
                hospital=h01_obj, flag_type=ReadinessFeedbackFlag.FlagType.VERIFY_GREEN_CAPACITY
            ).exists()
        )

        # 3. Second capacity decline while Green -> NOW triggers VERIFY_GREEN_CAPACITY (count=2)
        _, _, pa3 = self._create_rank_confirm("CASE-P8-RETRO-3")
        h01.post(f"/api/pre-alerts/{pa3['id']}/respond/", {"action": "DECLINE", "reason": "CAPACITY"}, format="json")
        flag = ReadinessFeedbackFlag.objects.get(
            hospital=h01_obj, flag_type=ReadinessFeedbackFlag.FlagType.VERIFY_GREEN_CAPACITY
        )
        self.assertEqual(flag.evidence["recent_capacity_declines"], 2)


class Phase9ResetDemoTests(TestCase):
    """Verify safe guarded reset_demo command and baseline restoration."""

    def setUp(self):
        with patch.dict("os.environ", {"DEMO_USER_PASSWORD": "test-only-demo-password"}):
            call_command("seed_demo", stdout=io.StringIO())
        user_model = get_user_model()
        self.dispatcher = user_model.objects.get(username="dispatcher")
        self.dispatcher_token = Token.objects.get(user=self.dispatcher).key

    def _client(self, token: str) -> APIClient:
        c = APIClient()
        c.credentials(HTTP_AUTHORIZATION=f"Token {token}")
        return c

    def test_reset_demo_refuses_without_confirm_flag(self):
        disp = self._client(self.dispatcher_token)
        res = disp.post(
            "/api/cases/",
            {
                "case_id": "CASE-P9-KEEP",
                "pickup_lat": 19.0176,
                "pickup_lon": 72.8428,
                "age_band": "30-45",
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201)

        with self.assertRaises(CommandError):
            call_command("reset_demo", stdout=io.StringIO())

        self.assertTrue(EmergencyCase.objects.filter(case_id="CASE-P9-KEEP").exists())

    def test_reset_demo_clears_workflow_and_restores_clean_baseline(self):
        disp = self._client(self.dispatcher_token)
        res = disp.post(
            "/api/cases/",
            {
                "case_id": "CASE-P9-WIPE",
                "pickup_lat": 19.0176,
                "pickup_lon": 72.8428,
                "age_band": "30-45",
                "ambulance_call_sign": "AMB-01",
            },
            format="json",
        )
        self.assertEqual(res.status_code, 201)
        with patch.object(
            OSRMClient,
            "fetch_routes_for_hospitals",
            side_effect=lambda origin_lat, origin_lon, hospitals: _fake_routes_for_hospitals(
                origin_lat, origin_lon, hospitals
            ),
        ):
            r = disp.post("/api/cases/CASE-P9-WIPE/rank/", {}, format="json")
        self.assertEqual(r.status_code, 201)
        c = disp.post("/api/cases/CASE-P9-WIPE/confirm-plan-a/", {}, format="json")
        self.assertEqual(c.status_code, 201)

        # Mutate ambulance route state and readiness count
        amb = Ambulance.objects.get(call_sign="AMB-01")
        amb.route_geometry = [[72.84, 19.01], [72.85, 19.02]]
        amb.route_progress_pct = 45.0
        amb.status = "EN_ROUTE"
        amb.save()
        h01 = Hospital.objects.get(code="H01")
        ReadinessReport.objects.create(
            hospital=h01,
            icu_status="Red",
            specialist_status="Unavailable",
            updated_by="hospital_H01",
            simulated=True,
        )
        ReadinessFeedbackFlag.objects.create(
            hospital=h01,
            flag_type=ReadinessFeedbackFlag.FlagType.VERIFY_GREEN_CAPACITY,
            reason="Test flag",
        )

        # Run guarded reset
        with patch.dict("os.environ", {"DEMO_USER_PASSWORD": "test-only-demo-password"}):
            call_command("reset_demo", confirm_reset_demo=True, stdout=io.StringIO())

        self.assertEqual(EmergencyCase.objects.count(), 0)
        self.assertEqual(RankingSnapshot.objects.count(), 0)
        self.assertEqual(PreAlert.objects.count(), 0)
        self.assertEqual(DispatchDecision.objects.count(), 0)
        self.assertEqual(FallbackProposal.objects.count(), 0)
        self.assertEqual(CrewEvent.objects.count(), 0)
        self.assertEqual(HospitalReliabilityOutcome.objects.count(), 0)
        self.assertEqual(ReadinessFeedbackFlag.objects.count(), 0)

        self.assertEqual(Hospital.objects.count(), 12)
        self.assertEqual(HospitalCapability.objects.count(), 60)
        self.assertEqual(ReadinessReport.objects.count(), 11)
        self.assertEqual(ConfigVersion.objects.filter(is_active=True).count(), 1)
        self.assertEqual(AuditEvent.objects.count(), 1)

        amb.refresh_from_db()
        self.assertEqual(amb.status, "IDLE")
        self.assertEqual(amb.route_geometry, [])
        self.assertEqual(amb.route_progress_pct, 0.0)
        self.assertIsNone(amb.route_destination)

        # Instance-level append-only guard must remain intact
        event = AuditEvent.objects.first()
        with self.assertRaises(PermissionError):
            event.delete()


class JudgeDemoAccessTests(TestCase):
    """Verify safe public judge demo configuration, RBAC, and admin/H03-H12 lockdown."""

    PUBLIC_PW = "NirnayDemo!2026"
    ADMIN_PW = "TestOnly-PrivateAdmin#9876"

    def setUp(self):
        with patch.dict("os.environ", {"DEMO_USER_PASSWORD": "initial-seed-password"}):
            call_command("seed_demo", stdout=io.StringIO())

    def test_refuses_missing_or_shared_or_short_admin_password(self):
        with patch.dict("os.environ", {"DEMO_USER_PASSWORD": "", "ADMIN_USER_PASSWORD": self.ADMIN_PW}):
            with self.assertRaises(CommandError):
                call_command("configure_demo_access", stdout=io.StringIO())
        with patch.dict("os.environ", {"DEMO_USER_PASSWORD": self.PUBLIC_PW}, clear=False):
            with patch.dict("os.environ", {"ADMIN_USER_PASSWORD": ""}):
                with self.assertRaises(CommandError):
                    call_command("configure_demo_access", stdout=io.StringIO())
            with patch.dict("os.environ", {"ADMIN_USER_PASSWORD": self.PUBLIC_PW}):
                with self.assertRaises(CommandError):
                    call_command("configure_demo_access", stdout=io.StringIO())
            with patch.dict("os.environ", {"ADMIN_USER_PASSWORD": "short"}):
                with self.assertRaises(CommandError):
                    call_command("configure_demo_access", stdout=io.StringIO())
            with patch.dict(
                "os.environ",
                {"ADMIN_USER_PASSWORD": self.ADMIN_PW, "NON_PUBLIC_HOSPITAL_PASSWORD": self.PUBLIC_PW},
            ):
                with self.assertRaises(CommandError):
                    call_command("configure_demo_access", stdout=io.StringIO())

    def test_configure_demo_access_rbac_isolation_and_admin_token_revocation(self):
        user_model = get_user_model()
        old_admin_token = Token.objects.get(user=user_model.objects.get(username="admin")).key
        old_h03_token = Token.objects.get(user=user_model.objects.get(username="hospital_H03")).key
        initial_user_count = user_model.objects.count()

        env = {
            "DEMO_USER_PASSWORD": self.PUBLIC_PW,
            "ADMIN_USER_PASSWORD": self.ADMIN_PW,
        }
        with patch.dict("os.environ", env, clear=False):
            call_command("configure_demo_access", stdout=io.StringIO())
            admin_token_after_first = Token.objects.get_or_create(
                user=user_model.objects.get(username="admin")
            )[0].key
            public_tokens_after_first = {
                u: Token.objects.get(user=user_model.objects.get(username=u)).key
                for u in ("dispatcher", "crew", "hospital_H01", "hospital_H02")
            }
            # Idempotent re-run must NOT revoke tokens when passwords have not changed
            call_command("configure_demo_access", stdout=io.StringIO())
            self.assertEqual(
                Token.objects.get(user=user_model.objects.get(username="admin")).key,
                admin_token_after_first,
            )
            for u, tok in public_tokens_after_first.items():
                self.assertEqual(
                    Token.objects.get(user=user_model.objects.get(username=u)).key,
                    tok,
                )

        # No accounts deleted or added
        self.assertEqual(user_model.objects.count(), initial_user_count)

        c = APIClient()
        # 1. All 4 public accounts log in and are strictly non-admin
        tokens = {}
        for uname in ("dispatcher", "crew", "hospital_H01", "hospital_H02"):
            u = user_model.objects.get(username=uname)
            self.assertFalse(u.is_staff)
            self.assertFalse(u.is_superuser)
            res = c.post(
                "/api/auth/login/",
                {"username": uname, "password": self.PUBLIC_PW},
                format="json",
            )
            self.assertEqual(res.status_code, 200, f"Login failed for {uname}")
            tokens[uname] = res.data["token"]

        # 2. Role-specific permissions & cross-hospital isolation
        disp = APIClient()
        disp.credentials(HTTP_AUTHORIZATION=f"Token {tokens['dispatcher']}")
        self.assertEqual(disp.get("/api/hospitals/").status_code, 200)

        crew = APIClient()
        crew.credentials(HTTP_AUTHORIZATION=f"Token {tokens['crew']}")
        self.assertEqual(crew.get("/api/crew/active-case/").status_code, 200)
        self.assertEqual(crew.get("/api/hospitals/").status_code, 403)

        h01 = APIClient()
        h01.credentials(HTTP_AUTHORIZATION=f"Token {tokens['hospital_H01']}")
        self.assertEqual(h01.get("/api/hospitals/H01/").status_code, 200)
        self.assertEqual(h01.get("/api/hospitals/H02/").status_code, 403)

        h02 = APIClient()
        h02.credentials(HTTP_AUTHORIZATION=f"Token {tokens['hospital_H02']}")
        self.assertEqual(h02.get("/api/hospitals/H02/").status_code, 200)
        self.assertEqual(h02.get("/api/hospitals/H01/").status_code, 403)

        # 3. Admin rejects public password, accepts private password, old token revoked
        self.assertEqual(
            c.post("/api/auth/login/", {"username": "admin", "password": self.PUBLIC_PW}, format="json").status_code,
            401,
        )
        old_admin_client = APIClient()
        old_admin_client.credentials(HTTP_AUTHORIZATION=f"Token {old_admin_token}")
        self.assertEqual(old_admin_client.get("/api/auth/me/").status_code, 401)
        admin_ok = c.post(
            "/api/auth/login/",
            {"username": "admin", "password": self.ADMIN_PW},
            format="json",
        )
        self.assertEqual(admin_ok.status_code, 200)

        # 4. H03..H12 all reject public password and old token is revoked
        for i in range(3, 13):
            uname = f"hospital_H{i:02d}"
            self.assertEqual(
                c.post("/api/auth/login/", {"username": uname, "password": self.PUBLIC_PW}, format="json").status_code,
                401,
                f"{uname} must reject public demo password",
            )
        old_h03_client = APIClient()
        old_h03_client.credentials(HTTP_AUTHORIZATION=f"Token {old_h03_token}")
        self.assertEqual(old_h03_client.get("/api/auth/me/").status_code, 401)

"""End-to-end deterministic tests for the pure-Python matching engine."""

import ast
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from matching import (
    AcceptancePrior,
    CaseInput,
    FreshnessState,
    HospitalRecord,
    IcuStatus,
    ReadinessReport,
    ResourceStatus,
    RouteEstimate,
    SwitchAction,
    config_from_dict,
    load_config,
    rank_hospitals,
)

NOW = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)
TRAUMA_CAPS = frozenset({"emergency_dept", "trauma_surgery", "blood_bank", "operation_theatre"})
TRAUMA_ICU_CAPS = TRAUMA_CAPS | {"icu"}


def _hospital(
    hid: str,
    name: str,
    *,
    caps: frozenset[str] = TRAUMA_ICU_CAPS,
    age_min: float | None = 10.0,
    icu: IcuStatus = IcuStatus.GREEN,
    spec: ResourceStatus = ResourceStatus.AVAILABLE,
    prior: AcceptancePrior | None = None,
) -> HospitalRecord:
    readiness = (
        None
        if age_min is None
        else ReadinessReport(
            reported_at=NOW - timedelta(minutes=age_min),
            updated_by="seed",
            icu_status=icu,
            specialist_status=spec,
        )
    )
    return HospitalRecord(
        hospital_id=hid,
        name=name,
        lat=19.0,
        lon=72.84,
        static_capabilities=caps,
        readiness=readiness,
        prior=prior,
    )


def test_spec_section_8_5_example_exact_expected_times():
    """Verify Spec §8.5: A excluded; B = 15.2 min (Plan A); C = 16.0 min (Plan B)."""
    raw_cfg = {
        "version": "spec_example_v1",
        "freshness": {"fresh_window_min": 30, "stale_horizon_min": 180, "decay_tau_min": 90, "w_min": 0.2},
        "acceptance": {
            "icu_scores": {"Green": 0.85, "Amber": 0.50, "Red": 0.15, "Unknown": 0.40},
            "resource_scores": {"Available": 0.85, "Unavailable": 0.10, "Unknown": 0.40},
            "missing_readiness_score": 0.40,
            "aggregation": "min",
            "prior_laplace_alpha": 1.0,
            "prior_laplace_beta": 2.0,
            "cold_start_successes": 0,
            "cold_start_trials": 0,
        },
        "expected_time": {"refusal_penalty_min": 8.0, "switch_margin_min": 3.0},
        "corridor_preference": {
            "enabled": False,
            "max_overlap_ratio": 0.5,
            "max_expected_time_delta_min": 2.0,
            "grid_cell_precision_deg": 3,
        },
        "conditions": {
            "trauma": {
                "required_static_capabilities": ["emergency_dept", "trauma_surgery", "blood_bank", "operation_theatre"],
                "required_readiness_resources": ["specialist"],
                "include_icu_readiness": True,
            }
        },
    }
    cfg = config_from_dict(raw_cfg)
    hospitals = [
        _hospital("A", "Hospital A", caps=frozenset({"emergency_dept"})),  # lacks trauma capability
        _hospital("B", "Hospital B", age_min=10, icu=IcuStatus.GREEN, spec=ResourceStatus.AVAILABLE),
        _hospital("C", "Hospital C", age_min=10, icu=IcuStatus.AMBER, spec=ResourceStatus.AVAILABLE),
    ]
    routes = [
        RouteEstimate("A", 9.0),
        RouteEstimate("B", 14.0),
        RouteEstimate("C", 12.0),
    ]
    res = rank_hospitals(CaseInput("CASE-1", "trauma", NOW), hospitals, routes, config=cfg)

    assert len(res.excluded) == 1
    assert res.excluded[0].hospital_id == "A"
    assert "missing_static_capability" in res.excluded[0].exclusion_codes
    assert any("trauma_surgery" in r for r in res.excluded[0].reasons)

    assert res.plan_a is not None and res.plan_a.hospital_id == "B"
    assert res.plan_b is not None and res.plan_b.hospital_id == "C"
    assert res.plan_a.p_acceptance == pytest.approx(0.85)
    assert res.plan_a.expected_time_min == pytest.approx(15.2)
    assert res.plan_b.p_acceptance == pytest.approx(0.50)
    assert res.plan_b.expected_time_min == pytest.approx(16.0)
    assert "15.2" in res.plan_a_vs_b_explanation
    assert "16.0" in res.plan_a_vs_b_explanation
    assert "heuristic" in res.heuristic_disclaimer.lower()


def test_stale_and_unverified_readiness_never_exclude_hospital():
    hospitals = [
        _hospital("H1", "Stale Unavail", age_min=60, icu=IcuStatus.RED, spec=ResourceStatus.UNAVAILABLE),
        _hospital("H2", "Very Old Unavail", age_min=240, icu=IcuStatus.RED, spec=ResourceStatus.UNAVAILABLE),
        _hospital("H3", "Missing Report", age_min=None),
    ]
    routes = [RouteEstimate("H1", 10), RouteEstimate("H2", 11), RouteEstimate("H3", 12)]
    res = rank_hospitals(CaseInput("CASE-2", "trauma", NOW), hospitals, routes)

    assert res.excluded == ()
    by_id = {c.hospital_id: c for c in res.candidates}
    assert by_id["H1"].freshness_state == FreshnessState.STALE
    assert "stale_readiness_report" in by_id["H1"].warnings
    assert by_id["H2"].freshness_state == FreshnessState.UNVERIFIED
    assert by_id["H2"].freshness_weight == pytest.approx(0.2)
    assert by_id["H3"].freshness_state == FreshnessState.UNVERIFIED
    assert by_id["H3"].report_age_minutes is None
    assert by_id["H3"].p_reported == pytest.approx(0.40)


def test_fresh_explicit_unavailability_excludes_hospital():
    hospitals = [
        _hospital("H1", "Fresh Spec Unavail", age_min=15, spec=ResourceStatus.UNAVAILABLE),
        _hospital("H2", "Fresh Available", age_min=15, spec=ResourceStatus.AVAILABLE),
    ]
    routes = [RouteEstimate("H1", 5), RouteEstimate("H2", 15)]
    res = rank_hospitals(CaseInput("CASE-3", "trauma", NOW), hospitals, routes)

    assert [e.hospital_id for e in res.excluded] == ["H1"]
    assert "fresh_unavailable:specialist" in res.excluded[0].exclusion_codes
    assert res.plan_a is not None and res.plan_a.hospital_id == "H2"
    assert res.plan_b is None


def test_missing_route_estimate_excludes_without_fabricating_eta():
    hospitals = [
        _hospital("H1", "No Route"),
        _hospital("H2", "Has Route"),
    ]
    routes = [RouteEstimate("H2", 14.0)]
    res = rank_hospitals(CaseInput("CASE-4", "trauma", NOW), hospitals, routes)

    assert [e.hospital_id for e in res.excluded] == ["H1"]
    assert "missing_route_estimate" in res.excluded[0].exclusion_codes
    assert res.plan_a is not None and res.plan_a.hospital_id == "H2"


def test_reranking_after_decline_prompts_immediate_switch():
    hospitals = [
        _hospital("H1", "Declined Hospital"),
        _hospital("H2", "Backup B"),
        _hospital("H3", "Backup C"),
    ]
    routes = [RouteEstimate("H1", 8), RouteEstimate("H2", 12), RouteEstimate("H3", 15)]
    res = rank_hospitals(
        CaseInput("CASE-5", "trauma", NOW, current_plan_a_id="H1", excluded_hospital_ids=frozenset({"H1"})),
        hospitals,
        routes,
    )
    assert [e.hospital_id for e in res.excluded] == ["H1"]
    assert "excluded_for_case" in res.excluded[0].exclusion_codes
    assert res.plan_a is not None and res.plan_a.hospital_id == "H2"
    assert res.plan_b is not None and res.plan_b.hospital_id == "H3"
    assert res.switch_recommendation.action == SwitchAction.PROMPT_IMMEDIATE_SWITCH
    assert res.switch_recommendation.should_prompt_dispatcher is True
    assert res.switch_recommendation.suggested_hospital_id == "H2"


def test_no_reply_timeout_is_distinct_from_capacity_decline_and_does_not_alter_prior():
    prior_h1 = AcceptancePrior(successes=7, trials=8)
    prior_h2 = AcceptancePrior(successes=4, trials=6)
    hospitals = [
        _hospital("H1", "Timed Out Hospital", prior=prior_h1),
        _hospital("H2", "Capacity Declined Hospital", prior=prior_h2),
        _hospital("H3", "Eligible Backup", prior=AcceptancePrior(successes=3, trials=5)),
    ]
    routes = [RouteEstimate("H1", 8), RouteEstimate("H2", 10), RouteEstimate("H3", 12)]
    res = rank_hospitals(
        CaseInput(
            "CASE-NR",
            "trauma",
            NOW,
            current_plan_a_id="H1",
            hospital_exclusion_reasons={
                "H1": "no_reply_timeout",
                "H2": "decline_capacity",
            },
        ),
        hospitals,
        routes,
    )
    excl_by_id = {e.hospital_id: e for e in res.excluded}
    assert excl_by_id["H1"].exclusion_codes == ("excluded_no_reply_timeout",)
    assert "not classified as a capacity decline" in excl_by_id["H1"].reasons[0]
    assert excl_by_id["H2"].exclusion_codes == ("excluded_decline_capacity",)
    # Matching never mutates AcceptancePrior counts on No Reply or decline
    assert (prior_h1.successes, prior_h1.trials) == (7, 8)
    assert (prior_h2.successes, prior_h2.trials) == (4, 6)
    assert res.plan_a is not None and res.plan_a.hospital_id == "H3"
    assert res.switch_recommendation.action == SwitchAction.PROMPT_IMMEDIATE_SWITCH


def test_plan_b_soft_corridor_preference_within_and_beyond_tolerance():
    shared_a = ((72.830, 19.000), (72.830, 19.010), (72.830, 19.020), (72.830, 19.030))
    same_b = ((72.830, 19.000), (72.830, 19.010), (72.830, 19.020), (72.830, 19.040))
    diff_c = ((72.830, 19.000), (72.850, 19.005), (72.870, 19.015), (72.890, 19.025))
    hospitals = [
        _hospital("H1", "Plan A"),
        _hospital("H2", "Same Corridor Runner-Up"),
        _hospital("H3", "Different Corridor Alt"),
        _hospital("H4", "Ineligible Diff Corridor", caps=frozenset({"emergency_dept"})),
    ]

    # Case A: H3 is +1.5 min worse than H2 (within 2.0 min tolerance) -> prefer H3 as Plan B
    routes_within = [
        RouteEstimate("H1", 10.0, geometry=shared_a),
        RouteEstimate("H2", 11.0, geometry=same_b),
        RouteEstimate("H3", 12.5, geometry=diff_c),
        RouteEstimate("H4", 10.5, geometry=diff_c),
    ]
    res_within = rank_hospitals(CaseInput("CASE-C1", "trauma", NOW), hospitals, routes_within)
    assert res_within.plan_a is not None and res_within.plan_a.hospital_id == "H1"
    assert res_within.plan_b is not None and res_within.plan_b.hospital_id == "H3"
    assert res_within.plan_b.rank == 3  # raw E[T] rank preserved honestly
    assert res_within.plan_b_corridor_note is not None
    assert res_within.plan_b_corridor_note.preferred_different_corridor is True
    assert "H3" in res_within.plan_b_corridor_note.reason

    # Case B: H3 is +2.5 min worse than H2 (exceeds 2.0 min tolerance) -> keep H2 and explain why
    routes_beyond = [
        RouteEstimate("H1", 10.0, geometry=shared_a),
        RouteEstimate("H2", 11.0, geometry=same_b),
        RouteEstimate("H3", 13.5, geometry=diff_c),
        RouteEstimate("H4", 10.5, geometry=diff_c),
    ]
    res_beyond = rank_hospitals(CaseInput("CASE-C2", "trauma", NOW), hospitals, routes_beyond)
    assert res_beyond.plan_b is not None and res_beyond.plan_b.hospital_id == "H2"
    assert res_beyond.plan_b_corridor_note is not None
    assert res_beyond.plan_b_corridor_note.preferred_different_corridor is False
    assert "tolerance" in res_beyond.plan_b_corridor_note.reason

    # Case C: No geometry / corridor IDs -> fallback to H2 with explicit explanation
    routes_no_geom = [RouteEstimate("H1", 10.0), RouteEstimate("H2", 11.0), RouteEstimate("H3", 12.0)]
    res_no_geom = rank_hospitals(CaseInput("CASE-C3", "trauma", NOW), hospitals[:3], routes_no_geom)
    assert res_no_geom.plan_b is not None and res_no_geom.plan_b.hospital_id == "H2"
    assert res_no_geom.plan_b_corridor_note is not None
    assert res_no_geom.plan_b_corridor_note.preferred_different_corridor is False
    assert "unavailable" in res_no_geom.plan_b_corridor_note.reason.lower()


def test_switch_improvement_margin_and_heavy_bleeding_escalation():
    # Equal readiness/priors so ΔE[T] == ΔETA for clean margin checks
    hospitals = [
        _hospital("H1", "No ICU Hospital", caps=TRAUMA_CAPS),
        _hospital("H2", "Full Trauma ICU", caps=TRAUMA_ICU_CAPS),
    ]

    # Below 3.0 min margin (improvement 2.9 min) -> KEEP_CURRENT
    res_hold = rank_hospitals(
        CaseInput("CASE-M1", "trauma", NOW, current_plan_a_id="H1"),
        hospitals,
        [RouteEstimate("H1", 12.9), RouteEstimate("H2", 10.0)],
    )
    assert res_hold.switch_recommendation.action == SwitchAction.KEEP_CURRENT
    assert res_hold.switch_recommendation.should_prompt_dispatcher is False
    assert res_hold.switch_recommendation.improvement_min == pytest.approx(2.9)

    # Exact 3.0 min margin -> SUGGEST_SWITCH
    res_switch = rank_hospitals(
        CaseInput("CASE-M2", "trauma", NOW, current_plan_a_id="H1"),
        hospitals,
        [RouteEstimate("H1", 13.0), RouteEstimate("H2", 10.0)],
    )
    assert res_switch.switch_recommendation.action == SwitchAction.SUGGEST_SWITCH
    assert res_switch.switch_recommendation.should_prompt_dispatcher is True

    # Heavy bleeding escalation adds ICU static capability -> H1 ineligible -> IMMEDIATE SWITCH
    res_bleed = rank_hospitals(
        CaseInput("CASE-M3", "trauma", NOW, active_events=("heavy_bleeding",), current_plan_a_id="H1"),
        hospitals,
        [RouteEstimate("H1", 8.0), RouteEstimate("H2", 15.0)],
    )
    assert res_bleed.added_capabilities_from_events == ("icu",)
    assert "icu" in res_bleed.required_static_capabilities
    assert [e.hospital_id for e in res_bleed.excluded] == ["H1"]
    assert res_bleed.plan_a is not None and res_bleed.plan_a.hospital_id == "H2"
    assert res_bleed.switch_recommendation.action == SwitchAction.PROMPT_IMMEDIATE_SWITCH


def test_no_eligible_hospital_escalates_without_choice():
    hospitals = [_hospital("H1", "Basic Clinic", caps=frozenset({"emergency_dept"}))]
    res = rank_hospitals(CaseInput("CASE-NONE", "trauma", NOW), hospitals, [RouteEstimate("H1", 5.0)])
    assert res.plan_a is None
    assert res.plan_b is None
    assert res.switch_recommendation.action == SwitchAction.NO_ELIGIBLE_HOSPITAL


def test_identical_inputs_produce_identical_outputs_regardless_of_order():
    hospitals = [
        _hospital(f"H{i:02d}", f"Hospital {i}", age_min=i * 15, prior=AcceptancePrior(i % 5, 5))
        for i in range(1, 7)
    ]
    routes = [RouteEstimate(f"H{i:02d}", 10.0 + (i % 3) * 1.5) for i in range(1, 7)]
    case = CaseInput("CASE-DET", "trauma", NOW)

    baseline = rank_hospitals(case, hospitals, routes)
    rng = random.Random(42)
    for _ in range(5):
        h_shuf = hospitals[:]
        r_shuf = routes[:]
        rng.shuffle(h_shuf)
        rng.shuffle(r_shuf)
        assert rank_hospitals(case, h_shuf, r_shuf) == baseline


def test_matching_module_has_no_forbidden_imports_or_wall_clock_calls():
    forbidden_roots = {"django", "rest_framework", "psycopg", "psycopg2", "sqlite3", "requests", "urllib", "socket", "http", "random", "time"}
    matching_dir = Path(__file__).resolve().parent.parent
    py_files = [p for p in matching_dir.glob("*.py")]
    assert py_files

    for path in py_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in forbidden_roots, f"{path}: forbidden import {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in forbidden_roots, f"{path}: forbidden import {node.module}"
            elif isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
                assert not (node.value.id == "datetime" and node.attr in {"now", "utcnow", "today"}), (
                    f"{path}: forbidden wall-clock call datetime.{node.attr}"
                )

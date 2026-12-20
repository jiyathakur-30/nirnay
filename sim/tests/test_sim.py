"""Tests for reproducibility, fairness, and strict ground-truth isolation in `sim/`."""

from __future__ import annotations

import ast
from pathlib import Path
from unittest.mock import patch

import matching
from sim.evaluate import DEFAULT_SEED, run_evaluation
from sim.outcomes import simulate_outcome
from sim.scenarios import HiddenHospitalState, generate_scenarios


def test_identical_seed_reproduces_identical_results():
    r1 = run_evaluation(seed=DEFAULT_SEED, count=30)
    r2 = run_evaluation(seed=DEFAULT_SEED, count=30)
    assert r1 == r2


def test_matcher_never_receives_hidden_ground_truth():
    captured_inputs = []
    real_rank = matching.rank_hospitals

    def _spy(case, hospitals, routes, config=None):
        for h in hospitals:
            assert not isinstance(h, HiddenHospitalState)
            for forbidden in ("actually_capable", "true_accept_prob", "accept_draw_u", "drift_occurred"):
                assert not hasattr(h, forbidden)
        captured_inputs.append(case.case_id)
        return real_rank(case=case, hospitals=hospitals, routes=routes, config=config)

    with patch("sim.baselines.rank_hospitals", side_effect=_spy):
        run_evaluation(seed=DEFAULT_SEED, count=30)

    # Called for main run (30) + 4 penalty sweeps (120) + 4 decay sweeps (120) + ETA stability (30)
    assert len(captured_inputs) >= 30


def test_sim_package_has_zero_django_imports():
    sim_dir = Path(__file__).resolve().parent.parent
    for path in sim_dir.glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert alias.name.split(".")[0] not in {"django", "rest_framework"}
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert node.module.split(".")[0] not in {"django", "rest_framework"}


def test_shared_outcome_model_is_method_label_invariant():
    s = generate_scenarios(seed=DEFAULT_SEED, count=30)[0]
    routes_by_id = {r.hospital_id: r for r in s.visible.routes}
    order = [r.hospital_id for r in s.visible.routes]

    o1 = simulate_outcome(
        scenario_id=s.visible.scenario_id,
        method="B1",
        ranked_hospital_ids=order,
        routes_by_id=routes_by_id,
        hidden_by_id=s.hidden_by_hospital,
    )
    o2 = simulate_outcome(
        scenario_id=s.visible.scenario_id,
        method="NIRNAY",
        ranked_hospital_ids=order,
        routes_by_id=routes_by_id,
        hidden_by_id=s.hidden_by_hospital,
    )
    assert o1.final_hospital_id == o2.final_hospital_id
    assert o1.redirects == o2.redirects
    assert o1.time_to_accepting_capable_min == o2.time_to_accepting_capable_min
    assert o1.first_was_non_capable == o2.first_was_non_capable

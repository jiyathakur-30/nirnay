"""Tests for versioned JSON config loading and validation."""

import pytest

from matching.config import DEFAULT_CONFIG_PATH, config_from_dict, load_config


def test_default_v1_config_loads_approved_phase0_values():
    cfg = load_config()
    assert DEFAULT_CONFIG_PATH.exists()
    assert cfg.version == "default_v1"
    assert cfg.freshness.fresh_window_min == 30.0
    assert cfg.freshness.stale_horizon_min == 180.0
    assert cfg.freshness.decay_tau_min == 90.0
    assert cfg.freshness.w_min == 0.2
    assert cfg.acceptance.icu_scores["Green"] == 0.90
    assert cfg.acceptance.icu_scores["Amber"] == 0.55
    assert cfg.acceptance.icu_scores["Red"] == 0.15
    assert cfg.acceptance.icu_scores["Unknown"] == 0.40
    assert cfg.acceptance.resource_scores["Available"] == 0.90
    assert cfg.acceptance.resource_scores["Unavailable"] == 0.10
    assert cfg.acceptance.resource_scores["Unknown"] == 0.40
    assert cfg.acceptance.aggregation == "min"
    assert cfg.expected_time.refusal_penalty_min == 8.0
    assert cfg.expected_time.switch_margin_min == 3.0
    assert cfg.corridor_preference.enabled is True
    assert "trauma" in cfg.conditions
    assert "heavy_bleeding" in cfg.event_escalations
    assert "icu" in cfg.event_escalations["heavy_bleeding"].add_static_capabilities


def test_config_rejects_invalid_freshness_and_laplace_parameters():
    base = {
        "version": "bad",
        "freshness": {
            "fresh_window_min": 30,
            "stale_horizon_min": 180,
            "decay_tau_min": 90,
            "w_min": 1.5,
        },
        "acceptance": {
            "icu_scores": {"Green": 0.9, "Amber": 0.55, "Red": 0.15, "Unknown": 0.4},
            "resource_scores": {"Available": 0.9, "Unavailable": 0.1, "Unknown": 0.4},
            "missing_readiness_score": 0.4,
            "aggregation": "min",
            "prior_laplace_alpha": 1,
            "prior_laplace_beta": 2,
            "cold_start_successes": 0,
            "cold_start_trials": 0,
        },
        "expected_time": {"refusal_penalty_min": 8.0, "switch_margin_min": 3.0},
        "corridor_preference": {
            "enabled": True,
            "max_overlap_ratio": 0.5,
            "max_expected_time_delta_min": 2.0,
            "grid_cell_precision_deg": 3,
        },
        "conditions": {
            "trauma": {
                "required_static_capabilities": ["emergency_dept"],
                "required_readiness_resources": ["specialist"],
                "include_icu_readiness": True,
            }
        },
    }
    with pytest.raises(ValueError, match="w_min"):
        config_from_dict(base)

    base["freshness"]["w_min"] = 0.2
    base["acceptance"]["prior_laplace_alpha"] = 2
    with pytest.raises(ValueError, match="Laplace"):
        config_from_dict(base)

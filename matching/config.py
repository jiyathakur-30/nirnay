"""Versioned JSON configuration loader and validator for NIRNAY matching."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from types import MappingProxyType
from typing import Any, Mapping


DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent.parent / "config" / "default_v1.json"


@dataclass(frozen=True)
class FreshnessConfig:
    fresh_window_min: float
    stale_horizon_min: float
    decay_tau_min: float
    w_min: float

    def __post_init__(self) -> None:
        if self.fresh_window_min < 0:
            raise ValueError("freshness.fresh_window_min must be >= 0.")
        if self.stale_horizon_min < self.fresh_window_min:
            raise ValueError("freshness.stale_horizon_min must be >= fresh_window_min.")
        if self.decay_tau_min <= 0:
            raise ValueError("freshness.decay_tau_min must be > 0.")
        if not (0.0 <= self.w_min <= 1.0):
            raise ValueError("freshness.w_min must be in [0, 1].")


@dataclass(frozen=True)
class AcceptanceConfig:
    icu_scores: Mapping[str, float]
    resource_scores: Mapping[str, float]
    missing_readiness_score: float
    aggregation: str
    prior_laplace_alpha: float
    prior_laplace_beta: float
    cold_start_successes: int
    cold_start_trials: int

    def __post_init__(self) -> None:
        if self.aggregation != "min":
            raise ValueError(f"Unsupported acceptance.aggregation '{self.aggregation}'; expected 'min'.")
        if self.prior_laplace_alpha <= 0 or self.prior_laplace_beta <= self.prior_laplace_alpha:
            raise ValueError(
                "Laplace smoothing requires 0 < prior_laplace_alpha < prior_laplace_beta "
                "so smoothed priors remain strictly inside (0, 1)."
            )
        if self.cold_start_trials < 0 or not (0 <= self.cold_start_successes <= self.cold_start_trials):
            raise ValueError("Invalid cold_start_successes / cold_start_trials.")
        for label, score in list(self.icu_scores.items()) + list(self.resource_scores.items()):
            if not (0.0 <= score <= 1.0):
                raise ValueError(f"Acceptance score for '{label}' must be in [0, 1].")
        if not (0.0 <= self.missing_readiness_score <= 1.0):
            raise ValueError("acceptance.missing_readiness_score must be in [0, 1].")
        object.__setattr__(self, "icu_scores", MappingProxyType(dict(self.icu_scores)))
        object.__setattr__(self, "resource_scores", MappingProxyType(dict(self.resource_scores)))


@dataclass(frozen=True)
class ExpectedTimeConfig:
    refusal_penalty_min: float
    switch_margin_min: float

    def __post_init__(self) -> None:
        if self.refusal_penalty_min < 0:
            raise ValueError("expected_time.refusal_penalty_min must be >= 0.")
        if self.switch_margin_min < 0:
            raise ValueError("expected_time.switch_margin_min must be >= 0.")


@dataclass(frozen=True)
class CorridorPreferenceConfig:
    enabled: bool
    max_overlap_ratio: float
    max_expected_time_delta_min: float
    grid_cell_precision_deg: int

    def __post_init__(self) -> None:
        if not (0.0 <= self.max_overlap_ratio <= 1.0):
            raise ValueError("corridor_preference.max_overlap_ratio must be in [0, 1].")
        if self.max_expected_time_delta_min < 0:
            raise ValueError("corridor_preference.max_expected_time_delta_min must be >= 0.")
        if self.grid_cell_precision_deg < 1 or self.grid_cell_precision_deg > 6:
            raise ValueError("corridor_preference.grid_cell_precision_deg must be in [1, 6].")


@dataclass(frozen=True)
class ConditionConfig:
    required_static_capabilities: tuple[str, ...]
    required_readiness_resources: tuple[str, ...]
    include_icu_readiness: bool


@dataclass(frozen=True)
class EventEscalationConfig:
    add_static_capabilities: tuple[str, ...]
    add_readiness_resources: tuple[str, ...]
    include_icu_readiness: bool


@dataclass(frozen=True)
class MatchingConfig:
    version: str
    status: str
    freshness: FreshnessConfig
    acceptance: AcceptanceConfig
    expected_time: ExpectedTimeConfig
    corridor_preference: CorridorPreferenceConfig
    conditions: Mapping[str, ConditionConfig]
    event_escalations: Mapping[str, EventEscalationConfig]
    workflow: Mapping[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        object.__setattr__(self, "conditions", MappingProxyType(dict(self.conditions)))
        object.__setattr__(self, "event_escalations", MappingProxyType(dict(self.event_escalations)))
        object.__setattr__(self, "workflow", MappingProxyType(dict(self.workflow)))


def config_from_dict(data: Mapping[str, Any]) -> MatchingConfig:
    """Build and validate a MatchingConfig from a parsed JSON dictionary."""
    fresh = data["freshness"]
    acc = data["acceptance"]
    et = data["expected_time"]
    corr = data["corridor_preference"]

    conditions = {
        name: ConditionConfig(
            required_static_capabilities=tuple(spec["required_static_capabilities"]),
            required_readiness_resources=tuple(spec["required_readiness_resources"]),
            include_icu_readiness=bool(spec["include_icu_readiness"]),
        )
        for name, spec in data["conditions"].items()
    }
    escalations = {
        name: EventEscalationConfig(
            add_static_capabilities=tuple(spec.get("add_static_capabilities", ())),
            add_readiness_resources=tuple(spec.get("add_readiness_resources", ())),
            include_icu_readiness=bool(spec.get("include_icu_readiness", False)),
        )
        for name, spec in data.get("event_escalations", {}).items()
    }

    return MatchingConfig(
        version=str(data["version"]),
        status=str(data.get("status", "PROTOTYPE_ASSUMPTIONS")),
        freshness=FreshnessConfig(
            fresh_window_min=float(fresh["fresh_window_min"]),
            stale_horizon_min=float(fresh["stale_horizon_min"]),
            decay_tau_min=float(fresh["decay_tau_min"]),
            w_min=float(fresh["w_min"]),
        ),
        acceptance=AcceptanceConfig(
            icu_scores={k: float(v) for k, v in acc["icu_scores"].items()},
            resource_scores={k: float(v) for k, v in acc["resource_scores"].items()},
            missing_readiness_score=float(acc["missing_readiness_score"]),
            aggregation=str(acc["aggregation"]),
            prior_laplace_alpha=float(acc["prior_laplace_alpha"]),
            prior_laplace_beta=float(acc["prior_laplace_beta"]),
            cold_start_successes=int(acc["cold_start_successes"]),
            cold_start_trials=int(acc["cold_start_trials"]),
        ),
        expected_time=ExpectedTimeConfig(
            refusal_penalty_min=float(et["refusal_penalty_min"]),
            switch_margin_min=float(et["switch_margin_min"]),
        ),
        corridor_preference=CorridorPreferenceConfig(
            enabled=bool(corr["enabled"]),
            max_overlap_ratio=float(corr["max_overlap_ratio"]),
            max_expected_time_delta_min=float(corr["max_expected_time_delta_min"]),
            grid_cell_precision_deg=int(corr["grid_cell_precision_deg"]),
        ),
        conditions=conditions,
        event_escalations=escalations,
        workflow=dict(data.get("workflow", {})),
    )


def load_config(path: str | Path | None = None) -> MatchingConfig:
    """Load and validate a versioned JSON config pack from disk."""
    cfg_path = Path(path) if path is not None else DEFAULT_CONFIG_PATH
    with cfg_path.open("r", encoding="utf-8") as fh:
        raw = json.load(fh)
    return config_from_dict(raw)

"""Pure-Python immutable input and output data structures for NIRNAY matching.

No Django imports, no database or network I/O, and no wall-clock access.
All heuristic scores are uncalibrated prototype assumptions (Spec §8.3, §8.6).
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum
from types import MappingProxyType
from typing import Mapping


class FreshnessState(str, Enum):
    LIVE = "LIVE"
    STALE = "STALE"
    UNVERIFIED = "UNVERIFIED"
    CONFIRMED = "CONFIRMED"
    DECLINED = "DECLINED"


class IcuStatus(str, Enum):
    GREEN = "Green"
    AMBER = "Amber"
    RED = "Red"
    UNKNOWN = "Unknown"


class ResourceStatus(str, Enum):
    AVAILABLE = "Available"
    UNAVAILABLE = "Unavailable"
    UNKNOWN = "Unknown"


class SwitchAction(str, Enum):
    INITIAL_RANKING = "INITIAL_RANKING"
    KEEP_CURRENT = "KEEP_CURRENT"
    SUGGEST_SWITCH = "SUGGEST_SWITCH"
    PROMPT_IMMEDIATE_SWITCH = "PROMPT_IMMEDIATE_SWITCH"
    NO_ELIGIBLE_HOSPITAL = "NO_ELIGIBLE_HOSPITAL"


@dataclass(frozen=True)
class ReadinessReport:
    """Simulated or manually reported operational readiness snapshot."""

    reported_at: datetime
    updated_by: str
    icu_status: IcuStatus = IcuStatus.UNKNOWN
    specialist_status: ResourceStatus = ResourceStatus.UNKNOWN
    resource_statuses: Mapping[str, ResourceStatus] = field(default_factory=dict)
    simulated: bool = True

    def __post_init__(self) -> None:
        if self.reported_at.tzinfo is None or self.reported_at.utcoffset() is None:
            raise ValueError("ReadinessReport.reported_at must be timezone-aware.")
        object.__setattr__(
            self,
            "resource_statuses",
            MappingProxyType(dict(self.resource_statuses)),
        )

    def get_resource_status(self, name: str) -> ResourceStatus:
        if name == "specialist":
            return self.specialist_status
        return self.resource_statuses.get(name, ResourceStatus.UNKNOWN)


@dataclass(frozen=True)
class AcceptancePrior:
    """Simulated historical acceptance/confirmation counts for Laplace prior."""

    successes: int = 0
    trials: int = 0
    simulated: bool = True

    def __post_init__(self) -> None:
        if self.trials < 0:
            raise ValueError("AcceptancePrior.trials must be >= 0.")
        if self.successes < 0 or self.successes > self.trials:
            raise ValueError("AcceptancePrior.successes must satisfy 0 <= successes <= trials.")


@dataclass(frozen=True)
class HospitalRecord:
    """Static hospital identity, verified coordinates, and capability profile."""

    hospital_id: str
    name: str
    lat: float
    lon: float
    static_capabilities: frozenset[str]
    readiness: ReadinessReport | None = None
    prior: AcceptancePrior | None = None
    capabilities_simulated: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(self, "static_capabilities", frozenset(self.static_capabilities))


@dataclass(frozen=True)
class RouteEstimate:
    """Precomputed OSRM road-network estimate passed into the matcher.

    The matcher never calculates routes or calls OSRM directly.
    Geometry coordinates follow GeoJSON/OSRM order: (lon, lat).
    """

    hospital_id: str
    eta_minutes: float
    distance_meters: float | None = None
    geometry: tuple[tuple[float, float], ...] = ()
    corridor_id: str | None = None

    def __post_init__(self) -> None:
        if self.eta_minutes < 0:
            raise ValueError("RouteEstimate.eta_minutes must be >= 0.")
        object.__setattr__(
            self,
            "geometry",
            tuple((float(lon), float(lat)) for lon, lat in self.geometry),
        )


@dataclass(frozen=True)
class CaseInput:
    """Inputs defining an emergency case evaluation at an explicit timestamp."""

    case_id: str
    condition: str
    now: datetime
    active_events: tuple[str, ...] = ()
    current_plan_a_id: str | None = None
    excluded_hospital_ids: frozenset[str] = frozenset()
    hospital_exclusion_reasons: Mapping[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.now.tzinfo is None or self.now.utcoffset() is None:
            raise ValueError("CaseInput.now must be timezone-aware.")
        object.__setattr__(self, "active_events", tuple(self.active_events))
        object.__setattr__(self, "excluded_hospital_ids", frozenset(self.excluded_hospital_ids))
        object.__setattr__(
            self,
            "hospital_exclusion_reasons",
            MappingProxyType(dict(self.hospital_exclusion_reasons)),
        )


@dataclass(frozen=True)
class FreshnessResult:
    state: FreshnessState
    age_minutes: float | None
    weight: float
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True)
class ReportedScoreResult:
    p_reported: float
    component_scores: Mapping[str, float]
    limiting_resource: str
    unknown_resources: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "component_scores",
            MappingProxyType(dict(self.component_scores)),
        )


@dataclass(frozen=True)
class ExcludedHospital:
    hospital_id: str
    hospital_name: str
    exclusion_codes: tuple[str, ...]
    reasons: tuple[str, ...]


@dataclass(frozen=True)
class CandidateResult:
    hospital_id: str
    hospital_name: str
    rank: int
    plan_role: str | None
    eta_minutes: float
    distance_meters: float | None
    freshness_state: FreshnessState
    report_age_minutes: float | None
    freshness_weight: float
    p_reported: float
    p_reported_components: Mapping[str, float]
    limiting_resource: str
    p_prior: float
    prior_successes: int
    prior_trials: int
    p_acceptance: float
    penalty_min: float
    expected_time_min: float
    matched_capabilities: tuple[str, ...]
    warnings: tuple[str, ...]
    explanation: str
    simulated_data_used: bool = True

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "p_reported_components",
            MappingProxyType(dict(self.p_reported_components)),
        )


@dataclass(frozen=True)
class CorridorSelectionNote:
    enabled: bool
    preferred_different_corridor: bool
    overlap_ratio: float | None
    expected_time_delta_min: float | None
    reason: str


@dataclass(frozen=True)
class SwitchRecommendation:
    action: SwitchAction
    should_prompt_dispatcher: bool
    current_plan_a_id: str | None
    suggested_hospital_id: str | None
    improvement_min: float | None
    switch_margin_min: float
    reason: str


@dataclass(frozen=True)
class RankingResult:
    case_id: str
    condition: str
    active_events: tuple[str, ...]
    config_version: str
    evaluated_at: datetime
    required_static_capabilities: tuple[str, ...]
    required_readiness_resources: tuple[str, ...]
    include_icu_readiness: bool
    added_capabilities_from_events: tuple[str, ...]
    candidates: tuple[CandidateResult, ...]
    excluded: tuple[ExcludedHospital, ...]
    plan_a: CandidateResult | None
    plan_b: CandidateResult | None
    plan_a_vs_b_explanation: str
    plan_b_corridor_note: CorridorSelectionNote | None
    switch_recommendation: SwitchRecommendation
    heuristic_disclaimer: str

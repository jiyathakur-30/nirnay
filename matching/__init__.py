"""Pure Python matching module for NIRNAY.

Design constraint (Spec §11.1): no Django imports, no database or network I/O,
and no wall-clock access (current time must always be passed in explicitly).
"""

from matching.config import (
    DEFAULT_CONFIG_PATH,
    MatchingConfig,
    config_from_dict,
    load_config,
)
from matching.engine import HEURISTIC_DISCLAIMER, rank_hospitals
from matching.models import (
    AcceptancePrior,
    CandidateResult,
    CaseInput,
    CorridorSelectionNote,
    ExcludedHospital,
    FreshnessState,
    HospitalRecord,
    IcuStatus,
    RankingResult,
    ReadinessReport,
    ResourceStatus,
    RouteEstimate,
    SwitchAction,
    SwitchRecommendation,
)
from matching.scoring import (
    compute_acceptance_score,
    compute_expected_time,
    compute_freshness,
    compute_p_prior,
    compute_p_reported,
    compute_route_overlap_ratio,
)

__all__ = [
    "AcceptancePrior",
    "CandidateResult",
    "CaseInput",
    "CorridorSelectionNote",
    "DEFAULT_CONFIG_PATH",
    "ExcludedHospital",
    "FreshnessState",
    "HEURISTIC_DISCLAIMER",
    "HospitalRecord",
    "IcuStatus",
    "MatchingConfig",
    "RankingResult",
    "ReadinessReport",
    "ResourceStatus",
    "RouteEstimate",
    "SwitchAction",
    "SwitchRecommendation",
    "compute_acceptance_score",
    "compute_expected_time",
    "compute_freshness",
    "compute_p_prior",
    "compute_p_reported",
    "compute_route_overlap_ratio",
    "config_from_dict",
    "load_config",
    "rank_hospitals",
]

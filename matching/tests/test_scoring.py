"""Unit tests for freshness, p_reported, Laplace prior, blending, E[T], and overlap."""

import math
from datetime import datetime, timedelta, timezone

import pytest

from matching.config import load_config
from matching.models import (
    AcceptancePrior,
    FreshnessState,
    IcuStatus,
    ReadinessReport,
    ResourceStatus,
    RouteEstimate,
)
from matching.scoring import (
    compute_acceptance_score,
    compute_expected_time,
    compute_freshness,
    compute_p_prior,
    compute_p_reported,
    compute_route_overlap_ratio,
)

NOW = datetime(2026, 12, 20, 10, 0, tzinfo=timezone.utc)


def _report(age_min: float, icu: IcuStatus = IcuStatus.GREEN, spec: ResourceStatus = ResourceStatus.AVAILABLE) -> ReadinessReport:
    return ReadinessReport(
        reported_at=NOW - timedelta(minutes=age_min),
        updated_by="test_seed",
        icu_status=icu,
        specialist_status=spec,
    )


@pytest.mark.parametrize(
    ("age_min", "expected_state", "expected_weight"),
    [
        (0.0, FreshnessState.LIVE, 1.0),
        (30.0, FreshnessState.LIVE, 1.0),
        (30.001, FreshnessState.STALE, math.exp(-0.001 / 90.0)),
        (120.0, FreshnessState.STALE, math.exp(-1.0)),
        (180.0, FreshnessState.STALE, max(0.2, math.exp(-150.0 / 90.0))),
        (180.001, FreshnessState.UNVERIFIED, 0.2),  # exp(-150/90)=0.1889 < 0.2 -> floored
        (500.0, FreshnessState.UNVERIFIED, 0.2),
    ],
)
def test_freshness_boundaries_and_continuous_decay(age_min, expected_state, expected_weight):
    cfg = load_config().freshness
    res = compute_freshness(_report(age_min), NOW, cfg)
    assert res.state == expected_state
    assert res.age_minutes == pytest.approx(age_min)
    assert res.weight == pytest.approx(expected_weight, rel=1e-6)


def test_freshness_is_continuous_at_fresh_window_boundary():
    cfg = load_config().freshness
    at_30 = compute_freshness(_report(30.0), NOW, cfg)
    just_after = compute_freshness(_report(30.001), NOW, cfg)
    assert at_30.weight == 1.0
    assert abs(just_after.weight - at_30.weight) < 1e-4


def test_freshness_missing_report_and_future_timestamp():
    cfg = load_config().freshness
    missing = compute_freshness(None, NOW, cfg)
    assert missing.state == FreshnessState.UNVERIFIED
    assert missing.age_minutes is None
    assert missing.weight == 0.2
    assert "missing_readiness_report" in missing.warnings

    future = compute_freshness(_report(-5.0), NOW, cfg)
    assert future.state == FreshnessState.LIVE
    assert future.age_minutes == 0.0
    assert future.weight == 1.0
    assert "future_report_timestamp_clamped" in future.warnings


def test_naive_datetime_rejected():
    cfg = load_config().freshness
    naive_now = datetime(2026, 12, 20, 10, 0)
    with pytest.raises(ValueError, match="timezone-aware"):
        compute_freshness(None, naive_now, cfg)
    with pytest.raises(ValueError, match="timezone-aware"):
        ReadinessReport(reported_at=naive_now, updated_by="bad")


def test_p_reported_weakest_link_and_unknown_missing_handling():
    acc = load_config().acceptance

    green_avail = compute_p_reported(_report(5, IcuStatus.GREEN, ResourceStatus.AVAILABLE), ["specialist"], True, acc)
    assert green_avail.p_reported == pytest.approx(0.90)

    amber_avail = compute_p_reported(_report(5, IcuStatus.AMBER, ResourceStatus.AVAILABLE), ["specialist"], True, acc)
    assert amber_avail.p_reported == pytest.approx(0.55)
    assert amber_avail.limiting_resource == "icu"

    green_unknown = compute_p_reported(_report(5, IcuStatus.GREEN, ResourceStatus.UNKNOWN), ["specialist"], True, acc)
    assert green_unknown.p_reported == pytest.approx(0.40)
    assert green_unknown.limiting_resource == "specialist"
    assert green_unknown.unknown_resources == ("specialist",)

    red_unavail = compute_p_reported(_report(5, IcuStatus.RED, ResourceStatus.UNAVAILABLE), ["specialist"], True, acc)
    assert red_unavail.p_reported == pytest.approx(0.10)
    assert red_unavail.limiting_resource == "specialist"

    missing = compute_p_reported(None, ["specialist"], True, acc)
    assert missing.p_reported == pytest.approx(0.40)
    assert set(missing.unknown_resources) == {"icu", "specialist"}


def test_laplace_smoothing_and_cold_start():
    acc = load_config().acceptance
    assert compute_p_prior(None, acc) == (pytest.approx(0.50), 0, 0)
    assert compute_p_prior(AcceptancePrior(0, 0), acc) == (pytest.approx(0.50), 0, 0)
    assert compute_p_prior(AcceptancePrior(0, 10), acc)[0] == pytest.approx(1 / 12)
    assert compute_p_prior(AcceptancePrior(10, 10), acc)[0] == pytest.approx(11 / 12)
    assert compute_p_prior(AcceptancePrior(7, 8), acc)[0] == pytest.approx(8 / 10)

    with pytest.raises(ValueError):
        AcceptancePrior(successes=5, trials=4)
    with pytest.raises(ValueError):
        AcceptancePrior(successes=-1, trials=2)


def test_blend_and_expected_time_spec_example():
    # Spec §8.5 example values: E[T](B) = 15.2 min, E[T](C) = 16.0 min
    assert compute_expected_time(14.0, 0.85, 8.0) == pytest.approx(15.2)
    assert compute_expected_time(12.0, 0.50, 8.0) == pytest.approx(16.0)
    # Blending extremes
    assert compute_acceptance_score(1.0, 0.90, 0.50) == pytest.approx(0.90)
    assert compute_acceptance_score(0.2, 0.90, 0.50) == pytest.approx(0.58)


def test_route_overlap_ratio_corridor_id_and_geometry():
    shared = ((72.830, 19.000), (72.830, 19.010), (72.830, 19.020), (72.830, 19.030))
    same_corr = ((72.830, 19.000), (72.830, 19.010), (72.830, 19.020), (72.830, 19.040))
    diff_corr = ((72.830, 19.000), (72.850, 19.005), (72.870, 19.015), (72.890, 19.025))

    overlap_same, _ = compute_route_overlap_ratio(
        RouteEstimate("A", 10, geometry=shared),
        RouteEstimate("B", 11, geometry=same_corr),
        grid_precision_deg=3,
    )
    overlap_diff, _ = compute_route_overlap_ratio(
        RouteEstimate("A", 10, geometry=shared),
        RouteEstimate("C", 12, geometry=diff_corr),
        grid_precision_deg=3,
    )
    assert overlap_same >= 0.75
    assert overlap_diff <= 0.25

    assert compute_route_overlap_ratio(
        RouteEstimate("A", 10, corridor_id="western"),
        RouteEstimate("B", 11, corridor_id="eastern"),
    ) == (0.0, True)
    assert compute_route_overlap_ratio(
        RouteEstimate("A", 10, corridor_id="western"),
        RouteEstimate("B", 11, corridor_id="western"),
    ) == (1.0, False)
    assert compute_route_overlap_ratio(RouteEstimate("A", 10), RouteEstimate("B", 11)) == (None, None)

"""Reproducible scenario generator keeping hidden ground truth strictly separate.

- `VisibleScenario` contains ONLY what the matching engine and baselines are allowed to see.
- `HiddenHospitalState` contains hidden ground truth used ONLY by `sim/outcomes.py`.
- All readiness, capability, and acceptance states generated here are SIMULATED.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from types import MappingProxyType
from typing import Any, Mapping

from matching import (
    AcceptancePrior,
    HospitalRecord,
    IcuStatus,
    ReadinessReport,
    ResourceStatus,
    RouteEstimate,
)
from sim.osrm_cache import load_osrm_cache, load_verified_hospitals

EVAL_NOW = datetime(2026, 12, 20, 12, 0, 0, tzinfo=timezone.utc)
BASELINE_TRAUMA_CAPS = frozenset(
    {"emergency_dept", "trauma_surgery", "blood_bank", "operation_theatre"}
)
ICU_TRAUMA_CAPS = BASELINE_TRAUMA_CAPS | {"icu"}

# Baseline synthetic acceptance probability by true hidden operational state (SIMULATED assumption).
TRUE_PROB_BY_ICU = {"Green": 0.90, "Amber": 0.56, "Red": 0.16}
TRUE_PROB_BY_SPEC = {"Available": 0.95, "Unavailable": 0.08}


@dataclass(frozen=True)
class VisibleScenario:
    """Data exposed to B1, B2, B3, and NIRNAY (zero hidden ground-truth fields)."""

    scenario_id: str
    label: str
    pickup_lat: float
    pickup_lon: float
    condition: str
    active_events: tuple[str, ...]
    required_static_capabilities: frozenset[str]
    now: datetime
    hospitals: tuple[HospitalRecord, ...]
    routes: tuple[RouteEstimate, ...]


@dataclass(frozen=True)
class HiddenHospitalState:
    """Ground truth kept strictly outside the matching engine and baselines."""

    hospital_id: str
    actually_capable: bool
    true_icu_status: str
    true_specialist_status: str
    true_accept_prob: float
    accept_draw_u: float
    drift_occurred: bool
    visible_freshness_bucket: str


@dataclass(frozen=True)
class FullScenario:
    visible: VisibleScenario
    hidden_by_hospital: Mapping[str, HiddenHospitalState]

    def __post_init__(self) -> None:
        object.__setattr__(
            self, "hidden_by_hospital", MappingProxyType(dict(self.hidden_by_hospital))
        )


def _freshness_bucket(age_min: float | None) -> str:
    if age_min is None or age_min > 180.0:
        return "UNVERIFIED"
    if age_min > 30.0:
        return "STALE"
    return "LIVE"


def _drift_icu(icu: str, rng: random.Random) -> str:
    choices = [s for s in ("Green", "Amber", "Red") if s != icu]
    # Weight degradation slightly higher than improvement to model busy ER surges.
    if icu == "Green":
        return "Amber" if rng.random() < 0.6 else "Red"
    if icu == "Amber":
        return "Red" if rng.random() < 0.7 else "Green"
    return rng.choice(choices)


def generate_scenarios(
    *,
    seed: int = 20261220,
    count: int = 40,
    osrm_cache: dict[str, Any] | None = None,
) -> list[FullScenario]:
    """Generate deterministic Mumbai evaluation scenarios from cached OSRM ETAs."""
    rng = random.Random(seed)
    cache = osrm_cache if osrm_cache is not None else load_osrm_cache()
    base_hospitals = load_verified_hospitals()
    scenario_keys = sorted(cache["scenarios"].keys())
    if count > len(scenario_keys):
        raise ValueError(f"Requested {count} scenarios, but OSRM cache holds {len(scenario_keys)}.")

    # Assign each hospital a fixed synthetic static capability profile and historical reliability.
    # Mirror demo diversity: 1 hospital lacks trauma_surgery; 2 lack ICU (relevant on heavy bleeding).
    static_caps_map: dict[str, frozenset[str]] = {}
    true_reliability_mod: dict[str, float] = {}
    prior_counts_map: dict[str, AcceptancePrior] = {}
    for h in base_hospitals:
        hid = h["id"]
        if hid == "H05":
            static_caps_map[hid] = frozenset({"emergency_dept", "blood_bank", "operation_theatre", "icu"})
        elif hid in {"H10", "H12"}:
            static_caps_map[hid] = BASELINE_TRAUMA_CAPS
        else:
            static_caps_map[hid] = ICU_TRAUMA_CAPS

        # Synthetic latent reliability factor (0.65..0.98) — simulated assumption.
        rel = round(rng.uniform(0.68, 0.98), 3)
        true_reliability_mod[hid] = rel
        trials = rng.randint(6, 18) if hid != "H10" else 0
        successes = sum(1 for _ in range(trials) if rng.random() < rel)
        prior_counts_map[hid] = AcceptancePrior(successes=successes, trials=trials, simulated=True)

    scenarios: list[FullScenario] = []
    for idx in range(count):
        sid = scenario_keys[idx]
        entry = cache["scenarios"][sid]
        # ~30% of scenarios include heavy_bleeding escalation (adds ICU requirement).
        is_bleeding = rng.random() < 0.30
        active_events = ("heavy_bleeding",) if is_bleeding else ()
        required_caps = ICU_TRAUMA_CAPS if is_bleeding else BASELINE_TRAUMA_CAPS

        hospital_records: list[HospitalRecord] = []
        route_estimates: list[RouteEstimate] = []
        hidden_map: dict[str, HiddenHospitalState] = {}

        for h in base_hospitals:
            hid = h["id"]
            static_caps = static_caps_map[hid]
            route_raw = entry["routes"][hid]
            route_estimates.append(
                RouteEstimate(
                    hospital_id=hid,
                    eta_minutes=float(route_raw["eta_minutes"]),
                    distance_meters=float(route_raw["distance_meters"]),
                )
            )

            # Sample the visible readiness report age across LIVE / STALE / UNVERIFIED / missing.
            r_age = rng.random()
            if r_age < 0.42:
                age_min: float | None = round(rng.uniform(2.0, 28.0), 1)
            elif r_age < 0.80:
                age_min = round(rng.uniform(35.0, 175.0), 1)
            elif r_age < 0.92:
                age_min = round(rng.uniform(190.0, 320.0), 1)
            else:
                age_min = None  # missing report

            bucket = _freshness_bucket(age_min)

            # Sample reported readiness state.
            icu_rep = rng.choices(["Green", "Amber", "Red"], weights=[0.50, 0.32, 0.18])[0]
            spec_rep = rng.choices(["Available", "Unavailable"], weights=[0.84, 0.16])[0]

            # Hidden ground truth may drift from the reported state, increasing with report age.
            if bucket == "LIVE":
                drift_p = 0.06
            elif bucket == "STALE":
                drift_p = 0.34
            else:
                drift_p = 0.52

            drift = False
            true_icu = icu_rep
            true_spec = spec_rep
            if rng.random() < drift_p:
                drift = True
                true_icu = _drift_icu(icu_rep, rng)
            if rng.random() < drift_p * 0.55:
                drift = True
                true_spec = "Unavailable" if spec_rep == "Available" else "Available"

            # Occasional hidden static/capability shortfall not caught in stale directory (~4%).
            hidden_cap_ok = required_caps.issubset(static_caps)
            if hidden_cap_ok and rng.random() < 0.03:
                hidden_cap_ok = False
                drift = True

            # True acceptance probability combines hidden ICU load, specialist, and latent reliability.
            base_prob = min(TRUE_PROB_BY_ICU[true_icu], TRUE_PROB_BY_SPEC[true_spec])
            true_accept_prob = round(max(0.05, min(0.97, base_prob * true_reliability_mod[hid])), 4)
            # Pre-drawn uniform outcome shared across ALL methods for zero Monte Carlo bias.
            accept_draw_u = round(rng.random(), 6)

            readiness = (
                None
                if age_min is None
                else ReadinessReport(
                    reported_at=EVAL_NOW - timedelta(minutes=age_min),
                    updated_by="SIM_GENERATOR",
                    icu_status=IcuStatus(icu_rep),
                    specialist_status=ResourceStatus(spec_rep),
                    simulated=True,
                )
            )
            hospital_records.append(
                HospitalRecord(
                    hospital_id=hid,
                    name=h["name"],
                    lat=float(h["lat"]),
                    lon=float(h["lon"]),
                    static_capabilities=static_caps,
                    readiness=readiness,
                    prior=prior_counts_map[hid],
                    capabilities_simulated=True,
                )
            )
            hidden_map[hid] = HiddenHospitalState(
                hospital_id=hid,
                actually_capable=hidden_cap_ok,
                true_icu_status=true_icu,
                true_specialist_status=true_spec,
                true_accept_prob=true_accept_prob,
                accept_draw_u=accept_draw_u,
                drift_occurred=drift,
                visible_freshness_bucket=bucket,
            )

        scenarios.append(
            FullScenario(
                visible=VisibleScenario(
                    scenario_id=sid,
                    label=entry["label"],
                    pickup_lat=float(entry["pickup_lat"]),
                    pickup_lon=float(entry["pickup_lon"]),
                    condition="trauma",
                    active_events=active_events,
                    required_static_capabilities=required_caps,
                    now=EVAL_NOW,
                    hospitals=tuple(hospital_records),
                    routes=tuple(route_estimates),
                ),
                hidden_by_hospital=hidden_map,
            )
        )

    return scenarios


def serialize_scenarios(scenarios: list[FullScenario]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for s in scenarios:
        v = s.visible
        out.append(
            {
                "scenario_id": v.scenario_id,
                "label": v.label,
                "pickup_lat": v.pickup_lat,
                "pickup_lon": v.pickup_lon,
                "condition": v.condition,
                "active_events": list(v.active_events),
                "required_static_capabilities": sorted(v.required_static_capabilities),
                "visible_hospitals": [
                    {
                        "hospital_id": h.hospital_id,
                        "static_capabilities": sorted(h.static_capabilities),
                        "reported_at": h.readiness.reported_at.isoformat() if h.readiness else None,
                        "icu_status": h.readiness.icu_status.value if h.readiness else None,
                        "specialist_status": h.readiness.specialist_status.value if h.readiness else None,
                        "prior_successes": h.prior.successes if h.prior else 0,
                        "prior_trials": h.prior.trials if h.prior else 0,
                    }
                    for h in v.hospitals
                ],
                "osrm_routes": [
                    {
                        "hospital_id": r.hospital_id,
                        "eta_minutes": r.eta_minutes,
                        "distance_meters": r.distance_meters,
                    }
                    for r in v.routes
                ],
                "hidden_ground_truth": {
                    hid: {
                        "actually_capable": st.actually_capable,
                        "true_icu_status": st.true_icu_status,
                        "true_specialist_status": st.true_specialist_status,
                        "true_accept_prob": st.true_accept_prob,
                        "accept_draw_u": st.accept_draw_u,
                        "drift_occurred": st.drift_occurred,
                        "visible_freshness_bucket": st.visible_freshness_bucket,
                    }
                    for hid, st in sorted(s.hidden_by_hospital.items())
                },
            }
        )
    return out

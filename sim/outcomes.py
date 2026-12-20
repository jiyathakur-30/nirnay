"""Single shared outcome simulator applied identically to B1, B2, B3, and NIRNAY."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Sequence

from matching import RouteEstimate
from sim.scenarios import HiddenHospitalState


@dataclass(frozen=True)
class OutcomeResult:
    scenario_id: str
    method: str
    first_hospital_id: str
    final_hospital_id: str | None
    first_was_non_capable: bool
    redirects: int
    time_to_accepting_capable_min: float
    pre_alert_lead_time_min: float
    resolved: bool
    first_freshness_bucket: str


def simulate_outcome(
    *,
    scenario_id: str,
    method: str,
    ranked_hospital_ids: Sequence[str],
    routes_by_id: Mapping[str, RouteEstimate],
    hidden_by_id: Mapping[str, HiddenHospitalState],
    redirect_penalty_min: float = 8.0,
) -> OutcomeResult:
    """Walk `ranked_hospital_ids` under one shared acceptance & capability ground truth.

    - Checks `hidden.actually_capable` AND `accept_draw_u <= true_accept_prob`.
    - Each failed attempt adds `redirect_penalty_min` (configurable assumption).
    - `pre_alert_lead_time_min` equals the first dispatched hospital's OSRM road ETA.
    """
    if not ranked_hospital_ids:
        raise ValueError(f"{method} returned no hospital choices for {scenario_id}.")

    # Append remaining hospitals by road ETA only if a method's filtered list is exhausted
    # by refusals during simulation, ensuring identical fallback termination across methods.
    full_order = list(ranked_hospital_ids)
    seen = set(full_order)
    for hid in sorted(routes_by_id.keys(), key=lambda k: (routes_by_id[k].eta_minutes, k)):
        if hid not in seen:
            full_order.append(hid)
            seen.add(hid)

    first_id = full_order[0]
    first_hidden = hidden_by_id[first_id]
    first_eta = routes_by_id[first_id].eta_minutes

    redirects = 0
    for hid in full_order:
        st = hidden_by_id[hid]
        eta = routes_by_id[hid].eta_minutes
        accepts = st.accept_draw_u <= st.true_accept_prob
        if st.actually_capable and accepts:
            total_time = eta + redirects * redirect_penalty_min
            return OutcomeResult(
                scenario_id=scenario_id,
                method=method,
                first_hospital_id=first_id,
                final_hospital_id=hid,
                first_was_non_capable=not first_hidden.actually_capable,
                redirects=redirects,
                time_to_accepting_capable_min=round(total_time, 4),
                pre_alert_lead_time_min=round(first_eta, 4),
                resolved=True,
                first_freshness_bucket=first_hidden.visible_freshness_bucket,
            )
        redirects += 1

    # Edge case: no hospital in the entire 12-hospital set accepted in this draw.
    worst_eta = routes_by_id[full_order[-1]].eta_minutes
    return OutcomeResult(
        scenario_id=scenario_id,
        method=method,
        first_hospital_id=first_id,
        final_hospital_id=None,
        first_was_non_capable=not first_hidden.actually_capable,
        redirects=redirects,
        time_to_accepting_capable_min=round(worst_eta + redirects * redirect_penalty_min, 4),
        pre_alert_lead_time_min=round(first_eta, 4),
        resolved=False,
        first_freshness_bucket=first_hidden.visible_freshness_bucket,
    )

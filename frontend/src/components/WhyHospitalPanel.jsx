import React from "react";

function formatAge(ageMin) {
  if (ageMin === null || ageMin === undefined) return "No report";
  return `${Number(ageMin).toFixed(0)} min ago`;
}

export default function WhyHospitalPanel({ row, ranking, overviewRow }) {
  if (!row) return null;

  return (
    <div className="why-box">
      <h3>
        {row.hospital_code} · {row.hospital_short_name}
      </h3>

      {!row.is_eligible ? (
        <>
          <div className="banner banner-error" style={{ marginBottom: "0.5rem" }}>
            <strong>Excluded</strong>
            <ul style={{ margin: "0.3rem 0 0", paddingLeft: "1.1rem" }}>
              {(row.exclusion_reasons || []).map((reason, idx) => (
                <li key={idx}>{reason}</li>
              ))}
            </ul>
          </div>
          {row.eta_minutes != null && (
            <div className="kv-grid">
              <span className="kv-label">Road ETA</span>
              <span className="mono">{Number(row.eta_minutes).toFixed(1)} min (static)</span>
            </div>
          )}
        </>
      ) : (
        <>
          <div className="kv-grid">
            <span className="kv-label">Position</span>
            <span>
              Rank #{row.rank}
              {row.plan_role ? ` (${row.plan_role})` : ""}
            </span>

            <span className="kv-label">Road ETA</span>
            <span className="mono">
              {Number(row.eta_minutes).toFixed(1)} min (static)
            </span>

            <span className="kv-label">Expected time</span>
            <span className="mono">
              <strong>{Number(row.expected_time_min).toFixed(1)} min</strong>
            </span>

            <span className="kv-label">Readiness</span>
            <span>
              {row.freshness_state} · {formatAge(row.report_age_minutes)}
              {overviewRow?.latest_readiness
                ? ` · ${overviewRow.latest_readiness.updated_by} (${new Date(
                    overviewRow.latest_readiness.reported_at
                  ).toLocaleTimeString()})`
                : ""}
            </span>

            <span className="kv-label">Capabilities</span>
            <span className="mono">
              {(row.matched_capabilities || []).join(", ") || "—"}
            </span>
          </div>

          {overviewRow?.open_flags?.length > 0 && (
            <div className="banner banner-warn" style={{ marginBottom: "0.45rem" }}>
              <strong>Feedback flag:</strong>{" "}
              {overviewRow.open_flags.map((f) => f.reason).join(" | ")}
            </div>
          )}

          {overviewRow?.advisory_soft_hold && (
            <div className="banner banner-info" style={{ marginBottom: "0.45rem" }}>
              <strong>ADVISORY / SIMULATED:</strong>{" "}
              {overviewRow.advisory_soft_hold.concurrent_active_cases} other
              active case(s) at this hospital. Does not block capacity or change
              eligibility.
            </div>
          )}

          {row.warnings && row.warnings.length > 0 && (
            <div className="banner banner-warn" style={{ marginBottom: "0.45rem" }}>
              <strong>Note:</strong> {row.warnings.join(", ")}
            </div>
          )}

          {row.plan_role === "Plan B" && ranking?.plan_b_corridor_note && (
            <div className="banner banner-info" style={{ marginBottom: "0.45rem" }}>
              {ranking.plan_b_corridor_note.preferred_different_corridor
                ? `${row.hospital_short_name} is on a different route corridor.`
                : `No alternate corridor within time limit. Using ${row.hospital_short_name}.`}
            </div>
          )}

          <details className="details-block">
            <summary>Calculation details</summary>
            <div className="kv-grid" style={{ marginTop: "0.4rem" }}>
              <span className="kv-label">Formula</span>
              <span className="mono">
                {Number(row.eta_minutes).toFixed(1)} + (1 −{" "}
                {Number(row.p_acceptance).toFixed(2)}) ×{" "}
                {Number(row.penalty_min).toFixed(1)} ={" "}
                {Number(row.expected_time_min).toFixed(1)} min
              </span>

              <span className="kv-label">Weight (w)</span>
              <span className="mono">{Number(row.freshness_weight).toFixed(2)}</span>

              <span className="kv-label">p_reported</span>
              <span className="mono">
                {Number(row.p_reported).toFixed(2)} (lowest:{" "}
                {row.limiting_resource || "—"})
              </span>

              <span className="kv-label">Components</span>
              <span className="mono">
                {Object.entries(row.p_reported_components || {})
                  .map(([k, v]) => `${k}=${Number(v).toFixed(2)}`)
                  .join(", ")}
              </span>

              <span className="kv-label">p_prior (SIM)</span>
              <span className="mono">
                {Number(row.p_prior).toFixed(2)} ({row.prior_successes}/
                {row.prior_trials})
              </span>

              <span className="kv-label">Acceptance (p)</span>
              <span className="mono">{Number(row.p_acceptance).toFixed(2)}</span>
            </div>
            {row.plan_role === "Plan B" && ranking?.plan_b_corridor_note && (
              <div className="helper-text" style={{ marginBottom: 0 }}>
                Corridor: {ranking.plan_b_corridor_note.reason}
              </div>
            )}
          </details>
        </>
      )}

      <p className="helper-text" style={{ marginBottom: 0, marginTop: "0.45rem" }}>
        <strong>SIMULATED:</strong> Readiness, capabilities, and acceptance
        history are demo data. Scores are estimates, not clinical guidance.
      </p>
    </div>
  );
}

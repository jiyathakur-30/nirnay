import React from "react";
import FallbackPromptCard from "./FallbackPromptCard.jsx";
import PlanAConfirmCard from "./PlanAConfirmCard.jsx";
import WhyHospitalPanel from "./WhyHospitalPanel.jsx";

function freshnessPillClass(state) {
  if (state === "LIVE") return "pill pill-live";
  if (state === "STALE") return "pill pill-stale";
  return "pill pill-unverified";
}

function fmtAge(ageMin) {
  if (ageMin === null || ageMin === undefined) return "no report";
  return `${Number(ageMin).toFixed(0)}m`;
}

function displayName(shortName) {
  return String(shortName || "").replace(/\s+Hospital$/i, "").trim();
}

function formatPlanSummary(ranking) {
  const a = ranking?.plan_a;
  const b = ranking?.plan_b;
  if (!a) return null;
  const aName = displayName(a.hospital_short_name);
  const aTime = Number(a.expected_time_min).toFixed(1);
  if (!b) {
    return `${aName} is the only eligible hospital at ${aTime} min.`;
  }
  const bName = displayName(b.hospital_short_name);
  const bTime = Number(b.expected_time_min).toFixed(1);
  const note = ranking?.plan_b_corridor_note;
  if (note && note.enabled && note.preferred_different_corridor) {
    return `${aName} is first at ${aTime} min. ${bName} is next at ${bTime} min, on a different route corridor.`;
  }
  if (note && note.enabled && !note.preferred_different_corridor) {
    return `${aName} is first at ${aTime} min. ${bName} is next at ${bTime} min. No alternate corridor within time limit.`;
  }
  return `${aName} is first at ${aTime} min. ${bName} is next at ${bTime} min.`;
}

export default function RankingPanel({
  activeCase,
  ranking,
  rankingLoading,
  rankingError,
  routingUnavailable,
  selectedHospitalCode,
  onSelectHospital,
  onRefreshRanking,
  hasActiveCase,
  preAlert,
  previousPreAlerts,
  fallbackProposal,
  onDecideFallback,
  fallbackLoading,
  fallbackError,
  onConfirmPlanA,
  confirmLoading,
  confirmError,
  ambulance,
  onAdvanceAmbulance,
  advancingAmbulance,
  autoMove,
  onToggleAutoMove,
  crewEvents = [],
  onSendMaterialUpdate,
  updateLoading,
  updateMessage,
  updateError,
  readinessOverview = {},
}) {
  const allRows = ranking
    ? [...(ranking.eligible || []), ...(ranking.excluded || [])]
    : [];
  const selectedRow =
    allRows.find((r) => r.hospital_code === selectedHospitalCode) ||
    ranking?.plan_a ||
    null;

  const planSummary = formatPlanSummary(ranking);

  return (
    <aside className="panel">
      <div className="panel-header">
        <h2>Hospitals</h2>
        <div style={{ display: "flex", gap: "0.4rem", alignItems: "center" }}>
          <span className="pill pill-simulated">SIMULATED</span>
          {hasActiveCase && (
            <button
              type="button"
              className="btn btn-ghost"
              onClick={onRefreshRanking}
              disabled={rankingLoading}
            >
              Refresh
            </button>
          )}
        </div>
      </div>

      {rankingLoading && (
        <div className="banner banner-info">Checking road times and options...</div>
      )}

      {routingUnavailable && (
        <div className="banner banner-error">
          <strong>Routing unavailable.</strong> Cannot estimate road times right
          now. No fallback distances used.
        </div>
      )}

      {!routingUnavailable && rankingError && (
        <div className="banner banner-error">{rankingError}</div>
      )}

      {!ranking && !rankingLoading && !rankingError && (
        <div className="banner">
          Enter emergency details to find suitable hospitals.
        </div>
      )}

      {ranking && !ranking.plan_a && (
        <div className="banner banner-warn">
          <strong>No suitable hospital found.</strong> Review excluded entries
          and decide manually.
        </div>
      )}

      {ranking && ranking.plan_a && (
        <>
          <div className="plan-grid">
            <div
              className={`plan-card plan-a ${
                selectedRow?.hospital_code === ranking.plan_a.hospital_code
                  ? "selected"
                  : ""
              }`}
              onClick={() => onSelectHospital(ranking.plan_a.hospital_code)}
            >
              <div className="plan-card-title">
                <span className="pill pill-plan-a">Plan A</span>
                <span className={freshnessPillClass(ranking.plan_a.freshness_state)}>
                  {ranking.plan_a.freshness_state}
                </span>
              </div>
              <div className="plan-card-name">
                {ranking.plan_a.hospital_code} · {ranking.plan_a.hospital_short_name}
              </div>
              <div className="plan-metric mono">
                {Number(ranking.plan_a.expected_time_min).toFixed(1)} min
              </div>
              <div className="plan-sub mono">
                ETA {Number(ranking.plan_a.eta_minutes).toFixed(1)}m · p{" "}
                {Number(ranking.plan_a.p_acceptance).toFixed(2)}
              </div>
            </div>

            {ranking.plan_b ? (
              <div
                className={`plan-card plan-b ${
                  selectedRow?.hospital_code === ranking.plan_b.hospital_code
                    ? "selected"
                    : ""
                }`}
                onClick={() => onSelectHospital(ranking.plan_b.hospital_code)}
              >
                <div className="plan-card-title">
                  <span className="pill pill-plan-b">Plan B</span>
                  <span className={freshnessPillClass(ranking.plan_b.freshness_state)}>
                    {ranking.plan_b.freshness_state}
                  </span>
                </div>
                <div className="plan-card-name">
                  {ranking.plan_b.hospital_code} · {ranking.plan_b.hospital_short_name}
                </div>
                <div className="plan-metric mono">
                  {Number(ranking.plan_b.expected_time_min).toFixed(1)} min
                </div>
                <div className="plan-sub mono">
                  ETA {Number(ranking.plan_b.eta_minutes).toFixed(1)}m · p{" "}
                  {Number(ranking.plan_b.p_acceptance).toFixed(2)}
                </div>
              </div>
            ) : (
              <div className="plan-card">
                <div className="plan-card-title">
                  <span className="pill">Plan B</span>
                </div>
                <div className="plan-sub">No backup available.</div>
              </div>
            )}
          </div>

          {planSummary && <p className="summary-line">{planSummary}</p>}

          <PlanAConfirmCard
            activeCase={activeCase}
            ranking={ranking}
            preAlert={preAlert}
            previousPreAlerts={previousPreAlerts}
            onConfirmPlanA={onConfirmPlanA}
            confirmLoading={confirmLoading}
            confirmError={confirmError}
          />

          <FallbackPromptCard
            activeCase={activeCase}
            proposal={fallbackProposal}
            onDecideFallback={onDecideFallback}
            fallbackLoading={fallbackLoading}
            fallbackError={fallbackError}
          />

          {ambulance && (ambulance.route_geometry || []).length >= 2 && (
            <div className="confirm-box" style={{ borderColor: "var(--border-strong)" }}>
              <div className="row-top" style={{ marginBottom: "0.3rem" }}>
                <strong style={{ fontSize: "12px" }}>
                  Ambulance · {ambulance.call_sign}
                </strong>
                <span className="pill pill-simulated">SIMULATED</span>
              </div>
              <div className="helper-text" style={{ marginTop: 0 }}>
                {ambulance.status} ·{" "}
                <strong>{Number(ambulance.route_progress_pct || 0).toFixed(0)}%</strong>{" "}
                along OSRM route
                {ambulance.route_destination_code
                  ? ` → ${ambulance.route_destination_code}`
                  : ""}
                . Not live GPS.
              </div>
              <div className="inbox-actions">
                <button
                  type="button"
                  className="btn btn-ghost"
                  disabled={
                    advancingAmbulance || ambulance.status === "ARRIVED_SIMULATED"
                  }
                  onClick={onAdvanceAmbulance}
                >
                  {advancingAmbulance ? "Moving..." : "Advance Route"}
                </button>
                <button
                  type="button"
                  className="btn btn-ghost"
                  disabled={ambulance.status === "ARRIVED_SIMULATED"}
                  onClick={onToggleAutoMove}
                >
                  {autoMove ? "Pause Demo Move" : "Auto-Advance"}
                </button>
                {activeCase?.selected_hospital_code && (
                  <button
                    type="button"
                    className="btn btn-ghost"
                    disabled={updateLoading}
                    onClick={onSendMaterialUpdate}
                  >
                    {updateLoading
                      ? "Sending..."
                      : `Update ${activeCase.selected_hospital_code}`}
                  </button>
                )}
              </div>
              {updateMessage && (
                <div className="helper-text" style={{ color: "var(--live)", marginBottom: 0 }}>
                  {updateMessage}
                </div>
              )}
              {updateError && (
                <div className="helper-text" style={{ color: "#e6aaaa", marginBottom: 0 }}>
                  {updateError}
                </div>
              )}
            </div>
          )}

          {crewEvents.length > 0 && (
            <div className="confirm-box" style={{ borderColor: "rgba(196, 98, 98, 0.5)" }}>
              <div className="row-top" style={{ marginBottom: "0.3rem" }}>
                <strong style={{ fontSize: "12px", color: "#e6aaaa" }}>
                  Crew Event · {crewEvents[0].event_type}
                </strong>
                <span className="pill pill-simulated">Crew Input</span>
              </div>
              <div className="helper-text" style={{ marginTop: 0 }}>
                Bleeding: {crewEvents[0].bleeding_control} · Tourniquet:{" "}
                {crewEvents[0].tourniquet} · BP:{" "}
                {crewEvents[0].vitals?.systolic_bp ?? "Unknown"} · HR:{" "}
                {crewEvents[0].vitals?.hr ?? "Unknown"} · SpO₂:{" "}
                {crewEvents[0].vitals?.spo2 ?? "Unknown"} · AVPU:{" "}
                {crewEvents[0].vitals?.avpu ?? "Unknown"}
              </div>
              {crewEvents[0].change_summary?.added_capabilities?.length > 0 && (
                <div className="helper-text" style={{ margin: 0 }}>
                  Added requirement:{" "}
                  <span className="mono">
                    {crewEvents[0].change_summary.added_capabilities.join(", ")}
                  </span>
                </div>
              )}
            </div>
          )}
        </>
      )}

      {ranking && ranking.eligible?.length > 0 && (
        <>
          <div className="section-subhead">
            Eligible ({ranking.eligible.length})
          </div>
          <div className="candidate-list">
            {ranking.eligible.map((row) => {
              const isSel = selectedRow?.hospital_code === row.hospital_code;
              const ov = readinessOverview[row.hospital_code];
              return (
                <div
                  key={row.hospital_code}
                  className={`candidate-row ${isSel ? "selected" : ""}`}
                  onClick={() => onSelectHospital(row.hospital_code)}
                >
                  <div className="row-top">
                    <span className="row-name">
                      #{row.rank} {row.hospital_code} · {row.hospital_short_name}
                    </span>
                    <div style={{ display: "flex", gap: "0.3rem", flexWrap: "wrap", justifyContent: "flex-end" }}>
                      {row.plan_role === "Plan A" && (
                        <span className="pill pill-plan-a">A</span>
                      )}
                      {row.plan_role === "Plan B" && (
                        <span className="pill pill-plan-b">B</span>
                      )}
                      <span className={freshnessPillClass(row.freshness_state)}>
                        {row.freshness_state} ({fmtAge(row.report_age_minutes)})
                      </span>
                    </div>
                  </div>
                  {(ov?.open_flags?.length > 0 || ov?.advisory_soft_hold) && (
                    <div style={{ display: "flex", gap: "0.3rem", flexWrap: "wrap", marginBottom: "0.2rem" }}>
                      {ov?.open_flags?.map((f) => (
                        <span
                          key={f.id}
                          className={
                            f.flag_type === "REVIEW_CAPABILITY_PROFILE"
                              ? "pill pill-excluded"
                              : "pill pill-stale"
                          }
                        >
                          {f.flag_type === "REVIEW_CAPABILITY_PROFILE"
                            ? "Review Profile"
                            : "Verify Capacity"}
                        </span>
                      ))}
                      {ov?.advisory_soft_hold && (
                        <span className="pill pill-simulated">
                          {ov.advisory_soft_hold.concurrent_active_cases} concurrent · Advisory
                        </span>
                      )}
                    </div>
                  )}
                  <div className="row-metrics mono">
                    <div>
                      ETA<strong>{Number(row.eta_minutes).toFixed(1)}m</strong>
                    </div>
                    <div>
                      p_rep<strong>{Number(row.p_reported).toFixed(2)}</strong>
                    </div>
                    <div>
                      p_prior<strong>{Number(row.p_prior).toFixed(2)}</strong>
                    </div>
                    <div>
                      E[T] / p
                      <strong>
                        {Number(row.expected_time_min).toFixed(1)}m /{" "}
                        {Number(row.p_acceptance).toFixed(2)}
                      </strong>
                    </div>
                  </div>
                </div>
              );
            })}
          </div>
        </>
      )}

      {ranking && ranking.excluded?.length > 0 && (
        <>
          <div className="section-subhead" style={{ color: "var(--danger)" }}>
            Excluded ({ranking.excluded.length})
          </div>
          <div className="candidate-list">
            {ranking.excluded.map((row) => {
              const isSel = selectedRow?.hospital_code === row.hospital_code;
              return (
                <div
                  key={row.hospital_code}
                  className={`candidate-row excluded ${isSel ? "selected" : ""}`}
                  onClick={() => onSelectHospital(row.hospital_code)}
                >
                  <div className="row-top">
                    <span className="row-name">
                      {row.hospital_code} · {row.hospital_short_name}
                    </span>
                    <span className="pill pill-excluded">Excluded</span>
                  </div>
                  <div style={{ fontSize: "11.5px", color: "#e5b5b5" }}>
                    {(row.exclusion_reasons || []).join(" · ")}
                  </div>
                </div>
              );
            })}
          </div>
        </>
      )}

      {selectedRow && (
        <WhyHospitalPanel
          row={selectedRow}
          ranking={ranking}
          overviewRow={readinessOverview[selectedRow.hospital_code] || null}
        />
      )}

      {ranking && (
        <div className="disclaimer-box">
          Static road estimates (no live traffic). Readiness, capabilities, and
          scores are <strong>SIMULATED</strong> estimates — not clinical
          advice. Config: <span className="mono">{ranking.config_version}</span>
        </div>
      )}
    </aside>
  );
}

import React, { useCallback, useEffect, useState } from "react";
import { fetchCaseCrewEvents, fetchCrewActiveCase, submitCrewEvent } from "../api.js";

function makeIdempotencyKey(prefix) {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

export default function CrewView({ user, onLogout, onUnauthorized }) {
  const [ambulance, setAmbulance] = useState(null);
  const [activeCase, setActiveCase] = useState(null);
  const [events, setEvents] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [submitting, setSubmitting] = useState(false);

  // Explicit crew-selected inputs (missing values remain Unknown; never fabricated)
  const [systolicBp, setSystolicBp] = useState("");
  const [heartRate, setHeartRate] = useState("");
  const [spo2, setSpo2] = useState("");
  const [avpu, setAvpu] = useState("Unknown");
  const [bleedingControl, setBleedingControl] = useState("Unknown");
  const [tourniquet, setTourniquet] = useState("Unknown");
  const [suggestion, setSuggestion] = useState("");

  const loadAssigned = useCallback(async () => {
    try {
      const data = await fetchCrewActiveCase(onUnauthorized);
      setAmbulance(data.ambulance || null);
      setActiveCase(data.case || null);
      if (data.case?.case_id) {
        const list = await fetchCaseCrewEvents(data.case.case_id, onUnauthorized);
        setEvents(list || []);
      } else {
        setEvents([]);
      }
      setError("");
    } catch (err) {
      if (err.status !== 401) {
        setError(err.message);
      }
    } finally {
      setLoading(false);
    }
  }, [onUnauthorized]);

  // Load assigned case on mount (no routine automatic vitals polling).
  useEffect(() => {
    loadAssigned();
  }, [loadAssigned]);

  const buildVitals = () => {
    const v = {};
    if (systolicBp !== "") v.systolic_bp = Number(systolicBp);
    if (heartRate !== "") v.hr = Number(heartRate);
    if (spo2 !== "") v.spo2 = Number(spo2);
    if (avpu !== "Unknown") v.avpu = avpu;
    return v;
  };

  const handleSubmitEvent = async (eventType) => {
    if (!activeCase?.case_id) return;
    setSubmitting(true);
    setError("");
    setNotice("");
    try {
      const res = await submitCrewEvent(
        activeCase.case_id,
        {
          event_type: eventType,
          vitals: buildVitals(),
          bleeding_control: bleedingControl,
          tourniquet,
          crew_suggestion: suggestion.trim(),
        },
        makeIdempotencyKey(`crew-${eventType.toLowerCase()}`),
        onUnauthorized
      );
      if (eventType === "HEAVY_BLEEDING") {
        setNotice(
          res.change_summary?.switch_action === "PROMPT_IMMEDIATE_SWITCH"
            ? "Heavy bleeding reported. Current destination is ineligible; dispatcher prompted."
            : res.change_summary?.switch_action === "SUGGEST_SWITCH"
            ? "Heavy bleeding reported. Better option found; awaiting dispatcher approval."
            : "Heavy bleeding reported. Current destination remains eligible."
        );
      } else {
        setNotice("Clinical diversion note recorded for dispatcher review.");
      }
      setSuggestion("");
      await loadAssigned();
    } catch (err) {
      if (err.status !== 401) {
        setError(err.message);
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="topbar-left">
          <span className="topbar-title">NIRNAY</span>
          <span className="topbar-sep">|</span>
          <span className="topbar-meta">
            Crew View · {ambulance?.call_sign || user.ambulance_call_sign || "Unassigned"}
          </span>
          <span className="pill pill-simulated">SIMULATED</span>
        </div>
        <div className="topbar-right">
          <button type="button" className="btn btn-ghost" onClick={loadAssigned}>
            Refresh
          </button>
          <span className="topbar-meta">
            <strong>{user.username}</strong> ({user.role})
          </span>
          <button type="button" className="btn btn-ghost" onClick={onLogout}>
            Sign Out
          </button>
        </div>
      </header>

      <main className="inbox-shell">
        <div className="inbox-container">
          <div className="banner banner-warn">
            <strong>Safety Notice:</strong> For attendant/crew use only when
            safe. <strong>The driver must not operate this screen while driving.</strong>
          </div>

          {error && <div className="banner banner-error">{error}</div>}
          {notice && <div className="banner banner-info">{notice}</div>}
          {loading && <div className="banner">Loading assigned case...</div>}

          {!loading && !activeCase && (
            <div className="banner">
              No active case assigned to{" "}
              {ambulance?.call_sign || user.ambulance_call_sign || "this crew"}.
            </div>
          )}

          {activeCase && (
            <>
              <div className="inbox-card" style={{ marginBottom: "0.9rem" }}>
                <div className="row-top" style={{ marginBottom: "0.35rem" }}>
                  <span className="mono" style={{ color: "var(--gold)", fontWeight: 600 }}>
                    {activeCase.case_id}
                  </span>
                  <span className="pill pill-live">{activeCase.status}</span>
                </div>
                <div className="kv-grid">
                  <span className="kv-label">Ambulance (SIM)</span>
                  <span className="mono">
                    {ambulance?.call_sign || activeCase.ambulance_call_sign || "—"} (
                    {ambulance?.status || "—"} ·{" "}
                    {ambulance?.route_progress_pct != null
                      ? `${Number(ambulance.route_progress_pct).toFixed(0)}%`
                      : "0%"}
                    )
                  </span>
                  <span className="kv-label">Destination</span>
                  <span>
                    {activeCase.selected_hospital_code || "Pending confirmation"}
                  </span>
                  <span className="kv-label">Case</span>
                  <span>
                    {activeCase.condition} · {activeCase.age_band} ·{" "}
                    {activeCase.severity}
                  </span>
                </div>
              </div>

              <div className="inbox-card" style={{ marginBottom: "0.9rem" }}>
                <div className="panel-header">
                  <h2>Report Heavy Bleeding</h2>
                  <span className="pill pill-simulated">Manual Event</span>
                </div>
                <p className="helper-text" style={{ marginTop: 0 }}>
                  Only submit when heavy bleeding is observed. Missing vitals
                  remain <strong>Unknown</strong>. No automatic detection is
                  used.
                </p>

                <div className="field-row">
                  <div className="field">
                    <label htmlFor="crew-bp">Systolic BP</label>
                    <input
                      id="crew-bp"
                      type="number"
                      placeholder="Unknown"
                      value={systolicBp}
                      onChange={(e) => setSystolicBp(e.target.value)}
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="crew-hr">Heart Rate</label>
                    <input
                      id="crew-hr"
                      type="number"
                      placeholder="Unknown"
                      value={heartRate}
                      onChange={(e) => setHeartRate(e.target.value)}
                    />
                  </div>
                </div>

                <div className="field-row">
                  <div className="field">
                    <label htmlFor="crew-spo2">SpO₂ (%)</label>
                    <input
                      id="crew-spo2"
                      type="number"
                      placeholder="Unknown"
                      value={spo2}
                      onChange={(e) => setSpo2(e.target.value)}
                    />
                  </div>
                  <div className="field">
                    <label htmlFor="crew-avpu">AVPU</label>
                    <select
                      id="crew-avpu"
                      value={avpu}
                      onChange={(e) => setAvpu(e.target.value)}
                    >
                      <option value="Unknown">Unknown</option>
                      <option value="A">Alert (A)</option>
                      <option value="V">Voice (V)</option>
                      <option value="P">Pain (P)</option>
                      <option value="U">Unresponsive (U)</option>
                    </select>
                  </div>
                </div>

                <div className="field-row">
                  <div className="field">
                    <label htmlFor="crew-bleed">Bleeding Control</label>
                    <select
                      id="crew-bleed"
                      value={bleedingControl}
                      onChange={(e) => setBleedingControl(e.target.value)}
                    >
                      <option value="Unknown">Unknown</option>
                      <option value="Controlled">Controlled</option>
                      <option value="Not Controlled">Not Controlled</option>
                    </select>
                  </div>
                  <div className="field">
                    <label htmlFor="crew-tourniquet">Tourniquet</label>
                    <select
                      id="crew-tourniquet"
                      value={tourniquet}
                      onChange={(e) => setTourniquet(e.target.value)}
                    >
                      <option value="Unknown">Unknown</option>
                      <option value="Yes">Yes</option>
                      <option value="No">No</option>
                    </select>
                  </div>
                </div>

                <div className="field">
                  <label htmlFor="crew-note">
                    Optional crew suggestion (no patient PII)
                  </label>
                  <input
                    id="crew-note"
                    type="text"
                    maxLength={240}
                    placeholder="e.g. Request ICU-capable trauma centre"
                    value={suggestion}
                    onChange={(e) => setSuggestion(e.target.value)}
                  />
                </div>

                <div className="inbox-actions">
                  <button
                    type="button"
                    className="btn btn-decline"
                    style={{
                      background: "var(--danger)",
                      color: "#0e1013",
                      borderColor: "var(--danger)",
                    }}
                    disabled={submitting}
                    onClick={() => handleSubmitEvent("HEAVY_BLEEDING")}
                  >
                    {submitting ? "Submitting..." : "Submit Heavy Bleeding Event"}
                  </button>
                  <button
                    type="button"
                    className="btn btn-ghost"
                    disabled={submitting}
                    onClick={() => handleSubmitEvent("CLINICAL_DIVERSION")}
                  >
                    Record Clinical Diversion
                  </button>
                </div>
                <p className="helper-text" style={{ marginBottom: 0, marginTop: "0.45rem" }}>
                  Clinical judgement is never blocked. Destination changes
                  require dispatcher approval unless crew diverts clinically.
                </p>
              </div>

              {events.length > 0 && (
                <div className="inbox-card">
                  <div className="panel-header">
                    <h2>Submitted Events ({events.length})</h2>
                  </div>
                  <div className="candidate-list">
                    {events.map((ev) => (
                      <div className="candidate-row" key={ev.id}>
                        <div className="row-top">
                          <span className="mono" style={{ fontWeight: 600 }}>
                            {ev.event_type}
                          </span>
                          <span className="helper-text" style={{ margin: 0 }}>
                            {new Date(ev.created_at).toLocaleTimeString()}
                          </span>
                        </div>
                        <div className="helper-text" style={{ margin: "0.2rem 0 0" }}>
                          Bleeding: {ev.bleeding_control} · Tourniquet:{" "}
                          {ev.tourniquet} · BP: {ev.vitals?.systolic_bp ?? "Unknown"} · HR:{" "}
                          {ev.vitals?.hr ?? "Unknown"} · SpO₂:{" "}
                          {ev.vitals?.spo2 ?? "Unknown"} · AVPU:{" "}
                          {ev.vitals?.avpu ?? "Unknown"}
                        </div>
                        {ev.crew_suggestion && (
                          <div style={{ fontSize: "11.5px", marginTop: "0.2rem" }}>
                            Note: {ev.crew_suggestion}
                          </div>
                        )}
                      </div>
                    ))}
                  </div>
                </div>
              )}
            </>
          )}
        </div>
      </main>
    </div>
  );
}

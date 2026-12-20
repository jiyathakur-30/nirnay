import React, { useState } from "react";

function makeCaseId() {
  const stamp = new Date().toISOString().replace(/\D/g, "").slice(2, 12);
  const rand = Math.random().toString(36).slice(2, 5).toUpperCase();
  return `CASE-${stamp}-${rand}`;
}

export default function CaseIntakeForm({
  pickup,
  onPickupChange,
  ambulances,
  onSubmitCase,
  submitting,
  activeCase,
  onResetCase,
  auditEvents,
}) {
  const [caseId, setCaseId] = useState(makeCaseId);
  const [condition, setCondition] = useState("trauma");
  const [ageBand, setAgeBand] = useState("18-39");
  const [severity, setSeverity] = useState("high");
  const [ambulanceCallSign, setAmbulanceCallSign] = useState(
    ambulances[0]?.call_sign || "AMB-01"
  );
  const [systolicBp, setSystolicBp] = useState("");
  const [heartRate, setHeartRate] = useState("");
  const [spo2, setSpo2] = useState("");
  const [avpu, setAvpu] = useState("Unknown");
  const [formError, setFormError] = useState("");

  const handleSubmit = async (e) => {
    e.preventDefault();
    setFormError("");

    const trimmedId = caseId.trim();
    const lat = Number(pickup.lat);
    const lon = Number(pickup.lon);

    if (!trimmedId) {
      setFormError("Enter a case ID.");
      return;
    }
    if (!Number.isFinite(lat) || lat < -90 || lat > 90) {
      setFormError("Latitude must be between -90 and 90.");
      return;
    }
    if (!Number.isFinite(lon) || lon < -180 || lon > 180) {
      setFormError("Longitude must be between -180 and 180.");
      return;
    }

    const vitals = {};
    if (systolicBp !== "") {
      const val = Number(systolicBp);
      if (!Number.isFinite(val) || val <= 0 || val > 300) {
        setFormError("Systolic BP must be between 1 and 300.");
        return;
      }
      vitals.systolic_bp = val;
    }
    if (heartRate !== "") {
      const val = Number(heartRate);
      if (!Number.isFinite(val) || val <= 0 || val > 260) {
        setFormError("Heart rate must be between 1 and 260.");
        return;
      }
      vitals.hr = val;
    }
    if (spo2 !== "") {
      const val = Number(spo2);
      if (!Number.isFinite(val) || val < 0 || val > 100) {
        setFormError("SpO2 must be between 0 and 100.");
        return;
      }
      vitals.spo2 = val;
    }
    if (avpu && avpu !== "Unknown") {
      vitals.avpu = avpu;
    }

    const payload = {
      case_id: trimmedId,
      pickup_lat: lat,
      pickup_lon: lon,
      condition,
      age_band: ageBand,
      severity,
      structured_vitals: vitals,
    };
    if (ambulanceCallSign) {
      payload.ambulance_call_sign = ambulanceCallSign;
    }

    const ok = await onSubmitCase(payload);
    if (ok) {
      setCaseId(makeCaseId());
    }
  };

  return (
    <aside className="panel">
      <div className="panel-header">
        <h2>New Case</h2>
        <span className="pill pill-simulated">Synthetic</span>
      </div>

      <p className="helper-text">
        Click the map or enter pickup coordinates. Do not enter patient names or
        IDs.
      </p>

      {formError && <div className="banner banner-error">{formError}</div>}

      <form onSubmit={handleSubmit}>
        <div className="field">
          <label htmlFor="case-id">Case ID</label>
          <input
            id="case-id"
            className="mono"
            type="text"
            value={caseId}
            onChange={(e) => setCaseId(e.target.value)}
            required
          />
        </div>

        <div className="field-row">
          <div className="field">
            <label htmlFor="pickup-lat">Pickup Lat</label>
            <input
              id="pickup-lat"
              className="mono"
              type="number"
              step="0.000001"
              value={pickup.lat}
              onChange={(e) => onPickupChange({ ...pickup, lat: e.target.value })}
              required
            />
          </div>
          <div className="field">
            <label htmlFor="pickup-lon">Pickup Lon</label>
            <input
              id="pickup-lon"
              className="mono"
              type="number"
              step="0.000001"
              value={pickup.lon}
              onChange={(e) => onPickupChange({ ...pickup, lon: e.target.value })}
              required
            />
          </div>
        </div>

        <div className="field-row">
          <div className="field">
            <label htmlFor="condition">Category</label>
            <select
              id="condition"
              value={condition}
              onChange={(e) => setCondition(e.target.value)}
            >
              <option value="trauma">Trauma</option>
            </select>
          </div>
          <div className="field">
            <label htmlFor="age-band">Age Band</label>
            <select
              id="age-band"
              value={ageBand}
              onChange={(e) => setAgeBand(e.target.value)}
            >
              <option value="0-17">0–17</option>
              <option value="18-39">18–39</option>
              <option value="40-59">40–59</option>
              <option value="60+">60+</option>
            </select>
          </div>
        </div>

        <div className="field-row">
          <div className="field">
            <label htmlFor="severity">Severity</label>
            <select
              id="severity"
              value={severity}
              onChange={(e) => setSeverity(e.target.value)}
            >
              <option value="critical">Critical</option>
              <option value="high">High</option>
              <option value="moderate">Moderate</option>
            </select>
          </div>
          <div className="field">
            <label htmlFor="ambulance">Ambulance (SIM)</label>
            <select
              id="ambulance"
              value={ambulanceCallSign}
              onChange={(e) => setAmbulanceCallSign(e.target.value)}
            >
              {ambulances.length > 0 ? (
                ambulances.map((amb) => (
                  <option key={amb.call_sign} value={amb.call_sign}>
                    {amb.call_sign} ({amb.status})
                  </option>
                ))
              ) : (
                <option value="AMB-01">AMB-01</option>
              )}
            </select>
          </div>
        </div>

        <div className="section-subhead">Vitals (leave blank if unknown)</div>
        <div className="field-row">
          <div className="field">
            <label htmlFor="vital-bp">Systolic BP</label>
            <input
              id="vital-bp"
              type="number"
              placeholder="Unknown"
              value={systolicBp}
              onChange={(e) => setSystolicBp(e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="vital-hr">Heart Rate</label>
            <input
              id="vital-hr"
              type="number"
              placeholder="Unknown"
              value={heartRate}
              onChange={(e) => setHeartRate(e.target.value)}
            />
          </div>
        </div>
        <div className="field-row">
          <div className="field">
            <label htmlFor="vital-spo2">SpO₂ (%)</label>
            <input
              id="vital-spo2"
              type="number"
              placeholder="Unknown"
              value={spo2}
              onChange={(e) => setSpo2(e.target.value)}
            />
          </div>
          <div className="field">
            <label htmlFor="vital-avpu">AVPU</label>
            <select
              id="vital-avpu"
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

        <button className="btn btn-primary" type="submit" disabled={submitting}>
          {submitting ? "Finding hospitals..." : "Find Hospitals"}
        </button>
      </form>

      {activeCase && (
        <div className="case-summary-bar">
          <div className="row-top">
            <span className="mono" style={{ color: "var(--gold)", fontWeight: 600 }}>
              {activeCase.case_id}
            </span>
            <button type="button" className="btn btn-ghost" onClick={onResetCase}>
              Clear
            </button>
          </div>
          <div>
            {activeCase.status} · {activeCase.condition} · {activeCase.age_band}
          </div>
          {auditEvents && auditEvents.length > 0 && (
            <>
              <div className="section-subhead" style={{ marginTop: "0.65rem" }}>
                Activity Log
              </div>
              <div className="audit-mini">
                {auditEvents.map((evt) => (
                  <div className="audit-entry" key={evt.id}>
                    <span className="mono">{evt.event_type}</span>
                    <span>{new Date(evt.timestamp).toLocaleTimeString()}</span>
                  </div>
                ))}
              </div>
            </>
          )}
        </div>
      )}
    </aside>
  );
}

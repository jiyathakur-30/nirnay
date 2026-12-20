import React, { useEffect, useState } from "react";

function useRemainingSeconds(timeoutAt, isPending) {
  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => {
    if (!isPending || !timeoutAt) return undefined;
    const id = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(id);
  }, [timeoutAt, isPending]);

  if (!isPending || !timeoutAt) return null;
  const diff = Math.ceil((new Date(timeoutAt).getTime() - nowMs) / 1000);
  return Math.max(0, diff);
}

function statusMeta(state) {
  if (state === "ACCEPTED") {
    return { label: "Accepted", pill: "pill pill-live", banner: "banner banner-info" };
  }
  if (state === "DECLINED_CAPACITY") {
    return {
      label: "Declined — Capacity",
      pill: "pill pill-excluded",
      banner: "banner banner-error",
    };
  }
  if (state === "DECLINED_CAPABILITY") {
    return {
      label: "Declined — Capability",
      pill: "pill pill-excluded",
      banner: "banner banner-error",
    };
  }
  if (state === "NO_REPLY") {
    return {
      label: "No Reply — Timed Out",
      pill: "pill pill-unverified",
      banner: "banner banner-warn",
    };
  }
  return { label: "Awaiting Reply", pill: "pill pill-stale", banner: "banner" };
}

export default function PlanAConfirmCard({
  activeCase,
  ranking,
  preAlert,
  previousPreAlerts = [],
  onConfirmPlanA,
  confirmLoading,
  confirmError,
}) {
  const [ackUnverified, setAckUnverified] = useState(false);

  const planA = ranking?.plan_a;
  const isUnverified = planA?.freshness_state === "UNVERIFIED";
  const isPending = preAlert?.response_state === "PENDING";
  const remainingSec = useRemainingSeconds(preAlert?.timeout_at, isPending);

  useEffect(() => {
    setAckUnverified(false);
  }, [activeCase?.case_id, planA?.hospital_code]);

  if (!activeCase || (!planA && !preAlert)) return null;

  if (preAlert) {
    const meta = statusMeta(preAlert.response_state);
    const activeDest = activeCase.selected_hospital_code || preAlert.hospital_code;
    return (
      <div className="confirm-box">
        <div className="row-top" style={{ marginBottom: "0.35rem" }}>
          <strong style={{ fontSize: "12px", color: "var(--gold)" }}>
            Active Destination · {activeDest} ({preAlert.plan_role})
          </strong>
          <span className={meta.pill}>{meta.label}</span>
        </div>

        <div className={meta.banner} style={{ marginBottom: "0.45rem" }}>
          {preAlert.response_state === "PENDING" && (
            <>
              Pre-alert sent to <strong>{preAlert.hospital_short_name}</strong>.{" "}
              {remainingSec !== null ? (
                <span className="mono">{remainingSec}s remaining</span>
              ) : null}
              .
            </>
          )}
          {preAlert.response_state === "ACCEPTED" && (
            <>
              <strong>{preAlert.hospital_short_name}</strong> accepted the
              pre-alert.
            </>
          )}
          {preAlert.response_state === "DECLINED_CAPACITY" && (
            <>
              <strong>{preAlert.hospital_short_name}</strong> declined for
              capacity. Destination unchanged until dispatcher approves a
              change.
            </>
          )}
          {preAlert.response_state === "DECLINED_CAPABILITY" && (
            <>
              <strong>{preAlert.hospital_short_name}</strong> declined for
              capability. Destination unchanged until dispatcher approves a
              change.
            </>
          )}
          {preAlert.response_state === "NO_REPLY" && (
            <>
              No reply from <strong>{preAlert.hospital_short_name}</strong>{" "}
              before the {preAlert.timeout_seconds}s timeout. Not recorded as a
              capacity decline. Destination unchanged.
            </>
          )}
          {preAlert.response_note && (
            <div style={{ marginTop: "0.25rem", fontSize: "11px" }}>
              Note: {preAlert.response_note}
            </div>
          )}
        </div>

        <div className="helper-text" style={{ margin: 0 }}>
          Ambulance not held waiting. No automatic switching.
        </div>

        <details className="details-block">
          <summary>Sent payload (no PII)</summary>
          <div className="kv-grid" style={{ marginTop: "0.35rem" }}>
            <span className="kv-label">Case</span>
            <span className="mono">{preAlert.payload?.case_id}</span>
            <span className="kv-label">Condition</span>
            <span>
              {preAlert.payload?.condition} · {preAlert.payload?.severity}
            </span>
            <span className="kv-label">Age band</span>
            <span>{preAlert.payload?.age_band}</span>
            <span className="kv-label">Ambulance</span>
            <span className="mono">{preAlert.payload?.ambulance_ref || "—"}</span>
            <span className="kv-label">ETA</span>
            <span className="mono">
              {preAlert.payload?.eta_minutes != null
                ? `${Number(preAlert.payload.eta_minutes).toFixed(1)} min (static)`
                : "—"}
            </span>
            <span className="kv-label">Required</span>
            <span className="mono">
              {(preAlert.payload?.required_capabilities || []).join(", ")}
            </span>
            <span className="kv-label">Vitals</span>
            <span className="mono">
              {Object.keys(preAlert.payload?.structured_vitals || {}).length > 0
                ? Object.entries(preAlert.payload.structured_vitals)
                    .map(([k, v]) => `${k}=${v}`)
                    .join(", ")
                : "Unknown"}
            </span>
          </div>
        </details>

        {previousPreAlerts.length > 0 && (
          <details className="details-block">
            <summary>Previous alerts ({previousPreAlerts.length})</summary>
            <div className="audit-mini" style={{ marginTop: "0.35rem" }}>
              {previousPreAlerts.map((prev) => (
                <div className="audit-entry" key={prev.id}>
                  <span className="mono">
                    {prev.plan_role} · {prev.hospital_code} ·{" "}
                    {prev.response_state}
                  </span>
                  <span>Superseded</span>
                </div>
              ))}
            </div>
          </details>
        )}
      </div>
    );
  }

  return (
    <div className="confirm-box">
      <div className="row-top" style={{ marginBottom: "0.35rem" }}>
        <strong style={{ fontSize: "12px", color: "var(--gold)" }}>
          Confirm Plan A
        </strong>
        <span className="pill pill-simulated">SIMULATED</span>
      </div>

      <div className="kv-grid" style={{ marginBottom: "0.5rem" }}>
        <span className="kv-label">Hospital</span>
        <span>
          <strong>
            {planA.hospital_code} · {planA.hospital_short_name}
          </strong>
        </span>
        <span className="kv-label">Case</span>
        <span className="mono">
          {activeCase.case_id} · {activeCase.condition} · {activeCase.age_band}
        </span>
        <span className="kv-label">ETA</span>
        <span className="mono">
          {Number(planA.eta_minutes).toFixed(1)} min static · {activeCase.severity}
        </span>
        <span className="kv-label">Readiness</span>
        <span>{planA.freshness_state}</span>
      </div>

      <p className="helper-text" style={{ marginTop: 0 }}>
        Sends minimum case details only (no patient name, phone, or Aadhaar).
        Demo reply timeout: 60s. Ambulance continues without waiting.
      </p>

      {isUnverified && (
        <label className="ack-row">
          <input
            type="checkbox"
            checked={ackUnverified}
            onChange={(e) => setAckUnverified(e.target.checked)}
          />
          <span>I acknowledge Plan A readiness is UNVERIFIED.</span>
        </label>
      )}

      {confirmError && (
        <div className="banner banner-error" style={{ marginBottom: "0.45rem" }}>
          {confirmError}
        </div>
      )}

      <button
        type="button"
        className="btn btn-primary"
        disabled={confirmLoading || (isUnverified && !ackUnverified)}
        onClick={() => onConfirmPlanA(ackUnverified)}
      >
        {confirmLoading
          ? "Sending pre-alert..."
          : `Confirm Plan A (${planA.hospital_code})`}
      </button>
    </div>
  );
}

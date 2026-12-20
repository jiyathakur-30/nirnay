import React, { useEffect, useState } from "react";

function triggerLabel(state) {
  if (state === "DECLINED_CAPACITY") {
    return { text: "Declined — Capacity", pill: "pill pill-excluded" };
  }
  if (state === "DECLINED_CAPABILITY") {
    return { text: "Declined — Capability", pill: "pill pill-excluded" };
  }
  if (state === "HEAVY_BLEEDING_INELIGIBLE") {
    return { text: "Heavy Bleeding — Ineligible", pill: "pill pill-excluded" };
  }
  if (state === "HEAVY_BLEEDING_IMPROVED") {
    return { text: "Heavy Bleeding — Faster Option", pill: "pill pill-stale" };
  }
  return { text: "No Reply — Timed Out", pill: "pill pill-unverified" };
}

export default function FallbackPromptCard({
  activeCase,
  proposal,
  onDecideFallback,
  fallbackLoading,
  fallbackError,
}) {
  const [reason, setReason] = useState("");
  const [ackUnverified, setAckUnverified] = useState(false);
  const [localError, setLocalError] = useState("");

  useEffect(() => {
    setReason("");
    setAckUnverified(false);
    setLocalError("");
  }, [proposal?.id]);

  if (!proposal) return null;

  const trig = triggerLabel(proposal.trigger_state);
  const isUnverified = proposal.proposed_freshness_state === "UNVERIFIED";
  const activeCode = activeCase?.selected_hospital_code || proposal.previous_hospital_code;

  if (proposal.status === "APPROVED") {
    return (
      <div className="confirm-box fallback-resolved">
        <div className="row-top" style={{ marginBottom: "0.25rem" }}>
          <strong style={{ fontSize: "12px", color: "var(--live)" }}>
            Fallback Approved · {proposal.proposed_hospital_code} Active
          </strong>
          <span className={trig.pill}>{trig.text}</span>
        </div>
        <div className="helper-text" style={{ margin: 0 }}>
          Switched from {proposal.previous_hospital_code} to{" "}
          <strong>{proposal.proposed_hospital_code}</strong>. Reason:{" "}
          {proposal.dispatcher_decision_reason || "—"}
        </div>
      </div>
    );
  }

  if (proposal.status === "REJECTED") {
    return (
      <div className="confirm-box fallback-resolved">
        <div className="row-top" style={{ marginBottom: "0.25rem" }}>
          <strong style={{ fontSize: "12px", color: "var(--text-secondary)" }}>
            Fallback Rejected
          </strong>
          <span className={trig.pill}>{trig.text}</span>
        </div>
        <div className="helper-text" style={{ margin: 0 }}>
          Kept current destination <strong>{activeCode}</strong>. Plan B (
          {proposal.proposed_hospital_code || "none"}) was not contacted.
          {proposal.dispatcher_decision_reason
            ? ` Reason: ${proposal.dispatcher_decision_reason}`
            : ""}
        </div>
      </div>
    );
  }

  if (proposal.status === "NO_ELIGIBLE_HOSPITAL") {
    return (
      <div className="confirm-box fallback-box">
        <div className="row-top" style={{ marginBottom: "0.3rem" }}>
          <strong style={{ fontSize: "12px", color: "var(--danger)" }}>
            No Backup Hospital Available
          </strong>
          <span className={trig.pill}>{trig.text}</span>
        </div>
        <p style={{ margin: 0, fontSize: "12px" }}>{proposal.reason}</p>
      </div>
    );
  }

  const handleApprove = () => {
    setLocalError("");
    if (!reason.trim()) {
      setLocalError("Enter a short reason before approving the destination change.");
      return;
    }
    onDecideFallback(proposal.id, {
      decision: "APPROVE",
      reason: reason.trim(),
      acknowledgeUnverified: ackUnverified,
    });
  };

  const handleReject = () => {
    setLocalError("");
    onDecideFallback(proposal.id, {
      decision: "REJECT",
      reason: reason.trim(),
      acknowledgeUnverified: false,
    });
  };

  return (
    <div className="confirm-box fallback-box">
      <div className="row-top" style={{ marginBottom: "0.35rem" }}>
        <strong style={{ fontSize: "12px", color: "var(--plan-b)" }}>
          Plan B Proposal
        </strong>
        <span className={trig.pill}>{trig.text}</span>
      </div>

      <p style={{ margin: "0 0 0.45rem", fontSize: "12px" }}>{proposal.reason}</p>

      <div className="kv-grid" style={{ marginBottom: "0.5rem" }}>
        <span className="kv-label">Active destination</span>
        <span className="mono">
          <strong>{activeCode}</strong> (unchanged until approved)
        </span>
        <span className="kv-label">Proposed hospital</span>
        <span className="mono" style={{ color: "var(--plan-b)" }}>
          <strong>
            {proposal.proposed_hospital_code} ·{" "}
            {proposal.proposed_hospital_short_name}
          </strong>
        </span>
        <span className="kv-label">Road ETA</span>
        <span className="mono">
          {proposal.proposed_eta_minutes != null
            ? `${Number(proposal.proposed_eta_minutes).toFixed(1)} min (static)`
            : "—"}
        </span>
        <span className="kv-label">Expected time</span>
        <span className="mono">
          <strong>
            {proposal.proposed_expected_time_min != null
              ? `${Number(proposal.proposed_expected_time_min).toFixed(1)} min`
              : "—"}
          </strong>{" "}
          ({proposal.proposed_freshness_state || "—"})
        </span>
      </div>

      <div className="field" style={{ marginBottom: "0.5rem" }}>
        <label htmlFor={`fb-reason-${proposal.id}`}>
          Decision reason (required to approve)
        </label>
        <input
          id={`fb-reason-${proposal.id}`}
          type="text"
          maxLength={240}
          placeholder="e.g. Plan A declined; approve Plan B"
          value={reason}
          onChange={(e) => setReason(e.target.value)}
        />
      </div>

      {isUnverified && (
        <label className="ack-row">
          <input
            type="checkbox"
            checked={ackUnverified}
            onChange={(e) => setAckUnverified(e.target.checked)}
          />
          <span>I acknowledge proposed hospital readiness is UNVERIFIED.</span>
        </label>
      )}

      {(localError || fallbackError) && (
        <div className="banner banner-error" style={{ marginBottom: "0.45rem" }}>
          {localError || fallbackError}
        </div>
      )}

      <div className="inbox-actions">
        <button
          type="button"
          className="btn btn-approve-fallback"
          disabled={fallbackLoading || (isUnverified && !ackUnverified)}
          onClick={handleApprove}
        >
          {fallbackLoading
            ? "Saving..."
            : `Approve & Alert ${proposal.proposed_hospital_code}`}
        </button>
        <button
          type="button"
          className="btn btn-ghost"
          disabled={fallbackLoading}
          onClick={handleReject}
        >
          Reject
        </button>
      </div>
      <div className="helper-text" style={{ marginTop: "0.4rem", marginBottom: 0 }}>
        Plan B is not contacted until approved. Ambulance is not held waiting.
      </div>
    </div>
  );
}

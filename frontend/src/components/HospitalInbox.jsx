import React, { useCallback, useEffect, useState } from "react";
import { fetchHospitalInbox, respondToPreAlert } from "../api.js";

const POLL_INTERVAL_MS = 2500;

function makeIdempotencyKey(prefix) {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

function CountdownBadge({ timeoutAt, state }) {
  const [nowMs, setNowMs] = useState(() => Date.now());
  useEffect(() => {
    if (state !== "PENDING") return undefined;
    const id = setInterval(() => setNowMs(Date.now()), 1000);
    return () => clearInterval(id);
  }, [state]);

  if (state === "ACCEPTED") return <span className="pill pill-live">Accepted</span>;
  if (state === "DECLINED_CAPACITY")
    return <span className="pill pill-excluded">Declined · Capacity</span>;
  if (state === "DECLINED_CAPABILITY")
    return <span className="pill pill-excluded">Declined · Capability</span>;
  if (state === "NO_REPLY")
    return <span className="pill pill-unverified">No Reply (Timed Out)</span>;

  const remaining = Math.max(
    0,
    Math.ceil((new Date(timeoutAt).getTime() - nowMs) / 1000)
  );
  return <span className="pill pill-stale mono">Pending · {remaining}s</span>;
}

export default function HospitalInbox({ user, onLogout, onUnauthorized }) {
  const [hospitalInfo, setHospitalInfo] = useState({
    hospital_code: user.hospital_code,
    hospital_name: "",
  });
  const [preAlerts, setPreAlerts] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [submittingId, setSubmittingId] = useState(null);
  const [notes, setNotes] = useState({});
  const [lastPollAt, setLastPollAt] = useState(null);

  const loadInbox = useCallback(async () => {
    try {
      const data = await fetchHospitalInbox(onUnauthorized);
      setHospitalInfo({
        hospital_code: data.hospital_code,
        hospital_name: data.hospital_name,
      });
      setPreAlerts(data.pre_alerts || []);
      setError("");
      setLastPollAt(new Date());
    } catch (err) {
      if (err.status !== 401) {
        setError(err.message);
      }
    } finally {
      setLoading(false);
    }
  }, [onUnauthorized]);

  useEffect(() => {
    loadInbox();
    const id = setInterval(loadInbox, POLL_INTERVAL_MS);
    return () => clearInterval(id);
  }, [loadInbox]);

  const handleRespond = async (alertId, action, reason = "") => {
    setSubmittingId(alertId);
    setError("");
    try {
      await respondToPreAlert(
        alertId,
        { action, reason, note: notes[alertId] || "" },
        makeIdempotencyKey(`resp-${alertId}`),
        onUnauthorized
      );
      await loadInbox();
    } catch (err) {
      if (err.status !== 401) {
        setError(err.message);
      }
      await loadInbox();
    } finally {
      setSubmittingId(null);
    }
  };

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="topbar-left">
          <span className="topbar-title">NIRNAY</span>
          <span className="topbar-sep">|</span>
          <span className="topbar-meta">
            Hospital Inbox · {hospitalInfo.hospital_code}
          </span>
          <span className="pill pill-simulated">SIMULATED</span>
        </div>
        <div className="topbar-right">
          <span className="topbar-meta">
            <span className="polling-dot" /> Auto-refresh 2.5s
            {lastPollAt ? ` · ${lastPollAt.toLocaleTimeString()}` : ""}
          </span>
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
          <div className="panel-header">
            <h2>
              {hospitalInfo.hospital_code} ·{" "}
              {hospitalInfo.hospital_name || "Assigned Hospital"} — Pre-Alerts
            </h2>
            <button type="button" className="btn btn-ghost" onClick={loadInbox}>
              Refresh
            </button>
          </div>

          <p className="helper-text" style={{ marginBottom: "0.9rem" }}>
            Showing only pre-alerts sent to your hospital. No patient names,
            phone numbers, or Aadhaar numbers are included. Unanswered requests
            automatically mark as <strong>No Reply</strong> after timeout.
          </p>

          {error && <div className="banner banner-error">{error}</div>}
          {loading && <div className="banner">Loading pre-alerts...</div>}

          {!loading && preAlerts.length === 0 && (
            <div className="banner">No pre-alerts received yet.</div>
          )}

          <div className="candidate-list" style={{ gap: "0.75rem" }}>
            {preAlerts.map((alert) => {
              const p = alert.payload || {};
              const isPending = alert.response_state === "PENDING";
              const busy = submittingId === alert.id;
              return (
                <div className="inbox-card" key={alert.id}>
                  <div className="row-top" style={{ marginBottom: "0.45rem" }}>
                    <span className="mono" style={{ color: "var(--gold)", fontWeight: 600 }}>
                      {alert.case_id} · Pre-Alert #{alert.id}
                    </span>
                    <CountdownBadge
                      timeoutAt={alert.timeout_at}
                      state={alert.response_state}
                    />
                  </div>

                  <div className="kv-grid" style={{ marginBottom: "0.6rem" }}>
                    <span className="kv-label">Condition</span>
                    <span>
                      {p.condition} · {p.severity}
                    </span>
                    <span className="kv-label">Age band</span>
                    <span>{p.age_band}</span>
                    <span className="kv-label">Ambulance</span>
                    <span className="mono">{p.ambulance_ref || "—"}</span>
                    <span className="kv-label">ETA (static)</span>
                    <span className="mono">
                      {p.eta_minutes != null
                        ? `${Number(p.eta_minutes).toFixed(1)} min`
                        : "—"}
                    </span>
                    <span className="kv-label">Required</span>
                    <span className="mono">
                      {(p.required_capabilities || []).join(", ")}
                    </span>
                    <span className="kv-label">Vitals</span>
                    <span className="mono">
                      {Object.keys(p.structured_vitals || {}).length > 0
                        ? Object.entries(p.structured_vitals)
                            .map(([k, v]) => `${k}=${v}`)
                            .join(", ")
                        : "Unknown"}
                    </span>
                  </div>

                  {isPending ? (
                    <>
                      <div className="field" style={{ marginBottom: "0.55rem" }}>
                        <label htmlFor={`note-${alert.id}`}>
                          Short operational note (optional, no patient PII)
                        </label>
                        <input
                          id={`note-${alert.id}`}
                          type="text"
                          maxLength={240}
                          placeholder="e.g. Bay 2 ready / ICU full"
                          value={notes[alert.id] || ""}
                          onChange={(e) =>
                            setNotes((prev) => ({
                              ...prev,
                              [alert.id]: e.target.value,
                            }))
                          }
                        />
                      </div>
                      <div className="inbox-actions">
                        <button
                          type="button"
                          className="btn btn-accept"
                          disabled={busy}
                          onClick={() => handleRespond(alert.id, "ACCEPT")}
                        >
                          Accept
                        </button>
                        <button
                          type="button"
                          className="btn btn-decline"
                          disabled={busy}
                          onClick={() =>
                            handleRespond(alert.id, "DECLINE", "CAPACITY")
                          }
                        >
                          Decline — Capacity
                        </button>
                        <button
                          type="button"
                          className="btn btn-decline"
                          disabled={busy}
                          onClick={() =>
                            handleRespond(alert.id, "DECLINE", "CAPABILITY")
                          }
                        >
                          Decline — Capability
                        </button>
                      </div>
                    </>
                  ) : (
                    <div className="helper-text" style={{ margin: 0 }}>
                      Recorded: <strong>{alert.response_state}</strong>
                      {alert.response_reason ? ` (${alert.response_reason})` : ""}
                      {alert.responded_by_username
                        ? ` by ${alert.responded_by_username}`
                        : " by system timeout"}
                      {alert.responded_at
                        ? ` at ${new Date(alert.responded_at).toLocaleTimeString()}`
                        : ""}
                      {alert.response_note ? ` — ${alert.response_note}` : ""}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      </main>
    </div>
  );
}

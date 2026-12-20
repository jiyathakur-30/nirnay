import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  advanceCaseAmbulance,
  clearSession,
  confirmPlanA,
  createCase,
  decideFallback,
  fetchAmbulances,
  fetchCase,
  fetchCaseAmbulance,
  fetchCaseAudit,
  fetchCaseCrewEvents,
  fetchCaseFallbacks,
  fetchCasePreAlerts,
  fetchConfigVersion,
  fetchHospitals,
  fetchMe,
  fetchRankedHospitals,
  fetchReadinessOverview,
  getStoredToken,
  getStoredUser,
  login,
  logout,
  rankCase,
  saveSession,
  sendMaterialUpdate,
} from "./api.js";
import CaseIntakeForm from "./components/CaseIntakeForm.jsx";
import CrewView from "./components/CrewView.jsx";
import HospitalInbox from "./components/HospitalInbox.jsx";
import LoginScreen from "./components/LoginScreen.jsx";
import MumbaiMap from "./components/MumbaiMap.jsx";
import RankingPanel from "./components/RankingPanel.jsx";

const POLL_INTERVAL_MS = 2500; // Spec §11.2: REST polling every 2–3 seconds (no WebSockets)
const DEFAULT_PICKUP = { lat: 19.0176, lon: 72.8428 }; // Dadar / Parel demo starting point

function makeIdempotencyKey(prefix) {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 8)}`;
}

export default function App() {
  const [user, setUser] = useState(() => (getStoredToken() ? getStoredUser() : null));
  const [authChecking, setAuthChecking] = useState(() => Boolean(getStoredToken()));
  const [loginLoading, setLoginLoading] = useState(false);
  const [loginError, setLoginError] = useState("");
  const [sessionNotice, setSessionNotice] = useState("");

  const [configMeta, setConfigMeta] = useState(null);
  const [hospitals, setHospitals] = useState([]);
  const [ambulances, setAmbulances] = useState([]);
  const [bootstrapError, setBootstrapError] = useState("");

  const [pickup, setPickup] = useState(DEFAULT_PICKUP);
  const [activeCase, setActiveCase] = useState(null);
  const [ranking, setRanking] = useState(null);
  const [preAlerts, setPreAlerts] = useState([]);
  const [fallbacks, setFallbacks] = useState([]);
  const [fallbackLoading, setFallbackLoading] = useState(false);
  const [fallbackError, setFallbackError] = useState("");
  const [ambulance, setAmbulance] = useState(null);
  const [advancingAmbulance, setAdvancingAmbulance] = useState(false);
  const [autoMove, setAutoMove] = useState(false);
  const [crewEvents, setCrewEvents] = useState([]);
  const [updateLoading, setUpdateLoading] = useState(false);
  const [updateMessage, setUpdateMessage] = useState("");
  const [updateError, setUpdateError] = useState("");
  const [readinessOverview, setReadinessOverview] = useState({});
  const [confirmLoading, setConfirmLoading] = useState(false);
  const [confirmError, setConfirmError] = useState("");
  const [auditEvents, setAuditEvents] = useState([]);
  const [selectedHospitalCode, setSelectedHospitalCode] = useState(null);

  const [submitting, setSubmitting] = useState(false);
  const [rankingLoading, setRankingLoading] = useState(false);
  const [rankingError, setRankingError] = useState("");
  const [routingUnavailable, setRoutingUnavailable] = useState(false);
  const [lastPollAt, setLastPollAt] = useState(null);

  const pollTimerRef = useRef(null);

  const handleUnauthorized = useCallback((msg) => {
    clearSession();
    setUser(null);
    setActiveCase(null);
    setRanking(null);
    setPreAlerts([]);
    setFallbacks([]);
    setFallbackError("");
    setAmbulance(null);
    setAutoMove(false);
    setCrewEvents([]);
    setUpdateMessage("");
    setUpdateError("");
    setConfirmError("");
    setAuditEvents([]);
    setSelectedHospitalCode(null);
    setSessionNotice(msg || "Session expired. Please sign in again.");
  }, []);

  const loadWorkspaceData = useCallback(async () => {
    setBootstrapError("");
    try {
      const [cfg, hospList, ambList, ovData] = await Promise.all([
        fetchConfigVersion(handleUnauthorized),
        fetchHospitals(handleUnauthorized),
        fetchAmbulances(handleUnauthorized),
        fetchReadinessOverview("", handleUnauthorized),
      ]);
      setConfigMeta(cfg);
      setHospitals(hospList);
      setAmbulances(ambList);
      const map = {};
      for (const row of ovData?.hospitals || []) map[row.hospital_code] = row;
      setReadinessOverview(map);
    } catch (err) {
      if (err.status !== 401) {
        setBootstrapError(err.message);
      }
    }
  }, [handleUnauthorized]);

  // Verify stored token on startup
  useEffect(() => {
    let active = true;
    const token = getStoredToken();
    if (!token) {
      setAuthChecking(false);
      return undefined;
    }
    fetchMe(handleUnauthorized)
      .then((me) => {
        if (!active) return;
        setUser(me);
        setAuthChecking(false);
      })
      .catch(() => {
        if (!active) return;
        setAuthChecking(false);
      });
    return () => {
      active = false;
    };
  }, [handleUnauthorized]);

  useEffect(() => {
    if (user && (user.role === "DISPATCHER" || user.role === "ADMIN")) {
      loadWorkspaceData();
    }
  }, [user, loadWorkspaceData]);

  // REST polling scaffold: runs ONLY while viewing an active case (2.5 s interval)
  useEffect(() => {
    if (!user || !activeCase?.case_id) {
      if (pollTimerRef.current) {
        clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
      return undefined;
    }

    const caseId = activeCase.case_id;
    let cancelled = false;

    const pollOnce = async () => {
      try {
        const [caseData, auditData, alertsData, fallbacksData, crewData, ambData, ovData] =
          await Promise.all([
            fetchCase(caseId, handleUnauthorized),
            fetchCaseAudit(caseId, handleUnauthorized),
            fetchCasePreAlerts(caseId, handleUnauthorized),
            fetchCaseFallbacks(caseId, handleUnauthorized),
            fetchCaseCrewEvents(caseId, handleUnauthorized),
            fetchCaseAmbulance(caseId, handleUnauthorized),
            fetchReadinessOverview(caseId, handleUnauthorized),
          ]);
        if (cancelled) return;
        setActiveCase(caseData);
        setAuditEvents(auditData.events || []);
        setPreAlerts(alertsData || []);
        setFallbacks(fallbacksData || []);
        setCrewEvents(crewData || []);
        setAmbulance(ambData?.ambulance || null);
        const ovMap = {};
        for (const row of ovData?.hospitals || []) ovMap[row.hospital_code] = row;
        setReadinessOverview(ovMap);
        setLastPollAt(new Date());

        try {
          const latestRank = await fetchRankedHospitals(caseId, handleUnauthorized);
          if (!cancelled && latestRank) {
            setRanking((prev) => (prev && prev.id === latestRank.id ? prev : latestRank));
          }
        } catch (rankErr) {
          // 404 before first snapshot is expected; ignore during polling
          if (rankErr.status !== 404 && rankErr.status !== 401 && !cancelled) {
            setRankingError(rankErr.message);
          }
        }
      } catch (err) {
        if (!cancelled && err.status !== 401) {
          setRankingError(err.message);
        }
      }
    };

    pollTimerRef.current = setInterval(pollOnce, POLL_INTERVAL_MS);
    return () => {
      cancelled = true;
      if (pollTimerRef.current) {
        clearInterval(pollTimerRef.current);
        pollTimerRef.current = null;
      }
    };
  }, [user, activeCase?.case_id, handleUnauthorized]);

  const handleLogin = async (username, password) => {
    setLoginError("");
    setSessionNotice("");
    setLoginLoading(true);
    try {
      const data = await login(username, password);
      saveSession(data.token, data.user);
      setUser(data.user);
    } catch (err) {
      setLoginError(err.message);
    } finally {
      setLoginLoading(false);
    }
  };

  const handleLogout = async () => {
    try {
      await logout(handleUnauthorized);
    } catch {
      // clear local session regardless
    }
    clearSession();
    setUser(null);
    setActiveCase(null);
    setRanking(null);
    setAuditEvents([]);
    setSelectedHospitalCode(null);
    setSessionNotice("");
  };

  const executeRanking = async (caseId) => {
    setRankingLoading(true);
    setRankingError("");
    setRoutingUnavailable(false);
    try {
      const snap = await rankCase(caseId, makeIdempotencyKey("rank"), handleUnauthorized);
      setRanking(snap);
      setSelectedHospitalCode(snap.plan_a?.hospital_code || null);
      const [caseData, auditData] = await Promise.all([
        fetchCase(caseId, handleUnauthorized),
        fetchCaseAudit(caseId, handleUnauthorized),
      ]);
      setActiveCase(caseData);
      setAuditEvents(auditData.events || []);
      setLastPollAt(new Date());
    } catch (err) {
      if (err.errorCode === "OSRM_UNAVAILABLE" || err.status === 503) {
        setRoutingUnavailable(true);
      }
      setRanking(null);
      setRankingError(err.message);
      try {
        const auditData = await fetchCaseAudit(caseId, handleUnauthorized);
        setAuditEvents(auditData.events || []);
      } catch {
        // leave existing audit list
      }
    } finally {
      setRankingLoading(false);
    }
  };

  const handleCreateAndRank = async (payload) => {
    setSubmitting(true);
    setRankingError("");
    setRoutingUnavailable(false);
    try {
      const created = await createCase(payload, makeIdempotencyKey("case"), handleUnauthorized);
      setActiveCase(created);
      setRanking(null);
      setPreAlerts([]);
      setFallbacks([]);
      setFallbackError("");
      setAmbulance(null);
      setAutoMove(false);
      setCrewEvents([]);
      setUpdateMessage("");
      setUpdateError("");
      setConfirmError("");
      setSelectedHospitalCode(null);
      await executeRanking(created.case_id);
      return true;
    } catch (err) {
      setRankingError(err.message);
      return false;
    } finally {
      setSubmitting(false);
    }
  };

  const handleConfirmPlanA = async (acknowledgeUnverified) => {
    if (!activeCase?.case_id) return;
    setConfirmLoading(true);
    setConfirmError("");
    try {
      const created = await confirmPlanA(
        activeCase.case_id,
        acknowledgeUnverified,
        makeIdempotencyKey(`confirm-${activeCase.case_id}`),
        handleUnauthorized
      );
      setPreAlerts([created]);
      const [caseData, auditData, ambData] = await Promise.all([
        fetchCase(activeCase.case_id, handleUnauthorized),
        fetchCaseAudit(activeCase.case_id, handleUnauthorized),
        fetchCaseAmbulance(activeCase.case_id, handleUnauthorized),
      ]);
      setActiveCase(caseData);
      setAuditEvents(auditData.events || []);
      setAmbulance(ambData?.ambulance || null);
      setLastPollAt(new Date());
    } catch (err) {
      if (err.status !== 401) {
        setConfirmError(err.message);
      }
    } finally {
      setConfirmLoading(false);
    }
  };

  const handleDecideFallback = async (
    proposalId,
    { decision, reason, acknowledgeUnverified }
  ) => {
    if (!activeCase?.case_id) return;
    setFallbackLoading(true);
    setFallbackError("");
    try {
      await decideFallback(
        proposalId,
        { decision, reason, acknowledgeUnverified },
        makeIdempotencyKey(`fb-${proposalId}-${decision.toLowerCase()}`),
        handleUnauthorized
      );
      const [caseData, auditData, alertsData, fallbacksData, ambData] = await Promise.all([
        fetchCase(activeCase.case_id, handleUnauthorized),
        fetchCaseAudit(activeCase.case_id, handleUnauthorized),
        fetchCasePreAlerts(activeCase.case_id, handleUnauthorized),
        fetchCaseFallbacks(activeCase.case_id, handleUnauthorized),
        fetchCaseAmbulance(activeCase.case_id, handleUnauthorized),
      ]);
      setActiveCase(caseData);
      setAuditEvents(auditData.events || []);
      setPreAlerts(alertsData || []);
      setFallbacks(fallbacksData || []);
      setAmbulance(ambData?.ambulance || null);
      const latestRank = await fetchRankedHospitals(
        activeCase.case_id,
        handleUnauthorized
      );
      if (latestRank) {
        setRanking(latestRank);
        setSelectedHospitalCode(
          caseData.selected_hospital_code || latestRank.plan_a?.hospital_code || null
        );
      }
      setLastPollAt(new Date());
    } catch (err) {
      if (err.status !== 401) {
        setFallbackError(err.message);
      }
    } finally {
      setFallbackLoading(false);
    }
  };

  const handleAdvanceAmbulance = useCallback(async () => {
    if (!activeCase?.case_id) return;
    setAdvancingAmbulance(true);
    try {
      const res = await advanceCaseAmbulance(activeCase.case_id, 0.25, handleUnauthorized);
      setAmbulance(res?.ambulance || null);
      if (res?.ambulance?.status === "ARRIVED_SIMULATED") {
        setAutoMove(false);
      }
      const auditData = await fetchCaseAudit(activeCase.case_id, handleUnauthorized);
      setAuditEvents(auditData.events || []);
    } catch {
      setAutoMove(false);
    } finally {
      setAdvancingAmbulance(false);
    }
  }, [activeCase?.case_id, handleUnauthorized]);

  useEffect(() => {
    if (!autoMove || !activeCase?.case_id || ambulance?.status === "ARRIVED_SIMULATED") {
      return undefined;
    }
    const id = setInterval(() => {
      handleAdvanceAmbulance();
    }, 2500);
    return () => clearInterval(id);
  }, [autoMove, activeCase?.case_id, ambulance?.status, handleAdvanceAmbulance]);

  const handleSendMaterialUpdate = async () => {
    if (!activeCase?.case_id) return;
    setUpdateLoading(true);
    setUpdateMessage("");
    setUpdateError("");
    try {
      await sendMaterialUpdate(
        activeCase.case_id,
        makeIdempotencyKey(`mat-${activeCase.case_id}`),
        handleUnauthorized
      );
      setUpdateMessage("Material update sent to current hospital.");
      const [alertsData, auditData] = await Promise.all([
        fetchCasePreAlerts(activeCase.case_id, handleUnauthorized),
        fetchCaseAudit(activeCase.case_id, handleUnauthorized),
      ]);
      setPreAlerts(alertsData || []);
      setAuditEvents(auditData.events || []);
    } catch (err) {
      if (err.status !== 401) {
        setUpdateError(err.message);
      }
    } finally {
      setUpdateLoading(false);
    }
  };

  const handleResetCase = () => {
    setActiveCase(null);
    setRanking(null);
    setPreAlerts([]);
    setFallbacks([]);
    setFallbackError("");
    setAmbulance(null);
    setAutoMove(false);
    setCrewEvents([]);
    setUpdateMessage("");
    setUpdateError("");
    setConfirmError("");
    setAuditEvents([]);
    setSelectedHospitalCode(null);
    setRankingError("");
    setRoutingUnavailable(false);
    setLastPollAt(null);
  };

  if (authChecking) {
    return (
      <div className="login-shell">
        <div className="login-card">
          <span className="brand-mark">NIRNAY</span>
          <p className="login-subtitle" style={{ marginBottom: 0 }}>
            Checking session...
          </p>
        </div>
      </div>
    );
  }

  if (!user) {
    return (
      <LoginScreen
        onLogin={handleLogin}
        error={loginError}
        loading={loginLoading}
        sessionNotice={sessionNotice}
      />
    );
  }

  if (user.role === "HOSPITAL") {
    return (
      <HospitalInbox
        user={user}
        onLogout={handleLogout}
        onUnauthorized={handleUnauthorized}
      />
    );
  }

  if (user.role === "CREW") {
    return (
      <CrewView
        user={user}
        onLogout={handleLogout}
        onUnauthorized={handleUnauthorized}
      />
    );
  }

  if (user.role !== "DISPATCHER" && user.role !== "ADMIN") {
    return (
      <div className="login-shell">
        <div className="login-card">
          <span className="brand-mark">Restricted</span>
          <h1>Dispatcher Access Only</h1>
          <p className="login-subtitle">
            Signed in as <strong>{user.username}</strong> ({user.role}
            {user.hospital_code ? ` · ${user.hospital_code}` : ""}). Use a
            dispatcher account to open this console.
          </p>
          <button className="btn btn-primary" type="button" onClick={handleLogout}>
            Sign Out
          </button>
        </div>
      </div>
    );
  }

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="topbar-left">
          <span className="topbar-title">NIRNAY</span>
          <span className="topbar-sep">|</span>
          <span className="topbar-meta">Mumbai Dispatch</span>
          <span className="pill pill-simulated">SIMULATED</span>
          {configMeta && (
            <span className="topbar-meta mono">{configMeta.version}</span>
          )}
        </div>
        <div className="topbar-right">
          <span className="topbar-meta" title="Auto-refresh interval">
            <span className={`polling-dot ${activeCase ? "" : "paused"}`} />{" "}
            {activeCase
              ? `Auto-refresh 2.5s${lastPollAt ? ` · ${lastPollAt.toLocaleTimeString()}` : ""}`
              : "Idle"}
          </span>
          <span className="topbar-meta">
            <strong>{user.username}</strong> ({user.role})
          </span>
          <button type="button" className="btn btn-ghost" onClick={handleLogout}>
            Sign Out
          </button>
        </div>
      </header>

      {bootstrapError && (
        <div className="banner banner-error" style={{ margin: "0.5rem 1rem 0" }}>
          Could not load hospitals or config: {bootstrapError}
        </div>
      )}

      <main className="workspace">
        <CaseIntakeForm
          pickup={pickup}
          onPickupChange={setPickup}
          ambulances={ambulances}
          onSubmitCase={handleCreateAndRank}
          submitting={submitting || rankingLoading}
          activeCase={activeCase}
          onResetCase={handleResetCase}
          auditEvents={auditEvents}
        />
        <MumbaiMap
          hospitals={hospitals}
          pickup={pickup}
          onSelectPickup={setPickup}
          ranking={ranking}
          selectedHospitalCode={selectedHospitalCode}
          onSelectHospital={setSelectedHospitalCode}
          ambulance={ambulance}
        />
        <RankingPanel
          activeCase={activeCase}
          ranking={ranking}
          rankingLoading={rankingLoading}
          rankingError={rankingError}
          routingUnavailable={routingUnavailable}
          selectedHospitalCode={selectedHospitalCode}
          onSelectHospital={setSelectedHospitalCode}
          onRefreshRanking={() => activeCase && executeRanking(activeCase.case_id)}
          hasActiveCase={Boolean(activeCase)}
          preAlert={preAlerts.find((p) => !p.is_superseded) || preAlerts[0] || null}
          previousPreAlerts={preAlerts.filter((p) => p.is_superseded)}
          fallbackProposal={fallbacks[0] || null}
          onDecideFallback={handleDecideFallback}
          fallbackLoading={fallbackLoading}
          fallbackError={fallbackError}
          onConfirmPlanA={handleConfirmPlanA}
          confirmLoading={confirmLoading}
          confirmError={confirmError}
          ambulance={ambulance}
          onAdvanceAmbulance={handleAdvanceAmbulance}
          advancingAmbulance={advancingAmbulance}
          autoMove={autoMove}
          onToggleAutoMove={() => setAutoMove((v) => !v)}
          crewEvents={crewEvents}
          onSendMaterialUpdate={handleSendMaterialUpdate}
          updateLoading={updateLoading}
          updateMessage={updateMessage}
          updateError={updateError}
          readinessOverview={readinessOverview}
        />
      </main>
    </div>
  );
}

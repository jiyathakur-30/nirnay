const TOKEN_KEY = "nirnay_auth_token";
const USER_KEY = "nirnay_auth_user";

export class ApiError extends Error {
  constructor(message, { status = 0, errorCode = null, data = null } = {}) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.errorCode = errorCode;
    this.data = data;
  }
}

export function getStoredToken() {
  try {
    return sessionStorage.getItem(TOKEN_KEY);
  } catch {
    return null;
  }
}

export function getStoredUser() {
  try {
    const raw = sessionStorage.getItem(USER_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch {
    return null;
  }
}

export function saveSession(token, user) {
  sessionStorage.setItem(TOKEN_KEY, token);
  sessionStorage.setItem(USER_KEY, JSON.stringify(user));
}

export function clearSession() {
  try {
    sessionStorage.removeItem(TOKEN_KEY);
    sessionStorage.removeItem(USER_KEY);
  } catch {
    // ignore storage failures
  }
}

async function request(path, { method = "GET", body = null, token = null, headers = {}, onUnauthorized = null } = {}) {
  const authToken = token ?? getStoredToken();
  const reqHeaders = {
    Accept: "application/json",
    ...headers,
  };
  if (body !== null) {
    reqHeaders["Content-Type"] = "application/json";
  }
  if (authToken) {
    reqHeaders["Authorization"] = `Token ${authToken}`;
  }

  let response;
  try {
    response = await fetch(`/api${path}`, {
      method,
      headers: reqHeaders,
      body: body !== null ? JSON.stringify(body) : undefined,
    });
  } catch (err) {
    throw new ApiError("Network error: unable to reach the NIRNAY backend API.", {
      status: 0,
      errorCode: "NETWORK_ERROR",
      data: { cause: String(err) },
    });
  }

  let data = null;
  const contentType = response.headers.get("content-type") || "";
  if (contentType.includes("application/json")) {
    try {
      data = await response.json();
    } catch {
      data = null;
    }
  }

  if (!response.ok) {
    const errorCode = data?.error_code || null;
    let message = data?.detail;
    if (!message && data && typeof data === "object") {
      message = Object.entries(data)
        .map(([k, v]) => `${k}: ${Array.isArray(v) ? v.join(", ") : String(v)}`)
        .join(" | ");
    }
    if (!message) {
      message = `Request failed (${response.status})`;
    }
    if (response.status === 401 && onUnauthorized) {
      onUnauthorized(message);
    }
    throw new ApiError(message, { status: response.status, errorCode, data });
  }

  return data;
}

export function login(username, password) {
  return request("/auth/login/", {
    method: "POST",
    body: { username, password },
    token: "",
  });
}

export function logout(onUnauthorized) {
  return request("/auth/logout/", { method: "POST", onUnauthorized });
}

export function fetchMe(onUnauthorized) {
  return request("/auth/me/", { onUnauthorized });
}

export function fetchConfigVersion(onUnauthorized) {
  return request("/config/version/", { onUnauthorized });
}

export function fetchHospitals(onUnauthorized) {
  return request("/hospitals/", { onUnauthorized });
}

export function fetchAmbulances(onUnauthorized) {
  return request("/ambulances/", { onUnauthorized });
}

export function createCase(payload, idempotencyKey, onUnauthorized) {
  return request("/cases/", {
    method: "POST",
    body: payload,
    headers: idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {},
    onUnauthorized,
  });
}

export function fetchCase(caseId, onUnauthorized) {
  return request(`/cases/${encodeURIComponent(caseId)}/`, { onUnauthorized });
}

export function rankCase(caseId, idempotencyKey, onUnauthorized) {
  return request(`/cases/${encodeURIComponent(caseId)}/rank/`, {
    method: "POST",
    body: {},
    headers: idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {},
    onUnauthorized,
  });
}

export function fetchRankedHospitals(caseId, onUnauthorized) {
  return request(`/cases/${encodeURIComponent(caseId)}/ranked-hospitals/`, { onUnauthorized });
}

export function fetchCaseAudit(caseId, onUnauthorized) {
  return request(`/cases/${encodeURIComponent(caseId)}/audit/`, { onUnauthorized });
}

export function confirmPlanA(caseId, acknowledgeUnverified, idempotencyKey, onUnauthorized) {
  return request(`/cases/${encodeURIComponent(caseId)}/confirm-plan-a/`, {
    method: "POST",
    body: { acknowledge_unverified: Boolean(acknowledgeUnverified) },
    headers: idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {},
    onUnauthorized,
  });
}

export function fetchCasePreAlerts(caseId, onUnauthorized) {
  return request(`/cases/${encodeURIComponent(caseId)}/pre-alerts/`, { onUnauthorized });
}

export function fetchHospitalInbox(onUnauthorized) {
  return request("/hospital/inbox/", { onUnauthorized });
}

export function respondToPreAlert(preAlertId, { action, reason = "", note = "" }, idempotencyKey, onUnauthorized) {
  return request(`/pre-alerts/${encodeURIComponent(preAlertId)}/respond/`, {
    method: "POST",
    body: { action, reason, note },
    headers: idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {},
    onUnauthorized,
  });
}

export function fetchDispatchAlerts(onUnauthorized) {
  return request("/dispatch/alerts/", { onUnauthorized });
}

export function fetchCaseFallbacks(caseId, onUnauthorized) {
  return request(`/cases/${encodeURIComponent(caseId)}/fallback/`, { onUnauthorized });
}

export function prepareCaseFallback(caseId, onUnauthorized) {
  return request(`/cases/${encodeURIComponent(caseId)}/fallback/prepare/`, {
    method: "POST",
    body: {},
    onUnauthorized,
  });
}

export function decideFallback(
  proposalId,
  { decision, reason = "", acknowledgeUnverified = false },
  idempotencyKey,
  onUnauthorized
) {
  return request(`/fallback/${encodeURIComponent(proposalId)}/decide/`, {
    method: "POST",
    body: {
      decision,
      reason,
      acknowledge_unverified: Boolean(acknowledgeUnverified),
    },
    headers: idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {},
    onUnauthorized,
  });
}

export function fetchCrewActiveCase(onUnauthorized) {
  return request("/crew/active-case/", { onUnauthorized });
}

export function fetchCaseCrewEvents(caseId, onUnauthorized) {
  return request(`/cases/${encodeURIComponent(caseId)}/crew-events/`, { onUnauthorized });
}

export function submitCrewEvent(caseId, payload, idempotencyKey, onUnauthorized) {
  return request(`/cases/${encodeURIComponent(caseId)}/crew-events/`, {
    method: "POST",
    body: payload,
    headers: idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {},
    onUnauthorized,
  });
}

export function sendMaterialUpdate(caseId, idempotencyKey, onUnauthorized) {
  return request(`/cases/${encodeURIComponent(caseId)}/material-update/`, {
    method: "POST",
    body: {},
    headers: idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {},
    onUnauthorized,
  });
}

export function fetchCaseAmbulance(caseId, onUnauthorized) {
  return request(`/cases/${encodeURIComponent(caseId)}/ambulance/`, { onUnauthorized });
}

export function advanceCaseAmbulance(caseId, stepFraction = 0.25, onUnauthorized) {
  return request(`/cases/${encodeURIComponent(caseId)}/ambulance/advance/`, {
    method: "POST",
    body: { step_fraction: stepFraction },
    onUnauthorized,
  });
}

export function fetchHospitalReadiness(onUnauthorized) {
  return request("/hospital/readiness/", { onUnauthorized });
}

export function submitHospitalReadiness(payload, onUnauthorized) {
  return request("/hospital/readiness/", {
    method: "POST",
    body: payload,
    onUnauthorized,
  });
}

export function fetchReadinessOverview(excludeCaseId = "", onUnauthorized) {
  const qs = excludeCaseId ? `?exclude_case_id=${encodeURIComponent(excludeCaseId)}` : "";
  return request(`/dispatch/readiness-overview/${qs}`, { onUnauthorized });
}

export function resolveFeedbackFlag(flagId, status = "RESOLVED", onUnauthorized) {
  return request(`/feedback-flags/${encodeURIComponent(flagId)}/resolve/`, {
    method: "POST",
    body: { status },
    onUnauthorized,
  });
}

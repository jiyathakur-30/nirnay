import React, { useState } from "react";

const PUBLIC_DEMO_PASSWORD = "NirnayDemo!2026";
const PUBLIC_DEMO_ACCOUNTS = [
  { username: "dispatcher", role: "Dispatcher" },
  { username: "crew", role: "Crew (AMB-01)" },
  { username: "hospital_H01", role: "Hospital H01 (KEM)" },
  { username: "hospital_H02", role: "Hospital H02 (Sion)" },
];

export default function LoginScreen({ onLogin, error, loading, sessionNotice }) {
  const [username, setUsername] = useState("dispatcher");
  const [password, setPassword] = useState("");

  const handleSubmit = (e) => {
    e.preventDefault();
    if (!username.trim() || !password) return;
    onLogin(username.trim(), password);
  };

  const fillDemo = (demoUsername) => {
    setUsername(demoUsername);
    setPassword(PUBLIC_DEMO_PASSWORD);
  };

  return (
    <div className="login-shell">
      <div className="login-card">
        <span className="brand-mark">NIRNAY · Mumbai</span>
        <h1>Dispatch Console</h1>
        <p className="login-subtitle">
          Sign in to open the hospital routing console.
        </p>

        {sessionNotice && <div className="banner banner-warn">{sessionNotice}</div>}
        {error && <div className="banner banner-error">{error}</div>}

        <form onSubmit={handleSubmit}>
          <div className="field">
            <label htmlFor="login-username">Username</label>
            <input
              id="login-username"
              type="text"
              autoComplete="username"
              value={username}
              onChange={(e) => setUsername(e.target.value)}
              placeholder="dispatcher"
              required
            />
          </div>
          <div className="field">
            <label htmlFor="login-password">Password</label>
            <input
              id="login-password"
              type="password"
              autoComplete="current-password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Password"
              required
            />
          </div>
          <button className="btn btn-primary" type="submit" disabled={loading}>
            {loading ? "Signing in..." : "Sign In"}
          </button>
        </form>

        <div className="demo-access-box" aria-label="Public Demo Access">
          <div className="demo-access-header">
            <span>Demo Access</span>
            <span className="demo-access-tag">PUBLIC</span>
          </div>
          <div className="demo-password-row">
            <span>Shared password:</span>
            <code>{PUBLIC_DEMO_PASSWORD}</code>
          </div>
          <div className="demo-account-list">
            {PUBLIC_DEMO_ACCOUNTS.map((acct) => (
              <button
                key={acct.username}
                type="button"
                className="demo-account-btn"
                onClick={() => fillDemo(acct.username)}
                disabled={loading}
              >
                <code>{acct.username}</code>
                <span>{acct.role}</span>
              </button>
            ))}
          </div>
          <p className="demo-access-note">
            Non-admin demo roles only. Admin access is private.
          </p>
        </div>

        <div className="login-footer-note">
          <strong>SIMULATED DATA:</strong> Hospital readiness, capabilities, and
          cases are synthetic for demonstration. Not live availability.
        </div>
      </div>
    </div>
  );
}

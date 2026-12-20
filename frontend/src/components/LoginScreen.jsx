import React, { useState } from "react";

export default function LoginScreen({ onLogin, error, loading, sessionNotice }) {
  const [username, setUsername] = useState("dispatcher");
  const [password, setPassword] = useState("");

  const handleSubmit = (e) => {
    e.preventDefault();
    if (!username.trim() || !password) return;
    onLogin(username.trim(), password);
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

        <div className="login-footer-note">
          <strong>SIMULATED DATA:</strong> Hospital readiness, capabilities, and
          cases are synthetic for demonstration. Not live availability.
        </div>
      </div>
    </div>
  );
}

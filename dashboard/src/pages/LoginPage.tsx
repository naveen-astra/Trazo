import { useState, type FormEvent } from "react";

import { ApiError, signIn } from "../api/runApi";
import BrandMark from "../components/Brand";

function describeFailure(error: unknown): string {
  if (error instanceof ApiError) {
    if (error.status === 401) return "Incorrect password.";
    if (error.status === 429) {
      const minutes = error.retryAfterSeconds ? Math.ceil(error.retryAfterSeconds / 60) : null;
      return minutes
        ? `Too many failed attempts. Try again in ${minutes} minute${minutes === 1 ? "" : "s"}.`
        : "Too many failed attempts. Try again later.";
    }
    return error.message;
  }
  return "Could not reach the control plane. Check your connection and try again.";
}

// One run as the dashboard draws it: steps along a line, and the model, tool
// and memory calls each step made hanging off it. Always on a dark ground, so
// it uses the dark theme's call colours in both themes.
const MODEL = "#338ced";
const TOOL = "#e76624";
const MEMORY = "#00a888";
const RUN: { x: number; calls: { colour: string; width: number }[] }[] = [
  { x: 20, calls: [{ colour: MODEL, width: 88 }] },
  {
    x: 180,
    calls: [
      { colour: MEMORY, width: 52 },
      { colour: TOOL, width: 96 },
      { colour: TOOL, width: 70 },
    ],
  },
  {
    x: 340,
    calls: [
      { colour: MODEL, width: 100 },
      { colour: TOOL, width: 44 },
    ],
  },
  { x: 500, calls: [{ colour: MODEL, width: 66 }] },
];

function RunDrawing() {
  return (
    <svg viewBox="0 0 640 300" fill="none">
      <path d="M20 40H620" stroke="#4a4a4e" strokeWidth="2" />
      {RUN.map(({ x, calls }) => (
        <g key={x}>
          <path
            d={`M${x + 6} 40V${84 + (calls.length - 1) * 52}`}
            stroke="#4a4a4e"
            strokeWidth="2"
          />
          <circle cx={x + 6} cy="40" r="8" fill="#ededed" />
          {calls.map(({ colour, width }, i) => (
            <g key={i}>
              <path d={`M${x + 6} ${84 + i * 52}h14`} stroke="#4a4a4e" strokeWidth="2" />
              <rect x={x + 20} y={72 + i * 52} width={width} height="24" rx="6" fill={colour} />
            </g>
          ))}
        </g>
      ))}
    </svg>
  );
}

export default function LoginPage({ onSignedIn }: { onSignedIn: () => Promise<void> }) {
  const [password, setPassword] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState<string | null>(null);

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    if (!password || submitting) return;
    setSubmitting(true);
    setError(null);
    try {
      await signIn(password);
      await onSignedIn();
    } catch (failure) {
      setError(describeFailure(failure));
      setPassword("");
      setSubmitting(false);
    }
  }

  return (
    <main className="login">
      <form className="login__card" onSubmit={handleSubmit} noValidate>
        <div className="brand">
          <BrandMark size={24} />
          Trazo
        </div>
        <h1 className="login__title">Sign in</h1>
        <p className="login__subtitle">Use the dashboard password for this deployment.</p>

        <label className="field">
          Password
          <input
            className="login__input"
            type="password"
            name="password"
            autoComplete="current-password"
            autoFocus
            required
            value={password}
            onChange={(event) => setPassword(event.target.value)}
            aria-invalid={error !== null}
            aria-describedby={error ? "login-error" : undefined}
          />
        </label>

        {error && (
          <p id="login-error" className="login__error" role="alert">
            {error}
          </p>
        )}

        <button
          type="submit"
          className="button button--primary login__submit"
          disabled={!password || submitting}
        >
          {submitting ? "Signing in…" : "Sign in"}
        </button>
      </form>
      <div className="login__art" aria-hidden>
        <RunDrawing />
      </div>
    </main>
  );
}

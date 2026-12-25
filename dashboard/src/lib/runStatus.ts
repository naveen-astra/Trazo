// State colours, for everything that has a state: runs, incidents, policy
// decisions and forks. components/Badge.tsx draws them, always beside the
// word, so nothing is told by colour alone.
export type Tone = "good" | "warning" | "critical" | "neutral" | "active";

const RUN_STATUS: Record<string, Tone> = {
  running: "active",
  ok: "good",
  error: "critical",
  blocked: "warning",
  stale: "warning",
  cancelled: "neutral",
};

const SEVERITY: Record<string, Tone> = {
  info: "neutral",
  warn: "warning",
  critical: "critical",
};

const DECISION: Record<string, Tone> = {
  allow: "good",
  escalate: "warning",
  deny: "critical",
};

const FORK_STATUS: Record<string, Tone> = {
  finished: "good",
  stopped: "warning",
  error: "critical",
};

export const runTone = (status: string): Tone => RUN_STATUS[status] ?? "neutral";
export const severityTone = (severity: string): Tone => SEVERITY[severity] ?? "neutral";
export const decisionTone = (decision: string): Tone => DECISION[decision] ?? "neutral";
export const forkTone = (status: string): Tone => FORK_STATUS[status] ?? "neutral";

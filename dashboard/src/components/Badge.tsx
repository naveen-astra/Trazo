import type { Tone } from "../lib/runStatus";

/** A state: its colour and its word, never the colour alone. */
export default function Badge({ tone, children }: { tone: Tone; children: string }) {
  return (
    <span className={`badge badge--${tone}`}>
      <span className="badge__dot" />
      {children}
    </span>
  );
}

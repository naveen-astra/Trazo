import type { CSSProperties } from "react";

import { eventKindChipColor } from "../lib/eventKind";
import { IconDatabase, IconLogs, IconModel, IconWrench } from "./Icons";

/** The colour chip for an event's kind. Model, tool and memory calls have a
 * colour; every other kind is an outline (see lib/eventKind.ts). */
export function KindDot({ kind }: { kind: string }) {
  const color = eventKindChipColor(kind);
  return (
    <span
      className={color ? "swatch" : "swatch swatch--none"}
      style={color ? { background: color } : undefined}
    />
  );
}

/** The same colour with a drawing of what was called. */
export function KindIcon({ kind }: { kind: string }) {
  const color = eventKindChipColor(kind);
  return (
    <span className="kind-icon" style={color ? ({ "--kind": color } as CSSProperties) : undefined}>
      {kind === "llm.call" ? (
        <IconModel size={15} />
      ) : kind === "tool.call" ? (
        <IconWrench size={15} />
      ) : kind.startsWith("memory.") ? (
        <IconDatabase size={15} />
      ) : (
        <IconLogs size={15} />
      )}
    </span>
  );
}

export function KindLegend() {
  return (
    <div className="legend">
      <span>
        <KindDot kind="llm.call" /> Model
      </span>
      <span>
        <KindDot kind="tool.call" /> Tool
      </span>
      <span>
        <KindDot kind="memory.read" /> Memory
      </span>
      <span>
        <span className="swatch" style={{ background: "var(--surface-3)" }} /> Everything else
      </span>
    </div>
  );
}

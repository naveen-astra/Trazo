import { useState } from "react";

import type { EventOut } from "../api/runApi";
import { callError } from "../lib/callError";
import { callLatency, callName } from "../lib/callLabel";
import { formatPosition } from "../lib/eventOrder";
import { formatCost, formatDuration } from "../lib/format";
import { stepStatus, type StepNode } from "../lib/runGraph";
import { IconMinus, IconPlus } from "./Icons";
import { KindIcon } from "./Kind";

// The run's control flow as a two-level graph: step nodes along the
// spine, each with the boundary calls it actually made branching off it.
//
// Deliberately a spine-with-branches rather than a free-form node graph.
// A step stream is linear — exactly one step.started is open at a time
// (lib/runGraph.ts) — so drawing arbitrary branches between steps would
// invent structure the events never recorded. What IS real is the
// fan-out from a step to its own calls, and that's what's drawn.

const ZOOM_STEPS = [0.6, 0.75, 0.9, 1, 1.15, 1.35];
const DEFAULT_ZOOM_INDEX = 3;

function callTitle(event: EventOut): string {
  const name = callName(event) ?? event.kind;
  return event.kind.startsWith("memory.") ? `${event.kind.split(".")[1]} ${name}` : name;
}

function isFailedCall(event: EventOut): boolean {
  const status = (event.payload as Record<string, unknown>).status;
  return callError(event) !== null || (typeof status === "string" && status !== "ok");
}

function Call({ event, onSelect }: { event: EventOut; onSelect: (event: EventOut) => void }) {
  const failed = isFailedCall(event);
  const latency = callLatency(event);
  return (
    <button
      type="button"
      className={failed ? "flow__call flow__call--failed" : "flow__call"}
      onClick={() => onSelect(event)}
      title={callError(event) ?? `${event.kind} #${formatPosition(event)}`}
    >
      <KindIcon kind={event.kind} />
      <span className="flow__call-body">
        <span className="flow__call-name">{callTitle(event)}</span>
        {(failed || latency !== null) && (
          <span className="flow__call-sub">
            {[failed && "failed", latency !== null && formatDuration(latency)]
              .filter(Boolean)
              .join(", ")}
          </span>
        )}
      </span>
    </button>
  );
}

interface Props {
  nodes: StepNode[];
  selectedKey: string | null;
  onSelectStep: (node: StepNode) => void;
  onSelectEvent: (event: EventOut) => void;
  zoom: number;
}

export default function FlowGraph({
  nodes,
  selectedKey,
  onSelectStep,
  onSelectEvent,
  zoom,
}: Props) {
  if (nodes.length === 0) {
    return <div className="empty-state">No steps recorded for this run.</div>;
  }

  return (
    <div className="flow">
      <div className="flow__canvas" style={{ zoom }}>
        {nodes.map((node, index) => {
          const selected = node.key === selectedKey;
          const status = stepStatus(node);
          const calls = [...node.boundaries, ...node.notices];
          return (
            <div className="flow__column" key={node.key}>
              {index > 0 && <span className="flow__spine-edge" aria-hidden />}
              <button
                type="button"
                className={selected ? "flow__step flow__step--selected" : "flow__step"}
                onClick={() => onSelectStep(node)}
                aria-pressed={selected}
              >
                <span className="flow__step-name" title={node.name}>
                  {node.name}
                </span>
                <span className="flow__step-index">{node.index + 1}</span>
                <span className="flow__step-meta">
                  {status === "ok" ? (
                    formatDuration(node.durationMs)
                  ) : (
                    <span className={status === "running" ? undefined : "critical"}>{status}</span>
                  )}
                  {node.costUsd > 0 && `, ${formatCost(node.costUsd)}`}
                </span>
              </button>
              {calls.length > 0 && (
                <div className="flow__calls">
                  {calls.map((event) => (
                    <Call key={event.event_id} event={event} onSelect={onSelectEvent} />
                  ))}
                </div>
              )}
            </div>
          );
        })}
      </div>
    </div>
  );
}

export function useZoom() {
  const [index, setIndex] = useState(DEFAULT_ZOOM_INDEX);
  const zoom = ZOOM_STEPS[index] ?? 1;
  const controls = (
    <div className="row push" style={{ gap: 2, flexWrap: "nowrap" }}>
      <button
        type="button"
        className="button button--small button--icon button--quiet"
        onClick={() => setIndex((i) => i - 1)}
        disabled={index === 0}
        aria-label="Zoom out"
      >
        <IconMinus size={14} />
      </button>
      <button
        type="button"
        className="button button--small button--quiet"
        style={{ width: 52 }}
        onClick={() => setIndex(DEFAULT_ZOOM_INDEX)}
        title="Back to 100%"
      >
        {Math.round(zoom * 100)}%
      </button>
      <button
        type="button"
        className="button button--small button--icon button--quiet"
        onClick={() => setIndex((i) => i + 1)}
        disabled={index === ZOOM_STEPS.length - 1}
        aria-label="Zoom in"
      >
        <IconPlus size={14} />
      </button>
    </div>
  );
  return { zoom, controls };
}

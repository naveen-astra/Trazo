import { Fragment, useState } from "react";

import { isBlobRef, type EventOut } from "../api/runApi";
import { callName } from "../lib/callLabel";
import { compareEvents, formatPosition } from "../lib/eventOrder";
import { formatCost, formatDuration } from "../lib/format";
import { stepStatus, type StepNode } from "../lib/runGraph";
import CopyButton from "./CopyButton";
import { IconChevronLeft, IconChevronRight } from "./Icons";
import { KindDot } from "./Kind";
import Tabs from "./Tabs";

type Tab = "details" | "input" | "output" | "events";
const TABS: { id: Tab; label: string }[] = [
  { id: "details", label: "Details" },
  { id: "input", label: "Input" },
  { id: "output", label: "Output" },
  { id: "events", label: "Events" },
];

function payloadField(event: EventOut | null, key: string): unknown {
  if (!event) return undefined;
  return (event.payload as Record<string, unknown>)[key];
}

function render(value: unknown): string {
  if (value === undefined) return "(not recorded)";
  if (isBlobRef(value)) {
    // Offloaded past the 32KB inline limit — the row holds a content
    // hash, not the bytes (store_worker's blob offload).
    return `offloaded to blob ${value.$blob}`;
  }
  return JSON.stringify(value, null, 2);
}

/** Which llm.call, if any, best represents this step — used for the
 * model/params rows. A step usually makes at most one. */
function primaryLlmCall(node: StepNode): EventOut | null {
  return node.boundaries.find((event) => event.kind === "llm.call") ?? null;
}

function Value({ label, value }: { label: string; value: unknown }) {
  const text = render(value);
  return (
    <div>
      <div className="section-label">
        {label}
        <CopyButton value={text} label={`Copy ${label.toLowerCase()}`} />
      </div>
      <pre className="code-block">{text}</pre>
    </div>
  );
}

interface Props {
  node: StepNode | null;
  stepCount: number;
  onPrev: () => void;
  onNext: () => void;
  onSelectEvent: (event: EventOut) => void;
}

/** Right-hand detail pane for the selected step: its totals, the calls
 * it made, and the state on either side of it — with prev/next stepping
 * so the whole run can be walked without going back to the graph. */
export default function StepInspector({ node, stepCount, onPrev, onNext, onSelectEvent }: Props) {
  const [tab, setTab] = useState<Tab>("details");

  if (!node) {
    return (
      <aside className="inspector">
        <div className="inspector__head">
          <span className="inspector__title">Step</span>
        </div>
        <p className="empty-state empty-state--start">Steps appear here as the run records them.</p>
      </aside>
    );
  }

  const llm = primaryLlmCall(node);
  const llmPayload = (llm?.payload ?? {}) as Record<string, unknown>;
  const params = (llmPayload.params ?? {}) as Record<string, unknown>;
  const events = [...node.boundaries, ...node.notices].sort(compareEvents);

  const details: [string, string][] = [
    ["Status", stepStatus(node)],
    ["Started", new Date(node.started.ts).toLocaleTimeString()],
    ["Duration", formatDuration(node.durationMs)],
  ];
  if (typeof llmPayload.model === "string") details.push(["Model", llmPayload.model]);
  if (typeof llmPayload.provider === "string") details.push(["Provider", llmPayload.provider]);
  details.push(["Calls", String(node.boundaries.length)]);
  if (node.tokensIn > 0 || node.tokensOut > 0) {
    details.push(["Tokens in", node.tokensIn.toLocaleString()]);
    details.push(["Tokens out", node.tokensOut.toLocaleString()]);
  }
  details.push(["Cost", formatCost(node.costUsd)]);
  // Only what the adapter captured: the fixture demos record params: {},
  // and an invented temperature would be a lie about what ran.
  for (const [key, value] of Object.entries(params)) details.push([key, String(value)]);

  return (
    <aside className="inspector" aria-label="Selected step">
      <div className="inspector__head">
        <h2 className="inspector__title" title={node.name}>
          {node.name}
        </h2>
        <span className="stepper">
          <button
            type="button"
            className="button button--small button--icon button--quiet"
            onClick={onPrev}
            disabled={node.index === 0}
            aria-label="Previous step"
          >
            <IconChevronLeft />
          </button>
          {node.index + 1} of {stepCount}
          <button
            type="button"
            className="button button--small button--icon button--quiet"
            onClick={onNext}
            disabled={node.index >= stepCount - 1}
            aria-label="Next step"
          >
            <IconChevronRight />
          </button>
        </span>
      </div>

      <Tabs label="Step details" tabs={TABS} active={tab} onChange={setTab} />

      {tab === "details" && (
        <div className="inspector__body" style={{ paddingTop: 6 }}>
          <dl className="kv">
            {details.map(([key, value]) => (
              <Fragment key={key}>
                <dt>{key}</dt>
                <dd>{value}</dd>
              </Fragment>
            ))}
          </dl>
        </div>
      )}

      {tab === "input" && (
        <div className="inspector__body stack">
          <Value label="State before" value={payloadField(node.started, "state_before")} />
          {llm && <Value label="Messages to the model" value={llmPayload.messages_in} />}
        </div>
      )}

      {tab === "output" && (
        <div className="inspector__body stack">
          <Value label="State after" value={payloadField(node.finished, "state_after")} />
          {llm && (
            <Value
              label={llmPayload.error ? "Model error" : "Model response"}
              value={llmPayload.error ?? llmPayload.response}
            />
          )}
        </div>
      )}

      {tab === "events" &&
        (events.length === 0 ? (
          <p className="empty-state empty-state--start" style={{ paddingTop: 16 }}>
            This step made no calls.
          </p>
        ) : (
          <div className="inspector__body--flush timeline--plain">
            {events.map((event) => (
              <button
                key={event.event_id}
                type="button"
                className="timeline__event"
                onClick={() => onSelectEvent(event)}
              >
                <KindDot kind={event.kind} />
                <span className="timeline__kind">{event.kind}</span>
                <span className="timeline__name">{callName(event)}</span>
                <span className="timeline__seq">#{formatPosition(event)}</span>
              </button>
            ))}
          </div>
        ))}
    </aside>
  );
}

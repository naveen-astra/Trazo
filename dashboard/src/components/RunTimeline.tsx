import type { EventOut } from "../api/runApi";
import { callError } from "../lib/callError";
import { callLatency, callName } from "../lib/callLabel";
import { eventKindChipColor } from "../lib/eventKind";
import { formatPosition } from "../lib/eventOrder";
import { formatDuration } from "../lib/format";
import { KindDot } from "./Kind";

interface RunTimelineProps {
  events: EventOut[];
  selectedEventId: string | null;
  onSelect: (event: EventOut) => void;
}

interface StepGroup {
  stepId: string | null;
  stepName: string | null;
  events: EventOut[];
}

// step_id is attached to every event emitted while a step_scope is active
// — including that step's own step.started/step.finished (trazo.core.
// context, SDK.md §2) — so grouping by step_id alone is enough to nest a
// step's boundary calls under it; events with no step_id (run.started,
// run.finished) each get their own singleton group.
function groupByStep(events: EventOut[]): StepGroup[] {
  const order: string[] = [];
  const byKey = new Map<string, StepGroup>();

  events.forEach((event, index) => {
    const key = event.step_id ?? `__none_${index}`;
    let group = byKey.get(key);
    if (!group) {
      group = { stepId: event.step_id, stepName: null, events: [] };
      byKey.set(key, group);
      order.push(key);
    }
    group.events.push(event);
    if (event.kind === "step.started") {
      const name = (event.payload as { name?: unknown }).name;
      group.stepName = typeof name === "string" ? name : null;
    }
  });

  return order.flatMap((key) => {
    const group = byKey.get(key);
    return group ? [group] : [];
  });
}

/** Kind-colored, step-grouped event list (TRZ-P2-07). Each call's bar is its
 * latency against the slowest call in the run, so the slow one stands out. */
export default function RunTimeline({ events, selectedEventId, onSelect }: RunTimelineProps) {
  const slowest = Math.max(...events.map((event) => callLatency(event) ?? 0)) || 1;

  return (
    <div className="timeline">
      {groupByStep(events).map((group, index) => (
        <div
          className={group.stepId !== null ? "timeline__step" : undefined}
          key={group.stepId ?? `ungrouped-${index}`}
        >
          {group.stepId !== null && (
            <div className="timeline__step-name">{group.stepName ?? group.stepId}</div>
          )}
          {group.events.map((event) => {
            const error = callError(event);
            const latency = callLatency(event);
            return (
              <button
                key={event.event_id}
                type="button"
                className={
                  selectedEventId === event.event_id
                    ? "timeline__event timeline__event--selected"
                    : "timeline__event"
                }
                onClick={() => onSelect(event)}
                title={error ?? undefined}
              >
                <KindDot kind={event.kind} />
                <span className="timeline__kind">{event.kind}</span>
                <span className="timeline__name">{callName(event)}</span>
                <span className="timeline__track">
                  {latency !== null && (
                    <span
                      className="timeline__bar"
                      style={{
                        display: "block",
                        width: `${(latency / slowest) * 100}%`,
                        background: eventKindChipColor(event.kind) ?? undefined,
                      }}
                    />
                  )}
                </span>
                <span className="timeline__time">
                  {error ? (
                    <span className="critical">failed</span>
                  ) : (
                    latency !== null && formatDuration(latency)
                  )}
                </span>
                <span className="timeline__seq">#{formatPosition(event)}</span>
              </button>
            );
          })}
        </div>
      ))}
    </div>
  );
}

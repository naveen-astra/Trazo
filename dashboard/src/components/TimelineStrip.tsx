import type { EventOut } from "../api/runApi";
import { callName } from "../lib/callLabel";
import { eventKindChipColor } from "../lib/eventKind";
import { formatPosition } from "../lib/eventOrder";
import { KindLegend } from "./Kind";

// The whole run on one line: a segment per event, kind-colored, in seq
// order. Segments are equal-width rather than duration-scaled on purpose —
// a run mixes three-second model calls with sub-millisecond bookkeeping, so
// a true time scale hides most events in invisible slivers. Equal widths
// keep it legible as what it is: a map of *what happened in what order*,
// clickable to jump. (The Timeline tab shows how long each call took.)

interface Props {
  events: EventOut[];
  selectedEventId: string | null;
  onSelect: (event: EventOut) => void;
}

export default function TimelineStrip({ events, selectedEventId, onSelect }: Props) {
  if (events.length === 0) return null;

  return (
    <div className="strip-row">
      <div className="strip" role="group" aria-label="Every event in this run, in order">
        {events.map((event) => {
          const name = callName(event);
          const label = `#${formatPosition(event)} ${event.kind}${name ? `, ${name}` : ""}`;
          return (
            <button
              key={event.event_id}
              type="button"
              className={
                event.event_id === selectedEventId ? "strip__seg strip__seg--on" : "strip__seg"
              }
              style={{ background: eventKindChipColor(event.kind) ?? undefined }}
              onClick={() => onSelect(event)}
              title={label}
              aria-label={label}
            />
          );
        })}
      </div>
      <KindLegend />
    </div>
  );
}

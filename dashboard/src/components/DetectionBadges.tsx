import type { DetectionOut, EventOut } from "../api/runApi";
import { detectionTitle } from "../lib/detectionTitle";
import { formatPosition } from "../lib/eventOrder";
import { severityTone } from "../lib/runStatus";
import Badge from "./Badge";
import { callName } from "../lib/callLabel";

interface DetectionBadgesProps {
  detections: DetectionOut[];
  events: EventOut[];
  onSelectEvent: (event: EventOut) => void;
}

// TRZ-P5-06 DoD: "badge appears live during injected-loop smoke". One row
// per raised detection, with the events that are its evidence: each opens
// that event's payload.
export default function DetectionBadges({
  detections,
  events,
  onSelectEvent,
}: DetectionBadgesProps) {
  if (detections.length === 0) return null;
  const byId = new Map(events.map((event) => [event.event_id, event]));

  return (
    <section className="card" aria-label="Incidents in this run">
      <ul className="incidents incidents--run">
        {detections.map((detection) => {
          const evidence = detection.evidence.flatMap((entry) => {
            const event = byId.get(String(entry.event_id));
            return event ? [event] : [];
          });
          return (
            <li key={detection.detection_id}>
              <span className="row">
                <span className="incidents__title">{detectionTitle(detection.detector)}</span>
                <Badge tone={severityTone(detection.severity)}>{detection.severity}</Badge>
              </span>
              {evidence.length > 0 && (
                <span className="row">
                  <span className="incidents__meta">Evidence</span>
                  {evidence.map((event) => (
                    <button
                      key={event.event_id}
                      type="button"
                      className="button button--small"
                      onClick={() => onSelectEvent(event)}
                    >
                      {callName(event) ?? event.kind} #{formatPosition(event)}
                    </button>
                  ))}
                </span>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}

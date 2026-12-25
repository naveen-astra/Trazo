import { useState } from "react";

import type { EventOut } from "../api/runApi";
import { KindDot } from "../components/Kind";
import { Loading, LoadError, PageHead } from "../components/Page";
import PayloadDrawer from "../components/PayloadDrawer";
import RunLink from "../components/RunLink";
import Time from "../components/Time";
import { useRecentEvents } from "../hooks/useCatalog";
import { callError } from "../lib/callError";
import { callLatency, callName } from "../lib/callLabel";
import { formatPosition } from "../lib/eventOrder";
import { formatDuration, NOT_RECORDED } from "../lib/format";

/** Step events say which step they open or close. */
function stepName(event: EventOut): string | null {
  const name = (event.payload as Record<string, unknown>).name;
  return event.kind.startsWith("step.") && typeof name === "string" ? name : null;
}

interface Props {
  /** Narrow the feed to one event kind (the Logs route passes
   * "sdk.diagnostic"); omitted shows the whole trace stream. */
  kind?: string;
  title: string;
  subtitle: string;
  emptyMessage: React.ReactNode;
}

/** Shared body for Traces and Logs: both are "newest events across every
 * run", differing only by kind filter, so they share one component
 * rather than two near-identical pages that could drift apart. */
export default function EventFeedPage({ kind, title, subtitle, emptyMessage }: Props) {
  const { data, isLoading, isError, error } = useRecentEvents({ kind, limit: 200 });
  const [drawerEvent, setDrawerEvent] = useState<EventOut | null>(null);
  const events = data?.events ?? [];

  return (
    <div className="page">
      <PageHead title={title} sub={subtitle} />

      {isError ? (
        <LoadError what={title.toLowerCase()} error={error} />
      ) : isLoading && !data ? (
        <Loading what={title.toLowerCase()} />
      ) : (
        <div className="card">
          {events.length === 0 ? (
            <div className="empty-state">{emptyMessage}</div>
          ) : (
            <div className="table-scroll table-scroll--tall">
              <table className="table">
                <thead>
                  <tr>
                    <th>Event</th>
                    <th>Name</th>
                    <th>Run</th>
                    <th className="table__num">Position</th>
                    <th className="table__num">Took</th>
                    <th className="table__num">When</th>
                  </tr>
                </thead>
                <tbody>
                  {events.map((event) => {
                    const failure = callError(event);
                    const latency = callLatency(event);
                    return (
                      <tr key={event.event_id}>
                        <td>
                          <button
                            type="button"
                            className="link-button table__mono"
                            onClick={() => setDrawerEvent(event)}
                          >
                            <KindDot kind={event.kind} />
                            {event.kind}
                          </button>
                        </td>
                        <td>
                          {callName(event) ?? stepName(event) ?? (
                            <span className="muted">{NOT_RECORDED}</span>
                          )}
                          {failure && (
                            <span className="critical" title={failure}>
                              {" "}
                              failed
                            </span>
                          )}
                        </td>
                        <td>
                          <RunLink runId={event.run_id} />
                        </td>
                        <td className="table__num">#{formatPosition(event)}</td>
                        <td className="table__num">
                          {latency === null ? NOT_RECORDED : formatDuration(latency)}
                        </td>
                        <td className="table__num">
                          <Time iso={event.ts} />
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {drawerEvent && <PayloadDrawer event={drawerEvent} onClose={() => setDrawerEvent(null)} />}
    </div>
  );
}

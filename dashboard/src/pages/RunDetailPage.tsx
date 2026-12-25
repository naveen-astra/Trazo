import { useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";

import { ApiError, type EventOut } from "../api/runApi";
import CopyButton from "../components/CopyButton";
import DetectionBadges from "../components/DetectionBadges";
import FlowGraph, { useZoom } from "../components/FlowGraph";
import { IconArrowLeft, IconPlay } from "../components/Icons";
import { Loading, LoadError, PageHead } from "../components/Page";
import PayloadDrawer from "../components/PayloadDrawer";
import PolicyDecisionsPanel from "../components/PolicyDecisionsPanel";
import RunTimeline from "../components/RunTimeline";
import StatTile, { Figures } from "../components/StatTile";
import StatusBadge from "../components/StatusBadge";
import StepInspector from "../components/StepInspector";
import Tabs from "../components/Tabs";
import TimelineStrip from "../components/TimelineStrip";
import { useProjectName } from "../hooks/useCatalog";
import { useDetections } from "../hooks/useDetections";
import { useLiveRunEvents } from "../hooks/useLiveRunEvents";
import { usePolicyDecisions } from "../hooks/usePolicyDecisions";
import { useRun } from "../hooks/useRun";
import { formatCost, formatCount, formatDateTime, formatDuration } from "../lib/format";
import { buildStepNodes } from "../lib/runGraph";

type View = "flow" | "timeline" | "logs";
const VIEWS: { id: View; label: string }[] = [
  { id: "flow", label: "Flow" },
  { id: "timeline", label: "Timeline" },
  { id: "logs", label: "Logs" },
];

const isMissing = (error: unknown) => error instanceof ApiError && error.status === 404;

// Run detail: the flow graph is the primary view — the run's control
// flow as steps with the calls each made — backed by the same live SSE
// stream that covers both a finished run's history and a running run's
// tail (useLiveRunEvents), so a run opened while in flight fills in as
// it executes.
export default function RunDetailPage() {
  const { runId = "" } = useParams<{ runId: string }>();
  const { data: run, isLoading, isError, error } = useRun(runId);
  const { events, connected } = useLiveRunEvents(runId);
  const { data: detectionsPage } = useDetections(runId, run?.status);
  const { data: policyDecisionsPage } = usePolicyDecisions(runId, run?.status);
  const projectName = useProjectName();
  const { zoom, controls: zoomControls } = useZoom();

  const [view, setView] = useState<View>("flow");
  const [selectedStepKey, setSelectedStepKey] = useState<string | null>(null);
  const [drawerEvent, setDrawerEvent] = useState<EventOut | null>(null);

  const nodes = useMemo(() => buildStepNodes(events), [events]);
  const selectedNode = nodes.find((node) => node.key === selectedStepKey) ?? nodes[0] ?? null;
  const diagnostics = useMemo(
    () => events.filter((event) => event.kind === "sdk.diagnostic"),
    [events],
  );

  const totals = (run?.totals ?? {}) as Record<string, unknown>;
  const stepAt = (index: number) => {
    const next = nodes[index];
    if (next) setSelectedStepKey(next.key);
  };

  return (
    <div className="page">
      <div>
        <Link to="/runs" className="page__back">
          <IconArrowLeft size={14} /> Runs
        </Link>
        <PageHead
          title={
            <span className="run-title">
              {run ? projectName(run.project_id) : "Run"}
              {run && <StatusBadge status={run.status} />}
            </span>
          }
          sub={
            <span className="run-id mono">
              {runId}
              <CopyButton value={runId} label="Copy run id" />
            </span>
          }
        >
          {run && run.status !== "running" && (
            <Link to={`/runs/${runId}/replay`} className="button button--primary">
              <IconPlay size={14} /> Open in Replay Studio
            </Link>
          )}
        </PageHead>
      </div>

      {isLoading && <Loading what="run" />}
      {isError && (
        <LoadError what="this run" error={isMissing(error) ? "No run has this id." : error} />
      )}

      {run && (
        <>
          <section className="card" aria-label="Summary">
            <Figures columns={7} small>
              <StatTile label="Started" value={formatDateTime(run.started_at)} />
              <StatTile label="Duration" value={formatDuration(totals.duration_ms)} />
              <StatTile label="Cost" value={formatCost(totals.cost_usd)} />
              <StatTile label="Events" value={formatCount(totals.events)} />
              <StatTile label="Model calls" value={formatCount(totals.llm_calls)} />
              <StatTile label="Tool calls" value={formatCount(totals.tool_calls)} />
              <StatTile label="Framework" value={run.framework} />
            </Figures>
            <TimelineStrip
              events={events}
              selectedEventId={drawerEvent?.event_id ?? null}
              onSelect={setDrawerEvent}
            />
          </section>

          <DetectionBadges
            detections={detectionsPage?.detections ?? []}
            events={events}
            onSelectEvent={setDrawerEvent}
          />

          <div className="detail-split">
            <div className="stack">
              <section className="card" style={{ overflow: "hidden" }}>
                <div className="card__head card__head--tabs">
                  <Tabs label="Run views" tabs={VIEWS} active={view} onChange={setView} />
                  {view === "flow" && nodes.length > 0 && zoomControls}
                </div>

                {view === "flow" &&
                  (events.length === 0 ? (
                    <div className="empty-state">
                      {connected ? "No events yet." : "Connecting to the event stream…"}
                    </div>
                  ) : (
                    <FlowGraph
                      nodes={nodes}
                      zoom={zoom}
                      selectedKey={selectedNode?.key ?? null}
                      onSelectStep={(node) => setSelectedStepKey(node.key)}
                      onSelectEvent={setDrawerEvent}
                    />
                  ))}

                {view === "timeline" &&
                  (events.length === 0 ? (
                    <div className="empty-state">No events yet.</div>
                  ) : (
                    <RunTimeline
                      events={events}
                      selectedEventId={drawerEvent?.event_id ?? null}
                      onSelect={setDrawerEvent}
                    />
                  ))}

                {view === "logs" &&
                  (diagnostics.length === 0 ? (
                    <div className="empty-state">
                      Nothing logged. The recorder writes here only when it has a problem to report,
                      such as dropped events.
                    </div>
                  ) : (
                    <RunTimeline
                      events={diagnostics}
                      selectedEventId={drawerEvent?.event_id ?? null}
                      onSelect={setDrawerEvent}
                    />
                  ))}
              </section>
              <PolicyDecisionsPanel decisions={policyDecisionsPage?.decisions ?? []} />
            </div>

            <StepInspector
              node={selectedNode}
              stepCount={nodes.length}
              onPrev={() => selectedNode && stepAt(selectedNode.index - 1)}
              onNext={() => selectedNode && stepAt(selectedNode.index + 1)}
              onSelectEvent={setDrawerEvent}
            />
          </div>
        </>
      )}

      {drawerEvent && <PayloadDrawer event={drawerEvent} onClose={() => setDrawerEvent(null)} />}
    </div>
  );
}

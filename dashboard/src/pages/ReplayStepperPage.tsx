import { useEffect, useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";

import { isBlobRef, type EventOut } from "../api/runApi";
import CopyButton from "../components/CopyButton";
import DivergenceReport from "../components/DivergenceReport";
import ForksPanel from "../components/ForksPanel";
import {
  IconArrowLeft,
  IconPause,
  IconPlay,
  IconSkipBack,
  IconStepBack,
  IconStepForward,
} from "../components/Icons";
import { KindDot } from "../components/Kind";
import { Loading, LoadError, PageHead } from "../components/Page";
import PayloadDrawer, { BlobField } from "../components/PayloadDrawer";
import Time from "../components/Time";
import { useProjectName } from "../hooks/useCatalog";
import { useReplayBundle } from "../hooks/useReplayBundle";
import { useReplayReport } from "../hooks/useReplayReport";
import { useRun } from "../hooks/useRun";
import { callName } from "../lib/callLabel";
import { formatPosition } from "../lib/eventOrder";
import { plural } from "../lib/format";
import { buildStepNodes, type StepNode } from "../lib/runGraph";

const AUTOPLAY_INTERVAL_MS = 1100;

interface StateDiffEntry {
  key: string;
  status: "added" | "removed" | "changed" | "unchanged";
  before: unknown;
  after: unknown;
}

// A flat, top-level-key diff — enough for typical agent state dicts (a
// handful of top-level fields); not a recursive/structural diff.
function diffState(before: unknown, after: unknown): StateDiffEntry[] {
  const beforeObj = (before && typeof before === "object" ? before : {}) as Record<string, unknown>;
  const afterObj = (after && typeof after === "object" ? after : {}) as Record<string, unknown>;
  const keys = [...new Set([...Object.keys(beforeObj), ...Object.keys(afterObj)])].sort();

  return keys.map((key) => {
    const hasBefore = key in beforeObj;
    const hasAfter = key in afterObj;
    const beforeVal = beforeObj[key];
    const afterVal = afterObj[key];
    let status: StateDiffEntry["status"] = "unchanged";
    if (!hasBefore) status = "added";
    else if (!hasAfter) status = "removed";
    else if (JSON.stringify(beforeVal) !== JSON.stringify(afterVal)) status = "changed";
    return { key, status, before: beforeVal, after: afterVal };
  });
}

function snapshot(node: StepNode, which: "state_before" | "state_after"): unknown {
  const event = which === "state_before" ? node.started : node.finished;
  if (!event) return undefined;
  return (event.payload as Record<string, unknown>)[which];
}

function StateSide({ label, state }: { label: string; state: unknown }) {
  if (isBlobRef(state)) {
    return (
      <div>
        <div className="section-label">{label}</div>
        <BlobField field={label} sha256={state.$blob} />
      </div>
    );
  }
  return (
    <div>
      <div className="section-label">{label}</div>
      <pre className="code-block">{JSON.stringify(state, null, 2)}</pre>
    </div>
  );
}

function StepStateDiff({ node }: { node: StepNode }) {
  const before = snapshot(node, "state_before");
  const after = snapshot(node, "state_after");

  if (isBlobRef(before) || isBlobRef(after)) {
    return (
      <div className="card__body stack">
        <StateSide label="Before" state={before} />
        <StateSide label="After" state={after} />
      </div>
    );
  }

  const entries = diffState(before, after);
  if (entries.length === 0) {
    return <div className="empty-state">No state recorded for this step.</div>;
  }

  return (
    <div className="table-scroll">
      <table className="diff-table">
        <thead>
          <tr>
            <th>Key</th>
            <th>Before</th>
            <th>After</th>
          </tr>
        </thead>
        <tbody>
          {entries.map((entry) => (
            <tr key={entry.key} className={`diff-row--${entry.status}`}>
              <td>
                <span className="mono">{entry.key}</span>
                <span className="diff-table__status">{entry.status}</span>
              </td>
              <td>
                <pre>{JSON.stringify(entry.before, null, 2)}</pre>
              </td>
              <td>
                <pre>{JSON.stringify(entry.after, null, 2)}</pre>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// TRZ-P6-07: bundle-driven step list, state before/after diff, boundary
// events inline, with transport controls that walk the recorded steps.
//
// "Play" advances the *viewer* through steps already recorded in the
// bundle — it is not re-driving the agent. A live replay session runs
// inside the SDK's own Python process (`trazo replay <run_id>`), not
// behind this API; this page is a read-only viewer over what a bundle
// already holds (REPLAY_ENGINE.md §4).
export default function ReplayStepperPage() {
  const { runId = "" } = useParams<{ runId: string }>();
  const { data: bundle, isLoading, isError, error } = useReplayBundle(runId);
  const { data: report, isLoading: reportLoading } = useReplayReport(runId);
  const { data: run } = useRun(runId);
  const projectName = useProjectName();
  const [index, setIndex] = useState(0);
  const [playing, setPlaying] = useState(false);
  const [drawerEvent, setDrawerEvent] = useState<EventOut | null>(null);

  const steps = useMemo(() => (bundle ? buildStepNodes(bundle.events) : []), [bundle]);
  const lastIndex = Math.max(0, steps.length - 1);
  const current = steps[Math.min(index, lastIndex)];
  const verifyCommand = `trazo verify ${runId}`;

  useEffect(() => {
    if (!playing) return;
    if (index >= lastIndex) {
      setPlaying(false);
      return;
    }
    const timer = setTimeout(() => setIndex(index + 1), AUTOPLAY_INTERVAL_MS);
    return () => clearTimeout(timer);
  }, [playing, index, lastIndex]);

  /** Every move the reader makes stops playback. */
  function goTo(next: number) {
    setPlaying(false);
    setIndex(Math.min(lastIndex, Math.max(0, next)));
  }

  return (
    <div className="page">
      <div>
        <Link to={`/runs/${runId}`} className="page__back">
          <IconArrowLeft size={14} /> {run ? projectName(run.project_id) : "Run"}
        </Link>
        <PageHead
          title="Replay Studio"
          sub={
            <span className="run-id mono">
              {runId}
              <CopyButton value={runId} label="Copy run id" />
            </span>
          }
        />
      </div>

      {isLoading && <Loading what="replay" />}
      {isError && <LoadError what="this replay" error={error} />}

      {bundle && steps.length === 0 && (
        <div className="card">
          <div className="empty-state">No steps recorded for this run.</div>
        </div>
      )}

      {current && (
        <>
          <section className="card" aria-label="Playback">
            <div className="transport">
              <button
                type="button"
                className="button button--icon"
                onClick={() => goTo(0)}
                disabled={index === 0}
                aria-label="First step"
              >
                <IconSkipBack />
              </button>
              <button
                type="button"
                className="button button--icon"
                onClick={() => goTo(index - 1)}
                disabled={index === 0}
                aria-label="Previous step"
              >
                <IconStepBack />
              </button>
              <button
                type="button"
                className="button button--primary"
                onClick={() => {
                  // At the end, play means play again.
                  if (!playing && index >= lastIndex) setIndex(0);
                  setPlaying(!playing);
                }}
                disabled={lastIndex === 0}
              >
                {playing ? <IconPause size={14} /> : <IconPlay size={14} />}
                {playing ? "Pause" : "Play"}
              </button>
              <button
                type="button"
                className="button button--icon"
                onClick={() => goTo(index + 1)}
                disabled={index >= lastIndex}
                aria-label="Next step"
              >
                <IconStepForward />
              </button>
              <span className="transport__where" aria-live="polite">
                Step {index + 1} of {steps.length}
              </span>
            </div>

            {/* One segment a step: click anywhere to jump there. */}
            <div
              className="scrubber"
              role="slider"
              aria-label="Replay position"
              aria-valuemin={1}
              aria-valuemax={steps.length}
              aria-valuenow={index + 1}
              aria-valuetext={`Step ${index + 1}, ${current.name}`}
              tabIndex={0}
              onKeyDown={(event) => {
                const target = {
                  ArrowRight: index + 1,
                  ArrowLeft: index - 1,
                  Home: 0,
                  End: lastIndex,
                }[event.key];
                if (target === undefined) return;
                event.preventDefault();
                goTo(target);
              }}
              onClick={(event) => {
                const box = event.currentTarget.getBoundingClientRect();
                goTo(Math.floor(((event.clientX - box.left) / box.width) * steps.length));
              }}
            >
              {steps.map((step, i) => (
                <span
                  key={step.key}
                  title={step.name}
                  className={
                    i === index
                      ? "scrubber__seg scrubber__seg--on"
                      : i < index
                        ? "scrubber__seg scrubber__seg--done"
                        : "scrubber__seg"
                  }
                />
              ))}
            </div>
            <div className="scrubber__ends">
              <span>{steps[0]?.name}</span>
              <span>{steps[lastIndex]?.name}</span>
            </div>
          </section>

          <div className="detail-split">
            <section className="card" style={{ overflow: "hidden" }}>
              <div className="card__head">
                <h2 className="card__title">{current.name}</h2>
                <span className="card__note">{plural(current.boundaries.length, "call")}</span>
              </div>
              {current.boundaries.length > 0 && (
                <div className="timeline--plain" style={{ paddingBottom: 14 }}>
                  {current.boundaries.map((event) => (
                    <button
                      key={event.event_id}
                      type="button"
                      className="timeline__event"
                      onClick={() => setDrawerEvent(event)}
                    >
                      <KindDot kind={event.kind} />
                      <span className="timeline__kind">{event.kind}</span>
                      <span className="timeline__name">{callName(event)}</span>
                      <span className="timeline__seq">#{formatPosition(event)}</span>
                    </button>
                  ))}
                </div>
              )}
              <StepStateDiff node={current} />
            </section>

            <aside className="inspector">
              <div className="inspector__head">
                <h2 className="inspector__title">Steps</h2>
              </div>
              <ol className="step-rail">
                {steps.map((step, i) => (
                  <li key={step.key}>
                    <button
                      type="button"
                      className={i === index ? "rail-item rail-item--active" : "rail-item"}
                      aria-current={i === index ? "step" : undefined}
                      onClick={() => goTo(i)}
                    >
                      <span className="rail-item__idx">{i + 1}</span>
                      {step.name}
                    </button>
                  </li>
                ))}
              </ol>
            </aside>
          </div>
        </>
      )}

      <section className="card">
        <div className="card__head">
          <h2 className="card__title">Divergence report</h2>
          {report && (
            <span className="card__note">
              Verified <Time iso={report.verified_at} />
            </span>
          )}
        </div>
        {reportLoading ? (
          <p className="empty-state empty-state--start">Loading&hellip;</p>
        ) : report ? (
          <DivergenceReport report={report} />
        ) : (
          <div className="card__body">
            <p className="page__note">
              This run has not been verified yet. Verifying runs your agent&apos;s own code against
              the recording, so it happens on your machine, not in the browser. The result appears
              here.
            </p>
            <div className="command">
              <code className="code-block">{verifyCommand}</code>
              <CopyButton value={verifyCommand} label="Copy verify command" />
            </div>
          </div>
        )}
      </section>

      <section className="card" style={{ overflow: "hidden" }}>
        <div className="card__head">
          <h2 className="card__title">Forks</h2>
        </div>
        <ForksPanel runId={runId} />
      </section>

      {drawerEvent && <PayloadDrawer event={drawerEvent} onClose={() => setDrawerEvent(null)} />}
    </div>
  );
}

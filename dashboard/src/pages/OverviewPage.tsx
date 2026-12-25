import type { ReactNode } from "react";
import { Link } from "react-router-dom";

import type { RunOut } from "../api/runApi";
import Badge from "../components/Badge";
import RankedBars, { type RankedItem } from "../components/charts/RankedBars";
import RunsOverTimeChart from "../components/charts/RunsOverTimeChart";
import { SegmentedControl } from "../components/Controls";
import { IconArrowRight } from "../components/Icons";
import { Loading, LoadError, PageHead } from "../components/Page";
import RunLink from "../components/RunLink";
import StatTile, { Figures } from "../components/StatTile";
import StatusBadge from "../components/StatusBadge";
import Time from "../components/Time";
import { useDetectionsFeed, useModels, useProjectName, useTools } from "../hooks/useCatalog";
import { useRuns } from "../hooks/useRuns";
import { useStats } from "../hooks/useStats";
import { detectionTitle } from "../lib/detectionTitle";
import { RANGE_OPTIONS, useFilters } from "../lib/filters";
import { formatCost, formatDuration, NOT_RECORDED, plural } from "../lib/format";
import { severityTone } from "../lib/runStatus";

const RUNS_SHOWN = 8;
const INCIDENTS_SHOWN = 6;
const RANKED_SHOWN = 4;
// The model and tool rollups take no filters: they cover the latest calls.
const RECENT_CALLS = "Latest calls, all projects";

function Panel({
  title,
  note,
  to,
  empty,
  children,
}: {
  title: string;
  /** What the panel covers, where the page's own filters do not apply. */
  note?: string;
  to?: string;
  /** Said in place of the content when there is none; undefined while that
   * is not known yet. */
  empty: string | null | undefined;
  children: ReactNode;
}) {
  return (
    <section className="card">
      <div className="card__head">
        <div>
          <h2 className="card__title">{title}</h2>
          {note && <p className="card__note">{note}</p>}
        </div>
        {to && (
          <Link to={to} className="more-link" aria-label={`View all: ${title}`}>
            View all <IconArrowRight size={14} />
          </Link>
        )}
      </div>
      {empty === undefined ? (
        <div className="card__body">
          <div className="skeleton" style={{ height: 120 }} />
        </div>
      ) : empty ? (
        <p className="empty-state empty-state--start">{empty}</p>
      ) : (
        children
      )}
    </section>
  );
}

function RecentRuns({ runs }: { runs: RunOut[] }) {
  const projectName = useProjectName();
  return (
    <div className="table-scroll">
      <table className="table">
        <thead>
          <tr>
            <th>Project</th>
            <th>Run</th>
            <th>Status</th>
            <th className="table__num">Duration</th>
            <th className="table__num">Cost</th>
            <th className="table__num">Started</th>
          </tr>
        </thead>
        <tbody>
          {runs.map((run) => (
            <tr key={run.run_id}>
              <td className="table__main">{projectName(run.project_id)}</td>
              <td>
                <RunLink runId={run.run_id} />
              </td>
              <td>
                <StatusBadge status={run.status} />
              </td>
              <td className="table__num">{formatDuration(run.totals.duration_ms)}</td>
              <td className="table__num">{formatCost(run.totals.cost_usd)}</td>
              <td className="table__num">
                <Time iso={run.started_at} />
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** The largest few, with everything after them added up on one line. */
function costBars(items: RankedItem[]): RankedItem[] {
  const spending = items.filter((item) => item.value > 0);
  if (spending.length <= RANKED_SHOWN + 1) return spending;
  const rest = spending.slice(RANKED_SHOWN);
  const value = rest.reduce((sum, item) => sum + item.value, 0);
  return [
    ...spending.slice(0, RANKED_SHOWN),
    { key: "other", name: `${rest.length} others`, value, shown: formatCost(value) },
  ];
}

export default function OverviewPage() {
  const { project, range, setRange } = useFilters();
  const { data: stats, isLoading, isError, error } = useStats({ days: range.days, project });
  const { data: runsPage } = useRuns(project ? { project } : {});
  const { data: incidentFeed } = useDetectionsFeed({ project, limit: INCIDENTS_SHOWN });
  const { data: modelsPage } = useModels();
  const { data: toolsPage } = useTools();
  const projectName = useProjectName();

  const head = (
    <PageHead title="Overview" sub={project ? projectName(project) : "All projects"}>
      <SegmentedControl
        label="Period"
        value={range.label}
        onChange={(label) =>
          setRange(RANGE_OPTIONS.find((option) => option.label === label) ?? range)
        }
        options={RANGE_OPTIONS.map(({ label }) => ({
          value: label,
          label: label.replace(/^Last /, "").replace(/^./, (first) => first.toUpperCase()),
        }))}
      />
    </PageHead>
  );

  if (isLoading && !stats) {
    return (
      <div className="page">
        {head}
        <Loading what="overview" />
      </div>
    );
  }
  if (isError || !stats) {
    return (
      <div className="page">
        {head}
        <LoadError what="the overview" error={error} />
      </div>
    );
  }

  const runs = (runsPage?.runs ?? []).slice(0, RUNS_SHOWN);
  const incidents = incidentFeed?.detections ?? [];
  const projects = costBars(
    stats.cost_by_project.map((entry) => ({
      key: entry.project_id,
      name: projectName(entry.project_id),
      value: entry.cost_usd,
      shown: formatCost(entry.cost_usd),
      detail: plural(entry.runs, "run"),
    })),
  );
  const models = costBars(
    (modelsPage?.models ?? []).map((model) => ({
      key: `${model.provider}/${model.model}`,
      name: model.model,
      value: model.cost_usd,
      shown: formatCost(model.cost_usd),
      detail: `${plural(model.calls, "call")}, ${formatDuration(model.avg_latency_ms)} on average`,
    })),
  );
  const failingTools = (toolsPage?.tools ?? [])
    .filter((tool) => tool.errors > 0)
    .sort((a, b) => b.errors - a.errors)
    .slice(0, RANKED_SHOWN)
    .map((tool) => ({
      key: tool.tool_name,
      name: tool.tool_name,
      value: tool.errors,
      shown: String(tool.errors),
      detail: `of ${plural(tool.calls, "call")}`,
    }));

  return (
    <div className="page">
      {head}

      <section className="card">
        <Figures columns={6}>
          <StatTile
            label="Runs"
            value={stats.total_runs.toLocaleString()}
            delta={stats.deltas.runs_pct}
            foot={`${stats.active_runs} running now`}
          />
          <StatTile
            label="Success rate"
            value={stats.success_rate_pct === null ? NOT_RECORDED : `${stats.success_rate_pct}%`}
            foot="ended without failing"
          />
          <StatTile
            label="Failed or blocked"
            value={stats.failed_runs.toLocaleString()}
            delta={stats.deltas.failed_runs_pct}
            riseIsGood={false}
          />
          <StatTile
            label="Median duration"
            value={formatDuration(stats.duration_p50_ms)}
            foot={`95% within ${formatDuration(stats.duration_p95_ms)}`}
          />
          <StatTile
            label="Cost"
            value={formatCost(stats.total_cost_usd)}
            delta={stats.deltas.cost_pct}
            foot={`${formatCost(stats.avg_cost_per_run_usd)} a run`}
          />
          <StatTile
            label="Policy denials"
            value={stats.policy_denials.toLocaleString()}
            foot="including escalations"
          />
        </Figures>
        <div className="chart">
          <div className="chart__head">
            <h2 className="card__title">Runs per day</h2>
            <div className="legend">
              <span>
                <span className="swatch" style={{ background: "var(--fill-critical)" }} />
                Failed or blocked
              </span>
              <span>
                <span className="swatch" style={{ background: "var(--chart-ink)" }} />
                All other runs
              </span>
            </div>
          </div>
          <RunsOverTimeChart daily={stats.daily} days={range.days} />
        </div>
      </section>

      <div className="grid-2">
        <Panel
          title="Recent runs"
          to="/runs"
          empty={
            runsPage &&
            (runs.length === 0 ? "No runs yet. Record an agent with the SDK to see it here." : null)
          }
        >
          <RecentRuns runs={runs} />
        </Panel>
        <Panel
          title="Recent incidents"
          to="/incidents"
          empty={incidentFeed && (incidents.length === 0 ? "No incidents raised." : null)}
        >
          <ul className="incidents">
            {incidents.map((detection) => (
              <li key={detection.detection_id}>
                <span className="incidents__title">{detectionTitle(detection.detector)}</span>
                <Badge tone={severityTone(detection.severity)}>{detection.severity}</Badge>
                <span className="incidents__meta">
                  <RunLink runId={detection.run_id} />
                </span>
                <span className="incidents__meta" style={{ textAlign: "right" }}>
                  <Time iso={detection.raised_at} />
                </span>
              </li>
            ))}
          </ul>
        </Panel>
      </div>

      <div className="grid-3">
        <Panel
          title="Cost by project"
          note="In this period"
          empty={projects.length === 0 ? "No cost recorded in this period." : null}
        >
          <RankedBars items={projects} />
        </Panel>
        <Panel
          title="Cost by model"
          note={RECENT_CALLS}
          to="/models"
          empty={modelsPage && (models.length === 0 ? "No model cost recorded yet." : null)}
        >
          <RankedBars items={models} />
        </Panel>
        <Panel
          title="Failing tools"
          note={RECENT_CALLS}
          to="/tools"
          empty={toolsPage && (failingTools.length === 0 ? "No tool has failed recently." : null)}
        >
          <RankedBars items={failingTools} critical />
        </Panel>
      </div>
    </div>
  );
}

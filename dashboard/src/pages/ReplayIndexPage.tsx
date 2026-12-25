import { Link } from "react-router-dom";

import { IconPlay } from "../components/Icons";
import { Loading, LoadError, PageHead } from "../components/Page";
import RunLink from "../components/RunLink";
import StatusBadge from "../components/StatusBadge";
import Time from "../components/Time";
import { useProjectName } from "../hooks/useCatalog";
import { useRuns } from "../hooks/useRuns";
import { useFilters } from "../lib/filters";
import { formatCount, formatDuration } from "../lib/format";

// Replay Studio needs a run to replay, so the nav entry lands here: pick
// one. Only finished runs are offered — a replay bundle is the record of
// a completed run, and re-driving one still in flight would race the
// events still being written.
export default function ReplayIndexPage() {
  const { project } = useFilters();
  const { data, isLoading, isError, error } = useRuns(project ? { project } : {});
  const projectName = useProjectName();

  const runs = (data?.runs ?? []).filter((run) => run.status !== "running");

  return (
    <div className="page">
      <PageHead title="Replay Studio" sub="Pick a finished run to step through." />

      {isError ? (
        <LoadError what="runs" error={error} />
      ) : isLoading && !data ? (
        <Loading what="runs" />
      ) : (
        <div className="card">
          {runs.length === 0 ? (
            <div className="empty-state">
              No finished runs to replay yet. <Link to="/runs">See all runs</Link>
            </div>
          ) : (
            <div className="table-scroll">
              <table className="table">
                <thead>
                  <tr>
                    <th>Project</th>
                    <th>Run</th>
                    <th>Status</th>
                    <th>Framework</th>
                    <th className="table__num">Events</th>
                    <th className="table__num">Duration</th>
                    <th className="table__num">Started</th>
                    <th className="table__num">
                      <span className="visually-hidden">Replay</span>
                    </th>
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
                      <td>{run.framework}</td>
                      <td className="table__num">{formatCount(run.totals.events)}</td>
                      <td className="table__num">{formatDuration(run.totals.duration_ms)}</td>
                      <td className="table__num">
                        <Time iso={run.started_at} />
                      </td>
                      <td className="table__num">
                        <Link
                          className="button button--small"
                          to={`/runs/${run.run_id}/replay`}
                          aria-label={`Replay ${run.run_id}`}
                        >
                          <IconPlay size={12} /> Replay
                        </Link>
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}
    </div>
  );
}

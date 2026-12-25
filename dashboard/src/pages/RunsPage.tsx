import { useEffect, useState } from "react";

import { listRuns, type RunOut } from "../api/runApi";
import { SegmentedControl } from "../components/Controls";
import { Loading, LoadError, PageHead } from "../components/Page";
import RunLink from "../components/RunLink";
import StatusBadge from "../components/StatusBadge";
import Time from "../components/Time";
import { useProjectName } from "../hooks/useCatalog";
import { useRuns } from "../hooks/useRuns";
import { useFilters } from "../lib/filters";
import { formatCost, formatCount, formatDuration, plural } from "../lib/format";

// The real run.finished status enum (EVENTS.md) plus "running"/"stale"
// (RunRow.status) — not invented values.
const STATUSES = ["running", "ok", "error", "blocked", "cancelled", "stale"];
const STATUS_OPTIONS = [
  { value: "", label: "All" },
  ...STATUSES.map((status) => ({
    value: status,
    label: status === "ok" ? "OK" : status.charAt(0).toUpperCase() + status.slice(1),
  })),
];

// Runs list (TRZ-P2-07): rollups + status + live badge, GET /v1/runs, now
// wired to the shared project filter, a status filter, and "Load more"
// pagination via the API's own cursor (both existed server-side and were
// never consumed here). The first page stays on the live, SSE-refreshed
// `useRuns` query; pages beyond that are fetched imperatively and
// appended — keeping the live page live while "more" stays static until
// the filters change is simpler than trying to make the whole
// accumulated list re-fetch coherently. No client-side sort: with
// pagination in play, a sort would silently only reorder whatever page
// happens to be loaded.
export default function RunsPage() {
  const { project } = useFilters();
  const [status, setStatus] = useState<string>("");
  const [extraRuns, setExtraRuns] = useState<RunOut[]>([]);
  // null = "haven't paginated yet, follow the live first page's cursor";
  // a string/undefined past that point is owned by loadMore, so a live
  // SSE refresh of page 1 can't quietly reset how far the user has paged.
  const [manualCursor, setManualCursor] = useState<string | null | undefined>(null);
  const [loadingMore, setLoadingMore] = useState(false);
  const projectName = useProjectName();

  const { data, isLoading, isError, error } = useRuns({
    project: project || undefined,
    status: status || undefined,
  });

  // Filters changed: the accumulated "more" pages belong to the old
  // filter and must not linger under the new one.
  useEffect(() => {
    setExtraRuns([]);
    setManualCursor(null);
  }, [project, status]);

  const nextCursor = manualCursor !== null ? manualCursor : data?.next_cursor;

  async function loadMore() {
    if (!nextCursor) return;
    setLoadingMore(true);
    try {
      const page = await listRuns({
        project: project || undefined,
        status: status || undefined,
        cursor: nextCursor,
      });
      setExtraRuns((prev) => [...prev, ...page.runs]);
      setManualCursor(page.next_cursor ?? undefined);
    } finally {
      setLoadingMore(false);
    }
  }

  // De-duped by run_id: page 1 keeps refreshing live off the head of the
  // list while extraRuns is a static snapshot from further back, so a run
  // near the page-1/page-2 boundary can legitimately appear in both after
  // new runs shift the keyset window.
  const seen = new Set<string>();
  const runs = [...(data?.runs ?? []), ...extraRuns].filter((run) => {
    if (seen.has(run.run_id)) return false;
    seen.add(run.run_id);
    return true;
  });

  return (
    <div className="page">
      <PageHead
        title="Runs"
        sub={data && `${nextCursor ? "Newest " : ""}${plural(runs.length, "run")}`}
      >
        <SegmentedControl
          label="Status"
          value={status}
          onChange={setStatus}
          options={STATUS_OPTIONS}
        />
      </PageHead>

      {isError ? (
        <LoadError what="runs" error={error} />
      ) : isLoading && !data ? (
        <Loading what="runs" />
      ) : (
        <div className="card">
          {runs.length === 0 ? (
            <div className="empty-state">
              {status
                ? `No runs with the status "${status}".`
                : "No runs yet. Record an agent with the SDK and it will appear here."}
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
                    <th className="table__num">Model calls</th>
                    <th className="table__num">Tool calls</th>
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
                      <td>{run.framework}</td>
                      <td className="table__num">{formatCount(run.totals.events)}</td>
                      <td className="table__num">{formatCount(run.totals.llm_calls)}</td>
                      <td className="table__num">{formatCount(run.totals.tool_calls)}</td>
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
          )}
        </div>
      )}

      {nextCursor && (
        <div>
          <button
            type="button"
            className="button"
            onClick={() => void loadMore()}
            disabled={loadingMore}
          >
            {loadingMore ? "Loading…" : "Load more"}
          </button>
        </div>
      )}
    </div>
  );
}

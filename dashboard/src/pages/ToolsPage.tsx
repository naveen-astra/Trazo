import Badge from "../components/Badge";
import { SortHeader } from "../components/Controls";
import { Loading, LoadError, PageHead } from "../components/Page";
import Time from "../components/Time";
import { useTools } from "../hooks/useCatalog";
import { useSort } from "../hooks/useSort";
import { formatCount, formatDuration, plural } from "../lib/format";

type SortKey = "calls" | "errors" | "avg_latency_ms" | "p95_latency_ms";

// Per-tool rollup from GET /v1/tools — derived server-side from recent
// tool.call events, so the numbers match what the timeline shows.
export default function ToolsPage() {
  const { data, isError, error } = useTools();
  const { header, sort } = useSort<SortKey>("calls");

  return (
    <div className="page">
      <PageHead
        title="Tools"
        sub={data && `The last ${plural(data.window_events, "tool call")}, all projects`}
      />

      {isError ? (
        <LoadError what="tools" error={error} />
      ) : !data ? (
        <Loading what="tools" />
      ) : (
        <div className="card">
          {data.tools.length === 0 ? (
            <div className="empty-state">
              No tool calls recorded yet. Wrap a function in{" "}
              <code className="mono">@trace_tool</code>, or run an agent through a supported
              framework.
            </div>
          ) : (
            <div className="table-scroll">
              <table className="table">
                <thead>
                  <tr>
                    <th>Tool</th>
                    <th>Effect</th>
                    <SortHeader {...header("calls")}>Calls</SortHeader>
                    <SortHeader {...header("errors")}>Failed</SortHeader>
                    <SortHeader {...header("avg_latency_ms")}>Average time</SortHeader>
                    <SortHeader {...header("p95_latency_ms")}>95th percentile</SortHeader>
                    <th className="table__num">Last used</th>
                  </tr>
                </thead>
                <tbody>
                  {sort(data.tools).map((tool) => (
                    <tr key={tool.tool_name}>
                      <td className="table__main">{tool.tool_name}</td>
                      <td>
                        <Badge tone={tool.side_effect_class === "read" ? "neutral" : "warning"}>
                          {tool.side_effect_class}
                        </Badge>
                      </td>
                      <td className="table__num">{formatCount(tool.calls)}</td>
                      <td className="table__num">
                        <span className={tool.errors > 0 ? "critical" : undefined}>
                          {formatCount(tool.errors)}
                        </span>
                      </td>
                      <td className="table__num">{formatDuration(tool.avg_latency_ms)}</td>
                      <td className="table__num">{formatDuration(tool.p95_latency_ms)}</td>
                      <td className="table__num">
                        <Time iso={tool.last_used} />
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

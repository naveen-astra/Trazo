import { SortHeader } from "../components/Controls";
import { Loading, LoadError, PageHead } from "../components/Page";
import Time from "../components/Time";
import { useModels } from "../hooks/useCatalog";
import { useSort } from "../hooks/useSort";
import { formatCost, formatCount, formatDuration, plural } from "../lib/format";

type SortKey =
  "calls" | "cost_usd" | "tokens_in" | "tokens_out" | "p50_latency_ms" | "p95_latency_ms";

// Per-(provider, model) rollup from GET /v1/models — the standard
// LLM-ops "where is the money going" view, derived server-side from
// recent llm.call events. Starts sorted by spend, not volume, since cost
// is what this page exists to answer.
export default function ModelsPage() {
  const { data, isError, error } = useModels();
  const { header, sort } = useSort<SortKey>("cost_usd");

  return (
    <div className="page">
      <PageHead
        title="Models"
        sub={data && `The last ${plural(data.window_events, "model call")}, all projects`}
      />

      {isError ? (
        <LoadError what="models" error={error} />
      ) : !data ? (
        <Loading what="models" />
      ) : (
        <div className="card">
          {data.models.length === 0 ? (
            <div className="empty-state">
              No model calls recorded yet. Each one adds its cost, tokens and time here.
            </div>
          ) : (
            <div className="table-scroll">
              <table className="table">
                <thead>
                  <tr>
                    <th>Model</th>
                    <th>Provider</th>
                    <SortHeader {...header("cost_usd")}>Cost</SortHeader>
                    <SortHeader {...header("calls")}>Calls</SortHeader>
                    <SortHeader {...header("tokens_in")}>Tokens in</SortHeader>
                    <SortHeader {...header("tokens_out")}>Tokens out</SortHeader>
                    <SortHeader {...header("p50_latency_ms")}>Median time</SortHeader>
                    <SortHeader {...header("p95_latency_ms")}>95th percentile</SortHeader>
                    <th className="table__num">Last used</th>
                  </tr>
                </thead>
                <tbody>
                  {sort(data.models).map((model) => (
                    <tr key={`${model.provider}/${model.model}`}>
                      <td className="table__main">{model.model}</td>
                      <td>{model.provider}</td>
                      <td className="table__num">{formatCost(model.cost_usd)}</td>
                      <td className="table__num">{formatCount(model.calls)}</td>
                      <td className="table__num">{formatCount(model.tokens_in)}</td>
                      <td className="table__num">{formatCount(model.tokens_out)}</td>
                      <td className="table__num">{formatDuration(model.p50_latency_ms)}</td>
                      <td className="table__num">{formatDuration(model.p95_latency_ms)}</td>
                      <td className="table__num">
                        <Time iso={model.last_used} />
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

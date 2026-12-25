import { SortHeader } from "../components/Controls";
import { Loading, LoadError, PageHead } from "../components/Page";
import Time from "../components/Time";
import { useAgents } from "../hooks/useCatalog";
import { useSort } from "../hooks/useSort";
import { formatCount, plural } from "../lib/format";

// Per-agent rollup from GET /v1/agents. The endpoint reports
// `unattributed_events` alongside on purpose: only an adapter that can
// name the acting agent sets agent_id (CrewAI's does, per role; the
// LangGraph adapter leaves it null because a graph node isn't an agent
// identity), so an empty table means "nothing attributed", not "nothing
// ran" — and this page says so rather than looking broken.
export default function AgentsPage() {
  const { data, isError, error } = useAgents();
  const { header, sort } = useSort<"events" | "runs">("events");

  return (
    <div className="page">
      <PageHead
        title="Agents"
        sub={
          data && `Named agents in the last ${plural(data.window_events, "event")}, all projects`
        }
      />

      {isError ? (
        <LoadError what="agents" error={error} />
      ) : !data ? (
        <Loading what="agents" />
      ) : (
        <>
          <div className="card">
            {data.agents.length === 0 ? (
              <div className="empty-state">
                No recent event names the agent behind it. CrewAI runs name one per role; LangGraph
                runs do not, because a graph node is a step, not an agent.
              </div>
            ) : (
              <div className="table-scroll">
                <table className="table">
                  <thead>
                    <tr>
                      <th>Agent</th>
                      <SortHeader {...header("events")}>Events</SortHeader>
                      <SortHeader {...header("runs")}>Runs</SortHeader>
                      <th className="table__num">Last seen</th>
                    </tr>
                  </thead>
                  <tbody>
                    {sort(data.agents).map((agent) => (
                      <tr key={agent.agent_id}>
                        <td className="table__main">{agent.agent_id}</td>
                        <td className="table__num">{formatCount(agent.events)}</td>
                        <td className="table__num">{formatCount(agent.runs)}</td>
                        <td className="table__num">
                          <Time iso={agent.last_seen} />
                        </td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </div>
          {data.agents.length > 0 && data.unattributed_events > 0 && (
            <p className="page__note">
              {formatCount(data.unattributed_events)} of those events name no agent and are not
              counted here.
            </p>
          )}
        </>
      )}
    </div>
  );
}

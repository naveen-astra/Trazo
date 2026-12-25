import { useState } from "react";

import Badge from "../components/Badge";
import { SegmentedControl, Select } from "../components/Controls";
import { Loading, LoadError, PageHead } from "../components/Page";
import RunLink from "../components/RunLink";
import { usePolicyDecisionsFeed } from "../hooks/useCatalog";
import { useFilters } from "../lib/filters";
import { formatDuration, NOT_RECORDED, plural } from "../lib/format";
import { decisionTone } from "../lib/runStatus";

const DECISION_OPTIONS = [
  { value: "", label: "All" },
  { value: "allow", label: "Allow" },
  { value: "deny", label: "Deny" },
  { value: "escalate", label: "Escalate" },
];
const FEED_LIMIT = 100;

// Fleet-wide policy-decision feed, GET /v1/policy-decisions — distinct
// from the Overview's mini-widget: this page needs enough rows and real
// filters to actually audit governance activity.
export default function PolicyPage() {
  const { project } = useFilters();
  const [decision, setDecision] = useState("");
  const [policyId, setPolicyId] = useState("");
  const { data, isError, error } = usePolicyDecisionsFeed({
    project: project || undefined,
    decision: decision || undefined,
    policyId: policyId || undefined,
    limit: FEED_LIMIT,
  });
  // Policy ids are arbitrary (defined by whatever .rego bundles are
  // loaded), so there's no fixed enum to offer — the filter lists what the
  // feed holds without the policy filter, so choosing one keeps the rest.
  const { data: unfiltered } = usePolicyDecisionsFeed({
    project: project || undefined,
    decision: decision || undefined,
    limit: FEED_LIMIT,
  });
  const policyIds = [
    ...new Set([policyId, ...(unfiltered?.decisions ?? []).map((d) => d.policy_id)]),
  ]
    .filter(Boolean)
    .sort();

  const decisions = data?.decisions ?? [];
  const refused = decisions.filter((d) => d.decision !== "allow").length;
  const filtered = decision !== "" || policyId !== "";

  return (
    <div className="page">
      <PageHead
        title="Policy"
        sub={
          data &&
          `${decisions.length === FEED_LIMIT ? "Newest " : ""}${plural(decisions.length, "decision")}, ${refused} denied or escalated`
        }
      >
        <Select label="Policy" value={policyId} onChange={setPolicyId}>
          <option value="">All policies</option>
          {policyIds.map((id) => (
            <option key={id} value={id}>
              {id}
            </option>
          ))}
        </Select>
        <SegmentedControl
          label="Decision"
          value={decision}
          onChange={setDecision}
          options={DECISION_OPTIONS}
        />
      </PageHead>

      {isError ? (
        <LoadError what="policy decisions" error={error} />
      ) : !data ? (
        <Loading what="policy decisions" />
      ) : (
        <div className="card">
          {decisions.length === 0 ? (
            <div className="empty-state">
              {filtered ? (
                "No decisions match these filters."
              ) : (
                <>
                  No policy decisions recorded. Set{" "}
                  <code className="mono">TRAZO_POLICY_MODE=enforce</code> to check each governed
                  action before it runs.
                </>
              )}
            </div>
          ) : (
            <div className="table-scroll">
              <table className="table">
                <thead>
                  <tr>
                    <th>Decision</th>
                    <th>Policy</th>
                    <th>Action</th>
                    <th>Reason</th>
                    <th>Run</th>
                    <th>Mode</th>
                    <th className="table__num">Took</th>
                  </tr>
                </thead>
                <tbody>
                  {decisions.map((d) => (
                    <tr key={d.decision_id}>
                      <td>
                        <Badge tone={decisionTone(d.decision)}>{d.decision}</Badge>
                      </td>
                      <td className="table__main">{d.policy_id || NOT_RECORDED}</td>
                      <td className="table__mono">{d.action_kind}</td>
                      <td className="table__text">
                        {d.reasons.join("; ") || <span className="muted">{NOT_RECORDED}</span>}
                      </td>
                      <td>
                        <RunLink runId={d.run_id} />
                      </td>
                      <td>{d.mode}</td>
                      <td className="table__num">{formatDuration(d.eval_ms)}</td>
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

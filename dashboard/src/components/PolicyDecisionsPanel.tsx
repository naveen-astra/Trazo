import type { PolicyDecisionOut } from "../api/runApi";
import { decisionTone } from "../lib/runStatus";
import Badge from "./Badge";

interface PolicyDecisionsPanelProps {
  decisions: PolicyDecisionOut[];
}

// TRZ-P6-05 DoD: "Deny visible in UI with policy id + reasons". Reasons
// are always shown inline, not behind a toggle -- a deny/escalate is exactly
// the moment a reader needs the "why" without an extra click.
export default function PolicyDecisionsPanel({ decisions }: PolicyDecisionsPanelProps) {
  if (decisions.length === 0) return null;

  return (
    <section className="card">
      <div className="card__head">
        <h2 className="card__title">Policy decisions</h2>
        <span className="card__note">{decisions.length}</span>
      </div>
      <div className="table-scroll">
        <table className="table">
          <thead>
            <tr>
              <th>Decision</th>
              <th>Policy</th>
              <th>Action</th>
              <th>Reason</th>
            </tr>
          </thead>
          <tbody>
            {decisions.map((decision) => (
              <tr key={decision.decision_id}>
                <td>
                  <Badge tone={decisionTone(decision.decision)}>{decision.decision}</Badge>
                </td>
                <td className="table__main">{decision.policy_id}</td>
                <td className="table__mono">{decision.action_kind}</td>
                <td className="table__text">
                  {decision.reasons.join("; ") || <span className="muted">None given</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </section>
  );
}

import { IconCheck } from "./Icons";
import Badge from "./Badge";
import StatTile, { Figures } from "./StatTile";

// Matches trazo verify <run_id> --json's exact output shape
// (sdk/src/trazo/cli/replay.py's _report_summary/_divergence_summary) --
// hand-written here for the same reason ReplayBundle is in runApi.ts: no
// HTTP endpoint serves this today (a replay session runs inside the
// SDK's own Python process, not behind FastAPI), so there's no OpenAPI
// schema to generate a type from.
export interface DivergenceDetail {
  kind: string;
  reason: string;
  expected_seq?: number | null;
  expected_event_id?: string | null;
  expected_fingerprint?: string | null;
  live_fingerprint: string;
}

export interface DivergenceReportData {
  boundary_fidelity: number;
  state_fidelity: number;
  matched: number;
  reordered: number;
  divergences: DivergenceDetail[];
  replay_overhead?: number | null;
}

const percent = (fraction: number) => `${(fraction * 100).toFixed(1)}%`;

/** TRZ-P6-07 DoD: "renders a divergence report fixture" -- the fidelity
 * headline (REPLAY_ENGINE.md §5) plus every divergence's expected-vs-live
 * fingerprint, the exact thing a reader debugging a broken replay needs. */
export default function DivergenceReport({ report }: { report: DivergenceReportData }) {
  const overhead = report.replay_overhead;
  return (
    <div className="divergence-report">
      <Figures columns={overhead == null ? 4 : 5} small>
        <StatTile label="Call fidelity" value={percent(report.boundary_fidelity)} />
        <StatTile label="State fidelity" value={percent(report.state_fidelity)} />
        <StatTile label="Matched calls" value={String(report.matched)} />
        <StatTile label="Reordered calls" value={String(report.reordered)} />
        {overhead != null && <StatTile label="Replay overhead" value={`${overhead.toFixed(2)}×`} />}
      </Figures>

      {report.divergences.length === 0 ? (
        <p className="verdict">
          <IconCheck /> The replay matched the recording. No divergences.
        </p>
      ) : (
        <ul className="divergence-report__list">
          {report.divergences.map((divergence, index) => (
            <li key={index} className="divergence-report__item">
              <span className="row">
                <Badge tone="critical">{divergence.kind}</Badge>
                {divergence.reason}
              </span>
              <dl className="divergence-report__fingerprints">
                <div>
                  <dt>
                    Expected
                    {divergence.expected_seq != null && ` at #${divergence.expected_seq}`}
                  </dt>
                  <dd title={divergence.expected_event_id ?? undefined}>
                    {divergence.expected_fingerprint ?? "nothing recorded"}
                  </dd>
                </div>
                <div>
                  <dt>Got</dt>
                  <dd>{divergence.live_fingerprint}</dd>
                </div>
              </dl>
            </li>
          ))}
        </ul>
      )}
    </div>
  );
}

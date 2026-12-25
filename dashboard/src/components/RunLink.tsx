import { Link } from "react-router-dom";

import { shortId } from "../lib/format";

/** A run's id, shortened to stay readable in a table; the whole id is on
 * hover and on the run's own page. */
export default function RunLink({ runId }: { runId: string }) {
  return (
    <Link className="table__mono" to={`/runs/${runId}`} title={runId}>
      {shortId(runId)}
    </Link>
  );
}

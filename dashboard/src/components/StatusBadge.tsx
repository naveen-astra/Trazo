import { runTone } from "../lib/runStatus";
import Badge from "./Badge";

/** A run's status. A run still in progress pulses. */
export default function StatusBadge({ status }: { status: string }) {
  return <Badge tone={runTone(status)}>{status}</Badge>;
}

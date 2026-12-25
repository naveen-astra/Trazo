import type { EventOut } from "../api/runApi";

/** What a call was made to: the tool, the model, or the memory store. Null
 * for events that are not calls. */
export function callName(event: EventOut): string | null {
  const payload = event.payload as Record<string, unknown>;
  const field =
    event.kind === "tool.call"
      ? payload.tool_name
      : event.kind === "llm.call"
        ? payload.model
        : event.kind.startsWith("memory.")
          ? payload.store
          : undefined;
  return typeof field === "string" ? field : null;
}

export function callLatency(event: EventOut): number | null {
  const latency = (event.payload as Record<string, unknown>).latency_ms;
  return typeof latency === "number" ? latency : null;
}

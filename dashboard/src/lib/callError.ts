import type { EventOut } from "../api/runApi";

/** How a model or tool call failed, on one line, or null if it did not. */
export function callError(event: EventOut): string | null {
  const error = (event.payload as Record<string, unknown>).error;
  if (typeof error !== "object" || error === null) return null;
  const { type, message } = error as { type?: unknown; message?: unknown };
  const name = String(type ?? "Error")
    .split(".")
    .pop();
  return `${name}: ${String(message ?? "")}`;
}

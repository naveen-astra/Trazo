// One place for how numbers and times read, so a duration or a cost looks the
// same on every page.

export const NOT_RECORDED = "—";

export function formatDuration(ms: unknown): string {
  if (typeof ms !== "number" || !Number.isFinite(ms)) return NOT_RECORDED;
  if (ms < 1) return "<1 ms";
  if (ms < 1000) return `${Math.round(ms)} ms`;
  if (ms < 60_000) return `${(ms / 1000).toFixed(2)} s`;
  const seconds = Math.round(ms / 1000);
  return `${Math.floor(seconds / 60)}m ${String(seconds % 60).padStart(2, "0")}s`;
}

/** Dollars. A single call often costs well under a cent, so amounts below a
 * dollar keep four decimals. */
export function formatCost(usd: unknown): string {
  if (typeof usd !== "number" || !Number.isFinite(usd)) return NOT_RECORDED;
  if (usd === 0) return "$0.00";
  if (usd < 1) return `$${usd.toFixed(4)}`;
  return `$${usd.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
}

export function formatCount(value: unknown): string {
  return typeof value === "number" ? value.toLocaleString() : NOT_RECORDED;
}

export function plural(count: number, noun: string): string {
  return `${count.toLocaleString()} ${noun}${count === 1 ? "" : "s"}`;
}

/** "run_01MAN5T…YGPV": enough of an id to tell two apart by eye. */
export function shortId(id: string): string {
  return id.length <= 18 ? id : `${id.slice(0, 11)}…${id.slice(-4)}`;
}

/** "25 Dec, 18:53": for places too narrow for the full date and time. */
export function formatDateTime(iso: string): string {
  return new Date(iso).toLocaleString(undefined, {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
}

export function formatRelative(iso: string, now = Date.now()): string {
  const seconds = Math.round((now - new Date(iso).getTime()) / 1000);
  if (seconds < 45) return "just now";
  const minutes = Math.round(seconds / 60);
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.round(minutes / 60);
  if (hours < 24) return `${hours} h ago`;
  const days = Math.round(hours / 24);
  return days === 1 ? "yesterday" : `${days} days ago`;
}

import { useEffect, useRef, useState } from "react";

import type { StatsDailyPoint } from "../../api/runApi";
import { formatCost } from "../../lib/format";

// One column per day, failed runs stacked on the rest. The API lists only the
// days that had runs, so days are placed on a real calendar here: a quiet
// weekend shows as a gap instead of silently closing up.

const HEIGHT = 210;
const PAD = { top: 6, bottom: 26, left: 34 };
const DAY_MS = 86_400_000;
const MAX_COLUMN = 24;
const LABEL_SPACE = 92;

const dayNumber = (date: string) => Math.round(Date.parse(`${date}T00:00:00Z`) / DAY_MS);
const isoDay = (day: number) => new Date(day * DAY_MS).toISOString().slice(0, 10);

function dayLabel(day: number, withWeekday = false): string {
  return new Date(day * DAY_MS).toLocaleDateString(undefined, {
    day: "numeric",
    month: "short",
    weekday: withWeekday ? "short" : undefined,
    timeZone: "UTC",
  });
}

function calendar(daily: StatsDailyPoint[], days: number | undefined): StatsDailyPoint[] {
  const byDate = new Map(daily.map((point) => [point.date, point]));
  const known = daily.map((point) => dayNumber(point.date));
  const today = Math.floor(Date.now() / DAY_MS);
  const last = Math.max(today, ...known);
  const first = Math.min(...known, days ? last - days + 1 : last);
  return Array.from({ length: last - first + 1 }, (_, i) => {
    const date = isoDay(first + i);
    return byDate.get(date) ?? { date, runs: 0, failed_runs: 0, cost_usd: 0 };
  });
}

/** Whole-number gridlines at a step of 1, 2 or 5 times a power of ten. */
function countTicks(max: number): number[] {
  const rough = Math.max(1, max / 4);
  const power = 10 ** Math.floor(Math.log10(rough));
  const step = [1, 2, 5, 10].map((m) => m * power).find((s) => s >= rough) ?? 10 * power;
  const ticks = [0];
  while ((ticks[ticks.length - 1] ?? 0) < max) ticks.push(ticks.length * step);
  return ticks;
}

/** A column with its top corners rounded and its foot square. */
function column(x: number, y: number, width: number, height: number): string {
  const r = Math.min(3, width / 2, height);
  return `M${x},${y + height}V${y + r}Q${x},${y} ${x + r},${y}H${x + width - r}Q${x + width},${y} ${x + width},${y + r}V${y + height}Z`;
}

interface Props {
  daily: StatsDailyPoint[];
  /** The window being shown, or undefined for all time. */
  days?: number;
}

export default function RunsOverTimeChart({ daily, days }: Props) {
  const box = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(0);
  const [active, setActive] = useState<number | null>(null);
  const empty = daily.length === 0;

  useEffect(() => {
    const node = box.current;
    if (!node) return;
    const observer = new ResizeObserver(() => setWidth(node.clientWidth));
    observer.observe(node);
    return () => observer.disconnect();
  }, [empty]);

  if (empty) return <div className="empty-state">No runs in this period.</div>;

  const points = calendar(daily, days);
  const innerW = Math.max(0, width - PAD.left);
  const innerH = HEIGHT - PAD.top - PAD.bottom;
  const ticks = countTicks(Math.max(...points.map((p) => p.runs)));
  const top = ticks[ticks.length - 1] || 1;
  const slot = innerW / points.length;
  const barW = Math.max(1, Math.min(MAX_COLUMN, slot > 6 ? slot * 0.68 : slot - 1));
  const y = (value: number) => PAD.top + innerH * (1 - value / top);
  const centre = (i: number) => PAD.left + slot * (i + 0.5);
  const labelEvery = Math.max(1, Math.ceil(LABEL_SPACE / Math.max(slot, 1)));
  const shown = active === null ? undefined : points[active];

  return (
    <div
      ref={box}
      style={{ position: "relative" }}
      onMouseLeave={() => setActive(null)}
      onMouseMove={(event) => {
        const x = event.clientX - event.currentTarget.getBoundingClientRect().left - PAD.left;
        const i = Math.floor(x / slot);
        setActive(i >= 0 && i < points.length ? i : null);
      }}
    >
      <svg
        height={HEIGHT}
        role="img"
        aria-label="Runs per day. Use the left and right arrow keys to read each day."
        tabIndex={0}
        onBlur={() => setActive(null)}
        onKeyDown={(event) => {
          const move = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
          if (!move) return;
          event.preventDefault();
          setActive((i) =>
            i === null ? points.length - 1 : Math.min(points.length - 1, Math.max(0, i + move)),
          );
        }}
      >
        {ticks.map((tick) => (
          <g key={tick}>
            <line
              x1={PAD.left}
              x2={width}
              y1={y(tick)}
              y2={y(tick)}
              stroke={tick === 0 ? "var(--border-strong)" : "var(--grid)"}
            />
            <text x={PAD.left - 10} y={y(tick)} textAnchor="end" dominantBaseline="middle">
              {tick}
            </text>
          </g>
        ))}
        {active !== null && (
          <rect
            x={PAD.left + slot * active}
            y={PAD.top}
            width={slot}
            height={innerH}
            fill="var(--text-primary)"
            opacity="0.06"
          />
        )}
        {width > 0 &&
          points.map((point, i) => {
            const x = centre(i) - barW / 2;
            const base = y(0);
            const failedH = base - y(point.failed_runs);
            const okH = base - y(point.runs - point.failed_runs);
            // A gap in the panel's own colour keeps the two parts distinct.
            const gap = failedH > 0 && okH > 4 ? 2 : 0;
            return (
              <g key={point.date}>
                {okH > 0 &&
                  (failedH > 0 ? (
                    <rect
                      x={x}
                      y={base - okH + gap}
                      width={barW}
                      height={okH - gap}
                      fill="var(--chart-ink)"
                    />
                  ) : (
                    <path d={column(x, base - okH, barW, okH)} fill="var(--chart-ink)" />
                  ))}
                {failedH > 0 && (
                  <path
                    d={column(x, base - okH - failedH, barW, failedH)}
                    fill="var(--fill-critical)"
                  />
                )}
              </g>
            );
          })}
        {points.map((point, i) =>
          // Counted back from today, which is always labelled.
          (points.length - 1 - i) % labelEvery === 0 && centre(i) > PAD.left + 14 ? (
            <text
              key={point.date}
              x={Math.min(centre(i), width - 22)}
              y={HEIGHT - 6}
              textAnchor="middle"
            >
              {dayLabel(dayNumber(point.date))}
            </text>
          ) : null,
        )}
      </svg>

      {shown && active !== null && (
        <div
          className="tooltip"
          role="status"
          style={
            centre(active) > width / 2
              ? { top: 0, right: width - centre(active) + slot / 2 + 10 }
              : { top: 0, left: centre(active) + slot / 2 + 10 }
          }
        >
          <div className="tooltip__title">{dayLabel(dayNumber(shown.date), true)}</div>
          <div className="tooltip__row">
            <span className="swatch" style={{ background: "var(--chart-ink)" }} />
            All other runs<b>{shown.runs - shown.failed_runs}</b>
          </div>
          <div className="tooltip__row">
            <span className="swatch" style={{ background: "var(--fill-critical)" }} />
            Failed or blocked<b>{shown.failed_runs}</b>
          </div>
          <div className="tooltip__row">
            <span className="swatch swatch--none" style={{ visibility: "hidden" }} />
            Cost<b>{formatCost(shown.cost_usd)}</b>
          </div>
        </div>
      )}
    </div>
  );
}

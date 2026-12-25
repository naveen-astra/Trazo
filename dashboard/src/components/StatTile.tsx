import type { ReactNode } from "react";

/** A ruled row of figures. */
export function Figures({
  columns,
  small = false,
  children,
}: {
  columns: number;
  small?: boolean;
  children: ReactNode;
}) {
  const names = ["figures"];
  if (columns === 6) names.push("figures--six");
  if (small) names.push("figures--small");
  return (
    <dl
      className={names.join(" ")}
      style={{ "--columns": columns, margin: 0 } as React.CSSProperties}
    >
      {children}
    </dl>
  );
}

interface StatTileProps {
  label: string;
  value: string;
  /** Percent change from the previous window of the same length. Null means
   * there was none to compare with, which is left out, not shown as 0%. */
  delta?: number | null;
  /** Whether a rise is good news. Left out, a change is neither. */
  riseIsGood?: boolean;
  foot?: string;
}

export default function StatTile({ label, value, delta, riseIsGood, foot }: StatTileProps) {
  return (
    <div className="figure">
      <dt className="figure__label">{label}</dt>
      <dd style={{ margin: 0 }}>
        <span className="figure__value" title={value}>
          {value}
        </span>
        {(foot || typeof delta === "number") && (
          <div className="figure__foot">
            {foot}
            {foot && typeof delta === "number" && " · "}
            {typeof delta === "number" && <Delta percent={delta} riseIsGood={riseIsGood} />}
          </div>
        )}
      </dd>
    </div>
  );
}

function Delta({ percent, riseIsGood }: { percent: number; riseIsGood?: boolean }) {
  if (Math.abs(percent) < 0.05) return <>no change</>;
  const up = percent > 0;
  const color =
    riseIsGood === undefined
      ? undefined
      : up === riseIsGood
        ? "var(--status-good)"
        : "var(--status-critical)";
  return (
    <span style={{ color, whiteSpace: "nowrap" }} title="Compared with the period before">
      {up ? "up" : "down"} {Math.abs(percent).toFixed(0)}%
    </span>
  );
}

export interface RankedItem {
  key: string;
  name: string;
  value: number;
  /** The value as it should read, e.g. "$4.21". */
  shown: string;
  detail?: string;
}

/** Largest first, each bar measured against the largest. Every value is
 * printed, so the bars only have to show the proportions. */
export default function RankedBars({
  items,
  critical = false,
}: {
  items: RankedItem[];
  critical?: boolean;
}) {
  const largest = Math.max(...items.map((item) => item.value), 0) || 1;
  return (
    <ol className="ranked">
      {items.map((item) => (
        <li key={item.key}>
          <div className="ranked__line">
            <span className="ranked__name" title={item.name}>
              {item.name}
            </span>
            <span className="ranked__value">{item.shown}</span>
          </div>
          <div className="ranked__track" aria-hidden>
            {item.value > 0 && (
              <div
                className={critical ? "ranked__fill ranked__fill--critical" : "ranked__fill"}
                style={{ width: `${(item.value / largest) * 100}%` }}
              />
            )}
          </div>
          {item.detail && <div className="ranked__detail">{item.detail}</div>}
        </li>
      ))}
    </ol>
  );
}

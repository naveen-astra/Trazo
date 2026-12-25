import { useState } from "react";

import type { Direction } from "../components/Controls";

/** Client-side column sort for the catalog tables. Their endpoints return
 * the whole window in one response, so sorting it here is always complete. */
export function useSort<K extends string>(initial: K) {
  const [key, setKey] = useState<K>(initial);
  const [direction, setDirection] = useState<Direction>("desc");

  return {
    /** Props for the SortHeader of one column. */
    header: (column: K) => ({
      active: column === key,
      direction,
      onSort: () => {
        setDirection(column === key && direction === "desc" ? "asc" : "desc");
        setKey(column);
      },
    }),
    sort: <T extends Record<K, number>>(rows: T[]): T[] =>
      [...rows].sort((a, b) => (direction === "desc" ? b[key] - a[key] : a[key] - b[key])),
  };
}

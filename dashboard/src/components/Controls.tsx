import type { ReactNode } from "react";

import { IconChevronDown } from "./Icons";

export interface Option<T extends string> {
  value: T;
  label: string;
}

/** A few exclusive choices, all visible at once. */
export function SegmentedControl<T extends string>({
  label,
  value,
  options,
  onChange,
}: {
  label: string;
  value: T;
  options: Option<T>[];
  onChange: (value: T) => void;
}) {
  return (
    <div className="segmented" role="radiogroup" aria-label={label}>
      {options.map((option) => (
        <button
          key={option.value}
          type="button"
          role="radio"
          aria-checked={value === option.value}
          className={
            value === option.value ? "segmented__btn segmented__btn--active" : "segmented__btn"
          }
          onClick={() => onChange(option.value)}
        >
          {option.label}
        </button>
      ))}
    </div>
  );
}

/** A native select in the dashboard's clothes. */
export function Select({
  label,
  value,
  onChange,
  title,
  children,
}: {
  label: string;
  value: string;
  onChange: (value: string) => void;
  title?: string;
  children: ReactNode;
}) {
  return (
    <span className="select-wrap" title={title}>
      <select
        className="select"
        aria-label={label}
        value={value}
        onChange={(event) => onChange(event.target.value)}
      >
        {children}
      </select>
      <IconChevronDown size={14} />
    </span>
  );
}

export type Direction = "asc" | "desc";

/** A table heading that sorts its column. */
export function SortHeader({
  active,
  direction,
  onSort,
  children,
}: {
  active: boolean;
  direction: Direction;
  onSort: () => void;
  children: string;
}) {
  return (
    <th
      className="table__num"
      aria-sort={active ? (direction === "desc" ? "descending" : "ascending") : "none"}
    >
      <button type="button" className={active ? "sort sort--on" : "sort"} onClick={onSort}>
        <span className="sort__arrow" aria-hidden>
          {active ? (direction === "desc" ? "▼" : "▲") : ""}
        </span>
        {children}
      </button>
    </th>
  );
}

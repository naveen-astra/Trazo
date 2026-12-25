import type { ReactNode } from "react";

import { IconAlert } from "./Icons";

interface PageHeadProps {
  title: ReactNode;
  sub?: ReactNode;
  /** Filters and actions, on the right. */
  children?: ReactNode;
}

export function PageHead({ title, sub, children }: PageHeadProps) {
  return (
    <div className="page__head">
      <div>
        <h1 className="page__title">{title}</h1>
        {sub && <p className="page__sub">{sub}</p>}
      </div>
      {children && <div className="page__tools">{children}</div>}
    </div>
  );
}

/** Holds the page's shape while its first answer is on the way. */
export function Loading({ what }: { what: string }) {
  return (
    <div role="status" className="stack">
      <span className="visually-hidden">Loading {what}</span>
      <div className="skeleton" style={{ height: 96 }} />
      <div className="skeleton" style={{ height: 320 }} />
    </div>
  );
}

export function LoadError({ what, error }: { what: string; error: unknown }) {
  return (
    <div className="error-state" role="alert">
      <IconAlert />
      <div>
        <strong>Could not load {what}</strong>
        <p className="error-state__detail">
          {error instanceof Error ? error.message : String(error)}
        </p>
      </div>
    </div>
  );
}

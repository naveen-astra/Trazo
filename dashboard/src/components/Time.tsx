import { formatRelative, NOT_RECORDED } from "../lib/format";

/** How long ago, with the exact time on hover. */
export default function Time({ iso }: { iso: string | null | undefined }) {
  if (!iso) return <>{NOT_RECORDED}</>;
  return (
    <time dateTime={iso} title={new Date(iso).toLocaleString()}>
      {formatRelative(iso)}
    </time>
  );
}

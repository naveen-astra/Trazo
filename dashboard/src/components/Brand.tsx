/** A run in one stroke: the line it follows, and a call branching off it.
 * It also happens to be a T. */
export default function BrandMark({ size = 20 }: { size?: number }) {
  return (
    <svg width={size} height={size} viewBox="0 0 24 24" aria-hidden>
      <path
        d="M4 5h16M12 5v8"
        fill="none"
        stroke="currentColor"
        strokeWidth="3.4"
        strokeLinecap="round"
      />
      <circle cx="12" cy="19" r="3.1" fill="currentColor" />
    </svg>
  );
}

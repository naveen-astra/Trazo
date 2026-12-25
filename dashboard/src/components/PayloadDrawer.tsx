import { useEffect, useRef, useState } from "react";

import { blobUrl, isBlobRef, type EventOut } from "../api/runApi";
import { callError } from "../lib/callError";
import { callName } from "../lib/callLabel";
import { formatPosition } from "../lib/eventOrder";
import CopyButton from "./CopyButton";
import { IconClose } from "./Icons";
import { KindIcon } from "./Kind";

interface BlobFieldProps {
  field: string;
  sha256: string;
}

export function BlobField({ field, sha256 }: BlobFieldProps) {
  const [content, setContent] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const fetchBlob = () => {
    setLoading(true);
    setError(null);
    fetch(blobUrl(sha256))
      .then((response) => {
        if (!response.ok) {
          throw new Error(`HTTP ${response.status}`);
        }
        return response.text();
      })
      .then(setContent)
      .catch((err: unknown) => setError(err instanceof Error ? err.message : String(err)))
      .finally(() => setLoading(false));
  };

  return (
    <div className="blob-field">
      <span>
        <strong>{field}</strong> is stored separately because of its size.
      </span>
      {content === null ? (
        <button
          type="button"
          className="button button--small"
          onClick={fetchBlob}
          disabled={loading}
        >
          {loading ? "Loading…" : "Load it"}
        </button>
      ) : (
        <pre className="code-block">{content}</pre>
      )}
      {error && <p className="critical">{error}</p>}
    </div>
  );
}

// A single retrieved document, as MemoryInspector renders it -- results
// is typed `Any` server-side (EVENTS.md §2.3's memory.read), and this
// demo corpus's own shape is a plain list[str] (no per-doc score), so
// both a bare string and a {document, score} object are handled.
interface RetrievedDoc {
  document: string;
  score: number | null;
}

function normalizeRetrievedDocs(results: unknown): RetrievedDoc[] | null {
  if (!Array.isArray(results)) {
    return null;
  }
  return results.map((entry) => {
    if (typeof entry === "string") {
      return { document: entry, score: null };
    }
    if (typeof entry === "object" && entry !== null) {
      const record = entry as Record<string, unknown>;
      const document = record.document ?? record.text ?? record.content;
      const score = record.score ?? record.distance;
      return {
        document: typeof document === "string" ? document : JSON.stringify(entry),
        score: typeof score === "number" ? score : null,
      };
    }
    return { document: String(entry), score: null };
  });
}

interface MemoryInspectorProps {
  event: EventOut;
}

/** TRZ-P6-06: a structured view of one memory.read boundary -- query, k,
 * and every retrieved document (with its score, when the store reports
 * one) -- instead of making a reader parse the raw JSON payload below. */
function MemoryInspector({ event }: MemoryInspectorProps) {
  const payload = event.payload as Record<string, unknown>;
  const query = payload.query;
  const k = payload.k;
  const docs = isBlobRef(payload.results) ? null : normalizeRetrievedDocs(payload.results);

  return (
    <section>
      <div className="section-label">Query{typeof k === "number" ? `, top ${k}` : ""}</div>
      <pre className="code-block">{typeof query === "string" ? query : JSON.stringify(query)}</pre>
      <div className="section-label" style={{ marginTop: 12 }}>
        Documents returned
      </div>
      {docs === null ? (
        <p className="muted">Stored separately because of their size. Load them below.</p>
      ) : docs.length === 0 ? (
        <p className="muted">None.</p>
      ) : (
        <ol className="memory-docs">
          {docs.map((doc, index) => (
            <li key={index}>
              <span>{doc.document}</span>
              {doc.score !== null && (
                <span className="memory-docs__score" title="Similarity score">
                  {doc.score.toFixed(3)}
                </span>
              )}
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}

interface PayloadDrawerProps {
  event: EventOut;
  onClose: () => void;
}

/** Full event payload, with a fetch button for any offloaded (>32KB,
 * EVENTS.md §1) field instead of the raw `{"$blob": sha256}` placeholder.
 * memory.read additionally gets a structured MemoryInspector view above
 * the raw payload (TRZ-P6-06). */
export default function PayloadDrawer({ event, onClose }: PayloadDrawerProps) {
  const error = callError(event);
  const name = callName(event);
  const payload = JSON.stringify(event.payload, null, 2);
  const blobFields = Object.entries(event.payload).filter(([, value]) => isBlobRef(value));
  const closeButton = useRef<HTMLButtonElement>(null);

  // Move into the drawer on opening, and back to what opened it on closing.
  useEffect(() => {
    const opener = document.activeElement;
    closeButton.current?.focus();
    return () => {
      if (opener instanceof HTMLElement) opener.focus();
    };
  }, []);

  useEffect(() => {
    const onKeyDown = (key: KeyboardEvent) => {
      if (key.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [onClose]);

  return (
    <div className="payload-drawer" role="dialog" aria-label={`payload for ${event.kind}`}>
      <div className="payload-drawer__head">
        <KindIcon kind={event.kind} />
        <div style={{ minWidth: 0, flex: 1 }}>
          <h2>{event.kind}</h2>
          <p className="muted">
            {name && `${name}, `}#{formatPosition(event)}, {new Date(event.ts).toLocaleString()}
          </p>
        </div>
        <button
          ref={closeButton}
          type="button"
          className="button button--icon button--quiet"
          onClick={onClose}
          aria-label="Close"
        >
          <IconClose size={18} />
        </button>
      </div>
      {error && <p className="payload-drawer__error">failed: {error}</p>}
      {event.kind === "memory.read" && <MemoryInspector event={event} />}
      {blobFields.map(([field, value]) => (
        <BlobField key={field} field={field} sha256={(value as { $blob: string }).$blob} />
      ))}
      <section>
        <div className="section-label">
          Payload
          <CopyButton value={payload} label="Copy payload" />
        </div>
        <pre className="code-block">{payload}</pre>
      </section>
    </div>
  );
}

import { useState } from "react";

import type { ForkCall, ForkOut, ForkSummary } from "../api/runApi";
import { useFork, useForks } from "../hooks/useForks";
import { eventKindChipColor } from "../lib/eventKind";
import CopyButton from "./CopyButton";

const STATUS_COLOR: Record<string, string> = {
  finished: "var(--status-good)",
  stopped: "var(--status-warning)",
  error: "var(--status-critical)",
};

const SOURCE_LABEL: Record<ForkCall["source"], string> = {
  recorded: "as recorded",
  changed: "changed",
  live: "real call",
  denied: "denied by policy",
  blocked: "not allowed",
};

const SOURCE_COLOR: Partial<Record<ForkCall["source"], string>> = {
  denied: "var(--status-critical)",
  blocked: "var(--status-warning)",
};

function asText(value: unknown): string {
  return typeof value === "string" ? value : (JSON.stringify(value, null, 2) ?? "");
}

/** The telling part of a call's inputs: for a chat, the last message. */
function asked(inputs: Record<string, unknown>): unknown {
  const value = inputs.args ?? inputs.messages_in ?? inputs;
  const last: unknown = Array.isArray(value) ? value[value.length - 1] : undefined;
  if (typeof last !== "object" || last === null) return value;
  return (last as Record<string, unknown>).content || last;
}

/** What a call returned. The field's name depends on the kind; a kind that
 * returns nothing (memory.write) has none of them. */
function answered(call: ForkCall): unknown {
  return call.result?.response ?? call.result?.result ?? call.result?.results;
}

function KindDot({ kind }: { kind: string }) {
  const color = eventKindChipColor(kind);
  return (
    <span
      className="chip__dot"
      style={color ? { background: color } : { border: "1px solid var(--text-muted)" }}
    />
  );
}

function StatusLabel({ status }: { status: string }) {
  return (
    <span className="badge" style={{ color: STATUS_COLOR[status] ?? "var(--text-muted)" }}>
      <span className="badge__dot" />
      {status}
    </span>
  );
}

/** What a call returned, or how it failed. */
function Outcome({ value, error }: { value: unknown; error?: string | null }) {
  return (
    <pre className="code-block" style={error ? { color: "var(--status-critical)" } : undefined}>
      {error ?? asText(value)}
    </pre>
  );
}

function CallDetail({ call }: { call: ForkCall }) {
  const result = answered(call);
  return (
    <li className="fork-call">
      <div className="fork-call__head">
        <KindDot kind={call.kind} />
        <span className="timeline__kind">{call.kind}</span>
        <span className="mono">{call.name}</span>
        <span className="fork-call__source" style={{ color: SOURCE_COLOR[call.source] }}>
          {SOURCE_LABEL[call.source]}
        </span>
      </div>
      <pre className="code-block">{asText(asked(call.inputs ?? {}))}</pre>
      {call.error ? (
        <Outcome value={null} error={call.error} />
      ) : (
        result != null && (
          <>
            <div className="inspector__section-label">returned</div>
            <pre className="code-block">{asText(result)}</pre>
          </>
        )
      )}
    </li>
  );
}

/** The calls after the changed one, with each stretch the change did not
 * affect folded into a line: what differs is what the fork is for. */
function CallsAfterChange({ calls }: { calls: ForkCall[] }) {
  const after = calls.slice(calls.findIndex((call) => call.source === "changed") + 1);
  if (after.length === 0) return <p className="muted">Nothing more.</p>;

  const groups: ForkCall[][] = [];
  for (const call of after) {
    const group = groups[groups.length - 1];
    if (call.source === "recorded" && group?.[0]?.source === "recorded") group.push(call);
    else groups.push([call]);
  }
  return (
    <ol className="fork-calls">
      {groups.map((group, index) => {
        const [first] = group;
        if (!first) return null;
        if (first.source !== "recorded") return <CallDetail key={index} call={first} />;
        return (
          <li key={index} className="fork-calls__same muted">
            {group.length} call{group.length === 1 ? "" : "s"} as recorded:{" "}
            {group.map((call) => call.name).join(", ")}
          </li>
        );
      })}
    </ol>
  );
}

function ForkOutcome({ fork }: { fork: ForkOut }) {
  if (fork.status === "finished") {
    return (
      <div>
        <div className="inspector__section-label">Output</div>
        <pre className="code-block">{asText(fork.output)}</pre>
      </div>
    );
  }
  return (
    <p style={{ color: STATUS_COLOR[fork.status], fontSize: 12.5, margin: 0 }}>
      {fork.stopped ?? fork.error}
    </p>
  );
}

function ForkDetail({ forkId }: { forkId: string }) {
  const { data: fork, isLoading, error } = useFork(forkId);
  if (isLoading) return <p className="muted">Loading&hellip;</p>;
  if (!fork) {
    return (
      <p style={{ color: "var(--status-critical)" }}>
        Failed to load this fork: {error instanceof Error ? error.message : String(error)}
      </p>
    );
  }

  return (
    <div className="stack fork-detail">
      <div className="fork-detail__change">
        <div>
          <div className="inspector__section-label">Recorded result</div>
          <Outcome value={fork.forked_at.recorded} error={fork.forked_at.recorded_error} />
        </div>
        <div>
          <div className="inspector__section-label">Changed to</div>
          <Outcome value={fork.forked_at.changed_to} error={fork.forked_at.changed_to_error} />
        </div>
      </div>

      <div>
        <div className="inspector__section-label">What the run did from there</div>
        <CallsAfterChange calls={fork.calls} />
      </div>

      {fork.dropped.length > 0 && (
        <div>
          <div className="inspector__section-label">Recorded, but not done this time</div>
          <ul className="fork-calls">
            {fork.dropped.map((event) => (
              <li key={event.seq} className="fork-call__head">
                <KindDot kind={event.kind} />
                <span className="timeline__kind">{event.kind}</span>
                <span className="mono">{event.name}</span>
                <span className="timeline__seq">#{event.seq}</span>
              </li>
            ))}
          </ul>
        </div>
      )}

      <ForkOutcome fork={fork} />
    </div>
  );
}

function ForkRow({
  fork,
  open,
  onToggle,
}: {
  fork: ForkSummary;
  open: boolean;
  onToggle: () => void;
}) {
  return (
    <button
      type="button"
      className={open ? "step-rail__item step-rail__item--active" : "step-rail__item"}
      aria-expanded={open}
      onClick={onToggle}
    >
      <span className="step-rail__idx">#{fork.forked_at.seq}</span>
      <span className="mono">{fork.forked_at.name}</span>
      <span className="fork-row__change">
        &rarr; {fork.forked_at.changed_to_error ?? asText(fork.forked_at.changed_to)}
      </span>
      <span className="muted fork-row__cost">
        {fork.live_calls} real call{fork.live_calls === 1 ? "" : "s"} · ${fork.cost_usd.toFixed(4)}{" "}
        · {new Date(fork.created_at).toLocaleString()}
      </span>
      <StatusLabel status={fork.status} />
    </button>
  );
}

/** What the run would have done had one call returned something else. Like
 * a fidelity report, a fork re-drives the agent's own code, so it is made by
 * the SDK and only shown here. */
export default function ForksPanel({ runId }: { runId: string }) {
  const { data, isLoading, error } = useForks(runId);
  const [openId, setOpenId] = useState<string | null>(null);
  const command = `trazo fork ${runId} --at SEQ --result "VALUE" --save`;

  if (isLoading) return <p className="muted">Loading&hellip;</p>;
  if (!data) {
    return (
      <p style={{ color: "var(--status-critical)" }}>
        Failed to load forks: {error instanceof Error ? error.message : String(error)}
      </p>
    );
  }

  return (
    <div className="stack">
      {data.forks.map((fork) => {
        const open = fork.fork_id === openId;
        return (
          <div key={fork.fork_id}>
            <ForkRow
              fork={fork}
              open={open}
              onToggle={() => setOpenId(open ? null : fork.fork_id)}
            />
            {open && <ForkDetail forkId={fork.fork_id} />}
          </div>
        );
      })}
      <p className="muted" style={{ fontSize: 12.5, margin: 0 }}>
        {data.forks.length === 0 && "No fork of this run has been saved yet. "}A fork replays the
        run up to one call, gives that call a different result (or, with --error, makes it fail),
        and carries on from there. It runs your agent&apos;s code, so it is made where that code is.
        SEQ is the # of a model, tool or memory-read call above:
      </p>
      <div className="row" style={{ gap: 8 }}>
        <code className="code-block" style={{ flex: 1 }}>
          {command}
        </code>
        <CopyButton value={command} label="Copy fork command" />
      </div>
    </div>
  );
}

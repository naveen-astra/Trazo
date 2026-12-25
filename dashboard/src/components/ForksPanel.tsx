import { useState } from "react";

import type { ForkCall, ForkOut, ForkSummary } from "../api/runApi";
import { useFork, useForks } from "../hooks/useForks";
import { formatCost, plural } from "../lib/format";
import { forkTone } from "../lib/runStatus";
import Badge from "./Badge";
import CopyButton from "./CopyButton";
import { IconChevronRight } from "./Icons";
import { KindDot, KindIcon } from "./Kind";
import { LoadError } from "./Page";
import Time from "./Time";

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

/** What a call returned, or how it failed. */
function Outcome({ value, error }: { value: unknown; error?: string | null }) {
  return (
    <pre className={error ? "code-block critical" : "code-block"}>{error ?? asText(value)}</pre>
  );
}

function CallDetail({ call }: { call: ForkCall }) {
  const result = answered(call);
  return (
    <li className="fork-call">
      <div className="fork-call__head">
        <KindIcon kind={call.kind} />
        <strong>{call.name}</strong>
        <span className="muted mono">{call.kind}</span>
        <span className="fork-call__source" style={{ color: SOURCE_COLOR[call.source] }}>
          {SOURCE_LABEL[call.source]}
        </span>
      </div>
      <pre className="code-block">{asText(asked(call.inputs ?? {}))}</pre>
      {call.error ? (
        <Outcome value={null} error={call.error} />
      ) : (
        result != null && (
          <div>
            <div className="section-label">Returned</div>
            <pre className="code-block">{asText(result)}</pre>
          </div>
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
          <li key={index} className="fork-calls__same">
            {plural(group.length, "call")} as recorded: {group.map((call) => call.name).join(", ")}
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
        <div className="section-label">Output</div>
        <pre className="code-block">{asText(fork.output)}</pre>
      </div>
    );
  }
  return (
    <p style={{ color: `var(--status-${forkTone(fork.status)})` }}>{fork.stopped ?? fork.error}</p>
  );
}

function ForkDetail({ forkId }: { forkId: string }) {
  const { data: fork, isLoading, error } = useFork(forkId);
  if (isLoading) return <p className="fork-detail muted">Loading&hellip;</p>;
  if (!fork) return <LoadError what="this fork" error={error} />;

  return (
    <div className="stack fork-detail">
      <div className="fork-detail__change">
        <div>
          <div className="section-label">Recorded result</div>
          <Outcome value={fork.forked_at.recorded} error={fork.forked_at.recorded_error} />
        </div>
        <div>
          <div className="section-label">Changed to</div>
          <Outcome value={fork.forked_at.changed_to} error={fork.forked_at.changed_to_error} />
        </div>
      </div>

      <div>
        <div className="section-label">What the run did from there</div>
        <CallsAfterChange calls={fork.calls} />
      </div>

      {fork.dropped.length > 0 && (
        <div>
          <div className="section-label">Recorded, but not done this time</div>
          <ul className="fork-calls">
            {fork.dropped.map((event) => (
              <li key={event.seq} className="fork-call__head">
                <KindDot kind={event.kind} />
                {event.name}
                <span className="muted mono">{event.kind}</span>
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
    <button type="button" className="fork-row" aria-expanded={open} onClick={onToggle}>
      <IconChevronRight size={14} />
      <span className="fork-row__change">
        <strong>{fork.forked_at.name}</strong>{" "}
        <span className="muted">#{fork.forked_at.seq} changed to</span>{" "}
        {fork.forked_at.changed_to_error ?? asText(fork.forked_at.changed_to)}
      </span>
      <span className="fork-row__cost">
        {plural(fork.live_calls, "real call")} for {formatCost(fork.cost_usd)},{" "}
        <Time iso={fork.created_at} />
      </span>
      <Badge tone={forkTone(fork.status)}>{fork.status}</Badge>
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

  if (isLoading) return <p className="empty-state empty-state--start">Loading&hellip;</p>;
  if (!data) return <LoadError what="forks" error={error} />;

  return (
    <>
      {data.forks.map((fork) => {
        const open = fork.fork_id === openId;
        return (
          <div className="fork" key={fork.fork_id}>
            <ForkRow
              fork={fork}
              open={open}
              onToggle={() => setOpenId(open ? null : fork.fork_id)}
            />
            {open && <ForkDetail forkId={fork.fork_id} />}
          </div>
        );
      })}
      <div className="fork" style={{ padding: "14px 18px 18px" }}>
        <p className="page__note">
          {data.forks.length === 0 && "No fork of this run has been saved yet. "}A fork replays the
          run up to one call, gives that call a different result (or, with --error, makes it fail),
          and carries on from there. It runs your agent&apos;s code, so make it where that code is.
          SEQ is the # of a model, tool or memory-read call above.
        </p>
        <div className="command">
          <code className="code-block">{command}</code>
          <CopyButton value={command} label="Copy fork command" />
        </div>
      </div>
    </>
  );
}

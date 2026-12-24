"""``trazo replay <run_id>`` / ``trazo verify <run_id>`` / ``trazo fork
<run_id>`` (SDK.md §5, REPLAY_ENGINE.md §5-6, §8).

``replay`` re-drives a run under the caller's chosen mode and shows
whatever the Substituter found — including stopping at the first
divergence in ``strict`` mode, since that's the whole point of picking
strict for a debugging session. ``verify`` always re-drives leniently
internally (regardless of any one divergence) so it can report the full
three-metric fidelity picture — boundary fidelity, state fidelity,
replay overhead — even on a run that doesn't fully match anymore; the
listed divergences are exactly where it didn't. ``fork`` changes one
recorded result and shows what the agent does next.
"""

from __future__ import annotations

import argparse
import itertools
import json as json_module
import sys
import time
from collections.abc import Collection
from pathlib import Path
from typing import Any, TextIO

import httpx

from trazo import replay as replay_module
from trazo.core.bundle_loader import BundleFetchError
from trazo.core.failures import error_text, rebuild
from trazo.core.fork import (
    DEFAULT_MAX_LIVE_CALLS,
    ForkNotReachedError,
    ForkReport,
    call_name,
)
from trazo.core.replay_bundle import ReplayBundle
from trazo.core.replay_report import ReplayDivergence, ReplayReport
from trazo.core.substituter import RESULT_FIELD_BY_KIND

_DEFAULT_CACHE_DIR = Path(".trazo/cache")
_SUBMIT_TIMEOUT_SECONDS = 10.0


def _divergence_summary(divergence: ReplayDivergence) -> dict[str, Any]:
    detail = divergence.detail
    return {
        "kind": divergence.kind,
        "reason": divergence.reason,
        "expected_seq": detail.expected_seq,
        "expected_event_id": detail.expected_event_id,
        "expected_fingerprint": detail.expected_fingerprint,
        "live_fingerprint": detail.live_fingerprint,
    }


def _report_summary(report: ReplayReport) -> dict[str, Any]:
    return {
        "boundary_fidelity": report.fidelity,
        "state_fidelity": report.state_fidelity,
        "matched": len(report.steps),
        "reordered": report.reordered_count,
        "divergences": [_divergence_summary(d) for d in report.divergences],
    }


def _submit_report(
    summary: dict[str, Any],
    *,
    run_id: str,
    endpoint: str,
    api_key: str | None,
    client: httpx.Client | None = None,
    out: TextIO,
) -> None:
    """Persists the fidelity report to the control plane so the
    dashboard's Replay Studio can show it for this run (POST
    /v1/runs/{run_id}/replay-report, ingest.py) — best-effort: a
    submission failure must not fail `trazo verify` itself, since the
    report was already computed and printed/returned either way. This is
    additive, matching PolicyHook's fail-open posture toward an
    unreachable control plane rather than a hard requirement.
    """
    owns_client = client is None
    http_client = client or httpx.Client(timeout=_SUBMIT_TIMEOUT_SECONDS)
    headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
    try:
        response = http_client.post(
            f"{endpoint}/v1/runs/{run_id}/replay-report", json=summary, headers=headers
        )
        response.raise_for_status()
    except httpx.HTTPError as exc:
        print(f"trazo verify: warning: failed to submit report: {exc}", file=sys.stderr)
    finally:
        if owns_client:
            http_client.close()


def _print_report(
    summary: dict[str, Any],
    *,
    run_id: str,
    framework: str,
    mode: str,
    failed_with: Exception | None = None,
    out: TextIO,
) -> None:
    print(f"run {run_id} ({framework}), mode={mode}", file=out)
    print(f"  boundary fidelity: {summary['boundary_fidelity']:.2%}", file=out)
    print(f"  state fidelity:    {summary['state_fidelity']:.2%}", file=out)
    print(
        f"  matched: {summary['matched']}  reordered: {summary['reordered']}  "
        f"divergences: {len(summary['divergences'])}",
        file=out,
    )
    if failed_with is not None:
        text = f"{type(failed_with).__name__}: {failed_with}"
        print(f"  the run failed, as recorded: {_preview(text)}", file=out)
    for d in summary["divergences"]:
        print(
            f"    - {d['kind']} ({d['reason']}) expected seq={d['expected_seq']} "
            f"event={d['expected_event_id']}",
            file=out,
        )


def run_replay(
    run_id: str,
    *,
    mode: str = "strict",
    step: int | None = None,
    endpoint: str,
    api_key: str | None = None,
    cache_dir: Path = _DEFAULT_CACHE_DIR,
    out: TextIO = sys.stdout,
    as_json: bool = False,
) -> int:
    """Re-drive ``run_id`` under ``mode``. Returns 0 if the replay
    completed with zero divergences, 1 otherwise (including a strict-mode
    divergence, which aborts the re-drive at that point)."""
    try:
        session = replay_module.load(
            run_id, mode=mode, endpoint=endpoint, api_key=api_key, cache_dir=cache_dir
        )
    except BundleFetchError as exc:
        print(f"trazo replay: {exc}", file=sys.stderr)
        return 1

    report: ReplayReport | None
    divergence: ReplayDivergence | None
    try:
        report = session.run_to(step_index=step)
        divergence = None
    except replay_module.NoEntrypointRegisteredError as exc:
        print(f"trazo replay: {exc}", file=sys.stderr)
        return 1
    except ReplayDivergence as exc:
        report = None
        divergence = exc

    if divergence is not None:
        # Strict mode raised before run_to() could return a report — the
        # Substituter it built is gone with the stack, so report just
        # this one divergence (the one that stopped the re-drive).
        summary = {
            "boundary_fidelity": 0.0,
            "state_fidelity": 0.0,
            "matched": 0,
            "reordered": 0,
            "divergences": [_divergence_summary(divergence)],
        }
        if as_json:
            print(json_module.dumps(summary, indent=2), file=out)
        else:
            _print_report(
                summary,
                run_id=run_id,
                framework=session.bundle.framework,
                mode=mode,
                out=out,
            )
        return 1

    assert report is not None
    summary = _report_summary(report)
    if as_json:
        print(json_module.dumps(summary, indent=2), file=out)
    else:
        _print_report(
            summary,
            run_id=run_id,
            framework=session.bundle.framework,
            mode=mode,
            failed_with=report.failed_with,
            out=out,
        )
    return 0 if not report.divergences else 1


def _original_duration_ms(bundle: ReplayBundle) -> float | None:
    run_finished = bundle.events_by_kind("run.finished")
    if not run_finished:
        return None
    totals = run_finished[0].payload.get("totals", {})
    duration = totals.get("duration_ms")
    return float(duration) if duration is not None else None


def run_verify(
    run_id: str,
    *,
    endpoint: str,
    api_key: str | None = None,
    cache_dir: Path = _DEFAULT_CACHE_DIR,
    out: TextIO = sys.stdout,
    as_json: bool = False,
    submit: bool = True,
    submit_client: httpx.Client | None = None,
) -> int:
    """Fidelity report: boundary fidelity, state fidelity, replay overhead
    (REPLAY_ENGINE.md §5). Always re-drives leniently internally — a
    verification run needs the full picture even when something no
    longer matches, not just the first place it broke.

    ``submit`` (default True) additionally persists the report to the
    control plane (POST /v1/runs/{run_id}/replay-report) so the
    dashboard's Replay Studio can show it — the only way that view is
    ever backed by a real replay instead of nothing, since fidelity data
    can't be derived from stored events alone (it requires actually
    re-driving the entrypoint, which only this command does).
    """
    try:
        session = replay_module.load(
            run_id,
            mode="lenient",
            endpoint=endpoint,
            api_key=api_key,
            cache_dir=cache_dir,
        )
    except BundleFetchError as exc:
        print(f"trazo verify: {exc}", file=sys.stderr)
        return 1

    try:
        start = time.monotonic()
        report = session.run_to()
        replay_duration_ms = (time.monotonic() - start) * 1000
    except replay_module.NoEntrypointRegisteredError as exc:
        print(f"trazo verify: {exc}", file=sys.stderr)
        return 1

    original_duration_ms = _original_duration_ms(session.bundle)
    overhead = (
        replay_duration_ms / original_duration_ms if original_duration_ms else None
    )

    summary = _report_summary(report)
    summary["replay_overhead"] = overhead

    if submit:
        _submit_report(
            summary,
            run_id=run_id,
            endpoint=endpoint,
            api_key=api_key,
            client=submit_client,
            out=out,
        )

    if as_json:
        print(json_module.dumps(summary, indent=2), file=out)
    else:
        _print_report(
            summary,
            run_id=run_id,
            framework=session.bundle.framework,
            mode="lenient (verify)",
            failed_with=report.failed_with,
            out=out,
        )
        overhead_str = f"{overhead:.2f}x" if overhead is not None else "unknown"
        print(f"  replay overhead:   {overhead_str}", file=out)

    return 0 if not report.divergences else 1


_PREVIEW_CHARS = 100
_FORK_EXIT_CODES = {"finished": 0, "stopped": 0, "error": 1}


def _preview(value: Any) -> str:
    """``value`` on one line, cut to a readable length."""
    text = value if isinstance(value, str) else json_module.dumps(value, default=str)
    text = " ".join(text.split())
    return text if len(text) <= _PREVIEW_CHARS else text[: _PREVIEW_CHARS - 3] + "..."


def _outcome(value: Any, error: str | None) -> str:
    """What a call returned, or that it failed."""
    return f"failed: {_preview(error)}" if error else _preview(value)


def parse_fork_result(text: str) -> Any:
    """``--result``: JSON if it is JSON, otherwise the text itself, so both
    ``--result '{"price": 3}'`` and ``--result "sold out"`` do what they say."""
    try:
        return json_module.loads(text)
    except ValueError:
        return text


def parse_fork_error(text: str) -> Exception:
    """``--error``: ``TimeoutError: no answer``, or just the message."""
    name, separator, message = text.partition(": ")
    parts = name.split(".")
    if separator and parts[-1][:1].isupper() and all(p.isidentifier() for p in parts):
        return rebuild({"type": name, "message": message})
    return RuntimeError(text)


def add_fork_arguments(parser: argparse.ArgumentParser) -> None:
    """The options of ``trazo fork``, shared with the demos' own wrapper."""
    parser.add_argument(
        "--at",
        type=int,
        metavar="SEQ",
        help="fork: the recorded call to change; leave out to list them",
    )
    parser.add_argument(
        "--result",
        help="fork: what that call returns instead, as JSON or plain text",
    )
    parser.add_argument(
        "--error",
        metavar="TYPE: MESSAGE",
        help='fork: make that call fail instead, e.g. "TimeoutError: no answer"',
    )
    parser.add_argument(
        "--live-tool",
        action="append",
        default=[],
        metavar="NAME",
        help="fork: a tool that may run for real after the change (repeatable)",
    )
    parser.add_argument(
        "--live-memory",
        action="store_true",
        help="fork: allow real memory reads and writes after the change",
    )
    parser.add_argument(
        "--max-live-calls",
        type=int,
        default=DEFAULT_MAX_LIVE_CALLS,
        help="fork: stop after this many real calls (default %(default)s)",
    )
    parser.add_argument(
        "--save",
        action="store_true",
        help="fork: store the result with the run, to see it in Replay Studio",
    )


def check_fork_arguments(
    parser: argparse.ArgumentParser, args: argparse.Namespace
) -> None:
    """Exit with a usage error on options that say nothing together."""
    if args.result is not None and args.error is not None:
        parser.error("give either --result or --error, not both")
    if (args.at is None) != (args.result is None and args.error is None):
        parser.error("--at goes together with --result or --error")
    if args.save and args.at is None:
        parser.error("--save needs --at, and --result or --error")


def fork_options(args: argparse.Namespace) -> dict[str, Any]:
    """``run_fork``'s keyword arguments, from ``add_fork_arguments``'s."""
    return {
        "at": args.at,
        "result": None if args.result is None else parse_fork_result(args.result),
        "error": None if args.error is None else parse_fork_error(args.error),
        "live_tools": args.live_tool,
        "live_memory": args.live_memory,
        "max_live_calls": args.max_live_calls,
        "save": args.save,
    }


def _asked(inputs: dict[str, Any]) -> Any:
    """The telling part of a call's inputs: for a chat, the last message."""
    asked = inputs.get("args", inputs.get("messages_in", inputs))
    if isinstance(asked, list) and asked and isinstance(asked[-1], dict):
        return asked[-1].get("content") or asked[-1]
    return asked


def _print_changed_call(call: dict[str, Any], *, out: TextIO) -> None:
    print(
        f"  {call['source']:<8} {call['kind']} {call['name']}: "
        f"{_preview(_asked(call['inputs']))}",
        file=out,
    )
    field = RESULT_FIELD_BY_KIND.get(call["kind"])
    if call["error"]:
        print(f"           failed: {_preview(call['error'])}", file=out)
    elif call["result"] and field in call["result"]:
        print(f"           -> {_preview(call['result'][field])}", file=out)


def _print_fork(report: ForkReport, *, run_id: str, out: TextIO) -> None:
    summary = report.to_dict()
    at = summary["forked_at"]
    print(
        f"run {run_id}, forked at seq {at['seq']} ({at['kind']} {at['name']})", file=out
    )
    for label, value, error in (
        ("recorded:", at["recorded"], at["recorded_error"]),
        ("changed: ", at["changed_to"], at["changed_to_error"]),
    ):
        print(f"  {label} {_outcome(value, error)}", file=out)
    print("what the run did from there:", file=out)
    changed = next(
        i for i, c in enumerate(summary["calls"]) if c["source"] == "changed"
    )
    after = summary["calls"][changed + 1 :]
    for source, group in itertools.groupby(after, key=lambda call: call["source"]):
        calls = list(group)
        if source == "recorded":
            print(f"  {len(calls)} calls as recorded", file=out)
            continue
        for call in calls:
            _print_changed_call(call, out=out)
    if not after:
        print("  nothing more", file=out)
    if summary["dropped"]:
        print("recorded, but not done this time:", file=out)
        for event in summary["dropped"]:
            print(f"  seq {event['seq']} {event['kind']} {event['name']}", file=out)
    print(
        f"{summary['status']}: {summary['live_calls']} real calls, "
        f"about ${summary['cost_usd']:.4f}",
        file=out,
    )
    for key in ("stopped", "error"):
        if summary[key]:
            print(f"  {summary[key]}", file=out)
    if summary["status"] == "finished":
        print(f"  output: {_preview(report.output)}", file=out)


def run_fork(
    run_id: str,
    *,
    at: int | None = None,
    result: Any = None,
    error: Exception | None = None,
    live_tools: Collection[str] = (),
    live_memory: bool = False,
    max_live_calls: int = DEFAULT_MAX_LIVE_CALLS,
    endpoint: str,
    api_key: str | None = None,
    cache_dir: Path = _DEFAULT_CACHE_DIR,
    out: TextIO = sys.stdout,
    as_json: bool = False,
    save: bool = False,
    save_client: httpx.Client | None = None,
) -> int:
    """Fork ``run_id`` at the call recorded at seq ``at``. Without ``at``,
    list the calls it could be forked at. ``save`` stores the result with the
    run. Returns 0 if the fork ran to an end or stopped at a call it may not
    make, and 1 if it could not be made or saved, or the agent failed."""
    try:
        session = replay_module.load(
            run_id, endpoint=endpoint, api_key=api_key, cache_dir=cache_dir
        )
    except BundleFetchError as exc:
        print(f"trazo fork: {exc}", file=sys.stderr)
        return 1

    if at is None:
        for event in session.forkable():
            failed = event.payload.get("error")
            outcome = _outcome(
                session.recorded_value(event), error_text(failed) if failed else None
            )
            print(
                f"seq {event.seq}  {event.kind} {call_name(event.kind, event.payload)}"
                f" -> {outcome}",
                file=out,
            )
        return 0

    try:
        report = session.fork(
            at=at,
            **({"result": result} if error is None else {"error": error}),
            live_tools=live_tools,
            live_memory=live_memory,
            max_live_calls=max_live_calls,
        )
    except (
        replay_module.NoEntrypointRegisteredError,
        ForkNotReachedError,
        ValueError,
    ) as exc:
        print(f"trazo fork: {exc}", file=sys.stderr)
        return 1
    except ReplayDivergence as exc:
        print(
            "trazo fork: the run no longer matches its recording before the "
            f"forked call, so the change cannot be judged: {exc}",
            file=sys.stderr,
        )
        return 1

    # The result is shown whether or not it can be saved: its real calls have
    # been made and paid for.
    fork_id: str | None = None
    if save:
        try:
            fork_id = session.save_fork(report, client=save_client)
        except (httpx.HTTPError, ValueError) as exc:
            print(f"trazo fork: could not save the fork: {exc}", file=sys.stderr)

    if as_json:
        summary = report.to_dict()
        if save:
            summary["fork_id"] = fork_id
        print(json_module.dumps(summary, indent=2, default=str), file=out)
    else:
        _print_fork(report, run_id=run_id, out=out)
        if fork_id is not None:
            print(f"saved as {fork_id}; see the run in Replay Studio", file=out)
    if save and fork_id is None:
        return 1
    return _FORK_EXIT_CODES[report.status]

"""Runs in which a model or tool call failed: recorded, replayed without
making the call again, and forked."""

from __future__ import annotations

import io
from typing import Any

import pytest
from replay_harness import bundle_of, forked, record, replayed, seq_of

import trazo
from trazo import replay
from trazo.cli.replay import _print_fork, _print_report, parse_fork_error
from trazo.cli.replay import _report_summary as summary_of
from trazo.core.context import run_scope
from trazo.core.runtime import get_recorder


class _Agent:
    """Asks for a price, falls back to a guess if that fails, and tells."""

    def __init__(self, *, handles: tuple[type[Exception], ...] = (KeyError,)) -> None:
        self.real: list[str] = []
        self.handles = handles

        @trazo.trace_tool()
        def price(item: str) -> int:
            self.real.append("price")
            raise KeyError(item)

        @trazo.trace_tool()
        def tell(text: str) -> None:
            self.real.append("tell")

        self.price, self.tell = price, tell

    def __call__(self, _given: Any = None) -> str:
        recorder = get_recorder()
        with run_scope("proj"):
            recorder.emit("run.started", {"entry_input": None})
            status = "error"
            try:
                try:
                    text = f"costs {self.price('lamp')}"
                except self.handles as exc:
                    text = f"no price: {exc!r}"
                self.tell(text)
                status = "ok"
                return text
            finally:
                recorder.emit("run.finished", {"status": status, "totals": {}})


def test_replay__a_handled_failure_fails_again_the_same_way() -> None:
    agent = _Agent()
    first, events = record(agent)
    assert first == "no price: KeyError('lamp')"
    assert agent.real == ["price", "tell"]

    again = _Agent()
    second, report = replayed(events, "custom", again)

    assert (second, again.real) == (first, [])
    assert (report.fidelity, report.divergences) == (1.0, [])
    assert report.failed_with is None


def _failing_run() -> list[dict[str, Any]]:
    shipped: list[dict[str, Any]] = []

    def run() -> None:
        with pytest.raises(KeyError):
            _Agent(handles=())()

    _, shipped = record(run)
    return shipped


def _replay_report(events: list[dict[str, Any]], agent: _Agent, mode: str) -> Any:
    replay._reset_entrypoints_for_tests()
    try:
        replay.entrypoint(agent, framework="custom")
        return replay.Session(bundle_of(events, "custom"), mode=mode).run_to()
    finally:
        replay._reset_entrypoints_for_tests()


@pytest.mark.parametrize("mode", ["strict", "lenient"])
def test_replay__a_run_that_failed_is_reported_not_raised(mode: str) -> None:
    agent = _Agent(handles=())
    report = _replay_report(_failing_run(), agent, mode)

    assert agent.real == []
    assert (report.fidelity, report.divergences) == (1.0, [])
    assert isinstance(report.failed_with, KeyError)
    out = io.StringIO()
    _print_report(
        summary_of(report),
        run_id="r",
        framework="custom",
        mode=mode,
        failed_with=report.failed_with,
        out=out,
    )
    assert "the run failed, as recorded: KeyError: 'lamp'" in out.getvalue()


@pytest.mark.parametrize("mode", ["strict", "lenient"])
def test_replay__an_agent_that_no_longer_handles_a_failure_is_not_faithful(
    mode: str,
) -> None:
    """The recording went on after the failure, so stopping there is a
    difference, not a perfect replay."""
    _, events = record(_Agent())
    with pytest.raises(KeyError):
        _replay_report(events, _Agent(handles=()), mode)


def test_fork__what_if_the_failed_call_had_worked() -> None:
    _, events = record(_Agent())
    agent = _Agent()
    fork = forked(
        events,
        "custom",
        agent,
        at=seq_of(events, "tool.call"),
        result=30,
        live_tools=["tell"],
    )

    assert (fork.status, fork.output, agent.real) == ("finished", "costs 30", ["tell"])
    summary = fork.to_dict()
    assert summary["forked_at"]["recorded_error"] == "KeyError: 'lamp'"
    assert summary["forked_at"]["changed_to_error"] is None
    assert summary["calls"][0]["error"] is None
    assert summary["calls"][0]["result"]["status"] == "ok"
    out = io.StringIO()
    _print_fork(fork, run_id="r", out=out)
    assert "recorded: failed: KeyError: 'lamp'" in out.getvalue()
    assert "changed:  30" in out.getvalue()


def _tells_what_it_was_told(real: list[str]) -> Any:
    @trazo.trace_tool()
    def ask() -> str:
        real.append("ask")
        return "fine"

    def run(_given: Any = None) -> str:
        recorder = get_recorder()
        with run_scope("proj"):
            recorder.emit("run.started", {"entry_input": None})
            try:
                return ask()
            except TimeoutError as exc:
                return f"timed out: {exc}"

    return run


@pytest.mark.parametrize(
    "error", [TimeoutError("no answer"), parse_fork_error("TimeoutError: no answer")]
)
def test_fork__what_if_the_call_had_failed(error: Exception) -> None:
    real: list[str] = []
    _, events = record(_tells_what_it_was_told(real))
    fork = forked(
        events,
        "custom",
        _tells_what_it_was_told(real),
        at=seq_of(events, "tool.call"),
        error=error,
    )

    assert (fork.output, real) == ("timed out: no answer", ["ask"])
    assert fork.to_dict()["forked_at"]["changed_to_error"] == "TimeoutError: no answer"
    assert fork.to_dict()["calls"][0]["error"] == "TimeoutError: no answer"


def test_fork__needs_one_of_result_and_error() -> None:
    _, events = record(_Agent())
    at = seq_of(events, "tool.call")
    for given in ({}, {"result": 1, "error": ValueError()}):
        with pytest.raises(ValueError, match="either a result or an error"):
            forked(events, "custom", _Agent(), at=at, **given)


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("TimeoutError: no answer", TimeoutError("no answer")),
        ("the disk is full", RuntimeError("the disk is full")),
        ("upstream: down", RuntimeError("upstream: down")),
        ("status 503: try later", RuntimeError("status 503: try later")),
    ],
)
def test_parse_fork_error(text: str, expected: Exception) -> None:
    made = parse_fork_error(text)
    assert (type(made), str(made)) == (type(expected), str(expected))

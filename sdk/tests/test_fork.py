"""Forking a run: change one recorded result, then carry on (core/fork.py).
The rule under test throughout: nothing real happens that was not allowed."""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from replay_harness import bundle_of, forked, record, seq_of

from trazo import (
    replay,
    trace_llm,
    trace_memory_read,
    trace_memory_write,
    trace_tool,
)
from trazo.core.context import run_scope
from trazo.core.fork import ForkNotReachedError
from trazo.core.replay_report import ReplayDivergence


class _Shop:
    """An agent that looks at the stock, asks a model what to do, does it,
    and writes it down. ``real`` lists what really ran."""

    def __init__(self, *, stock: str = "in stock") -> None:
        self.real: list[str] = []
        real = self.real

        @trace_tool(name="check_stock")
        def check_stock(item: str) -> str:
            real.append("check_stock")
            return stock

        @trace_llm(provider="fake", model="m")
        def decide(prompt: str) -> dict[str, Any]:
            real.append("decide")
            action = "buy" if "in stock" in prompt else "refund"
            return {"response": action, "tokens_in": 3, "tokens_out": 1}

        @trace_tool(name="act")
        def act(action: str) -> str:
            real.append(f"act:{action}")
            return f"did {action}"

        @trace_memory_write()
        def save(value: str) -> None:
            real.append("save")

        @trace_memory_read()
        def load(query: str) -> list[str]:
            real.append("load")
            return [query]

        self.check_stock, self.decide, self.act = check_stock, decide, act
        self.save, self.load = save, load

    def run(self, _given: Any = None) -> str:
        with run_scope("proj"):
            stock = self.check_stock("lamp")
            action = self.decide(f"the lamp is {stock}")["response"]
            outcome = self.act(action)
            self.save(outcome)
            return outcome


@pytest.fixture
def events() -> list[dict[str, Any]]:
    result, recorded = record(_Shop().run)
    assert result == "did buy"
    return recorded


def _sources(report: Any) -> list[tuple[str, str]]:
    return [(call.name, call.source) for call in report.calls]


def test_fork__stops_before_a_tool_that_was_not_allowed(
    events: list[dict[str, Any]],
) -> None:
    shop = _Shop()
    report = forked(events, "x", shop.run, at=0, result="sold out")

    assert shop.real == ["decide"]
    assert report.status == "stopped"
    assert report.stopped is not None
    assert report.stopped.call.inputs["args"] == {"action": "refund"}
    assert "live_tools=['act']" in report.stopped.reason
    assert _sources(report) == [
        ("check_stock", "changed"),
        ("m", "live"),
        ("act", "blocked"),
    ]
    assert (report.recorded_value, report.new_value) == ("in stock", "sold out")
    assert report.output is None


def test_fork__runs_what_was_allowed_and_reports_what_it_replaced(
    events: list[dict[str, Any]],
) -> None:
    shop = _Shop()
    report = forked(
        events,
        "x",
        shop.run,
        at=0,
        result="sold out",
        live_tools=["act"],
        live_memory=True,
    )

    assert shop.real == ["decide", "act:refund", "save"]
    assert report.status == "finished"
    assert report.output == "did refund"
    assert [c.kind for c in report.live_calls] == [
        "llm.call",
        "tool.call",
        "memory.write",
    ]
    assert report.live_calls[1].result["result"] == "did refund"  # type: ignore[index]
    assert [e.kind for e in report.dropped] == ["llm.call", "tool.call", "memory.write"]


def test_fork__with_the_recorded_result_makes_no_real_call(
    events: list[dict[str, Any]],
) -> None:
    shop = _Shop(stock="anything")
    report = forked(events, "x", shop.run, at=0, result="in stock")

    assert shop.real == []
    assert report.output == "did buy"
    assert report.live_calls == [] and report.dropped == []


def test_fork__can_change_a_model_reply(events: list[dict[str, Any]]) -> None:
    shop = _Shop()
    at = seq_of(events, "llm.call")
    report = forked(events, "x", shop.run, at=at, result="refund", live_tools="act")

    assert shop.real == ["act:refund"]
    assert report.stopped is not None and report.stopped.call.kind == "memory.write"
    assert "live_memory=True" in report.stopped.reason


def test_fork__refuses_a_run_that_changed_before_the_fork(
    events: list[dict[str, Any]],
) -> None:
    """Even if the agent swallows the divergence and carries on."""
    shop = _Shop()

    def changed(_given: Any) -> None:
        with run_scope("proj"):
            for item in ("chair", "lamp"):
                try:
                    shop.check_stock(item)
                except ReplayDivergence:
                    continue
            shop.act("anything")

    with pytest.raises(ReplayDivergence):
        forked(events, "x", changed, at=0, result="sold out", live_tools=["act"])
    assert shop.real == []


def test_fork__stays_stopped_when_the_agent_swallows_it(
    events: list[dict[str, Any]],
) -> None:
    shop = _Shop()

    def stubborn(_given: Any) -> str:
        with run_scope("proj"):
            shop.check_stock("lamp")
            for action in ("steal", "beg"):
                try:
                    shop.act(action)
                except Exception:
                    shop_reply = "ignored"
            try:
                shop.decide("now what?")
            except Exception:
                shop_reply = "still ignored"
            return shop_reply

    report = forked(events, "x", stubborn, at=0, result="sold out")

    assert shop.real == []
    assert report.status == "stopped" and report.output is None
    assert report.stopped is not None
    assert report.stopped.call.inputs["args"] == {"action": "steal"}


def test_fork__is_bounded(events: list[dict[str, Any]]) -> None:
    shop = _Shop()

    def forever(_given: Any) -> None:
        with run_scope("proj"):
            shop.check_stock("lamp")
            n = 0
            while True:
                n += 1
                shop.decide(f"attempt {n}")

    report = forked(events, "x", forever, at=0, result="sold out", max_live_calls=5)

    assert shop.real == ["decide"] * 5
    assert report.stopped is not None and "max_live_calls" in report.stopped.reason


def test_fork__reports_an_agent_that_fails_on_the_new_result(
    events: list[dict[str, Any]],
) -> None:
    shop = _Shop()

    def brittle(_given: Any) -> None:
        with run_scope("proj"):
            shop.check_stock("lamp").upper()

    report = forked(events, "x", brittle, at=0, result=None)

    assert report.status == "error"
    assert isinstance(report.error, AttributeError)


def test_fork__marks_a_real_call_that_failed(events: list[dict[str, Any]]) -> None:
    ran: list[str] = []

    @trace_tool(name="flaky")
    def flaky() -> None:
        ran.append("flaky")
        raise RuntimeError("down")

    shop = _Shop()

    def run(_given: Any) -> None:
        with run_scope("proj"):
            shop.check_stock("lamp")
            flaky()

    report = forked(events, "x", run, at=0, result="sold out", live_tools=["flaky"])

    assert ran == ["flaky"]
    assert report.live_calls[0].error == "RuntimeError: down"
    assert report.status == "error"


def test_fork__says_when_the_call_is_never_made(events: list[dict[str, Any]]) -> None:
    def idle(_given: Any) -> None:
        with run_scope("proj"):
            return

    with pytest.raises(ForkNotReachedError):
        forked(events, "x", idle, at=0, result="sold out")


@pytest.mark.parametrize("at", [3, 99])
def test_fork__rejects_a_seq_with_no_result_to_change(
    events: list[dict[str, Any]], at: int
) -> None:
    with pytest.raises(ValueError, match="at: 0, 1, 2"):
        forked(events, "x", _Shop().run, at=at, result="x")


def test_fork__does_not_run_memory_reads_unasked(
    events: list[dict[str, Any]],
) -> None:
    shop = _Shop()

    def run(_given: Any) -> Any:
        with run_scope("proj"):
            shop.check_stock("lamp")
            return shop.load("history")

    assert forked(events, "x", run, at=0, result="sold out").status == "stopped"
    assert shop.real == []
    allowed = forked(events, "x", run, at=0, result="sold out", live_memory=True)
    assert allowed.output == ["history"]


def test_fork__estimates_what_the_real_calls_cost(
    events: list[dict[str, Any]],
) -> None:
    @trace_llm(provider="openai", model="gpt-4o-mini")
    def ask(prompt: str) -> dict[str, Any]:
        return {"response": "ok", "tokens_in": 1000, "tokens_out": 1000}

    shop = _Shop()

    def run(_given: Any) -> None:
        with run_scope("proj"):
            shop.check_stock("lamp")
            ask("hello")

    assert forked(events, "x", run, at=0, result="sold out").cost_usd > 0


def test_fork__is_repeatable(events: list[dict[str, Any]]) -> None:
    """Nothing carries over from one fork of a session to the next."""
    run: Callable[[Any], str] = _Shop().run
    first = forked(events, "x", run, at=0, result="sold out")
    second = forked(events, "x", run, at=0, result="sold out")
    assert _sources(first) == _sources(second)


def test_fork__does_not_answer_from_memory_it_has_changed() -> None:
    """The write differs, so the recorded reads after it are out of date, and
    so is the recorded write the next read depends on."""

    class _Notebook:
        def __init__(self) -> None:
            store: list[str] = []

            @trace_tool(name="look")
            def look(n: int) -> str:
                return f"fact {n}"

            @trace_memory_write()
            def save(value: str) -> None:
                store.append(value)

            @trace_memory_read()
            def load(query: str) -> list[str]:
                return list(store)

            self.look, self.save, self.load = look, save, load

        def run(self, _given: Any = None) -> list[list[str]]:
            with run_scope("proj"):
                seen = []
                for n in (1, 2):
                    self.save(self.look(n))
                    seen.append(self.load("all"))
                return seen

    first, events = record(_Notebook().run)
    assert first == [["fact 1"], ["fact 1", "fact 2"]]

    report = forked(
        events, "x", _Notebook().run, at=0, result="nothing", live_memory=True
    )

    assert report.output == [["nothing"], ["nothing", "fact 2"]]


def test_save_fork__redacts_what_a_recording_would(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Including a value that is only sensitive by the name of its field."""
    monkeypatch.setenv("TRAZO_REDACT_KEYS", "ssn")

    @trace_tool(name="lookup")
    def lookup(who: str) -> dict[str, str]:
        return {"ssn": "recorded-ssn"}

    @trace_tool(name="send")
    def send(person: dict[str, str]) -> dict[str, str]:
        return {"password": "live-password"}

    def run(_given: Any = None) -> dict[str, str]:
        with run_scope("proj"):
            return send(lookup("ann"))

    _result, recorded = record(run)
    report = forked(
        recorded, "x", run, at=0, result={"ssn": "new-ssn"}, live_tools=["send"]
    )
    sent: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(request.content.decode())
        return httpx.Response(201, json={"fork_id": "fork_1"})

    client = httpx.Client(transport=httpx.MockTransport(handler))
    session = replay.Session(bundle_of(recorded, "x"))
    assert session.save_fork(report, client=client) == "fork_1"

    assert report.new_value == {"ssn": "new-ssn"}
    for secret in ("recorded-ssn", "new-ssn", "live-password"):
        assert secret not in sent[0]


def test_to_dict__is_json_whatever_the_agent_returns(
    events: list[dict[str, Any]],
) -> None:
    shop = _Shop()

    def run(given: Any) -> Any:
        return {"outcome": shop.run(given), "handle": object()}

    report = forked(events, "x", run, at=0, result="in stock")
    output = json.loads(json.dumps(report.to_dict()))["output"]
    assert output["outcome"] == "did buy"
    assert "$unrepresentable" in output["handle"]

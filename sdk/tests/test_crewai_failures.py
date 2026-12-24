"""CrewAI runs in which a model or tool call failed."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from crewai.llms.base_llm import llm_call_context
from crewai.tools import tool
from pydantic import PrivateAttr
from replay_harness import bundle_of, forked, record, replayed, seq_of
from test_crewai_replay import _act, _CountingLLM, _crew

from trazo import replay
from trazo.core.events import EventAdapter
from trazo.core.policy import PolicyHook, PolicyMode
from trazo.errors import PolicyDenied
from trazo.integrations.crewai import instrument


class _Asker(_CountingLLM):
    """Looks a price up until it is told one or told of an error."""

    failures: int = 0
    _tried: int = PrivateAttr(default=0)

    def call(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        self._tried += 1
        if self._tried <= self.failures:
            context = {k: kwargs.get(k) for k in ("from_task", "from_agent")}
            with llm_call_context():
                self._emit_call_started_event(messages=messages, **context)
                self._emit_call_failed_event(error="overloaded", **context)
            raise ConnectionError("overloaded")
        text = str(messages)
        if "42" in text or "down" in text:
            reply: Any = "42" if "42" in text else "unknown"
            if not self.native_tools:
                reply = f"Final Answer: {reply}"
        elif self.native_tools:
            function = {"name": "price", "arguments": '{"item": "lamp"}'}
            reply = [{"id": "id-1", "type": "function", "function": function}]
        else:
            reply = _act("price", '{"item": "lamp"}')
        self.script = [*self.script, reply]
        return super().call(messages, *args, **kwargs)


def _price(real: list[str], failures: int) -> Any:
    @tool("price")
    def price(item: str) -> str:
        """Look a price up."""
        real.append("price")
        if len(real) <= failures:
            raise ConnectionError("shop is down")
        return "42"

    return price


def _calls(events: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    for event in events:
        EventAdapter.validate_python(event)
    return [event["payload"] for event in events if event["kind"] == kind]


def _run(
    *, native: bool = False, tool_failures: int = 0, model_failures: int = 0
) -> tuple[Any, list[str], _Asker]:
    real: list[str] = []
    llm = _Asker(model="fake-model", native_tools=native, failures=model_failures)
    crew = instrument(_crew(llm, [_price(real, tool_failures)]))
    return crew, real, llm


@pytest.fixture(params=[False, True], ids=["react", "native"])
def native(request: pytest.FixtureRequest) -> bool:
    return bool(request.param)


def _replays_exactly(events: list[dict[str, Any]], raw: str, *, native: bool) -> None:
    crew, real, llm = _run(native=native)
    result, report = replayed(events, "crewai", lambda _given: crew.kickoff())
    assert (real, llm._tried) == ([], 0), "replay made a real call"
    assert result.raw == raw
    assert report.divergences == []
    assert (report.fidelity, report.state_fidelity) == (1.0, 1.0)


def test_replay__a_tool_that_keeps_failing(native: bool) -> None:
    crew, _, _ = _run(native=native, tool_failures=99)
    result, events = record(crew.kickoff)

    calls = _calls(events, "tool.call")
    assert calls
    assert {call["status"] for call in calls} == {"error"}
    assert calls[0]["error"] == {"type": "ConnectionError", "message": "shop is down"}
    assert result.raw == "unknown"
    _replays_exactly(events, "unknown", native=native)


def test_replay__a_tool_that_fails_and_then_works() -> None:
    """CrewAI runs a failing tool twice for each failure it reports."""
    crew, real, _ = _run(tool_failures=2)
    result, events = record(crew.kickoff)

    assert len(real) == 3
    statuses = [call["status"] for call in _calls(events, "tool.call")]
    assert statuses == ["error", "ok"]
    _replays_exactly(events, result.raw, native=False)


def test_replay__a_model_call_that_fails_and_is_tried_again() -> None:
    crew, _, _ = _run(model_failures=1)
    result, events = record(crew.kickoff)

    calls = _calls(events, "llm.call")
    assert calls[0]["error"] == {"type": "Exception", "message": "overloaded"}
    assert [bool(call.get("error")) for call in calls] == [True, False, False]
    _replays_exactly(events, result.raw, native=False)


def test_replay__a_crew_that_a_model_error_ended() -> None:
    crew, _, _ = _run(model_failures=99)

    def run() -> None:
        with pytest.raises(ConnectionError):
            crew.kickoff()

    _, events = record(run)
    again, real, llm = _run()
    replay._reset_entrypoints_for_tests()
    try:
        replay.entrypoint(lambda _given: again.kickoff(), framework="crewai")
        report = replay.Session(bundle_of(events, "crewai")).run_to()
    finally:
        replay._reset_entrypoints_for_tests()
    assert (real, llm._tried) == ([], 0)
    assert report.fidelity == 1.0
    assert str(report.failed_with) == "overloaded"


def test_recording__a_tool_policy_denied_did_not_fail() -> None:
    def deny(_request: httpx.Request) -> httpx.Response:
        body = {"decision": "deny", "policy_id": "p", "reasons": [], "mode": "enforce"}
        return httpx.Response(200, json=body)

    hook = PolicyHook(
        endpoint="http://unused.test",
        api_key="k",
        mode=PolicyMode.ENFORCE,
        client=httpx.Client(transport=httpx.MockTransport(deny)),
    )
    real: list[str] = []
    llm = _CountingLLM(
        model="fake-model",
        script=[_act("price", '{"item": "lamp"}')] + ["Final Answer: no"] * 9,
    )
    crew = instrument(_crew(llm, [_price(real, 0)]), policy_hook=hook)

    def run() -> None:
        with pytest.raises(PolicyDenied):
            crew.kickoff()

    _, events = record(run)
    assert real == []
    assert _calls(events, "tool.call") == []


def test_fork__a_failed_tool_call_is_given_an_answer(native: bool) -> None:
    crew, _, _ = _run(native=native, tool_failures=99)
    _, events = record(crew.kickoff)
    again, real, _ = _run(native=native)
    fork = forked(
        events,
        "crewai",
        lambda _given: again.kickoff().raw,
        at=seq_of(events, "tool.call"),
        result="42",
    )
    assert (fork.status, fork.output, real) == ("finished", "42", [])


def test_fork__a_tool_call_that_worked_is_made_to_fail(native: bool) -> None:
    crew, _, _ = _run(native=native)
    _, events = record(crew.kickoff)
    again, real, _ = _run(native=native)
    fork = forked(
        events,
        "crewai",
        lambda _given: again.kickoff().raw,
        at=seq_of(events, "tool.call"),
        error=ConnectionError("shop is down"),
    )
    if native:
        assert (fork.status, fork.output, real) == ("finished", "unknown", [])
    else:
        # In this mode CrewAI tries the tool again itself, for real.
        assert (fork.status, real) == ("stopped", [])
        assert "live_tools=['price']" in str(fork.stopped)

"""Replaying a CrewAI run must never call a real model or tool (ADR-004)."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import pytest
from crewai import Agent, Crew, Process, Task
from crewai.events.event_bus import crewai_event_bus
from crewai.events.types.memory_events import MemorySaveStartedEvent
from crewai.events.types.tool_usage_events import ToolUsageStartedEvent
from crewai.llms.base_llm import BaseLLM, LLMCallType, llm_call_context
from crewai.tools import tool
from pydantic import Field, PrivateAttr
from replay_harness import record, replayed

from trazo.core.replay_report import ReplayDivergence
from trazo.integrations.crewai import instrument


class _CountingLLM(BaseLLM):
    """Drives the event bus like a real provider."""

    model: str = "fake-model"
    script: list[Any] = Field(default_factory=list)
    native_tools: bool = False
    _made: list[str] = PrivateAttr(default_factory=list)

    def supports_function_calling(self) -> bool:
        return self.native_tools

    def call(
        self,
        messages: Any,
        tools: Any = None,
        callbacks: Any = None,
        available_functions: Any = None,
        from_task: Any = None,
        from_agent: Any = None,
        response_model: Any = None,
    ) -> Any:
        with llm_call_context():
            self._emit_call_started_event(
                messages=messages, from_task=from_task, from_agent=from_agent
            )
            reply = self.script[len(self._made)]
            self._made.append("call")
            self._emit_call_completed_event(
                response=reply,
                call_type=LLMCallType.LLM_CALL,
                from_task=from_task,
                from_agent=from_agent,
                messages=messages,
                usage={"prompt_tokens": 10, "completion_tokens": 5},
            )
            return reply


def _act(name: str, arguments: str) -> str:
    return f"Thought: go\nAction: {name}\nAction Input: {arguments}"


_FINAL = "Final Answer: paid"


def _tools(calls: list[Any]) -> list[Any]:
    @tool("charge_card")
    def charge_card(amount: int, currency: str = "INR") -> str:
        """Charge the card."""
        calls.append((amount, currency))
        return f"receipt {len(calls)}"

    @tool("notify")
    def notify(who: str) -> None:
        """Tell somebody; returns nothing."""
        calls.append(who)

    return [charge_card, notify]


def _crew(llm: BaseLLM, tools: list[Any]) -> Crew:
    agent = Agent(
        role="Cashier",
        goal="Take payment",
        backstory="Careful",
        llm=llm,
        tools=tools,
        allow_delegation=False,
        verbose=False,
    )
    task = Task(description="Take payment", expected_output="done", agent=agent)
    return Crew(agents=[agent], tasks=[task], process=Process.sequential)


def _record(
    script: list[Any], **llm_options: Any
) -> tuple[list[Any], str, list[dict[str, Any]]]:
    calls: list[Any] = []
    llm = _CountingLLM(model="fake-model", script=script, **llm_options)
    result, events = record(lambda: instrument(_crew(llm, _tools(calls))).kickoff())
    assert len(llm._made) == len(script)
    return calls, result.raw, events


def _replay(
    events: list[dict[str, Any]],
    *,
    mode: str = "strict",
    script: list[Any] | None = None,
    crew: Callable[[BaseLLM, list[Any]], Crew] = _crew,
    **llm_options: Any,
) -> tuple[str, Any]:
    """Replays with a model whose real answers would be wrong, and fails if
    it, or any tool, is really called."""
    calls: list[Any] = []
    llm = _CountingLLM(
        model="fake-model", script=script or ["Final Answer: LIVE"] * 9, **llm_options
    )
    try:
        result, report = replayed(
            events,
            "crewai",
            lambda _given: instrument(crew(llm, _tools(calls))).kickoff(),
            mode=mode,
        )
    finally:
        assert llm._made == [], "replay called the real model"
        assert calls == [], "replay ran a real tool"
    return result.raw, report


def test_replay__calls_neither_the_model_nor_a_tool() -> None:
    calls, raw, events = _record([_act("charge_card", '{"amount": 5}'), _FINAL])
    assert calls == [(5, "INR")]

    replayed_raw, report = _replay(events)

    assert replayed_raw == raw == "paid"
    assert report.fidelity == 1.0
    assert report.state_fidelity == 1.0
    assert len(report.steps) == 3


def test_replay__several_tool_calls_including_a_repeat_and_a_null_result() -> None:
    """Enough calls to cross CrewAI's every-few-calls format reminder, one
    answered from CrewAI's own cache, one returning None."""
    script = [
        _act("charge_card", '{"amount": 1}'),
        _act("notify", '{"who": "ada"}'),
        _act("charge_card", '{"amount": 2, "currency": "EUR"}'),
        _act("charge_card", '{"amount": 1}'),
        _act("charge_card", '{"amount": 3}'),
        _act("charge_card", '{"amount": 4}'),
        _act("notify", '{"who": "bob"}'),
        _FINAL,
    ]
    _calls, raw, events = _record(script)

    replayed_raw, report = _replay(events)

    assert replayed_raw == raw
    assert report.divergences == []
    assert report.state_fidelity == 1.0


def test_replay__native_function_calling() -> None:
    request = [
        {
            "id": "call_1",
            "type": "function",
            "function": {"name": "charge_card", "arguments": '{"amount": 5}'},
        }
    ]
    calls, raw, events = _record([request, "paid"], native_tools=True)
    assert calls == [(5, "INR")]

    replayed_raw, report = _replay(events, native_tools=True)

    assert replayed_raw == raw
    assert report.divergences == []


def test_replay__a_changed_prompt_stops_a_strict_replay() -> None:
    _calls, _raw, events = _record([_act("charge_card", '{"amount": 5}'), _FINAL])

    def changed(llm: BaseLLM, tools: list[Any]) -> Crew:
        crew = _crew(llm, tools)
        crew.tasks[0].description = "Refund the payment"
        return crew

    with pytest.raises(ReplayDivergence, match=r"llm\.call"):
        _replay(events, crew=changed)


def test_replay__lenient_carries_on_past_a_changed_prompt() -> None:
    _calls, raw, events = _record([_act("charge_card", '{"amount": 5}'), _FINAL])

    def changed(llm: BaseLLM, tools: list[Any]) -> Crew:
        crew = _crew(llm, tools)
        crew.tasks[0].description = "Refund the payment"
        return crew

    replayed_raw, report = _replay(events, crew=changed, mode="lenient")

    assert replayed_raw == raw
    assert [d.kind for d in report.divergences] == ["llm.call", "llm.call"]


def _refused_event(event: Any) -> Any:
    def crew(llm: BaseLLM, tools: list[Any]) -> Crew:
        built = _crew(llm, tools)
        built.before_kickoff_callbacks = [
            lambda inputs: crewai_event_bus.emit(None, event) and inputs
        ]
        return built

    return crew


@pytest.mark.parametrize(
    "event",
    [
        ToolUsageStartedEvent(tool_name="mcp_tool", tool_args={}),
        MemorySaveStartedEvent(value="note"),
    ],
    ids=["tool-found-at-run-time", "crew-memory"],
)
def test_replay__refuses_a_call_it_has_no_way_to_answer(event: Any) -> None:
    _calls, _raw, events = _record([_FINAL])

    with pytest.raises(ReplayDivergence, match="unrecorded"):
        _replay(events, crew=_refused_event(event))


def test_replay__leaves_crewai_as_it_found_it() -> None:
    call = _CountingLLM.__dict__["call"]
    _calls, _raw, events = _record([_FINAL])
    _replay(events)

    assert _CountingLLM.__dict__["call"] is call
    assert "emit" not in crewai_event_bus.__dict__
    # and a normal recording still calls the real things
    calls, raw, _events = _record([_act("charge_card", '{"amount": 5}'), _FINAL])
    assert calls == [(5, "INR")]
    assert raw == "paid"

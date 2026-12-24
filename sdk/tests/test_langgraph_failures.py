"""LangGraph runs in which LangChain's own model or tool calls failed."""

from __future__ import annotations

from typing import Annotated, Any, TypedDict

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.tools import BaseTool, ToolException, tool
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from langgraph.types import RetryPolicy, interrupt
from pydantic import Field
from replay_harness import bundle_of, forked, record, replayed, seq_of

from trazo import replay
from trazo.core.events import EventAdapter
from trazo.integrations.langgraph import instrument


class _Chat(TypedDict):
    messages: Annotated[list[Any], add_messages]


class _Model(BaseChatModel):
    """Asks for ``lookup`` until it has seen a tool reply, then repeats it."""

    name_: str = "main"
    # How many calls fail before one works.
    failures: int = 0
    real: list[str] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "failing"

    @property
    def _identifying_params(self) -> dict[str, Any]:
        return {"model": self.name_}

    def _generate(self, messages: Any, *args: Any, **kwargs: Any) -> ChatResult:
        self.real.append(self.name_)
        if self.real.count(self.name_) <= self.failures:
            raise ConnectionError(f"{self.name_} is overloaded")
        last = messages[-1]
        reply = AIMessage(content=f"saw {last.content}")
        if last.type == "human":
            call = {"name": "lookup", "args": {"key": "a"}, "id": "id-1"}
            reply = AIMessage(content="", tool_calls=[call])
        return ChatResult(generations=[ChatGeneration(message=reply)])


def _model(real: list[str], **options: Any) -> _Model:
    model = _Model(**options)
    model.real = real  # as an argument, pydantic would copy it
    return model


def _lookup(real: list[str], error: Exception, **options: Any) -> BaseTool:
    @tool
    def lookup(key: str) -> str:
        """Look a key up."""
        real.append("lookup")
        raise error

    for name, value in options.items():
        setattr(lookup, name, value)
    return lookup


def _agent(ask: Any, tools: list[BaseTool], **node: Any) -> Any:
    graph = StateGraph(_Chat)
    graph.add_node("model", lambda s: {"messages": [ask(s["messages"])]}, **node)
    graph.add_node("tools", ToolNode(tools, handle_tool_errors=True))
    graph.add_edge(START, "model")
    graph.add_conditional_edges(
        "model", lambda s: "tools" if s["messages"][-1].tool_calls else END
    )
    graph.add_edge("tools", "model")
    return graph.compile()


_ASK = {"messages": [HumanMessage("go", id="h")]}


def _texts(result: Any) -> list[str]:
    return [str(m.content) for m in result["messages"]]


def _of(events: list[dict[str, Any]], kind: str) -> list[dict[str, Any]]:
    for event in events:
        EventAdapter.validate_python(event)
    return [event["payload"] for event in events if event["kind"] == kind]


@pytest.mark.parametrize(
    "error",
    [KeyError("a"), FileNotFoundError(2, "No such file", "a.txt"), ValueError("bad")],
    ids=repr,
)
def test_replay__the_model_is_shown_the_same_tool_error(error: Exception) -> None:
    def build(real: list[str]) -> Any:
        return instrument(_agent(_model(real).invoke, [_lookup(real, error)]))

    real: list[str] = []
    first, events = record(lambda: build(real).invoke(_ASK))
    [call] = _of(events, "tool.call")
    assert (call["status"], call["result"]) == ("error", None)
    assert call["error"]["type"] == type(error).__name__
    assert repr(error) in _texts(first)[2]

    again: list[str] = []
    second, report = replayed(
        events, "langgraph", lambda given: build(again).invoke(given)
    )

    assert again == [], "replay made a real call"
    assert _texts(second) == _texts(first)
    assert (report.fidelity, report.state_fidelity) == (1.0, 1.0)


def test_replay__a_tool_that_reports_its_own_failure() -> None:
    """LangChain turns it into a message with status ``error``, which is part
    of the state and of the next prompt."""

    def build(real: list[str]) -> Any:
        failing = _lookup(real, ToolException("no such key"), handle_tool_error=True)
        return instrument(_agent(_model(real).invoke, [failing]))

    first, events = record(lambda: build([]).invoke(_ASK))
    [call] = _of(events, "tool.call")
    assert (call["status"], call["result"]["status"]) == ("error", "error")
    assert first["messages"][2].status == "error"

    again: list[str] = []
    second, report = replayed(
        events, "langgraph", lambda given: build(again).invoke(given)
    )

    assert again == []
    assert second["messages"][2].status == "error"
    assert (report.fidelity, report.state_fidelity) == (1.0, 1.0)


def test_replay__a_fallback_model_answers_after_the_first_one_fails() -> None:
    def build(real: list[str]) -> Any:
        main = _model(real, failures=99)
        spare = _model(real, name_="spare")
        ask = main.with_fallbacks([spare])
        return instrument(_agent(ask.invoke, [_lookup(real, ValueError("bad"))]))

    made: list[str] = []
    first, events = record(lambda: build(made).invoke(_ASK))
    assert made == ["main", "spare", "lookup", "main", "spare"]
    calls = _of(events, "llm.call")
    assert [bool(call.get("error")) for call in calls] == [True, False, True, False]
    assert calls[0]["error"]["message"] == "main is overloaded"

    again: list[str] = []
    second, report = replayed(
        events, "langgraph", lambda given: build(again).invoke(given)
    )

    assert again == []
    assert _texts(second) == _texts(first)
    assert (report.fidelity, len(report.steps)) == (1.0, 5)


def test_replay__a_retried_node_fails_and_recovers_as_it_did() -> None:
    policy = RetryPolicy(max_attempts=3, initial_interval=0.0, jitter=False)

    def build(real: list[str]) -> Any:
        model = _model(real, failures=2)
        tools = [_lookup(real, ValueError("bad"))]
        return instrument(_agent(model.invoke, tools, retry_policy=policy))

    first, events = record(lambda: build([]).invoke(_ASK))
    failed = [bool(call.get("error")) for call in _of(events, "llm.call")]
    assert failed == [True, True, False, False]

    again: list[str] = []
    second, report = replayed(
        events, "langgraph", lambda given: build(again).invoke(given)
    )
    assert again == []
    assert _texts(second) == _texts(first)
    assert report.fidelity == 1.0


def test_replay__a_run_that_a_model_error_ended() -> None:
    def build(real: list[str]) -> Any:
        return instrument(_agent(_model(real, failures=9).invoke, []))

    def run() -> None:
        with pytest.raises(ConnectionError):
            build([]).invoke(_ASK)

    _, events = record(run)
    again: list[str] = []
    replay._reset_entrypoints_for_tests()
    try:
        replay.entrypoint(
            lambda given: build(again).invoke(given), framework="langgraph"
        )
        report = replay.Session(bundle_of(events, "langgraph")).run_to()
    finally:
        replay._reset_entrypoints_for_tests()

    assert again == []
    assert (report.fidelity, report.state_fidelity) == (1.0, 1.0)
    assert str(report.failed_with) == "main is overloaded"


def test_recording__a_tool_that_pauses_the_graph_has_not_failed() -> None:
    @tool
    def lookup(key: str) -> str:
        """Ask a person."""
        return str(interrupt("may I?"))

    graph = StateGraph(_Chat)
    graph.add_node("tools", ToolNode([lookup]))
    graph.add_edge(START, "tools")
    agent = graph.compile(checkpointer=InMemorySaver())
    call = {"name": "lookup", "args": {"key": "a"}, "id": "id-1"}
    given = {"messages": [AIMessage(content="", tool_calls=[call])]}
    config = {"configurable": {"thread_id": "t"}}

    _, events = record(lambda: instrument(agent).invoke(given, config=config))

    assert _of(events, "tool.call") == []


def test_fork__a_failed_tool_call_is_given_an_answer() -> None:
    def build(real: list[str]) -> Any:
        tools = [_lookup(real, ValueError("bad"))]
        return instrument(_agent(_model(real).invoke, tools))

    _, events = record(lambda: build([]).invoke(_ASK))
    again: list[str] = []
    fork = forked(
        events,
        "langgraph",
        lambda given: build(again).invoke(given),
        at=seq_of(events, "tool.call"),
        result="42",
    )
    assert again == ["main"], "only the model call that changed is real"
    assert _texts(fork.output)[-1] == "saw 42"


def test_fork__a_tool_call_that_worked_is_made_to_fail() -> None:
    @tool
    def lookup(key: str) -> str:
        """Look a key up."""
        return "42"

    def build(real: list[str]) -> Any:
        return instrument(_agent(_model(real).invoke, [lookup]))

    _, events = record(lambda: build([]).invoke(_ASK))
    fork = forked(
        events,
        "langgraph",
        lambda given: build([]).invoke(given),
        at=seq_of(events, "tool.call"),
        error=TimeoutError("no answer"),
    )
    assert "TimeoutError('no answer')" in _texts(fork.output)[-1]

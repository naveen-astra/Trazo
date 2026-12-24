"""Replaying a LangGraph run must never call a real model or tool
(ADR-004), whichever way the graph makes the call."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Annotated, Any, TypedDict

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.language_models.fake import FakeListLLM
from langchain_core.messages import AIMessage, AIMessageChunk, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.tools import BaseTool, tool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from pydantic import Field
from replay_harness import record, replayed

from trazo.core.replay_report import ReplayDivergence
from trazo.integrations.langgraph import instrument


class _State(TypedDict, total=False):
    q: str
    out: Any


class _Model(BaseChatModel):
    """Every real call gives a different answer, so a live call during
    replay changes the result as well as the counter."""

    calls: list[str] = Field(default_factory=list)
    tool_calls: list[dict[str, Any]] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "counting"

    def _reply(self) -> AIMessage:
        self.calls.append("call")
        if self.tool_calls and len(self.calls) == 1:
            return AIMessage(content="", tool_calls=self.tool_calls)
        return AIMessage(content=f"reply {len(self.calls)}")

    def _generate(self, messages: Any, *args: Any, **kwargs: Any) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self._reply())])

    def _stream(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        text = str(self._reply().content)
        for part in (text[:3], text[3:]):
            yield ChatGenerationChunk(message=AIMessageChunk(content=part))


def _graph(node: Callable[..., Any], state: Any = _State) -> Any:
    graph = StateGraph(state)
    graph.add_node("n", node)
    graph.add_edge(START, "n")
    graph.add_edge("n", END)
    return graph.compile()


def _tools(calls: list[Any]) -> tuple[BaseTool, BaseTool]:
    @tool
    def charge_card(amount: int) -> str:
        """Charge the card."""
        calls.append(amount)
        return f"receipt {len(calls)}"

    @tool(response_format="content_and_artifact")
    def lookup(key: str) -> tuple[str, dict[str, int]]:
        """Look a key up."""
        calls.append(key)
        return f"found {len(calls)}", {"n": len(calls)}

    return charge_card, lookup


def _check(node: Callable[..., Any], real_calls: list[Any]) -> Any:
    """Record ``node``, replay it, and require the same result, a perfect
    report and no real calls."""
    first, events = record(lambda: instrument(_graph(node)).invoke({"q": "hi"}))
    made = len(real_calls)
    assert made > 0

    second, report = replayed(
        events, "langgraph", lambda given: instrument(_graph(node)).invoke(given)
    )

    assert len(real_calls) == made, "replay made a real call"
    assert second == first
    assert report.fidelity == 1.0
    assert report.state_fidelity == 1.0
    return first


def test_replay__does_not_call_a_chat_model() -> None:
    model = _Model(calls=[])
    _check(lambda s: {"out": model.invoke(s["q"]).content}, model.calls)


def test_replay__does_not_call_a_chat_model_asynchronously() -> None:
    model = _Model(calls=[])

    def node(state: _State) -> dict[str, Any]:
        from langchain_core.runnables.config import ensure_config

        config = ensure_config()
        message = asyncio.run(model.ainvoke(state["q"], config))
        return {"out": message.content}

    _check(node, model.calls)


def test_replay__streams_the_recorded_answer() -> None:
    model = _Model(calls=[])

    def node(state: _State) -> dict[str, Any]:
        return {"out": "".join(str(c.content) for c in model.stream(state["q"]))}

    assert _check(node, model.calls)["out"] == "reply 1"


def test_replay__does_not_run_a_tool() -> None:
    calls: list[Any] = []
    charge_card, _lookup = _tools(calls)
    result = _check(lambda s: {"out": charge_card.invoke({"amount": 5})}, calls)
    assert result["out"] == "receipt 1"


def test_replay__does_not_run_a_tool_asynchronously() -> None:
    calls: list[Any] = []
    charge_card, _lookup = _tools(calls)

    def node(state: _State) -> dict[str, Any]:
        from langchain_core.runnables.config import ensure_config

        config = ensure_config()
        return {"out": asyncio.run(charge_card.ainvoke({"amount": 5}, config))}

    _check(node, calls)


def test_replay__keeps_the_tool_usable_afterwards() -> None:
    calls: list[Any] = []
    charge_card, _lookup = _tools(calls)
    _check(lambda s: {"out": charge_card.invoke({"amount": 5})}, calls)

    assert charge_card.invoke({"amount": 7}) == "receipt 2"
    assert calls == [5, 7]


def test_replay__model_requested_tool_calls_come_back_as_messages() -> None:
    """The ordinary agent loop: a model asks for tools, ToolNode runs them
    in parallel, and the model answers."""

    class _Chat(TypedDict):
        messages: Annotated[list[Any], add_messages]

    calls: list[Any] = []
    tools = list(_tools(calls))
    model = _Model(
        calls=[],
        tool_calls=[
            {"name": "charge_card", "args": {"amount": 5}, "id": "c1"},
            {"name": "lookup", "args": {"key": "k"}, "id": "c2"},
        ],
    )

    def build() -> Any:
        graph = StateGraph(_Chat)
        graph.add_node("ask", lambda s: {"messages": [model.invoke(s["messages"])]})
        graph.add_node("tools", ToolNode(tools))
        graph.add_node("answer", lambda s: {"messages": [model.invoke(s["messages"])]})
        graph.add_edge(START, "ask")
        graph.add_edge("ask", "tools")
        graph.add_edge("tools", "answer")
        graph.add_edge("answer", END)
        return graph.compile()

    question = {"messages": [HumanMessage(content="pay", id="h1")]}
    first, events = record(lambda: instrument(build()).invoke(question))
    made = (len(calls), len(model.calls))
    assert made == (2, 2)

    second, report = replayed(
        events, "langgraph", lambda _given: instrument(build()).invoke(question)
    )

    assert (len(calls), len(model.calls)) == made
    # add_messages gives the tool messages random ids; nothing else differs.
    for messages in (first["messages"], second["messages"]):
        for message in messages:
            message.id = None
    assert second["messages"] == first["messages"]
    assert [m.type for m in second["messages"]] == ["human", "ai", "tool", "tool", "ai"]
    assert report.fidelity == 1.0
    assert report.state_fidelity == 1.0


def test_replay__a_changed_tool_call_stops_a_strict_replay() -> None:
    """Even though the agent catches every tool error, as many do."""
    calls: list[Any] = []
    charge_card, _lookup = _tools(calls)

    def node_for(amount: int) -> Callable[..., Any]:
        def node(state: _State) -> dict[str, Any]:
            try:
                return {"out": charge_card.invoke({"amount": amount})}
            except Exception as exc:
                return {"out": f"tool failed: {type(exc).__name__}"}

        return node

    _first, events = record(lambda: instrument(_graph(node_for(5))).invoke({"q": "hi"}))
    with pytest.raises(ReplayDivergence, match=r"tool\.call"):
        replayed(
            events,
            "langgraph",
            lambda given: instrument(_graph(node_for(500))).invoke(given),
        )

    assert calls == [5]


def test_replay__lenient_answers_a_changed_call_from_the_recording() -> None:
    calls: list[Any] = []
    charge_card, _lookup = _tools(calls)
    _first, events = record(
        lambda: instrument(
            _graph(lambda s: {"out": charge_card.invoke({"amount": 5})})
        ).invoke({"q": "hi"})
    )

    second, report = replayed(
        events,
        "langgraph",
        lambda given: instrument(
            _graph(lambda s: {"out": charge_card.invoke({"amount": 500})})
        ).invoke(given),
        mode="lenient",
    )

    assert second["out"] == "receipt 1"
    assert len(report.divergences) == 1
    assert calls == [5]


@pytest.mark.parametrize("mode", ["strict", "lenient"])
def test_replay__refuses_a_text_completion_model(mode: str) -> None:
    """Those are not recorded, so there is no answer to give."""
    model = FakeListLLM(responses=["a", "b"])
    _first, events = record(
        lambda: instrument(_graph(lambda s: {"out": model.invoke("x")})).invoke({})
    )
    assert model.i == 1

    with pytest.raises(ReplayDivergence, match="unrecorded"):
        replayed(
            events,
            "langgraph",
            lambda given: instrument(
                _graph(lambda s: {"out": model.invoke("x")})
            ).invoke(given),
            mode=mode,
        )
    assert model.i == 1


def test_replay__refuses_event_streaming() -> None:
    model = _Model(calls=[])
    if not hasattr(BaseChatModel, "_chat_model_stream_v3"):
        pytest.skip("this langchain-core has no event streaming")

    def node(state: _State) -> dict[str, Any]:
        for _event in model.stream_events(state["q"], version="v3"):
            pass
        return {"out": "done"}

    _first, events = record(lambda: instrument(_graph(node)).invoke({"q": "hi"}))
    made = len(model.calls)

    with pytest.raises(ReplayDivergence):
        replayed(
            events, "langgraph", lambda given: instrument(_graph(node)).invoke(given)
        )
    assert len(model.calls) == made


def test_replay__large_results_are_fetched_not_handed_over_as_a_reference(
    tmp_path: Path,
) -> None:
    """The control plane stores any field over 32 KB as a blob."""
    page = "x" * 40_000

    @tool
    def fetch(url: str) -> str:
        """Fetch a page."""
        return page

    def node(state: _State) -> dict[str, Any]:
        return {"out": len(fetch.invoke({"url": "u"}))}

    _first, events = record(lambda: instrument(_graph(node)).invoke({"q": "hi"}))
    (tmp_path / "blobs").mkdir()
    (tmp_path / "blobs" / "abc").write_text(json.dumps(page), encoding="utf-8")
    for event in events:
        if event["kind"] == "tool.call":
            event["payload"]["result"] = {"$blob": "sha256:abc"}

    second, report = replayed(
        events,
        "langgraph",
        lambda given: instrument(_graph(node)).invoke(given),
        cache_dir=tmp_path,
    )

    assert second["out"] == 40_000
    assert report.state_fidelity == 1.0


def test_recording_is_unaffected_once_replay_is_installed() -> None:
    model = _Model(calls=[])
    _check(lambda s: {"out": model.invoke(s["q"]).content}, model.calls)

    result, events = record(
        lambda: instrument(
            _graph(lambda s: {"out": model.invoke(s["q"]).content})
        ).invoke({"q": "again"})
    )

    assert result["out"] == "reply 2"
    assert sum(1 for e in events if e["kind"] == "llm.call") == 1

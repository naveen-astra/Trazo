"""Every recorded way of running a LangGraph graph gives the same trace, is
governed by policy, and replays without calling anything."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from typing import Annotated, Any, TypedDict

import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    HumanMessage,
    ToolMessage,
)
from langchain_core.outputs import ChatGeneration, ChatGenerationChunk, ChatResult
from langchain_core.tools import tool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from langgraph.pregel import Pregel
from pydantic import Field
from replay_harness import bundle_of, record, replayed

from trazo import replay
from trazo.core.context import current_run_context
from trazo.core.context import init as context_init
from trazo.core.recorder import Recorder
from trazo.errors import NotRecordedError, PolicyDenied
from trazo.integrations.langgraph import instrument
from trazo.integrations.langgraph.adapter import _ASYNC_IS_RECORDED, _NOT_RECORDED

_USAGE = {"input_tokens": 1_000_000, "output_tokens": 3, "total_tokens": 1_000_003}


class _Shipper:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def enqueue(self, event: dict[str, Any]) -> None:
        self.events.append(event)

    def flush_and_stop(self, *, timeout: float = 5.0) -> None:
        pass

    def of(self, kind: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e["kind"] == kind]


class _Chat(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]


class _Model(BaseChatModel):
    """Asks for both tools at once, then answers."""

    model_name: str = "gpt-4o"
    calls: list[int] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "fake"

    def _reply(self, messages: list[BaseMessage]) -> dict[str, Any]:
        self.calls.append(1)
        if isinstance(messages[-1], ToolMessage):
            return {"content": "done", "usage_metadata": _USAGE}
        return {
            "content": "",
            "usage_metadata": _USAGE,
            "tool_calls": [
                {"name": "look_up", "args": {"q": "a"}, "id": "1"},
                {"name": "send_email", "args": {"to": "b"}, "id": "2"},
            ],
        }

    def _generate(
        self, messages: list[BaseMessage], *args: Any, **kwargs: Any
    ) -> ChatResult:
        message = AIMessage(**self._reply(messages))
        return ChatResult(generations=[ChatGeneration(message=message)])


class _StreamingModel(_Model):
    def _stream(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> Any:
        reply = self._reply(messages)
        reply.pop("tool_calls", None)
        yield ChatGenerationChunk(message=AIMessageChunk("do"))
        yield ChatGenerationChunk(
            message=AIMessageChunk("ne", usage_metadata=reply["usage_metadata"])
        )


def _agent(model: _Model, sent: list[str]) -> Any:
    @tool
    def look_up(q: str) -> str:
        """Look something up."""
        sent.append("look_up")
        return f"found {q}"

    @tool
    def send_email(to: str) -> str:
        """Send an email."""
        sent.append("send_email")
        return f"sent to {to}"

    def think(state: _Chat) -> dict[str, Any]:
        return {"messages": [model.invoke(state["messages"])]}

    def route(state: _Chat) -> str:
        return "act" if state["messages"][-1].tool_calls else END  # type: ignore[union-attr]

    builder = StateGraph(_Chat)
    builder.add_node("think", think)
    builder.add_node("act", ToolNode([look_up, send_email], handle_tool_errors=False))
    builder.add_edge(START, "think")
    builder.add_conditional_edges("think", route, ["act", END])
    builder.add_edge("act", "think")
    return builder.compile()


def _input() -> dict[str, Any]:
    return {"messages": [HumanMessage("go")]}


async def _drain(chunks: Any) -> None:
    async for _ in chunks:
        pass


_WAYS: dict[str, Callable[[Any], Any]] = {
    "invoke": lambda g: g.invoke(_input()),
    "stream": lambda g: list(g.stream(_input())),
    "stream messages": lambda g: list(g.stream(_input(), stream_mode="messages")),
    "ainvoke": lambda g: asyncio.run(g.ainvoke(_input())),
    "astream": lambda g: asyncio.run(_drain(g.astream(_input()))),
    "astream_events": lambda g: asyncio.run(
        _drain(g.astream_events(_input(), version="v2"))
    ),
    "with_config": lambda g: g.with_config(recursion_limit=9).invoke(_input()),
}
_needs_async = pytest.mark.skipif(
    not _ASYNC_IS_RECORDED, reason="async runs are refused on Python 3.10"
)
_every_way = pytest.mark.parametrize(
    "run",
    [
        pytest.param(run, id=name, marks=[_needs_async] if name[0] == "a" else [])
        for name, run in _WAYS.items()
    ],
)


@pytest.fixture(autouse=True)
def _project() -> None:
    context_init(project="p")


@pytest.fixture
def shipper() -> _Shipper:
    return _Shipper()


def _shape(shipper: _Shipper) -> list[tuple[Any, ...]]:
    """What a trace says, without ids and times. Parallel tool calls finish in
    either order, so it is sorted."""
    return sorted(
        (e["kind"], e.get("agent_id") or "", e.get("fingerprint") or "")
        for e in shipper.events
    )


@_every_way
def test_trace__is_the_same_however_the_graph_is_run(
    run: Callable[[Any], Any], shipper: _Shipper
) -> None:
    baseline = _Shipper()
    _WAYS["invoke"](
        instrument(_agent(_Model(), []), recorder=Recorder(shipper=baseline))
    )

    run(instrument(_agent(_Model(), []), recorder=Recorder(shipper=shipper)))

    assert _shape(shipper) == _shape(baseline)
    assert shipper.events[0]["kind"] == "run.started"
    assert shipper.events[-1]["kind"] == "run.finished"
    [finished] = shipper.of("run.finished")
    assert finished["payload"]["status"] == "ok"
    assert finished["payload"]["totals"]["events"] == len(shipper.events)
    assert finished["payload"]["totals"]["tokens_in"] == 2_000_000
    assert finished["payload"]["totals"]["cost_usd"] > 0
    assert sorted(e["seq"] for e in shipper.events) == list(range(len(shipper.events)))


class _DenyEmail:
    def check(self, *, tool_name: str | None, **_: Any) -> None:
        if tool_name == "send_email":
            raise PolicyDenied(decision="deny", policy_id="no_email", reasons=[])


@_every_way
def test_policy__a_denied_tool_never_runs(
    run: Callable[[Any], Any], shipper: _Shipper
) -> None:
    """``look_up`` is allowed and starts at the same moment, which must not
    wave the denied ``send_email`` through."""
    sent: list[str] = []
    graph = instrument(
        _agent(_Model(), sent),
        recorder=Recorder(shipper=shipper),
        policy_hook=_DenyEmail(),  # type: ignore[arg-type]
    )

    with pytest.raises(PolicyDenied):
        run(graph)

    assert "send_email" not in sent
    assert shipper.of("run.finished")[0]["payload"]["status"] == "error"


@_every_way
def test_replay__calls_nothing(run: Callable[[Any], Any]) -> None:
    real = _Model(calls=[])
    _, events = record(lambda: run(instrument(_agent(real, []))))
    assert len(real.calls) == 2

    model, sent = _Model(calls=[]), []
    _, report = replayed(
        events, "langgraph", lambda _: run(instrument(_agent(model, sent)))
    )

    assert (model.calls, sent) == ([], [])
    assert len(report.steps) == 4
    assert report.fidelity == 1.0
    assert report.state_fidelity == 1.0


@_needs_async
def test_replay__an_async_entrypoint_is_really_run() -> None:
    """Left unawaited, it would be reported as a perfect replay of nothing."""
    _, events = record(lambda: _WAYS["ainvoke"](instrument(_agent(_Model(), []))))

    async def entrypoint(_: Any) -> Any:
        return await instrument(_agent(_Model(), [])).ainvoke(_input())

    replay.entrypoint(entrypoint, framework="langgraph")
    try:
        report = replay.Session(bundle_of(events, "langgraph")).run_to()
    finally:
        replay._reset_entrypoints_for_tests()

    assert len(report.steps) == 4


def test_stream__tokens_and_cost_of_a_streamed_answer_are_recorded(
    shipper: _Shipper,
) -> None:
    graph = instrument(
        _agent(_StreamingModel(), []), recorder=Recorder(shipper=shipper)
    )

    chunks = list(graph.stream(_input(), stream_mode="messages"))

    assert [message.content for message, _ in chunks][:2] == ["do", "ne"]
    [call] = shipper.of("llm.call")
    assert call["payload"]["tokens_in"] == 1_000_000
    assert call["payload"]["cost_usd"] > 0


def test_stream__the_run_is_not_current_in_the_callers_code(shipper: _Shipper) -> None:
    graph = instrument(_agent(_Model(), []), recorder=Recorder(shipper=shipper))

    for _ in graph.stream(_input()):
        assert current_run_context() is None


def test_stream__two_at_once_are_two_runs(shipper: _Shipper) -> None:
    graph = instrument(_agent(_Model(), []), recorder=Recorder(shipper=shipper))

    for _ in zip(graph.stream(_input()), graph.stream(_input()), strict=True):
        pass

    run_ids = {e["run_id"] for e in shipper.events}
    assert len(run_ids) == 2
    for run_id in run_ids:
        mine = [e["seq"] for e in shipper.events if e["run_id"] == run_id]
        assert sorted(mine) == list(range(len(shipper.events) // 2))


def test_stream__stopping_early_finishes_the_run_as_cancelled(
    shipper: _Shipper,
) -> None:
    graph = instrument(_agent(_Model(), []), recorder=Recorder(shipper=shipper))

    chunks = graph.stream(_input())
    next(chunks)
    chunks.close()

    [finished] = shipper.of("run.finished")
    assert finished["payload"]["status"] == "cancelled"


@_needs_async
def test_astream__stopping_early_finishes_the_run_as_cancelled(
    shipper: _Shipper,
) -> None:
    graph = instrument(_agent(_Model(), []), recorder=Recorder(shipper=shipper))

    async def main() -> None:
        chunks = graph.astream(_input())
        await anext(chunks)
        await chunks.aclose()

    asyncio.run(main())

    [finished] = shipper.of("run.finished")
    assert finished["payload"]["status"] == "cancelled"


@_needs_async
def test_ainvoke__a_cancelled_task_finishes_the_run_as_cancelled(
    shipper: _Shipper,
) -> None:
    async def wait(state: _Chat) -> dict[str, Any]:
        await asyncio.sleep(30)
        return {}

    builder = StateGraph(_Chat)
    builder.add_node("wait", wait)
    builder.add_edge(START, "wait")
    graph = instrument(builder.compile(), recorder=Recorder(shipper=shipper))

    async def main() -> None:
        with pytest.raises(asyncio.TimeoutError):
            await asyncio.wait_for(graph.ainvoke(_input()), timeout=0.2)

    asyncio.run(main())

    [finished] = shipper.of("run.finished")
    assert finished["payload"]["status"] == "cancelled"


@pytest.mark.parametrize("method", ["ainvoke", "astream", "astream_events"])
def test_async_runs_are_refused_where_they_cannot_be_traced(
    method: str, monkeypatch: pytest.MonkeyPatch, shipper: _Shipper
) -> None:
    monkeypatch.setattr(
        "trazo.integrations.langgraph.adapter._ASYNC_IS_RECORDED", False
    )
    graph = instrument(_agent(_Model(), []), recorder=Recorder(shipper=shipper))

    with pytest.raises(NotRecordedError, match=r"Python 3\.11"):
        result = getattr(graph, method)(_input())
        asyncio.run(result)
    assert shipper.events == []


@_needs_async
def test_ainvoke__async_nodes_are_recorded_and_replayed() -> None:
    def build(model: _Model) -> Any:
        async def think(state: _Chat) -> dict[str, Any]:
            return {
                "messages": [await model.ainvoke([ToolMessage("x", tool_call_id="1")])]
            }

        builder = StateGraph(_Chat)
        builder.add_node("think", think)
        builder.add_edge(START, "think")
        return instrument(builder.compile())

    _, events = record(lambda: _WAYS["ainvoke"](build(_Model())))
    model = _Model(calls=[])
    result, report = replayed(
        events, "langgraph", lambda _: _WAYS["ainvoke"](build(model))
    )

    assert [e["agent_id"] for e in events if e["kind"] == "llm.call"] == ["think"]
    assert result["messages"][-1].content == "done"
    assert (model.calls, report.fidelity) == ([], 1.0)


@pytest.mark.parametrize("method", ["batch", "abatch", "transform", "pipe", "as_tool"])
def test_unrecorded_ways_to_run_the_graph_are_refused(method: str) -> None:
    graph = instrument(_agent(_Model(), []), recorder=Recorder(shipper=_Shipper()))

    with pytest.raises(NotRecordedError, match=f"{method} is not recorded"):
        getattr(graph, method)
    assert not hasattr(graph, method)
    assert graph.get_graph().nodes  # only looking is still fine


def test_every_public_part_of_a_langgraph_graph_is_accounted_for() -> None:
    """Anything not recorded or refused passes straight through, so a new way to
    run a graph in a later LangGraph release would go unrecorded in silence."""
    recorded = {"invoke", "ainvoke", "stream", "astream", "astream_events"}
    only_looks_or_edits = {
        "InputType",
        "OutputType",
        "abulk_update_state",
        "aclear_cache",
        "aget_graph",
        "aget_state",
        "aget_state_history",
        "aget_subgraphs",
        "aupdate_state",
        "bulk_update_state",
        "cache",
        "cache_policy",
        "checkpointer",
        "clear_cache",
        "config",
        "config_schema",
        "config_specs",
        "context_schema",
        "get_config_jsonschema",
        "get_context_jsonschema",
        "get_graph",
        "get_input_jsonschema",
        "get_input_schema",
        "get_name",
        "get_output_jsonschema",
        "get_output_schema",
        "get_prompts",
        "get_state",
        "get_state_history",
        "get_subgraphs",
        "input_schema",
        "name",
        "output_schema",
        "retry_policy",
        "step_timeout",
        "store",
        "stream_channels",
        "stream_channels_asis",
        "stream_channels_list",
        "stream_eager",
        "stream_mode",
        "update_state",
        "validate",
    }
    public = {name for name in dir(Pregel) if not name.startswith("_")}

    assert (
        public - recorded - {"with_config"} - _NOT_RECORDED - only_looks_or_edits
        == set()
    )

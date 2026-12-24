"""Forking a LangGraph run that uses LangChain's own models and tools."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, TypedDict

import httpx
import pytest
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.language_models.fake import FakeListLLM
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import BaseTool, tool
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages
from langgraph.prebuilt import ToolNode
from pydantic import Field
from replay_harness import forked, record, seq_of

from trazo.core.policy import PolicyHook, PolicyMode
from trazo.errors import PolicyDenied
from trazo.integrations.langgraph import instrument


class _Chat(TypedDict):
    messages: Annotated[list[Any], add_messages]


class _Buyer(BaseChatModel):
    """Checks the stock, then buys or refunds depending on the answer."""

    prompts: list[str] = Field(default_factory=list)

    @property
    def _llm_type(self) -> str:
        return "buyer"

    def _generate(self, messages: Any, *args: Any, **kwargs: Any) -> ChatResult:
        last = messages[-1]
        self.prompts.append(str(last.content))
        name = None
        if last.type == "human":
            name = "check_stock"
        elif last.content == "in stock":
            name = "buy"
        elif last.content == "sold out":
            name = "refund"
        reply = AIMessage(content="done")
        if name is not None:
            call = {"name": name, "args": {"item": "lamp"}, "id": f"id-{name}"}
            reply = AIMessage(content="", tool_calls=[call])
        return ChatResult(
            generations=[ChatGeneration(message=reply)],
            llm_output={"token_usage": {"prompt_tokens": 7, "completion_tokens": 2}},
        )


def _tools(real: list[Any]) -> list[BaseTool]:
    @tool
    def check_stock(item: str) -> str:
        """Look at the stock."""
        real.append("check_stock")
        return "in stock"

    @tool
    def buy(item: str) -> str:
        """Buy it."""
        real.append("buy")
        return "bought"

    @tool
    def refund(item: str, config: RunnableConfig) -> str:
        """Refund it. Takes the config, which LangChain injects."""
        real.append(("refund", bool(config.get("callbacks"))))
        return "refunded"

    return [check_stock, buy, refund]


def _agent(model: _Buyer, tools: list[BaseTool]) -> Any:
    graph = StateGraph(_Chat)
    graph.add_node("model", lambda s: {"messages": [model.invoke(s["messages"])]})
    graph.add_node("tools", ToolNode(tools))
    graph.add_edge(START, "model")
    graph.add_conditional_edges(
        "model", lambda s: "tools" if s["messages"][-1].tool_calls else END
    )
    graph.add_edge("tools", "model")
    return graph.compile()


@pytest.fixture
def events() -> list[dict[str, Any]]:
    real: list[Any] = []
    _result, recorded = record(
        lambda: instrument(_agent(_Buyer(), _tools(real))).invoke(
            {"messages": [HumanMessage("get me a lamp")]}
        )
    )
    assert real == ["check_stock", "buy"]
    return recorded


def _fork(
    events: list[dict[str, Any]], policy_hook: PolicyHook | None = None, **options: Any
) -> tuple[Any, _Buyer, list[Any]]:
    model, real = _Buyer(), []  # type: ignore[var-annotated]
    report = forked(
        events,
        "langgraph",
        lambda given: instrument(
            _agent(model, _tools(real)), policy_hook=policy_hook
        ).invoke(given),
        **options,
    )
    return report, model, real


def test_fork__goes_live_only_after_the_change(events: list[dict[str, Any]]) -> None:
    at = seq_of(events, "tool.call")
    report, model, real = _fork(events, at=at, result="sold out")

    assert model.prompts == ["sold out"], "only the changed prompt is really asked"
    assert real == []
    assert report.stopped.call.name == "refund"
    assert report.live_calls[0].result["tokens_in"] == 7


def test_fork__runs_an_allowed_tool_the_way_langchain_does(
    events: list[dict[str, Any]],
) -> None:
    at = seq_of(events, "tool.call")
    report, model, real = _fork(events, at=at, result="sold out", live_tools=["refund"])

    assert real == [("refund", True)], "the injected config has to get through"
    assert model.prompts == ["sold out", "refunded"]
    assert report.status == "finished"
    assert report.output["messages"][-1].content == "done"
    assert [e.payload["tool_name"] for e in report.dropped if "tool" in e.kind] == [
        "buy"
    ]


def test_fork__with_the_recorded_result_makes_no_real_call(
    events: list[dict[str, Any]],
) -> None:
    at = seq_of(events, "tool.call")
    report, model, real = _fork(events, at=at, result="in stock")
    assert (model.prompts, real, report.dropped) == ([], [], [])
    assert report.status == "finished"


def test_fork__can_change_a_model_reply_given_as_a_message(
    events: list[dict[str, Any]],
) -> None:
    call = {"name": "refund", "args": {"item": "lamp"}, "id": "x"}
    reply = AIMessage(content="", tool_calls=[call])
    report, model, real = _fork(events, at=seq_of(events, "llm.call"), result=reply)
    assert (model.prompts, real) == ([], [])
    assert report.stopped.call.name == "refund"


def test_fork__is_governed_by_policy(events: list[dict[str, Any]]) -> None:
    def decide(request: httpx.Request) -> httpx.Response:
        denied = b'"refund"' in request.content
        body = {
            "decision": "deny" if denied else "allow",
            "policy_id": "no_refunds",
            "reasons": ["no"] if denied else [],
        }
        return httpx.Response(200, json=body)

    hook = PolicyHook(
        endpoint="http://unused.test",
        api_key="",
        mode=PolicyMode.ENFORCE,
        client=httpx.Client(transport=httpx.MockTransport(decide)),
    )
    report, _model, real = _fork(
        events,
        hook,
        at=seq_of(events, "tool.call"),
        result="sold out",
        live_tools=["refund"],
    )
    assert real == [], "a denied tool ran in a fork"
    assert isinstance(report.error, PolicyDenied)


def test_fork__runs_async_calls() -> None:
    real: list[Any] = []

    @tool
    async def fetch(key: str) -> str:
        """Fetch."""
        real.append(key)
        return f"value of {key}"

    @tool
    def store(key: str) -> str:
        """Store; has no async version of its own."""
        real.append(f"store {key}")
        return "stored"

    def node(state: Any) -> dict[str, Any]:
        from langchain_core.runnables.config import ensure_config

        async def go(config: RunnableConfig) -> str:
            first = await fetch.ainvoke({"key": "a"}, config)
            second = await fetch.ainvoke({"key": first}, config)
            return str(await store.ainvoke({"key": second}, config))

        return {"messages": [asyncio.run(go(ensure_config()))]}

    def graph() -> Any:
        built = StateGraph(_Chat)
        built.add_node("n", node)
        built.add_edge(START, "n")
        built.add_edge("n", END)
        return instrument(built.compile())

    _result, events = record(lambda: graph().invoke({"messages": []}))
    real.clear()
    report = forked(
        events,
        "langgraph",
        lambda given: graph().invoke(given),
        at=seq_of(events, "tool.call"),
        result="b",
        live_tools=["fetch", "store"],
    )

    assert real == ["b", "store value of b"]
    assert report.status == "finished"
    assert report.live_calls[0].result["result"] == "value of b"  # type: ignore[index]


def test_fork__refuses_a_model_it_cannot_intercept(
    events: list[dict[str, Any]],
) -> None:
    text_model = FakeListLLM(responses=["LIVE"])
    model, real = _Buyer(), []  # type: ignore[var-annotated]

    def run(given: Any) -> Any:
        graph = StateGraph(_Chat)
        graph.add_node("model", lambda s: {"messages": [model.invoke(s["messages"])]})
        graph.add_node("text", lambda s: {"messages": [text_model.invoke("hi")]})
        graph.add_edge(START, "model")
        graph.add_edge("model", "text")
        graph.add_edge("text", END)
        return instrument(graph.compile()).invoke(given)

    report = forked(
        events, "langgraph", run, at=seq_of(events, "llm.call"), result="hello"
    )
    assert real == []
    assert report.status == "stopped"

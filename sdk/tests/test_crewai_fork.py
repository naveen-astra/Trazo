"""Forking a CrewAI run."""

from __future__ import annotations

from typing import Any

import httpx
import pytest
from crewai.tools import tool
from pydantic import PrivateAttr
from replay_harness import forked, record, seq_of
from test_crewai_replay import _act, _CountingLLM, _crew

from trazo.core.policy import PolicyHook, PolicyMode
from trazo.errors import PolicyDenied
from trazo.integrations.crewai import instrument


class _Buyer(_CountingLLM):
    """Answers by the last tool result it was shown, not from a script."""

    _asked: list[str] = PrivateAttr(default_factory=list)

    def call(self, messages: Any, *args: Any, **kwargs: Any) -> Any:
        text = str(messages)
        if "refunded" in text or "bought" in text:
            reply: Any = "done" if self.native_tools else "Final Answer: done"
        elif "sold out" in text:
            reply = self._use("refund")
        elif "in stock" in text:
            reply = self._use("buy")
        else:
            reply = self._use("check_stock")
        self._asked.append(text)
        self.script = [*self.script, reply]
        # The parent emits the events, as a provider's own super().call()
        # chain might: it must not count as a second model call.
        return super().call(messages, *args, **kwargs)

    def _use(self, name: str) -> Any:
        arguments = '{"item": "lamp"}'
        if not self.native_tools:
            return _act(name, arguments)
        function = {"name": name, "arguments": arguments}
        return [{"id": f"id-{name}", "type": "function", "function": function}]


def _tools(real: list[str]) -> list[Any]:
    @tool("check_stock")
    def check_stock(item: str) -> str:
        """Look at the stock."""
        real.append("check_stock")
        return "in stock"

    @tool("buy")
    def buy(item: str) -> str:
        """Buy it."""
        real.append("buy")
        return "bought"

    @tool("refund")
    def refund(item: str) -> str:
        """Refund it."""
        real.append("refund")
        return "refunded"

    return [check_stock, buy, refund]


@pytest.fixture(params=[False, True], ids=["react", "native"])
def native(request: pytest.FixtureRequest) -> bool:
    return bool(request.param)


@pytest.fixture
def events(native: bool) -> list[dict[str, Any]]:
    real: list[str] = []
    llm = _Buyer(model="fake-model", native_tools=native)
    result, recorded = record(lambda: instrument(_crew(llm, _tools(real))).kickoff())
    assert (real, result.raw) == (["check_stock", "buy"], "done")
    return recorded


def _fork(
    events: list[dict[str, Any]],
    native: bool,
    policy_hook: PolicyHook | None = None,
    **options: Any,
) -> tuple[Any, _Buyer, list[str]]:
    llm = _Buyer(model="fake-model", native_tools=native)
    real: list[str] = []
    report = forked(
        events,
        "crewai",
        lambda _given: instrument(
            _crew(llm, _tools(real)), policy_hook=policy_hook
        ).kickoff(),
        **options,
    )
    return report, llm, real


def test_fork__stops_before_a_tool_that_was_not_allowed(
    events: list[dict[str, Any]], native: bool
) -> None:
    at = seq_of(events, "tool.call")
    report, llm, real = _fork(events, native, at=at, result="sold out")

    assert real == []
    assert len(llm._asked) == 1, "CrewAI swallows tool errors; the fork must hold"
    assert report.status == "stopped"
    assert report.stopped.call.name == "refund"


def test_fork__finishes_with_an_allowed_tool(
    events: list[dict[str, Any]], native: bool
) -> None:
    report, _llm, real = _fork(
        events,
        native,
        at=seq_of(events, "tool.call"),
        result="sold out",
        live_tools=["refund"],
    )

    assert real == ["refund"]
    assert report.status == "finished"
    assert report.output.raw == "done"
    assert [(c.name, c.source) for c in report.calls] == [
        ("fake-model", "recorded"),
        ("check_stock", "changed"),
        ("fake-model", "live"),
        ("refund", "live"),
        ("fake-model", "live"),
    ]
    assert report.live_calls[0].result["tokens_in"] == 10
    assert report.live_calls[1].result == {"result": "refunded"}
    assert [e.payload["tool_name"] for e in report.dropped if "tool" in e.kind] == [
        "buy"
    ]


def test_fork__with_the_recorded_result_makes_no_real_call(
    events: list[dict[str, Any]], native: bool
) -> None:
    at = seq_of(events, "tool.call")
    report, llm, real = _fork(events, native, at=at, result="in stock")
    assert (llm._asked, real, report.dropped) == ([], [], [])
    assert report.output.raw == "done"


def test_fork__is_governed_by_policy(
    events: list[dict[str, Any]], native: bool
) -> None:
    asked: list[bytes] = []

    def decide(request: httpx.Request) -> httpx.Response:
        asked.append(request.content)
        body = {"decision": "deny", "policy_id": "none", "reasons": ["no"]}
        return httpx.Response(200, json=body)

    hook = PolicyHook(
        endpoint="http://unused.test",
        api_key="",
        mode=PolicyMode.ENFORCE,
        client=httpx.Client(transport=httpx.MockTransport(decide)),
    )
    report, llm, real = _fork(
        events,
        native,
        hook,
        at=seq_of(events, "tool.call"),
        result="sold out",
        live_tools=["refund"],
    )

    assert real == [], "a denied tool ran in a fork"
    assert len(llm._asked) == 1, "the fork went on after the denial"
    assert asked and all(b"refund" in body for body in asked)
    assert isinstance(report.error, PolicyDenied)
    assert ("refund", "denied") in [(c.name, c.source) for c in report.calls]


def test_fork__does_not_call_a_cached_repeat_dropped() -> None:
    """A crew with ``cache=True`` answers a repeated tool call itself. The fork
    never sees the repeat, but the run did make it."""

    def ask(item: str, call_id: str) -> list[dict[str, Any]]:
        function = {"name": "check_stock", "arguments": f'{{"item": "{item}"}}'}
        return [{"id": call_id, "type": "function", "function": function}]

    def script() -> list[Any]:
        return [ask("lamp", "1"), ask("desk", "2"), ask("lamp", "3"), "done"]

    def crew(real: list[str]) -> Any:
        llm = _CountingLLM(model="fake-model", script=script(), native_tools=True)
        built = _crew(llm, _tools(real))
        built.cache = True
        return instrument(built)

    first: list[str] = []
    _result, events = record(lambda: crew(first).kickoff())
    assert len([e for e in events if e["kind"] == "tool.call"]) == 3
    assert first == ["check_stock", "check_stock"], "the repeat came from the cache"

    real: list[str] = []
    report = forked(
        events,
        "crewai",
        lambda _given: crew(real).kickoff(),
        at=seq_of(events, "tool.call"),
        result="in stock",
    )
    assert (real, report.status, report.dropped) == ([], "finished", [])

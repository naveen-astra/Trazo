"""Policy and replay both have to stand in front of a crew's tool however it
was written and however CrewAI calls it. ``@tool`` functions called through
native function calling used to slip past both: a denied tool still ran."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

import httpx
import pytest
from crewai.tools import BaseTool
from replay_harness import MemoryShipper, record, replayed
from test_crewai_replay import _FINAL, _act, _CountingLLM, _crew, _tools

from trazo.core.context import SdkConfig, config_scope
from trazo.core.policy import PolicyHook, PolicyMode
from trazo.core.recorder import Recorder
from trazo.errors import PolicyDenied
from trazo.integrations.crewai import instrument


def _function_tool(calls: list[Any]) -> Any:
    return _tools(calls)[0]


def _class_tool(calls: list[Any]) -> Any:
    class ChargeCard(BaseTool):
        name: str = "charge_card"
        description: str = "Charge the card."

        def _run(self, amount: int, currency: str = "INR") -> str:
            calls.append((amount, currency))
            return f"receipt {len(calls)}"

    return ChargeCard()


def _script(native: bool) -> list[Any]:
    if not native:
        return [_act("charge_card", '{"amount": 5}'), _FINAL]
    function = {"name": "charge_card", "arguments": '{"amount": 5}'}
    return [[{"id": "c1", "type": "function", "function": function}], "paid"]


def _llm(native: bool) -> _CountingLLM:
    return _CountingLLM(model="fake-model", script=_script(native), native_tools=native)


def _hook(decision: str, asked: list[Any]) -> PolicyHook:
    def handler(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        return httpx.Response(
            200, json={"decision": decision, "policy_id": "p", "reasons": ["r"]}
        )

    return PolicyHook(
        endpoint="http://policy.test",
        api_key="k",
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        mode=PolicyMode.ENFORCE,
        governed_side_effect_classes=frozenset({"external"}),
    )


_every_path = pytest.mark.parametrize("native", [False, True], ids=["react", "native"])
_every_tool = pytest.mark.parametrize(
    "make_tool", [_function_tool, _class_tool], ids=["@tool", "BaseTool"]
)


@_every_path
@_every_tool
def test_policy__a_denied_tool_never_runs(
    native: bool, make_tool: Callable[[list[Any]], Any]
) -> None:
    calls: list[Any] = []
    crew = _crew(_llm(native), [make_tool(calls)])
    config = SdkConfig(project="p", endpoint="http://unused.test", api_key="")

    with config_scope(config), pytest.raises(PolicyDenied):
        instrument(
            crew,
            recorder=Recorder(shipper=MemoryShipper()),
            policy_hook=_hook("deny", []),
        ).kickoff()

    assert calls == []


@_every_path
@_every_tool
def test_policy__an_allowed_tool_is_checked_once_and_runs_once(
    native: bool, make_tool: Callable[[list[Any]], Any]
) -> None:
    calls: list[Any] = []
    asked: list[Any] = []
    tool = make_tool(calls)
    before = dict(tool.__dict__)
    config = SdkConfig(project="p", endpoint="http://unused.test", api_key="")

    with config_scope(config):
        instrument(
            _crew(_llm(native), [tool]),
            recorder=Recorder(shipper=MemoryShipper()),
            policy_hook=_hook("allow", asked),
        ).kickoff()

    assert calls == [(5, "INR")]
    assert len(asked) == 1
    assert tool.__dict__.get("func") is before.get("func")
    assert "_run" not in tool.__dict__


@_every_path
@_every_tool
def test_replay__never_runs_the_tool(
    native: bool, make_tool: Callable[[list[Any]], Any]
) -> None:
    calls: list[Any] = []

    def run() -> Any:
        return instrument(_crew(_llm(native), [make_tool(calls)])).kickoff()

    first, events = record(run)
    assert calls == [(5, "INR")]

    second, report = replayed(events, "crewai", lambda _given: run())

    assert calls == [(5, "INR")]
    assert second.raw == first.raw
    assert report.fidelity == 1.0
    assert report.state_fidelity == 1.0

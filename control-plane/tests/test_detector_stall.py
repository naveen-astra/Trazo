"""Unit tests for StallDetector and the progress tracking it reads, from
synthetic streams: an agent is sent back again and again, and learns nothing."""

from __future__ import annotations

import itertools
from collections.abc import Callable
from typing import Any

import pytest

from trazo_server.detectors.base import Detection, RunWindow
from trazo_server.detectors.loop import LoopDetector
from trazo_server.detectors.stall import StallDetector
from trazo_server.detectors.thrash import ThrashDetector
from trazo_server.events import Event, EventAdapter

_REJECTED = "Not accepted: no page was read."


class _Chat:
    """An agent's conversation, as the events a recorded run holds."""

    def __init__(self, question: str = "What is the refund limit?") -> None:
        self.events: list[Event] = []
        self.messages: list[dict[str, Any]] = [{"role": "user", "content": question}]
        self._ids = itertools.count(1)

    def _add(self, kind: str, agent_id: str | None, payload: dict[str, Any]) -> None:
        n = next(self._ids)
        self.events.append(
            EventAdapter.validate_python(
                {
                    "schema": "trazo.v1",
                    "event_id": f"evt_{n}",
                    "run_id": "run_1",
                    "project": "proj",
                    "seq": n,
                    "ts": "2027-01-02T09:30:00.000Z",
                    "kind": kind,
                    "fingerprint": f"sha256:{n:064x}",
                    "payload": {"latency_ms": 1.0, **payload},
                    **({"agent_id": agent_id} if agent_id else {}),
                }
            )
        )

    def model(
        self,
        says: str,
        *,
        agent_id: str | None = "agent",
        prompt: Any = None,
        error: dict[str, str] | None = None,
    ) -> None:
        self._add(
            "llm.call",
            agent_id,
            {
                "provider": "p",
                "model": "m",
                "params": {},
                "messages_in": list(self.messages) if prompt is None else prompt,
                "response": None if error else {"type": "ai", "content": says},
                "tokens_in": 1,
                "tokens_out": 1,
                "cost_usd": 0.0,
                "error": error,
            },
        )
        if error is None:
            self.messages.append({"role": "assistant", "content": says})

    def tool(self, query: str, result: Any, error: str | None = None) -> None:
        self._add(
            "tool.call",
            "tools",
            {
                "tool_name": "read_page",
                "args": {"title": query},
                "result": result,
                "status": "error" if error else "ok",
                "side_effect_class": "external",
                "error": {"type": "ValueError", "message": error} if error else None,
            },
        )
        if isinstance(result, dict) and result.get("type") == "tool":
            result = result["content"]
        self.messages.append({"role": "tool", "content": error or str(result)})

    def turn(
        self, query: str, result: Any, answer: str, then: str | None = _REJECTED
    ) -> None:
        """Asks for a lookup, gets the result, answers, and hears back."""
        self.model("")
        self.tool(query, result)
        self.model(answer)
        if then is not None:
            self.messages.append({"role": "user", "content": then})


def _detect(chat: _Chat, *, min_rounds: int = 3) -> list[Detection]:
    window = RunWindow("run_1")
    detector = StallDetector(min_rounds=min_rounds)
    found = []
    for event in chat.events:
        window.record(event)
        detection = detector.on_event(event, window)
        if detection is not None:
            found.append(detection)
    return found


_TITLES = ["Refunds", "Refund policy", "Hotel refunds", "Refund limits", "Money back"]


def _stalled(
    result: Callable[[str], Any] = lambda title: f"There is no page called {title!r}.",
) -> _Chat:
    """An agent that rewords a failed lookup each time its answer is refused."""
    chat = _Chat()
    for title in _TITLES:
        chat.turn(title, result(title), f"I found nothing on {title}.")
    chat.model("")
    return chat


def test_stall__fires_once_when_reworded_lookups_bring_nothing_new() -> None:
    chat = _stalled()
    [detection] = _detect(chat)

    assert (detection.detector, detection.severity) == ("stall", "warn")
    assert detection.details == {"fruitless_rounds": 3, "min_rounds": 3}
    kinds = {e.event_id: e.kind for e in chat.events}
    evidence = [kinds[i] for i in detection.evidence_event_ids]
    assert evidence == ["tool.call", "llm.call"] * 3 + ["llm.call"]


def test_stall__is_what_loop_and_thrash_miss() -> None:
    window = RunWindow("run_1")
    for event in _stalled().events:
        window.record(event)
        assert LoopDetector().on_event(event, window) is None
        assert ThrashDetector().on_event(event, window) is None


@pytest.mark.parametrize(
    "result",
    [
        lambda _title: "No results found.",
        lambda _title: [],
        lambda title: {"error": "unknown title", "title": title},
        # A framework's message around the result has a new id each time.
        lambda title: {"type": "tool", "content": "None.", "tool_call_id": hash(title)},
    ],
    ids=["same text", "empty list", "echo in JSON", "framework message"],
)
def test_stall__sees_through_the_shape_of_a_result(
    result: Callable[[str], Any],
) -> None:
    assert len(_detect(_stalled(result))) == 1


def test_stall__counts_failed_lookups() -> None:
    chat = _Chat()
    for title in _TITLES:
        chat.model("")
        chat.tool(title, None, error="wiki unavailable")
        chat.model("The wiki is down.")
        chat.messages.append({"role": "user", "content": _REJECTED})
    chat.model("")
    assert len(_detect(chat)) == 1


def test_stall__news_starts_the_count_again() -> None:
    chat = _Chat()
    for title in _TITLES[:3]:
        chat.turn(title, "No results found.", "Nothing.")
    chat.turn("Travel", "Hotels are refunded up to 160 euros.", "160 euros.")
    for title in _TITLES[:2]:
        chat.turn(title, "No results found.", "Nothing.")
    chat.model("")
    assert _detect(chat) == []


def test_stall__quiet_when_a_user_asks_one_thing_after_another() -> None:
    """Each answer comes from the same page, so only the questions are news."""
    chat = _Chat("Who owns billing?")
    page = "Billing is owned by Harbor, on port 7410, and stores invoices in Ledger."
    questions = ["Which port?", "Where are invoices?", "Is it internal?", "Thanks!"]
    for question in questions:
        chat.turn("Billing", page, "Billing is owned by Harbor.", then=question)
    chat.model("You are welcome.")
    assert _detect(chat) == []


def test_stall__quiet_for_many_similar_calls_in_one_turn() -> None:
    chat = _Chat("Save ten notes.")
    for n in range(10):
        chat.model("")
        chat.tool(f"note {n}", "ok")
    chat.model("All saved.")
    assert _detect(chat) == []


def test_stall__quiet_when_no_tool_is_used() -> None:
    """One prompt sampled several times, or a draft sent back unchanged."""
    chat = _Chat()
    for _ in range(8):
        chat.model("A draft.")
    assert _detect(chat) == []


def test_stall__quiet_when_the_third_answer_is_accepted() -> None:
    chat = _Chat()
    chat.turn("Refunds", "No results found.", "Nothing.")
    for title in _TITLES[1:3]:
        chat.turn(title, "No results found.", "Nothing.")
    chat.turn("Money back", "No results found.", "Nothing.", then=None)
    assert _detect(chat) == []


def test_stall__two_agents_taking_turns_are_not_sent_back() -> None:
    """A planner and a worker each ask the model once a cycle."""
    chat = _Chat()
    for n in range(6):
        chat.model("next file", agent_id="planner")
        chat.model("", agent_id="worker")
        chat.tool(f"file {n}", "ok")
    assert _detect(chat) == []


def test_stall__a_retried_model_call_is_not_being_sent_back() -> None:
    chat = _Chat()
    for n in range(6):
        chat.model("", error={"type": "Timeout", "message": "timed out"})
        chat.model("")
        chat.tool(f"file {n}", "ok")
    assert _detect(chat) == []


@pytest.mark.parametrize(
    "prompt", [{"$blob": "sha256:" + "a" * 64}, [], [{"role": "user"}]]
)
def test_stall__a_prompt_it_cannot_read_is_never_evidence(prompt: Any) -> None:
    chat = _Chat()
    for title in _TITLES:
        chat.model("", prompt=prompt)
        chat.tool(title, "No results found.")
        chat.model("Nothing.", prompt=prompt)
    assert _detect(chat, min_rounds=1) == []


def test_stall__works_without_agent_ids_and_on_plain_text_prompts() -> None:
    chat = _Chat()
    for title in _TITLES:
        chat.model("", agent_id=None, prompt="Find the refund limit.")
        chat.tool(title, "No results found.")
        chat.model("Nothing.", agent_id=None, prompt="Find the refund limit.")
    assert len(_detect(chat)) == 1


def test_stall__redelivered_events_change_nothing() -> None:
    chat = _stalled()
    chat.events = [event for event in chat.events for _ in range(2)]
    window = RunWindow("run_1")
    for event in chat.events:
        window.record(event)
    assert len(window.progress.fruitless_rounds) == 4


def test_stall__threshold_comes_from_the_environment(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    assert StallDetector().min_rounds == 3
    monkeypatch.setenv("TRAZO_DETECT_STALL_MIN_ROUNDS", "5")
    assert StallDetector().min_rounds == 5

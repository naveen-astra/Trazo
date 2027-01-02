"""Whether a run is still learning anything, read from its event stream.

Two things are followed. **News**: words that reach the agents from outside, in
a tool's result or in a prompt, and that the run has neither seen nor written
before. What an agent wrote itself does not count, so a tool that only echoes the
question ("There is no page called 'Refunds'") brings no news the second time,
however the question is worded.

**Being sent back**: an agent that asks the model twice in a row, with no tool
call in between, had finished its turn and was made to go on. A validator turned
the answer down, a supervisor asked again, or a user replied.

A *fruitless round* is an agent being sent back after using tools, with no news
since the last time. News from anywhere starts the count again.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from typing import Any

from trazo_server.events import Event, LlmCallEvent, ToolCallEvent

_WORD = re.compile(r"\w+")
_OWN_ROLES = frozenset({"assistant", "ai", "model", "aimessagechunk"})


@dataclass(frozen=True)
class FruitlessRound:
    """The last tool call and the answer of a round that led nowhere."""

    tool_event_id: str
    answer_event_id: str


def _text(content: Any) -> str:
    """The text of a message's content: a string, or a list of parts."""
    if isinstance(content, str):
        return content
    if isinstance(content, dict):
        return _text(content.get("content") or content.get("text"))
    if isinstance(content, list):
        return "\n".join(filter(None, map(_text, content)))
    return ""


def _messages(prompt: Any) -> list[tuple[bool, str]]:
    """A prompt as ``(written by an agent, text)`` pairs."""
    if isinstance(prompt, list):
        return [message for item in prompt for message in _messages(item)]
    role = ""
    if isinstance(prompt, dict):
        role = str(prompt.get("role") or prompt.get("type") or "").lower()
    return [(role in _OWN_ROLES, _text(prompt))]


def _result_text(result: Any) -> str:
    """A tool result as text. A framework's message around it carries a new id
    each time, so only the message's content is read."""
    if isinstance(result, dict) and result.get("type") == "tool":
        result = result.get("content")
    if isinstance(result, str):
        return result
    return json.dumps(result, sort_keys=True, default=str, ensure_ascii=False)


class Progress:
    def __init__(self) -> None:
        # The fruitless rounds since there was last news, oldest first, and the
        # call that completed the latest.
        self.fruitless_rounds: list[FruitlessRound] = []
        self.completed_by: str | None = None
        self._words: set[str] = set()
        # Each prompt repeats the conversation so far. Only its new messages
        # are worth reading.
        self._texts: set[int] = set()
        self._news = False
        self._last_tool_event_id: str | None = None
        # The latest model call, until a tool call follows it.
        self._unanswered: LlmCallEvent | None = None

    def record(self, event: Event) -> None:
        if isinstance(event, ToolCallEvent):
            self._record_tool_call(event)
        elif isinstance(event, LlmCallEvent) and event.payload.error is None:
            self._record_llm_call(event)

    def _record_tool_call(self, event: ToolCallEvent) -> None:
        payload = event.payload
        self._learn(json.dumps(payload.args, default=str, ensure_ascii=False))
        outcome = payload.error.message if payload.error else payload.result
        self._news |= self._learn(_result_text(outcome))
        self._last_tool_event_id = event.event_id
        self._unanswered = None

    def _record_llm_call(self, event: LlmCallEvent) -> None:
        messages = _messages(event.payload.messages_in)
        for own, text in messages:
            if own:
                self._learn(text)
        received = [text for own, text in messages if not own and text]
        for text in received:
            self._news |= self._learn(text)
        if not received:
            # Nothing readable, such as a prompt kept as a blob. It may well
            # have been news.
            self._news = True

        previous = self._unanswered
        if previous is not None and previous.agent_id == event.agent_id:
            if self._news:
                self.fruitless_rounds.clear()
            elif self._last_tool_event_id is not None:
                self.fruitless_rounds.append(
                    FruitlessRound(self._last_tool_event_id, previous.event_id)
                )
                self.completed_by = event.event_id
            self._news = False
            self._last_tool_event_id = None
        self._learn(_text(event.payload.response))
        self._unanswered = event

    def _learn(self, text: str) -> bool:
        """Takes in a text. True if any of its words is new to the run."""
        key = hash(text)
        if key in self._texts:
            return False
        self._texts.add(key)
        new = set(_WORD.findall(text.lower())) - self._words
        self._words |= new
        return bool(new)

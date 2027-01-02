"""StallDetector.

Signature: an agent keeps finishing its turn and being sent back, and nothing it
looks up in between tells it anything new. ``TRAZO_DETECT_STALL_MIN_ROUNDS``
(default 3) such rounds in a row raise a detection, once per streak.

This is the agent whose answers a validator keeps turning down and that rewords
the same lookup each time. Its calls differ, so ``LoopDetector`` does not see
it. They are few, and their results differ by the question each one echoes, so
``ThrashDetector`` does not either. ``progress.py`` says what counts as news and
as being sent back.

It stays quiet when

- a user asks the same agent one thing after another: each question is news;
- a critic sends a draft back with new remarks, or no tool was used;
- an agent makes many similar calls in one turn, such as saving ten files that
  each return "ok": it was never sent back.

A result that holds something new every time, such as a request id or a
timestamp, counts as news and hides a stall.
"""

from __future__ import annotations

import os

from trazo_server.detectors.base import Detection, RunWindow
from trazo_server.events import Event


class StallDetector:
    id = "stall"

    def __init__(self, *, min_rounds: int | None = None) -> None:
        self.min_rounds = min_rounds or int(
            os.environ.get("TRAZO_DETECT_STALL_MIN_ROUNDS") or 3
        )

    def on_event(self, event: Event, window: RunWindow) -> Detection | None:
        rounds = window.progress.fruitless_rounds
        if (
            len(rounds) != self.min_rounds
            or window.progress.completed_by != event.event_id
        ):
            return None
        evidence = [
            event_id
            for one in rounds
            for event_id in (one.tool_event_id, one.answer_event_id)
        ]
        return Detection(
            detector="stall",
            severity="warn",
            evidence_event_ids=[*evidence, event.event_id],
            details={
                "fruitless_rounds": len(rounds),
                "min_rounds": self.min_rounds,
            },
            window=window.as_summary(),
        )

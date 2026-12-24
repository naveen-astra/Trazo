"""Replay forking: change one recorded result and see what the agent does
next (REPLAY_ENGINE.md §8).

A fork is a replay up to one recorded call. That call returns a result the
caller chose, or fails with an error they chose, and from there on the run is
a new one:

- a call whose inputs did not change still gets its recorded answer, so what
  differs between the two runs follows from the change and not from a model
  sampling differently the second time;
- any other model call is made for real;
- any other tool or memory call is made for real only if the caller allowed
  it by name. Otherwise the fork stops there and reports what the agent was
  about to do. A what-if must never charge a card as a surprise.

A recorded answer is only right while the world it came from still holds.
Memory is the case that can be told: once the fork has really written to it,
every later memory call is made for real too. For tools it cannot be told, so
a tool asked the same question after a real tool changed something is still
given the recorded answer.

Before the forked call the run has to match its recording exactly. If it does
not, the agent has changed since, and nothing after the fork could be put down
to the changed result.
"""

from __future__ import annotations

import threading
from collections import Counter
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from typing import Any

from trazo.core.failures import (
    FAILABLE_KINDS,
    describe,
    error_text,
    failed_result,
)
from trazo.core.fingerprint import fingerprint_for
from trazo.core.replay_bundle import RecordedEvent, ReplayBundle
from trazo.core.serialization import to_json_safe
from trazo.core.substituter import (
    LOOKAHEAD,
    RESULT_FIELD_BY_KIND,
    BlobResolver,
    Substituter,
)
from trazo.errors import PolicyDenied, TrazoError

DEFAULT_MAX_LIVE_CALLS = 50

_MEMORY_KINDS = ("memory.read", "memory.write")
_COMPARED_KINDS = ("llm.call", "tool.call", *_MEMORY_KINDS)


@dataclass
class ForkCall:
    """One model, tool or memory call a forked run made.

    ``source`` says where its result came from: ``recorded``, ``changed``
    (the forked call itself), ``live`` (really made), ``denied`` (stopped by
    policy) or ``blocked`` (not allowed to run; the fork ended here). Only a
    ``live`` call touched the outside world, even if it then failed."""

    kind: str
    inputs: dict[str, Any]
    source: str
    recorded_seq: int | None = None
    result: dict[str, Any] | None = None
    error: str | None = None

    @property
    def name(self) -> str:
        return call_name(self.kind, self.inputs)

    def finish(self, result: dict[str, Any]) -> None:
        self.result = result

    def fail(self, error: BaseException) -> None:
        self.error = f"{type(error).__name__}: {error}"


def _unchanged(value: Any) -> Any:
    return value


def check_can_fail(kind: str) -> None:
    """Raise ``ValueError`` if a call of ``kind`` cannot be made to fail."""
    if kind not in FAILABLE_KINDS:
        raise ValueError(f"only a model or tool call can be made to fail, not {kind}")


def call_name(kind: str, payload: dict[str, Any]) -> str:
    """The tool, model or store a call went to."""
    key = {"tool.call": "tool_name", "llm.call": "model"}.get(kind, "store")
    return str(payload.get(key, "unknown"))


class ForkStopped(TrazoError):
    """Raised inside a forked run at the first call it may not make.
    ``Session.fork()`` catches it and reports it as ``report.stopped``."""

    def __init__(self, call: ForkCall, reason: str) -> None:
        self.call = call
        self.reason = reason
        super().__init__(f"fork stopped at {call.kind} {call.name!r}: {reason}")


class ForkNotReachedError(TrazoError):
    """The run finished without making the call it was to be forked at."""

    def __init__(self, seq: int) -> None:
        super().__init__(
            f"the run never reached the call recorded at seq {seq}. A call made "
            "inside another recorded call (a model called by a tool) cannot be "
            "forked at, and neither can one the framework answered from its own "
            "cache: fork at the outer or the first call instead"
        )


class ForkSubstituter(Substituter):
    """Decides, for each call of a forked run, whether it is answered from
    the recording, answered with the changed result, or made for real."""

    def __init__(
        self,
        bundle: ReplayBundle,
        *,
        target: RecordedEvent,
        replacement: Any = None,
        failure: Exception | None = None,
        live_tools: Collection[str] = (),
        live_memory: bool = False,
        max_live_calls: int = DEFAULT_MAX_LIVE_CALLS,
        resolve_blob: BlobResolver | None = None,
    ) -> None:
        super().__init__(bundle, mode="strict", resolve_blob=resolve_blob)
        self._target = target
        self._replacement = replacement
        self._failure = failure
        self._live_tools = frozenset(live_tools)
        self._live_memory = live_memory
        self._max_live_calls = max_live_calls
        self._live_count = 0
        self._memory_changed = False
        self._used: set[str] = set()
        self._observed: Counter[str] = Counter()
        self._decide = threading.Lock()
        self.reached = False
        self.stopped: ForkStopped | None = None
        self.denied: PolicyDenied | None = None
        self.calls: list[ForkCall] = []

    def sibling(self) -> Substituter:
        """Itself: a fork has to settle each call once, when it is made."""
        return self

    def answer(self, kind: str, inputs: dict[str, Any]) -> dict[str, Any] | ForkCall:
        fingerprint = fingerprint_for(kind, inputs)
        return self.choose(
            kind,
            inputs,
            lambda event: event.fingerprint == fingerprint,
            lookahead=LOOKAHEAD,
        )

    def choose(
        self,
        kind: str,
        inputs: dict[str, Any],
        same: Callable[[RecordedEvent], bool],
        *,
        lookahead: int | None = None,
    ) -> dict[str, Any] | ForkCall:
        """The result for a call, or a ``ForkCall`` to make for real and then
        ``finish()``. ``same`` tells whether a recorded call had these
        inputs. ``lookahead`` limits how far ahead a match may be before the
        fork, as in a plain replay; after it, order means nothing."""
        with self._decide:
            if self.report.divergences:
                # Agent code can swallow the first one and carry on; it must
                # not get as far as a real call that way.
                raise self.report.divergences[0]
            if self.stopped is not None:
                raise ForkStopped(self.stopped.call, self.stopped.reason)
            if self.denied is not None:
                raise self.denied
            unused = [
                event
                for event in self.bundle.events_by_kind(kind)
                if event.event_id not in self._used
            ]
            in_reach = unused
            if self._memory_changed and kind in _MEMORY_KINDS:
                in_reach = []
            if not self.reached and lookahead is not None:
                in_reach = unused[: lookahead + 1]
            match = next((event for event in in_reach if same(event)), None)
            if match is not None:
                return self._from_recording(kind, inputs, match)
            if not self.reached:
                self._diverge(
                    kind,
                    unused,
                    list(range(len(unused))),
                    fingerprint_for(kind, inputs),
                    inputs,
                )
            reason = self._why_not_live(kind, inputs)
            if reason is not None:
                raise self._stop(kind, inputs, reason)
            self._live_count += 1
            if kind == "memory.write":
                self._memory_changed = True
            call = ForkCall(kind, inputs, "live")
            self.calls.append(call)
            return call

    def refuse(self, kind: str, inputs: dict[str, Any]) -> TrazoError:
        """A call the adapter cannot intercept, so cannot let through."""
        with self._decide:
            if not self.reached:
                return super().refuse(kind, inputs)
            return self._stop(kind, inputs, "replay cannot make this kind of call")

    def deny(self, call: ForkCall, denial: PolicyDenied) -> None:
        """Policy refused ``call``, which so never ran. The fork ends here:
        CrewAI would report the denial to the agent and let it go on spending
        real model calls on a run that is bound to fail."""
        call.source = "denied"
        call.fail(denial)
        self.denied = denial

    def observe(self, kind: str, inputs: dict[str, Any]) -> None:
        """Note a call an adapter only learned of afterwards. A crew with
        ``cache=True`` answers a repeated tool call itself, so ``choose`` never
        sees it."""
        self._observed[fingerprint_for(kind, inputs)] += 1

    def dropped(self) -> list[RecordedEvent]:
        """Calls recorded after the forked one that this run did not make."""
        after = [
            event
            for event in self.bundle.events
            if event.kind in _COMPARED_KINDS and event.seq > self._target.seq
        ]
        used = Counter(
            event.fingerprint
            for event in self.bundle.events
            if event.event_id in self._used and event.fingerprint is not None
        )
        cached = Counter(self._observed)
        cached.subtract(used)
        dropped = []
        for event in after:
            if event.event_id in self._used:
                continue
            if event.fingerprint is not None and cached[event.fingerprint] > 0:
                cached[event.fingerprint] -= 1
                continue
            dropped.append(event)
        return dropped

    def _from_recording(
        self, kind: str, inputs: dict[str, Any], match: RecordedEvent
    ) -> dict[str, Any]:
        self._used.add(match.event_id)
        result = self.recorded_result(match)
        source = "recorded"
        if match.event_id == self._target.event_id:
            self.reached = True
            source = "changed"
            result = self._changed(kind, result)
        call = ForkCall(kind, inputs, source, match.seq, result)
        if result.get("error"):
            call.error = error_text(result["error"])
        self.calls.append(call)
        return result

    def _changed(self, kind: str, recorded: dict[str, Any]) -> dict[str, Any]:
        """The forked call's result. It may have been recorded as failed, and
        may be made to fail now."""
        if self._failure is not None:
            return failed_result(kind, self._failure, latency_ms=0.0)
        changed = {k: v for k, v in recorded.items() if k != "error"}
        if "status" in changed:
            changed["status"] = "ok"
        return {**changed, RESULT_FIELD_BY_KIND[kind]: self._replacement}

    def _why_not_live(self, kind: str, inputs: dict[str, Any]) -> str | None:
        if self._live_count >= self._max_live_calls:
            return f"it already made {self._max_live_calls} real calls (max_live_calls)"
        if kind == "llm.call":
            return None
        if kind == "tool.call":
            name = inputs.get("tool_name")
            if name in self._live_tools:
                return None
            return f"the tool would run for real; allow it with live_tools=[{name!r}]"
        if kind in _MEMORY_KINDS:
            if self._live_memory:
                return None
            return "it would use real memory; allow it with live_memory=True"
        return "a fork cannot make this kind of call"

    def _stop(self, kind: str, inputs: dict[str, Any], reason: str) -> ForkStopped:
        call = ForkCall(kind, inputs, "blocked")
        self.calls.append(call)
        self.stopped = ForkStopped(call, reason)
        return self.stopped


@dataclass(frozen=True)
class ForkReport:
    """What a forked run did, next to what was recorded."""

    at: RecordedEvent
    recorded_value: Any
    new_value: Any
    calls: list[ForkCall]
    # Recorded after the forked call, and not made by this run.
    dropped: list[RecordedEvent]
    # Set, in place of new_value, if the forked call was made to fail.
    new_error: Exception | None = None
    # What the entrypoint returned; None unless the run finished.
    output: Any = None
    # Set if the run reached a call it was not allowed to make.
    stopped: ForkStopped | None = None
    # Set if the agent itself failed after the fork.
    error: Exception | None = field(default=None)

    @property
    def status(self) -> str:
        """``finished``, ``stopped`` or ``error``."""
        if self.stopped is not None:
            return "stopped"
        return "finished" if self.error is None else "error"

    @property
    def live_calls(self) -> list[ForkCall]:
        """The calls that were really made."""
        return [call for call in self.calls if call.source == "live"]

    @property
    def cost_usd(self) -> float:
        """Estimated cost of the real model calls."""
        return sum(
            float((call.result or {}).get("cost_usd") or 0.0)
            for call in self.live_calls
        )

    def to_dict(self, *, redact: Callable[[Any], Any] = _unchanged) -> dict[str, Any]:
        """The report as JSON-safe data: what ``trazo fork --json`` prints
        and what a saved fork is stored as. ``redact`` is applied to
        everything the agent or the caller put in."""
        field_name = RESULT_FIELD_BY_KIND[self.at.kind]
        recorded_error = self.at.payload.get("error")

        def as_result(value: Any) -> Any:
            # Under the name it is recorded by, which may itself be redacted.
            return redact({field_name: value})[field_name]

        return {
            "status": self.status,
            "forked_at": {
                "seq": self.at.seq,
                "kind": self.at.kind,
                "name": call_name(self.at.kind, self.at.payload),
                "recorded": as_result(to_json_safe(self.recorded_value)),
                "changed_to": as_result(self.new_value),
                "recorded_error": error_text(recorded_error)
                if recorded_error
                else None,
                "changed_to_error": error_text(describe(self.new_error))
                if self.new_error
                else None,
            },
            "calls": [
                {
                    "kind": call.kind,
                    "name": call.name,
                    "source": call.source,
                    "recorded_seq": call.recorded_seq,
                    "inputs": redact(to_json_safe(call.inputs)),
                    "result": redact(to_json_safe(call.result)),
                    "error": call.error,
                }
                for call in self.calls
            ],
            "dropped": [
                {
                    "seq": event.seq,
                    "kind": event.kind,
                    "name": call_name(event.kind, event.payload),
                }
                for event in self.dropped
            ],
            "live_calls": len(self.live_calls),
            "cost_usd": self.cost_usd,
            "stopped": str(self.stopped) if self.stopped else None,
            "error": f"{type(self.error).__name__}: {self.error}"
            if self.error
            else None,
            "output": redact(to_json_safe(self.output)),
        }

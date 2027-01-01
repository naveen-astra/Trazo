"""Recorder: mode-switched RECORD/REPLAY boundary interception.

Adapters call ``boundary(kind, inputs, execute_fn)`` — the single code path
that guarantees record/replay symmetry. Every non-deterministic call must go
through it in both modes; one that bypasses it cannot be replayed.

In REPLAY mode, ``execute_fn`` is *never called* — the whole point is that the
outside world does not run again — except by a fork, for a call after the
forked one that it was allowed to make. The Substituter answers the call from
the loaded bundle instead, and the match/divergence is recorded into the local
``ReplayReport`` — never shipped as a new event; replays are read-only over
history.
"""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from enum import Enum
from typing import Any, Protocol, TypeVar

import structlog

from trazo.core.context import current_agent_id, current_run_context, current_step_id
from trazo.core.failures import FAILABLE_KINDS, failed_result, is_control_flow
from trazo.core.fingerprint import FINGERPRINTED_KINDS, fingerprint_for
from trazo.core.fork import ForkCall
from trazo.core.redactor import Redactor
from trazo.core.shipper import RECOMMENDED_SHUTDOWN_TIMEOUT_SECONDS
from trazo.core.substituter import Substituter
from trazo.core.ulid import new_event_id
from trazo.errors import NoActiveRunError, ReplayNotConfiguredError

T = TypeVar("T", bound=dict[str, Any])

log = structlog.get_logger(__name__)


class RecorderMode(Enum):
    RECORD = "record"
    REPLAY = "replay"


class ShipperLike(Protocol):
    """What Recorder actually needs from a shipper — a Protocol (not the
    concrete ``Shipper`` class) so a REPLAY-mode recorder can be given a
    null object that satisfies the same contract without a real Shipper's
    background thread/HTTP client (``trazo.replay``'s ``_NullShipper``),
    and test fakes have a real type to structurally match."""

    def enqueue(self, event: dict[str, Any]) -> None: ...

    def flush_and_stop(self, *, timeout: float = ...) -> None: ...


class Recorder:
    """One instance per ``trazo.init()`` call; adapters call its methods."""

    def __init__(
        self,
        *,
        shipper: ShipperLike,
        redactor: Redactor | None = None,
        mode: RecorderMode = RecorderMode.RECORD,
        substituter: Substituter | None = None,
    ) -> None:
        self._shipper = shipper
        self._redactor = redactor or Redactor.from_env()
        self.mode = mode
        self.substituter = substituter

    def emit(self, kind: str, payload: dict[str, Any]) -> None:
        """Record a non-boundary event (run.started, step.started, ...) —
        no execute_fn, no fingerprint.

        Ships nothing in REPLAY mode: adapters call ``emit`` for run/step
        lifecycle events regardless of mode (they have no execute_fn to
        substitute), but replays never ship anything new — read-only over
        history, same as ``boundary``. A step.started/step.finished payload's
        state hash is still fed to the Substituter for state-fidelity tracking
        before returning.
        """
        if self.mode is RecorderMode.REPLAY:
            if self.substituter is not None:
                self.substituter.check_step(kind, payload)
            return
        self._ship_event(kind, payload)

    def boundary(
        self,
        kind: str,
        inputs: dict[str, Any],
        execute_fn: Callable[[], T],
    ) -> T:
        """Execute ``execute_fn`` for real and record one event combining
        ``inputs`` with whatever result fields it returns.

        On failure, ``execute_fn``'s exception propagates untouched, after
        the failed attempt is recorded (``record_failure``).

        In REPLAY mode, ``execute_fn`` is never called: the Substituter
        answers from the loaded bundle (or raises ``ReplayDivergence`` in
        strict mode) instead, and a call that was recorded as failed fails
        again. A fork is the exception: see ``core/fork.py``.
        """
        answer = self._answer(kind, inputs)
        if self.substituter is not None and isinstance(answer, dict):
            return self.substituter.deliver(answer)  # type: ignore[return-value]
        with self._making(kind, inputs, answer) as made:
            made.append(execute_fn())
        return made[0]  # type: ignore[return-value]

    async def aboundary(
        self,
        kind: str,
        inputs: dict[str, Any],
        execute_fn: Callable[[], Awaitable[T]],
    ) -> T:
        """``boundary``, for a call that has to be awaited."""
        answer = self._answer(kind, inputs)
        if self.substituter is not None and isinstance(answer, dict):
            return self.substituter.deliver(answer)  # type: ignore[return-value]
        with self._making(kind, inputs, answer) as made:
            made.append(await execute_fn())
        return made[0]  # type: ignore[return-value]

    def _answer(
        self, kind: str, inputs: dict[str, Any]
    ) -> dict[str, Any] | ForkCall | None:
        """The recorded answer to a call, a ``ForkCall`` if a fork is to make
        it for real, or None when recording."""
        if self.mode is not RecorderMode.REPLAY:
            return None
        if self.substituter is None:
            raise ReplayNotConfiguredError(
                "Recorder is in REPLAY mode but has no Substituter — "
                "construct it with substituter=Substituter(bundle, ...)"
            )
        return self.substituter.answer(kind, inputs)

    @contextmanager
    def _making(
        self,
        kind: str,
        inputs: dict[str, Any],
        answer: dict[str, Any] | ForkCall | None,
    ) -> Iterator[list[dict[str, Any]]]:
        """Around a call that is really made. The block appends its result."""
        forked = answer if isinstance(answer, ForkCall) else None
        made: list[dict[str, Any]] = []
        started = time.monotonic()
        try:
            yield made
        except Exception as exc:
            if forked is not None:
                forked.fail(exc)
            else:
                latency_ms = (time.monotonic() - started) * 1000
                self.record_failure(kind, inputs, exc, latency_ms=latency_ms)
            raise
        if forked is not None:
            forked.finish(made[0])
        else:
            self._ship_call(kind, inputs, made[0])

    def record_failure(
        self,
        kind: str,
        inputs: dict[str, Any],
        error: BaseException,
        *,
        latency_ms: float,
    ) -> None:
        """Record a call that was made and raised ``error``. Never raises:
        the caller is about to pass ``error`` on, and that is the one the
        agent has to see. Memory calls are skipped, because their schema has
        no place for an error."""
        if kind not in FAILABLE_KINDS or is_control_flow(error):
            return
        if current_run_context() is None:
            return
        try:
            self._ship_call(
                kind, inputs, failed_result(kind, error, latency_ms=latency_ms)
            )
        except Exception as exc:
            log.warning("recorder.failure_not_recorded", kind=kind, error=str(exc))

    def _ship_call(
        self, kind: str, inputs: dict[str, Any], result: dict[str, Any]
    ) -> None:
        payload: dict[str, Any] = {**inputs, **result}
        fingerprint = (
            fingerprint_for(kind, payload) if kind in FINGERPRINTED_KINDS else None
        )
        self._ship_event(kind, payload, fingerprint=fingerprint)

    def shutdown(
        self, *, timeout: float = RECOMMENDED_SHUTDOWN_TIMEOUT_SECONDS
    ) -> None:
        """Flush buffered events and stop the shipper thread. The atexit
        hook does this too; call explicitly for a deterministic flush in
        short-lived processes (CLI invocations, tests)."""
        self._shipper.flush_and_stop(timeout=timeout)

    def _ship_event(
        self, kind: str, payload: dict[str, Any], *, fingerprint: str | None = None
    ) -> None:
        ctx = current_run_context()
        if ctx is None:
            raise NoActiveRunError()
        ctx.totals.record_event(kind, payload)

        envelope: dict[str, Any] = {
            "schema": "trazo.v1",
            "event_id": new_event_id(),
            "run_id": ctx.run_id,
            "project": ctx.project,
            "seq": ctx.next_seq(),
            "ts": _now_iso(),
            "kind": kind,
            "payload": self._redactor.redact(payload),
        }
        step_id = current_step_id()
        if step_id is not None:
            envelope["step_id"] = step_id
        agent_id = current_agent_id()
        if agent_id is not None:
            envelope["agent_id"] = agent_id
        if fingerprint is not None:
            envelope["fingerprint"] = fingerprint

        self._shipper.enqueue(envelope)


def _now_iso() -> str:
    return (
        datetime.now(timezone.utc)
        .isoformat(timespec="milliseconds")
        .replace("+00:00", "Z")
    )

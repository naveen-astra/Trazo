"""Public replay API.

    from trazo import replay

    session = replay.load("run_01J...", mode="strict")
    for step in session.steps():
        step.index, step.name
        step.state_before, step.state_after   # lazy blob fetch if offloaded
        step.boundary_events

    report = session.run_to()
    report.fidelity
    report.divergences

    fork = session.fork(at=7, result="sold out")  # what if call 7 had said this?
    fork = session.fork(at=7, error=TimeoutError("no answer"))  # or had failed?
    fork.output, fork.live_calls, fork.stopped
    session.save_fork(fork)  # optional: show it in Replay Studio

``run_to()`` re-invokes whatever callable was registered via
``@trazo.replay.entrypoint`` — trazo.replay only swaps the process
recorder into REPLAY mode around that call (``replay_recorder_scope``);
it doesn't know how any one framework wants to be built or invoked, so
the registered entrypoint must do that itself, end to end: build the
agent, wrap it with the right ``instrument()``, invoke it with the given
entry input, and return the result. It may be an ``async def``. Demos expose
this as a standard ``build()`` factory.
"""

from __future__ import annotations

import asyncio
import inspect
import json
import os
from collections.abc import Callable, Collection
from pathlib import Path
from typing import Any

import httpx

from trazo.core.bundle_loader import fetch_blob
from trazo.core.bundle_loader import load_bundle as _load_bundle
from trazo.core.context import SdkConfig, config_scope
from trazo.core.fork import (
    DEFAULT_MAX_LIVE_CALLS,
    ForkNotReachedError,
    ForkReport,
    ForkSubstituter,
    check_can_fail,
)
from trazo.core.recorder import Recorder, RecorderMode
from trazo.core.redactor import Redactor
from trazo.core.replay_bundle import RecordedEvent, ReplayBundle
from trazo.core.replay_report import ReplayDivergence, ReplayReport
from trazo.core.runtime import replay_recorder_scope
from trazo.core.serialization import to_json_safe
from trazo.core.substituter import RESULT_FIELD_BY_KIND, Substituter
from trazo.errors import TrazoError

_DEFAULT_ENDPOINT = "http://localhost:8420"
_DEFAULT_CACHE_DIR = Path(".trazo/cache")
_SAVE_TIMEOUT_SECONDS = 10.0
# ``None`` is a result a call can be given.
_NOT_GIVEN: Any = object()

_entrypoints: dict[str, Callable[[Any], Any]] = {}


class NoEntrypointRegisteredError(TrazoError):
    """Raised by ``Session.run_to()`` when no ``@entrypoint`` was
    registered for the bundle's framework (or as a default)."""

    def __init__(self, framework: str) -> None:
        super().__init__(
            f"no replay entrypoint registered for framework {framework!r} — "
            "call trazo.replay.entrypoint(fn) (optionally framework=...) "
            "before session.run_to()"
        )


def entrypoint(
    fn: Callable[[Any], Any] | None = None, *, framework: str | None = None
) -> Callable[[Any], Any]:
    """Register the callable a full-run replay (``session.run_to()``)
    re-invokes. Use directly as a decorator, or with ``framework=`` to
    scope it to bundles of that framework only (multiple entrypoints —
    e.g. one per demo — can coexist in one process this way)."""

    def register(f: Callable[[Any], Any]) -> Callable[[Any], Any]:
        _entrypoints[framework or "default"] = f
        return f

    if fn is not None:
        return register(fn)
    return register


def _registered_entrypoint(framework: str) -> Callable[[Any], Any]:
    if framework in _entrypoints:
        return _entrypoints[framework]
    if "default" in _entrypoints:
        return _entrypoints["default"]
    raise NoEntrypointRegisteredError(framework)


def _reset_entrypoints_for_tests() -> None:
    _entrypoints.clear()


class _NullShipper:
    """Never touched in normal operation: REPLAY mode ships nothing
    (Recorder.boundary/emit are both no-ops in REPLAY mode). Raises if
    somehow reached anyway, so a regression is loud, not a silent
    network call during what's supposed to be a read-only replay."""

    def enqueue(self, event: dict[str, Any]) -> None:
        raise AssertionError(
            "a replay session tried to ship a live event — "
            "Recorder.boundary()/emit() should both be no-ops in REPLAY mode"
        )

    def flush_and_stop(self, *, timeout: float = 5.0) -> None:
        pass


def _resolve_blob_field(
    value: Any, *, endpoint: str, api_key: str | None, cache_dir: Path
) -> Any:
    """A payload field is either inline JSON or ``{"$blob": sha}``
    (store_worker.py's offload shape, for anything over 32 KB: state
    snapshots, but also prompts, replies and tool results) — resolve the
    latter lazily."""
    if isinstance(value, dict) and set(value) == {"$blob"}:
        return json.loads(
            fetch_blob(
                value["$blob"], endpoint=endpoint, api_key=api_key, cache_dir=cache_dir
            )
        )
    return value


class Step:
    """One framework step: its recorded state snapshots (lazy blob
    fetch) and every boundary event (llm/tool/memory) recorded within
    it."""

    def __init__(
        self,
        *,
        index: int,
        name: str,
        started: RecordedEvent,
        finished: RecordedEvent | None,
        boundary_events: list[RecordedEvent],
        endpoint: str,
        cache_dir: Path,
        api_key: str | None = None,
    ) -> None:
        self.index = index
        self.name = name
        self._started = started
        self._finished = finished
        self.boundary_events = boundary_events
        self._endpoint = endpoint
        self._api_key = api_key
        self._cache_dir = cache_dir

    @property
    def state_before(self) -> Any:
        return _resolve_blob_field(
            self._started.payload.get("state_before"),
            endpoint=self._endpoint,
            api_key=self._api_key,
            cache_dir=self._cache_dir,
        )

    @property
    def state_after(self) -> Any:
        if self._finished is None:
            return None
        return _resolve_blob_field(
            self._finished.payload.get("state_after"),
            endpoint=self._endpoint,
            api_key=self._api_key,
            cache_dir=self._cache_dir,
        )


def _steps_from_bundle(
    bundle: ReplayBundle,
    *,
    endpoint: str,
    cache_dir: Path,
    api_key: str | None = None,
) -> list[Step]:
    started_events = bundle.events_by_kind("step.started")
    finished_events = bundle.events_by_kind("step.finished")
    boundary_kinds = ("llm.call", "tool.call", "memory.read", "memory.write")

    steps: list[Step] = []
    for index, started in enumerate(started_events):
        finished = finished_events[index] if index < len(finished_events) else None
        step_events = [
            event
            for kind in boundary_kinds
            for event in bundle.events_by_kind(kind)
            if event.step_id == started.step_id
        ]
        step_events.sort(key=lambda e: e.seq)
        steps.append(
            Step(
                index=index,
                name=str(started.payload.get("name", "")),
                started=started,
                finished=finished,
                boundary_events=step_events,
                endpoint=endpoint,
                cache_dir=cache_dir,
                api_key=api_key,
            )
        )
    return steps


class Session:
    """A loaded replay bundle, ready to inspect (``steps()``) or re-drive
    (``run_to()``)."""

    def __init__(
        self,
        bundle: ReplayBundle,
        *,
        mode: str = "strict",
        endpoint: str = _DEFAULT_ENDPOINT,
        cache_dir: Path = _DEFAULT_CACHE_DIR,
        api_key: str | None = None,
    ) -> None:
        self.bundle = bundle
        self.mode = mode
        self._endpoint = endpoint
        self._cache_dir = cache_dir
        self._api_key = api_key

    def steps(self) -> list[Step]:
        return _steps_from_bundle(
            self.bundle,
            endpoint=self._endpoint,
            cache_dir=self._cache_dir,
            api_key=self._api_key,
        )

    def run_to(self, step_index: int | None = None) -> ReplayReport:
        """Re-invoke the registered entrypoint end to end, substituting
        every boundary call from this session's bundle.

        ``step_index`` (0-based, in recorded step order) still lets the
        entrypoint run to its own completion -- there is no generic way to
        pause a re-driven framework mid-run -- and instead truncates the
        returned report to what the recording reached by the end of that
        step. In ``strict`` mode a divergence past that point therefore
        does not raise. An index past the last step means the whole run.

        A run that was recorded failing fails again the same way. That is a
        faithful replay, so it is not raised: ``report.failed_with`` has it."""
        substituter = Substituter(
            self.bundle, mode=self.mode, resolve_blob=self._resolve
        )
        cutoff = self._step_cutoff_seq(step_index)
        # Agent code and frameworks routinely catch tool and model errors and
        # carry on, which would hide the divergence that ``strict`` promises
        # to stop on. The report saw it either way, so it decides.
        stopped_by: ReplayDivergence | None = None
        try:
            self._drive(substituter)
        except ReplayDivergence as divergence:
            stopped_by = divergence
        except Exception as exc:
            if substituter.ended_as_recorded(exc):
                substituter.report.failed_with = exc
            elif self.mode != "strict" or not substituter.report.divergences:
                raise
        if self.mode == "strict" and substituter.report.divergences:
            stopped_by = substituter.report.divergences[0]
        if stopped_by is not None:
            expected = stopped_by.detail.expected_seq
            if cutoff is None or expected is None or expected <= cutoff:
                raise stopped_by

        if cutoff is None or step_index is None:
            return substituter.report
        return substituter.report.through(seq=cutoff, step_index=step_index)

    def forkable(self) -> list[RecordedEvent]:
        """The recorded calls ``fork()`` can change, in order."""
        return [e for e in self.bundle.events if e.kind in RESULT_FIELD_BY_KIND]

    def recorded_value(self, event: RecordedEvent) -> Any:
        """What a recorded call returned: the part ``fork()`` replaces.
        ``None`` for a call that failed; its ``payload["error"]`` says how."""
        return self._resolve(event.payload.get(RESULT_FIELD_BY_KIND[event.kind]))

    def fork(
        self,
        *,
        at: int,
        result: Any = _NOT_GIVEN,
        error: Exception | None = None,
        live_tools: Collection[str] = (),
        live_memory: bool = False,
        max_live_calls: int = DEFAULT_MAX_LIVE_CALLS,
    ) -> ForkReport:
        """Re-drive the run, but let the call recorded at seq ``at`` return
        ``result`` instead, or raise ``error``, and carry on from there
        (``core/fork.py``). A call that was recorded as failed can be given a
        result, to see what the agent would have done had it worked.

        Model calls whose prompt changes as a consequence are made for real,
        with whatever model the entrypoint builds. Tools run for real only if
        named in ``live_tools``, and memory only with ``live_memory``;
        otherwise the fork stops at the first such call and says so in
        ``report.stopped``. ``max_live_calls`` bounds a run the change sends
        round in circles. Nothing is stored: the recorded run is left as it
        was and the fork exists only in the returned report, unless that is
        given to ``save_fork()``.

        Raises ``ReplayDivergence`` if the run no longer matches its recording
        before the forked call, and ``ForkNotReachedError`` if it never makes
        that call. A failure after the fork is a finding, not an exception:
        see ``report.error``."""
        target = next((e for e in self.forkable() if e.seq == at), None)
        if target is None:
            seqs = ", ".join(str(event.seq) for event in self.forkable())
            raise ValueError(
                f"no call with a result to change was recorded at seq {at}; "
                f"this run has them at: {seqs or 'none'}"
            )
        if (result is _NOT_GIVEN) == (error is None):
            raise ValueError("give either a result or an error for the forked call")
        if error is not None:
            check_can_fail(target.kind)
        new_value = None if error is not None else to_json_safe(result)
        substituter = ForkSubstituter(
            self.bundle,
            target=target,
            replacement=new_value,
            failure=error,
            live_tools=[live_tools] if isinstance(live_tools, str) else live_tools,
            live_memory=live_memory,
            max_live_calls=max_live_calls,
            resolve_blob=self._resolve,
        )
        output: Any = None
        failed: Exception | None = None
        try:
            output = self._drive(substituter)
        except Exception as exc:
            if not substituter.reached and not substituter.report.divergences:
                raise
            failed = exc
        if substituter.report.divergences:
            raise substituter.report.divergences[0]
        if not substituter.reached:
            raise ForkNotReachedError(at)
        if substituter.stopped is not None:
            # Whatever the framework made of being stopped is not a result.
            output, failed = None, None
        elif substituter.denied is not None:
            output, failed = None, substituter.denied
        return ForkReport(
            at=target,
            recorded_value=self.recorded_value(target),
            new_value=new_value,
            new_error=error,
            calls=substituter.calls,
            dropped=substituter.dropped(),
            output=output,
            stopped=substituter.stopped,
            error=failed,
        )

    def save_fork(
        self, report: ForkReport, *, client: httpx.Client | None = None
    ) -> str:
        """Store ``report`` with its run on the control plane, where Replay
        Studio shows it, and return its id. The keys a recording redacts are
        redacted here too. Raises ``httpx.HTTPError`` if it cannot be stored."""
        body = report.to_dict(redact=Redactor.from_env().redact)
        headers = {"Authorization": f"Bearer {self._api_key}"} if self._api_key else {}
        http_client = client or httpx.Client(timeout=_SAVE_TIMEOUT_SECONDS)
        try:
            response = http_client.post(
                f"{self._endpoint}/v1/runs/{self.bundle.run_id}/forks",
                json=body,
                headers=headers,
            )
            response.raise_for_status()
            return str(response.json()["fork_id"])
        finally:
            if client is None:
                http_client.close()

    def _drive(self, substituter: Substituter) -> Any:
        """Run the registered entrypoint with every call routed through
        ``substituter``, and return what it returned."""
        entry = _registered_entrypoint(self.bundle.framework)
        run_started = self.bundle.events_by_kind("run.started")
        entry_input = run_started[0].payload.get("entry_input") if run_started else None
        recorder = Recorder(
            shipper=_NullShipper(), mode=RecorderMode.REPLAY, substituter=substituter
        )
        config = SdkConfig(
            project=self.bundle.project_id, endpoint=self._endpoint, api_key=""
        )
        with config_scope(config), replay_recorder_scope(recorder):
            result = entry(self._resolve(entry_input))
            # An ``async def`` entrypoint has not run yet: it would be reported
            # as a perfect replay of nothing.
            return asyncio.run(result) if inspect.iscoroutine(result) else result

    def _resolve(self, value: Any) -> Any:
        return _resolve_blob_field(
            value,
            endpoint=self._endpoint,
            api_key=self._api_key,
            cache_dir=self._cache_dir,
        )

    def _step_cutoff_seq(self, step_index: int | None) -> int | None:
        """The seq of step ``step_index``'s last recorded event, or
        ``None`` for no truncation."""
        if step_index is None:
            return None
        if step_index < 0:
            raise ValueError(f"step_index must be >= 0, got {step_index}")
        started = self.bundle.events_by_kind("step.started")
        if step_index >= len(started):
            return None
        finished = self.bundle.events_by_kind("step.finished")
        if step_index < len(finished):
            return finished[step_index].seq
        return started[step_index].seq


def load(
    run_id: str,
    *,
    mode: str = "strict",
    endpoint: str = _DEFAULT_ENDPOINT,
    api_key: str | None = None,
    cache_dir: Path = _DEFAULT_CACHE_DIR,
) -> Session:
    """Fetch (or reuse a cached) replay bundle and return a ``Session``
    ready to inspect or re-drive.

    ``api_key`` falls back to ``TRAZO_API_KEY``, the same way
    ``trazo.init`` resolves it: a production control plane requires it on
    every read, and the bundle's large state snapshots are fetched lazily
    long after this call returns."""
    if api_key is None:
        api_key = os.environ.get("TRAZO_API_KEY") or None
    bundle = _load_bundle(
        run_id, endpoint=endpoint, api_key=api_key, cache_dir=cache_dir
    )
    return Session(
        bundle, mode=mode, endpoint=endpoint, cache_dir=cache_dir, api_key=api_key
    )

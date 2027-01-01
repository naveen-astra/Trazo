"""LangGraph adapter: ``instrument(graph)``.

Wraps a compiled LangGraph graph so run/step lifecycle events and LLM/tool
boundaries are captured through Recorder. See ``callback_handler.py``'s
docstring for exactly how (and why) step/LLM/tool boundaries are derived
from LangChain's callback system alone.

``invoke``, ``stream`` and their async versions are recorded, and so is
``astream_events``. LangGraph's other ways of running a graph are refused:
passing them through would run the agent with no record and no policy check.
"""

from __future__ import annotations

import asyncio
import sys
import time
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from typing import Any

import langgraph

from trazo import __version__ as _SDK_VERSION
from trazo.core.context import RunContext, get_config, resumed_run
from trazo.core.policy import PolicyHook
from trazo.core.recorder import Recorder, RecorderMode
from trazo.core.runtime import get_recorder, try_get_policy_hook
from trazo.core.serialization import to_json_safe
from trazo.core.ulid import new_run_id
from trazo.errors import NotRecordedError
from trazo.integrations.langgraph import replay_intercept
from trazo.integrations.langgraph.callback_handler import TrazoCallbackHandler

_LANGGRAPH_VERSION = getattr(langgraph, "__version__", "unknown")


_RECORDED = "invoke, ainvoke, stream, astream or astream_events"

# Before Python 3.11 a task could not be given a context, so LangGraph cannot
# tell an async node's model and tool calls that they belong to the run. They
# would go unrecorded, and a replay would make them for real.
_ASYNC_IS_RECORDED = sys.version_info >= (3, 11)

# Each of these runs the graph, or returns something that would.
_NOT_RECORDED = frozenset(
    {
        "abatch",
        "abatch_as_completed",
        "as_tool",
        "assign",
        "astream_log",
        "atransform",
        "batch",
        "batch_as_completed",
        "bind",
        "copy",
        "map",
        "pick",
        "pipe",
        "stream_events",
        "transform",
        "with_alisteners",
        "with_fallbacks",
        "with_listeners",
        "with_retry",
        "with_types",
    }
)


def _require_async_support(method: str) -> None:
    if not _ASYNC_IS_RECORDED:
        raise NotRecordedError(
            f"{method} on Python 3.10", "Python 3.11 or later, or invoke or stream"
        )


class _Run:
    """One recorded run of a graph."""

    def __init__(
        self, recorder: Recorder, context: RunContext, config: dict[str, Any]
    ) -> None:
        self.context = context
        self.config = config
        self._recorder = recorder
        self._started_at = time.monotonic()

    def active(self) -> AbstractContextManager[None]:
        """Within this, calls are recorded as part of this run."""
        return resumed_run(self.context)

    @contextmanager
    def finishing(self) -> Iterator[None]:
        """Record how the run ended once the block is left."""
        status = "ok"
        try:
            yield
        except (GeneratorExit, asyncio.CancelledError):
            status = "cancelled"
            raise
        except BaseException:
            status = "error"
            raise
        finally:
            totals = self.context.totals
            payload = {
                "status": status,
                "totals": {
                    # +1 for this run.finished itself: the tally is read before
                    # the event is emitted, so it counts everything up to but
                    # not including it.
                    "events": totals.events + 1,
                    "llm_calls": totals.llm_calls,
                    "tool_calls": totals.tool_calls,
                    "cost_usd": totals.cost_usd,
                    "tokens_in": totals.tokens_in,
                    "tokens_out": totals.tokens_out,
                    "duration_ms": (time.monotonic() - self._started_at) * 1000,
                },
            }
            with self.active():
                self._recorder.emit("run.finished", payload)


class InstrumentedGraph:
    """Wraps a compiled LangGraph graph; run it exactly like the original.
    Attributes that do not run the graph (``get_graph``, ``get_state``,
    ``name``, ...) pass straight through to it."""

    def __init__(
        self,
        graph: Any,
        *,
        recorder: Recorder | None = None,
        policy_hook: PolicyHook | None = None,
        tags: dict[str, Any] | None = None,
    ) -> None:
        self._graph = graph
        self._recorder_override = recorder
        self._policy_hook_override = policy_hook
        self._tags = tags or {}
        self.last_run_id: str | None = None

    def invoke(
        self, input: Any, config: dict[str, Any] | None = None, **kwargs: Any
    ) -> Any:
        run = self._start(input, config)
        with run.finishing(), run.active():
            return self._graph.invoke(input, run.config, **kwargs)

    async def ainvoke(
        self, input: Any, config: dict[str, Any] | None = None, **kwargs: Any
    ) -> Any:
        _require_async_support("ainvoke")
        run = self._start(input, config)
        with run.finishing(), run.active():
            return await self._graph.ainvoke(input, run.config, **kwargs)

    def stream(
        self, input: Any, config: dict[str, Any] | None = None, **kwargs: Any
    ) -> Iterator[Any]:
        """Recorded as one run, which starts at the first chunk and finishes
        when the stream does. Stopping early records it as ``cancelled``."""
        run = self._start(input, config)
        with run.finishing():
            chunks = self._graph.stream(input, run.config, **kwargs)
            try:
                while True:
                    with run.active():
                        try:
                            chunk = next(chunks)
                        except StopIteration:
                            return
                    yield chunk
            finally:
                with run.active():
                    chunks.close()

    def astream(
        self, input: Any, config: dict[str, Any] | None = None, **kwargs: Any
    ) -> AsyncIterator[Any]:
        """``stream``, for async code."""
        _require_async_support("astream")
        return self._stream_async(self._graph.astream, input, config, kwargs)

    def astream_events(
        self, input: Any, config: dict[str, Any] | None = None, **kwargs: Any
    ) -> AsyncIterator[Any]:
        _require_async_support("astream_events")
        if kwargs.get("version") == "v3":
            raise NotRecordedError("astream_events(version='v3')", _RECORDED)
        return self._stream_async(self._graph.astream_events, input, config, kwargs)

    async def _stream_async(
        self,
        method: Callable[..., Any],
        input: Any,
        config: dict[str, Any] | None,
        kwargs: dict[str, Any],
    ) -> AsyncIterator[Any]:
        run = self._start(input, config)
        with run.finishing():
            chunks = method(input, run.config, **kwargs)
            try:
                while True:
                    with run.active():
                        try:
                            chunk = await anext(chunks)
                        except StopAsyncIteration:
                            return
                    yield chunk
            finally:
                with run.active():
                    await chunks.aclose()

    def with_config(
        self, config: dict[str, Any] | None = None, **kwargs: Any
    ) -> InstrumentedGraph:
        return InstrumentedGraph(
            self._graph.with_config(config, **kwargs),
            recorder=self._recorder_override,
            policy_hook=self._policy_hook_override,
            tags=self._tags,
        )

    def _start(self, input: Any, config: dict[str, Any] | None) -> _Run:
        recorder = self._recorder_override or get_recorder()
        policy_hook = self._policy_hook_override or try_get_policy_hook()
        if recorder.mode is RecorderMode.REPLAY:
            replay_intercept.install()
        run_config = dict(config or {})
        handler = TrazoCallbackHandler(recorder, policy_hook=policy_hook)
        run_config["callbacks"] = [*(run_config.get("callbacks") or []), handler]
        run = _Run(recorder, RunContext(new_run_id(), get_config().project), run_config)
        self.last_run_id = run.context.run_id
        with run.active():
            recorder.emit(
                "run.started",
                {
                    "framework": "langgraph",
                    "framework_version": _LANGGRAPH_VERSION,
                    "sdk_version": _SDK_VERSION,
                    "entry_input": to_json_safe(input),
                    "tags": self._tags,
                },
            )
        return run

    def __getattr__(self, name: str) -> Any:
        if name in _NOT_RECORDED:
            raise NotRecordedError(name, _RECORDED)
        return getattr(self._graph, name)


def instrument(
    graph: Any,
    *,
    recorder: Recorder | None = None,
    policy_hook: PolicyHook | None = None,
    tags: dict[str, Any] | None = None,
) -> InstrumentedGraph:
    """``traced_graph = instrument(graph)``.

    ``graph`` is a compiled LangGraph graph (``StateGraph(...).compile()``).
    ``recorder``/``policy_hook`` are test-only injection points;
    production callers rely on the process-wide instances installed by
    ``trazo.init()``. ``tags`` is recorded verbatim on ``run.started``
    (e.g. the chaos harness's ``injected_failure`` ground truth).
    """
    return InstrumentedGraph(
        graph, recorder=recorder, policy_hook=policy_hook, tags=tags
    )

"""Answers a crew's model and tool calls from the recording.

CrewAI's event bus reports a call after it has happened, so the listener
that records a crew cannot stop one. Before this module existed, replaying a
crew called its real model and ran its real tools again, side effects
included, and only compared what they were asked.

For the length of a replayed ``kickoff()``:

- every CrewAI model class's ``call``/``acall`` returns the recorded reply,
  and emits the same started/completed events the real one would;
- every tool on the crew returns the recorded result (``tool_bodies.py``);
- ``crewai_event_bus.emit`` refuses the *started* event of any model, tool
  or memory call that neither of those is answering. CrewAI emits it just
  before doing the work, so raising there is what keeps an unforeseen path
  (a tool fetched from an MCP server at run time, a provider class loaded
  mid-run, the crew's own memory store) from reaching the outside world.

The listener still does all the accounting, from the events, exactly as it
does when recording; this module only decides what a call returns.
"""

from __future__ import annotations

import contextvars
import functools
import inspect
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from crewai.events.event_bus import crewai_event_bus
from crewai.events.types.llm_events import LLMCallStartedEvent, LLMCallType
from crewai.events.types.memory_events import (
    MemoryQueryStartedEvent,
    MemorySaveStartedEvent,
)
from crewai.events.types.tool_usage_events import ToolUsageStartedEvent
from crewai.llms.base_llm import BaseLLM, llm_call_context
from crewai.utilities.i18n import I18N_DEFAULT
from crewai.utilities.serialization import to_serializable
from crewai.utilities.string_utils import sanitize_tool_name

from trazo.core.replay_bundle import RecordedEvent
from trazo.core.replay_report import ReplayDivergence
from trazo.core.serialization import to_json_safe
from trazo.core.substituter import Substituter
from trazo.integrations.crewai.listener import (
    DELEGATION_TOOL_NAMES,
    llm_call_inputs,
    tool_call_inputs,
)
from trazo.integrations.crewai.tool_bodies import tool_bodies_replaced

if TYPE_CHECKING:
    from crewai.tools import BaseTool

_answering: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "trazo_crewai_answering", default=False
)


class _ModelAnswers:
    """Recorded model replies, matched in order by a private substituter so
    the listener's own cursor and report stay untouched."""

    def __init__(self, substituter: Substituter) -> None:
        self._public = substituter
        self._private = substituter.sibling()
        self._lock = threading.Lock()

    def answer(self, inputs: dict[str, Any]) -> dict[str, Any]:
        try:
            with self._lock:
                return self._private.substitute("llm.call", inputs)
        except ReplayDivergence as divergence:
            self._public.report.record_divergence(divergence)
            raise


class _ToolAnswers:
    """Recorded tool results, matched by tool name and arguments."""

    def __init__(self, substituter: Substituter) -> None:
        self._substituter = substituter
        self._lock = threading.Lock()
        self._used: set[str] = set()

    def _recorded_args(self, event: RecordedEvent) -> Any:
        return self._substituter.resolve(event.payload.get("args", {}))

    def answer(self, tool: BaseTool, args: dict[str, Any]) -> Any:
        name = sanitize_tool_name(tool.name)
        with self._lock:
            calls = [
                event
                for event in self._substituter.bundle.events_by_kind("tool.call")
                if event.payload.get("tool_name") == name
            ]
            unused = [event for event in calls if event.event_id not in self._used]
            match = next((e for e in unused if self._same(tool, e, args)), None)
            if match is None and self._substituter.mode == "lenient" and unused:
                # Like any lenient mismatch: hand back the next recorded
                # result. The listener reports the divergence.
                match = unused[0]
            if match is None:
                raise self._substituter.refuse(
                    "tool.call", tool_call_inputs(name, args)
                )
            self._used.add(match.event_id)
        return _without_format_reminder(
            self._substituter.recorded_result(match)["result"]
        )

    def _same(self, tool: BaseTool, event: RecordedEvent, args: dict[str, Any]) -> bool:
        """The recording holds the arguments as the model wrote them; the
        tool body receives them after its schema filled in defaults and
        converted types. Equal either way counts."""
        recorded = self._recorded_args(event)
        if recorded == args:
            return True
        schema = getattr(tool, "args_schema", None)
        if schema is None or not isinstance(recorded, dict):
            return False
        known = {k: v for k, v in recorded.items() if k in schema.model_fields}
        try:
            validated = schema.model_validate(known).model_dump()
        except ValueError:
            return False
        return bool(to_json_safe(validated) == args)


def _without_format_reminder(result: Any) -> Any:
    """Every few tool calls CrewAI appends a reminder of the available tools
    to a result, and records the two together. It will append it again on
    replay, so the recorded copy has to come off first."""
    if not isinstance(result, str):
        return result
    reminder = "\n\n" + I18N_DEFAULT.slice("tools").split("{tools}")[0]
    return result.split(reminder)[0]


def _model_classes() -> list[type[BaseLLM]]:
    found: list[type[BaseLLM]] = []
    queue: list[type[BaseLLM]] = [BaseLLM]  # type: ignore[type-abstract]
    while queue:
        for cls in queue.pop().__subclasses__():
            if cls not in found:
                found.append(cls)
                queue.append(cls)
    return found


def _bound_arguments(original: Any, args: Any, kwargs: Any) -> dict[str, Any]:
    """Call arguments by parameter name, with ``**kwargs`` merged in."""
    try:
        bound = inspect.signature(original).bind(*args, **kwargs)
    except TypeError:
        return {**kwargs, **({"args": list(args)} if args else {})}
    named = dict(bound.arguments)
    for parameter in bound.signature.parameters.values():
        if parameter.kind is inspect.Parameter.VAR_KEYWORD:
            named.update(named.pop(parameter.name, {}))
        elif parameter.kind is inspect.Parameter.VAR_POSITIONAL:
            extra = named.pop(parameter.name, ())
            if extra:
                named["args"] = list(extra)
    return named


def _answer_model_call(
    models: _ModelAnswers, llm: BaseLLM, args: Any, kwargs: Any
) -> Any:
    call = _bound_arguments(BaseLLM.call, (llm, *args), kwargs)
    messages = call.get("messages")
    recorded = models.answer(
        llm_call_inputs(
            LLMCallStartedEvent(
                call_id="replay",
                model=llm.model,
                messages=to_serializable(messages),  # type: ignore[arg-type]
                temperature=llm.temperature,
                top_p=llm.top_p,
                max_tokens=llm._effective_max_tokens(),
            )
        )
    )
    context = {k: call.get(k) for k in ("from_task", "from_agent")}
    token = _answering.set(True)
    try:
        with llm_call_context():
            llm._emit_call_started_event(messages=messages, **context)  # type: ignore[arg-type]
            llm._emit_call_completed_event(
                response=recorded["response"],
                call_type=LLMCallType.LLM_CALL,
                messages=messages,
                usage={
                    "prompt_tokens": recorded.get("tokens_in", 0),
                    "completion_tokens": recorded.get("tokens_out", 0),
                },
                **context,
            )
    finally:
        _answering.reset(token)
    response = recorded["response"]
    response_model = call.get("response_model")
    if response_model is not None and isinstance(response, dict):
        return response_model.model_validate(response)
    return response


def _guarded_emit(
    original: Callable[..., Any], substituter: Substituter, answered_tools: set[str]
) -> Callable[..., Any]:
    def emit(source: Any, event: Any, *args: Any, **kwargs: Any) -> Any:
        if isinstance(event, LLMCallStartedEvent) and not _answering.get():
            raise substituter.refuse("llm.call", llm_call_inputs(event))
        if isinstance(event, ToolUsageStartedEvent):
            name = sanitize_tool_name(event.tool_name)
            if name not in answered_tools and name not in DELEGATION_TOOL_NAMES:
                raise substituter.refuse(
                    "tool.call", tool_call_inputs(name, event.tool_args)
                )
        if isinstance(event, MemoryQueryStartedEvent):
            raise substituter.refuse(
                "memory.read",
                {"store": "vector", "query": event.query, "k": event.limit},
            )
        if isinstance(event, MemorySaveStartedEvent):
            raise substituter.refuse(
                "memory.write",
                {
                    "store": "vector",
                    "key_or_ns": event.agent_role or "default",
                    "value": to_json_safe(event.value),
                },
            )
        return original(source, event, *args, **kwargs)

    return emit


@contextmanager
def answered_from_recording(
    tools: list[BaseTool], substituter: Substituter
) -> Iterator[None]:
    """Nothing the crew does reaches a real model, tool or memory store
    until exit."""
    models = _ModelAnswers(substituter)
    tool_answers = _ToolAnswers(substituter)
    patched_models: list[tuple[type[BaseLLM], str, Any]] = []

    def answer_sync(original: Any) -> Any:
        @functools.wraps(original)
        def call(self: BaseLLM, *args: Any, **kwargs: Any) -> Any:
            return _answer_model_call(models, self, args, kwargs)

        return call

    def answer_async(original: Any) -> Any:
        @functools.wraps(original)
        async def acall(self: BaseLLM, *args: Any, **kwargs: Any) -> Any:
            return _answer_model_call(models, self, args, kwargs)

        return acall

    def answer_tool(
        tool: BaseTool,
        original: Callable[..., Any],
        args: tuple[Any, ...],
        kwargs: dict[str, Any],
    ) -> Any:
        named = to_json_safe(_bound_arguments(original, args, kwargs))
        return tool_answers.answer(tool, named)

    had_own_emit = "emit" in crewai_event_bus.__dict__
    original_emit = crewai_event_bus.emit
    try:
        for cls in _model_classes():
            for name, wrap in (("call", answer_sync), ("acall", answer_async)):
                original = cls.__dict__.get(name)
                if original is None:
                    continue
                patched_models.append((cls, name, original))
                setattr(cls, name, wrap(original))
        crewai_event_bus.emit = _guarded_emit(  # type: ignore[method-assign]
            original_emit, substituter, {sanitize_tool_name(t.name) for t in tools}
        )
        with tool_bodies_replaced(tools, answer_tool):
            yield
    finally:
        if had_own_emit:
            crewai_event_bus.emit = original_emit  # type: ignore[method-assign]
        else:
            crewai_event_bus.__dict__.pop("emit", None)
        for cls, name, original in patched_models:
            setattr(cls, name, original)

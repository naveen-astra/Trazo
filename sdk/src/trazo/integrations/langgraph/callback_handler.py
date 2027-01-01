"""LangChain callback handler bridging LangGraph node/LLM/tool activity into
Recorder — step boundaries via node-level middleware, LLM/tool capture via a
LangChain callbacks handler scoped to the run context.

Design notes (see exploration behind this file — verified empirically
against langgraph 0.2.76 / langchain-core 0.3.86, not assumed):

- LangGraph tags every node's own wrapper chain with
  ``metadata["langgraph_node"]``; that wrapper's ``on_chain_start``
  ``inputs``/``on_chain_end`` ``outputs`` are exactly the full graph state
  before/after that node — no need for ``stream_mode`` polling, and it's
  naturally ordered correctly (the wrapper starts before, and ends after,
  every LLM/tool call the node makes).
- LangGraph wraps each node in more than one nested chain carrying the
  *same* ``langgraph_node`` metadata; only the outermost one (the one
  whose parent isn't already a tracked step) is treated as the step
  boundary, so a node isn't double-recorded.
- LLM/tool calls are attributed to the *enclosing* step by walking
  ``parent_run_id`` up through every run this handler has seen — not by
  relying on contextvars persisting across separate callback invocations
  (they don't reliably: separate callbacks are separate calls, not nested
  frames of one call stack).
- In replay a call is matched when it *starts*, and
  ``replay_intercept.py`` returns the recorded answer in place of the real
  call; by the time the ``on_*_end`` callbacks fire there is nothing left
  to report.
"""

from __future__ import annotations

import itertools
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.outputs import LLMResult

from trazo.core.context import (
    agent_scope,
    optional_agent_scope,
    optional_step_scope,
    step_scope,
)
from trazo.core.fork import ForkCall
from trazo.core.policy import PolicyHook
from trazo.core.pricing import estimate_cost_usd
from trazo.core.recorder import Recorder, RecorderMode
from trazo.core.serialization import hash_state, to_json_safe
from trazo.core.ulid import new_step_id
from trazo.errors import ReplayNotConfiguredError


def without_message_ids(value: Any) -> Any:
    """``value`` (already JSON-safe) with every LangChain message's ``id``
    blanked. LangGraph's ``add_messages`` gives each message a random id,
    which is bookkeeping the model never sees; left in, it made the prompt
    fingerprint and the state hash of any chat agent different on every
    run, so no such run could ever replay cleanly."""
    if isinstance(value, list):
        return [without_message_ids(item) for item in value]
    if not isinstance(value, dict):
        return value
    cleaned = {key: without_message_ids(item) for key, item in value.items()}
    if "id" in value and "type" in value and "additional_kwargs" in value:
        cleaned["id"] = None
    return cleaned


_STOPS_THE_AGENT = "_trazo_stops_the_agent"


@contextmanager
def _stops_the_agent() -> Iterator[None]:
    """An exception raised in here is meant for the agent, not a fault in the
    SDK. See ``TrazoCallbackHandler.raise_error``."""
    try:
        yield
    except Exception as exc:
        setattr(exc, _STOPS_THE_AGENT, True)
        raise


@dataclass
class _StepState:
    step_id: str
    node_name: str
    index: int
    started_at: float


@dataclass
class _InFlightLlmCall:
    inputs: dict[str, Any]
    step: _StepState | None
    started_at: float


@dataclass
class _InFlightToolCall:
    inputs: dict[str, Any]
    step: _StepState | None
    started_at: float


class TrazoCallbackHandler(BaseCallbackHandler):
    """One instance per graph invocation; pass via ``config={"callbacks": [...]}``."""

    def __init__(
        self, recorder: Recorder, *, policy_hook: PolicyHook | None = None
    ) -> None:
        self._recorder = recorder
        self._policy_hook = policy_hook
        self._parents: dict[UUID, UUID | None] = {}
        self._active_steps: dict[UUID, _StepState] = {}
        self._llm_calls: dict[UUID, _InFlightLlmCall] = {}
        self._tool_calls: dict[UUID, _InFlightToolCall] = {}
        self._step_indexes = itertools.count()
        # Replay only: recorded answers waiting for replay_intercept.py to
        # hand them to the call that asked, by LangChain run id.
        self._answers: dict[UUID, dict[str, Any]] = {}
        # Forks only: calls that are being made for real.
        self._live: dict[UUID, ForkCall] = {}

    @property
    def raise_error(self) -> bool:  # type: ignore[override]
        """LangChain's callback manager (``handle_event``) swallows every
        callback exception as a logged warning *unless*
        ``handler.raise_error`` is true, in which case it re-raises —
        the only mechanism by which a callback can actually abort an
        action (verified empirically: a plain raise from
        ``on_tool_start`` was silently logged and the tool ran anyway).

        Overridden as a *read-only* property (base class default: a plain
        writable ``False`` attribute, hence the ``type: ignore`` — LangChain
        only ever reads this attribute, never assigns to it, so narrowing it to
        read-only here is safe in practice) so it's true *only* for an
        exception raised on purpose, inside ``_stops_the_agent`` — everything
        else must keep failing silently (the SDK must never crash the host
        agent except for those).

        LangChain reads it while handling the exception, so the answer comes
        from that exception. A flag on the handler would be shared by every
        call in flight: an allowed tool starting at the wrong moment cleared
        it, and the denied one beside it ran."""
        return getattr(sys.exc_info()[1], _STOPS_THE_AGENT, False)

    # ---- replay: answering calls from the recording ----

    @property
    def is_replaying(self) -> bool:
        return self._recorder.mode is RecorderMode.REPLAY

    def _match(self, kind: str, inputs: dict[str, Any], run_id: UUID) -> bool:
        """Look a starting call up in the recording. True if it has an
        answer; False if a fork is to make it for real. Raises
        ``ReplayDivergence`` or ``ForkStopped`` before anything real can
        run."""
        with _stops_the_agent():
            if self._recorder.substituter is None:
                raise ReplayNotConfiguredError("replaying without a Substituter")
            answer = self._recorder.substituter.answer(kind, inputs)
        if isinstance(answer, ForkCall):
            self._live[run_id] = answer
            return False
        self._answers[run_id] = answer
        return True

    def is_live(self, run_id: UUID) -> bool:
        """Whether a fork is making this call for real."""
        return run_id in self._live

    def recorded_answer(self, kind: str, run_id: UUID) -> dict[str, Any]:
        """The recorded result for the call LangChain knows as ``run_id``.
        Raises the recorded error if the call failed."""
        answer = self._answers.pop(run_id, None)
        if answer is None or self._recorder.substituter is None:
            raise self._refuse(kind, {"run_id": str(run_id)})
        return self._recorder.substituter.deliver(answer)

    def refuse_llm(self, model: str, reason: str) -> Exception:
        """The error for a model call replay cannot answer."""
        return self._refuse("llm.call", {"model": model, "reason": reason})

    def _refuse(self, kind: str, detail: dict[str, Any]) -> Exception:
        if self._recorder.substituter is None:
            return ReplayNotConfiguredError("replaying without a Substituter")
        if kind == "llm.call":
            inputs = {
                "provider": "unknown",
                "model": detail.get("model", "unknown"),
                "params": {},
                "messages_in": detail,
            }
        else:
            inputs = {"tool_name": "unknown", "args": detail}
        return self._recorder.substituter.refuse(kind, inputs)

    # ---- step boundaries: on_chain_start/on_chain_end filtered to nodes ----

    def on_chain_start(
        self,
        serialized: dict[str, Any] | None,
        inputs: dict[str, Any],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        self._parents[run_id] = parent_run_id
        node_name = (metadata or {}).get("langgraph_node")
        if not node_name or node_name == "__start__":
            return
        if parent_run_id is not None and self._find_enclosing_step(parent_run_id):
            return  # nested wrapper chain for a node already being tracked

        step_id = new_step_id()
        before_hash, before_snapshot, before_unhashed = hash_state(
            inputs, normalize=without_message_ids
        )
        step = _StepState(
            step_id=step_id,
            node_name=node_name,
            index=next(self._step_indexes),
            started_at=time.monotonic(),
        )
        self._active_steps[run_id] = step

        payload: dict[str, Any] = {
            "name": node_name,
            "step_index": step.index,
            "state_before_hash": before_hash,
            "state_before": before_snapshot,
        }
        if before_unhashed:
            payload["unhashed_keys"] = before_unhashed
        with step_scope(step_id), agent_scope(node_name):
            self._recorder.emit("step.started", payload)

    def on_chain_end(
        self,
        outputs: dict[str, Any],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        step = self._active_steps.pop(run_id, None)
        if step is None:
            return
        self._finish_step(step, outputs, status="ok")

    def on_chain_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        step = self._active_steps.pop(run_id, None)
        if step is None:
            return
        # No output to hash on error — state didn't successfully transition,
        # so "after" is documented here as identical to "before" rather than
        # inventing a value; the error is visible via the run's own status.
        self._finish_step(step, None, status="error")

    def _finish_step(
        self, step: _StepState, outputs: dict[str, Any] | None, *, status: str
    ) -> None:
        duration_ms = (time.monotonic() - step.started_at) * 1000
        after_hash, after_snapshot, after_unhashed = hash_state(
            outputs or {}, normalize=without_message_ids
        )
        payload: dict[str, Any] = {
            "status": status,
            "state_after_hash": after_hash,
            "state_after": after_snapshot,
            "duration_ms": duration_ms,
        }
        if after_unhashed:
            payload["unhashed_keys"] = after_unhashed
        with step_scope(step.step_id), agent_scope(step.node_name):
            self._recorder.emit("step.finished", payload)

    # ---- llm.call ----

    def on_chat_model_start(
        self,
        serialized: dict[str, Any] | None,
        messages: list[list[Any]],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        self._parents[run_id] = parent_run_id
        provider, model = _provider_and_model(serialized, kwargs, metadata)
        flat_messages = [
            to_json_safe(message) for batch in messages for message in batch
        ]
        inputs = {
            "provider": provider,
            "model": model,
            "params": _extract_params(kwargs),
            "messages_in": without_message_ids(flat_messages),
        }
        step = self._find_enclosing_step(parent_run_id)
        if self.is_replaying and self._match("llm.call", inputs, run_id):
            return
        self._llm_calls[run_id] = _InFlightLlmCall(
            inputs=inputs, step=step, started_at=time.monotonic()
        )

    def on_llm_start(
        self,
        serialized: dict[str, Any] | None,
        prompts: list[str],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """Text-completion (non-chat) models, which are not recorded: replay
        has no answer for one and must not call it."""
        if self.is_replaying:
            _provider, model = _provider_and_model(serialized, kwargs, metadata)
            with _stops_the_agent():
                raise self.refuse_llm(model, "text-completion models are not recorded")

    def on_llm_end(
        self,
        response: LLMResult,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        in_flight = self._llm_calls.pop(run_id, None)
        if in_flight is None:
            return
        latency_ms = (time.monotonic() - in_flight.started_at) * 1000
        message_text = ""
        response_message: Any = None
        if response.generations and response.generations[0]:
            generation = response.generations[0][0]
            message_text = getattr(generation, "text", "") or ""
            response_message = getattr(generation, "message", None)

        tokens_in, tokens_out = _token_usage(response, response_message)

        result = {
            "response": to_json_safe(response_message)
            if response_message is not None
            else {"role": "assistant", "content": message_text},
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "cost_usd": estimate_cost_usd(
                provider=in_flight.inputs.get("provider"),
                model=in_flight.inputs.get("model"),
                tokens_in=tokens_in,
                tokens_out=tokens_out,
            ),
            "latency_ms": latency_ms,
        }
        self._finish_call(
            "llm.call", in_flight.inputs, result, step=in_flight.step, run_id=run_id
        )

    def on_llm_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        self._fail_call("llm.call", self._llm_calls.pop(run_id, None), error, run_id)

    # ---- tool.call ----

    def on_tool_start(
        self,
        serialized: dict[str, Any] | None,
        input_str: str,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        tags: list[str] | None = None,
        metadata: dict[str, Any] | None = None,
        inputs: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        self._parents[run_id] = parent_run_id
        tool_name = (serialized or {}).get("name", "unknown_tool")
        args: Any = inputs if inputs is not None else {"input": input_str}
        side_effect_class = "external"  # conservative default; see README
        json_safe_args = to_json_safe(args)

        # Raising PolicyDenied here, before the tool ever runs, is what makes
        # "the blocked call never executes" true -- on_tool_start fires before
        # LangChain dispatches to the tool's own _run/_arun.
        if self._policy_hook is not None:
            with _stops_the_agent():
                self._policy_hook.check(
                    kind="tool.call",
                    tool_name=tool_name,
                    args=json_safe_args if isinstance(json_safe_args, dict) else {},
                    side_effect_class=side_effect_class,
                )

        call_inputs = {
            "tool_name": tool_name,
            "args": json_safe_args,
            "side_effect_class": side_effect_class,
        }
        step = self._find_enclosing_step(parent_run_id)
        if self.is_replaying and self._match("tool.call", call_inputs, run_id):
            return
        self._tool_calls[run_id] = _InFlightToolCall(
            inputs=call_inputs, step=step, started_at=time.monotonic()
        )

    def on_tool_end(
        self,
        output: Any,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        in_flight = self._tool_calls.pop(run_id, None)
        if in_flight is None:
            return
        latency_ms = (time.monotonic() - in_flight.started_at) * 1000
        result = {
            "result": to_json_safe(output),
            # A tool with ``handle_tool_error`` turns its failure into a
            # message for the model, and that message says so.
            "status": "error" if getattr(output, "status", "") == "error" else "ok",
            "latency_ms": latency_ms,
        }
        self._finish_call(
            "tool.call", in_flight.inputs, result, step=in_flight.step, run_id=run_id
        )

    def on_tool_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        self._fail_call("tool.call", self._tool_calls.pop(run_id, None), error, run_id)

    # ---- shared helpers ----

    def _find_enclosing_step(self, run_id: UUID | None) -> _StepState | None:
        seen: set[UUID] = set()
        current = run_id
        while current is not None and current not in seen:
            step = self._active_steps.get(current)
            if step is not None:
                return step
            seen.add(current)
            current = self._parents.get(current)
        return None

    def _fail_call(
        self,
        kind: str,
        in_flight: _InFlightLlmCall | _InFlightToolCall | None,
        error: BaseException,
        run_id: UUID,
    ) -> None:
        live = self._live.pop(run_id, None)
        if live is not None:
            live.fail(error)
            return
        if in_flight is None:
            return  # replay: this failure came out of the recording
        latency_ms = (time.monotonic() - in_flight.started_at) * 1000
        step = in_flight.step
        with (
            optional_step_scope(step.step_id if step else None),
            optional_agent_scope(step.node_name if step else None),
        ):
            self._recorder.record_failure(
                kind, in_flight.inputs, error, latency_ms=latency_ms
            )

    def _finish_call(
        self,
        kind: str,
        inputs: dict[str, Any],
        result: dict[str, Any],
        *,
        step: _StepState | None,
        run_id: UUID,
    ) -> None:
        live = self._live.pop(run_id, None)
        if live is not None:
            live.finish(result)
            return
        step_id = step.step_id if step is not None else None
        node_name = step.node_name if step is not None else None
        with optional_step_scope(step_id), optional_agent_scope(node_name):
            self._recorder.boundary(kind, inputs, lambda: result)


def _token_usage(response: LLMResult, message: Any) -> tuple[int, int]:
    """Tokens in and out. The message's own count comes first: every provider
    fills it in, and a streamed answer has nothing else. ``llm_output`` is
    OpenAI's older form."""
    usage = getattr(message, "usage_metadata", None)
    if usage:
        return (
            int(usage.get("input_tokens", 0) or 0),
            int(usage.get("output_tokens", 0) or 0),
        )
    usage = (response.llm_output or {}).get("token_usage") or {}
    return (
        int(usage.get("prompt_tokens", 0) or 0),
        int(usage.get("completion_tokens", 0) or 0),
    )


def _provider_and_model(
    serialized: dict[str, Any] | None,
    kwargs: dict[str, Any],
    metadata: dict[str, Any] | None,
) -> tuple[str, str]:
    class_name = "unknown"
    if serialized and serialized.get("id"):
        class_name = serialized["id"][-1]
    invocation_params = kwargs.get("invocation_params") or {}
    model = (
        invocation_params.get("model")
        or invocation_params.get("model_name")
        # Some classes (ChatOllama, ChatGroq) name their model only here.
        or (metadata or {}).get("ls_model_name")
        or "unknown"
    )
    return class_name, model


def _extract_params(kwargs: dict[str, Any]) -> dict[str, Any]:
    invocation_params = dict(kwargs.get("invocation_params") or {})
    invocation_params.pop("model", None)
    invocation_params.pop("model_name", None)
    invocation_params.pop("_type", None)
    return invocation_params

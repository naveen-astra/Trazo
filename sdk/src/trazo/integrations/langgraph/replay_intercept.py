"""Answers LangChain's own model and tool calls from the recording.

LangChain callbacks only *observe* a call: whatever a handler does, the
model or tool still runs. That is enough to record, and useless for
replay, where the outside world must not run again (REPLAY_ENGINE.md §1).
Before this module existed, replaying a graph that called a chat model or a
LangChain tool directly really did call it a second time, side effects
included, and dropped the recorded answer; only calls made through the
``@trace_*`` decorators were substituted.

So the call itself is intercepted, one level below the callbacks:

- ``BaseChatModel._generate_with_cache`` (and its async twin) is the single
  point every ``invoke``/``generate`` reaches after ``on_chat_model_start``
  has fired. The handler looks the call up in the recording there, and this
  module returns that answer instead of calling the provider.
- ``BaseTool.run``/``arun`` runs on a shallow copy of the tool whose body
  hands back the recorded result. LangChain still does its own argument
  parsing and builds its own ``ToolMessage``, so the agent sees the same
  type it saw when recording. A copy, because the tool object is shared by
  parallel calls.
- ``stream``/``astream`` never reach ``_generate_with_cache``, so in replay
  they yield the recorded answer as one chunk. The newer event-stream
  methods are refused rather than let through.

The patches are installed the first time a graph is replayed and stay in
place. They do nothing for a call that no replaying ``TrazoCallbackHandler``
is attached to, so recording, and other graphs in the same process, take
LangChain's own path. The same goes for a call that a fork is making for real
(``core/fork.py``): the handler says so, and the original body runs.
"""

from __future__ import annotations

import copy
import functools
import inspect
import threading
from collections.abc import AsyncIterator, Callable, Iterator
from typing import Any
from uuid import UUID

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    AIMessageChunk,
    BaseMessage,
    ToolMessage,
    message_chunk_to_message,
)
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_core.runnables.config import ensure_config
from langchain_core.tools import BaseTool
from langchain_core.tools.base import _get_runnable_config_param

from trazo.integrations.langgraph.callback_handler import TrazoCallbackHandler

_install_lock = threading.Lock()
_installed = False


def _replaying_handler(callbacks: Any) -> TrazoCallbackHandler | None:
    """The replaying Trazo handler among ``callbacks`` (a list, a callback
    manager or a run manager), if there is one."""
    handlers = callbacks if isinstance(callbacks, list) else None
    if handlers is None:
        handlers = getattr(callbacks, "handlers", None) or []
    for handler in handlers:
        if isinstance(handler, TrazoCallbackHandler) and handler.is_replaying:
            return handler
    return None


def install() -> None:
    """Patch LangChain's call paths, once per process."""
    global _installed
    with _install_lock:
        if _installed:
            return
        _patch_generate()
        _patch_stream()
        _patch_tools()
        _installed = True


# ---- chat models ----


def recorded_message(response: Any) -> BaseMessage:
    """Rebuild the model's message from its recorded JSON form."""
    if isinstance(response, dict) and response.get("type") == "ai":
        return AIMessage.model_validate(response)
    if isinstance(response, dict) and response.get("type") == "AIMessageChunk":
        chunk = AIMessageChunk.model_validate(response)
        message: BaseMessage = message_chunk_to_message(chunk)
        return message
    content = response.get("content", "") if isinstance(response, dict) else response
    return AIMessage(content=content if content is not None else "")


def _chat_result(recorded: dict[str, Any]) -> ChatResult:
    return ChatResult(
        generations=[ChatGeneration(message=recorded_message(recorded["response"]))],
        llm_output={
            "token_usage": {
                "prompt_tokens": recorded.get("tokens_in", 0),
                "completion_tokens": recorded.get("tokens_out", 0),
            }
        },
    )


def _patch_generate() -> None:
    original = BaseChatModel._generate_with_cache
    original_async = BaseChatModel._agenerate_with_cache

    @functools.wraps(original)
    def generate(
        self: BaseChatModel,
        messages: Any,
        stop: Any = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        handler = _replaying_handler(run_manager)
        if handler is None or handler.is_live(run_manager.run_id):
            return original(
                self, messages, stop=stop, run_manager=run_manager, **kwargs
            )
        return _chat_result(handler.recorded_answer("llm.call", run_manager.run_id))

    @functools.wraps(original_async)
    async def agenerate(
        self: BaseChatModel,
        messages: Any,
        stop: Any = None,
        run_manager: Any = None,
        **kwargs: Any,
    ) -> ChatResult:
        handler = _replaying_handler(run_manager)
        if handler is None or handler.is_live(run_manager.run_id):
            return await original_async(
                self, messages, stop=stop, run_manager=run_manager, **kwargs
            )
        return _chat_result(handler.recorded_answer("llm.call", run_manager.run_id))

    BaseChatModel._generate_with_cache = generate  # type: ignore[method-assign]
    BaseChatModel._agenerate_with_cache = agenerate  # type: ignore[method-assign]


def _as_chunk(message: Any) -> AIMessageChunk:
    fields = message.model_dump(exclude={"type"})
    return AIMessageChunk(**fields, chunk_position="last")


def _patch_stream() -> None:
    original = BaseChatModel.stream
    original_async = BaseChatModel.astream

    @functools.wraps(original)
    def stream(
        self: BaseChatModel, input: Any, config: Any = None, **kwargs: Any
    ) -> Iterator[AIMessageChunk]:
        if _replaying_handler(ensure_config(config).get("callbacks")) is None:
            yield from original(self, input, config, **kwargs)
            return
        yield _as_chunk(self.invoke(input, config, **kwargs))

    @functools.wraps(original_async)
    async def astream(
        self: BaseChatModel, input: Any, config: Any = None, **kwargs: Any
    ) -> AsyncIterator[AIMessageChunk]:
        if _replaying_handler(ensure_config(config).get("callbacks")) is None:
            async for chunk in original_async(self, input, config, **kwargs):
                yield chunk
            return
        yield _as_chunk(await self.ainvoke(input, config, **kwargs))

    BaseChatModel.stream = stream  # type: ignore[method-assign]
    BaseChatModel.astream = astream  # type: ignore[method-assign]

    # Private in langchain-core, and absent from older versions.
    for name in ("_chat_model_stream_v3", "_achat_model_stream_v3"):
        if hasattr(BaseChatModel, name):
            setattr(BaseChatModel, name, _refusing(getattr(BaseChatModel, name)))


def _refusing(original: Callable[..., Any]) -> Callable[..., Any]:
    """``original``, except that replay raises instead of going live."""
    signature = inspect.signature(original)

    def refuse(self: BaseChatModel, args: Any, kwargs: Any) -> None:
        config = signature.bind(self, *args, **kwargs).arguments.get("config")
        handler = _replaying_handler(ensure_config(config).get("callbacks"))
        if handler is not None:
            raise handler.refuse_llm(type(self).__name__, "event streaming")

    if inspect.iscoroutinefunction(original):

        @functools.wraps(original)
        async def arun(self: BaseChatModel, *args: Any, **kwargs: Any) -> Any:
            refuse(self, args, kwargs)
            return await original(self, *args, **kwargs)

        return arun

    @functools.wraps(original)
    def run(self: BaseChatModel, *args: Any, **kwargs: Any) -> Any:
        refuse(self, args, kwargs)
        return original(self, *args, **kwargs)

    return run


# ---- tools ----


def _recorded_tool_output(tool: BaseTool, result: Any) -> Any:
    """What the tool's body returned, given the recorded *output* of the
    call: LangChain wraps the body's return value in a ``ToolMessage`` when
    a model asked for the call, and does so again on replay."""
    content, artifact = result, None
    if isinstance(result, dict) and result.get("type") == "tool":
        message = ToolMessage.model_validate(result)
        content, artifact = message.content, message.artifact
        if message.status == "error":
            # LangChain would wrap the content as a success. Given a whole
            # message, it passes that on as it is.
            content = message
    if tool.response_format == "content_and_artifact":
        return content, artifact
    return content


def _with_extras(
    body: Callable[..., Any], run_manager: Any, kwargs: dict[str, Any]
) -> dict[str, Any]:
    """``kwargs`` plus the run manager and config, if ``body`` declares them.
    LangChain looked at the answering copy's body to decide what to pass."""
    extras = dict(kwargs)
    if "run_manager" in inspect.signature(body).parameters:
        extras["run_manager"] = run_manager
    config_param = _get_runnable_config_param(body)
    if config_param is not None:
        extras[config_param] = ensure_config()
    return extras


def _answering_copy(tool: BaseTool, handler: TrazoCallbackHandler) -> BaseTool:
    """``tool`` with a body that returns the recorded result. LangChain
    passes ``run_manager`` to a body that declares it, which is what ties
    the body back to this one call."""

    def answer(run_id: UUID) -> Any:
        recorded = handler.recorded_answer("tool.call", run_id)
        return _recorded_tool_output(tool, recorded["result"])

    def run(*args: Any, run_manager: Any, **kwargs: Any) -> Any:
        if handler.is_live(run_manager.run_id):
            return tool._run(*args, **_with_extras(tool._run, run_manager, kwargs))
        return answer(run_manager.run_id)

    async def arun(*args: Any, run_manager: Any, **kwargs: Any) -> Any:
        if handler.is_live(run_manager.run_id):
            # The default _arun hands its arguments to _run, so that is the
            # one whose signature counts. LangChain makes the same choice.
            inherited = type(tool)._arun is BaseTool._arun
            declared = tool._run if inherited else tool._arun
            extras = _with_extras(declared, run_manager, kwargs)
            return await tool._arun(*args, **extras)
        return answer(run_manager.run_id)

    answering = copy.copy(tool)
    # Bypasses pydantic, which refuses to assign a method.
    object.__setattr__(answering, "_run", run)
    object.__setattr__(answering, "_arun", arun)
    return answering


def _patch_tools() -> None:
    original = BaseTool.run
    original_async = BaseTool.arun
    signature = inspect.signature(original)

    def handler_for(
        self: BaseTool, args: Any, kwargs: Any
    ) -> TrazoCallbackHandler | None:
        callbacks = signature.bind(self, *args, **kwargs).arguments.get("callbacks")
        return _replaying_handler(callbacks) or _replaying_handler(self.callbacks)

    @functools.wraps(original)
    def run(self: BaseTool, *args: Any, **kwargs: Any) -> Any:
        handler = handler_for(self, args, kwargs)
        target = self if handler is None else _answering_copy(self, handler)
        return original(target, *args, **kwargs)

    @functools.wraps(original_async)
    async def arun(self: BaseTool, *args: Any, **kwargs: Any) -> Any:
        handler = handler_for(self, args, kwargs)
        target = self if handler is None else _answering_copy(self, handler)
        return await original_async(target, *args, **kwargs)

    BaseTool.run = run  # type: ignore[method-assign]
    BaseTool.arun = arun  # type: ignore[method-assign]

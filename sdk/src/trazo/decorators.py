"""``@trace_tool`` / ``@trace_llm`` / ``@trace_memory_read`` /
``@trace_memory_write`` — the custom-agent escape hatch. No adapter captures
memory operations on its own, so the memory decorators are the only way to
record them.

For code with no framework adapter (or a specific call an adapter doesn't
catch): wraps a plain function so every call goes through ``Recorder.boundary``
automatically, exactly like an adapter would. All four decorators bind the
call's positional/keyword arguments to the wrapped function's parameter names
(via ``inspect.signature(...) .bind``) so the recorded
``args``/``messages_in``/``query``/``value`` are real values, not an opaque
positional tuple.

All four work on ``async def`` functions too.
"""

from __future__ import annotations

import asyncio
import functools
import inspect
import time
from collections.abc import Callable
from typing import Any, TypeVar

from trazo.core.pricing import estimate_cost_usd
from trazo.core.runtime import get_recorder, try_get_policy_hook

F = TypeVar("F", bound=Callable[..., Any])


def _bind_args(
    fn: Callable[..., Any], args: tuple[Any, ...], kwargs: dict[str, Any]
) -> dict[str, Any]:
    try:
        bound = inspect.signature(fn).bind(*args, **kwargs)
        bound.apply_defaults()
        return dict(bound.arguments)
    except TypeError:
        # fn's signature couldn't bind the given call (e.g. bare *args) —
        # fall back to a best-effort positional/keyword representation
        # rather than raising from inside instrumentation.
        return {"args": list(args), "kwargs": kwargs}


def _traced(
    fn: F,
    kind: str,
    *,
    inputs: Callable[[dict[str, Any]], dict[str, Any]],
    result: Callable[[Any], dict[str, Any]],
    replayed: Callable[[dict[str, Any]], Any],
    check: Callable[[dict[str, Any]], None] | None = None,
) -> F:
    """``fn`` with every call recorded as one ``kind`` event.

    ``inputs`` and ``result`` turn the call's arguments and return value into
    the event's fields. A call that really ran returns what ``fn`` returned,
    unchanged; one answered from a recording returns ``replayed`` of it.
    ``check`` runs first and may raise to stop the call.
    """

    def timed(returned: Any, start: float) -> dict[str, Any]:
        latency_ms = (time.monotonic() - start) * 1000
        return {**result(returned), "latency_ms": latency_ms}

    if inspect.iscoroutinefunction(fn):

        @functools.wraps(fn)
        async def awrapper(*args: Any, **kwargs: Any) -> Any:
            recorder = get_recorder()
            call_args = _bind_args(fn, args, kwargs)
            if check is not None:
                # It waits on the network, which would stall the event loop.
                await asyncio.to_thread(check, call_args)
            returned: list[Any] = []

            async def execute() -> dict[str, Any]:
                start = time.monotonic()
                returned.append(await fn(*args, **kwargs))
                return timed(returned[0], start)

            recorded = await recorder.aboundary(kind, inputs(call_args), execute)
            return returned[0] if returned else replayed(recorded)

        return awrapper  # type: ignore[return-value]

    @functools.wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        recorder = get_recorder()
        call_args = _bind_args(fn, args, kwargs)
        if check is not None:
            check(call_args)
        returned: list[Any] = []

        def execute() -> dict[str, Any]:
            start = time.monotonic()
            returned.append(fn(*args, **kwargs))
            return timed(returned[0], start)

        recorded = recorder.boundary(kind, inputs(call_args), execute)
        return returned[0] if returned else replayed(recorded)

    return wrapper  # type: ignore[return-value]


def trace_tool(
    *, side_effect_class: str = "external", name: str | None = None
) -> Callable[[F], F]:
    """Wrap a plain function as a traced ``tool.call`` boundary.

    ``side_effect_class``: ``read`` | ``write`` | ``external`` — defaults to
    the conservative ``external`` (policy defaults are stricter for
    write/external).
    """

    def decorator(fn: F) -> F:
        tool_name = name or fn.__name__

        def check(call_args: dict[str, Any]) -> None:
            # Raising PolicyDenied here, before the call, is what makes "the
            # blocked call never executes" true. It goes straight to the caller.
            policy_hook = try_get_policy_hook()
            if policy_hook is not None:
                policy_hook.check(
                    kind="tool.call",
                    tool_name=tool_name,
                    args=call_args,
                    side_effect_class=side_effect_class,
                )

        return _traced(
            fn,
            "tool.call",
            inputs=lambda call_args: {
                "tool_name": tool_name,
                "args": call_args,
                "side_effect_class": side_effect_class,
            },
            result=lambda returned: {"result": returned, "status": "ok"},
            replayed=lambda recorded: recorded["result"],
            check=check,
        )

    return decorator


def trace_llm(*, provider: str, model: str) -> Callable[[F], F]:
    """Wrap a plain function as a traced ``llm.call`` boundary.

    The wrapped function's call arguments become ``messages_in``. If the
    function returns a dict containing a ``response`` key, its
    ``tokens_in``/``tokens_out``/``cost_usd`` are used too (tokens 0 if absent;
    a missing ``cost_usd`` is estimated from ``provider``/``model`` and the
    tokens by ``trazo.core.pricing``); otherwise the whole return value is
    treated as ``response``. In RECORD mode, the caller gets back exactly what
    the function returned, unchanged. In REPLAY mode ``fn`` is never called
    (that's the entire point), so there is no original return value to
    reproduce verbatim — the caller gets back the recorded/substituted
    ``{"response", "tokens_in", "tokens_out", "cost_usd", "latency_ms"}`` dict
    instead (matching the common case of a dict-shaped return; a function that
    returns a bare value in RECORD mode gets a dict back in REPLAY mode instead
    of its original bare shape — a documented, narrow limitation of this escape
    hatch, not of framework adapters).
    """

    def result(returned: Any) -> dict[str, Any]:
        if not (isinstance(returned, dict) and "response" in returned):
            return {
                "response": returned,
                "tokens_in": 0,
                "tokens_out": 0,
                "cost_usd": 0.0,
            }
        tokens_in = returned.get("tokens_in", 0)
        tokens_out = returned.get("tokens_out", 0)
        cost_usd = returned.get("cost_usd")
        if cost_usd is None:
            cost_usd = estimate_cost_usd(
                provider=provider,
                model=model,
                tokens_in=int(tokens_in or 0),
                tokens_out=int(tokens_out or 0),
            )
        return {
            "response": returned["response"],
            "tokens_in": tokens_in,
            "tokens_out": tokens_out,
            "cost_usd": cost_usd,
        }

    def decorator(fn: F) -> F:
        return _traced(
            fn,
            "llm.call",
            inputs=lambda call_args: {
                "provider": provider,
                "model": model,
                "params": {},
                "messages_in": call_args,
            },
            result=result,
            replayed=lambda recorded: recorded,
        )

    return decorator


def trace_memory_read(*, store: str = "vector") -> Callable[[F], F]:
    """Wrap a plain function as a traced ``memory.read`` boundary.

    The wrapped function's bound arguments supply ``query`` (its ``query``
    parameter if present, otherwise the whole bound-argument dict) and
    ``k`` (its ``k`` parameter, or 0 without one). The function's return value
    becomes ``results`` and is returned to the caller unchanged.
    """

    def inputs(call_args: dict[str, Any]) -> dict[str, Any]:
        k = call_args.get("k")
        return {
            "store": store,
            "query": call_args.get("query", call_args),
            # The schema wants a number; 0 says none was given.
            "k": k if isinstance(k, int) else 0,
        }

    def decorator(fn: F) -> F:
        return _traced(
            fn,
            "memory.read",
            inputs=inputs,
            result=lambda returned: {"results": returned},
            replayed=lambda recorded: recorded["results"],
        )

    return decorator


def trace_memory_write(*, store: str = "vector") -> Callable[[F], F]:
    """Wrap a plain function as a traced ``memory.write`` boundary.

    The wrapped function's bound arguments supply ``key_or_ns`` (its
    ``key_or_ns`` or ``key`` parameter, if present, else ``"default"``) and
    ``value`` (its ``value`` parameter if present, otherwise the whole
    bound-argument dict). In RECORD mode the function's return value is
    returned to the caller unchanged. In REPLAY mode ``fn`` is never called,
    and ``memory.write``'s recorded payload carries no return-value field to
    reproduce, so the caller gets ``None`` — matching every real write
    function's actual return value.
    """

    def inputs(call_args: dict[str, Any]) -> dict[str, Any]:
        return {
            "store": store,
            "key_or_ns": call_args.get("key_or_ns")
            or call_args.get("key")
            or "default",
            "value": call_args.get("value", call_args),
        }

    def decorator(fn: F) -> F:
        return _traced(
            fn,
            "memory.write",
            inputs=inputs,
            result=lambda returned: {},
            replayed=lambda recorded: None,
        )

    return decorator

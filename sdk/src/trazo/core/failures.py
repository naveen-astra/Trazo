"""Failed calls: how one is written down, and how replay fails it again.

A tool or model call that raised is recorded like any other, with a null
result and an ``error`` holding the exception's type and message (the only
two fields the frozen event schema has for it). In replay the same call has
to raise again, because what an agent does after a failure depends on it:
frameworks show the message to the model, and agent code catches by type.

So the exception is rebuilt to look the same from the outside: its class
where this process has it loaded, its ``str()`` and its ``repr()``. Anything
else it carried (a response object, a status code) was not recorded and is
not there.
"""

from __future__ import annotations

import ast
import builtins
import contextlib
import re
import sys
from collections.abc import Iterator
from typing import Any

# The kinds whose schema has an ``error``.
FAILABLE_KINDS = frozenset({"tool.call", "llm.call"})

_OS_ERROR = re.compile(r"\[(?:Errno|WinError) (\d+)\] (.*?)(?:: ('.*'|\".*\"))?", re.S)


def is_control_flow(error: BaseException) -> bool:
    """Whether ``error`` is LangGraph pausing or rerouting a run
    (``interrupt()``, ``Command``) rather than a call that failed. By name,
    since the core does not import a framework."""
    return any(cls.__name__ == "GraphBubbleUp" for cls in type(error).__mro__)


def describe(error: BaseException) -> dict[str, str]:
    """``error`` as the schema's ``errorInfo``."""
    cls = type(error)
    name = cls.__qualname__
    if cls.__module__ != "builtins":
        name = f"{cls.__module__}.{name}"
    return {"type": name, "message": str(error)}


def error_text(info: dict[str, Any]) -> str:
    """One line for a recorded error: ``ValueError: no such row``."""
    name = str(info.get("type", "Exception")).rpartition(".")[2]
    return f"{name}: {info.get('message', '')}"


def failed_result(
    kind: str, error: BaseException, *, latency_ms: float
) -> dict[str, Any]:
    """The result fields of a call of ``kind`` that raised ``error``."""
    failed: dict[str, Any] = {"latency_ms": latency_ms, "error": describe(error)}
    if kind == "tool.call":
        return {"result": None, "status": "error", **failed}
    return {
        "response": None,
        "tokens_in": 0,
        "tokens_out": 0,
        "cost_usd": 0.0,
        **failed,
    }


def rebuild(info: dict[str, Any]) -> Exception:
    """An exception that looks like the recorded one."""
    name = str(info.get("type", "Exception"))
    message = str(info.get("message", ""))
    cls = _loaded_class(name)
    if cls is not None:
        for args in _likely_args(cls, message):
            try:
                candidate = cls(*args)
                if str(candidate) == message:
                    return candidate
            except Exception:  # a constructor that wants something else
                continue
    return _stand_in(name, cls or Exception, message)


def _loaded_class(name: str) -> type[Exception] | None:
    """The exception class called ``name``, if this process already has it.
    Never imports: the name comes out of a recording."""
    parts = name.split(".")
    if len(parts) == 1:
        found: Any = getattr(builtins, name, None)
        return _exception_class(found)
    for split in range(len(parts) - 1, 0, -1):
        found = sys.modules.get(".".join(parts[:split]))
        if found is None:
            continue
        for part in parts[split:]:
            found = getattr(found, part, None)
        return _exception_class(found)
    return None


def _exception_class(found: Any) -> type[Exception] | None:
    if isinstance(found, type) and issubclass(found, Exception):
        return found
    return None


def _likely_args(cls: type[Exception], message: str) -> Iterator[tuple[Any, ...]]:
    """Constructor arguments to try, for classes whose ``str()`` is not
    simply their one argument."""
    if issubclass(cls, KeyError):
        with contextlib.suppress(ValueError, SyntaxError):
            yield (ast.literal_eval(message),)
    if issubclass(cls, OSError) and (found := _OS_ERROR.fullmatch(message)):
        number, text, path = found.groups()
        yield (int(number), text, *([ast.literal_eval(path)] if path else []))
    if message == "":
        yield ()
    yield (message,)


def _stand_in(full_name: str, base: type[Exception], message: str) -> Exception:
    """A subclass of ``base`` that skips its constructor, which wants
    arguments nobody recorded."""
    module, _, name = full_name.rpartition(".")

    def init(self: Exception, *_args: Any) -> None:
        self.args = (message,)

    namespace = {
        "__init__": init,
        "__str__": lambda _self: message,
        "__repr__": lambda _self: f"{name}({message!r})",
        "__module__": module or "builtins",
    }
    try:
        made: Exception = type(name, (base,), namespace)(message)
    except Exception:  # a class that cannot be subclassed or made this way
        made = type(name, (Exception,), namespace)(message)
    return made

"""Stands in for the body of a crew's tools for the length of a run.

Shared by policy enforcement and replay, which both need to be certain they
sit in front of *every* way CrewAI can run a tool. There are two, depending
on how the tool was written, and missing one means a denied tool still runs:

- a ``BaseTool`` subclass is always run through its ``_run``/``_arun``;
- an ``@tool`` function is a ``Tool``, whose ``run`` calls ``self.func``
  directly and never touches ``_run``. That is the path native function
  calling takes. ``Tool._run`` and ``_arun`` call ``self.func`` too, so
  replacing ``func`` alone covers all of them, exactly once.
"""

from __future__ import annotations

import functools
import inspect
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from crewai.tools.base_tool import Tool

if TYPE_CHECKING:
    from crewai.tools import BaseTool

# (tool, original body, args, kwargs) -> the call's result. For an async
# body the result may be awaitable.
Stand = Callable[["BaseTool", Callable[..., Any], tuple[Any, ...], dict[str, Any]], Any]

_MISSING = object()


def _stand_in(tool: BaseTool, original: Callable[..., Any], stand: Stand) -> Any:
    if inspect.iscoroutinefunction(original):

        @functools.wraps(original)
        async def abody(*args: Any, **kwargs: Any) -> Any:
            result = stand(tool, original, args, kwargs)
            return await result if inspect.isawaitable(result) else result

        return abody

    @functools.wraps(original)
    def body(*args: Any, **kwargs: Any) -> Any:
        return stand(tool, original, args, kwargs)

    return body


@contextmanager
def tool_bodies_replaced(tools: list[BaseTool], stand: Stand) -> Iterator[None]:
    """Route every call to ``tools`` through ``stand`` until exit. Goes on
    the instance, shadowing the class, so other tools are unaffected."""
    replaced: list[tuple[BaseTool, str, Any]] = []
    try:
        for tool in tools:
            names = ("func",) if isinstance(tool, Tool) else ("_run", "_arun")
            for name in names:
                original = getattr(tool, name, None)
                if not callable(original):
                    continue
                replaced.append((tool, name, tool.__dict__.get(name, _MISSING)))
                # object.__setattr__: pydantic refuses unknown attributes.
                object.__setattr__(tool, name, _stand_in(tool, original, stand))
        yield
    finally:
        for tool, name, previous in reversed(replaced):
            if previous is _MISSING:
                tool.__dict__.pop(name, None)
            else:
                object.__setattr__(tool, name, previous)

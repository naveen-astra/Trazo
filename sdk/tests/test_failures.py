"""Rebuilding a recorded error (core/failures.py)."""

from __future__ import annotations

import httpx
import pytest
from langgraph.errors import GraphInterrupt

from trazo.core.failures import describe, error_text, is_control_flow, rebuild
from trazo.errors import PolicyDenied


class _Plain(Exception):
    pass


class _OwnText(Exception):
    def __init__(self, code: int, *, hint: str) -> None:
        super().__init__(code)
        self.hint = hint

    def __str__(self) -> str:
        return f"code {self.args[0]}: {self.hint}"


@pytest.mark.parametrize(
    "error",
    [
        ValueError("no such row"),
        ValueError(),
        KeyError("price"),
        KeyError(3),
        FileNotFoundError(2, "No such file or directory", "a b.txt"),
        PermissionError(13, "Permission denied"),
        OSError("plain"),
        TimeoutError("no\nanswer"),
        _Plain("ours"),
        httpx.ReadTimeout("slow"),
    ],
    ids=repr,
)
def test_rebuild__looks_exactly_like_the_original(error: Exception) -> None:
    again = rebuild(describe(error))
    assert type(again) is type(error)
    assert (str(again), repr(again)) == (str(error), repr(error))


def test_rebuild__keeps_what_the_operating_system_said() -> None:
    again = rebuild(describe(FileNotFoundError(2, "No such file", "x.txt")))
    assert isinstance(again, FileNotFoundError)
    assert (again.errno, again.filename) == (2, "x.txt")


@pytest.mark.parametrize(
    "error",
    [
        _OwnText(7, hint="retry"),
        PolicyDenied(decision="deny", policy_id="p", reasons=["no"]),
    ],
    ids=["own text", "keyword arguments"],
)
def test_rebuild__a_class_that_cannot_be_made_from_its_message(
    error: Exception,
) -> None:
    again = rebuild(describe(error))
    assert isinstance(again, type(error)), "agent code would no longer catch it"
    assert str(again) == str(error)
    assert type(again).__name__ == type(error).__name__


def test_rebuild__a_class_this_process_does_not_have() -> None:
    info = {"type": "somewhere.else.QuotaError", "message": "used up"}
    again = rebuild(info)
    assert (type(again).__name__, str(again)) == ("QuotaError", "used up")
    assert describe(again) == info


@pytest.mark.parametrize("name", ["int", "SystemExit", "os.system", "", ".", "a..b"])
def test_rebuild__a_name_that_is_not_an_exception(name: str) -> None:
    """It comes out of a recording, so it can be anything."""
    again = rebuild({"type": name, "message": "x"})
    assert isinstance(again, Exception)
    assert str(again) == "x"


def test_error_text__names_the_class_without_its_module() -> None:
    assert error_text(describe(httpx.ReadTimeout("slow"))) == "ReadTimeout: slow"


def test_is_control_flow__a_paused_graph_has_not_failed() -> None:
    assert is_control_flow(GraphInterrupt())
    assert not is_control_flow(ValueError())

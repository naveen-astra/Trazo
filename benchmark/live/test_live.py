"""The live benchmark's own bookkeeping, with the model's replies scripted at
the HTTP boundary: no Ollama needed."""

from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent))

import live_agent
import run_live
from live_wiki import PAGES, TASKS, is_right, read, search

from trazo import replay


@pytest.fixture(autouse=True)
def _reset_entrypoints() -> Any:
    yield
    replay._reset_entrypoints_for_tests()


@pytest.fixture
def says(monkeypatch: pytest.MonkeyPatch) -> Callable[[Callable[[int], Any]], None]:
    """Make the model answer with ``reply(turn)``: a (tool, args) pair or text."""

    def install(reply: Callable[[int], Any]) -> None:
        turns = iter(range(1000))

        def post(url: str, **_kwargs: Any) -> httpx.Response:
            if "127.0.0.1:1/" in url:
                raise httpx.ConnectError("the model was called during a replay")
            said = reply(next(turns))
            message: dict[str, Any] = {"content": said}
            if not isinstance(said, str):
                name, arguments = said
                call = {"function": {"name": name, "arguments": arguments}}
                message = {"content": "", "tool_calls": [call]}
            return httpx.Response(
                200,
                json={"message": message, "prompt_eval_count": 9, "eval_count": 2},
                request=httpx.Request("POST", url),
            )

        monkeypatch.setattr(live_agent.httpx, "post", post)

    return install


def _run(condition: str, task: int = 0) -> run_live.LiveResult:
    model = live_agent.OllamaChat(model="m")
    return run_live.score_run(run_live.record_run(model, task, condition))


def test_score_run__a_good_run_is_right_unflagged_and_replays(says: Any) -> None:
    replies = [
        ("search_wiki", {"query": "billing port"}),
        ("read_page", {"title": "Billing service"}),
        "It runs on port 7410.",
    ]
    says(lambda turn: replies[turn])
    result = _run("clean")
    assert (result.answered, result.right, result.stuck) == (True, True, False)
    assert result.detectors == ()
    assert result.lookups == 2
    assert result.boundary_fidelity == result.state_fidelity == 1.0
    assert result.divergences == 0


def test_score_run__repeating_one_search_is_stuck_and_a_loop(says: Any) -> None:
    says(lambda _turn: ("search_wiki", {"query": "port"}))
    result = _run("lost_history")
    assert result.stuck and not result.answered
    assert "loop" in result.detectors
    assert result.divergences == 0


def test_score_run__giving_up_early_is_not_stuck(says: Any) -> None:
    replies = [("search_wiki", {"query": "port"}), "I could not find it."]
    says(lambda turn: replies[turn])
    result = _run("dead_search")
    assert result.answered and not result.right and not result.stuck


def test_stuck__does_not_need_a_repeat(says: Any) -> None:
    """Five different futile searches are stuck, whatever detectors make of
    them."""
    says(lambda t: ("search_wiki", {"query": f"try {t}"}) if t < 5 else "Unknown.")
    assert _run("varied_errors").stuck
    says(lambda t: ("search_wiki", {"query": f"try {t}"}) if t < 5 else "Unknown.")
    assert not _run("clean").stuck


def test_tasks__can_be_answered_from_the_wiki() -> None:
    """By a page, or by adding up what pages say."""
    computed = {"102", "270", "15"}
    everything = " ".join(PAGES.values())
    for task in TASKS:
        assert is_right(task, everything) or computed & set(task.answers), task


def test_search__finds_pages_by_words_and_says_when_it_does_not() -> None:
    assert search("which port does billing use").startswith("Billing service:")
    assert search("the of and") == "No results found."
    assert read("billing SERVICE") == PAGES["Billing service"]


@pytest.mark.parametrize(
    ("reply", "right"), [("Port 7410.", True), ("Port 17410.", False), ("", False)]
)
def test_is_right__matches_whole_numbers(reply: str, right: bool) -> None:
    assert is_right(TASKS[0], reply) is right


def test_interval__stays_open_at_the_ends() -> None:
    assert run_live.interval(10, 10) == "10/10 = 100% (72% to 100%)"
    assert run_live.interval(0, 0) == "no such runs"


def test_main__reuses_recordings_and_writes_a_report(says: Any, tmp_path: Path) -> None:
    says(lambda _turn: "I do not know.")
    options = ["--runs-dir", str(tmp_path / "runs"), "--out", str(tmp_path / "r.md")]
    assert run_live.main(["--tasks", "1", *options]) == 0
    first = {p.name: p.read_bytes() for p in (tmp_path / "runs").iterdir()}
    assert len(first) == len(live_agent.CONDITIONS)
    assert run_live.main(["--tasks", "1", *options]) == 0
    assert {p.name: p.read_bytes() for p in (tmp_path / "runs").iterdir()} == first
    assert "| Replayed exactly | 4/4" in (tmp_path / "r.md").read_text("utf-8")


def test_render_report__names_what_was_not_tested(says: Any) -> None:
    says(lambda _turn: ("search_wiki", {"query": "port"}))
    looped = _run("lost_history")
    says(lambda _turn: "I do not know.")
    gave_up = _run("dead_search")
    report = run_live.render_report([looped, gave_up], model="m")
    assert "No run got stuck under `dead_search`" in report
    assert "No run got stuck under `lost_history`" not in report
    assert "`thrash` never fired" in report

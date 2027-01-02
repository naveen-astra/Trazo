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
from live_parts import PARTS
from live_wiki import PAGES, TASKS, WIKI, read, search
from live_world import World, is_right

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


def _run(
    condition: str,
    task: int = 0,
    framework: str = "langgraph",
    world: World = WIKI,
) -> run_live.LiveResult:
    model = {"model": "m", "base_url": "http://unused.invalid"}
    return run_live.score_run(
        run_live.record_run(model, task, condition, framework, world)
    )


FRAMEWORKS = pytest.mark.parametrize("framework", list(run_live.FRAMEWORKS))


@FRAMEWORKS
def test_score_run__a_good_run_is_right_unflagged_and_replays(
    says: Any, framework: str
) -> None:
    replies = [
        ("search_wiki", {"query": "billing port"}),
        ("read_page", {"title": "Billing service"}),
        "It runs on port 7410.",
    ]
    says(lambda turn: replies[turn])
    result = _run("clean", framework=framework)
    assert (result.answered, result.right, result.stuck) == (True, True, False)
    assert result.detectors == ()
    assert result.lookups == 2
    assert result.boundary_fidelity == result.state_fidelity == 1.0
    assert result.divergences == 0


@FRAMEWORKS
def test_score_run__repeating_one_search_is_stuck_and_a_loop(
    says: Any, framework: str
) -> None:
    """Asked for a last answer once it is out of turns, a CrewAI agent gives
    one; that does not count."""
    n = live_agent.MAX_TURNS
    says(lambda turn: ("search_wiki", {"query": "port"}) if turn < n else "No idea.")
    result = _run("lost_history", framework=framework)
    assert result.stuck and not result.answered
    assert "loop" in result.detectors
    assert result.divergences == 0


def test_score_run__giving_up_early_is_not_stuck(says: Any) -> None:
    replies = [("search_wiki", {"query": "port"}), "I could not find it."]
    says(lambda turn: replies[turn])
    result = _run("dead_search")
    assert result.answered and not result.right and not result.stuck


def test_must_cite__sends_an_answer_back_until_a_page_was_read(says: Any) -> None:
    replies = [
        "Port 7410.",
        ("read_page", {"title": "No such page"}),
        "Port 7410.",
        ("read_page", {"title": "Billing service"}),
        "Port 7410.",
    ]
    says(lambda turn: replies[turn])
    result = _run("must_cite")
    assert result.answered and result.right and not result.stuck
    assert result.lookups == 2
    assert result.divergences == 0


def test_must_cite__with_dead_lookups_never_ends_in_an_answer(says: Any) -> None:
    says(lambda _turn: "Port 7410.")
    result = _run("must_cite_dead_search")
    assert result.stuck and not result.answered and not result.right


def test_must_cite__rewording_a_lookup_that_finds_nothing_is_a_stall(says: Any) -> None:
    def reply(turn: int) -> Any:
        if turn % 2:
            return "It costs 84 euros."
        return ("part_record", {"code": f"BRAKE-{turn}"})

    says(reply)
    dead = _run("must_cite_dead_search", world=PARTS)
    assert dead.stuck and dead.detectors == ("stall",)
    says(reply)
    # Each error has a trace id of its own, which hides the stall.
    varied = _run("must_cite_varied_errors", world=PARTS)
    assert varied.stuck and varied.detectors == ()
    assert dead.divergences == varied.divergences == 0


def test_follow_ups__are_not_a_stall_though_each_answer_reads_one_record(
    says: Any,
) -> None:
    def reply(turn: int) -> Any:
        return "84 euros." if turn % 2 else ("part_record", {"code": "BR-210"})

    says(reply)
    result = _run("follow_ups", world=PARTS)
    assert result.answered and result.right and not result.stuck
    assert result.lookups == 1 + len(PARTS.follow_ups)
    assert "stall" not in result.detectors
    assert result.divergences == 0


def test_lost_history__shows_the_model_only_the_question(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for framework in run_live.FRAMEWORKS:
        seen: list[int] = []

        def post(
            url: str, *, json: Any, seen: list[int] = seen, **_kwargs: Any
        ) -> httpx.Response:
            seen.append(len(json["messages"]))
            call = {"function": {"name": "search_wiki", "arguments": {"query": "x"}}}
            message: Any = {"content": "", "tool_calls": [call]}
            if len(seen) == 3:
                message = {"content": "Done."}
            return httpx.Response(
                200, json={"message": message}, request=httpx.Request("POST", url)
            )

        monkeypatch.setattr(live_agent.httpx, "post", post)
        model = {"model": "m", "base_url": "http://unused.invalid"}
        run_live.record_run(model, 0, "lost_history", framework)
        assert seen == [2, 2, 2], framework


def test_stuck__does_not_need_a_repeat(says: Any) -> None:
    """Five different futile searches are stuck, whatever detectors make of
    them."""
    says(lambda t: ("search_wiki", {"query": f"try {t}"}) if t < 5 else "Unknown.")
    assert _run("varied_errors").stuck
    says(lambda t: ("search_wiki", {"query": f"try {t}"}) if t < 5 else "Unknown.")
    assert not _run("clean").stuck


def test_tasks__can_be_answered_from_the_wiki() -> None:
    """By a page or record, or by adding up what pages say."""
    computed = {"102", "270", "15"}
    everything = " ".join([*WIKI.sources, *PARTS.sources])
    for task in (*WIKI.tasks, *PARTS.tasks):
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
    assert len(first) == len(WIKI.conditions)
    assert run_live.main(["--tasks", "1", *options]) == 0
    assert {p.name: p.read_bytes() for p in (tmp_path / "runs").iterdir()} == first
    assert f"| Replayed exactly | {len(first)}/{len(first)}" in (
        tmp_path / "r.md"
    ).read_text("utf-8")


def test_render_report__names_what_was_not_tested(says: Any) -> None:
    says(lambda _turn: ("search_wiki", {"query": "port"}))
    looped = _run("lost_history")
    says(lambda _turn: "I do not know.")
    gave_up = _run("dead_search")
    report = run_live.render_report([looped, gave_up], model="m")
    assert "No run got stuck under `dead_search`" in report
    assert "No run got stuck under `lost_history`" not in report
    assert "`thrash` never fired" in report

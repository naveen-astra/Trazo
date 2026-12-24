"""``trazo fork``: listing the calls, the report, and the argument rules."""

from __future__ import annotations

import io
import json
from pathlib import Path
from typing import Any

import pytest
from replay_harness import record

from trazo import replay, trace_llm, trace_tool
from trazo.cli.main import main
from trazo.cli.replay import parse_fork_result, run_fork
from trazo.core.context import run_scope


@pytest.fixture(autouse=True)
def _reset_entrypoints() -> Any:
    replay._reset_entrypoints_for_tests()
    yield
    replay._reset_entrypoints_for_tests()


def _run(_given: Any = None) -> str:
    @trace_tool(name="check_stock")
    def check_stock(item: str) -> str:
        return "in stock"

    @trace_llm(provider="fake", model="m")
    def decide(prompt: str) -> dict[str, Any]:
        return {"response": "buy" if "in stock" in prompt else "refund"}

    @trace_tool(name="act")
    def act(action: str) -> str:
        return f"did {action}"

    with run_scope("proj"):
        return act(decide(check_stock("lamp"))["response"])


@pytest.fixture
def cache(tmp_path: Path) -> Path:
    _result, events = record(_run)
    manifest = {
        "schema": "trazo.replay-bundle.v1",
        "run_id": "run_1",
        "project_id": "proj",
        "framework": "x",
        "status": "ok",
        "started_at": "2026-01-01T00:00:00Z",
        "tags": {},
        "totals": {},
        "event_count": len(events),
        "blob_manifest": [],
    }
    lines = [json.dumps(line) for line in (manifest, *events)]
    (tmp_path / "run_1.ndjson").write_text("\n".join(lines), encoding="utf-8")
    return tmp_path


def _fork(cache: Path, **options: Any) -> tuple[int, str]:
    out = io.StringIO()
    code = run_fork(
        "run_1", endpoint="http://unused.test", cache_dir=cache, out=out, **options
    )
    return code, out.getvalue()


def test_run_fork__without_a_seq_lists_the_calls(cache: Path) -> None:
    """Needs no entrypoint: nothing is run."""
    code, text = _fork(cache)
    assert code == 0
    assert text.splitlines() == [
        "seq 0  tool.call check_stock -> in stock",
        "seq 1  llm.call m -> buy",
        "seq 2  tool.call act -> did buy",
    ]


def test_run_fork__prints_what_changed(cache: Path) -> None:
    replay.entrypoint(_run)
    code, text = _fork(cache, at=0, result="sold out", live_tools=["act"])
    assert code == 0
    assert text.splitlines() == [
        "run run_1, forked at seq 0 (tool.call check_stock)",
        "  recorded: in stock",
        "  changed:  sold out",
        "what the run did from there:",
        '  live     llm.call m: {"prompt": "sold out"}',
        "           -> refund",
        '  live     tool.call act: {"action": "refund"}',
        "           -> did refund",
        "recorded, but not done this time:",
        "  seq 1 llm.call m",
        "  seq 2 tool.call act",
        "finished: 2 real calls, about $0.0000",
        "  output: did refund",
    ]


def test_run_fork__groups_calls_that_did_not_change(cache: Path) -> None:
    replay.entrypoint(_run)
    _code, text = _fork(cache, at=0, result="in stock")
    assert "  2 calls as recorded\n" in text
    _code, text = _fork(cache, at=2, result="nothing")
    assert "  nothing more\n" in text


def test_run_fork__reports_a_stop_as_json(cache: Path) -> None:
    replay.entrypoint(_run)
    code, text = _fork(cache, at=0, result="sold out", as_json=True)
    summary = json.loads(text)
    assert code == 0
    assert summary["status"] == "stopped"
    assert summary["calls"][-1]["source"] == "blocked"
    assert "live_tools=['act']" in summary["stopped"]


def test_run_fork__fails_on_a_wrong_seq(
    cache: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    replay.entrypoint(_run)
    assert _fork(cache, at=9, result="x")[0] == 1
    assert "0, 1, 2" in capsys.readouterr().err


def test_run_fork__fails_without_an_entrypoint(
    cache: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _fork(cache, at=0, result="x")[0] == 1
    assert "no replay entrypoint" in capsys.readouterr().err


def test_run_fork__fails_if_the_agent_changed(
    cache: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    @replay.entrypoint
    def changed(_given: Any) -> None:
        with run_scope("proj"):
            trace_tool(name="other")(lambda: "x")()

    assert _fork(cache, at=0, result="x")[0] == 1
    assert "no longer matches its recording" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("text", "value"),
    [
        ("sold out", "sold out"),
        ('{"price": 3}', {"price": 3}),
        ('"3"', "3"),
        ("3", 3),
        ("null", None),
    ],
)
def test_parse_fork_result(text: str, value: Any) -> None:
    assert parse_fork_result(text) == value


def test_main__fork_passes_its_options_on(monkeypatch: pytest.MonkeyPatch) -> None:
    called: dict[str, Any] = {}

    def fake(run_id: str, **kwargs: Any) -> int:
        called.update(kwargs, run_id=run_id)
        return 0

    monkeypatch.setattr("trazo.cli.main.run_fork", fake)
    arguments = ["fork", "run_1", "--at", "7", "--result", "null"]
    assert main([*arguments, "--live-tool", "a", "--live-tool", "b"]) == 0
    assert (called["at"], called["result"]) == (7, None)
    assert called["live_tools"] == ["a", "b"]
    assert called["live_memory"] is False


@pytest.mark.parametrize("arguments", [["--at", "1"], ["--result", "x"]])
def test_main__fork_needs_seq_and_result_together(arguments: list[str]) -> None:
    with pytest.raises(SystemExit):
        main(["fork", "run_1", *arguments])

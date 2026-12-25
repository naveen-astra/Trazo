"""Unit tests for trazo.cli.flush."""

from __future__ import annotations

import io
import json
from pathlib import Path

import httpx
import pytest

from trazo.cli import main as main_module
from trazo.cli.flush import run_flush
from trazo.core.spool import DiskSpool

_SERVER = "http://example.test"


def _spool(tmp_path: Path) -> DiskSpool:
    """One batch for this server, one for another, one with none recorded."""
    (tmp_path / "1785253732953000000.ndjson").write_text('{"for":"unrecorded"}\n')
    spool = DiskSpool(tmp_path)
    spool.write([{"for": "here"}], endpoint=_SERVER)
    spool.write([{"for": "other"}], endpoint="http://other.test")
    return spool


def _flush(
    tmp_path: Path, *, any_server: bool = False, status: int = 202
) -> tuple[int, str, list[str]]:
    received: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.host == "example.test"
        assert request.headers["authorization"] == "Bearer k"
        received.extend(e["for"] for e in json.loads(request.content)["events"])
        return httpx.Response(status, json={})

    out = io.StringIO()
    code = run_flush(
        endpoint=_SERVER,
        api_key="k",
        any_server=any_server,
        spool_root=tmp_path,
        out=out,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    return code, out.getvalue(), received


def test_run_flush__sends_only_this_servers_batches(tmp_path: Path) -> None:
    spool = _spool(tmp_path)

    code, printed, received = _flush(tmp_path)

    assert code == 0
    assert received == ["here"]
    assert spool.pending_by_server() == {"http://other.test": 1, None: 1}
    assert "sent 1 of 1" in printed
    assert "2 batch(es) held" in printed


def test_run_flush__all_sends_every_batch_oldest_first(tmp_path: Path) -> None:
    spool = _spool(tmp_path)

    code, printed, received = _flush(tmp_path, any_server=True)

    assert code == 0
    assert received == ["unrecorded", "here", "other"]
    assert spool.pending_batch_count() == 0
    assert "held" not in printed


def test_run_flush__keeps_everything_when_the_server_refuses(tmp_path: Path) -> None:
    spool = _spool(tmp_path)

    code, printed, _ = _flush(tmp_path, any_server=True, status=500)

    assert code == 1
    assert "sent 0 of 3" in printed
    assert spool.pending_batch_count() == 3


@pytest.mark.parametrize(
    ("argv", "any_server"), [(["flush"], False), (["flush", "--all"], True)]
)
def test_main__flush_passes_its_options(
    monkeypatch: pytest.MonkeyPatch, argv: list[str], any_server: bool
) -> None:
    seen: dict[str, object] = {}

    def fake(**kwargs: object) -> int:
        seen.update(kwargs)
        return 0

    monkeypatch.setattr(main_module, "run_flush", fake)
    monkeypatch.setenv("TRAZO_API_KEY", "k")

    assert main_module.main(["--endpoint", _SERVER, *argv]) == 0
    assert seen == {"endpoint": _SERVER, "api_key": "k", "any_server": any_server}


def test_run_flush__reports_refused_batches_as_a_failure(tmp_path: Path) -> None:
    spool = _spool(tmp_path)

    code, printed, _ = _flush(tmp_path, status=422)

    assert code == 1
    assert "sent 0 of 1" in printed
    assert "1 file(s) refused or damaged" in printed
    assert spool.set_aside_count() == 1

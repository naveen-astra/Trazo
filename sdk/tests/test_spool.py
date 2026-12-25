"""Unit tests for trazo.core.spool.DiskSpool (TRZ-P2-03)."""

from __future__ import annotations

from pathlib import Path

import pytest

from trazo.core.spool import DiskSpool, max_bytes_from_env, server_of

_SERVER = "http://localhost:8420"
_OTHER = "https://trazo.example.com"


def test_spool__write_then_drain_round_trips_events(tmp_path: Path) -> None:
    spool = DiskSpool(tmp_path)
    events = [{"seq": 0, "kind": "run.started"}, {"seq": 1, "kind": "llm.call"}]

    assert spool.write(events, endpoint=_SERVER) is True

    [(path, drained)] = spool.drain(endpoint=_SERVER)
    assert drained == events
    assert path.parent == tmp_path


def test_spool__remove_deletes_the_batch_file(tmp_path: Path) -> None:
    spool = DiskSpool(tmp_path)
    spool.write([{"a": 1}], endpoint=_SERVER)
    [(path, _)] = spool.drain(endpoint=_SERVER)

    spool.remove(path)

    assert spool.drain(endpoint=_SERVER) == []
    assert spool.pending_batch_count() == 0


def test_spool__multiple_batches_drain_oldest_first(tmp_path: Path) -> None:
    spool = DiskSpool(tmp_path)
    spool.write([{"batch": 1}], endpoint=_SERVER)
    spool.write([{"batch": 2}], endpoint=_SERVER)
    spool.write([{"batch": 3}], endpoint=_SERVER)

    drained = spool.drain(endpoint=_SERVER)

    assert [events[0]["batch"] for _path, events in drained] == [1, 2, 3]


def test_spool__empty_batch_is_a_no_op(tmp_path: Path) -> None:
    spool = DiskSpool(tmp_path)

    assert spool.write([], endpoint=_SERVER) is False
    assert spool.pending_batch_count() == 0


def test_spool__refuses_to_write_past_max_bytes(tmp_path: Path) -> None:
    spool = DiskSpool(tmp_path, max_bytes=10)  # tiny budget
    first_ok = spool.write([{"padding": "x" * 50}], endpoint=_SERVER)
    assert first_ok is True  # first write always allowed even if it exceeds budget

    assert spool.is_full() is True
    second_ok = spool.write([{"more": "data"}], endpoint=_SERVER)
    assert second_ok is False  # dropped: spool already over budget


def test_spool__pending_batch_count_reflects_undrained_batches(tmp_path: Path) -> None:
    spool = DiskSpool(tmp_path)
    assert spool.pending_batch_count() == 0

    spool.write([{"a": 1}], endpoint=_SERVER)
    spool.write([{"b": 2}], endpoint=_SERVER)

    assert spool.pending_batch_count() == 2


def test_max_bytes_from_env__defaults_to_256mb(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("TRAZO_SPOOL_MAX_MB", raising=False)

    assert max_bytes_from_env() == 256 * 1024 * 1024


def test_max_bytes_from_env__honors_the_env_var(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("TRAZO_SPOOL_MAX_MB", "1")

    assert max_bytes_from_env() == 1024 * 1024


def test_spool__a_batch_is_only_drained_for_the_server_it_was_meant_for(
    tmp_path: Path,
) -> None:
    spool = DiskSpool(tmp_path)
    spool.write([{"for": "local"}], endpoint=_SERVER)
    spool.write([{"for": "other"}], endpoint=_OTHER)

    assert [e for _, e in spool.drain(endpoint=_SERVER)] == [[{"for": "local"}]]
    assert [e for _, e in spool.drain(endpoint=_OTHER)] == [[{"for": "other"}]]
    assert [e for _, e in spool.drain_all()] == [[{"for": "local"}], [{"for": "other"}]]
    assert spool.pending_by_server() == {_SERVER: 1, _OTHER: 1}


def test_spool__a_batch_with_no_server_recorded_is_kept_but_not_drained(
    tmp_path: Path,
) -> None:
    """Written by 0.4.0 or earlier: the name is only a timestamp."""
    (tmp_path / "1785253732953000000.ndjson").write_text('{"seq":0}\n')
    spool = DiskSpool(tmp_path)

    assert spool.drain(endpoint=_SERVER) == []
    assert spool.pending_by_server() == {None: 1}
    assert [events for _, events in spool.drain_all()] == [[{"seq": 0}]]


def test_spool__file_contents_stay_plain_events(tmp_path: Path) -> None:
    """spool_to_bundle.py and people reading the files rely on this."""
    DiskSpool(tmp_path).write([{"seq": 0}, {"seq": 1}], endpoint=_SERVER)

    [path] = tmp_path.glob("*.ndjson")
    assert path.read_text(encoding="utf-8") == '{"seq":0}\n{"seq":1}\n'


@pytest.mark.parametrize(
    "spelling",
    ["http://localhost:8420/", "HTTP://LocalHost:8420", "http://me:pw@localhost:8420"],
)
def test_spool__equivalent_urls_are_the_same_server(
    tmp_path: Path, spelling: str
) -> None:
    spool = DiskSpool(tmp_path)
    spool.write([{"seq": 0}], endpoint=spelling)

    assert server_of(spelling) == _SERVER
    assert len(spool.drain(endpoint=_SERVER)) == 1
    assert "pw" not in next(tmp_path.glob("*.ndjson")).name


def test_spool__a_very_long_url_still_gets_a_valid_file_name(tmp_path: Path) -> None:
    spool = DiskSpool(tmp_path)
    endpoint = "https://example.com/" + "a" * 300

    assert spool.write([{"seq": 0}], endpoint=endpoint) is True
    assert len(spool.drain(endpoint=endpoint)) == 1
    assert spool.drain(endpoint=endpoint + "b") == []


def test_spool__a_cut_off_file_yields_its_readable_events_and_is_kept(
    tmp_path: Path,
) -> None:
    """What a process killed halfway through a write used to leave behind."""
    spool = DiskSpool(tmp_path)
    spool.write([{"seq": 0}, {"seq": 1}], endpoint=_SERVER)
    [path] = tmp_path.glob("*.ndjson")
    cut_off = b'{"seq":0}\n{"se'
    path.write_bytes(cut_off)

    assert spool.drain(endpoint=_SERVER) == [(path, [{"seq": 0}])]

    [kept] = spool.set_aside_dir().iterdir()
    assert kept.read_bytes() == cut_off
    # Repaired once: reading it again finds nothing wrong.
    assert spool.drain(endpoint=_SERVER) == [(path, [{"seq": 0}])]
    assert spool.set_aside_count() == 1


@pytest.mark.parametrize("content", [b"\x00\xff\x00", b"[1]\n", b"12"])
def test_spool__an_unreadable_file_is_set_aside_and_the_rest_still_drain(
    tmp_path: Path, content: bytes
) -> None:
    spool = DiskSpool(tmp_path)
    spool.write([{"seq": 0}], endpoint=_SERVER)
    [bad] = tmp_path.glob("*.ndjson")
    bad.write_bytes(content)
    spool.write([{"seq": 1}], endpoint=_SERVER)

    assert [events for _, events in spool.drain(endpoint=_SERVER)] == [[{"seq": 1}]]
    assert not bad.exists()
    assert spool.set_aside_count() == 1


def test_spool__a_failed_write_leaves_nothing_behind(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def disk_full(fd: int) -> None:
        raise OSError(28, "No space left on device")

    monkeypatch.setattr("trazo.core.spool.os.fsync", disk_full)

    assert DiskSpool(tmp_path).write([{"seq": 0}], endpoint=_SERVER) is False
    assert list(tmp_path.iterdir()) == []


def test_spool__batches_written_in_the_same_clock_tick_are_both_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("trazo.core.spool.time.time_ns", lambda: 1)
    spool = DiskSpool(tmp_path)

    spool.write([{"seq": 0}], endpoint=_SERVER)
    spool.write([{"seq": 1}], endpoint=_SERVER)

    assert spool.pending_batch_count() == 2


def test_spool__set_aside_events_are_not_drained_but_count_as_disk_use(
    tmp_path: Path,
) -> None:
    spool = DiskSpool(tmp_path, max_bytes=5)

    assert spool.set_aside([{"seq": 0}], endpoint=_SERVER) is True

    assert spool.drain_all() == []
    assert spool.pending_batch_count() == 0
    assert spool.set_aside_count() == 1
    assert spool.is_full() is True

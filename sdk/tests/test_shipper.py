"""Unit tests for trazo.core.shipper.Shipper (TRZ-P2-03).

``test_shipper__kill_9_spool_drain_recovers_all_events`` is the task's
named DoD: a batch spooled by a "process" that never got to ship it (as
if killed before the next flush) must be fully recovered — posted and
removed from disk — by a fresh Shipper once the endpoint is reachable
again, with no event lost.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
import structlog

from trazo.core.shipper import (
    _POST_TIMEOUT_SECONDS,
    RECOMMENDED_SHUTDOWN_TIMEOUT_SECONDS,
    Shipper,
)
from trazo.core.spool import DiskSpool


class _RecordingTransport(httpx.MockTransport):
    """Wraps MockTransport to also record every request body it saw."""

    def __init__(self, status_code: int = 202) -> None:
        self.requests: list[dict[str, object]] = []
        self._status_code = status_code
        self._lock = threading.Lock()
        super().__init__(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        with self._lock:
            self.requests.append(body)
        return httpx.Response(self._status_code, json={"accepted": len(body["events"])})


def _client(transport: httpx.MockTransport) -> httpx.Client:
    return httpx.Client(transport=transport)


def test_shipper__ships_enqueued_events_on_flush(tmp_path: Path) -> None:
    transport = _RecordingTransport()
    shipper = Shipper(
        endpoint="http://example.test",
        api_key="k",
        spool=DiskSpool(tmp_path),
        client=_client(transport),
    )

    shipper.enqueue({"seq": 0, "kind": "run.started"})
    shipper.flush_and_stop()

    assert len(transport.requests) == 1
    assert transport.requests[0]["events"] == [{"seq": 0, "kind": "run.started"}]
    assert DiskSpool(tmp_path).pending_batch_count() == 0


def test_shipper__spools_events_on_post_failure(tmp_path: Path) -> None:
    transport = _RecordingTransport(status_code=500)
    spool = DiskSpool(tmp_path)
    shipper = Shipper(
        endpoint="http://example.test",
        api_key="k",
        spool=spool,
        client=_client(transport),
    )

    shipper.enqueue({"seq": 0, "kind": "run.started"})
    shipper.flush_and_stop()

    assert spool.pending_batch_count() == 1
    [(_path, events)] = spool.drain(endpoint="http://example.test")
    assert events == [{"seq": 0, "kind": "run.started"}]


def test_shipper__auth_header_carries_the_api_key(tmp_path: Path) -> None:
    seen_headers: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen_headers.append(request.headers.get("authorization", ""))
        return httpx.Response(202, json={"accepted": 1})

    shipper = Shipper(
        endpoint="http://example.test",
        api_key="secret-key",
        spool=DiskSpool(tmp_path),
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )

    shipper.enqueue({"seq": 0})
    shipper.flush_and_stop()

    assert seen_headers == ["Bearer secret-key"]


def test_shipper__kill_9_spool_drain_recovers_all_events(tmp_path: Path) -> None:
    """Simulates a process that spooled a batch (e.g. the endpoint was
    down) and then died before it could retry — a fresh Shipper pointed
    at the same spool directory, once the endpoint is reachable again,
    must recover and ship every spooled event, with nothing lost."""
    spool_root = tmp_path / "spool"
    crashed_process_spool = DiskSpool(spool_root)
    stale_batch = [
        {"seq": 0, "kind": "run.started"},
        {"seq": 1, "kind": "step.started"},
    ]
    assert (
        crashed_process_spool.write(stale_batch, endpoint="http://example.test") is True
    )
    assert crashed_process_spool.pending_batch_count() == 1

    # "process restarts": a brand-new Shipper, same spool directory, and
    # this time the endpoint is reachable.
    transport = _RecordingTransport()
    fresh_spool = DiskSpool(spool_root)
    shipper = Shipper(
        endpoint="http://example.test",
        api_key="k",
        spool=fresh_spool,
        client=_client(transport),
    )

    # any new activity triggers a flush cycle, which drains the spool first.
    shipper.enqueue({"seq": 2, "kind": "step.finished"})
    shipper.flush_and_stop()

    assert fresh_spool.pending_batch_count() == 0
    all_shipped_events = [e for req in transport.requests for e in req["events"]]
    assert all_shipped_events == [
        {"seq": 0, "kind": "run.started"},
        {"seq": 1, "kind": "step.started"},
        {"seq": 2, "kind": "step.finished"},
    ]


def test_shipper__leaves_batches_meant_for_another_server(tmp_path: Path) -> None:
    """Events queued while one server was down must not turn up on whichever
    server the next run happens to use."""
    spool = DiskSpool(tmp_path)
    spool.write([{"for": "other"}], endpoint="http://other.test")
    (tmp_path / "1785253732953000000.ndjson").write_text('{"for":"unrecorded"}\n')
    transport = _RecordingTransport()
    shipper = Shipper(
        endpoint="http://example.test",
        api_key="k",
        spool=spool,
        client=_client(transport),
    )

    with structlog.testing.capture_logs() as logs:
        shipper.enqueue({"seq": 0})
        shipper.flush_and_stop()

    assert [request["events"] for request in transport.requests] == [[{"seq": 0}]]
    assert spool.pending_by_server() == {"http://other.test": 1, None: 1}
    # Only the unrecorded one needs the user; the other waits for its server.
    [held] = [log for log in logs if log["event"] == "shipper.spool_batches_held"]
    assert held["count"] == 1


def test_shipper__spool_full_drops_with_warning_not_a_crash(tmp_path: Path) -> None:
    transport = _RecordingTransport(status_code=500)
    spool = DiskSpool(
        tmp_path, max_bytes=1
    )  # effectively always full after first write
    shipper = Shipper(
        endpoint="http://example.test",
        api_key="k",
        spool=spool,
        client=_client(transport),
    )

    shipper.enqueue({"seq": 0})
    shipper.flush_and_stop()
    assert spool.pending_batch_count() == 1  # first write always allowed

    # second batch: spool is now full, post still fails -> dropped, not spooled
    shipper2 = Shipper(
        endpoint="http://example.test",
        api_key="k",
        spool=spool,
        client=_client(transport),
    )
    shipper2.enqueue({"seq": 1})
    shipper2.flush_and_stop()

    assert spool.pending_batch_count() == 1  # unchanged: the second batch was dropped


def test_recommended_shutdown_timeout__covers_two_full_post_attempts() -> None:
    """TRZ-P3-03: one flush cycle can need two full POST attempts against
    an unreachable endpoint (send_spooled()'s retry, then the new batch's
    own _post()) — a shutdown()/flush_and_stop() timeout shorter than that
    can return via join()'s own timeout while the daemon thread is still
    mid-POST, and the process exiting anyway then kills it, silently
    dropping whatever it was sending. Locks in the invariant that made
    this the new default, not just the specific numbers."""
    assert RECOMMENDED_SHUTDOWN_TIMEOUT_SECONDS >= 2 * _POST_TIMEOUT_SECONDS


_URL = "http://example.test"


def _ship(
    spool: DiskSpool, handler: Callable[[list[dict[str, Any]]], httpx.Response]
) -> list[dict[str, Any]]:
    """Ship one new event past ``handler``; returns the events it took."""
    taken: list[dict[str, Any]] = []

    def handle(request: httpx.Request) -> httpx.Response:
        events = json.loads(request.content)["events"]
        response = handler(events)
        if response.is_success:
            taken.extend(events)
        return response

    shipper = Shipper(
        endpoint=_URL,
        api_key="k",
        spool=spool,
        client=httpx.Client(transport=httpx.MockTransport(handle)),
    )
    shipper.enqueue({"seq": "new"})
    shipper.flush_and_stop()
    return taken


def _accept(events: list[dict[str, Any]]) -> httpx.Response:
    return httpx.Response(202, json={"accepted": len(events), "rejected": []})


def _set_aside_events(spool: DiskSpool) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for path in sorted(spool.set_aside_dir().glob("*.ndjson"))
        for line in path.read_text(encoding="utf-8").splitlines()
    ]


def test_shipper__a_damaged_spool_file_does_not_stop_new_events(tmp_path: Path) -> None:
    """It used to end the shipper thread, so the run recorded nothing."""
    spool = DiskSpool(tmp_path)
    spool.write([{"seq": 0}], endpoint=_URL)
    [path] = tmp_path.glob("*.ndjson")
    path.write_text('{"seq":0}\n{"se')

    assert _ship(spool, _accept) == [{"seq": 0}, {"seq": "new"}]
    assert spool.pending_batch_count() == 0


def test_shipper__a_spool_that_cannot_be_read_does_not_stop_new_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    spool = DiskSpool(tmp_path)

    def broken(**_: object) -> None:
        raise RuntimeError("unexpected")

    monkeypatch.setattr(spool, "drain", broken)

    assert _ship(spool, _accept) == [{"seq": "new"}]


def test_shipper__a_refused_batch_does_not_block_the_ones_behind_it(
    tmp_path: Path,
) -> None:
    spool = DiskSpool(tmp_path)
    spool.write([{"seq": "bad"}], endpoint=_URL)
    spool.write([{"seq": "good"}], endpoint=_URL)

    def handler(events: list[dict[str, Any]]) -> httpx.Response:
        return httpx.Response(422) if events[0]["seq"] == "bad" else _accept(events)

    assert _ship(spool, handler) == [{"seq": "good"}, {"seq": "new"}]
    assert spool.pending_batch_count() == 0
    assert _set_aside_events(spool) == [{"seq": "bad"}]


@pytest.mark.parametrize("status", [400, 401, 403, 404, 429, 500, 503])
def test_shipper__keeps_a_batch_queued_when_the_failure_may_pass(
    tmp_path: Path, status: int
) -> None:
    spool = DiskSpool(tmp_path)
    spool.write([{"seq": "old"}], endpoint=_URL)

    assert _ship(spool, lambda _: httpx.Response(status)) == []
    assert spool.pending_batch_count() == 2
    assert spool.set_aside_count() == 0


def test_shipper__keeps_and_reports_events_the_server_turns_down(
    tmp_path: Path,
) -> None:
    """A 202 can still refuse single events; they used to vanish silently."""
    spool = DiskSpool(tmp_path)
    spool.write([{"seq": 0}, {"seq": 1}], endpoint=_URL)

    def handler(events: list[dict[str, Any]]) -> httpx.Response:
        rejected = [
            {"index": i, "reason": "kind: unknown"}
            for i, event in enumerate(events)
            if event["seq"] == 1
        ]
        return httpx.Response(202, json={"accepted": 1, "rejected": rejected})

    with structlog.testing.capture_logs() as logs:
        _ship(spool, handler)

    assert spool.pending_batch_count() == 0
    assert _set_aside_events(spool) == [{"seq": 1}]
    [refused] = [log for log in logs if log["event"] == "shipper.events_refused"]
    assert (refused["count"], refused["reason"]) == (1, "kind: unknown")


def test_shipper__splits_a_batch_that_is_too_large(tmp_path: Path) -> None:
    spool = DiskSpool(tmp_path)
    spool.write([{"seq": i} for i in range(5)], endpoint=_URL)

    def handler(events: list[dict[str, Any]]) -> httpx.Response:
        too_large = len(events) > 2 or events[0]["seq"] == 3
        return httpx.Response(413) if too_large else _accept(events)

    taken = _ship(spool, handler)

    assert [event["seq"] for event in taken] == [0, 1, 2, 4, "new"]
    assert _set_aside_events(spool) == [{"seq": 3}]


def test_shipper__keeps_only_the_unsent_part_of_a_split_batch(tmp_path: Path) -> None:
    spool = DiskSpool(tmp_path)
    spool.write([{"seq": i} for i in range(4)], endpoint=_URL)

    def handler(events: list[dict[str, Any]]) -> httpx.Response:
        if len(events) > 2:
            return httpx.Response(413)
        return _accept(events) if events[0]["seq"] == 0 else httpx.Response(503)

    _ship(spool, handler)

    [(_, waiting), (_, new)] = spool.drain(endpoint=_URL)
    assert waiting == [{"seq": 2}, {"seq": 3}]
    assert new == [{"seq": "new"}]


def test_shipper__values_json_cannot_carry_do_not_stop_it(tmp_path: Path) -> None:
    """A tool returning NaN used to end the thread and lose the whole run."""
    transport = _RecordingTransport()
    shipper = Shipper(
        endpoint=_URL,
        api_key="k",
        spool=DiskSpool(tmp_path),
        client=_client(transport),
    )
    shipper.enqueue({"nan": float("nan"), "deep": [{"inf": float("-inf")}], "ok": 1.5})
    shipper.enqueue({"text": "a\ud83d", "keys": {(1, 2): None}, "odd": object})
    shipper.enqueue({"seq": 2})
    shipper.flush_and_stop()

    [request] = transport.requests
    assert request["events"] == [
        {
            "nan": {"$unrepresentable": "nan"},
            "deep": [{"inf": {"$unrepresentable": "-inf"}}],
            "ok": 1.5,
        },
        {
            "text": "a?",
            "keys": {"(1, 2)": None},
            "odd": {"$unrepresentable": "<class 'object'>"},
        },
        {"seq": 2},
    ]

"""Tests for the live SSE API (TRZ-P2-06).

Unit tests exercise ``stream_run_events``/``stream_project_events``
directly against InMemoryTraceStore with a fake ``is_disconnected``
callable — this is what makes the firehose (which never terminates on
its own) testable without a real, hanging HTTP connection. One HTTP-level
test proves the actual endpoint wiring (headers, media type, Last-Event-ID
resume) using a run that reaches ``run.finished`` immediately, so the
StreamingResponse completes fast under TestClient.
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi import Request
from fastapi.testclient import TestClient

from trazo_server.api import live as live_module
from trazo_server.api.deps import get_trace_store
from trazo_server.api.live import (
    KEEPALIVE_COMMENT,
    OPENING_COMMENT,
    firehose_resume,
    parse_resume_position,
    stream_project_events,
    stream_run_events,
)
from trazo_server.api.projects import resolve_project_id
from trazo_server.app import create_app
from trazo_server.config import Settings
from trazo_server.store.memory_trace_store import InMemoryTraceStore
from trazo_server.store.rows import EventRow, RunRow

_NOW = datetime(2026, 7, 18, 9, 30, tzinfo=timezone.utc)


def _event(**overrides: object) -> EventRow:
    defaults: dict[str, object] = {
        "run_id": "run_1",
        "seq": 0,
        "event_id": "evt_1",
        "kind": "run.started",
        "ts": _NOW,
        "step_id": None,
        "agent_id": None,
        "fingerprint": None,
        "payload": {},
        "blobs": [],
    }
    defaults.update(overrides)
    return EventRow(**defaults)  # type: ignore[arg-type]


def _run(**overrides: object) -> RunRow:
    defaults: dict[str, object] = {
        "run_id": "run_1",
        "project_id": "proj_1",
        "framework": "langgraph",
        "status": "running",
        "started_at": _NOW,
        "finished_at": None,
        "tags": {},
        "totals": {},
    }
    defaults.update(overrides)
    return RunRow(**defaults)  # type: ignore[arg-type]


async def _never_disconnected() -> bool:
    return False


class _DisconnectAfterN:
    def __init__(self, n: int) -> None:
        self._n = n
        self._calls = 0

    async def __call__(self) -> bool:
        self._calls += 1
        return self._calls > self._n


async def _collect(gen: Any, *, timeout: float = 5.0) -> list[str]:
    async def _run() -> list[str]:
        return [chunk async for chunk in gen]

    return await asyncio.wait_for(_run(), timeout=timeout)


async def test_stream_run_events__yields_events_in_order_stops_at_finished() -> None:
    store = InMemoryTraceStore()
    await store.upsert_events(
        [
            _event(seq=0, event_id="evt_0", kind="run.started"),
            _event(seq=1, event_id="evt_1", kind="step.started"),
            _event(seq=2, event_id="evt_2", kind="run.finished"),
        ]
    )

    chunks = await _collect(
        stream_run_events(
            store,
            "run_1",
            after=None,
            is_disconnected=_never_disconnected,
            late_event_grace=0,
        )
    )

    assert len(chunks) == 3
    assert chunks[0].startswith("id: 0.0\ndata: ")
    assert '"kind":"run.started"' in chunks[0]
    assert chunks[2].startswith("id: 2.0\ndata: ")
    assert '"kind":"run.finished"' in chunks[2]


async def test_stream_run_events__resumes_from_last_event_id() -> None:
    store = InMemoryTraceStore()
    await store.upsert_events(
        [
            _event(seq=0, event_id="evt_0", kind="run.started"),
            _event(seq=1, event_id="evt_1", kind="step.started"),
            _event(seq=2, event_id="evt_2", kind="run.finished"),
        ]
    )

    chunks = await _collect(
        stream_run_events(
            store,
            "run_1",
            after=(0, 0),
            is_disconnected=_never_disconnected,
            late_event_grace=0,
        )
    )

    assert len(chunks) == 2
    assert "step.started" in chunks[0]
    assert "run.finished" in chunks[1]


async def test_stream_run_events__stops_when_client_disconnects() -> None:
    store = InMemoryTraceStore()  # no events at all; run never "finishes"

    chunks = await _collect(
        stream_run_events(
            store,
            "run_1",
            after=None,
            is_disconnected=_DisconnectAfterN(2),
            poll_interval=0.01,
        )
    )

    assert chunks == []


async def _detection(
    store: InMemoryTraceStore, *, after_seq: int, event_id: str
) -> None:
    await store.append_server_event(
        run_id="run_1",
        project="research-assistant",
        after_seq=after_seq,
        event_id=event_id,
        kind="detection.raised",
        ts=_NOW,
        payload={"detector": "loop"},
    )


async def test_stream_run_events__sends_a_server_event_written_behind_the_cursor() -> (
    None
):
    """A detection attaches right after the event that caused it, but is
    written later -- after the stream has already moved past that point. A
    cursor alone never goes back for it."""
    store = InMemoryTraceStore()
    await store.upsert_events(
        [
            _event(seq=0, event_id="evt_0", kind="run.started"),
            _event(seq=1, event_id="evt_1", kind="tool.call"),
            _event(seq=2, event_id="evt_2", kind="step.started"),
        ]
    )
    stream = stream_run_events(
        store,
        "run_1",
        after=None,
        is_disconnected=_never_disconnected,
        poll_interval=0.01,
        late_event_grace=0,
    )
    first_three = [await anext(stream) for _ in range(3)]
    assert "step.started" in first_three[2]

    # The detector, reacting to seq 1, records its detection now.
    await _detection(store, after_seq=1, event_id="evt_det")
    await store.upsert_events([_event(seq=3, event_id="evt_3", kind="run.finished")])

    rest = await _collect(stream)

    detection_chunks = [c for c in rest if "detection.raised" in c]
    assert len(detection_chunks) == 1
    # Its SSE id is the stream's cursor, not the detection's own (earlier)
    # position, so a reconnect does not rewind.
    assert detection_chunks[0].startswith("id: 2.0\n")
    assert any("run.finished" in c for c in rest)


async def test_stream_run_events__waits_for_a_detection_raised_after_the_run_ends() -> (
    None
):
    store = InMemoryTraceStore()
    await store.upsert_events(
        [
            _event(seq=0, event_id="evt_0", kind="run.started"),
            _event(seq=1, event_id="evt_1", kind="run.finished"),
        ]
    )
    stream = stream_run_events(
        store,
        "run_1",
        after=None,
        is_disconnected=_never_disconnected,
        poll_interval=0.01,
        late_event_grace=2.0,
    )
    assert "run.started" in await anext(stream)
    assert "run.finished" in await anext(stream)

    await _detection(store, after_seq=0, event_id="evt_late")

    late = await asyncio.wait_for(anext(stream), timeout=2.0)
    assert "evt_late" in late


async def test_stream_run_events__sends_each_server_event_once() -> None:
    store = InMemoryTraceStore()
    await store.upsert_events([_event(seq=0, event_id="evt_0", kind="run.started")])
    await _detection(store, after_seq=0, event_id="evt_det")
    await store.upsert_events([_event(seq=1, event_id="evt_1", kind="run.finished")])

    chunks = await _collect(
        stream_run_events(
            store,
            "run_1",
            after=None,
            is_disconnected=_never_disconnected,
            poll_interval=0.01,
            late_event_grace=0.05,
        )
    )

    assert sum("evt_det" in chunk for chunk in chunks) == 1
    kinds = [
        k
        for c in chunks
        for k in ("run.started", "detection", "run.finished")
        if k in c
    ]
    assert kinds == ["run.started", "detection", "run.finished"]


async def test_stream_run_events__resume_skips_server_events_already_sent() -> None:
    store = InMemoryTraceStore()
    await store.upsert_events([_event(seq=0, event_id="evt_0", kind="run.started")])
    await _detection(store, after_seq=0, event_id="evt_det")
    await store.upsert_events([_event(seq=1, event_id="evt_1", kind="run.finished")])

    chunks = await _collect(
        stream_run_events(
            store,
            "run_1",
            after=(0, 1),  # resuming just after the detection
            is_disconnected=_never_disconnected,
            late_event_grace=0,
        )
    )

    assert [("evt_det" in c, "run.finished" in c) for c in chunks] == [(False, True)]


@pytest.mark.parametrize(
    ("header", "expected"),
    [
        (None, None),
        ("", None),
        ("7", (7, None)),
        ("7.2", (7, 2)),
        ("garbage", None),
    ],
)
def test_parse_resume_position(header: str | None, expected: object) -> None:
    assert parse_resume_position(header) == expected


async def test_stream_project_events__spans_runs_ordered_by_event_id() -> None:
    store = InMemoryTraceStore()
    await store.upsert_run(_run(run_id="run_a", project_id="proj_a"))
    await store.upsert_run(_run(run_id="run_b", project_id="proj_a"))
    await store.upsert_events(
        [
            _event(run_id="run_a", seq=0, event_id="evt_001"),
            _event(run_id="run_b", seq=0, event_id="evt_002"),
        ]
    )

    chunks = await _collect(
        stream_project_events(
            store,
            "proj_a",
            after=None,
            is_disconnected=_DisconnectAfterN(1),
            poll_interval=0.01,
        )
    )

    assert len(chunks) == 2
    assert re.match(r"id: \d+\n", chunks[0])
    assert "evt_001" in chunks[0]
    assert re.match(r"id: \d+\n", chunks[1])
    assert "evt_002" in chunks[1]


async def test_stream_project_events__tail_skips_the_backlog() -> None:
    """A tail subscriber gets nothing for events that predate it.

    This is what keeps the dashboard's refresh trigger cheap: it only
    needs to know *that* something happened, so replaying the whole
    history first would cost more the longer the deployment has run.
    """
    store = InMemoryTraceStore()
    await store.upsert_run(_run(run_id="run_a", project_id="proj_a"))
    await store.upsert_events(
        [
            _event(run_id="run_a", seq=0, event_id="evt_001"),
            _event(run_id="run_a", seq=1, event_id="evt_002"),
        ]
    )

    chunks = await _collect(
        stream_project_events(
            store,
            "proj_a",
            after=None,
            is_disconnected=_DisconnectAfterN(1),
            tail=True,
            poll_interval=0.01,
        )
    )

    assert chunks == []


async def test_stream_project_events__tail_still_yields_events_that_arrive_after() -> (
    None
):
    store = InMemoryTraceStore()
    await store.upsert_run(_run(run_id="run_a", project_id="proj_a"))
    await store.upsert_events([_event(run_id="run_a", seq=0, event_id="evt_001")])

    stream = stream_project_events(
        store,
        "proj_a",
        after=None,
        is_disconnected=_never_disconnected,
        tail=True,
        poll_interval=0.01,
    )
    # Pull one chunk with the backlog already in place: it must block
    # until the *new* event lands rather than replaying evt_001.
    pull = asyncio.ensure_future(anext(stream))  # type: ignore[arg-type]
    await asyncio.sleep(0.05)
    assert not pull.done()

    await store.upsert_events([_event(run_id="run_a", seq=1, event_id="evt_002")])
    chunk = await asyncio.wait_for(pull, timeout=5.0)

    assert re.match(r"id: \d+\n", chunk)
    assert "evt_002" in chunk
    await stream.aclose()


async def test_stream_project_events__resume_cursor_beats_tail() -> None:
    """Last-Event-ID wins over tail — a reconnecting client must get the
    events it missed, which is the entire point of the resume header."""
    store = InMemoryTraceStore()
    await store.upsert_run(_run(run_id="run_a", project_id="proj_a"))
    await store.upsert_events(
        [
            _event(run_id="run_a", seq=0, event_id="evt_001"),
            _event(run_id="run_a", seq=1, event_id="evt_002"),
        ]
    )

    first = (await store.get_project_events("proj_a"))[0].ingest_seq

    chunks = await _collect(
        stream_project_events(
            store,
            "proj_a",
            after=first,
            is_disconnected=_DisconnectAfterN(1),
            tail=True,
            poll_interval=0.01,
        )
    )

    assert len(chunks) == 1
    assert "evt_002" in chunks[0]
    assert chunks[0].startswith(f"id: {first + 1}\n")


async def test_latest_ingest_seq__is_scoped_to_the_project_and_none_when_empty() -> (
    None
):
    store = InMemoryTraceStore()
    assert await store.latest_ingest_seq(None) is None

    await store.upsert_run(_run(run_id="run_a", project_id="proj_a"))
    await store.upsert_run(_run(run_id="run_b", project_id="proj_b"))
    await store.upsert_events([_event(run_id="run_a", seq=0, event_id="evt_001")])
    await store.upsert_events([_event(run_id="run_b", seq=0, event_id="evt_009")])

    assert await store.latest_ingest_seq("proj_a") == 1
    assert await store.latest_ingest_seq("proj_b") == 2
    assert await store.latest_ingest_seq(None) == 2
    assert await store.latest_ingest_seq("proj_missing") is None


@pytest.fixture
def trace_store() -> InMemoryTraceStore:
    return InMemoryTraceStore()


@pytest.fixture
def client(
    tmp_path: Path,
    trace_store: InMemoryTraceStore,
    monkeypatch: pytest.MonkeyPatch,
) -> Iterator[TestClient]:
    monkeypatch.setattr(live_module, "LATE_EVENT_GRACE_SECONDS", 0.0)
    settings = Settings(
        # Both workers off - see conftest.py and test_api_query.py: a real
        # worker against CI's live Redis blocks TestClient teardown.
        blob_root=str(tmp_path / "blobs"),
        feature_store_worker=False,
        feature_detector_worker=False,
    )
    app = create_app(settings)
    app.dependency_overrides[get_trace_store] = lambda: trace_store
    with TestClient(app) as test_client:
        yield test_client


async def test_live_run_endpoint__streams_sse_and_completes_for_a_finished_run(
    client: TestClient, trace_store: InMemoryTraceStore
) -> None:
    await trace_store.upsert_events(
        [
            _event(seq=0, kind="run.started"),
            _event(seq=1, kind="run.finished"),
        ]
    )

    response = client.get("/v1/live/runs/run_1")

    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    assert response.headers["x-accel-buffering"] == "no"
    # First, so a proxy that waits for a body byte lets the headers through.
    assert response.text.startswith(OPENING_COMMENT)
    assert "id: 0" in response.text
    assert "run.started" in response.text
    assert "id: 1" in response.text
    assert "run.finished" in response.text


async def test_live_run_endpoint__last_event_id_header_resumes(
    client: TestClient, trace_store: InMemoryTraceStore
) -> None:
    await trace_store.upsert_events(
        [
            _event(seq=0, kind="run.started"),
            _event(seq=1, kind="run.finished"),
        ]
    )

    response = client.get("/v1/live/runs/run_1", headers={"Last-Event-ID": "0"})

    assert "run.started" not in response.text
    assert "run.finished" in response.text


async def test_live_firehose_endpoint__says_something_before_any_event(
    trace_store: InMemoryTraceStore,
) -> None:
    """With no events a proxy could hold back the headers, and the dashboard
    showed "offline" on a healthy, quiet server. The endpoint is called
    directly: over TestClient the endless stream would never return."""
    request = Request({"type": "http", "headers": []})

    response = await live_module.live_firehose(request, trace_store, tail=True)
    body = response.body_iterator

    assert await asyncio.wait_for(anext(body), 2) == OPENING_COMMENT  # type: ignore[arg-type]
    assert response.headers["x-accel-buffering"] == "no"
    await body.aclose()  # type: ignore[union-attr]


@pytest.mark.parametrize("stream", [stream_run_events, stream_project_events])
async def test_streams__send_keepalives_only_while_idle(stream: Any) -> None:
    """Proxies close a connection that stays silent too long."""
    store = InMemoryTraceStore()
    await store.upsert_run(_run())
    await store.upsert_events([_event(seq=0, event_id="evt_0")])
    now = 0.0

    async def advance() -> bool:
        nonlocal now
        now += 10.0
        return now > 60.0

    chunks = await _collect(
        stream(
            store,
            "run_1" if stream is stream_run_events else "proj_1",
            after=None,
            is_disconnected=advance,
            poll_interval=0,
            keepalive=15.0,
            clock=lambda: now,
        )
    )

    # The event at t=10, then silence: a comment at t=30 and t=50.
    assert "evt_0" in chunks[0]
    assert chunks[1:] == [KEEPALIVE_COMMENT, KEEPALIVE_COMMENT]


async def test_firehose_resolves_the_project_filter_by_name() -> None:
    """The firehose takes the same ``?project=`` values the query API does.

    Fixing name resolution on /v1/runs and /v1/stats but not here left
    scripts/smoke/phase2.sh subscribing by name and receiving nothing at
    all, while the very same run asserted fine through the query API.
    Hence one shared resolver rather than a rule to remember at each
    call site.

    Asserted through the helper rather than over HTTP: the firehose has
    no terminal condition, so a TestClient request to it never returns.
    """
    store = InMemoryTraceStore()
    await store.ensure_project("proj_hashed", "phase2-smoke")

    assert await resolve_project_id(store, "phase2-smoke") == "proj_hashed"
    assert await resolve_project_id(store, "proj_hashed") == "proj_hashed"
    assert await resolve_project_id(store, None) is None
    # Unknown stays unchanged: it must match nothing, never widen to all.
    assert await resolve_project_id(store, "no-such-project") == "no-such-project"


async def test_stream_project_events__resolves_a_late_appearing_name() -> None:
    """Subscribing by name before the project exists must still work.

    A one-shot resolution at subscribe time looked correct and passed
    every unit test, but scripts/smoke/phase2.sh opens the firehose
    against an empty database and *then* starts the agent: with no name
    to match yet, the filter kept the raw string forever and the
    subscriber received nothing for a project that did start producing
    events seconds later.
    """
    store = InMemoryTraceStore()
    stream = stream_project_events(
        store,
        "phase2-smoke",  # nothing in the store knows this name yet
        after=None,
        is_disconnected=_never_disconnected,
        poll_interval=0.01,
    )
    pull = asyncio.ensure_future(anext(stream))  # type: ignore[arg-type]
    await asyncio.sleep(0.05)
    assert not pull.done()

    # The agent starts: the project and its first event appear together.
    await store.ensure_project("proj_hashed", "phase2-smoke")
    await store.upsert_run(_run(run_id="run_a", project_id="proj_hashed"))
    await store.upsert_events(
        [_event(run_id="run_a", seq=0, event_id="evt_001", kind="run.started")]
    )

    chunk = await asyncio.wait_for(pull, timeout=5.0)

    assert re.match(r"id: \d+\n", chunk)
    assert "evt_001" in chunk
    assert "run.started" in chunk
    await stream.aclose()


async def test_stream_project_events__delivers_events_whose_ids_sort_earlier() -> None:
    """Event ids carry the clock of the machine that minted them. When an
    agent's clock runs ahead of the server's, a detection the server mints
    afterwards gets a *lower* id than events already streamed. Paging by
    event_id skipped it for good -- and with it the critical-incident
    notification. The stream must page by the order events were stored."""
    store = InMemoryTraceStore()
    await store.upsert_run(_run(run_id="run_a", project_id="proj_a"))
    # The agent's clock is ahead: its event id sorts late.
    await store.upsert_events(
        [_event(run_id="run_a", seq=0, event_id="evt_9_agent_clock_ahead")]
    )
    stream = stream_project_events(
        store,
        "proj_a",
        after=None,
        is_disconnected=_never_disconnected,
        poll_interval=0.01,
    )
    assert "evt_9_agent_clock_ahead" in await asyncio.wait_for(anext(stream), 2)

    # Stored afterwards, minted on the server's (earlier) clock.
    await store.upsert_events(
        [_event(run_id="run_a", seq=1, event_id="evt_1_server_clock")]
    )

    assert "evt_1_server_clock" in await asyncio.wait_for(anext(stream), 2)


async def test_stream_project_events__delivers_a_row_that_commits_out_of_order() -> (
    None
):
    """ingest_seq is assigned on insert but visible on commit, so a row can
    appear *below* the cursor. The look-behind window still sends it, once."""
    store = InMemoryTraceStore()
    await store.upsert_run(_run(run_id="run_a", project_id="proj_a"))
    await store.upsert_events(
        [_event(run_id="run_a", seq=0, event_id="evt_first", ingest_seq=10)]
    )
    stream = stream_project_events(
        store,
        "proj_a",
        after=None,
        is_disconnected=_never_disconnected,
        poll_interval=0.01,
    )
    assert "evt_first" in await asyncio.wait_for(anext(stream), 2)

    # Numbered before the row above, but committed after it.
    await store.upsert_events(
        [_event(run_id="run_a", seq=1, event_id="evt_late", ingest_seq=7)]
    )
    late = await asyncio.wait_for(anext(stream), 2)
    assert "evt_late" in late
    # Its SSE id is the cursor, not its own lower number.
    assert late.startswith("id: 10\n")

    await store.upsert_events([_event(run_id="run_a", seq=2, event_id="evt_next")])
    assert "evt_next" in await asyncio.wait_for(anext(stream), 2)


async def test_stream_project_events__resume_does_not_resend_the_window() -> None:
    store = InMemoryTraceStore()
    await store.upsert_run(_run(run_id="run_a", project_id="proj_a"))
    await store.upsert_events(
        [_event(run_id="run_a", seq=i, event_id=f"evt_{i}") for i in range(5)]
    )

    chunks = await _collect(
        stream_project_events(
            store,
            "proj_a",
            after=3,
            is_disconnected=_DisconnectAfterN(2),
            poll_interval=0.01,
        )
    )

    # Numbers start at 1: resuming after 3 (evt_2) delivers evt_3 and evt_4,
    # and nothing from the window at or below the resume point.
    names = ("evt_0", "evt_1", "evt_2", "evt_3", "evt_4")
    delivered = [e for c in chunks for e in names if f'"{e}"' in c]
    assert delivered == ["evt_3", "evt_4"]


@pytest.mark.parametrize(
    ("header", "tail", "expected"),
    [
        (None, False, (None, False)),
        (None, True, (None, True)),
        ("42", False, (42, False)),
        ("42", True, (42, True)),
        # An event_id cursor from before ingest_seq: start at the head
        # instead of replaying all history.
        ("evt_01OLDCURSOR", False, (None, True)),
    ],
)
def test_firehose_resume(header: str | None, tail: bool, expected: object) -> None:
    assert firehose_resume(header, tail=tail) == expected

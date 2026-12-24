"""Saving and reading forks (api/forks.py)."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from trazo_server.api import forks as forks_api
from trazo_server.api.deps import get_trace_store
from trazo_server.app import create_app
from trazo_server.config import Settings
from trazo_server.store.memory_trace_store import InMemoryTraceStore
from trazo_server.store.rows import RunRow

_HEADERS = {"Authorization": "Bearer test-key"}


@pytest.fixture
async def store() -> InMemoryTraceStore:
    store = InMemoryTraceStore()
    await store.upsert_run(
        RunRow(
            run_id="run_1",
            project_id="proj_1",
            framework="langgraph",
            status="ok",
            started_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
            finished_at=None,
            tags={},
            totals={},
        )
    )
    return store


@pytest.fixture
def client(tmp_path: Path, store: InMemoryTraceStore) -> Iterator[TestClient]:
    settings = Settings(
        api_key="test-key",
        blob_root=str(tmp_path / "blobs"),
        feature_store_worker=False,
        feature_detector_worker=False,
    )
    app = create_app(settings)
    app.dependency_overrides[get_trace_store] = lambda: store
    with TestClient(app) as test_client:
        yield test_client


def _report(**overrides: Any) -> dict[str, Any]:
    return {
        "status": "stopped",
        "forked_at": {
            "seq": 5,
            "kind": "tool.call",
            "name": "check_stock",
            "recorded": "in stock",
            "changed_to": None,
            "recorded_error": None,
            "changed_to_error": "TimeoutError: no answer",
        },
        "calls": [
            {
                "kind": "tool.call",
                "name": "refund",
                "source": "blocked",
                "recorded_seq": None,
                "inputs": {"tool_name": "refund", "args": {"n": 1}},
                "result": None,
                "error": None,
            }
        ],
        "dropped": [{"seq": 9, "kind": "tool.call", "name": "buy"}],
        "live_calls": 0,
        "cost_usd": 0.0,
        "stopped": "the tool would run for real",
        "error": None,
        "output": None,
        **overrides,
    }


def test_forks__a_saved_fork_reads_back_whole(client: TestClient) -> None:
    saved = client.post("/v1/runs/run_1/forks", json=_report(), headers=_HEADERS)
    assert saved.status_code == 201
    fork_id = saved.json()["fork_id"]

    fork = client.get(f"/v1/forks/{fork_id}").json()

    assert fork.pop("fork_id") == fork_id
    assert fork.pop("run_id") == "run_1"
    assert fork.pop("created_at")
    assert fork == _report()


def test_forks__lists_every_fork_newest_first_without_calls(
    client: TestClient,
) -> None:
    ids = [
        client.post(
            "/v1/runs/run_1/forks", json=_report(live_calls=n), headers=_HEADERS
        ).json()["fork_id"]
        for n in range(3)
    ]

    listed = client.get("/v1/runs/run_1/forks").json()["forks"]

    assert [fork["fork_id"] for fork in listed] == ids[::-1]
    assert listed[0]["live_calls"] == 2
    assert "calls" not in listed[0]
    assert client.get("/v1/runs/run_2/forks").json() == {"forks": []}


def test_forks__accepts_a_report_from_before_errors_could_be_forked(
    client: TestClient,
) -> None:
    report = _report()
    del report["forked_at"]["recorded_error"]
    del report["forked_at"]["changed_to_error"]
    saved = client.post("/v1/runs/run_1/forks", json=report, headers=_HEADERS)
    fork = client.get(f"/v1/forks/{saved.json()['fork_id']}").json()
    assert fork["forked_at"]["changed_to_error"] is None


def test_forks__saving_needs_the_api_key(client: TestClient) -> None:
    assert client.post("/v1/runs/run_1/forks", json=_report()).status_code == 401


def test_forks__404(client: TestClient) -> None:
    unknown = client.post("/v1/runs/run_2/forks", json=_report(), headers=_HEADERS)
    assert unknown.status_code == 404
    assert client.get("/v1/forks/fork_none").status_code == 404


def test_forks__rejects_an_unknown_status(client: TestClient) -> None:
    response = client.post(
        "/v1/runs/run_1/forks", json=_report(status="odd"), headers=_HEADERS
    )
    assert response.status_code == 422


def test_forks__rejects_an_oversized_report(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(forks_api, "_MAX_REPORT_BYTES", 100)
    response = client.post("/v1/runs/run_1/forks", json=_report(), headers=_HEADERS)
    assert response.status_code == 413

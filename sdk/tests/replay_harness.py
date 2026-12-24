"""Record a run in memory, then replay it, for adapter replay tests."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Callable
from typing import Any

from trazo import replay
from trazo.core.context import SdkConfig, config_scope
from trazo.core.fork import ForkReport
from trazo.core.recorder import Recorder
from trazo.core.replay_bundle import RecordedEvent, ReplayBundle
from trazo.core.runtime import replay_recorder_scope


class MemoryShipper:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def enqueue(self, event: dict[str, Any]) -> None:
        # Through JSON, like the real one: replay only ever sees JSON.
        self.events.append(json.loads(json.dumps(event)))

    def flush_and_stop(self, *, timeout: float = 5.0) -> None:
        pass


def bundle_of(events: list[dict[str, Any]], framework: str) -> ReplayBundle:
    recorded = [RecordedEvent.from_dict(event) for event in events]
    by_kind: dict[str, list[RecordedEvent]] = defaultdict(list)
    for event in recorded:
        by_kind[event.kind].append(event)
    return ReplayBundle(
        run_id="run_1",
        project_id="proj",
        framework=framework,
        status="ok",
        started_at="2026-01-01T00:00:00Z",
        finished_at=None,
        tags={},
        totals={},
        event_count=len(recorded),
        blob_manifest=[],
        events=recorded,
        _events_by_kind=dict(by_kind),
    )


def record(run: Callable[[], Any]) -> tuple[Any, list[dict[str, Any]]]:
    shipper = MemoryShipper()
    config = SdkConfig(project="proj", endpoint="http://unused.test", api_key="")
    with config_scope(config), replay_recorder_scope(Recorder(shipper=shipper)):
        result = run()
    return result, shipper.events


def replayed(
    events: list[dict[str, Any]],
    framework: str,
    run: Callable[[Any], Any],
    *,
    mode: str = "strict",
    **session: Any,
) -> tuple[Any, Any]:
    """(what the run returned, the replay report)."""
    returned: dict[str, Any] = {}

    def entry(entry_input: Any) -> None:
        returned["value"] = run(entry_input)

    replay._reset_entrypoints_for_tests()
    try:
        replay.entrypoint(entry, framework=framework)
        bundle = bundle_of(events, framework)
        report = replay.Session(bundle, mode=mode, **session).run_to()
    finally:
        replay._reset_entrypoints_for_tests()
    return returned["value"], report


def seq_of(events: list[dict[str, Any]], kind: str, nth: int = 0) -> int:
    return int([e["seq"] for e in events if e["kind"] == kind][nth])


def forked(
    events: list[dict[str, Any]],
    framework: str,
    run: Callable[[Any], Any],
    **fork: Any,
) -> ForkReport:
    replay._reset_entrypoints_for_tests()
    try:
        replay.entrypoint(run, framework=framework)
        return replay.Session(bundle_of(events, framework)).fork(**fork)
    finally:
        replay._reset_entrypoints_for_tests()

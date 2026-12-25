"""Background shipper thread (TRZ-P2-03): batches events, POSTs to the
ingest API, spools on failure (SDK.md §2).

Flush triggers, whichever first: 200 events, 1 MB, or 500 ms. A spool
drain is attempted before every new ship, of batches spooled for this
server only. This class embodies both the
"EventBuffer" and "Shipper" boxes from SDK.md §2's diagram — the batching
buffer has no independent behavior worth a separate class, so it lives
here as the queue-draining loop.

Never blocks the host agent thread beyond a bounded ``queue.Queue.put``;
all I/O (HTTP, disk) happens on the background daemon thread.
"""

from __future__ import annotations

import atexit
import json
import queue
import threading
import time
from dataclasses import dataclass
from typing import Any

import httpx
import structlog

from trazo.core.spool import DiskSpool

log = structlog.get_logger(__name__)

FLUSH_MAX_EVENTS = 200
FLUSH_MAX_BYTES = 1_000_000
FLUSH_INTERVAL_SECONDS = 0.5
_POST_TIMEOUT_SECONDS = 10.0

# A single flush cycle can need two full POST attempts against an
# unreachable endpoint — send_spooled() retrying a previously-failed batch,
# then _post() for the new one — each up to _POST_TIMEOUT_SECONDS. Found
# empirically (TRZ-P3-03): a shutdown()/flush_and_stop() timeout shorter
# than this can return via its join() timeout while the daemon Shipper
# thread is still mid-POST, and the process exiting anyway then kills that
# thread — silently dropping whatever batch it was sending. +5s margin for
# scheduling/GIL overhead beyond the two raw POST attempts.
RECOMMENDED_SHUTDOWN_TIMEOUT_SECONDS = 2 * _POST_TIMEOUT_SECONDS + 5.0


@dataclass(frozen=True)
class _StopSignal:
    pass


_STOP = _StopSignal()


class Shipper:
    """Owns the background thread; adapters/Recorder only call ``enqueue``."""

    def __init__(
        self,
        *,
        endpoint: str,
        api_key: str,
        spool: DiskSpool,
        client: httpx.Client | None = None,
        autostart: bool = True,
    ) -> None:
        self._endpoint = endpoint.rstrip("/")
        self._api_key = api_key
        self._spool = spool
        self._client = client or httpx.Client(timeout=_POST_TIMEOUT_SECONDS)
        self._queue: queue.Queue[dict[str, Any] | _StopSignal] = queue.Queue()
        self._thread = threading.Thread(
            target=self._run, name="trazo-shipper", daemon=True
        )
        self._stopped = False
        self._warned_unaddressed = False
        if autostart:
            self.start()

    def start(self) -> None:
        self._thread.start()
        atexit.register(self.flush_and_stop)

    def enqueue(self, event: dict[str, Any]) -> None:
        if self._stopped:
            log.warning("shipper.enqueue_after_stop", kind=event.get("kind"))
            return
        self._queue.put(event)

    def flush_and_stop(
        self, *, timeout: float = RECOMMENDED_SHUTDOWN_TIMEOUT_SECONDS
    ) -> None:
        if self._stopped:
            return
        self._stopped = True
        self._queue.put(_STOP)
        self._thread.join(timeout=timeout)

    def _run(self) -> None:
        buffer: list[dict[str, Any]] = []
        buffer_bytes = 0
        window_start = time.monotonic()

        while True:
            remaining = FLUSH_INTERVAL_SECONDS - (time.monotonic() - window_start)
            stop = False
            try:
                item = self._queue.get(timeout=max(remaining, 0.001))
                if isinstance(item, _StopSignal):
                    stop = True
                else:
                    buffer.append(item)
                    buffer_bytes += len(json.dumps(item, separators=(",", ":")))
            except queue.Empty:
                pass

            time_expired = (time.monotonic() - window_start) >= FLUSH_INTERVAL_SECONDS
            if (
                stop
                or len(buffer) >= FLUSH_MAX_EVENTS
                or buffer_bytes >= FLUSH_MAX_BYTES
                or time_expired
            ):
                if buffer:
                    self._flush(buffer)
                    buffer = []
                    buffer_bytes = 0
                window_start = time.monotonic()

            if stop:
                return

    def _flush(self, events: list[dict[str, Any]]) -> None:
        self._warn_unaddressed()
        self.send_spooled()
        if not self._post(events) and not self._spool.write(
            events, endpoint=self._endpoint
        ):
            log.warning("shipper.dropped_events_spool_full", count=len(events))

    def send_spooled(self, *, any_server: bool = False) -> int:
        """Send the batches spooled for this server, oldest first, stopping
        at the first failure; returns how many went. ``any_server`` also
        sends the ones meant for another server, or with none recorded.

        Called on the shipper thread; only call it directly on a Shipper
        that was never started."""
        batches = (
            self._spool.drain_all()
            if any_server
            else self._spool.drain(endpoint=self._endpoint)
        )
        sent = 0
        for path, spooled_events in batches:
            if not self._post(spooled_events):
                break  # still failing; retry the whole spool next cycle
            self._spool.remove(path)
            sent += 1
        return sent

    def _warn_unaddressed(self) -> None:
        """Say once that batches from 0.4.0 or earlier are being held, so
        upgrading does not strand them silently."""
        if self._warned_unaddressed:
            return
        self._warned_unaddressed = True
        held = self._spool.pending_by_server().get(None, 0)
        if held:
            log.warning(
                "shipper.spool_batches_held",
                count=held,
                reason="no server recorded; `trazo flush --all` sends them",
            )

    def _post(self, events: list[dict[str, Any]]) -> bool:
        try:
            response = self._client.post(
                f"{self._endpoint}/v1/ingest/events",
                json={"events": events},
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
            response.raise_for_status()
            return True
        except httpx.HTTPError as exc:
            log.warning("shipper.post_failed", count=len(events), error=str(exc))
            return False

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

from trazo.core.serialization import to_wire_safe
from trazo.core.spool import DiskSpool

log = structlog.get_logger(__name__)

FLUSH_MAX_EVENTS = 200
FLUSH_MAX_BYTES = 1_000_000
FLUSH_INTERVAL_SECONDS = 0.5
_POST_TIMEOUT_SECONDS = 10.0

# A single flush cycle can need two full POST attempts against an
# unreachable endpoint — send_spooled() retrying a previously-failed batch,
# then _deliver() for the new one — each up to _POST_TIMEOUT_SECONDS. Found
# empirically (TRZ-P3-03): a shutdown()/flush_and_stop() timeout shorter
# than this can return via its join() timeout while the daemon Shipper
# thread is still mid-POST, and the process exiting anyway then kills that
# thread — silently dropping whatever batch it was sending. +5s margin for
# scheduling/GIL overhead beyond the two raw POST attempts.
RECOMMENDED_SHUTDOWN_TIMEOUT_SECONDS = 2 * _POST_TIMEOUT_SECONDS + 5.0


# Answers that blame the batch itself: sending it again cannot succeed. Any
# other failure (no answer, a bad key, a server error) may pass, so it waits.
_PAYLOAD_TOO_LARGE = 413
_REFUSED = frozenset({_PAYLOAD_TOO_LARGE, 422})


def _sendable(event: dict[str, Any]) -> tuple[dict[str, Any], int]:
    """The event in a form JSON can carry, and its size in bytes. A tool that
    returns NaN must not cost the run its recording."""
    try:
        return event, _size(event)
    except (TypeError, ValueError):
        safe: dict[str, Any] = to_wire_safe(event)
        return safe, _size(safe)


def _size(event: dict[str, Any]) -> int:
    encoded = json.dumps(
        event, separators=(",", ":"), ensure_ascii=False, allow_nan=False
    )
    return len(encoded.encode("utf-8"))


def _refused_events(
    response: httpx.Response, events: list[dict[str, Any]]
) -> tuple[list[dict[str, Any]], str]:
    """The events a 2xx answer turned down one by one, and the first reason."""
    try:
        entries = response.json()["rejected"]
        refused = [events[entry["index"]] for entry in entries]
        return refused, str(entries[0]["reason"]) if entries else ""
    except (ValueError, KeyError, IndexError, TypeError):
        return [], ""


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
        self._refused_count = 0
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
                    event, size = _sendable(item)
                    buffer.append(event)
                    buffer_bytes += size
            except queue.Empty:
                pass
            except Exception as exc:  # one event must not end the thread
                log.warning("shipper.dropped_event", error=repr(exc))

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
        try:
            self._warn_unaddressed()
            self.send_spooled()
        except Exception as exc:  # old events must not hold up new ones
            log.warning("shipper.spool_send_failed", error=repr(exc))
        unsent = self._deliver(events)
        if unsent and not self._spool.write(unsent, endpoint=self._endpoint):
            log.warning("shipper.dropped_events_spool_full", count=len(unsent))

    def send_spooled(self, *, any_server: bool = False) -> int:
        """Send the batches spooled for this server, oldest first, stopping
        when the server cannot take them now; returns how many it accepted
        in full. ``any_server`` also sends the ones meant for another server,
        or with none recorded.

        Called on the shipper thread; only call it directly on a Shipper
        that was never started."""
        batches = (
            self._spool.drain_all()
            if any_server
            else self._spool.drain(endpoint=self._endpoint)
        )
        sent = 0
        for path, spooled_events in batches:
            refused_before = self._refused_count
            unsent = self._deliver([_sendable(event)[0] for event in spooled_events])
            if unsent:
                if len(unsent) < len(spooled_events):
                    self._spool.replace(path, unsent)
                break  # still failing; retry the whole spool next cycle
            self._spool.remove(path)
            sent += self._refused_count == refused_before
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

    def _deliver(self, events: list[dict[str, Any]]) -> list[dict[str, Any]]:
        """Send one batch. Returns the events to try again later: none if the
        server took them, or refused them for good (those are set aside)."""
        try:
            response = self._client.post(
                f"{self._endpoint}/v1/ingest/events",
                json={"events": events},
                headers={"Authorization": f"Bearer {self._api_key}"},
            )
        except (httpx.HTTPError, httpx.InvalidURL) as exc:
            log.warning("shipper.post_failed", count=len(events), error=str(exc))
            return events

        if response.is_success:
            refused, reason = _refused_events(response, events)
            self._set_aside(refused, reason)
            return []
        if response.status_code == _PAYLOAD_TOO_LARGE and len(events) > 1:
            middle = len(events) // 2
            unsent = self._deliver(events[:middle])
            # No second attempt at a server that just stopped answering.
            return unsent + (
                events[middle:] if unsent else self._deliver(events[middle:])
            )
        if response.status_code in _REFUSED:
            self._set_aside(events, f"HTTP {response.status_code}")
            return []
        log.warning(
            "shipper.post_failed",
            count=len(events),
            error=f"HTTP {response.status_code}",
        )
        return events

    def _set_aside(self, events: list[dict[str, Any]], reason: str) -> None:
        if not events:
            return
        self._refused_count += len(events)
        kept = self._spool.set_aside(events, endpoint=self._endpoint)
        log.warning(
            "shipper.events_refused",
            count=len(events),
            reason=reason,
            kept_in=str(self._spool.set_aside_dir()) if kept else None,
        )

"""Disk spool for events that failed to ship (TRZ-P2-03): ``.trazo/spool/*.ndjson``.

A spool drain is attempted before every new ship (SDK.md §2); events are
dropped — with a single rate-limited warning, at the Shipper layer — only
once the spool exceeds ``TRAZO_SPOOL_MAX_MB`` (default 256).

Each batch belongs to the server it failed to reach, and only a client of
that server sends it. The server is part of the file name --
``<time_ns>@<percent-encoded URL>.ndjson`` -- so the contents stay plain
events, one per line. A file without one was written by 0.4.0 or earlier:
nothing says where it was meant to go, so it is kept until ``trazo flush
--all`` sends it on purpose.

What can never be delivered goes to ``set-aside/`` instead of being retried
for ever or deleted: events the server refused, and the original of a file
that could not be read to the end. Moving a file back up queues it again.
"""

from __future__ import annotations

import hashlib
import json
import os
import time
from collections import Counter
from collections.abc import Iterable
from pathlib import Path
from typing import Any
from urllib.parse import quote, unquote, urlsplit

import structlog

log = structlog.get_logger(__name__)

# Longest encoded URL to put in a file name; file systems stop at 255.
_MAX_LABEL_LENGTH = 180
_SET_ASIDE = "set-aside"
_DEFAULT_MAX_BYTES = 256 * 1024 * 1024


def max_bytes_from_env() -> int:
    """``TRAZO_SPOOL_MAX_MB`` (default 256) as bytes — the spool-full
    threshold callers building a production ``DiskSpool`` should pass."""
    raw = os.environ.get("TRAZO_SPOOL_MAX_MB")
    return int(float(raw) * 1024 * 1024) if raw else _DEFAULT_MAX_BYTES


def server_of(endpoint: str) -> str:
    """The server an endpoint URL names, without any credentials in it, so
    equivalent spellings match and no password reaches a file name."""
    parts = urlsplit(endpoint.strip())
    host = parts.netloc.rpartition("@")[2].lower()
    return f"{parts.scheme.lower()}://{host}{parts.path.rstrip('/')}"


def _label(endpoint: str) -> str:
    label = quote(server_of(endpoint), safe="")
    if len(label) > _MAX_LABEL_LENGTH:
        return "sha256-" + hashlib.sha256(label.encode()).hexdigest()
    return label


def _label_of(path: Path) -> str | None:
    return path.stem.partition("@")[2] or None


def _write_whole(path: Path, events: list[dict[str, Any]]) -> None:
    """Write under a temporary name and rename, so a process killed halfway
    never leaves a cut-off batch behind."""
    partial = path.with_suffix(".partial")
    try:
        with partial.open("w", encoding="utf-8") as f:
            for event in events:
                f.write(json.dumps(event, separators=(",", ":")) + "\n")
            f.flush()
            os.fsync(f.fileno())
        os.replace(partial, path)
    except OSError:
        partial.unlink(missing_ok=True)
        raise


def _parse(raw: bytes) -> tuple[list[dict[str, Any]], bool]:
    """The events in a spool file, and whether any line was unreadable."""
    events: list[dict[str, Any]] = []
    damaged = False
    for line in raw.splitlines():
        if not line.strip():
            continue
        try:
            event = json.loads(line)
        except ValueError:
            event = None
        if isinstance(event, dict):
            events.append(event)
        else:
            damaged = True
    return events, damaged


class DiskSpool:
    """One spool file per failed batch; oldest-first drain, at-least-once."""

    def __init__(self, root: Path, *, max_bytes: int = _DEFAULT_MAX_BYTES) -> None:
        self._root = root
        self._max_bytes = max_bytes
        self._root.mkdir(parents=True, exist_ok=True)

    def is_full(self) -> bool:
        return self._current_size() >= self._max_bytes

    def write(self, events: list[dict[str, Any]], *, endpoint: str) -> bool:
        """Spool one batch that ``endpoint`` did not take. Returns False
        (dropped: spool full, or the disk refused it) or True."""
        return self._add(self._root, events, endpoint)

    def set_aside(self, events: list[dict[str, Any]], *, endpoint: str) -> bool:
        """Keep events ``endpoint`` refused, where nothing resends them.
        Same return value as ``write``."""
        return self._add(self._root / _SET_ASIDE, events, endpoint)

    def replace(self, path: Path, events: list[dict[str, Any]]) -> None:
        """Shrink a spooled batch to the events still waiting."""
        _write_whole(path, events)

    def _add(self, folder: Path, events: list[dict[str, Any]], endpoint: str) -> bool:
        if not events or self.is_full():
            return False
        stamp = time.time_ns()
        # Windows' clock can return the same value twice in a row.
        while (path := folder / f"{stamp}@{_label(endpoint)}.ndjson").exists():
            stamp += 1
        try:
            folder.mkdir(parents=True, exist_ok=True)
            _write_whole(path, events)
        except OSError as exc:
            log.warning("spool.write_failed", path=str(path), error=str(exc))
            return False
        return True

    def drain(self, *, endpoint: str) -> list[tuple[Path, list[dict[str, Any]]]]:
        """The batches spooled for ``endpoint``, oldest first — does not
        delete them; call ``remove`` per-batch once it's been shipped
        successfully. A damaged file yields the events that can be read."""
        label = _label(endpoint)
        return self._read(p for p in self._batches() if _label_of(p) == label)

    def drain_all(self) -> list[tuple[Path, list[dict[str, Any]]]]:
        """Every spooled batch, whichever server it was meant for."""
        return self._read(self._batches())

    def remove(self, path: Path) -> None:
        path.unlink(missing_ok=True)

    def pending_batch_count(self) -> int:
        return len(self._batches())

    def set_aside_count(self) -> int:
        """Files in ``set-aside/``."""
        return len(self._set_aside_files())

    def set_aside_dir(self) -> Path:
        return self._root / _SET_ASIDE

    def pending_by_server(self) -> dict[str | None, int]:
        """Batches waiting per server; ``None`` is those with no server
        recorded."""
        labels = (_label_of(path) for path in self._batches())
        return dict(Counter(unquote(label) if label else None for label in labels))

    def _batches(self) -> list[Path]:
        return sorted(self._root.glob("*.ndjson"))

    def _set_aside_files(self) -> list[Path]:
        return sorted(self.set_aside_dir().glob("*.ndjson"))

    def _read(self, paths: Iterable[Path]) -> list[tuple[Path, list[dict[str, Any]]]]:
        batches = []
        for path in paths:
            try:
                events, damaged = _parse(path.read_bytes())
                if damaged:
                    self._repair(path, events)
            except OSError as exc:
                # Locked, or another process just sent it: next time.
                log.warning("spool.read_failed", path=str(path), error=str(exc))
                continue
            if events:
                batches.append((path, events))
        return batches

    def _repair(self, path: Path, events: list[dict[str, Any]]) -> None:
        """Keep the damaged original, and queue what could be read of it."""
        kept = self.set_aside_dir() / path.name
        kept.parent.mkdir(parents=True, exist_ok=True)
        os.replace(path, kept)
        if events:
            _write_whole(path, events)
        log.warning("spool.damaged_file", readable=len(events), kept=str(kept))

    def _current_size(self) -> int:
        return sum(p.stat().st_size for p in self._batches() + self._set_aside_files())

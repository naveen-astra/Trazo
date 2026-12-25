"""``trazo flush`` -- send events queued on disk now (SDK.md §2).

The SDK sends a server its own queued events the next time an agent runs.
``--all`` also sends the ones recorded for another server, or by a version
that did not record one: the way to move a queue on after a server's address
changes. It is a separate choice because nothing can undo it.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import TextIO

import httpx

from trazo.core.shipper import Shipper
from trazo.core.spool import DiskSpool, max_bytes_from_env, server_of

_DEFAULT_SPOOL_ROOT = Path(".trazo/spool")


def run_flush(
    *,
    endpoint: str,
    api_key: str | None,
    any_server: bool = False,
    spool_root: Path = _DEFAULT_SPOOL_ROOT,
    out: TextIO = sys.stdout,
    client: httpx.Client | None = None,
) -> int:
    """Send queued batches to ``endpoint``. Exit code 1 if it did not take
    every batch it was offered, whole."""
    spool = DiskSpool(spool_root, max_bytes=max_bytes_from_env())
    server = server_of(endpoint)
    waiting = spool.pending_by_server()
    offered = sum(waiting.values()) if any_server else waiting.get(server, 0)
    held = sum(waiting.values()) - offered

    shipper = Shipper(
        endpoint=endpoint,
        api_key=api_key or "",
        spool=spool,
        client=client,
        autostart=False,
    )
    aside_before = spool.set_aside_count()
    sent = shipper.send_spooled(any_server=any_server)

    print(f"sent {sent} of {offered} queued batch(es) to {server}", file=out)
    if held:
        print(
            f"{held} batch(es) held for other or unrecorded servers; "
            "--all sends them here too",
            file=out,
        )
    aside = spool.set_aside_count() - aside_before
    if aside:
        print(
            f"{aside} file(s) refused or damaged, kept in {spool.set_aside_dir()}",
            file=out,
        )
    return 0 if sent == offered and not aside else 1

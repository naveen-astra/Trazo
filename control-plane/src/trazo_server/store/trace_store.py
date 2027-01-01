"""The TraceStore port: upsert events, maintain the run rollup, read both back.

Postgres (PostgresTraceStore) is the implementation; an in-memory fake
(InMemoryTraceStore) implements the same Protocol for unit tests. The query API
builds keyset pagination on top of ``list_runs``'s ``before`` param and
``get_events``'s ``after_seq`` param — both are stable under concurrent inserts
because they seek from an exact row identity, never an OFFSET.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from typing import Any, Protocol

from trazo_server.store.rows import (
    AppendedEvent,
    DetectionRow,
    EventRow,
    ForkRow,
    PolicyDecisionRow,
    ReplayReportRow,
    RunRow,
)


class TraceStore(Protocol):
    """Persistence port for runs and events."""

    async def list_project_names(self) -> dict[str, str]:
        """Every known ``project_id`` mapped to its human name.

        The envelope carries a name ("research-assistant"); the store keys
        on a hash of it (store_worker._derive_project_id) so replicas agree
        without a lookup. Both are recorded, but only the hash was ever
        exposed — so the dashboard's project filter listed
        ``proj_85c0c89d12f634ecf93d`` instead of the name the SDK was
        configured with, and no caller could resolve one to the other.
        """
        ...

    async def ensure_project(self, project_id: str, name: str) -> None:
        """Insert the project if it doesn't exist yet; a no-op otherwise."""
        ...

    async def upsert_run(self, run: RunRow, *, authoritative: bool = False) -> None:
        """Insert-or-update one run row, keyed by run_id.

        Used both for the initial insert (on ``run.started``) and for
        rollup updates (on ``run.finished`` or a stale-run sweep) — but a
        rollup update only ever applies ``status``, ``finished_at``, and
        ``totals``. ``project_id``, ``framework``, ``started_at``, and
        ``tags`` are otherwise set once at creation and never overwritten,
        so callers doing a rollup-only update may pass placeholder values
        for those fields.

        ``authoritative=True`` says "this call carries the run's real
        creation metadata", and applies those four fields on conflict too.
        Only ``run.started`` should pass it. It exists because a run row
        can legitimately be *created* by a writer that doesn't know that
        metadata: ``run.finished`` arriving first under out-of-order bus
        delivery, or the synchronous policy endpoint recording a
        ``policy.decision`` for a run whose ``run.started`` is still in
        flight through the async ingest path. Without it, whichever
        placeholder happened to win the race would pin ``framework`` to
        "unknown" and ``started_at`` to the wrong timestamp permanently,
        since ``run.started`` would then only ever be a conflicting
        update.
        """
        ...

    async def upsert_events(self, rows: Sequence[EventRow]) -> None:
        """Insert-or-update events, keyed by (run_id, seq) — idempotent:
        re-sending the same batch is a no-op beyond the first write."""
        ...

    async def get_run(self, run_id: str) -> RunRow | None:
        """Fetch one run by id, or None if it doesn't exist."""
        ...

    async def list_runs(
        self,
        *,
        project_id: str | None = None,
        status: str | None = None,
        limit: int = 50,
        before: tuple[datetime, str] | None = None,
    ) -> list[RunRow]:
        """List runs ordered by (started_at DESC, run_id DESC), optionally
        filtered by project and status.

        ``before``, if given, is the ``(started_at, run_id)`` of the last
        row a caller has already seen — only rows strictly after that
        position in the sort order are returned (keyset pagination).
        """
        ...

    async def get_events(
        self,
        run_id: str,
        *,
        kind: str | None = None,
        after_seq: int | None = None,
        after_sub_seq: int | None = None,
        limit: int = 100,
    ) -> list[EventRow]:
        """List one run's events in (seq, sub_seq) order, optionally filtered.

        ``after_seq`` alone means ``seq > after_seq``. With ``after_sub_seq``
        too it is a position: events strictly after ``(after_seq,
        after_sub_seq)``. A cursor that pages through a run must use the
        position form, or it skips server events that share the boundary
        ``seq``.
        """
        ...

    async def get_server_events(self, run_id: str) -> list[EventRow]:
        """Every server-originated event of one run (``sub_seq > 0``), in
        order. Few per run; the live stream re-reads them each poll because
        one can land behind its cursor."""
        ...

    async def get_project_events(
        self,
        project_id: str | None,
        *,
        after_ingest_seq: int | None = None,
        exclude_ingest_seqs: frozenset[int] = frozenset(),
        limit: int = 100,
    ) -> list[EventRow]:
        """Events across every run in a project (all projects when
        ``project_id`` is None), in the order they were stored
        (``ingest_seq``). Backs the live firehose.

        Not ``event_id`` order: an id carries the clock of the machine
        that minted it, so an event can be stored after one whose id sorts
        later, and a cursor on ids would skip it. ``exclude_ingest_seqs``
        lets a caller re-read a window behind its cursor -- numbers are
        assigned on insert but become visible on commit, which can be
        briefly out of order -- without receiving rows it already has.
        """
        ...

    async def latest_ingest_seq(self, project_id: str | None) -> int | None:
        """The highest ``ingest_seq`` stored for a project (or across all
        projects when ``project_id`` is None), or None when there are no
        events yet. The firehose's "start at the head" cursor."""
        ...

    async def append_server_event(
        self,
        *,
        run_id: str,
        project: str,
        after_seq: int | None,
        event_id: str,
        kind: str,
        ts: datetime,
        payload: dict[str, Any],
        idempotency_key: str | None = None,
    ) -> AppendedEvent:
        """Record an event the control plane itself originates
        (``detection.raised``, ``policy.decision``).

        The SDK numbers its own events, in the agent's process, with no
        coordination with the server. So a server event must never take a
        ``seq`` of its own: the SDK may already have used that number for an
        event still in flight, and whichever landed second would overwrite the
        other. Instead the event attaches to the SDK event it follows --
        ``after_seq``, or the latest persisted SDK event when that is None --
        and takes the next free ``sub_seq`` (1, 2, ...) under it. SDK events
        are always ``sub_seq = 0``, so the two can never address the same row.

        Creates a placeholder ``runs`` row if ``run.started`` has not been
        persisted yet (``events.run_id`` is a foreign key); ``run.started``
        reclaims it when it lands (``upsert_run``'s ``authoritative``).

        ``idempotency_key``, when given, makes the call safe to retry: a
        second call with the same key returns the first call's row with
        ``created=False`` instead of writing another.
        """
        ...

    async def insert_detection(self, detection: DetectionRow) -> None:
        """Insert one row into the ``detections`` projection table,
        idempotent on ``detection_id`` (a bus redelivery after a crash
        before ack must not duplicate the row)."""
        ...

    async def list_detections(self, run_id: str) -> list[DetectionRow]:
        """List one run's detections, most recently raised first."""
        ...

    async def list_detectors_fired(self, run_id: str) -> list[str]:
        """The distinct detectors that have fired on a run, sorted. Read before
        every policy decision, so it must not fetch the detections themselves:
        a stuck run raises one per repeat."""
        ...

    async def insert_policy_decision(self, decision: PolicyDecisionRow) -> None:
        """Insert one row into the ``policy_decisions`` projection table,
        idempotent on ``decision_id`` (a bus redelivery after a crash
        before ack must not duplicate the row)."""
        ...

    async def list_policy_decisions(self, run_id: str) -> list[PolicyDecisionRow]:
        """List one run's policy decisions, most recently decided first."""
        ...

    async def list_recent_detections(self, *, limit: int) -> list[DetectionRow]:
        """Most recently raised detections across *all* runs.

        The per-run ``list_detections`` above answers "what went wrong in
        this run"; this answers "what is going wrong right now", which is
        what an operator's incident feed actually asks (the dashboard's
        Overview). Bounded by ``limit`` rather than paginated: a feed
        shows the newest N and nothing else ever scrolls back.
        """
        ...

    async def list_recent_policy_decisions(
        self, *, limit: int
    ) -> list[PolicyDecisionRow]:
        """Most recently decided policy decisions across *all* runs, same
        newest-N-only contract as ``list_recent_detections``."""
        ...

    async def list_recent_events(
        self, *, kind: str | None = None, limit: int
    ) -> list[EventRow]:
        """Most recent events across *all* runs, newest first, optionally
        filtered to one kind.

        The cross-run counterpart to ``get_events``. One method backs
        four read surfaces that are all "recent events, sliced
        differently": the raw trace feed, the diagnostic log
        (``kind='sdk.diagnostic'``), and the tool/agent rollups the API
        derives from ``tool.call`` events — rather than four bespoke
        aggregate queries whose results would then have to agree.
        """
        ...

    async def upsert_replay_report(self, report: ReplayReportRow) -> None:
        """Insert-or-update the stored fidelity report for a run, keyed
        by run_id — a re-verify replaces the previous report rather than
        accumulating history, since only the latest verification against
        the current code is meaningful."""
        ...

    async def get_replay_report(self, run_id: str) -> ReplayReportRow | None:
        """The most recently submitted ``trazo verify`` report for a
        run, or None if it has never been verified."""
        ...

    async def insert_fork(self, fork: ForkRow) -> None:
        """Store one fork of a run."""
        ...

    async def list_forks(self, run_id: str, *, limit: int) -> list[ForkRow]:
        """A run's forks, newest first."""
        ...

    async def get_fork(self, fork_id: str) -> ForkRow | None:
        """One fork, or None if there is none with this id."""
        ...

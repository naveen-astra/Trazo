"""Forks API: POST and GET /v1/runs/{run_id}/forks, GET /v1/forks/{fork_id}.

A fork re-drives the agent's own code, so only the SDK can make one
(``trazo fork``, ``Session.fork()``). It reaches the control plane when the
caller chooses to save it, and is stored next to the run it came from. Unlike
a fidelity report, which a newer one replaces, every fork is kept: each asks
a different question.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from trazo_server.api.deps import get_trace_store, require_api_key, require_viewer
from trazo_server.api.problem_details import ProblemDetailsError
from trazo_server.store.rows import ForkRow
from trazo_server.store.trace_store import TraceStore
from trazo_server.ulid import new_fork_id

router = APIRouter(prefix="/v1")

# A fork carries the prompts and results of every call it made. A long run of
# a chatty agent is some hundreds of KB; this is the same ceiling as ingest.
_MAX_REPORT_BYTES = 5 * 1024 * 1024
_MAX_LISTED = 100


class ForkPoint(BaseModel):
    seq: int
    kind: str
    name: str
    recorded: Any = None
    changed_to: Any = None
    # In place of a value, if that call failed or was made to fail.
    recorded_error: str | None = None
    changed_to_error: str | None = None


class ForkCall(BaseModel):
    kind: str
    name: str
    source: Literal["recorded", "changed", "live", "denied", "blocked"]
    recorded_seq: int | None = None
    inputs: dict[str, Any] = Field(default_factory=dict)
    result: dict[str, Any] | None = None
    error: str | None = None


class DroppedCall(BaseModel):
    seq: int
    kind: str
    name: str


class ForkReport(BaseModel):
    """The SDK's `ForkReport.to_dict()` (`sdk/src/trazo/core/fork.py`)."""

    status: Literal["finished", "stopped", "error"]
    forked_at: ForkPoint
    calls: list[ForkCall]
    dropped: list[DroppedCall]
    live_calls: int
    cost_usd: float
    stopped: str | None = None
    error: str | None = None
    output: Any = None


class ForkCreated(BaseModel):
    fork_id: str


class ForkSummary(BaseModel):
    fork_id: str
    run_id: str
    created_at: str
    status: str
    forked_at: ForkPoint
    live_calls: int
    cost_usd: float


class ForksPage(BaseModel):
    forks: list[ForkSummary]


class ForkOut(ForkReport):
    fork_id: str
    run_id: str
    created_at: str


def _not_found(what: str) -> ProblemDetailsError:
    return ProblemDetailsError(status=404, title="Not Found", detail=f"no {what}")


@router.post(
    "/runs/{run_id}/forks",
    status_code=201,
    response_model=ForkCreated,
    dependencies=[Depends(require_api_key)],
)
async def save_fork(
    run_id: str,
    body: ForkReport,
    store: Annotated[TraceStore, Depends(get_trace_store)],
) -> ForkCreated:
    """Store a fork of this run, for the dashboard's Replay Studio."""
    if len(body.model_dump_json()) > _MAX_REPORT_BYTES:
        raise ProblemDetailsError(
            status=413,
            title="Payload Too Large",
            detail=f"fork report exceeds the {_MAX_REPORT_BYTES}-byte limit",
        )
    if await store.get_run(run_id) is None:
        raise _not_found(f"run {run_id}")
    row = ForkRow(
        fork_id=new_fork_id(),
        run_id=run_id,
        created_at=datetime.now(timezone.utc),
        report=body.model_dump(mode="json"),
    )
    await store.insert_fork(row)
    return ForkCreated(fork_id=row.fork_id)


@router.get(
    "/runs/{run_id}/forks",
    response_model=ForksPage,
    dependencies=[Depends(require_viewer)],
)
async def list_forks(
    run_id: str, store: Annotated[TraceStore, Depends(get_trace_store)]
) -> ForksPage:
    """This run's saved forks, newest first, without their calls."""
    rows = await store.list_forks(run_id, limit=_MAX_LISTED)
    return ForksPage(
        forks=[
            ForkSummary(
                fork_id=row.fork_id,
                run_id=row.run_id,
                created_at=row.created_at.isoformat(),
                status=row.report["status"],
                forked_at=ForkPoint(**row.report["forked_at"]),
                live_calls=row.report["live_calls"],
                cost_usd=row.report["cost_usd"],
            )
            for row in rows
        ]
    )


@router.get(
    "/forks/{fork_id}",
    response_model=ForkOut,
    dependencies=[Depends(require_viewer)],
)
async def get_fork(
    fork_id: str, store: Annotated[TraceStore, Depends(get_trace_store)]
) -> ForkOut:
    """One saved fork, in full."""
    row = await store.get_fork(fork_id)
    if row is None:
        raise _not_found(f"fork {fork_id}")
    return ForkOut(
        **row.report,
        fork_id=row.fork_id,
        run_id=row.run_id,
        created_at=row.created_at.isoformat(),
    )

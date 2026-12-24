"""The command line every demo's ``replay_entrypoint.py`` shares.

    replay_entrypoint.py <run_id> [--mode verify|strict|lenient] [--step N]
        [--endpoint http://localhost:8420] [--json]
    replay_entrypoint.py <run_id> --mode fork
        [--at SEQ (--result VALUE | --error "TYPE: MESSAGE")]
        [--live-tool NAME] [--live-memory] [--save]

``verify`` (the default) is ``trazo verify``: a lenient re-drive that
reports boundary fidelity, state fidelity and every divergence, and
submits the report to the control plane for Replay Studio. ``strict`` and
``lenient`` are ``trazo replay``: strict stops at the first divergence,
which is the mode to reach for when bisecting a regression. ``fork`` is
``trazo fork``: change what one recorded call returned, or make it fail,
and see what the agent does next. Without ``--at`` it lists the calls. After
the change the demo's model functions run again, on the fixtures unless
``TRAZO_DEMO_LIVE=1`` is set.

Before the demo's own modules load, the run's recorded model labels are
adopted (``adopt_recorded_labels``). A traced call's provider and model
are part of its fingerprint and replay never calls the model, so a run
recorded live against, say, Ollama would otherwise replay with fixture
labels and mismatch on every ``llm.call``.
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Callable

from live_llm import (
    FIXTURE_MODEL,
    TRACE_MODEL_ENV,
    TRACE_PROVIDER_ENV,
    configured_model,
)

from trazo import replay
from trazo.cli.replay import (
    add_fork_arguments,
    check_fork_arguments,
    fork_options,
    run_fork,
    run_replay,
    run_verify,
)


def recorded_llm_labels(
    run_id: str, *, endpoint: str, api_key: str | None
) -> tuple[str, str] | None:
    """The provider and model of the run's first ``llm.call``, or ``None``
    for a run that made no model calls. Uses the same cached bundle the
    replay itself then reuses, so this costs one fetch at most. A fetch
    that fails is not reported here: the replay that follows fails the same
    way and reports it properly."""
    try:
        session = replay.load(
            run_id, mode="lenient", endpoint=endpoint, api_key=api_key
        )
    except Exception:
        return None
    for event in session.bundle.events_by_kind("llm.call"):
        provider, model = event.payload.get("provider"), event.payload.get("model")
        if isinstance(provider, str) and isinstance(model, str):
            return provider, model
    return None


def adopt_recorded_labels(
    run_id: str, *, endpoint: str, api_key: str | None
) -> tuple[str, str] | None:
    """Label this process's traced calls the way the recorded run's were.
    Labels already set in the environment win, so they can still be
    forced by hand."""
    if os.environ.get(TRACE_PROVIDER_ENV) and os.environ.get(TRACE_MODEL_ENV):
        return None
    labels = recorded_llm_labels(run_id, endpoint=endpoint, api_key=api_key)
    if labels is not None:
        os.environ[TRACE_PROVIDER_ENV], os.environ[TRACE_MODEL_ENV] = labels
    return labels


def misnamed_model() -> tuple[str, str] | None:
    """(the model this process's calls are labelled with, the one that will
    answer them), or ``None`` if they agree. Only a fork makes calls, so only
    there does a borrowed label name a model that never spoke."""
    label = os.environ.get(TRACE_MODEL_ENV, FIXTURE_MODEL)
    live = os.environ.get("TRAZO_DEMO_LIVE") == "1"
    answering = configured_model() if live else FIXTURE_MODEL
    return None if label == answering else (label, answering)


def main(*, description: str | None, register: Callable[[], None]) -> int:
    """Parse the shared arguments, adopt the run's labels, then call
    ``register`` -- which imports the demo and registers its
    ``@replay.entrypoint`` -- and re-drive the run."""
    parser = argparse.ArgumentParser(
        description=description, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("run_id")
    parser.add_argument(
        "--mode",
        choices=("verify", "strict", "lenient", "fork"),
        default="verify",
        help="verify: fidelity report (default); strict: stop at the first "
        "divergence; lenient: record divergences and carry on; fork: change "
        "one recorded result and carry on from there",
    )
    parser.add_argument(
        "--step",
        type=int,
        default=None,
        help="strict/lenient only: re-drive up to this step index",
    )
    parser.add_argument(
        "--endpoint", default=os.environ.get("TRAZO_ENDPOINT", "http://localhost:8420")
    )
    parser.add_argument("--json", action="store_true", dest="as_json")
    add_fork_arguments(parser)
    args = parser.parse_args()
    if args.step is not None and args.mode not in ("strict", "lenient"):
        parser.error("--step needs --mode strict or --mode lenient")
    check_fork_arguments(parser, args)
    if args.at is not None and args.mode != "fork":
        parser.error("--at needs --mode fork")

    api_key = os.environ.get("TRAZO_API_KEY")
    adopt_recorded_labels(args.run_id, endpoint=args.endpoint, api_key=api_key)
    register()

    if args.mode == "verify":
        return run_verify(
            args.run_id, endpoint=args.endpoint, api_key=api_key, as_json=args.as_json
        )
    if args.mode == "fork":
        misnamed = misnamed_model() if args.at is not None else None
        if misnamed is not None:
            label, answering = misnamed
            problem = (
                f"this run was recorded with {label}, but {answering} would answer "
                f"the fork's new model calls and they would be labelled {label}. For "
                f"real answers set TRAZO_DEMO_LIVE=1 and TRAZO_DEMO_LLM_MODEL={label}"
            )
            if args.save:
                parser.error(f"not saving a mislabelled fork: {problem}")
            print(f"note: {problem}", file=sys.stderr)
        return run_fork(
            args.run_id,
            endpoint=args.endpoint,
            api_key=api_key,
            as_json=args.as_json,
            **fork_options(args),
        )
    return run_replay(
        args.run_id,
        mode=args.mode,
        step=args.step,
        endpoint=args.endpoint,
        api_key=api_key,
        as_json=args.as_json,
    )

"""``trazo`` CLI entry point (TRZ-P2-08, replay/verify added TRZ-P4-06):
argparse dispatcher for ``tail``, ``doctor``, ``flush``, ``replay``,
``verify`` and ``fork``.
Registered as the ``trazo`` console script (pyproject.toml
``[project.scripts]``).
"""

from __future__ import annotations

import argparse
import os
import sys
from collections.abc import Sequence

from trazo.cli.doctor import run_doctor
from trazo.cli.flush import run_flush
from trazo.cli.replay import (
    add_fork_arguments,
    check_fork_arguments,
    fork_options,
    run_fork,
    run_replay,
    run_verify,
)
from trazo.cli.tail import tail_run

_DEFAULT_ENDPOINT = "http://localhost:8420"


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="trazo", description="Trazo SDK command-line tool"
    )
    parser.add_argument(
        "--endpoint",
        default=os.environ.get("TRAZO_ENDPOINT", _DEFAULT_ENDPOINT),
        help=f"control plane base URL (default {_DEFAULT_ENDPOINT})",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    tail_parser = subparsers.add_parser("tail", help="stream one run's events live")
    tail_parser.add_argument("run_id")

    subparsers.add_parser(
        "doctor", help="check connectivity, spool status, version skew"
    )

    flush_parser = subparsers.add_parser(
        "flush", help="send events queued on disk for this server now"
    )
    flush_parser.add_argument(
        "--all",
        action="store_true",
        dest="any_server",
        help="also send events queued for other or unrecorded servers",
    )

    replay_parser = subparsers.add_parser(
        "replay", help="re-drive a recorded run under a registered entrypoint"
    )
    replay_parser.add_argument("run_id")
    replay_parser.add_argument("--step", type=int, default=None)
    replay_parser.add_argument(
        "--mode", choices=["strict", "lenient"], default="strict"
    )
    replay_parser.add_argument("--json", action="store_true", dest="as_json")

    verify_parser = subparsers.add_parser(
        "verify", help="fidelity report: boundary, state, overhead"
    )
    verify_parser.add_argument("run_id")
    verify_parser.add_argument("--json", action="store_true", dest="as_json")
    verify_parser.add_argument(
        "--no-submit",
        action="store_false",
        dest="submit",
        default=True,
        help="don't persist the report to the control plane (local-only check)",
    )

    fork_parser = subparsers.add_parser(
        "fork", help="change one recorded result and see what the agent does next"
    )
    fork_parser.add_argument("run_id")
    add_fork_arguments(fork_parser)
    fork_parser.add_argument("--json", action="store_true", dest="as_json")

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)

    if args.command == "tail":
        try:
            return tail_run(
                args.run_id,
                endpoint=args.endpoint,
                api_key=os.environ.get("TRAZO_API_KEY"),
            )
        except KeyboardInterrupt:
            return 130

    if args.command == "flush":
        return run_flush(
            endpoint=args.endpoint,
            api_key=os.environ.get("TRAZO_API_KEY"),
            any_server=args.any_server,
        )

    if args.command == "replay":
        return run_replay(
            args.run_id,
            mode=args.mode,
            step=args.step,
            endpoint=args.endpoint,
            api_key=os.environ.get("TRAZO_API_KEY"),
            as_json=args.as_json,
        )

    if args.command == "verify":
        return run_verify(
            args.run_id,
            endpoint=args.endpoint,
            api_key=os.environ.get("TRAZO_API_KEY"),
            as_json=args.as_json,
            submit=args.submit,
        )

    if args.command == "fork":
        check_fork_arguments(parser, args)
        return run_fork(
            args.run_id,
            endpoint=args.endpoint,
            api_key=os.environ.get("TRAZO_API_KEY"),
            as_json=args.as_json,
            **fork_options(args),
        )

    return run_doctor(endpoint=args.endpoint)


if __name__ == "__main__":
    sys.exit(main())

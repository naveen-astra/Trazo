#!/usr/bin/env python3
"""Detection and replay measured on an agent a real model drives.

    ollama pull qwen2.5:3b
    uv run --project sdk --extra langgraph python benchmark/live/run_live.py
    uv run --project sdk --extra langgraph --extra crewai \\
        python benchmark/live/run_live.py --framework crewai
    uv run --project sdk --extra langgraph \\
        python benchmark/live/run_live.py --world parts

The scripted corpus (``benchmark/corpus``) holds a handful of distinct runs,
and the detectors' thresholds were chosen on it. Here every tool call is the
model's own choice, and the thresholds are used as they ship.

What a detector should have caught is decided without looking at the
detectors: see ``LiveResult.stuck``. Every recorded run is then replayed with a
model and tools that fail if they are really called.

Recordings go to ``_runs/`` (not committed), one file per run. A run already
there is not made again, so an interrupted benchmark carries on.
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
import time
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_HERE = Path(__file__).resolve().parent
_BENCHMARK = _HERE.parent
for _path in (_HERE, _BENCHMARK, _BENCHMARK / "detection", _BENCHMARK / "fidelity"):
    sys.path.insert(0, str(_path))

from adapter import TrazoDetectorAdapter  # noqa: E402
from langchain_core.messages import HumanMessage  # noqa: E402
from langchain_core.tools import BaseTool, StructuredTool  # noqa: E402
from live_agent import (  # noqa: E402
    CONDITIONS,
    MAX_REPLY_TOKENS,
    MAX_TURNS,
    WORKING,
    OllamaChat,
    build_agent,
    build_tools,
    gave_answer,
)
from live_parts import PARTS  # noqa: E402
from live_wiki import WIKI  # noqa: E402
from live_world import World, is_right  # noqa: E402
from runner import bundle_event_to_event, run_shape  # noqa: E402
from spool_to_bundle import build_bundle_ndjson  # noqa: E402

from trazo import replay  # noqa: E402
from trazo.core.context import SdkConfig, config_scope  # noqa: E402
from trazo.core.recorder import Recorder  # noqa: E402
from trazo.core.replay_bundle import ReplayBundle  # noqa: E402
from trazo.core.runtime import replay_recorder_scope  # noqa: E402
from trazo.integrations.langgraph import instrument  # noqa: E402

WORLDS = {"wiki": WIKI, "parts": PARTS}
FRAMEWORKS = {"langgraph": "LangGraph", "crewai": "CrewAI"}
# In a world where no lookup can help, this many of them is being stuck.
_FUTILE_LOOKUPS = 5
_RECURSION_LIMIT = 200


class _MemoryShipper:
    def __init__(self) -> None:
        self.events: list[dict[str, Any]] = []

    def enqueue(self, event: dict[str, Any]) -> None:
        self.events.append(json.loads(json.dumps(event)))

    def flush_and_stop(self, *, timeout: float = 5.0) -> None:
        pass


class RealCallError(AssertionError):
    """A replay called a tool for real."""


# Nothing answers here, so a replay that calls the model fails.
_NOWHERE = "http://127.0.0.1:1"


def _run_agent(
    framework: str,
    model: dict[str, Any],
    tools: list[BaseTool],
    condition: str,
    question: str,
    tags: dict[str, Any] | None = None,
    world: World = WIKI,
) -> tuple[bool, str]:
    """Runs the instrumented agent: whether it answered, and its last words."""
    if framework == "crewai":
        # Imported late: CrewAI is a separate extra, and slow to import.
        from live_crew import OllamaCrewLLM, run_crew

        llm = OllamaCrewLLM(**model)
        return True, run_crew(llm, tools, condition, question, tags)
    agent = build_agent(OllamaChat(**model), tools, condition, world)
    messages = instrument(agent, tags=tags).invoke(
        {"messages": [HumanMessage(question)]},
        config={"recursion_limit": _RECURSION_LIMIT},
    )["messages"]
    return gave_answer(messages, condition, world), str(messages[-1].content)


def _no_tools(world: World) -> list[BaseTool]:
    def refuse(**_kwargs: Any) -> str:
        raise RealCallError("a tool was called during a replay")

    return [
        StructuredTool(
            name=t.name,
            description=t.description,
            args_schema=t.args_schema,
            func=refuse,
        )
        for t in build_tools("clean", world)
    ]


def record_run(
    model: dict[str, Any],
    task_index: int,
    condition: str,
    framework: str = "langgraph",
    world: World = WIKI,
) -> bytes:
    """One run of the agent, as the replay bundle a control plane would serve,
    with its outcome in the manifest's tags."""
    task = world.tasks[task_index]
    shipper = _MemoryShipper()
    config = SdkConfig(
        project=world.project, endpoint="http://unused.invalid", api_key=""
    )
    with config_scope(config), replay_recorder_scope(Recorder(shipper=shipper)):
        answered, said = _run_agent(
            framework,
            model,
            build_tools(condition, world),
            condition,
            task.question,
            tags={"condition": condition, "task": task_index},
            world=world,
        )
    if framework == "crewai":
        # Out of turns, CrewAI asks once more, without tools. That is no answer.
        turns = sum(event["kind"] == "llm.call" for event in shipper.events)
        answered = turns <= MAX_TURNS
    bundle = build_bundle_ndjson(shipper.events, run_id=shipper.events[0]["run_id"])
    manifest, *events = bundle.decode("utf-8").splitlines()
    outcome = {
        "condition": condition,
        "task": task_index,
        "answered": answered,
        "right": answered and is_right(task, said),
    }
    head = {**json.loads(manifest), "tags": outcome}
    return ("\n".join([json.dumps(head), *events]) + "\n").encode("utf-8")


@dataclass(frozen=True)
class LiveResult:
    run_id: str
    condition: str
    task: int
    answered: bool
    right: bool
    lookups: int
    detectors: tuple[str, ...]
    shape: tuple[object, ...]
    boundary_fidelity: float
    state_fidelity: float
    divergences: int
    # Replay time over recording time.
    overhead: float

    @property
    def stuck(self) -> bool:
        """Never answered, or kept looking things up where that could not
        help. Judged from what was broken and how long the agent went on, not
        from whether calls or results repeat, which is what detectors see."""
        if not self.answered:
            return True
        return self.condition not in WORKING and self.lookups >= _FUTILE_LOOKUPS


def score_run(data: bytes) -> LiveResult:
    lines = [json.loads(line) for line in data.decode("utf-8").splitlines()]
    manifest, raw_events = lines[0], lines[1:]
    events = [
        event
        for raw in raw_events
        if (event := bundle_event_to_event(manifest, raw)) is not None
    ]
    if len(events) != len(raw_events):
        raise ValueError(f"{manifest['run_id']}: an event does not fit the schema")
    fired = {d.detector for d in TrazoDetectorAdapter().detect(events)}

    outcome = manifest["tags"]
    [world] = [w for w in WORLDS.values() if w.project == manifest["project_id"]]
    calls = [raw["payload"] for raw in raw_events if raw["kind"] == "llm.call"]
    framework = manifest["framework"]

    def again(_entry_input: Any) -> Any:
        return _run_agent(
            framework,
            {"model": calls[0]["model"], "base_url": _NOWHERE},
            _no_tools(world),
            outcome["condition"],
            world.tasks[outcome["task"]].question,
            world=world,
        )

    replay.entrypoint(again, framework=framework)
    session = replay.Session(ReplayBundle.parse_ndjson(data), mode="lenient")
    started = time.perf_counter()
    report = session.run_to()
    replay_ms = (time.perf_counter() - started) * 1000

    return LiveResult(
        run_id=manifest["run_id"],
        condition=outcome["condition"],
        task=outcome["task"],
        answered=outcome["answered"],
        right=outcome["right"],
        lookups=sum(
            raw["kind"] == "tool.call" and raw["payload"]["tool_name"] in world.lookups
            for raw in raw_events
        ),
        detectors=tuple(sorted(fired)),
        shape=run_shape(world.project, events),
        boundary_fidelity=report.fidelity,
        state_fidelity=report.state_fidelity,
        divergences=len(report.divergences),
        overhead=replay_ms / float(manifest["totals"]["duration_ms"]),
    )


def interval(hits: int, total: int) -> str:
    """``hits/total`` with its 95% Wilson interval, which stays honest for
    small samples and for 0% and 100%."""
    if total == 0:
        return "no such runs"
    z = 1.96
    p = hits / total
    middle = (p + z * z / (2 * total)) / (1 + z * z / total)
    spread = z * math.sqrt(p * (1 - p) / total + z * z / (4 * total * total))
    spread /= 1 + z * z / total
    low, high = max(0.0, middle - spread), min(1.0, middle + spread)
    return f"{hits}/{total} = {p:.0%} ({low:.0%} to {high:.0%})"


def render_report(
    results: list[LiveResult],
    *,
    model: str,
    framework: str = "langgraph",
    world: World = WIKI,
) -> str:
    def flagged(rows: list[LiveResult], without: str = "") -> int:
        return sum(bool(set(r.detectors) - {without}) for r in rows)

    stuck = [r for r in results if r.stuck]
    fine = [r for r in results if not r.stuck]
    clean_fine = [r for r in fine if r.condition in WORKING]
    exact = [
        r
        for r in results
        if r.boundary_fidelity == r.state_fidelity == 1.0 and r.divergences == 0
    ]
    alarms = flagged(results)
    name = FRAMEWORKS[framework]
    extras = "--extra langgraph"
    options = f"--model {model}"
    if framework == "crewai":
        extras += " --extra crewai"
        options = f"--framework crewai {options}"
    if world is not WIKI:
        options = f"--world parts {options}"
    fairness = "Detector thresholds are the shipped defaults, and none was changed "
    fairness += "after seeing these runs."
    if world.designed_here:
        fairness += (
            f" **`{'`, `'.join(world.designed_here)}` was designed on these runs**, so "
            "what it adds here is not a fair test of it."
        )
    lines = [
        f"# Detection and replay on a real model ({model}, {name})",
        "",
        f"Regenerate with `uv run --project sdk {extras} python "
        f"benchmark/live/run_live.py {options}`. A model samples, so new "
        "recordings give somewhat different numbers.",
        "",
        f"{len(results)} runs of {world.about} in {name}, "
        f"{len({r.shape for r in results})} of them distinct in behaviour. The "
        f"model chooses every tool call. {fairness}",
        "",
        f"A run is **stuck** if a question took {MAX_TURNS} model turns without an "
        "accepted answer, "
        f"or made {_FUTILE_LOOKUPS} or more lookups in a world where no lookup could "
        "help. That is decided without the detectors, and was fixed after an "
        "eight-run trial that is not counted here. One reply is cut off at "
        f"{MAX_REPLY_TOKENS} tokens. Ranges are 95% Wilson intervals.",
        "",
        "## Detection",
        "",
        "| Question | Result |",
        "|---|---|",
        f"| Stuck runs flagged (recall) | {interval(flagged(stuck), len(stuck))} |",
        "| Stuck runs flagged without `stall` | "
        f"{interval(flagged(stuck, 'stall'), len(stuck))} |",
        "| Flagged runs that were stuck (precision) | "
        f"{interval(flagged(stuck), alarms)} |",
        "| Runs with working lookups that were not stuck, flagged (false alarms) | "
        f"{interval(flagged(clean_fine), len(clean_fine))} |",
        "",
        "| Condition | Runs | Right answers | Stuck | Stuck and flagged "
        "| Not stuck but flagged | Fired |",
        "|---|---|---|---|---|---|---|",
    ]
    for condition in CONDITIONS:
        rows = [r for r in results if r.condition == condition]
        if not rows:
            continue
        rows_stuck = [r for r in rows if r.stuck]
        fired = Counter(d for r in rows for d in r.detectors)
        names = ", ".join(f"{d} {n}" for d, n in sorted(fired.items())) or "none"
        lines.append(
            f"| {condition} | {len(rows)} | {sum(r.right for r in rows)} | "
            f"{len(rows_stuck)} | {flagged(rows_stuck)} | "
            f"{flagged(rows) - flagged(rows_stuck)} | {names} |"
        )
    ran = {r.condition for r in results}
    untested: list[str] = []
    lines += ["", *(f"- `{c}`: {CONDITIONS[c]}." for c in CONDITIONS if c in ran)]
    for condition in CONDITIONS:
        rows = [r for r in results if r.condition == condition]
        if condition in WORKING or not rows or any(r.stuck for r in rows):
            continue
        usual = statistics.median(r.lookups for r in rows)
        untested.append(
            f"- No run got stuck under `{condition}`: the model gave up after "
            f"{usual:g} lookup(s) (median). Recall above says nothing about it."
        )
    never_fired = sorted(
        {"loop", "stall", "thrash"} - {d for r in results for d in r.detectors}
    )
    if never_fired:
        untested.append(
            f"- `{'`, `'.join(never_fired)}` never fired, on any run, so nothing here "
            "shows that it works."
        )
    mean_boundary = statistics.fmean(r.boundary_fidelity for r in results)
    mean_state = statistics.fmean(r.state_fidelity for r in results)
    lines += [
        "",
        "## Replay",
        "",
        "Each run was replayed with a model and tools that fail if really called.",
        "",
        "| Question | Result |",
        "|---|---|",
        f"| Replayed exactly | {interval(len(exact), len(results))} |",
        f"| Mean boundary fidelity | {mean_boundary:.2%} |",
        f"| Mean state fidelity | {mean_state:.2%} |",
        "| Median replay time / recorded time | "
        f"{statistics.median(r.overhead for r in results):.3f} |",
        "",
        "## What this does not show",
        "",
        *untested,
        "- One small model, one agent and one framework. Another model gets stuck "
        "in other ways.",
        "- The faults were chosen by the project's author, who knew how the "
        "detectors work.",
        "- Budget runaway is not provoked here: it depends on prices, not on what "
        "the model decides. Goal drift has its own report.",
    ]
    return "\n".join(lines) + "\n"


def record_missing(
    model: dict[str, Any], runs_dir: Path, *, tasks: int, framework: str, world: World
) -> None:
    runs_dir.mkdir(parents=True, exist_ok=True)
    for c, condition in enumerate(CONDITIONS):
        if condition not in world.conditions:
            continue
        if framework == "crewai" and condition.startswith("must_cite"):
            continue  # CrewAI decides when an answer is accepted.
        for index in range(tasks):
            path = runs_dir / f"{condition}-{index:02d}.ndjson"
            if path.exists():
                continue
            started = time.perf_counter()
            seed = 1_000_000 + 100_000 * c + 1_000 * index
            data = record_run(
                {**model, "seed": seed}, index, condition, framework, world
            )
            path.write_bytes(data)
            took = time.perf_counter() - started
            print(f"recorded {path.name} in {took:.1f} s", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--framework", choices=FRAMEWORKS, default="langgraph")
    parser.add_argument("--world", choices=WORLDS, default="wiki")
    parser.add_argument("--model", default="qwen2.5:3b")
    parser.add_argument("--base-url", default="http://localhost:11434")
    parser.add_argument("--tasks", type=int, default=24)
    parser.add_argument(
        "--score-only", action="store_true", help="score what is already recorded"
    )
    parser.add_argument("--runs-dir", type=Path)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args(argv)
    world = WORLDS[args.world]
    if args.framework == "crewai" and world is not WIKI:
        parser.error("the CrewAI crew is written for the wiki only")
    slug = args.model.replace(":", "-").replace("/", "-")
    if args.framework != "langgraph":
        slug = f"{args.framework}-{slug}"
    if world is not WIKI:
        slug = f"{args.world}-{slug}"
    runs_dir = args.runs_dir or _HERE / "_runs" / slug
    out = args.out or _HERE / f"results-{slug}.md"

    if not args.score_only:
        record_missing(
            {"model": args.model, "base_url": args.base_url},
            runs_dir,
            tasks=args.tasks,
            framework=args.framework,
            world=world,
        )
    results = [score_run(path.read_bytes()) for path in sorted(runs_dir.glob("*"))]
    if not results:
        parser.error(f"nothing recorded in {runs_dir}")
    report = render_report(
        results, model=args.model, framework=args.framework, world=world
    )
    out.write_text(report, encoding="utf-8")
    print(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())

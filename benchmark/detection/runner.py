#!/usr/bin/env python3
"""Offline detector scorer (TRZ-P5-05, AI_DEBUGGER.md §3): feeds the
labeled failure corpus (TRZ-P5-02, ``benchmark/corpus/failure_index.json``)
through the *same* detector code the live ``DetectorWorker`` runs online,
scoring against the chaos harness's ground truth
(``tags.injected_failure = {class, start_call_index}``).

    uv run --project sdk python benchmark/detection/runner.py \\
        [--index-path benchmark/corpus/failure_index.json] \\
        [--cache-dir benchmark/corpus/_runs/.trazo/cache] \\
        [--out benchmark/detection/results.md]

Runs under either project's venv (only needs ``trazo_server``'s own
deps, pydantic + stdlib, both of which ``sdk``'s env already carries) —
``uv run --project sdk`` matches how CI invokes every ``benchmark/``
test (``uv run --project sdk pytest benchmark/ -q``, ci.yml), so this
matches that rather than needing its own dedicated CI step.

One command regenerates RESEARCH.md's RQ2 table. No bus, no worker: each
run's cached replay bundle (built by ``generate_failure_corpus.py``, the
same ``spool_to_bundle.py`` trick ``benchmark/fidelity`` uses) is replayed
in-process through a fresh ``RunWindow`` + ``LoopDetector``/
``BudgetDetector``/``ThrashDetector`` — exactly the objects
``DetectorWorker._handle_event`` dispatches to online, so tuning a
threshold here and PR'ing the new default is the whole workflow
(AI_DEBUGGER.md §3: "same code online and offline is the point").

Drift has no rule detector (AI_DEBUGGER.md §5's stretch classifier,
TRZ-P5-07) so it is reported as corpus size only, plus a spurious-fire
note — it is never scored against a rule detector that was never meant
to catch it.
"""

from __future__ import annotations

import argparse
import json
import statistics
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[2]
_CONTROL_PLANE_SRC = _REPO_ROOT / "control-plane" / "src"
sys.path.insert(0, str(_CONTROL_PLANE_SRC))
sys.path.insert(0, str(_REPO_ROOT / "benchmark"))

from adapter import (  # noqa: E402
    DetectionAdapter,
    RandomFlaggerAdapter,
    TrazoDetectorAdapter,
)
from pydantic import ValidationError  # noqa: E402

from trazo_server.events import Event, EventAdapter  # noqa: E402

_DEFAULT_INDEX_PATH = _REPO_ROOT / "benchmark" / "corpus" / "failure_index.json"
_DEFAULT_CACHE_DIR = _REPO_ROOT / "benchmark" / "corpus" / "_runs" / ".trazo" / "cache"
_DEFAULT_OUT_PATH = _REPO_ROOT / "benchmark" / "detection" / "results.md"

# Ground truth class -> the boundary kind that class's chaos injector
# corrupts (demos/*/chaos_run.py's own docstrings), used to translate a
# 0-based ``start_call_index`` into the onset event's seq for latency.
_CLASS_BOUNDARY_KIND: dict[str, str] = {
    "loop": "tool.call",
    "budget": "llm.call",
    "thrash": "tool.call",
}
_RULE_DETECTOR_CLASSES = ("loop", "budget", "thrash")


@dataclass(frozen=True)
class CorpusEntry:
    run_id: str
    project: str
    framework: str
    label: str


@dataclass(frozen=True)
class RunResult:
    entry: CorpusEntry
    onset_seq: int | None
    first_fire_seq: dict[str, int]
    any_detector_fired: bool
    # What the run did, ignoring ids and timing: see run_shape().
    shape: tuple[object, ...] = ()


def run_shape(project: str, events: list[Event]) -> tuple[object, ...]:
    """The run's behaviour as a detector can tell it apart: which boundary
    calls it made, in order, with each distinct call and each distinct
    result numbered by first appearance. Two runs of one shape are the same
    test case run twice."""
    calls: dict[str | None, int] = {}
    results: dict[str, int] = {}
    shape: list[object] = [project]
    for event in sorted(events, key=lambda e: e.seq):
        if event.fingerprint is None:
            continue
        call = calls.setdefault(event.fingerprint, len(calls))
        payload = event.payload.model_dump(mode="json")
        outcome = [payload.get(k) for k in ("result", "response", "cost_usd")]
        key = json.dumps(outcome, sort_keys=True)
        shape.append((event.kind, call, results.setdefault(key, len(results))))
    return tuple(shape)


def load_entries(index_path: Path) -> list[CorpusEntry]:
    raw = json.loads(index_path.read_text(encoding="utf-8"))
    return [
        CorpusEntry(
            run_id=item["run_id"],
            project=item["project"],
            framework=item["framework"],
            label=item["label"],
        )
        for item in raw
    ]


def load_bundle(cache_path: Path) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    lines = [
        line
        for line in cache_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
    manifest = json.loads(lines[0])
    events = [json.loads(line) for line in lines[1:]]
    return manifest, events


def bundle_event_to_event(
    manifest: dict[str, Any], raw: dict[str, Any]
) -> Event | None:
    """Reconstruct a typed ``Event`` from one replay-bundle event line —
    the bundle format drops ``schema``/``project`` (only the manifest
    carries those), so they're stitched back on here."""
    envelope = {**raw, "schema": "trazo.v1", "project": manifest["project_id"]}
    try:
        return EventAdapter.validate_python(envelope)
    except ValidationError:
        return None


def onset_seq(events: list[Event], kind: str, call_index: int) -> int | None:
    """The seq of the ``call_index``-th (0-based) event of ``kind``, in
    seq order — the point the chaos injector's ground truth says the
    fault started being observable in the stream."""
    matching = sorted((e for e in events if e.kind == kind), key=lambda e: e.seq)
    if call_index >= len(matching):
        return None
    return matching[call_index].seq


def score_run(
    entry: CorpusEntry, events: list[Event], adapter: DetectionAdapter
) -> RunResult:
    seq_by_event_id = {e.event_id: e.seq for e in events}
    first_fire: dict[str, int] = {}
    for detection in adapter.detect(events):
        if detection.detector in first_fire:
            continue
        # The adapter interface (benchmark/adapter.py) hands back
        # Detections, not the seq each fired at -- every shipped
        # detector's evidence includes the triggering event itself last,
        # so this recovers the fire point without the interface needing
        # an extra online-only field.
        fire_seq = max(
            seq_by_event_id[eid]
            for eid in detection.evidence_event_ids
            if eid in seq_by_event_id
        )
        first_fire[detection.detector] = fire_seq

    start_call_index = None
    if entry.label in _RULE_DETECTOR_CLASSES:
        tags = manifest_tags(events)
        start_call_index = tags.get("start_call_index") if tags else None

    onset = None
    if entry.label in _CLASS_BOUNDARY_KIND and start_call_index is not None:
        onset = onset_seq(events, _CLASS_BOUNDARY_KIND[entry.label], start_call_index)

    return RunResult(
        entry=entry,
        onset_seq=onset,
        first_fire_seq=first_fire,
        any_detector_fired=bool(first_fire),
        shape=run_shape(entry.project, events),
    )


def manifest_tags(events: list[Event]) -> dict[str, Any] | None:
    started = next((e for e in events if e.kind == "run.started"), None)
    if started is None:
        return None
    tags = started.payload.tags  # type: ignore[union-attr]
    injected: dict[str, Any] | None = tags.get("injected_failure")
    return injected


@dataclass(frozen=True)
class ClassMetrics:
    label: str
    corpus_size: int
    true_positives: int
    false_negatives: int
    false_positives: int
    precision: float | None
    recall: float | None
    fpr_on_clean: float | None
    median_latency_events: float | None
    distinct_shapes: int = 0


def compute_class_metrics(label: str, results: list[RunResult]) -> ClassMetrics:
    labeled = [r for r in results if r.entry.label == label]
    not_labeled = [r for r in results if r.entry.label != label]
    clean = [r for r in results if r.entry.label == "clean"]

    tp = sum(1 for r in labeled if label in r.first_fire_seq)
    fn = len(labeled) - tp
    fp = sum(1 for r in not_labeled if label in r.first_fire_seq)

    recall = tp / len(labeled) if labeled else None
    precision = tp / (tp + fp) if (tp + fp) > 0 else None
    fpr_on_clean = (
        sum(1 for r in clean if label in r.first_fire_seq) / len(clean)
        if clean
        else None
    )

    latencies = [
        r.first_fire_seq[label] - r.onset_seq
        for r in labeled
        if label in r.first_fire_seq and r.onset_seq is not None
    ]
    median_latency = float(statistics.median(latencies)) if latencies else None

    return ClassMetrics(
        label=label,
        corpus_size=len(labeled),
        true_positives=tp,
        false_negatives=fn,
        false_positives=fp,
        precision=precision,
        recall=recall,
        fpr_on_clean=fpr_on_clean,
        median_latency_events=median_latency,
        distinct_shapes=len({r.shape for r in labeled}),
    )


@dataclass(frozen=True)
class OverallMetrics:
    """Binary "is this run faulty at all" quality -- the level the RQ3
    baseline is actually comparable at: RandomFlaggerAdapter has no
    concept of loop/budget/thrash classes, only "did I flag anything in
    this run", so per-class ClassMetrics isn't a fair comparison point.
    """

    name: str
    corpus_size: int
    true_positives: int
    false_negatives: int
    false_positives: int
    precision: float | None
    recall: float | None
    fpr_on_clean: float | None


def compute_overall_metrics(name: str, results: list[RunResult]) -> OverallMetrics:
    faulty = [r for r in results if r.entry.label != "clean"]
    clean = [r for r in results if r.entry.label == "clean"]

    tp = sum(1 for r in faulty if r.any_detector_fired)
    fn = len(faulty) - tp
    fp = sum(1 for r in clean if r.any_detector_fired)

    recall = tp / len(faulty) if faulty else None
    precision = tp / (tp + fp) if (tp + fp) > 0 else None
    fpr_on_clean = fp / len(clean) if clean else None

    return OverallMetrics(
        name=name,
        corpus_size=len(faulty),
        true_positives=tp,
        false_negatives=fn,
        false_positives=fp,
        precision=precision,
        recall=recall,
        fpr_on_clean=fpr_on_clean,
    )


def score_corpus(
    entries: list[CorpusEntry], cache_dir: Path, adapter: DetectionAdapter
) -> tuple[list[RunResult], int]:
    """Score every corpus entry with a cached bundle on disk through
    ``adapter``; returns the results plus how many entries were skipped
    for lacking one (regenerate via generate_failure_corpus.py)."""
    results: list[RunResult] = []
    skipped = 0
    for entry in entries:
        cache_path = cache_dir / f"{entry.run_id}.ndjson"
        if not cache_path.exists():
            skipped += 1
            continue
        manifest, raw_events = load_bundle(cache_path)
        events = [
            e
            for raw in raw_events
            if (e := bundle_event_to_event(manifest, raw)) is not None
        ]
        results.append(score_run(entry, events, adapter))
    return results, skipped


def _fmt(value: float | None, *, pct: bool = False) -> str:
    if value is None:
        return "n/a"
    return f"{value:.0%}" if pct else f"{value:.1f}"


def render_report(
    class_metrics: list[ClassMetrics],
    *,
    drift_corpus_size: int,
    clean_corpus_size: int,
    overall_metrics: list[OverallMetrics] | None = None,
) -> str:
    lines = [
        "# RQ2 — Detector precision/recall (TRZ-P5-05)",
        "",
        "Regenerate with `uv run --project sdk python benchmark/detection/runner.py`.",
        "",
        "| Class | Corpus | Distinct behaviours | TP | FN | FP | Precision "
        "| Recall | FPR (clean) | Median latency (events) |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for m in class_metrics:
        lines.append(
            f"| {m.label} | {m.corpus_size} | {m.distinct_shapes} | "
            f"{m.true_positives} | "
            f"{m.false_negatives} | {m.false_positives} | "
            f"{_fmt(m.precision, pct=True)} | {_fmt(m.recall, pct=True)} | "
            f"{_fmt(m.fpr_on_clean, pct=True)} | "
            f"{_fmt(m.median_latency_events)} |"
        )
    lines.append("")
    lines.append(
        f"Clean corpus: {clean_corpus_size} runs. Drift corpus: "
        f"{drift_corpus_size} runs — no rule detector targets drift "
        "(AI_DEBUGGER.md §5's stretch classifier, TRZ-P5-07); reported "
        "as corpus size only."
    )
    lines.append("")
    lines.append(
        "**Read these as a regression check, not an accuracy estimate.** The "
        "demo agents are scripted, so repeated runs of one fault are "
        "identical: the *distinct behaviours* column is the real sample size. "
        "The detectors' thresholds were also chosen on this same corpus, with "
        "no held-out set. How they do on agents they were not tuned on has "
        "not been measured."
    )

    if overall_metrics:
        lines.append("")
        lines.append("## RQ3 — Baseline comparison (flag-any-fault)")
        lines.append("")
        lines.append(
            "RandomFlaggerAdapter has no notion of loop/budget/thrash "
            'classes -- only "did this tool flag anything in this run" '
            "-- so it's compared against Trazo's own detectors at that "
            "same binary level, not per-class, to anchor the scale "
            "(RESEARCH.md RQ3)."
        )
        lines.append("")
        lines.append(
            "| Adapter | Corpus (faulty) | TP | FN | FP | Precision | "
            "Recall | FPR (clean) |"
        )
        lines.append("|---|---|---|---|---|---|---|---|")
        for om in overall_metrics:
            lines.append(
                f"| {om.name} | {om.corpus_size} | {om.true_positives} | "
                f"{om.false_negatives} | {om.false_positives} | "
                f"{_fmt(om.precision, pct=True)} | {_fmt(om.recall, pct=True)} | "
                f"{_fmt(om.fpr_on_clean, pct=True)} |"
            )

    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--index-path", type=Path, default=_DEFAULT_INDEX_PATH)
    parser.add_argument("--cache-dir", type=Path, default=_DEFAULT_CACHE_DIR)
    parser.add_argument("--out", type=Path, default=_DEFAULT_OUT_PATH)
    args = parser.parse_args(argv)

    entries = load_entries(args.index_path)

    results, skipped = score_corpus(entries, args.cache_dir, TrazoDetectorAdapter())
    baseline_results, _ = score_corpus(entries, args.cache_dir, RandomFlaggerAdapter())

    class_metrics = [compute_class_metrics(c, results) for c in _RULE_DETECTOR_CLASSES]
    drift_size = sum(1 for r in results if r.entry.label == "drift")
    clean_size = sum(1 for r in results if r.entry.label == "clean")
    overall_metrics = [
        compute_overall_metrics("trazo (loop+budget+thrash)", results),
        compute_overall_metrics("random_flagger (baseline)", baseline_results),
    ]

    report = render_report(
        class_metrics,
        drift_corpus_size=drift_size,
        clean_corpus_size=clean_size,
        overall_metrics=overall_metrics,
    )
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(report, encoding="utf-8")
    print(report)
    if skipped:
        print(
            f"runner: skipped {skipped} corpus entries with no cached bundle "
            f"on disk (re-run generate_failure_corpus.py to regenerate)",
            file=sys.stderr,
        )
    return 0


if __name__ == "__main__":
    sys.exit(main())

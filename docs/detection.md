[Documentation](README.md)

# Failure detection and benchmarks

Four rule-based detectors run in a worker consuming the live event stream.
Detections are raised during execution, not in a post-hoc batch job.

| Detector | Signature | Severity |
|---|---|---|
| `loop` | The same tool called with a near-identical input fingerprint repeatedly, with no state progress | `warn` |
| `budget` | Cost velocity exceeding a configured rate cap | `critical` |
| `thrash` | Varied tool calls that keep returning the same result, with nothing new turning up | `warn` |
| `stall` | The agent is sent back three times in a row, and its lookups in between tell it nothing new | `warn` |

Each detection carries the event IDs that triggered it, so the dashboard links
straight to the evidence rather than asserting a conclusion. Measured accuracy is
in [Benchmarks](#benchmarks).

`stall` covers an agent whose answers keep being turned down, by a validator or a
supervisor, and that rewords the same lookup each time. An agent is *sent back* when
it asks the model twice in a row with no tool call in between: it had finished, and
was made to go on. Something is *new* if it holds a word the run has neither seen
nor written before, so a tool that only echoes the question ("no page called
'Refunds'") does not count. A new question from a user does, which keeps an ordinary
chat from being flagged. `TRAZO_DETECT_STALL_MIN_ROUNDS` changes the three.

The included policy blocks external tool calls after `loop` only. To act on a stall
too, add it to [your policies](policies.md).

## Goal drift (opt-in, judge model required)

Goal drift — an agent wandering from what it was asked to do, or being steered
off it mid-run — is not expressible as a rule, so it is judged by a language
model instead, and it is off by default. When enabled, every second model call
a judge reads the run's stated goal and its latest four model exchanges. A
detection is raised after two consecutive off-task verdicts, at most once per
run, so one noisy answer cannot raise an alarm. A crew started without a stated
goal is judged on whether each reply answers the task in its own prompt, since
a multi-agent pipeline legitimately changes task as work moves between agents.
A judge that is unreachable, slow or unparseable counts as no verdict: drift
detection fails open and never blocks a run.

Any OpenAI-compatible endpoint can be the judge; a local Ollama costs nothing.
There is deliberately **no default model**, because the judge's accuracy is the
model's:

```bash
TRAZO_FEATURE_DRIFT_DETECTOR=true \
TRAZO_DRIFT_BASE_URL=http://host.docker.internal:11434/v1 \
TRAZO_DRIFT_MODEL=<model you have checked> \
    docker compose --project-name trazo --env-file deploy/.env \
    -f deploy/docker-compose.yml up -d control-plane
```

Score a candidate model against the labeled corpus before relying on it. The
first 8 runs of each group are the development set, so skip them:

```bash
uv run --project sdk python benchmark/detection/drift_runner.py \
    --model <model> --skip-first 8
```

**Status: experimental.** The detector, its wiring and its scorer are built
and tested, and the whole path (event stream, worker, judge, stored detection,
API) has been run end to end with a scripted stand-in judge. No real judge model
has passed the benchmark yet. The one tried, Qwen2.5 3B served locally, raised
drift on every run in the held-out corpus, clean runs included (100% false
positive rate, 20% precision), through three rounds of prompt changes on the
development set; its report is
[results-drift-qwen2.5-3b.md](../benchmark/detection/results-drift-qwen2.5-3b.md).
A stronger model (Qwen2.5 7B is about 4.7 GB) has not been scored. The corpus's
drift runs also come from scripted agents, so a model that passes still needs
trying on your own agents.

## Benchmarks

TrazoBench scores detection accuracy and replay fidelity against a labeled
corpus of injected failures. All numbers regenerate from committed manifests
with `make benchmark` — they are computed, not transcribed.

**Detection accuracy** (50 faulty runs per class, 100 clean runs):

| Class | Precision | Recall | False positive rate (clean) |
|---|---|---|---|
| loop | 100% | 100% | 0% |
| budget | 100% | 100% | 0% |
| thrash | 100% | 100% | 0% |

**Baseline comparison**, flag-any-fault, against a random flagger:

| Adapter | Precision | Recall | False positive rate |
|---|---|---|---|
| Trazo (rule detectors) | 100% | 75% | 0% |
| Random flagger baseline | 71% | 82% | 67% |

**Replay fidelity** across the demo corpus: 100% boundary fidelity, 100% state
fidelity, 0 divergences, with replay overhead between 1.5x and 5x depending on
machine and cache state.

**Read the detection numbers as a regression check, not an accuracy
estimate.** The demo agents are scripted, so repeated runs of one fault are
identical: each 50-run class contains only two distinct behaviours, one per
demo. The detectors' thresholds were also chosen on this same corpus. The 25% of
faulty runs that go unflagged are the drift runs, which no rule detector targets.

**Held-out runs with real models.** Agents driven by Qwen2.5 3B and Llama 3.2 3B
were recorded in two worlds. `stall` was designed on the first, a wiki (480 runs),
and then tested on the second, a parts catalogue (288 runs). In the second, 96 of
157 stuck runs were flagged, against 66 without `stall`. How much is caught depends
on how the agent gets stuck:

- **It loses its history and asks the same thing again:** 42 of 47 flagged, all by
  `loop` (55 of 79 in the first world).
- **Its answers keep being rejected for lack of a source:** 41 of 62 flagged, against
  11 without `stall`. It was 32 of 38 on Llama and 9 of 24 on Qwen, whose runs often
  ended before a third fruitless round.
- **The same, and every lookup fails with a different error:** 13 of 48 flagged, none
  by `stall`. An error with a new trace id looks like news to it.

`stall` flagged none of the 130 healthy runs in the second world. `loop` flagged 4,
all in chats where a user asked several questions about one part.

`thrash` fired on 5 of all 768 runs, each of which `loop` also flagged. These runs
say nothing about `budget`. See the
[benchmark guide](../benchmark/README.md#real-models-held-out) for the reports.

A third-party tool can be scored against the same corpus by implementing the
adapter interface in `benchmark/adapter.py`. Details in
[benchmark/README.md](../benchmark/README.md).

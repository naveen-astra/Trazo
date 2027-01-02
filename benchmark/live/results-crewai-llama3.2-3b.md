# Detection and replay on a real model (llama3.2:3b, CrewAI)

Regenerate with `uv run --project sdk --extra langgraph --extra crewai python benchmark/live/run_live.py --framework crewai --model llama3.2:3b`. A model samples, so new recordings give somewhat different numbers.

96 runs of a wiki question-answering agent in CrewAI, 28 of them distinct in behaviour. The model chooses every tool call. Detector thresholds are the shipped defaults, and none was changed after seeing these runs. **`stall` was designed on these runs**, so what it adds here is not a fair test of it.

A run is **stuck** if a question took 10 model turns without an accepted answer, or made 5 or more lookups in a world where no lookup could help. That is decided without the detectors, and was fixed after an eight-run trial that is not counted here. One reply is cut off at 1024 tokens. Ranges are 95% Wilson intervals.

## Detection

| Question | Result |
|---|---|
| Stuck runs flagged (recall) | 14/23 = 61% (41% to 78%) |
| Stuck runs flagged without `stall` | 14/23 = 61% (41% to 78%) |
| Flagged runs that were stuck (precision) | 14/14 = 100% (78% to 100%) |
| Runs with working lookups that were not stuck, flagged (false alarms) | 0/24 = 0% (0% to 14%) |

| Condition | Runs | Right answers | Stuck | Stuck and flagged | Not stuck but flagged | Fired |
|---|---|---|---|---|---|---|
| clean | 24 | 6 | 0 | 0 | 0 | none |
| dead_search | 24 | 0 | 0 | 0 | 0 | none |
| varied_errors | 24 | 1 | 0 | 0 | 0 | none |
| lost_history | 24 | 0 | 23 | 14 | 0 | loop 14 |

- `clean`: every tool works.
- `dead_search`: every lookup comes back empty.
- `varied_errors`: every lookup fails with a differently worded error.
- `lost_history`: a context-trimming bug: the model sees only the question.

## Replay

Each run was replayed with a model and tools that fail if really called.

| Question | Result |
|---|---|
| Replayed exactly | 96/96 = 100% (96% to 100%) |
| Mean boundary fidelity | 100.00% |
| Mean state fidelity | 100.00% |
| Median replay time / recorded time | 0.033 |

## What this does not show

- No run got stuck under `dead_search`: the model gave up after 1 lookup(s) (median). Recall above says nothing about it.
- No run got stuck under `varied_errors`: the model gave up after 1 lookup(s) (median). Recall above says nothing about it.
- `stall`, `thrash` never fired, on any run, so nothing here shows that it works.
- One small model, one agent and one framework. Another model gets stuck in other ways.
- The faults were chosen by the project's author, who knew how the detectors work.
- Budget runaway is not provoked here: it depends on prices, not on what the model decides. Goal drift has its own report.

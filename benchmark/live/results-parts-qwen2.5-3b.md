# Detection and replay on a real model (qwen2.5:3b, LangGraph)

Regenerate with `uv run --project sdk --extra langgraph python benchmark/live/run_live.py --world parts --model qwen2.5:3b`. A model samples, so new recordings give somewhat different numbers.

144 runs of a bicycle workshop's parts-catalogue agent in LangGraph, 60 of them distinct in behaviour. The model chooses every tool call. Detector thresholds are the shipped defaults, and none was changed after seeing these runs.

A run is **stuck** if a question took 10 model turns without an accepted answer, or made 5 or more lookups in a world where no lookup could help. That is decided without the detectors, and was fixed after an eight-run trial that is not counted here. One reply is cut off at 1024 tokens. Ranges are 95% Wilson intervals.

## Detection

| Question | Result |
|---|---|
| Stuck runs flagged (recall) | 33/71 = 46% (35% to 58%) |
| Stuck runs flagged without `stall` | 24/71 = 34% (24% to 45%) |
| Flagged runs that were stuck (precision) | 33/34 = 97% (85% to 99%) |
| Runs with working lookups that were not stuck, flagged (false alarms) | 1/72 = 1% (0% to 7%) |

| Condition | Runs | Right answers | Stuck | Stuck and flagged | Not stuck but flagged | Fired |
|---|---|---|---|---|---|---|
| clean | 24 | 9 | 0 | 0 | 0 | none |
| lost_history | 24 | 0 | 23 | 22 | 0 | loop 22 |
| must_cite | 24 | 17 | 0 | 0 | 0 | none |
| must_cite_dead_search | 24 | 0 | 24 | 9 | 0 | stall 9 |
| must_cite_varied_errors | 24 | 0 | 24 | 2 | 0 | loop 2 |
| follow_ups | 24 | 11 | 0 | 0 | 1 | loop 1 |

- `clean`: every tool works.
- `lost_history`: a context-trimming bug: the model sees only the question.
- `must_cite`: every tool works, and an answer is sent back until the agent has opened a page or record.
- `must_cite_dead_search`: as `must_cite`, but every lookup comes back empty.
- `must_cite_varied_errors`: as `must_cite`, but every lookup fails with an error that is different each time.
- `follow_ups`: every tool works, and the user asks four more questions about the same part.

## Replay

Each run was replayed with a model and tools that fail if really called.

| Question | Result |
|---|---|
| Replayed exactly | 144/144 = 100% (97% to 100%) |
| Mean boundary fidelity | 100.00% |
| Mean state fidelity | 100.00% |
| Median replay time / recorded time | 0.002 |

## What this does not show

- `thrash` never fired, on any run, so nothing here shows that it works.
- One small model, one agent and one framework. Another model gets stuck in other ways.
- The faults were chosen by the project's author, who knew how the detectors work.
- Budget runaway is not provoked here: it depends on prices, not on what the model decides. Goal drift has its own report.

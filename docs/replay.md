[Documentation](README.md)

# Replay and forking

## Replay under non-determinism

This is the part of the system most likely to be quietly faked, so it is worth
being precise about what replay means here.

Model completions are sampled. Even at temperature zero, providers rotate weights
and deprecate versions without notice, and any tool call touching the outside
world can return something different five minutes later. Re-running the same
agent code against the same input will not, in general, reproduce the same trace.
A tool that simply runs it again is not replaying anything; it is producing a
second, uncorrelated run.

Temporal solved the adjacent problem for workflow code by recording every
non-deterministic operation's result in workflow history and satisfying each one
from that history on replay. The workflow code runs again; the outside world does
not.

Trazo applies the same idea to agent execution. Every model completion, tool
call, memory read, and external side effect during an instrumented run is
captured as a checkpointed trace event. Replay re-drives the agent's control flow
and, at each point where the original run made a non-deterministic call,
substitutes the recorded value instead of issuing a live one. You step through
exactly what the agent saw and decided at step *N* of a specific historical run.

**What this provides:** faithful, inspectable reconstruction of a specific
failure, with per-step divergence detection when replayed state does not match
what was recorded.

**What this does not provide:** prediction of what the agent would do on a fresh
run with fresh sampling. That is an evaluation problem, not a debugging one, and
is explicitly out of scope.

Replay requires an entrypoint registered in the same process, so the engine knows
which function to re-invoke for a given run — see
[Replaying and verifying a run](#replaying-and-verifying-a-run).

## Replaying and verifying a run

Inspect a recorded run without re-executing anything:

```python
from trazo import replay

session = replay.load("run_01M2TAPDR...", mode="strict")

for step in session.steps():
    print(step.index, step.name, step.state_before)
    # step.boundary_events holds the recorded model/tool/memory calls
    # from the original run, not freshly generated ones
```

`session.steps()` reads from the replay bundle and needs nothing else. To
actually *re-drive* the agent and measure fidelity, the engine must know which
function to re-invoke, so the run's entrypoint has to be registered in the same
process:

```python
from trazo import replay
from trazo.integrations.langgraph import instrument


@replay.entrypoint(framework="langgraph")
def run_agent(entry_input):
    return instrument(build_my_graph()).invoke(entry_input)
```

`framework=` scopes the entrypoint to bundles of that framework, so several can
coexist in one process. A bare `@replay.entrypoint` registers a default used for
any framework.

Each demo ships a small wrapper that does exactly this. With it registered,
verification reports boundary fidelity, state fidelity, and divergences:

```bash
TRAZO_API_KEY=dev-change-me uv run --project sdk --extra langgraph --extra demos \
    python demos/research-assistant/replay_entrypoint.py run_01M2TAPDR...
```

```
run run_01M2TAPDR1BV8E0MP4Z8N9JRCW (langgraph), mode=lenient (verify)
  boundary fidelity: 100.00%
  state fidelity:    100.00%
  matched: 21  reordered: 0  divergences: 0
  replay overhead:   1.51x
```

With `TRAZO_API_KEY` set, the report is persisted to the control plane and
appears in the dashboard's Replay Studio for that run.

The wrapper also re-drives like `trazo replay`: `--mode strict` stops at the
first divergence, `--mode lenient` records divergences and carries on, and
`--step N` reports only what the recording reached by the end of step `N`.
A run recorded live replays without extra settings, because the wrapper
reads the run's model labels from the recording first.

A bare `trazo verify <run_id>` will fail with `NoEntrypointRegisteredError`
unless an entrypoint was registered earlier in the same process. This is a
consequence of the design, not a bug: the engine cannot guess which callable
produced an arbitrary run.

**Modes.** `strict` fails on the first divergence; `lenient` records every
divergence and continues, which is what you want when diagnosing an unknown
failure.

## Forking a run

A fork asks "what would the agent have done if this call had returned something
else?". It replays a recorded run up to one call, returns your result there
instead of the recorded one, and lets the agent carry on. It can also make that
call fail, or start at a call that failed and let it succeed.

```python
session = replay.load("run_01M2TAPDR...")

for event in session.forkable():
    print(event.seq, event.kind, session.recorded_value(event))

fork = session.fork(at=5, result="No results found.", live_tools=["web_search"])

fork.status  # finished, stopped or error
fork.output  # what the entrypoint returned
fork.live_calls  # what was really called
fork.dropped  # what the recorded run did and this one did not

session.save_fork(fork)  # optional: show it in Replay Studio

session.fork(at=5, error=TimeoutError("no answer"))  # what if it had failed?
```

It needs a registered entrypoint, like any replay. The demo wrappers do the same
from the command line; without `--at` they list the calls:

```bash
uv run --project sdk --extra langgraph --extra demos \
    python demos/research-assistant/replay_entrypoint.py run_01M2TAPDR... \
    --mode fork --at 5 --result "No results found." --live-memory
```

To make the call fail instead, replace `--result` with
`--error "TimeoutError: no answer"`. A memory read cannot be made to fail.

After the changed call:

- **A call whose inputs did not change gets its recorded answer.** Differences
  between the two runs then come from your change, not from a model sampling
  differently the second time.
- **Any other model call is real**, and costs what it costs. `max_live_calls`
  (default 50) bounds a run that goes round in circles.
- **Any other tool or memory call stops the fork**, unless you allowed it with
  `live_tools` or `live_memory`. `fork.stopped` then says what the agent was about
  to do, which is often the answer you were after. Policies still apply to a tool
  that runs for real.

A fork is one possible continuation, not a prediction of what the agent usually
does. It exists only in the returned report unless you save it, with
`save_fork()` or `--save`. A saved fork is listed under its run in the
dashboard's Replay Studio, with the changed result, what the agent did next and
what it no longer did. The keys redacted from recordings are redacted from it
too. If the run no longer matches its recording *before* the changed
call, `fork()` raises `ReplayDivergence`, because the comparison would mean
nothing.

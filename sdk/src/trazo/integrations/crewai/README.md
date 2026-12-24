# trazo.integrations.crewai (TRZ-P3-01)

`instrument(crew)` wraps a CrewAI `Crew` so its run/step lifecycle and
LLM/tool/memory/delegation boundaries are captured through `Recorder`.
Install with the `crewai` extra: `pip install trazo[crewai]`. Verified
across the full pinned range in `pyproject.toml` (`>=1.15,<2`), min
(`1.15.0`) and max (`1.15.8`) both tested nightly (TRZ-P3-06).

## How it hooks (why, not just what)

Everything is derived from CrewAI's own event bus (`crewai.events`,
`crewai_event_bus`) — no monkeypatching, no text-parsing of console
output. Unlike LangChain's callback system, this bus is a process-wide
singleton with explicit `on`/`off` registration and every event already
carries `task_id`/`task_name`/`agent_id`/`agent_role` directly, so unlike
the LangGraph adapter there's no `parent_run_id`-walking needed to find
the enclosing step — a dict keyed by `task_id` is enough.

- **Step boundaries** (`step.started`/`step.finished`): `TaskStartedEvent`
  / `TaskCompletedEvent`/`TaskFailedEvent`. `state_before`/`state_after`
  snapshot the task's `context` string and its `TaskOutput`, respectively
  — CrewAI has no LangGraph-style explicit channel state to hash instead.
- **LLM boundaries** (`llm.call`): `LLMCallStartedEvent`/
  `LLMCallCompletedEvent`, paired via the `call_id` field they share.
- **Tool boundaries** (`tool.call`): `ToolUsageStartedEvent`/
  `ToolUsageFinishedEvent`. These carry no shared correlation id; CrewAI's
  agent executor runs one tool call at a time per task (true for both the
  native-function-calling and classic ReAct-text-parsing paths, which are
  both synchronous), so a FIFO queue keyed by `task_id` pairs them
  correctly.
- **Delegation** (`agent.message`): delegation and "ask a coworker" are
  *not* separate CrewAI event types — they're implemented as tools
  (`crewai.tools.agent_tools.DelegateWorkTool`/`AskQuestionTool`). Their
  tool name arrives **sanitized** (`crewai.utilities.string_utils
  .sanitize_tool_name`, e.g. `"Delegate work to coworker"` →
  `"delegate_work_to_coworker"` — verified empirically, not the display
  name), so this adapter matches against the sanitized form computed from
  the same function, not a hardcoded guess.
- **Memory boundaries** (`memory.read`/`memory.write`):
  `MemoryQuery*Event`/`MemorySave*Event`.
- **Fingerprints and state hashes** go through the shared
  `trazo.core.fingerprint`/`trazo.core.serialization` — never
  reimplemented here (the latter was hoisted out of the LangGraph adapter
  in this same task, since none of it was LangGraph-specific).

## The event-ordering hazard (the reason this adapter buffers-then-replays)

`crewai_event_bus.emit()` is fire-and-forget: it submits the event to a
10-worker `ThreadPoolExecutor` and returns immediately without waiting,
and CrewAI's own emitters (e.g. `BaseLLM._handle_tool_execution`) never
wait on the returned `Future` either. With more than one worker, handler
**execution** order does not reliably match emission order — this was
caught by a genuinely flaky boundary-coverage test (the first `llm.call`
of a run occasionally landed *after* its own `tool.call`), not by
inspection. The only field that reliably reflects true emission order is
`event.emission_sequence`, assigned synchronously on the emitting thread
before the event is ever handed to the pool.

So `listener.CrewEventCapture` doesn't process events as they arrive:
every registered handler just appends its event to a lock-protected
buffer. `InstrumentedCrew.kickoff()` calls, in order: the crew's real
`kickoff()`; `crewai_event_bus.flush()` (CrewAI's own documented "block
until all pending handlers complete" mechanism); `capture.unregister()`;
`capture.process()`, which sorts the buffer by `emission_sequence` and
replays it through the real per-kind handling in one single-threaded
pass. Only after that is `run.finished`'s totals computed and emitted.
Skipping `flush()` (or processing events live, un-buffered) reproduces
the flaky drop/reorder within a handful of runs.

## Policy enforcement (TRZ-P6-04)

The event bus can't block anything: its handlers run on a thread pool after
the tool has been dispatched (see `listener.py`). So `kickoff()` instead
puts a `PolicyHook.check()` in front of every tool on the crew's agents and
tasks, by shadowing each tool instance's body for the length of the call and
restoring it afterwards (`tool_bodies.py`). The body is `_run`/`_arun` for a
`BaseTool` subclass and `func` for an `@tool` function, whose `run()` calls
`func` directly. Both the ReAct and native-function-calling paths go through
the check, and both are tested. Up to 0.1.1 only `_run`/`_arun` were
shadowed, so an `@tool` function called through native function calling was
**not** governed.

CrewAI catches tool exceptions and reports them to the agent as text, so a
denial doesn't stop the crew by itself. The denied tool's body never runs;
the adapter records the `PolicyDenied` and re-raises it from `kickoff()`
when the crew finishes, and `run.finished` carries `status: "error"`.
Tools CrewAI creates during the run (delegation) are not governed.

## Replay

The event bus can't answer a call either, so a replayed `kickoff()` replaces
the model classes' `call`/`acall` and the tools' bodies with ones that return
the recorded results, and refuses the *started* event of anything it is not
answering (`replay_intercept.py`). Refused, rather than run for real: tools
found at run time (MCP servers), and CrewAI's own memory (`memory=True`),
whose reads and writes are recorded but cannot be substituted yet.

A fork (`trazo.replay`'s `Session.fork()`) uses the same interception to let a
call through once it is past the changed one. A tool that runs for real is put to
policy first, and a denial ends the fork.

## Known limitations (Phase 3 scope; tracked, not hidden)

- **Sequential and hierarchical processes are tested; `Process.consensual`
  is not.** In a hierarchical crew the manager's and the workers' model
  calls are all recorded, delegation shows up as one `agent.message`, and
  policy enforcement reaches the workers' tools (the manager's own
  delegation tools are not governed).
- **`side_effect_class` defaults to `"external"`** for every tool call —
  same conservative-default rationale as the LangGraph adapter; CrewAI's
  `BaseTool` doesn't declare one either. Escape hatch: `@trace_tool
  (side_effect_class=...)` (TRZ-P2-05).
- **`cost_usd` is an estimate** from `trazo.core.pricing`'s per-model
  table and the reported token counts: 0.0 for local providers and for
  models the table doesn't know, and no prompt-cache or batch discounts.
  Override or extend the table with `TRAZO_PRICING_FILE`.
- **`provider` is a best-effort guess from the model name string**
  (`gpt-*`/`o1`/`o3` → openai, `claude*` → anthropic, `gemini*` → google,
  else `"unknown"`) — `LLMCallStartedEvent` doesn't carry a provider field.
- **Delegation is recorded as one `agent.message`**, not two (an outbound
  delegation plus an inbound result). CrewAI's delegation is a single
  synchronous tool call, not two hops in its own event model, so this
  matches what's actually observable rather than inventing a second event.
- **`store` is always `"vector"`** for memory events — CrewAI's default
  memory backend, and `MemoryBaseEvent` doesn't reliably expose which of
  short-term/long-term/entity/external memory triggered the operation.
- **Memory event pairing (`memory.read`/`memory.write`) hasn't been
  exercised against a live, embedding-backed memory crew** in this
  environment (CrewAI's default embedder needs network access to fetch an
  embedding model) — the mapping is unit-tested directly against
  `crewai.events.types.memory_events`'s documented field shapes instead
  (`tests/test_crewai_listener_memory.py`), not guessed.

<div align="center">

# Trazo

**Observability, deterministic replay, and runtime governance for AI agents.**

[![CI](https://github.com/naveen-astra/Trazo/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/naveen-astra/Trazo/actions/workflows/ci.yml)
[![Release](https://img.shields.io/github/v/release/naveen-astra/Trazo?color=blue)](https://github.com/naveen-astra/Trazo/releases/latest)
[![Python](https://img.shields.io/badge/python-3.10%20to%203.13-blue)](docs/instrumentation.md)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue)](LICENSE)

[Quickstart](#quickstart) ·
[Documentation](docs/README.md) ·
[Benchmarks](#benchmarks) ·
[Deployment](deploy/README.md) ·
[Releases](https://github.com/naveen-astra/Trazo/releases)

</div>

<br>

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/run-detail-dark.png">
  <img src="docs/assets/run-detail.png" alt="A recorded agent run in the Trazo dashboard, showing each step and the model, tool and memory calls it made">
</picture>

Trazo records every model call, tool call, and memory access an AI agent makes.
You can then replay that exact run without calling the model again, change one
result to see what the agent would have done, and block unsafe actions before
they execute.

It works with LangGraph, CrewAI, and custom Python agents, and runs entirely on
your own infrastructure.

## Why Trazo

When an agent fails in production, running it again rarely reproduces the
failure. The model samples a different answer, a tool returns different data,
and the evidence is gone. Logs show what was printed, not what the agent saw
when it made its decision.

Trazo treats an agent run as something you can record, reproduce, and control.

| Capability | What it does |
|---|---|
| **Record** | One event format for model calls, tool calls, memory, and state, across frameworks. Failed calls are captured with their errors. |
| **Replay** | Re-run your agent's code against the recorded results. No model or tool is called, and any difference from the original is reported. |
| **Fork** | Change what one call returned, or make it fail, and watch the agent continue from there. |
| **Detect** | Flag tool-call loops, runaway spending, and agents that go on without learning anything, while the run is still going. |
| **Govern** | Check each action against your policies before it runs, using Open Policy Agent. |

These work together. When a run is flagged as looping, for example, an included
policy can stop it from taking further external actions.

## Quickstart

You need Docker with Compose v2, Python 3.10 to 3.13, and
[uv](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/naveen-astra/Trazo.git
cd Trazo
python scripts/run_demo.py
```

This starts the full stack and walks through each capability on a sample agent:
tracing, detection, policy enforcement, and replay. The sample agents use
scripted model responses, so no API key is needed and nothing is billed. When it
finishes, the dashboard is at <http://localhost:5173>.

Stop the stack with `make down`, or `STOP_DEMO.bat` on Windows.

## Instrument your agent

Install the SDK from the latest release:

```bash
pip install "trazo[langgraph] @ https://github.com/naveen-astra/Trazo/releases/download/v0.5.0/trazo-0.5.0-py3-none-any.whl"
```

Use `trazo[crewai]` for CrewAI. Then wrap your existing graph:

```python
import trazo
from trazo.integrations.langgraph import instrument

trazo.init(
    project="my-agent", endpoint="http://localhost:8420", api_key="dev-change-me"
)

agent = instrument(build_my_graph())
agent.invoke({"query": "..."})

trazo.shutdown()  # send any remaining events before the process exits
```

For custom agents, decorate the calls you want recorded:

```python
from trazo import trace_llm, trace_tool


@trace_llm(provider="openai", model="gpt-4o")
def call_model(messages: list[dict]) -> str: ...


@trace_tool(side_effect_class="external")
def send_email(to: str, body: str) -> str: ...
```

See [Instrumenting an agent](docs/instrumentation.md) for CrewAI, memory calls,
and side-effect classes.

## Replay and fork a run

Replay runs your agent's code again, so Trazo needs to know which function to
call:

```python
from trazo import replay


@replay.entrypoint(framework="langgraph")
def run_agent(entry_input):
    return instrument(build_my_graph()).invoke(entry_input)


session = replay.load("run_01M2TAPDR...")

# What if the search had found nothing?
fork = session.fork(at=22, result="No results found.")

# What if it had timed out?
fork = session.fork(at=22, error=TimeoutError("no answer"))

fork.output  # what the agent returned this time
fork.live_calls  # the calls that were really made
```

Calls whose inputs did not change keep their recorded answers, so differences
come from your change and not from the model sampling differently. After the
change, new model calls are real. New tool and memory calls stop the fork unless
you allow them.

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/fork-dark.png">
  <img src="docs/assets/fork.png" alt="A saved fork in Replay Studio, comparing the recorded result with the changed one and listing what the agent did next">
</picture>

See [Replay and forking](docs/replay.md) for how replay stays deterministic and
what it does not promise.

## Enforce policies

Policies are written in [Rego](https://www.openpolicyagent.org/docs/policy-language)
and evaluated before the action runs. A denied call raises `PolicyDenied` and
never executes.

```rego
package trazo.decision

import rego.v1

deny contains {"policy_id": "email_cost_cap", "reason": msg} if {
    input.action.tool_name == "send_email"
    input.action.projected_cost_usd > 5
    msg := "projected cost exceeds the limit for one email"
}
```

Start with `TRAZO_POLICY_MODE=observe` to record decisions without blocking
anything, then switch to `enforce`. See [Writing policies](docs/policies.md).

## Architecture

```mermaid
flowchart TB
    subgraph app["Your process"]
        Agent["Agent<br/>LangGraph · CrewAI · custom"] --> SDK["Trazo SDK"]
    end

    SDK -- events --> API["Control plane<br/>FastAPI"]
    SDK -- "policy check<br/>(before the call)" --> API
    API --> OPA["Open Policy Agent"]
    API --> Bus[("Redis Streams")]
    Bus --> Store["Store worker"] --> DB[("PostgreSQL<br/>and blob store")]
    Bus --> Detect["Detector worker"] --> DB
    DB --> UI["Dashboard<br/>React"]
```

- **Policy checks are synchronous.** The SDK waits for a decision before the call
  runs, within a 150 ms budget. You choose whether a timeout allows or blocks.
- **Tracing stays out of the way.** Events are sent in the background. If the
  control plane is unreachable, they are kept on disk and sent later.
- **The event format is a contract.** The [schema](schema/README.md) is frozen at
  v1: it only gains things, and CI rejects any change that does not bump its version.

## Benchmarks

On 768 runs of agents driven by real models (Qwen2.5 3B and Llama 3.2 3B, on
LangGraph and CrewAI). Each detector is scored only on runs it was not designed on:

| Measure | Result | 95% interval |
|---|---|---|
| Runs replayed exactly, with no real calls | 768 of 768 | 100% |
| False alarms on healthy runs | 4 of 249 | 1% to 4% |
| Stuck runs detected, when the agent loses its history | 97 of 126 | 69% to 83% |
| Stuck runs detected, when its answers keep being rejected | 41 of 62 | 54% to 77% |
| The same, when every lookup fails with a different error | 13 of 48 | 17% to 41% |

Detection is precise but not complete. It catches most agents that repeat
themselves or keep getting nowhere, and misses most whose errors look new each time.
The models are small and run two similar agents. The [benchmark guide](benchmark/README.md#real-models-held-out)
covers the method, its limits, and each full report.

TrazoBench, the labeled corpus used for regression testing, is open to other
tools through a small adapter interface. See the
[benchmark guide](benchmark/README.md).

## How Trazo relates to other tools

Trazo focuses on reproducing and controlling individual runs. It is not a
replacement for evaluation or prompt-management platforms.

- **LangSmith, Langfuse, and Arize Phoenix** cover tracing, evaluation, and
  prompt iteration broadly. Phoenix's
  [Span Replay](https://arize.com/docs/phoenix/prompt-engineering/overview-prompts/span-replay)
  re-runs a single model call. Trazo replays the whole run through your agent's
  code.
- **LangGraph time travel** resumes from a checkpoint and
  [runs later steps again](https://docs.langchain.com/oss/python/langgraph/use-time-travel),
  including their model calls. Trazo answers those calls from the recording.

## Project status

Trazo is pre-1.0 and under active development. The event schema is stable; SDK
and HTTP APIs may still change between minor versions.

| Area | Status |
|---|---|
| LangGraph, CrewAI, and custom Python agents | Available |
| Replay, forking, and divergence reports | Available |
| Loop, budget, thrash, and stall detection | Available |
| Goal-drift detection | Experimental, off by default |
| Policy enforcement | Available |
| Single-server production deployment with HTTPS and sign-in | Available |
| Per-user accounts, roles, and SSO | Planned |
| PyPI package | Planned |

Please read the [known limitations](docs/limitations.md) and the
[security model](docs/security.md) before using Trazo in production. Next on the
roadmap are an AutoGen adapter, a TypeScript SDK, and an OpenTelemetry exporter.

## Documentation

| Guide | Reference | Operations |
|---|---|---|
| [Instrumenting an agent](docs/instrumentation.md) | [Configuration](docs/configuration.md) | [Production deployment](deploy/README.md) |
| [Replay and forking](docs/replay.md) | [Command line](docs/cli.md) | [Security model](docs/security.md) |
| [Writing policies](docs/policies.md) | [HTTP API](docs/http-api.md) | [Troubleshooting](docs/development.md#troubleshooting) |
| [Failure detection](docs/detection.md) | [Event schema](schema/README.md) | [Known limitations](docs/limitations.md) |

## Contributing

Issues and pull requests are welcome. For a large change, please open an issue
first so the approach can be agreed. Pull requests must pass `make lint` and
`make test`, and new behavior needs a test. See the
[development guide](docs/development.md) to get set up.

Please report security issues privately, as described in
[SECURITY.md](SECURITY.md).

## License

Released under the [MIT License](LICENSE).

[Documentation](README.md)

# Instrumenting an agent

Install the SDK from a release. The extras are `langgraph` and `crewai`; leave
them out for a custom agent.

```bash
pip install "trazo[langgraph] @ https://github.com/naveen-astra/Trazo/releases/download/v0.4.0/trazo-0.4.0-py3-none-any.whl"
```

To work from a clone instead, run `uv pip install -e "sdk[langgraph]"`. The SDK is
not on PyPI yet.

## LangGraph

```python
import trazo
from trazo.integrations.langgraph import instrument

trazo.init(
    project="my-agent",
    endpoint="http://localhost:8420",
    api_key="dev-change-me",
)

graph = build_my_graph()
traced = instrument(graph)

result = traced.invoke({"query": "..."})
print(traced.last_run_id)  # the run id just recorded

trazo.shutdown()  # flush before the process exits
```

Requires LangGraph 1.2.3 or later. If a node takes the run config, type it
`RunnableConfig` (from `langchain_core.runnables`) or leave it unannotated:
LangGraph 1.x does not pass `config` to a parameter annotated as a plain
`dict`. See the adapter's
[README](../sdk/src/trazo/integrations/langgraph/README.md) when upgrading
from LangGraph 0.2.

## CrewAI

```python
import trazo
from trazo.integrations.crewai import instrument

trazo.init(project="my-crew", endpoint="http://localhost:8420")

traced = instrument(my_crew)
traced.kickoff()

trazo.shutdown()
```

## Any other agent

For a hand-rolled loop or an unsupported framework, decorate the boundaries
directly. These are the same primitives the adapters use internally.

```python
from trazo import trace_tool, trace_llm, trace_memory_read, trace_memory_write


@trace_tool(side_effect_class="external")  # "read" | "write" | "external"
def web_search(query: str) -> list[str]: ...


@trace_llm(provider="openai", model="gpt-4o")
def call_model(messages: list[dict]) -> str: ...


@trace_memory_read(store="vector")
def retrieve(query: str) -> list[str]: ...


@trace_memory_write(store="vector")
def remember(fact: str) -> None: ...
```

`side_effect_class` matters for governance: by default, only `write` and
`external` calls are submitted for policy evaluation. Read-only calls are traced
but not gated, which keeps the 150 ms policy budget off your hot path.

Always call `trazo.shutdown()` before a short-lived process exits. An `atexit`
hook exists as a fallback, but it is not reliable when a process exits
immediately after the agent finishes — events still queued will be lost.

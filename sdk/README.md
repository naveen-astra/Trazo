# Trazo Python SDK

Records what an AI agent does, replays recorded runs, and checks actions against
policies before they run. Works with LangGraph, CrewAI, and custom Python agents.

- [Instrumenting an agent](../docs/instrumentation.md)
- [Replay and forking](../docs/replay.md)
- [Configuration](../docs/configuration.md)
- [Command line](../docs/cli.md)
- [Event schema](../schema/README.md)

Development:

```bash
cd sdk
uv sync          # creates .venv, installs deps from uv.lock
uv run pytest
uv run mypy
```

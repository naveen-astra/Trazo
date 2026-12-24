# Trazo control plane

The FastAPI service behind Trazo. It receives events, stores them in PostgreSQL,
runs failure detection, evaluates policies through Open Policy Agent, and serves
the query and live-stream APIs the dashboard uses.

- [HTTP API](../docs/http-api.md)
- [Configuration](../docs/configuration.md)
- [Production deployment](../deploy/README.md)

Development:

```bash
cd control-plane
uv sync
uv run pytest
uv run python -m trazo_server   # serves on :8420
```

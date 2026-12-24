[Documentation](README.md)

# Development

```bash
make up            # start the stack
make down          # stop it
make nuke          # stop it and drop volumes
make test          # SDK and control-plane test suites
make lint          # ruff, mypy, eslint, prettier
make fmt           # auto-format
make benchmark     # regenerate benchmark tables from the committed corpus
make demo          # bring the stack up and trace one run
make gen-api-types # regenerate dashboard types from the OpenAPI schema
```

Per-package commands:

```bash
cd sdk           && uv run pytest && uv run mypy
cd control-plane && uv run pytest && uv run mypy --strict src
cd dashboard     && npm run lint && npm run build
```

The control-plane suite includes PostgreSQL integration tests that skip
automatically when a database is not reachable. Run `make up` first to execute
them — see [Troubleshooting](#troubleshooting) if they skip unexpectedly.

The trace event schema is frozen at `schema-v1.0`. CI fails any pull request that
modifies `schema/trace-event.v1.schema.json` without a version bump.

## Troubleshooting

**The launcher cannot reach Docker.** Start Docker Desktop and wait for the whale
icon to settle, then re-run. On Linux, `sudo systemctl start docker`.

**A port is already in use.** The launcher relocates PostgreSQL and Redis
automatically. For the control plane (`8420`) or dashboard (`5173`) it stops
instead, because those URLs are what the documentation tells you to open — change
`CONTROL_PLANE_PORT` or `DASHBOARD_PORT` in `deploy/.env`.

**PostgreSQL integration tests skip even though the stack is up.** Something else
on the host is bound to port 5432 — commonly a natively installed PostgreSQL
service — and is answering instead of the container. Docker may still report
success because it bound a different interface. Change `POSTGRES_PORT` in
`deploy/.env` and point `TRAZO_DATABASE_URL` at the new port.

**`NoEntrypointRegisteredError` when replaying.** `replay` and `verify` need
`@replay.entrypoint` registered in the same process. Use a wrapper like
`demos/research-assistant/replay_entrypoint.py`.

**Policy changes have no effect.** OPA does not watch the bundle directory.
Restart the sidecar: `docker compose --project-name trazo -f
deploy/docker-compose.yml restart opa`.

**Events are missing from a short-lived script.** Call `trazo.shutdown()` before
the process exits. The `atexit` fallback is not reliable when a process exits
immediately after the agent finishes.

**A run stays `running` forever.** The process died before emitting
`run.finished`. The store worker marks such runs `stale` after
`TRAZO_STALE_RUN_TTL_HOURS` (default 6).

**`trazo: unrecognized arguments`.** The global `--endpoint` flag must come
before the subcommand: `trazo --endpoint URL verify RUN_ID`.

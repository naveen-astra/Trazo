[Documentation](README.md)

# Configuration reference

## SDK (environment variables)

| Variable | Default | Purpose |
|---|---|---|
| `TRAZO_ENDPOINT` | `http://localhost:8420` | Control plane base URL |
| `TRAZO_API_KEY` | none | Bearer key for ingest and policy endpoints |
| `TRAZO_POLICY_MODE` | `off` | `off`, `observe` (evaluate and record, never block), `enforce` (block on deny) |
| `TRAZO_POLICY_FAIL` | `open` | Behavior when policy evaluation fails or times out: `open` allows, `closed` blocks |
| `TRAZO_POLICY_SCOPE` | `write,external` | Extra comma-separated side-effect classes to govern |
| `TRAZO_REDACT_KEYS` | built-in set | Extra comma-separated key substrings to redact, on top of `api_key`, `authorization`, `password`, and similar |
| `TRAZO_SPOOL_MAX_MB` | `256` | Size limit of the on-disk queue of [unsent events](cli.md#queued-events); once full, new events that cannot be sent are dropped |
| `TRAZO_PRICING_FILE` | none | JSON file of `{"model-prefix": [input, output]}` USD-per-million prices, merged over the built-in table used to estimate `cost_usd` |

`observe` is the recommended way to introduce policies to an existing system:
decisions are recorded and visible in the dashboard, but nothing is blocked until
you switch to `enforce`.

## Control plane (environment variables, `TRAZO_` prefix)

| Variable | Default | Purpose |
|---|---|---|
| `TRAZO_ENVIRONMENT` | `development` | `production` requires sign-in, secure cookies and strong secrets, and hides the API docs |
| `TRAZO_API_KEY` | `dev-change-me` | Bearer key required on ingest and policy endpoints, and accepted on reads |
| `TRAZO_DASHBOARD_PASSWORD` | none | Setting it turns on dashboard sign-in; mandatory in production |
| `TRAZO_SESSION_SECRET` | none | Signs session cookies; required with a dashboard password |
| `TRAZO_SESSION_TTL_HOURS` | `12` | How long a dashboard session lasts |
| `TRAZO_LOGIN_MAX_ATTEMPTS` / `TRAZO_LOGIN_WINDOW_MINUTES` | `5` / `15` | Failed sign-ins allowed per client within the window |
| `TRAZO_FORWARDED_ALLOW_IPS` | `127.0.0.1` | Peers trusted to set `X-Forwarded-For`; widen only behind a reverse proxy |
| `TRAZO_DATABASE_URL` | `postgresql://trazo:trazo@localhost:5432/trazo` | PostgreSQL connection string |
| `TRAZO_REDIS_URL` | `redis://localhost:6379/0` | Redis connection string |
| `TRAZO_OPA_URL` | `http://localhost:8181` | OPA sidecar base URL |
| `TRAZO_BLOB_ROOT` | `/var/lib/trazo/blobs` | Filesystem blob store root |
| `TRAZO_HOST` / `TRAZO_PORT` | `0.0.0.0` / `8420` | Bind address |
| `TRAZO_STALE_RUN_TTL_HOURS` | `6` | A `running` run older than this is marked `stale` |
| `TRAZO_CORS_ORIGINS` | `*` | Browser origins allowed to read query endpoints |
| `TRAZO_LOG_JSON` | `true` | JSON logs in containers, human-readable when `false` |
| `TRAZO_FEATURE_STORE_WORKER` | `true` | Run the persistence worker in-process |
| `TRAZO_FEATURE_DETECTOR_WORKER` | `true` | Run the detection worker in-process |
| `TRAZO_FEATURE_DRIFT_DETECTOR` | `false` | Judge goal drift with a model (needs `TRAZO_DRIFT_MODEL`) |
| `TRAZO_DRIFT_MODEL` | none | Judge model name; required when drift detection is on |
| `TRAZO_DRIFT_BASE_URL` | `http://localhost:11434/v1` | OpenAI-compatible judge endpoint (from a container, the host's Ollama is `http://host.docker.internal:11434/v1`) |
| `TRAZO_DRIFT_API_KEY` | none | Bearer key for the judge endpoint, if it needs one |
| `TRAZO_DRIFT_EVERY_N_LLM_CALLS` / `TRAZO_DRIFT_CONFIRMATIONS` | `2` / `2` | Judge every Nth model call; consecutive off-task verdicts needed to raise a detection |
| `TRAZO_DRIFT_TIMEOUT_SECONDS` | `30` | Per-judgment time limit |

In production, the control plane refuses to start if the API key, dashboard
password, session secret, or database password is missing, too short, or a
development default, or if `TRAZO_CORS_ORIGINS` is `*`. It lists every problem
at once.

## Deployment ports (`deploy/.env`)

`POSTGRES_PORT`, `REDIS_PORT`, `OPA_PORT`, `CONTROL_PLANE_PORT`,
`DASHBOARD_PORT`, plus `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`.
Copy `deploy/.env.example` to `deploy/.env` to start. Production uses
`deploy/.env.production` instead, generated with random secrets — see
[Deployment](../deploy/README.md).

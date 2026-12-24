[Documentation](README.md)

# HTTP API reference

Base URL `http://localhost:8420` locally, or your domain in production.
Endpoints marked **key** require `Authorization: Bearer $TRAZO_API_KEY`.

When sign-in is enabled (always, in production), every query and live-stream
endpoint also requires authentication: either a dashboard session cookie or the
API key as a bearer token. A session grants read access only.

## Authentication

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/v1/auth/session` | Whether sign-in is required, and whether this client is signed in |
| `POST` | `/v1/auth/login` | Sign in with `{"password": "..."}`; sets the session cookie |
| `POST` | `/v1/auth/logout` | End the session |

## Ingest and policy

| Method | Path | Auth | Purpose |
|---|---|---|---|
| `POST` | `/v1/ingest/events` | key | Batch event ingest |
| `POST` | `/v1/ingest/blobs` | key | Content-addressed large payload upload |
| `POST` | `/v1/policy/evaluate` | key | Synchronous policy decision for one action |

## Query

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/v1/runs` | List runs; filters `project`, `status`, `limit`, `cursor` |
| `GET` | `/v1/runs/{run_id}` | One run and its rollup totals |
| `GET` | `/v1/runs/{run_id}/events` | Events in `seq` order; filters `kind`, `after_seq`, `limit` |
| `GET` | `/v1/runs/{run_id}/detections` | Detections raised on this run |
| `GET` | `/v1/runs/{run_id}/policy-decisions` | Policy decisions recorded on this run |
| `GET` | `/v1/runs/{run_id}/replay-bundle` | Everything needed to replay this run |
| `GET` / `POST` | `/v1/runs/{run_id}/replay-report` | Fetch or submit a fidelity report |
| `GET` / `POST` | `/v1/runs/{run_id}/forks` | List or save forks of this run |
| `GET` | `/v1/forks/{fork_id}` | One saved fork, with every call it made |
| `GET` | `/v1/projects` | Known projects with run counts |
| `GET` | `/v1/stats` | Dashboard aggregates: success rate, cost, percentiles |
| `GET` | `/v1/tools` | Per-tool call counts, errors, p50/p95 latency |
| `GET` | `/v1/agents` | Per-agent event and run counts |
| `GET` | `/v1/models` | Per-model cost, tokens, latency percentiles |
| `GET` | `/v1/detections` | Cross-run detection feed; filters `project`, `detector`, `severity` |
| `GET` | `/v1/policy-decisions` | Cross-run decision feed; filters `project`, `decision`, `policy_id` |
| `GET` | `/v1/events/recent` | Recent events across runs |
| `GET` | `/v1/blobs/{sha256}` | Fetch an offloaded payload |

## Live streams and operations

| Method | Path | Purpose |
|---|---|---|
| `GET` | `/v1/live/firehose` | Server-Sent Events across all runs; `Last-Event-ID` resume |
| `GET` | `/v1/live/runs/{run_id}` | Server-Sent Events for one run |
| `GET` | `/healthz` | Liveness and version |
| `GET` | `/readyz` | Readiness with per-dependency checks |
| `GET` | `/metrics` | Prometheus metrics (not served publicly in production) |

An OpenAPI schema is served at `/openapi.json` and browsable at `/docs` in
development. Production turns both off.

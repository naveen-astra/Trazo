# schema/

The canonical, machine-readable event schema — the root of the monorepo's
dependency graph. **Frozen as v1** (git
tag `schema-v1.0`); the current revision is 1.1. Within v1, only additive changes are allowed (new
optional fields, new event kinds); any change to this schema, additive or
not, must bump `x-trazo-schema-version` — enforced by CI
(`scripts/check_schema_version_bump.py`, wired into `.github/workflows/ci.yml`).
Renames, removals, or semantic changes require a v2 schema.

Contents:

- `trace-event.v1.schema.json` — JSON Schema (2020-12) implementing
  the trace event contract: the envelope plus one payload
  definition per event `kind`, selected via `allOf`/`if`/`then`
  on `kind`. Every offloadable field accepts either its inline value or a
  `{"$blob": "sha256:..."}` reference. The four replay-critical boundary
  kinds (`llm.call`, `tool.call`, `memory.read`, `memory.write`) plus
  `human.checkpoint` require `fingerprint` at the envelope level.
  Carries `x-trazo-schema-version` at the top level —
  the single source of truth the CI freeze check compares against.
- `examples/sample_run.ndjson` — a nine-event minimal run
  (LangGraph `plan` → `search` steps), fleshed out with realistic payloads.
  Validates against the schema; shared fixture for SDK, control-plane, and
  (later) benchmark tests.
- OTel GenAI semconv pinned revision reference: **not yet
  pinned.** `llm.call`'s field names (`provider`, `model`, `tokens_in`,
  `tokens_out`, ...) predate this freeze and haven't been checked field-by-
  field against a specific semantic-conventions release; pinning a
  revision here without doing that comparison would be a decoration, not a
  contract.

Rules (binding — this is v1, frozen):

- Additive-only within v1 (new optional fields, new kinds). Renames,
  removals, semantic changes → v2.
- Any change here requires a version note in
  this file and a bump to `x-trazo-schema-version`.

Revisions:

- **1.1**: `detection.raised` accepts the detector `stall`.
- **1.0**: the frozen contract.

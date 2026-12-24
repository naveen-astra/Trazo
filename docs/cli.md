[Documentation](README.md)

# Command-line reference

The SDK installs a `trazo` executable. A global `--endpoint` must precede the
subcommand.

| Command | Purpose |
|---|---|
| `trazo doctor` | Check connectivity, spool status, and version skew |
| `trazo tail <run_id>` | Stream one run's events live |
| `trazo replay <run_id> [--step N] [--mode strict\|lenient] [--json]` | Re-drive a recorded run under a registered entrypoint |
| `trazo verify <run_id> [--json] [--no-submit]` | Fidelity report: boundary, state, overhead |
| `trazo fork <run_id>` | List the calls a run can be forked at |
| `trazo fork <run_id> --at SEQ (--result VALUE \| --error "TYPE: MESSAGE") [--live-tool NAME] [--live-memory] [--max-live-calls N] [--save] [--json]` | Change one recorded result, or make the call fail, and carry on from there; `--save` stores the fork for the dashboard |

```bash
trazo --endpoint http://localhost:8420 doctor
trazo --endpoint http://localhost:8420 tail run_01M2TAPDR...
```

`replay`, `verify` and `fork --at` require a registered entrypoint in the same
process — see [Replaying and verifying a run](replay.md#replaying-and-verifying-a-run).

[Documentation](README.md)

# Command-line reference

The SDK installs a `trazo` executable. A global `--endpoint` must precede the
subcommand.

| Command | Purpose |
|---|---|
| `trazo doctor` | Check connectivity, spool status, and version skew |
| `trazo flush [--all]` | Send events queued on disk for this server now; `--all` also sends those queued for another server |
| `trazo tail <run_id>` | Stream one run's events live |
| `trazo replay <run_id> [--step N] [--mode strict\|lenient] [--json]` | Re-drive a recorded run under a registered entrypoint |
| `trazo verify <run_id> [--json] [--no-submit]` | Fidelity report: boundary, state, overhead |
| `trazo fork <run_id>` | List the calls a run can be forked at |
| `trazo fork <run_id> --at SEQ (--result VALUE \| --error "TYPE: MESSAGE") [--live-tool NAME] [--live-memory] [--max-live-calls N] [--save] [--json]` | Change one recorded result, or make the call fail, and carry on from there; `--save` stores the fork for the dashboard |

```bash
trazo --endpoint http://localhost:8420 doctor
trazo --endpoint http://localhost:8420 tail run_01M2TAPDR...
```

## Queued events

When the control plane cannot be reached, the SDK queues events in
`.trazo/spool` under the agent's working directory. They are sent the next time
an agent there records to the same `TRAZO_ENDPOINT`, or when you run
`trazo flush`. Events queued for one server are never sent to another on their
own.

Use `trazo flush --all` to send them to a different server on purpose, such as
after the control plane moves to a new address. Events queued by 0.4.0 or
earlier have no server recorded, so they also wait for `--all`. `trazo doctor`
shows what is queued, and for which server.

Events the control plane refuses as invalid or too large would be refused every
time, so they are moved to `.trazo/spool/set-aside` with a warning that gives the
reason. A queue file that is damaged goes there too, after the events that can
still be read are sent. Nothing resends or deletes these files. Once the cause is
fixed, move a file back to `.trazo/spool` to queue it again, or delete it: set-aside
files count towards `TRAZO_SPOOL_MAX_MB`.

## Replay commands

`replay`, `verify` and `fork --at` require a registered entrypoint in the same
process — see [Replaying and verifying a run](replay.md#replaying-and-verifying-a-run).

[Documentation](README.md)

# Writing policies

Policies are Rego files mounted read-only into the OPA sidecar from
`policies/trazo/`. No SDK or control-plane code changes to add one.

```rego
package trazo.decision

import rego.v1

deny contains {"policy_id": "send_email_cap", "reason": msg} if {
    input.action.tool_name == "send_email"
    input.action.projected_cost_usd > 5
    msg := "blocked: projected cost exceeds per-action budget"
}
```

The input document available to every policy:

```json
{
  "run_id": "run_01M2...",
  "action": {
    "kind": "tool.call",
    "fingerprint": "sha256:...",
    "tool_name": "web_search",
    "side_effect_class": "external",
    "projected_cost_usd": 0.1,
    "args_summary": {}
  },
  "run_context": {
    "cost_usd_so_far": 4.95,
    "active_detections": ["loop"]
  }
}
```

`active_detections` lists the detectors that have fired on the run so far. The
control plane fills it in, and a detector stays listed until the run ends. The
included `active_detection.rego` uses it to deny external tool calls once a loop
has been detected.

Rules contribute to `deny` or `escalate` sets. Any non-empty `deny` produces a
`deny` decision, which the SDK surfaces by raising `PolicyDenied` before the
governed call runs. Every governed call is evaluated again, even one identical
to the last, because the answer can change as the run goes on.

Enable enforcement at runtime:

```bash
TRAZO_POLICY_MODE=enforce python my_agent.py
```

OPA does not hot-reload the bundle; restart the sidecar after editing a policy:

```bash
docker compose --project-name trazo -f deploy/docker-compose.yml restart opa
```

Test policies without the stack:

```bash
docker run --rm -v "$(pwd)/policies:/policies" openpolicyagent/opa:0.70.0 \
    test /policies/trazo /policies/tests/trazo -v
```

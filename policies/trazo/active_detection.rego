package trazo.decision

import rego.v1

# Active-detection gate: deny external-side-effect tool calls once a loop has
# been detected in this run (a run already flagged as stuck should not
# be left free to keep taking real-world actions). Scoped to `side_effect_class
# == "external"` only: a stuck run should stop *doing things to the outside
# world*, not be barred from read-only tools it might use to get itself
# unstuck.

deny contains {"policy_id": "active_detection_gate", "reason": reason} if {
	input.action.kind == "tool.call"
	input.action.side_effect_class == "external"
	"loop" in input.run_context.active_detections
	reason := "a loop was detected in this run; external tool calls are blocked for the rest of it"
}

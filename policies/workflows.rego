# Rules for GitHub Actions workflow files (.github/workflows/*.yml).
#
# A workflow decides what CI runs and what its token may do. These rules
# keep the token read-only by default, keep fork code away from a token
# that can write, and make every job stop on its own if it hangs.
#
# Run: conftest test --policy policies --namespace workflows .github/workflows/
package workflows

import rego.v1

# Some YAML readers turn the key "on" into true (an old YAML rule), so
# look for the triggers under both names.
default on_value := {}

on_value := input.on if "on" in object.keys(input)

on_value := input["true"] if "true" in object.keys(input)

triggers contains on_value if is_string(on_value)

triggers contains name if {
	is_array(on_value)
	some name in on_value
}

triggers contains name if {
	is_object(on_value)
	some name, _ in on_value
}

deny contains msg if {
	"pull_request_target" in triggers
	msg := "do not use pull_request_target: it runs with a token that can write, next to code from a fork"
}

deny contains msg if {
	not "permissions" in object.keys(input)
	msg := "set top-level permissions (for example contents: read), so the token cannot write by default"
}

deny contains msg if {
	input.permissions == "write-all"
	msg := "top-level permissions are write-all; give each scope only what it needs, read by default"
}

deny contains msg if {
	is_object(input.permissions)
	some scope, level in input.permissions
	level == "write"
	msg := sprintf("top-level permissions give %s: write; give write only to the one job that needs it", [scope])
}

# A job that calls a reusable workflow (uses:) cannot set a timeout, so
# only jobs with their own steps are checked.
deny contains msg if {
	some name, job in input.jobs
	not "uses" in object.keys(job)
	not "timeout-minutes" in object.keys(job)
	msg := sprintf("job %s has no timeout-minutes; set one so a stuck run stops", [name])
}

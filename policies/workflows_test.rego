# Tests for workflows.rego. Run: conftest verify --policy policies
package workflows_test

import rego.v1

import data.workflows

good := {
	"name": "tests",
	"on": {"pull_request": null, "push": {"branches": ["main"]}},
	"permissions": {"contents": "read"},
	"jobs": {"suite": {"runs-on": "ubuntu-latest", "timeout-minutes": 60, "steps": []}},
}

test_a_safe_workflow_passes if {
	count(workflows.deny) == 0 with input as good
}

test_on_read_as_true_still_finds_the_triggers if {
	bad := object.union(object.remove(good, ["on"]), {"true": ["pull_request_target"]})
	msgs := workflows.deny with input as bad
	some msg in msgs
	contains(msg, "pull_request_target")
}

test_pull_request_target_fails if {
	bad := object.union(good, {"on": {"pull_request_target": null}})
	msgs := workflows.deny with input as bad
	some msg in msgs
	contains(msg, "pull_request_target")
}

test_a_single_string_trigger_is_read if {
	bad := object.union(good, {"on": "pull_request_target"})
	msgs := workflows.deny with input as bad
	some msg in msgs
	contains(msg, "pull_request_target")
}

test_missing_permissions_fails if {
	bad := object.remove(good, ["permissions"])
	msgs := workflows.deny with input as bad
	some msg in msgs
	contains(msg, "set top-level permissions")
}

test_write_all_fails if {
	bad := object.union(good, {"permissions": "write-all"})
	msgs := workflows.deny with input as bad
	some msg in msgs
	contains(msg, "write-all")
}

test_a_top_level_write_scope_fails if {
	bad := object.union(good, {"permissions": {"contents": "write"}})
	msgs := workflows.deny with input as bad
	some msg in msgs
	contains(msg, "contents: write")
}

test_a_job_without_a_timeout_fails if {
	# object.union merges nested objects, so swap "jobs" out whole.
	bad := object.union(object.remove(good, ["jobs"]), {"jobs": {"suite": {"runs-on": "ubuntu-latest", "steps": []}}})
	msgs := workflows.deny with input as bad
	some msg in msgs
	contains(msg, "job suite has no timeout-minutes")
}

test_a_reusable_workflow_job_needs_no_timeout if {
	ok := object.union(object.remove(good, ["jobs"]), {"jobs": {"call": {"uses": "./.github/workflows/other.yml"}}})
	count(workflows.deny) == 0 with input as ok
}

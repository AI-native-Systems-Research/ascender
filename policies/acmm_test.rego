# Tests for acmm.rego. Run: conftest verify --policy policies
package acmm_test

import rego.v1

import data.acmm

waiver := {"id": "acmm:example", "satisfied_by": "hive", "reason": "Hive does this work."}

test_a_full_waiver_passes if {
	count(acmm.deny) == 0 with input as {"waivers": [waiver]}
}

test_no_waivers_list_fails if {
	msgs := acmm.deny with input as {}
	some msg in msgs
	contains(msg, "needs a waivers list")
}

test_a_missing_reason_fails if {
	bad := object.remove(waiver, ["reason"])
	msgs := acmm.deny with input as {"waivers": [bad]}
	some msg in msgs
	contains(msg, "has no reason")
}

test_a_blank_reason_fails if {
	bad := object.union(waiver, {"reason": "   "})
	msgs := acmm.deny with input as {"waivers": [bad]}
	some msg in msgs
	contains(msg, "has no reason")
}

test_an_id_without_the_acmm_prefix_fails if {
	bad := object.union(waiver, {"id": "example"})
	msgs := acmm.deny with input as {"waivers": [bad]}
	some msg in msgs
	contains(msg, "does not start with acmm:")
}

test_a_waiver_listed_twice_fails if {
	msgs := acmm.deny with input as {"waivers": [waiver, waiver]}
	some msg in msgs
	contains(msg, "listed more than once")
}

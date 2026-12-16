# Rules for .acmm.yml, the waivers Hive's ACMM check reads.
#
# A waiver tells the check that a row is met somewhere else. Each one
# must say which row, what meets it, and why, so a person can check it.
#
# Run: conftest test --policy policies --namespace acmm .acmm.yml
package acmm

import rego.v1

deny contains msg if {
	not has_waivers_list
	msg := "the file needs a waivers list"
}

has_waivers_list if is_array(input.waivers)

deny contains msg if {
	some i, waiver in input.waivers
	some field in ["id", "satisfied_by", "reason"]
	not filled(waiver, field)
	msg := sprintf("waiver %d has no %s", [i, field])
}

deny contains msg if {
	some waiver in input.waivers
	is_string(waiver.id)
	not startswith(waiver.id, "acmm:")
	msg := sprintf("waiver id %s does not start with acmm:", [waiver.id])
}

deny contains msg if {
	some i, a in input.waivers
	some j, b in input.waivers
	i < j
	a.id == b.id
	msg := sprintf("waiver %s is listed more than once", [a.id])
}

filled(waiver, field) if {
	is_string(waiver[field])
	trim_space(waiver[field]) != ""
}

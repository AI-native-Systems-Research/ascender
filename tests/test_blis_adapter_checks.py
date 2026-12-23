"""The BLIS adapter's request and plan checks, called directly with made-up
requests and findings (investigation/runtime/adapters/blis.py): the
semantics refusals, the plan refusals for a sweep and a server step, the
binary and lock refusals, and the small compare helpers."""
from __future__ import annotations

from pathlib import Path

import pytest

from ascender.investigation.runtime.adapters import blis as B
from ascender.investigation.runtime.adapters.blis import BlisAdapter
from ascender.sim import candidates as CA

CASE = "F-0001"


def _req(change=None, *, case=CASE, workspace=None, extra=None):
    sem = {"case": case, "workspace": workspace}
    if change is not None:
        sem["change"] = change
    if extra:
        sem.update(extra)
    return {"body": {"semantics": sem}}


def _sem(tmp_path, change, **kw):
    kw.setdefault("workspace", str(tmp_path))
    return BlisAdapter.semantics_problems(_req(change, **kw))


def _case(rows, cands=None):
    plan = {"fields": {"rung": 2, "sim_check": rows}}
    if cands is not None:
        plan["sim_candidates"] = cands
    return {"case_id": CASE, "plan": plan}


# --- semantics_problems --------------------------------------------------------


def test_a_good_one_value_change_has_no_problem(tmp_path):
    assert _sem(tmp_path, {"setting": "max_num_seqs", "value": 8}) == []


def test_no_semantics_at_all_names_every_required_field():
    probs = BlisAdapter.semantics_problems({})
    assert any(p.startswith("semantics.case: required") for p in probs), probs
    assert any(p.startswith("semantics.change: required") for p in probs), probs
    assert any(p.startswith("semantics.workspace: required") for p in probs), probs


@pytest.mark.parametrize("case", ["", "   ", 7, None])
def test_a_blank_or_non_text_case_is_refused(tmp_path, case):
    probs = _sem(tmp_path, {"setting": "max_num_seqs", "value": 8}, case=case)
    assert probs == ["semantics.case: required, the finding's ID (its study holds the twin)"]


def test_a_change_that_is_not_a_mapping_is_refused(tmp_path):
    probs = _sem(tmp_path, ["max_num_seqs", 8])
    assert probs and probs[0].startswith("semantics.change: required, {setting, value}")


def test_unknown_change_keys_are_named(tmp_path):
    probs = _sem(tmp_path, {"setting": "max_num_seqs", "value": 8, "zeta": 1, "alpha": 2})
    assert "semantics.change: unknown keys ['alpha', 'zeta'] (only setting, value, values, " \
           "role)" in probs


@pytest.mark.parametrize("setting", [None, "", "  ", 3])
def test_a_missing_or_blank_setting_is_refused(tmp_path, setting):
    probs = _sem(tmp_path, {"setting": setting, "value": 8})
    assert "semantics.change.setting: required" in probs


@pytest.mark.parametrize("value", [None, "", "  ", {"a": 1}, [1]])
def test_one_change_needs_one_plain_value(tmp_path, value):
    probs = _sem(tmp_path, {"setting": "max_num_seqs", "value": value})
    assert any(p.startswith("semantics.change.value: required") for p in probs), probs


def test_a_value_of_false_or_zero_is_a_value(tmp_path):
    assert _sem(tmp_path, {"setting": "enable_prefix_caching", "value": False}) == []
    assert _sem(tmp_path, {"setting": "max_num_seqs", "value": 0}) == []


def test_value_and_values_together_are_refused(tmp_path):
    probs = _sem(tmp_path, {"setting": "max_num_seqs", "value": 8, "values": [8, 16]})
    assert "semantics.change: give value (one change) or values (a sweep), not both" in probs


@pytest.mark.parametrize("values", [[], "8,16", 8, [8, None], [8, ""], [8, {"v": 1}],
                                    [[8]]])
def test_values_must_be_a_list_of_plain_values(tmp_path, values):
    probs = _sem(tmp_path, {"setting": "max_num_seqs", "values": values})
    assert any(p.startswith("semantics.change.values: a list of one or more values")
               for p in probs), probs


def test_a_sweep_holds_at_most_pick_values(tmp_path):
    ok = list(range(1, CA.PICK + 1))
    assert _sem(tmp_path, {"setting": "max_num_seqs", "values": ok}) == []
    probs = _sem(tmp_path, {"setting": "max_num_seqs", "values": ok + [99]})
    assert probs == [f"semantics.change.values: at most {CA.PICK} values (with the twin's "
                     f"current value, {CA.LIMIT} are compared)"]


def test_a_server_step_takes_no_value_and_no_values(tmp_path):
    assert _sem(tmp_path, {"setting": "one server fewer"}) == []
    assert _sem(tmp_path, {"setting": "one decode server more", "value": None}) == []
    probs = _sem(tmp_path, {"setting": "one server fewer", "value": 3})
    assert probs == ["semantics.change.value: one server fewer takes no value (it is one "
                     "server, from the twin's count)"]
    probs = _sem(tmp_path, {"setting": "one server fewer", "values": [3]})
    assert "semantics.change.values: one server fewer is one server, not a list of " \
           "values" in probs


@pytest.mark.parametrize("value", ["x1.5", 2, "1.2"])
def test_a_load_with_a_k_above_zero_is_good(tmp_path, value):
    assert _sem(tmp_path, {"setting": "load", "value": value}) == []


@pytest.mark.parametrize("value", [0, -1, "xfast", "nan", "inf"])
def test_a_load_whose_k_is_not_above_zero_is_refused(tmp_path, value):
    probs = _sem(tmp_path, {"setting": "load", "value": value})
    assert f"semantics.change: a load's k is a number above 0, not {value!r}" in probs


def test_each_bad_load_in_a_sweep_is_named(tmp_path):
    probs = _sem(tmp_path, {"setting": "load xk", "values": ["x1.5", "x0", "slow"]})
    assert [p for p in probs if "load's k" in p] == [
        "semantics.change: a load's k is a number above 0, not 'x0'",
        "semantics.change: a load's k is a number above 0, not 'slow'"]


@pytest.mark.parametrize("role", ["prefill", "decode", "colocated"])
def test_the_three_roles_are_good(tmp_path, role):
    assert _sem(tmp_path, {"setting": "max_num_seqs", "value": 8, "role": role}) == []


@pytest.mark.parametrize("role", ["Decode", "both", 1])
def test_another_role_is_refused(tmp_path, role):
    probs = _sem(tmp_path, {"setting": "max_num_seqs", "value": 8, "role": role})
    assert probs == ["semantics.change.role: prefill, decode or colocated"]


@pytest.mark.parametrize("ws", [None, "", "relative/ws", 5])
def test_a_workspace_that_is_not_an_absolute_path_is_refused(tmp_path, ws):
    probs = BlisAdapter.semantics_problems(
        _req({"setting": "max_num_seqs", "value": 8}, workspace=ws))
    assert probs == ["semantics.workspace: required, the workspace folder (an absolute "
                     "path)"]


def test_a_workspace_that_is_not_a_folder_is_refused(tmp_path):
    f = tmp_path / "a-file"
    f.write_text("x", encoding="utf-8")
    for ws in (f, tmp_path / "missing"):
        probs = BlisAdapter.semantics_problems(
            _req({"setting": "max_num_seqs", "value": 8}, workspace=str(ws)))
        assert probs == [f"semantics.workspace: {ws} is not a folder"]


# --- plan_problems -------------------------------------------------------------


@pytest.mark.parametrize("plan", [None, {}, {"fields": {"rung": 3}}, {"fields": {"rung": "2"}}])
def test_a_finding_with_no_rung_2_plan_is_refused(plan):
    case = {"case_id": CASE, "plan": plan}
    assert BlisAdapter.plan_problems(case, {"setting": "max_num_seqs", "value": 8}) == [
        f"finding {CASE} has no rung 2 plan, so no simulator run is planned for it"]


def test_a_setting_the_plan_does_not_say_yes_to_is_refused():
    case = _case([{"setting": "max_num_seqs", "answer": "no"},
                  {"setting": "block_size", "answer": "yes"}, "not a row"])
    probs = BlisAdapter.plan_problems(case, {"setting": "max_num_seqs", "value": 8})
    assert len(probs) == 1
    assert "'max_num_seqs' is not a setting the finding's plan names in sim_check " \
           "('block_size')" in probs[0]


def test_a_plan_with_no_yes_rows_says_none():
    probs = BlisAdapter.plan_problems(_case([]), {"setting": "max_num_seqs", "value": 8})
    assert "names in sim_check (none)" in probs[0]


def test_a_sweep_of_a_setting_whose_plan_names_the_value_is_refused():
    case = _case([{"setting": "max_num_seqs", "answer": "yes", "value": 64}])
    probs = BlisAdapter.plan_problems(case, {"setting": "max_num_seqs", "values": [32, 64]})
    assert probs == ["semantics.change.values: the finding's plan names the value for "
                     "max_num_seqs (64), so the run tests that value (change.value), not a "
                     "sweep"]


def test_a_value_written_in_the_plan_s_setting_counts_as_the_plan_s_value():
    case = _case([{"setting": "--max-num-seqs=64", "answer": "yes"}])
    assert BlisAdapter.plan_problems(case, {"setting": "max_num_seqs", "value": "64"}) == []
    probs = BlisAdapter.plan_problems(case, {"setting": "max_num_seqs", "value": 32})
    assert "32 is not the value the finding's plan names for max_num_seqs ('64')" in probs[0]


def test_a_sweep_with_no_candidates_is_refused_with_the_reason():
    case = _case([{"setting": "max_num_seqs", "answer": "yes"}])
    probs = BlisAdapter.plan_problems(case, {"setting": "max_num_seqs", "values": [8]})
    assert probs == ["semantics.change.values: the finding's plan lists no candidate values "
                     "for max_num_seqs: the plan was recorded with no candidate values for it "
                     "(record the plan again, or name the value)"]
    case = _case([{"setting": "max_num_seqs", "answer": "yes"}],
                 {"max_num_seqs": {"values": []}})
    probs = BlisAdapter.plan_problems(case, {"setting": "max_num_seqs", "values": [8]})
    assert probs[0].endswith("for max_num_seqs: none were picked")


def test_a_sweep_holds_each_value_to_the_plan_s_candidates():
    case = _case([{"setting": "max_num_seqs", "answer": "yes"}],
                 {"--max-num-seqs": {"values": [8, 16, 32]}})
    assert BlisAdapter.plan_problems(case, {"setting": "max_num_seqs",
                                            "values": ["8", 16.0]}) == []
    one = BlisAdapter.plan_problems(case, {"setting": "max_num_seqs", "values": [8, 7]})
    assert one and "values 7 is not among the candidate values" in one[0]
    two = BlisAdapter.plan_problems(case, {"setting": "max_num_seqs", "values": [7, 9]})
    assert two and "values 7, 9 are not among the candidate values" in two[0]


def test_a_load_sweep_matches_x_k_to_the_number():
    case = _case([{"setting": "load xk", "answer": "yes"}],
                 {"load xk": {"values": [1.2, 1.5, 2], "type": "load"}})
    assert BlisAdapter.plan_problems(case, {"setting": "load", "values": ["x1.2", "x2"]}) == []
    assert "x3" in BlisAdapter.plan_problems(case, {"setting": "load",
                                                    "values": ["x1.2", "x3"]})[0]


def test_a_server_step_the_plan_names_needs_no_value():
    case = _case([{"setting": "one server fewer", "answer": "yes"}])
    assert BlisAdapter.plan_problems(case, {"setting": "one server fewer"}) == []
    # A plan row with no side covers the same step on one side.
    assert BlisAdapter.plan_problems(case, {"setting": "one server fewer",
                                            "role": "decode"}) == []
    assert BlisAdapter.plan_problems(case, {"setting": "one decode server fewer"}) == []


def test_a_server_step_on_one_side_does_not_cover_the_other_side():
    case = _case([{"setting": "one prefill server fewer", "answer": "yes"}])
    probs = BlisAdapter.plan_problems(case, {"setting": "one decode server fewer"})
    assert probs and "is not a setting the finding's plan names" in probs[0]


# --- plan_candidates -----------------------------------------------------------


def test_plan_candidates_skips_an_entry_that_is_not_a_mapping():
    case = {"plan": {"sim_candidates": {"max_num_seqs": [8, 16],
                                        "--max-num-seqs": {"values": [4]}}}}
    assert B.plan_candidates(case, "max_num_seqs") == {"values": [4]}


def test_plan_candidates_is_a_copy():
    cands = {"max_num_seqs": {"values": [8]}}
    got = B.plan_candidates({"plan": {"sim_candidates": cands}}, "max_num_seqs")
    got["values"] = []
    assert cands["max_num_seqs"]["values"] == [8]


def test_plan_candidates_with_no_plan_gives_no_values_and_why():
    got = B.plan_candidates({}, "max_num_seqs")
    assert got["values"] == [] and "no candidate values" in got["why"]


# --- the compare helpers -------------------------------------------------------


def test_same_files_reads_yaml_and_json_values():
    before = {"a.yaml": "x: 1\ny: 2\n", "b.json": '{"k": [1, 2]}'}
    assert B._same_files(before, dict(before))
    assert B._same_files(before, {"a.yaml": "y: 2\nx: 1\n", "b.json": '{ "k": [1,2] }'})
    assert not B._same_files(before, {"a.yaml": "x: 1\ny: 3\n", "b.json": '{"k": [1, 2]}'})


def test_same_files_is_false_for_other_names_or_text_that_is_not_yaml():
    before = {"a.yaml": "x: 1\n"}
    assert not B._same_files(before, {"b.yaml": "x: 1\n"})
    assert not B._same_files(before, {"a.yaml": "x: 1\n", "c.yaml": "y: 1\n"})
    assert not B._same_files(before, {"a.yaml": "x: [1\n"})


@pytest.mark.parametrize("a,b", [(8, "8"), ("8.0", 8), (" 1e3 ", 1000),
                                 ("True", "true"), ("`fcfs`", "FCFS"), (" 'lru' ", '"lru"')])
def test_same_value_reads_numbers_as_numbers_and_text_loosely(a, b):
    assert B._same_value(a, b)


@pytest.mark.parametrize("a,b", [(8, 9), ("fcfs", "lru"), (None, "x"), ("8", "eight")])
def test_other_values_are_not_the_same(a, b):
    assert not B._same_value(a, b)


def test_same_load_is_only_for_a_load_setting():
    assert B._same_load("load", "x1.5", 1.5)
    assert B._same_load("load xk", "x2", "2.0")
    assert not B._same_load("load", "x1.5", "x2")
    assert not B._same_load("load", "slow", "slow")
    assert not B._same_load("max_num_seqs", "1.5", 1.5)
    assert not B._same_load("one server fewer", 1, 1)


def test_load_reads_json_or_gives_none(tmp_path):
    good = tmp_path / "good.json"
    good.write_text('{"a": 1}', encoding="utf-8")
    bad = tmp_path / "bad.json"
    bad.write_text("{not json", encoding="utf-8")
    raw = tmp_path / "raw.json"
    raw.write_bytes(b"\xff\xfe")
    assert B._load(good) == {"a": 1}
    assert B._load(bad) is None
    assert B._load(raw) is None
    assert B._load(tmp_path / "missing.json") is None
    assert B._load(tmp_path) is None


# --- the binary and lock checks ------------------------------------------------


def _ctx(tmp_path):
    from ascender.investigation.runtime.adapters.base import AdapterContext
    return AdapterContext(target=tmp_path, runs_dir=tmp_path, prep_dir=tmp_path / "prep",
                          env={})


def test_a_probe_that_raises_is_no_binary(tmp_path):
    def boom(ctx):
        raise RuntimeError("probe broke")
    ad = BlisAdapter(binary_probe=boom)
    assert ad._binary(_ctx(tmp_path)) is None
    probs, b = ad._binary_problems({}, _ctx(tmp_path))
    assert b is None
    assert probs == ["no pinned BLIS binary: blis_apparatus_root is not in the machine "
                     "config (set it, then `ascender sim install` builds the binary)"]


def test_a_lock_other_than_the_pin_and_unknown_locks_are_refused(tmp_path, monkeypatch):
    from ascender.sim import facts as F
    binary = tmp_path / "blis"
    binary.write_text("fake", encoding="utf-8")
    monkeypatch.setattr(F, "binary_problems", lambda b, entry=None: [])
    monkeypatch.setattr(F, "pinned_sha256", lambda entry=None: "a" * 64)
    ad = BlisAdapter(binary_probe=lambda ctx: binary)
    ctx = _ctx(tmp_path)
    req = {"body": {"locks": {"blis_binary_sha256": "sha256:" + "A" * 64}}}
    assert ad._binary_problems(req, ctx) == ([], binary)
    req = {"body": {"locks": {"blis_binary_sha256": "sha256:" + "b" * 64,
                              "vllm_ref": "v1", "gpu": "x"}}}
    probs, b = ad._binary_problems(req, ctx)
    assert b == binary
    assert probs == [f"locks.blis_binary_sha256 {'b' * 12} is not the BLIS binary the lock "
                     "pins; only the pinned build may run",
                     "locks: ['gpu', 'vllm_ref'] are not locks of a blis run (only "
                     "blis_binary_sha256)"]


def test_the_binary_s_own_pin_problems_come_first(tmp_path, monkeypatch):
    from ascender.sim import facts as F
    binary = tmp_path / "blis"
    monkeypatch.setattr(F, "binary_problems", lambda b, entry=None: [f"{Path(b).name} differs"])
    monkeypatch.setattr(F, "pinned_sha256", lambda entry=None: "")
    ad = BlisAdapter(binary_probe=lambda ctx: binary)
    probs, _ = ad._binary_problems({"body": {"locks": {}}}, _ctx(tmp_path))
    assert probs == ["blis differs"]

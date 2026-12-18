"""ascender/investigation/sim_check.py: "can the simulator model this
setting?", from BLIS's own field list (issue #209, phase 2).

One of four answers: yes, no, no effect, not established. Unknown is never
"no". A missing or stale field list is no answer at all (NoFacts), never a
guess. KV offload's vLLM fields are "not established" (open question 5). A
router setting needs the pool twin and a value; with none, "not
established". Its answer is `blis run --check` on a copy of the twin with
the change written in, after the twin as it is passes. Made-up facts
(tests/blis_fakes.py) and a fake `blis` only.
"""
from __future__ import annotations

import contextlib
import io
import json
import re
import sys
from pathlib import Path

import pytest

from ascender.investigation import sim_check as S
from ascender.investigation import upstreams as U
from ascender.sim import facts as F
from ascender.sim import runcheck as R
from blis_fakes import (ROUTER_CONFIG, TWIN_SCENARIO, facts_doc, make_fake_blis, make_twin, pin_fake,
                        write_facts)

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture()
def facts():
    return facts_doc()


def ask(setting, facts, **kw):
    return S.check(setting, facts, **kw)


# --- vLLM settings, by BLIS's status -----------------------------------------


def test_modelled_is_yes_with_where_to_write_it(facts):
    r = ask("max_num_seqs", facts)
    assert r["answer"] == S.YES and r["kind"] == "vllm" and r["field"] == "max_num_seqs"
    assert "the scenario's engine: block, as max_num_seqs" in r["why"]
    assert "tested on 8 to 64; 64 to 512" in r["why"]
    assert r["write_as"] == {"in": "engine", "path": "max_num_seqs"}
    assert r["warnings"] == []
    assert r["facts"]["binary_sha256"] == facts["binary_sha256"]


def test_not_modelled_is_no_with_the_blis_issue(facts):
    r = ask("made_up_unmodelled", facts)
    assert r["answer"] == S.NO
    assert "example-org/sim#11" in r["why"]


def test_proven_inert_is_no_effect_with_the_proof(facts):
    r = ask("MADE_UP_PROVEN_ENV", facts)
    assert r["answer"] == S.NO_EFFECT == "no effect"
    assert "made/up/inertness/MADE_UP_PROVEN_ENV.json" in r["why"]
    assert "ruled out" in r["why"]


def test_inert_unproven_is_not_established_with_the_reason(facts):
    r = ask("made_up_unproven", facts)
    assert r["answer"] == S.NOT_ESTABLISHED
    assert "has not proven it" in r["why"] and "made-up note" in r["why"]


def test_a_status_ascender_does_not_know_is_not_established(facts):
    r = ask("made_up_odd", facts)
    assert r["answer"] == S.NOT_ESTABLISHED and "made_up_status" in r["why"]


@pytest.mark.parametrize("text", ["--max-num-seqs", "MAX_NUM_SEQS", "`max_num_seqs`",
                                  "  max-num-seqs ", "'--max-num-seqs'"])
def test_a_flag_or_a_field_name_finds_the_field(facts, text):
    assert ask(text, facts)["field"] == "max_num_seqs"


def test_a_no_flag_finds_its_field(facts):
    assert ask("--no-enable-prefix-caching", facts)["field"] == "enable_prefix_caching"


def test_a_value_outside_the_tested_ones_still_says_yes_with_a_warning(facts):
    r = ask("--max-num-seqs=4", facts)
    assert (r["answer"], r["value"]) == (S.YES, "4")
    assert len(r["warnings"]) == 1
    assert "below 8" in r["warnings"][0] and "8 to 64; 64 to 512 only" in r["warnings"][0]
    r = ask("max_num_seqs", facts, value=4096)
    assert r["answer"] == S.YES and "512 and up" in r["warnings"][0]
    for inside in ("8", "100", "511"):
        assert ask("max_num_seqs", facts, value=inside)["warnings"] == []
    r = ask("enable_prefix_caching", facts, value="False")
    assert r["answer"] == S.YES and "not a value BLIS was tested on (true)" in r["warnings"][0]
    assert ask("enable_prefix_caching", facts, value="TRUE")["warnings"] == []
    assert "not a number" in ask("max_num_seqs", facts, value="lots")["warnings"][0]


def test_a_threshold_closed_below_keeps_its_own_value_in_the_lower_range():
    vc = {"type": "numeric", "covered_classes": [0],
          "thresholds": [{"closed": "below", "value": 8}]}
    assert S.outside_tested(8, vc) is None
    assert "8 and up" in S.outside_tested(9, vc)


def test_where_words_cover_each_place():
    assert S.where_words({"in": "flag", "path": "--x"}) == "the run flag --x"
    assert "environment, as X" in S.where_words({"in": "engine.env", "path": "X"})
    assert "works it out from pool.role" in S.where_words({"in": "derived",
                                                           "from": "pool.role"})
    assert "takes no value" in S.where_words({"in": "none"})
    assert "does not name" in S.where_words(None)


# --- KV offload: not a settled no (open question 5) --------------------------


@pytest.mark.parametrize("name", ["kv_offloading_size", "--kv-offloading-size",
                                  "kv_transfer_config.kv_connector_extra_config"])
def test_kv_offload_fields_are_not_established_not_no(facts, name):
    r = ask(name, facts)
    assert r["answer"] == S.NOT_ESTABLISHED
    assert "Deployment offload block" in r["why"]
    assert "open question 5" in r["why"]


def test_the_kv_offload_rule_is_only_for_not_modelled_fields(facts):
    # kv_connector itself is modelled: the rule leaves it alone.
    assert ask("kv_transfer_config.kv_connector", facts)["answer"] == S.YES
    assert S.is_kv_offload("kv_offloading_backend")
    assert S.is_kv_offload("kv_transfer_config.kv_connector_module_path")
    assert not S.is_kv_offload("made_up_unmodelled")


# --- server counts ------------------------------------------------------------


@pytest.mark.parametrize("text, flag", [
    ("--num-instances", "--num-instances"), ("replicas", "--num-instances"),
    ("server count", "--num-instances"), ("decode servers", "--decode-instances"),
    ("--prefill-instances", "--prefill-instances"),
    ("number of decode replicas", "--decode-instances"),
    ("prefill_instance_count", "--prefill-instances")])
def test_a_server_count_is_yes_with_the_instance_flag(facts, text, flag):
    r = ask(text, facts)
    assert (r["answer"], r["kind"], r["flag"]) == (S.YES, "server-count", flag)


def test_api_server_count_is_the_vllm_field_not_a_server_count(facts):
    r = ask("--api-server-count", facts)
    assert (r["kind"], r["field"]) == ("vllm", "api_server_count")
    assert "the run flag --api-server-count" in r["why"]


# --- router settings ----------------------------------------------------------


@pytest.mark.parametrize("text, path", [
    ("flowControl.priorityBands[0].maxRequests", "flowControl.priorityBands[0].maxRequests"),
    ("epp:made-up-plugin.someParam", "made-up-plugin.someParam"),
    ("router: plugins[1].parameters.x", "plugins[1].parameters.x"),
    ("made-up-scorer.threshold", "made-up-scorer.threshold"),
    ("weight.made-up-scorer", "weight.made-up-scorer")])
def test_a_router_setting_with_no_twin_waits_for_the_twin(facts, text, path):
    r = ask(text, facts)
    assert (r["answer"], r["kind"], r["path"]) == (S.NOT_ESTABLISHED, "router", path)
    assert S.NO_TWIN in r["why"]


@pytest.fixture()
def fake_blis(tmp_path, monkeypatch):
    binary = make_fake_blis(tmp_path / "apparatus")
    ent = pin_fake(monkeypatch, binary)
    log = tmp_path / "blis.log"
    monkeypatch.setenv("FAKE_BLIS_LOG", str(log))
    return {"binary": binary, "facts": facts_doc(sha256=U.blis_lock_sha256(ent)),
            "log": log}

def calls(fake_blis):
    return [json.loads(x) for x in fake_blis["log"].read_text().splitlines()]

def router_ask(fake_blis, twin, text, value):
    return ask(text, fake_blis["facts"], twin=twin, binary=fake_blis["binary"], value=value)

def test_a_router_setting_is_yes_when_blis_accepts_the_changed_twin(tmp_path, fake_blis):
    twin = make_twin(tmp_path / "twin", flags={"--num-instances": 2, "decode-instances": 3})
    before = (twin / "router.yaml").read_text()
    r = router_ask(fake_blis, twin, "flowControl.priorityBands[0].maxRequests", "50")
    assert r["answer"] == S.YES and r["check"]["valid"] and r["baseline_check"]["valid"]
    assert "maxRequests set to 50 in router.yaml" in r["why"]
    assert r["warnings"] == ["made-up warning"]
    base, changed = calls(fake_blis)
    assert base[:5] == ["run", "--scenarios", str(twin), "--scenario", "scenario.yaml"]
    assert base[5:] == ["--num-instances", "2", "--decode-instances", "3", "--check"]
    # The change is checked on a copy of the twin; the twin is never changed.
    assert changed[2] != str(twin) and changed[3:] == base[3:]
    assert not Path(changed[2]).exists()
    assert (twin / "router.yaml").read_text() == before

def test_a_router_setting_is_no_when_blis_refuses_the_change_only(tmp_path, fake_blis):
    twin = make_twin(tmp_path / "twin")
    r = router_ask(fake_blis, twin, "flowControl.priorityBands[0].maxRequests", "refuse-me")
    assert r["answer"] == S.NO and r["baseline_check"]["valid"]
    assert "accepts this pool's twin as it is" in r["why"]
    assert "made-up refusal: bad router value" in r["why"]

def test_a_twin_blis_refuses_as_it_is_is_not_established_not_no(tmp_path, fake_blis):
    """A refusal that has nothing to do with the change (a catalog miss, a
    capacity gate) says nothing about the router setting."""
    twin = make_twin(tmp_path / "twin", scenario=TWIN_SCENARIO + "# fake: refuse\n")
    r = router_ask(fake_blis, twin, "flowControl.priorityBands[0].maxRequests", "50")
    assert r["answer"] == S.NOT_ESTABLISHED and "as it is" in r["why"]
    assert "made-up refusal: bad router file" in r["why"] and "can't be checked" in r["why"]
    assert len(calls(fake_blis)) == 1

@pytest.mark.parametrize("text", ["flowControl.prorityBands[0].maxRequests",
                                  "flowControl.priorityBands[3].maxRequests",
                                  "epp: flowControl.priorityBands[0].maxRequest",
                                  "made-up-scorer.thresh0ld", "epp: weight.nobody-uses-it",
                                  "epp: made-up-picker", "epp: nowhere.atAll"])
def test_a_router_path_the_twin_does_not_have_is_not_established(tmp_path, fake_blis, text):
    twin = make_twin(tmp_path / "twin")
    r = router_ask(fake_blis, twin, text, "-5")
    assert r["answer"] == S.NOT_ESTABLISHED and r["kind"] == "router", r["why"]
    assert "no change to check" in r["why"]
    assert not fake_blis["log"].exists()

def test_a_router_setting_with_no_value_is_not_established(tmp_path, fake_blis):
    r = router_ask(fake_blis, make_twin(tmp_path / "twin"),
                   "flowControl.priorityBands[0].maxRequests", None)
    assert r["answer"] == S.NOT_ESTABLISHED and "give the value" in r["why"]
    assert not fake_blis["log"].exists()

@pytest.mark.parametrize("text, value, want", [
    ("weight.made-up-scorer", "refuse-me", S.NO),           # a scorer's weight
    ("made-up-scorer.threshold", "refuse-me", S.NO),        # a parameter that is there
    ("picker-a.newKnob", "refuse-me", S.NOT_ESTABLISHED),   # not there, not in the index
    ("flowControl.priorityBands[0].maxRequests=refuse-me", None, S.NO)])
def test_where_a_router_change_is_written(tmp_path, fake_blis, text, value, want):
    r = router_ask(fake_blis, make_twin(tmp_path / "twin"), text, value)
    assert r["answer"] == want, r["why"]

def test_a_parameter_blis_s_index_names_may_be_new(tmp_path, fake_blis):
    cfg = ROUTER_CONFIG.replace("  parameters:\n    threshold: 4\n", "")
    r = router_ask(fake_blis, make_twin(tmp_path / "twin", router=cfg),
                   "made-up-scorer.threshold", "refuse-me")
    assert r["answer"] == S.NO, r["why"]

def test_router_places_writes_the_value_where_the_path_says():
    import yaml
    cfg = yaml.safe_load(ROUTER_CONFIG)
    for path in ("flowControl.priorityBands[0].maxRequests", "weight.made-up-scorer",
                 "picker-a.x", "made-up-picker.x"):
        places, why = S.router_places(cfg, path, facts_doc())
        if path.endswith(".x"):
            assert places == [] and why, path
            continue
        assert why is None and len(places) == 1, path
        block, key = places[0]
        block[key] = 7
    assert cfg["flowControl"]["priorityBands"][0]["maxRequests"] == 7
    assert cfg["schedulingProfiles"][0]["plugins"][0]["weight"] == 7

@pytest.mark.parametrize("mark, words", [("broken", "could not run"),
                                         ("garbage", "printed no check document")])
def test_a_twin_check_that_did_not_run_is_not_established(tmp_path, fake_blis, mark, words):
    twin = make_twin(tmp_path / "twin", scenario=TWIN_SCENARIO + f"# fake: {mark}\n")
    r = router_ask(fake_blis, twin, "flowControl.priorityBands[0].maxRequests", "50")
    assert r["answer"] == S.NOT_ESTABLISHED and words in r["why"]

def test_a_twin_with_no_scenario_router_file_or_binary_is_not_established(tmp_path, fake_blis):
    empty = tmp_path / "empty"
    empty.mkdir()
    path = "flowControl.priorityBands[0].maxRequests"
    r = router_ask(fake_blis, empty, path, "50")
    assert r["answer"] == S.NOT_ESTABLISHED and "holds no scenario.yaml" in r["why"]
    r = ask(path, fake_blis["facts"], twin=make_twin(tmp_path / "t"), value="50")
    assert r["answer"] == S.NOT_ESTABLISHED and "pinned BLIS binary" in r["why"]
    r = router_ask(fake_blis, make_twin(tmp_path / "u", scenario="kind: Scenario\n"), path,
                   "50")
    assert r["answer"] == S.NOT_ESTABLISHED and "names no router config file" in r["why"]
    r = router_ask(fake_blis, make_twin(tmp_path / "v", router=None), path, "50")
    assert r["answer"] == S.NOT_ESTABLISHED and "which is not there" in r["why"]
    out = make_twin(tmp_path / "w", scenario="router: {endpoint_picker_config: ../x.yaml}\n")
    (tmp_path / "x.yaml").write_text(ROUTER_CONFIG)
    r = router_ask(fake_blis, out, path, "50")
    assert r["answer"] == S.NOT_ESTABLISHED and "not in the twin" in r["why"]
    assert not fake_blis["log"].exists()

def test_after_a_pin_move_a_router_setting_has_no_answer(tmp_path, fake_blis, monkeypatch):
    """`blis run --check` would run the new binary before the owner's yes on
    the recheck (phase 9): no answer, never "not established"."""
    from ascender import study_tools
    from ascender.sim import check as CK
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "cluster.yaml").write_text("made-up: true\n")
    twin = make_twin(ws / "studies" / "s1" / "twin")
    path = "flowControl.priorityBands[0].maxRequests"
    assert S.held_by_move(twin) is None
    p = CK.log_path(ws)
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"check_id": "made-up-old", "binary_sha256": "e" * 64}) + "\n")
    held = S.held_by_move(twin)
    assert held and "ascender sim recheck" in held
    assert S.held_by_move(twin, ws) == held
    with pytest.raises(S.Held, match="ascender sim recheck"):
        S.check(path, fake_blis["facts"], twin=twin, binary=fake_blis["binary"], value="50",
                held=held)
    # A vLLM field is read from the saved field list: BLIS does not run.
    assert S.check("max_num_seqs", fake_blis["facts"], held=held)["answer"] == S.YES
    facts = write_facts(tmp_path / "f.json", sha256=fake_blis["facts"]["binary_sha256"])
    code, out, err = run_main(monkeypatch, "--facts", str(facts), "--twin", str(twin),
                              "--binary", str(fake_blis["binary"]), "--value", "50", path)
    assert (code, out) == (1, "") and "ascender sim recheck" in err
    monkeypatch.setattr(study_tools, "_blis_binary", lambda: fake_blis["binary"])
    t = study_tools.StudyTools(workspace=ws, environ={S.FACTS_ENV: str(facts)})
    with pytest.raises(study_tools.ToolError, match="ascender sim recheck"):
        t.sim_check(path, value="50", twin=twin)
    assert not fake_blis["log"].exists()


def test_a_twin_check_refuses_a_binary_that_is_not_pinned(tmp_path, facts):
    other = make_fake_blis(tmp_path / "other")
    r = ask("flowControl.priorityBands[0].maxRequests", facts, twin=make_twin(tmp_path / "t"),
            binary=other, value="50")
    assert r["answer"] == S.NOT_ESTABLISHED and "the lock pins" in r["why"]

def test_run_check_flag_args():
    assert R.flag_args({"--a": 1, "b": True}) == ["--a", "1", "--b", "true"]
    assert R.flag_args(None) == []


def test_run_check_refuses_a_document_it_does_not_know(tmp_path, monkeypatch):
    p = tmp_path / "bin" / "blis-odd"
    p.parent.mkdir()
    p.write_text(f"#!{sys.executable}\nprint('[1, 2]')\n")
    p.chmod(0o755)
    pin_fake(monkeypatch, p)
    with pytest.raises(F.FactsError, match="does not know"):
        R.run_check(p, tmp_path, "x.yaml")


# --- no facts, unknown names --------------------------------------------------


def test_no_facts_is_no_answer_and_says_to_run_sim_facts():
    """A setup gap is not BLIS's answer: never "not established", which the
    exits read as "the simulator can't model it"."""
    with pytest.raises(S.NoFacts) as e:
        S.check("max_num_seqs", None, facts_problem="blis-facts.json is missing")
    assert "blis-facts.json is missing" in str(e.value)
    assert "ascender sim facts" in str(e.value)


def test_facts_from_another_binary_are_not_used(tmp_path):
    doc, why = S.load_facts(write_facts(tmp_path / "f.json", sha256="0" * 64))
    assert doc is None and "ascender sim facts" in why
    doc, why = S.load_facts(tmp_path / "none.json")
    assert doc is None and "missing" in why
    doc, why = S.load_facts(write_facts(tmp_path / "g.json"))
    assert why is None and doc["fields"]


def test_an_unknown_name_is_not_established_never_no(facts):
    for text in ("--some-setting-nobody-listed", "a whole sentence about batches", "zzz"):
        r = ask(text, facts)
        assert r["answer"] == S.NOT_ESTABLISHED and r["kind"] is None, text


def test_every_answer_is_one_of_four(facts):
    for f in facts["fields"]:
        assert ask(f["name"], facts)["answer"] in S.ANSWERS
    assert len(S.ANSWERS) == 4


# --- the command --------------------------------------------------------------


def run_main(monkeypatch, *argv, env=None):
    monkeypatch.delenv(S.FACTS_ENV, raising=False)
    for k, v in (env or {}).items():
        monkeypatch.setenv(k, v)
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = S.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def test_the_first_line_is_the_answer(tmp_path, monkeypatch):
    p = write_facts(tmp_path / "f.json")
    for text, want in (("max_num_seqs", "yes"), ("made_up_unmodelled", "no"),
                       ("MADE_UP_PROVEN_ENV", "no effect"), ("zzz", "not established")):
        code, out, _ = run_main(monkeypatch, "--facts", str(p), "--", text)
        assert (code, out.splitlines()[0]) == (0, want)
    _, out, _ = run_main(monkeypatch, "--facts", str(p), "--value", "2", "max_num_seqs")
    assert "  warning: 2 is in the range below 8" in out


def test_json_and_facts_from_the_environment(tmp_path, monkeypatch):
    p = write_facts(tmp_path / "f.json")
    code, out, _ = run_main(monkeypatch, "--json", "max_num_seqs", env={S.FACTS_ENV: str(p)})
    assert code == 0 and json.loads(out)["answer"] == "yes"


def test_missing_facts_give_no_answer_and_exit_1(tmp_path, monkeypatch):
    code, out, err = run_main(monkeypatch, "--facts", str(tmp_path / "none.json"),
                              "max_num_seqs")
    assert (code, out) == (1, "")
    assert "no answer" in err and "ascender sim facts" in err


def test_an_empty_setting_is_exit_2(monkeypatch):
    assert run_main(monkeypatch, "  ")[0] == 2


def test_imports_nothing_that_talks_to_a_network():
    text = (ROOT / "ascender" / "investigation" / "sim_check.py").read_text()
    for mod in ("socket", "urllib", "http", "requests", "subprocess"):
        assert not re.search(rf"^\s*(import|from)\s+{mod}\b", text, re.M), mod

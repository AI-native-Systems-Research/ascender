"""Phase 1 step 8: the rule pack reads each pool's alert levels and
baselines from the workspace, never from its rule files.

Checked: the rule files hold no per-pool fact (lint refuses one); with the
test workspace's values the rules are exactly as before; a rule the pool does
not fit asks nothing and says so; off and blind are skipped with the
fitting's why; a missing fitting or baselines file stops the run naming it;
the model comes from cluster.yaml. A fact missing inside an entry is never
read as "fine": an "on" rule with no levels key is not run, and drift with
no baseline entry is unknown.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml
from .conftest import (CONFIG_PATH, EMPTY, RULES_DIR, TEST_BASELINES, TEST_FITTING,
                      TEST_OTHER_EPPS, TEST_SCOPE, FakeProm, cache_for, run_rules, vec, vecs,
                      write_cluster)

ONE = """\
cluster_id: zz
pools:
  - id: zz-pool
    namespace: zz-ns
    model: zz-org/zz-model
epps:
  - {name: zz-epp, pool: zz-pool, role: active}
"""


def _dry_run(cluster: Path, capsys) -> tuple[int, str, str]:
    code = run_rules.main(["run", "--rules-dir", str(RULES_DIR), "--config", str(CONFIG_PATH),
                           "--cluster", str(cluster), "--dry-run", "--no-state"])
    out = capsys.readouterr()
    return code, out.out, out.err


def test_no_rule_file_holds_a_per_pool_fact():
    for path in sorted(RULES_DIR.glob("*.yaml")):
        for raw in yaml.safe_load(path.read_text(encoding="utf-8")):
            assert not set(raw) & set(run_rules.WORKSPACE_FIELDS), (path.name, raw["id"])


def test_lint_refuses_a_level_or_baseline_written_in_a_rule_file(tmp_path):
    rules = tmp_path / "pack-rules"
    rules.mkdir()
    (rules / "00-x.yaml").write_text(
        "- id: zz-r\n  title: t\n  family: sanity\n  query: 'vector(1)'\n  unit: count\n"
        "  confidence: high\n  explain: x\n  warn_above: 5\n  baseline: 3\n", encoding="utf-8")
    with pytest.raises(run_rules.LintError, match="warn_above, baseline are per-pool"):
        run_rules.load_rules(rules)


def test_the_test_workspace_gives_its_levels_and_baselines(rules):
    by_id = {r.id: r for r in rules}
    r = by_id["epp-ready-endpoints"]
    assert (r.warn_below, r.crit_below, r.baseline, r.baseline_date) == (38.0, 30.0, 40.0,
                                                                          "2026-10-01")
    assert r.threshold_source == "hand_picked" and r.threshold_note.endswith("below 30.")
    assert by_id["prefill-kv-imbalance"].saturation_threshold == 0.6
    assert by_id["preemptions"].expect_zero is True
    assert by_id["prom-reachable"].baseline_date == "2026-10-01"
    assert by_id["running-requests-cv"].baseline is None          # none, never 0
    assert all(r.fit_code is None for r in rules)                 # every rule is fitted on


def test_a_rule_the_pool_does_not_fit_asks_nothing_and_says_so(tmp_path, capsys):
    cluster = write_cluster(tmp_path / "cluster.yaml", ONE)
    fitted = yaml.safe_load((tmp_path / "rules" / "fitted.yaml").read_text())
    del fitted["pools"]["zz-pool"]["rules"]["preemptions"]
    fitted["pools"]["zz-pool"]["rules"]["corrupted-requests"]["state"] = "off"
    fitted["pools"]["zz-pool"]["rules"]["admission-rejections"] = {
        "state": "blind", "why": "frozen at zero here"}
    (tmp_path / "rules" / "fitted.yaml").write_text(yaml.safe_dump(fitted), encoding="utf-8")
    code, out, _err = _dry_run(cluster, capsys)
    assert code == run_rules.EXIT_OK
    block = out.split("# preemptions ", 1)[1].split("\n# ", 1)[0]
    assert "not run for this pool: rule preemptions is not fitted for pool zz-pool" in block
    assert "value[" not in block and "guard[" not in block

    cluster_obj = run_rules.core_scope.load_cluster(cluster)
    fitting, baselines = run_rules.load_pool_facts(cluster_obj, "zz-pool")
    scope = run_rules.core_scope.pool_scope(cluster_obj, "zz-pool")
    loaded = {r.id: r for r in run_rules.load_rules(RULES_DIR, scope, fitting=fitting,
                                                     baselines=baselines)}
    cache = run_rules.QueryCache(None, 1.0)
    v = run_rules.evaluate_rule(loaded["preemptions"], cache, {})
    assert (v.verdict, v.skipped_reason) == ("stopped", run_rules.STOP_NOT_FITTED)
    v = run_rules.evaluate_rule(loaded["corrupted-requests"], cache, {})
    assert (v.verdict, v.skipped_reason) == ("skipped", "fitted_off")
    v = run_rules.evaluate_rule(loaded["admission-rejections"], cache, {})
    assert (v.verdict, v.skipped_reason) == ("skipped", "fitted_blind")
    assert "frozen at zero here" in v.explain


@pytest.mark.parametrize("missing", ["rules/fitted.yaml", "baselines/zz-pool/rule-pack.yaml"])
def test_a_missing_fitting_or_baselines_file_stops_the_run_naming_it(tmp_path, capsys, missing):
    cluster = write_cluster(tmp_path / "cluster.yaml", ONE)
    (tmp_path / missing).unlink()
    code, _out, err = _dry_run(cluster, capsys)
    assert code == run_rules.EXIT_CONFIG
    assert missing in err
    lint = run_rules.main(["lint", "--rules-dir", str(RULES_DIR), "--cluster", str(cluster)])
    assert lint == run_rules.EXIT_CONFIG


def test_a_pool_missing_from_the_fitting_is_refused_not_borrowed(tmp_path, capsys):
    cluster = write_cluster(tmp_path / "cluster.yaml", ONE)
    fitted = yaml.safe_load((tmp_path / "rules" / "fitted.yaml").read_text())
    fitted["pools"] = {"other-pool": fitted["pools"]["zz-pool"]}
    (tmp_path / "rules" / "fitted.yaml").write_text(yaml.safe_dump(fitted), encoding="utf-8")
    code, _out, err = _dry_run(cluster, capsys)
    assert code == run_rules.EXIT_CONFIG
    assert "pool 'zz-pool' is not fitted" in err


def test_a_fitting_for_a_rule_the_pack_lacks_is_a_note_not_an_error(tmp_path, capsys):
    cluster = write_cluster(tmp_path / "cluster.yaml", ONE)
    fitted = yaml.safe_load((tmp_path / "rules" / "fitted.yaml").read_text())
    fitted["pools"]["zz-pool"]["rules"]["zz-gone"] = {"state": "on", "why": "an old rule"}
    (tmp_path / "rules" / "fitted.yaml").write_text(yaml.safe_dump(fitted), encoding="utf-8")
    assert run_rules.main(["lint", "--rules-dir", str(RULES_DIR), "--cluster", str(cluster)]) == 0
    assert "zz-gone" in capsys.readouterr().err


def test_rule_hashes_cover_the_fitting(tmp_path):
    """A rule's hash with its fitting added equals the hash of the same rule
    written with its levels, and moves when a level moves."""
    from .conftest import TEST_SCOPE
    before = run_rules.rule_definition_hashes(RULES_DIR, TEST_SCOPE, TEST_FITTING, TEST_BASELINES)
    doc = json.loads(json.dumps(TEST_FITTING.as_dict()))
    doc["rules"]["epp-ready-endpoints"]["warn_below"] = 61
    rules = {rid: {"state": body.pop("state"), "why": body.pop("why"),
                   **{k: body.pop(k) for k in ("threshold_source", "threshold_note") if k in body},
                   "levels": body}
             for rid, body in doc["rules"].items()}
    moved = run_rules.core_facts.fitting_from_dict(
        {"schema": "fitted/1", "pools": {TEST_SCOPE.pool_id: {"rules": rules}}}, TEST_SCOPE.pool_id)
    after = run_rules.rule_definition_hashes(RULES_DIR, TEST_SCOPE, moved, TEST_BASELINES)
    assert {k for k in before if before[k] != after[k]} == {"epp-ready-endpoints"}


def test_the_model_comes_from_cluster_yaml():
    cluster = run_rules.core_scope.cluster_from_dict(yaml.safe_load(ONE))
    assert run_rules.pool_model(cluster, "zz-pool") == "zz-org/zz-model"
    assert not hasattr(run_rules, "MODEL")


# --------------------------------------------------------------------------- #
# A fact missing inside an entry is never "fine"
# --------------------------------------------------------------------------- #


def _fitting_without(rule_id: str, *, levels: object = "drop"):
    """The test pool's fitting with one rule's `levels` key dropped (or set
    to `levels`), as a fitted.yaml would hold it."""
    doc = json.loads(json.dumps(TEST_FITTING.as_dict()))
    rules = {}
    for rid, body in doc["rules"].items():
        entry = {"state": body.pop("state"), "why": body.pop("why"),
                 **{k: body.pop(k) for k in ("threshold_source", "threshold_note") if k in body},
                 "levels": body}
        if rid == rule_id:
            if levels == "drop":
                del entry["levels"]
            else:
                entry["levels"] = levels
        rules[rid] = entry
    return run_rules.core_facts.fitting_from_dict(
        {"schema": "fitted/1", "pools": {TEST_FITTING.pool_id: {"rules": rules}}},
        TEST_FITTING.pool_id, source="fitted.yaml")


def _baselines_without(rule_id: str):
    doc = TEST_BASELINES.as_dict()
    rules = {rid: body for rid, body in doc["rules"].items() if rid != rule_id}
    return run_rules.core_facts.baselines_from_dict(
        {"schema": "baselines/1", "pool": TEST_BASELINES.pool_id, "rules": rules},
        TEST_BASELINES.pool_id, source="rule-pack.yaml")


def _template(rule_id: str):
    return next(r for r in run_rules.load_rules(RULES_DIR) if r.id == rule_id)


@pytest.mark.parametrize("levels", ["drop", None])
def test_an_on_rule_whose_levels_are_missing_is_not_run(levels):
    """Missing levels would judge the rule `info`, and a warn (a day's share
    above 0.01, say) would go unseen. The rule stops and says what to write."""
    rule = run_rules.fit_rule(_template("capacity-waiting-share-of-day"),
                              _fitting_without("capacity-waiting-share-of-day", levels=levels),
                              TEST_BASELINES)
    assert rule.fit_code == run_rules.STOP_NOT_FITTED
    assert "gives no levels" in rule.fit_reason and "levels: {}" in rule.fit_reason
    assert "fitted.yaml: pools.maple.rules.capacity-waiting-share-of-day" in rule.fit_reason
    v = run_rules.evaluate_rule(rule, cache_for(FakeProm()), {})
    assert v.verdict == "stopped" and "gives no levels" in v.explain


def test_levels_written_empty_on_purpose_mean_the_rule_only_reports():
    fit = TEST_FITTING.rule("latency-predictor-absent")
    assert fit.levels_given and dict(fit.levels) == {}
    rule = run_rules.fit_rule(_template("latency-predictor-absent"), TEST_FITTING,
                              TEST_BASELINES)
    assert rule.fit_code is None and not rule.has_thresholds()
    assert run_rules.apply_thresholds(rule, 3.0) == "info"


def test_drift_is_unknown_when_the_pool_has_no_baseline_entry():
    """vllm-prefix-cache-hit-rate checks drift (5%). With its baseline entry
    gone, drift is unknown (None), not "no drift" (False)."""
    gone = run_rules.fit_rule(_template("vllm-prefix-cache-hit-rate"), TEST_FITTING,
                              _baselines_without("vllm-prefix-cache-hit-rate"))
    assert gone.baseline is None and gone.baseline_missing
    assert run_rules.compute_drift(gone, 0.2, gone.baseline) == (None, None)
    kept = run_rules.fit_rule(_template("vllm-prefix-cache-hit-rate"), TEST_FITTING,
                              TEST_BASELINES)
    assert not kept.baseline_missing
    assert run_rules.compute_drift(kept, 0.2, kept.baseline)[1] is True


def test_a_baseline_written_null_on_purpose_is_not_missing():
    """No baseline was recorded for running-requests-cv; the baselines file
    says so with `baseline: null`. Its drift stays unchecked, as before."""
    assert TEST_BASELINES.rule("running-requests-cv") is not None
    rule = run_rules.fit_rule(_template("running-requests-cv"), TEST_FITTING, TEST_BASELINES)
    assert rule.baseline is None and not rule.baseline_missing
    assert run_rules.compute_drift(rule, 1.21, None) == (None, False)


def test_an_early_baseline_is_judged_as_usual_and_the_verdict_says_it_is_early():
    """Owner, 2026-12-09: drift on an early baseline opens findings like any
    other; the verdict says the baseline is early so the finding can."""
    doc = TEST_BASELINES.as_dict()
    doc["rules"]["vllm-prefix-cache-hit-rate"]["baseline_days"] = 2
    early = run_rules.core_facts.baselines_from_dict(
        {"schema": "baselines/1", "pool": TEST_BASELINES.pool_id, "rules": doc["rules"]},
        TEST_BASELINES.pool_id, source="rule-pack.yaml")
    rule = run_rules.fit_rule(_template("vllm-prefix-cache-hit-rate"), TEST_FITTING, early)
    assert rule.baseline_early == "from 2 day(s)"
    assert run_rules.compute_drift(rule, 0.2, rule.baseline)[1] is True
    v = run_rules.evaluate_rule(rule, cache_for(FakeProm()), {})
    assert v.to_json()["baseline_early"] == "from 2 day(s)"
    plain = run_rules.fit_rule(_template("vllm-prefix-cache-hit-rate"), TEST_FITTING,
                               TEST_BASELINES)
    assert plain.baseline_early is None
    assert "baseline_early" not in run_rules.evaluate_rule(
        plain, cache_for(FakeProm()), {}).to_json()


def test_a_by_label_rule_with_no_baseline_entry_has_unknown_drift():
    rule = run_rules.bind_rule(
        run_rules.fit_rule(_template("cached-by-source-tier-mix"), TEST_FITTING,
                           _baselines_without("cached-by-source-tier-mix")),
        TEST_SCOPE, other_epps=TEST_OTHER_EPPS)
    prom = FakeProm({
        "absent_over_time(vllm:prompt_tokens_cached_by_source_total": EMPTY,
        "sum by(source)": vecs([("device", 17.0)], "source"),
        "sum(rate(vllm:prompt_tokens_cached_by_source_total": vec(17.0),
    })
    v = run_rules.evaluate_rule(rule, cache_for(prom), {})
    assert v.drift_exceeded is None
    assert [s["drift_exceeded"] for s in v.sub_verdicts] == [None]


def test_made_up_pools_get_their_own_fitting_not_one_shared_mapping(tmp_path):
    two = ONE + "  - id: zz-two\n    namespace: zz-ns2\n"
    two = two.replace("epps:\n", "").replace(
        "  - {name: zz-epp, pool: zz-pool, role: active}\n", "")
    two += "epps:\n  - {name: zz-epp, pool: zz-pool, role: active}\n" \
           "  - {name: zz-epp2, pool: zz-two, role: active}\n"
    write_cluster(tmp_path / "cluster.yaml", two)
    text = (tmp_path / "rules" / "fitted.yaml").read_text(encoding="utf-8")
    assert "&id" not in text and "*id" not in text
    doc = yaml.safe_load(text)
    assert set(doc["pools"]) == {"zz-pool", "zz-two"}
    doc["pools"]["zz-pool"]["rules"]["preemptions"]["state"] = "off"
    assert doc["pools"]["zz-two"]["rules"]["preemptions"]["state"] == "on"


# --------------------------------------------------------------------------- #
# One bad fit entry stops only its rule (issue #13)
# --------------------------------------------------------------------------- #


def _fitting_with(rule_id: str, entry: object):
    """The test pool's fitting with one rule's entry replaced wholesale, as a
    fitted.yaml would hold it."""
    doc = json.loads(json.dumps(TEST_FITTING.as_dict()))
    rules = {}
    for rid, body in doc["rules"].items():
        base = {"state": body.pop("state"), "why": body.pop("why"),
                **{k: body.pop(k) for k in ("threshold_source", "threshold_note") if k in body},
                "levels": body}
        rules[rid] = entry if rid == rule_id else base
    return run_rules.core_facts.fitting_from_dict(
        {"schema": "fitted/1", "pools": {TEST_FITTING.pool_id: {"rules": rules}}},
        TEST_FITTING.pool_id, source="fitted.yaml")


@pytest.mark.parametrize("entry, complaint", [
    # The shape #9 and #12 wrote: a threshold_source with nothing to describe.
    ({"state": "on", "why": "w", "levels": {}, "threshold_source": "hand_picked",
      "threshold_note": "a guess"}, "no alert levels"),
    ({"state": "on", "why": "w", "levels": {"warn_above": 5}}, "no `threshold_source`"),
    ({"state": "on", "why": "w", "levels": {"warn_above": 5}, "threshold_source": "vibes",
      "threshold_note": "x"}, "not one of"),
    ({"state": "on", "why": "w", "levels": {"warn_above": 5}, "threshold_source": "measured"},
     "requires a `threshold_note`"),
    ({"state": "on", "why": "w", "levels": {"warn_above": 9, "crit_above": 2},
      "threshold_source": "hand_picked", "threshold_note": "x"}, "must be <="),
])
def test_a_bad_fit_entry_stops_only_that_rule(entry, complaint):
    """Issue #13 (found while reviewing #9): a fitted.yaml entry that fails
    the fit lint stops only its rule, stopped with a reason that says what to
    write — the same shape as a rule that is `on` with no levels. Before, one
    bad entry failed the whole lint and the pool got no verdicts at all."""
    fitting = _fitting_with("corrupted-requests", entry)
    rule = run_rules.fit_rule(_template("corrupted-requests"), fitting, TEST_BASELINES)
    assert rule.fit_code == run_rules.STOP_BAD_FIT_ENTRY
    assert complaint in rule.fit_reason, rule.fit_reason
    assert "fitted.yaml: pools.maple.rules.corrupted-requests" in rule.fit_reason
    v = run_rules.evaluate_rule(rule, cache_for(FakeProm()), {})
    assert (v.verdict, v.skipped_reason) == ("stopped", run_rules.STOP_BAD_FIT_ENTRY)
    assert complaint in v.explain and "No question was sent" in v.explain
    # The pool's other rules are untouched: still fitted, still judged.
    other = run_rules.fit_rule(_template("preemptions"), fitting, TEST_BASELINES)
    assert other.fit_code is None and other.warn_above == 0


def test_one_bad_fit_entry_no_longer_stops_the_whole_pool(tmp_path, capsys):
    """The bug itself (issue #13): with one bad entry, `run` printed
    'lint FAILED ... nothing ran' and exited 8, so the pool got no verdicts
    and the day's snapshot left it out. Now the run proceeds; only the bad
    rule is stopped, and its dry-run block says why."""
    cluster = write_cluster(tmp_path / "cluster.yaml", ONE)
    fitted = yaml.safe_load((tmp_path / "rules" / "fitted.yaml").read_text())
    fitted["pools"]["zz-pool"]["rules"]["corrupted-requests"] = {
        "state": "on", "why": "written by a tool", "levels": {},
        "threshold_source": "hand_picked", "threshold_note": "a guess"}
    (tmp_path / "rules" / "fitted.yaml").write_text(yaml.safe_dump(fitted), encoding="utf-8")
    code, out, err = _dry_run(cluster, capsys)
    assert code == run_rules.EXIT_OK, err
    block = out.split("# corrupted-requests ", 1)[1].split("\n# ", 1)[0]
    assert "not run for this pool" in block and "no alert levels" in block
    assert "value[" not in block and "guard[" not in block
    other = out.split("# preemptions ", 1)[1].split("\n# ", 1)[0]
    assert "value[" in other or "guard[" in other


def test_lint_says_so_when_a_fit_entry_does_not_lint(tmp_path):
    """`lint --cluster` and the run's log must not read as 'all fitted fine':
    the stopped rule is a warning, loud enough to be missed by nobody, while
    the pass itself stays ok (the pool's other rules still run)."""
    cluster = write_cluster(tmp_path / "cluster.yaml", ONE)
    fitted = yaml.safe_load((tmp_path / "rules" / "fitted.yaml").read_text())
    fitted["pools"]["zz-pool"]["rules"]["corrupted-requests"]["levels"] = {}
    (tmp_path / "rules" / "fitted.yaml").write_text(yaml.safe_dump(fitted), encoding="utf-8")
    cluster_obj = run_rules.core_scope.load_cluster(cluster)
    fitting, baselines = run_rules.load_pool_facts(cluster_obj, "zz-pool")
    result = run_rules._lint_pass(RULES_DIR, fitting=fitting, baselines=baselines)
    assert result["ok"], result["errors"]
    assert any("entry for rule corrupted-requests does not lint" in w
               for w in result["warnings"]), result["warnings"]
    by_id = {r.id: r for r in result["fitted"]}
    assert by_id["corrupted-requests"].fit_code == run_rules.STOP_BAD_FIT_ENTRY
    assert by_id["preemptions"].fit_code is None


def test_a_broken_rule_file_still_fails_the_whole_pass(tmp_path):
    """The other half of the decision (issue #13): a broken template is a
    code bug, so an error in the pack's own rule files still fails the whole
    lint and nothing runs."""
    rules = tmp_path / "pack-rules"
    rules.mkdir()
    (rules / "00-x.yaml").write_text(
        "- id: zz-r\n  title: t\n  family: sanity\n  unit: count\n  confidence: high\n"
        "  explain: x\n  query: 'max(llm_d_epp_request_total)'\n", encoding="utf-8")
    result = run_rules._lint_pass(rules, fitting=TEST_FITTING, baselines=TEST_BASELINES)
    assert not result["ok"]
    assert any("L1" in e for e in result["errors"]), result["errors"]


# --------------------------------------------------------------------------- #
# A rule renamed in the pack before the workspace's files were
# --------------------------------------------------------------------------- #

def _renamed(rule_id: str, new_id: str):
    import dataclasses
    return dataclasses.replace(_template(rule_id), id=new_id, old_ids=(rule_id,))


def test_a_renamed_rule_reads_its_old_entries_and_says_so():
    """The pack renames a rule; the workspace still fits it under the old ID.
    The rule keeps its levels and baseline (nothing is "not fitted"), and the
    run says which entry to rename. Adapt and report, never break."""
    new = _renamed("vllm-prefix-cache-hit-rate", "zz-renamed-hit-rate")
    fitted = run_rules.fit_rule(new, TEST_FITTING, TEST_BASELINES)
    same = run_rules.fit_rule(_template("vllm-prefix-cache-hit-rate"), TEST_FITTING,
                              TEST_BASELINES)
    assert fitted.fit_code is None
    assert (fitted.baseline, fitted.baseline_drift_warn_pct, fitted.threshold_source) == (
        same.baseline, same.baseline_drift_warn_pct, same.threshold_source)
    assert run_rules.unknown_fitted_rules([new], TEST_FITTING) == [
        rid for rid in TEST_FITTING.rules if rid != "vllm-prefix-cache-hit-rate"]
    assert run_rules.renamed_fact_entries([new], TEST_FITTING, TEST_BASELINES) == [
        (TEST_FITTING.source, "vllm-prefix-cache-hit-rate", "zz-renamed-hit-rate"),
        (TEST_BASELINES.source, "vllm-prefix-cache-hit-rate", "zz-renamed-hit-rate")]


def test_an_entry_under_the_new_id_wins_and_nothing_is_reported():
    new = _renamed("vllm-prefix-cache-hit-rate", "epp-ready-endpoints")
    fitted = run_rules.fit_rule(new, TEST_FITTING, TEST_BASELINES)
    assert fitted.baseline == 40.0          # epp-ready-endpoints' own baseline
    assert run_rules.renamed_fact_entries([new], TEST_FITTING, TEST_BASELINES) == []


def test_the_run_warns_about_an_entry_under_an_old_id(tmp_path):
    rules = tmp_path / "pack-rules"
    shutil.copytree(RULES_DIR, rules)
    path = rules / "30-waste.yaml"
    text = path.read_text(encoding="utf-8")
    assert text.count("- id: preemptions\n") == 1
    path.write_text(text.replace("- id: preemptions\n",
                                 "- id: zz-preemptions\n  old_ids: [preemptions]\n"),
                    encoding="utf-8")
    result = run_rules._lint_pass(rules, fitting=TEST_FITTING, baselines=TEST_BASELINES)
    assert result["ok"], result["errors"]
    assert any("keeps rule zz-preemptions under its old ID preemptions" in w
               for w in result["warnings"]), result["warnings"]
    assert not any("fits rule(s)" in w and "preemptions" in w for w in result["warnings"])
    rule = next(r for r in result["fitted"] if r.id == "zz-preemptions")
    assert rule.fit_code is None


def test_lint_refuses_an_old_id_that_is_a_rule_in_the_pack(tmp_path):
    rules = tmp_path / "pack-rules"
    shutil.copytree(RULES_DIR, rules)
    path = rules / "30-waste.yaml"
    text = path.read_text(encoding="utf-8")
    path.write_text(text.replace("- id: preemptions\n",
                                 "- id: preemptions\n  old_ids: [prom-reachable]\n"),
                    encoding="utf-8")
    errors, _checks = run_rules.lint_rules(run_rules.load_rules(rules))
    assert any("old_ids names 'prom-reachable'" in e for e in errors), errors


def test_a_pool_with_every_rule_off_says_it_has_nothing_to_ask(tmp_path, capsys):
    """Issue 415: no question at all, so the dry run says why. The recorder
    takes an empty list only with that line."""
    cluster = write_cluster(tmp_path / "cluster.yaml", ONE)
    fitted = yaml.safe_load((tmp_path / "rules" / "fitted.yaml").read_text())
    rules = fitted["pools"]["zz-pool"]["rules"]
    for rid in rules:
        rules[rid] = {"state": "off", "why": "made up"}
    (tmp_path / "rules" / "fitted.yaml").write_text(yaml.safe_dump(fitted), encoding="utf-8")
    code, out, _err = _dry_run(cluster, capsys)
    assert code == run_rules.EXIT_OK
    assert "value[" not in out and "guard[" not in out
    assert "\n# nothing to ask: no rule runs for this pool (" in out


def test_a_pool_with_a_rule_on_prints_no_nothing_to_ask_line(tmp_path, capsys):
    cluster = write_cluster(tmp_path / "cluster.yaml", ONE)
    code, out, _err = _dry_run(cluster, capsys)
    assert code == run_rules.EXIT_OK
    assert "value[" in out and "# nothing to ask" not in out

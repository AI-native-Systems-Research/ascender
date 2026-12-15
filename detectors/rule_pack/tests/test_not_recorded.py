"""Phase 1 step 11: from a snapshot, a question with no saved reply is its
own loud result, everywhere in the output. Never zero, never empty, never a
silent skip, never "not collected" (that means the metric is absent).

Made-up snapshots: the fixture cluster's canned replies with one question
left out (test_snapshot_mode.write_snapshot).
"""

from __future__ import annotations

import json

import pytest
from .conftest import run_rules
from .test_snapshot_mode import DAY, MOMENT, _run, no_network, write_snapshot  # noqa: F401

NOT_RECORDED = run_rules.NOT_RECORDED_TEXT


def _keys(fixtures_dir, *needles: str) -> list[str]:
    """Every fixture question text that holds all the needles. One question
    may be spelled with two spacings (two rules ask it); drop them all."""
    canned = json.loads((fixtures_dir / "queries.json").read_text(encoding="utf-8"))
    hits = [k for k in canned if all(n in k for n in needles)]
    assert hits
    return hits


def _key(fixtures_dir, *needles: str) -> str:
    hits = _keys(fixtures_dir, *needles)
    assert len(hits) == 1, hits
    return hits[0]


def _snapshot_run(tmp_path, fixtures_dir, *drop, extra=()):
    snap = write_snapshot(tmp_path / DAY, fixtures_dir, drop=drop)
    out = tmp_path / "v.json"
    code = _run("--from-snapshot", str(snap), "--out", str(out), "--no-state", *extra)
    return code, json.loads(out.read_text(encoding="utf-8"))


def by_id(doc):
    return {v["id"]: v for v in doc["verdicts"]}


def test_a_missing_value_reply_is_its_own_verdict(tmp_path, fixtures_dir, no_network, capsys):
    key = _key(fixtures_dir, "vllm:num_preemptions_total{", "increase(")
    code, doc = _snapshot_run(tmp_path, fixtures_dir, key)
    v = by_id(doc)["preemptions"]
    assert v["verdict"] == "not_recorded" == v["raw_verdict"]
    assert v["value"] is None and v["value_fmt"] == NOT_RECORDED
    assert v["error"]["reason"] == "reply_not_recorded"
    assert v["replies_not_recorded"] == ["preemptions/value[value]"]
    assert "reply not recorded" in v["explain"] and "not a fact about the pool" in v["explain"]
    assert doc["counts"]["not_recorded"] == 1
    # Listed once for the run, under the label that asked it first (another
    # rule's corroborate value here); each rule names its own.
    assert [i for i in doc["replies_not_recorded"] if i["query"] == key] == [
        {"label": "prefill-kv-imbalance/corroborate[preemptions]", "query": key, "moment": MOMENT}]
    assert "prefill-kv-imbalance/corroborate[preemptions]" in by_id(doc)[
        "prefill-kv-imbalance"]["replies_not_recorded"]
    assert code == run_rules.EXIT_DEGRADED
    captured = capsys.readouterr()
    assert "1 not recorded" in captured.out
    assert "reply not recorded" in captured.err


def test_a_missing_guard_reply_is_not_recorded_not_an_error(tmp_path, fixtures_dir, no_network):
    key = _key(fixtures_dir, "absent_over_time(vllm:num_preemptions_total")
    _code, doc = _snapshot_run(tmp_path, fixtures_dir, key)
    v = by_id(doc)["preemptions"]
    assert v["verdict"] == "not_recorded"
    assert v["replies_not_recorded"] == ["preemptions/guard[0]"]


def test_a_missing_corroborate_reply_is_named_not_hidden(tmp_path, fixtures_dir, no_network):
    """Before: an unanswered corroborate question read "not collected", the
    same words as a metric nobody collects."""
    from . import conftest
    rule = run_rules.load_rules(run_rules.Path(__file__).parent.parent / "rules",
                                conftest.TEST_SCOPE, fitting=conftest.TEST_FITTING,
                                baselines=conftest.TEST_BASELINES)
    nixl = next(r for r in rule if r.id == "nixl-kv-expired-reqs")
    name, query = next(iter(nixl.corroborate.items()))
    key = run_rules._normalize_query(run_rules.substitute_lookback(query, nixl.lookback))
    code, doc = _snapshot_run(tmp_path, fixtures_dir, key)
    v = by_id(doc)["nixl-kv-expired-reqs"]
    assert v["verdict"] not in {"not_recorded", "error"}  # the rule is still judged
    entry = v["corroborate"][name]
    assert entry["value"] is None and entry["value_fmt"] == NOT_RECORDED
    assert entry["reply_not_recorded"] is True
    assert f"nixl-kv-expired-reqs/corroborate[{name}]" in v["replies_not_recorded"]
    assert any(i["query"] == key for i in doc["replies_not_recorded"])
    assert code == run_rules.EXIT_DEGRADED


def test_a_missing_downgrade_reply_keeps_the_warning_full_and_says_so(tmp_path, fixtures_dir,
                                                                       no_network):
    """The pool-saturation downgrade question: with its reply missing the
    warning stays at full strength, and the output says the reply was
    missing (not "saturation metric absent")."""
    # With every reply there, prefill-kv-imbalance is crit, downgraded to warn.
    _code, full = _snapshot_run(tmp_path / "a", fixtures_dir)
    before = by_id(full)["prefill-kv-imbalance"]
    assert before["raw_verdict"] == "crit" and before["verdict"] == "warn"
    assert before["downgrade_applied"] is True

    keys = _keys(fixtures_dir, "quantile_over_time(0.99", "pool_saturation")
    code, doc = _snapshot_run(tmp_path / "b", fixtures_dir, *keys)
    v = by_id(doc)["prefill-kv-imbalance"]
    assert v["verdict"] == v["raw_verdict"] == "crit"  # full strength
    assert v["downgrade_applied"] is False
    assert v["downgrade_blocked_reason"].startswith("saturation reply not recorded")
    assert "prefill-kv-imbalance/downgrade_saturation" in v["replies_not_recorded"]
    assert any(i["query"] in keys for i in doc["replies_not_recorded"])
    # The same text is pool-saturation-present's value: that rule is not judged.
    assert by_id(doc)["pool-saturation-present"]["verdict"] == "not_recorded"
    assert code == run_rules.EXIT_DEGRADED


def test_a_missing_traffic_reply_stops_the_epp_rules_and_says_why(tmp_path, fixtures_dir,
                                                                   no_network):
    # No traffic reply in either form: the legacy text is asked, and missed.
    keys = (run_rules.core_traffic.TRAFFIC_QUERY, run_rules.core_traffic.POD_TRAFFIC_QUERY)
    _code, doc = _snapshot_run(tmp_path, fixtures_dir, *keys)
    block = doc["header"]["traffic"]
    assert block["status"] == "unknown" and block["epp_rules_stopped"] is True
    assert any("reply not recorded" in r for r in block["reasons"])
    assert any(i["label"] == "traffic_check.request_total" for i in doc["replies_not_recorded"])
    assert by_id(doc)["epp-ready-endpoints"]["verdict"] == "stopped"


def test_a_missing_buildinfo_is_listed(tmp_path, fixtures_dir, no_network):
    snap = write_snapshot(tmp_path / DAY, fixtures_dir)
    lines = (snap / "replies" / "replies.jsonl").read_text().splitlines()
    (snap / "replies" / "replies.jsonl").write_text(
        "\n".join(l for l in lines if '"_buildinfo"' not in l) + "\n")
    out = tmp_path / "v.json"
    _run("--from-snapshot", str(snap), "--out", str(out), "--no-state")
    doc = json.loads(out.read_text(encoding="utf-8"))
    assert doc["run"]["prom_build"] is None
    assert {"label": "_buildinfo", "query": "", "moment": MOMENT} in doc["replies_not_recorded"]


def test_nothing_missing_means_an_empty_list(tmp_path, fixtures_dir, no_network):
    _code, doc = _snapshot_run(tmp_path, fixtures_dir)
    assert doc["replies_not_recorded"] == [] and doc["counts"]["not_recorded"] == 0


def test_a_rule_whose_precondition_was_not_recorded_is_skipped(tmp_path, fixtures_dir,
                                                               no_network):
    keys = [k for k in _keys(fixtures_dir, "vllm:kv_cache_usage_perc{", 'llm_d_ai_role="prefill"')
            if k.startswith("count(")]
    _code, doc = _snapshot_run(tmp_path, fixtures_dir, *keys)
    verdicts = by_id(doc)
    assert verdicts["prefill-pod-scrape-coverage"]["verdict"] == "not_recorded"
    dep = verdicts["prefill-kv-imbalance"]
    assert dep["verdict"] == "skipped"
    assert dep["skipped_reason"] == "precondition_failed:prefill-pod-scrape-coverage"


def test_a_not_recorded_day_is_not_a_day_with_data_in_history(tmp_path, fixtures_dir, no_network):
    key = _key(fixtures_dir, "vllm:num_preemptions_total{", "increase(")
    snap = write_snapshot(tmp_path / DAY, fixtures_dir, drop=(key,))
    state = tmp_path / "state"
    _run("--from-snapshot", str(snap), "--out", str(tmp_path / "v.json"), "--state", str(state))
    report = run_rules.build_history_report(
        state, today=run_rules.datetime(2026, 11, 12, tzinfo=run_rules.timezone.utc), days=3)
    row = next(r for r in report["rules"] if r["id"] == "preemptions")
    assert row["days_with_data"] == 0 and row["not_judged_days"] == 1
    other = next(r for r in report["rules"] if r["id"] == "corrupted-requests")
    assert other["days_with_data"] == 1 and other["not_judged_days"] == 0


@pytest.mark.parametrize("verdict", ["stopped", "not_recorded"])
def test_both_new_verdicts_block_dependents(verdict):
    assert verdict in run_rules.FAILISH_VERDICTS
    assert verdict in run_rules.NOT_JUDGED_VERDICTS

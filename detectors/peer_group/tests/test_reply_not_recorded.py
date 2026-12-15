"""Phase 1 step 11: a question with no saved reply is loud.

In from-snapshot mode, a question the snapshot has no reply for is its own
result, "reply not recorded", everywhere in the output: never zero, never
empty, never a silent skip. Made-up snapshots; no network.
"""
from __future__ import annotations

import json

from .conftest import CLUSTER_ARGS, base_responses, render
from detectors.peer_group import peer_group as pg
from .test_time_and_snapshot import AnswerLog, END_OF_DAY, make_snapshot, no_network  # noqa: F401
from detectors.core import traffic as core_traffic


def _live_answers(tmp_path, metrics_doc) -> dict[str, dict]:
    """Every question a normal run asks, with its made-up answer."""
    live = AnswerLog(base_responses(metrics_doc))
    state = tmp_path / "live.db"
    pg.init_db(state)
    code = pg.main(["run", *CLUSTER_ARGS, "--state", str(state), "--out",
                    str(tmp_path / "live-out"), "--at", str(END_OF_DAY)],
                   prom_factory=lambda: live)
    assert code == pg.EXIT_OK
    return live.answered


def _run_snapshot(tmp_path, answers, name="snap"):
    snap = make_snapshot(tmp_path / name, answers, END_OF_DAY)
    state = tmp_path / f"{name}.db"
    pg.init_db(state)
    out = tmp_path / f"{name}-out"
    code = pg.main(["run", *CLUSTER_ARGS, "--state", str(state), "--out", str(out),
                    "--from-snapshot", str(snap)])
    folder = out / pg.output_tag(END_OF_DAY)
    doc = json.loads((folder / "findings.json").read_text(encoding="utf-8"))
    raw = [json.loads(l) for l in (folder / "raw_queries.jsonl").read_text().splitlines()]
    return code, doc, (folder / "report.md").read_text(encoding="utf-8"), raw


def _q(metrics_doc, *path) -> str:
    node = metrics_doc
    for key in path:
        node = node[key]
    return render(metrics_doc, node)


def _metric_q(metrics_doc, name) -> str:
    m = next(m for m in metrics_doc["metrics"] if m["name"] == name)
    return render(metrics_doc, m["promql_template"])


def test_missing_replies_are_their_own_result_everywhere(tmp_path, metrics_doc, no_network):
    answers = _live_answers(tmp_path, metrics_doc)
    drop = {
        _metric_q(metrics_doc, "vllm:prefix_cache_hit_rate"): "metric.vllm:prefix_cache_hit_rate",
        _q(metrics_doc, "classifier_queries", "saturation_effective"):
            "classifier.saturation_effective",
        _q(metrics_doc, "classifier_queries", "stale_endpoints"): "classifier.stale_endpoints",
        _q(metrics_doc, "classifier_queries", "preemptions"): "classifier.preemptions",
        render(metrics_doc, metrics_doc["liveness_probes"][0]["liveness_template"]):
            f"liveness.increase.{metrics_doc['liveness_probes'][0]['metric']}",
    }
    for q in drop:
        assert q in answers, q
        del answers[q]
    code, doc, report, raw = _run_snapshot(tmp_path, answers)

    # Partial, and the list names every one, with the reason.
    assert code == pg.EXIT_PARTIAL and doc["run"]["status"] == "partial"
    # The preemptions classifier question has the same text as metric 9, so
    # one missing reply leaves both unanswered, and both are listed.
    expected = set(drop.values()) | {"metric.vllm:num_preemptions_total"}
    listed = {u["label"] for u in doc["trust"]["replies_not_recorded"]}
    assert listed == expected
    assert all("reply not recorded" in u["reason"] for u in doc["trust"]["replies_not_recorded"])

    # The metric: its own data status, not "unknown", not "no outliers".
    gaps = {g["metric"]: g for g in doc["trust"]["data_gaps"]}
    assert gaps["vllm:prefix_cache_hit_rate"]["status"] == "reply_not_recorded"
    assert not [g for g in doc["groups"] if g["metric"] == "vllm:prefix_cache_hit_rate"]
    # The liveness probe: not "unknown", not "zero_locked".
    probe = metrics_doc["liveness_probes"][0]["metric"]
    assert gaps[probe]["status"] == "reply_not_recorded"
    assert gaps["vllm:num_preemptions_total"]["status"] == "reply_not_recorded"

    # Classifier inputs: missing, never 0. No headroom.
    sat = doc["saturation"]
    assert sat["pool_effective"] is None and sat["band_inputs"]["S"] == "UNKNOWN"
    assert sat["preemptions_window_max"] is None and sat["band_inputs"]["P"] == "UNKNOWN"
    assert set(sat["inputs_not_recorded"]) == {"S", "P"}
    assert doc["trust"]["stale_endpoints"] is None          # was 0.0 before step 11
    everything = doc["findings"] + doc["watch_candidates"] + doc["coverage_blocked_candidates"]
    assert all(f["verdict"] != "HEADROOM" for f in everything)
    for f in everything:
        pre = [e for e in f["evidence"] if e["description"] == "preemptions"]
        assert pre and "MISSING (reply not recorded" in pre[0]["observed"]

    # raw_queries.jsonl marks each one.
    marked = {r["label"] for r in raw if r.get("reply_not_recorded")}
    assert marked == expected

    # The report says so up front and in Data trust.
    assert "REPLIES NOT RECORDED" in report
    assert "Replies not recorded (missing, not zero)" in report
    for label in drop.values():
        assert label in report


def test_a_missing_traffic_reply_stops_the_epp_rules_as_not_recorded(
        tmp_path, metrics_doc, no_network):
    answers = _live_answers(tmp_path, metrics_doc)
    # The live run asked the pods form. With neither form's traffic reply
    # saved, the legacy text is asked, and missed.
    answers.pop(core_traffic.TRAFFIC_QUERY, None)
    del answers[core_traffic.POD_TRAFFIC_QUERY]
    code, doc, report, _raw = _run_snapshot(tmp_path, answers)
    assert code == pg.EXIT_PARTIAL
    tr = doc["header"]["traffic"]
    assert tr["status"] == "unknown" and tr["epp_rules_stopped"] is True
    assert any("reply not recorded" in r for r in tr["reasons"])
    assert "traffic_check.request_total" in {
        u["label"] for u in doc["trust"]["replies_not_recorded"]}
    assert "EPP RULES STOPPED" in report and "REPLIES NOT RECORDED" in report


def test_a_missing_census_reply_fails_the_run_and_says_why(tmp_path, metrics_doc, no_network):
    answers = _live_answers(tmp_path, metrics_doc)
    del answers[_q(metrics_doc, "discovery_queries", "pods")]
    code, doc, report, _raw = _run_snapshot(tmp_path, answers)
    assert code == pg.EXIT_PROM_DOWN
    assert doc["run"]["status"] == "failed"
    assert "pod discovery: reply not recorded" in doc["run"]["error"]
    assert [u["label"] for u in doc["trust"]["replies_not_recorded"]] == ["discovery.pods"]
    assert "reply not recorded" in report


def test_a_missing_reply_is_not_an_empty_one(tmp_path, metrics_doc, no_network):
    """Saved but empty (no series) is an answer: "absent". Not saved at all
    is "reply not recorded". The two never look alike."""
    answers = _live_answers(tmp_path, metrics_doc)
    name = "vllm:prefix_cache_hit_rate"
    q = _metric_q(metrics_doc, name)
    empty_ans = dict(answers)
    empty_ans[q] = {"status": "success", "data": {"resultType": "vector", "result": []}}
    _c, doc_empty, _r, _raw = _run_snapshot(tmp_path, empty_ans, "empty")
    missing = dict(answers)
    del missing[q]
    _c, doc_missing, _r, _raw = _run_snapshot(tmp_path, missing, "missing")
    gap_e = {g["metric"]: g for g in doc_empty["trust"]["data_gaps"]}[name]
    gap_m = {g["metric"]: g for g in doc_missing["trust"]["data_gaps"]}[name]
    assert gap_e["status"] == "absent"
    assert gap_m["status"] == "reply_not_recorded"
    assert doc_empty["trust"]["replies_not_recorded"] == []


def test_a_complete_snapshot_lists_nothing(tmp_path, metrics_doc, no_network):
    answers = _live_answers(tmp_path, metrics_doc)
    code, doc, report, _raw = _run_snapshot(tmp_path, answers)
    assert code == pg.EXIT_OK
    assert doc["trust"]["replies_not_recorded"] == []
    assert doc["saturation"]["inputs_not_recorded"] == {}
    assert "REPLIES NOT RECORDED" not in report


def test_the_schema_holds_for_a_run_with_missing_replies(tmp_path, metrics_doc, no_network):
    from .test_status_and_cli import PKG, _resolve, _validate
    answers = _live_answers(tmp_path, metrics_doc)
    del answers[_metric_q(metrics_doc, "vllm:prefix_cache_hit_rate")]
    _code, doc, _report, _raw = _run_snapshot(tmp_path, answers)
    raw = json.loads((PKG / "schemas" / "findings.schema.json").read_text())
    _validate(doc, _resolve(raw, raw), "findings")

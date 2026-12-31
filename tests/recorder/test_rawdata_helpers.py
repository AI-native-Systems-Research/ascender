"""Helpers, refusals and small CLI paths of ascender/recorder/rawdata.py that
tests/recorder/test_rawdata.py and the other recorder suites do not reach.

All in-process, no network: the client and the day's export are faked."""
from __future__ import annotations

import argparse
import json
from datetime import date, datetime, timedelta, timezone

import pytest

from ascender.recorder import rawdata, record, summed
from ascender.recorder.model import Question, Reply, to_json
from detectors.core import traffic as core_traffic

DAY = date(2026, 11, 19)
MOMENT = "2026-11-19T23:59:59Z"


def q(query, tool="rule_pack"):
    return Question(tool=tool, label="x", query=query, kind="instant", time=MOMENT)


def write_cluster(ws, pools):
    ws.mkdir(parents=True, exist_ok=True)
    lines = ["cluster_id: c", "prometheus:", "  url: https://p.example.test",
             "  token_file: /nonexistent", "pools:"]
    for pid, ns in pools:
        lines += [f"  - id: {pid}", f"    namespace: {ns}"]
    (ws / "cluster.yaml").write_text("\n".join(lines) + "\n")


# --------------------------------------------------------------------------- #
# Small pure helpers
# --------------------------------------------------------------------------- #

def test_family_names_an_unknown_source_other():
    assert rawdata.family("vllm:x") == "vllm"
    assert rawdata.family("node_cpu_seconds_total") == "other"


def test_detector_metrics_skips_a_promql_keyword_before_braces():
    # `on{...}` matches the selector pattern but is not a metric name.
    qs = [q('a_total{namespace="n"} and on{namespace="n"} b_total{namespace="n"}')]
    assert rawdata.detector_metrics(qs) == {"a_total": "namespace", "b_total": "namespace"}


def test_series_counts_skips_a_row_with_no_metric_label_and_sums_repeats():
    body = {"data": {"result": [
        {"metric": {}, "value": [0, "9"]},
        {"metric": {"metric": "m"}, "value": [0, "2"]},
        {"metric": {"metric": "m"}, "value": [0, "3"]}]}}
    assert rawdata.series_counts(body) == {"m": 5}
    assert rawdata.series_counts(None) == {}


# --------------------------------------------------------------------------- #
# Which namespace measure reads, and the back-fill length
# --------------------------------------------------------------------------- #

def test_pool_namespace_reads_the_named_pool(tmp_path):
    write_cluster(tmp_path, [("a", "ns-a"), ("b", "ns-b")])
    assert rawdata._pool_namespace(tmp_path, "b") == "ns-b"


def test_pool_namespace_refuses_a_pool_not_declared(tmp_path):
    write_cluster(tmp_path, [("a", "ns-a")])
    with pytest.raises(SystemExit, match="pool 'zz' is not declared"):
        rawdata._pool_namespace(tmp_path, "zz")


def test_pool_namespace_refuses_to_guess_between_several_pools(tmp_path):
    write_cluster(tmp_path, [("a", "ns-a"), ("b", "ns-b")])
    with pytest.raises(SystemExit, match="declares 2 pools; pass --pool"):
        rawdata._pool_namespace(tmp_path)


def test_backfill_days_is_zero_with_no_probe(tmp_path):
    assert rawdata.backfill_days(tmp_path, DAY) == 0


# --------------------------------------------------------------------------- #
# summary_lines
# --------------------------------------------------------------------------- #

def measured(**over):
    m = {"data_day": "2026-11-19", "requests_sent": 4, "failed": [], "series_total": 3,
         "series_count": {"a": 3}, "metrics": 2,
         "trials": {"vllm": {"series": 1, "readings": 120, "reply_bytes": 3000,
                             "elapsed_s": 0.1, "readings_per_series_per_hour": 120.0}},
         "estimate": {"per_day": {"readings": 10, "bytes": 2e6, "requests": 1,
                                  "largest_reply_bytes": 2e6},
                      "backfill": {"days": 3, "bytes": 6e6, "requests": 3},
                      "metrics_with_no_series": []}}
    m.update(over)
    return m


def test_summary_lines_names_a_failed_trial():
    m = measured(failed=["measure.trial.gpu"],
                 trials={"gpu": {"error": "HTTP 503: busy", "elapsed_s": 0.2}})
    lines = rawdata.summary_lines(m)
    assert "failed: measure.trial.gpu." in lines[0]
    assert "  trial gpu: FAILED (HTTP 503: busy)" in lines


def test_summary_lines_stops_at_an_estimate_error():
    lines = rawdata.summary_lines(measured(estimate={"error": "nothing to estimate from"}))
    assert lines[-1] == "Estimate: nothing to estimate from"
    assert not any(l.startswith("Per day") for l in lines)


def test_summary_lines_lists_metrics_with_no_series():
    m = measured()
    m["estimate"]["metrics_with_no_series"] = ["b", "c"]
    lines = rawdata.summary_lines(m)
    assert lines[-1] == "No series today (2): b, c"
    assert "failed: none." in lines[0]


# --------------------------------------------------------------------------- #
# The flow-control record
# --------------------------------------------------------------------------- #

def flow_path(ws):
    return ws / "snapshots" / DAY.isoformat() / summed.FLOW_RECORD


def test_flow_decision_keeps_the_saved_answer_for_the_namespace(tmp_path):
    p = flow_path(tmp_path)
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"namespaces": {"ns1": {"asked": False, "why": "saved"}}}))
    assert rawdata.flow_decision(tmp_path, DAY, "ns1") == {"asked": False, "why": "saved"}


def test_flow_decision_reads_past_a_saved_record_it_cannot_parse(tmp_path):
    p = flow_path(tmp_path)
    p.parent.mkdir(parents=True)
    p.write_text("{not json")
    d = rawdata.flow_decision(tmp_path, DAY, "ns1")
    # No stored EPP config: not known, so asked anyway.
    assert d["asked"] is True and "asked anyway" in d["why"]


def unit(ns, rec, **over):
    kw = dict(namespace=ns, pool="p", pools=("p",), metrics={}, metrics_from="x",
              qualified=False, flow_record=rec)
    kw.update(over)
    return rawdata.Unit(**kw)


def test_save_flow_records_replaces_a_record_it_cannot_parse(tmp_path):
    p = flow_path(tmp_path)
    p.parent.mkdir(parents=True)
    p.write_text("{not json")
    rawdata.save_flow_records(tmp_path, DAY, [unit("ns1", {"asked": True, "why": "on"})])
    doc = json.loads(p.read_text())
    assert doc["namespaces"] == {"ns1": {"asked": True, "why": "on"}}
    assert doc["day"] == DAY.isoformat() and doc["group"] == "flow-control"


def test_save_flow_records_keeps_the_first_answer_for_a_namespace(tmp_path):
    rawdata.save_flow_records(tmp_path, DAY, [unit("ns1", {"asked": True, "why": "first"})])
    rawdata.save_flow_records(tmp_path, DAY, [unit("ns1", {"asked": False, "why": "second"}),
                                              unit("ns2", {"asked": True, "why": "new"})])
    have = json.loads(flow_path(tmp_path).read_text())["namespaces"]
    assert have == {"ns1": {"asked": True, "why": "first"},
                    "ns2": {"asked": True, "why": "new"}}


def test_save_flow_records_writes_nothing_with_no_record(tmp_path):
    rawdata.save_flow_records(tmp_path, DAY, [unit("ns1", None)])
    assert not flow_path(tmp_path).exists()


def test_metrics_stops_with_the_reason_when_a_unit_has_no_list():
    u = unit("ns1", None, metrics=None, metrics_from="no snapshot with questions.jsonl")
    with pytest.raises(SystemExit, match="no snapshot with questions.jsonl"):
        rawdata._metrics(u)


# --------------------------------------------------------------------------- #
# Saved series counts and the export log
# --------------------------------------------------------------------------- #

def count_doc(query, ok=True):
    return json.dumps({"ok": ok, "question": {"query": query},
                       "body": {"data": {"result": [
                           {"metric": {"metric": "m"}, "value": [0, "4"]}]}}})


def test_count_files_reads_the_plain_files_namespace_from_its_question(tmp_path):
    (tmp_path / "series-count.json").write_text(count_doc('x{namespace="ns1"}'))
    (tmp_path / "series-count.ns2.json").write_text(count_doc('x{namespace="ns2"}'))
    assert rawdata.count_files(tmp_path) == {"ns1": tmp_path / "series-count.json",
                                             "ns2": tmp_path / "series-count.ns2.json"}
    assert rawdata.saved_counts(tmp_path, "ns1") == {"m": 4}
    assert rawdata.saved_counts(tmp_path, "other") is None


def test_count_files_skips_a_bad_name_bad_json_and_a_plain_file_for_two_namespaces(tmp_path):
    (tmp_path / "series-count.Bad_Name.json").write_text(count_doc('x{namespace="ns1"}'))
    (tmp_path / "series-count.json").write_text("{not json")
    assert rawdata.count_files(tmp_path) == {}
    (tmp_path / "series-count.json").write_text(
        count_doc('x{namespace="ns1"} or y{exported_namespace="ns2"}'))
    assert rawdata.count_files(tmp_path) == {}


def test_read_count_is_none_for_a_failed_count(tmp_path):
    p = tmp_path / "series-count.json"
    p.write_text(count_doc('x{namespace="ns1"}', ok=False))
    assert rawdata.read_count(p) is None
    assert rawdata.read_count(tmp_path / "missing.json") is None


def test_read_export_log_skips_blank_lines_and_the_newest_line_wins(tmp_path):
    p = tmp_path / "export.jsonl"
    p.write_text('{"key": "k", "ok": false}\n\n   \n{"key": "k", "ok": true}\n')
    assert rawdata._read_export_log(p) == {"k": {"key": "k", "ok": True}}
    assert rawdata._read_export_log(tmp_path / "missing.jsonl") == {}


# --------------------------------------------------------------------------- #
# servers_by_namespace
# --------------------------------------------------------------------------- #

def servers_reply(rows, ok=True):
    question = Question(tool="extra", label="vllm_servers.by_pool_label", kind="instant",
                        time=MOMENT, query=core_traffic.SERVERS_BY_LABEL_QUERY)
    body = {"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": lab, "value": [0, v]} for lab, v in rows]}}
    return Reply(question=question, captured_at=MOMENT, ok=ok, http_status=200 if ok else 503,
                 body=body if ok else None, error=None if ok else "HTTP 503: busy")


def write_replies(ws, day, replies):
    folder = ws / "snapshots" / day / "replies"
    folder.mkdir(parents=True)
    (folder / "replies.jsonl").write_text("".join(to_json(r) + "\n" for r in replies))


def test_servers_by_namespace_sums_the_newest_days_reply(tmp_path):
    write_replies(tmp_path, "2026-11-18", [servers_reply([({"namespace": "old"}, "9")])])
    write_replies(tmp_path, "2026-11-19", [
        servers_reply([], ok=False),
        servers_reply([({"namespace": "ns1", "llm_d_ai_guide": "a"}, "2"),
                       ({"namespace": "ns1", "llm_d_ai_guide": "b"}, "3"),
                       ({"namespace": "ns2"}, "NaN"),
                       ({}, "1")])])
    # A day with no replies file is passed over.
    (tmp_path / "snapshots" / "2026-11-20").mkdir()
    assert rawdata.servers_by_namespace(tmp_path) == {"ns1": 5, "": 1}


def test_servers_by_namespace_is_empty_with_no_reply(tmp_path):
    assert rawdata.servers_by_namespace(tmp_path) == {}


# --------------------------------------------------------------------------- #
# export_days, estimate_export and the CLI handlers
# --------------------------------------------------------------------------- #

class Client:
    closed = False

    def close(self):
        self.closed = True


def test_export_days_stops_on_stop_export_and_closes_the_client(tmp_path, monkeypatch):
    c = Client()
    seen = []
    monkeypatch.setattr(record, "client_from_workspace", lambda ws: c)

    def fake_day(ws, d, **kw):
        seen.append(d)
        if d == DAY:
            raise rawdata.StopExport("3 errors in a row")
    monkeypatch.setattr(rawdata, "export_day", fake_day)
    out = []
    days = [DAY - timedelta(days=1), DAY, DAY + timedelta(days=1)]
    assert rawdata.export_days(tmp_path, days, pause_s=0, out=out.append) == 1
    assert seen == days[:2] and c.closed
    assert out == ["STOPPED: 3 errors in a row. What was saved stays saved; rerun to continue."]


def test_export_days_returns_zero_when_every_day_runs(tmp_path, monkeypatch):
    c = Client()
    budgets = []
    monkeypatch.setattr(record, "client_from_workspace", lambda ws: c)
    monkeypatch.setattr(rawdata, "export_day",
                        lambda ws, d, **kw: budgets.append(kw["budget"]))
    assert rawdata.export_days(tmp_path, [DAY, DAY + timedelta(days=1)], pause_s=0) == 0
    # One error budget is shared by the whole run.
    assert c.closed and len(budgets) == 2 and budgets[0] is budgets[1]


def test_estimate_export_sums_every_unit(tmp_path, monkeypatch):
    monkeypatch.setattr(rawdata, "export_units", lambda ws, d: ["u1", "u2"])
    est = {"u1": {"chunks": 3, "bytes": 1.5e6}, "u2": {"chunks": 4, "bytes": 2.5e6}}
    monkeypatch.setattr(rawdata, "estimate_unit", lambda ws, d, u: est[u])
    assert rawdata.estimate_export(tmp_path, DAY) == (7, 4e6)


def args(**kw):
    base = dict(workspace="/nonexistent", confirm=True, pause=0.0, day=DAY, pool=None)
    base.update(kw)
    return argparse.Namespace(**base)


@pytest.mark.parametrize("failed, code", [([], 0), (["measure.trial.gpu"], 1)])
def test_cmd_measure_with_confirm_prints_the_summary(monkeypatch, capsys, failed, code):
    calls = []

    def fake_run(ws, day, *, pause_s, pool_id):
        calls.append((day, pool_id))
        return measured(failed=failed)
    monkeypatch.setattr(rawdata, "run_measure", fake_run)
    assert rawdata._cmd_measure(args(pool="b")) == code
    assert calls == [(DAY, "b")]
    assert capsys.readouterr().out.startswith("Measured data day 2026-11-19")


def test_cmd_export_without_confirm_previews_every_day(monkeypatch, capsys):
    asked = []

    def fake_left(ws, d):
        asked.append(d)
        return 5, 2e6, []
    monkeypatch.setattr(rawdata, "requests_left", fake_left)
    refused = []
    monkeypatch.setattr(record, "_refuse", lambda total, ws, pause, parallel=1: refused.append(total) or 2)
    a = args(confirm=False, from_day=DAY, to_day=DAY + timedelta(days=2))
    assert rawdata._cmd_export(a) == 2
    assert asked == [DAY, DAY + timedelta(days=1), DAY + timedelta(days=2)]
    assert refused == [15]
    out = capsys.readouterr().out
    assert "(3 days)" in out and "about 15 requests" in out and "about 6 MB" in out


def test_cmd_export_with_confirm_runs_the_days(monkeypatch):
    ran = []
    monkeypatch.setattr(rawdata, "export_days",
                        lambda ws, days, pause_s: ran.append(days) or 0)
    assert rawdata._cmd_export(args(from_day=DAY, to_day=None)) == 0
    assert ran == [[DAY]]


def test_cmd_export_refuses_a_range_that_ends_today(monkeypatch):
    monkeypatch.setattr(rawdata, "export_days", lambda *a, **k: pytest.fail("sent"))
    today = datetime.now(timezone.utc).date()
    assert rawdata._cmd_export(args(from_day=today - timedelta(days=3), to_day=today)) == 2

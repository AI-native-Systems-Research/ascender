"""The flow-control group of the summed exports (ascender.recorder.summed,
the owner's go of 2026-12-04). No network: a fake client.

From `flow_control_from` on, the daily export asks the group for each
namespace whose EPPs have flow control on, and a day is complete only with
it; the EPP histogram group asks exactly what it asked before; the group's
back-fill adds its files and nothing else, never sends more than its exact
preview, and stops to ask the owner above the size limit.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from ascender import cli
from ascender.recorder import daily, rawdata, record, summed
from ascender.recorder.model import Question, Reply, to_json
from detectors.core.tests import helpers

#: Commands here run with `--pause 0` (tests/conftest.py).
pytestmark = pytest.mark.usefixtures("no_pause_floor")

DAY = date(2026, 11, 19)
MOMENT = "2026-11-19T23:59:59Z"
ONE = ("cluster_id: c\nprometheus:\n  url: https://p.example.test\n  token_file: /nonexistent\n"
       "pools:\n  - id: alpha\n    namespace: ns-a\n")
QUEUE = "llm_d_epp_flow_control_request_queue_duration_seconds_bucket"
FC_TOTAL = "llm_d_epp_flow_control_requests_total"
TTFT = "llm_d_epp_request_ttft_seconds_bucket"
ON = ("featureGates: [flowControl]\nflowControl:\n  priorityBands:\n  - priority: 0\n"
      "plugins: []\n")
OFF = "plugins: []\n"


class Client:
    def __init__(self, flow_series=3, fail_flow_count=False):
        self.asked = []
        self.flow_series = flow_series
        self.fail_flow_count = fail_flow_count

    def ask(self, q):
        self.asked.append(q)
        if q.label == "series_count":
            result = [{"metric": {"metric": "vllm:num_requests_running"}, "value": [0, "2"]}]
        elif q.label == summed.COUNT_LABEL:
            result = [{"metric": {"metric": TTFT}, "value": [0, "3"]}]
        elif q.label == summed.FLOW_COUNT_LABEL and self.fail_flow_count:
            return Reply(question=q, captured_at=MOMENT, ok=False, http_status=422, body=None,
                         error="bad query", elapsed_s=0.01)
        elif q.label == summed.FLOW_COUNT_LABEL:
            result = [{"metric": {"metric": QUEUE}, "value": [0, str(self.flow_series)]},
                      {"metric": {"metric": FC_TOTAL}, "value": [0, "2"]}]
        elif q.kind == "range":
            result = [{"metric": {"namespace": "ns-a", "pod": "epp-0", "priority": "40",
                                  "le": "1"}, "values": [[1, "1"], [31, "4"]]}]
            return Reply(question=q, captured_at=MOMENT, ok=True, http_status=200, elapsed_s=0.01,
                         body={"status": "success",
                               "data": {"resultType": "matrix", "result": result}})
        else:
            result = []
        return Reply(question=q, captured_at=MOMENT, ok=True, http_status=200, elapsed_s=0.01,
                     body={"status": "success", "data": {"resultType": "vector", "result": result}})

    def close(self):
        pass


def quiet(_s):
    pass


def _config(w, day, text):
    folder = w / "snapshots" / day.isoformat() / "cluster-config" / "ns-a"
    folder.mkdir(parents=True, exist_ok=True)
    dep = {"metadata": {"name": "a-epp"}, "spec": {"template": {"spec": {
        "containers": [{"args": ["--config-file", "/c/epp.yaml"],
                        "volumeMounts": [{"name": "v", "mountPath": "/c"}]}],
        "volumes": [{"name": "v", "configMap": {"name": "a-epp-cm"}}]}}}}
    (folder / "deployments.json").write_text(json.dumps({"items": [dep]}))
    (folder / "configmaps.json").write_text(json.dumps(
        {"items": [{"metadata": {"name": "a-epp-cm"}, "data": {"epp.yaml": text}}]}))


def _workspace(tmp_path, recording, config=ON):
    w = tmp_path / "ws"
    (w / "cluster.yaml").parent.mkdir(parents=True)
    (w / "cluster.yaml").write_text(ONE)
    (w / "recording.yaml").write_text(recording)
    helpers.write_test_facts(w, ["alpha"])
    q = Question(tool="rule_pack", label="x", kind="instant", time=MOMENT, pool="alpha",
                 query='max(vllm:num_requests_running{namespace="ns-a"})')
    snap = w / "snapshots" / DAY.isoformat()
    (snap / "replies").mkdir(parents=True)
    (snap / "config-used" / "cluster").mkdir(parents=True)
    (snap / "config-used" / "cluster" / "cluster.yaml").write_text(ONE)
    (snap / "questions.jsonl").write_text(to_json(q) + "\n")
    if config is not None:
        _config(w, DAY, config)
    probe = w / "snapshots" / "_probe" / "2026-11-20"
    probe.mkdir(parents=True)
    (probe / "probe.json").write_text(json.dumps({"held_from": "2026-11-10T00:00:00Z",
                                                  "oldest_day_fully_held": "2026-11-10"}))
    return w


def _replies(w, d):
    snap = w / "snapshots" / d.isoformat()
    (snap / "replies" / "replies.jsonl").write_text("".join(
        to_json(Reply(question=x, captured_at=MOMENT, ok=True, http_status=200, body={})) + "\n"
        for x in record.day_questions(d.isoformat(), w)))


def _flow(q):
    """Does the question ask the flow-control group? (Not any flow_control
    name: the stalls check reads two of them raw, rawdata.check_metrics.)"""
    return any(name in q.query for name in summed.FLOW_METRICS)


def _files(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*"))
            if p.is_file()}


def test_the_list_and_how_each_is_asked():
    assert set(summed.FLOW_METRICS) == {
        QUEUE, QUEUE.replace("_bucket", "_count"), QUEUE.replace("_bucket", "_sum"),
        "llm_d_epp_flow_control_queue_size", FC_TOTAL,
        "llm_d_epp_flow_control_detector_saturation",
        "llm_d_epp_flow_control_capacity_utilization_requests"}
    assert summed.export_query(QUEUE, "namespace", "ns") == \
        f'sum without (fairness_id) ({QUEUE}{{namespace="ns"}})'
    assert summed.export_query(FC_TOTAL, "namespace", "ns") == f'{FC_TOTAL}{{namespace="ns"}}'
    assert not set(summed.FLOW_METRICS) & set(summed.METRICS)
    # a metric already exported raw is not asked twice
    assert FC_TOTAL not in summed.flow_metrics_for({FC_TOTAL: "namespace"})


def test_without_flow_control_from_nothing_of_it_is_asked(tmp_path):
    w = _workspace(tmp_path, f"start: {DAY}\nsummed_from: {DAY}\n")
    c = Client()
    rawdata.export_day(w, DAY, client=c, pause_s=0, out=quiet)
    assert not any(_flow(q) or q.label == summed.FLOW_COUNT_LABEL for q in c.asked)
    assert not (w / "snapshots" / DAY.isoformat() / summed.FLOW_RECORD).exists()


def test_the_epp_histogram_group_asks_exactly_what_it_asked_before(tmp_path):
    before = _workspace(tmp_path / "a", f"start: {DAY}\nsummed_from: {DAY}\n")
    c0 = Client()
    rawdata.export_day(before, DAY, client=c0, pause_s=0, out=quiet)
    after = _workspace(tmp_path / "b", f"start: {DAY}\nsummed_from: {DAY}\n"
                                       f"flow_control_from: {DAY}\n")
    c1 = Client()
    rawdata.export_day(after, DAY, client=c1, pause_s=0, out=quiet)
    key = [(q.label, q.query, q.start, q.end, q.step) for q in c0.asked]
    assert [(q.label, q.query, q.start, q.end, q.step) for q in c1.asked if not
            (_flow(q) or q.label == summed.FLOW_COUNT_LABEL)] == key
    assert any(_flow(q) for q in c1.asked)
    # and the EPP group's files are byte for byte the same
    a = _files(before / "snapshots" / DAY.isoformat() / "series")
    b = {k: v for k, v in _files(after / "snapshots" / DAY.isoformat() / "series").items()
         if "flow_control" not in k}
    assert a == b


def test_from_flow_control_from_on_the_day_waits_for_the_group(tmp_path):
    w = _workspace(tmp_path, f"start: {DAY}\nflow_control_from: {DAY}\n")
    folder = w / "snapshots" / DAY.isoformat()
    c = Client()
    rawdata.export_day(w, DAY, client=c, pause_s=0, out=quiet)
    assert [q.label for q in c.asked if q.kind == "instant"] == ["series_count",
                                                                 summed.FLOW_COUNT_LABEL]
    assert (folder / "series-count-flow-control.json").is_file()
    assert (folder / "series" / QUEUE).is_dir() and (folder / "series" / FC_TOTAL).is_dir()
    rec = json.loads((folder / summed.FLOW_RECORD).read_text())
    assert rec["namespaces"]["ns-a"]["asked"] is True
    assert "flow control is on in a-epp" in rec["namespaces"]["ns-a"]["why"]
    _replies(w, DAY)
    assert daily.day_complete(w, DAY)


def test_a_failed_flow_control_count_leaves_the_day_due(tmp_path):
    w = _workspace(tmp_path, f"start: {DAY}\nflow_control_from: {DAY}\n")
    folder = w / "snapshots" / DAY.isoformat()
    said = []
    rawdata.export_day(w, DAY, client=Client(fail_flow_count=True), pause_s=0, out=said.append)
    assert (folder / "series" / "vllm_num_requests_running").is_dir()     # raw data still came
    assert any("the flow-control count failed" in x for x in said)
    _replies(w, DAY)
    assert not daily.day_complete(w, DAY)
    rawdata.export_day(w, DAY, client=Client(), pause_s=0, out=quiet)
    assert daily.day_complete(w, DAY)


def test_where_flow_control_is_off_it_is_not_asked_and_the_day_says_so(tmp_path):
    w = _workspace(tmp_path, f"start: {DAY}\nflow_control_from: {DAY}\n", config=OFF)
    c = Client()
    rawdata.export_day(w, DAY, client=c, pause_s=0, out=quiet)
    assert not any(_flow(q) or q.label == summed.FLOW_COUNT_LABEL for q in c.asked)
    rec = json.loads((w / "snapshots" / DAY.isoformat() / summed.FLOW_RECORD).read_text())
    assert rec["namespaces"]["ns-a"] == {
        "asked": False, "why": f"flow control is off in every EPP config of the namespace ({DAY})"}
    _replies(w, DAY)
    assert daily.day_complete(w, DAY)
    row = rawdata.export_preview(w, DAY)[0]
    assert row["flow_control"]["asked"] is False


def test_with_no_stored_config_it_is_asked_anyway(tmp_path):
    w = _workspace(tmp_path, f"start: {DAY}\nflow_control_from: {DAY}\n", config=None)
    c = Client()
    rawdata.export_day(w, DAY, client=c, pause_s=0, out=quiet)
    assert any(q.label == summed.FLOW_COUNT_LABEL for q in c.asked)
    rec = json.loads((w / "snapshots" / DAY.isoformat() / summed.FLOW_RECORD).read_text())
    assert "asked anyway" in rec["namespaces"]["ns-a"]["why"]


def test_a_rerun_keeps_the_days_first_answer(tmp_path):
    w = _workspace(tmp_path, f"start: {DAY}\nflow_control_from: {DAY}\n", config=OFF)
    rawdata.export_day(w, DAY, client=Client(), pause_s=0, out=quiet)
    _config(w, DAY, ON)                       # the config read later says on
    c = Client()
    rawdata.export_day(w, DAY, client=c, pause_s=0, out=quiet)
    assert not any(_flow(q) for q in c.asked)


# --------------------------------------------------------------------------- #
# The back-fill
# --------------------------------------------------------------------------- #


@pytest.fixture
def recorded(tmp_path):
    """DAY recorded and complete before flow_control_from."""
    w = _workspace(tmp_path, f"start: {DAY}\n")
    rawdata.export_day(w, DAY, client=Client(), pause_s=0, out=quiet)
    _replies(w, DAY)
    (w / "recording.yaml").write_text(f"start: {DAY}\nflow_control_from: 2026-11-21\n")
    assert daily.day_complete(w, DAY)
    return w


class _Recording:
    def __init__(self, sent, **kw):
        self.sent, self.inner = sent, Client(**kw)

    def ask(self, q):
        self.sent.append(q)
        return self.inner.ask(q)

    def close(self):
        pass


def _args(w, *more):
    return ["record", "backfill-summed", "--group", "flow-control", "--from", str(DAY),
            "--workspace", str(w), "--pause", "0", *more]


def test_the_preview_sends_nothing_and_a_day_of_the_daily_run_is_refused(recorded, capsys):
    rows = rawdata.summed_backfill_plan(recorded, [DAY, date(2026, 11, 21)], "flow-control")
    by = {r["day"]: r for r in rows}
    assert by[DAY.isoformat()]["status"] == "to_count"
    assert "flow-control: a guess" in by[DAY.isoformat()]["how"]
    assert by["2026-11-21"]["status"] == "skipped"
    assert "flow_control_from" in by["2026-11-21"]["how"]
    assert cli.main(_args(recorded)) == 2
    assert "would send" in capsys.readouterr().out
    assert not (recorded / "snapshots" / DAY.isoformat() / "series-count-flow-control.json").exists()


def test_counts_first_then_exactly_the_preview(recorded, capsys, monkeypatch):
    sent = []
    monkeypatch.setattr(record, "client_from_workspace", lambda _w: _Recording(sent))
    assert cli.main(_args(recorded, "--confirm")) == 2            # a guess: refused
    assert "--counts-only" in capsys.readouterr().out and sent == []
    assert cli.main(_args(recorded, "--confirm", "--counts-only")) == 0
    assert [q.label for q in sent] == [summed.FLOW_COUNT_LABEL]
    out = capsys.readouterr().out
    assert "5 flow-control series (ns-a 5)" in out
    row = rawdata.summed_backfill_plan(recorded, [DAY], "flow-control")[0]
    assert row["status"] == "to_fetch" and row["requests"] >= 1
    sent.clear()
    assert cli.main(_args(recorded, "--confirm")) == 0
    assert len(sent) == row["requests"] and all(_flow(q) for q in sent)


def test_over_the_size_limit_it_stops_to_ask_the_owner(recorded, capsys, monkeypatch):
    sent = []
    monkeypatch.setattr(record, "client_from_workspace",
                        lambda _w: _Recording(sent, flow_series=summed.FLOW_SERIES_ASK + 1))
    assert cli.main(_args(recorded, "--confirm", "--counts-only")) == 0
    assert "ask the owner before the real run" in capsys.readouterr().out
    sent.clear()
    assert cli.main(_args(recorded, "--confirm")) == 2
    assert "Ask the owner" in capsys.readouterr().out and sent == []
    assert cli.main(_args(recorded, "--confirm", "--large-ok", "--max-requests", "200")) == 0
    assert sent and all(_flow(q) for q in sent)


def test_the_back_fill_adds_its_files_and_changes_nothing_else(recorded):
    folder = recorded / "snapshots" / DAY.isoformat()
    before = _files(folder)
    c = Client()
    res = rawdata.backfill_summed(recorded, [DAY], client=c, pause_s=0, out=quiet,
                                  group="flow-control")
    assert res["stopped"] is None and res["sent"] == len(c.asked)
    assert all(q.label == summed.FLOW_COUNT_LABEL or _flow(q) for q in c.asked)
    after = _files(folder)
    for name, data in before.items():
        if name not in ("manifest.json", "export.jsonl", "snapshot.json"):
            assert after[name] == data, name
    assert "series-count-flow-control.json" in after and summed.FLOW_RECORD in after
    assert daily.day_complete(recorded, DAY)
    again = Client()
    rawdata.backfill_summed(recorded, [DAY], client=again, pause_s=0, out=quiet,
                            group="flow-control")
    assert again.asked == []
    assert (recorded / "snapshots" / "_backfill" / f"flow-control-{DAY}..{DAY}.json").is_file()


def test_the_back_fill_skips_a_namespace_with_flow_control_off(recorded):
    _config(recorded, DAY, OFF)
    row = rawdata.summed_backfill_plan(recorded, [DAY], "flow-control")[0]
    assert row["status"] == "skipped" and "off" in row["how"] and row["requests"] == 0
    c = Client()
    rawdata.backfill_summed(recorded, [DAY], client=c, pause_s=0, out=quiet, group="flow-control")
    assert c.asked == []


def test_a_day_prometheus_no_longer_holds_is_not_held(recorded):
    probe = recorded / "snapshots" / "_probe" / "2026-11-20" / "probe.json"
    probe.write_text(json.dumps({"oldest_day_fully_held": "2026-11-20"}))
    row = rawdata.summed_backfill_plan(recorded, [DAY], "flow-control")[0]
    assert row["status"] == "not_held" and row["requests"] == 0

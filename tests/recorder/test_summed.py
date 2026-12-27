"""The summed exports (ascender.recorder.summed): the EPP's per-request
histograms, saved summed over fairness_id. No network.

From `summed_from` on, the daily export asks them and a day is complete
only with them; days before it never become due; the summed back-fill adds
them to those days, changes nothing else, and never sends more than its
exact preview. Readers take the metric name from the folder.
"""
from __future__ import annotations

import gzip
import json
from datetime import date

import pytest

from ascender import cli, goals
from ascender.recorder import daily, rawdata, record, summed
from ascender.recorder.model import Question, Reply, to_json
from ascender.rules import promlocal
from detectors.core.tests import helpers

DAY = date(2026, 11, 19)
OLD = date(2026, 11, 2)
MOMENT = "2026-11-19T23:59:59Z"
ONE = ("cluster_id: c\nprometheus:\n  url: https://p.example.test\n  token_file: /nonexistent\n"
       "pools:\n  - id: alpha\n    namespace: ns-a\n")
TTFT = "llm_d_epp_request_ttft_seconds_bucket"
QUEUE = "vllm:request_queue_time_seconds_bucket"


class Client:
    def __init__(self, fail_summed_count=False):
        self.asked = []
        self.fail_summed_count = fail_summed_count

    def ask(self, q):
        self.asked.append(q)
        if q.label == "series_count":
            body = {"status": "success", "data": {"resultType": "vector", "result": [
                {"metric": {"metric": "vllm:num_requests_running"}, "value": [0, "2"]}]}}
        elif q.label == summed.COUNT_LABEL:
            if self.fail_summed_count:
                return Reply(question=q, captured_at=MOMENT, ok=False, http_status=422,
                             body=None, error="bad query", elapsed_s=0.01)
            body = {"status": "success", "data": {"resultType": "vector", "result": [
                {"metric": {"metric": TTFT}, "value": [0, "3"]}]
                + ([{"metric": {"metric": QUEUE}, "value": [0, "2"]}] if QUEUE in q.query else [])}}
        elif q.query.startswith(QUEUE):
            body = {"status": "success", "data": {"resultType": "matrix", "result": [
                {"metric": {"__name__": QUEUE, "namespace": "ns-a", "pod": "p-0", "le": "1"},
                 "values": [[1, "2"]]}]}}
        elif summed.is_summed_query(q.query):
            # an aggregation's reply: no __name__, no fairness_id
            body = {"status": "success", "data": {"resultType": "matrix", "result": [
                {"metric": {"namespace": "ns-a", "pod": "epp-0", "priority": "40", "le": "5"},
                 "values": [[1, "1"], [31, "4"]]}]}}
        else:
            body = {"status": "success", "data": {"resultType": "matrix", "result": [
                {"metric": {"__name__": "vllm:num_requests_running", "namespace": "ns-a"},
                 "values": [[1, "1"]]}]}}
        return Reply(question=q, captured_at=MOMENT, ok=True, http_status=200, body=body,
                     elapsed_s=0.01)

    def close(self):
        pass


def quiet(_s):
    pass


def _added(q):
    """A chunk of the added list: summed, or queue time as it is."""
    return summed.is_summed_query(q.query) or q.query.startswith(QUEUE)


def _workspace(tmp_path, recording):
    w = tmp_path / "ws"
    (w / "cluster.yaml").parent.mkdir(parents=True)
    (w / "cluster.yaml").write_text(ONE)
    (w / "recording.yaml").write_text(recording)
    helpers.write_test_facts(w, ["alpha"])
    q = Question(tool="rule_pack", label="x", query='max(vllm:num_requests_running{namespace="ns-a"})',
                 kind="instant", time=MOMENT, pool="alpha")
    for d in (OLD, DAY):
        snap = w / "snapshots" / d.isoformat()
        (snap / "replies").mkdir(parents=True)
        (snap / "config-used" / "cluster").mkdir(parents=True)
        (snap / "config-used" / "cluster" / "cluster.yaml").write_text(ONE)
        (snap / "questions.jsonl").write_text(to_json(q) + "\n")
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


def _files(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*"))
            if p.is_file()}


def test_the_list_holds_the_seven_histograms_and_their_older_names():
    assert len(summed.FAMILIES) == 7 and len(summed.OLDER_FAMILIES) == 5
    assert len(summed.SUMMED) == 12 * 3 and len(summed.AS_IS) == 3
    assert len(summed.METRICS) == 39
    assert all(n.endswith(("_bucket", "_count", "_sum")) for n in summed.METRICS)
    q = summed.export_query(TTFT, "namespace", "ns-a")
    assert q == 'sum without (fairness_id) (llm_d_epp_request_ttft_seconds_bucket{namespace="ns-a"})'
    c = summed.count_query({TTFT: "namespace"}, "ns-a")
    assert "sum without (fairness_id)" in c and '"metric", "$1", "__name__"' in c


def test_queue_time_is_asked_as_it_is():
    assert summed.export_query(QUEUE, "namespace", "ns-a") == QUEUE + '{namespace="ns-a"}'
    c = summed.count_query(summed.metrics_for({}), "ns-a")
    head, tail = c.split(" or ")
    assert "sum without (fairness_id)" in head and QUEUE not in head
    assert QUEUE in tail and "sum without" not in tail


def test_a_metric_exported_raw_is_never_summed_too():
    assert TTFT not in summed.metrics_for({TTFT: "namespace"})
    assert TTFT in summed.metrics_for({})


def test_without_summed_from_nothing_is_summed(tmp_path):
    w = _workspace(tmp_path, f"start: {DAY}\n")
    c = Client()
    rawdata.export_day(w, DAY, client=c, pause_s=0, out=quiet)
    assert not any(_added(q) or q.label == summed.COUNT_LABEL
                   for q in c.asked)
    _replies(w, DAY)
    assert daily.day_complete(w, DAY)


def test_from_summed_from_on_the_export_asks_them_and_the_day_waits_for_them(tmp_path):
    w = _workspace(tmp_path, f"start: {DAY}\nsummed_from: {DAY}\n")
    folder = w / "snapshots" / DAY.isoformat()
    c = Client(fail_summed_count=True)
    rawdata.export_day(w, DAY, client=c, pause_s=0, out=quiet)
    _replies(w, DAY)
    # the summed count failed: the raw data still came, the day is not complete
    assert (folder / "series" / "vllm_num_requests_running" / "0000.json.gz").is_file()
    assert not daily.day_complete(w, DAY)
    assert DAY in daily.days_due(w, today=date(2026, 11, 20))
    c = Client()
    rawdata.export_day(w, DAY, client=c, pause_s=0, out=quiet)
    assert [q.label for q in c.asked if q.kind == "instant"] == [summed.COUNT_LABEL]
    chunks = [q for q in c.asked if q.kind == "range"]
    assert chunks and all(_added(q) for q in chunks)   # raw kept as saved
    assert all("fairness_id" not in json.dumps(json.loads(gzip.decompress(p.read_bytes())))
               .replace("sum without (fairness_id)", "")
               for p in (folder / "series" / TTFT).glob("*.json.gz"))
    assert (folder / "series-count-summed.json").is_file()
    assert daily.day_complete(w, DAY)


def test_a_day_before_summed_from_stays_complete(tmp_path):
    w = _workspace(tmp_path, f"start: {DAY}\n")
    rawdata.export_day(w, DAY, client=Client(), pause_s=0, out=quiet)
    _replies(w, DAY)
    (w / "recording.yaml").write_text(f"start: {DAY}\nsummed_from: 2026-11-20\n")
    assert daily.day_complete(w, DAY)
    assert daily.days_due(w, today=date(2026, 11, 20)) == []


def test_readers_take_the_name_from_the_folder(tmp_path):
    w = _workspace(tmp_path, f"start: {DAY}\nsummed_from: {DAY}\n")
    rawdata.export_day(w, DAY, client=Client(), pause_s=0, out=quiet)
    snap = w / "snapshots" / DAY.isoformat()
    got = goals.Series(snap).get(TTFT)
    assert got and got[0][0]["priority"] == "40" and got[0][1] == [(1.0, 1.0), (31.0, 4.0)]
    lines = list(promlocal.day_lines(snap, TTFT, lambda _lab: True))
    assert lines and all(x.startswith(TTFT + "{") for x in lines)


@pytest.fixture
def recorded(tmp_path):
    """DAY recorded and complete before summed_from; OLD has a question list only."""
    w = _workspace(tmp_path, f"start: {DAY}\n")
    rawdata.export_day(w, DAY, client=Client(), pause_s=0, out=quiet)
    _replies(w, DAY)
    (w / "recording.yaml").write_text(f"start: {DAY}\nsummed_from: 2026-11-21\n")
    assert daily.day_complete(w, DAY)
    return w


def test_the_back_fill_preview_sends_nothing_and_says_what_it_skips(recorded, capsys):
    rows = rawdata.summed_backfill_plan(recorded, [OLD, DAY, date(2026, 11, 21)])
    by = {r["day"]: r for r in rows}
    assert by[OLD.isoformat()]["status"] == "skipped"                  # no raw data held
    assert by[DAY.isoformat()]["status"] == "to_count"
    assert "a guess" in by[DAY.isoformat()]["how"]
    assert by["2026-11-21"]["status"] == "skipped" and "daily run" in by["2026-11-21"]["how"]
    assert cli.main(["record", "backfill-summed", "--from", str(DAY), "--workspace",
                     str(recorded)]) == 2
    assert "would send" in capsys.readouterr().out
    assert not (recorded / "snapshots" / DAY.isoformat() / "series-count-summed.json").exists()


def test_a_guessed_total_is_refused_until_the_counts_are_saved(no_pause_floor, recorded, capsys, monkeypatch):
    sent = []
    monkeypatch.setattr(record, "client_from_workspace", lambda _w: _Recording(sent))
    args = ["record", "backfill-summed", "--from", str(DAY), "--workspace", str(recorded),
            "--confirm", "--pause", "0"]
    assert cli.main(args) == 2
    assert "--counts-only" in capsys.readouterr().out and sent == []
    assert cli.main(args + ["--counts-only"]) == 0
    assert [q.label for q in sent] == [summed.COUNT_LABEL]
    rows = rawdata.summed_backfill_plan(recorded, [DAY])
    assert rows[0]["status"] == "to_fetch" and rows[0]["requests"] >= 1      # exact now
    sent.clear()
    assert cli.main(args) == 0
    assert len(sent) == rows[0]["requests"]                                  # never more
    assert all(_added(q) for q in sent)


def test_the_back_fill_adds_its_files_and_changes_nothing_else(recorded):
    folder = recorded / "snapshots" / DAY.isoformat()
    before = _files(folder)
    c = Client()
    res = rawdata.backfill_summed(recorded, [DAY], client=c, pause_s=0, out=quiet)
    assert res["stopped"] is None and res["sent"] == len(c.asked)
    assert all(q.label == summed.COUNT_LABEL or _added(q) for q in c.asked)
    after = _files(folder)
    for name, data in before.items():
        if name not in ("manifest.json", "export.jsonl", "snapshot.json"):
            assert after[name] == data, name
    assert "series-count-summed.json" in after
    assert any(n.startswith(f"series/{TTFT}/") for n in after)
    assert daily.day_complete(recorded, DAY)                                  # not due again
    again = Client()
    rawdata.backfill_summed(recorded, [DAY], client=again, pause_s=0, out=quiet)
    assert again.asked == []                                                  # safe to run twice
    assert (recorded / "snapshots" / "_backfill" / f"summed-{DAY}..{DAY}.json").is_file()


def test_a_day_prometheus_no_longer_holds_is_not_held(recorded):
    old = recorded / "snapshots" / OLD.isoformat()
    for p in (recorded / "snapshots" / DAY.isoformat()).glob("series-count*.json"):
        (old / p.name).write_bytes(p.read_bytes())
    row = rawdata.summed_backfill_plan(recorded, [OLD])[0]
    assert row["status"] == "not_held" and row["requests"] == 0 and "2026-11-10" in row["how"]


class _Recording:
    def __init__(self, sent):
        self.sent, self.inner = sent, Client()

    def ask(self, q):
        self.sent.append(q)
        return self.inner.ask(q)

    def close(self):
        pass


def test_a_count_saved_for_an_older_list_is_asked_again(recorded, monkeypatch):
    """A day counted before queue time joined the list: its count is asked
    again, and the queue time chunks come too."""
    folder = recorded / "snapshots" / DAY.isoformat()
    older = {n: lab for n, lab in summed.METRICS.items() if n not in summed.AS_IS}
    monkeypatch.setattr(summed, "METRICS", older)
    rawdata.backfill_summed(recorded, [DAY], client=Client(), pause_s=0, out=quiet)
    assert QUEUE not in (folder / "series-count-summed.json").read_text()
    assert rawdata.summed_backfill_plan(recorded, [DAY])[0]["status"] == "held"
    monkeypatch.undo()
    assert rawdata.summed_backfill_plan(recorded, [DAY])[0]["status"] == "to_count"
    c = Client()
    rawdata.backfill_summed(recorded, [DAY], client=c, pause_s=0, out=quiet, counts_only=True)
    assert [q.label for q in c.asked] == [summed.COUNT_LABEL]
    row = rawdata.summed_backfill_plan(recorded, [DAY])[0]
    assert row["status"] == "to_fetch"
    c = Client()
    rawdata.backfill_summed(recorded, [DAY], client=c, pause_s=0, out=quiet,
                            max_requests=row["requests"])
    assert c.asked and all(q.query.startswith(QUEUE) for q in c.asked)    # only what is new
    assert (folder / "series" / "vllm_request_queue_time_seconds_bucket").is_dir()
    assert rawdata.summed_backfill_plan(recorded, [DAY])[0]["status"] == "held"

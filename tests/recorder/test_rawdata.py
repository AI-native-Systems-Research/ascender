"""Tests for ascender/recorder/rawdata.py. No real network: a fake client."""
from __future__ import annotations

import json
from datetime import date

import pytest

from ascender import cli
from ascender.recorder import rawdata
from ascender.recorder.model import Question, Reply, to_json

DAY = date(2026, 11, 19)
MOMENT = "2026-11-19T23:59:59Z"


def q(query, tool="rule_pack"):
    return Question(tool=tool, label="x", query=query, kind="instant", time=MOMENT)


def test_detector_metrics_reads_names_and_scope_label():
    qs = [q('sum by (pod) (rate(vllm:num_requests_running{namespace="ns"}[5m]))'),
          q('avg(DCGM_FI_DEV_GPU_UTIL{exported_namespace="ns"})'),
          q('sum(increase(llm_d_epp_request_total{namespace="ns", app="e"}[1d]))'),
          q('count(other_metric{namespace="x"})', tool="extra")]
    assert rawdata.detector_metrics(qs) == {
        "DCGM_FI_DEV_GPU_UTIL": "exported_namespace",
        "llm_d_epp_request_total": "namespace",
        "vllm:num_requests_running": "namespace",
    }


def test_count_query_scopes_each_label_to_the_namespace():
    text = rawdata.count_query({"a_total": "namespace", "vllm:b": "namespace",
                                "DCGM_X": "exported_namespace"}, "ns1")
    assert 'exported_namespace="ns1"' in text and 'namespace="ns1"' in text
    assert "^(DCGM_X)$" in text and "vllm:b" in text and " or " in text
    # `or` ignores __name__ when matching, so the name must ride in a plain label.
    assert "count by (metric)" in text and "count by (__name__)" not in text


def test_measure_questions_are_four_instants_at_the_moment():
    qs = rawdata.measure_questions(DAY, {"vllm:num_requests_running": "namespace"}, "ns1")
    assert len(qs) == 4 and all(x.kind == "instant" and x.time == MOMENT for x in qs)
    assert qs[1].query == 'vllm:num_requests_running{namespace="ns1"}[1h]'
    assert qs[3].query == 'DCGM_FI_DEV_GPU_UTIL{exported_namespace="ns1"}[1h]'


def matrix(n_series, n_points):
    return {"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": {"pod": f"p{i}"}, "values": [[t, "1"] for t in range(n_points)]}
        for i in range(n_series)]}}


def test_estimate_scales_from_trials_and_chunks_big_metrics():
    counts = {"vllm:a": 64, "vllm:big": 64_000, "llm_d_epp_r": 8}
    trials = {"vllm": rawdata.trial_stats(matrix(4, 240), 4 * 240 * 30, 0.1),
              "epp": rawdata.trial_stats(matrix(2, 120), 2 * 120 * 30, 0.1)}
    metrics = {"vllm:a": "namespace", "vllm:big": "namespace",
               "llm_d_epp_r": "namespace", "DCGM_G": "exported_namespace"}
    e = rawdata.estimate(counts, trials, metrics, days_to_backfill=10)
    pm = e["per_metric"]
    assert pm["vllm:a"]["readings_per_day"] == 64 * 240 * 24
    # 64 * 5,760 readings * 30 bytes = 11 MB a day: three 8-hour chunks.
    assert pm["vllm:a"]["chunk_hours"] == 8 and pm["vllm:a"]["requests_per_day"] == 3
    assert pm["llm_d_epp_r"]["requests_per_day"] == 1
    # 64,000 series * 5,760 readings * 30 bytes is far over 5 MB: hourly chunks.
    assert pm["vllm:big"]["chunk_hours"] == 1 and pm["vllm:big"]["requests_per_day"] == 24
    # A GPU metric with no trial and no series costs nothing and is listed.
    assert pm["DCGM_G"]["requests_per_day"] == 0 and "DCGM_G" in e["metrics_with_no_series"]
    assert e["backfill"]["requests"] == e["per_day"]["requests"] * 10


def test_estimate_without_trials_says_so():
    assert "error" in rawdata.estimate({"a": 1}, {"vllm": {"error": "boom"}}, {"a": "namespace"}, 3)


class FakeClient:
    def __init__(self):
        self.asked = []

    def ask(self, question):
        self.asked.append(question)
        if question.label == "measure.series_count":
            body = {"status": "success", "data": {"resultType": "vector", "result": [
                {"metric": {"metric": "vllm:num_requests_running"}, "value": [0, "64"]}]}}
        elif question.label.endswith("gpu"):
            return Reply(question=question, captured_at=MOMENT, ok=False, http_status=503,
                         error="HTTP 503: busy", elapsed_s=0.2)
        else:
            body = matrix(2, 240)
        return Reply(question=question, captured_at=MOMENT, ok=True, http_status=200,
                     body=body, elapsed_s=0.1)


@pytest.fixture
def ws(tmp_path):
    w = tmp_path / "ws"
    snap = w / "snapshots" / "2026-11-17"
    snap.mkdir(parents=True)
    (w / "cluster.yaml").write_text("cluster_id: c\nprometheus:\n  url: https://p.example.test\n"
                                    "  token_file: /nonexistent\npools:\n  - id: p\n    namespace: ns1\n")
    (snap / "questions.jsonl").write_text(
        to_json(q('max(vllm:num_requests_running{namespace="ns1"})')) + "\n")
    probe = w / "snapshots" / "_probe" / "2026-11-20"
    probe.mkdir(parents=True)
    (probe / "probe.json").write_text(json.dumps({"oldest_day_fully_held": "2026-11-10"}))
    return w


def test_run_measure_saves_numbers_and_keeps_trial_bodies_apart(ws):
    m = rawdata.run_measure(ws, DAY, client=FakeClient(), pause_s=0)
    assert m["requests_sent"] == 4 and m["failed"] == ["measure.trial.gpu"]
    assert m["series_count"] == {"vllm:num_requests_running": 64}
    assert m["estimate"]["backfill"]["days"] == 10
    out = next((ws / "snapshots" / "_measure").iterdir())
    assert (out / "series" / "trial-vllm.json").is_file()
    assert not (out / "series" / "trial-gpu.json").exists()
    lines = [json.loads(l) for l in (out / "replies.jsonl").read_text().splitlines()]
    trial = [l for l in lines if l["question"]["label"] == "measure.trial.vllm"][0]
    assert trial["body"] is None and trial["body_bytes"] > 0
    assert json.loads((out / "measure.json").read_text())["series_total"] == 64
    assert rawdata.summary_lines(m)


def test_measure_refuses_without_confirm(ws, capsys):
    assert cli.main(["record", "measure", "--day", "2026-11-19", "--workspace", str(ws)]) == 2
    assert "would send 4 GET requests" in capsys.readouterr().out
    assert not (ws / "snapshots" / "_measure").exists()


# --------------------------------------------------------------------------- #
# Export
# --------------------------------------------------------------------------- #

def test_export_plan_chunks_big_metrics_and_skips_empty_ones():
    metrics = {"small": "namespace", "big": "namespace", "none": "namespace"}
    qs = rawdata.export_plan(DAY, {"small": 10, "big": 5000}, metrics, "ns1", 30.0)
    small = [x for x in qs if x.label.startswith("export.small.")]
    big = [x for x in qs if x.label.startswith("export.big.")]
    assert len(small) == 1 and small[0].start == "2026-11-19T00:00:00Z"
    assert small[0].end == "2026-11-19T23:59:30Z" and small[0].step == "30s"
    # 5000 series * 2880 readings * 30 bytes = 432 MB a day: hourly chunks.
    assert len(big) == 24 and big[1].start == "2026-11-19T01:00:00Z"
    assert big[1].end == "2026-11-19T01:59:30Z"
    assert not [x for x in qs if "none" in x.label]
    assert all(x.kind == "range" and x.query.endswith('{namespace="ns1"}') for x in qs)


class ExportClient:
    def __init__(self, fail_labels=(), slow=0.1):
        self.asked, self.fail_labels, self.slow = [], set(fail_labels), slow

    def ask(self, question):
        self.asked.append(question)
        if question.label == "series_count":
            body = {"status": "success", "data": {"resultType": "vector", "result": [
                {"metric": {"metric": "vllm:num_requests_running"}, "value": [0, "4"]}]}}
        elif question.label in self.fail_labels:
            return Reply(question=question, captured_at=MOMENT, ok=False, http_status=503,
                         error="HTTP 503: busy", elapsed_s=self.slow)
        else:
            body = matrix(4, 2880)
        return Reply(question=question, captured_at=MOMENT, ok=True, http_status=200,
                     body=body, elapsed_s=self.slow)

    def close(self):
        pass


def test_export_day_saves_gzipped_chunks_and_reruns_send_nothing(ws):
    import gzip
    c = ExportClient()
    stats = rawdata.export_day(ws, DAY, client=c, pause_s=0, out=lambda s: None)
    assert stats["ok"] == 1 and len(c.asked) == 2  # count + one chunk
    folder = ws / "snapshots" / "2026-11-19"
    chunk = folder / "series" / "vllm_num_requests_running" / "0000.json.gz"
    assert len(json.loads(gzip.decompress(chunk.read_bytes()))["data"]["result"]) == 4
    m = json.loads((folder / "manifest.json").read_text())
    assert "series/vllm_num_requests_running/0000.json.gz" in m["files"]
    assert any(x["what"] == "replies" for x in m["not_collected"])
    c2 = ExportClient()
    assert rawdata.export_day(ws, DAY, client=c2, pause_s=0, out=lambda s: None)["skipped"] == 1
    assert c2.asked == []  # series count reused, chunk already saved


def test_export_day_refetches_a_chunk_whose_file_changed(ws):
    rawdata.export_day(ws, DAY, client=ExportClient(), pause_s=0, out=lambda s: None)
    chunk = ws / "snapshots" / "2026-11-19" / "series" / "vllm_num_requests_running" / "0000.json.gz"
    chunk.write_bytes(b"tampered")
    c = ExportClient()
    assert rawdata.export_day(ws, DAY, client=c, pause_s=0, out=lambda s: None)["ok"] == 1


def test_export_stops_on_a_slow_request(ws):
    with pytest.raises(rawdata.StopExport):
        rawdata.export_day(ws, DAY, client=ExportClient(slow=99), pause_s=0, out=lambda s: None)


def test_export_stops_on_errors_and_keeps_them(ws):
    label = "export.vllm:num_requests_running.0000"
    with pytest.raises(rawdata.StopExport):
        rawdata.export_day(ws, DAY, client=ExportClient(fail_labels=[label]), pause_s=0,
                           out=lambda s: None, budget=[1])
    log = (ws / "snapshots" / "2026-11-19" / "export.jsonl").read_text().splitlines()
    assert json.loads(log[-1])["ok"] is False  # the failure is kept, not hidden


def test_export_refuses_a_day_not_over_yet(ws, capsys):
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).date().isoformat()
    assert cli.main(["record", "export", "--from", today, "--workspace", str(ws), "--confirm"]) == 2
    assert "not over yet" in capsys.readouterr().out

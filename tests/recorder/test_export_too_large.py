"""A chunk the server refuses as too large is asked again in shorter pieces.

Found on Nov 22, 2026: an EPP rollout doubled one metric's series during
the day, so two 8-hour chunks planned from the day-end series count came
back "HTTP 502: response body too large". No real network: a fake server.
"""
from __future__ import annotations

import gzip
import json
from datetime import date, datetime, timezone

import pytest

from ascender.recorder import rawdata
from ascender.recorder.model import Question, Reply, to_json

DAY = date(2026, 11, 19)
MOMENT = "2026-11-19T23:59:59Z"
METRIC = "vllm:num_requests_running"


def _hours(q: Question) -> float:
    f = "%Y-%m-%dT%H:%M:%SZ"
    span = datetime.strptime(q.end, f) - datetime.strptime(q.start, f)
    return (span.total_seconds() + rawdata.STEP_S) / 3600


def matrix(n: int, start: str) -> dict:
    t0 = datetime.strptime(start, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc).timestamp()
    return {"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": {"__name__": METRIC, "pod": f"p{i}"}, "values": [[t0, "1"]]}
        for i in range(n)]}}


class TooLargeServer:
    """Refuses any chunk longer than `max_hours` the way the real one did.
    `fail`: chunk labels that get a plain 503 instead."""

    def __init__(self, max_hours: float, fail=(), status=502):
        self.max_hours, self.fail, self.status, self.asked = max_hours, set(fail), status, []

    def ask(self, q: Question) -> Reply:
        self.asked.append(q)
        if q.label == "series_count":
            body = {"status": "success", "data": {"resultType": "vector", "result": [
                {"metric": {"metric": METRIC}, "value": [0, "4"]}]}}
            return Reply(question=q, captured_at=MOMENT, ok=True, http_status=200, body=body,
                         elapsed_s=0.1)
        if q.label in self.fail:
            return Reply(question=q, captured_at=MOMENT, ok=False, http_status=503,
                         error="HTTP 503: busy", elapsed_s=0.1)
        if _hours(q) > self.max_hours:
            return Reply(question=q, captured_at=MOMENT, ok=False, http_status=self.status,
                         error=f"HTTP {self.status}: response body too large", elapsed_s=0.1)
        return Reply(question=q, captured_at=MOMENT, ok=True, http_status=200,
                     body=matrix(4, q.start), elapsed_s=0.1)

    def close(self):
        pass


@pytest.fixture
def ws(tmp_path):
    w = tmp_path / "ws"
    snap = w / "snapshots" / "2026-11-17"
    snap.mkdir(parents=True)
    (w / "cluster.yaml").write_text("cluster_id: c\nprometheus:\n  url: https://p.example.test\n"
                                    "  token_file: /nonexistent\npools:\n  - id: p\n    namespace: ns1\n")
    q = Question(tool="rule_pack", label="x", kind="instant", time=MOMENT,
                 query=f'max({METRIC}{{namespace="ns1"}})')
    (snap / "questions.jsonl").write_text(to_json(q) + "\n")
    return w


def _export(ws, client, **kw):
    lines = []
    stats = rawdata.export_day(ws, DAY, client=client, pause_s=0, out=lines.append, **kw)
    return stats, lines


def _files(ws):
    d = ws / "snapshots" / DAY.isoformat() / "series" / METRIC.replace(":", "_")
    return sorted(p.name for p in d.glob("*.json.gz"))


def test_a_too_large_chunk_is_asked_again_in_pieces_until_it_fits(ws):
    # 4 series make one 24-hour chunk; the server takes at most 4 hours.
    # 24 -> 2 x 12 -> 4 x 6 -> 8 x 3 hours (each step the next length that divides it).
    stats, lines = _export(ws, TooLargeServer(max_hours=4))
    assert stats["failed"] == 0 and stats["ok"] == 8 and stats["split"] == 7
    assert _files(ws) == [f"{h:02d}00.json.gz" for h in range(0, 24, 3)]
    assert any("too large; asking again as 2 shorter pieces" in l for l in lines)
    # every piece holds its own window, and the day is complete
    f = ws / "snapshots" / DAY.isoformat() / "series" / "vllm_num_requests_running" / "0300.json.gz"
    first = json.loads(gzip.decompress(f.read_bytes()))["data"]["result"][0]["values"][0][0]
    assert first == datetime(2026, 11, 19, 3, tzinfo=timezone.utc).timestamp()
    assert rawdata.preview_export(ws, DAY) == 0
    # the refusals are kept in the log, not hidden
    log = [json.loads(l) for l in (ws / "snapshots" / DAY.isoformat() / "export.jsonl")
           .read_text().splitlines()]
    assert sum(1 for l in log if not l["ok"]) == 7


def test_a_rerun_asks_nothing_once_the_pieces_are_saved(ws):
    _export(ws, TooLargeServer(max_hours=4))
    again = TooLargeServer(max_hours=4)
    stats, _ = _export(ws, again)
    assert again.asked == [] and stats["skipped"] == 8


def test_a_rerun_asks_only_the_pieces_still_missing_not_the_refused_chunk(ws):
    # First run: 24 h refused, the 12-hour piece at 12:00 fails with a plain
    # error, and the budget of one error stops the run.
    with pytest.raises(rawdata.StopExport):
        _export(ws, TooLargeServer(max_hours=12, fail={f"export.{METRIC}.1200"}), budget=[1])
    assert _files(ws) == ["0000.json.gz"]
    assert rawdata.preview_export(ws, DAY) == 1
    again = TooLargeServer(max_hours=12)
    stats, _ = _export(ws, again)
    assert [q.label for q in again.asked] == [f"export.{METRIC}.1200"]
    assert _hours(again.asked[0]) == 12
    assert stats["ok"] == 1 and stats["skipped"] == 1 and rawdata.preview_export(ws, DAY) == 0


def test_too_large_at_one_hour_is_a_real_failure(ws):
    with pytest.raises(rawdata.StopExport):
        _export(ws, TooLargeServer(max_hours=0.5), budget=[1])
    assert _files(ws) == []
    assert rawdata.preview_export(ws, DAY) > 0       # never counted as done


def test_other_failures_are_not_split(ws):
    with pytest.raises(rawdata.StopExport):
        _export(ws, TooLargeServer(max_hours=24, fail={f"export.{METRIC}.0000"}), budget=[1])
    log = (ws / "snapshots" / DAY.isoformat() / "export.jsonl").read_text().splitlines()
    assert len(log) == 1 and json.loads(log[0])["http_status"] == 503


def test_a_413_counts_as_too_large(ws):
    stats, _ = _export(ws, TooLargeServer(max_hours=12, status=413))
    assert stats["failed"] == 0 and _files(ws) == ["0000.json.gz", "1200.json.gz"]


def test_pieces_keep_the_namespace_and_the_query():
    q = Question(tool="export", label=f"export.{METRIC}.0800.ns2", kind="range",
                 query=f'{METRIC}{{namespace="ns2"}}', start="2026-11-22T08:00:00Z",
                 end="2026-11-22T15:59:30Z", step="30s", pool="p2")
    pieces = rawdata.chunk_pieces(q)
    assert [p.label for p in pieces] == [f"export.{METRIC}.0800.ns2", f"export.{METRIC}.1200.ns2"]
    assert [(p.start, p.end) for p in pieces] == [
        ("2026-11-22T08:00:00Z", "2026-11-22T11:59:30Z"),
        ("2026-11-22T12:00:00Z", "2026-11-22T15:59:30Z")]
    assert all(p.query == q.query and p.pool == "p2" and p.step == "30s" for p in pieces)
    one = rawdata.chunk_pieces(pieces[0])
    assert [p.start for p in one] == ["2026-11-22T08:00:00Z", "2026-11-22T10:00:00Z"]
    hour = Question(tool="export", label=f"export.{METRIC}.0800", kind="range", query="m",
                    start="2026-11-22T08:00:00Z", end="2026-11-22T08:59:30Z", step="30s")
    assert rawdata.chunk_pieces(hour) == []

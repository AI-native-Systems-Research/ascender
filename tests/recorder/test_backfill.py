"""`ascender record backfill` (decision R23): raw data for a pool added later. No network.

Only days recorded before the pool was declared; never a pool the day was
recorded for; nothing the day holds changes; the day does not become due;
safe to run twice; refused without --confirm; never more than the cap.
"""
from __future__ import annotations

import json
from datetime import date

import pytest

from ascender import cli
from ascender.recorder import daily, rawdata, record
from ascender.recorder.model import Question, Reply, to_json
from detectors.core.tests import helpers

DAY = date(2026, 11, 19)
OLD = date(2026, 11, 2)
MOMENT = "2026-11-19T23:59:59Z"
ONE = ("cluster_id: c\nprometheus:\n  url: https://p.example.test\n  token_file: /nonexistent\n"
       "pools:\n  - id: alpha\n    namespace: ns-a\n")
TWO = ONE + "  - id: beta\n    namespace: ns-b\n"


class Client:
    def __init__(self):
        self.asked = []

    def ask(self, q):
        self.asked.append(q)
        if q.label == "series_count":
            body = {"status": "success", "data": {"resultType": "vector", "result": [
                {"metric": {"metric": "llm_d_epp_request_total"}, "value": [0, "2"]},
                {"metric": {"metric": "vllm:num_requests_running"}, "value": [0, "2"]}]}}
        else:
            ns = "ns-b" if '"ns-b"' in q.query else "ns-a"
            body = {"status": "success", "data": {"resultType": "matrix", "result": [
                {"metric": {"namespace": ns}, "values": [[1, "1"]]}]}}
        return Reply(question=q, captured_at=MOMENT, ok=True, http_status=200, body=body,
                     elapsed_s=0.01)

    def close(self):
        pass


def quiet(_s):
    pass


@pytest.fixture
def ws(tmp_path):
    """alpha recorded on DAY (complete); beta declared afterwards, onboarding."""
    w = tmp_path / "ws"
    snap = w / "snapshots" / DAY.isoformat()
    (snap / "replies").mkdir(parents=True)
    (snap / "config-used" / "cluster").mkdir(parents=True)
    (w / "cluster.yaml").write_text(ONE)
    (w / "recording.yaml").write_text(f"start: {DAY}\n")
    helpers.write_test_facts(w, ["alpha"])
    (snap / "config-used" / "cluster" / "cluster.yaml").write_text(ONE)
    q = Question(tool="rule_pack", label="x", query='max(vllm:num_requests_running{namespace="ns-a"})',
                 kind="instant", time=MOMENT, pool="alpha")
    (snap / "questions.jsonl").write_text(to_json(q) + "\n")
    rawdata.export_day(w, DAY, client=Client(), pause_s=0, out=quiet)
    (snap / "replies" / "replies.jsonl").write_text("".join(
        to_json(Reply(question=x, captured_at=MOMENT, ok=True, http_status=200, body={})) + "\n"
        for x in record.day_questions(DAY.isoformat(), w)))
    for d in (OLD,):
        old = w / "snapshots" / d.isoformat()
        (old / "config-used" / "cluster").mkdir(parents=True)
        (old / "config-used" / "cluster" / "cluster.yaml").write_text(ONE)
        (old / "questions.jsonl").write_text(to_json(q) + "\n")
    probe = w / "snapshots" / "_probe" / "2026-11-20"
    probe.mkdir(parents=True)
    (probe / "probe.json").write_text(json.dumps({"held_from": "2026-11-10T00:00:00Z",
                                                  "oldest_day_fully_held": "2026-11-10"}))
    (w / "cluster.yaml").write_text(TWO)               # beta declared after DAY was recorded
    assert daily.day_complete(w, DAY)
    return w


def _files(folder):
    return {p.relative_to(folder).as_posix(): p.read_bytes() for p in sorted(folder.rglob("*"))
            if p.is_file()}


def test_the_preview_plans_only_the_new_pool_and_sends_nothing(ws, capsys):
    rows = rawdata.backfill_plan(ws, ["alpha", "beta"], [OLD, DAY])
    by = {(r["day"], r["pool"]): r for r in rows}
    assert by[(DAY.isoformat(), "alpha")]["status"] == "skipped"
    assert "daily run's" in by[(DAY.isoformat(), "alpha")]["how"]
    beta = by[(DAY.isoformat(), "beta")]
    assert beta["status"] == "to_count" and beta["namespace"] == "ns-b"
    assert beta["requests"] >= 1 and beta["how"].startswith("1 series count")
    old = by[(OLD.isoformat(), "beta")]
    assert old["status"] == "not_held" and old["requests"] == 0     # missing, never zero
    assert "2026-11-10" in old["how"]
    assert cli.main(["record", "backfill", "--pool", "beta", "--from", str(OLD), "--to", str(DAY),
                     "--workspace", str(ws)]) == 2
    out = capsys.readouterr().out
    assert f"pool beta: {beta['requests']} requests" in out
    assert f"would send {beta['requests']} GET requests" in out
    assert not (ws / "snapshots" / DAY.isoformat() / "series-count.ns-b.json").exists()


def test_the_back_fill_adds_the_pools_files_and_changes_nothing_else(ws):
    folder = ws / "snapshots" / DAY.isoformat()
    before = _files(folder)
    man_before = json.loads((folder / "manifest.json").read_text())
    c = Client()
    res = rawdata.backfill(ws, ["beta"], [DAY], client=c, pause_s=0, out=quiet)
    assert res["sent"] == len(c.asked) and res["stopped"] is None
    assert all('"ns-b"' in q.query for q in c.asked)               # nothing for alpha
    assert all(q.kind in ("instant", "range") for q in c.asked)
    after = _files(folder)
    for name, data in before.items():
        if name not in ("manifest.json", "export.jsonl"):
            assert after[name] == data, name                       # alpha's files as they were
    assert after["export.jsonl"].startswith(before["export.jsonl"])  # lines only added
    assert "series-count.ns-b.json" in after
    assert "series/vllm_num_requests_running/0000.ns-b.json.gz" in after
    man = json.loads((folder / "manifest.json").read_text())
    assert man["pools"] == man_before["pools"]                     # still recorded for alpha
    assert "series-count.ns-b.json" in man["files"]
    assert record.listed_pools(ws, DAY.isoformat()) == ["alpha"]
    assert daily.day_complete(ws, DAY)                             # not due again
    assert [u.namespace for u in rawdata.export_units(ws, DAY)] == ["ns-a"]
    log = json.loads((ws / "snapshots" / "_backfill" / f"{DAY}..{DAY}.json").read_text())
    assert log["sent"] == res["sent"]
    # safe to run twice: everything is held, nothing is sent
    again = Client()
    res2 = rawdata.backfill(ws, ["beta"], [DAY], client=again, pause_s=0, out=quiet)
    assert again.asked == [] and res2["sent"] == 0
    assert rawdata.backfill_plan(ws, ["beta"], [DAY])[0]["status"] == "held"


def test_it_never_sends_more_than_the_cap(ws):
    c = Client()
    res = rawdata.backfill(ws, ["beta"], [DAY], client=c, pause_s=0, out=quiet, max_requests=1)
    assert len(c.asked) == 1 and res["sent"] == 1 and "cap" in res["stopped"]
    # the count is saved; the preview is now exact for what is left
    row = rawdata.backfill_plan(ws, ["beta"], [DAY])[0]
    assert row["status"] == "to_fetch" and row["requests"] == 2


def test_an_undeclared_pool_and_a_day_not_over_are_refused(ws, capsys):
    with pytest.raises(rawdata.BackfillRefused):
        rawdata.backfill_plan(ws, ["nope"], [DAY])
    from datetime import datetime, timezone
    today = datetime.now(timezone.utc).date().isoformat()
    assert cli.main(["record", "backfill", "--pool", "beta", "--from", today,
                     "--workspace", str(ws), "--confirm"]) == 2
    assert "not over yet" in capsys.readouterr().out

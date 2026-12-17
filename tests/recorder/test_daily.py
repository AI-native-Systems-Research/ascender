"""Tests for ascender/recorder/daily.py. No network."""
from __future__ import annotations

import json
from datetime import date

import pytest

from ascender.recorder import daily, rawdata, record
from ascender.recorder.model import Question, Reply, to_json
from detectors.core.tests import helpers


@pytest.fixture
def ws(tmp_path):
    w = tmp_path / "ws"
    (w / "snapshots").mkdir(parents=True)
    (w / "cluster.yaml").write_text("cluster_id: c\nprometheus:\n  url: https://p.example.test\n"
                                    "  token_file: /nonexistent\npools:\n  - id: p\n    namespace: ns1\n")
    (w / "recording.yaml").write_text("start: 2026-11-17\n")
    helpers.write_test_facts(w)          # the pool's facts beside cluster.yaml (step 8)
    return w


def _complete_day(w, day):
    """A day whose one question has an ok reply and whose export has nothing left."""
    folder = w / "snapshots" / day
    (folder / "replies").mkdir(parents=True)
    q = Question(tool="rule_pack", label="x", kind="instant", time=f"{day}T23:59:59Z",
                 query='max(vllm:num_requests_running{namespace="ns1"})')
    (folder / "questions.jsonl").write_text(to_json(q) + "\n")
    qs = record.day_questions(day, w)
    lines = [to_json(Reply(question=x, captured_at="t", ok=True, http_status=200, body={}))
             for x in qs]
    (folder / "replies" / "replies.jsonl").write_text("\n".join(lines) + "\n")
    (folder / "manifest.json").write_text("{}")
    # A series count saying the metric has no series: nothing to export.
    (folder / "series-count.json").write_text(json.dumps(
        {"ok": True, "body": {"data": {"result": []}}}))


def test_days_due_lists_unfinished_days_oldest_first(ws):
    _complete_day(ws, "2026-11-17")
    assert daily.day_complete(ws, date(2026, 11, 17))
    assert daily.days_due(ws, today=date(2026, 11, 20)) == [date(2026, 11, 18), date(2026, 11, 19)]


def test_a_day_stored_before_endpoint_lists_from_stays_complete(ws):
    """Issue 177 step 1: setting `endpoint_lists_from` never makes a stored
    day before it due again (that would be a new read on a past day, A6);
    a day on or after it is due until the endpoint lists are recorded."""
    _complete_day(ws, "2026-11-17")
    _complete_day(ws, "2026-11-18")
    (ws / "recording.yaml").write_text("start: 2026-11-17\nendpoint_lists_from: 2026-11-18\n")
    assert daily.day_complete(ws, date(2026, 11, 17))
    assert not daily.day_complete(ws, date(2026, 11, 18))
    assert daily.days_due(ws, today=date(2026, 11, 19)) == [date(2026, 11, 18)]


def test_today_is_never_due(ws):
    assert daily.days_due(ws, today=date(2026, 11, 17)) == []


def test_a_day_with_a_failed_reply_is_due_again(ws):
    _complete_day(ws, "2026-11-17")
    p = ws / "snapshots" / "2026-11-17" / "replies" / "replies.jsonl"
    first, *rest = p.read_text().splitlines()
    d = json.loads(first)
    d["ok"] = False
    p.write_text("\n".join([json.dumps(d)] + rest) + "\n")
    assert not daily.day_complete(ws, date(2026, 11, 17))


def test_a_pool_left_out_for_a_broken_facts_file_keeps_the_day_due(ws):
    """Review of #10: a pool left out of the list because a facts file of
    its is there but broken (a headroom setting headroom cannot use) keeps
    the day due, for that pool, until it is fixed. Never complete for good."""
    from ascender.recorder import lists
    _complete_day(ws, "2026-11-17")
    snap = ws / "snapshots" / "2026-11-17"
    lists._set_pool_notes(snap, {"q": "cost-models/q.yaml has 1 headroom setting(s) ..."})
    assert set(lists.pools_left_out(snap)) == {"q"}
    assert not daily.day_complete(ws, date(2026, 11, 17))
    assert not daily.day_complete(ws, date(2026, 11, 17), ["p", "q"])
    assert daily.day_complete(ws, date(2026, 11, 17), ["p"])     # q's part only
    assert daily.days_due(ws, today=date(2026, 11, 18)) == [date(2026, 11, 17)]
    # Once the build lists the pool again, the note goes and the day is done.
    lists._set_pool_notes(snap, {})
    assert lists.pools_left_out(snap) == {} and daily.day_complete(ws, date(2026, 11, 17))
    assert not (snap / "not_collected.json").exists()


def test_the_snapshot_record_keeps_the_recorders_notes(ws):
    """The snapshot rewrites not_collected.json with a pool on every entry;
    a second rewrite must still keep the recorder's notes that hold a day due."""
    from ascender.recorder import lists
    from ascender.snapshot import not_collected as nc
    _complete_day(ws, "2026-11-17")
    snap = ws / "snapshots" / "2026-11-17"
    lists._set_pool_notes(snap, {"q": "broken"})
    for _ in range(2):
        nc.write(snap, nc.build(snap, pools=["p"], reasons={}))
    assert set(lists.pools_left_out(snap)) == {"q"}
    assert not daily.day_complete(ws, date(2026, 11, 17))


def test_missing_recording_yaml_is_an_error(ws):
    (ws / "recording.yaml").unlink()
    with pytest.raises(SystemExit):
        daily.days_due(ws)


class _OkClient:
    """Answers every question ok. No network."""

    def __init__(self):
        self.asked = []

    def ask(self, q):
        self.asked.append(q)
        return Reply(question=q, captured_at="2026-11-20T01:00:00Z", ok=True, http_status=200,
                     body={"status": "success", "data": {"resultType": "vector", "result": []}})

    def close(self):
        pass


def _fixed_today(monkeypatch):
    """Pin today to 2026-11-20, so the due days stay 2026-11-17..19. Without
    it, each day the calendar moves on adds one more due day to build (#58)."""
    real = daily.days_due
    monkeypatch.setattr(daily, "days_due", lambda w, today=None: real(w, today=date(2026, 11, 20)))


def test_a_cluster_yaml_the_strict_loader_refuses_does_not_stop_the_recording(ws, monkeypatch):
    """Phase 1 expects cluster.yaml edits. One bad role must not crash the
    scheduled run: each due day is still recorded with the last built list
    (re-timed), says so, stays due, and the probe is still refreshed."""
    _complete_day(ws, "2026-11-17")
    (ws / "cluster.yaml").write_text(
        "cluster_id: c\nprometheus:\n  url: https://p.example.test\n  token_file: /nonexistent\n"
        "pools:\n  - id: p\n    namespace: ns1\n"
        "epps:\n  - {name: e1, pool: p, role: active}\n  - {name: e0, pool: p, role: standby}\n")
    _fixed_today(monkeypatch)
    client = _OkClient()
    monkeypatch.setattr(record, "client_from_workspace", lambda w: client)
    monkeypatch.setattr(rawdata, "export_days", lambda *a, **k: 0)
    monkeypatch.setattr(rawdata, "preview_export", lambda *a, **k: 0)
    probed = []
    monkeypatch.setattr(record, "probe_retention",
                        lambda w, **k: probed.append((w, k.get("server_labels"))))
    said = []
    rc = daily.run_daily(ws, pause_s=0, out=said.append)
    # With the server-label check, so it keeps the one the probe saved today.
    assert rc == 1 and probed == [(ws, True)]
    text = "\n".join(said)
    assert "ClusterConfigError" in text and "standby" in text
    asked_days = sorted({q.time[:10] for q in client.asked if q.time and q.tool != "extra"})
    assert asked_days == ["2026-11-18", "2026-11-19"]
    want = 'max(vllm:num_requests_running{namespace="ns1"})'
    for day in ("2026-11-18", "2026-11-19"):
        snap = ws / "snapshots" / day
        qs = record.read_questions(snap / "questions.jsonl")
        assert [(q.query, q.time) for q in qs] == [(want, f"{day}T23:59:59Z")]
        man = json.loads((snap / "manifest.json").read_text())
        assert any(n["what"] == "question list" and "standby" in n["why"]
                   for n in man["not_collected"])
        assert not daily.day_complete(ws, date.fromisoformat(day))
    missed = [json.loads(l)["day"] for l in
              (ws / "snapshots" / "missed.jsonl").read_text().splitlines()]
    assert missed == ["2026-11-18", "2026-11-19"]


def test_with_no_built_list_anywhere_the_day_is_noted_missed_not_a_crash(ws, monkeypatch):
    (ws / "cluster.yaml").write_text(
        "cluster_id: c\npools:\n  - id: p\n    namespace: ns1\n"
        "epps:\n  - {name: e0, pool: p, role: standby}\n")
    _fixed_today(monkeypatch)
    monkeypatch.setattr(record, "client_from_workspace", lambda w: _OkClient())
    monkeypatch.setattr(record, "probe_retention", lambda w, **k: None)
    said = []
    assert daily.run_daily(ws, pause_s=0, out=said.append) == 1
    missed = [json.loads(l) for l in (ws / "snapshots" / "missed.jsonl").read_text().splitlines()]
    assert [m["day"] for m in missed] == ["2026-11-17", "2026-11-18", "2026-11-19"]
    assert all("question list not built" in m["why"] for m in missed)


def test_once_the_list_builds_again_the_reused_note_goes(ws):
    from ascender.recorder import lists
    _complete_day(ws, "2026-11-17")
    d = date(2026, 11, 18)
    assert lists.write_fallback_snapshot(d, ws, "ClusterConfigError: made up") == "2026-11-17"
    snap = ws / "snapshots" / "2026-11-18"
    assert lists.list_was_reused(snap)
    assert json.loads((snap / "variables.json").read_text())["list_reused_from"] == "2026-11-17"
    q = Question(tool="rule_pack", label="x", kind="instant", time="2026-11-18T23:59:59Z",
                 query='max(vllm:num_requests_running{namespace="ns1"})')
    lists.write_snapshot(d, ws, lists.DEFAULT_DETECTORS, questions=[q])
    assert not lists.list_was_reused(snap)
    assert not (snap / "not_collected.json").exists()
    # A reused list is never reused again.
    assert lists.write_fallback_snapshot(date(2026, 11, 19), ws, "x") in ("2026-11-17", "2026-11-18")


def test_the_daily_run_asks_the_traffic_questions_before_building_the_list(ws, monkeypatch):
    from ascender.recorder import lists
    _complete_day(ws, "2026-11-17")
    _fixed_today(monkeypatch)
    order = []
    client = _OkClient()
    monkeypatch.setattr(record, "client_from_workspace", lambda w: client)
    real_write = lists.write_snapshot

    def write(d, w, det, questions=None):
        order.append(("list", d.isoformat(), len(client.asked)))
        return real_write(d, w, det, questions)
    monkeypatch.setattr(lists, "write_snapshot", write)
    monkeypatch.setattr(rawdata, "export_days", lambda *a, **k: 0)
    monkeypatch.setattr(rawdata, "preview_export", lambda *a, **k: 0)
    monkeypatch.setattr(record, "probe_retention", lambda w, **k: None)
    daily.run_daily(ws, pause_s=0, out=lambda s: None)
    first = {q.query for q in record.traffic_questions_first("2026-11-18")}
    assert order and order[0][0] == "list" and order[0][2] == len(first)
    assert {q.query for q in client.asked[:len(first)]} == first
    # Asked once a day, never again by record_day.
    day18 = [q.query for q in client.asked if q.time == "2026-11-18T23:59:59Z"]
    assert all(day18.count(t) == 1 for t in first)


def test_the_daily_run_says_which_pool_was_left_out_and_notes_the_day_missed(ws, monkeypatch):
    """Review of #10: the run names the pool and why, and missed.jsonl says
    the day is held for a left-out pool, not "N items not collected" (the
    recorder's own notes are not items) nor the fallback reason."""
    from ascender.recorder import lists
    _complete_day(ws, "2026-11-17")
    _fixed_today(monkeypatch)
    monkeypatch.setattr(record, "client_from_workspace", lambda w: _OkClient())
    real_write = lists.write_snapshot

    def write(d, w, det, questions=None):
        q = Question(tool="rule_pack", label="x", kind="instant",
                     time=f"{d.isoformat()}T23:59:59Z",
                     query='max(vllm:num_requests_running{namespace="ns1"})')
        snap = real_write(d, w, det, questions=[q])
        lists._set_pool_notes(snap, {"q": "its dry run failed (made up)"})
        return snap
    monkeypatch.setattr(lists, "write_snapshot", write)
    monkeypatch.setattr(rawdata, "export_days", lambda *a, **k: 0)
    monkeypatch.setattr(record, "probe_retention", lambda w, **k: None)
    said = []
    assert daily.run_daily(ws, pause_s=0, out=said.append) == 1
    text = "\n".join(said)
    assert "pool q is left out of 2026-11-18's list: left out of the day's list: " \
           "its dry run failed (made up)" in text
    missed = [json.loads(l) for l in (ws / "snapshots" / "missed.jsonl").read_text().splitlines()]
    assert [m["day"] for m in missed] == ["2026-11-18", "2026-11-19"]
    for m in missed:
        assert "pool(s) q left out of the list" in m["why"], m["why"]
        assert "items not collected" not in m["why"] and "not complete yet" not in m["why"]
    assert daily.days_due(ws, today=date(2026, 11, 20)) == [date(2026, 11, 18),
                                                            date(2026, 11, 19)]


# --- which workspace, when --workspace is not given ---------------------------

# With today pinned. The exact days also show the pin took hold: without it
# the list would run up to the real today and the test would slow down again.
FIXED_DUE = "Days due: 2026-11-17, 2026-11-18, 2026-11-19."

def test_record_daily_finds_the_workspace_through_the_environment(ws, monkeypatch, capsys):
    from ascender.cli import main
    _fixed_today(monkeypatch)
    monkeypatch.setenv("ASCENDER_WORKSPACE", str(ws))
    assert main(["record", "daily"]) == 2           # a preview: nothing is sent
    assert FIXED_DUE in capsys.readouterr().out


def test_record_daily_finds_the_workspace_it_runs_in(ws, monkeypatch, capsys):
    from ascender.cli import main
    _fixed_today(monkeypatch)
    monkeypatch.delenv("ASCENDER_WORKSPACE", raising=False)
    monkeypatch.chdir(ws)
    assert main(["record", "daily"]) == 2
    assert FIXED_DUE in capsys.readouterr().out


def test_record_daily_never_picks_the_one_workspace_under_home(ws, tmp_path, monkeypatch,
                                                                capsys):
    # Issue #150: it names the only workspace there, but does not take it.
    from ascender.cli import main
    from detectors.core import facts
    _fixed_today(monkeypatch)
    monkeypatch.delenv("ASCENDER_WORKSPACE", raising=False)
    monkeypatch.setattr(facts, "WORKSPACES_HOME", ws.parent)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert main(["record", "daily"]) == 2
    err = capsys.readouterr()
    assert "will not pick one on its own" in err.err and str(ws) in err.err
    assert "Days due" not in err.out


def test_record_daily_stops_when_it_cannot_tell_the_workspace(tmp_path, monkeypatch, capsys):
    from ascender.cli import main
    from detectors.core import facts
    monkeypatch.delenv("ASCENDER_WORKSPACE", raising=False)
    monkeypatch.setattr(facts, "WORKSPACES_HOME", tmp_path / "none-here")
    monkeypatch.chdir(tmp_path)
    assert main(["record", "daily"]) == 2
    err = capsys.readouterr()
    assert "no workspace named" in err.err and "Days due" not in err.out


def test_an_explicit_workspace_is_used_as_given(ws, monkeypatch, capsys):
    from ascender.cli import main
    _fixed_today(monkeypatch)
    monkeypatch.setenv("ASCENDER_WORKSPACE", "/nonexistent/other")
    assert main(["record", "daily", "--workspace", str(ws)]) == 2
    assert FIXED_DUE in capsys.readouterr().out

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


# --- the run's stops and skips, and its preview -------------------------------

def _stub_day(monkeypatch, *, export_rc=0, failed=(), complete=True):
    """Every step of a day stubbed: nothing is asked, built or exported."""
    from types import SimpleNamespace
    from ascender.recorder import lists
    monkeypatch.setattr(record, "ask_traffic_first", lambda *a, **k: {})
    monkeypatch.setattr(daily, "_write_carry", lambda *a, **k: None)
    monkeypatch.setattr(lists, "write_snapshot", lambda *a, **k: None)
    monkeypatch.setattr(record, "record_day",
                        lambda *a, **k: SimpleNamespace(not_collected=list(failed)))
    monkeypatch.setattr(rawdata, "export_days", lambda *a, **k: export_rc)
    monkeypatch.setattr(daily, "day_complete", lambda *a, **k: complete)


def _missed(ws):
    p = ws / "snapshots" / "missed.jsonl"
    return [json.loads(l) for l in p.read_text().splitlines()] if p.exists() else []


def test_nothing_due_says_so_and_sends_nothing(ws, monkeypatch):
    monkeypatch.setattr(daily, "days_due", lambda w: [])
    monkeypatch.setattr(record, "probe_retention",
                        lambda *a, **k: pytest.fail("no probe when nothing is due"))
    said = []
    assert daily.run_daily(ws, pause_s=0, out=said.append) == 0
    assert said == ["Nothing due: every day up to yesterday is complete."]


@pytest.mark.parametrize("stop", [daily.SafetyError("made-up refusal"),
                                  rawdata.StopExport("made-up refusal")])
def test_a_safety_stop_notes_the_day_and_ends_the_run(ws, monkeypatch, stop):
    """A refused request stops the whole run at once: later days are not
    tried, the probe is not refreshed, and the day is noted missed."""
    monkeypatch.setattr(daily, "days_due", lambda w: [date(2026, 11, 17), date(2026, 11, 18)])
    tried = []

    def ask(day, *a, **k):
        tried.append(day)
        raise stop
    monkeypatch.setattr(record, "ask_traffic_first", ask)
    monkeypatch.setattr(record, "probe_retention",
                        lambda *a, **k: pytest.fail("no probe after a stop"))
    said = []
    assert daily.run_daily(ws, pause_s=0, out=said.append) == 1
    assert tried == ["2026-11-17"]
    assert "STOPPED on 2026-11-17: made-up refusal" in said
    assert [(m["day"], m["why"]) for m in _missed(ws)] == [("2026-11-17", "made-up refusal")]


@pytest.mark.parametrize("refusal", [daily.SafetyError("made-up safety"),
                                     ValueError("made-up stale yes")])
def test_a_refused_probe_does_not_lose_the_recorded_days(ws, monkeypatch, refusal):
    monkeypatch.setattr(daily, "days_due", lambda w: [date(2026, 11, 17)])
    _stub_day(monkeypatch)

    def probe(*a, **k):
        raise refusal
    monkeypatch.setattr(record, "probe_retention", probe)
    said = []
    assert daily.run_daily(ws, pause_s=0, out=said.append) == 0
    assert f"probe skipped: {refusal}" in said
    assert _missed(ws) == []


def test_a_stopped_export_and_failed_items_are_both_the_reason(ws, monkeypatch):
    monkeypatch.setattr(daily, "days_due", lambda w: [date(2026, 11, 17)])
    _stub_day(monkeypatch, export_rc=1, failed=[{"what": "q1"}, {"what": "q2"},
                                                {"what": "retention probe"}])
    monkeypatch.setattr(record, "probe_retention", lambda *a, **k: None)
    assert daily.run_daily(ws, pause_s=0, out=lambda s: None) == 1
    # The retention probe is not one of the day's items.
    assert [m["why"] for m in _missed(ws)] == ["export stopped; 2 items not collected"]


def test_a_day_left_with_raw_data_to_export_says_so(ws, monkeypatch):
    monkeypatch.setattr(daily, "days_due", lambda w: [date(2026, 11, 17)])
    _stub_day(monkeypatch, complete=False)
    monkeypatch.setattr(record, "probe_retention", lambda *a, **k: None)
    assert daily.run_daily(ws, pause_s=0, out=lambda s: None) == 1
    assert [m["why"] for m in _missed(ws)] == ["not complete yet (raw data left to export)"]


@pytest.mark.parametrize("where", ["replies/replies.jsonl", "export.jsonl"])
def test_an_expired_token_stops_the_run_and_says_how_to_renew_it(ws, monkeypatch, where):
    """A 401/403 among a failed day's last answers: the run stops before the
    next day and names the owner's token script, never running it."""
    monkeypatch.setattr(daily, "days_due", lambda w: [date(2026, 11, 17), date(2026, 11, 18)])
    _stub_day(monkeypatch, export_rc=1)
    days = []
    real_note = daily._note_missed
    monkeypatch.setattr(daily, "_note_missed",
                        lambda w, d, why: (days.append(d), real_note(w, d, why)))
    p = ws / "snapshots" / "2026-11-17" / where
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"http_status": 200}) + "\n" + json.dumps({"http_status": 401}) + "\n")
    probed = []
    monkeypatch.setattr(record, "probe_retention", lambda *a, **k: probed.append(1))
    said = []
    assert daily.run_daily(ws, pause_s=0, out=said.append) == 1
    assert days == [date(2026, 11, 17)]          # 2026-11-18 is never tried
    text = "\n".join(said)
    assert "login token looks expired" in text and "refresh-prom-token.sh" in text
    assert str(ws) in text
    assert probed == [1]                         # the probe still runs after the break


def test_ok_answers_are_not_an_expired_token(ws):
    p = ws / "snapshots" / "2026-11-17" / "replies" / "replies.jsonl"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"http_status": 200}) + "\n" + json.dumps({"http_status": 500}) + "\n")
    assert not daily._auth_failed(ws, date(2026, 11, 17))
    assert not daily._auth_failed(ws, date(2026, 11, 18))    # no files at all


def test_a_carry_that_cannot_be_written_is_said_and_the_day_goes_on(ws, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("made-up carry failure")
    monkeypatch.setattr(record, "asks_endpoints", broken)
    said = []
    daily._write_carry(ws, date(2026, 11, 17), said.append)
    assert said == ["  the traffic carry for 2026-11-17 could not be written (RuntimeError: "
                    "made-up carry failure); the verdict run writes it"]


def test_the_preview_says_when_a_list_cannot_be_built(ws, monkeypatch):
    from ascender.recorder import lists

    def build(*a, **k):
        raise ValueError("made-up build failure")
    monkeypatch.setattr(lists, "_build", build)
    said = []
    plan = daily.preview_plan(ws, [date(2026, 11, 17)], say=said.append)
    assert said == ["The question list for 2026-11-17 cannot be built: ValueError: made-up "
                    "build failure. The run would reuse another day's list."]
    day = plan["days"]["2026-11-17"]
    assert day["unlisted"] == {} and day["_cluster"] >= 1     # buildinfo at least
    assert plan["total"] >= day["_cluster"] + plan["probe"]


def test_preview_requests_is_the_plans_total(ws, monkeypatch):
    monkeypatch.setattr(daily, "preview_plan", lambda w, due: {"total": 7})
    assert daily.preview_requests(ws, [date(2026, 11, 17)]) == 7


def test_plan_lines_say_each_pools_share_in_plain_words():
    plan = {"probe": 3, "days": {"2026-11-17": {
        "_cluster": 4,
        "pools": {"p": {"questions": 2, "export": 5, "export_how": "left to fetch"},
                  "q": {"questions": 1, "export": 0, "export_how": "estimate"}},
        "unlisted": {"r": "its facts file is broken"}}}}
    assert daily.plan_lines(plan) == [
        "   2026-11-17: 4 cluster-wide (every namespace at once)",
        "   2026-11-17: pool p: 2 questions, 5 raw data requests (left to fetch)",
        "   2026-11-17: pool q: 1 questions, 0 raw data requests",
        "   2026-11-17: pool r: no detector questions: its facts file is broken",
        "   retention probe: 3",
    ]


def test_record_daily_with_nothing_due_sends_nothing(ws, monkeypatch, capsys):
    from ascender.cli import main
    monkeypatch.setattr(daily, "days_due", lambda w: [])
    monkeypatch.setattr(daily, "preview_plan", lambda *a, **k: pytest.fail("no preview"))
    assert main(["record", "daily", "--workspace", str(ws)]) == 2
    assert capsys.readouterr().out == "Days due: none.\nNothing to send.\n"


def test_record_daily_lists_each_pool_only_with_more_than_one(ws, monkeypatch, capsys):
    from ascender.cli import main
    monkeypatch.setattr(daily, "days_due", lambda w: [date(2026, 11, 17)])
    plan = {"total": 9, "probe": 1, "days": {"2026-11-17": {
        "_cluster": 2, "pools": {"p": {"questions": 6, "export": 0}}, "unlisted": {}}}}
    monkeypatch.setattr(daily, "preview_plan", lambda *a, **k: plan)
    assert main(["record", "daily", "--workspace", str(ws)]) == 2
    one = capsys.readouterr().out
    assert "This would send 9 GET requests" in one and "pool p:" not in one
    with (ws / "cluster.yaml").open("a") as f:
        f.write("  - id: q\n    namespace: ns2\n")
    assert main(["record", "daily", "--workspace", str(ws)]) == 2
    two = capsys.readouterr().out
    assert "   2026-11-17: pool p: 6 questions, 0 raw data requests" in two
    assert "This would send 9 GET requests" in two


def test_record_daily_confirm_runs_the_recording(no_pause_floor, ws, monkeypatch):
    from ascender.cli import main
    seen = []
    monkeypatch.setattr(daily, "run_daily", lambda w, pause_s: seen.append((w, pause_s)) or 0)
    assert main(["record", "daily", "--workspace", str(ws), "--confirm", "--pause", "0"]) == 0
    assert seen == [(ws, 0.0)]


# --------------------------------------------------------------------------- #
# A day recorded with another day's list (#417)
# --------------------------------------------------------------------------- #

_NEW_Q = 'max(vllm:num_requests_waiting{namespace="ns1"})'


def _reused_day(ws, day="2026-11-18", why="ValueError: made-up build failure"):
    """`day` recorded with 2026-11-17's list, every question answered."""
    from ascender.recorder import lists
    _complete_day(ws, "2026-11-17")
    assert lists.write_fallback_snapshot(date.fromisoformat(day), ws, why) == "2026-11-17"
    folder = ws / "snapshots" / day
    (folder / "replies").mkdir(parents=True, exist_ok=True)
    lines = [to_json(Reply(question=x, captured_at="t", ok=True, http_status=200, body={}))
             for x in record.day_questions(day, ws)]
    (folder / "replies" / "replies.jsonl").write_text("\n".join(lines) + "\n")
    return folder


def _builds(monkeypatch, *, fail=None):
    """lists._build gives one question the reused list does not have, or
    raises `fail`."""
    from ascender.recorder import lists

    def build(day, *a, **k):
        if fail is not None:
            raise fail
        return lists.Built(questions=[Question(
            tool="rule_pack", label="y", kind="instant", time=f"{day.isoformat()}T23:59:59Z",
            query=_NEW_Q, pool="p")])
    monkeypatch.setattr(lists, "_build", build)


def test_the_preview_of_a_reused_day_says_the_list_builds_now_and_counts_its_questions(
        ws, monkeypatch):
    _reused_day(ws)
    _builds(monkeypatch)
    monkeypatch.setattr(rawdata, "requests_left", lambda w, d: (0, 0.0, []))
    said = []
    plan = daily.preview_plan(ws, [date(2026, 11, 18)], say=said.append)
    assert said == ["The question list for 2026-11-18 builds now: 1 questions still to ask. "
                    "The run replaces the reused list with it."]
    # Every question of the reused list is answered: only the new one is left.
    assert plan["days"]["2026-11-18"]["pools"] == {"p": {"questions": 1, "export": 0}}
    assert plan["days"]["2026-11-18"]["_cluster"] == 0
    assert plan["total"] == 1 + plan["probe"]


def test_the_preview_of_a_reused_day_says_when_the_list_still_cannot_be_built(ws, monkeypatch):
    _reused_day(ws)
    _builds(monkeypatch, fail=ValueError("still broken"))
    monkeypatch.setattr(rawdata, "requests_left", lambda w, d: (0, 0.0, []))
    said = []
    plan = daily.preview_plan(ws, [date(2026, 11, 18)], say=said.append)
    assert said == ["The question list for 2026-11-18 still cannot be built: ValueError: "
                    "still broken. The day was recorded with another day's list; the run "
                    "would reuse one again, and the day stays due."]
    assert plan["total"] == plan["probe"]       # the reused list is all answered


def _run_ready(ws, monkeypatch):
    _fixed_today(monkeypatch)
    client = _OkClient()
    monkeypatch.setattr(record, "client_from_workspace", lambda w: client)
    monkeypatch.setattr(rawdata, "export_days", lambda *a, **k: 0)
    monkeypatch.setattr(rawdata, "preview_export", lambda *a, **k: 0)
    monkeypatch.setattr(rawdata, "requests_left", lambda w, d: (0, 0.0, []))
    monkeypatch.setattr(record, "probe_retention", lambda w, **k: None)
    return client


def test_a_reused_day_is_completed_by_the_next_run_with_no_hand_step(ws, monkeypatch):
    from ascender.recorder import lists
    folder = _reused_day(ws)
    client = _run_ready(ws, monkeypatch)
    _builds(monkeypatch)
    d = date(2026, 11, 18)
    plan = daily.preview_plan(ws, [d], say=lambda s: None)
    assert daily.run_daily(ws, pause_s=0, out=lambda s: None, only=[d]) == 0
    asked = [q for q in client.asked if q.time and q.time.startswith("2026-11-18")]
    # The preview's count is the count the run sent.
    assert len(asked) == plan["total"] - plan["probe"] == 1
    assert asked[0].query == _NEW_Q
    assert not lists.list_was_reused(folder)
    assert daily.day_complete(ws, d)


def test_a_second_failure_puts_its_new_error_in_place_of_the_old(ws, monkeypatch):
    from ascender.recorder import lists
    folder = _reused_day(ws, why="ValueError: the first failure")
    _run_ready(ws, monkeypatch)
    _builds(monkeypatch, fail=ValueError("the second failure"))
    said = []
    daily.run_daily(ws, pause_s=0, out=said.append, only=[date(2026, 11, 18)])
    assert "ValueError: the second failure" in lists.list_not_built(folder)
    assert "first failure" not in (folder / "not_collected.json").read_text()
    assert not daily.day_complete(ws, date(2026, 11, 18))


def test_only_records_just_the_days_named(ws, monkeypatch):
    client = _run_ready(ws, monkeypatch)
    _builds(monkeypatch)
    daily.run_daily(ws, pause_s=0, out=lambda s: None, only=[date(2026, 11, 18)])
    assert {q.time[:10] for q in client.asked if q.time} == {"2026-11-18"}

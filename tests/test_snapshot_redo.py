"""A day recorded with another day's list (#417): where it is said, and
`ascender snapshot --redo DAY`. Fakes only; no network."""
from __future__ import annotations

import json
from datetime import date, datetime, timezone

import pytest

from ascender import guide, ledger, report
from ascender.bootstrap import files as bfiles
from ascender.recorder import lists
from ascender.snapshot import daily, redo, verdict as vd

NOW = datetime(2026, 11, 20, 12, 0, tzinfo=timezone.utc)
WHY = "ValueError: made-up build failure"


@pytest.fixture
def ws(tmp_path):
    w = tmp_path / "ws"
    (w / "snapshots" / "2026-11-17").mkdir(parents=True)
    (w / "snapshots" / "2026-11-17" / "questions.jsonl").write_text(json.dumps({
        "tool": "rule_pack", "label": "x", "kind": "instant", "time": "2026-11-17T23:59:59Z",
        "query": "max(up)"}) + "\n")
    (w / "cluster.yaml").write_text("cluster_id: c\nprometheus:\n  url: https://p.example.test\n"
                                    "  token_file: /nonexistent\npools:\n  - id: p\n"
                                    "    namespace: ns1\n")
    (w / "recording.yaml").write_text("start: 2026-11-17\n")
    assert lists.write_fallback_snapshot(date(2026, 11, 18), w, WHY) == "2026-11-17"
    return w


def _held_from(monkeypatch, day):
    monkeypatch.setattr(bfiles, "oldest_held", lambda w, today: (date.fromisoformat(day), []))


def _ledger(ws, days):
    p = vd.state_root(ws) / vd.CLUSTER / vd.LEDGER
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(json.dumps({"day": d}) + "\n" for d in days))


# --------------------------------------------------------------------------- #
# Where it is said
# --------------------------------------------------------------------------- #

def test_the_wait_line_names_the_day_its_error_and_the_way_out(ws):
    line = daily.reused_wait_line(ws)
    assert line.startswith("2026-11-18 holds back every later verdict: ")
    assert WHY in line and "ascender snapshot --redo 2026-11-18" in line


def test_a_second_failures_error_replaces_the_first_in_the_wait_line(ws):
    lists.write_fallback_snapshot(date(2026, 11, 18), ws, "KeyError: the second one")
    line = daily.reused_wait_line(ws)
    assert "KeyError: the second one" in line and WHY not in line


def test_no_reused_day_no_wait_line(ws):
    lists._set_list_note(ws / "snapshots" / "2026-11-18", None)
    assert daily.reused_wait_line(ws) is None


def test_a_reused_day_the_ledger_already_passed_is_not_named(ws):
    _ledger(ws, ["2026-11-18"])
    assert daily.reused_wait_line(ws) is None


def test_the_snapshots_verdicts_waiting_line_names_the_error(ws):
    days, wait = daily.verdict_plan(ws, lambda s: s != "2026-11-18", NOW)
    assert days == ["2026-11-17"]
    assert wait.startswith("2026-11-18 is not complete yet; later verdicts wait for it; ")
    assert WHY in wait and "--redo 2026-11-18" in wait


def test_the_maps_top_names_the_day_and_its_error(ws):
    doc = guide.build_map(ws)
    assert doc["top"]["verdicts_wait"] == daily.reused_wait_line(ws)
    lines = guide.top_lines(doc)
    assert any(l.startswith("  Verdicts wait: 2026-11-18 holds back every later verdict")
               and WHY in l for l in lines)


def test_bootstrap_status_names_the_day_and_its_error(ws, monkeypatch):
    from ascender.bootstrap import status
    from ascender.recorder import daily as rdaily
    monkeypatch.setattr(rdaily, "day_complete", lambda w, d, pools=None: d == date(2026, 11, 17))
    ctx = status.Context(workspace=ws, environ={}, cluster=object(), today=date(2026, 11, 20))
    check = status.check_snapshot(ctx)
    assert not check.done
    assert "2026-11-18 holds back every later verdict" in check.why and WHY in check.why


def test_a_reused_day_before_the_recording_start_is_not_told_to_redo(ws):
    vd.state_root(ws).mkdir(parents=True, exist_ok=True)
    _ledger(ws, ["2026-11-17"])
    (ws / "recording.yaml").write_text("start: 2026-11-19\n")
    assert daily.reused_wait_line(ws) is None
    _days, wait = daily.verdict_plan(ws, lambda s: s != "2026-11-18", NOW)
    assert wait.startswith("2026-11-18 is not complete yet")
    assert "ascender recording set-start 2026-11-19" in wait and "--redo" not in wait


# --------------------------------------------------------------------------- #
# `ascender snapshot --redo DAY`
# --------------------------------------------------------------------------- #

def _redo(ws, day="2026-11-18", *, confirm=False):
    said, recorded = [], []

    def record(w, d):
        recorded.append(d)
        return 0
    rc = redo.redo(ws, day, confirm=confirm, now=NOW, record_fn=record, out=said.append)
    return rc, "\n".join(said), recorded


def test_the_redo_preview_sends_and_changes_nothing(ws, monkeypatch):
    _held_from(monkeypatch, "2026-11-10")
    before = sorted(p.name for p in (ws / "snapshots").iterdir())
    rc, text, recorded = _redo(ws)
    assert rc == 2 and recorded == []
    assert "Nothing is sent or changed" in text and WHY in text and "--confirm" in text
    assert sorted(p.name for p in (ws / "snapshots").iterdir()) == before
    assert not ledger.workspace_events(ws).exists()
    assert "kubectl capture" not in text


def test_the_redo_preview_says_a_kubectl_capture_stays_with_the_old_folder(ws, monkeypatch):
    _held_from(monkeypatch, "2026-11-10")
    monkeypatch.setattr(redo.coll, "read_outcome", lambda folder: {"complete": True})
    rc, text, _ = _redo(ws)
    assert rc == 2 and "Its kubectl capture stays there too" in text


def test_redo_moves_the_folder_aside_records_the_day_and_logs_an_event(ws, monkeypatch):
    _held_from(monkeypatch, "2026-11-10")
    rc, text, recorded = _redo(ws, confirm=True)
    assert rc == 0 and recorded == [date(2026, 11, 18)]
    assert not (ws / "snapshots" / "2026-11-18").exists()
    kept = list((ws / "snapshots" / redo.SET_ASIDE).iterdir())
    assert [p.name for p in kept] == ["2026-11-18.20261120T120000Z"]
    assert (kept[0] / "questions.jsonl").is_file()       # kept, never deleted
    evs = ledger.read(ledger.workspace_events(ws))
    assert [e["kind"] for e in evs] == [redo.REDONE]
    assert redo.REDONE in report.EVENT_KINDS
    assert evs[0]["detail"]["day"] == "2026-11-18" and WHY in evs[0]["detail"]["list_not_built"]
    # The folder set aside is no day folder: it is not recorded or judged.
    assert [p.name for p in daily.wrap.day_folders(ws / "snapshots")] == ["2026-11-17"]


def test_redo_refuses_a_day_prometheus_no_longer_holds_whole(ws, monkeypatch):
    _held_from(monkeypatch, "2026-11-19")
    rc, text, recorded = _redo(ws, confirm=True)
    assert rc == 1 and recorded == []
    assert "no longer holds the whole of 2026-11-18" in text and "2026-11-19" in text
    assert (ws / "snapshots" / "2026-11-18").is_dir()


def test_redo_refuses_when_it_cannot_tell_what_prometheus_holds(ws):
    rc, text, recorded = _redo(ws, confirm=True)        # no probe yet
    assert rc == 1 and recorded == [] and "cannot tell" in text
    assert (ws / "snapshots" / "2026-11-18").is_dir()


def test_redo_refuses_a_day_the_verdict_ledger_holds(ws, monkeypatch):
    _held_from(monkeypatch, "2026-11-10")
    _ledger(ws, ["2026-11-17"])
    rc, text, recorded = _redo(ws, "2026-11-17", confirm=True)
    assert rc == 1 and recorded == []
    assert "verdict ledger already holds 2026-11-17" in text
    assert "snapshot check --day 2026-11-17" in text
    assert (ws / "snapshots" / "2026-11-17").is_dir()


@pytest.mark.parametrize("day,said", [
    ("2026-11-16", "no snapshot folder for 2026-11-16"),
    ("18 Nov", "is not a day like YYYY-MM-DD"),
])
def test_redo_refuses_a_day_with_no_folder_or_no_day(ws, monkeypatch, day, said):
    _held_from(monkeypatch, "2026-11-10")
    rc, text, recorded = _redo(ws, day, confirm=True)
    assert rc == 1 and recorded == [] and said in text


def test_redo_refuses_an_unfinished_day_and_one_before_the_start(ws, monkeypatch):
    _held_from(monkeypatch, "2026-11-10")
    (ws / "snapshots" / "2026-11-20").mkdir()
    rc, text, _ = _redo(ws, "2026-11-20", confirm=True)
    assert rc == 1 and "not a finished day yet" in text
    (ws / "recording.yaml").write_text("start: 2026-11-18\n")
    rc, text, _ = _redo(ws, "2026-11-17", confirm=True)
    assert rc == 1 and "before the recording start" in text


def test_the_snapshot_command_takes_redo(ws, monkeypatch, capsys):
    from ascender import cli
    _held_from(monkeypatch, "2026-11-10")
    monkeypatch.setenv("ASCENDER_WORKSPACE", str(ws))
    rc = cli.main(["snapshot", "--redo", "2026-11-18", "--workspace", str(ws)])
    assert rc == 2 and "Redo plan for 2026-11-18" in capsys.readouterr().out


@pytest.mark.parametrize("text", [None, "cluster_id: [not closed\n", "- a list\n"])
def test_a_cluster_yaml_that_does_not_read_is_named_and_nothing_moves(ws, monkeypatch, text):
    _held_from(monkeypatch, "2026-11-10")
    if text is None:
        (ws / "cluster.yaml").unlink()
    else:
        (ws / "cluster.yaml").write_text(text)
    rc, said, recorded = _redo(ws)
    assert rc == 1 and recorded == []
    assert "3. The next `ascender snapshot`" in said and "Fix this first: cluster.yaml" in said
    rc, said, recorded = _redo(ws, confirm=True)
    assert rc == 1 and recorded == [] and said.startswith("REFUSED: cluster.yaml")
    assert (ws / "snapshots" / "2026-11-18" / "questions.jsonl").is_file()
    assert not (ws / "snapshots" / redo.SET_ASIDE).exists()


def test_without_redo_the_snapshot_command_runs_as_before(ws, monkeypatch):
    from ascender import cli
    seen = []
    monkeypatch.setattr(daily, "run", lambda w, **kw: seen.append((w, kw)) or 0)
    assert cli.main(["snapshot", "--no-kube", "--workspace", str(ws)]) == 0
    assert seen == [(ws, {"confirm": False, "no_kube": True, "pause_s": 0.5})]

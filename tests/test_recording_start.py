"""`ascender recording set-start` (issue #416): the recording start and the
verdict chain kept in step. Fakes only: a made-up workspace under
tmp_path, the snapshot tests' fake detectors, and a set of complete days
in place of the recorder's check. No network."""
from __future__ import annotations

import json
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

import detect_fakes as fk
from ascender import cli, ledger, report, unattended
from ascender.bootstrap import files as bfiles, status
from ascender.recorder import daily as rdaily, start
from ascender.snapshot import daily, verdict as vd
from detectors.core import scope

from test_snapshot_daily import fake_run_detect

DAYS = [f"2026-11-{n}" for n in range(10, 15)]          # 10 to 14
D = [date.fromisoformat(d) for d in DAYS]
TODAY = date(2026, 11, 15)                               # yesterday: the 14th
NOW = datetime(2026, 11, 15, 1, 30, tzinfo=timezone.utc)
RECORDING = ("# made up for a test\n"
             "start: {start}\n"
             "epp_info_from: 2026-11-10\n"
             "pod_traffic_from: 2026-11-10\n")


@pytest.fixture
def env(tmp_path, monkeypatch):
    ws = tmp_path / "ws"
    fk.write_cluster(ws / "cluster.yaml", fk.SINGLE)
    for d in DAYS:
        fk.write_snapshot(ws / "snapshots" / d, cluster_id="solo", moment=f"{d}T23:59:59Z",
                          bodies=fk.single_bodies())
    complete = set(DAYS)
    monkeypatch.setattr(rdaily, "day_complete",
                        lambda w, d, pools=None: d.isoformat() in complete)
    monkeypatch.setattr("ascender.recorder.record._prom_host", lambda w: "prom.example.test")
    monkeypatch.delenv(unattended.ENV, raising=False)
    return ws, complete


def _recording(ws, s):
    (ws / "recording.yaml").write_text(RECORDING.format(start=s))


def _snapshot(ws, *, confirm=True):
    lines = []
    rc = daily.run(ws, confirm=confirm, now=NOW, record_fn=lambda w: 0,
                   run_detect=fake_run_detect(), out=lines.append)
    return rc, lines


def _judged(ws):
    return [l["day"] for l in vd.ledger(ws)]


def _tree(ws):
    return {p.relative_to(ws).as_posix(): p.read_bytes() for p in sorted(ws.rglob("*"))
            if p.is_file()}


def _stuck(ws, complete):
    """A chain whose newest verdict is the 10th, with the 11th not complete."""
    _recording(ws, DAYS[0])
    complete.discard(DAYS[1])
    vd.run_verdict(ws, DAYS[0], run_detect=fake_run_detect())
    daily.build_record(ws, scope.load_cluster(ws / "cluster.yaml"), DAYS[0], NOW, None)


# --------------------------------------------------------------------------- #
# Later, over a day that is not complete: the chain starts again
# --------------------------------------------------------------------------- #


def test_moving_the_start_past_a_day_the_chain_waits_on_starts_the_chain_again(env):
    ws, complete = env
    _stuck(ws, complete)
    (ws / "signals").mkdir()
    (ws / "signals" / "ticks.jsonl").write_text(
        json.dumps({"snapshot_id": DAYS[0], "ticked_at": "x"}) + "\n")
    p = start.plan(ws, D[3], today=TODAY)
    assert p["stuck"] == [DAYS[1]] and p["restart"] and p["not_due"] == [DAYS[1]]
    assert p["days"] == [DAYS[0]] and p["pools"] == ["main"] and p["ticked"] == [DAYS[0]]
    text = "\n".join(start.words(p))
    assert f"wait for good on {DAYS[1]}" in text and "every pool" in text
    assert "Ticked days set aside" in text

    res = start.apply(ws, D[3], who="Avery", today=TODAY, at="2026-11-15T02:00:00Z")
    aside = ws / res["set_aside"]
    assert res["set_aside"] == "set-aside/verdicts-2026-11-15"
    # The old chain sits in the dated folder; nothing of it is lost.
    old = (aside / "tool-state" / "_cluster" / vd.LEDGER).read_text()
    assert json.loads(old)["day"] == DAYS[0]
    assert (aside / "tool-state" / "_cluster" / vd.SEED).is_file()
    assert (aside / "tool-state" / "main").is_dir()
    assert (aside / "snapshots" / DAYS[0] / "verdict" / "summary.json").is_file()
    assert (aside / "snapshots" / DAYS[0] / "state-after" / "main").is_dir()
    kept = json.loads((aside / "snapshots" / DAYS[0] / "snapshot.json").read_text())
    assert "ran_at" in kept["verdict"]
    assert DAYS[0] in (aside / "signals" / "ticks.jsonl").read_text()
    assert (ws / "signals" / "ticks.jsonl").read_text() == ""
    assert json.loads((aside / start.RECORD).read_text())["who"] == "Avery"
    # The seeds stay; the live chain is empty.
    assert (ws / "tool-state" / "_seeds" / "main").is_dir()
    assert vd.ledger(ws) == [] and vd.seed_info(ws) is None
    assert not (ws / "snapshots" / DAYS[0] / "verdict").exists()
    assert (json.loads((ws / "snapshots" / DAYS[0] / "snapshot.json").read_text())
            ["verdict"] == {"not_collected": "the verdict run has not run on it yet"})
    assert rdaily.recording_start(ws) == D[3]

    # No hand step: the next snapshot runs verdicts from the new start.
    rc, lines = _snapshot(ws)
    assert rc == 0, lines
    assert _judged(ws) == DAYS[3:]
    assert vd.seed_info(ws)["first_day"] == DAYS[3]


def test_the_preview_sends_and_changes_nothing(env, capsys):
    ws, complete = env
    _stuck(ws, complete)
    before = _tree(ws)
    rc = cli.main(["recording", "set-start", DAYS[3], "--workspace", str(ws)])
    out = capsys.readouterr().out
    assert rc == 2 and "Nothing is sent or changed" in out
    assert _tree(ws) == before


# --------------------------------------------------------------------------- #
# Later, with every day in between complete: only the start moves
# --------------------------------------------------------------------------- #


def test_moving_the_start_later_over_complete_days_keeps_the_chain(env):
    ws, complete = env
    _recording(ws, DAYS[0])
    vd.run_verdict(ws, DAYS[0], run_detect=fake_run_detect())
    p = start.plan(ws, D[3], today=TODAY)
    assert p["stuck"] == [] and not p["restart"] and p["not_due"] == []
    res = start.apply(ws, D[3], who="Avery", today=TODAY)
    assert res["set_aside"] is None and not (ws / start.SET_ASIDE).exists()
    assert _judged(ws) == DAYS[:1]
    rc, lines = _snapshot(ws)
    assert rc == 0, lines
    assert _judged(ws) == DAYS                    # the chain goes on through the 11th to 13th


# --------------------------------------------------------------------------- #
# Earlier: recorded but not judged, unless the chain starts again
# --------------------------------------------------------------------------- #


def _late_chain(ws):
    _recording(ws, DAYS[2])
    vd.run_verdict(ws, DAYS[2], run_detect=fake_run_detect())
    vd.run_verdict(ws, DAYS[3], run_detect=fake_run_detect())


def test_moving_the_start_earlier_names_the_days_not_judged(env):
    ws, _ = env
    _late_chain(ws)
    p = start.plan(ws, D[0], today=TODAY)
    assert p["unjudged"] == DAYS[:2] and not p["restart"]
    assert any("Recorded but not judged: 2026-11-10 to 2026-11-11" in l and "--restart" in l
               for l in start.words(p))
    res = start.apply(ws, D[0], who="Avery", today=TODAY)
    assert res["set_aside"] is None and res["backup"]
    ctx = status.Context(workspace=ws, environ={}, today=TODAY)
    ctx.cluster = object()
    notes = status.check_snapshot(ctx).notes
    assert any("recorded but not judged" in n and "--restart" in n for n in notes), notes
    _snapshot(ws)
    assert _judged(ws) == DAYS[2:]                # the early days stay unjudged


def test_moving_the_start_earlier_with_restart_judges_them_again(env):
    ws, _ = env
    _late_chain(ws)
    p = start.plan(ws, D[0], restart=True, today=TODAY)
    assert p["restart"] and p["days"] == DAYS[2:4]
    res = start.apply(ws, D[0], who="Avery", restart=True, today=TODAY)
    assert (ws / res["set_aside"] / "snapshots" / DAYS[2] / "verdict").is_dir()
    rc, lines = _snapshot(ws)
    assert rc == 0, lines
    assert _judged(ws) == DAYS                    # offline, from the stored days


# --------------------------------------------------------------------------- #
# A hand edit: say why the chain waits, and name the command
# --------------------------------------------------------------------------- #


def test_a_chain_waiting_on_a_day_before_the_start_names_the_command(env):
    ws, complete = env
    _stuck(ws, complete)
    _recording(ws, DAYS[3])                      # moved by hand
    rc, lines = _snapshot(ws, confirm=False)
    want = f"run `ascender recording set-start {DAYS[3]}`"
    assert any("will never be recorded" in l and want in l for l in lines), lines
    rc, lines = _snapshot(ws)
    assert rc == 1
    assert any(l.startswith("Verdicts waiting") and want in l for l in lines), lines
    ctx = status.Context(workspace=ws, environ={}, today=TODAY)
    ctx.cluster = object()
    notes = status.check_snapshot(ctx).notes
    assert any(f"waits on {DAYS[1]}" in n and "will never be recorded" in n
               and f"ascender recording set-start {DAYS[3]}" in n for n in notes), notes


def test_a_new_chain_does_not_start_before_the_recording_start(env):
    ws, complete = env
    _recording(ws, DAYS[3])
    complete.discard(DAYS[1])                    # an old folder, never recorded again
    days, why = daily.verdict_plan(ws, lambda s: s in complete, NOW)
    assert days == DAYS[3:] and why is None


# --------------------------------------------------------------------------- #
# The write: backup, other keys, event, refusals
# --------------------------------------------------------------------------- #


def test_the_write_keeps_the_other_keys_backs_up_and_logs_an_event(env):
    ws, _ = env
    _recording(ws, DAYS[2])
    res = start.apply(ws, D[0], who="Avery", today=TODAY, at="2026-11-15T02:00:00Z")
    assert res["backup"] == "recording.yaml.bak-2026-11-15"
    assert (ws / res["backup"]).read_text() == RECORDING.format(start=DAYS[2])
    assert (ws / "recording.yaml").read_text() == RECORDING.format(start=DAYS[0])
    assert res["due_now"] == []                   # every day is complete already
    ev = [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == start.KIND]
    assert len(ev) == 1 and ev[0]["who"] == "Avery" and ev[0]["event_id"] == res["event"]
    assert start.KIND in report.EVENT_KINDS
    assert ev[0]["detail"]["old"] == DAYS[2] and ev[0]["detail"]["new"] == DAYS[0]
    from ascender import owner_files                                     # issue #426
    assert ev[0]["detail"][owner_files.KEY] == [{
        "file": "recording.yaml",
        "sha256_before": owner_files.sha(RECORDING.format(start=DAYS[2]).encode()),
        "sha256_after": owner_files.sha(RECORDING.format(start=DAYS[0]).encode())}]


def test_nothing_to_change_writes_nothing(env):
    ws, _ = env
    _recording(ws, DAYS[0])
    before = _tree(ws)
    res = start.apply(ws, D[0], who="Avery", today=TODAY)
    assert res["event"] is None and _tree(ws) == before


@pytest.mark.parametrize("kw, why", [
    ({"who": ""}, "--by"),
    ({"who": "Avery", "environ": {unattended.ENV: "1"}}, None),
])
def test_refused_without_a_name_or_unattended(env, kw, why):
    ws, _ = env
    _recording(ws, DAYS[0])
    with pytest.raises((start.StartError, unattended.Refused)) as exc:
        start.apply(ws, D[2], today=TODAY, **kw)
    if why:
        assert why in str(exc.value)
    assert rdaily.recording_start(ws) == D[0]


@pytest.mark.parametrize("who", ["ascender", "Agent", " tick ", "standing-rule"])
def test_a_name_that_is_no_person_is_refused_before_anything_moves(env, who, capsys):
    ws, complete = env
    _stuck(ws, complete)
    before = _tree(ws)
    with pytest.raises(start.StartError, match="not a person"):
        start.apply(ws, D[3], who=who, today=TODAY)
    rc = cli.main(["recording", "set-start", DAYS[3], "--confirm", "--by", who,
                   "--workspace", str(ws)])
    assert rc == 1 and "STOPPED:" in capsys.readouterr().out
    assert _tree(ws) == before


def test_a_start_line_it_cannot_change_is_refused_before_anything_moves(env):
    ws, complete = env
    _stuck(ws, complete)
    (ws / "recording.yaml").write_text(f'"start": {DAYS[0]}\nepp_info_from: 2026-11-10\n')
    before = _tree(ws)
    with pytest.raises(start.StartError, match="one `start:` line"):
        start.apply(ws, D[3], who="Avery", today=TODAY)
    assert _tree(ws) == before


@pytest.mark.parametrize("text", [None, "cluster_id: [not closed\n", "- a list\n"])
@pytest.mark.parametrize("more", [[], ["--confirm", "--by", "Avery"]])
def test_a_cluster_yaml_that_does_not_read_stops_with_one_line(env, capsys, text, more):
    ws, complete = env
    _stuck(ws, complete)
    if text is None:
        (ws / "cluster.yaml").unlink()
    else:
        (ws / "cluster.yaml").write_text(text)
    before = _tree(ws)
    rc = cli.main(["recording", "set-start", DAYS[3], "--workspace", str(ws), *more])
    out = capsys.readouterr().out
    assert rc == 1 and out.startswith("STOPPED: cluster.yaml cannot be read"), out
    assert _tree(ws) == before


def test_only_days_with_a_folder_are_named_as_recorded(env):
    ws, complete = env
    _late_chain(ws)
    for n in ("08", "09"):                       # never recorded: no folder
        complete.discard(f"2026-11-{n}")
    p = start.plan(ws, date(2026, 11, 8), today=TODAY)
    assert p["unjudged"] == DAYS[:2]
    assert p["wont_judge"] == ["2026-11-08", "2026-11-09"]
    text = "\n".join(start.words(p))
    assert "Recorded but not judged: 2026-11-10 to 2026-11-11" in text
    assert "Will be recorded but not judged: 2026-11-08 to 2026-11-09" in text


def test_a_day_after_today_is_refused(env):
    ws, _ = env
    _recording(ws, DAYS[0])
    with pytest.raises(start.StartError, match="after today"):
        start.plan(ws, TODAY + timedelta(days=1), today=TODAY)


def test_a_verdict_run_that_did_not_finish_is_refused(env):
    ws, complete = env
    _stuck(ws, complete)
    (ws / "tool-state" / "_cluster" / vd.RUNNING).write_text("{}")
    with pytest.raises(start.StartError, match="did not finish"):
        start.apply(ws, D[3], who="Avery", today=TODAY)
    assert _judged(ws) == DAYS[:1]


def test_the_files_step_names_the_command(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    _recording(ws, DAYS[0])
    with pytest.raises(bfiles.FilesError, match="ascender recording set-start"):
        bfiles.draft(ws, by="Avery", today=TODAY, start=DAYS[1])

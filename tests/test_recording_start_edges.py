"""`ascender recording set-start`: the refusals, preview lines and CLI
output the main tests do not reach (ascender/recorder/start.py). Fakes
only: the made-up workspace of test_recording_start. No network."""
from __future__ import annotations

import json

import pytest

from ascender import cli
from ascender.cases import store
from ascender.recorder import daily as rdaily, start
from ascender.snapshot import seeds, verdict as vd

from test_snapshot_daily import fake_run_detect
from test_recording_start import (D, DAYS, RECORDING, TODAY, _judged, _late_chain,
                                  _recording, _stuck, _tree, env)  # noqa: F401 - fixture


def _seed_record(ws):
    """The one pool's seed.json, made writable (seeds are kept read-only)."""
    pid, rec = next(iter(vd.pool_starts(vd.seed_info(ws)).items()))
    path = seeds.seed_folder(ws, pid, rec["seed_id"]) / seeds.RECORD
    path.chmod(0o644)
    return pid, rec["seed_id"], path


# --------------------------------------------------------------------------- #
# The plan and its words
# --------------------------------------------------------------------------- #


def test_one_day_is_named_by_itself():
    assert start._span([DAYS[0]]) == DAYS[0]
    assert start._span([]) == "none"
    assert start._span(DAYS[:2]) == f"{DAYS[0]} to {DAYS[1]} (2 days)"


def test_a_recording_yaml_that_does_not_read_is_refused(env):
    ws, _ = env
    (ws / "recording.yaml").write_text("start: [not closed\n")
    with pytest.raises(start.StartError, match="recording.yaml cannot be read"):
        start.plan(ws, D[0], today=TODAY)


def test_no_verdict_yet_says_so_and_restart_has_nothing_to_start_again(env):
    ws, _ = env
    _recording(ws, DAYS[0])
    p = start.plan(ws, D[2], restart=True, today=TODAY)
    assert p["newest"] is None and not p["restart"] and p["changed"]
    text = "\n".join(start.words(p))
    assert "Verdict chain: no verdict yet" in text
    assert "there is no verdict yet, so there is nothing to start again" in text


def test_a_pool_started_from_a_seed_is_named_with_the_command_to_use_it_again(env):
    ws, complete = env
    _stuck(ws, complete)
    pid, sid, rec = _seed_record(ws)
    rec.write_text(json.dumps({"kind": "fitted"}))
    p = start.plan(ws, D[3], today=TODAY)
    assert p["seeded"] == {pid: sid}
    text = "\n".join(start.words(p))
    assert f"Pool {pid} started from seed {sid}" in text
    assert f"ascender snapshot seed use --pool {pid} <seed>" in text


def test_an_empty_seed_is_not_named(env):
    ws, complete = env
    _stuck(ws, complete)
    *_, rec = _seed_record(ws)
    rec.write_text(json.dumps({"kind": "empty"}))
    assert start.plan(ws, D[3], today=TODAY)["seeded"] == {}


def test_a_seed_record_that_does_not_read_counts_as_a_seed(env):
    ws, complete = env
    _stuck(ws, complete)
    pid, sid, rec = _seed_record(ws)
    rec.write_text("{not json")
    assert start.plan(ws, D[3], today=TODAY)["seeded"] == {pid: sid}


def test_open_findings_seen_on_a_set_aside_day_are_named(env, monkeypatch):
    ws, complete = env
    _stuck(ws, complete)
    cases = [{"case_id": "c-1", "number": 7, "signals": [{"days": [DAYS[0]]}]},
             {"case_id": "c-2", "signals": [{"days": [DAYS[4]]}]},
             {"case_id": "c-3", "signals": None}]
    monkeypatch.setattr(store.LocalWorkQueue, "open_cases", lambda self: cases)
    p = start.plan(ws, D[3], today=TODAY)
    assert p["findings"] == ["7"]
    assert "Open findings seen on those days: 7. They stay as they are" in \
        "\n".join(start.words(p))


def test_a_finding_without_a_number_is_named_by_its_id(env, monkeypatch):
    ws, complete = env
    _stuck(ws, complete)
    monkeypatch.setattr(store.LocalWorkQueue, "open_cases",
                        lambda self: [{"case_id": "c-9", "signals": [{"days": [DAYS[0]]}]}])
    assert start.plan(ws, D[3], today=TODAY)["findings"] == ["c-9"]


def test_findings_that_cannot_be_read_name_none(env, monkeypatch):
    ws, complete = env
    _stuck(ws, complete)

    def broken(self):
        raise OSError("made up")
    monkeypatch.setattr(store.LocalWorkQueue, "open_cases", broken)
    assert start.plan(ws, D[3], today=TODAY)["findings"] == []


def test_a_verdict_run_that_did_not_finish_is_said_in_the_preview(env):
    ws, complete = env
    _stuck(ws, complete)
    (ws / "tool-state" / "_cluster" / vd.RUNNING).write_text("{}")
    p = start.plan(ws, D[3], today=TODAY)
    assert p["running"]
    assert any("--confirm is refused" in l for l in start.words(p))


# --------------------------------------------------------------------------- #
# The set-aside
# --------------------------------------------------------------------------- #


def test_a_second_set_aside_on_the_same_day_gets_its_own_folder(env):
    ws, _ = env
    _late_chain(ws)
    first = start.apply(ws, D[2], who="Avery", restart=True, today=TODAY,
                        at="2026-11-15T02:00:00Z")
    assert first["set_aside"] == "set-aside/verdicts-2026-11-15"
    assert first["backup"] is None               # the start did not move
    vd.run_verdict(ws, DAYS[2], run_detect=fake_run_detect())
    second = start.apply(ws, D[2], who="Avery", restart=True, today=TODAY,
                         at="2026-11-15T03:00:00Z")
    assert second["set_aside"] == "set-aside/verdicts-2026-11-15-2"
    assert json.loads((ws / first["set_aside"] / start.RECORD).read_text())["at"] \
        == "2026-11-15T02:00:00Z"
    assert (ws / second["set_aside"] / "snapshots" / DAYS[2] / "verdict").is_dir()


def test_the_set_aside_keeps_the_asked_versions_marker_and_blank_tick_lines(env):
    ws, complete = env
    _stuck(ws, complete)
    from ascender.snapshot import daily as sdaily
    marker = ws / "tool-state" / vd.CLUSTER / sdaily.ASKED_VERSIONS
    marker.write_text('{"asked": true}')
    (ws / "tool-state" / "loose.txt").write_text("a file, not a pool")
    (ws / "signals").mkdir()
    other = json.dumps({"snapshot_id": DAYS[4], "ticked_at": "x"}) + "\n"
    (ws / "signals" / "ticks.jsonl").write_text(
        json.dumps({"snapshot_id": DAYS[0], "ticked_at": "x"}) + "\n\n" + other)
    res = start.apply(ws, D[3], who="Avery", today=TODAY, at="2026-11-15T02:00:00Z")
    aside = ws / res["set_aside"]
    assert marker.read_text() == '{"asked": true}'
    assert not (aside / "tool-state" / vd.CLUSTER / sdaily.ASKED_VERSIONS).exists()
    assert (aside / "tool-state" / "loose.txt").read_text() == "a file, not a pool"
    assert (ws / "signals" / "ticks.jsonl").read_text() == "\n" + other
    assert DAYS[0] in (aside / "signals" / "ticks.jsonl").read_text()


def test_a_set_aside_day_whose_folder_is_gone_is_not_rebuilt(env, monkeypatch):
    ws, complete = env
    _stuck(ws, complete)
    from ascender.snapshot import daily as sdaily
    built = []
    monkeypatch.setattr(sdaily, "build_record", lambda *a, **k: built.append(a[2]))
    p = dict(start.plan(ws, D[3], today=TODAY), days=[DAYS[0], "2026-11-01"])
    start.set_aside(ws, p, who="Avery", at="2026-11-15T02:00:00Z")
    assert built == [DAYS[0]]


# --------------------------------------------------------------------------- #
# The write: the backup's name and the read-back
# --------------------------------------------------------------------------- #


def test_a_backup_with_other_bytes_gets_a_hashed_name(env):
    ws, _ = env
    _recording(ws, DAYS[2])
    (ws / "recording.yaml.bak-2026-11-15").write_text("an older backup\n")
    name = start.write_start(ws, DAYS[0], "2026-11-15T02:00:00Z")
    assert name.startswith("recording.yaml.bak-2026-11-15-") and len(name) == 38
    assert (ws / name).read_text() == RECORDING.format(start=DAYS[2])
    assert (ws / "recording.yaml.bak-2026-11-15").read_text() == "an older backup\n"


def test_a_backup_with_the_same_bytes_is_kept_as_it_is(env):
    ws, _ = env
    _recording(ws, DAYS[2])
    b = ws / "recording.yaml.bak-2026-11-15"
    b.write_text(RECORDING.format(start=DAYS[2]))
    assert start.write_start(ws, DAYS[0], "2026-11-15T02:00:00Z") == b.name
    assert sorted(p.name for p in ws.glob("recording.yaml.bak-*")) == [b.name]


def test_a_start_that_does_not_read_back_puts_the_old_file_back(env, monkeypatch):
    ws, _ = env
    _recording(ws, DAYS[2])
    monkeypatch.setattr(rdaily, "recording_start", lambda w: D[2])
    with pytest.raises(start.StartError, match="did not read back"):
        start.write_start(ws, DAYS[0], "2026-11-15T02:00:00Z")
    assert (ws / "recording.yaml").read_text() == RECORDING.format(start=DAYS[2])


# --------------------------------------------------------------------------- #
# The CLI
# --------------------------------------------------------------------------- #


def test_a_day_that_is_not_a_day_stops_with_one_line(env, capsys):
    ws, _ = env
    _recording(ws, DAYS[0])
    rc = cli.main(["recording", "set-start", "11/12", "--workspace", str(ws)])
    assert rc == 1
    assert capsys.readouterr().out == "STOPPED: '11/12' is not a day like YYYY-MM-DD\n"


def test_the_preview_with_nothing_to_change_says_so_and_exits_0(env, capsys):
    ws, _ = env
    _recording(ws, DAYS[0])
    before = _tree(ws)
    rc = cli.main(["recording", "set-start", DAYS[0], "--workspace", str(ws)])
    out = capsys.readouterr().out
    assert rc == 0 and out.startswith("Preview. Nothing is sent or changed by it.\n")
    assert "Recording start: 2026-11-10, unchanged." in out
    assert out.endswith("Nothing to change.\n") and "--confirm" not in out
    assert _tree(ws) == before


def test_the_preview_with_work_asks_for_confirm(env, capsys):
    ws, _ = env
    _recording(ws, DAYS[0])
    rc = cli.main(["recording", "set-start", DAYS[2], "--workspace", str(ws)])
    out = capsys.readouterr().out
    assert rc == 2 and out.endswith("Re-run with --confirm --by NAME to do it.\n")


def test_confirm_with_nothing_to_change_says_the_start(env, capsys):
    ws, _ = env
    _recording(ws, DAYS[0])
    rc = cli.main(["recording", "set-start", DAYS[0], "--confirm", "--by", "Avery",
                   "--workspace", str(ws)])
    assert rc == 0
    assert capsys.readouterr().out == "Nothing to change: the recording start is 2026-11-10.\n"


def test_confirm_says_the_set_aside_the_new_start_and_the_event(env, capsys):
    ws, complete = env
    _stuck(ws, complete)
    rc = cli.main(["recording", "set-start", DAYS[3], "--confirm", "--by", "Avery",
                   "--workspace", str(ws)])
    out = capsys.readouterr().out.splitlines()
    assert rc == 0, out
    assert out[0].startswith("Set aside the verdict chain in set-aside/verdicts-")
    assert out[0].endswith(f"runs verdicts from {DAYS[3]}.")
    assert out[1].startswith(f"recording.yaml: start {DAYS[0]} -> {DAYS[3]} (old file kept "
                             "as recording.yaml.bak-")
    assert out[2].startswith("Event ") and out[2].endswith(" written to events.jsonl.")
    assert len(out) == 3
    assert rdaily.recording_start(ws) == D[3] and _judged(ws) == []


def test_confirm_with_only_a_restart_does_not_name_a_backup(env, capsys):
    ws, _ = env
    _late_chain(ws)
    rc = cli.main(["recording", "set-start", DAYS[2], "--restart", "--confirm", "--by",
                   "Avery", "--workspace", str(ws)])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "Set aside the verdict chain" in out and "recording.yaml: start" not in out
    assert not list(ws.glob("recording.yaml.bak-*"))
    assert _judged(ws) == []


def test_confirm_with_only_a_new_start_names_no_set_aside(env, capsys):
    ws, _ = env
    _recording(ws, DAYS[2])
    rc = cli.main(["recording", "set-start", DAYS[0], "--confirm", "--by", "Avery",
                   "--workspace", str(ws)])
    out = capsys.readouterr().out
    assert rc == 0, out
    assert "Set aside" not in out and f"start {DAYS[2]} -> {DAYS[0]}" in out
    assert not (ws / start.SET_ASIDE).exists()


def test_no_workspace_to_be_found_exits_2_and_changes_nothing(tmp_path, monkeypatch,
                                                               capsys):
    from detectors.core import facts
    here = tmp_path / "not-a-workspace"
    here.mkdir()
    monkeypatch.setenv("HOME", str(tmp_path / "home"))
    monkeypatch.delenv(facts.WORKSPACE_ENV, raising=False)
    monkeypatch.chdir(here)
    rc = cli.main(["recording", "set-start", DAYS[0]])
    err = capsys.readouterr()
    assert rc == 2 and err.out == "" and err.err.startswith("ascender record: ")
    assert list(here.iterdir()) == []

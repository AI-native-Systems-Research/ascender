"""Today's data so far, recorded apart from the days of record
(ascender/recorder/so_far.py; owner, 2026-12-09: "whatever is available,
even if it's less than a day"). No network: a made-up Prometheus answers.
Every workspace is a scratch folder."""
from __future__ import annotations

import gzip
import os
from pathlib import Path
import json
from datetime import datetime, timezone

import pytest

from ascender import ledger, owner_words, unattended
from ascender.recorder import lists, rawdata, record, so_far
from ascender.recorder.model import Reply
from ascender.recorder.prom import SafetyError

NOW = datetime(2026, 12, 9, 10, 5, 30, tzinfo=timezone.utc)
MOMENT = "2026-12-09T10:05:00Z"
METRIC = "vllm:gpu_cache_usage_perc"
WHO = "Avery"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text("cluster_id: c\nprometheus:\n  url: https://p.example.test\n"
                                    "  token_file: /nonexistent\npools:\n  - id: p\n"
                                    "    namespace: ns1\n")
    (w / "recording.yaml").write_text("start: 2026-12-09\n")
    (w / "rules").mkdir()
    return w


class _Prom:
    """Made-up answers: one metric with 2 series, data from 5 hours ago."""

    def __init__(self, hours=5):
        self.asked, self.hours = [], hours

    def ask(self, q):
        self.asked.append(q)
        if q.kind == "range":
            end = datetime.strptime(q.end, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
            first = NOW.timestamp() - self.hours * 3600
            pts = [[t, "1"] for t in range(int(first), int(end.timestamp()) + 1, 600)
                   if t >= first]
            body = {"status": "success", "data": {"resultType": "matrix", "result": [
                {"metric": {"__name__": METRIC, "namespace": "ns1", "pod": "a"},
                 "values": pts}] if pts else []}}
        elif "count by (metric)" in q.query:
            body = {"status": "success", "data": {"resultType": "vector", "result": [
                {"metric": {"metric": METRIC}, "value": [0, "2"]}]}}
        else:
            body = {"status": "success", "data": {"resultType": "vector", "result": []}}
        return Reply(question=q, captured_at="2026-12-09T10:06:00Z", ok=True, http_status=200,
                     body=body)

    def close(self):
        pass


def _go(ws, **kw):
    code = so_far.plan(ws, now=NOW)["code"]
    return so_far.capture(ws, digest=code, who=WHO, quote=f"yes {code}", client=kw.pop(
        "client", _Prom()), now=NOW, build=lambda d, sw: [], pause_s=0,
        out=kw.pop("out", lambda s: None), **kw)


def test_the_plan_reads_nothing_and_gives_a_short_code(ws):
    p = so_far.plan(ws, now=NOW)
    assert p["moment"] == MOMENT and p["day"] == "2026-12-09" and p["pools"] == ["p"]
    assert p["host"] == "p.example.test" and len(p["code"]) == 12
    assert not (ws / "so-far").exists()


def test_a_capture_is_asked_at_now_and_kept_apart_from_the_days_of_record(ws):
    prom = _Prom()
    got = _go(ws, client=prom)
    assert not (ws / "snapshots").exists()                 # no day of record touched
    sw = so_far.scratch(ws)
    assert (sw / "cluster.yaml").is_symlink() and (sw / "rules").is_symlink()
    assert not (sw / "snapshots").is_symlink()
    snap = sw / "snapshots" / "2026-12-09"
    assert {q.time for q in prom.asked if q.kind == "instant"} - {None} == {MOMENT}
    ends = sorted(q.end for q in prom.asked if q.kind == "range")
    assert ends[-1] == MOMENT                               # the export stops at now
    assert list((snap / "series").glob("*/*.json.gz"))
    assert got["hours"] == {"p": pytest.approx(5.0, abs=0.2)}
    assert got["requests"] == len(prom.asked)
    info = json.loads((snap / so_far.INFO).read_text())
    assert info["moment"] == MOMENT and info["who"] == WHO
    assert so_far.latest(ws)["moment"] == MOMENT
    [ev] = [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == so_far.CAPTURED]
    assert ev["who"] == WHO and ev["detail"]["quote"].endswith(info["code"])
    assert lists.moment_for("2026-12-09") == "2026-12-09T23:59:59Z"   # the override is gone


def test_hours_are_at_most_a_day(ws):
    assert _go(ws, client=_Prom(hours=40))["hours"]["p"] == 24.0


def test_a_new_capture_replaces_the_old_one(ws):
    _go(ws)
    old = so_far.scratch(ws) / "snapshots" / "2026-12-09" / "stale.txt"
    old.write_text("x")
    _go(ws)
    assert not old.exists()
    assert not (so_far.scratch(ws) / so_far.LAST).exists()  # the last one is gone
    assert (ws / "rules").is_dir()                          # the linked folder is untouched


@pytest.mark.parametrize("digest,quote,match", [
    ("000000000000", "yes 000000000000", "short code"),
    (None, "  ", "own words")])
def test_without_the_owners_yes_nothing_is_read(ws, digest, quote, match):
    code = so_far.plan(ws, now=NOW)["code"]
    prom = _Prom()
    with pytest.raises(so_far.SoFarError, match=match):
        so_far.capture(ws, digest=digest or code, who=WHO, quote=quote, client=prom, now=NOW,
                       build=lambda d, sw: [], out=lambda s: None)
    assert prom.asked == [] and not (ws / "so-far").exists()


def test_a_plain_yes_without_the_code_is_enough(ws):
    """#418: the agent passes the code with --digest; the owner's words need
    not hold it. The event says which kind of yes it was."""
    code = so_far.plan(ws, now=NOW)["code"]
    so_far.capture(ws, digest=code, who=WHO, quote="yes, go ahead and read today",
                   client=_Prom(), now=NOW, build=lambda d, sw: [], pause_s=0,
                   out=lambda s: None)
    [ev] = [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == so_far.CAPTURED]
    assert ev["detail"]["quote"] == "yes, go ahead and read today"
    assert ev["detail"]["reply_has_code"] is False


def test_the_command_takes_a_plain_yes_and_warns(ws, monkeypatch, capsys):
    import argparse
    got = _go(ws)
    seen = {}
    monkeypatch.setattr(so_far, "capture", lambda w, **kw: seen.update(kw) or got)
    code = so_far.plan(ws)["code"]
    args = argparse.Namespace(workspace=str(ws), yes_word="approve", digest=code, who=WHO,
                              quote="yes please")
    assert so_far._cmd(args) == 0
    assert seen["quote"] == "yes please"
    assert owner_words.WARNING in capsys.readouterr().out


def test_the_yes_has_its_own_first_words(ws, monkeypatch, capsys):
    """#418 phase 2: the yes is `record so-far approve`, so a rule in the
    agent tool that asks on those words never asks on the preview."""
    from ascender import cli
    got = _go(ws)
    seen = {}
    monkeypatch.setattr(so_far, "capture", lambda w, **kw: seen.update(kw) or got)
    capsys.readouterr()
    assert cli.main(["record", "so-far", "--workspace", str(ws)]) == 0
    preview = capsys.readouterr().out
    code = so_far.plan(ws)["code"]
    assert f"ascender record so-far approve --digest {code} --who <name>" in preview
    assert cli.main(["record", "so-far", "approve", "--workspace", str(ws), "--digest", code,
                     "--who", WHO, "--quote", "yes please"]) == 0
    assert seen["digest"] == code and seen["quote"] == "yes please"
    assert "recorded today so far" in capsys.readouterr().out


def test_the_old_form_of_the_yes_reads_nothing(ws, monkeypatch, capsys):
    from ascender import cli
    monkeypatch.setattr(so_far, "capture", lambda w, **kw: pytest.fail("it read"))
    code = so_far.plan(ws)["code"]
    assert cli.main(["record", "so-far", "--workspace", str(ws), "--digest", code,
                     "--who", WHO, "--quote", "yes"]) == 2
    said = capsys.readouterr().out
    assert said.strip() == owner_words.old_form("ascender record so-far")
    assert not (ws / "so-far").exists()


def test_the_words_of_a_yes_go_with_approve(ws, monkeypatch, capsys):
    from ascender import cli
    monkeypatch.setattr(so_far, "capture", lambda w, **kw: pytest.fail("it read"))
    assert cli.main(["record", "so-far", "--workspace", str(ws), "--who", WHO]) == 2
    assert "go with `ascender record so-far approve`" in capsys.readouterr().out
    assert cli.main(["record", "so-far", "approve", "--workspace", str(ws), "--who", WHO,
                     "--quote", "yes"]) == 2
    assert "needs --digest (the short code)" in capsys.readouterr().out


def test_a_yes_that_holds_the_code_still_works(ws):
    _go(ws)
    [ev] = [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == so_far.CAPTURED]
    assert ev["detail"]["reply_has_code"] is True


def test_refused_unattended(ws):
    code = so_far.plan(ws, now=NOW)["code"]
    with pytest.raises(unattended.Refused):
        so_far.capture(ws, digest=code, who=WHO, quote=code, client=_Prom(), now=NOW,
                       environ={unattended.NAMES[0]: "1"}, build=lambda d, sw: [])


def test_a_reader_without_a_capture_is_told_how_to_make_one(ws):
    with pytest.raises(so_far.SoFarError, match="ascender record so-far"):
        so_far.need(ws)


def test_the_export_window_is_the_day_unless_a_capture_moves_it():
    from datetime import date
    d = date(2026, 12, 9)
    assert rawdata._day_start(d).isoformat() == "2026-12-09T00:00:00+00:00"
    with lists.moment_override("2026-12-09", MOMENT):
        assert rawdata._day_start(d).isoformat() == "2026-12-08T10:05:30+00:00"
        assert record.moment_for("2026-12-09") == MOMENT


def test_once_a_pool_has_its_facts_the_rules_run_on_the_capture_in_scratch(ws):
    """The verdict runs in the scratch workspace's own state; the real
    state is never read or written."""
    from detectors.core.tests import helpers
    helpers.write_test_facts(ws)                 # fit, baselines and cost model for pool p
    seen = []

    def fake_detect(*, workspace, snapshot, run_kind, **kw):
        seen.append((Path(workspace).resolve(), Path(snapshot).name, run_kind))
        raise RuntimeError("made-up detectors stop here")

    got = _go(ws, run_detect=fake_detect)
    assert seen and seen[0][0] == so_far.scratch(ws).resolve()
    assert seen[0][1] == "2026-12-09"
    assert got["verdict"].startswith("failed: made-up detectors")
    assert not (ws / "tool-state").exists() and not (ws / "runs").exists()


def test_with_no_pool_ready_the_rules_are_not_run(ws):
    assert _go(ws)["verdict"].startswith("not run: no pool has")


def test_a_capture_on_a_fresh_workspace_makes_and_links_the_folders(ws):
    (ws / "rules").rmdir()
    _go(ws)
    sw = so_far.scratch(ws)
    for name in so_far.FOLDERS:
        assert (ws / name).is_dir() and (sw / name).is_symlink()
        assert (sw / name).resolve() == (ws / name).resolve()


DRAFT = Path("drafts") / "onboard-p-2026-12-09-so-far" / "fitted.yaml"


def _stray(ws, text="fit\n", folder="rules", rel=DRAFT):
    """A scratch folder that is a real folder, as an older version left it."""
    return _put(so_far.scratch(ws) / folder, rel, text)


def _put(ws, rel, text):
    p = ws / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


def _old_capture(ws):
    """The previous capture, which a stopped capture must keep."""
    p = so_far.scratch(ws) / "snapshots" / "2026-12-08" / so_far.INFO
    p.parent.mkdir(parents=True)
    p.write_text('{"day": "2026-12-08"}')
    return p


DRAFT_DIR = "rules/drafts/onboard-p-2026-12-09-so-far"
MOVE = f"mkdir -p rules/drafts && mv -n so-far/ws/{DRAFT_DIR} rules/drafts/"


def _stop(ws):
    """The capture's stop message; the stop must change nothing."""
    with pytest.raises(so_far.SoFarError) as got:
        so_far.prepare(ws)
    return str(got.value)


def _run_the_commands(ws, said):
    """Run the commands a stop gives, as given, from the workspace: the moves,
    then the second look it asks for, then the rm -r."""
    import re
    import subprocess
    moves = re.findall(r"^ {6}(mkdir -p .*)$", said, re.M)
    removes = re.findall(r"remove it: (rm -r \S+)", said)
    assert removes
    for cmd in moves:
        subprocess.run(cmd, shell=True, cwd=ws, check=True)
    assert "mv -n" not in "\n".join(so_far.blockers(ws))
    for cmd in removes:
        subprocess.run(cmd, shell=True, cwd=ws, check=True)


def test_a_stray_scratch_folder_stops_with_what_to_do_and_changes_nothing(ws):
    """Issue #4: an older version wrote so-far drafts into a real
    so-far/ws/rules/. The capture stops before it clears or makes anything:
    first the mv that keeps each draft, then the rm -r."""
    old = _old_capture(ws)
    stray = _stray(ws)
    (ws / "rules").rmdir()                                  # a fresh workspace
    said = _stop(ws)
    assert "nothing was changed, and any last capture is kept" in said
    assert MOVE in said and said.index(MOVE) < said.index("rm -r so-far/ws/rules")
    assert stray.read_text() == "fit\n" and old.is_file()
    assert not (ws / "rules").exists()                      # not even the empty folder


@pytest.mark.parametrize("strays,kept", [
    ({"rules": [DRAFT]}, [Path("rules") / DRAFT]),
    ({"rules": [Path("drafts") / "loose.yaml"]}, [Path("rules/drafts/loose.yaml")]),
    ({"rules": [Path("drafts") / "with space" / "f.yaml"]},
     [Path("rules/drafts/with space/f.yaml")]),
    ({"rules": [DRAFT],
      "baselines": [Path("p/drafts/rule-pack.yaml"), Path("p/rule-pack.yaml")],
      "cost-models": [Path("p.yaml")]},
     [Path("rules") / DRAFT, Path("baselines/p/drafts/rule-pack.yaml")]),
], ids=["a-draft-folder", "a-draft-file", "a-space", "all-three-mixed"])
def test_the_printed_commands_do_what_they_say(ws, strays, kept):
    """Run as given, the commands keep the drafts, never put a file that is
    not a draft into the workspace, and the next capture goes ahead."""
    for folder, rels in strays.items():
        for rel in rels:
            _stray(ws, folder=folder, rel=rel)
    _run_the_commands(ws, _stop(ws))
    sw = so_far.prepare(ws)
    for rel in kept:
        assert (ws / rel).read_text() == "fit\n"
    assert not (ws / "baselines" / "p" / "rule-pack.yaml").exists()
    assert not (ws / "cost-models" / "p.yaml").exists()
    for folder in so_far.FOLDERS:
        assert (sw / folder).is_symlink()


def test_files_that_are_not_drafts_are_named_and_get_no_mv(ws):
    """A stray fitted.yaml, cost model or baselines file would be live in the
    workspace, with no owner yes: the stop names each, says rm -r deletes
    them, and gives no mv for them."""
    strays = [_stray(ws, folder="rules", rel=Path("fitted.yaml")),
              _stray(ws, folder="cost-models", rel=Path("p.yaml")),
              _stray(ws, folder="baselines", rel=Path("p") / "rule-pack.yaml")]
    said = _stop(ws)
    assert "they would be live, and `rm -r` deletes them" in said and "mv -n" not in said
    for p in strays:
        assert f"      {p.relative_to(ws).as_posix()}\n" in said + "\n" and p.is_file()
        assert not (ws / p.relative_to(so_far.scratch(ws))).exists()


def test_a_mixed_baselines_folder_gives_an_mv_for_the_draft_only(ws):
    _stray(ws, folder="baselines", rel=Path("p") / "drafts" / "rule-pack.yaml")
    _stray(ws, folder="baselines", rel=Path("p") / "rule-pack.yaml")
    said = _stop(ws)
    assert ("mkdir -p baselines/p/drafts && mv -n so-far/ws/baselines/p/drafts/rule-pack.yaml "
            "baselines/p/drafts/") in said
    assert "      so-far/ws/baselines/p/rule-pack.yaml\n" in said
    assert "mv -n so-far/ws/baselines/p/rule-pack.yaml" not in said


def test_a_draft_the_workspace_has_already_gets_no_mv(ws):
    stray = _stray(ws, "scratch\n", folder="baselines", rel=Path("p/drafts/rule-pack.yaml"))
    mine = _put(ws, Path("baselines/p/drafts/rule-pack.yaml"), "workspace\n")
    said = _stop(ws)
    assert "the workspace has baselines/p/drafts/rule-pack.yaml already; compare them" in said
    assert "mv -n" not in said
    assert stray.read_text() == "scratch\n" and mine.read_text() == "workspace\n"


def test_a_draft_with_a_file_in_its_way_gets_no_mv(ws):
    _stray(ws)
    _put(ws, Path("rules") / "drafts", "a file\n")
    said = _stop(ws)
    assert "rules/drafts in the workspace is not a folder" in said and "mv -n" not in said


def test_an_empty_stray_folder_stops_and_keeps_the_capture(ws):
    old = _old_capture(ws)
    (so_far.scratch(ws) / "rules" / "drafts").mkdir(parents=True)
    said = _stop(ws)
    assert "then remove it: rm -r so-far/ws/rules" in said and old.is_file()


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
def test_a_stray_folder_that_cannot_be_read_is_said_so(ws):
    _stray(ws)
    locked = so_far.scratch(ws) / "rules" / "drafts"
    locked.chmod(0)
    try:
        said = _stop(ws)
    finally:
        locked.chmod(0o755)
    assert "so-far/ws/rules/drafts cannot be read" in said and "rm -r" not in said


@pytest.mark.parametrize("own", so_far.OWN)
def test_a_link_where_a_scratch_folder_of_its_own_belongs_stops(ws, tmp_path, own):
    """Clearing the old capture never follows a link."""
    old = _old_capture(ws) if own != "snapshots" else None
    target = _put(tmp_path / "elsewhere", Path("keep.txt"), "keep\n")
    (so_far.scratch(ws) / own).parent.mkdir(parents=True, exist_ok=True)
    (so_far.scratch(ws) / own).symlink_to(target.parent)
    assert "is a link; a capture never clears a linked folder" in _stop(ws)
    assert target.read_text() == "keep\n" and (old is None or old.is_file())


@pytest.mark.parametrize("where", ["so-far", "so-far/ws"])
def test_a_scratch_workspace_that_is_a_link_stops_and_keeps_the_days_of_record(ws, where):
    """so-far/ws -> the workspace: clearing it would delete snapshots/, the
    days of record."""
    record_day = _put(ws, Path("snapshots") / "2026-12-08" / "series.txt", "of record\n")
    link = ws / where
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(ws if where == "so-far/ws" else ws / "elsewhere")
    assert so_far.blockers(ws)
    said = _stop(ws)
    assert f"{link} is a link" in said and record_day.read_text() == "of record\n"


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes everywhere")
def test_a_workspace_that_cannot_be_written_to_stops_and_keeps_the_capture(ws):
    old = _old_capture(ws)
    (ws / "rules").rmdir()
    ws.chmod(0o555)
    try:
        said = _stop(ws)
    finally:
        ws.chmod(0o755)
    assert "cannot be written to" in said and old.is_file()


def test_the_preview_says_a_capture_would_stop(ws, capsys):
    import argparse
    _stray(ws)
    args = argparse.Namespace(workspace=str(ws), digest=None, who=None, quote=None)
    assert so_far._cmd(args) == 0
    said = capsys.readouterr().out
    assert "would stop before it changes anything" in said and MOVE in said
    assert "short code:" in said


def test_the_preview_says_nothing_of_a_stop_when_there_is_none(ws, capsys):
    import argparse
    assert so_far.blockers(ws) == []
    so_far._cmd(argparse.Namespace(workspace=str(ws), digest=None, who=None, quote=None))
    assert "would stop" not in capsys.readouterr().out


def test_a_workspace_folder_that_leads_into_scratch_stops_and_keeps_it(ws):
    """Clearing the old capture would delete what is behind a link into
    snapshots/."""
    old = _old_capture(ws)
    inside = _put(old.parent, Path("myrules") / "fitted.yaml", "only copy\n")
    (ws / "rules").rmdir()
    (ws / "rules").symlink_to(inside.parent)
    assert "leads into the scratch workspace" in _stop(ws)
    assert inside.read_text() == "only copy\n" and old.is_file()


@pytest.mark.parametrize("make,match", [
    (lambda p: p.write_text("x"), "is not a folder"),
    (lambda p: p.symlink_to(p.parent / "gone"), "which is not there"),
])
def test_a_workspace_folder_that_is_a_file_or_a_dangling_link_stops_clearly(ws, make, match):
    old = _old_capture(ws)
    (ws / "rules").rmdir()
    make(ws / "rules")
    assert match in _stop(ws) and old.is_file()


def test_a_folder_where_a_file_link_belongs_still_stops(ws):
    old = _old_capture(ws)
    (so_far.scratch(ws) / "cluster.yaml").mkdir(parents=True)
    assert "is not a link; move it away" in _stop(ws) and old.is_file()


def test_a_file_where_a_scratch_folder_of_its_own_belongs_stops(ws):
    sw = so_far.scratch(ws)
    sw.mkdir(parents=True)
    (sw / "snapshots").write_text("x")
    keep = _put(sw, Path("tool-state") / "state.json", "{}")
    assert "snapshots is not a folder" in _stop(ws) and keep.is_file()


def test_the_rm_r_waits_for_a_second_look_when_there_are_drafts(ws):
    """Pasted as one block, a failed mv would leave its draft for the rm -r:
    the stop asks for the preview again first."""
    _stray(ws)
    said = _stop(ws)
    assert "then run `ascender record so-far` again; once it gives no mv here, remove it: " \
           "rm -r so-far/ws/rules" in said
    assert said.index(MOVE) < said.index("ascender record so-far` again")


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes everywhere")
def test_after_a_move_that_failed_the_second_look_still_gives_the_mv(ws):
    import subprocess
    stray = _stray(ws)
    (ws / "rules" / "drafts").mkdir()
    (ws / "rules" / "drafts").chmod(0o555)
    try:
        subprocess.run(MOVE, shell=True, cwd=ws)            # fails: Permission denied
        assert MOVE in "\n".join(so_far.blockers(ws)) and stray.is_file()
    finally:
        (ws / "rules" / "drafts").chmod(0o755)


def test_a_workspace_drafts_folder_that_leads_into_scratch_gets_no_rm_r(ws):
    """rules/drafts -> so-far/ws/rules/drafts makes the draft look kept
    already; rm -r would then delete the only copy."""
    stray = _stray(ws)
    (ws / "rules" / "drafts").symlink_to(stray.parent.parent)
    said = _stop(ws)
    assert "rules/drafts in the workspace leads into so-far/ws" in said
    assert "rm -r" not in said and "mv -n" not in said and stray.is_file()


def _locked(path, mode=0o555):
    """chmod `path` for the test; undone with the returned function."""
    path.chmod(mode)
    return lambda: path.chmod(0o755)


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes everywhere")
@pytest.mark.parametrize("where", ["", "snapshots/2026-12-08", "tool-state/chain"])
def test_a_scratch_folder_a_capture_cannot_clear_stops_and_keeps_the_capture(ws, where):
    """A read-only so-far/ws, or one read-only folder in what is cleared,
    would let rmtree delete part of the last capture and then stop."""
    old = _old_capture(ws)
    sw = so_far.scratch(ws)
    other = _put(sw, Path("snapshots") / "2026-12-07" / so_far.INFO, "{}")
    (sw / "tool-state" / "chain").mkdir(parents=True)
    undo = _locked(sw / where if where else sw)
    try:
        said = _stop(ws)
    finally:
        undo()
    assert "cannot be emptied" in said or "cannot be written to" in said
    assert old.is_file() and other.is_file()


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every folder")
def test_a_so_far_folder_that_cannot_be_searched_is_a_stop_not_a_crash(ws, capsys):
    import argparse
    _old_capture(ws)
    undo = _locked(ws / "so-far", 0)
    try:
        assert so_far.blockers(ws)
        so_far._cmd(argparse.Namespace(workspace=str(ws), digest=None, who=None, quote=None))
    finally:
        undo()
    said = capsys.readouterr().out
    assert "would stop" in said and "so-far" in said and "short code:" in said


@pytest.mark.skipif(os.geteuid() == 0, reason="root writes everywhere")
@pytest.mark.parametrize("locked", ["ws", "so-far"])
def test_the_preview_says_so_far_cannot_be_made(ws, locked):
    """Every folder exists, but so-far/ (or so-far/ws) cannot be made."""
    for name in so_far.FOLDERS:
        (ws / name).mkdir(exist_ok=True)
    if locked == "so-far":
        (ws / "so-far").mkdir()
    undo = _locked(ws if locked == "ws" else ws / "so-far")
    try:
        said = "\n".join(so_far.blockers(ws))
    finally:
        undo()
    assert "cannot be written to" in said


def test_a_special_file_where_a_link_belongs_is_named_rightly(ws):
    sw = so_far.scratch(ws)
    sw.mkdir(parents=True)
    os.mkfifo(sw / "rules")
    assert "so-far/ws/rules is not a link; move it away first" in _stop(ws)


def test_a_failure_while_linking_puts_the_last_capture_back(ws, monkeypatch):
    old = _old_capture(ws)

    def fail(sw, ws):
        raise OSError(28, "No space left on device", str(sw / "cluster.yaml"))
    monkeypatch.setattr(so_far, "_link", fail)
    said = _stop(ws)
    assert "linking the scratch workspace stopped" in said
    assert "any last capture is kept" in said
    assert old.is_file() and not (so_far.scratch(ws) / so_far.LAST).exists()


# --------------------------------------------------------------------------- #
# A capture that stops part way keeps the last capture (issue #21)
# --------------------------------------------------------------------------- #

class _Failing(_Prom):
    """Answers like _Prom until `at` (the first question, or the first range
    question of the export), then raises `exc`."""

    def __init__(self, exc, at="first"):
        super().__init__()
        self.exc, self.at = exc, at

    def ask(self, q):
        if self.at == "first" or q.kind == "range":
            raise self.exc
        return super().ask(q)


def _what_is_left(ws):
    sw = so_far.scratch(ws)
    days = sorted(p.name for p in (sw / "snapshots").iterdir()) \
        if (sw / "snapshots").is_dir() else []
    return days, (sw / so_far.LAST).exists()


STOPS = [OSError(111, "Connection refused"), SafetyError("refused before sending"),
         rawdata.StopExport("too many series"), KeyboardInterrupt()]


@pytest.mark.parametrize("at", ["first", "export"])
@pytest.mark.parametrize("exc", STOPS, ids=lambda e: type(e).__name__)
def test_a_capture_that_stops_while_reading_keeps_the_last_one(ws, exc, at):
    _go(ws)
    snap = so_far.scratch(ws) / "snapshots" / "2026-12-09"
    marker = snap / "kept.txt"
    marker.write_text("x")
    info = (snap / so_far.INFO).read_text()
    with pytest.raises(type(exc)):
        _go(ws, client=_Failing(exc, at))
    assert so_far.latest(ws)["moment"] == MOMENT
    assert marker.is_file() and (snap / so_far.INFO).read_text() == info
    assert _what_is_left(ws) == (["2026-12-09"], False)
    assert (so_far.scratch(ws) / "rules").is_symlink()       # still a scratch workspace


def test_a_capture_whose_last_write_fails_keeps_the_last_one(ws, monkeypatch):
    old = _old_capture(ws)
    real = so_far.files.atomic_write_text

    def write(path, text, *a, **kw):
        if Path(path).name == so_far.INFO:
            raise OSError(28, "No space left on device", str(path))
        return real(path, text, *a, **kw)
    monkeypatch.setattr(so_far.files, "atomic_write_text", write)
    with pytest.raises(OSError):
        _go(ws)
    assert old.is_file() and _what_is_left(ws) == (["2026-12-08"], False)
    assert not [e for e in ledger.read(ledger.workspace_events(ws))
                if e["kind"] == so_far.CAPTURED]


def test_a_first_capture_that_stops_leaves_nothing_behind(ws):
    with pytest.raises(OSError):
        _go(ws, client=_Failing(OSError(111, "Connection refused"), "export"))
    assert so_far.latest(ws) is None
    assert _what_is_left(ws) == ([], False)


def _killed_part_way(ws):
    """What a capture killed part way leaves: the last capture in .last/,
    and a new day with no so-far.json."""
    old = _old_capture(ws)
    sw = so_far.scratch(ws)
    _put(sw, Path("tool-state") / "chain.json", "{}")
    _put(sw, Path("runs") / "run.json", "{}")
    (sw / so_far.LAST).mkdir()
    for name in so_far.OWN:
        (sw / name).rename(sw / so_far.LAST / name)
    _put(sw, Path("snapshots") / "2026-12-09" / "series" / "part.json.gz", "x")
    _put(sw, Path("tool-state") / "new.json", "{}")
    return old


def _all_of_the_old_capture(ws):
    sw = so_far.scratch(ws)
    return ((sw / "snapshots" / "2026-12-08" / so_far.INFO).is_file()
            and (sw / "tool-state" / "chain.json").is_file()
            and (sw / "runs" / "run.json").is_file())


def test_a_last_capture_left_aside_by_a_killed_capture_is_put_back(ws):
    _killed_part_way(ws)
    with pytest.raises(OSError):
        _go(ws, client=_Failing(OSError(111, "Connection refused")))
    assert _all_of_the_old_capture(ws) and _what_is_left(ws) == (["2026-12-08"], False)
    assert not (so_far.scratch(ws) / "tool-state" / "new.json").exists()


def test_a_set_aside_that_stops_part_way_moves_back_and_removes_nothing(ws, monkeypatch):
    """snapshots/ is moved, then moving tool-state/ fails: both stay as they
    were (tool-state/ is the last capture's, not a new one to remove)."""
    old = _old_capture(ws)
    sw = so_far.scratch(ws)
    state = _put(sw, Path("tool-state") / "chain.json", "{}")
    real = os.replace

    def replace(src, dst):
        if Path(src).name == "tool-state":
            raise OSError(5, "Input/output error", str(src))
        return real(src, dst)
    monkeypatch.setattr(so_far.os, "replace", replace)
    said = _stop(ws)
    assert "setting the last capture aside stopped" in said and "any last capture is kept" \
        in said
    assert old.is_file() and state.is_file()
    assert not (sw / so_far.LAST).exists() and not (sw / so_far.LAST_PART).exists()


def test_a_set_aside_killed_part_way_is_moved_back_first(ws):
    old = _old_capture(ws)
    sw = so_far.scratch(ws)
    state = _put(sw, Path("tool-state") / "chain.json", "{}")
    (sw / so_far.LAST_PART).mkdir()
    (sw / "snapshots").rename(sw / so_far.LAST_PART / "snapshots")
    with pytest.raises(OSError):
        _go(ws, client=_Failing(OSError(111, "Connection refused")))
    assert old.is_file() and state.is_file()
    assert not (sw / so_far.LAST).exists() and not (sw / so_far.LAST_PART).exists()


def test_a_last_capture_left_aside_is_removed_once_a_new_one_is_whole(ws):
    _killed_part_way(ws)
    _go(ws)
    assert _what_is_left(ws) == (["2026-12-09"], False)
    assert so_far.latest(ws)["moment"] == MOMENT


@pytest.mark.parametrize("name", so_far.LEFT)
def test_a_linked_last_folder_stops_before_anything_changes(ws, tmp_path, name):
    old = _old_capture(ws)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (so_far.scratch(ws) / name).symlink_to(elsewhere)
    said = _stop(ws)
    assert "nothing was changed" in said and f"{name} is a link" in said
    assert old.is_file() and elsewhere.is_dir()


@pytest.mark.parametrize("name", so_far.LEFT)
def test_a_file_where_a_last_folder_belongs_stops(ws, name):
    old = _old_capture(ws)
    (so_far.scratch(ws) / name).write_text("x")
    said = _stop(ws)
    assert "nothing was changed" in said and f"{name} is not a folder" in said
    assert old.is_file()


def test_the_stop_says_the_last_capture_is_kept(ws, monkeypatch, capsys):
    import argparse
    _go(ws)
    capsys.readouterr()
    monkeypatch.setattr(record, "client_from_workspace",
                        lambda sw: _Failing(OSError(111, "Connection refused")))
    code = so_far.plan(ws)["code"]
    args = argparse.Namespace(workspace=str(ws), yes_word="approve", digest=code, who=WHO,
                              quote=f"yes {code}")
    assert so_far._cmd(args) == 2
    said = capsys.readouterr().out
    assert "STOPPED: [Errno 111] Connection refused" in said
    assert f"the last capture ({MOMENT}) is kept" in said
    assert so_far.latest(ws)["moment"] == MOMENT


def test_the_stop_says_when_there_was_no_earlier_capture(ws, monkeypatch, capsys):
    import argparse
    monkeypatch.setattr(record, "client_from_workspace",
                        lambda sw: _Failing(OSError(111, "Connection refused")))
    code = so_far.plan(ws)["code"]
    args = argparse.Namespace(workspace=str(ws), yes_word="approve", digest=code, who=WHO,
                              quote=f"yes {code}")
    assert so_far._cmd(args) == 2
    assert "there was no earlier capture" in capsys.readouterr().out


def _old_capture_with_state(ws):
    old = _old_capture(ws)
    sw = so_far.scratch(ws)
    _put(sw, Path("tool-state") / "chain.json", "{}")
    _put(sw, Path("runs") / "run.json", "{}")
    return old


def _fail_once(monkeypatch, module, name, when):
    """Make module.name raise OSError(5) the first time `when(path)` holds."""
    real = getattr(module, name)
    done = []

    def fake(src, *a, **kw):
        if not done and when(Path(src)):
            done.append(src)
            raise OSError(5, "Input/output error", str(src))
        return real(src, *a, **kw)
    monkeypatch.setattr(module, name, fake)
    return done


@pytest.mark.parametrize("where", ["removing", "moving"])
def test_a_put_back_that_stops_part_way_loses_nothing_on_the_next_capture(
        ws, monkeypatch, where):
    """The put-back stops (removing the new snapshots/, or moving the old
    tool-state/ back after snapshots/ is back); the next capture must finish
    it, not take the old so-far.json for a whole new capture and remove the
    rest of the last one."""
    _old_capture_with_state(ws)
    sw = so_far.scratch(ws)
    if where == "removing":
        done = _fail_once(monkeypatch, so_far.shutil, "rmtree",
                          lambda p: p == sw / "snapshots")
    else:
        done = _fail_once(monkeypatch, so_far.os, "replace",
                          lambda p: p == sw / so_far.LAST_BACK / "tool-state")
    with pytest.raises(so_far.SoFarError, match="putting the last capture back stopped too"):
        _go(ws, client=_Failing(OSError(111, "Connection refused")))
    assert done
    with pytest.raises(OSError):
        _go(ws, client=_Failing(OSError(111, "Connection refused")))
    assert _all_of_the_old_capture(ws) and _what_is_left(ws) == (["2026-12-08"], False)
    assert not (sw / so_far.LAST_BACK).exists()


def test_a_put_back_that_stops_after_ctrl_c_names_it(ws, monkeypatch):
    _old_capture_with_state(ws)
    sw = so_far.scratch(ws)
    _fail_once(monkeypatch, so_far.os, "replace",
               lambda p: p == sw / so_far.LAST_BACK / "snapshots")
    with pytest.raises(so_far.SoFarError) as got:
        _go(ws, client=_Failing(KeyboardInterrupt()))
    said = str(got.value)
    assert "the capture stopped (KeyboardInterrupt)" in said
    assert f"the last capture is in {sw / so_far.LAST_BACK}" in said


def test_a_capture_killed_after_its_so_far_json_drops_the_last_one(ws):
    _go(ws)
    sw = so_far.scratch(ws)
    _put(sw, Path(so_far.LAST) / "snapshots" / "2026-12-08" / so_far.INFO, "{}")
    _go(ws)
    assert _what_is_left(ws) == (["2026-12-09"], False)
    assert so_far.latest(ws)["moment"] == MOMENT


def test_a_last_capture_that_cannot_be_removed_keeps_the_new_one(ws, monkeypatch):
    _old_capture_with_state(ws)
    sw = so_far.scratch(ws)
    _fail_once(monkeypatch, so_far.shutil, "rmtree", lambda p: p == sw / so_far.LAST)
    said = []
    got = _go(ws, out=said.append)
    assert (Path(got["snapshot"]) / so_far.INFO).is_file() and "not_logged" not in got
    assert any("the next capture removes it" in line for line in said)
    assert len([e for e in ledger.read(ledger.workspace_events(ws))
                if e["kind"] == so_far.CAPTURED]) == 1
    _go(ws)
    assert _what_is_left(ws) == (["2026-12-09"], False)


def test_an_old_leftover_that_cannot_be_removed_stops_and_keeps_the_capture(ws, monkeypatch):
    """A whole capture with a stale .last/ next to it: the stop says so, and
    does not claim the last capture waits in .last/."""
    _go(ws)
    sw = so_far.scratch(ws)
    _put(sw, Path(so_far.LAST) / "snapshots" / "2026-12-08" / so_far.INFO, "{}")
    _fail_once(monkeypatch, so_far.shutil, "rmtree", lambda p: p == sw / so_far.LAST)
    said = _stop(ws)
    assert "an earlier capture that stopped part way left" in said
    assert "dealing with it stopped" in said and "puts it back" not in said
    assert so_far.latest(ws)["moment"] == MOMENT
    assert so_far._kept(ws) == f"the last capture ({MOMENT}) is kept"


def test_a_capture_whose_event_cannot_be_written_is_still_a_capture(ws, monkeypatch, capsys):
    import argparse
    _go(ws)

    def append(path, events):
        raise OSError(28, "No space left on device", str(path))
    monkeypatch.setattr(ledger, "append", append)
    got = _go(ws)
    assert got["not_logged"].startswith("[Errno 28] No space left on device")
    assert so_far.latest(ws)["moment"] == MOMENT
    assert _what_is_left(ws) == (["2026-12-09"], False)       # the last one is gone
    monkeypatch.setattr(so_far, "capture", lambda ws, **kw: got)
    code = so_far.plan(ws)["code"]
    args = argparse.Namespace(workspace=str(ws), yes_word="approve", digest=code, who=WHO,
                              quote=f"yes {code}")
    assert so_far._cmd(args) == 0
    said = capsys.readouterr().out
    assert "STOPPED" not in said and "event (who said go" in said


def _stop_via_cli(ws, monkeypatch, capsys, exc=None):
    import argparse
    monkeypatch.setattr(record, "client_from_workspace",
                        lambda sw: _Failing(exc or OSError(111, "Connection refused")))
    code = so_far.plan(ws)["code"]
    args = argparse.Namespace(workspace=str(ws), yes_word="approve", digest=code, who=WHO,
                              quote=f"yes {code}")
    assert so_far._cmd(args) == 2
    return capsys.readouterr().out


def test_the_stop_names_where_the_last_capture_waits(ws, monkeypatch, capsys):
    _old_capture_with_state(ws)
    sw = so_far.scratch(ws)
    _fail_once(monkeypatch, so_far.os, "replace",
               lambda p: p == sw / so_far.LAST_BACK / "snapshots")
    said = _stop_via_cli(ws, monkeypatch, capsys)
    assert "STOPPED: the capture stopped ([Errno 111] Connection refused)" in said
    assert f"  the last capture is in {sw / so_far.LAST_BACK}; the next capture puts it " \
        "back first" in said


def test_the_stop_says_when_the_last_capture_cannot_be_read(ws, monkeypatch, capsys):
    _old_capture(ws).write_text("{not json")
    said = _stop_via_cli(ws, monkeypatch, capsys)
    assert "STOPPED: [Errno 111] Connection refused" in said
    assert "the last capture could not be read" in said

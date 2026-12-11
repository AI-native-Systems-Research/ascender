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

from ascender import ledger, unattended
from ascender.recorder import lists, rawdata, record, so_far
from ascender.recorder.model import Reply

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
        "client", _Prom()), now=NOW, build=lambda d, sw: [], pause_s=0, out=lambda s: None,
        **kw)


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
    assert (ws / "rules").is_dir()                          # the linked folder is untouched


@pytest.mark.parametrize("digest,quote,match", [
    ("000000000000", "yes 000000000000", "short code"),
    (None, "yes", "do not hold")])
def test_without_the_owners_yes_nothing_is_read(ws, digest, quote, match):
    code = so_far.plan(ws, now=NOW)["code"]
    prom = _Prom()
    with pytest.raises(so_far.SoFarError, match=match):
        so_far.capture(ws, digest=digest or code, who=WHO, quote=quote, client=prom, now=NOW,
                       build=lambda d, sw: [], out=lambda s: None)
    assert prom.asked == [] and not (ws / "so-far").exists()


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
    """Run the commands a stop gives, as given, from the workspace."""
    import re
    import subprocess
    cmds = re.findall(r"^ {6}(mkdir -p .*)$", said, re.M)
    cmds += re.findall(r"then remove it: (rm -r \S+)", said)
    assert cmds
    for cmd in cmds:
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
    ({"rules": [DRAFT], "baselines": [Path("p/drafts/rule-pack.yaml"), Path("p/rule-pack.yaml")],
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
    assert "they would be live, and `rm -r` deletes them" in said and "mv " not in said
    for p in strays:
        assert f"      {p.relative_to(ws).as_posix()}\n" in said + "\n" and p.is_file()
        assert not (ws / p.relative_to(so_far.scratch(ws))).exists()


def test_a_mixed_baselines_folder_moves_only_the_draft(ws):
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
    assert "mv " not in said
    assert stray.read_text() == "scratch\n" and mine.read_text() == "workspace\n"


def test_a_draft_with_a_file_in_its_way_gets_no_mv(ws):
    _stray(ws)
    _put(ws, Path("rules") / "drafts", "a file\n")
    said = _stop(ws)
    assert "rules/drafts in the workspace is not a folder" in said and "mv " not in said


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

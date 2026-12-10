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
    p = so_far.scratch(ws) / folder / rel
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    return p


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


@pytest.mark.parametrize("folder", so_far.FOLDERS)
def test_a_stray_scratch_folder_is_moved_back_into_the_workspace(ws, folder):
    said = []
    _stray(ws, folder=folder)
    sw = so_far.prepare(ws, out=said.append)
    assert (ws / folder / DRAFT).read_text() == "fit\n"
    assert (sw / folder).is_symlink() and (sw / folder / DRAFT).is_file()
    assert said and f"moved 1 file(s)" in said[0] and folder in said[0]


def test_a_stray_copy_the_workspace_has_already_is_dropped(ws):
    _stray(ws)
    _put(ws, Path("rules") / DRAFT, "fit\n")
    said = []
    sw = so_far.prepare(ws, out=said.append)
    assert (sw / "rules").is_symlink() and (ws / "rules" / DRAFT).read_text() == "fit\n"
    assert "1 identical copy dropped" in said[0]


def test_a_stray_file_that_clashes_stops_and_moves_nothing(ws):
    stray = _stray(ws, "scratch\n")
    other = _stray(ws, "other\n", rel=Path("drafts") / "other.yaml")
    _put(ws, Path("rules") / DRAFT, "workspace\n")
    with pytest.raises(so_far.SoFarError, match="fitted.yaml.*Nothing was moved"):
        so_far.prepare(ws)
    assert stray.read_text() == "scratch\n" and other.read_text() == "other\n"
    assert (ws / "rules" / DRAFT).read_text() == "workspace\n"
    assert not (ws / "rules" / "drafts" / "other.yaml").exists()


def test_a_clash_in_one_folder_moves_nothing_from_the_others_and_keeps_the_capture(ws):
    """All the folders are checked before anything is moved or cleared."""
    old = _old_capture(ws)
    first = _stray(ws, "a\n", rel=Path("drafts") / "a.yaml")
    rel = Path("p") / "drafts" / "rule-pack.yaml"
    _stray(ws, "scratch\n", folder="baselines", rel=rel)
    _put(ws, Path("baselines") / rel, "workspace\n")
    with pytest.raises(so_far.SoFarError, match="rule-pack.yaml"):
        so_far.prepare(ws)
    assert first.is_file() and not (ws / "rules" / "drafts" / "a.yaml").exists()
    assert old.is_file() and so_far.latest(ws) is not None


def test_a_file_where_a_workspace_folder_belongs_stops_and_moves_nothing(ws):
    stray = _stray(ws, rel=Path("drafts") / "a.yaml")
    late = _stray(ws, rel=Path("drafts") / "x" / "f.yaml")
    _put(ws, Path("rules") / "drafts", "a file\n")
    with pytest.raises(so_far.SoFarError, match="which is not a folder"):
        so_far.prepare(ws)
    assert stray.is_file() and late.is_file()


def test_a_link_inside_a_stray_folder_stops(ws):
    stray = _stray(ws)
    (stray.parent / "link.yaml").symlink_to(stray)
    with pytest.raises(so_far.SoFarError, match="not a plain file"):
        so_far.prepare(ws)
    assert stray.is_file() and not (ws / "rules" / DRAFT).exists()


def test_a_workspace_folder_that_leads_back_into_scratch_stops_and_keeps_the_only_copy(ws):
    stray = _stray(ws, "only copy\n")
    (ws / "rules").rmdir()
    (ws / "rules").symlink_to(stray.parents[1])
    with pytest.raises(so_far.SoFarError, match="leads into"):
        so_far.prepare(ws)
    assert stray.read_text() == "only copy\n"


@pytest.mark.parametrize("make,match", [
    (lambda p: p.write_text("x"), "is not a folder"),
    (lambda p: p.symlink_to(p.parent / "gone"), "which is not there"),
])
def test_a_workspace_folder_that_is_a_file_or_a_dangling_link_stops_clearly(ws, make, match):
    old = _old_capture(ws)
    (ws / "rules").rmdir()
    make(ws / "rules")
    with pytest.raises(so_far.SoFarError, match=match):
        so_far.prepare(ws)
    assert old.is_file()


def test_a_folder_where_a_file_link_belongs_still_stops(ws):
    (so_far.scratch(ws) / "cluster.yaml").mkdir(parents=True)
    with pytest.raises(so_far.SoFarError, match="not a link; move it away"):
        so_far.prepare(ws)


def test_a_workspace_folder_that_leads_anywhere_into_scratch_stops_and_keeps_it(ws):
    """Not only into its own scratch folder: clearing the old capture would
    delete what is behind a link into snapshots/."""
    old = _old_capture(ws)
    inside = _put(old.parent, Path("myrules") / "fitted.yaml", "only copy\n")
    (ws / "rules").rmdir()
    (ws / "rules").symlink_to(inside.parent)
    with pytest.raises(so_far.SoFarError, match="leads into the scratch workspace"):
        so_far.prepare(ws)
    assert inside.read_text() == "only copy\n" and old.is_file()


def test_a_file_where_a_scratch_folder_of_its_own_belongs_stops(ws):
    so_far.scratch(ws).mkdir(parents=True)
    (so_far.scratch(ws) / "snapshots").write_text("x")
    keep = _put(so_far.scratch(ws), Path("tool-state") / "state.json", "{}")
    with pytest.raises(so_far.SoFarError, match="snapshots is not a folder"):
        so_far.prepare(ws)
    assert keep.is_file()


def test_a_move_back_that_fails_part_way_says_what_was_moved_and_keeps_the_capture(
        ws, monkeypatch):
    old = _old_capture(ws)
    first = _stray(ws, rel=Path("drafts") / "a.yaml")
    second = _stray(ws, rel=Path("drafts") / "b.yaml")
    real_move, calls = so_far.shutil.move, []

    def move(p, to):
        calls.append(p)
        if len(calls) == 2:
            raise PermissionError(13, "Permission denied", str(to))
        return real_move(p, to)

    monkeypatch.setattr(so_far.shutil, "move", move)
    with pytest.raises(so_far.SoFarError, match="moved so far: .*a.yaml.*last capture is kept"):
        so_far.prepare(ws)
    assert not first.exists() and (ws / "rules" / "drafts" / "a.yaml").is_file()
    assert second.is_file() and old.is_file()
    monkeypatch.setattr(so_far.shutil, "move", real_move)
    so_far.prepare(ws)                                      # capturing again goes on
    assert (ws / "rules" / "drafts" / "b.yaml").is_file()


def test_a_move_back_to_another_disk_copies_then_removes(ws, monkeypatch):
    import errno

    def no_rename(*a, **kw):
        raise OSError(errno.EXDEV, "Invalid cross-device link")

    _stray(ws)
    monkeypatch.setattr(so_far.os, "rename", no_rename)
    sw = so_far.prepare(ws)
    assert (ws / "rules" / DRAFT).read_text() == "fit\n" and (sw / "rules").is_symlink()


def test_an_empty_stray_folder_is_removed_and_said_so(ws):
    (so_far.scratch(ws) / "cost-models" / "drafts").mkdir(parents=True)
    said = []
    sw = so_far.prepare(ws, out=said.append)
    assert (sw / "cost-models").is_symlink()
    assert said == [f"  removed the empty folder {sw / 'cost-models'} an older version left"]


@pytest.mark.skipif(os.geteuid() == 0, reason="root reads every file")
def test_a_stray_file_that_cannot_be_read_stops_in_words(ws):
    stray = _stray(ws)
    _put(ws, Path("rules") / DRAFT, "fit\n")
    stray.chmod(0)
    try:
        with pytest.raises(so_far.SoFarError, match="cannot be read"):
            so_far.prepare(ws)
    finally:
        stray.chmod(0o644)

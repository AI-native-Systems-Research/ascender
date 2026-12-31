"""Seeds: the refusals and edge cases tests/test_seeds.py does not reach.

What a capture, a use or a lookup says no to, and what it leaves behind
when it does. Invented workspaces in temp folders only, with the fixtures
of tests/test_seeds.py and tests/test_snapshot_daily.py.
"""
from __future__ import annotations

import argparse
import json
import shutil

import pytest

from ascender.snapshot import code, seeds, verdict as vd
from detectors.core import files

from test_seeds import _two_pools, _verdicts, headroom_state, state_folder
from test_seeds import _writable_after  # noqa: F401 - autouse fixture
from test_snapshot_daily import DAYS, fake_run_detect, ws  # noqa: F401 - ws is a fixture


def _record(ws, pool, sid, doc):
    folder = seeds.seed_folder(ws, pool, sid)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "seed.json").write_text(doc if isinstance(doc, str) else json.dumps(doc))
    return folder


def _ns(ws, **kw):
    base = dict(workspace=str(ws), pool=None)
    base.update(kw)
    return argparse.Namespace(**base)


# --------------------------------------------------------------------------- #
# Reading records and finding seeds
# --------------------------------------------------------------------------- #


def test_a_record_that_is_not_json_is_refused_with_its_path(ws):
    _record(ws, "main", "s1", "{not json")
    with pytest.raises(seeds.SeedError, match="seed.json could not be read"):
        seeds.read_record(ws, "main", "s1")


def test_a_record_of_another_pool_is_refused(ws):
    _record(ws, "main", "s1", {"pool": "other", "kind": "empty", "through_day": DAYS[0]})
    with pytest.raises(seeds.SeedError, match="seed main/s1 is pool other's"):
        seeds.read_record(ws, "main", "s1")


def test_find_names_the_pool_when_there_is_no_such_seed(ws):
    with pytest.raises(seeds.SeedError, match="there is no seed s9 for pool main"):
        seeds.find(ws, "s9", "main")
    with pytest.raises(seeds.SeedError, match=r"there is no seed s9 \(ascender"):
        seeds.find(ws, "s9")


def test_find_refuses_a_seed_id_two_pools_have(ws):
    for pool in ("main", "extra"):
        _record(ws, pool, "s1", {"pool": pool, "kind": "empty", "through_day": DAYS[0]})
    with pytest.raises(seeds.SeedError, match="seed s1 is there for pools extra, main"):
        seeds.find(ws, "s1")
    assert seeds.find(ws, "extra/s1") == ("extra", "s1")
    assert seeds.find(ws, "s1", "main") == ("main", "s1")


def test_show_and_verify_say_stopped_for_a_seed_that_is_not_there(ws):
    for cmd in (seeds._cmd_show, seeds._cmd_verify):
        out = []
        assert cmd(_ns(ws, seed="s9"), out=out.append) == 1
        assert out == ["STOPPED: there is no seed s9 (ascender snapshot seed list)"]


def test_verify_and_copy_into_refuse_a_seed_with_no_record(ws, tmp_path):
    with pytest.raises(seeds.SeedError, match="there is no seed main/s9$"):
        seeds.verify(ws, "main", "s9")
    with pytest.raises(seeds.SeedError, match="there is no seed main/s9 "):
        seeds.copy_into(ws, "main", "s9", tmp_path / "dest")


# --------------------------------------------------------------------------- #
# Which saved days count for a pool
# --------------------------------------------------------------------------- #


def test_pool_days_skips_a_day_whose_questions_name_only_other_pools(ws):
    from detectors.core.replies import CLUSTER
    q = [{"pool": "extra"}, {"pool": CLUSTER}, "not a mapping", "{bad"]
    (ws / "snapshots" / DAYS[0] / "questions.jsonl").write_text(
        "\n".join(x if isinstance(x, str) and x.startswith("{") else json.dumps(x) for x in q))
    (ws / "snapshots" / DAYS[1] / "questions.jsonl").write_text(
        json.dumps({"pool": CLUSTER}) + "\n")               # cluster-wide only: every pool's
    (ws / "snapshots" / DAYS[2] / "replies" / "replies.jsonl").unlink()   # no replies
    (ws / "snapshots" / "notes").mkdir()                    # not a day
    assert seeds.pool_days(ws, "main") == [DAYS[1]]
    assert seeds.pool_days(ws, "extra") == DAYS[:2]


def test_pool_days_with_no_snapshots_folder_is_empty(tmp_path):
    assert seeds.pool_days(tmp_path, "main") == []


# --------------------------------------------------------------------------- #
# plan_seed: what a capture refuses before it writes anything
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("kind, kw, words", [
    ("copy", {"through": DAYS[0]}, "kind 'copy' is not one of chain, rebuild, import, empty"),
    ("chain", {}, "a chain seed needs --through D"),
    ("import", {"through": "2026-13-01"}, "--through '2026-13-01' is not a day"),
    ("import", {"through": DAYS[2]}, "an import needs --folder DIR"),
    ("rebuild", {"through": DAYS[0], "start": DAYS[1]},
     f"--start {DAYS[1]} is after --through {DAYS[0]}"),
    ("rebuild", {"through": DAYS[2], "start": "2026-11-20"},
     "--start 2026-11-20 is after --through"),
    ("rebuild", {"through": "2026-11-10", "start": "2026-11-01"},
     "no saved day with replies for pool main from 2026-11-01 to 2026-11-10"),
])
def test_plan_seed_refuses_and_writes_nothing(ws, kind, kw, words):
    before = sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*"))
    with pytest.raises(seeds.SeedError, match=words.replace("(", r"\(")):
        seeds.make_seed(ws, "main", kind, **kw)
    assert sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*")) == before


def test_import_of_a_folder_with_no_tool_folder_is_refused(ws, tmp_path):
    (tmp_path / "src" / "other").mkdir(parents=True)
    with pytest.raises(seeds.SeedError, match=f"holds none of {', '.join(code.TOOLS)}/"):
        seeds.plan_seed(ws, "main", "import", through=DAYS[2], folder=tmp_path / "src")


def test_chain_of_a_day_whose_state_after_has_no_tool_is_refused(ws):
    _verdicts(ws, days=DAYS[:1])
    after = ws / "snapshots" / DAYS[0] / "state-after" / "main"
    for tool in seeds.tools_in(after):
        seeds._writable(after / tool)
        shutil.rmtree(after / tool)
    with pytest.raises(seeds.SeedError, match="holds no state for pool main"):
        seeds.plan_seed(ws, "main", "chain", through=DAYS[0])


def test_rebuild_with_no_saved_day_to_start_from_is_refused(ws):
    for d in DAYS:
        (ws / "snapshots" / d / "replies" / "replies.jsonl").unlink()
    with pytest.raises(seeds.SeedError, match="no saved day with replies for pool main to start"):
        seeds.plan_seed(ws, "main", "rebuild", through=DAYS[2])


def test_rebuild_refuses_a_parent_of_another_pool_and_one_that_overlaps_start(ws):
    _two_pools(ws)
    seeds.make_seed(ws, "extra", "empty", through=DAYS[0])
    with pytest.raises(seeds.SeedError, match="is pool extra's, not main's"):
        seeds.plan_seed(ws, "main", "rebuild", through=DAYS[2],
                        parent=f"extra/{DAYS[0]}-empty")
    seeds.make_seed(ws, "main", "empty", through=DAYS[1])
    with pytest.raises(seeds.SeedError, match=f"holds days up to {DAYS[1]}, so a rebuild "
                                              f"from {DAYS[0]} would measure a day twice"):
        seeds.plan_seed(ws, "main", "rebuild", through=DAYS[2], start=DAYS[0],
                        parent=f"{DAYS[1]}-empty")


def test_an_empty_seed_with_no_verdict_ends_the_day_before_the_oldest_saved_day(ws):
    assert seeds.plan_seed(ws, "main", "empty")["through_day"] == "2026-11-13"


def test_an_empty_seed_with_no_verdict_and_no_saved_day_ends_yesterday(ws, monkeypatch):
    from datetime import datetime, timezone
    from detectors.core import timing
    for d in DAYS:
        (ws / "snapshots" / d / "replies" / "replies.jsonl").unlink()
    monkeypatch.setattr(timing, "utc_now",
                        lambda: datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc))
    assert seeds.plan_seed(ws, "main", "empty")["through_day"] == "2026-11-30"


# --------------------------------------------------------------------------- #
# rebuild: days with no output, and a replay that leaves nothing
# --------------------------------------------------------------------------- #


def _no_output_on(day, inner):
    def run(**kw):
        summary, path = inner(**kw)
        if kw["snapshot"].name == day:
            summary["pools"]["main"]["detectors"]["headroom"]["outcome"] = "failed"
        return summary, path
    return run


def test_a_day_a_tool_gave_no_output_for_is_kept_and_warned_about(ws):
    rec = seeds.make_seed(ws, "main", "rebuild", through=DAYS[2],
                          run_detect=_no_output_on(DAYS[1], fake_run_detect()))
    assert rec["made_from"]["no_output"] == {DAYS[1]: ["headroom"]}
    assert f"no output on {DAYS[1]} (headroom)" in rec["checks"]["good_data"]
    assert rec["checks"]["good_data"].startswith("warn: ")


def test_a_replay_that_leaves_no_state_writes_no_seed(ws):
    def nothing(**kw):
        return {"pools": {}}, None
    with pytest.raises(seeds.SeedError, match="the replay left no state for pool main"):
        seeds.make_seed(ws, "main", "rebuild", through=DAYS[2], run_detect=nothing)
    assert seeds.seed_ids(ws, "main") == []
    assert list((ws / "tool-state" / "_seeds" / "main").iterdir()) == []


# --------------------------------------------------------------------------- #
# The checks
# --------------------------------------------------------------------------- #


def test_state_of_another_cluster_fails_same_pool(ws, tmp_path):
    src = state_folder(tmp_path / "src", cluster="elsewhere")
    with pytest.raises(seeds.SeedError, match="same_pool: .*headroom holds cluster elsewhere's"):
        seeds.make_seed(ws, "main", "import", through=DAYS[2], folder=src)
    assert seeds.seed_ids(ws, "main") == []


def test_a_seed_with_no_tool_state_warns_and_a_tool_with_no_windows_warns(ws, tmp_path):
    rec = {"pool": "main", "kind": "import", "through_day": DAYS[2], "digests": {}}
    empty = tmp_path / "empty"
    empty.mkdir()
    checks, _ = seeds.run_checks(ws, rec, empty)
    assert checks["ends_at_through_day"] == "warn: it holds no tool's state"
    one = tmp_path / "one"
    headroom_state(one / "headroom", [])
    checks, _ = seeds.run_checks(ws, rec, one, expected={"headroom": None})
    assert checks["ends_at_through_day"] == "warn: headroom holds no windows"


def test_headroom_baselines_with_no_cost_model_today_warn(ws, tmp_path, monkeypatch):
    monkeypatch.setattr(seeds, "today_cost_model", lambda w, p: None)
    src = state_folder(tmp_path / "src")
    rec = seeds.make_seed(ws, "main", "import", through=DAYS[2], folder=src)
    assert ("pool main has no cost model now, so headroom's baselines cannot be compared"
            in rec["checks"]["same_definitions"])


def test_today_cost_model_is_none_when_the_cost_model_cannot_be_read(tmp_path):
    assert seeds.today_cost_model(tmp_path, "main") is None


def test_unchanged_fails_a_missing_tool_and_one_not_in_the_record(tmp_path):
    folder = state_folder(tmp_path / "s")
    have = seeds.digests_of(folder)
    want = dict(have)
    want.pop("rule_pack")
    want["ghost"] = "0" * 64
    verdict = seeds.unchanged({"digests": want}, folder)
    assert verdict == ("fail: ghost is missing; rule_pack is there but not in the record")
    assert seeds.unchanged({"digests": have}, folder) == "pass"


# --------------------------------------------------------------------------- #
# Saved config of a rebuilt day
# --------------------------------------------------------------------------- #


def test_a_saved_cluster_yaml_that_does_not_declare_the_pool_is_not_used(ws):
    saved = ws / "snapshots" / DAYS[0] / vd.VERDICT_DIR / vd.CONFIG_DIR / "cluster.yaml"
    saved.parent.mkdir(parents=True)
    saved.write_text("not: [a cluster")
    paths = []

    def spy(**kw):
        paths.append(kw.get("cluster_path"))
        return fake_run_detect()(**kw)
    seeds.make_seed(ws, "main", "rebuild", through=DAYS[0], run_detect=spy)
    assert paths == [None]                 # today's cluster.yaml, not the unreadable copy


# --------------------------------------------------------------------------- #
# plan_use and use
# --------------------------------------------------------------------------- #


def test_use_refuses_an_undeclared_pool(ws):
    with pytest.raises(seeds.SeedError, match="pool 'other' is not declared"):
        seeds.plan_use(ws, "other", "s1")


def test_use_refuses_a_seed_that_fails_its_checks_now(ws, tmp_path):
    rec = seeds.make_seed(ws, "main", "import", through="2026-11-13",
                          folder=state_folder(tmp_path / "src", days=["2026-11-13"]))
    folder = seeds.seed_folder(ws, "main", rec["seed_id"])
    seeds._writable(folder)
    (folder / "rule_pack" / "history" / "runs.jsonl").write_text("")
    with pytest.raises(seeds.SeedError, match="fails its checks now: unchanged: rule_pack "
                                              "differs from its digest"):
        seeds.plan_use(ws, "main", rec["seed_id"])


def test_use_refuses_a_pool_whose_chain_already_started(ws):
    rec = seeds.make_seed(ws, "main", "empty", through="2026-11-13")
    vd.write_seed_info(ws, {"pools": {"main": {"seed_id": "older", "first_day": DAYS[0]}}})
    with pytest.raises(seeds.SeedError, match=f"already started on {DAYS[0]} \\(seed older\\)"):
        seeds.plan_use(ws, "main", rec["seed_id"])


def test_use_refuses_while_a_verdict_run_did_not_finish(ws):
    rec = seeds.make_seed(ws, "main", "empty", through="2026-11-13")
    running = vd.state_root(ws) / vd.CLUSTER / vd.RUNNING
    files.atomic_write_json(running, {"day": DAYS[0]})
    with pytest.raises(seeds.SeedError, match="a verdict run did not finish"):
        seeds.plan_use(ws, "main", rec["seed_id"])


def test_copy_into_refuses_a_folder_that_is_not_empty(ws, tmp_path):
    rec = seeds.make_seed(ws, "main", "import", through="2026-11-13",
                          folder=state_folder(tmp_path / "src", days=["2026-11-13"]))
    dest = tmp_path / "dest"
    dest.mkdir()
    (dest / "keep.txt").write_text("x")
    with pytest.raises(seeds.SeedError, match="is not empty"):
        seeds.copy_into(ws, "main", rec["seed_id"], dest)
    assert [p.name for p in dest.iterdir()] == ["keep.txt"]


def test_use_into_an_empty_pool_folder_replaces_the_folder(ws, tmp_path):
    rec = seeds.make_seed(ws, "main", "import", through="2026-11-13",
                          folder=state_folder(tmp_path / "src", days=["2026-11-13"]))
    (ws / "tool-state" / "main").mkdir()
    seeds.use(ws, "main", rec["seed_id"])
    assert (ws / "tool-state" / "main" / "headroom" / "pool.json").is_file()


def test_a_failed_copy_puts_the_old_start_record_back(ws, tmp_path, monkeypatch):
    _two_pools(ws)
    rec = seeds.make_seed(ws, "main", "import", through="2026-11-13",
                          folder=state_folder(tmp_path / "src", days=["2026-11-13"]))
    old = {"pools": {"extra": {"seed_id": "x1", "first_day": None}}}
    vd.write_seed_info(ws, old)

    def broken(*a, **k):
        raise OSError("disk full, made up")
    monkeypatch.setattr(seeds, "copy_into", broken)
    with pytest.raises(OSError, match="disk full"):
        seeds.use(ws, "main", rec["seed_id"])
    assert vd.seed_info(ws) == old
    assert not (ws / "tool-state" / "main").exists()
    assert [p.name for p in vd.state_root(ws).iterdir() if p.name.startswith(".main.")] == []


# --------------------------------------------------------------------------- #
# What `seed list` says about each pool's start
# --------------------------------------------------------------------------- #


def test_starts_text_says_how_each_pools_chain_began(ws):
    from detectors.core import scope
    _two_pools(ws)
    cluster = scope.load_cluster(ws / "cluster.yaml")
    vd.write_seed_info(ws, {"pools": {"extra": {"seed_id": "x1", "first_day": None}}})
    assert seeds.starts_text(ws, cluster) == [
        "main: no state yet; its first verdict starts it empty.",
        "extra: seed x1 waits for the pool's first verdict."]
    vd.write_seed_info(ws, {"pool": "main", "first_day": DAYS[0]})
    assert seeds.starts_text(ws, cluster)[0] == (
        f"main: chain started {DAYS[0]} from a copy made before seeds were named (not kept).")


# --------------------------------------------------------------------------- #
# The commands with no workspace, and capture's STOPPED
# --------------------------------------------------------------------------- #


def test_each_command_returns_2_when_there_is_no_workspace(tmp_path, monkeypatch):
    from ascender.recorder import cli as rcli
    monkeypatch.setattr(rcli, "resolve_workspace", lambda args: False)
    ns = argparse.Namespace(workspace=str(tmp_path), pool="main", seed="s1", confirm=False)
    for cmd in (seeds._cmd_capture, seeds._cmd_list, seeds._cmd_show, seeds._cmd_verify,
                seeds._cmd_use):
        out = []
        assert cmd(ns, out=out.append) == 2, cmd.__name__
        assert out == [], cmd.__name__


def test_capture_says_stopped_when_a_check_fails(ws, tmp_path):
    src = state_folder(tmp_path / "src")
    out = []
    ns = argparse.Namespace(workspace=str(ws), pool="main", kind="import", through=DAYS[1],
                            start=None, parent=None, folder=str(src), note=None, confirm=True)
    assert seeds._cmd_capture(ns, out=out.append) == 1
    assert out[0].startswith("STOPPED: the seed was not written: ends_at_through_day:"), out


def test_use_preview_warns_that_days_between_seed_and_next_verdict_become_gaps(ws):
    rec = seeds.make_seed(ws, "main", "empty", through="2026-11-10")
    out = []
    rc = seeds._cmd_use(argparse.Namespace(workspace=str(ws), seed=rec["seed_id"], pool="main",
                                           confirm=False), out=out.append)
    assert rc == 2, out
    assert out[1].startswith("Copies nothing (an empty seed)"), out
    assert (f"The next verdict is {DAYS[0]}: the days after 2026-11-10 and before it become "
            "gap windows") in out[2], out
    assert vd.seed_info(ws) is None


def test_next_verdict_day_skips_a_day_folder_before_the_recording_start(ws):
    # A day folder older than recording.yaml's start is never judged: the
    # chain starts at the recording start (#416), so a seed that ends before
    # it may start the pool, and the preview names the right next verdict.
    from datetime import datetime, timezone
    from ascender.snapshot import daily
    (ws / "recording.yaml").write_text(f"start: {DAYS[1]}\n")
    days, _ = daily.verdict_plan(ws, lambda d: True,
                                 datetime(2026, 11, 17, 12, tzinfo=timezone.utc))
    assert days[0] == DAYS[1]
    assert seeds.next_verdict_day(ws) == DAYS[1]
    rec = seeds.make_seed(ws, "main", "empty", through=DAYS[0])
    assert seeds.plan_use(ws, "main", rec["seed_id"])["through_day"] == DAYS[0]

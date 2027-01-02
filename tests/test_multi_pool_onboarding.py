"""A new pool with no fit yet: onboarding (decision Q25, step 2). Made-up names only.

An onboarding pool is recorded, but runs no detector and opens no case; its
state shows in the daily view and in `ascender rules pools`; and its missing
data never holds back a watched pool's verdict.
"""
from __future__ import annotations

import json
import re
from datetime import date

import pytest

from ascender import cli, detect, pool_state, signals, view
from ascender.recorder import daily, record
from ascender.recorder.model import Question, Reply, to_json
from detectors.core import facts, scope
from detectors.core.tests import helpers

import detect_fakes as fk


@pytest.fixture
def env(tmp_path, monkeypatch):
    ws = (tmp_path / "ws").resolve()
    ws.mkdir()
    programs = fk.write_programs(tmp_path / "programs")
    plan = tmp_path / "plan.json"
    monkeypatch.setenv("FAKE_DETECTOR_PLAN", str(plan))

    class Env:
        pass

    e = Env()
    e.ws, e.programs, e.calls, e.plan = ws, programs, tmp_path / "calls.jsonl", plan
    return e


def _setup(e, onboarding=("gamma",)):
    """fk.MULTI, every pool given facts except `onboarding`."""
    cluster_path = fk.write_cluster(e.ws / "cluster.yaml", fk.MULTI, facts=False)
    cluster = scope.load_cluster(cluster_path)
    helpers.write_test_facts(e.ws, [p for p in cluster.pool_ids() if p not in onboarding])
    snap = fk.write_snapshot(e.ws / "snapshots" / "2026-11-17", cluster_id=cluster.cluster_id,
                             moment=fk.MOMENT, bodies=fk.multi_bodies())
    fk.write_plan(e.plan, cluster_id=cluster.cluster_id, calls=e.calls,
                  traffic_blocks=fk.blocks_for(cluster, fk.multi_bodies(), None))
    return cluster_path, cluster, snap


def test_the_state_is_worked_out_from_the_facts(env):
    _cp, cluster, _snap = _setup(env)
    states = pool_state.pool_states(env.ws, cluster)
    assert [p for p, s in states.items() if s.watched] == [p for p in cluster.pool_ids()
                                                          if p != "gamma"]
    gamma_ = states["gamma"]
    assert gamma_.state == pool_state.ONBOARDING and gamma_.missing == pool_state.FACTS
    assert "records data only" in gamma_.why() and "rules/fitted.yaml" in " ".join(gamma_.reasons)
    # approving a fit alone is not enough: nothing is borrowed from another pool
    helpers.write_test_facts(env.ws, cluster.pool_ids())
    assert pool_state.pool_state(env.ws, "gamma").watched


def test_an_onboarding_pool_runs_no_detector_and_the_others_run_as_before(env):
    cluster_path, cluster, snap = _setup(env)
    summary, _ = detect.run_detect(workspace=env.ws, cluster_path=cluster_path, snapshot=snap,
                                   programs=env.programs)
    calls = fk.read_calls(env.calls)
    assert {c["pool"] for c in calls} == set(cluster.pool_ids()) - {"gamma"}
    g_ = summary["pools"]["gamma"]
    assert g_["detectors"] == {} and g_["onboarding"]["state"] == "onboarding"
    assert g_["onboarding"]["missing"] == list(pool_state.FACTS)
    for pid in set(cluster.pool_ids()) - {"gamma"}:
        entry = summary["pools"][pid]
        assert "onboarding" not in entry                 # a watched pool's entry as before
        assert set(entry["detectors"]) == set(fk.TOOLS)
    # the cluster-wide checks still cover it
    assert "gamma" in summary["cluster_checks"]["traffic"]["pools"]


def test_an_onboarding_pool_gives_no_signal_and_is_shown_in_the_view(env):
    cluster_path, cluster, snap = _setup(env)
    summary, spath = detect.run_detect(workspace=env.ws, cluster_path=cluster_path,
                                       snapshot=snap, programs=env.programs)
    verdict = snap / "verdict"
    verdict.mkdir()
    (verdict / "summary.json").write_text(json.dumps(summary))
    doc = signals.build(env.ws, "2026-11-17", cluster=cluster)
    assert not [s for s in doc["signals"] if s["pool_id"] == "gamma"]
    assert doc["pools"]["gamma"]["onboarding"].startswith("onboarding")
    assert doc["pools"]["gamma"]["not_judged"] == []
    text = view.build(env.ws, "2026-11-17", cluster=cluster)
    g_ = text[text.index("### Pool `gamma`"):]
    assert "State: **onboarding: records data only" in g_.split("### Pool")[1]
    assert "- State: watched" in text


def test_a_one_pool_view_has_no_state_line(tmp_path):
    ws = tmp_path / "ws"
    fk.write_cluster(ws / "cluster.yaml", fk.SINGLE)
    assert "State:" not in view.build(ws, "2026-11-17")


def test_rules_pools_lists_each_declared_pool_and_its_state(env, capsys):
    _setup(env)
    assert cli.main(["rules", "pools", "--workspace", str(env.ws), "--day", "2026-11-17"]) == 0
    out = capsys.readouterr().out
    assert "Declared pools (cluster.yaml) and their state:" in out
    assert any(line.strip().startswith("gamma (") and "onboarding" in line
               and "no stored day of raw data yet" in line for line in out.splitlines())
    assert cli.main(["rules", "pools", "--workspace", str(env.ws), "--day", "2026-11-17",
                     "--json"]) == 0
    doc = json.loads(capsys.readouterr().out)
    assert {d["pool_id"]: d["state"] for d in doc["declared"]}["gamma"] == "onboarding"


# --------------------------------------------------------------------------- #
# The verdicts wait only for the watched pools
# --------------------------------------------------------------------------- #


TWO = ("cluster_id: c\nprometheus:\n  url: https://p.example.test\n  token_file: /nonexistent\n"
       "pools:\n  - id: alpha\n    namespace: ns-a\n  - id: beta\n    namespace: ns-b\n")


def test_a_day_complete_for_the_watched_pool_does_not_wait_for_the_new_one(tmp_path):
    w = tmp_path / "ws"
    day = "2026-11-19"
    folder = w / "snapshots" / day
    (folder / "replies").mkdir(parents=True)
    (w / "cluster.yaml").write_text(TWO)
    (w / "recording.yaml").write_text(f"start: {day}\nepp_info_from: {day}\n")
    helpers.write_test_facts(w, ["alpha"])
    q = Question(tool="rule_pack", label="x", kind="instant", time=f"{day}T23:59:59Z",
                 query='max(vllm:num_requests_running{namespace="ns-a"})', pool="alpha")
    (folder / "questions.jsonl").write_text(to_json(q) + "\n")
    qs = [x for x in record.day_questions(day, w) if x.pool != "beta"]
    (folder / "replies" / "replies.jsonl").write_text("".join(
        to_json(Reply(question=x, captured_at="t", ok=True, http_status=200, body={})) + "\n"
        for x in qs))
    (folder / "manifest.json").write_text("{}")
    empty = {"ok": True, "body": {"data": {"result": []}}}
    (folder / "series-count.ns-a.json").write_text(json.dumps(empty))
    d = date.fromisoformat(day)
    assert not daily.day_complete(w, d)                 # beta's build-info and export: not yet
    assert daily.day_complete(w, d, ["alpha"])          # alpha's part is done
    from ascender.snapshot import daily as sdaily
    cluster = scope.load_cluster(w / "cluster.yaml")
    assert sdaily._watched(w, cluster) == ["alpha"]
    helpers.write_test_facts(w, ["alpha", "beta"])
    assert sdaily._watched(w, cluster) is None          # every pool watched: as before


# --------------------------------------------------------------------------- #
# The watched pools' verdicts and flags are the same with a pool onboarding (#423)
# --------------------------------------------------------------------------- #


def _one_day(root, monkeypatch, programs, doc):
    """One day judged in a workspace of its own: alpha and beta watched, and
    alpha with one rule that warns. What the detectors, the flags and the
    daily view say, with the workspace's own path taken out."""
    ws = (root / "ws").resolve()
    ws.mkdir(parents=True)
    plan = root / "plan.json"
    monkeypatch.setenv("FAKE_DETECTOR_PLAN", str(plan))
    cluster_path = fk.write_cluster(ws / "cluster.yaml", doc, facts=False)
    cluster = scope.load_cluster(cluster_path)
    helpers.write_test_facts(ws, ["alpha", "beta"])
    snap = fk.write_snapshot(ws / "snapshots" / "2026-11-17", cluster_id=cluster.cluster_id,
                             moment=fk.MOMENT, bodies=fk.multi_bodies())
    fk.write_plan(plan, cluster_id=cluster.cluster_id, calls=root / "calls.jsonl",
                  traffic_blocks=fk.blocks_for(cluster, fk.multi_bodies(), None))
    summary, _ = detect.run_detect(workspace=ws, cluster_path=cluster_path, snapshot=snap,
                                   programs=programs)
    (snap / "verdict").mkdir()
    (snap / "verdict" / "summary.json").write_text(json.dumps(summary))
    warns = snap / "verdict" / "alpha" / "rule_pack" / "verdicts.json"
    warns.parent.mkdir(parents=True)
    warns.write_text(json.dumps({"verdicts": [
        {"id": "kv-utilization-cv", "verdict": "warn", "explain": "over its level", "tags": []}]}))
    flags = signals.build(ws, "2026-11-17", cluster=cluster)
    text = view.build(ws, "2026-11-17", cluster=cluster)
    out = {}
    for pid in ("alpha", "beta"):
        part = text[text.index(f"### Pool `{pid}`"):]
        part = re.split(r"\n(?=#)", part)[0]          # up to the next heading
        out[pid] = json.loads(json.dumps({
            "detectors": summary["pools"][pid],
            "pool": flags["pools"][pid],
            "flags": [s for s in flags["signals"] if s["pool_id"] == pid],
            "view": part,
        }).replace(str(ws), "<ws>"))
    return out


def test_the_watched_pools_are_judged_the_same_with_a_pool_onboarding(tmp_path, monkeypatch):
    programs = fk.write_programs(tmp_path / "programs")
    # gamma joined later, in a namespace of its own, and has no fit yet
    joined = _one_day(tmp_path / "with-gamma", monkeypatch, programs, fk.MULTI)
    before = dict(fk.MULTI,
                  pools=[p for p in fk.MULTI["pools"] if p["id"] != "gamma"],
                  epps=[e for e in fk.MULTI["epps"] if e["pool"] != "gamma"])
    alone = _one_day(tmp_path / "without-gamma", monkeypatch, programs, before)
    assert [s["what"] for s in joined["alpha"]["flags"]] == ["kv-utilization-cv"]
    assert set(joined["beta"]["detectors"]["detectors"]) == set(fk.TOOLS)
    assert "- Flags:" in joined["alpha"]["view"] and "gamma" not in joined["alpha"]["view"]
    for pid in ("alpha", "beta"):
        assert joined[pid] == alone[pid], pid


# --------------------------------------------------------------------------- #
# Small pools (decision C7, step 7)
# --------------------------------------------------------------------------- #


def test_a_small_pool_says_it_cannot_be_peer_scored(env):
    cluster_path, cluster, snap = _setup(env)
    summary, _ = detect.run_detect(workspace=env.ws, cluster_path=cluster_path, snapshot=snap,
                                   programs=env.programs)
    servers = summary["cluster_checks"]["servers"]["pools"]
    (snap / "verdict").mkdir()
    (snap / "verdict" / "summary.json").write_text(json.dumps(summary))
    text = view.build(env.ws, "2026-11-17", cluster=cluster)
    for pid in cluster.pool_ids():
        part = text[text.index(f"### Pool `{pid}`"):].split("### Pool")[1]
        n = servers[pid]["servers_counted"]
        if isinstance(n, int) and n < 5:
            assert "Peer scoring: **not possible** (decision C7)" in part, pid
            assert "This is not 'no outliers'" in part
        else:
            assert "Peer scoring" not in part, pid


def test_the_peer_groups_own_reason_is_shown_when_it_ran(env):
    cluster_path, cluster, snap = _setup(env, onboarding=())
    summary, _ = detect.run_detect(workspace=env.ws, cluster_path=cluster_path, snapshot=snap,
                                   programs=env.programs)
    (snap / "verdict").mkdir()
    (snap / "verdict" / "summary.json").write_text(json.dumps(summary))
    out = signals.verdict_inputs(env.ws, "2026-11-17", "alpha")["peer_group"]
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"peer_scoring": {
        "min_group_n": 5, "possible": False, "too_small": [{"role": "decode", "servers": 2}],
        "reasons": ["role decode has 2 server(s); peer comparison needs at least 5 in a "
                    "group, so no decode server can be peer-scored. This is not 'no "
                    "outliers'."]}}))
    text = view.build(env.ws, "2026-11-17", cluster=cluster)
    part = text[text.index("### Pool `alpha`"):].split("### Pool")[1]
    assert "Peer scoring: **not possible** (decision C7): role decode has 2 server(s)" in part


def test_levels_sized_for_a_big_fleet_are_flagged_when_the_pool_declares_no_size(tmp_path):
    import yaml as _yaml
    import phase8_fakes as f8
    from ascender.rules import library, onboard
    w = tmp_path / "ws"
    f8.write_workspace(w)
    doc = _yaml.safe_load((w / "cluster.yaml").read_text(encoding="utf-8"))
    del doc["pools"][0]["expected_servers"]
    (w / "cluster.yaml").write_text(_yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    day = f8.days(1)[0]
    f8.write_day(w, day, {"vllm:kv_cache_usage_perc": {"maple": "gauge"}})
    res = onboard.onboard(w, "maple", workers=1)
    sized = [r for r in library.load().rules.values() if r.default.sized_for.get("expected_servers")]
    assert sized, "the library sizes some levels for a fleet"
    fit = _yaml.safe_load(res.fitted.read_text(encoding="utf-8"))["pools"]["maple"]["rules"]
    for r in sized:
        assert "declares no server count for this pool; 4 server(s) counted" in \
            fit[r.id]["threshold_note"], r.id
        assert "decision C7" in fit[r.id]["threshold_note"]
    assert any("server count not declared (4 counted)" in x for x in res.needs_a_look)

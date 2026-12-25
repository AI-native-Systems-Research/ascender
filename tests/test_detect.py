"""`ascender detect`: each detector once per pool, with made-up data only.

The detectors here are fake programs (tests/detect_fakes.py), started the
same way as the real ones: `python -I ascender/detector_boot.py <file> run
...`, one process each. The real ones are each package's __main__.py. The tests near the end also start the three real
entry points through the same path.
"""
from __future__ import annotations

import ast
import json
import runpy
import subprocess
import sys
import types
from pathlib import Path

import pytest

from ascender import blindness, cli, detect
from detectors.core import scope
from detectors.core.replies import FixtureClient, Reply, Question
from detectors.core import traffic
from detectors.core.safety import ConfigError

import detect_fakes as fk

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def env(tmp_path, monkeypatch):
    """A made-up workspace with fake detector programs and a plan file."""
    ws = (tmp_path / "ws").resolve()
    ws.mkdir()
    programs = fk.write_programs(tmp_path / "programs")
    calls = tmp_path / "calls.jsonl"
    plan = tmp_path / "plan.json"
    monkeypatch.setenv("FAKE_DETECTOR_PLAN", str(plan))

    class Env:
        pass

    e = Env()
    e.ws, e.programs, e.calls, e.plan, e.tmp = ws, programs, calls, plan, tmp_path
    return e


def _setup(e, cluster_doc, bodies, *, moment=fk.MOMENT, day="2026-11-17", behaviour=None,
           previous=None, extra_replies=None):
    cluster_path = fk.write_cluster(e.ws / "cluster.yaml", cluster_doc)
    cluster = scope.load_cluster(cluster_path)
    snap = fk.write_snapshot(e.ws / "snapshots" / day, cluster_id=cluster.cluster_id,
                             moment=moment, bodies=bodies, extra_replies=extra_replies)
    fk.write_plan(e.plan, cluster_id=cluster.cluster_id, calls=e.calls,
                  traffic_blocks=fk.blocks_for(cluster, bodies, previous), behaviour=behaviour)
    return cluster_path, cluster, snap


def _run(e, cluster_path, snap, **kw):
    return detect.run_detect(workspace=e.ws, cluster_path=cluster_path, snapshot=snap,
                             programs=e.programs, **kw)


def _records(summary):
    """Every record in a summary that must carry cluster_id and pool_id."""
    yield summary
    yield summary["cluster_checks"]
    yield from summary["changes"]
    yield from summary["problems"]
    for entry in summary["pools"].values():
        yield entry
        yield from entry["detectors"].values()


# --------------------------------------------------------------------------- #
# One pool: exactly what a direct call would send
# --------------------------------------------------------------------------- #


def test_one_pool_runs_each_detector_once_with_the_direct_call_args(env):
    cluster_path, cluster, snap = _setup(env, fk.SINGLE, fk.single_bodies())
    summary, path = _run(env, cluster_path, snap)

    calls = fk.read_calls(env.calls)
    assert [c["tool"] for c in calls] == list(fk.TOOLS)
    for c in calls:
        tool = c["tool"]
        # what a direct call `python <entry point> run ...` would put in sys.argv
        direct = [str(env.programs[tool].resolve()), "run",
                  "--cluster", str(cluster_path), "--pool", "main",
                  "--state", str(env.ws / "tool-state" / "main" / tool),
                  "--out", str(env.ws / "runs" / "detect" / "snapshot" / "main" / tool),
                  "--at", fk.MOMENT, "--run-kind", "snapshot", "--from-snapshot", str(snap)]
        assert c["argv"] == direct                   # what the program saw
        assert summary["pools"]["main"]["detectors"][tool]["argv"] == \
            [sys.executable, "-I", str(detect.BOOT), *direct]
        assert c["isolated"] == 1                    # really started with -I
        assert c["name"] == "__main__"               # run as a script
        assert c["helper"] is None                   # its own folder is NOT on the import path
        # it loads detectors.core from the checkout the runner lives in
        assert c["core"] == str(ROOT / "detectors" / "core" / "__init__.py")

    assert path == env.ws / "runs" / "detect" / "snapshot" / "summary-2026-11-17.json"
    assert json.loads(path.read_text()) == summary
    main = summary["pools"]["main"]
    assert main["traffic_status"] == "ok" and main["epps_in_use"] == ["main-epp-v4"]
    for tool in fk.TOOLS:
        d = main["detectors"][tool]
        assert d["outcome"] == "output" and d["exit_code"] == 0
        assert d["output"] == str(env.ws / "runs" / "detect" / "snapshot" / "main" / tool /
                                  "2026-11-17" / f"{tool}.json")
        assert d["traffic_status"] == "ok" and d["matches_cluster_check"] is True
    assert summary["changes"] == [] and summary["problems"] == []
    assert summary["cluster_checks"]["prometheus"]["ok"] is True
    for r in _records(summary):
        assert r["cluster_id"] == "solo" and r["pool_id"] in ("main", "_cluster")


# --------------------------------------------------------------------------- #
# Three pools: separate processes and folders, nothing mixed
# --------------------------------------------------------------------------- #


def test_three_pools_each_get_their_own_processes_and_folders(env):
    cluster_path, cluster, snap = _setup(env, fk.MULTI, fk.multi_bodies())
    summary, _ = _run(env, cluster_path, snap)

    calls = fk.read_calls(env.calls)
    # pools one at a time, in cluster.yaml order; each detector once per pool
    assert [(c["pool"], c["tool"]) for c in calls] == \
        [(p, t) for p in ("alpha", "beta", "gamma") for t in fk.TOOLS]
    assert len({c["pid"] for c in calls}) == 9                # nine separate processes
    states = {c["argv"][c["argv"].index("--state") + 1] for c in calls}
    outs = {c["argv"][c["argv"].index("--out") + 1] for c in calls}
    assert len(states) == 9 and len(outs) == 9
    for c in calls:
        a = c["argv"]
        assert a[a.index("--pool") + 1] == c["pool"]
        assert a[a.index("--state") + 1] == str(env.ws / "tool-state" / c["pool"] / c["tool"])
        assert a[a.index("--at") + 1] == fk.MOMENT
        assert (env.ws / "tool-state" / c["pool"] / c["tool"] / "seen.txt").read_text() == \
            c["pool"] + "\n"

    assert set(summary["pools"]) == {"alpha", "beta", "gamma"}     # delta is not watched
    for pid, entry in summary["pools"].items():
        for tool, d in entry["detectors"].items():
            assert d["outcome"] == "output"
            assert d["traffic"]["pool_id"] == pid
            assert f"/{pid}/{tool}/" in d["output"]
            assert d["matches_cluster_check"] is True
    pools = summary["cluster_checks"]["traffic"]["pools"]
    assert summary["pools"]["alpha"]["epps_in_use"] == ["alpha-epp-v2"]   # not the spare
    # each pool's numbers are its own; nothing added across pools
    assert (pools["alpha"]["pool_traffic"], pools["beta"]["pool_traffic"],
            pools["gamma"]["pool_traffic"]) == (9000.0, 3000.0, 500.0)
    assert not [p for p in summary["problems"] if p["kind"] == "mixed_output"]

    kinds = {(c["kind"], c["pool_id"]) for c in summary["changes"]}
    assert ("possible_new_pool", "_cluster") in kinds
    new = [c for c in summary["changes"] if c["kind"] == "possible_new_pool"]
    assert len(new) == 1
    assert "possible new pool delta-pool in namespace delta-serving" in new[0]["message"]
    assert "not watched" in new[0]["message"]
    stray = [c for c in summary["changes"] if c["kind"] == "server_in_no_pool"]
    assert len(stray) == 1 and "stray-thing" in stray[0]["message"]
    inferred = [c for c in summary["changes"] if c["kind"] == "server_label_inferred"]
    assert [c["pool_id"] for c in inferred] == ["beta"]
    assert "inferred, not confirmed" in inferred[0]["message"]
    assert not [c for c in summary["changes"] if c["kind"] == "epp_rules_stopped"]
    for r in _records(summary):
        assert r["cluster_id"] == "acme"
        assert r["pool_id"] in ("alpha", "beta", "gamma", "_cluster")


# --------------------------------------------------------------------------- #
# Watch only (issue 177 step 1): the blindness number and the endpoint lists
# --------------------------------------------------------------------------- #


def test_the_blindness_number_and_endpoint_lists_for_three_pools(env):
    cluster_path, _, snap = _setup(env, fk.MULTI, fk.multi_bodies(),
                                   extra_replies=[fk.endpoints_reply(fk.multi_endpoint_rows())])
    summary, path = _run(env, cluster_path, snap)
    b = summary["blindness"]
    assert b["status"] == "ok" and b["requests"] == 13200.0 and b["not_judged"] == 12700.0
    assert [(g["kind"], g["pool"], g["requests"]) for g in b["by_reason"]] == [
        ("gpu_selector", "alpha", 9000.0), ("vllm_selector", "beta", 3000.0),
        ("in_no_pool", None, 700.0)]
    ep = summary["cluster_checks"]["endpoints"]
    assert ep["status"] == "ok"
    shapes = {e["epp"]: (e["state"], e["shapes"]) for e in ep["epps"]}
    assert shapes["alpha-epp-v2"] == ("listed", {"pod": 4})
    assert shapes["beta-epp-v7"] == ("listed", {"pod_rank": 4})
    assert shapes["gamma-epp-v1"] == ("listed", {"ip_port": 3})
    assert shapes["alpha-epp-v1"] == ("no_list", {})
    assert json.loads(path.read_text()) == summary
    words = "\n".join(blindness.lines(summary))
    assert "- Requests not fully judged: 96.2% of 13200 requests the EPPs counted." in words
    assert "  - 9000 (68.2%): pool alpha: GPU selector unavailable" in words
    # watch only: no problem, no change, and the detectors ran as before
    assert summary["problems"] == []
    assert not [c for c in summary["changes"] if "endpoint" in c["message"]]


def test_a_day_recorded_without_endpoint_lists_says_so_and_adds_no_problem(env):
    cluster_path, _, snap = _setup(env, fk.MULTI, fk.multi_bodies())
    summary, _ = _run(env, cluster_path, snap)
    ep = summary["cluster_checks"]["endpoints"]
    assert ep["status"] == "reply not recorded" and ep["epps"] == []
    assert "endpoint" not in json.dumps(summary["problems"])
    assert traffic.ENDPOINTS_LABEL not in summary["cluster_checks"]["questions"]
    assert "- Endpoint lists: not recorded this day" in "\n".join(blindness.lines(summary))


def test_a_run_of_some_pools_does_not_work_the_number_out(env):
    cluster_path, _, snap = _setup(env, fk.MULTI, fk.multi_bodies())
    summary, _ = _run(env, cluster_path, snap, pools=["gamma"])
    assert summary["blindness"]["status"] == "not_worked_out"
    summary, _ = _run(env, cluster_path, snap, tools=["headroom"])
    assert summary["blindness"]["status"] == "not_worked_out"


def test_a_live_run_does_not_ask_for_endpoint_lists(env):
    cluster_path = fk.write_cluster(env.ws / "cluster.yaml", fk.SINGLE)
    cluster = scope.load_cluster(cluster_path)
    bodies = fk.single_bodies()
    fk.write_plan(env.plan, cluster_id="solo", calls=env.calls,
                  traffic_blocks=fk.blocks_for(cluster, bodies))
    client = FixtureClient({traffic.POD_TRAFFIC_QUERY: bodies["traffic"],
                            traffic.EPP_POOL_QUERY: bodies["epp_pools"],
                            traffic.SERVERS_BY_LABEL_QUERY: bodies["servers_by_label"]})
    summary, _ = detect.run_detect(workspace=env.ws, programs=env.programs, at=fk.MOMENT,
                                   client_factory=lambda c, rm: client)
    assert all(q.query != traffic.ENDPOINTS_QUERY for q in client.missing)
    ep = summary["cluster_checks"]["endpoints"]
    assert ep["why"] == traffic.ENDPOINTS_LIVE and ep["epps"] == []


def test_the_cli_prints_the_watch_only_lines(env, capsys, monkeypatch):
    cluster_path, _, snap = _setup(env, fk.MULTI, fk.multi_bodies(),
                                   extra_replies=[fk.endpoints_reply(fk.multi_endpoint_rows())])
    monkeypatch.setattr(detect, "default_programs", lambda: env.programs)
    assert cli.main(["detect", "--cluster", str(cluster_path), "--from-snapshot",
                     str(snap)]) == 0
    out = capsys.readouterr().out
    assert "watch only: Requests not fully judged: 96.2% of 13200 requests the EPPs counted." \
        in out
    assert "watch only: gamma-epp-v1 (gamma-serving; InferencePool gamma-pool): 3 endpoints" \
        in out


def test_an_output_that_names_another_pool_is_reported_as_mixed(env):
    cluster_path, _, snap = _setup(env, fk.MULTI, fk.multi_bodies(),
                                   behaviour={"gamma/peer_group": {"say_pool": "alpha"}})
    summary, _ = _run(env, cluster_path, snap)
    d = summary["pools"]["gamma"]["detectors"]["peer_group"]
    assert d["outcome"] == "no_output"
    mixed = [p for p in summary["problems"] if p["kind"] == "mixed_output"]
    assert len(mixed) == 1 and mixed[0]["pool_id"] == "gamma"


# --------------------------------------------------------------------------- #
# Failures stay inside one pool
# --------------------------------------------------------------------------- #


def test_one_detector_crashing_does_not_stop_the_others(env):
    cluster_path, _, snap = _setup(env, fk.MULTI, fk.multi_bodies(), behaviour={
        "beta/peer_group": {"crash": True},
        "alpha/rule_pack": {"exit": 3},          # a "partial run" exit with an output
    })
    summary, path = _run(env, cluster_path, snap)

    calls = fk.read_calls(env.calls)
    assert len(calls) == 9                       # every pool and detector still ran
    crashed = summary["pools"]["beta"]["detectors"]["peer_group"]
    assert crashed["outcome"] == "no_output" and crashed["exit_code"] != 0
    assert crashed["traffic"] is None and crashed["traffic_status"] is None   # missing, not zero
    assert "made-up crash" in Path(crashed["stderr"]).read_text()
    partial = summary["pools"]["alpha"]["detectors"]["rule_pack"]
    assert partial["outcome"] == "output" and partial["exit_code"] == 3
    assert partial["traffic_status"] == "ok"     # read from the output, not the exit code
    good = [d for e in summary["pools"].values() for d in e["detectors"].values()
            if d["outcome"] == "output"]
    assert len(good) == 8
    problems = [p for p in summary["problems"] if p["kind"] == "detector"]
    assert [(p["pool_id"], "peer_group" in p["message"]) for p in problems] == [("beta", True)]
    assert path.is_file()


def test_a_detector_that_hangs_is_stopped_and_the_rest_go_on(env):
    cluster_path, _, snap = _setup(env, fk.SINGLE, fk.single_bodies(),
                                   behaviour={"main/rule_pack": {"sleep": 30}})
    summary, _ = _run(env, cluster_path, snap, tool_timeout=1.0)
    d = summary["pools"]["main"]["detectors"]
    assert d["rule_pack"]["outcome"] == "timed_out" and d["rule_pack"]["exit_code"] is None
    assert d["peer_group"]["outcome"] == "output" and d["headroom"]["outcome"] == "output"


def test_an_earlier_output_never_hides_a_crash(env):
    cluster_path, cluster, snap = _setup(env, fk.SINGLE, fk.single_bodies())
    _run(env, cluster_path, snap)
    fk.write_plan(env.plan, cluster_id="solo", calls=env.calls,
                  traffic_blocks=fk.blocks_for(cluster, fk.single_bodies()),
                  behaviour={"main/headroom": {"crash": True}})
    summary, _ = _run(env, cluster_path, snap)
    assert summary["pools"]["main"]["detectors"]["headroom"]["outcome"] == "no_output"
    assert summary["pools"]["main"]["detectors"]["headroom"]["outputs"] == []


# --------------------------------------------------------------------------- #
# Safe to run twice
# --------------------------------------------------------------------------- #


def test_run_twice_gives_the_same_summary_and_no_duplicates(env):
    cluster_path, _, snap = _setup(env, fk.MULTI, fk.multi_bodies())
    first, path = _run(env, cluster_path, snap)
    first_bytes = path.read_bytes()
    latest, folder = detect.discovery_paths(env.ws / "tool-state")
    disc_bytes = latest.read_bytes()
    second, path2 = _run(env, cluster_path, snap)

    assert path2 == path and path.read_bytes() == first_bytes and second == first
    assert latest.read_bytes() == disc_bytes
    assert sorted(p.name for p in folder.iterdir()) == ["2026-11-17.json"]
    summaries = sorted((env.ws / "runs" / "detect" / "snapshot").glob("summary-*.json"))
    assert [p.name for p in summaries] == ["summary-2026-11-17.json"]
    for pid in ("alpha", "beta", "gamma"):
        for tool in fk.TOOLS:
            outs = list((env.ws / "runs" / "detect" / "snapshot" / pid / tool).rglob("*.json"))
            assert len(outs) == 1
    for key in ("changes", "problems"):
        keys = [json.dumps(r, sort_keys=True) for r in second[key]]
        assert len(keys) == len(set(keys))
    # neither run had an earlier moment to compare with
    assert all("--traffic-previous" not in d["argv"]
               for e in second["pools"].values() for d in e["detectors"].values())
    assert not list(env.ws.rglob(".*.tmp"))


# --------------------------------------------------------------------------- #
# A rollout is a change to confirm, not a stop
# --------------------------------------------------------------------------- #


def test_a_rollout_is_a_change_to_confirm_not_a_stop(env):
    cluster_path, cluster, snap1 = _setup(env, fk.SINGLE, fk.single_bodies())
    day1, _ = _run(env, cluster_path, snap1)
    assert day1["pools"]["main"]["traffic_status"] == "ok"
    latest, folder = detect.discovery_paths(env.ws / "tool-state")
    prev_doc = json.loads(latest.read_text())
    assert prev_doc["discovery"]["active_epps"] == {"main": ["main-epp-v4"]}
    assert prev_doc["cluster_id"] == "solo" and prev_doc["pool_id"] == "_cluster"

    bodies2 = fk.single_bodies(rollout=True)
    snap2 = fk.write_snapshot(env.ws / "snapshots" / "2026-11-18", cluster_id="solo",
                              moment=fk.DAY2_MOMENT, bodies=bodies2)
    fk.write_plan(env.plan, cluster_id="solo", calls=env.calls,
                  traffic_blocks=fk.blocks_for(cluster, bodies2, prev_doc))
    day2, path2 = _run(env, cluster_path, snap2)

    main = day2["pools"]["main"]
    assert main["traffic_status"] == "adapted"
    assert main["epps_in_use"] == ["main-epp-v5"] and main["epp_rules_stopped"] is False
    for tool in fk.TOOLS:
        d = main["detectors"][tool]
        assert d["outcome"] == "output" and d["traffic_status"] == "adapted"
        prev_arg = d["argv"][d["argv"].index("--traffic-previous") + 1]
        assert prev_arg == str(folder / "2026-11-17.json")
        assert json.loads(Path(prev_arg).read_bytes()) == prev_doc
    messages = [c["message"] for c in day2["changes"]]
    assert "main: active EPP changed from main-epp-v4 to main-epp-v5. Please confirm in " \
           "cluster.yaml." in messages
    assert "main: EPP main-epp-v5 is not in cluster.yaml; add it to pool main" in messages
    assert not [c for c in day2["changes"] if c["kind"] == "epp_rules_stopped"]
    assert day2["traffic_previous"] == {"path": str(folder / "2026-11-17.json"),
                                        "moment": fk.MOMENT}
    # the next run starts from v33
    assert json.loads(latest.read_text())["discovery"]["active_epps"] == {"main": ["main-epp-v5"]}

    # rerun of day 2: the same previous, the same summary
    before = path2.read_bytes()
    again, _ = _run(env, cluster_path, snap2)
    assert again == day2 and path2.read_bytes() == before

    # replaying day 1 later does not move the newest discovery backwards
    _run(env, cluster_path, snap1)
    assert json.loads(latest.read_text())["moment"] == fk.DAY2_MOMENT


# --------------------------------------------------------------------------- #
# Live mode, missing inputs, what-if
# --------------------------------------------------------------------------- #


def test_live_mode_asks_the_cluster_questions_once(env):
    cluster_path = fk.write_cluster(env.ws / "cluster.yaml", fk.MULTI)
    cluster = scope.load_cluster(cluster_path)
    bodies = fk.multi_bodies()
    fk.write_plan(env.plan, cluster_id="acme", calls=env.calls,
                  traffic_blocks=fk.blocks_for(cluster, bodies))
    # A live run asks the pods form: the fake answers it with the same rows.
    queries = {traffic.TRAFFIC_QUERY: bodies["traffic"], traffic.EPP_POOL_QUERY: bodies["epp_pools"],
               traffic.POD_TRAFFIC_QUERY: bodies["traffic"],
               traffic.SERVERS_BY_LABEL_QUERY: bodies["servers_by_label"]}
    made = []

    def factory(c, rm):
        made.append(rm.iso)
        return FixtureClient(queries)

    summary, _ = detect.run_detect(workspace=env.ws, programs=env.programs,
                                   client_factory=factory, at=fk.MOMENT)
    assert made == [fk.MOMENT]                    # one client for the whole cluster
    assert summary["run_kind"] == "live" and summary["snapshot"] is None
    assert summary["cluster_checks"]["prometheus"] == {
        "mode": "live", "ok": True, "detail": "reachable", "version": "fixture", "replies": None}
    for e in summary["pools"].values():
        for d in e["detectors"].values():
            assert "--from-snapshot" not in d["argv"]
            assert d["argv"][d["argv"].index("--run-kind") + 1] == "live"
    assert {c["kind"] for c in summary["changes"]} >= {"possible_new_pool"}


class _DownClient:
    def buildinfo(self):
        return Reply(question=Question(tool="", label="_buildinfo", query=""),
                     captured_at=fk.MOMENT, ok=False, error="ConnectionError: made-up outage")

    def ask(self, q):
        raise AssertionError("must not ask when Prometheus is down")

    def close(self):
        pass


def test_prometheus_down_is_loud_and_never_zero(env):
    cluster_path = fk.write_cluster(env.ws / "cluster.yaml", fk.MULTI)
    fk.write_plan(env.plan, cluster_id="acme", calls=env.calls, traffic_blocks={})
    summary, _ = detect.run_detect(workspace=env.ws, programs=env.programs, at=fk.MOMENT,
                                   client_factory=lambda c, rm: _DownClient())
    assert summary["cluster_checks"]["prometheus"]["ok"] is False
    for pid, block in summary["cluster_checks"]["traffic"]["pools"].items():
        assert block["status"] == "unknown" and block["epp_rules_stopped"] is True
        assert block["pool_traffic"] is None and block["top_share"] is None
    stops = [c["pool_id"] for c in summary["changes"] if c["kind"] == "epp_rules_stopped"]
    assert stops == ["alpha", "beta", "gamma"]
    assert any(p["kind"] == "prometheus" and "made-up outage" in p["message"]
               for p in summary["problems"])
    # detectors still ran; their outputs had no traffic block
    assert len(fk.read_calls(env.calls)) == 9
    assert summary["traffic_discovery"]["status"].startswith("not updated")
    assert not detect.discovery_paths(env.ws / "tool-state")[0].exists()


def test_snapshot_without_replies_is_reported(env):
    cluster_path = fk.write_cluster(env.ws / "cluster.yaml", fk.SINGLE)
    fk.write_plan(env.plan, cluster_id="solo", calls=env.calls, traffic_blocks={})
    snap = env.ws / "snapshots" / "2026-11-17"
    snap.mkdir(parents=True)
    summary, _ = _run(env, cluster_path, snap)
    assert summary["moment"] == fk.MOMENT              # from the folder name
    assert summary["cluster_checks"]["prometheus"]["ok"] is False
    assert summary["cluster_checks"]["questions"][traffic.QUESTION_LABELS["traffic"]] \
        .startswith("not asked")
    assert summary["pools"]["main"]["traffic_status"] == "unknown"


def test_a_missing_question_is_reported_not_zero(env):
    bodies = fk.single_bodies()
    del bodies["servers_by_label"]
    cluster_path, _, snap = _setup(env, fk.SINGLE, bodies)
    summary, _ = _run(env, cluster_path, snap)
    servers = summary["cluster_checks"]["servers"]["pools"]["main"]
    assert servers["servers_counted"] is None
    assert any("servers by pool label: reply not recorded" == p["message"]
               for p in summary["problems"])


def test_whatif_needs_a_snapshot(env):
    cluster_path, _, _snap = _setup(env, fk.SINGLE, fk.single_bodies())
    with pytest.raises(detect.DetectError, match="needs --from-snapshot"):
        detect.run_detect(workspace=env.ws, cluster_path=cluster_path, run_kind="whatif",
                          state_root=env.tmp / "scratch-state", at=fk.MOMENT,
                          programs=env.programs,
                          client_factory=lambda c, rm: pytest.fail("Prometheus was asked"))
    assert fk.read_calls(env.calls) == []
    assert not (env.tmp / "scratch-state").exists()


def test_the_header_is_read_from_the_top_level_header_key_only():
    head = {"schema": "detector-header/1", "pool_id": "p"}
    assert detect.find_header({"header": head}) == head
    assert detect.find_header(head) is None                 # not a detector output
    assert detect.find_header({"meta": head}) is None
    assert detect.find_header({"header": {"schema": "other/1"}}) is None


def test_whatif_refuses_the_real_state(env):
    cluster_path, _, snap = _setup(env, fk.SINGLE, fk.single_bodies())
    with pytest.raises(detect.DetectError, match="what-if"):
        _run(env, cluster_path, snap, run_kind="whatif")
    assert fk.read_calls(env.calls) == []
    scratch = env.tmp / "scratch-state"
    summary, _ = _run(env, cluster_path, snap, run_kind="whatif", state_root=scratch)
    assert summary["counts_for_history"] is False
    assert summary["traffic_discovery"]["status"].startswith("not updated")
    assert not (env.ws / "tool-state").exists()
    assert (scratch / "main" / "rule_pack" / "seen.txt").is_file()


def test_pool_and_tool_selection(env):
    cluster_path, _, snap = _setup(env, fk.MULTI, fk.multi_bodies())
    summary, _ = _run(env, cluster_path, snap, pools=["gamma", "alpha"], tools=["headroom"])
    assert [(c["pool"], c["tool"]) for c in fk.read_calls(env.calls)] == \
        [("alpha", "headroom"), ("gamma", "headroom")]
    assert summary["pools_run"] == ["alpha", "gamma"]
    with pytest.raises(detect.DetectError, match="not declared"):
        _run(env, cluster_path, snap, pools=["delta"])


def test_cli_refuses_an_unknown_pool_before_starting_anything(env, capsys):
    cluster_path = fk.write_cluster(env.ws / "cluster.yaml", fk.SINGLE)
    assert cli.main(["detect", "--cluster", str(cluster_path), "--pool", "nope"]) == 2
    assert "not declared" in capsys.readouterr().err
    assert cli.main(["detect"]) == 2
    assert fk.read_calls(env.calls) == []


# --------------------------------------------------------------------------- #
# The runner can only start the three detector entry points
# --------------------------------------------------------------------------- #


def test_default_programs_are_exactly_the_three_entry_points():
    progs = detect.default_programs()
    assert tuple(progs) == ("rule_pack", "peer_group", "headroom")
    assert {k: p.relative_to(ROOT).as_posix() for k, p in progs.items()} == {
        "rule_pack": "detectors/rule_pack/__main__.py",
        "peer_group": "detectors/peer_group/__main__.py",
        "headroom": "detectors/headroom/__main__.py",
    }
    assert all(p.is_file() for p in progs.values())


def test_argv_is_python_isolated_boot_entry_point_run():
    progs = detect.default_programs()
    assert detect.BOOT == ROOT / "ascender" / "detector_boot.py" and detect.BOOT.is_file()
    for tool, prog in progs.items():
        argv = detect.tool_argv(tool, ["--pool", "p"])
        assert argv == [sys.executable, "-I", str(detect.BOOT), str(prog.resolve()), "run",
                        "--pool", "p"]
        detect.check_argv(argv, progs)
    with pytest.raises(detect.ProgramNotAllowed):
        detect.tool_argv("something_else", [])
    with pytest.raises(detect.ProgramNotAllowed):
        detect.tool_argv("rule_pack", ["--pool", 3])


@pytest.mark.parametrize("argv", [
    ["/bin/sh", "-c", "echo hi"],
    [sys.executable, "-c", "print(1)", "run"],
    [sys.executable, "-I", "-c", "print(1)"],
    [sys.executable, "-I", "/tmp/other_program.py", "run"],
    [sys.executable, "-I", "__ENTRY__", "run"],               # no boot: cannot import its folder
    [sys.executable, "-I", "__BOOT__", "/tmp/other_program.py", "run"],
    [sys.executable, "-I", "__BOOT__", "__ENTRY__", "lint"],
    [sys.executable, "-I", "__BOOT__", "__ENTRY__"],
    [sys.executable, "-I", "__BOOT__", "-c", "print(1)", "run"],
    [sys.executable, "__BOOT__", "__ENTRY__", "run"],
    ["python3", "-I", "__BOOT__", "__ENTRY__", "run"],
])
def test_start_tool_refuses_anything_else(argv, monkeypatch, tmp_path):
    progs = detect.default_programs()
    entry = str(progs["rule_pack"].resolve())
    swap = {"__ENTRY__": entry, "__BOOT__": str(detect.BOOT)}
    argv = [swap.get(a, a) for a in argv]

    def never(*a, **k):
        raise AssertionError("a refused program must never start")

    monkeypatch.setattr(detect.subprocess, "run", never)
    with pytest.raises(detect.ProgramNotAllowed):
        detect.start_tool(argv, programs=progs, cwd=tmp_path, timeout=1)


def test_start_tool_uses_no_shell(monkeypatch, tmp_path):
    seen = {}

    class Done:
        returncode, stdout, stderr = 0, "", ""

    def fake_run(argv, **kw):
        seen["argv"], seen["kw"] = argv, kw
        return Done()

    monkeypatch.setattr(detect.subprocess, "run", fake_run)
    progs = detect.default_programs()
    argv = detect.tool_argv("headroom", ["--pool", "p"])
    detect.start_tool(argv, programs=progs, cwd=tmp_path, timeout=5)
    assert isinstance(seen["argv"], list) and seen["argv"] == argv
    assert seen["kw"]["shell"] is False and seen["kw"]["stdin"] is detect.subprocess.DEVNULL


def test_detect_module_starts_programs_in_one_place_only():
    tree = ast.parse((ROOT / "ascender" / "detect.py").read_text(encoding="utf-8"))
    runs = []
    for fn in ast.walk(tree):
        if not isinstance(fn, ast.FunctionDef):
            continue
        for node in ast.walk(fn):
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and isinstance(node.func.value, ast.Name) \
                    and node.func.value.id in ("subprocess", "os"):
                if node.func.attr in ("run", "Popen", "call", "check_call", "check_output",
                                      "system", "popen", "execv", "execvp", "spawnv"):
                    runs.append((fn.name, node.func.value.id, node.func.attr,
                                 {k.arg: getattr(k.value, "value", None) for k in node.keywords}))
    assert len(runs) == 1
    name, mod, attr, kw = runs[0]
    assert (name, mod, attr) == ("start_tool", "subprocess", "run")
    assert kw.get("shell") is False


# --------------------------------------------------------------------------- #
# The real entry points start the same way as a direct call
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("tool", detect.TOOLS)
def test_real_entry_points_start_through_the_runner_like_a_direct_call(tool, tmp_path):
    """`run --help` imports each tool fully and needs no network. Through
    start_tool it must give the same result as `python -m detectors.<tool>
    run --help` from the checkout's root."""
    progs = detect.default_programs()
    argv = detect.tool_argv(tool, ["--help"])
    got = detect.start_tool(argv, programs=progs, cwd=tmp_path, timeout=120)
    assert got.failed_to is None
    assert got.exit_code == 0, got.stderr
    assert progs[tool].name == "__main__.py"
    direct = subprocess.run([sys.executable, "-m", f"detectors.{progs[tool].parent.name}",
                             "run", "--help"],
                            capture_output=True, text=True, cwd=str(ROOT), timeout=120,
                            check=False)
    assert direct.returncode == 0, direct.stderr
    assert got.stdout == direct.stdout and got.stdout


def test_boot_without_an_entry_point_prints_usage_and_runs_nothing(tmp_path):
    got = subprocess.run([sys.executable, "-I", str(detect.BOOT)],
                         capture_output=True, text=True, cwd=str(tmp_path), timeout=60,
                         check=False)
    assert got.returncode == 2
    assert "usage: detector_boot.py <entry point>" in got.stderr
    assert got.stdout == ""


@pytest.mark.parametrize("tool", detect.TOOLS)
def test_entry_point_refuses_when_no_detectors_package_is_found(tool, monkeypatch):
    """Started by path where `detectors` cannot be imported at all: the tool
    stops with a hint instead of running."""
    monkeypatch.setitem(sys.modules, "detectors", None)      # import fails
    with pytest.raises(SystemExit) as stop:
        runpy.run_path(str(detect.default_programs()[tool]), run_name="__main__")
    hint = str(stop.value.code)
    assert hint.startswith(f"detectors/{tool}/__main__.py: start the ")
    assert f"as `python3 -m detectors.{tool} ...` from the root of its checkout" in hint


@pytest.mark.parametrize("tool", detect.TOOLS)
def test_entry_point_refuses_a_detectors_package_from_elsewhere(tool, monkeypatch, tmp_path):
    """A `detectors` package found first on the import path (another checkout,
    an installed copy) is not this checkout's: the tool refuses to run."""
    other = types.ModuleType("detectors")
    other.__file__ = str(tmp_path / "other" / "detectors" / "__init__.py")
    monkeypatch.setitem(sys.modules, "detectors", other)
    with pytest.raises(SystemExit) as stop:
        runpy.run_path(str(detect.default_programs()[tool]), run_name="__main__")
    hint = str(stop.value.code)
    assert hint.startswith(f"detectors/{tool}/__main__.py: start the ")
    assert f"as `python3 -m detectors.{tool} ...` from the root of its checkout" in hint


# --------------------------------------------------------------------------- #
# Review fixes: bad input stays inside one pool, or stops the run up front
# --------------------------------------------------------------------------- #


def test_a_traffic_block_of_the_wrong_shape_does_not_stop_other_pools(env):
    weird = {"status": "weird", "epps": [{"name": "alpha-epp-v2"}], "pool_id": "alpha"}
    cluster_path, _, snap = _setup(env, fk.MULTI, fk.multi_bodies(),
                                   behaviour={"alpha/rule_pack": {"traffic": weird}})
    summary, path = _run(env, cluster_path, snap)
    assert len(fk.read_calls(env.calls)) == 9               # beta and gamma still ran
    assert path.is_file()
    d = summary["pools"]["alpha"]["detectors"]["rule_pack"]
    assert d["outcome"] == "output" and d["matches_cluster_check"] is False
    bad = [p for p in summary["problems"] if p["kind"] == "traffic_block"]
    assert [p["pool_id"] for p in bad] == ["alpha"] and "rule_pack" in bad[0]["message"]
    for pid in ("beta", "gamma"):
        assert all(x["matches_cluster_check"] is True
                   for x in summary["pools"][pid]["detectors"].values())


def test_a_snapshot_for_another_cluster_is_refused_before_anything_runs(env):
    cluster_path, cluster, _ = _setup(env, fk.SINGLE, fk.single_bodies())
    other = fk.write_snapshot(env.ws / "snapshots" / "other" / "2026-11-17",
                              cluster_id="OTHER-CLUSTER", moment=fk.MOMENT,
                              bodies=fk.single_bodies(rollout=True))
    with pytest.raises(detect.DetectError, match="OTHER-CLUSTER"):
        _run(env, cluster_path, other)
    assert fk.read_calls(env.calls) == []
    assert not (env.ws / "tool-state").exists() and not (env.ws / "runs").exists()


def test_a_partial_rerun_never_overwrites_the_full_summary(env):
    cluster_path, _, snap = _setup(env, fk.MULTI, fk.multi_bodies(),
                                   behaviour={"gamma/headroom": {"crash": True}})
    full, full_path = _run(env, cluster_path, snap)
    assert full_path.name == "summary-2026-11-17.json"
    full_bytes = full_path.read_bytes()
    fk.write_plan(env.plan, cluster_id="acme", calls=env.calls,
                  traffic_blocks=fk.blocks_for(scope.load_cluster(cluster_path),
                                               fk.multi_bodies()))
    retry, retry_path = _run(env, cluster_path, snap, pools=["gamma"], tools=["headroom"])
    assert retry_path.name == "summary-2026-11-17.pools-gamma.tools-headroom.json"
    assert retry["pools_run"] == ["gamma"] and retry["tools"] == ["headroom"]
    assert retry["pools"]["gamma"]["detectors"]["headroom"]["outcome"] == "output"
    assert full_path.read_bytes() == full_bytes             # the full record is kept
    _s, only_tools = _run(env, cluster_path, snap, tools=["peer_group", "rule_pack"])
    assert only_tools.name == "summary-2026-11-17.tools-rule_pack+peer_group.json"
    _s, only_pools = _run(env, cluster_path, snap, pools=["beta", "alpha"])
    assert only_pools.name == "summary-2026-11-17.pools-alpha+beta.json"
    _s, all_named = _run(env, cluster_path, snap, pools=["alpha", "beta", "gamma"],
                         tools=list(fk.TOOLS))
    assert all_named == full_path                           # naming them all is a full run


@pytest.mark.parametrize("bad_id", ["a/rule_pack", "../../escaped", "_cluster", "..", ".",
                                    "a.b", "-x", "a b", "x" * 81])
def test_an_unsafe_pool_id_is_refused_before_anything_runs(env, bad_id):
    doc = json.loads(json.dumps(fk.SINGLE))
    doc["pools"].append({"id": bad_id, "namespace": "other-serving"})
    cluster_path = fk.write_cluster(env.ws / "cluster.yaml", doc)
    with pytest.raises(scope.ClusterConfigError, match="folder name"):
        scope.load_cluster(cluster_path)                    # core refuses it for every tool
    snap = fk.write_snapshot(env.ws / "snapshots" / "2026-11-17", cluster_id="solo",
                             moment=fk.MOMENT, bodies=fk.single_bodies())
    fk.write_plan(env.plan, cluster_id="solo", calls=env.calls, traffic_blocks={})
    with pytest.raises(detect.DetectError, match="folder name"):
        _run(env, cluster_path, snap, pools=["main"])
    assert fk.read_calls(env.calls) == []
    assert not (env.ws / "tool-state").exists() and not (env.ws / "runs").exists()
    assert not (env.tmp / "escaped").exists()


class _TokenGoneClient:
    """Like core's PromClient when the token file vanished after the client
    was made: every request raises ConfigError (core reads the file each time)."""

    def __init__(self, *, buildinfo_ok: bool):
        self.buildinfo_ok = buildinfo_ok
        self.closed = False

    def buildinfo(self):
        if not self.buildinfo_ok:
            raise ConfigError("token file not found: /made/up/token")
        return Reply(question=Question(tool="", label="_buildinfo", query=""),
                     captured_at=fk.MOMENT, ok=True, body={"data": {"version": "9"}})

    def ask(self, q):
        raise ConfigError("token file not found: /made/up/token")

    def close(self):
        self.closed = True


@pytest.mark.parametrize("buildinfo_ok", [False, True])
def test_a_token_lost_at_request_time_is_reported_not_a_crash(env, buildinfo_ok):
    cluster_path = fk.write_cluster(env.ws / "cluster.yaml", fk.SINGLE)
    fk.write_plan(env.plan, cluster_id="solo", calls=env.calls, traffic_blocks={})
    client = _TokenGoneClient(buildinfo_ok=buildinfo_ok)
    summary, path = detect.run_detect(workspace=env.ws, programs=env.programs, at=fk.MOMENT,
                                      client_factory=lambda c, rm: client)
    assert path.is_file() and client.closed
    block = summary["cluster_checks"]["traffic"]["pools"]["main"]
    assert block["status"] == "unknown" and block["pool_traffic"] is None
    text = json.dumps(summary["problems"])
    assert "token file not found" in text
    if not buildinfo_ok:
        assert summary["cluster_checks"]["prometheus"]["ok"] is False
        assert any(p["kind"] == "prometheus" for p in summary["problems"])
    assert summary["traffic_discovery"]["status"].startswith("not updated")
    assert len(fk.read_calls(env.calls)) == 3              # the detectors still ran


def test_live_detectors_ask_the_same_prometheus_as_the_runner(env, monkeypatch):
    """cluster.yaml names one server and PROM_URL another: the runner's
    checks and every detector use cluster.yaml's, with its token file, and
    the run says PROM_URL was not used."""
    doc = dict(fk.MULTI, prometheus={"url": "https://prom-a.example:9091",
                                     "token_file": "~/made-up-token"})
    cluster_path = fk.write_cluster(env.ws / "cluster.yaml", doc)
    cluster = scope.load_cluster(cluster_path)
    bodies = fk.multi_bodies()
    fk.write_plan(env.plan, cluster_id="acme", calls=env.calls,
                  traffic_blocks=fk.blocks_for(cluster, bodies))
    # A live run asks the pods form: the fake answers it with the same rows.
    queries = {traffic.TRAFFIC_QUERY: bodies["traffic"], traffic.EPP_POOL_QUERY: bodies["epp_pools"],
               traffic.POD_TRAFFIC_QUERY: bodies["traffic"],
               traffic.SERVERS_BY_LABEL_QUERY: bodies["servers_by_label"]}
    monkeypatch.setenv("PROM_URL", "https://prom-b.example:9091")
    monkeypatch.setenv("PROM_TOKEN", "made-up-env-token")
    used = []

    def factory(c, rm):
        used.append(detect.prometheus_settings(c)[0]["url"])
        return FixtureClient(queries)

    summary, _ = detect.run_detect(workspace=env.ws, programs=env.programs,
                                   client_factory=factory, at=fk.MOMENT)
    assert used == ["https://prom-a.example:9091"]
    calls = fk.read_calls(env.calls)
    assert calls and {c["prom_url"] for c in calls} == {"https://prom-a.example:9091"}
    assert {c["prom_token_file"] for c in calls} == {str(Path("~/made-up-token").expanduser())}
    assert not any(c["has_prom_token"] for c in calls)
    assert any(p["kind"] == "prometheus" and "PROM_URL" in p["message"]
               for p in summary["problems"])


def test_live_detectors_get_no_token_meant_for_the_other_server(env, monkeypatch):
    """cluster.yaml names one server and no token file; PROM_URL names
    another, with its token. That token is for the other server: no
    detector gets it, as the runner's own check does not send it."""
    doc = dict(fk.MULTI, prometheus={"url": "https://prom-a.example:9091"})
    cluster_path = fk.write_cluster(env.ws / "cluster.yaml", doc)
    cluster = scope.load_cluster(cluster_path)
    bodies = fk.multi_bodies()
    fk.write_plan(env.plan, cluster_id="acme", calls=env.calls,
                  traffic_blocks=fk.blocks_for(cluster, bodies))
    queries = {traffic.TRAFFIC_QUERY: bodies["traffic"], traffic.EPP_POOL_QUERY: bodies["epp_pools"],
               traffic.POD_TRAFFIC_QUERY: bodies["traffic"],
               traffic.SERVERS_BY_LABEL_QUERY: bodies["servers_by_label"]}
    monkeypatch.setenv("PROM_URL", "https://prom-b.example:9091")
    monkeypatch.setenv("PROM_TOKEN", "made-up-env-token")
    monkeypatch.setenv("PROM_TOKEN_FILE", "/made-up/prom-b-token")

    detect.run_detect(workspace=env.ws, programs=env.programs,
                      client_factory=lambda c, rm: FixtureClient(queries), at=fk.MOMENT)
    calls = fk.read_calls(env.calls)
    assert calls and {c["prom_url"] for c in calls} == {"https://prom-a.example:9091"}
    assert {c["prom_token_file"] for c in calls} == {None}
    assert not any(c["has_prom_token"] for c in calls)


def test_child_env_keeps_the_token_for_the_same_server():
    """PROM_URL names cluster.yaml's server, or is not set: the token in
    the environment is for that server, and is passed on as before."""
    c = scope.cluster_from_dict(dict(fk.MULTI, prometheus={"url": "https://h:1"}))
    for environ in ({"PROM_URL": "https://h:1/", "PROM_TOKEN": "t"}, {"PROM_TOKEN": "t"}):
        s, _notes = detect.prometheus_settings(c, environ)
        assert detect.child_env(s, environ)["PROM_TOKEN"] == "t"
    s, _notes = detect.prometheus_settings(c, {"PROM_TOKEN_FILE": "/made-up/f"})
    assert detect.child_env(s, {"PROM_TOKEN_FILE": "/made-up/f"})["PROM_TOKEN_FILE"] == "/made-up/f"


def test_prometheus_settings_fall_back_to_prom_url_only_without_a_url():
    c = scope.cluster_from_dict(fk.MULTI)
    s, notes = detect.prometheus_settings(c, {"PROM_URL": "http://127.0.0.1:9"})
    assert s["url"] == "http://127.0.0.1:9" and notes == []
    assert detect.child_env(s, {"PROM_URL": "x"})["PROM_URL"] == "http://127.0.0.1:9"
    same = scope.cluster_from_dict(dict(fk.MULTI, prometheus={"url": "https://h:1/"}))
    assert detect.prometheus_settings(same, {"PROM_URL": "https://h:1"})[1] == []

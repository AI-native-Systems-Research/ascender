"""Check the prediction after a real change (ascender/sim/prediction.py;
issue #209, phase 8).

Everything is made up and lives under tmp_path: a workspace with pool
`pool-a` serving `model-x` in namespace `ns-a`, saved days with their
config (a server Deployment with its vLLM args, its pods, the EPP's
Deployment and ConfigMap) and their goal checks, a finding whose `blis`
run wrote a made-up compare.json, and the change watch's day files, made
by the real change watch (ascender/changes/run.py) from those days. No
BLIS runs (the check needs none), and no process starts.
"""
from __future__ import annotations

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest
import yaml

from ascender import cli, report, tick
from ascender.cases import followup, stages, store
from ascender.changes import run as changes_run
from ascender.sim import prediction as P
from detectors.core import scope
from phase4_fakes import world  # noqa: F401  (fixture)

NS, CASE = "ns-a", "pool-a-20260101-x"
INV = "inv-1"
STUDY = "studies/s1"
D = {i: f"2026-01-{i:02d}" for i in range(1, 31)}

CLUSTER = {"cluster_id": "c1", "pools": [{"id": "pool-a", "namespace": NS}],
           "epps": [{"name": "pool-a-epp", "pool": "pool-a", "role": "active", "since": None}]}

ROUTER = """\
apiVersion: inference.networking.x-k8s.io/v1alpha1
kind: EndpointPickerConfig
plugins:
- type: queue-scorer
  name: made-up-queue
  parameters: {threshold: 4}
schedulingProfiles:
- name: default
  plugins:
  - pluginRef: made-up-queue
    weight: 1
flowControl:
  priorityBands:
  - priority: 0
    maxRequests: {max_requests}
"""

GOAL = {"id": "ttft-p95", "known": True, "unit": "ms", "better": "lower",
        "before": {"value": 200.0, "low": 190.0, "high": 210.0, "seeds": 5},
        "after": {"value": 160.0, "low": 150.0, "high": 170.0, "seeds": 5},
        "difference": {"value": -40.0, "low": -50.0, "high": -30.0, "seeds": 5},
        "difference_share": {"value": -0.2, "low": -0.25, "high": -0.15, "seeds": 5},
        "worse": None}
NOT_KNOWN = {"id": "hit-rate", "known": False, "why": "a counter ratio"}


def compare_doc(change=None, **more):
    doc = {"schema": "blis-compare/1", "case_id": CASE, "pool_id": "pool-a", "day": D[1],
           "blis": {"ref": "v0.26.0"},
           "change": change or {"kind": "vllm", "setting": "max_num_seqs",
                                "field": "max_num_seqs", "where": "engine",
                                "path": "max_num_seqs", "value": 128, "role": None,
                                "what": "max_num_seqs set to 128 in the engine block"},
           "goals": [GOAL, NOT_KNOWN], "side_effects": []}
    doc.update(more)
    return doc


def _server(seqs, replicas=2, extra=()):
    return {"metadata": {"name": "pool-a-vllm"},
            "spec": {"replicas": replicas, "template": {
                "metadata": {"labels": {"app": "pool-a"}},
                "spec": {"containers": [{"name": "vllm", "command": ["vllm", "serve"],
                                         "args": ["model-x", "--max-num-seqs", str(seqs),
                                                  *extra]}]}}}}


def _epp():
    return {"metadata": {"name": "pool-a-epp"},
            "spec": {"template": {"spec": {
                "containers": [{"name": "epp", "args": ["--config-file",
                                                        "/etc/epp/config.yaml"],
                                "volumeMounts": [{"name": "cfg", "mountPath": "/etc/epp"}]}],
                "volumes": [{"name": "cfg", "configMap": {"name": "epp-config"}}]}}}}


def _pod(name, seqs, phase="Running"):
    return {"metadata": {"name": name, "labels": {"app": "pool-a"}},
            "spec": {"containers": [{"name": "vllm", "command": ["vllm", "serve"],
                                     "args": ["model-x", "--max-num-seqs", str(seqs)]}]},
            "status": {"phase": phase}}


class Ws:
    def __init__(self, tmp: Path):
        self.ws = tmp / "ws"
        self.ws.mkdir()
        (self.ws / "cluster.yaml").write_text(yaml.safe_dump(CLUSTER))
        self.cluster = scope.load_cluster(self.ws / "cluster.yaml")

    def day(self, i, *, seqs=64, replicas=2, pods=None, max_requests=10, ttft=None,
            extra=(), config=True):
        """Day i: its config (when `config`) and its goal check (when `ttft`)."""
        day = D[i]
        snap = self.ws / "snapshots" / day
        snap.mkdir(parents=True, exist_ok=True)
        nc = []
        if config:
            f = snap / "cluster-config" / NS
            f.mkdir(parents=True, exist_ok=True)
            n = replicas if pods is None else pods
            (f / "deployments.json").write_text(json.dumps(
                {"items": [_server(seqs, replicas, extra), _epp()]}))
            (f / "configmaps.json").write_text(json.dumps({"items": [
                {"metadata": {"name": "epp-config"},
                 "data": {"config.yaml": ROUTER.replace("{max_requests}", str(max_requests))}}]}))
            (f / "pods.json").write_text(json.dumps({"items": [
                _pod(f"pool-a-vllm-5d9f-{k:05d}", seqs) for k in range(n)]
                + [_pod("pool-a-vllm-5d9f-xxxxx", seqs, phase="Pending")]}))
        else:
            nc.append({"pool": "_cluster", "what": "cluster-config", "why": "captured late"})
        (snap / "not_collected.json").write_text(json.dumps(nc))
        (snap / "snapshot.json").write_text(json.dumps({"schema": "snapshot/1",
                                                         "snap_id": day, "cluster_id": "c1"}))
        if ttft is not None:
            g = snap / "verdict" / "goals.json"
            g.parent.mkdir(parents=True, exist_ok=True)
            g.write_text(json.dumps({"snapshot_id": day, "pools": {"pool-a": {"goals": [
                {"id": "ttft-p95", "target": "< 300 ms", "value": ttft, "unit": "ms",
                 "result": "met" if ttft < 300 else "missed"}]}}}))

    def watch(self):
        """The real change watch over every saved day, in order."""
        days = changes_run.snapshot_days(self.ws)
        for d in days:
            changes_run.process_day(self.ws, d, cluster=self.cluster, days=days,
                                    at="2026-01-30T00:00:00Z")

    def case(self, doc=None, *, kept_at=f"{D[2]}T10:00:00Z", shipped=D[3]):
        """The finding, its finished `blis` run's compare.json, the prediction
        kept at its verdict, and the change shipped."""
        q = store.LocalWorkQueue(self.ws)
        c = store.new_case(case_id=CASE, cluster_id="c1", pool_id="pool-a", namespace=NS,
                           title="Made-up finding", cause_label="x-cause",
                           baseline={"snapshot_id": D[1], "note": "made up"},
                           goal={"goal_id": "ttft-p95", "priority": 1, "why": None},
                           opened_by="test", opened_from="signals")
        c["studies"] = [{"slug": "s1", "path": STUDY}]
        c["launches"] = [{"inv_id": "inv-0", "capability": "blis", "state": "failed",
                          "study": STUDY},
                         {"inv_id": INV, "capability": "blis", "state": "completed",
                          "study": STUDY}]
        c["predicted_gain"] = "ttft p95 about 20% lower"
        q.save(c)
        p = self.ws / STUDY / "sim" / INV / "compare.json"
        p.parent.mkdir(parents=True)
        p.write_text(json.dumps(doc or compare_doc()))
        pred = P.keep(self.ws, CASE, by="test agent", at=kept_at)
        if shipped:
            c = q.get(CASE)
            c["stage"] = "follow-up"
            c["action"] = {"route": "handoff", "shipped": {"day": shipped}}
            q.save(c)
        return pred

    def get(self):
        return store.LocalWorkQueue(self.ws).get(CASE)

    def events(self):
        return store.LocalWorkQueue(self.ws).events(CASE)

    def check(self, i):
        return P.check(self.ws, CASE, day=D[i], at=f"{D[i]}T12:00:00Z")


@pytest.fixture
def w(tmp_path):
    return Ws(tmp_path)


def _usual(w, *, landed=128, land_on=4, last=8, extra_on_land=()):
    """Days 1 to `last`: max_num_seqs 64 until `land_on`, then `landed`;
    ttft 200 ms before, 164 ms after."""
    for i in range(1, last + 1):
        on = i >= land_on
        w.day(i, seqs=landed if on else 64, ttft=164.0 if on else 200.0,
              extra=extra_on_land if on else ())
    w.watch()


# --------------------------------------------------------------------------- #
# The prediction, from compare.json
# --------------------------------------------------------------------------- #


def test_a_before_after_run_predicts_its_change_and_each_goal_it_could_read():
    pred = P.from_compare(compare_doc())
    assert pred["checkable"] is True and pred["why"] is None
    assert (pred["kind"], pred["setting"], pred["field"], pred["value"]) == (
        "vllm", "max_num_seqs", "max_num_seqs", 128)
    [g] = pred["goals"]
    assert g["id"] == "ttft-p95" and g["difference_share"]["low"] == -0.25
    assert P.WINDOW_NOTE in pred["notes"]


def test_a_sweep_predicts_the_value_it_picked():
    cand = {"id": "v2", "value": 256, "what": "max_num_seqs set to 256",
            "change": {"kind": "vllm", "setting": "max_num_seqs", "field": "max_num_seqs",
                       "value": 256, "role": None, "what": "max_num_seqs set to 256"},
            "goals": [GOAL]}
    other = dict(cand, id="v1", value=32, change=dict(cand["change"], value=32))
    doc = compare_doc(sweep={"setting": "max_num_seqs"}, candidates=[other, cand],
                      best={"id": "v2", "value": 256, "is_current": False, "goal_id": "ttft-p95",
                            "words": "made up"})
    pred = P.from_compare(doc)
    assert pred["checkable"] and pred["value"] == 256 and "best value" in pred["picked"]
    # the sweep keeps the current value: no change is predicted
    doc["best"] = {"id": "current", "value": 64, "is_current": True}
    pred = P.from_compare(doc)
    assert pred["checkable"] is False and "current" in pred["why"]
    doc["best"] = {"value": None, "why": "nothing finished"}
    assert "nothing finished" in P.from_compare(doc)["why"]


def test_load_xk_is_not_checkable_and_says_why():
    pred = P.from_compare(compare_doc(load={"setting": "load", "values": [1.2]}))
    assert pred["checkable"] is False and pred["why"] == P.LOAD_WHY
    case = {"prediction": pred, "status": "open", "stage": "follow-up",
            "action": {"shipped": {"day": D[3]}}}
    assert P.due(case) is False


def test_a_server_step_says_its_run_covered_the_busiest_window_only():
    pred = P.from_compare(compare_doc({"kind": "server-step", "setting": "one server more",
                                       "flag": "--num-instances", "step": 1, "value": 3,
                                       "from": 2, "role": None, "what": "one server more"}))
    assert pred["checkable"] and pred["from"] == 2 and P.STEP_NOTE in pred["notes"]


def test_no_goal_read_by_the_simulator_leaves_nothing_to_check():
    pred = P.from_compare(dict(compare_doc(), goals=[NOT_KNOWN]))
    assert pred["checkable"] is False and "no goal" in pred["why"]


def test_keep_takes_the_newest_finished_run_and_is_safe_twice(w):
    pred = w.case(shipped=None)
    assert pred["inv_id"] == INV and pred["compare"] == f"{STUDY}/sim/{INV}/compare.json"
    assert pred["kept_on"] == D[2] and pred["check"] is None
    c = w.get()
    assert c["prediction"]["value"] == 128
    [ev] = [e for e in w.events() if e["kind"] == P.KEPT_EVENT]
    assert ev["detail"]["checkable"] is True and ev["detail"]["setting"] == "max_num_seqs"
    assert P.keep(w.ws, CASE, by="test agent") == c["prediction"]
    assert len([e for e in w.events() if e["kind"] == P.KEPT_EVENT]) == 1


def test_keep_without_a_finished_blis_run_keeps_nothing(w):
    q = store.LocalWorkQueue(w.ws)
    c = store.new_case(case_id=CASE, cluster_id="c1", pool_id="pool-a", namespace=NS,
                       title="t", cause_label="x-cause", baseline={"snapshot_id": D[1]},
                       goal={"goal_id": None}, opened_by="test", opened_from="signals")
    c["launches"] = [{"inv_id": INV, "capability": "blis", "state": "completed",
                      "study": STUDY}]           # no compare.json in the study
    q.save(c)
    assert P.keep(w.ws, CASE, by="test agent") is None
    assert w.get().get("prediction") is None


# --------------------------------------------------------------------------- #
# The check
# --------------------------------------------------------------------------- #


def test_the_check_waits_for_the_change_then_three_days_then_compares(w):
    _usual(w, last=3)
    w.case()
    assert P.due(w.get())
    r = w.check(3)
    assert r["state"] == P.WAITING_CHANGE
    for i in range(4, 7):
        w.day(i, seqs=128, ttft=164.0)
    w.watch()
    r = w.check(6)
    assert r["state"] == P.WAITING_DAYS and "2 of 3 days" in r["why"]
    assert r["landed"]["day"] == D[4] and r["landed"]["compared_with"] == D[3]
    assert (r["landed"]["before"], r["landed"]["after"]) == (64, 128)
    assert not P.log_path(w.ws).exists()
    assert w.get()["measured_gain"]["production"] is None
    w.day(7, seqs=128, ttft=164.0)
    w.watch()
    r = w.check(7)
    assert r["state"] == P.COMPARED
    assert r["before_days"] == [D[1], D[2], D[3]] and r["after_days"] == [D[5], D[6], D[7]]
    assert r["left_out"] == [D[4]]
    [g] = r["goals"]
    assert g["measured"]["before"] == 200.0 and g["measured"]["after"] == 164.0
    assert g["measured"]["rel_change"] == pytest.approx(-0.18)
    assert g["agrees"] == "within the predicted range"
    assert r["confounders"] == []
    c = w.get()
    mg = c["measured_gain"]["production"]
    assert mg["source"] == P.SOURCE and mg["landed_on"] == D[4]
    assert mg["goals"][0]["predicted_share"] == -0.2
    assert c["prediction"]["check"]["state"] == P.COMPARED
    [line] = P.read_log(w.ws)
    assert line["outcome"] == P.COMPARED and line["predicted_value"] == 128
    assert line["landed_value"] == 128 and line["goals"][0]["measured_share"] == \
        pytest.approx(-0.18)
    [ev] = [e for e in w.events() if e["kind"] == P.CHECKED_EVENT]
    assert ev["source"] == "tick" and ev["detail"]["state"] == P.COMPARED
    # done: nothing more, also on a later day
    assert not P.due(w.get())
    assert w.check(8)["state"] == P.COMPARED
    assert len(P.read_log(w.ws)) == 1
    assert len([e for e in w.events() if e["kind"] == P.CHECKED_EVENT]) == 1
    # the report pairs the predicted gain with the measured one
    prod = report.build(w.ws)["metrics"]["production"]
    assert prod["status"] == "recorded" and prod["pairs"][0]["measured"]["source"] == P.SOURCE


def test_a_change_to_another_value_is_recorded_and_not_compared(w):
    _usual(w, landed=256)
    w.case()
    r = w.check(8)
    assert r["state"] == P.OTHER_VALUE and "not to the predicted 128" in r["why"]
    assert w.get()["measured_gain"]["production"] is None
    [line] = P.read_log(w.ws)
    assert line["outcome"] == P.OTHER_VALUE and line["landed_value"] == 256
    assert line["goals"] == []


def test_a_change_never_seen_ends_after_the_wait(w):
    for i in range(1, 5):
        w.day(i, ttft=200.0)
    w.watch()
    w.case()
    assert w.check(4)["state"] == P.WAITING_CHANGE
    late = 3 + P.WAIT_DAYS + 1
    w.day(late, ttft=200.0)
    w.watch()
    r = w.check(late)
    assert r["state"] == P.NOT_SEEN and f"{P.WAIT_DAYS} days" in r["why"]
    assert P.read_log(w.ws)[0]["outcome"] == P.NOT_SEEN


def test_a_change_before_the_verdict_is_not_the_change(w):
    _usual(w, land_on=2)                       # it was there before the prediction
    w.case(kept_at=f"{D[3]}T10:00:00Z")
    assert w.check(8)["state"] == P.WAITING_CHANGE


def test_other_changes_in_the_same_days_are_confounders(w):
    for i in range(1, 9):
        on = i >= 4
        w.day(i, seqs=128 if on else 64, ttft=164.0 if on else 200.0,
              extra=("--block-size", "32") if on else (),
              max_requests=20 if i >= 6 else 10)
    w.watch()
    w.case()
    r = w.check(8)
    assert r["state"] == P.COMPARED
    whats = {(c["day"], c["what"]) for c in r["confounders"]}
    assert (D[4], "the same edit also changed block_size") in whats
    assert any(d == D[6] and "configmaps epp-config" in t for d, t in whats)
    assert P.read_log(w.ws)[0]["confounders"] == r["confounders"]


def test_days_between_two_saved_configs_are_left_out(w):
    for i in range(1, 9):
        w.day(i, seqs=128 if i >= 5 else 64, ttft=164.0 if i >= 5 else 200.0,
              config=i not in (3, 4))
    w.watch()
    w.case()
    r = w.check(8)
    # day 5's config was compared with day 2's: days 3 and 4 can't be told
    assert r["landed"]["day"] == D[5] and r["landed"]["compared_with"] == D[2]
    assert r["before_days"] == [D[1], D[2]] and r["after_days"] == [D[6], D[7], D[8]]
    assert r["left_out"] == [D[3], D[4], D[5]]


def test_a_server_count_is_checked_through_the_pods(w):
    for i in range(1, 9):
        on = i >= 4
        w.day(i, replicas=3 if on else 2, ttft=140.0 if on else 200.0)
    w.watch()
    w.case(compare_doc({"kind": "server-step", "setting": "one server more",
                        "flag": "--num-instances", "step": 1, "value": 3, "from": 2,
                        "role": None, "what": "one server more: --num-instances 2 to 3"}))
    r = w.check(8)
    assert r["state"] == P.COMPARED
    assert (r["landed"]["before"], r["landed"]["after"]) == (2, 3)
    assert "running vLLM pods" in r["landed"]["read_from"]
    assert r["goals"][0]["agrees"] == "the same way, outside the range"


def test_a_router_setting_is_read_in_the_epp_config(w):
    for i in range(1, 9):
        on = i >= 4
        w.day(i, max_requests=40 if on else 10, ttft=230.0 if on else 200.0)
    w.watch()
    w.case(compare_doc({"kind": "router", "setting": "flowControl.priorityBands[0].maxRequests",
                        "path": "flowControl.priorityBands[0].maxRequests",
                        "file": "router.yaml", "value": 40, "role": None,
                        "what": "maxRequests set to 40"}))
    r = w.check(8)
    assert r["state"] == P.COMPARED and (r["landed"]["before"], r["landed"]["after"]) == (10, 40)
    assert r["goals"][0]["agrees"] == "the other way"


def test_router_paths_read_as_sim_check_places_them():
    cfg = yaml.safe_load(ROUTER.replace("{max_requests}", "7"))
    assert P.router_path_value(cfg, "flowControl.priorityBands[0].maxRequests") == (True, 7)
    assert P.router_path_value(cfg, "made-up-queue.threshold") == (True, 4)
    assert P.router_path_value(cfg, "queue-scorer.threshold") == (True, 4)
    assert P.router_path_value(cfg, "weight.made-up-queue") == (True, 1)
    assert P.router_path_value(cfg, "made-up-queue.missing") == (True, P.NOT_SET)
    assert P.router_path_value(cfg, "flowControl.priorityBands[3].maxRequests") == (
        True, P.NOT_SET)


def test_arg_values_as_vllm_reads_them():
    from ascender.sim import vllm_args as A
    p = A.parse(["vllm", "serve", "model-x", "--max-num-seqs=64", "--no-enable-prefix-caching",
                 "--compilation-config", '{"cudagraph_mode": "PIECEWISE"}',
                 "--block-size", "$(BLOCK)"])
    assert P.arg_value(p, "max_num_seqs") == (True, 64)
    assert P.arg_value(p, "enable_prefix_caching") == (True, False)
    assert P.arg_value(p, "compilation_config.cudagraph_mode") == (True, "PIECEWISE")
    assert P.arg_value(p, "compilation_config.level") == (True, P.NOT_SET)
    assert P.arg_value(p, "max_model_len") == (True, P.NOT_SET)
    assert P.arg_value(p, "block_size") == (False, None)
    assert P.same("8", 8) and P.same(True, "true") and not P.same(P.NOT_SET, 8)


def test_a_finding_done_as_shipped_is_still_checked(w):
    _usual(w)
    w.case()
    q = store.LocalWorkQueue(w.ws)
    c = q.get(CASE)
    store.mark_closed(c, {"as": "shipped", "reason": "made up", "who": "t", "source": "tick",
                          "at": f"{D[4]}T00:00:00Z"})
    q.save(c)
    assert P.due(w.get())
    assert w.check(8)["state"] == P.COMPARED
    c = q.get(CASE)
    store.mark_closed(c, {"as": "rejected", "reason": "made up", "who": "t", "source": "tick",
                          "at": f"{D[4]}T00:00:00Z"})
    c["prediction"]["check"] = None
    assert not P.due(c)


def test_the_follow_up_leaves_the_prediction_checks_record_in_place(w):
    _usual(w, last=10)
    w.case()
    assert w.check(8)["state"] == P.COMPARED
    q = store.LocalWorkQueue(w.ws)
    c = q.get(CASE)
    c["due"] = [{"kind": "follow-up", "on": D[10], "why": "made up", "noted": False}]
    q.save(c)
    res = followup.check(w.ws, CASE, day=D[10], at=f"{D[10]}T12:00:00Z")
    c = q.get(CASE)
    assert c["measured_gain"]["production"]["source"] == P.SOURCE
    assert c["follow_up"]["measured"]["shipped"] == D[3]
    ev = [e for e in w.events() if e["kind"] == "follow-up"][0]
    assert ev["detail"]["measured"] is None         # no gain_check: its own measure
    assert res["state"] in ("asked", "closed")


def test_the_tick_checks_each_due_prediction_and_says_when_it_moves(w):
    _usual(w)
    w.case()
    res, out = {"problems": []}, []
    tick._prediction_checks(w.ws, D[8], res, f"{D[8]}T12:00:00Z", out.append)
    assert res["problems"] == []
    assert res["prediction_checks"] == [{"case_id": CASE, "state": P.COMPARED}]
    assert out and out[0].startswith(f"  prediction {CASE}: compared:")
    out.clear()
    res = {"problems": []}
    tick._prediction_checks(w.ws, D[8], res, f"{D[8]}T12:00:00Z", out.append)
    assert out == [] and "prediction_checks" not in res        # done: not due


def test_a_reopen_sets_the_prediction_aside_with_its_round():
    assert "prediction" in stages.ROUND_FIELDS


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def _cli(*args):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        rc = cli.main(list(args))
    return rc, out.getvalue(), err.getvalue()


def test_the_command_shows_the_prediction_and_runs_the_check_by_hand(w):
    _usual(w)
    w.case()
    rc, out, _ = _cli("sim", "prediction", "--case", CASE, "--workspace", str(w.ws))
    assert rc == 0 and "max_num_seqs set to 128" in out and "-20.0%" in out
    assert "not checked yet" in out
    rc, out, _ = _cli("sim", "prediction", "--case", CASE, "--day", D[8], "--workspace",
                      str(w.ws))
    assert rc == 0 and "compared:" in out and "within the predicted range" in out
    ev = [e for e in w.events() if e["kind"] == P.CHECKED_EVENT][0]
    assert ev["source"] == "agent" and ev["who"] == "ascender sim prediction"
    rc, out, _ = _cli("sim", "prediction", "--case", CASE, "--workspace", str(w.ws), "--json")
    assert rc == 0 and json.loads(out)["prediction"]["check"]["state"] == P.COMPARED
    rc, _, err = _cli("sim", "prediction", "--case", CASE, "--day", "soon", "--workspace",
                      str(w.ws))
    assert rc == 2 and "not a day" in err


def test_the_command_says_when_no_prediction_was_kept(w):
    q = store.LocalWorkQueue(w.ws)
    q.save(store.new_case(case_id=CASE, cluster_id="c1", pool_id="pool-a", namespace=NS,
                          title="t", cause_label="x-cause", baseline={"snapshot_id": D[1]},
                          goal={"goal_id": None}, opened_by="test", opened_from="signals"))
    rc, _, err = _cli("sim", "prediction", "--case", CASE, "--workspace", str(w.ws))
    assert rc == 2 and "kept no prediction" in err


# --------------------------------------------------------------------------- #
# At the verdict
# --------------------------------------------------------------------------- #


ANSWER = {"answer": "A higher max_num_seqs lowers TTFT p95 in the twin.",
          "deliverable": "reading", "repro": "read compare.json",
          "claims": ["ttft-p95 falls by 20% in the twin"]}


def test_the_verdict_keeps_the_prediction_of_the_findings_blis_run(world):  # noqa: F811
    from ascender.cases import apply as apply_mod
    w = world
    cid = w.case_id
    assert stages.open_case(w.ws, cid, by="test agent", tools=w.tools())["state"] == "opened"
    w.write_plan(cid)
    res = stages.record_plan(w.ws, cid, by="test agent", tools=w.tools())
    w.answer(res["item_id"], item=res["item_id"], choice="go",
             code=w.item(res["item_id"])["short_code"], who="Avery")
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)["left"] == []
    d = w.study(cid) / "draft"
    d.mkdir()
    (d / "answer.json").write_text(json.dumps(dict(ANSWER, case=cid), indent=1))
    res = stages.draft_ready(w.ws, cid, by="t", tools=w.tools())
    w.answer(res["item_id"], item=res["item_id"], choice="go",
             code=w.item(res["item_id"])["short_code"], who="Avery")
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)["left"] == []
    q = store.LocalWorkQueue(w.ws)
    c = q.get(cid)
    study = c["studies"][0]["path"]
    c["launches"] = [{"inv_id": INV, "capability": "blis", "state": "completed",
                      "study": study}]
    q.save(c)
    p = w.ws / study / "sim" / INV / "compare.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps(dict(compare_doc(), case_id=cid, pool_id=c["pool_id"])))
    out = stages.verdict(w.ws, cid, level="deployment-config", reason="raise max_num_seqs",
                         by="t", conditions={"commit": w.commit}, workaround=False,
                         tools=w.tools())
    assert out["prediction"]["checkable"] is True and out["prediction"]["value"] == 128
    c = q.get(cid)
    assert c["prediction"]["inv_id"] == INV and c["prediction"]["kept_by"] == "t"
    assert P.KEPT_EVENT in [e["kind"] for e in q.events(cid)]


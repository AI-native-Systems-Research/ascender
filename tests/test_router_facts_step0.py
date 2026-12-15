"""Router facts, Step 0, build tasks 5 to 8: the day's form, the frozen
carry, the dry runs' --traffic-result, and provisional pool-days.

Every name, day and number here is made up (pool-a, router-a, ip-a, ns1);
no test reads real data or a real workspace. Test names follow the Step 0
design: G1 (the gate and the pin), G2 (a legacy day reads as before), G3
(dry-run texts are the snapshot run's), G4 (the copies of the check agree),
G5 (the carry is frozen), G7 (a 7-day window covers the old ReplicaSet),
G12 (discover and costdraft read either text) and P5's signals.

The made-up cluster:

- pool-a in ns1 has a server label and no InferencePool in cluster.yaml.
  Its router has no app label: it is told by its pods (a Deployment).
- pool-b in ns2 names InferencePool ip-b; its router router-b carries the
  app label, so it reads as before.

Days: D0 recorded the old traffic question (legacy). D1 recorded the one
per router pod: router-a serves ip-a with m-1, placed by rule b. On D2
router-a is gone and router-a2 serves ip-a2 under another name (m-9): rule
d, so pool-a runs on router-a2 provisionally.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
from datetime import date
from pathlib import Path

import pytest
import yaml

import made_up_cluster as mu
import phase3_fakes as fk
from ascender import detect, signals
from ascender.bootstrap import files as boot_files
from ascender.recorder import daily, lists, rawdata, record, traffic_carry
from ascender.recorder.model import Question, Reply, to_json
from ascender.rules import costdraft, discover
from ascender.snapshot import manifest as snap_manifest
from detectors.core import replies, scope, timing, traffic
from detectors.core.tests import helpers
from detectors.core.tests.test_scope_pods import repeats_namespace

REAL = lists.DEFAULT_DETECTORS
D0, D1, D2 = "2026-11-15", "2026-11-16", "2026-11-17"
RS_OLD, RS_NEW = "6fd477d685", "7c9d5b8f4c"

CLUSTER = {
    "cluster_id": "c1",
    "prometheus": {"url": "http://127.0.0.1:9", "token_file": "/nonexistent/token"},
    "pools": [
        {"id": "pool-a", "namespace": "ns1", "model": "m-1", "expected_servers": 4,
         "server_label": {"name": "llm_d_ai_guide", "value": "guide-a"}},
        {"id": "pool-b", "namespace": "ns2", "model": "m-2", "expected_servers": 2,
         "inference_pool": "ip-b"},
    ],
    "epps": [{"name": "router-b", "pool": "pool-b", "role": "active"}],
}

#: (namespace, Deployment, ReplicaSet hash, pod suffixes, app label, InferencePool,
#:  served name, requests that day, ready servers)
ROUTERS_D1 = [("ns1", "router-a", RS_OLD, ("4njlx", "x2k9q"), None, "ip-a", "m-1", 1000.0, 4),
              ("ns2", "router-b", RS_OLD, ("m7wpz",), "router-b", "ip-b", "m-2", 300.0, 2)]
ROUTERS_D2 = [("ns1", "router-a2", RS_NEW, ("t5vhr", "m7wpz"), None, "ip-a2", "m-9", 800.0, 4),
              ("ns2", "router-b", RS_OLD, ("m7wpz",), "router-b", "ip-b", "m-2", 300.0, 2)]


def _vector(rows, moment):
    epoch = timing.RunMoment.of(moment).epoch
    return {"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": dict(m), "value": [epoch, str(v)]} for m, v in rows]}}


def write_ws(ws: Path) -> Path:
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "cluster.yaml").write_text(yaml.safe_dump(CLUSTER, sort_keys=False), encoding="utf-8")
    helpers.write_test_facts(ws)
    return ws


def day_bodies(routers, moment, form):
    """The shared questions' replies for one day, by key."""
    per_pod, ready, std_dev, per_app = [], [], [], {}
    for ns, dep, rs, sfx, app, ip, model, req, n in routers:
        pods = [f"{dep}-{rs}-{s}" for s in sfx]
        for p in pods:
            lab = {"namespace": ns, "pod": p, traffic.MODEL_LABEL: model}
            ready_row = {"__name__": "llm_d_epp_ready_endpoints", "namespace": ns, "pod": p,
                         "name": ip}
            if app:
                lab[traffic.EPP_LABEL] = app
                ready_row[traffic.EPP_LABEL] = app
            per_pod.append((lab, req / len(pods)))
            ready.append((ready_row, n))
        if app:
            std_dev.append(({"namespace": ns, traffic.EPP_LABEL: app, "name": ip}, 1))
        per_app[(ns, app or "")] = per_app.get((ns, app or ""), 0.0) + req
    legacy = [({"namespace": ns, **({traffic.EPP_LABEL: a} if a else {})}, v)
              for (ns, a), v in per_app.items()]
    return {"traffic": _vector(per_pod if form == "pods" else legacy, moment),
            "epp_pools": _vector(std_dev, moment),
            "epp_pools_fallback": _vector(ready, moment),
            "servers_by_label": _vector([({"namespace": "ns1", "llm_d_ai_guide": "guide-a"}, 4),
                                         ({"namespace": "ns2"}, 2)], moment)}


def write_day(ws: Path, day: str, routers, form: str = "pods") -> Path:
    """snapshots/<day>/ with the shared questions' replies in one form, a
    manifest and a snapshot record (their moment)."""
    moment = timing.moment_for_day(day)
    bodies = day_bodies(routers, moment, form)
    keys = {**{label: key for key, label in traffic.QUESTION_LABELS.items()},
            traffic.POD_TRAFFIC_LABEL: "traffic"}
    snap = ws / "snapshots" / day
    (snap / "replies").mkdir(parents=True, exist_ok=True)
    lines = [replies.Reply(question=replies.Question(tool="extra", label="_buildinfo", query=""),
                           captured_at=moment, ok=True, http_status=200,
                           body={"status": "success", "data": {"version": "made-up"}})]
    for q in traffic.traffic_questions(moment, form):
        lines.append(replies.Reply(question=q, captured_at=moment, ok=True, http_status=200,
                                   body=bodies[keys[q.label]]))
    replies.write_replies(snap / "replies" / "replies.jsonl", lines)
    for name in ("manifest.json", "snapshot.json"):
        (snap / name).write_text(json.dumps({"cluster_id": "c1", "moment": moment,
                                             "snap_id": day}), encoding="utf-8")
    return snap


def three_days(ws: Path) -> Path:
    """D0 legacy, D1 and D2 pods, each pods day's carry written as the
    recorder writes it (oldest first). Returns D2's folder."""
    write_ws(ws)
    write_day(ws, D0, ROUTERS_D1, "legacy")
    write_day(ws, D1, ROUTERS_D1)
    assert traffic_carry.write_carry(ws, D1) is not None
    snap = write_day(ws, D2, ROUTERS_D2)
    assert traffic_carry.write_carry(ws, D2) is not None
    return snap


@pytest.fixture
def no_prom(monkeypatch):
    for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROM_TOKEN_FILE", "/nonexistent/token")


@pytest.fixture(scope="module")
def pods_run(tmp_path_factory):
    """The runner and the three real detectors on D2, once."""
    mp = pytest.MonkeyPatch()
    try:
        for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH"):
            mp.delenv(name, raising=False)
        mp.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
        ws = tmp_path_factory.mktemp("pods") / "ws"
        snap = three_days(ws)
        summary, _path = detect.run_detect(workspace=ws, snapshot=snap)
        return {"ws": ws, "snap": snap, "summary": summary}
    finally:
        mp.undo()


# --------------------------------------------------------------------------- #
# G1: the gate and the pin
# --------------------------------------------------------------------------- #

LEGACY_TEXT = dict(record.EXTRA_QUERIES)[record.LEGACY_TRAFFIC_LABEL]


def _recording(ws: Path, **keys) -> None:
    (ws / "recording.yaml").write_text(yaml.safe_dump({"start": "2026-11-10", **keys}),
                                       encoding="utf-8")


def _texts(day, ws):
    return [q.query for q in record.extra_questions(day, ws)]


def test_the_recorders_pods_text_is_the_cores():
    assert record.EXTRA_QUERIES_POD == (traffic.POD_TRAFFIC_LABEL, traffic.POD_TRAFFIC_QUERY)
    assert LEGACY_TEXT == traffic.TRAFFIC_QUERY


def test_g1_with_no_gate_every_day_asks_the_old_text(tmp_path):
    ws = write_ws(tmp_path / "ws")
    _recording(ws)
    assert record.pod_traffic_from(ws) is None
    assert LEGACY_TEXT in _texts(D2, ws) and traffic.POD_TRAFFIC_QUERY not in _texts(D2, ws)
    assert record.traffic_form(D2, ws) == "legacy" == record.traffic_form(D2, None)


def test_g1_from_the_gate_on_the_pods_text_takes_the_old_ones_place(tmp_path):
    ws = write_ws(tmp_path / "ws")
    _recording(ws, pod_traffic_from=D1)
    assert record.pod_traffic_from(ws) == date.fromisoformat(D1)
    old, new = _texts(D0, ws), _texts(D1, ws)
    assert LEGACY_TEXT in old and traffic.POD_TRAFFIC_QUERY not in old
    i = old.index(LEGACY_TEXT)
    assert new[i] == traffic.POD_TRAFFIC_QUERY and LEGACY_TEXT not in new
    assert [q.label for q in record.extra_questions(D1, ws)][i] == traffic.POD_TRAFFIC_LABEL
    assert new[:i] + new[i + 1:] == old[:i] + old[i + 1:]
    first = [q.query for q in record.traffic_questions_first(D1, ws)]
    assert first == [t for _k, t in traffic.tool_questions("pods")]
    assert [q.query for q in record.traffic_questions_first(D0, ws)] == \
        [t for _k, t in traffic.TOOL_QUESTIONS]


def _one_ns_ws(ws: Path) -> Path:
    """A workspace with one namespace (ns1), as tests/recorder/test_daily.py
    has: the made-up series count below covers its one export."""
    ws.mkdir(parents=True, exist_ok=True)
    one = {**CLUSTER, "pools": CLUSTER["pools"][:1], "epps": []}
    (ws / "cluster.yaml").write_text(yaml.safe_dump(one, sort_keys=False), encoding="utf-8")
    helpers.write_test_facts(ws)
    return ws


def _complete_day(ws: Path, day: str) -> Path:
    """A day whose questions all have an ok reply and whose export has
    nothing left (as tests/recorder/test_daily.py builds one)."""
    folder = ws / "snapshots" / day
    (folder / "replies").mkdir(parents=True, exist_ok=True)
    q = Question(tool="rule_pack", label="x", kind="instant", time=f"{day}T23:59:59Z",
                 query='max(vllm:num_requests_running{namespace="ns1"})')
    (folder / "questions.jsonl").write_text(to_json(q) + "\n")
    lines = [to_json(Reply(question=x, captured_at="t", ok=True, http_status=200, body={}))
             for x in record.day_questions(day, ws)]
    (folder / "replies" / "replies.jsonl").write_text("\n".join(lines) + "\n")
    (folder / "manifest.json").write_text("{}")
    (folder / "series-count.json").write_text(json.dumps(
        {"ok": True, "body": {"data": {"result": []}}}))
    return folder


def test_g1_a_complete_day_never_becomes_due_even_with_the_gate_set_too_early(tmp_path):
    ws = _one_ns_ws(tmp_path / "ws")
    _recording(ws)
    _complete_day(ws, D1)                                  # recorded with the old text
    assert daily.day_complete(ws, date.fromisoformat(D1))
    _recording(ws, pod_traffic_from=D0)                    # set before the stored day
    assert record.traffic_form(D1, ws) == "legacy"         # the pin
    replies_path = ws / "snapshots" / D1 / "replies" / "replies.jsonl"
    assert record.pending(record.day_questions(D1, ws), replies_path) == []
    assert daily.day_complete(ws, date.fromisoformat(D1))
    # A day not recorded yet asks the pods text.
    assert record.traffic_form(D2, ws) == "pods"


def test_g1_a_day_that_asked_the_pods_text_keeps_it_if_the_gate_moves_later(tmp_path):
    ws = _one_ns_ws(tmp_path / "ws")
    _recording(ws, pod_traffic_from=D1)
    _complete_day(ws, D1)                                  # recorded with the pods text
    _recording(ws, pod_traffic_from=D2)
    assert record.traffic_form(D1, ws) == "pods"
    assert daily.day_complete(ws, date.fromisoformat(D1))


@pytest.mark.parametrize("keys", [{}, {"pod_traffic_from": ""}])
def test_g1_a_day_that_asked_the_pods_text_keeps_it_if_the_key_is_taken_out(tmp_path, keys):
    ws = _one_ns_ws(tmp_path / "ws")
    _recording(ws, pod_traffic_from=D1)
    _complete_day(ws, D1)                                  # recorded with the pods text
    _recording(ws, **keys)                                 # the key is taken out
    assert record.pod_traffic_from(ws) is None
    assert record.traffic_form(D1, ws) == "pods"
    replies_path = ws / "snapshots" / D1 / "replies" / "replies.jsonl"
    assert record.pending(record.day_questions(D1, ws), replies_path) == []
    assert daily.day_complete(ws, date.fromisoformat(D1))
    assert date.fromisoformat(D1) not in daily.days_due(ws, today=date.fromisoformat(D2))
    # A day not recorded yet asks the old text again.
    assert record.traffic_form(D2, ws) == "legacy"


class _OkClient:
    """Answers every question ok with an empty vector. No network."""

    def __init__(self):
        self.asked = []

    def ask(self, q):
        self.asked.append(q)
        return Reply(question=q, captured_at="2026-11-20T01:00:00Z", ok=True, http_status=200,
                     body={"status": "success", "data": {"resultType": "vector", "result": []}})

    def close(self):
        pass


#: A made-up verdict of record's traffic check for the legacy day 2026-11-17.
LEGACY_VERDICT = {"cluster_checks": {"traffic": {
    "discovery": {"schema": traffic.DISCOVERY_SCHEMA, "active_epps": {"pool-a": ["router-a"]},
                  "inference_pools": {"ns1/ip-a": "pool-a"}, "epp_pools": {},
                  "pool_share": {"pool-a": 1.0}},
    "cluster": {"epps": []}, "pools": {}}}}


@pytest.mark.parametrize("verdict", [True, False])
def test_g1_g5_the_daily_run_asks_the_pods_text_and_writes_the_carry_before_the_list(
        tmp_path, monkeypatch, verdict):
    ws = _one_ns_ws(tmp_path / "ws")
    (ws / "snapshots").mkdir()
    _recording(ws, pod_traffic_from="2026-11-18")
    (ws / "recording.yaml").write_text("start: 2026-11-17\npod_traffic_from: 2026-11-18\n")
    _complete_day(ws, "2026-11-17")                        # an old, complete legacy day
    if verdict:
        (ws / "snapshots" / "2026-11-17" / "verdict").mkdir()
        (ws / "snapshots" / "2026-11-17" / "verdict" / "summary.json").write_text(
            json.dumps(LEGACY_VERDICT))
    before = (ws / "snapshots" / "2026-11-17" / "replies" / "replies.jsonl").read_bytes()
    real = daily.days_due
    monkeypatch.setattr(daily, "days_due", lambda w, today=None: real(w, today=date(2026, 11, 19)))
    client = _OkClient()
    monkeypatch.setattr(record, "client_from_workspace", lambda w: client)
    seen = []
    real_write = lists.write_snapshot

    def write(d, w, det, questions=None):
        seen.append((d.isoformat(), (w / "snapshots" / d.isoformat() / traffic.CARRY_FILE)
                     .is_file()))
        return real_write(d, w, det, questions)
    monkeypatch.setattr(lists, "write_snapshot", write)
    monkeypatch.setattr(rawdata, "export_days", lambda *a, **k: 0)
    monkeypatch.setattr(rawdata, "preview_export", lambda *a, **k: 0)
    monkeypatch.setattr(record, "probe_retention", lambda w, **k: None)
    said: list[str] = []
    daily.run_daily(ws, pause_s=0, out=said.append)
    # The carry was there for the list when the legacy day has its verdict;
    # else it waits for that verdict (the runner writes it).
    assert seen == [("2026-11-18", verdict)]
    assert any("traffic carry waits" in line for line in said) is (not verdict)
    first = [q.query for q in client.asked[:3]]
    assert first == [t for _k, t in traffic.tool_questions("pods")]
    assert not any(q.query == LEGACY_TEXT for q in client.asked)
    # The old day was not asked again, and its files are untouched.
    assert not any((q.time or "").startswith("2026-11-17") for q in client.asked)
    assert (ws / "snapshots" / "2026-11-17" / "replies" / "replies.jsonl").read_bytes() == before
    assert not (ws / "snapshots" / "2026-11-17" / traffic.CARRY_FILE).exists()
    man = json.loads((ws / "snapshots" / "2026-11-18" / "manifest.json").read_text())
    if not verdict:
        assert traffic.CARRY_FILE not in man["files"]
        assert not (ws / "snapshots" / "2026-11-18" / traffic.CARRY_FILE).exists()
        return
    # The carry was written before the manifest, so the manifest holds it.
    assert traffic.CARRY_FILE in man["files"]
    carry = json.loads((ws / "snapshots" / "2026-11-18" / traffic.CARRY_FILE).read_text())
    assert carry["from_day"] == "2026-11-17" and carry["from_form"] == "legacy"
    # Seeded from the verdict of record's discovery.
    assert carry["inference_pools"] == {"ns1/ip-a": {"pool": "pool-a", "rule": "seed",
                                                     "placed_on": "2026-11-17"}}
    assert carry["main_routers"] == {"pool-a": ["router-a"]}


# --------------------------------------------------------------------------- #
# Bootstrap: the new key
# --------------------------------------------------------------------------- #

def test_a_new_workspace_starts_the_pods_text_on_its_start_day():
    assert "pod_traffic_from" in boot_files.RECORDING_KEYS
    text = boot_files.render_recording("2026-03-01", "2026-03-15")
    assert "pod_traffic_from: 2026-03-01\n" in text


def test_a_pod_traffic_from_that_is_not_a_date_does_not_load():
    with pytest.raises(boot_files.FilesError):
        boot_files.check_loads({"recording.yaml": "start: 2026-03-01\npod_traffic_from: soon\n"})


def test_the_status_check_names_a_bad_pod_traffic_from(tmp_path):
    from ascender.bootstrap import status
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "recording.yaml").write_text("start: 2026-03-01\npod_traffic_from: soon\n")
    (ws / "repos.yaml").write_text("repos: []\n")
    (ws / "collect.yaml").write_text("env_values: []\n")
    check = status.check_files(status.Context(workspace=ws, environ={}))
    assert not check.done and "pod_traffic_from" in check.why


# --------------------------------------------------------------------------- #
# G5: the carry is frozen
# --------------------------------------------------------------------------- #

def test_g5_the_carry_is_written_once_and_a_late_day_does_not_change_it(tmp_path):
    ws = write_ws(tmp_path / "ws")
    write_day(ws, D0, ROUTERS_D1, "legacy")
    write_day(ws, D2, ROUTERS_D2)
    assert traffic_carry.write_carry(ws, D0) is None        # a legacy day has none
    path = traffic_carry.write_carry(ws, D2)
    frozen = path.read_bytes()
    carry = json.loads(frozen)
    # The seed path: D1 is not recorded yet, so D2's history is D0's.
    assert carry["from_day"] == D0 and carry["from_form"] == "legacy"
    assert carry["seed"] == {"from": "the last legacy day's discovery", "day": D0}
    assert carry["inference_pools"] == {"ns2/ip-b": {"pool": "pool-b", "rule": "seed",
                                                     "placed_on": D0}}
    # D1 is recorded late.
    write_day(ws, D1, ROUTERS_D1)
    assert traffic_carry.write_carry(ws, D1) is not None
    assert traffic_carry.write_carry(ws, D2) is None        # never rewritten
    assert path.read_bytes() == frozen
    assert traffic_carry.build_carry(ws, D2)["from_day"] == D1   # it would differ now
    # Every reader uses the file, so D2 still reads as it did.
    result = lists.day_traffic(date.fromisoformat(D2), ws, scope.load_cluster(ws / "cluster.yaml"))
    assert result["form"] == "pods" and not result["pools"]["pool-a"]["provisional"]


def _earlier_verdict_left(ws: Path) -> None:
    """The saved discovery an earlier legacy day's verdict left: it placed
    ip-a in pool-a (made up)."""
    rm = timing.fixed_moment(at=timing.moment_for_day("2026-11-14"))
    detect.save_discovery(ws / "tool-state", cluster_id="c1", rm=rm, run_kind="snapshot",
                          snapshot_id="2026-11-14", result={"discovery": {
                              "schema": traffic.DISCOVERY_SCHEMA, "active_epps": {},
                              "inference_pools": {"ns1/ip-a": "pool-a"}, "epp_pools": {},
                              "pool_share": {}}})


def _traffic_verdict(ws: Path, day: str) -> None:
    """The traffic part of a day's verdict run: the check with the saved
    discovery it is given, its summary, and the discovery it saves."""
    snap = ws / "snapshots" / day
    rm = timing.fixed_moment(at=timing.moment_for_day(day))
    _path, prev, _notes = detect.choose_previous(ws / "tool-state", rm)
    checks = detect.cluster_checks(scope.load_cluster(ws / "cluster.yaml"), rm=rm,
                                   snapshot=snap, previous=prev)
    (snap / "verdict").mkdir(parents=True, exist_ok=True)
    (snap / "verdict" / "summary.json").write_text(json.dumps({"cluster_checks": checks}))
    detect.save_discovery(ws / "tool-state", cluster_id="c1", rm=rm, run_kind="snapshot",
                          snapshot_id=day, result=checks["traffic"])


def test_g5_a_catch_up_seeds_the_first_pods_day_as_a_tick_apart_does(tmp_path):
    # One tick apart: D0 is recorded and gets its verdict; then D1.
    apart = write_ws(tmp_path / "apart")
    _earlier_verdict_left(apart)
    write_day(apart, D0, ROUTERS_D1, "legacy")
    _traffic_verdict(apart, D0)
    write_day(apart, D1, ROUTERS_D1)
    assert traffic_carry.write_carry(apart, D1, wait_for_verdict=True) is not None
    want = traffic.day_carry(apart / "snapshots" / D1)
    # The seed holds the placement D0's verdict made from the saved discovery.
    assert want["inference_pools"]["ns1/ip-a"] == {"pool": "pool-a", "rule": "seed",
                                                   "placed_on": D0}
    # One catch-up: D0 and D1 are recorded before D0's verdict.
    catch = write_ws(tmp_path / "catch")
    _earlier_verdict_left(catch)
    write_day(catch, D0, ROUTERS_D1, "legacy")
    write_day(catch, D1, ROUTERS_D1)
    assert traffic_carry.seed_waits(catch, D1) is not None
    assert traffic_carry.write_carry(catch, D1, wait_for_verdict=True) is None   # it waits
    assert traffic_carry.build_carry(catch, D1) == want      # what the list uses meanwhile
    write_day(catch, D2, ROUTERS_D2)                        # a later day waits too
    assert traffic_carry.write_carry(catch, D2, wait_for_verdict=True) is None
    _traffic_verdict(catch, D0)
    assert traffic_carry.seed_waits(catch, D1) is None
    assert traffic_carry.write_carry(catch, D1) is not None  # the runner writes it
    assert traffic.day_carry(catch / "snapshots" / D1) == want
    assert traffic_carry.seed_waits(catch, D2) is None


def test_g5_a_day_with_no_earlier_day_gets_an_empty_carry(tmp_path):
    ws = write_ws(tmp_path / "ws")
    write_day(ws, D1, ROUTERS_D1)
    carry = json.loads(traffic_carry.write_carry(ws, D1).read_text())
    assert carry == traffic.empty_carry(D1)


def test_g5_the_carry_from_a_pods_day_is_built_from_its_stored_replies(tmp_path):
    ws = tmp_path / "ws"
    three_days(ws)
    carry = traffic.day_carry(ws / "snapshots" / D2)
    assert carry["from_day"] == D1 and carry["from_form"] == "pods" and carry["seed"] is None
    assert carry["inference_pools"]["ns1/ip-a"] == {"pool": "pool-a", "rule": "b",
                                                    "placed_on": D1}
    assert carry["served_models"]["pool-a"] == {"models": ["m-1"], "day": D1}
    assert carry["serving_ips"]["ns1/ip-a"] == {"pool": "pool-a", "traffic": 1000.0}


# --------------------------------------------------------------------------- #
# G2: a legacy day reads exactly as before
# --------------------------------------------------------------------------- #

def test_g2_a_legacy_day_is_checked_in_the_legacy_form_with_nothing_new(tmp_path, no_prom):
    ws = write_ws(tmp_path / "ws")
    snap = write_day(ws, D0, ROUTERS_D1, "legacy")
    cluster = scope.load_cluster(ws / "cluster.yaml")
    summary, _ = detect.run_detect(workspace=ws, snapshot=snap)
    checks = summary["cluster_checks"]
    # The same check, on the same replies, as before Step 0.
    moment = timing.moment_for_day(D0)
    client = replies.SnapshotClient.from_snapshot(snap, default_at=moment)
    ask = {k: client.ask(replies.Question(tool="extra", label=traffic.QUESTION_LABELS[k],
                                          query=t, time=moment))
           for k, t in traffic.TOOL_QUESTIONS}
    assert checks["traffic"] == traffic.check_traffic(
        cluster, ask["traffic"], [ask["epp_pools"], ask["epp_pools_fallback"]])
    assert set(checks["questions"]) == set(traffic.QUESTION_LABELS.values())
    assert "traffic_carry" not in checks and not (snap / traffic.CARRY_FILE).exists()
    for pid, entry in summary["pools"].items():
        assert "traffic_form" not in entry and "traffic_provisional" not in entry
        for tool, rec in entry["detectors"].items():
            assert rec["matches_cluster_check"] is True, (pid, tool)
            doc = json.loads(Path(rec["output"]).read_text())
            assert traffic.POD_TRAFFIC_QUERY not in mu.not_recorded(doc), (pid, tool)
            assert "form" not in rec["traffic"]
    assert not [c for c in summary["changes"] if c["kind"] == "router_placement"]
    # The saved discovery is the legacy one, as before.
    saved = json.loads((ws / "tool-state" / "_cluster" / "traffic-discovery.json").read_text())
    assert saved["discovery"] == checks["traffic"]["discovery"]
    # The dry-run lists follow the legacy day as before: no --traffic-result.
    with lists.cluster_for_day(date.fromisoformat(D0), ws, REAL) as (_path, info):
        assert "traffic_result" not in info


# --------------------------------------------------------------------------- #
# G4: the copies of the check agree
# --------------------------------------------------------------------------- #

def test_g4_the_runner_the_three_detectors_the_manifest_and_the_lists_agree(pods_run):
    ws, snap, summary = pods_run["ws"], pods_run["snap"], pods_run["summary"]
    blocks = summary["cluster_checks"]["traffic"]["pools"]
    a = blocks["pool-a"]
    assert a["form"] == "pods" and a["provisional"] is True and a["epps"] == ["router-a2"]
    assert blocks["pool-b"]["provisional"] is False and blocks["pool-b"]["epps"] == ["router-b"]
    assert summary["problems"] == []
    # The three detectors, one per pool each: the same block, byte for byte.
    for pid, entry in summary["pools"].items():
        for tool, rec in entry["detectors"].items():
            assert rec["outcome"] == detect.OUTCOME_OUTPUT, (pid, tool, rec["note"])
            assert rec["matches_cluster_check"] is True, (pid, tool)
            assert rec["traffic"] == blocks[pid], (pid, tool)
    # The manifest's variables and the dry-run lists' copy.
    cluster = scope.load_cluster(ws / "cluster.yaml")
    variables = snap_manifest.pool_variables(cluster, snap, timing.moment_for_day(D2))
    listed = lists.day_traffic(date.fromisoformat(D2), ws, cluster)
    for pid, block in blocks.items():
        v = variables[pid]
        assert v["traffic_status"] == block["status"] and v["epps"] == block["epps"]
        assert bool(v.get("provisional")) == block["provisional"]
        lb = listed["pools"][pid]
        assert (lb["status"], lb["epps"], lb["provisional"]) == \
            (block["status"], block["epps"], block["provisional"])
    assert listed == summary["cluster_checks"]["traffic"]


def test_g4_the_summary_says_the_form_and_the_provisional_pool(pods_run):
    s = pods_run["summary"]
    assert s["pools"]["pool-a"]["traffic_form"] == "pods"
    assert s["pools"]["pool-a"]["traffic_provisional"] is True
    assert s["pools"]["pool-b"]["traffic_form"] == "pods"
    assert "traffic_provisional" not in s["pools"]["pool-b"]
    placement = [c for c in s["changes"] if c["kind"] == "router_placement"]
    assert {c["pool_id"] for c in placement} == {"pool-a"}
    assert "provisionally" in placement[0]["message"]
    [new] = [c for c in s["changes"] if c["kind"] == "possible_new_pool"]
    assert "ip-a2" in new["message"] and "provisionally" in new["message"]


def test_g4_the_saved_discovery_is_a_carry_for_the_next_live_run(pods_run):
    saved = json.loads((pods_run["ws"] / "tool-state" / "_cluster" / "traffic-discovery.json")
                       .read_text())
    carry = saved["discovery"]
    assert carry["schema"] == traffic.CARRY_SCHEMA and carry["from_day"] == D2
    # A provisional placement is never carried.
    assert "ns1/ip-a2" not in carry["inference_pools"]
    assert carry["serving_ips"]["ns1/ip-a2"]["provisional_for"] == ["pool-a"]
    # A legacy day given it as the previous run reads it in its own shape.
    assert traffic.carry_from_previous(saved) == carry


def test_g4_a_detector_that_disagrees_on_provisional_is_reported():
    rec: dict = {}
    head = {"traffic": {"pool_id": "pool-a", "status": "adapted", "epps": ["router-a2"],
                        "epp_rules_stopped": False, "provisional": False}}
    block = {"status": "adapted", "epps": ["router-a2"], "provisional": True}
    problems = detect._read_traffic(rec, [head], cid="c1", pool_id="pool-a", tool="rule_pack",
                                    cluster_block=block)
    assert rec["matches_cluster_check"] is False
    assert [p["kind"] for p in problems] == ["traffic_disagrees"]
    assert "provisional" in problems[0]["message"]


# --------------------------------------------------------------------------- #
# G3: the dry runs ask the snapshot run's texts, in all three tools
# --------------------------------------------------------------------------- #

def _asked(ws: Path, snap: Path, scratch: Path, mode: str,
           traffic_previous: Path | None = None) -> dict:
    """Each real tool once per pool from `snapshot`, with the runner's
    arguments (tests/made_up_cluster.py's wrapper): every question asked
    ("all"), or the ones the snapshot did not hold, answered made up.
    `traffic_previous`: the saved discovery the runner passes, if any."""
    tests = Path(__file__).resolve().parent
    env = {k: v for k, v in os.environ.items() if k not in ("PROM_TOKEN", "PYTHONPATH")}
    env.update({"PROM_URL": "http://127.0.0.1:9", "PROM_TOKEN_FILE": "/nonexistent/token",
                "PYTHONDONTWRITEBYTECODE": "1"})
    out = {}
    for pid in ("pool-a", "pool-b"):
        for tool, entry in detect.default_programs().items():
            base = scratch / mode / pid / tool
            (base / "state").mkdir(parents=True, exist_ok=True)
            log = base / "asked.json"
            args = detect.tool_args(cluster_path=ws / "cluster.yaml", pool_id=pid,
                                    state=base / "state", out=base / "out",
                                    moment=timing.moment_for_day(D2), run_kind="snapshot",
                                    snapshot=snap, traffic_previous=traffic_previous)
            subprocess.run([sys.executable, "-I", "-B", "-c", mu._DISCOVER, str(log), mode,
                            str(tests), str(tests.parent), str(entry), "run", *args],
                           cwd=str(base), env=env, capture_output=True, text=True, timeout=600,
                           check=False)
            out[(tool, pid)] = json.loads(log.read_text(encoding="utf-8"))
    return out


def _answer_all(snap: Path, texts) -> None:
    path = snap / "replies" / "replies.jsonl"
    have = replies.read_replies(path)
    known = {r.question.query for r in have}
    moment = timing.moment_for_day(D2)
    new = [replies.Reply(question=replies.Question(tool="x", label="x", query=t, time=moment),
                         captured_at=moment, ok=True, http_status=200, body=mu.answer(t))
           for t in dict.fromkeys(texts) if t not in known]
    replies.write_replies(path, have + new)


POD_SELECTOR = ('namespace="ns1", pod=~"router-a2-[bcdfghjklmnpqrstvwxz2456789]{6,10}-'
                '[bcdfghjklmnpqrstvwxz2456789]{5}"')
APP_SELECTOR = 'app_kubernetes_io_name="router-b"'


def test_g3_on_a_pods_day_the_dry_runs_ask_the_snapshot_runs_texts(tmp_path, no_prom):
    ws = tmp_path / "ws"
    snap = three_days(ws)
    built = lists._build(date.fromisoformat(D2), REAL, ws)
    assert built.traffic == {"pool-a": "ok: router-a2 (provisional)",
                             "pool-b": "ok: router-b"}
    assert built.unlisted == {}
    dry: dict = {}
    for q in built.questions:
        dry.setdefault((q.tool, q.pool), set()).add(lists.normalize(q.query))
    # The shared traffic questions are the recorder's, never a tool's.
    every = {t for texts in dry.values() for t in texts}
    assert not every & {lists.normalize(t) for t in traffic.all_traffic_texts()}
    # The snapshot answers every question, so each tool goes as far as a real run.
    _answer_all(snap, [q.query for q in built.questions])
    _answer_all(snap, [q for qs in _asked(ws, snap, tmp_path / "asked", "missing").values()
                       for q in qs])
    asked = _asked(ws, snap, tmp_path / "asked", "all")
    for (tool, pid), texts in asked.items():
        selector = POD_SELECTOR if pid == "pool-a" else APP_SELECTOR
        scoped = {lists.normalize(t) for t in texts if selector in t}
        assert scoped, (tool, pid)
        # Every router question the snapshot run asks is in the day's list,
        # with the same text.
        assert scoped <= dry[(tool, pid)], (tool, pid, sorted(scoped - dry[(tool, pid)])[:3])
        # Each selector block names the namespace once: in
        # {$NAMESPACE_SELECTOR, $EPP_SELECTOR} the pods form's own
        # namespace is not repeated (question texts are reply keys).
        assert not [t for t in texts if repeats_namespace(t)], tool
        assert not [t for t in dry[(tool, pid)] if repeats_namespace(t)], tool
        # pool-a's router questions name its routers by their pods' pattern,
        # never by cluster.yaml (which names no router for it).
        if pid == "pool-a":
            assert not [t for t in texts if "router-a-" in t or "app_kubernetes_io_name" in t
                        and "ns1" in t], tool


def _downgrade_rules() -> dict:
    from detectors.rule_pack import run_rules
    out = {}
    for f in sorted((REAL / "rule_pack" / "rules").glob("*.y*ml")):
        for raw in yaml.safe_load(f.read_text(encoding="utf-8")) or []:
            if isinstance(raw, dict) and raw.get("severity_if_saturated_below") == "downgrade":
                out[raw["id"]] = raw.get("saturation_query") or run_rules.DEFAULT_SATURATION_QUERY
    assert out
    return out


@pytest.mark.parametrize("declare_router", [False, True])
def test_g3_on_a_pods_day_the_lists_downgrade_questions_are_the_rule_packs(
        tmp_path, no_prom, declare_router):
    """The downgrade saturation question (asked only when an imbalance rule
    warns, so the dry run does not print it) is filled from the day's
    traffic block, as the rule pack's snapshot run fills it, at any
    lookback. With router-a2 also declared for pool-a in cluster.yaml, the
    list never asks cluster.yaml's app-label text instead."""
    from detectors.rule_pack import run_rules
    ws = tmp_path / "ws"
    three_days(ws)
    if declare_router:
        doc = yaml.safe_load((ws / "cluster.yaml").read_text(encoding="utf-8"))
        doc["epps"].append({"name": "router-a2", "pool": "pool-a", "role": "active"})
        (ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    rules = _downgrade_rules()
    with lists.cluster_for_day(date.fromisoformat(D2), ws, REAL) as (path, info):
        blocks = info["traffic_blocks"]
        assert blocks["pool-a"]["form"] == "pods"
        cluster = scope.load_cluster(path)
        for lookback in ("6h", "1d"):
            raws = lists._rule_pack_downgrade(REAL, {rid: lookback for rid in rules}, path,
                                              traffic=blocks)
            for pid in ("pool-a", "pool-b"):
                sc = scope.pool_scope(cluster, pid, traffic=blocks[pid])
                want = {f"{rid}/downgrade_saturation": lists.normalize(run_rules.substitute_lookback(
                            run_rules.render_names(t, sc), lookback)) for rid, t in rules.items()}
                got = {r.label: r.query for r in raws if r.pool == pid}
                assert got == want, (pid, lookback)
                selector = POD_SELECTOR if pid == "pool-a" else APP_SELECTOR
                assert all(selector in q and not repeats_namespace(q) for q in got.values())
    # The day's list itself: pool-a's downgrade text is the pods one, and no
    # question of pool-a names router-a2 by an app label.
    built = lists._build(date.fromisoformat(D2), REAL, ws)
    pool_a = [lists.normalize(q.query) for q in built.questions if q.pool == "pool-a"]
    assert not [q for q in pool_a if 'app_kubernetes_io_name="router-a2"' in q]
    with lists.cluster_for_day(date.fromisoformat(D2), ws, REAL) as (path, info):
        sc = scope.pool_scope(scope.load_cluster(path), "pool-a",
                              traffic=info["traffic_blocks"]["pool-a"])
    pods_text = lists.normalize(run_rules.substitute_lookback(
        run_rules.render_names(run_rules.DEFAULT_SATURATION_QUERY, sc), "1d"))
    assert pods_text in pool_a


def test_g3_a_stopped_pool_is_left_out_of_the_traffic_result(tmp_path):
    ws = write_ws(tmp_path / "ws")
    # pool-a's router carries nothing: its EPP rules stop.
    quiet = [("ns1", "router-a", RS_OLD, ("4njlx",), None, "ip-a", "m-1", 0.0, 4),
             ROUTERS_D1[1]]
    write_day(ws, D1, quiet)
    traffic_carry.write_carry(ws, D1)
    with lists.cluster_for_day(date.fromisoformat(D1), ws, REAL) as (path, info):
        assert path == ws / "cluster.yaml"
        given = json.loads(Path(info["traffic_result"]).read_text())
        assert set(given["pools"]) == {"pool-b"} and given["form"] == "pods"
        assert info["traffic"]["pool-a"].startswith("unknown: EPP rules stopped")
    assert not Path(info["traffic_result"]).exists()       # gone with the `with`


@pytest.mark.parametrize("tool", ["rule_pack", "peer_group", "headroom"])
def test_g3_traffic_result_is_for_a_dry_run_only(tmp_path, tool, no_prom, capsys):
    ws = tmp_path / "ws"
    three_days(ws)
    result = tmp_path / "result.json"
    result.write_text(json.dumps(lists.day_traffic(
        date.fromisoformat(D2), ws, scope.load_cluster(ws / "cluster.yaml"))))
    common = ["--cluster", str(ws / "cluster.yaml"), "--pool", "pool-a",
              "--traffic-result", str(result)]
    if tool == "rule_pack":
        from detectors.rule_pack import run_rules
        code = run_rules.main(["run", "--no-state", "--at", timing.moment_for_day(D2),
                               "--from-snapshot", str(ws / "snapshots" / D2), *common])
    elif tool == "peer_group":
        from detectors.peer_group import peer_group
        code = peer_group.main(["run", "--state", str(tmp_path / "pg"), "--from-snapshot",
                                str(ws / "snapshots" / D2), *common])
    else:
        from detectors.headroom import headroom
        code = headroom.main(["--state", str(tmp_path / "hr"), "run", "--from-snapshot",
                              str(ws / "snapshots" / D2), *common])
    assert code != 0
    assert "--traffic-result is for a dry run only" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# G7: a 7-day window covers the old ReplicaSet
# --------------------------------------------------------------------------- #

def test_g7_the_pods_selector_covers_every_replicaset_of_the_deployment():
    ws_cluster = scope.cluster_from_dict(CLUSTER)
    moment = timing.moment_for_day(D2)
    # Today only the new ReplicaSet's pods ran; last week the old one's.
    today = [("ns1", "router-a", RS_NEW, ("t5vhr", "m7wpz"), None, "ip-a", "m-1", 900.0, 4),
             ROUTERS_D1[1]]
    b = day_bodies(today, moment, "pods")
    carry = traffic.carry_of(traffic.check_traffic(
        ws_cluster, day_bodies(ROUTERS_D1, moment, "pods")["traffic"],
        [day_bodies(ROUTERS_D1, moment, "pods")["epp_pools"],
         day_bodies(ROUTERS_D1, moment, "pods")["epp_pools_fallback"]], form="pods",
        carry=traffic.empty_carry(D1)), traffic.empty_carry(D1), D2, from_day=D1)
    result = traffic.check_traffic(ws_cluster, b["traffic"], [b["epp_pools"],
                                   b["epp_pools_fallback"]], form="pods", carry=carry)
    block = result["pools"]["pool-a"]
    assert block["epps"] == ["router-a"] and not block["epp_rules_stopped"]
    ps = scope.pool_scope(ws_cluster, "pool-a", lookback="7d", traffic=block)
    sel = ps.values["EPP_SELECTOR"]
    assert RS_NEW not in sel and "t5vhr" not in sel          # a pattern, not the day's pods
    pattern = re.search(r'pod=~"([^"]+)"', sel).group(1)
    for pod in (f"router-a-{RS_OLD}-4njlx", f"router-a-{RS_OLD}-x2k9q", f"router-a-{RS_NEW}-t5vhr"):
        assert re.fullmatch(pattern, pod), pod
    for pod in (f"router-a2-{RS_NEW}-t5vhr", f"router-ab-{RS_OLD}-4njlx", "router-a-0"):
        assert not re.fullmatch(pattern, pod), pod


# --------------------------------------------------------------------------- #
# G12: discover and costdraft read either text
# --------------------------------------------------------------------------- #

def test_g12_discover_reads_the_old_or_the_pods_traffic_text(tmp_path):
    ws = write_ws(tmp_path / "ws")
    write_day(ws, D0, ROUTERS_D1, "legacy")
    write_day(ws, D1, ROUTERS_D1)
    cluster = scope.load_cluster(ws / "cluster.yaml")
    census = {}
    for day in (D0, D1):
        label, reply = discover.traffic_reply(ws / "snapshots" / day)
        assert label == (traffic.QUESTION_LABELS["traffic"] if day == D0
                         else traffic.POD_TRAFFIC_LABEL)
        assert traffic.read_rows(reply)[1] == "ok"
        census[day] = discover.pool_census(ws, cluster, day)
        assert census[day]["problems"] == [], day
    # The same requests per router, from either text. The pods text also
    # names router-a, which has no app label (issue #26): the legacy one
    # cannot, so it reads as the namespace's unnamed row.
    epps = {day: {(p["namespace"], e["name"]): e["requests"]
                  for p in census[day]["pools"] for e in p["epps"]} for day in (D0, D1)}
    assert epps[D0] == {("ns1", None): 1000.0, ("ns2", "router-b"): 300.0}
    assert epps[D1] == {("ns1", "router-a"): 1000.0, ("ns2", "router-b"): 300.0}
    b0, b1 = ({p["inference_pool"]: p for p in census[d]["pools"]} for d in (D0, D1))
    assert b0["ip-b"] == b1["ip-b"]
    assert (b0["ip-a"]["active_epp"], b1["ip-a"]["active_epp"]) == (None, "router-a")
    assert {k: v for k, v in b0["ip-a"].items() if k not in ("epps", "active_epp")} == \
        {k: v for k, v in b1["ip-a"].items() if k not in ("epps", "active_epp")}


def test_g12_costdraft_reads_the_old_or_the_pods_traffic_text(tmp_path):
    drafts = {}
    for day, form in ((D0, "legacy"), (D1, "pods")):
        ws = write_ws(tmp_path / form / "ws")
        write_day(ws, day, ROUTERS_D1, form)
        res = costdraft.draft(ws, "pool-b", day=day)
        drafts[form] = res
        doc = yaml.safe_load(Path(res["path"]).read_text())
        assert doc["traffic"]["requests_per_second"] == round(300.0 / 86400, 3), form
        label = (traffic.QUESTION_LABELS["traffic"] if form == "legacy"
                 else traffic.POD_TRAFFIC_LABEL)
        assert doc["traffic"]["provenance"].startswith(f"requests_per_second: {label} ")
        assert any(label in x for x in res["inferred"])


# --------------------------------------------------------------------------- #
# P5: a provisional pool-day opens no case
# --------------------------------------------------------------------------- #

def test_p5_every_signal_of_a_provisional_pool_day_is_watch_only(tmp_path):
    ws = fk.write_workspace(tmp_path / "ws")
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "crit")],
                                          "elm": [("kv-utilization-cv", "crit")]},
                 peer={"oak": fk.peer_doc([fk.peer_finding("oak-decode-1")])},
                 headroom={"oak": fk.headroom_doc(hl002=4.0)})
    path = ws / "snapshots" / "2026-11-14" / "verdict" / "summary.json"
    summary = json.loads(path.read_text())
    summary["pools"]["oak"].update(traffic_form="pods", traffic_provisional=True)
    path.write_text(json.dumps(summary))
    doc = signals.build(ws, "2026-11-14")
    oak = [s for s in doc["signals"] if s["pool_id"] == "oak"]
    elm = [s for s in doc["signals"] if s["pool_id"] == "elm"]
    assert len(oak) >= 3 and elm
    assert all(s["watch_only"] and s["watch_why"] == signals.PROVISIONAL_WHY for s in oak)
    assert not [s for s in oak if signals.opens_case(s)]
    assert [s["what"] for s in elm if signals.opens_case(s)] == ["kv-utilization-cv"]
    assert doc["pools"]["oak"]["traffic_provisional"] is True
    assert "traffic_provisional" not in doc["pools"]["elm"]


def test_p5_the_runners_provisional_pool_day_reaches_the_signals(pods_run, tmp_path):
    """The runner's own summary: pool-a ran provisionally on D2."""
    ws = pods_run["ws"]
    copy = tmp_path / "ws"
    shutil.copytree(ws, copy)
    verdict = copy / "snapshots" / D2 / "verdict"
    verdict.mkdir(parents=True, exist_ok=True)
    (verdict / "summary.json").write_text(json.dumps(pods_run["summary"]))
    # A made-up crit rule verdict for each pool, so pool-a has signals.
    for pid in ("pool-a", "pool-b"):
        out = signals.verdict_inputs(copy, D2, pid)["rule_pack"]
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(fk.rule_pack_doc(pid, [("kv-utilization-cv", "crit")])))
    doc = signals.build(copy, D2)
    assert doc["pools"]["pool-a"]["traffic_provisional"] is True
    a = [s for s in doc["signals"] if s["pool_id"] == "pool-a"]
    b = [s for s in doc["signals"] if s["pool_id"] == "pool-b"]
    assert a and b
    assert all(s["watch_only"] and s["watch_why"] == signals.PROVISIONAL_WHY for s in a)
    assert not [s for s in a if signals.opens_case(s)]
    assert [s["what"] for s in b if signals.opens_case(s)] == ["kv-utilization-cv"]


# --------------------------------------------------------------------------- #
# P5 and P9: a provisional pool-day raises one item
# --------------------------------------------------------------------------- #

def _things(tmp_path: Path, result: dict) -> list[str]:
    from ascender.changes import pools as change_pools
    folder = tmp_path / "day"
    (folder / "verdict").mkdir(parents=True)
    (folder / "verdict" / "summary.json").write_text(
        json.dumps({"cluster_checks": {"traffic": result}}))
    return sorted(change_pools.pool_facts(folder)["things"])


def test_p5_the_runners_provisional_day_raises_one_item(pods_run, tmp_path):
    summary = pods_run["summary"]
    assert _things(tmp_path, summary["cluster_checks"]["traffic"]) == \
        ["possible-new-pool:ns1/ip-a2"]
    assert not [c for c in summary["changes"] if c["kind"] == "epp_change"]


def test_p9_two_candidate_pools_raise_one_item(tmp_path):
    two = scope.cluster_from_dict({"cluster_id": "c1", "pools": [
        {"id": "pool-a", "namespace": "ns1", "model": "m-1", "expected_servers": 4,
         "inference_pool": "ip-a"},
        {"id": "pool-b", "namespace": "ns1", "model": "m-1", "expected_servers": 4,
         "inference_pool": "ip-b"}]})

    def check(routers, carry):
        b = day_bodies(routers, timing.moment_for_day(D1), "pods")
        return traffic.check_traffic(two, b["traffic"], [b["epp_pools"], b["epp_pools_fallback"]],
                                     form="pods", carry=carry)

    first = check([("ns1", "router-a", RS_OLD, ("4njlx",), None, "ip-a", "m-1", 500.0, 4),
                   ("ns1", "router-b", RS_OLD, ("x2k9q",), None, "ip-b", "m-1", 500.0, 4)],
                  None)
    carry = traffic.carry_of(first, None, D2, from_day=D1)
    r = check([("ns1", "router-x", RS_NEW, ("t5vhr",), None, "ip-x", "m-1", 1000.0, 4)], carry)
    assert r["pools"]["pool-a"]["provisional"] and r["pools"]["pool-b"]["provisional"]
    assert _things(tmp_path, r) == ["possible-new-pool:ns1/ip-x"]
    servers = traffic.infer_servers(two, traffic_result=r)
    kinds = [c["kind"] for c in detect.changes_from_checks(two, {"traffic": r,
                                                                  "servers": servers})]
    assert "epp_change" not in kinds and "router_placement" in kinds


# --------------------------------------------------------------------------- #
# A carry file that cannot be used: every reader goes on without it
# --------------------------------------------------------------------------- #

BAD_CARRIES = ['{"schema": "something-else/9"}', "{not json at all"]


def _d1_verdict_left(ws: Path) -> Path:
    """The saved discovery D1's verdict run leaves (the runner saves a pods
    day's facts in the carry's shape). Returns tool-state/."""
    rm = timing.fixed_moment(at=timing.moment_for_day(D1))
    result = traffic_carry.day_result(ws, D1, scope.load_cluster(ws / "cluster.yaml"))
    saved = traffic.carry_of(result, traffic.day_carry(ws / "snapshots" / D1), None, from_day=D1)
    detect.save_discovery(ws / "tool-state", cluster_id="c1", rm=rm, run_kind="snapshot",
                          snapshot_id=D1, result={"discovery": saved})
    return ws / "tool-state"


@pytest.mark.parametrize("bad", BAD_CARRIES)
def test_a_bad_carry_file_is_not_used_by_the_list_as_the_tools_do(tmp_path, no_prom, bad):
    ws = tmp_path / "ws"
    snap = three_days(ws)
    state = _d1_verdict_left(ws)
    (snap / traffic.CARRY_FILE).write_text(bad, encoding="utf-8")
    day = date.fromisoformat(D2)
    built = lists._build(day, REAL, ws)          # the build does not fail
    note = built.traffic.pop(lists.CLUSTER)
    assert note.startswith("the day's traffic carry is not used: ") and \
        traffic.CARRY_FILE in note
    assert built.traffic == {"pool-a": "ok: router-a2 (provisional)", "pool-b": "ok: router-b"}
    assert built.questions
    # The runner's check with the same file and the previous it is given:
    # the same words, and the same check as the list's.
    cluster = scope.load_cluster(ws / "cluster.yaml")
    rm = timing.fixed_moment(at=timing.moment_for_day(D2))
    prev_path, prev_doc, _notes = detect.choose_previous(state, rm)
    assert prev_doc is not None
    checks = detect.cluster_checks(cluster, rm=rm, snapshot=snap, previous=prev_doc)
    assert checks["traffic_carry"] == note
    listed = lists.day_traffic(day, ws, cluster)
    assert listed == checks["traffic"]
    # It follows that previous: with none, the check would differ.
    assert listed != detect.cluster_checks(cluster, rm=rm, snapshot=snap,
                                           previous=None)["traffic"]
    # The rule pack does not use the file either.
    from detectors.rule_pack import run_rules
    assert run_rules.snapshot_carry(snap) is None
    if bad != BAD_CARRIES[0]:
        return                       # the texts once is enough
    # G3: the dry runs ask the snapshot run's texts (the runner passes the
    # tools the same previous).
    dry: dict = {}
    for q in built.questions:
        dry.setdefault((q.tool, q.pool), set()).add(lists.normalize(q.query))
    _answer_all(snap, [q.query for q in built.questions])
    _answer_all(snap, [q for qs in _asked(ws, snap, tmp_path / "asked", "missing",
                                          prev_path).values() for q in qs])
    asked = _asked(ws, snap, tmp_path / "asked", "all", prev_path)
    for (tool, pid), texts in asked.items():
        selector = POD_SELECTOR if pid == "pool-a" else APP_SELECTOR
        scoped = {lists.normalize(t) for t in texts if selector in t}
        assert scoped, (tool, pid)
        assert scoped <= dry[(tool, pid)], (tool, pid, sorted(scoped - dry[(tool, pid)])[:3])


def test_replay_inputs_goes_on_without_a_bad_carry_file(tmp_path):
    ws = tmp_path / "ws"
    snap = three_days(ws)
    folder = tmp_path / "scratch"
    folder.mkdir()
    # A good file gives what it gave before.
    good = traffic.day_carry(snap)
    form, path, note = traffic_carry.replay_inputs(ws, D2, folder)
    assert (form, note) == ("pods", None)
    assert json.loads(path.read_text()) == {"discovery": good}
    path.unlink()
    for bad in BAD_CARRIES:
        (snap / traffic.CARRY_FILE).write_text(bad, encoding="utf-8")
        # A pods day keeps its form; no carry is passed, so the replay runs
        # with no history; the note says so.
        form, path, note = traffic_carry.replay_inputs(ws, D2, folder)
        assert (form, path) == ("pods", None)
        assert note.startswith("the day's traffic carry is not used: ")
        assert note.endswith("; the replay runs with no history")
        assert list(folder.iterdir()) == []
    # A legacy day reads as before, and another pods day is untouched.
    assert traffic_carry.replay_inputs(ws, D0, folder) == ("legacy", None, None)
    form, path, note = traffic_carry.replay_inputs(ws, D1, folder)
    assert (form, note) == ("pods", None) and path is not None


def test_a_bad_carry_file_does_not_stop_the_next_days_carry(tmp_path):
    ws = tmp_path / "ws"
    three_days(ws)
    (ws / "snapshots" / D1 / traffic.CARRY_FILE).write_text(BAD_CARRIES[0], encoding="utf-8")
    (ws / "snapshots" / D2 / traffic.CARRY_FILE).unlink()
    # D1 is checked as its verdict run checked it (no carry, no previous
    # here), and nothing older is kept from it.
    d1 = traffic_carry.day_result(ws, D1, scope.load_cluster(ws / "cluster.yaml"))
    assert d1["form"] == "pods"
    path = traffic_carry.write_carry(ws, D2)
    assert json.loads(path.read_text()) == traffic.carry_of(d1, None, D2, from_day=D1)


def test_the_replays_say_a_carry_that_was_not_used():
    from ascender import busy_rules
    from ascender.rules import promlocal
    note = "the day's traffic carry is not used: made-up reason; the replay runs with no history"
    res = {"result": "judged", "rules_run": [], "windows": [], "check": {"words": "alike"},
           "traffic_carry": note}
    assert f"pool-a   {note}" in busy_rules.lines("pool-a", res)
    cs = {"asked": 0, "same": 0, "worst_rel_diff": 0.0, "differ": []}
    local = {"prometheus": "made-up", "loaded_days": [D2], "metrics": [],
             "check_summary": {"exact": cs, "approximate": cs, "rel_tol": 0.01},
             "metrics_with_no_raw_data": [], "checks": [],
             "by_day": [{"day": D2, "ran": True, "partial_7d": None, "raw_data_missing_for": [],
                         "rules": {}, "traffic_carry": note}]}
    assert any(note in line for line in promlocal.lines(local))

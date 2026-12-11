"""The floor and the toolbox (ascender/survey.py; the cheap-loop plan,
phase 2).

Made-up workspaces only, built on tier_fakes.py and stall_fakes.py: pool
`oak` in namespace `oak-serving`, servers `oak-decode-N` and
`oak-prefill-N`, two saved days before the first flag and two flagged
days. No real data, names or numbers; nothing reads the cluster.

The main story (the plan's "Done when"): a few servers slow down with no
change. The floor says so, with each fact cited, before any plan: when it
started (06:00 on the first flagged day), which servers (two of the four
reply servers, on one node), and that nothing changed. Each toolbox check
runs alone and writes a file the answer validator accepts. The floor and
the checks also run on pools of other shapes: one server, no
prefill/decode split, no router.
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

import pytest

import stall_fakes as sf
import tier_fakes as tf
from ascender import cli, ledger, moving_on as M, report, survey, unattended
from ascender.cases import holds, store
from ascender.investigation import validate_answer as va
from ascender.snapshot import manifest

POOL, NS, EPP = tf.POOL, tf.NS, tf.EPP
BEFORE = ["2026-11-10", "2026-11-11"]
FLAGGED = ["2026-11-12", "2026-11-13"]
DAYS = BEFORE + FLAGGED
CASE = "oak-20261112-slow-replies"
GOAL = "itl-p90"
ITL = "vllm_inter_token_latency_seconds"
EDGES = (0.05, 0.1, 0.2, 0.5)
#: Requests per 30 s step at or under each edge: most fast, or most slow.
FAST = {0.05: 8.0, 0.1: 10.0, 0.2: 10.0, 0.5: 10.0}
SLOW = {0.05: 1.0, 0.1: 3.0, 0.2: 9.0, 0.5: 10.0}
SLOW_FROM = 6 * 3600          # seconds after midnight on the first flagged day
ROLE = "llm_d_ai_role"

#: Pool shapes: (pod, role or None, node).
SPLIT = [("oak-decode-0", "decode", "node-a"), ("oak-decode-1", "decode", "node-a"),
         ("oak-decode-2", "decode", "node-b"), ("oak-decode-3", "decode", "node-b"),
         ("oak-prefill-0", "prefill", "node-c")]
ONE = [("oak-decode-0", "decode", "node-a")]
NO_SPLIT = [("oak-srv-0", None, "node-a"), ("oak-srv-1", None, "node-a"),
            ("oak-srv-2", None, "node-b")]


# --------------------------------------------------------------------------- #
# The made-up workspace
# --------------------------------------------------------------------------- #


def _labels(pod: str, role: Optional[str], **more: str) -> dict[str, str]:
    lab = {"namespace": NS, "pod": pod, "model_name": "m"}
    if role:
        lab[ROLE] = role
    return dict(lab, **more)


def _slow(slow: set[str], pod: str, day: str):
    def is_slow(t: float) -> bool:
        if pod not in slow or day < FLAGGED[0]:
            return False
        return day > FLAGGED[0] or t >= SLOW_FROM
    return is_slow


#: A metric every day's series count asks about, saved on no day unless a test says.
NEW_METRIC = "vllm_new_made_up_total"


def _series_count(snap: Path, names: Iterable[str]) -> None:
    names = sorted(names)
    asked = sorted(set(names) | {NEW_METRIC})
    query = ('count by (metric) (label_replace({__name__=~"^(' + "|".join(asked)
             + f')$", namespace="{NS}"}}, "metric", "$1", "__name__", "(.+)"))')
    rows = [{"metric": {"metric": n}, "value": [0, "2"]} for n in names]
    (snap / f"series-count.{NS}.json").write_text(json.dumps({
        "ok": True, "question": {"query": query, "label": "series_count", "kind": "instant"},
        "body": {"status": "success", "data": {"resultType": "vector", "result": rows}}}),
        encoding="utf-8")


def _goals_json(snap: Path, missed_from: int) -> None:
    windows = [{"start": f"{h:02d}:00", "result": "missed" if h >= missed_from else "met"}
               for h in range(24)]
    doc = {"schema": "goals/1", "pools": {POOL: {"goals": [{
        "id": GOAL, "result": "missed", "slo": {"tiers": {"all": {
            "result": "missed", "windows_missed": sum(w["result"] == "missed" for w in windows),
            "windows_not_read": 0, "windows_too_few": 0, "windows": windows}}}}]}}}
    p = snap / "verdict" / "goals.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc), encoding="utf-8")


def _changes(ws: Path, day: str, *, versions: Iterable[Mapping[str, Any]] = ()) -> None:
    doc = {"schema": "changes/1", "snapshot_id": day,
           "status": {"config": "compared", "versions": "compared", "metrics": "compared",
                      "pools": "compared"},
           "config": {"changes": [], "not_known": [], "cant_tell": [], "withheld_both_days": 7},
           "versions": {"changes": list(versions), "not_known": []}}
    p = ws / "changes" / f"{day}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc), encoding="utf-8")


def write_day(ws: Path, day: str, servers, *, slow: set[str], router: bool,
              share_shift: bool = True) -> None:
    epps = [EPP] if router else []
    tf.write_verdict(ws, day, epps)
    snap = ws / "snapshots" / day
    rows: dict[str, list] = {}
    for pod, role, _node in servers:
        is_slow = _slow(slow, pod, day)
        lab = _labels(pod, role)
        rows.setdefault(ITL + "_bucket", []).extend(tf.histogram(
            day, lab, EDGES, lambda t, s=is_slow: SLOW if s(t) else FAST))
        for name, per in (("vllm_request_success_total", 10.0),
                          ("vllm_prompt_tokens_total", 5000.0),
                          ("vllm_generation_tokens_total", 1000.0),
                          ("vllm_prefix_cache_queries_total", 5000.0),
                          ("vllm_prefix_cache_hits_total", 3000.0)):
            rows.setdefault(name, []).append(tf.counter(day, lab, lambda t, p=per: p))
    for metric, r in rows.items():
        tf.write_series(ws, day, metric, r)
    if router:
        late = share_shift and day in FLAGGED
        tf.write_series(ws, day, "llm_d_epp_request_total", [
            tf.counter(day, tf.epp_labels(priority="0"), lambda t: 20.0 if late else 30.0),
            tf.counter(day, tf.epp_labels(priority="1"), lambda t: 20.0 if late else 10.0)])
        tf.write_series(ws, day, "llm_d_epp_ready_endpoints",
                        [tf.gauge(day, tf.epp_labels(), lambda t: float(len(servers)))])
    sf.pods_json(ws, {pod: {"node": node, "restarts": 0} for pod, _r, node in servers}, day)
    sf.events_json(ws, [], day)
    sf.not_collected(ws, [], day)
    _series_count(snap, rows)
    if day in FLAGGED:
        _goals_json(snap, SLOW_FROM // 3600 if day == FLAGGED[0] else 0)
    _changes(ws, day)


def seal(ws: Path, day: str) -> None:
    """snapshot.json with every file's sha256 (as the recorder writes it),
    so the answer validator accepts the day's files as evidence."""
    snap = ws / "snapshots" / day
    old = json.loads((snap / "snapshot.json").read_text(encoding="utf-8"))
    doc = dict(old, schema=manifest.SCHEMA, snap_id=day, files=manifest.fingerprints(snap))
    (snap / "snapshot.json").write_text(json.dumps(doc), encoding="utf-8")


def add_case(ws: Path, *, case_id: str = CASE, stage: str = "plan") -> dict[str, Any]:
    q = store.LocalWorkQueue(ws)
    c = store.new_case(case_id=case_id, cluster_id="madeup", pool_id=POOL, namespace=NS,
                       title="Replies got slower", cause_label="slow-replies",
                       baseline={"snapshot_id": FLAGGED[0]},
                       goal={"goal_id": GOAL, "priority": 1, "why": None},
                       opened_by="grouping agent", opened_from="signals")
    for day in FLAGGED:
        store.add_signal(c, {"fingerprint": "fp-goal", "key": {"source": "goal", "goal": GOAL,
                                                               "pool": POOL},
                             "key_text": f"goal {GOAL}", "source": "goal", "what": GOAL,
                             "title": "Reply speed", "snapshot_id": day, "level": "missed"})
    study = f"cases/{case_id}/studies/{case_id}"
    (ws / study).mkdir(parents=True, exist_ok=True)
    c["studies"] = [{"slug": case_id, "path": study, "repo": "router",
                     "checkout": f"worktrees/{case_id}/router", "created_at": "made up"}]
    c["stage"] = stage
    q.save(c)
    return c


def build(ws: Path, servers=SPLIT, *, slow: Iterable[str] = ("oak-decode-2", "oak-decode-3"),
          router: bool = True) -> Path:
    tf.write_cluster(ws)
    (ws / "objective.yaml").write_text(json.dumps({"pools": {POOL: {"goals": [{
        "id": GOAL, "metric": "vllm:inter_token_latency_seconds (role decode) p90",
        "target": "<= 0.1 s"}]}}}), encoding="utf-8")
    for day in DAYS:
        write_day(ws, day, servers, slow=set(slow), router=router)
        seal(ws, day)
    add_case(ws)
    return ws


_TEMPLATES: dict[str, Path] = {}


@pytest.fixture(scope="module")
def templates(tmp_path_factory):
    return tmp_path_factory.mktemp("survey-templates")


def world(templates: Path, tmp_path: Path, name: str = "split", **kw: Any) -> Path:
    """A fresh copy of a made-up workspace (each built once per module)."""
    key = name + repr(sorted(kw.items()))
    if key not in _TEMPLATES or not _TEMPLATES[key].is_dir():
        src = templates / f"ws-{len(_TEMPLATES)}"
        build(src, **kw)
        _TEMPLATES[key] = src
    dst = tmp_path / "ws"
    shutil.copytree(_TEMPLATES[key], dst)
    return dst


@pytest.fixture
def ws(templates, tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return world(templates, tmp_path)


def study(ws: Path) -> Path:
    return ws / "cases" / CASE / "studies" / CASE


def facts_of(doc: Mapping[str, Any], section: str) -> list[dict[str, Any]]:
    return doc[section]["facts"]


def fact(doc: Mapping[str, Any], section: str, starts: str) -> dict[str, Any]:
    hits = [f for f in facts_of(doc, section) if f["what"].startswith(starts)]
    assert hits, (starts, [f["what"] for f in facts_of(doc, section)])
    return hits[0]


def assert_cites(doc: Mapping[str, Any], sections: Iterable[str], root: Path) -> int:
    """Every fact, as an answer's claim, passes the answer validator."""
    claims = []
    for name in sections:
        for i, f in enumerate(doc[name]["facts"]):
            claims.append({"id": f"{name}-{i}", "metric": f["what"], "value": f["value"],
                           "condition": "made-up pool", "evidence": f["file"]})
    assert claims
    answer = {"answer": "made up", "deliverable": None, "repro": "ascender case floor X",
              "claims": claims}
    errors, _warnings, verified = va.validate_answer(answer, root)
    assert errors == []
    assert len(verified) == len(claims)
    return len(claims)


def assert_fields(doc: Mapping[str, Any], section: str) -> None:
    """Each fact from a saved JSON file names the exact place of its value
    (the first item a `[key=value]` picks is the one meant)."""
    n = 0
    for f in facts_of(doc, section):
        if f["file"].endswith(".json") and Path(f["file"]).is_absolute():
            saved = json.loads(Path(f["file"]).read_text(encoding="utf-8"))
            assert va.scalar_matches(survey._at(saved, f["field"]), f["value"]), f
            n += 1
    assert n


def run_cli(ws: Path, *argv: str) -> int:
    return cli.main([*argv, "--workspace", str(ws)])


# --------------------------------------------------------------------------- #
# The floor, check by check
# --------------------------------------------------------------------------- #


def test_onset_says_when_it_started_and_which_hours(ws):
    doc = survey.floor(ws, CASE)["doc"]
    d = doc["onset"]["data"]
    assert d["first_flag_day"] == FLAGGED[0] and d["flag_days_count"] == 2
    assert d["first_hour_off"] == {"day": FLAGGED[0], "hour": "06:00", "way": "higher"}
    assert d["way"] == "higher"
    assert d["hours_off_count"] == {FLAGGED[0]: 18, FLAGGED[1]: 24}
    assert d["hours_lower_count"] == {FLAGGED[0]: 0, FLAGGED[1]: 0}
    assert doc["measure"]["chosen"] == f"the finding's goal {GOAL}"
    assert doc["measure"]["role"] == "decode" and doc["measure"]["quantile"] == 0.9
    assert d["day_value"]["before"] == pytest.approx(0.075)
    assert fact(doc, "onset", "the first hour")["value"] == "06:00"
    first_missed = fact(doc, "onset", f"the first window of goal {GOAL} missed on "
                                      f"{FLAGGED[0]}")
    assert first_missed["value"] == "06:00"
    assert first_missed["file"] == str(ws / "snapshots" / FLAGGED[0] / "verdict" / "goals.json")
    assert doc["not_cited"] == []
    assert_cites(doc, ["onset"], study(ws))


def test_onset_starts_at_the_first_hour_that_got_worse_not_one_that_got_better(ws):
    """A quiet night hour that got faster before the slowdown is counted as
    lower, apart, and is not when it started."""
    day = FLAGGED[0]
    faster = {0.05: 10.0, 0.1: 10.0, 0.2: 10.0, 0.5: 10.0}
    rows = []
    for pod, role, _node in SPLIT:
        is_slow = _slow({"oak-decode-2", "oak-decode-3"}, pod, day)
        rows.extend(tf.histogram(day, _labels(pod, role), EDGES, lambda t, s=is_slow: (
            SLOW if s(t) else faster if 2 * 3600 <= t < 3 * 3600 else FAST)))
    tf.write_series(ws, day, ITL + "_bucket", rows)
    seal(ws, day)
    doc = survey.floor(ws, CASE)["doc"]
    d = doc["onset"]["data"]
    assert d["hours_lower"][day] == ["02:00"] and d["hours_lower_count"][day] == 1
    assert d["hours_higher_count"][day] == 18 and d["hours_off_count"][day] == 18
    assert d["first_hour_off"] == {"day": day, "hour": "06:00", "way": "higher"}
    lower = fact(doc, "onset", f"hours on {day} with {ITL} a quarter or "
                               "more lower")
    assert lower["value"] == 1
    assert_cites(doc, ["onset"], study(ws))


def test_spread_says_some_servers_on_one_node(ws):
    doc = survey.floor(ws, CASE)["doc"]
    d = doc["spread"]["data"]
    # The goal is on the reply (decode) servers, so those are the ones read.
    assert (d["read"], d["off"], d["scope"]) == (4, 2, "some servers")
    off = sorted(s["pod"] for s in d["servers"] if s["off"])
    assert off == ["oak-decode-2", "oak-decode-3"]
    assert all(s["off"] == "higher" for s in d["servers"] if s["off"])
    assert d["by_role"] == {"decode": {"read": 4, "off": 2}}
    assert d["off_nodes"] == ["node-b"] and d["off_only_nodes"] == ["node-b"]
    node = fact(doc, "spread", "the node of off server oak-decode-2")
    assert node["value"] == "node-b"
    assert node["file"].endswith(f"snapshots/{FLAGGED[1]}/cluster-config/{NS}/pods.json")
    assert fact(doc, "spread", "which servers are off")["value"] == "some servers"
    assert_cites(doc, ["spread"], study(ws))


def test_change_sees_nothing_and_says_what_the_record_hides(ws):
    doc = survey.floor(ws, CASE)["doc"]
    d = doc["change"]["data"]
    assert d["window"] == {"from": BEFORE[-1], "to": FLAGGED[1],
                           "days_read": [BEFORE[-1]] + FLAGGED}
    assert d["seen"] == 0 and d["words"] == "no change seen near the start"
    for k in ("restarts", "pod_starts", "node_moves", "events", "images", "settings"):
        assert d[k] == [], k
    hidden = fact(doc, "change", "setting values hidden on both days")
    assert hidden["value"] == 7 and hidden["file"].endswith(f"changes/{BEFORE[-1]}.json")
    assert_cites(doc, ["change"], study(ws))


def test_change_finds_a_restart_a_new_node_an_event_and_an_image(ws):
    day = FLAGGED[0]
    sf.pods_json(ws, {"oak-decode-0": {"node": "node-a", "restarts": 0},
                      "oak-decode-1": {"node": "node-a", "restarts": 0},
                      "oak-decode-2": {"node": "node-d", "restarts": 2,
                                       "finished": sf.stamp(day, "05:58:00"),
                                       "reason": "OOMKilled", "exit": 137},
                      "oak-decode-3": {"node": "node-b", "restarts": 0},
                      "oak-prefill-0": {"node": "node-c", "restarts": 0}}, day)
    sf.events_json(ws, [{"type": "Warning", "reason": "BackOff",
                         "involvedObject": {"kind": "Pod", "name": "oak-decode-2"},
                         "lastTimestamp": sf.stamp(day, "05:59:00"), "message": "back-off"},
                        {"type": "Normal", "reason": "Pulled",
                         "involvedObject": {"kind": "Pod", "name": "oak-decode-2"},
                         "lastTimestamp": sf.stamp(day, "05:59:30"), "message": "pulled"},
                        {"type": "Warning", "reason": "BackOff",
                         "involvedObject": {"kind": "Pod", "name": "not-the-pools-pod"},
                         "lastTimestamp": sf.stamp(day, "05:59:00"), "message": "x"}], day)
    _changes(ws, day, versions=[{"object": f"{POOL}/decode/vllm", "pool": POOL,
                                 "component": "decode", "kind": "changed"}])
    seal(ws, day)
    doc = survey.floor(ws, CASE)["doc"]
    d = doc["change"]["data"]
    assert [(r["pod"], r["reason"]) for r in d["restarts"]] == [("oak-decode-2", "OOMKilled")]
    assert [m["node"] for m in d["node_moves"]] == ["node-d"]
    assert [(e["reason"], e["object"]) for e in d["events"]] == [("BackOff", "Pod/oak-decode-2")]
    assert [i["object"] for i in d["images"]] == [f"{POOL}/decode/vllm"]
    assert d["seen"] == 4 and d["words"] == "4 changes seen near the start"
    restart = fact(doc, "change", "server oak-decode-2 restarted")
    assert restart["value"] == sf.stamp(day, "05:58:00")
    assert restart["file"].endswith(f"{day}/cluster-config/{NS}/pods.json")
    assert_fields(doc, "change")
    assert_cites(doc, ["change"], study(ws))


def test_change_counts_a_restart_seen_on_two_days_once(ws):
    """pods.json keeps a restart and a pod's start until the next one, and
    events.json keeps an event a while: one change, two saved days, one
    count."""
    first = FLAGGED[0]
    for day in FLAGGED:
        p = sf.pods_json(ws, {"oak-decode-0": {"node": "node-a", "restarts": 0},
                              "oak-decode-1": {"node": "node-a", "restarts": 0},
                              "oak-decode-2": {"node": "node-b", "restarts": 1,
                                               "finished": sf.stamp(first, "05:58:00"),
                                               "reason": "OOMKilled", "exit": 137},
                              "oak-decode-3": {"node": "node-b", "restarts": 0},
                              "oak-prefill-0": {"node": "node-c", "restarts": 0}}, day)
        doc = json.loads(p.read_text(encoding="utf-8"))
        for item in doc["items"]:
            if item["metadata"]["name"] == "oak-decode-2":
                item["status"]["startTime"] = sf.stamp(first, "05:58:10")
        p.write_text(json.dumps(doc), encoding="utf-8")
        sf.events_json(ws, [{"type": "Warning", "reason": "BackOff",
                             "metadata": {"name": "oak-decode-2.made-up-1"},
                             "involvedObject": {"kind": "Pod", "name": "oak-decode-2"},
                             "lastTimestamp": sf.stamp(first, "05:59:00"), "message": "x"},
                            {"type": "Warning", "reason": "BackOff",
                             "involvedObject": {"kind": "Pod", "name": "oak-decode-3"},
                             "lastTimestamp": sf.stamp(first, "05:59:00"), "message": "y"}],
                       day)
        seal(ws, day)
    doc = survey.floor(ws, CASE)["doc"]
    d = doc["change"]["data"]
    assert [(r["day"], r["pod"]) for r in d["restarts"]] == [(first, "oak-decode-2")]
    assert [(r["day"], r["pod"]) for r in d["pod_starts"]] == [(first, "oak-decode-2")]
    assert [(e["day"], e["object"]) for e in d["events"]] == [
        (first, "Pod/oak-decode-2"), (first, "Pod/oak-decode-3")]
    assert d["seen"] == 4 and d["words"] == "4 changes seen near the start"
    fields = sorted(f["field"] for f in facts_of(doc, "change") if f["what"].startswith("event"))
    assert fields == [f"items[lastTimestamp={sf.stamp(first, '05:59:00')}].lastTimestamp",
                      "items[metadata.name=oak-decode-2.made-up-1].lastTimestamp"]
    assert_fields(doc, "change")
    assert_cites(doc, ["change"], study(ws))


# --------------------------------------------------------------------------- #
# The plan's "Done when": a few servers slow down with no change
# --------------------------------------------------------------------------- #


def test_done_when_a_few_servers_slow_down_with_no_change(ws):
    """The floor says when, which servers and that nothing changed, each fact
    cited, before any plan: move-on names the floor first, and only then
    the plan."""
    e = next(x for x in M.next_steps(ws, environ={unattended.ENV: "1"})["findings"]
             if x["case_id"] == CASE)
    assert (e["step"], e["command"], e["may_go_on"]) == ("floor", f"ascender case floor {CASE}",
                                                         True)
    assert e["map_step"] == "plan" and "have not run yet" in e["why"]
    assert not (study(ws) / "plan.md").exists()
    res = survey.floor(ws, CASE, by="agent session")
    doc = res["doc"]
    on, sp, ch = (doc[k]["data"] for k in survey.FLOOR_CHECKS)
    assert on["first_hour_off"]["hour"] == "06:00"
    assert (sp["scope"], sp["off"], sp["off_nodes"]) == ("some servers", 2, ["node-b"])
    assert ch["words"] == "no change seen near the start"
    assert doc["not_cited"] == []
    n = assert_cites(doc, survey.FLOOR_CHECKS, study(ws))
    assert n >= 20
    case_copy = survey.floor_path(ws, CASE)
    assert case_copy.read_bytes() == (study(ws) / survey.FLOOR_FILE).read_bytes()
    assert res["copies"] == [f"cases/{CASE}/studies/{CASE}/floor.json"]
    evs = [x for x in store.LocalWorkQueue(ws).events(CASE) if x["kind"] == survey.FLOOR_EVENT]
    assert len(evs) == 1 and evs[0]["source"] == "agent" and evs[0]["detail"]["facts"] == n
    e = next(x for x in M.next_steps(ws, environ={})["findings"] if x["case_id"] == CASE)
    assert e["step"] == "plan" and "floor.json" in e["agent_work"]
    # The same floor again writes the same file and no second event.
    survey.floor(ws, CASE)
    assert len([x for x in store.LocalWorkQueue(ws).events(CASE)
                if x["kind"] == survey.FLOOR_EVENT]) == 1


def test_the_floor_is_due_again_for_new_flag_days_or_a_missing_copy(ws):
    case = store.LocalWorkQueue(ws).get(CASE)
    assert "have not run" in survey.floor_due(ws, case)
    survey.floor(ws, CASE)
    assert survey.floor_due(ws, case) is None
    (study(ws) / survey.FLOOR_FILE).unlink()
    assert "no copy" in survey.floor_due(ws, case)
    survey.floor(ws, CASE)
    case["signals"][0]["days"].append("2026-11-14")
    assert "other flag days" in survey.floor_due(ws, case)
    case["signals"][0]["days"].pop()
    # A copied or moved workspace: the files it cites are not where it says.
    moved = ws.parent / "moved"
    shutil.copytree(ws, moved)
    assert "has moved" in survey.floor_due(moved, case)
    assert survey.floor_due(ws, case) is None
    # Not at the plan stage, or a plan already recorded, or no study: not due.
    assert survey.floor_due(ws, dict(case, stage="run")) is None
    assert survey.floor_due(ws, dict(case, plan={"sha256": "ab"})) is None
    assert survey.floor_due(ws, dict(case, studies=[])) is None


def test_the_floor_needs_a_study(ws, capsys):
    q = store.LocalWorkQueue(ws)
    c = q.get(CASE)
    c["studies"] = []
    q.save(c)
    with pytest.raises(survey.SurveyError, match="no study yet"):
        survey.floor(ws, CASE)
    assert run_cli(ws, "case", "floor", "nobody") == 1
    assert "STOPPED" in capsys.readouterr().out


def test_a_floor_that_refuses_holds_the_finding_as_stuck(ws, capsys):
    """move-on offers the floor, the command refuses (the pool is gone from
    cluster.yaml): the refusal is recorded and the finding is held."""
    import yaml
    cluster = dict(tf.CLUSTER, pools=[{"id": "elm", "namespace": "elm-serving",
                                       "inference_pool": "elm-pool"}], epps=[])
    (ws / "cluster.yaml").write_text(yaml.safe_dump(cluster), encoding="utf-8")
    e = next(x for x in M.next_steps(ws, environ={})["findings"] if x["case_id"] == CASE)
    assert e["step"] == "floor"
    assert run_cli(ws, "case", "floor", CASE) == 1
    assert "has no pool 'oak'" in capsys.readouterr().out
    stopped = [x for x in store.LocalWorkQueue(ws).events(CASE)
               if x["kind"] == holds.STEP_STOPPED]
    assert len(stopped) == 1 and stopped[0]["detail"]["step"] == "floor"
    e = next(x for x in M.next_steps(ws, environ={})["findings"] if x["case_id"] == CASE)
    assert (e["stop"], e["hold"]["step"]) == ("stuck", "floor")


def test_a_broken_cluster_yaml_is_a_clean_refusal(ws, capsys):
    (ws / "cluster.yaml").write_text("pools: [\n", encoding="utf-8")
    with pytest.raises(survey.SurveyError, match="cluster.yaml can't be read"):
        survey.floor(ws, CASE)
    assert run_cli(ws, "case", "floor", CASE) == 1
    assert "STOPPED" in capsys.readouterr().out


def test_a_day_not_sealed_yet_is_not_read(ws):
    """A day with series/ but no snapshot.json yet (the recorder writes it
    last) is not a saved day, as for `case wait-for`."""
    (ws / "snapshots" / FLAGGED[1] / "snapshot.json").unlink()
    assert FLAGGED[1] not in survey.saved_days(ws)
    doc = survey.floor(ws, CASE)["doc"]
    assert doc["days"] == [FLAGGED[0]] and doc["days_not_saved"] == [FLAGGED[1]]


def test_a_field_finds_keys_and_names_with_dots():
    doc = {"s": {"data": {"servers": [{"pod": "a.b", "v": 2}], "after": {"team.a": 0.5},
                          "by": {"2026-11-12": 3}}},
           "items": [{"metadata": {"name": "p.1"}, "spec": {"nodeName": "n.1"}}]}
    assert survey._at(doc, "s.data.servers[pod=a.b].v") == 2
    assert survey._at(doc, "s.data.after.team.a") == 0.5
    assert survey._at(doc, "s.data.by.2026-11-12") == 3
    assert survey._at(doc, "items[metadata.name=p.1].spec.nodeName") == "n.1"
    with pytest.raises(KeyError):
        survey._at(doc, "s.data.after.team.b")


def test_a_snapshot_file_changed_after_it_was_made_is_not_cited(ws):
    p = ws / "snapshots" / FLAGGED[1] / "cluster-config" / NS / "pods.json"
    p.write_text(p.read_text(encoding="utf-8") + "\n", encoding="utf-8")
    doc = survey.floor(ws, CASE)["doc"]
    left = [f for f in doc["not_cited"] if f["file"] == str(p)]
    assert left and all("differs" in f["why"] for f in left)
    assert not [f for f in facts_of(doc, "spread") if f["file"] == str(p)]
    assert_cites(doc, survey.FLOOR_CHECKS, study(ws))


# --------------------------------------------------------------------------- #
# The toolbox, one test per tool
# --------------------------------------------------------------------------- #


def test_load_and_mix(ws):
    res = survey.check(ws, CASE, "load-and-mix")
    assert res["file"] == study(ws) / "checks" / "1-load-and-mix.json"
    doc = res["doc"]
    d = doc["load_and_mix"]["data"]
    assert d["same_load"] == "yes" and d["ratio"]["requests"] == 1.0
    assert d["after"]["prompt_tokens_per_request"] == 500.0
    assert d["after"]["uncached_prompt_share"] == 0.4
    sh = d["share_by"]
    assert sh["label"] == "priority" and sh["most_changed"] in ("0", "1")
    assert sh["before"] == {"0": 0.75, "1": 0.25} and sh["after"] == {"0": 0.5, "1": 0.5}
    assert doc["not_cited"] == []
    assert_cites(doc, ["load_and_mix"], study(ws))


def test_router(ws):
    doc = survey.check(ws, CASE, "router")["doc"]
    d = doc["router"]["data"]
    assert d["roles"]["decode"]["cv_after"] == 0.0
    assert d["roles"]["decode"]["less_even"] == "no"       # even before, even now
    assert d["router"][FLAGGED[0]]["ready_min"] == 5.0
    assert fact(doc, "router", f"the fewest servers the router saw ready on {FLAGGED[0]}")
    unknown = [u["what"] for u in doc["router"]["not_known"]]
    assert "how work spread over the prefill servers" in unknown       # one server only
    assert_cites(doc, ["router"], study(ws))


def _work(ws: Path, per_pod: Mapping[str, float]) -> None:
    """Rewrite the flag days' finished requests: per_pod requests a step."""
    for day in FLAGGED:
        tf.write_series(ws, day, "vllm_request_success_total", [
            tf.counter(day, _labels(pod, role), lambda t, p=per_pod[pod]: p)
            for pod, role, _node in SPLIT])
        seal(ws, day)


UNEVEN = {"oak-decode-0": 40.0, "oak-decode-1": 5.0, "oak-decode-2": 5.0,
          "oak-decode-3": 5.0, "oak-prefill-0": 10.0}


def test_router_says_work_spread_less_evenly(ws):
    """Even before (no spread at all), then most work on one server."""
    _work(ws, UNEVEN)
    doc = survey.check(ws, CASE, "router")["doc"]
    r = doc["router"]["data"]["roles"]["decode"]
    assert r["cv_before"] == 0.0 and r["cv_after"] > 1 and r["less_even"] == "yes"
    assert fact(doc, "router", "work spread less evenly over the decode")["value"] == "yes"
    assert_cites(doc, ["router"], study(ws))


def test_load_and_mix_says_the_load_changed(ws):
    _work(ws, UNEVEN)                     # 65 requests a step, 50 before
    doc = survey.check(ws, CASE, "load-and-mix")["doc"]
    d = doc["load_and_mix"]["data"]
    assert d["ratio"]["requests"] == pytest.approx(1.3, abs=0.01) and d["same_load"] == "no"
    assert fact(doc, "load_and_mix", "the same load before and after")["value"] == "no"
    assert_cites(doc, ["load_and_mix"], study(ws))


def test_measurement_with_no_list_before_does_not_say_it_was_saved_before(ws):
    day = FLAGGED[0]
    for x in BEFORE:
        (ws / "snapshots" / x / "not_collected.json").unlink()
        seal(ws, x)
    sf.not_collected(ws, [{"what": "logs", "why": "made-up reason", "pool": POOL}], day)
    seal(ws, day)
    doc = survey.check(ws, CASE, "measurement")["doc"]
    m = doc["measurement"]
    assert not [f for f in m["facts"] if "saved on the days before" in f["what"]]
    assert fact(doc, "measurement", f"not saved on {day}")["value"] == "logs"
    assert f"whether logs not being saved on {day} is new" in [u["what"] for u in m["not_known"]]
    assert_cites(doc, ["measurement"], study(ws))


def test_measurement(ws):
    day = FLAGGED[0]
    sf.not_collected(ws, [{"what": "logs", "why": "made-up reason", "pool": POOL}], day)
    snap = ws / "snapshots" / day
    _series_count(snap, [p.name for p in (snap / "series").iterdir()] + [NEW_METRIC])
    seal(ws, day)
    doc = survey.check(ws, CASE, "measurement")["doc"]
    d = doc["measurement"]["data"]
    assert d["epps_in_use"] == {x: [EPP] for x in DAYS} and d["routers_changed"] == "no"
    assert d["series_count"][day]["appeared"] == [NEW_METRIC]
    assert d["not_collected"][day] == ["logs"]
    assert d["measure_hours_not_read"] == {x: 0 for x in DAYS}
    assert fact(doc, "measurement", f"a metric saved first on {day}")["value"] \
        == NEW_METRIC
    assert fact(doc, "measurement", f"not saved on {day}")["value"] == "logs"
    assert doc["not_cited"] == []
    assert_cites(doc, ["measurement"], study(ws))


def test_compare_servers_and_hours(ws):
    opts = survey.Options(metric="vllm:inter_token_latency_seconds",
                          servers=["oak-decode-2", "oak-decode-3"],
                          against=["oak-decode-0", "oak-decode-1"], days=[FLAGGED[1]])
    doc = survey.check(ws, CASE, "compare", opts=opts)["doc"]
    d = doc["compare"]["data"]
    assert d["a"]["servers"] == ["oak-decode-2", "oak-decode-3"]
    assert d["b"]["servers"] == ["oak-decode-0", "oak-decode-1"]
    assert d["a"]["value"] == 0.2 and d["b"]["value"] == 0.075 and d["off"] == "higher"
    assert_cites(doc, ["compare"], study(ws))
    hours = survey.Options(metric="vllm:inter_token_latency_seconds",
                           servers=["oak-decode-2"], against=["oak-decode-2"],
                           hours=survey.parse_hours("6-24"),
                           against_hours=survey.parse_hours("0-6"), days=[FLAGGED[0]])
    res = survey.check(ws, CASE, "compare", opts=hours)
    assert res["file"].name == "2-compare.json"
    d = res["doc"]["compare"]["data"]
    assert (d["a"]["value"], d["b"]["value"]) == (0.2, 0.075)
    assert d["a"]["hours"][0] == "06:00" and d["b"]["hours"][-1] == "05:00"
    assert_cites(res["doc"], ["compare"], study(ws))
    days = survey.Options(metric="vllm:inter_token_latency_seconds", servers=["oak-decode-3"],
                          against=["oak-decode-3"], days=[FLAGGED[1]],
                          against_days=[BEFORE[0]])
    d = survey.check(ws, CASE, "compare", opts=days)["doc"]["compare"]["data"]
    assert (d["a"]["value"], d["b"]["value"], d["ratio"]) == (0.2, 0.075, 2.667)


def test_compare_changes_one_thing_at_a_time(ws):
    """--servers alone: the other servers of their role. With --hours or
    --against-day too: the same servers, other hours or days."""
    alone = survey.Options(metric=ITL, servers=["oak-decode-2"], days=[FLAGGED[1]])
    d = survey.check(ws, CASE, "compare", opts=alone)["doc"]["compare"]["data"]
    assert d["b"]["servers"] == ["oak-decode-0", "oak-decode-1", "oak-decode-3"]
    assert d["differs"] == "servers" and d["b"]["hours"] == d["a"]["hours"]
    hours = survey.Options(metric=ITL, servers=["oak-decode-2"], hours=survey.parse_hours("6-24"),
                           days=[FLAGGED[0]])
    d = survey.check(ws, CASE, "compare", opts=hours)["doc"]["compare"]["data"]
    assert d["b"]["servers"] == ["oak-decode-2"] and d["differs"] == "hours"
    assert d["b"]["hours"][0] == "00:00" and d["b"]["hours"][-1] == "05:00"
    assert (d["a"]["value"], d["b"]["value"]) == (0.2, 0.075)
    days = survey.Options(metric=ITL, servers=["oak-decode-2"], days=[FLAGGED[1]],
                          against_days=[BEFORE[0]])
    res = survey.check(ws, CASE, "compare", opts=days)
    d = res["doc"]["compare"]["data"]
    assert d["b"]["servers"] == ["oak-decode-2"] and d["b"]["days"] == [BEFORE[0]]
    assert d["differs"] == "days" and d["b"]["hours"] == d["a"]["hours"]
    assert fact(res["doc"], "compare", "what differs")["value"] == "days"
    assert_cites(res["doc"], ["compare"], study(ws))
    both = survey.Options(metric=ITL, hours=survey.parse_hours("6-24"), days=[FLAGGED[0]],
                          against_days=[BEFORE[0]])
    d = survey.check(ws, CASE, "compare", opts=both)["doc"]["compare"]["data"]
    assert d["differs"] == "days" and d["b"]["hours"] == d["a"]["hours"]
    with pytest.raises(survey.SurveyError, match="the same servers, hours and days"):
        survey.check(ws, CASE, "compare", opts=survey.Options(
            metric=ITL, servers=["oak-decode-2"], against=["oak-decode-2"]))
    with pytest.raises(survey.SurveyError, match="whole day"):
        survey.check(ws, CASE, "compare", opts=survey.Options(
            metric=ITL, hours=survey.parse_hours("0-24")))


def test_compare_says_what_it_needs(ws):
    with pytest.raises(survey.SurveyError, match="needs --metric"):
        survey.check(ws, CASE, "compare")
    with pytest.raises(survey.SurveyError, match="say what to compare"):
        survey.check(ws, CASE, "compare", opts=survey.Options(metric=ITL))
    with pytest.raises(survey.SurveyError, match="not saved"):
        survey.check(ws, CASE, "compare", opts=survey.Options(metric="vllm:made_up_x",
                                                              hours=[1]))
    with pytest.raises(survey.SurveyError, match="no saved snapshot"):
        survey.check(ws, CASE, "compare", opts=survey.Options(metric=ITL, hours=[1],
                                                              against_days=["2026-10-01"]))
    with pytest.raises(survey.SurveyError, match="no tool"):
        survey.check(ws, CASE, "guess")
    for q in (90.0, 0.0, 1.0, -0.5):                  # a percent, or no quantile at all
        with pytest.raises(survey.SurveyError, match="a fraction between 0 and 1"):
            survey.check(ws, CASE, "compare", opts=survey.Options(
                metric=ITL, servers=["oak-decode-2"], q=q))
    assert not (study(ws) / "checks").exists()        # nothing was written
    with pytest.raises(survey.SurveyError, match="hours"):
        survey.parse_hours("9-3")
    assert survey.parse_hours("0-2,22-24") == [0, 1, 22, 23]


def test_the_commands_print_the_facts_and_number_the_checks(ws, capsys):
    assert run_cli(ws, "case", "floor", CASE) == 0
    out = capsys.readouterr().out
    assert f"Wrote the floor of finding {CASE}" in out and "## What we know" in out
    assert "which servers are off: some servers" in out
    assert run_cli(ws, "case", "check", CASE, "--tool", "router") == 0
    assert run_cli(ws, "case", "check", CASE, "--tool", "compare", "--metric", ITL,
                   "--servers", "oak-decode-2,oak-decode-3") == 0
    out = capsys.readouterr().out
    assert "checks/1-router.json" in out and "checks/2-compare.json" in out
    assert sorted(p.name for p in (study(ws) / "checks").iterdir()) == [
        "1-router.json", "2-compare.json"]
    assert run_cli(ws, "case", "check", CASE, "--tool", "compare") == 1
    assert "needs --metric" in capsys.readouterr().out
    kinds = [x["kind"] for x in store.LocalWorkQueue(ws).events(CASE)]
    assert kinds.count(survey.CHECK_EVENT) == 2 and survey.FLOOR_EVENT in kinds


def test_an_asked_metric_that_is_not_saved_is_refused_not_swapped(ws, capsys):
    # A typo in --metric must not give a floor about another metric.
    assert run_cli(ws, "case", "floor", CASE, "--metric", "vllm:made_up_x") == 1
    out = capsys.readouterr().out
    assert "vllm:made_up_x is not saved on the days read" in out, out
    assert "leave out --metric" in out
    assert not survey.floor_path(ws, CASE).exists()
    assert run_cli(ws, "case", "check", CASE, "--tool", "measurement", "--metric",
                   "vllm:made_up_x") == 1
    assert "vllm:made_up_x is not saved" in capsys.readouterr().out
    # The measure read, and why, is printed.
    assert run_cli(ws, "case", "floor", CASE) == 0
    out = capsys.readouterr().out
    assert f"measure: {ITL} (the finding's goal {GOAL})" in out, out
    assert run_cli(ws, "case", "check", CASE, "--tool", "measurement") == 0
    assert f"measure: {ITL} (" in capsys.readouterr().out


def test_a_relative_workspace_still_cites_files_the_study_finds(ws, monkeypatch, capsys):
    # The answer validator reads a relative path from the study's root, so
    # every fact must cite an absolute path, however the workspace was given.
    monkeypatch.chdir(ws.parent)
    assert run_cli(Path(ws.name), "case", "floor", CASE) == 0
    assert run_cli(Path(ws.name), "case", "check", CASE, "--tool", "measurement") == 0
    capsys.readouterr()
    doc = json.loads(survey.floor_path(ws, CASE).read_text(encoding="utf-8"))
    assert doc["workspace"] == str(ws.resolve())
    assert (study(ws) / survey.FLOOR_FILE).read_bytes() == survey.floor_path(
        ws, CASE).read_bytes()
    monkeypatch.chdir(study(ws))                      # not where the workspace is
    assert_cites(doc, survey.FLOOR_CHECKS, study(ws).resolve())
    m = json.loads((study(ws) / "checks" / "1-measurement.json").read_text(encoding="utf-8"))
    assert_cites(m, ["measurement"], study(ws).resolve())
    q = store.LocalWorkQueue(ws)
    assert survey.floor_due(ws, q.get(CASE)) is None
    assert survey.floor_due(Path("../../../.."), q.get(CASE)) is None     # the same place


# --------------------------------------------------------------------------- #
# Pools of other shapes
# --------------------------------------------------------------------------- #


def test_one_server(templates, tmp_path):
    w = world(templates, tmp_path, "one", servers=ONE, slow=("oak-decode-0",))
    doc = survey.floor(w, CASE)["doc"]
    d = doc["spread"]["data"]
    assert (d["read"], d["off"], d["scope"]) == (1, 1, "the only server")
    assert doc["onset"]["data"]["first_hour_off"]["hour"] == "06:00"
    assert_cites(doc, survey.FLOOR_CHECKS, study(w))
    r = survey.check(w, CASE, "router")["doc"]["router"]
    assert "how work spread over the decode servers" in [u["what"] for u in r["not_known"]]
    assert_cites(survey.check(w, CASE, "load-and-mix")["doc"], ["load_and_mix"], study(w))


def test_no_prefill_decode_split(templates, tmp_path):
    w = world(templates, tmp_path, "no-split", servers=NO_SPLIT, slow=("oak-srv-2",))
    doc = survey.floor(w, CASE)["doc"]
    assert any("no server has role decode" in n for n in doc["measure_notes"])
    assert doc["measure"]["role"] is None
    d = doc["spread"]["data"]
    assert d["by_role"] == {"unknown": {"read": 3, "off": 1}}
    assert [s["pod"] for s in d["servers"] if s["off"]] == ["oak-srv-2"]
    assert d["scope"] == "some servers" and d["off_nodes"] == ["node-b"]
    assert_cites(doc, survey.FLOOR_CHECKS, study(w))
    opts = survey.Options(metric=ITL, servers=["oak-srv-2"])
    c = survey.check(w, CASE, "compare", opts=opts)["doc"]
    assert c["compare"]["data"]["b"]["servers"] == ["oak-srv-0", "oak-srv-1"]


def test_no_router(templates, tmp_path):
    w = world(templates, tmp_path, "no-router", router=False)
    doc = survey.floor(w, CASE)["doc"]
    assert doc["spread"]["data"]["scope"] == "some servers"       # the servers still tell
    assert_cites(doc, survey.FLOOR_CHECKS, study(w))
    r = survey.check(w, CASE, "router")["doc"]
    assert r["router"]["data"]["router"] == {}
    assert any(u["what"].startswith("the router on") and "no router in use" in u["why"]
               for u in r["router"]["not_known"])
    assert r["router"]["data"]["roles"]["decode"]["servers"] == 4
    lm = survey.check(w, CASE, "load-and-mix")["doc"]["load_and_mix"]
    assert any(u["what"] == "one sender's or tier's share" for u in lm["not_known"])
    m = survey.check(w, CASE, "measurement")["doc"]["measurement"]
    assert m["data"]["epps_in_use"] == {x: [] for x in DAYS}
    assert_cites({"m": m}, ["m"], study(w))


def test_no_saved_day_before_and_a_typed_question(templates, tmp_path):
    w = world(templates, tmp_path)
    for day in BEFORE:
        shutil.rmtree(w / "snapshots" / day)
    q = store.LocalWorkQueue(w)
    c = q.get(CASE)
    c["signals"] = []
    c["goal"] = {"goal_id": None, "priority": None, "why": "no goal fits"}
    q.save(c)
    doc = survey.floor(w, CASE)["doc"]
    assert doc["flag_days"] == [FLAGGED[0]] and doc["before_days"] == []
    assert doc["measure"]["chosen"] == "the first saved per-server latency"
    unknown = [u["what"] for u in doc["onset"]["not_known"]]
    assert "hours against the days before" in unknown and "the goal's windows" in unknown
    sp = doc["spread"]["data"]
    assert all(s["against"] == "peers" for s in sp["servers"])
    assert_cites(doc, survey.FLOOR_CHECKS, study(w))


# --------------------------------------------------------------------------- #
# The step tables and the event kinds
# --------------------------------------------------------------------------- #


def test_the_tick_skill_lets_a_helper_run_the_toolbox():
    # Helpers do the study work in a scheduled run, so the helper rules
    # must allow `ascender case check`, not only the session's rules.
    text = (Path(__file__).resolve().parents[1] / "skills" / "ascender-tick" /
            "SKILL.md").read_text(encoding="utf-8")
    helper = text[text.index("A helper may:"):text.index("A helper hands back")]
    may, never = helper.split("A helper never runs", 1)
    assert "`ascender\n  case check ID --tool T`" in may or \
        "ascender case check ID --tool T" in " ".join(may.split())
    assert "but `ascender case show ID` and `ascender case check ID --tool T`" in " ".join(never.split())


def test_the_floor_is_a_session_step_that_needs_no_approval():
    from ascender import standing_rule as SR
    assert SR.SESSION_STEPS["floor"] is None
    assert M.COMMANDS["floor"] == "ascender case floor {id}" and M.MAP_STEP["floor"] == "plan"
    assert holds.COMMAND_STEPS["floor"] == ("floor",)
    assert {survey.FLOOR_EVENT, survey.CHECK_EVENT} <= set(report.EVENT_KINDS)
    assert ledger.make(survey.FLOOR_EVENT, who="agent session", source="agent",
                       cluster_id="madeup", pool_id=POOL, case_id=CASE)["kind"] == "floor-run"

"""The floor and the toolbox (ascender/survey.py; the cheap-loop plan,
phase 2).

Made-up workspaces only, built on tier_fakes.py and stall_fakes.py: pool
`oak` in namespace `oak-serving`, servers `oak-decode-N` and
`oak-prefill-N`, two saved days before the first flag and two flagged
days. No real data, names or numbers; nothing reads the cluster.

The main story (the plan's "Done when"): a few servers slow down with no
change. The floor says so, with each fact cited, before any plan: when it
started (06:00 on the first flagged day), which servers (two of the four
decode servers, on one node), and that nothing changed. Each toolbox check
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


#: The pool's Deployments and their revision on every made-up day.
REVISIONS = {"oak-decode": "4", "oak-prefill": "2"}


def _deployments(ws: Path, day: str, revisions: Mapping[str, Optional[str]]) -> Path:
    """cluster-config/<ns>/deployments.json: name -> revision annotation
    (None: no annotation)."""
    items = []
    for name, rev in sorted(revisions.items()):
        meta: dict[str, Any] = {"name": name, "namespace": NS}
        if rev is not None:
            meta["annotations"] = {"deployment.kubernetes.io/revision": rev}
        items.append({"metadata": meta, "spec": {"template": {"spec": {"containers": [
            {"name": "vllm", "image": "made-up/vllm:1"}]}}}})
    path = ws / "snapshots" / day / "cluster-config" / NS / "deployments.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"items": items}), encoding="utf-8")
    return path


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
    _deployments(ws, day, REVISIONS)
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
                             "title": "Time per output token", "snapshot_id": day, "level": "missed"})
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
                           "days_read": [BEFORE[-1]] + FLAGGED, "days_not_saved": []}
    assert d["seen"] == 0 and d["words"] == "no change seen near the start"
    assert d["parts_not_read"] == 0 and doc["change"]["not_known"] == []
    for k in ("restarts", "pod_starts", "node_moves", "events", "images", "settings",
              "series_changes", "rollouts"):
        assert d[k] == [], k
    assert d["series_read"] == {"servers": ITL, "router": "llm_d_epp_ready_endpoints"}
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


def _itl_rows(day: str, spans: Iterable[tuple[str, str, float, float]]) -> list:
    """ITL bucket series for (pod, role, from s, to s) after midnight."""
    rows = []
    for pod, role, start, end in spans:
        rows.extend(tf.histogram(day, _labels(pod, role), EDGES, lambda t: FAST,
                                 start_s=start, end_s=end))
    return rows


def test_change_sees_a_rollout_in_the_series_when_pods_were_saved_late(ws):
    """Two decode servers are replaced at 06:00 on the first flagged day.
    pods.json and the events were saved after the fact, so they show
    nothing; the saved series do: two series stop and two new ones start
    (issue 245)."""
    first, second = FLAGGED
    stay = [(p, r, 0.0, 86400.0) for p, r, _n in SPLIT
            if p not in ("oak-decode-2", "oak-decode-3")]
    new = [("oak-decode-4", "decode"), ("oak-decode-5", "decode")]
    tf.write_series(ws, first, ITL + "_bucket", _itl_rows(first, stay + [
        ("oak-decode-2", "decode", 0.0, SLOW_FROM), ("oak-decode-3", "decode", 0.0, SLOW_FROM)]
        + [(p, r, SLOW_FROM, 86400.0) for p, r in new]))
    tf.write_series(ws, second, ITL + "_bucket", _itl_rows(
        second, stay + [(p, r, 0.0, 86400.0) for p, r in new]))
    for day in FLAGGED:
        seal(ws, day)
    doc = survey.floor(ws, CASE)["doc"]
    d = doc["change"]["data"]
    assert [x["id"] for x in d["series_changes"]] == [f"{first}/servers"]
    x = d["series_changes"][0]
    assert x["began"] == [{"pod": "oak-decode-4", "first_hour": "06:00"},
                          {"pod": "oak-decode-5", "first_hour": "06:00"}]
    assert x["ended"] == [{"pod": "oak-decode-2", "last_hour": "05:00"},
                          {"pod": "oak-decode-3", "last_hour": "05:00"}]
    assert x["since"] == BEFORE[-1] and x["replaced"] == "yes"
    assert d["restarts"] == d["pod_starts"] == d["events"] == []
    assert d["seen"] == 1 and d["words"] == "1 change seen near the start"
    assert fact(doc, "change", f"servers whose series ended on {first}")["value"] \
        == "oak-decode-2, oak-decode-3"
    assert fact(doc, "change", f"servers replaced on {first}")["value"] == "yes"
    assert_cites(doc, ["change"], study(ws))


def test_change_sees_a_server_gone_since_the_day_before(ws):
    """A server read all of the day before and not at all on a flagged day
    ended between the two; one read all day began on no day."""
    first = FLAGGED[0]
    keep = [(p, r, 0.0, 86400.0) for p, r, _n in SPLIT if p != "oak-decode-3"]
    for day in FLAGGED:
        tf.write_series(ws, day, ITL + "_bucket", _itl_rows(day, keep))
        seal(ws, day)
    doc = survey.floor(ws, CASE)["doc"]
    d = doc["change"]["data"]
    assert [(x["id"], x["began"], x["ended"]) for x in d["series_changes"]] == [
        (f"{first}/servers", [], [{"pod": "oak-decode-3", "last_hour": None}])]
    assert d["series_changes"][0]["replaced"] == "no"
    assert not [f for f in facts_of(doc, "change") if "replaced on" in f["what"]]
    assert_cites(doc, ["change"], study(ws))


def test_change_does_not_date_a_change_across_a_day_not_saved(ws):
    """The day before the window is not saved, so the first flagged day is
    compared with an older day. A server read all day there may have
    begun on the day not saved, and one gone since may have ended then:
    neither is said to have changed on the flagged day. A server that
    starts at 06:00 still began that day."""
    first = FLAGGED[0]
    shutil.rmtree(ws / "snapshots" / BEFORE[-1])
    keep = [(p, r, 0.0, 86400.0) for p, r, _n in SPLIT if p != "oak-decode-3"]
    tf.write_series(ws, first, ITL + "_bucket", _itl_rows(
        first, keep + [("oak-decode-8", "decode", 0.0, 86400.0),
                       ("oak-decode-9", "decode", SLOW_FROM, 86400.0)]))
    seal(ws, first)
    doc = survey.floor(ws, CASE)["doc"]
    d = doc["change"]["data"]
    assert d["window"]["days_not_saved"] == [BEFORE[-1]]
    x = d["series_changes"][0]
    assert x["id"] == f"{first}/servers" and x["since"] is None
    assert x["began"] == [{"pod": "oak-decode-9", "first_hour": "06:00"}]
    assert x["ended"] == []
    assert fact(doc, "change", f"servers whose series began on {first}")["value"] \
        == "oak-decode-9"
    assert_cites(doc, ["change"], study(ws))


def _stops_at_14_on_the_day_before(ws: Path, *, back_on: Optional[str] = None,
                                   drop: Optional[str] = FLAGGED[0]) -> dict[str, Any]:
    """oak-decode-3 is read until 14:00 on the day before the window.
    `drop` is a window day not saved; `back_on` a day oak-decode-3 is read
    all day (on every other day after, it is not read). The change data."""
    before = BEFORE[-1]
    keep = [(p, r, 0.0, 86400.0) for p, r, _n in SPLIT if p != "oak-decode-3"]
    tf.write_series(ws, before, ITL + "_bucket", _itl_rows(
        before, keep + [("oak-decode-3", "decode", 0.0, 14 * 3600.0)]))
    seal(ws, before)
    if drop:
        shutil.rmtree(ws / "snapshots" / drop)
    for day in FLAGGED:
        if day == drop:
            continue
        back = [("oak-decode-3", "decode", 0.0, 86400.0)] if day == back_on else []
        tf.write_series(ws, day, ITL + "_bucket", _itl_rows(day, keep + back))
        seal(ws, day)
    return survey.floor(ws, CASE)["doc"]["change"]["data"]


def _ended(d: Mapping[str, Any], day: str) -> list:
    return [e for x in d["series_changes"] if x["id"] == f"{day}/servers" for e in x["ended"]]


@pytest.mark.parametrize("back_on", [None, FLAGGED[1]])
def test_change_does_not_judge_an_end_by_a_day_after_a_day_not_saved(ws, back_on):
    """The day after is not saved, so a later day can't tell if a server
    that stopped at 14:00 came back the next day: it ended that day, on
    its last reading alone, whether or not the later day reads it (issue
    496)."""
    d = _stops_at_14_on_the_day_before(ws, back_on=back_on)
    assert d["window"]["days_not_saved"] == [FLAGGED[0]]
    assert _ended(d, BEFORE[-1]) == [{"pod": "oak-decode-3", "last_hour": "13:00"}]


def test_change_a_server_back_the_day_after_did_not_end(ws):
    """With the day after saved and reading the server all day, its stop at
    14:00 is not an end (unchanged by issue 496)."""
    d = _stops_at_14_on_the_day_before(ws, back_on=FLAGGED[0], drop=None)
    assert d["window"]["days_not_saved"] == []
    assert _ended(d, BEFORE[-1]) == []


def test_change_sees_a_router_pod_swapped_during_the_day(ws):
    """The router's pod is replaced at 10:00: its old series stops and a
    new pod's starts, with no event saved."""
    first, second = FLAGGED
    old_pod, new_pod = f"{EPP}-abc12-xyz34", f"{EPP}-def56-uvw78"
    tf.write_series(ws, first, "llm_d_epp_ready_endpoints", [
        tf.gauge(first, tf.epp_labels(), lambda t: 5.0, end_s=10 * 3600.0),
        tf.gauge(first, tf.epp_labels(pod=new_pod), lambda t: 5.0, start_s=10 * 3600.0)])
    tf.write_series(ws, second, "llm_d_epp_ready_endpoints", [
        tf.gauge(second, tf.epp_labels(pod=new_pod), lambda t: 5.0)])
    for day in FLAGGED:
        seal(ws, day)
    doc = survey.floor(ws, CASE)["doc"]
    d = doc["change"]["data"]
    assert [x["id"] for x in d["series_changes"]] == [f"{first}/router"]
    x = d["series_changes"][0]
    assert x["began"] == [{"pod": new_pod, "first_hour": "10:00"}]
    assert x["ended"] == [{"pod": old_pod, "last_hour": "09:00"}]
    assert fact(doc, "change", f"router pods replaced on {first}")["value"] == "yes"
    assert_cites(doc, ["change"], study(ws))


def test_change_sees_a_deployment_rollout_from_its_revision(ws):
    """The decode Deployment rolled out twice on the first flagged day (its
    revision went from 4 to 6). Pods, events and series show nothing, as
    when they were saved after the old pods were gone; the revision on
    deployments.json names the rollouts (issue 245)."""
    first, second = FLAGGED
    for day in FLAGGED:
        _deployments(ws, day, dict(REVISIONS, **{"oak-decode": "6"}))
        seal(ws, day)
    doc = survey.floor(ws, CASE)["doc"]
    d = doc["change"]["data"]
    assert d["rollouts"] == [{"id": f"{first}/oak-decode", "day": first,
                              "deployment": "oak-decode", "since": BEFORE[-1], "from": "4",
                              "to": "6", "steps": 2}]
    assert d["series_changes"] == [] and d["pod_starts"] == []
    assert d["seen"] == 1 and d["words"] == "1 change seen near the start"
    assert doc["change"]["not_known"] == []
    rolled = fact(doc, "change", f"Deployment oak-decode rolled out by {first}")
    assert rolled["value"] == "6"
    assert rolled["file"].endswith(f"snapshots/{first}/cluster-config/{NS}/deployments.json")
    assert fact(doc, "change", "Deployment oak-decode: revision steps")["value"] == 2
    assert not [f for f in facts_of(doc, "change") if second in f["what"]
                and "rolled out" in f["what"]]
    assert_fields(doc, "change")
    assert_cites(doc, ["change"], study(ws))


def test_change_says_rollouts_are_not_known_with_no_deployments_json(ws):
    """A window day with no deployments.json is not a day with no rollout:
    that day, and the day after it (nothing to compare with), are not
    known; a Deployment with no revision on one side is not known either."""
    first, second = FLAGGED
    (ws / "snapshots" / first / "cluster-config" / NS / "deployments.json").unlink()
    seal(ws, first)
    _deployments(ws, BEFORE[-1], dict(REVISIONS, **{"oak-prefill": None}))
    seal(ws, BEFORE[-1])
    doc = survey.floor(ws, CASE)["doc"]
    d = doc["change"]["data"]
    assert d["rollouts"] == [] and d["seen"] == 0
    whats = {n["what"]: n["why"] for n in doc["change"]["not_known"]}
    assert whats[f"Deployment rollouts on {first}"] == "not found in the snapshot"
    assert whats[f"Deployment rollouts on {second}"].startswith(
        f"the revisions on {first} are not known")
    assert whats[f"Deployment oak-prefill rollouts on {BEFORE[-1]}"].startswith(
        "no revision annotation")
    assert d["words"].startswith("no change seen near the start in the parts read")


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


def test_a_floor_made_in_a_workspace_path_with_a_nul_is_due_again(ws):
    """A damaged floor.json whose workspace holds a NUL character: the path
    can't be resolved, so the floor runs again instead of crashing (#516)."""
    case = store.LocalWorkQueue(ws).get(CASE)
    survey.floor(ws, CASE)
    path = survey.floor_path(ws, CASE)
    doc = json.loads(path.read_text())
    doc["workspace"] = "\x00x"
    path.write_text(json.dumps(doc))
    assert "has moved" in survey.floor_due(ws, case)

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
    # A verdict that names no router is "not known", never "no router".
    assert m["data"]["epps_in_use"] == {} and m["data"]["routers_changed"] is None
    assert {u["what"] for u in m["not_known"]} >= {f"the routers in use on {x}" for x in DAYS}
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


# --------------------------------------------------------------------------- #
# Not read is not known, never 0 (a series saved on some days only)
# --------------------------------------------------------------------------- #


def _drop(ws: Path, day: str, folder: str) -> None:
    """The day's saved series of one metric is gone (not saved that day)."""
    shutil.rmtree(ws / "snapshots" / day / "series" / folder)
    seal(ws, day)


def _unknown(doc: Mapping[str, Any], section: str) -> dict[str, str]:
    return {u["what"]: u["why"] for u in doc[section]["not_known"]}


def test_load_and_mix_share_on_a_day_the_router_series_is_not_saved(ws):
    """The router's request series is not saved on the first flag day: no
    share is made up for that day (never 0.0), the day is named as not
    known, and the flag days' share comes from the day read."""
    _drop(ws, FLAGGED[0], "llm_d_epp_request_total")
    doc = survey.check(ws, CASE, "load-and-mix", opts=survey.Options(label="priority"))["doc"]
    sh = doc["load_and_mix"]["data"]["share_by"]
    assert FLAGGED[0] not in sh["days"] and sh["days"][FLAGGED[1]] == {"0": 0.5, "1": 0.5}
    assert sh["before"] == {"0": 0.75, "1": 0.25} and sh["after"] == {"0": 0.5, "1": 0.5}
    assert "not saved" in _unknown(doc, "load_and_mix")[f"shares on {FLAGGED[0]}"]
    assert_cites(doc, ["load_and_mix"], study(ws))


def test_onset_on_a_flag_day_the_measure_is_not_saved(ws):
    """The measure is not saved on the first flag day: no '0 hours higher'
    or '0 hours lower' for it, a not_known entry, and the count of hours
    read (0) as a fact."""
    _drop(ws, FLAGGED[0], ITL + "_bucket")
    doc = survey.floor(ws, CASE)["doc"]
    d = doc["onset"]["data"]
    day = FLAGGED[0]
    assert d["hours_higher_count"][day] is None and d["hours_lower_count"][day] is None
    assert d["hours_read_count"] == {day: 0, FLAGGED[1]: 24}
    assert d["hours_off_count"][day] is None and d["hours_off_count"][FLAGGED[1]] == 24
    whats = [f["what"] for f in facts_of(doc, "onset")]
    assert not [w for w in whats if w.startswith(f"hours on {day} with") and "quarter" in w]
    assert fact(doc, "onset", f"hours on {day} with {ITL} read")["value"] == 0
    assert f"hours on {day} against the same hour before" in _unknown(doc, "onset")
    assert_cites(doc, ["onset"], study(ws))


def _shared(ws: Path) -> None:
    """A second made-up pool `elm` in the same namespace: the pool's servers
    are told apart only by its server label (model_name), in its series."""
    import yaml
    cl = yaml.safe_load((ws / "cluster.yaml").read_text(encoding="utf-8"))
    cl["pools"].append({"id": "elm", "namespace": NS, "inference_pool": "elm-pool"})
    (ws / "cluster.yaml").write_text(yaml.safe_dump(cl), encoding="utf-8")
    for day in DAYS:
        p = ws / "snapshots" / day / "snapshot.json"
        doc = json.loads(p.read_text(encoding="utf-8"))
        for pl in doc["pools"]:
            pl.setdefault("variables", {})["server_label"] = {"name": "model_name", "value": "m"}
        p.write_text(json.dumps(doc), encoding="utf-8")
        seal(ws, day)


def test_change_shared_namespace_a_day_with_no_server_series_makes_up_no_node_move(ws):
    """Sharing its namespace, the pool's pods are known only from its
    series. With that series not saved on the day before the window, the
    window's first day has no "day before" to compare nodes with: no node
    move is made up, and the comparison is named as not known."""
    _shared(ws)
    _drop(ws, BEFORE[0], ITL + "_bucket")
    doc = survey.floor(ws, CASE)["doc"]
    d = doc["change"]["data"]
    assert d["node_moves"] == [] and d["seen"] == 0
    unknown = _unknown(doc, "change")
    assert "not known" in unknown[f"node moves on {BEFORE[1]}"]
    assert d["parts_not_read"] == len(unknown) and "in the parts read" in d["words"]
    assert_cites(doc, ["change"], study(ws))


def test_change_shared_namespace_a_day_with_no_server_series_is_not_a_day_of_no_events(ws):
    """The series is not saved on the first window day, which has a Warning
    on one of the pool's servers: that day's pod events, restarts and node
    moves are not known (not "none"), and the next day makes up no move."""
    _shared(ws)
    day = BEFORE[1]
    sf.events_json(ws, [{"metadata": {"name": "ev-1"}, "type": "Warning", "reason": "BackOff",
                         "involvedObject": {"kind": "Pod", "name": "oak-decode-2"},
                         "lastTimestamp": sf.stamp(day, "23:01:00"), "message": "back-off"}],
                   day)
    _drop(ws, day, ITL + "_bucket")
    doc = survey.floor(ws, CASE)["doc"]
    d = doc["change"]["data"]
    assert d["node_moves"] == [] and d["events"] == []
    unknown = _unknown(doc, "change")
    for what in (f"pod events on {day}", f"restarts, pod starts and node moves on {day}",
                 f"node moves on {FLAGGED[0]}"):
        assert what in unknown, (what, unknown)
    assert "in the parts read" in d["words"]


def test_change_lone_labelled_pool_reads_only_its_own_servers(ws):
    """A lone pool that declares a server_label may share its namespace with
    an InferencePool the owner did not pick (issue 530). Its pods come from
    its own series, as when it shares the namespace with a declared pool: a
    restart and an event of the other server in pods.json are not its own."""
    import yaml
    cl = yaml.safe_load((ws / "cluster.yaml").read_text(encoding="utf-8"))
    cl["pools"][0]["server_label"] = {"name": "model_name", "value": "m"}
    (ws / "cluster.yaml").write_text(yaml.safe_dump(cl), encoding="utf-8")
    day = FLAGGED[0]
    pods = {p: {"node": n, "restarts": 0} for p, _r, n in SPLIT}
    pods["other-srv-0"] = {"node": "node-x", "restarts": 3, "reason": "OOMKilled",
                           "finished": sf.stamp(day, "05:58:00"), "exit": 137}
    sf.pods_json(ws, pods, day)
    sf.events_json(ws, [{"metadata": {"name": "ev-3"}, "type": "Warning", "reason": "BackOff",
                         "involvedObject": {"kind": "Pod", "name": "other-srv-0"},
                         "lastTimestamp": sf.stamp(day, "05:59:00"), "message": "back-off"}],
                   day)
    seal(ws, day)
    doc = survey.floor(ws, CASE)["doc"]
    d = doc["change"]["data"]
    assert d["restarts"] == d["pod_starts"] == d["node_moves"] == d["events"] == []
    assert d["seen"] == 0
    assert_cites(doc, ["change"], study(ws))


def test_change_reads_events_on_a_day_with_no_pods_json(ws):
    day = FLAGGED[0]
    (ws / "snapshots" / day / "cluster-config" / NS / "pods.json").unlink()
    sf.events_json(ws, [{"metadata": {"name": "ev-2"}, "type": "Warning", "reason": "Unhealthy",
                         "involvedObject": {"kind": "Pod", "name": "oak-decode-2"},
                         "lastTimestamp": sf.stamp(day, "06:01:00"), "message": "probe"}], day)
    seal(ws, day)
    doc = survey.floor(ws, CASE)["doc"]
    d = doc["change"]["data"]
    assert [(e["reason"], e["object"]) for e in d["events"]] == [("Unhealthy", "Pod/oak-decode-2")]
    unknown = _unknown(doc, "change")
    assert f"pods on {day}" in unknown and f"pod events on {day}" in unknown
    assert d["seen"] == 1 and "in the parts read" in d["words"]
    assert_cites(doc, ["change"], study(ws))


def test_change_names_a_day_of_the_window_that_is_not_saved(ws):
    (ws / "snapshots" / BEFORE[1] / "snapshot.json").unlink()
    doc = survey.floor(ws, CASE)["doc"]
    d = doc["change"]["data"]
    assert _unknown(doc, "change").get(f"changes on {BEFORE[1]}") == \
        "no saved snapshot for this day"
    assert d["window"]["days_not_saved"] == [BEFORE[1]]
    assert d["seen"] == 0
    assert d["words"].startswith("no change seen near the start in the parts read")
    seen = fact(doc, "change", f"changes seen from {BEFORE[1]} to {FLAGGED[1]} in the parts read")
    assert seen["value"] == 0
    assert fact(doc, "change", "parts of the change check not read")["value"] == 1


def test_change_with_no_pods_json_before_the_window_says_node_moves_are_not_known(ws):
    (ws / "snapshots" / BEFORE[0] / "cluster-config" / NS / "pods.json").unlink()
    seal(ws, BEFORE[0])
    doc = survey.floor(ws, CASE)["doc"]
    assert "no pods.json" in _unknown(doc, "change")[f"node moves on {BEFORE[1]}"]
    assert doc["change"]["data"]["node_moves"] == []


def _server_rows(day: str, pods, *, end_s: float = 86400.0, slow: Iterable[str] = ()):
    """One day's ITL bucket rows for these servers (of SPLIT)."""
    rows = []
    for pod, role, _node in SPLIT:
        if pod in pods:
            is_slow = _slow(set(slow), pod, day)
            rows.extend(tf.histogram(day, _labels(pod, role), EDGES,
                                     lambda t, s=is_slow: SLOW if s(t) else FAST, end_s=end_s))
    return rows


def test_spread_names_a_known_server_not_read_on_the_flag_days(templates, tmp_path):
    """Three of four decode servers are slow; the fourth is still running
    (pods.json) but its series is not saved on the flag days. The scope is
    not "every server": it says one known server was not read."""
    slow = ("oak-decode-0", "oak-decode-2", "oak-decode-3")
    w = world(templates, tmp_path, "three-slow", slow=slow)
    for day in FLAGGED:
        tf.write_series(w, day, ITL + "_bucket", _server_rows(
            day, {p for p, _r, _n in SPLIT} - {"oak-decode-1"}, slow=slow))
        seal(w, day)
    doc = survey.floor(w, CASE)["doc"]
    d = doc["spread"]["data"]
    assert d["scope"] == "every server (of the 3 read; 1 more known server not read)"
    assert (d["read"], d["off"], d["not_read"]) == (3, 3, ["oak-decode-1"])
    assert d["off_only_nodes_count"] is None
    assert "pods.json lists it" in _unknown(doc, "spread")[f"{ITL} on server oak-decode-1"]
    assert fact(doc, "spread", "which servers are off")["value"] == d["scope"]
    assert_cites(doc, ["spread"], study(w))


def test_spread_with_no_pods_json_gives_no_node_count(ws):
    for day in FLAGGED:
        (ws / "snapshots" / day / "cluster-config" / NS / "pods.json").unlink()
        seal(ws, day)
    doc = survey.floor(ws, CASE)["doc"]
    d = doc["spread"]["data"]
    assert d["off"] == 2 and d["off_nodes_count"] is None and d["off_only_nodes_count"] is None
    whats = [f["what"] for f in facts_of(doc, "spread")]
    assert "nodes the off servers run on" not in whats
    assert "nodes that hold only off servers" in _unknown(doc, "spread")


REQ = "vllm:request_success_total"


def _requests(ws: Path, day: str, pods, *, end_s: float = 86400.0) -> None:
    tf.write_series(ws, day, "vllm_request_success_total", [
        tf.counter(day, _labels(pod, role), lambda t: 10.0, end_s=end_s)
        for pod, role, _node in SPLIT if pod in pods])
    seal(ws, day)


ALL = {p for p, _r, _n in SPLIT}


def test_onset_on_a_counter_with_servers_not_read_is_not_a_drop(ws):
    """Two servers still running have no request series on the flag days:
    the pool's sum is not known then, not 40% lower."""
    for day in FLAGGED:
        _requests(ws, day, ALL - {"oak-decode-0", "oak-decode-1"})
    doc = survey.floor(ws, CASE, metric=REQ)["doc"]
    d = doc["onset"]["data"]
    for day in FLAGGED:
        assert d["day_value"][day] is None and d["day_ratio"][day] is None
        assert d["hours_lower_count"][day] is None and d["hours_read_count"][day] == 0
        why = _unknown(doc, "onset")[f"{REQ} summed over the servers on {day}"]
        assert "oak-decode-0, oak-decode-1" in why
    assert d["first_hour_off"] is None
    assert d["day_value"]["before"] == pytest.approx(5998.0)


def test_load_and_mix_a_half_read_day_has_no_total(ws):
    """The request counter is saved only until noon on the first flag day:
    that day has no request total (never half of it), it is named as not
    known, and the flag days' numbers come from the day read whole."""
    day = FLAGGED[0]
    _requests(ws, day, ALL, end_s=12 * 3600)
    doc = survey.check(ws, CASE, "load-and-mix")["doc"]
    d = doc["load_and_mix"]["data"]
    assert d["days"][day]["requests"] is None
    assert d["days"][day]["prompt_tokens_per_request"] is None
    assert "12 of 24 hours not read" in _unknown(doc, "load_and_mix")[f"requests on {day}"]
    assert d["after"]["requests"] == d["before"]["requests"] == 144000.0
    assert d["same_load"] == "yes" and d["after"]["prompt_tokens_per_request"] == 500.0
    assert_cites(doc, ["load_and_mix"], study(ws))


def test_load_and_mix_servers_not_read_give_no_total(ws):
    for day in FLAGGED:
        _requests(ws, day, ALL - {"oak-decode-0", "oak-decode-1"})
    doc = survey.check(ws, CASE, "load-and-mix")["doc"]
    d = doc["load_and_mix"]["data"]
    assert d["after"]["requests"] is None and d["ratio"]["requests"] is None
    assert d["same_load"] is None and d["after"]["prompt_tokens_per_request"] is None
    assert "oak-decode-0" in _unknown(doc, "load_and_mix")[f"requests on {FLAGGED[1]}"]
    assert "the same load before and after" not in [f["what"][:34] for f in
                                                    facts_of(doc, "load_and_mix")]


def test_load_and_mix_tokens_and_cache_read_over_part_of_a_day_give_no_ratio(ws):
    day = FLAGGED[0]
    tf.write_series(ws, day, "vllm_prompt_tokens_total", [
        tf.counter(day, _labels(pod, role), lambda t: 5000.0, end_s=12 * 3600)
        for pod, role, _node in SPLIT])
    tf.write_series(ws, day, "vllm_prefix_cache_hits_total", [
        tf.counter(day, _labels(pod, role), lambda t: 3000.0, end_s=12 * 3600)
        for pod, role, _node in SPLIT])
    seal(ws, day)
    doc = survey.check(ws, CASE, "load-and-mix")["doc"]
    d = doc["load_and_mix"]["data"]
    assert d["days"][day]["requests"] == 144000.0
    assert d["days"][day]["prompt_tokens_per_request"] is None
    assert d["days"][day]["uncached_prompt_share"] is None
    unknown = _unknown(doc, "load_and_mix")
    assert f"prompt tokens on {day}" in unknown and f"prefix cache hits on {day}" in unknown
    assert d["after"]["prompt_tokens_per_request"] == 500.0
    assert d["after"]["uncached_prompt_share"] == 0.4


def test_load_and_mix_share_with_one_router_not_saved_that_day(ws):
    """Two routers in use; one's rows are not saved on the last flag day.
    The share of the other alone is not the pool's: that day is skipped."""
    other = "oak-epp-decode"
    for day in DAYS:
        tf.write_verdict(ws, day, [EPP, other])
        rows = [tf.counter(day, tf.epp_labels(priority="0"), lambda t: 30.0),
                tf.counter(day, tf.epp_labels(priority="1"), lambda t: 10.0)]
        if day != FLAGGED[1]:
            rows += [tf.counter(day, tf.epp_labels(other, priority="0"), lambda t: 10.0),
                     tf.counter(day, tf.epp_labels(other, priority="1"), lambda t: 30.0)]
        tf.write_series(ws, day, "llm_d_epp_request_total", rows)
        seal(ws, day)
    doc = survey.check(ws, CASE, "load-and-mix")["doc"]
    sh = doc["load_and_mix"]["data"]["share_by"]
    assert FLAGGED[1] not in sh["days"]
    assert sh["after"] == {"0": 0.5, "1": 0.5} and sh["change"] == {"0": 0.0, "1": 0.0}
    assert other in _unknown(doc, "load_and_mix")[f"shares on {FLAGGED[1]}"]


def _router_rows(ws: Path, per_day: Mapping[str, Mapping[Optional[str], float]]) -> None:
    """The router's request series per day: priority value (None: a series
    with no priority label) -> requests a step."""
    for day, per in per_day.items():
        rows = [tf.counter(day, tf.epp_labels() if v is None else tf.epp_labels(priority=v),
                           lambda t, n=n: n) for v, n in per.items()]
        tf.write_series(ws, day, "llm_d_epp_request_total", rows)
        seal(ws, day)


#: Steps in a made-up day's counter (the first point is its start).
_RISES = 86400 // 30 - 1


def test_load_and_mix_share_with_series_that_have_no_label(ws):
    """Some router series have no priority label. Their requests stay in
    the total as "no label" (never a tier called "None"), facts say how many
    there were, and the value whose share changed most is a real one even
    when the unlabelled share moved more."""
    before = {"0": 30.0, "1": 10.0, None: 40.0}
    after = {"0": 35.0, "1": 25.0, None: 20.0}
    _router_rows(ws, {d: (after if d in FLAGGED else before) for d in DAYS})
    doc = survey.check(ws, CASE, "load-and-mix", opts=survey.Options(label="priority"))["doc"]
    sh = doc["load_and_mix"]["data"]["share_by"]
    assert all("None" not in day for day in sh["days"].values())
    assert sh["before"] == {"0": 0.375, "1": 0.125, "no label": 0.5}
    assert sh["after"] == {"0": 0.4375, "1": 0.3125, "no label": 0.25}
    assert sh["change"]["no label"] == -0.25 and sh["most_changed"] == "1"
    assert sh["no_label_key"] == "no label"
    assert sh["no_label_requests"] == {d: int((after if d in FLAGGED else before)[None]
                                              * _RISES) for d in DAYS}
    total = int(2 * 40 * _RISES + 2 * 20 * _RISES)
    assert sh["no_label_requests_total"] == total
    assert fact(doc, "load_and_mix", "requests with no priority label on the days read"
                )["value"] == total
    assert fact(doc, "load_and_mix", f"requests with no priority label on {FLAGGED[0]}"
                )["value"] == 20 * _RISES
    assert fact(doc, "load_and_mix", "the priority value whose share changed most"
                )["value"] == "1"
    why = _unknown(doc, "load_and_mix")[f"the priority of {total} requests on the days read"]
    assert "no priority label" in why and "'no label'" in why
    assert doc["not_cited"] == []
    assert_cites(doc, ["load_and_mix"], study(ws))


def test_load_and_mix_share_keeps_real_none_and_no_label_values_apart(ws):
    """Real priority values spelled "None" and "no label", and series with
    no priority label: three groups. The unlabelled group's key is
    "(no label)", and a fact says so."""
    _router_rows(ws, {d: {"None": 10.0, "no label": 10.0, None: 20.0} for d in DAYS})
    doc = survey.check(ws, CASE, "load-and-mix", opts=survey.Options(label="priority"))["doc"]
    sh = doc["load_and_mix"]["data"]["share_by"]
    assert sh["days"][FLAGGED[0]] == {"(no label)": 0.5, "None": 0.25, "no label": 0.25}
    assert sh["no_label_key"] == "(no label)"
    assert sh["no_label_requests_total"] == 4 * 20 * _RISES
    assert fact(doc, "load_and_mix", "the key for requests with no priority label"
                )["value"] == "(no label)"
    assert sh["most_changed"] in ("None", "no label")
    assert doc["not_cited"] == []
    assert_cites(doc, ["load_and_mix"], study(ws))


def test_load_and_mix_share_counts_a_null_label_value_as_no_label(ws):
    """A hand-made file with a JSON null as the priority value: those
    requests stay in the total, in the "no label" group, not dropped."""
    for d in DAYS:
        rows = [tf.counter(d, tf.epp_labels(priority="0"), lambda t: 30.0),
                tf.counter(d, dict(tf.epp_labels(), priority=None), lambda t: 10.0)]
        tf.write_series(ws, d, "llm_d_epp_request_total", rows)
        seal(ws, d)
    doc = survey.check(ws, CASE, "load-and-mix", opts=survey.Options(label="priority"))["doc"]
    sh = doc["load_and_mix"]["data"]["share_by"]
    assert sh["days"][FLAGGED[0]] == {"0": 0.75, "no label": 0.25}
    assert sh["no_label_requests_total"] == 4 * 10 * _RISES
    assert sh["most_changed"] == "0"
    assert doc["not_cited"] == []
    assert_cites(doc, ["load_and_mix"], study(ws))


def test_load_and_mix_share_with_every_series_labelled_has_no_no_label_note(ws):
    doc = survey.check(ws, CASE, "load-and-mix")["doc"]
    sh = doc["load_and_mix"]["data"]["share_by"]
    assert "no_label_requests" not in sh and "no label" not in sh["after"]
    assert not [f for f in facts_of(doc, "load_and_mix") if "no priority label" in f["what"]]


@pytest.mark.parametrize("entry", [
    {"epps_in_use": [], "epp_rules_stopped": True, "traffic_status": "unknown"}, None])
def test_measurement_a_day_with_no_router_named_is_not_a_router_change(ws, entry):
    day = FLAGGED[1]
    p = ws / "snapshots" / day / "verdict" / "summary.json"
    p.write_text(json.dumps({"pools": {POOL: entry} if entry else {}}), encoding="utf-8")
    seal(ws, day)
    doc = survey.check(ws, CASE, "measurement")["doc"]
    d = doc["measurement"]["data"]
    assert day not in d["epps_in_use"] and d["routers_changed"] == "no"
    assert f"the routers in use on {day}" in _unknown(doc, "measurement")


def test_measurement_counts_hours_some_servers_were_not_read(ws):
    """Three of the four decode servers have no reading after noon on the
    last flag day: those 12 hours are not read, not 0."""
    day = FLAGGED[1]
    rows = _server_rows(day, {"oak-decode-0", "oak-decode-1", "oak-decode-2"}, end_s=12 * 3600)
    rows += _server_rows(day, {"oak-decode-3", "oak-prefill-0"}, slow={"oak-decode-3"})
    tf.write_series(ws, day, ITL + "_bucket", rows)
    seal(ws, day)
    doc = survey.check(ws, CASE, "measurement")["doc"]
    d = doc["measurement"]["data"]
    assert d["measure_hours_not_read"][day] == 12 and d["measure_hours_not_read"][FLAGGED[0]] == 0
    assert d["measure_servers_not_read"][day] == ["oak-decode-0", "oak-decode-1", "oak-decode-2"]
    assert f"{ITL} from every server on {day}" in _unknown(doc, "measurement")
    assert_cites(doc, ["measurement"], study(ws))

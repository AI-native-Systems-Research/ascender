"""Issue #92: a which-pool item (unmapped-epp, possible-new-pool) ends once a
later day's traffic check places its InferencePools.

Since router facts Step 0, a pods-form day places a new InferencePool with
its pool by rule b or c and keeps it (carried) in the day's verdict and its
frozen carry, not in cluster.yaml. Pick-up reads cluster.yaml only, so the
old item stayed open and kept asking. The tick now closes it
(ascender/changes/placed.py), as it closes a traffic-stop item that is over.

Every name, day and number here is made up (maple, maple-serving, maple-g1);
no test reads real data or a real workspace.

The made-up cluster: pool maple in namespace maple-serving names
InferencePools maple-production and maple-production-decode, and has no
server label. No other pool is in that namespace. On D1 each of the two
InferencePools has its own router. On D2 two new InferencePools, maple-g1
and maple-g1-decode, take over; the old two carry nothing.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from ascender import cluster_pickup, inbox, standing_rule
from ascender.changes import placed
from ascender.changes import pools as change_pools
from detectors.core import scope, timing, traffic

D0, D1, D2, D3 = "2026-11-15", "2026-11-16", "2026-11-17", "2026-11-18"
NS = "maple-serving"
RS = "6fd477d685"
AT = "2026-11-18T06:00:00Z"
OLD = ("maple-production", "maple-production-decode")
NEW = ("maple-g1", "maple-g1-decode")

CLUSTER = {
    "cluster_id": "c1",
    "prometheus": {"url": "http://127.0.0.1:9", "token_file": "/nonexistent/token"},
    "pools": [{"id": "maple", "namespace": NS, "model": "m-1", "expected_servers": 4,
               "inference_pool": list(OLD)}],
    "epps": [{"name": "maple-epp", "pool": "maple", "role": "active"},
             {"name": "maple-epp-decode", "pool": "maple", "role": "active"}],
}

#: (router Deployment, pod suffix, InferencePool, requests that day, ready servers)
ROUTERS_D1 = (("maple-epp", "4njlx", "maple-production", 600.0, 2),
              ("maple-epp-decode", "x2k9q", "maple-production-decode", 400.0, 2))
ROUTERS_D2 = (("maple-g1-epp", "t5vhr", "maple-g1", 600.0, 2),
              ("maple-g1-epp-decode", "m7wpz", "maple-g1-decode", 400.0, 2))


def _vector(rows, moment):
    epoch = timing.RunMoment.of(moment).epoch
    return {"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": dict(m), "value": [epoch, str(v)]} for m, v in rows]}}


def _check(cluster, routers, carry):
    """The pods-form traffic check for one day of routers (no app label)."""
    moment = timing.moment_for_day(D1)
    per_pod, ready = [], []
    for dep, sfx, ip, req, n in routers:
        pod = f"{dep}-{RS}-{sfx}"
        per_pod.append(({"namespace": NS, "pod": pod, traffic.MODEL_LABEL: "m-1"}, req))
        ready.append(({"__name__": "llm_d_epp_ready_endpoints", "namespace": NS, "pod": pod,
                       "name": ip}, n))
    return traffic.check_traffic(cluster, _vector(per_pod, moment),
                                 [_vector([], moment), _vector(ready, moment)],
                                 form="pods", carry=carry)


def _things(tmp_path: Path, result: dict) -> list[str]:
    folder = tmp_path / "things"
    (folder / "verdict").mkdir(parents=True, exist_ok=True)
    (folder / "verdict" / "summary.json").write_text(
        json.dumps({"cluster_checks": {"traffic": result}}))
    return sorted(change_pools.pool_facts(folder)["things"])


@pytest.fixture
def takeover():
    """D2's traffic check: the two new InferencePools take over from D1's."""
    cluster = scope.cluster_from_dict(CLUSTER)
    d1 = _check(cluster, ROUTERS_D1, None)
    return _check(cluster, ROUTERS_D2, traffic.carry_of(d1, None, D2, from_day=D1))


# --------------------------------------------------------------------------- #
# #38's case: no item at all on the takeover day
# --------------------------------------------------------------------------- #


def test_two_new_inference_pools_that_take_over_are_placed_by_rule_b(takeover, tmp_path):
    rows = {r["name"]: r for r in takeover["cluster"]["inference_pools"]}
    for ip in NEW:
        assert (rows[ip]["pool"], rows[ip]["rule"]) == ("maple", "b"), rows[ip]["why"]
    for ip in OLD:
        assert rows[ip]["rule"] == "a" and not rows[ip]["traffic"]
    things = _things(tmp_path, takeover)
    # No which-pool item. The new routers do show as the pool's new EPPs.
    assert [t for t in things if t.split(":")[0] in placed.KINDS] == []
    assert things == ["active-epp-changed:maple/maple-g1-epp",
                      "active-epp-changed:maple/maple-g1-epp-decode"]
    assert not takeover["pools"]["maple"].get("epp_rules_stopped")
    assert not takeover["pools"]["maple"].get("provisional")


# --------------------------------------------------------------------------- #
# The tick's closer
# --------------------------------------------------------------------------- #


@pytest.fixture
def ws(tmp_path):
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(yaml.safe_dump(CLUSTER, sort_keys=False))
    return w


def _summary(ws: Path, day: str, cluster_block: dict) -> None:
    p = ws / "snapshots" / day / "verdict" / "summary.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"cluster_checks": {"traffic": {"cluster": cluster_block}}}))


def _legacy_day(ws: Path, day: str = D1) -> None:
    """An old-form day: one new EPP reports both new InferencePools."""
    _summary(ws, day, {"inputs": {"traffic": "ok", "epp_pools": "ok"},
                       "epps": [{"namespace": NS, "name": "maple-g1-epp",
                                 "display": "maple-g1-epp", "inference_pools": list(NEW),
                                 "traffic": 1000.0}]})


def _item(ws: Path, thing: dict, day: str = D1) -> str:
    key = [thing["kind"], *thing["key"]]
    path, _ = inbox.write_item(
        ws, day=day, kind="pool-change", key=key, title=f"{thing['kind']} ({day})",
        body="(test)", choices=[{"choice": "declare", "means": "declare"}], cluster_id="c1",
        pool_id="_cluster", refs=[f"changes/{day}.json"], created_by="ascender changes")
    iid = path.stem
    ch = ws / "changes" / f"{day}.json"
    ch.parent.mkdir(exist_ok=True)
    doc = json.loads(ch.read_text()) if ch.is_file() else {"inbox": [], "pools": {"new": []}}
    doc["inbox"].append({"item_id": iid, "key": key})
    doc["pools"]["new"].append(dict(thing))
    ch.write_text(json.dumps(doc))
    return iid


UNMAPPED = {"kind": "unmapped-epp", "key": [NS, "maple-g1-epp"], "pool_id": "_cluster",
            "namespace": NS, "epp": "maple-g1-epp"}


def _new_pool(ip: str = "maple-g1") -> dict:
    return {"kind": "possible-new-pool", "key": [NS, ip], "pool_id": "_cluster",
            "namespace": NS, "inference_pool": ip, "epps": [f"{ip}-epp"]}


def _state(ws: Path, iid: str) -> str:
    return inbox.status(ws, inbox.find_item(ws, iid))


def _result(ws: Path, iid: str) -> str:
    return inbox.handled(ws)[iid]["result"]


def _rows(rule="b", pool="maple", names=NEW, inputs="ok", **extra):
    return {"inputs": {"traffic": inputs, "epp_pools": "ok"},
            "inference_pools": [{"namespace": NS, "name": n, "pool": pool, "rule": rule,
                                 "why": f"made-up {rule}", "placed_on": D2, **extra}
                                for n in names]}


def test_an_unmapped_epp_item_ends_once_a_later_day_places_its_inference_pools(ws, takeover):
    _legacy_day(ws)
    iid = _item(ws, UNMAPPED)
    _summary(ws, D2, takeover["cluster"])
    assert placed.end_placed_items(ws, D2, AT) == [iid]
    assert _state(ws, iid) == "handled"
    res = _result(ws, iid)
    assert res.startswith(f"not needed: on {D2} the traffic check placed")
    assert "maple-g1 (rule b)" in res and "maple-g1-decode (rule b)" in res
    assert res.endswith("with pool maple")
    assert inbox.handled(ws)[iid]["by"] == placed.BY
    assert placed.end_placed_items(ws, D2, AT) == []


def test_then_pick_up_has_nothing_left_to_ask(ws, takeover):
    _legacy_day(ws)
    iid = _item(ws, UNMAPPED)
    _summary(ws, D2, takeover["cluster"])
    standing_rule.turn_on(ws, who="Avery", environ={})
    before = (ws / "cluster.yaml").read_text()
    assert [a["item"] for a in cluster_pickup.pick_up(ws, dry_run=True, out=lambda s: None)
            ["asked"]] == [iid]
    placed.end_placed_items(ws, D2, AT)
    doc = cluster_pickup.pick_up(ws, out=lambda s: None)
    assert doc["asked"] == [] and doc["done"] == []
    assert (ws / "cluster.yaml").read_text() == before


def test_a_possible_new_pool_item_ends_too(ws):
    iid = _item(ws, _new_pool())
    _summary(ws, D2, _rows(rule="c", names=("maple-g1",)))
    assert placed.end_placed_items(ws, D2, AT) == [iid]
    assert "maple-g1 (rule c)" in _result(ws, iid)


def test_a_carried_placement_names_the_day_and_rule_that_placed_it(ws):
    iid = _item(ws, UNMAPPED)
    _legacy_day(ws)
    _summary(ws, D3, _rows(rule="carried", why="placed in pool maple by rule b on " + D2))
    assert placed.end_placed_items(ws, D3, AT) == [iid]
    assert f"maple-g1 (carried: placed in pool maple by rule b on {D2})" in _result(ws, iid)


def test_rule_a_from_cluster_yaml_counts(ws):
    iid = _item(ws, _new_pool())
    _summary(ws, D2, _rows(rule="a", names=("maple-g1",)))
    assert placed.end_placed_items(ws, D2, AT) == [iid]


@pytest.mark.parametrize("cluster_block", [
    _rows(rule="d", pool=None),
    _rows(rule="waiting", pool=None),
    _rows(inputs="error: made-up"),
    {"inputs": {"traffic": "ok", "epp_pools": "ok"},
     "inference_pools": _rows()["inference_pools"][:1]},
    {"inputs": {"traffic": "ok", "epp_pools": "ok"},
     "inference_pools": [_rows()["inference_pools"][0],
                         _rows(pool="birch")["inference_pools"][1]]},
    {"inputs": {"traffic": "ok", "epp_pools": "ok"}, "epps": []},
], ids=["rule-d", "waiting", "inputs-not-read", "one-of-two-placed", "two-pools",
        "legacy-day-no-rows"])
def test_an_item_whose_inference_pools_are_not_all_placed_with_one_pool_stays_open(
        ws, cluster_block):
    _legacy_day(ws)
    iid = _item(ws, UNMAPPED)
    _summary(ws, D2, cluster_block)
    assert placed.end_placed_items(ws, D2, AT) == []
    assert _state(ws, iid) == "open"


def test_an_item_still_rule_d_on_a_real_later_day_stays_open(ws):
    """Three new InferencePools for two that stopped: the pairing guard
    places none of them (rule d)."""
    cluster = scope.cluster_from_dict(CLUSTER)
    d1 = _check(cluster, ROUTERS_D1, None)
    d2 = _check(cluster, ROUTERS_D2 + (("maple-g2-epp", "x9z8w", "maple-g2", 100.0, 1),),
                traffic.carry_of(d1, None, D2, from_day=D1))
    assert {r["name"]: r["rule"] for r in d2["cluster"]["inference_pools"]}["maple-g1"] == "d"
    _legacy_day(ws)
    iid = _item(ws, UNMAPPED)
    _summary(ws, D2, d2["cluster"])
    assert placed.end_placed_items(ws, D2, AT) == []
    assert _state(ws, iid) == "open"


def test_an_item_the_owner_answered_is_left_alone(ws):
    _legacy_day(ws)
    iid = _item(ws, UNMAPPED)
    ans = inbox.answer_path(ws, iid)
    ans.parent.mkdir(parents=True, exist_ok=True)
    ans.write_text("choice: declare\n")
    _summary(ws, D2, _rows())
    assert placed.end_placed_items(ws, D2, AT) == []
    assert _state(ws, iid) == "answered"


def test_an_item_of_the_same_or_a_later_day_is_left_alone(ws):
    _legacy_day(ws, D2)
    iid = _item(ws, UNMAPPED, day=D2)
    _summary(ws, D2, {**_rows(), "epps": [{"namespace": NS, "name": "maple-g1-epp",
                                           "display": "maple-g1-epp",
                                           "inference_pools": list(NEW)}]})
    _summary(ws, D0, _rows())
    assert placed.end_placed_items(ws, D2, AT) == []
    assert placed.end_placed_items(ws, D0, AT) == []
    assert _state(ws, iid) == "open"


def test_the_tick_closes_the_item_and_says_so(tmp_path, monkeypatch):
    """Through `tick.run`, on the made-up phase 3 workspace: pine's new
    InferencePool pine-g1 is placed by rule b on the later day."""
    import phase3_fakes as fk
    from ascender import tick, unattended
    from ascender.snapshot import manifest
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = fk.write_workspace(tmp_path / "ws")
    ns = fk.NS["pine"]
    iid = _item(w, {"kind": "possible-new-pool", "key": [ns, "pine-g1"], "pool_id": "_cluster",
                    "namespace": ns, "inference_pool": "pine-g1", "epps": ["pine-g1-epp"]},
                day=D1)
    snap = fk.write_day(w, D2)
    p = snap / "verdict" / "summary.json"
    doc = json.loads(p.read_text())
    doc["cluster_checks"]["traffic"]["cluster"].update(
        inputs={"traffic": "ok", "epp_pools": "ok"},
        inference_pools=[{"namespace": ns, "name": "pine-g1", "pool": "pine", "rule": "b",
                          "why": "made-up b", "placed_on": D2}])
    p.write_text(json.dumps(doc))
    rec = json.loads((snap / "snapshot.json").read_text())
    rec["files"] = manifest.fingerprints(snap)
    (snap / "snapshot.json").write_text(json.dumps(rec, sort_keys=True))
    lines: list[str] = []
    tick.run(w, snapshots=[D2], at=AT, out=lines.append)
    assert _state(w, iid) == "handled"
    assert _result(w, iid) == (f"not needed: on {D2} the traffic check placed InferencePool "
                               "pine-g1 (rule b) with pool pine")
    assert any("1 which-pool question of an earlier day closed" in line for line in lines)


def test_other_pool_change_kinds_are_left_to_pick_up(ws):
    iid = _item(ws, {"kind": "server-in-no-pool", "key": [NS, "x"], "pool_id": "_cluster",
                     "namespace": NS, "inference_pool": "maple-g1"})
    _summary(ws, D2, _rows(names=("maple-g1",)))
    assert placed.end_placed_items(ws, D2, AT) == []
    assert _state(ws, iid) == "open"

"""Phase 1 "Done when": a test with made-up data shows that a traffic move
stops the EPP rules in all three detectors. The made-up three-pool cluster
(tests/made_up_cluster.py) through the real runner and the real tools, on
a day whose traffic moved (made_up_cluster.EPPS_MOVED). No real data, no
network, no token.

Since decision C4 (Nov 20) a move the loop can follow is not a stop: the
loop uses the new EPP and asks you to confirm. The EPP rules stop only when
it cannot tell which EPP serves the pool. So this day has both kinds:

- alpha's traffic moves from its active EPP to its spare. Every detector
  follows it (adapted), asks its EPP questions of the spare, never of the
  old EPP, and reports the change. Nothing stops.
- gamma's traffic moves to a new EPP that reports no InferencePool. No
  detector can tell which pool it serves, so every detector stops gamma's
  EPP rules: the rule pack stops each rule with an EPP question, the peer
  group treats EPP inputs as missing, and headroom skips its EPP entries.
- beta, which shares alpha's namespace, does not move and is not touched.
"""
from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

import made_up_cluster as mu
from ascender import detect
from ascender.recorder import lists

DETECTORS = lists.DEFAULT_DETECTORS
EPP_MATCHER = re.compile(r'app_kubernetes_io_name\s*=~?\s*"')
STOP_WORDS = "EPP rules are stopped"


@pytest.fixture(scope="module")
def moved(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    try:
        for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH"):
            mp.delenv(name, raising=False)
        mp.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
        tmp = tmp_path_factory.mktemp("made-up-move")
        ws = tmp / "ws"
        snap = mu.build(ws, DETECTORS, tmp / "discover", epps=mu.EPPS_MOVED)
        summary, _ = detect.run_detect(workspace=ws, snapshot=snap)
        asked = mu.discover_questions(ws, snap, tmp / "asked", every=True)
        return {"summary": summary, "asked": asked}
    finally:
        mp.undo()


def _doc(rec):
    return json.loads(Path(rec["output"]).read_text())


def _docs(moved, pid):
    return {tool: _doc(rec) for tool, rec in moved["summary"]["pools"][pid]["detectors"].items()}


def test_every_tool_ran_for_every_pool_with_every_reply_there(moved):
    s = moved["summary"]
    assert s["pools_run"] == mu.POOLS and s["problems"] == []
    for pid in mu.POOLS:
        for tool, rec in s["pools"][pid]["detectors"].items():
            assert rec["outcome"] == detect.OUTCOME_OUTPUT, (pid, tool, rec["note"])
            assert rec["matches_cluster_check"] is True, (pid, tool)
            assert mu.not_recorded(_doc(rec)) == set(), (pid, tool)


def test_a_move_the_loop_can_follow_is_followed_in_all_three(moved):
    s = moved["summary"]
    alpha = s["pools"]["alpha"]
    assert (alpha["traffic_status"], alpha["epps_in_use"], alpha["epp_rules_stopped"]) == \
        ("adapted", ["alpha-epp-v1"], False)
    for tool, doc in _docs(moved, "alpha").items():
        t = doc["header"]["traffic"]
        assert (t["status"], t["epps"], t["epp_rules_stopped"]) == \
            ("adapted", ["alpha-epp-v1"], False), tool
        assert "active EPP changed from alpha-epp-v2 to alpha-epp-v1" in t["changes"], tool
        assert STOP_WORDS not in json.dumps(doc), tool
        epp_questions = [q for q in moved["asked"]["alpha"][tool] if EPP_MATCHER.search(q)]
        assert epp_questions, tool
        assert all("alpha-epp-v1" in q for q in epp_questions
                   if "shared-serving" in q), (tool, epp_questions[:2])
        assert not [q for q in moved["asked"]["alpha"][tool] if "alpha-epp-v2" in q], tool
    messages = [c["message"] for c in s["changes"]]
    assert any(m.startswith("alpha: active EPP changed from alpha-epp-v2 to alpha-epp-v1")
               for m in messages), messages


def test_a_move_the_loop_cannot_follow_stops_the_epp_rules_in_all_three(moved):
    s = moved["summary"]
    gamma = s["pools"]["gamma"]
    assert (gamma["traffic_status"], gamma["epp_rules_stopped"]) == ("unknown", True)
    docs = _docs(moved, "gamma")
    for tool, doc in docs.items():
        t = doc["header"]["traffic"]
        assert (t["status"], t["epps"], t["epp_rules_stopped"]) == ("unknown", [], True), tool
        assert any("gamma-epp-x" in r and "cannot be told" in r for r in t["reasons"]), tool
        assert f"{STOP_WORDS} for pool gamma" in json.dumps(doc), tool
        epp_questions = [q for q in moved["asked"]["gamma"][tool] if EPP_MATCHER.search(q)]
        assert epp_questions == [], (tool, epp_questions[:2])
    # Rule pack: each rule with an EPP question is stopped, and says why.
    stopped = [v["id"] for v in docs["rule_pack"]["verdicts"]
               if v["verdict"] == "stopped" and STOP_WORDS in v["explain"]]
    assert len(stopped) >= 10
    # Peer group: EPP inputs are missing, never a "headroom" verdict.
    assert docs["peer_group"]["trust"]["epp_rules_stopped"] is True
    # Headroom: its EPP entries are skipped.
    assert [x["entry_id"] for x in docs["headroom"]["skipped"] if STOP_WORDS in x["reason"]]
    assert [c["pool_id"] for c in s["changes"] if c["kind"] == "epp_rules_stopped"] == ["gamma"]


def test_the_pool_that_did_not_move_is_not_touched(moved):
    beta = moved["summary"]["pools"]["beta"]
    assert (beta["traffic_status"], beta["epps_in_use"], beta["epp_rules_stopped"]) == \
        ("ok", ["beta-epp-v5"], False)
    for tool, doc in _docs(moved, "beta").items():
        t = doc["header"]["traffic"]
        assert (t["status"], t["epps"], t["changes"]) == ("ok", ["beta-epp-v5"], []), tool
        assert STOP_WORDS not in json.dumps(doc), tool
        assert not [q for q in moved["asked"]["beta"][tool]
                    if "alpha-epp" in q or "gamma-epp" in q], tool

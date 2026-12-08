"""A made-up three-pool cluster through the real runner and the real tools,
from a made-up snapshot (tests/made_up_cluster.py). Always runs: no real
data, no network, no token.

alpha and beta share a namespace and serve different models; alpha has a
spare EPP; gamma's EPP carries no traffic; an undeclared EPP in another
namespace carries traffic.

Checked:
- every pool is kept apart in every detector: no question asked for one
  pool names another pool's EPPs, InferencePool, server label or servers;
  in the shared namespace every vLLM and GPU question names the pool's own
  servers; each pool has its own state and outputs, and each names its pool;
- each output names its pool's own model and never another pool's;
- the traffic stop for gamma (no EPP traffic) stops gamma's EPP rules in all
  three detectors, and only gamma's;
- the undeclared EPP is a possible new pool, reported and never watched;
- the shared --out layout and a what-if that leaves the state alone, on the
  made-up cluster too.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import sqlite3
from pathlib import Path

import pytest

import made_up_cluster as mu
from ascender import detect
from ascender.recorder import lists
from detectors.core import timing, traffic

DETECTORS = lists.DEFAULT_DETECTORS
SHARED = {"alpha", "beta"}
EPP_MATCHER = re.compile(r'app_kubernetes_io_name\s*=~?\s*"')


@pytest.fixture(scope="module")
def made_up(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    try:
        for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH"):
            mp.delenv(name, raising=False)
        mp.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
        tmp = tmp_path_factory.mktemp("made-up")
        ws = tmp / "ws"
        snap = mu.build(ws, DETECTORS, tmp / "discover")
        summary, path = detect.run_detect(workspace=ws, snapshot=snap)
        asked = mu.discover_questions(ws, snap, tmp / "asked", every=True)
        return {"ws": ws, "snap": snap, "summary": summary, "asked": asked, "tmp": tmp}
    finally:
        mp.undo()


def _recs(made_up, pid):
    return made_up["summary"]["pools"][pid]["detectors"]


def _doc(rec):
    return json.loads(Path(rec["output"]).read_text())


def test_every_tool_ran_for_every_pool_with_every_reply_there(made_up):
    s = made_up["summary"]
    assert s["pools_run"] == mu.POOLS and s["problems"] == []
    for pid in mu.POOLS:
        for tool, rec in _recs(made_up, pid).items():
            assert rec["outcome"] == detect.OUTCOME_OUTPUT, (pid, tool, rec["note"])
            assert rec["matches_cluster_check"] is True, (pid, tool)
            assert mu.not_recorded(_doc(rec)) == set(), (pid, tool)
    for pid, tools in made_up["asked"].items():
        assert set(tools) == set(detect.TOOLS) and all(len(q) >= 10 for q in tools.values()), pid


@pytest.mark.parametrize("doc", [
    {"replies_not_recorded": [{"label": "r/value[v]", "query": "x"}]},           # rule pack
    {"trust": {"replies_not_recorded": [{"label": "l", "query": "x"}]}},         # peer group
    {"replies_not_recorded": [{"query": "x", "needed_by": ["HL-001"]}]},         # headroom
], ids=["rule_pack", "peer_group", "headroom"])
def test_the_missing_reply_check_reads_every_tools_layout(doc):
    assert mu.not_recorded(doc) == {"x"}


def test_the_missing_reply_check_sees_each_tools_real_list(made_up):
    """On the real outputs: put one made-up question where each tool lists
    its missing replies, and the check must find it."""
    for pid in mu.POOLS:
        for tool, rec in _recs(made_up, pid).items():
            doc = _doc(rec)
            holder = doc["trust"] if tool == "peer_group" else doc
            assert isinstance(holder.get("replies_not_recorded"), list), (pid, tool)
            holder["replies_not_recorded"] = [{"query": "made_up_missing{x=\"1\"}"}]
            assert mu.not_recorded(doc) == {'made_up_missing{x="1"}'}, (pid, tool)


@pytest.mark.parametrize("pid", mu.POOLS)
def test_no_question_for_one_pool_names_another_pool(made_up, pid):
    others = set().union(*(mu.names_of(o) for o in mu.POOLS if o != pid))
    for tool, asked in made_up["asked"][pid].items():
        for q in asked:
            leaked = sorted(n for n in others if n in q)
            assert not leaked, (pid, tool, leaked, q)
    # ...and none of what each tool wrote for the pool names another pool.
    for tool, rec in _recs(made_up, pid).items():
        for q in mu.query_texts(_doc(rec)):
            assert not [n for n in others if n in q], (pid, tool, q)


@pytest.mark.parametrize("pid", sorted(SHARED))
def test_in_the_shared_namespace_every_server_question_names_the_pools_own_servers(made_up, pid):
    label = mu.SERVERS[pid][1]
    pods = mu.SERVERS[pid][2]
    shared = {q.query for q in traffic.traffic_questions(mu.MOMENT)}
    checked = 0
    for tool, asked in made_up["asked"][pid].items():
        for q in asked:
            if q in shared:
                continue          # cluster-wide on purpose (every namespace, no pool)
            if re.search(r"\bvllm:", q):
                assert f'llm_d_ai_guide="{label}"' in q, (pid, tool, q)
                checked += 1
            if "DCGM_" in q:
                assert all(p in q for p in pods), (pid, tool, q)
                checked += 1
    assert checked >= 20


@pytest.mark.parametrize("pid", mu.POOLS)
def test_each_pool_has_its_own_state_and_outputs(made_up, pid):
    ws = made_up["ws"]
    for tool, rec in _recs(made_up, pid).items():
        assert Path(rec["state"]) == ws / "tool-state" / pid / tool
        assert Path(rec["out"]) == ws / "runs" / "detect" / "snapshot" / pid / tool
        assert Path(rec["output"]).parent == Path(rec["out"]) / mu.DAY
        head = _doc(rec)["header"]
        assert (head["cluster_id"], head["pool_id"], head["tool"]) == ("madeup", pid, tool)
        assert head["traffic"]["pool_id"] == pid
    state = ws / "tool-state" / pid
    assert json.loads((state / "headroom" / "pool.json").read_text())["pool_id"] == pid
    con = sqlite3.connect(f"file:{state / 'peer_group' / 'peer_state.db'}?mode=ro", uri=True)
    try:
        owner = dict(con.execute("SELECT key, value FROM schema_meta"
                                 " WHERE key IN ('cluster_id', 'pool_id')").fetchall())
    finally:
        con.close()
    assert owner == {"cluster_id": "madeup", "pool_id": pid}
    line = json.loads((state / "rule_pack" / "history" / "runs.jsonl").read_text()
                      .splitlines()[-1])
    assert (line["cluster_id"], line["pool_id"]) == ("madeup", pid)


def test_gammas_traffic_stop_stops_only_gammas_epp_rules_in_all_three(made_up):
    s = made_up["summary"]
    assert (s["pools"]["gamma"]["traffic_status"], s["pools"]["gamma"]["epp_rules_stopped"]) == \
        ("unknown", True)
    want = {"alpha": ["alpha-epp-v2"], "beta": ["beta-epp-v5"], "gamma": []}
    for pid in mu.POOLS:
        stopped = pid == "gamma"
        for tool, rec in _recs(made_up, pid).items():
            doc = _doc(rec)
            t = doc["header"]["traffic"]
            assert (t["epp_rules_stopped"], t["epps"]) == (stopped, want[pid]), (pid, tool)
            text = json.dumps(doc)
            assert ("EPP rules are stopped for pool gamma" in text) is stopped, (pid, tool)
            assert "EPP rules are stopped" not in text or stopped, (pid, tool)
            # The questions: gamma asks no EPP question at all; the others do.
            epp_questions = [q for q in made_up["asked"][pid][tool] if EPP_MATCHER.search(q)]
            assert bool(epp_questions) is not stopped, (pid, tool, epp_questions[:2])
    rp = {pid: _doc(_recs(made_up, pid)["rule_pack"]) for pid in mu.POOLS}
    traffic_stops = {pid: [v["id"] for v in rp[pid]["verdicts"] if v["verdict"] == "stopped"
                           and "EPP rules are stopped" in v["explain"]] for pid in mu.POOLS}
    assert len(traffic_stops["gamma"]) >= 10
    assert traffic_stops["alpha"] == traffic_stops["beta"] == []
    hl = {pid: _doc(_recs(made_up, pid)["headroom"]) for pid in mu.POOLS}
    assert [x["entry_id"] for x in hl["gamma"]["skipped"]
            if "EPP rules are stopped" in x["reason"]]
    assert not [x for p in SHARED for x in hl[p]["skipped"] if "EPP rules are stopped" in x["reason"]]


def test_the_spare_and_the_undeclared_epp(made_up):
    s = made_up["summary"]
    alpha = s["cluster_checks"]["traffic"]["pools"]["alpha"]
    assert alpha["epps"] == ["alpha-epp-v2"]
    assert alpha["roles"]["alpha-epp-v1"] == "spare" and alpha["traffic"]["alpha-epp-v1"] == 0.0
    new = [c for c in s["changes"] if c["kind"] == "possible_new_pool"]
    assert len(new) == 1 and new[0]["pool_id"] == "_cluster"
    assert "mystery-pool" in new[0]["message"] and "not watched" in new[0]["message"]
    assert "mystery" not in json.dumps({p: s["pools"][p] for p in mu.POOLS})
    assert not (made_up["ws"] / "tool-state" / "mystery-pool").exists()
    assert {c["kind"] for c in s["changes"]} == {"possible_new_pool", "epp_rules_stopped"}
    assert [c["pool_id"] for c in s["changes"] if c["kind"] == "epp_rules_stopped"] == ["gamma"]


def _digest(folder: Path) -> dict[str, str]:
    return {p.relative_to(folder).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(folder.rglob("*")) if p.is_file() and not p.name.endswith("-shm")}


def test_a_whatif_on_the_made_up_cluster_leaves_the_state_alone(made_up, monkeypatch):
    monkeypatch.delenv("PROM_URL", raising=False)
    monkeypatch.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
    scratch = made_up["tmp"] / "whatif-state"
    shutil.copytree(made_up["ws"] / "tool-state", scratch)
    before = _digest(scratch)
    summary, _ = detect.run_detect(workspace=made_up["ws"], snapshot=made_up["snap"],
                                   run_kind="whatif", state_root=scratch)
    assert _digest(scratch) == before
    for pid in mu.POOLS:
        for tool, rec in summary["pools"][pid]["detectors"].items():
            assert rec["outcome"] == detect.OUTCOME_OUTPUT, (pid, tool, rec["note"])
            assert Path(rec["output"]).parent == Path(rec["out"]) / mu.DAY / timing.WHATIF_DIRNAME
            assert _doc(rec)["header"]["run_kind"] == "whatif"


MODELS = {p["id"]: p["model"] for p in mu.CLUSTER["pools"]}


@pytest.mark.parametrize("pid", mu.POOLS)
def test_each_pool_reports_its_own_model_and_no_other(made_up, pid):
    """The pools serve different models. Each detector's output names the
    pool's own model, and never another pool's."""
    for tool, rec in _recs(made_up, pid).items():
        text = json.dumps(_doc(rec))
        assert MODELS[pid] in text, (pid, tool)
        assert not [m for o, m in MODELS.items() if o != pid and m in text], (pid, tool)

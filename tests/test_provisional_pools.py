"""Issue 177 step 2 end to end: pool members from the endpoint lists, and a
provisional pool watched from its first day.

The made-up cluster is the one in test_router_facts_step0 (pool-a in ns1,
pool-b in ns2 on ip-b), plus router-x in ns2 serving InferencePool ip-x,
which no pool holds. On D1 and D2 every EPP gives an endpoint list of pod
names, and each day's carry says the day is scoped by them. So ip-x is
watched as provisional pool "ip-x": the rule pack and the peer group run on
it with generic rules, headroom does not, and nothing is written to
cluster.yaml. Every name, day and number here is made up; no test reads a
workspace, the home folder or the network.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path

import pytest
import yaml

import test_router_facts_step0 as s0
from ascender import blindness, detect, provisional
from ascender.recorder import daily, lists, record, traffic_carry
from ascender.snapshot import manifest, verdict
from detectors.core import facts, replies, scope, timing, traffic

RX = ("ns2", "router-x", s0.RS_OLD, ("abcde",), "router-x", "ip-x", "m-3", 200.0, 2)
ROUTERS = s0.ROUTERS_D1 + [RX]
MEMBERS = {("ns1", "ip-a", None): [f"srv-a-{i}" for i in range(4)],
           ("ns2", "ip-b", "router-b"): ["srv-b-0", "srv-b-1"],
           ("ns2", "ip-x", "router-x"): ["srv-x-0", "srv-x-1"]}


def add_endpoint_lists(ws: Path, day: str) -> None:
    """Add the day's endpoint-list reply to its saved replies."""
    moment = timing.moment_for_day(day)
    rows = []
    for (ns, ip, app), names in MEMBERS.items():
        for n in names:
            m = {"namespace": ns, "name": ip, traffic.ENDPOINT_LABEL: n, "pod": "epp-pod"}
            if app:
                m["app_kubernetes_io_name"] = app
            rows.append((m, 1))
    reply = replies.Reply(question=traffic.endpoints_question(moment), captured_at=moment,
                          ok=True, http_status=200, body=s0._vector(rows, moment))
    path = ws / "snapshots" / day / "replies" / "replies.jsonl"
    replies.write_replies(path, replies.read_replies(path) + [reply])


def make_ws(ws: Path, *, gate: bool = True) -> Path:
    s0.write_ws(ws)
    for day in (s0.D1, s0.D2):
        s0.write_day(ws, day, ROUTERS)
        add_endpoint_lists(ws, day)
        assert traffic_carry.write_carry(ws, day, scope_by_endpoints=gate) is not None
    return ws


@pytest.fixture(scope="module")
def run(tmp_path_factory):
    """The runner and the real detectors on D2, once."""
    mp = pytest.MonkeyPatch()
    try:
        for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH"):
            mp.delenv(name, raising=False)
        mp.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
        ws = make_ws(tmp_path_factory.mktemp("prov") / "ws")
        before = (ws / "cluster.yaml").read_text(encoding="utf-8")
        summary, _path = detect.run_detect(workspace=ws, snapshot=ws / "snapshots" / s0.D2)
        return {"ws": ws, "summary": summary, "cluster_before": before}
    finally:
        mp.undo()


def test_the_provisional_pool_runs_the_rule_pack_and_the_peer_group(run):
    s = run["summary"]
    assert s["pools_run"] == ["pool-a", "pool-b"]
    entry = s["provisional_pools"]["ip-x"]
    assert entry["provisional_pool"] is True and entry["inference_pool"] == "ip-x"
    assert entry["since"] == s0.D1 and entry["namespace"] == "ns2"
    assert sorted(entry["detectors"]) == ["peer_group", "rule_pack"]       # no cost model
    for rec in entry["detectors"].values():
        assert rec["outcome"] in detect.GOOD_OUTCOMES
        assert rec["matches_cluster_check"] is True
    assert not [p for p in s["problems"] if p["pool_id"] == "ip-x"]


def test_nothing_is_written_to_cluster_yaml_or_the_facts(run):
    ws = run["ws"]
    assert (ws / "cluster.yaml").read_text(encoding="utf-8") == run["cluster_before"]
    fitted = facts.fitted_path(ws)
    assert not fitted.exists() or "ip-x" not in fitted.read_text(encoding="utf-8")
    assert not facts.baselines_path(ws, "ip-x").exists()


def test_every_pool_is_scoped_by_its_listed_pods(run):
    blocks = run["summary"]["cluster_checks"]["traffic"]
    assert blocks["pools"]["pool-a"]["servers_from"] == "endpoint_lists"
    assert blocks["pools"]["pool-b"]["endpoint_servers"] == ["srv-b-0", "srv-b-1"]
    assert blocks["provisional_pools"]["ip-x"]["endpoint_servers"] == ["srv-x-0", "srv-x-1"]


def test_the_blindness_number_counts_the_provisional_pool_as_judged(run):
    b = run["summary"]["blindness"]
    assert b["status"] == "ok" and b["not_judged"] == 0.0
    assert b["provisional_pools"] == [{"pools": ["ip-x"], "requests": 200.0,
                                       "share": 200.0 / b["requests"]}]
    text = blindness.lines(run["summary"])
    assert any(line.startswith("- Watched as provisional pools, not set up yet: 200")
               for line in text)
    assert any("ip-x (namespace ns2, InferencePool ip-x): watched since" in line
               for line in text)


def test_a_provisional_pool_with_no_checks_is_not_judged(run):
    s = run["summary"]
    checks = s["cluster_checks"]
    b = blindness.compute(scope.load_cluster(run["ws"] / "cluster.yaml"), checks, s["pools"],
                          full_run=True, left_out={}, provisional_out={})
    assert b["not_judged"] == 200.0
    assert b["by_reason"][0]["kind"] == "checks_did_not_run"
    assert "provisional pool ip-x" in b["by_reason"][0]["why"]


def test_a_provisional_pool_cannot_be_named_with_pool(run):
    with pytest.raises(detect.DetectError, match="not declared in cluster.yaml"):
        detect.run_detect(workspace=run["ws"], snapshot=run["ws"] / "snapshots" / s0.D2,
                          pools=["ip-x"], out_root=run["ws"] / "scratch-out")


def test_without_the_switch_there_is_no_provisional_pool(tmp_path, monkeypatch):
    for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
    ws = make_ws(tmp_path / "ws", gate=False)
    checks = detect.cluster_checks(scope.load_cluster(ws / "cluster.yaml"),
                                   rm=timing.fixed_moment(at=timing.moment_for_day(s0.D2)),
                                   snapshot=ws / "snapshots" / s0.D2)
    assert "provisional_pools" not in checks["traffic"]
    assert "servers_from" not in checks["traffic"]["pools"]["pool-a"]


def test_the_verdict_keeps_the_provisional_pool_and_reproduces(tmp_path, monkeypatch):
    for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
    ws = make_ws(tmp_path / "ws")
    for day in (s0.D1, s0.D2):
        line = verdict.run_verdict(ws, day)
        assert sorted(line["outcomes"]) == ["pool-a", "pool-b"]
        assert sorted(line["provisional_outcomes"]["ip-x"]) == ["peer_group", "rule_pack"]
        assert sorted(line["state_after"]["ip-x"]) == ["peer_group", "rule_pack"]
    folder = ws / "snapshots" / s0.D2
    assert (folder / "verdict" / "ip-x" / "rule_pack").is_dir()
    assert (folder / "state-after" / "ip-x" / "peer_group").is_dir()
    assert verdict.reproduce(ws, s0.D2, tmp_path / "scratch") == []
    doc = manifest.build(folder, scope.load_cluster(ws / "cluster.yaml"),
                         kind=manifest.KINDS[0], reasons={})
    assert [p["pool_id"] for p in doc["pools"]] == ["pool-a", "pool-b"]
    (prov,) = doc["provisional_pools"]
    assert prov["pool_id"] == "ip-x" and sorted(prov["state_after"]) == ["peer_group",
                                                                         "rule_pack"]
    sel = prov["variables"]["variables"]
    assert sel["$VLLM_SELECTOR"] == 'namespace="ns2", pod=~"srv-x-0|srv-x-1"'
    assert sel["$DCGM_SELECTOR"] == 'exported_namespace="ns2", exported_pod=~"srv-x-0|srv-x-1"'


def test_the_days_list_asks_the_provisional_pools_questions(tmp_path):
    ws = make_ws(tmp_path / "ws")
    built = lists._build(date.fromisoformat(s0.D2), lists.DEFAULT_DETECTORS, ws)
    tools = {q.tool for q in built.questions if q.pool == "ip-x"}
    assert tools == {"rule_pack", "peer_group"}
    vllm = [q.query for q in built.questions if q.pool == "ip-x" and "vllm:" in q.query]
    assert vllm and all('pod=~"srv-x-0|srv-x-1"' in t for t in vllm)
    assert "provisional_pools" not in (ws / "cluster.yaml").read_text(encoding="utf-8")


def test_the_generic_fit_and_the_effective_workspace(tmp_path):
    ws = s0.write_ws(tmp_path / "ws")
    fit = provisional.generic_fit("ip-x", ["srv-x-0", "srv-x-1"])
    assert fit["fitted_by"] == provisional.FITTED_BY and fit["rules"]
    assert all("_look" not in e for e in fit["rules"].values())
    result = {"provisional_pools": {"ip-x": {"namespace": "ns2", "inference_pool": "ip-x",
                                             "endpoint_servers": ["srv-x-0"]}}}
    path = provisional.effective_dir(ws / "cluster.yaml", result, tmp_path / "eff",
                                     baselines={"ip-x": {}})
    eff = scope.load_cluster(path)
    assert eff.pool_ids() == ["pool-a", "pool-b"] and eff.is_provisional("ip-x")
    doc = yaml.safe_load(facts.fitted_path(tmp_path / "eff").read_text(encoding="utf-8"))
    assert doc["pools"]["ip-x"]["fitted_by"] == provisional.FITTED_BY
    assert facts.baselines_path(tmp_path / "eff", "ip-x").is_file()
    assert "provisional_pools" not in (ws / "cluster.yaml").read_text(encoding="utf-8")


def test_early_baselines_come_from_the_pools_stored_verdicts(tmp_path):
    ws = tmp_path / "ws"
    for i, day in enumerate(("2026-11-10", "2026-11-11", "2026-11-12")):
        p = ws / "snapshots" / day / "verdict" / "ip-x" / "rule_pack" / "verdicts.json"
        p.parent.mkdir(parents=True)
        p.write_text(json.dumps({"verdicts": [{"id": "made_up_rule", "value": 1.0 + i,
                                               "verdict": "ok", "unit": "ratio"}]}),
                     encoding="utf-8")
    got = provisional.early_baselines(ws, "ip-x", "2026-11-12")
    assert got == {"made_up_rule": {"baseline": 1.5, "baseline_date": "2026-11-11",
                                    "baseline_days": 2}}
    assert provisional.early_baselines(ws, "ip-x", "2026-11-10") == {}


def _recording(ws: Path, **keys) -> None:
    (ws / "recording.yaml").write_text(yaml.safe_dump({"start": "2026-11-10", **keys}),
                                       encoding="utf-8")


def test_the_endpoint_question_is_asked_first_from_its_day_on(tmp_path):
    ws = s0.write_ws(tmp_path / "ws")
    _recording(ws, pod_traffic_from=s0.D1, endpoint_lists_from=s0.D2)
    first = lambda d: {q.query for q in record.traffic_questions_first(d, ws)}  # noqa: E731
    assert traffic.ENDPOINTS_QUERY not in first(s0.D1)
    assert traffic.ENDPOINTS_QUERY in first(s0.D2)
    assert not record.asks_endpoints(s0.D1, ws) and record.asks_endpoints(s0.D2, ws)


def test_the_daily_run_stamps_the_carry_only_on_days_that_ask(tmp_path):
    ws = s0.write_ws(tmp_path / "ws")
    _recording(ws, pod_traffic_from=s0.D1, endpoint_lists_from=s0.D2)
    for day in (s0.D1, s0.D2):
        s0.write_day(ws, day, ROUTERS)
        daily._write_carry(ws, date.fromisoformat(day), lambda _s: None)
    carry = lambda d: json.loads((ws / "snapshots" / d / traffic_carry.CARRY_FILE)  # noqa: E731
                                 .read_text(encoding="utf-8"))
    assert traffic.SCOPE_BY_ENDPOINTS not in carry(s0.D1)
    assert carry(s0.D2)[traffic.SCOPE_BY_ENDPOINTS] is True

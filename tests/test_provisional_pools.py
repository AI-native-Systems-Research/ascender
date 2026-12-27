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


def epp_pod(ns: str, ip: str, routers=ROUTERS) -> str:
    """The pod of the router that serves the InferencePool, as the router
    rows of test_router_facts_step0 name it: each list is the EPP's own."""
    for r_ns, dep, rs, sfx, _app, r_ip, *_rest in routers:
        if (r_ns, r_ip) == (ns, ip):
            return f"{dep}-{rs}-{sfx[0]}"
    raise KeyError((ns, ip))


def add_endpoint_lists(ws: Path, day: str, members=None, routers=ROUTERS) -> None:
    """Add the day's endpoint-list reply to its saved replies."""
    moment = timing.moment_for_day(day)
    rows = []
    for (ns, ip, app), names in (members or MEMBERS).items():
        for n in names:
            m = {"namespace": ns, "name": ip, traffic.ENDPOINT_LABEL: n,
                 "pod": epp_pod(ns, ip, routers)}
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


def test_the_endpoint_report_and_the_pool_members_agree(run):
    s = run["summary"]
    epps = {e["epp"]: e for e in s["cluster_checks"]["endpoints"]["epps"]}
    assert {n: e["state"] for n, e in epps.items()} == {
        "router-a": "listed", "router-b": "listed", "router-x": "listed"}
    assert not s["cluster_checks"]["endpoints"]["unmatched"]
    text = blindness.lines(s)
    assert not any("gave no endpoint list" in line or "from no EPP" in line for line in text)
    assert "- Pool members:" in text
    assert "  - pool-a (ns1): from endpoint lists, 4 servers." in text
    assert "  - pool-b (ns2): from endpoint lists, 2 servers." in text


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


def test_a_provisional_pool_left_out_of_the_days_list_is_not_judged(run):
    s = run["summary"]
    b = blindness.compute(scope.load_cluster(run["ws"] / "cluster.yaml"), s["cluster_checks"],
                          s["pools"], full_run=True, left_out={"ip-x": "its dry run failed"},
                          provisional_out=s["provisional_pools"])
    assert b["not_judged"] == 200.0
    (reason,) = b["by_reason"]
    assert reason["kind"] == "checks_did_not_run"
    assert "provisional pool ip-x" in reason["why"] and "left out" in reason["why"]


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


def _no_prom(monkeypatch) -> None:
    for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROM_TOKEN_FILE", "/nonexistent/token")


def _view(ws: Path, day: str = s0.D2) -> list[str]:
    """The daily check's watch-only lines for a stored day, from the
    cluster checks alone (no detector runs)."""
    checks = detect.cluster_checks(scope.load_cluster(ws / "cluster.yaml"),
                                   rm=timing.fixed_moment(at=timing.moment_for_day(day)),
                                   snapshot=ws / "snapshots" / day)
    return blindness.lines({"cluster_checks": checks})


def test_a_day_without_the_switch_says_every_pool_is_by_label(tmp_path, monkeypatch):
    _no_prom(monkeypatch)
    text = _view(make_ws(tmp_path / "ws", gate=False))
    assert "- Pool members: by label for every pool (endpoint lists not used this day)." in text


def test_a_pool_whose_list_is_ip_addresses_says_by_label(tmp_path, monkeypatch):
    _no_prom(monkeypatch)
    ws = s0.write_ws(tmp_path / "ws")
    members = dict(MEMBERS)
    members[("ns2", "ip-b", "router-b")] = ["192.0.2.1:8000", "192.0.2.2:8000"]
    for day in (s0.D1, s0.D2):
        s0.write_day(ws, day, ROUTERS)
        add_endpoint_lists(ws, day, members)
        traffic_carry.write_carry(ws, day, scope_by_endpoints=True)
    text = _view(ws)
    (line,) = [x for x in text if x.startswith("  - pool-b (ns2):")]
    assert "by label" in line and "IP addresses" in line
    assert "  - pool-a (ns1): from endpoint lists, 4 servers." in text
    note = lists.variables(date.fromisoformat(s0.D2), lists.DEFAULT_DETECTORS, ws)
    assert note["traffic.pool-a"].endswith("; servers from the endpoint lists (4)")
    assert "; servers by label (InferencePool ip-b: its endpoint names are IP addresses" \
        in note["traffic.pool-b"]


def test_an_inference_pool_in_a_namespace_with_no_pool_is_not_watched(tmp_path, monkeypatch):
    _no_prom(monkeypatch)
    ws = s0.write_ws(tmp_path / "ws")
    rz = ("ns3", "router-z", s0.RS_OLD, ("fghjk",), "router-z", "ip-z", "m-4", 50.0, 1)
    routers = ROUTERS + [rz]
    members = {**MEMBERS, ("ns3", "ip-z", "router-z"): ["srv-z-0"]}
    for day in (s0.D1, s0.D2):
        s0.write_day(ws, day, routers)
        add_endpoint_lists(ws, day, members, routers)
        traffic_carry.write_carry(ws, day, scope_by_endpoints=True)
    text = _view(ws)
    (line,) = [x for x in text if x.startswith("- Not watched:")]
    assert line.startswith("- Not watched: InferencePool ip-z in namespace ns3 carries 50 "
                           "requests, but no declared pool is in namespace ns3")
    v = lists.variables(date.fromisoformat(s0.D2), lists.DEFAULT_DETECTORS, ws)
    assert "no declared pool is in namespace ns3" in v["unwatched.ns3/ip-z"]
    assert v["provisional.ip-x"].startswith("provisional pool: InferencePool ip-x in ns2, "
                                            f"watched since {s0.D1}")
    assert "servers from its endpoint list (2)" in v["provisional.ip-x"]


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


def test_a_quiet_day_keeps_the_provisional_pools_state_chain(tmp_path, monkeypatch):
    _no_prom(monkeypatch)
    d3 = "2026-11-18"
    quiet = [r for r in ROUTERS if r[1] != "router-x"] + [RX[:7] + (0.0, 2)]
    ws = s0.write_ws(tmp_path / "ws")
    for day, routers in ((s0.D1, ROUTERS), (s0.D2, quiet), (d3, ROUTERS)):
        s0.write_day(ws, day, routers)
        add_endpoint_lists(ws, day)
        assert traffic_carry.write_carry(ws, day, scope_by_endpoints=True) is not None
    assert "provisional_outcomes" in verdict.run_verdict(ws, s0.D1)
    line = verdict.run_verdict(ws, s0.D2)
    assert "provisional_outcomes" not in line            # quiet: it did not run
    assert sorted(line["state_after"]["ip-x"]) == ["peer_group", "rule_pack"]
    assert (ws / "snapshots" / s0.D2 / "state-after" / "ip-x" / "rule_pack").is_dir()
    line = verdict.run_verdict(ws, d3)
    assert sorted(line["provisional_outcomes"]["ip-x"]) == ["peer_group", "rule_pack"]
    assert verdict.state_before_path(ws, d3, "ip-x", "peer_group") is not None
    assert verdict.reproduce(ws, d3, tmp_path / "scratch") == []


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


def _carry(ws: Path, day: str) -> dict:
    return json.loads((ws / "snapshots" / day / traffic_carry.CARRY_FILE)
                      .read_text(encoding="utf-8"))


def test_the_daily_run_stamps_the_carry_only_on_days_that_ask(tmp_path):
    ws = s0.write_ws(tmp_path / "ws")
    _recording(ws, pod_traffic_from=s0.D1, endpoint_lists_from=s0.D2)
    for day in (s0.D1, s0.D2):
        s0.write_day(ws, day, ROUTERS)
        add_endpoint_lists(ws, day)
        daily._write_carry(ws, date.fromisoformat(day), lambda _s: None)
    assert traffic.SCOPE_BY_ENDPOINTS not in _carry(ws, s0.D1)
    assert _carry(ws, s0.D2)[traffic.SCOPE_BY_ENDPOINTS] is True


def test_a_failed_endpoint_reply_leaves_the_day_by_label_even_after_a_retry(tmp_path,
                                                                            monkeypatch):
    _no_prom(monkeypatch)
    ws = s0.write_ws(tmp_path / "ws")
    _recording(ws, pod_traffic_from=s0.D1, endpoint_lists_from=s0.D2)
    s0.write_day(ws, s0.D1, ROUTERS)
    daily._write_carry(ws, date.fromisoformat(s0.D1), lambda _s: None)
    s0.write_day(ws, s0.D2, ROUTERS)
    path = ws / "snapshots" / s0.D2 / "replies" / "replies.jsonl"
    moment = timing.moment_for_day(s0.D2)
    failed = replies.Reply(question=traffic.endpoints_question(moment), captured_at=moment,
                           ok=False, error="timed out (made up)")
    replies.write_replies(path, replies.read_replies(path) + [failed])
    assert not record.endpoints_read(s0.D2, ws)
    daily._write_carry(ws, date.fromisoformat(s0.D2), lambda _s: None)
    assert traffic.SCOPE_BY_ENDPOINTS not in _carry(ws, s0.D2)
    # record_day asks it again and it succeeds: the day stays by label, so
    # every later copy of the check agrees with the list built before.
    replies.write_replies(path, [r for r in replies.read_replies(path) if r.ok])
    add_endpoint_lists(ws, s0.D2)
    assert record.endpoints_read(s0.D2, ws)
    daily._write_carry(ws, date.fromisoformat(s0.D2), lambda _s: None)   # never rewritten
    assert traffic.SCOPE_BY_ENDPOINTS not in _carry(ws, s0.D2)
    cluster = scope.load_cluster(ws / "cluster.yaml")
    result = lists.day_traffic(date.fromisoformat(s0.D2), ws, cluster)
    assert "provisional_pools" not in result
    assert "servers_from" not in result["pools"]["pool-a"]


def test_a_day_with_only_the_provisional_pool_to_list_builds_its_list(tmp_path):
    """Issue 415: every declared pool is still onboarding, so the provisional
    pool is the only one listed. headroom has no run for it; that is no run,
    not an empty list, so the list builds with its rule-pack and peer-group
    questions, and each onboarding pool says why."""
    ws = make_ws(tmp_path / "ws")
    (ws / "rules" / "fitted.yaml").unlink()
    built = lists._build(date.fromisoformat(s0.D2), lists.DEFAULT_DETECTORS, ws)
    tools = {q.tool for q in built.questions if q.pool == "ip-x"}
    assert tools == {"rule_pack", "peer_group"}
    assert set(built.unlisted) == {"pool-a", "pool-b"}
    assert all("no rule fitting" in why for why in built.unlisted.values())
    assert built.broken == {}

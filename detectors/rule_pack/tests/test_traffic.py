"""Phase 1 step 7: one traffic check per pool, and a real stop.

All made-up data: zz-* names, a stand-in Prometheus client that answers
every question from the scenario below, and no network. The shared check
is detectors/core's (traffic.py); these tests pin what the rule pack does
with its result:

- ok / adapted / mixed: the EPPs the check names fill $EPP_SELECTOR, so a
  rollout to a new EPP version is followed and reported.
- unknown / setup_error: every rule whose value or guard question uses
  $EPP_SELECTOR is `stopped`, decided by reading the question, and no EPP
  question is sent. The other rules run.
- every question of a run for one pool is scoped to that pool only, and a
  stop for one pool does not touch the others.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from .conftest import write_cluster, CONFIG_PATH, EMPTY, RULES_DIR, run_rules, vec

core_scope = run_rules.core_scope
core_traffic = run_rules.core_traffic
#: The check's questions in both forms (a live run asks the pods form).
TRAFFIC_TEXTS = set(core_traffic.all_traffic_texts())
#: An EPP matcher (not the `by (app_kubernetes_io_name)` grouping).
EPP_MATCHER = re.compile(r'app_kubernetes_io_name\s*(=~|=|!=|!~)\s*"')


# --------------------------------------------------------------------------- #
# A stand-in Prometheus
# --------------------------------------------------------------------------- #


def _rows(rows: list[tuple[dict[str, str], float]]) -> dict[str, Any]:
    return {
        "status": "success",
        "data": {
            "resultType": "vector",
            "result": [{"metric": m, "value": [1794959999, str(v)]} for m, v in rows],
        },
    }


class Scenario:
    """What the stand-in answers. `epps` is a list of
    (namespace, app name or "", InferencePool, requests over the day)."""

    def __init__(self, epps, *, pods=None, fail=()):
        self.epps = epps
        self.pods = pods or {}  # server label value -> pod names
        self.fail = set(fail)   # question texts that fail with HTTP 503

    def answer(self, promql: str) -> dict[str, Any]:
        text = " ".join(promql.split())
        if text in (core_traffic.TRAFFIC_QUERY, core_traffic.POD_TRAFFIC_QUERY):
            # Both forms get the same rows. They carry no `pod`, so in the
            # pods form each router is told by its app label.
            return _rows([({"namespace": ns, **({"app_kubernetes_io_name": a} if a else {})}, n)
                          for ns, a, _ip, n in self.epps])
        if text in (core_traffic.EPP_POOL_QUERY, core_traffic.EPP_POOL_FALLBACK_QUERY):
            return _rows([({"namespace": ns, "name": ip,
                            **({"app_kubernetes_io_name": a} if a else {})}, 1.0)
                          for ns, a, ip, _n in self.epps])
        if text.startswith("group by (pod)"):
            label = re.search(r'llm_d_ai_guide="([^"]+)"', text).group(1)
            return _rows([({"pod": p}, 1.0) for p in self.pods.get(label, [])])
        if text.startswith("absent_over_time("):
            return EMPTY  # every metric is there
        return vec(1)


class FakeLive:
    """Replaces run_rules.PromClient. Records every question sent."""

    scenario: Scenario
    sent: list[str] = []

    def __init__(self, config, token, *, at=None):
        del config, token, at
        self.request_count = 0

    def buildinfo(self, timeout=None):
        return {"status": "success", "data": {"version": "fake"}}

    def query_reply(self, promql, timeout=None):
        del timeout
        FakeLive.sent.append(promql)
        if " ".join(promql.split()) in FakeLive.scenario.fail:
            raise run_rules.QueryError("HTTP 503 from Prometheus", retryable=True, http_status=503)
        return 200, FakeLive.scenario.answer(promql)

    def query(self, promql, timeout=None):
        return run_rules.parse_prom_response(promql, self.query_reply(promql, timeout)[1])

    def close(self):
        return None


@pytest.fixture
def live(monkeypatch, clean_env, prom_url_env):
    monkeypatch.setattr(run_rules, "PromClient", FakeLive)

    def run(tmp_path: Path, cluster_text: str, scenario: Scenario, *extra: str,
            pool: str | None = None) -> tuple[int, dict[str, Any], list[str]]:
        FakeLive.scenario = scenario
        FakeLive.sent = []
        cluster = tmp_path / "cluster.yaml"
        write_cluster(cluster, cluster_text, (RULES_DIR,))
        out = tmp_path / f"verdicts-{pool or 'one'}.json"
        code = run_rules.main(
            ["run", "--rules-dir", str(RULES_DIR), "--config", str(CONFIG_PATH),
             "--cluster", str(cluster), "--out", str(out), "--no-state",
             "--at", "2026-11-17T23:59:59Z", *(["--pool", pool] if pool else []), *extra]
        )
        return code, json.loads(out.read_text(encoding="utf-8")), list(FakeLive.sent)

    return run


def epp_rule_ids() -> set[str]:
    """Rules whose value or guard question uses the EPP selector, found by
    reading the shipped templates with core.scope.uses_epp_selector."""
    out = set()
    for rule in run_rules.load_rules(RULES_DIR):
        asked = list(rule.value_queries().values()) + [g.query for g in rule.guards]
        if any(core_scope.uses_epp_selector(q) for q in asked):
            out.add(rule.id)
    return out


def by_id(doc):
    return {v["id"]: v for v in doc["verdicts"]}


# --------------------------------------------------------------------------- #
# One pool: a traffic loss stops the EPP rules
# --------------------------------------------------------------------------- #

ONE_POOL = """\
cluster_id: zz-cluster
pools:
  - id: pz
    namespace: zz-ns
    expected_pods: {prefill: 4, decode: 6}
epps:
  - {name: zz-epp-v1, pool: pz, role: active}
  - {name: zz-epp-v0, pool: pz, role: spare}
"""

#: The same, with its InferencePool named: the pods form (a live run)
#: places zz-ip by cluster.yaml (rule a), so pz's routers are its own and a
#: change of them is judged. Unnamed, a run with no earlier day cannot place
#: it (rule d) and pz runs provisionally, with no change judged.
ONE_POOL_NAMED = ONE_POOL.replace("    namespace: zz-ns\n",
                                  "    namespace: zz-ns\n    inference_pool: zz-ip\n")


@pytest.mark.parametrize("how", ["no traffic", "traffic question failed"])
def test_a_traffic_loss_stops_the_epp_rules(tmp_path, live, how):
    if how == "no traffic":
        scenario = Scenario([("zz-ns", "zz-epp-v1", "zz-ip", 0.0), ("zz-ns", "zz-epp-v0", "zz-ip", 0.0)])
    else:
        scenario = Scenario([("zz-ns", "zz-epp-v1", "zz-ip", 900.0)],
                            fail={core_traffic.TRAFFIC_QUERY, core_traffic.POD_TRAFFIC_QUERY})
    code, doc, sent = live(tmp_path, ONE_POOL, scenario)

    block = doc["header"]["traffic"]
    assert block["pool_id"] == "pz" and block["status"] == "unknown"
    assert block["epp_rules_stopped"] is True and block["epps"] == []
    assert block["reasons"]

    verdicts = by_id(doc)
    epp_rules = epp_rule_ids()
    assert len(epp_rules) >= 15
    for rid, v in verdicts.items():
        if rid in epp_rules:
            assert v["verdict"] == "stopped", rid
            assert v["skipped_reason"] == "epp_rules_stopped", rid
            assert "EPP rules are stopped for pool pz (traffic unknown)" in v["explain"], rid
            assert v["queries"] == {} and v["guards"] == [], rid
        else:
            assert v["verdict"] != "stopped", rid
    assert doc["counts"]["stopped"] == len(epp_rules)
    # No EPP question was sent; only the three cluster-wide traffic questions
    # name EPPs at all.
    rest = [q for q in sent if " ".join(q.split()) not in TRAFFIC_TEXTS]
    assert rest and not any(EPP_MATCHER.search(q) for q in rest)
    assert all("zz-epp" not in q for q in rest)
    # A vLLM rule with an EPP corroborate question still runs (that one
    # value is "not asked"; test_review_fixes checks the downgrade side).
    assert verdicts["prefill-kv-imbalance"]["verdict"] != "stopped"
    assert doc["run"]["cluster"]["epp_scope"] is None
    assert code == run_rules.EXIT_DEGRADED  # partial: some rules could not run


# A stopped rule's dependents are skipped: checked on a dependent that could
# run, in test_review_fixes_b.test_a_stopped_rule_leaves_a_dependent_that_could_run_skipped.


# --------------------------------------------------------------------------- #
# A rollout to a new EPP version of the same pool is followed and reported
# --------------------------------------------------------------------------- #


def test_a_rollout_to_a_new_epp_version_is_followed_and_reported(tmp_path, live):
    scenario = Scenario([
        ("zz-ns", "zz-epp-v0", "zz-ip", 0.0),
        ("zz-ns", "zz-epp-v1", "zz-ip", 0.0),
        ("zz-ns", "zz-epp-v2", "zz-ip", 5000.0),  # new, not in cluster.yaml
    ])
    # zz-ip is placed by cluster.yaml (rule a): the new router is the
    # pool's own, so its change is judged.
    code, doc, sent = live(tmp_path, ONE_POOL_NAMED, scenario)
    block = doc["header"]["traffic"]
    assert block["status"] == "adapted" and block["epp_rules_stopped"] is False
    assert block["epps"] == ["zz-epp-v2"]
    assert block["changes"] == ["active EPP changed from zz-epp-v1 to zz-epp-v2"]
    # Nothing is left to confirm in the block.
    assert block["to_confirm"] == []
    assert block["form"] == "pods" and block["provisional"] is False
    assert [i["rule"] for i in block["inference_pools"]] == ["a"]
    assert doc["run"]["cluster"]["epp_scope"] == "zz-epp-v2"
    assert doc["counts"]["stopped"] == 0
    rest = [q for q in sent if " ".join(q.split()) not in TRAFFIC_TEXTS]
    named = {m for q in rest for m in re.findall(r'app_kubernetes_io_name="([^"]+)"', q)}
    assert named == {"zz-epp-v2"}
    assert code in (run_rules.EXIT_OK, run_rules.EXIT_FINDINGS, run_rules.EXIT_DEGRADED)

    # The next run, given this run's output as --traffic-previous, expects
    # v2: nothing changed since, so nothing is reported as a change.
    prev = tmp_path / "previous.json"
    prev.write_text(json.dumps(doc), encoding="utf-8")
    _code, doc2, _sent = live(tmp_path, ONE_POOL_NAMED, scenario, "--traffic-previous",
                              str(prev))
    assert doc2["header"]["traffic"]["status"] == "ok"
    # The pods form's word for it: expected from the last stored day.
    assert doc2["header"]["traffic"]["expected_from"] == "last_stored_day"
    assert doc2["header"]["traffic"]["expected_epps"] == ["zz-epp-v2"]
    assert doc2["header"]["traffic"]["changes"] == []
    assert doc2["traffic_previous"] == {"path": str(prev), "used": True, "problem": None}
    # The saved discovery is a carry, so the next run is not a first day.
    assert doc["traffic_discovery"]["schema"] == core_traffic.CARRY_SCHEMA
    assert not [r for r in doc2["header"]["traffic"]["report"] if "first pods day" in r]


def test_a_rollout_onto_an_unplaced_inference_pool_runs_provisionally_with_no_change(
        tmp_path, live):
    """cluster.yaml names no InferencePool and the rows carry no served
    name, so zz-ip is not placed (rule d): pz runs on it provisionally. Its
    routers are not the pool's own, so no change is judged; the one item is
    the possible new pool."""
    scenario = Scenario([
        ("zz-ns", "zz-epp-v0", "zz-ip", 0.0),
        ("zz-ns", "zz-epp-v1", "zz-ip", 0.0),
        ("zz-ns", "zz-epp-v2", "zz-ip", 5000.0),
    ])
    _code, doc, _sent = live(tmp_path, ONE_POOL, scenario)
    block = doc["header"]["traffic"]
    assert block["form"] == "pods" and block["provisional"] is True
    assert any("zz-ip" in w for w in block["provisional_why"])
    assert (block["status"], block["changes"], block["to_confirm"]) == ("ok", [], [])
    assert block["epps"] == ["zz-epp-v2"] and block["epp_rules_stopped"] is False
    assert doc["run"]["cluster"]["epp_scope"] == "zz-epp-v2"


def test_traffic_form_legacy_asks_the_old_text_as_before(tmp_path, live):
    """A stored legacy day replayed against a local Prometheus (rules
    replay --local, the busy pass) keeps its form: the old text, the old
    check, no new key."""
    scenario = Scenario([("zz-ns", "zz-epp-v1", "zz-ip", 900.0)])
    _code, doc, sent = live(tmp_path, ONE_POOL, scenario, "--traffic-form", "legacy")
    asked = {" ".join(q.split()) for q in sent}
    assert core_traffic.TRAFFIC_QUERY in asked and core_traffic.POD_TRAFFIC_QUERY not in asked
    block = doc["header"]["traffic"]
    assert "form" not in block and "provisional" not in block
    assert block["status"] == "ok" and block["epps"] == ["zz-epp-v1"]
    assert doc["traffic_discovery"]["schema"] == core_traffic.DISCOVERY_SCHEMA
    # The pods form, asked for by name, is what a live run asks anyway.
    _code, doc, sent = live(tmp_path, ONE_POOL, scenario, "--traffic-form", "pods")
    assert core_traffic.POD_TRAFFIC_QUERY in {" ".join(q.split()) for q in sent}
    assert doc["header"]["traffic"]["form"] == "pods"


def test_traffic_form_is_for_a_live_run_only(tmp_path, clean_env, capsys):
    snap = tmp_path / "snap"
    (snap / "replies").mkdir(parents=True)
    cluster = tmp_path / "cluster.yaml"
    write_cluster(cluster, ONE_POOL, (RULES_DIR,))
    code = run_rules.main(
        ["run", "--rules-dir", str(RULES_DIR), "--config", str(CONFIG_PATH),
         "--cluster", str(cluster), "--out", str(tmp_path / "v.json"), "--no-state",
         "--from-snapshot", str(snap), "--traffic-form", "legacy"])
    assert code == run_rules.EXIT_CONFIG
    assert "--traffic-form is for a live run only" in capsys.readouterr().err


def test_a_bad_traffic_previous_is_reported_not_fatal(tmp_path, live):
    prev = tmp_path / "previous.json"
    prev.write_text("{not json", encoding="utf-8")
    scenario = Scenario([("zz-ns", "zz-epp-v1", "zz-ip", 10.0)])
    _code, doc, _sent = live(tmp_path, ONE_POOL, scenario, "--traffic-previous", str(prev))
    assert doc["header"]["traffic"]["status"] == "ok"
    assert doc["traffic_previous"]["used"] is False
    assert "could not read" in doc["traffic_previous"]["problem"]


def test_traffic_split_over_two_epps_is_mixed_and_uses_both(tmp_path, live):
    scenario = Scenario([("zz-ns", "zz-epp-v1", "zz-ip", 500.0),
                         ("zz-ns", "zz-epp-v0", "zz-ip", 500.0)])
    _code, doc, sent = live(tmp_path, ONE_POOL_NAMED, scenario)
    assert doc["header"]["traffic"]["status"] == "mixed"
    assert doc["header"]["traffic"]["epps"] == ["zz-epp-v0", "zz-epp-v1"]
    rest = [q for q in sent if " ".join(q.split()) not in TRAFFIC_TEXTS]
    assert any('app_kubernetes_io_name=~"zz-epp-v0|zz-epp-v1"' in q for q in rest)


# --------------------------------------------------------------------------- #
# Three pools: every question stays inside its own pool
# --------------------------------------------------------------------------- #

#: Each pool names its InferencePool. In the pods form (a live run) an
#: InferencePool in a namespace with two pools is placed only by
#: cluster.yaml (rule a), or by the last stored day (rule c, carried); a run
#: with no earlier day has neither (see the test after this one). pc names
#: its own too, so its rollout is judged (a provisional pool's is not).
THREE_POOLS = """\
cluster_id: zz-cluster
pools:
  - id: pa
    namespace: zz-shared
    inference_pool: zz-pa-ip
    server_label: {name: llm_d_ai_guide, value: zz-pa-guide}
    expected_pods: {prefill: 4, decode: 6}
  - id: pb
    namespace: zz-shared
    inference_pool: zz-pb-ip
    server_label: {name: llm_d_ai_guide, value: zz-pb-guide}
    expected_pods: {prefill: 4, decode: 6}
  - id: pc
    namespace: zz-solo
    inference_pool: zz-pc-ip
    expected_pods: {prefill: 4, decode: 6}
epps:
  - {name: zz-pa-epp, pool: pa, role: active}
  - {name: zz-pb-epp, pool: pb, role: active}
  - {name: zz-pc-v1, pool: pc, role: active}
  - {name: zz-pc-v0, pool: pc, role: spare}
"""

THREE_POOL_TRAFFIC = Scenario(
    [
        ("zz-shared", "zz-pa-epp", "zz-pa-ip", 8000.0),
        ("zz-shared", "zz-pb-epp", "zz-pb-ip", 0.0),       # pb lost its traffic
        ("zz-solo", "zz-pc-v0", "zz-pc-ip", 0.0),          # spare, idle
        ("zz-solo", "zz-pc-v1", "zz-pc-ip", 0.0),
        ("zz-solo", "zz-pc-v2", "zz-pc-ip", 3000.0),       # undeclared, carries pc's traffic
        ("zz-elsewhere", "", "zz-new-ip", 700.0),          # a pool nobody declared
    ],
    pods={"zz-pa-guide": ["zz-pa-pod-0", "zz-pa-pod-1"], "zz-pb-guide": ["zz-pb-pod-0"]},
)

#: Every name that belongs to one pool only.
OWN = {
    "pa": {"zz-pa-guide", "zz-pa-epp", "zz-pa-pod-0", "zz-pa-pod-1"},
    "pb": {"zz-pb-guide", "zz-pb-epp", "zz-pb-pod-0"},
    "pc": {"zz-solo", "zz-pc-v0", "zz-pc-v1", "zz-pc-v2"},
}
NAMESPACE = {"pa": "zz-shared", "pb": "zz-shared", "pc": "zz-solo"}


def _check_scoped(pool: str, sent: list[str]) -> None:
    others = set().union(*(names for p, names in OWN.items() if p != pool))
    if NAMESPACE[pool] != "zz-shared":
        others.add("zz-shared")
    for q in sent:
        if " ".join(q.split()) in TRAFFIC_TEXTS:
            continue  # the cluster-wide check, asked once per run
        assert not any(name in q for name in others), (pool, q)
        assert "zz-elsewhere" not in q and "zz-new" not in q, q
        for sel in core_scope.iter_selectors(q):
            m = sel.matchers or ""
            assert f'namespace="{NAMESPACE[pool]}"' in m, (pool, q)
            if NAMESPACE[pool] == "zz-shared":
                # Two pools share the namespace: each question names this
                # pool's servers or EPPs, never the namespace alone.
                assert (f'llm_d_ai_guide="{pool_guide(pool)}"' in m
                        or "exported_pod" in m
                        or f'app_kubernetes_io_name="zz-{pool}-epp"' in m), (pool, q)


def pool_guide(pool: str) -> str:
    return f"zz-{pool}-guide"


def test_three_pools_stay_apart_and_one_stop_touches_no_other(tmp_path, live):
    runs = {}
    for pool in ("pa", "pb", "pc"):
        code, doc, sent = live(tmp_path, THREE_POOLS, THREE_POOL_TRAFFIC, pool=pool)
        runs[pool] = (code, doc, sent)
        assert doc["run"]["cluster"]["pool_id"] == pool
        assert doc["header"]["traffic"]["pool_id"] == pool
        _check_scoped(pool, sent)

    status = {p: runs[p][1]["header"]["traffic"]["status"] for p in runs}
    assert status == {"pa": "ok", "pb": "unknown", "pc": "adapted"}
    assert runs["pc"][1]["header"]["traffic"]["epps"] == ["zz-pc-v2"]
    assert runs["pc"][1]["header"]["traffic"]["changes"] == ["active EPP changed from zz-pc-v1 to zz-pc-v2"]

    epp_rules = epp_rule_ids()
    for pool in ("pa", "pb", "pc"):
        verdicts = by_id(runs[pool][1])
        epp_stopped = {r for r, v in verdicts.items() if v.get("skipped_reason") == "epp_rules_stopped"}
        # pb's stop is pb's alone.
        assert epp_stopped == (epp_rules if pool == "pb" else set()), pool
    # pb sent no EPP question at all.
    assert not any(EPP_MATCHER.search(q) for q in runs["pb"][2]
                   if " ".join(q.split()) not in TRAFFIC_TEXTS)
    # pa and pc did ask their EPP questions, with their own EPPs.
    for pool, epp in (("pa", "zz-pa-epp"), ("pc", "zz-pc-v2")):
        assert any(f'app_kubernetes_io_name="{epp}"' in q for q in runs[pool][2]), pool

    # GPU questions name the pool's own servers when the namespace is shared,
    # and the namespace alone when it is not.
    pa_gpu = [q for q in runs["pa"][2] if "DCGM_" in q]
    assert pa_gpu and all('exported_pod=~"zz-pa-pod-0|zz-pa-pod-1"' in q for q in pa_gpu)
    pb_gpu = [q for q in runs["pb"][2] if "DCGM_" in q]
    assert pb_gpu and all('exported_pod="zz-pb-pod-0"' in q for q in pb_gpu)
    pc_gpu = [q for q in runs["pc"][2] if "DCGM_" in q]
    assert pc_gpu and all('exported_namespace="zz-solo"}' in q or 'exported_namespace="zz-solo")' in q
                          or "exported_pod" not in q for q in pc_gpu)

    # The old router rule is gone (Phase 1 step 9): the traffic check does
    # its job, per pool.
    for pool in ("pa", "pb", "pc"):
        assert not [r for r in by_id(runs[pool][1]) if r.endswith("-is-the-only-router")]


def test_pods_form_two_pools_with_unnamed_inference_pools_run_provisionally(tmp_path, live):
    """With no earlier day and no InferencePool named in cluster.yaml, the
    pods form cannot tell whether zz-pa-ip is pa's or pb's: it never
    guesses. Both pools run on it provisionally (owner decision, Dec 14)."""
    unnamed = THREE_POOLS.replace("    inference_pool: zz-pa-ip\n", "").replace(
        "    inference_pool: zz-pb-ip\n", "")
    for pool in ("pa", "pb"):
        _code, doc, _sent = live(tmp_path, unnamed, THREE_POOL_TRAFFIC, pool=pool)
        block = doc["header"]["traffic"]
        assert block["provisional"] is True, pool
        assert block["epps"] == ["zz-pa-epp"] and block["to_confirm"] == [], pool
        assert [i["name"] for i in block["inference_pools"]] == ["zz-pa-ip"], pool
        assert block["inference_pools"][0]["rule"] == "d", pool


def test_the_undeclared_pool_is_found_but_not_watched(tmp_path, live):
    _code, doc, sent = live(tmp_path, THREE_POOLS, THREE_POOL_TRAFFIC, pool="pa")
    assert "zz-elsewhere" not in json.dumps(doc["header"]["traffic"])
    rest = [q for q in sent if " ".join(q.split()) not in TRAFFIC_TEXTS]
    assert not any("zz-elsewhere" in q for q in rest)



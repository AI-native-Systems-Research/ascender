"""Phase 1 step 7: one traffic check per pool, and a real stop.

- A traffic loss stops this pool's EPP rules: EPP questions are not sent,
  their inputs are missing (not zero), and no headroom verdict is possible.
- A rollout to a new EPP version of the same pool is followed (adapted) and
  reported.
- A made-up cluster with three pools (two share a namespace, one spare EPP,
  one undeclared EPP with traffic): every question of a run for one pool is
  scoped to that pool only, and a stop for one pool does not touch the
  others.

All data is made up. No network.
"""
from __future__ import annotations

import re
from typing import Any

import pytest

from .conftest import (BASE_TS, CLUSTER, IDLE_PREFILL_POD, SCOPE, WINDOW_SECONDS, FakeProm,
                      base_responses, empty, run_window, traffic_responses, vec)
from detectors.peer_group import peer_group as pg
from detectors.core import scope as core_scope
from detectors.core import traffic as core_traffic

#: The check's questions in both forms (a live run asks the pods form).
TRAFFIC_TEXTS = set(core_traffic.all_traffic_texts())
EPP_METRIC = re.compile(r"llm_d_epp_[a-z_]+\{")


def _epp_questions(calls: list[str]) -> list[str]:
    return [c for c in calls if c not in TRAFFIC_TEXTS and EPP_METRIC.search(c)]


# --------------------------------------------------------------------------- #
# A traffic loss stops the EPP rules
# --------------------------------------------------------------------------- #

def test_a_traffic_loss_stops_the_epp_rules(config, metrics_doc, state):
    """Six normal days build a PERSISTENT headroom finding (Replay A's idle
    prefill pod). On day seven the pool's EPPs carry no traffic: the check
    cannot tell which EPP serves the pool, so the EPP rules stop."""
    normal = base_responses(metrics_doc)
    for i in range(6):
        doc, code, _ = run_window(metrics_doc, config, state, normal,
                                  BASE_TS + i * WINDOW_SECONDS)
        assert code == pg.EXIT_OK
    idle = [f for f in doc["findings"] if f.get("pod") == IDLE_PREFILL_POD
            and f["metric"] == "vllm:kv_cache_usage_perc"]
    assert idle and idle[0]["verdict"] == "HEADROOM"

    lost = dict(normal)
    lost.update(traffic_responses({e.name: 0.0 for e in CLUSTER.epps_for(SCOPE.pool_id)}))
    doc, code, a = run_window(metrics_doc, config, state, lost,
                              BASE_TS + 6 * WINDOW_SECONDS)
    assert code == pg.EXIT_OK          # a stop is not a failed query
    tr = doc["header"]["traffic"]
    assert tr["status"] == "unknown" and tr["epp_rules_stopped"] is True
    assert tr["epps"] == []
    assert any("carried traffic" in r for r in tr["reasons"])

    # No EPP question was sent. Each one is listed with the reason.
    assert _epp_questions(a.prom.calls) == []
    skipped = {s["label"] for s in doc["trust"]["skipped_queries"]}
    assert {"classifier.saturation_effective", "classifier.stale_endpoints",
            "crosscheck.epp_std_dev"} <= skipped
    assert all("EPP rules are stopped" in s["reason"]
               for s in doc["trust"]["skipped_queries"])
    assert doc["trust"]["epp_scope_applied"] is None
    assert doc["trust"]["epp_rules_stopped"] is True

    # Missing, not zero.
    sat = doc["saturation"]
    assert sat["pool_effective"] is None and sat["band_inputs"]["S"] == "UNKNOWN"
    assert "S" in sat["inputs_not_asked"]
    assert doc["trust"]["stale_endpoints"] is None
    assert doc["cross_checks"]["epp_std_dev_kv_cache_utilization"] is None
    gaps = {g["metric"]: g for g in doc["trust"]["data_gaps"]}
    assert gaps["llm_d_epp_request_outcome_total"]["status"] == "not_asked"

    # No headroom verdict is possible; every finding says why.
    everything = doc["findings"] + doc["watch_candidates"] + doc["coverage_blocked_candidates"]
    assert everything
    assert all(f["verdict"] != "HEADROOM" for f in everything)
    assert all("epp_rules_stopped" in f["classifier"]["overrides_applied"] for f in everything)
    idle = [f for f in everything if f.get("pod") == IDLE_PREFILL_POD
            and f["metric"] == "vllm:kv_cache_usage_perc"]
    assert idle and idle[0]["verdict"] == "WATCH"

    report = pg.render_report(doc)
    assert "EPP RULES STOPPED" in report and "missing, not zero" in report
    assert "no EPP query was sent" in report

    # The stopped output still matches the published schema.
    import json
    from .test_status_and_cli import PKG, _resolve, _validate
    raw = json.loads((PKG / "schemas" / "findings.schema.json").read_text())
    _validate(json.loads(pg.dumps(doc)), _resolve(raw, raw), "findings")


def test_a_failed_traffic_question_stops_the_epp_rules_and_is_partial(
        config, metrics_doc, state):
    class FailTraffic(FakeProm):
        def prom_get(self, query, at=None, timeout=None):
            if query in (core_traffic.TRAFFIC_QUERY, core_traffic.POD_TRAFFIC_QUERY):
                self.calls.append(query)
                raise pg.PromError("prometheus returned HTTP 503")
            return super().prom_get(query, at, timeout)

    prom = FailTraffic(base_responses(metrics_doc))
    a = pg.Analyzer(prom=prom, config=config, metrics_doc=metrics_doc, state_path=state,
                    scope=SCOPE, at=BASE_TS, cluster=CLUSTER)
    doc, code = a.run()
    assert code == pg.EXIT_PARTIAL
    assert doc["header"]["traffic"]["status"] == "unknown"
    assert "HTTP 503" in " ".join(doc["header"]["traffic"]["reasons"])
    assert _epp_questions(prom.calls) == []


def test_a_failed_run_still_carries_the_traffic_block(config, metrics_doc, state):
    responses = base_responses(metrics_doc)
    pods_q = pg.render_promql(metrics_doc["discovery_queries"]["pods"], scope=SCOPE,
                              window_seconds=86400, short_window="30m")

    class NoCensus(FakeProm):
        def prom_get(self, query, at=None, timeout=None):
            if query == pods_q:
                self.calls.append(query)
                raise pg.PromError("prometheus returned HTTP 500")
            return super().prom_get(query, at, timeout)

    a = pg.Analyzer(prom=NoCensus(responses), config=config, metrics_doc=metrics_doc,
                    state_path=state, scope=SCOPE, at=BASE_TS, cluster=CLUSTER)
    doc, code = a.run()
    assert code == pg.EXIT_PROM_DOWN
    assert doc["run"]["status"] == "failed"
    assert doc["header"]["traffic"]["status"] == "ok"


# --------------------------------------------------------------------------- #
# A rollout to a new EPP version of the same pool
# --------------------------------------------------------------------------- #

#: alpha names its InferencePool, so the pods form (a live run) places it
#: by cluster.yaml (rule a): v8 is the pool's own router and its change is
#: judged. (Unnamed, a run with no earlier day runs it provisionally, and a
#: provisional pool's routers are not compared.)
ROLLOUT = {
    "cluster_id": "acme",
    "pools": [{"id": "alpha", "namespace": "alpha-serving", "inference_pool": "alpha-pool"}],
    "epps": [{"name": "alpha-epp-v7", "pool": "alpha", "role": "active"},
             {"name": "alpha-epp-v6", "pool": "alpha", "role": "spare"}],
}


def test_a_rollout_to_a_new_epp_version_is_followed_and_reported(config, metrics_doc, state):
    """cluster.yaml still says v7. The pool's InferencePool is now served by
    v8, which nobody declared. The run uses v8 and says so."""
    cluster = core_scope.cluster_from_dict(ROLLOUT)
    fake = PoolsFake(cluster, {
        "alpha": {"pods": _pods("alpha"), "inference_pool": "alpha-pool"}},
        traffic={("alpha-serving", "alpha-epp-v7"): 0.0,
                 ("alpha-serving", "alpha-epp-v6"): 0.0,
                 ("alpha-serving", "alpha-epp-v8"): 5000.0},
        epp_pools={("alpha-serving", "alpha-epp-v7"): "alpha-pool",
                   ("alpha-serving", "alpha-epp-v6"): "alpha-pool",
                   ("alpha-serving", "alpha-epp-v8"): "alpha-pool"})
    doc, code, calls = _run_pool(fake, cluster, "alpha", config, metrics_doc, state)
    assert code == pg.EXIT_OK
    tr = doc["header"]["traffic"]
    assert tr["status"] == "adapted" and tr["epp_rules_stopped"] is False
    assert tr["epps"] == ["alpha-epp-v8"]
    assert tr["roles"]["alpha-epp-v8"] == "undeclared"
    assert tr["changes"] == ["active EPP changed from alpha-epp-v7 to alpha-epp-v8"]
    # The pods form (a live run): nothing is left to confirm in the block.
    assert tr["to_confirm"] == []
    assert tr["form"] == "pods" and tr["provisional"] is False
    assert [i["rule"] for i in tr["inference_pools"]] == ["a"]
    # Every EPP question of the run reads the new EPP, never the old one.
    epp_qs = _epp_questions(calls)
    assert epp_qs and all('app_kubernetes_io_name="alpha-epp-v8"' in q for q in epp_qs)
    assert doc["trust"]["epp_scope_applied"] == 'app_kubernetes_io_name="alpha-epp-v8"'
    assert sorted(doc["trust"]["shadow_epps_seen"]) == ["alpha-epp-v6", "alpha-epp-v7"]
    report = pg.render_report(doc)
    assert "EPP CHANGE" in report
    assert "active EPP changed from alpha-epp-v7 to alpha-epp-v8" in report


# --------------------------------------------------------------------------- #
# Three pools, two in one namespace
# --------------------------------------------------------------------------- #

#: Each pool names its InferencePool. In the pods form (a live run) an
#: InferencePool in a namespace with two pools is placed only by
#: cluster.yaml (rule a), or by the last stored day (rule c, carried); a run
#: with no earlier day has neither. pc names its own too, so its change of
#: router is judged (a provisional pool's is not).
THREE_POOLS = {
    "cluster_id": "acme",
    "pools": [
        {"id": "pa", "namespace": "shared-serving", "inference_pool": "pool-a",
         "server_label": {"name": "llm_d_ai_guide", "value": "model-a"}, "model": "model-a"},
        {"id": "pb", "namespace": "shared-serving", "inference_pool": "pool-b",
         "server_label": {"name": "llm_d_ai_guide", "value": "model-b"}, "model": "model-b"},
        {"id": "pc", "namespace": "solo-serving", "inference_pool": "pool-c",
         "model": "model-c"},
    ],
    "epps": [
        {"name": "pa-epp-v2", "pool": "pa", "role": "active"},
        {"name": "pa-epp-v1", "pool": "pa", "role": "spare"},
        {"name": "pb-epp-v1", "pool": "pb", "role": "active"},
        {"name": "pc-epp-v1", "pool": "pc", "role": "active"},
    ],
}
# pa: ok. pb: its EPP carries nothing, so its EPP rules stop. pc: an EPP
# nobody declared (pc-epp-v2) reports pc's InferencePool and carries 98% of
# its traffic, so pc adapts to it.
THREE_TRAFFIC = {
    ("shared-serving", "pa-epp-v2"): 5000.0, ("shared-serving", "pa-epp-v1"): 0.0,
    ("shared-serving", "pb-epp-v1"): 0.0,
    ("solo-serving", "pc-epp-v1"): 100.0, ("solo-serving", "pc-epp-v2"): 4900.0,
}
THREE_EPP_POOLS = {
    ("shared-serving", "pa-epp-v2"): "pool-a", ("shared-serving", "pa-epp-v1"): "pool-a",
    ("shared-serving", "pb-epp-v1"): "pool-b",
    ("solo-serving", "pc-epp-v1"): "pool-c", ("solo-serving", "pc-epp-v2"): "pool-c",
}


def _pods(prefix: str, n: int = 6) -> list[str]:
    return [f"{prefix}-{role}-{i}" for role in ("prefill", "decode") for i in range(n)]


class PoolsFake(FakeProm):
    """A made-up Prometheus for several pools. It answers a question with the
    servers its selector picks: the server label, an exported_pod list, or a
    namespace. A question scoped only by a shared namespace gets BOTH pools'
    servers, as a real Prometheus would, so a leak would show."""

    def __init__(self, cluster: core_scope.Cluster, pools: dict[str, dict[str, Any]], *,
                 traffic: dict[tuple[str, str], float],
                 epp_pools: dict[tuple[str, str], str]) -> None:
        super().__init__({})
        self.cluster = cluster
        self.pools = pools
        self.traffic = traffic
        self.epp_pools = epp_pools

    def _pods_for(self, q: str) -> list[str]:
        m = re.search(r'exported_pod=~"([^"]*)"', q)
        if m:
            names = [n.replace("\\\\", "\\").replace("\\-", "-").replace("\\.", ".")
                     for n in m.group(1).split("|")]
            return [p for p in self._all() if p in names]
        m = re.search(r'exported_pod="([^"]*)"', q)
        if m:
            return [m.group(1)]
        for pool in self.cluster.pools:
            if pool.server_label and (f'{pool.server_label.name}="{pool.server_label.value}"'
                                      in q):
                return list(self.pools[pool.id]["pods"])
        out: list[str] = []
        for pool in self.cluster.pools:
            if (f'namespace="{pool.namespace}"' in q) or (
                    f'exported_namespace="{pool.namespace}"' in q):
                out += self.pools[pool.id]["pods"]
        return out

    def _all(self) -> list[str]:
        return [p for v in self.pools.values() for p in v["pods"]]

    def prom_get(self, query: str, at=None, timeout=None):
        self.calls.append(query)
        if query in (core_traffic.TRAFFIC_QUERY, core_traffic.POD_TRAFFIC_QUERY):
            # Both forms get the same rows. They carry no `pod`, so in the
            # pods form each router is told by its app label.
            return vec([({"namespace": ns, "app_kubernetes_io_name": e}, v)
                        for (ns, e), v in self.traffic.items()])
        if query in (core_traffic.EPP_POOL_QUERY, core_traffic.EPP_POOL_FALLBACK_QUERY):
            return vec([({"namespace": ns, "app_kubernetes_io_name": e, "name": n}, 1)
                        for (ns, e), n in self.epp_pools.items()])
        if "absent_over_time" in query:
            return empty()
        pods = self._pods_for(query)
        if "count by (pod, node, instance)" in query:
            return vec([({"pod": p, "node": f"node-{p}", "instance": f"{p}:8000"}, 8)
                        for p in pods])
        if "count by (pod, modelName)" in query:
            return vec([({"pod": p, "modelName": "GPU-X"}, 8) for p in pods])
        if "count by (pod, llm_d_ai_role)" in query:
            return vec([({"pod": p, "llm_d_ai_role": p.split("-")[1]}, 1) for p in pods])
        if "by (stage)" in query:
            return vec([({"stage": "prefill"}, 0.2), ({"stage": "decode"}, 0.2)])
        if "by (pod" in query or "count_over_time" in query or query.startswith(
                ("increase(", "avg_over_time(up")):
            return vec([({"pod": p}, 1.0 + 0.01 * i) for i, p in enumerate(pods)])
        if "[7d]" in query:
            return vec([({}, 0.0)])
        return vec([({}, 0.2)])


def _run_pool(fake: PoolsFake, cluster, pool_id, config, metrics_doc, state):
    scope = core_scope.pool_scope(cluster, pool_id)
    pg.init_db(state.parent / f"{pool_id}.db")
    start = len(fake.calls)
    a = pg.Analyzer(prom=fake, config=config, metrics_doc=metrics_doc,
                    state_path=state.parent / f"{pool_id}.db", scope=scope, at=BASE_TS,
                    cluster=cluster)
    doc, code = a.run()
    return doc, code, fake.calls[start:]


@pytest.fixture()
def three(config, metrics_doc, state):
    cluster = core_scope.cluster_from_dict(THREE_POOLS)
    fake = PoolsFake(cluster, {
        "pa": {"pods": _pods("pa")}, "pb": {"pods": _pods("pb")}, "pc": {"pods": _pods("pc")}},
        traffic=THREE_TRAFFIC, epp_pools=THREE_EPP_POOLS)
    runs = {pid: _run_pool(fake, cluster, pid, config, metrics_doc, state)
            for pid in ("pa", "pb", "pc")}
    return cluster, runs


def _own_scope_marks(cluster, pool_id: str, doc: dict) -> list[str]:
    pool = cluster.pool(pool_id)
    marks = [f'namespace="{pool.namespace}"', f'exported_namespace="{pool.namespace}"']
    if pool.server_label:
        marks = [f'{pool.server_label.name}="{pool.server_label.value}"',
                 'exported_pod=~"']
    marks += [f'app_kubernetes_io_name="{e}"' for e in doc["header"]["traffic"]["epps"]]
    return marks


def _other_names(cluster, pool_id: str) -> list[str]:
    out = []
    for p in cluster.pools:
        if p.id == pool_id:
            continue
        if p.server_label:
            out.append(f'="{p.server_label.value}"')
        if p.namespace != cluster.pool(pool_id).namespace:
            out.append(f'"{p.namespace}"')
    out += [f'"{e.name}"' for e in cluster.epps if e.pool != pool_id]
    out += [f"{p.id}-prefill-" for p in cluster.pools if p.id != pool_id]
    out += [f"{p.id}-decode-" for p in cluster.pools if p.id != pool_id]
    return out


def test_three_pools_every_question_is_scoped_to_its_own_pool(three):
    cluster, runs = three
    for pid, (doc, code, calls) in runs.items():
        assert code == pg.EXIT_OK, pid
        own = [c for c in calls if c not in TRAFFIC_TEXTS]
        assert len(own) >= 20, pid
        # The only cluster-wide questions are the three shared traffic ones,
        # in the pods form (a live run).
        assert [c for c in calls if c in TRAFFIC_TEXTS] == [
            q for _k, q in core_traffic.tool_questions("pods")], pid
        marks = _own_scope_marks(cluster, pid, doc)
        others = _other_names(cluster, pid)
        for q in own:
            assert any(m in q for m in marks), (pid, q)
            assert not any(o in q for o in others), (pid, q)
        # The pool's own servers only: 6 prefill and 6 decode, never 12 + 12.
        assert doc["cluster"]["pods_discovered"]["prefill"] == 6, pid
        assert doc["cluster"]["pods_discovered"]["decode"] == 6, pid
        assert doc["groups"], pid


def test_three_pools_shared_namespace_gpu_questions_name_the_servers(three):
    cluster, runs = three
    doc, _code, calls = runs["pa"]
    gpu = [c for c in calls if "DCGM_FI_DEV_GPU_UTIL" in c]
    assert gpu and all('exported_namespace="shared-serving", exported_pod=~"' in c
                       for c in gpu)
    assert all("pa-prefill-0" in c and "pb-" not in c for c in gpu)
    # In its own namespace, pc needs no server list.
    gpu_c = [c for c in runs["pc"][2] if "DCGM_FI_DEV_GPU_UTIL" in c]
    assert gpu_c and all('exported_namespace="solo-serving")' in c or
                         'exported_namespace="solo-serving"}' in c for c in gpu_c)


def test_three_pools_a_stop_for_one_pool_does_not_touch_the_others(three):
    cluster, runs = three
    pa, pb, pc = (runs[p][0] for p in ("pa", "pb", "pc"))
    assert pa["header"]["traffic"]["status"] == "ok" and pa["header"]["traffic"]["epps"] == ["pa-epp-v2"]
    assert pb["header"]["traffic"]["status"] == "unknown" and pb["header"]["traffic"]["epp_rules_stopped"]
    # Every EPP with traffic is measured: pc-epp-v1's 2% too (backlog item 3).
    assert pc["header"]["traffic"]["status"] == "adapted"
    assert pc["header"]["traffic"]["epps"] == ["pc-epp-v1", "pc-epp-v2"]
    assert pc["header"]["traffic"]["primary_epp"] == "pc-epp-v2"
    # The pods form: no to_confirm line. pool-c is placed by cluster.yaml.
    assert pc["header"]["traffic"]["to_confirm"] == []
    assert pc["header"]["traffic"]["roles"]["pc-epp-v2"] == "undeclared"
    assert pc["header"]["traffic"]["provisional"] is False
    # Shares are within each pool's own EPPs, never cluster-wide.
    assert pa["header"]["traffic"]["top_share"] == 1.0
    assert pc["header"]["traffic"]["top_share"] == pytest.approx(0.98)
    # pb sent no EPP question; pa and pc sent theirs, with their own EPPs.
    assert _epp_questions(runs["pb"][2]) == []
    for pid, epp in (("pa", '"pa-epp-v2"'), ("pc", '=~"pc-epp-v1|pc-epp-v2"')):
        qs = _epp_questions(runs[pid][2])
        sel = f"app_kubernetes_io_name{epp}" if epp.startswith("=") else \
            f"app_kubernetes_io_name={epp}"
        assert qs and all(sel in q for q in qs), pid
        doc = runs[pid][0]
        assert doc["saturation"]["pool_effective"] == 0.2
        assert doc["trust"]["epp_rules_stopped"] is False
        assert doc["trust"]["skipped_queries"] == []
    assert pb["saturation"]["band_inputs"]["S"] == "UNKNOWN"
    # EPPs seen but not used, each only in its own pool.
    assert pa["trust"]["shadow_epps_seen"] == ["pa-epp-v1"]
    assert pb["trust"]["shadow_epps_seen"] == ["pb-epp-v1"]
    assert pc["trust"]["shadow_epps_seen"] == []       # its 2% is measured now

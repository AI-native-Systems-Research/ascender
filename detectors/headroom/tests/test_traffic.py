"""One traffic check per pool, and a real stop (Phase 1 step 7).

Made-up traffic only. No network.

- A traffic loss (no EPP of the pool carries any traffic) stops the pool's
  EPP rules: the run is degraded, tiers are capped, every entry that needs
  an EPP question is skipped, and no EPP question is sent.
- A rollout to a new EPP version of the same pool is followed (adapted):
  every EPP question uses the new EPP, and the change is reported.
- A made-up cluster with three pools, two sharing a namespace, one spare
  EPP and one undeclared EPP with traffic: every question of a run for one
  pool is scoped to that pool only, and a stop for one pool does not touch
  the others.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from .conftest import (CLUSTER_FILE, NS, OBSERVED, _epp_rows, fresh_out, install_traffic,
                       output_doc, write_cluster)
from .test_contract import live  # noqa: F401  (a fixture)
from .test_pools import _real_names, translating

AT = "2026-11-12T16:20:00Z"
NS_NAME = NS.split('"')[1]

#: The entries that need an EPP question, and the two that do not.
EPP_ENTRIES = {"HL-001-prefix-placement", "HL-002-prefill-kv-imbalance",
               "HL-003-request-waste", "HL-004-nixl-expiry",
               "HL-005-predictor-dark"}
NON_EPP_ENTRIES = {"HL-005-mfu-dark", "HL-005-dcgm-unused"}


def _traffic_queries() -> set[str]:
    """The check's questions in both forms (a live run asks the pods form)."""
    from detectors.core import traffic as core_traffic

    return set(core_traffic.all_traffic_texts())


def _epp_selectors(queries: list[str]) -> list[str]:
    """The matchers of every EPP metric selector in these queries."""
    from detectors.core import scope as core_scope

    out = []
    for q in queries:
        if q in _traffic_queries():
            continue
        for sel in core_scope.iter_selectors(q):
            if (sel.name or "").startswith("llm_d_epp_"):
                out.append(sel.matchers)
    return out


def _entry_ids(doc: dict) -> set[str]:
    return ({e["entry_id"] for e in doc["entries"]}
            | {e["entry_id"] for e in doc["dark"]}
            | {e["entry_id"] for e in doc["suppressed"]})


@pytest.fixture
def wired(golden_fixture, state_dir, monkeypatch):
    from detectors.headroom import promql

    monkeypatch.setattr(promql, "instant_query", golden_fixture.query_fn)
    return golden_fixture, state_dir


def _run(state_dir: Path, cluster: Path = CLUSTER_FILE, pool: str | None = None):
    from detectors.headroom import headroom

    out = fresh_out(state_dir)
    code = headroom.main(
        ["--state", str(state_dir), "run", "--at", AT,
         "--out", str(out),
         "--cluster", str(cluster), *(["--pool", pool] if pool else [])])
    return code, output_doc(out)


def _named_cluster(tmp_path: Path) -> Path:
    """The test cluster with its InferencePool named: the pods form (a live
    run) places it by cluster.yaml (rule a), so the pool's routers are its
    own and a change of them is judged. (Unnamed, the rows here carry no
    served name and no ready count, so a run with no earlier day cannot
    place it and the pool runs provisionally, with no change judged.)"""
    text = CLUSTER_FILE.read_text(encoding="utf-8").replace(
        f"    namespace: {NS_NAME}\n",
        f"    namespace: {NS_NAME}\n    inference_pool: maple-production\n")
    assert "inference_pool:" in text
    return write_cluster(tmp_path / "named" / "cluster.yaml", text)


# ─────────────────────────────────────────────────────────────────────────────
# One pool: a loss, and a rollout.
# ─────────────────────────────────────────────────────────────────────────────

def test_a_traffic_loss_stops_the_epp_rules(wired):
    fixture, state_dir = wired
    install_traffic(fixture, _epp_rows(0.0))       # every EPP of the pool at 0
    code, doc = _run(state_dir)
    assert code == 0
    t = doc["header"]["traffic"]
    assert t["status"] == "unknown" and t["epp_rules_stopped"] is True
    assert t["epps"] == []
    assert doc["run"]["data_trust"] == "degraded"
    assert doc["run"]["tier_cap"] == "modeled"
    assert doc["run"]["epp_scope"].startswith("EPP rules are stopped for pool")
    assert {s["entry_id"] for s in doc["skipped"]} == EPP_ENTRIES
    assert all(s["kind"] == "epp_rules_stopped" for s in doc["skipped"])
    assert _entry_ids(doc) == NON_EPP_ENTRIES
    assert doc["totals"]["skipped_entries"] == len(EPP_ENTRIES)
    codes = {w["code"] for w in doc["warnings"]}
    assert {"epp_rules_stopped", "entry_skipped", "data_trust"} <= codes
    # Not one EPP question was sent besides the two traffic questions.
    assert _epp_selectors([r.query for r in fixture.requests]) == []


def test_a_missing_traffic_reply_stops_the_epp_rules_too(wired):
    """A failed traffic question is "cannot tell", never "no traffic"."""
    from detectors.core import traffic as core_traffic

    fixture, state_dir = wired
    # The traffic question in either form (a live run asks the pods form).
    for q in (core_traffic.TRAFFIC_QUERY, core_traffic.POD_TRAFFIC_QUERY):
        fixture.set_http_error(q, 503)
    code, doc = _run(state_dir)
    assert code == 0
    assert doc["header"]["traffic"]["status"] == "unknown"
    assert any("reply failed" in r for r in doc["header"]["traffic"]["reasons"])
    assert {s["entry_id"] for s in doc["skipped"]} == EPP_ENTRIES


def test_a_rollout_to_a_new_epp_version_is_followed_and_reported(wired, monkeypatch, tmp_path):
    from detectors.headroom import promql

    fixture, state_dir = wired
    ns, v7 = _real_names()
    v8 = v7.rsplit("-", 1)[0] + "-v8"
    rows = _epp_rows(0.0) + [{"app_kubernetes_io_name": v8,
                              "value": OBSERVED["total_requests_24h"]}]
    install_traffic(fixture, rows)
    # The fixture's EPP numbers are recorded under v7; answer v8's
    # questions with them, so the run gets real numbers.
    monkeypatch.setattr(promql, "instant_query", translating(fixture, {v8: v7}))
    start = len(fixture.requests)
    code, doc = _run(state_dir, _named_cluster(tmp_path))
    assert code == 0
    t = doc["header"]["traffic"]
    assert t["status"] == "adapted" and t["epps"] == [v8]
    assert t["epp_rules_stopped"] is False
    assert t["changes"] == [f"active EPP changed from {v7} to {v8}"]
    # The pods form (a live run): nothing is left to confirm in the block.
    assert t["to_confirm"] == [] and t["form"] == "pods" and t["provisional"] is False
    assert doc["run"]["data_trust"] == "ok" and doc["skipped"] == []
    assert doc["run"]["epp_scope"] == f'app_kubernetes_io_name="{v8}"'
    w = [w for w in doc["warnings"] if w["code"] == "active_epp_changed"]
    assert len(w) == 1 and v8 in w[0]["text"]
    sels = _epp_selectors([r.query for r in fixture.requests[start:]])
    assert sels and all(f'"{v8}"' in m and f'"{v7}"' not in m for m in sels)


def test_traffic_split_across_two_epps_is_mixed_and_keeps_running(wired, monkeypatch, tmp_path):
    """No EPP has 90% of the pool's traffic: the day is mixed. The run keeps
    going on every EPP that carries traffic, says so, and stops nothing."""
    from detectors.headroom import promql

    fixture, state_dir = wired
    ns, v7 = _real_names()
    v6 = v7.rsplit("-", 1)[0] + "-v6"
    total = OBSERVED["total_requests_24h"]
    rows = [r for r in _epp_rows(0.0) if r["app_kubernetes_io_name"] not in (v6, v7)]
    rows += [{"app_kubernetes_io_name": v7, "value": total * 0.6},
             {"app_kubernetes_io_name": v6, "value": total * 0.4}]
    install_traffic(fixture, rows)
    both = f'app_kubernetes_io_name=~"{v6}|{v7}"'
    monkeypatch.setattr(promql, "instant_query", _regex_to_one(fixture, both, v7))
    start = len(fixture.requests)
    code, doc = _run(state_dir, _named_cluster(tmp_path))
    assert code == 0
    t = doc["header"]["traffic"]
    assert t["status"] == "mixed" and t["epp_rules_stopped"] is False
    assert t["epps"] == sorted([v6, v7])
    assert not [s for s in doc["skipped"] if s["kind"] == "epp_rules_stopped"]
    assert doc["run"]["epp_scope"] == both
    assert "epp_traffic_mixed" in {w["code"] for w in doc["warnings"]}
    sels = _epp_selectors([r.query for r in fixture.requests[start:]])
    assert sels and all(both in m for m in sels)


def _regex_to_one(fixture, selector: str, one: str):
    """Answer a question that names several EPPs with the recorded numbers
    of one, so the run gets real numbers. The query the tool built is what
    is recorded."""
    import dataclasses

    def query_fn(name, pql, window, at=None):
        result = fixture.query_fn(
            name, pql.replace(selector, f'app_kubernetes_io_name="{one}"'), window, at)
        fixture.requests[-1].query = pql
        return dataclasses.replace(result, promql=pql)
    return query_fn


def test_an_active_epp_that_reports_another_pool_is_a_setup_error(
        live, golden_fixture, tmp_path, monkeypatch):
    """A legacy day (it recorded the legacy traffic text): cluster.yaml
    confirms the pool's InferencePool, and its active EPP reports a
    different one: a setup error. The pool's EPP rules stop. The pods form
    has no setup error: the same day asked live runs on, provisionally."""
    from detectors.core import traffic as core_traffic
    from detectors.headroom import headroom, promql
    from .test_contract import _ban_everything, _new_state

    _transport, state_dir = live

    text = CLUSTER_FILE.read_text(encoding="utf-8")
    lines = text.splitlines()
    at = next(i for i, l in enumerate(lines) if l.strip().startswith("namespace:"))
    lines.insert(at + 1, "    inference_pool: confirmed-pool")
    cluster = write_cluster(tmp_path / "cluster.yaml", "\n".join(lines) + "\n")
    rows = _epp_rows(OBSERVED["total_requests_24h"])
    pools = [{"namespace": NS_NAME, "app_kubernetes_io_name": r["app_kubernetes_io_name"],
              "name": "some-other-pool", "value": 1.0} for r in rows]
    install_traffic(golden_fixture, rows, pools)

    # The live run (pods form): no stop, the pool runs provisionally.
    snap = tmp_path / "snap"
    (snap / "replies").mkdir(parents=True)
    out = fresh_out(state_dir)
    assert headroom.main(["--state", str(state_dir), "run", "--at", AT, "--out", str(out),
                          "--cluster", str(cluster), "--record-replies",
                          str(snap / "replies" / "replies.jsonl")]) == 0
    t = output_doc(out)["header"]["traffic"]
    assert t["form"] == "pods" and t["status"] != "setup_error"
    assert t["epp_rules_stopped"] is False and t["provisional"] is True

    # The same replies as a legacy day: the traffic reply saved under the
    # legacy text and label (its rows carry no pod, as a legacy reply's).
    replies = snap / "replies" / "replies.jsonl"
    saved = []
    for line in replies.read_text(encoding="utf-8").splitlines():
        doc = json.loads(line)
        if doc["question"]["query"] == core_traffic.POD_TRAFFIC_QUERY:
            doc["question"]["query"] = core_traffic.TRAFFIC_QUERY
            doc["question"]["label"] = core_traffic.QUESTION_LABELS["traffic"]
        saved.append(json.dumps(doc))
    replies.write_text("".join(l + "\n" for l in saved), encoding="utf-8")
    (snap / "manifest.json").write_text(json.dumps({"snap_id": "made-up-snap", "moment": AT}))
    promql.set_token(None)
    _ban_everything(monkeypatch)
    state = _new_state(tmp_path / "snap-state")
    out = tmp_path / "snap-out"
    assert headroom.main(["run", "--cluster", str(cluster), "--state", str(state),
                          "--out", str(out), "--from-snapshot", str(snap)]) == 0
    doc = json.loads((out / "2026-11-12" / "opportunities.json").read_text())
    t = doc["header"]["traffic"]
    assert "form" not in t     # a legacy block, as before
    assert t["status"] == "setup_error" and t["epp_rules_stopped"] is True
    assert t["epps"] == []
    assert doc["run"]["data_trust"] == "degraded"
    assert doc["run"]["tier_cap"] == "modeled"
    assert {s["entry_id"] for s in doc["skipped"]} == EPP_ENTRIES
    assert all(s["kind"] == "epp_rules_stopped" for s in doc["skipped"])
    assert "epp_rules_stopped" in {w["code"] for w in doc["warnings"]}


# ─────────────────────────────────────────────────────────────────────────────
# Three pools, two in one namespace.
# ─────────────────────────────────────────────────────────────────────────────

#: Each pool names its InferencePool. In the pods form (a live run) an
#: InferencePool is placed in a pool by cluster.yaml (rule a), by the last
#: stored day, or by its served name and ready servers; these rows carry no
#: served name and this run has no earlier day, so only rule a places them.
THREE_POOLS = """\
cluster_id: made-up-cluster
pools:
  - id: pool-a
    namespace: ns-shared
    inference_pool: ip-a
    server_label: {name: llm_d_ai_guide, value: guide-a}
    model: model-a
  - id: pool-b
    namespace: ns-shared
    inference_pool: ip-b
    server_label: {name: llm_d_ai_guide, value: guide-b}
    model: model-b
  - id: pool-c
    namespace: ns-c
    inference_pool: ip-c
    # Alone in ns-c in cluster.yaml, but traffic shows an undeclared pool
    # there too, so its servers are told apart by this label.
    server_label: {name: llm_d_ai_guide, value: guide-c}
    model: model-c
epps:
  - {name: epp-a-v1, pool: pool-a, role: active}
  - {name: epp-a-v0, pool: pool-a, role: spare}
  - {name: epp-b, pool: pool-b, role: active}
  - {name: epp-c, pool: pool-c, role: active}
"""

#: Each pool's server label value (shared namespace) and EPP in use.
GUIDE = {"pool-a": "guide-a", "pool-b": "guide-b", "pool-c": "guide-c"}
EPP_OF = {"pool-a": "epp-a-v1", "pool-b": "epp-b", "pool-c": "epp-c"}
#: Every made-up name, by the pool it belongs to.
NAMES = {
    "pool-a": {"guide-a", "epp-a-v1"},
    "pool-b": {"guide-b", "epp-b"},
    "pool-c": {"guide-c", "epp-c"},
}
#: Each pool's namespace. pool-a and pool-b share one, so a namespace is
#: "another pool's" only when it is not the pool's own.
NAMESPACE_OF = {"pool-a": "ns-shared", "pool-b": "ns-shared", "pool-c": "ns-c"}
#: Names no pool's question may carry: a spare and an undeclared EPP.
NEVER = {"epp-a-v0", "epp-x"}


def _three_pool_traffic(fixture) -> None:
    rows = [
        {"namespace": "ns-shared", "app_kubernetes_io_name": "epp-a-v1", "value": 1000.0},
        {"namespace": "ns-shared", "app_kubernetes_io_name": "epp-a-v0", "value": 0.0},
        # pool-b's only EPP carries nothing: pool-b's EPP rules stop.
        {"namespace": "ns-shared", "app_kubernetes_io_name": "epp-b", "value": 0.0},
        {"namespace": "ns-c", "app_kubernetes_io_name": "epp-c", "value": 500.0},
        # An EPP nobody declared, with traffic, reporting a pool nobody
        # declared: a possible new pool. Warn only.
        {"namespace": "ns-c", "app_kubernetes_io_name": "epp-x", "value": 50.0},
    ]
    report = {"epp-a-v1": "ip-a", "epp-a-v0": "ip-a", "epp-b": "ip-b",
              "epp-c": "ip-c", "epp-x": "ip-new"}
    pools = [{"namespace": r["namespace"], "app_kubernetes_io_name": r["app_kubernetes_io_name"],
              "name": report[r["app_kubernetes_io_name"]], "value": 1.0} for r in rows]
    install_traffic(fixture, rows, pools)


def test_three_pools_stay_apart_and_a_stop_touches_one(golden_fixture, tmp_path,
                                                       monkeypatch):
    from detectors.headroom import promql
    from detectors.headroom.state import Ledger

    cluster = write_cluster(tmp_path / "cluster.yaml", THREE_POOLS)
    _three_pool_traffic(golden_fixture)
    ns, epp = _real_names()
    monkeypatch.setattr(promql, "instant_query", translating(golden_fixture, {
        "ns-shared": ns, "ns-c": ns, "epp-a-v1": epp, "epp-b": epp, "epp-c": epp}))
    monkeypatch.setenv("PROM_URL", "https://prometheus.test:9090")

    docs, asked = {}, {}
    for pool in ("pool-a", "pool-b", "pool-c"):
        state = tmp_path / pool
        for sub in ("", "runs"):
            (state / sub).mkdir(parents=True, exist_ok=True)
        Ledger.initialize(state / "headroom_state.db").close()
        start = len(golden_fixture.requests)
        code, doc = _run(state, cluster, pool)
        assert code == 0, pool
        docs[pool] = doc
        asked[pool] = [r.query for r in golden_fixture.requests[start:]
                       if r.query not in _traffic_queries()]

    # Every question of a run for one pool names that pool only.
    for pool, queries in asked.items():
        others = set().union(*(n for p, n in NAMES.items() if p != pool)) | NEVER
        others |= set(NAMESPACE_OF.values()) - {NAMESPACE_OF[pool]}
        assert queries, pool
        for q in queries:
            assert not any(f'"{n}"' in q for n in others), (pool, q)
            if "vllm:" in q and pool in GUIDE:
                assert f'llm_d_ai_guide="{GUIDE[pool]}"' in q, q
        for m in _epp_selectors(queries):
            assert f'app_kubernetes_io_name="{EPP_OF[pool]}"' in m, (pool, m)

    a, b, c = docs["pool-a"], docs["pool-b"], docs["pool-c"]
    # pool-b alone is stopped.
    assert b["header"]["traffic"]["status"] == "unknown" and b["header"]["traffic"]["epp_rules_stopped"]
    assert b["run"]["data_trust"] == "degraded"
    assert {s["entry_id"] for s in b["skipped"] if s["kind"] == "epp_rules_stopped"} == EPP_ENTRIES
    assert _epp_selectors(asked["pool-b"]) == []
    # The others run on.
    for doc, want in ((a, "epp-a-v1"), (c, "epp-c")):
        assert doc["header"]["traffic"]["status"] == "ok" and doc["header"]["traffic"]["epps"] == [want]
        assert doc["run"]["data_trust"] == "ok"
        assert not [s for s in doc["skipped"] if s["kind"] == "epp_rules_stopped"]
    # Shares are within each pool's own EPPs.
    assert a["header"]["traffic"]["shares"] == {"epp-a-v0": 0.0, "epp-a-v1": 1.0}
    assert c["header"]["traffic"]["top_share"] == 1.0
    # The undeclared EPP is a possible new pool for pool-c's namespace: a
    # note, never a stop of pool-c's EPP rules. But its servers and GPUs
    # carry ns-c too, so pool-c is no longer told apart by namespace alone:
    # its vLLM questions use its server label (checked above) and its GPU
    # questions need server names.
    assert "traffic_possible_new_pool" in {w["code"] for w in c["warnings"]}
    assert c["header"]["traffic"]["other_inference_pools"] == ["ip-new"]
    assert not [q for q in asked["pool-c"] if "vllm:" in q and 'llm_d_ai_guide="guide-c"' not in q]
    # A shared namespace has no GPU selector without a server list: the GPU
    # entry is skipped, said so, and never filled with the namespace.
    for doc in (a, b, c):
        dcgm = [s for s in doc["skipped"] if s["entry_id"] == "HL-005-dcgm-unused"]
        assert dcgm and dcgm[0]["kind"] == "scope_unavailable"
    # Each output names its own pool's model.
    assert (a["run"]["model"], b["run"]["model"], c["run"]["model"]) == (
        "model-a", "model-b", "model-c")

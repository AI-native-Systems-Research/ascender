"""One run is for one pool, and nothing of another pool gets in.

- An EPP name that also exists in another namespace gets the pool's
  namespace in every EPP query.
- One state folder holds one pool's ledger. A second pool is refused.
- Reply lines name the pool they were asked for.
- The cost model names its own pool's model; any other pool is warned.
- A real run must name its cluster file.

All names here are made up. No network.
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path

import pytest

from .conftest import CLUSTER_FILE, COST_MODEL, fresh_out, output_doc, write_cluster

AT = "2026-11-12T16:20:00Z"

#: Two pools in two namespaces whose EPPs have the same name (a common Helm
#: release name). core.scope allows this; it only refuses a repeat inside
#: one namespace.
SAME_EPP_NAME = """\
cluster_id: made-up-cluster
pools:
  - id: pool-a
    namespace: ns-a
    model: model-a
  - id: pool-b
    namespace: ns-b
epps:
  - {name: router-epp, pool: pool-a, role: active}
  - {name: router-epp, pool: pool-b, role: active}
"""

TWO_POOLS = """\
cluster_id: made-up-cluster
pools:
  - id: pool-x
    namespace: ns-x
    model: model-x
  - id: pool-y
    namespace: ns-y
epps:
  - {name: epp-x, pool: pool-x, role: active}
  - {name: epp-y, pool: pool-y, role: active}
"""


def _write(tmp_path: Path, text: str, name: str = "cluster.yaml") -> Path:
    return write_cluster(tmp_path / name, text)


# ─────────────────────────────────────────────────────────────────────────────
# The EPP selector when an EPP name repeats across namespaces.
# ─────────────────────────────────────────────────────────────────────────────

def test_a_repeated_epp_name_gets_the_pool_namespace(tmp_path):
    from detectors.headroom import promql

    path = _write(tmp_path, SAME_EPP_NAME)
    a = promql.load_scope(str(path), "pool-a")
    b = promql.load_scope(str(path), "pool-b")
    assert a.values["EPP_SELECTOR"] == (
        'namespace="ns-a", app_kubernetes_io_name="router-epp"')
    assert b.values["EPP_SELECTOR"] == (
        'namespace="ns-b", app_kubernetes_io_name="router-epp"')
    assert any("also exist outside namespace ns-a" in n for n in a.notes)
    with promql.using_scope(a):
        q = promql.epp_query(
            "sum(increase(llm_d_epp_request_total{$EPP_SELECTOR}[24h]))")
    assert q == ('sum(increase(llm_d_epp_request_total{namespace="ns-a", '
                 'app_kubernetes_io_name="router-epp"}[24h]))')


def test_a_unique_epp_name_is_left_as_it_was(tmp_path):
    """Today's spelling stays when nothing repeats, so recorded questions
    still match."""
    from detectors.headroom import promql

    a = promql.load_scope(str(_write(tmp_path, TWO_POOLS)), "pool-x")
    assert a.values["EPP_SELECTOR"] == 'app_kubernetes_io_name="epp-x"'
    real = promql.load_scope(str(CLUSTER_FILE), None)
    assert real.values["EPP_SELECTOR"].startswith("app_kubernetes_io_name=")


def test_a_name_seen_elsewhere_by_traffic_also_counts(tmp_path):
    from detectors.headroom import promql

    cluster = promql.load_cluster(str(_write(tmp_path, TWO_POOLS)))
    s = promql.pool_scope_for(cluster, "pool-x", "24h",
                              seen=(("some-other-ns", "epp-x"),))
    assert s.values["EPP_SELECTOR"] == (
        'namespace="ns-x", app_kubernetes_io_name="epp-x"')


# ─────────────────────────────────────────────────────────────────────────────
# Full runs for made-up pools.
# ─────────────────────────────────────────────────────────────────────────────

def _real_names() -> tuple[str, str]:
    from detectors.core import scope as core_scope

    c = core_scope.load_cluster(CLUSTER_FILE)
    return c.pools[0].namespace, c.active_epps(c.pools[0].id)[0].name


def translating(fixture, names: dict[str, str]):
    """The fixture, asked with other names: each other name in a query is
    swapped for the fixture's own one before the lookup, so another pool
    gets the fixture's numbers. The query the tool built is what
    is recorded."""
    def query_fn(name, pql, window, at=None):
        real = pql
        for made_up, actual in names.items():
            real = real.replace(f'"{made_up}"', f'"{actual}"')
        result = fixture.query_fn(name, real, window, at)
        fixture.requests[-1].query = pql
        return dataclasses.replace(result, promql=pql)
    return query_fn


@pytest.fixture
def wired(golden_fixture, state_dir, monkeypatch):
    from detectors.headroom import promql

    ns, epp = _real_names()
    monkeypatch.setattr(promql, "instant_query", translating(
        golden_fixture, {"ns-x": ns, "ns-y": ns, "epp-x": epp, "epp-y": epp}))
    return golden_fixture, state_dir


def _run(state_dir: Path, cluster: Path, pool: str | None, *extra) -> tuple[int, dict]:
    from detectors.headroom import headroom

    out = fresh_out(state_dir)
    argv = ["--state", str(state_dir), "run", "--at", AT,
            "--out", str(out),
            "--cluster", str(cluster), *(["--pool", pool] if pool else []), *extra]
    code = headroom.main(argv)
    return code, output_doc(out)


def test_a_second_pool_in_the_same_state_is_refused(wired, tmp_path, capsys):
    from detectors.headroom import headroom

    _, state_dir = wired
    cluster = _write(tmp_path, TWO_POOLS)
    code, doc = _run(state_dir, cluster, "pool-x")
    assert code == 0, capsys.readouterr().err
    stamp = json.loads((state_dir / "pool.json").read_text())
    assert (stamp["cluster_id"], stamp["pool_id"]) == ("made-up-cluster", "pool-x")
    db_before = (state_dir / "headroom_state.db").read_bytes()
    capsys.readouterr()
    code, doc = _run(state_dir, cluster, "pool-y")
    err = capsys.readouterr().err
    assert code == headroom.EXIT_STATE and doc == {}
    assert "holds the ledger of pool 'pool-x'" in err
    assert (state_dir / "headroom_state.db").read_bytes() == db_before
    # The same pool again is fine.
    code, _ = _run(state_dir, cluster, "pool-x")
    assert code == 0


def test_reply_lines_name_the_pool(wired, tmp_path, monkeypatch):
    from detectors.headroom import promql

    fixture, state_dir = wired
    # Record through the real recorder, answering from the fixture.
    seen = []
    ns, epp = _real_names()
    inner = translating(fixture, {"ns-y": ns, "epp-y": epp})

    def query(name, pql, window, at):
        result = inner(name, pql, window, at)
        rec = promql.REPLY_RECORDER
        if rec is not None:
            rec.record(label=name, query=pql, at=at, ok=True, http_status=200,
                       body={"status": "success"}, error=None, elapsed_s=0.0)
            seen.append(rec.pool)
        return result

    monkeypatch.setattr(promql, "instant_query", query)
    path = tmp_path / "replies.jsonl"
    code, _ = _run(state_dir, _write(tmp_path, TWO_POOLS), "pool-y",
                   "--record-replies", str(path))
    assert code == 0
    pools = {json.loads(l)["question"]["pool"] for l in path.read_text().splitlines()}
    assert pools == {"pool-y"} and set(seen) == {"pool-y"}


def test_each_pool_reads_its_own_cost_model(wired, tmp_path):
    """Phase 1 step 8: the cost model is the pool's own file,
    cost-models/<pool>.yaml beside cluster.yaml. Its model is the pool's
    `model` in cluster.yaml."""
    _, state_dir = wired
    code, doc = _run(state_dir, _write(tmp_path, TWO_POOLS), "pool-x")
    assert code == 0
    assert doc["run"]["model"] == "model-x"
    assert not [w for w in doc["warnings"] if w["code"] == "cost_model_other_pool"]


def test_a_cost_model_written_for_another_namespace_is_warned(wired, tmp_path):
    """A cost model copied from another pool still names the namespace it
    was written for (its `cluster` key, as older cost models have it): its
    prices may be that pool's."""
    _, state_dir = wired
    copied = COST_MODEL.read_text(encoding="utf-8")
    assert copied.startswith("#") and "\ncluster: " in copied
    code, doc = _run(state_dir, write_cluster(tmp_path / "cluster.yaml", TWO_POOLS,
                                              cost_model=copied), "pool-x")
    assert code == 0
    warn = [w for w in doc["warnings"] if w["code"] == "cost_model_other_pool"]
    assert len(warn) == 1 and "the pool is in namespace ns-x" in warn[0]["text"]


def test_a_pool_without_its_own_cost_model_is_refused_never_borrowed(wired, tmp_path, capsys):
    from detectors.headroom import headroom

    _, state_dir = wired
    cluster = _write(tmp_path, TWO_POOLS)
    (tmp_path / "cost-models" / "pool-x.yaml").unlink()
    code, doc = _run(state_dir, cluster, "pool-x")
    assert code == headroom.EXIT_CONFIG and doc == {}
    assert "pool 'pool-x' has no cost model" in capsys.readouterr().err
    assert not (state_dir / "pool.json").exists()


def test_the_real_pool_keeps_its_model_and_has_no_warning(wired):
    _, state_dir = wired
    code, doc = _run(state_dir, CLUSTER_FILE, None)
    assert code == 0
    assert doc["run"]["model"] == "madeup-org/maple-lm-4"
    assert not [w for w in doc["warnings"] if w["code"] == "cost_model_other_pool"]


def test_two_pools_in_one_namespace_each_use_their_own_cost_model(wired, tmp_path):
    """C1: several pools may share a namespace. Each has its own cost model
    (cost-models/<pool>.yaml), so neither is given the other's prices or
    fleet, and there is nothing to warn about."""
    _, state_dir = wired
    ns, epp = _real_names()
    shared = (
        "cluster_id: made-up-cluster\n"
        "pools:\n"
        f"  - {{id: pool-x, namespace: {ns}, model: model-x,\n"
        "     server_label: {name: llm_d_ai_guide, value: guide-x}}\n"
        f"  - {{id: pool-y, namespace: {ns}, model: model-y,\n"
        "     server_label: {name: llm_d_ai_guide, value: guide-y}}\n"
        "epps:\n"
        f"  - {{name: {epp}, pool: pool-x, role: active}}\n"
        "  - {name: epp-y, pool: pool-y, role: active}\n")
    cluster = _write(tmp_path, shared)
    (tmp_path / "cost-models" / "pool-y.yaml").write_text(
        (tmp_path / "cost-models" / "pool-y.yaml").read_text().replace(
            "usd_per_gpu_hour: 2.00", "usd_per_gpu_hour: 1.10"))
    hashes = {}
    for pool, model in (("pool-x", "model-x"), ("pool-y", "model-y")):
        from detectors.headroom.state import Ledger

        state = tmp_path / pool
        (state / "runs").mkdir(parents=True)
        Ledger.initialize(state / "headroom_state.db").close()
        code, doc = _run(state, cluster, pool)
        assert code == 0, pool
        assert doc["run"]["model"] == model, pool
        assert not [w for w in doc["warnings"] if w["code"] == "cost_model_other_pool"], pool
        hashes[pool] = doc["run"]["cost_model_hash"]
    assert hashes["pool-x"] != hashes["pool-y"]


def test_a_real_run_must_name_its_cluster_file(wired, capsys):
    from detectors.headroom import headroom

    _, state_dir = wired
    code = headroom.main(["--state", str(state_dir), "run", "--at", AT])
    assert code == headroom.EXIT_CONFIG
    assert "--cluster is required" in capsys.readouterr().err
    assert not (state_dir / "pool.json").exists()


def test_a_dry_run_must_name_the_cluster_file(state_dir, capsys):
    """Phase 1 step 14: no command falls back to core's test copy of the
    cluster any more. The daily recorder's dry run passes --cluster."""
    from detectors.headroom import headroom

    code = headroom.main(["--state", str(state_dir), "run", "--dry-run", "--at", AT])
    out = capsys.readouterr()
    assert code == headroom.EXIT_CONFIG and "--cluster is required" in out.err

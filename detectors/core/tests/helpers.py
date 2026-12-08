"""Made-up clusters and reply bodies for the core tests.

Every name and value here is invented, and so is testdata/cluster-test.yaml
(the shared test cluster) with its facts beside it. No test reads real data
(owner, 2026-12-04).
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from detectors.core import scope

TESTDATA = Path(__file__).resolve().parents[1] / "testdata"
TEST_CLUSTER = TESTDATA / "cluster-test.yaml"
MOMENT = "2026-11-17T23:59:59Z"
MOMENT_EPOCH = 1794959999

# Three pools. alpha and beta share a namespace (different models); gamma has
# its own. alpha has a spare EPP, gamma a retired one. beta has no server
# label in cluster.yaml (it must be inferred).
MULTI = {
    "cluster_id": "acme",
    "pools": [
        {"id": "alpha", "namespace": "shared-serving",
         "server_label": {"name": "llm_d_ai_guide", "value": "alpha-prod"},
         "model": "model-a", "gpu_type": "gpu-x", "expected_servers": 4},
        {"id": "beta", "namespace": "shared-serving", "model": "model-b", "expected_servers": 2},
        {"id": "gamma", "namespace": "gamma-serving", "model": "model-c", "expected_servers": 3},
    ],
    "epps": [
        {"name": "alpha-epp-v2", "pool": "alpha", "role": "active", "since": "2026-11-01"},
        {"name": "alpha-epp-v1", "pool": "alpha", "role": "spare", "since": None},
        {"name": "beta-epp-v7", "pool": "beta", "role": "active", "since": None},
        {"name": "gamma-epp-v1", "pool": "gamma", "role": "active", "since": None},
        {"name": "gamma-epp-v0", "pool": "gamma", "role": "retired", "since": None},
    ],
}

# One pool, one namespace: one EPP routes (v4), three older ones are spare.
SINGLE = {
    "cluster_id": "solo",
    "pools": [{"id": "main", "namespace": "main-serving",
               "server_label": {"name": "llm_d_ai_guide", "value": "main-prod"},
               "model": "model-m", "expected_servers": 12}],
    "epps": [{"name": f"main-epp-v{n}", "pool": "main", "role": "active" if n == 4 else "spare"}
             for n in (4, 3, 2, 1)],
}


def multi() -> scope.Cluster:
    return scope.cluster_from_dict(json.loads(json.dumps(MULTI)))


def single(expected_pods: Optional[Mapping[str, int]] = None) -> scope.Cluster:
    """The one-pool test cluster. `expected_pods` adds the per-role counts
    SINGLE leaves out (so $PREFILL_PODS and $DECODE_PODS can be rendered)."""
    raw = json.loads(json.dumps(SINGLE))
    if expected_pods is not None:
        raw["pools"][0]["expected_pods"] = dict(expected_pods)
    return scope.cluster_from_dict(raw)


def shared() -> scope.Cluster:
    return scope.load_cluster(TEST_CLUSTER)


def vector(rows: Iterable[tuple[Mapping[str, str], Any]], ts: int = MOMENT_EPOCH) -> dict[str, Any]:
    return {"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": dict(m), "value": [ts, str(v)]} for m, v in rows]}}


def traffic_body(per_epp: Mapping[tuple[str, Optional[str]], float]) -> dict[str, Any]:
    """{(namespace, app name or None): requests} -> the traffic question's reply."""
    rows = []
    for (ns, app), v in per_epp.items():
        m = {"namespace": ns}
        if app:
            m["app_kubernetes_io_name"] = app
        rows.append((m, v))
    return vector(rows)


def pools_body(per_epp: Mapping[tuple[str, Optional[str]], Optional[str]]) -> dict[str, Any]:
    """{(namespace, app name or None): InferencePool name or None} -> the
    which-pool question's reply (a row with no `name` label for None)."""
    rows = []
    for (ns, app), ip in per_epp.items():
        m = {"namespace": ns}
        if app:
            m["app_kubernetes_io_name"] = app
        if ip:
            m["name"] = ip
        rows.append((m, 1))
    return vector(rows)


def multi_traffic(override: Optional[Mapping[tuple[str, Optional[str]], float]] = None,
                  drop: Iterable[tuple[str, Optional[str]]] = ()) -> dict[str, Any]:
    base: dict[tuple[str, Optional[str]], float] = {
        ("shared-serving", "alpha-epp-v2"): 9000.0,
        ("shared-serving", "alpha-epp-v1"): 0.0,
        ("shared-serving", "beta-epp-v7"): 3000.0,
        ("gamma-serving", "gamma-epp-v1"): 500.0,
        ("gamma-serving", "gamma-epp-v0"): 0.0,
        ("delta-serving", None): 700.0,          # undeclared EPP with traffic
    }
    base.update(override or {})
    for k in drop:
        base.pop(k, None)
    return traffic_body(base)


def multi_pools(extra: Optional[Mapping[tuple[str, Optional[str]], Optional[str]]] = None) -> dict[str, Any]:
    base: dict[tuple[str, Optional[str]], Optional[str]] = {
        ("shared-serving", "alpha-epp-v2"): "alpha-prod",
        ("shared-serving", "alpha-epp-v1"): "alpha-prod",
        ("shared-serving", "beta-epp-v7"): "beta-prod",
        ("gamma-serving", "gamma-epp-v1"): "gamma-pool",
        ("gamma-serving", "gamma-epp-v0"): "gamma-pool",
        ("delta-serving", None): "delta-pool",
    }
    base.update(extra or {})
    return pools_body(base)


class FakeResp:
    def __init__(self, status: int, body: Any = None, text: Optional[str] = None) -> None:
        self.status_code = status
        self._body = body
        self.text = text if text is not None else (json.dumps(body) if body is not None else "")

    def json(self) -> Any:
        if self._body is None:
            raise ValueError("not json")
        return self._body


class FakeSession:
    """Records every call; answers from a list of responses (or one forever)."""

    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses) or [FakeResp(200, vector([]))]
        self.calls: list[dict[str, Any]] = []
        self.closed = False

    def get(self, url: str, **kw: Any) -> Any:
        self.calls.append({"url": url, **kw})
        item = self.responses.pop(0) if len(self.responses) > 1 else self.responses[0]
        if isinstance(item, Exception):
            raise item
        if callable(item):
            return item(url, kw)
        return item

    def close(self) -> None:
        self.closed = True


def write_test_facts(workspace: Path, pool_ids: Optional[Iterable[str]] = None) -> list[Path]:
    """Per-pool facts for a made-up test workspace (Phase 1 step 8), copied
    from the invented test facts in testdata: every pool gets the test pool's
    rule fitting and baselines (decision C7: the same levels for every pool
    for now) and a copy of its cost model without the line that names the
    test pool's namespace. `pool_ids` default: the pools in workspace/cluster.yaml.
    Returns the files written."""
    import copy

    import yaml

    from detectors.core import facts, files

    ws = Path(workspace)
    if pool_ids is None:
        doc = yaml.safe_load((ws / "cluster.yaml").read_text(encoding="utf-8")) or {}
        pool_ids = [str(p["id"]) for p in doc.get("pools") or []]
    pool_ids = list(pool_ids)
    today = shared()
    src_pool = today.pool_ids()[0]
    fitted = yaml.safe_load(facts.fitted_path(TESTDATA).read_text(encoding="utf-8"))
    rules = fitted["pools"][src_pool]["rules"]
    producers = fitted["pools"][src_pool].get("prefix_producers")
    base = yaml.safe_load(facts.baselines_path(TESTDATA, src_pool).read_text(encoding="utf-8"))
    cost = facts.cost_model_path(TESTDATA, src_pool).read_text(encoding="utf-8")
    cost = "".join(line for line in cost.splitlines(keepends=True)
                   if not line.startswith("cluster:"))
    out = [files.atomic_write_text(facts.fitted_path(ws), yaml.safe_dump(
        # A deep copy per pool: one shared mapping would be written as a YAML
        # anchor, and a test that changes one pool would change them all.
        {"schema": facts.FITTED_SCHEMA,
         "pools": {pid: {**({"prefix_producers": copy.deepcopy(producers)} if producers
                             else {}), "rules": copy.deepcopy(rules)} for pid in pool_ids}},
        sort_keys=False))]
    for pid in pool_ids:
        out.append(files.atomic_write_text(facts.baselines_path(ws, pid), yaml.safe_dump(
            {**base, "pool": pid}, sort_keys=False)))
        out.append(files.atomic_write_text(ws / facts.COST_MODELS_DIR / f"{pid}.yaml", cost))
    return out

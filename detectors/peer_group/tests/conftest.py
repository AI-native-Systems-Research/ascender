"""Shared fixtures. NO network. Every Prometheus response is a recorded dict.

The fake client is a dict lookup over rendered PromQL. If a test needs a query
that is not in its fixture map, the fake returns an empty result — which is the
same thing a real Prometheus does for a metric that does not exist, so the
absent-vs-zero paths get exercised rather than mocked away.
"""

from __future__ import annotations

import json
import re
import sys
from pathlib import Path
from typing import Any, Optional

import pytest

PACKAGE_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"

from detectors.peer_group import peer_group as pg  # noqa: E402


def code_files() -> list[Path]:
    """The package's own Python files (peer_group.py and the package
    files), never tests/. Scans over the tool's code read these."""
    files = sorted(PACKAGE_ROOT.glob("*.py"))
    assert PACKAGE_ROOT / "peer_group.py" in files, files
    return files

# The pool's names come from cluster.yaml. The tests use core's invented
# test cluster (detectors/core/testdata/cluster-test.yaml).
TEST_CLUSTER = PACKAGE_ROOT.parents[0] / "core" / "testdata" / "cluster-test.yaml"
CLUSTER, SCOPE = pg.load_cluster_scope(str(TEST_CLUSTER))
CLUSTER_ARGS = ["--cluster", str(TEST_CLUSTER)]

# A fixed epoch inside window W24-20261112 (index 20769). Every test pins --at, so no test
# depends on the wall clock.
BASE_TS = 20769 * 86400 + 43200   # 2026-11-10T12:00:00Z-ish
WINDOW_SECONDS = 86400


def vec(samples: list[tuple[dict[str, str], float]], ts: float = BASE_TS
        ) -> dict[str, Any]:
    return {"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": labels, "value": [ts, str(value)]}
        for labels, value in samples]}}


def empty() -> dict[str, Any]:
    return {"status": "success", "data": {"resultType": "vector", "result": []}}


def scalar(value: float, ts: float = BASE_TS) -> dict[str, Any]:
    return vec([({}, value)], ts)


class FakeProm:
    """Dict-lookup Prometheus. Records every call. Never touches a socket."""

    base_url = "https://prometheus.example/api/v1/query"

    def __init__(self, responses: Optional[dict[str, Any]] = None,
                 fail: bool = False, default: Optional[dict[str, Any]] = None,
                 matchers: Optional[list[tuple[str, Any]]] = None) -> None:
        self.responses = dict(responses or {})
        self.matchers = list(matchers or [])
        self.calls: list[str] = []
        self.fail = fail
        self.default = default

    def prom_get(self, query: str, at: Optional[int] = None,
                 timeout: Optional[int] = None) -> dict[str, Any]:
        self.calls.append(query)
        if self.fail:
            raise pg.PromError("connection refused (fixture)")
        if query in self.responses:
            return self.responses[query]
        for pattern, resp in self.matchers:
            if re.search(pattern, query):
                return resp
        return self.default if self.default is not None else empty()


# ---------------------------------------------------------------------------
# Cluster shapes
# ---------------------------------------------------------------------------
# The test cluster's shape: 24 prefill and 16 decode pods, 4 GPUs each.
PREFILL_PODS = [f"maple-prefill-{i // 4}-{i % 4}" for i in range(24)]
DECODE_PODS = [f"maple-decode-{i // 4}-{i % 4}" for i in range(16)]
ALL_PODS = PREFILL_PODS + DECODE_PODS

# Replay A — an invented prefill KV cache distribution, chosen so the
# arithmetic can be checked by hand:
#
#   values: one idle pod at 0.002, then 0.10 .. 0.20 and 0.20 .. 0.31 in
#   steps of 0.01 (24 pods). median = (0.20 + 0.20) / 2 = 0.20. The
#   deviations from it, sorted, have 0.05 and 0.06 in the middle, so
#   MAD = 0.055 and sigma_hat = 1.4826 * 0.055 = 0.0815. Spread
#   0.31 / 0.002 = 155x, and the idle pod's robust z =
#   (0.002 - 0.20) / 0.0815 = -2.43.
#
# That z is BELOW the 3.5 threshold and it is correct, not a bug. The prefill
# group really is 155x wide, so MAD is large, so a pod sitting at the floor does
# not produce a large z. The headline finding is carried by the absolute span
# plus persistence, never by z. Do not retune these values to make the two
# agree; tests assert on all four numbers.
IDLE_PREFILL_POD = PREFILL_PODS[0]
REPLAY_A_PREFILL = dict(zip(PREFILL_PODS, [
    0.002,    # the idle pod. z = -2.43, span 155x.
    0.10, 0.11, 0.12, 0.13, 0.14, 0.15, 0.16, 0.17, 0.18, 0.19, 0.20,
    0.20, 0.21, 0.22, 0.23, 0.24, 0.25, 0.26, 0.27, 0.28, 0.29, 0.30,
    0.31,
]))
REPLAY_A_EXPECTED = {"median": 0.20, "mad": 0.055, "sigma_hat": 0.0815,
                     "spread_ratio": 155.0, "idle_z": -2.43}

# Decode spans 4x (0.01 -> 0.04), so the span detector must NOT fire on it.
REPLAY_A_DECODE = {pod: 0.01 + 0.002 * i
                   for i, pod in enumerate(DECODE_PODS)}

# Replay B — the NIXL pattern. 14 of 24 prefill pods affected (58%), summing
# 150. The 10 clean pods are at exactly 0 and no finding may name them.
NIXL_AFFECTED = PREFILL_PODS[:14]
NIXL_CLEAN = PREFILL_PODS[14:]
REPLAY_B_EXPIRED = {pod: v for pod, v in zip(
    NIXL_AFFECTED, [24, 20, 17, 15, 13, 12, 10, 9, 8, 7, 6, 4, 3, 2])}
REPLAY_B_EXPIRED.update({pod: 0.0 for pod in NIXL_CLEAN})
REPLAY_B_NOTIFS = {pod: round(v * 2500 / 150, 0)
                   for pod, v in REPLAY_B_EXPIRED.items()}
# Decode is the cross-role control: all zero.
REPLAY_B_DECODE_EXPIRED = {pod: 0.0 for pod in DECODE_PODS}


def pod_labels(pod: str) -> dict[str, str]:
    node = "node-" + pod.split("-")[2]
    return {"pod": pod, "node": node, "instance": f"{pod}:8000"}


def census_response() -> dict[str, Any]:
    return vec([(pod_labels(p), 4) for p in ALL_PODS])


def gpu_model_response() -> dict[str, Any]:
    return vec([({"pod": p, "modelName": "Madeup GPU M70 48GB"}, 4)
                for p in ALL_PODS])


def scrape_full() -> dict[str, Any]:
    return vec([({"pod": p}, 1.0) for p in ALL_PODS])


# The shared traffic check (core.traffic): requests per EPP over the day, and
# the InferencePool each EPP reports. The pool's EPPs come from the test
# cluster file; the live one carries everything, the spares report the same
# InferencePool at zero. The InferencePool name is made up.
INFERENCE_POOL = "pool-under-test"


def traffic_responses(traffic: Optional[dict[str, float]] = None, *,
                      namespace: Optional[str] = None,
                      pools: Optional[dict[str, str]] = None,
                      ts: float = BASE_TS) -> dict[str, Any]:
    """{query: reply} for the three traffic questions. `traffic` maps EPP
    name -> requests (default: the declared active EPP 1,000,000, every
    spare 0). `pools` maps EPP name -> the InferencePool it reports."""
    from detectors.core import traffic as core_traffic
    ns = namespace or SCOPE.namespace
    if traffic is None:
        traffic = {e.name: (1_000_000.0 if e.role == "active" else 0.0)
                   for e in CLUSTER.epps_for(SCOPE.pool_id)}
    pools = pools if pools is not None else {e: INFERENCE_POOL for e in traffic}
    req = vec([({"namespace": ns, "app_kubernetes_io_name": e}, v)
               for e, v in traffic.items()], ts)
    rep_ = vec([({"namespace": ns, "app_kubernetes_io_name": e, "name": n}, 1)
                for e, n in pools.items()], ts)
    ready = vec([({"namespace": ns, "app_kubernetes_io_name": e, "name": n,
                   "pod": f"{e}-0"}, 40) for e, n in pools.items()], ts)
    # The pods form (a live run asks it): the same requests, per router pod
    # (the pod the ready rows name) and with the pool's served name.
    model = CLUSTER.pool(SCOPE.pool_id).model
    by_pod = vec([({"namespace": ns, "pod": f"{e}-0", "app_kubernetes_io_name": e,
                    **({"target_model_name": model} if model else {})}, v)
                  for e, v in traffic.items()], ts)
    return {core_traffic.TRAFFIC_QUERY: req, core_traffic.POD_TRAFFIC_QUERY: by_pod,
            core_traffic.EPP_POOL_QUERY: rep_, core_traffic.EPP_POOL_FALLBACK_QUERY: ready}


@pytest.fixture(autouse=True)
def _clean_model_client_env(monkeypatch):
    """The read-only guard refuses model-client and write-credential names
    (core's one list). Drop them from a developer's shell; tests that check
    the refusal set them explicitly. Vendor API keys are not refused, so they
    stay."""
    import os
    from detectors.core import safety
    for var in list(os.environ):
        if safety.find_inference_env({var: "x"}) or var in pg.WRITE_CAPABLE_ENV_VARS:
            monkeypatch.delenv(var, raising=False)


@pytest.fixture()
def config() -> dict[str, Any]:
    return pg.load_config()


@pytest.fixture()
def metrics_doc() -> dict[str, Any]:
    return pg.load_metrics()


@pytest.fixture()
def state(tmp_path: Path) -> Path:
    path = tmp_path / "peer_state.db"
    pg.init_db(path)
    return path


def render(doc: dict[str, Any], template: str, window_seconds: int = WINDOW_SECONDS
           ) -> str:
    return pg.render_promql(template, scope=SCOPE,
                            window_seconds=window_seconds, short_window="30m")


def metric_query(doc: dict[str, Any], name: str,
                 window_seconds: int = WINDOW_SECONDS) -> str:
    for m in doc["metrics"]:
        if m["name"] == name:
            return render(doc, m["promql_template"], window_seconds)
    raise KeyError(name)


def base_responses(doc: dict[str, Any], *,
                   prefill_kv: Optional[dict[str, float]] = None,
                   decode_kv: Optional[dict[str, float]] = None,
                   nixl_expired: Optional[dict[str, float]] = None,
                   nixl_notifs: Optional[dict[str, float]] = None,
                   stale: float = 0.0,
                   saturation: float = 0.2,
                   waiting_capacity: float = 0.0,
                   waiting_deferred: float = 12.0,
                   preemptions: float = 0.0,
                   scrape: Optional[dict[str, Any]] = None,
                   window_seconds: int = WINDOW_SECONDS,
                   ts: float = BASE_TS) -> dict[str, Any]:
    """The full happy-path response map for one window."""
    dq = doc["discovery_queries"]
    cq = doc["classifier_queries"]
    r: dict[str, Any] = {
        render(doc, dq["pods"], window_seconds): census_response(),
        render(doc, dq["gpu_model"], window_seconds): gpu_model_response(),
        render(doc, dq["scrape_coverage"], window_seconds):
            scrape if scrape is not None else scrape_full(),
        render(doc, cq["saturation_effective"], window_seconds):
            scalar(saturation, ts),
        render(doc, cq["saturation_by_role"], window_seconds): vec(
            [({"stage": "prefill"}, 0.22), ({"stage": "decode"}, 0.15)], ts),
        render(doc, cq["waiting_capacity"], window_seconds): vec(
            [({"pod": p}, waiting_capacity) for p in ALL_PODS], ts),
        render(doc, cq["waiting_deferred"], window_seconds): vec(
            [({"pod": p}, waiting_deferred if p == ALL_PODS[0] else 0.0)
             for p in ALL_PODS], ts),
        render(doc, cq["preemptions"], window_seconds): vec(
            [({"pod": p}, preemptions) for p in ALL_PODS], ts),
        render(doc, cq["stale_endpoints"], window_seconds): scalar(stale, ts),
        render(doc, cq["epp_std_dev"], window_seconds): scalar(0.11, ts),
        render(doc, cq["epp_average"], window_seconds): scalar(0.20, ts),
        # The shared traffic check: the active EPP carries all the traffic.
        **traffic_responses(ts=ts),
    }
    kv = dict(prefill_kv if prefill_kv is not None else REPLAY_A_PREFILL)
    kv.update(decode_kv if decode_kv is not None else REPLAY_A_DECODE)
    r[metric_query(doc, "vllm:kv_cache_usage_perc", window_seconds)] = vec(
        [({"pod": p}, v) for p, v in kv.items()], ts)
    if nixl_expired is not None:
        r[metric_query(doc, "vllm:nixl_num_kv_expired_reqs_total", window_seconds)] = \
            vec([({"pod": p}, v) for p, v in nixl_expired.items()], ts)
    if nixl_notifs is not None:
        r[metric_query(doc, "vllm:nixl_num_notifications_after_expiry_total",
                       window_seconds)] = vec(
            [({"pod": p}, v) for p, v in nixl_notifs.items()], ts)
    # Preemptions metric 9: zero across all pods. Zero IS the signal.
    r[metric_query(doc, "vllm:num_preemptions_total", window_seconds)] = vec(
        [({"pod": p}, 0.0) for p in ALL_PODS], ts)
    r[metric_query(doc, "vllm:num_requests_waiting_by_reason_capacity",
                   window_seconds)] = vec([({"pod": p}, 0.0) for p in ALL_PODS], ts)
    # Liveness: MFU is scraped but frozen.
    for probe in doc["liveness_probes"]:
        r[render(doc, probe["absent_template"], window_seconds)] = empty()
        r[render(doc, probe["liveness_template"], window_seconds)] = scalar(0.0, ts)
    return r


def run_window(doc: dict[str, Any], config: dict[str, Any], state: Path,
               responses: dict[str, Any], at: int,
               window_seconds: int = WINDOW_SECONDS, force: bool = False,
               invoked_by: str = "test") -> tuple[dict[str, Any], int, Any]:
    prom = FakeProm(responses)
    analyzer = pg.Analyzer(prom=prom, config=config, metrics_doc=doc,
                           state_path=state, scope=SCOPE, at=at, invoked_by=invoked_by,
                           force=force, window_seconds=window_seconds, cluster=CLUSTER)
    out, code = analyzer.run()
    return out, code, analyzer


def write_fixture(name: str, obj: Any) -> Path:
    FIXTURES.mkdir(parents=True, exist_ok=True)
    path = FIXTURES / name
    path.write_text(json.dumps(obj, allow_nan=False, sort_keys=True, indent=2)
                    + "\n", encoding="utf-8")
    return path

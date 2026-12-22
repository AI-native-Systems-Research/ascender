"""An invented day of the shared test cluster, as canned Prometheus responses.

Every number here is invented for tests (owner, 2026-12-04: no real
measurement in the repo). Three metric families are deliberately ABSENT and
one is deliberately FROZEN, because those are the cases the design exists
to handle:

  * llm_d_epp_request_slo_violation_total  — absent (latency predictor off)
  * llm_d_epp_request_outcome_total        — absent (ships with the predictor)
  * vllm:admission_rejections_total        — absent (not registered on build)
  * vllm:estimated_flops_per_gpu_total     — SCRAPED but frozen at 0 increase

The frozen one is the important one. A presence check passes it, because
one series per GPU really is being scraped. Only a liveness check sees that
it has not moved in 7 days.
"""

from __future__ import annotations

from typing import Any

from .conftest import EMPTY, vec, vecs
from detectors.core import traffic

# --------------------------------------------------------------------------- #
# The day's values (invented)
# --------------------------------------------------------------------------- #

SATURATION = 0.2
PREFILL_KV_MAX = 0.36
PREFILL_KV_MIN = 0.003
PREFILL_KV_MEAN = 0.15
PREFILL_KV_P50 = 0.14
DECODE_KV_MAX = 0.45
# 0.45 / 0.09 = 5.0x: under the warn level, so the decode spread is ok.
DECODE_KV_MIN = 0.09
DECODE_KV_MEAN = 0.22
# Two picks per request (prefill and decode), so the ladder's _count rate is
# twice the request rate.
EPP_REQUEST_RATE = 20.0
LADDER_COUNT_RATE = 40.0

# Gap A = predicted / best predicted = 0.98.
BEST_PREDICTED = 2_000_000.0
PREDICTED = 1_960_000.0
BEST_AVAILABLE = 4_000_000.0
PROMPT_TOKENS = BEST_AVAILABLE / 0.96  # reuse availability 96%
# Gap B read per producer on its own role (R3): 0.95.
BEST_AVAILABLE_OWN_ROLE = BEST_PREDICTED / 0.95
# Reuse availability read per producer on its own role (#241): 97%. The
# other producer's prompt tokens (with nothing cached) are not in it.
PROMPT_TOKENS_OWN_ROLE = BEST_AVAILABLE_OWN_ROLE / 0.97

# Local compute share = 88,000 / 4,000,000 = 2.2%.
LOCAL_COMPUTE = 88_000.0
PROMPT_BY_SOURCE_TOTAL = 4_000_000.0


NAMESPACE = "maple-serving"
# The shared test cluster's EPPs and shape (detectors/core/testdata/
# cluster-test.yaml): 40 servers (24 prefill, 16 decode), 4 GPUs each.
ACTIVE_EPP = "maple-production-epp-v7"
SPARE_EPPS = [f"maple-production-epp-v{n}" for n in (5, 6)]
INFERENCE_POOL = "maple-production"

TRAFFIC_QUERY = traffic.TRAFFIC_QUERY
POD_TRAFFIC_QUERY = traffic.POD_TRAFFIC_QUERY
EPP_POOL_QUERY = traffic.EPP_POOL_QUERY
EPP_POOL_FALLBACK_QUERY = traffic.EPP_POOL_FALLBACK_QUERY


def traffic_rows(rows: list[tuple[str, str, float]]) -> dict[str, Any]:
    """`sum by (namespace, app_kubernetes_io_name) (increase(...[1d]))`."""
    result = []
    for ns, app, value in rows:
        labels = {"namespace": ns}
        if app:
            labels["app_kubernetes_io_name"] = app
        result.append({"metric": labels, "value": [1763000000, str(value)]})
    return {"status": "success", "data": {"resultType": "vector", "result": result}}


#: One made-up router pod per EPP (a Deployment pod name: <name>-<hash>-<id>).
ROUTER_POD_SUFFIX = {
    "maple-production-epp-v5": "7c9d4b8f5d-x2k9q",
    "maple-production-epp-v6": "5b6c8d9f7g-m4n7p",
    "maple-production-epp-v7": "6fd477d685-4njlx",
}
#: The name the pool's routers serve requests under (cluster.yaml's model).
SERVED_NAME = "madeup-org/maple-lm-4"


def router_pod(app: str) -> str:
    return f"{app}-{ROUTER_POD_SUFFIX[app]}"


def pod_traffic_rows(rows: list[tuple[str, str, float]]) -> dict[str, Any]:
    """`sum by (namespace, pod, app_kubernetes_io_name, target_model_name)
    (increase(...[1d]))`: the routers of `rows` with their pod and served
    name; a row with no app name stays as it is (no pod either)."""
    result = []
    for ns, app, value in rows:
        labels = {"namespace": ns}
        if app:
            labels.update({"pod": router_pod(app), "app_kubernetes_io_name": app,
                           "target_model_name": SERVED_NAME})
        result.append({"metric": labels, "value": [1763000000, str(value)]})
    return {"status": "success", "data": {"resultType": "vector", "result": result}}


def pool_rows(rows: list[tuple[str, str, str]], value: float = 1.0, *,
              pods: bool = False) -> dict[str, Any]:
    """Which InferencePool (`name`) each EPP reports; with `pods`, each row
    also names the EPP's router pod."""
    result = []
    for ns, app, pool in rows:
        labels = {"namespace": ns, "name": pool}
        if app:
            labels["app_kubernetes_io_name"] = app
            if pods:
                labels["pod"] = router_pod(app)
        result.append({"metric": labels, "value": [1763000000, str(value)]})
    return {"status": "success", "data": {"resultType": "vector", "result": result}}


def _absent_nonempty() -> dict[str, Any]:
    """absent_over_time() returning a sample: the series IS missing."""
    return vec(1)


def responses() -> dict[str, Any]:
    """PromQL fragment -> canned response body.

    Keys are substring fragments matched against whitespace-normalized PromQL.
    """
    out: dict[str, Any] = {}

    # ---------------- presence guards: everything present except three ----- #
    # absent_over_time returns EMPTY when the series exists. That is the
    # passing case for a `trips_when: nonempty` guard.
    for fragment in [
        'absent_over_time(llm_d_epp_ready_endpoints',
        'absent_over_time(vllm:kv_cache_usage_perc',
        'absent_over_time(vllm:estimated_flops_per_gpu_total',
        'absent_over_time(llm_d_epp_flow_control_stale_endpoints',
        'absent_over_time(llm_d_epp_flow_control_pool_saturation',
        'absent_over_time(llm_d_epp_prefix_gpu_miss_tokens_total',
        'absent_over_time(vllm:kv_block_lifetime_seconds_count',
        'absent_over_time(DCGM_FI_DEV_GPU_UTIL{exported_namespace="maple-serving"}',
        'absent_over_time(llm_d_epp_prefix_predicted_cached_tokens_sum',
        'absent_over_time(llm_d_epp_prefix_best_predicted_cached_tokens_sum',
        'absent_over_time(llm_d_epp_prefix_best_available_cached_tokens_sum',
        'absent_over_time(llm_d_epp_prefix_prompt_tokens_sum',
        'absent_over_time(llm_d_epp_prefix_prompt_tokens_count',
        'absent_over_time(vllm:prompt_tokens_by_source_total',
        'absent_over_time(vllm:prompt_tokens_cached_by_source_total',
        'absent_over_time(vllm:prefix_cache_queries_total',
        'absent_over_time(llm_d_epp_prefix_cache_affinity_filter_decisions_total',
        'absent_over_time(llm_d_epp_std_dev_kv_cache_utilization',
        'absent_over_time(llm_d_epp_average_kv_cache_utilization',
        'absent_over_time(llm_d_epp_std_dev_queue_size',
        'absent_over_time(llm_d_epp_std_dev_running_requests',
        'absent_over_time(vllm:nixl_num_kv_expired_reqs_total',
        'absent_over_time(vllm:nixl_num_notifications_after_expiry_total',
        'absent_over_time(vllm:nixl_num_failed_transfers_total',
        'absent_over_time(llm_d_epp_request_total',
        'absent_over_time(vllm:e2e_request_latency_seconds_count',
        'absent_over_time(vllm:num_preemptions_total',
        'absent_over_time(vllm:num_requests_waiting_by_reason',
        'absent_over_time(vllm:corrupted_requests_total',
    ]:
        out[fragment] = EMPTY

    # The three genuinely absent metric families. absent_over_time returns a
    # sample, so the guard trips and the rule reports `absent`, never 0.
    out['absent_over_time(llm_d_epp_request_slo_violation_total'] = _absent_nonempty()
    out['absent_over_time(llm_d_epp_request_outcome_total'] = _absent_nonempty()
    out['absent_over_time(vllm:admission_rejections_total'] = _absent_nonempty()

    # ---------------- liveness guards -------------------------------------- #
    # Both counters are genuinely live today, so these guards pass.
    out['max(increase(vllm:prompt_tokens_by_source_total'] = vec(PROMPT_BY_SOURCE_TOTAL * 86400)
    out['max(increase(vllm:prefix_cache_queries_total'] = vec(5e8)

    # ---------------- the `empty`-kind guard ------------------------------- #
    # The le="10.0" bucket boundary really does exist on this histogram.
    out['vllm:e2e_request_latency_seconds_bucket{ namespace="maple-serving", le="10.0" }'] = vec(
        39.8
    )

    # ---------------- the shared traffic check (Phase 1 step 7) ------------ #
    # Whole-day requests per EPP, every namespace: only v7 carries traffic;
    # another namespace's pool (no app name label) has some of its own.
    # Every declared EPP reports the same InferencePool.
    out[TRAFFIC_QUERY] = traffic_rows(
        [(NAMESPACE, epp, 0.0) for epp in SPARE_EPPS]
        + [(NAMESPACE, ACTIVE_EPP, EPP_REQUEST_RATE * 86400), ("zzns-elsewhere", "", 5000.0)]
    )
    # The pods form (a fixture run asks it, like a live one): the same
    # requests, per router pod, with the served name. Each router keeps its
    # app label name, so every selector text is the legacy one.
    out[POD_TRAFFIC_QUERY] = pod_traffic_rows(
        [(NAMESPACE, epp, 0.0) for epp in SPARE_EPPS]
        + [(NAMESPACE, ACTIVE_EPP, EPP_REQUEST_RATE * 86400), ("zzns-elsewhere", "", 5000.0)]
    )
    out[EPP_POOL_QUERY] = pool_rows(
        [(NAMESPACE, epp, INFERENCE_POOL) for epp in SPARE_EPPS + [ACTIVE_EPP]]
        + [("zzns-elsewhere", "", "zz-other-pool")]
    )
    # The ready-servers rows carry the router's pod, as on a real cluster
    # (the legacy check reads only their app and InferencePool labels).
    out[EPP_POOL_FALLBACK_QUERY] = pool_rows(
        [(NAMESPACE, epp, INFERENCE_POOL) for epp in SPARE_EPPS + [ACTIVE_EPP]], value=40.0,
        pods=True,
    )

    # ---------------- 00-sanity -------------------------------------------- #
    out["vector(1)"] = vec(1)
    out["llm_d_epp_ready_endpoints{"] = vec(40)
    out['count( vllm:kv_cache_usage_perc{ namespace="maple-serving", llm_d_ai_role="prefill" } )'] = vec(24)
    out['count( vllm:kv_cache_usage_perc{ namespace="maple-serving", llm_d_ai_role="decode" } )'] = vec(16)
    # FROZEN: one series per server scraped, increase exactly 0 over 7 days.
    out["max(increase(vllm:estimated_flops_per_gpu_total"] = vec(0)
    out["max( llm_d_epp_flow_control_stale_endpoints"] = vec(0)
    out["max( llm_d_epp_flow_control_pool_saturation"] = vec(SATURATION)
    out["max(llm_d_epp_flow_control_pool_saturation"] = vec(SATURATION)
    out["count( count by(plugin_type) ( llm_d_epp_prefix_gpu_miss_tokens_total"] = vec(1)
    out["count(vllm:kv_block_lifetime_seconds_count"] = vec(24)
    # Scoped by exported_namespace: 40 pods x 4 GPUs. (Unscoped would count
    # other workloads' GPUs too.)
    out['count(DCGM_FI_DEV_GPU_UTIL{exported_namespace="maple-serving"})'] = vec(160)

    # ---------------- 10-cache --------------------------------------------- #
    out["sum(rate(llm_d_epp_prefix_predicted_cached_tokens_sum"] = vec(PREDICTED)
    out["sum(rate(llm_d_epp_prefix_best_predicted_cached_tokens_sum"] = vec(BEST_PREDICTED)
    out["sum(rate(llm_d_epp_prefix_best_available_cached_tokens_sum"] = vec(BEST_AVAILABLE)
    out["sum(rate(llm_d_epp_prefix_prompt_tokens_sum"] = vec(PROMPT_TOKENS)
    # All four ladder rungs at an identical _count rate: spread exactly 1.0x.
    out["max(label_replace(sum(rate(llm_d_epp_prefix_"] = vec(LADDER_COUNT_RATE)
    out["min(label_replace(sum(rate(llm_d_epp_prefix_"] = vec(LADDER_COUNT_RATE)

    gpu_miss_whole = 1_000_000.0
    out["sum by(reason) (rate(llm_d_epp_prefix_gpu_miss_tokens_total"] = vecs(
        [
            ("filtered", gpu_miss_whole * 0.60),
            ("lower_tier", gpu_miss_whole * 0.25),
            ("peer_lower_tier", gpu_miss_whole * 0.05),
            ("not_picked", gpu_miss_whole * 0.06),
            ("uncached", gpu_miss_whole * 0.04),
        ],
        "reason",
    )
    # The `part` keys must carry their distinguishing label matcher, otherwise
    # they would also match the unlabelled `whole` query and every share would
    # read 100%.
    out['plugin_type="precise-prefix-cache-producer", reason=~"filtered|not_picked"'] = vec(
        gpu_miss_whole * 0.66
    )
    out["sum(rate(llm_d_epp_prefix_gpu_miss_tokens_total"] = vec(gpu_miss_whole)

    # Fragments as the fixture writer matches them (spaces dropped around
    # punctuation). OWN ends the prefill-index producer's side of a value
    # question; the presence guard over the same series ends in [24h], so it
    # stays empty (passing).
    OWN = 'plugin_name="approx-prefix-cache-producer"}[1d])'
    SCOPED = ('{namespace="maple-serving",app_kubernetes_io_name="maple-production-epp-v7",'
              'endpoint_role="prefill",')
    # R3 (Nov 23): Gap B and the gpu-miss rules read each prefix producer only
    # on the picks of the role its index holds. These keys answer those
    # questions (they name the producer), with the prefill-index producer's
    # own numbers: the decode-pod producer's tokens are not in them.
    out[OWN + "orrate(llm_d_epp_prefix_best_predicted_cached_tokens_sum"] = vec(BEST_PREDICTED)
    out[OWN + "orrate(llm_d_epp_prefix_best_available_cached_tokens_sum"] = vec(
        BEST_AVAILABLE_OWN_ROLE)
    out[OWN + "orrate(llm_d_epp_prefix_prompt_tokens_sum"] = vec(PROMPT_TOKENS_OWN_ROLE)
    own_whole = 200_000.0
    out["sumby(reason)(rate(llm_d_epp_prefix_gpu_miss_tokens_total" + SCOPED + OWN] = vecs(
        [
            ("lower_tier", own_whole * 0.70),
            ("not_picked", own_whole * 0.15),
            ("uncached", own_whole * 0.08),
            ("peer_lower_tier", own_whole * 0.05),
            ("filtered", own_whole * 0.02),
        ],
        "reason",
    )
    out['plugin_name="approx-prefix-cache-producer",reason=~"filtered|not_picked"}[1d])or'] = vec(
        own_whole * 0.17
    )
    out[OWN + "orrate(llm_d_epp_prefix_gpu_miss_tokens_total"] = vec(own_whole)

    out['vllm:prompt_tokens_by_source_total{ namespace="maple-serving", source="local_compute" }'] = (
        vec(LOCAL_COMPUTE)
    )
    out["sum(rate(vllm:prompt_tokens_by_source_total"] = vec(PROMPT_BY_SOURCE_TOTAL)

    cached_whole = 4_000_000.0
    out["sum by(source) (rate(vllm:prompt_tokens_cached_by_source_total"] = vecs(
        [
            ("device", cached_whole * 0.75),
            ("host", cached_whole * 0.18),
            ("p2p", cached_whole * 0.07),
            ("disk", 0.0),
            ("external_unspecified", 0.0),
        ],
        "source",
    )
    out["sum(rate(vllm:prompt_tokens_cached_by_source_total"] = vec(cached_whole)

    out["sum(rate(vllm:prefix_cache_hits_total"] = vec(92_000.0)
    out["sum(rate(vllm:prefix_cache_queries_total"] = vec(100_000.0)

    affinity_whole = EPP_REQUEST_RATE
    out['affinity_filter_decisions_total{ namespace="maple-serving", '
        'app_kubernetes_io_name="maple-production-epp-v7", outcome="load_override" }'] = vec(
        affinity_whole * 0.008
    )
    out["sum(rate(llm_d_epp_prefix_cache_affinity_filter_decisions_total"] = vec(affinity_whole)

    # ---------------- 20-imbalance ----------------------------------------- #
    # The KV spread rules read per-pod avg_over_time over the window. The
    # values below make a large spread on an unsaturated cluster, so the
    # downgrade path is exercised.
    out['max(avg_over_time(vllm:kv_cache_usage_perc{ namespace="maple-serving", llm_d_ai_role="prefill" }'] = vec(
        PREFILL_KV_MAX
    )
    out['min(avg_over_time(vllm:kv_cache_usage_perc{ namespace="maple-serving", llm_d_ai_role="prefill" }'] = vec(
        PREFILL_KV_MIN
    )
    out['max(avg_over_time(vllm:kv_cache_usage_perc{namespace="maple-serving", llm_d_ai_role="prefill"}'] = vec(
        PREFILL_KV_MAX
    )
    out['min(avg_over_time(vllm:kv_cache_usage_perc{namespace="maple-serving", llm_d_ai_role="prefill"}'] = vec(
        PREFILL_KV_MIN
    )
    out['max(avg_over_time(vllm:kv_cache_usage_perc{namespace="maple-serving", llm_d_ai_role="decode"}'] = vec(
        DECODE_KV_MAX
    )
    out['min(avg_over_time(vllm:kv_cache_usage_perc{namespace="maple-serving", llm_d_ai_role="decode"}'] = vec(
        DECODE_KV_MIN
    )
    out['avg(avg_over_time(vllm:kv_cache_usage_perc{namespace="maple-serving", llm_d_ai_role="prefill"}'] = vec(
        PREFILL_KV_MEAN
    )
    out['quantile(0.5, avg_over_time(vllm:kv_cache_usage_perc{namespace="maple-serving", llm_d_ai_role="prefill"}'] = (
        vec(PREFILL_KV_P50)
    )
    out['avg(avg_over_time(vllm:kv_cache_usage_perc{namespace="maple-serving", llm_d_ai_role="decode"}'] = vec(
        DECODE_KV_MEAN
    )
    # The `below`-kind guard of the prefill spread rule: the test pool's 24
    # prefill pods report, at or above its threshold, so it does not trip.
    # (The threshold is a fixed number in 20-imbalance.yaml, not the pool's
    # count: phase 6 of the no-real-data plan.)
    out['count(vllm:kv_cache_usage_perc{namespace="maple-serving", llm_d_ai_role="prefill"})'] = vec(24)

    out["llm_d_epp_std_dev_kv_cache_utilization{"] = vec(0.11)
    out["llm_d_epp_average_kv_cache_utilization{"] = vec(0.20)
    out["llm_d_epp_std_dev_queue_size{"] = vec(0.30)
    out["llm_d_epp_average_queue_size{"] = vec(0.10)
    out["llm_d_epp_std_dev_running_requests{"] = vec(2.4)
    out["llm_d_epp_average_running_requests{"] = vec(2.0)

    # DCGM scoped by exported_namespace (DCGM's own `namespace` label is the
    # exporter's), over the test pool's 160 GPUs: per-GPU window averages.
    out['max(avg_over_time(DCGM_FI_DEV_GPU_UTIL{exported_namespace="maple-serving"}'] = vec(98)
    out['min(avg_over_time(DCGM_FI_DEV_GPU_UTIL{exported_namespace="maple-serving"}'] = vec(4)
    out['avg(avg_over_time(DCGM_FI_DEV_GPU_UTIL{exported_namespace="maple-serving"}'] = vec(75.0)

    # ---------------- 30-waste --------------------------------------------- #
    out["sum(increase(vllm:nixl_num_kv_expired_reqs_total{ namespace="] = vec(150)
    out['llm_d_ai_role="prefill" }[1d]) > 0 )'] = vec(10)
    out['llm_d_ai_role="decode" }[1d]))'] = vec(0)
    out["}[7d]))"] = vec(1200)
    out["sum(increase(vllm:nixl_num_notifications_after_expiry_total"] = vec(2500)
    out["sum(increase(llm_d_epp_per_endpoint_nixl_kv_expired_requests_total"] = vec(1500)
    out["sum(increase(vllm:nixl_num_failed_transfers_total"] = vec(0)
    out["sum(increase(vllm:nixl_num_failed_transfers_total{ namespace="] = vec(0)
    out["+ sum(increase(vllm:nixl_num_failed_notifications_total"] = vec(0)

    out["sum(rate(llm_d_epp_request_error_total"] = vec(0.0)
    out["sum(rate(llm_d_epp_request_total"] = vec(EPP_REQUEST_RATE)

    out["sum(rate(vllm:e2e_request_latency_seconds_bucket"] = vec(39.8)
    out["sum(rate(vllm:e2e_request_latency_seconds_count"] = vec(40.0)
    out["histogram_quantile(0.99, sum by(le) ( rate(vllm:time_to_first_token_seconds_bucket"] = (
        vec(4.0)
    )
    out[
        "histogram_quantile(0.5, sum by(le) ( "
        "rate(vllm:request_time_per_output_token_seconds_bucket"
    ] = vec(0.02)

    out["sum(increase(vllm:num_preemptions_total"] = vec(0)
    # Capacity 0, deferred 12: all queueing is policy deferral.
    out['num_requests_waiting_by_reason{ namespace="maple-serving", reason="capacity" }'] = vec(0)
    out['num_requests_waiting_by_reason{ namespace="maple-serving", reason="deferred" }'] = vec(12)
    out['sum(vllm:num_requests_waiting_by_reason{namespace="maple-serving"})'] = vec(12)
    # Whole day: no minute with a request waiting for capacity.
    out['avg_over_time((sum(vllm:num_requests_waiting_by_reason{ namespace="maple-serving", '
        'reason="capacity" }) > bool 0)'] = vec(0.0)
    out["sum(increase(vllm:corrupted_requests_total"] = vec(0)

    return out

"""Test infrastructure. §14.

Two rules, both enforced here rather than trusted:

1. NO TEST MAKES A NETWORK CALL. `requests.get` and `requests.post` are
   replaced during each test here with functions that raise. A test that
   somehow reaches the real transport fails loudly instead of quietly hitting
   something. This is the test-side mirror of the package's own single-host
   allowlist.
2. Every number comes from one invented day (OBSERVED below; no real value,
   owner 2026-12-04) — Gap A 0.98, Gap B 0.95, one flat MFU series per
   server, 150 expiries/day, 864,000 requests/day. The edge cases are
   hand-edits of that day, so a test for the absent case starts from a
   realistic cluster rather than from an empty one.
"""

from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

import pytest

PKG = Path(__file__).resolve().parent.parent

from detectors.headroom import promql  # noqa: E402

EPP_SCOPE = 'app_kubernetes_io_name="maple-production-epp-v7"'
NS = 'namespace="maple-serving"'
SHADOWS = ["v5", "v6"]


# ─────────────────────────────────────────────────────────────────────────────
# Hard network ban.
# ─────────────────────────────────────────────────────────────────────────────

class NetworkCallAttempted(AssertionError):
    pass


@pytest.fixture(autouse=True)
def _ban_network(monkeypatch):
    """Per test, not per session: a session-wide ban would stay on for the
    tests of other folders that run later in the same process. Set through
    monkeypatch, so a test's own patch of requests is undone before the ban
    is: undone after it, that patch would put the ban back."""
    import requests

    def boom(*args, **kwargs):
        raise NetworkCallAttempted(
            f"a test tried to make a real HTTP request: {args!r} {kwargs!r}. "
            f"Every test runs against the recorded fixture. If a test seems "
            f"to need live data, add a fixture entry."
        )

    for name in ("get", "post", "request"):
        monkeypatch.setattr(requests, name, boom)


@pytest.fixture(autouse=True)
def _clean_refused_env(monkeypatch):
    """Tests start from an environment preflight would accept.

    Drops every variable the shared refusal list refuses (model-endpoint
    names and write-capable credentials, detectors.core.safety) if the
    developer's shell has them. Vendor API keys are not refused, so they
    stay. Tests that want a refusal set their own.
    """
    from detectors.core import safety as core_safety

    refused = (core_safety.find_inference_env()
               + core_safety.find_write_credentials())
    for name in refused:
        monkeypatch.delenv(name, raising=False)


#: Today's real pool, from the shared core's test data. The tool holds no
#: cluster name of its own; tests that build queries get them from here, so
#: the queries are the same as before names moved to cluster.yaml.
CLUSTER_FILE = PKG.parent / "core" / "testdata" / "cluster-test.yaml"
#: The test pool's cost model, beside cluster-test.yaml as in a workspace
#: (cost-models/<pool>.yaml, Phase 1 step 8): the same values as the
#: workspace's.
COST_MODEL = PKG.parent / "core" / "testdata" / "cost-models" / "maple.yaml"


@pytest.fixture(autouse=True)
def _pool_scope():
    """Select the test pool (and its cluster.yaml) for every test, and clear
    it afterwards."""
    scope = promql.load_scope(str(CLUSTER_FILE), None, "24h")
    promql.set_scope(scope, promql.load_cluster(str(CLUSTER_FILE)))
    try:
        yield scope
    finally:
        promql.set_scope(None)


# ─────────────────────────────────────────────────────────────────────────────
# The recorded Prometheus fixture.
# ─────────────────────────────────────────────────────────────────────────────

class RecordedRequest:
    def __init__(self, path: str, query: Optional[str]) -> None:
        self.path = path
        self.query = query

    def __repr__(self) -> str:
        return f"RecordedRequest({self.path!r}, {self.query!r})"


class _Series:
    """Labelled samples, aggregated on read the way PromQL would."""

    def __init__(self, rows: list[dict]) -> None:
        self.rows = rows

    @staticmethod
    def _keep(rows: list[dict], matchers: str) -> list[dict]:
        for label, value in re.findall(r'(\w+)="([^"]*)"', matchers):
            if label == "le":
                continue
            rows = [r for r in rows if str(r.get(label, value)) == value]
        for label, value in re.findall(r'(\w+)=~"([^"]*)"', matchers):
            rows = [r for r in rows
                    if re.fullmatch(value, str(r.get(label, "")))]
        return rows

    def select(self, query: str) -> list[dict]:
        # Each selector's own matchers pick its rows, and the selectors of
        # one query are joined: `a{x} or a{y}` reads the rows of either, not
        # the rows that match x and y at once (R17: HL-001 reads each prefix
        # producer on the picks of its own role, one selector per role).
        blocks = re.findall(r"\{([^{}]*)\}", query) or [query]
        picked: list[int] = []
        for block in blocks:
            for row in self._keep(self.rows, block):
                i = next(n for n, r in enumerate(self.rows) if r is row)
                if i not in picked:
                    picked.append(i)
        rows = [self.rows[i] for i in sorted(picked)]
        return [{"labels": {k: str(v) for k, v in r.items() if k != "value"},
                 "value": float(r["value"])} for r in rows]

    def aggregate(self, query: str) -> Optional[float]:
        rows = self.select(query)
        if not rows:
            return None
        values = [r["value"] for r in rows]
        head = query.split("(", 1)[0]
        if head == "avg":
            return sum(values) / len(values)
        if head == "count":
            return float(len(values))
        if head == "max":
            return max(values)
        if head == "min":
            return min(values)
        return sum(values)


class PromFixture:
    """A query string -> response map, plus a few editing helpers.

    Matching is exact on the query string first, then by registered regex in
    insertion order. Exact-first, and last-registered-pattern-last, means a
    hand-edited edge case can always be layered over the recorded baseline.
    """

    def __init__(self) -> None:
        self.scalars: dict[str, Optional[float]] = {}
        self.patterns: list[tuple[re.Pattern, Any]] = []
        self.empty: set[str] = set()
        self.http_errors: dict[str, int] = {}
        self.absent: set[str] = set()
        self.requests: list[RecordedRequest] = []
        self.unreachable = False
        self.pinned_overrides: dict[str, str] = {}

    # ── editing ──────────────────────────────────────────────────────────
    def set_scalar(self, query: str, value: Optional[float]) -> None:
        self.scalars[query] = value

    def set_pattern(self, regex: str, value: Any) -> None:
        self.patterns.append((re.compile(regex), value))

    def set_series(self, regex: str, rows: list[dict]) -> None:
        """Register LABELLED samples for any query matching `regex`.

        Rows look like {"pod": "...-prefill-3", "value": 0.61}. A query that
        matches gets all of them, after label filtering; a scalar read of the
        same query gets them aggregated by whatever function the query opens
        with. Crude by design — enough to prove scoping and attribution, not a
        PromQL engine.
        """
        self.patterns.append((re.compile(regex), _Series(rows)))

    def set_empty_result(self, query: str) -> None:
        self.empty.add(query)

    def set_http_error(self, query: str, status: int = 503) -> None:
        self.http_errors[query] = status

    def set_unreachable(self) -> None:
        self.unreachable = True

    def set_absent(self, metric: str) -> None:
        """Make a metric ABSENT the way the cluster makes it absent.

        Three things have to be true at once, which is exactly why the
        confident-zero bug is easy to write: absent_over_time returns 1, the
        series count is empty, and ANY aggregation over the metric returns an
        EMPTY RESULT rather than 0. That last one is the dangerous part.
        """
        self.absent.add(metric)
        self.set_pattern(
            r"absent_over_time\(" + re.escape(metric) + r"\{", 1.0)
        self.set_pattern(r"count\(" + re.escape(metric) + r"\{", None)
        self.set_pattern(
            r"(?:sum|avg|max|min|quantile)\([^)]*" + re.escape(metric), None)

    def set_pinned_verified_on(self, key: str, iso_date: str) -> None:
        self.pinned_overrides[key] = iso_date

    # ── reading ──────────────────────────────────────────────────────────
    def get(self, query: str) -> Optional[float]:
        return self.eval(query)

    def _lookup(self, query: str) -> Any:
        """Resolve a query to a scalar, a _Series, or None. Exact wins."""
        if query in self.http_errors:
            from detectors.headroom.errors import QueryError

            raise QueryError(f"HTTP {self.http_errors[query]} (fixture)")
        if query in self.empty:
            return None
        if query in self.scalars:
            return self.scalars[query]
        # Newest pattern first, so a test's override layers cleanly over the
        # recorded baseline instead of needing to delete it.
        for pattern, value in reversed(self.patterns):
            if pattern.search(query):
                return value
        return None

    def eval(self, query: str) -> Optional[float]:
        """The scalar read, used by guards.check()."""
        found = self._lookup(query)
        if isinstance(found, _Series):
            return found.aggregate(query)
        if callable(found):
            return found(query)
        return found

    def samples(self, query: str) -> list[dict]:
        """Per-sample results, for the labelled() path."""
        found = self._lookup(query)
        if isinstance(found, _Series):
            return found.select(query)
        if callable(found):
            found = found(query)
        return [] if found is None else [{"labels": {}, "value": found}]

    # ── the query callable models and the CLI see ────────────────────────
    #
    # `at` is accepted and ignored. It is in the signature so this can be
    # dropped in as promql.instant_query directly, which is how the CLI tests
    # substitute the whole transport: one monkeypatch, no partials, and no
    # chance of a real request slipping through a path I forgot to patch.
    def query_fn(self, name: str, pql: str, window: str,
                 at: Optional[str] = None):
        from detectors.headroom.promql import QueryResult

        self.requests.append(RecordedRequest("/api/v1/query", pql))
        if self.unreachable:
            from detectors.headroom.errors import PrometheusUnreachable

            raise PrometheusUnreachable("fixture set_unreachable()")
        if pql in self.http_errors:
            from detectors.headroom.errors import QueryError

            raise QueryError(
                f"query {name!r} failed with HTTP {self.http_errors[pql]} "
                f"(fixture)")
        rows = self.samples(pql)
        if not rows:
            return QueryResult(name, pql, window, is_empty=True)
        return QueryResult(name, pql, window, samples=tuple(rows))


# ─────────────────────────────────────────────────────────────────────────────
# The invented day every test starts from (no real value: owner, 2026-12-04).
# ─────────────────────────────────────────────────────────────────────────────

OBSERVED = {
    # §4.1 prefix placement. 40M miss tokens split five ways, from the
    # prefix producer whose index holds prefill pods, on prefill picks: the
    # only producer HL-001 reads (R3/R17). Mostly lower-tier and uncached;
    # only `filtered` and `not_picked` are placement-fixable, and the other
    # three are here so a test can prove the model ignores them.
    "miss_total": 40_000_000.0,
    "miss_filtered": 400_000.0,            #  1%
    "miss_lower_tier": 18_000_000.0,       # 45%
    "miss_peer_lower_tier": 400_000.0,     #  1%
    "miss_not_picked": 3_200_000.0,        #  8%
    "miss_uncached": 18_000_000.0,         # 45%
    "prompt_tokens_24h": 1_500_000_000.0,
    # The producer whose index holds DECODE pods, on the same prefill picks.
    # A decode pod can never serve the prefill, so all of this is the
    # artifact: the old sum over producers read it as `filtered`, and counted
    # every prompt twice. A correct query reads none of it.
    "decode_index_filtered": 38_000_000.0,
    "decode_index_prompt_tokens": 1_500_000_000.0,
    "gap_a": 0.98,                   # the picker is FINE
    "gap_b": 0.95,                   # each producer on its own role (R3)
    "local_compute_share": 0.02,     # the engine-side ceiling
    # §4.2 prefill KV imbalance. The test pool's 24 prefill pods, 0.002 ->
    # 0.31 (155x), mean 0.19, so mean/max = 0.6129 and 24 - 24*0.6129 =
    # 9.29 pods idle.
    # NOTE: 0.98 is Gap A, a prefix-placement ratio. It is NOT a KV usage.
    # Conflating the two would push max usage past the 0.80 saturation gate
    # and suppress this entry for the wrong reason.
    "prefill_pods": 24,
    "kv_min": 0.002,
    "kv_max": 0.31,
    "kv_mean": 0.19,
    "kv_median": 0.17,
    "kv_spread": 155.0,
    "decode_spread": 4.0,
    "cv": 0.6,
    # §4.3 request waste. A healthy-looking denominator with no numerator.
    "total_requests_24h": 864_000.0,     # 10 requests/s
    # Measured from prefix_prompt_tokens_sum / _count over 24h. This is the
    # one input to HL-004 that IS measured; everything downstream of it is
    # speculative because reprefills_per_expiry is a guess.
    "avg_prompt_tokens": 2_000.0,
    # §4.4 NIXL
    "nixl_expired_24h": 150.0,
    # §4.5 dark
    "mfu_series": 40.0,              # one per server pod
    "dcgm_series": 160.0,            # scoped: 40 pods x 4 GPUs
    "dcgm_pods": 40.0,
    "dcgm_avg_util": 50.0,
    "stale_endpoints": 0.0,
    "epp_active_rps": 10.0,
    # p99 of llm_d_epp_flow_control_pool_saturation (stage effective) over
    # the day. Below the 0.60 gate.
    "pool_saturation_p99": 0.45,
}

#: The test pool's prefix producers (detectors/core/testdata/rules/fitted.yaml,
#: prefix_producers): which pods each one's index holds.
PREFILL_INDEX_PRODUCER = "approx-prefix-cache-producer"
DECODE_INDEX_PRODUCER = "decode-prefix-producer"

# The 24 prefill pods, spanning 0.002 -> 0.31 at mean 0.19.
# The 22 middle pods carry whatever is left over, so avg() over the list is
# exactly the mean and max/min is exactly 155x. That makes mean/max = 0.6129
# and the headline 9.29 effective pods fall out of the model rather than
# being asserted into it.
_KV_REST = (OBSERVED["kv_mean"] * OBSERVED["prefill_pods"]
            - OBSERVED["kv_max"] - OBSERVED["kv_min"]) / 22
PREFILL_KV_PODS = (
    [{"pod": "maple-prefill-0", "llm_d_ai_role": "prefill",
      "value": OBSERVED["kv_max"]},
     {"pod": "maple-prefill-1", "llm_d_ai_role": "prefill",
      "value": OBSERVED["kv_min"]}]
    + [{"pod": f"maple-prefill-{i}", "llm_d_ai_role": "prefill",
        "value": _KV_REST} for i in range(2, 24)]
)
DECODE_KV_PODS = [
    # Decode is comparatively even — 4x (0.10 -> 0.40), versus prefill's
    # 155x. Prefill is ~39x more uneven. That contrast is what rules out
    # "this is just how the workload looks".
    {"pod": f"maple-decode-{i}", "llm_d_ai_role": "decode",
     "value": 0.10 + 0.02 * i} for i in range(16)
]


def _epp_rows(value: float, **labels) -> list[dict]:
    """One v7 row at `value`, plus the two warm shadows at ZERO.

    The shadows are in every EPP fixture on purpose. An unscoped query over
    this returns three series, and anything that averages or counts them is
    diluted by 3x. That is the poisoning this package's scoping prevents, and
    §14.1 asserts it.
    """
    active = dict(labels)
    active.update({"app_kubernetes_io_name": "maple-production-epp-v7",
                   "value": value})
    rows = [active]
    for shadow in SHADOWS:
        row = dict(labels)
        row.update({"app_kubernetes_io_name": f"maple-production-epp-{shadow}",
                    "value": 0.0})
        rows.append(row)
    return rows


#: The InferencePool today's EPPs report (the `name` label).
INFERENCE_POOL = "maple-production"


def install_traffic(f: "PromFixture", rows: list[dict],
                    pools: Optional[list[dict]] = None,
                    namespace: str = NS.split('"')[1]) -> None:
    """Answer the traffic check's two questions.

    `rows` are requests per EPP ({"app_kubernetes_io_name", "value"}, plus
    "namespace" when not the pool's). `pools` are the EPP-to-InferencePool
    rows; by default every EPP in `rows` reports INFERENCE_POOL.
    """
    from detectors.core import traffic as core_traffic

    rows = [{"namespace": namespace, **r} for r in rows]
    if pools is None:
        pools = [{"namespace": r["namespace"],
                  "app_kubernetes_io_name": r["app_kubernetes_io_name"],
                  "name": INFERENCE_POOL, "value": 1.0} for r in rows]
    f.set_series("^" + re.escape(core_traffic.TRAFFIC_QUERY) + "$", rows)
    # The pods form (a live run asks it) gets the same rows. They carry no
    # `pod`, so each router is told by its app label.
    f.set_series("^" + re.escape(core_traffic.POD_TRAFFIC_QUERY) + "$", rows)
    f.set_series("^" + re.escape(core_traffic.EPP_POOL_QUERY) + "$", pools)


def _install_baseline(f: PromFixture) -> None:
    """Everything the five models ask for, at its invented value.

    Order matters only in that later patterns win, so the generic guard-sweep
    defaults go FIRST and the interesting per-metric cases override them.
    """
    # ── guard sweep defaults: present and moving ─────────────────────────
    f.set_pattern(r"^absent_over_time\(", 0.0)
    f.set_pattern(r"^count\(", 20.0)
    f.set_pattern(r"^sum\(increase\(", 1.0)
    f.set_pattern(r"^sum by ", 1.0)
    f.set_pattern(r"^avg\(", 0.5)
    f.set_pattern(r"^max\(", 1.0)
    f.set_pattern(r"^quantile\(", 0.5)

    # Run-level data trust: healthy. Zero means trustworthy here, and this is
    # the ONE place in the package where a zero is good news.
    f.set_pattern(r"llm_d_epp_flow_control_stale_endpoints",
                  OBSERVED["stale_endpoints"])
    f.set_pattern(r"llm_d_epp_flow_control_pool_saturation",
                  OBSERVED["pool_saturation_p99"])
    # The traffic check (detectors.core.traffic): v7 carries all of the
    # pool's requests over the day, and all three EPPs report the pool.
    install_traffic(f, _epp_rows(OBSERVED["total_requests_24h"]))

    # ── HL-001 prefix placement ──────────────────────────────────────────
    # Labelled like the real series: the prefill-index producer on prefill
    # picks (read), and the decode-index producer on the same picks (the
    # artifact, never read).
    own = {"plugin_name": PREFILL_INDEX_PRODUCER, "endpoint_role": "prefill"}
    other = {"plugin_name": DECODE_INDEX_PRODUCER, "endpoint_role": "prefill"}
    miss_rows = (
        _epp_rows(OBSERVED["miss_filtered"], reason="filtered", **own)
        + _epp_rows(OBSERVED["miss_lower_tier"], reason="lower_tier", **own)
        + _epp_rows(OBSERVED["miss_peer_lower_tier"], reason="peer_lower_tier", **own)
        + _epp_rows(OBSERVED["miss_not_picked"], reason="not_picked", **own)
        + _epp_rows(OBSERVED["miss_uncached"], reason="uncached", **own)
        + _epp_rows(OBSERVED["decode_index_filtered"], reason="filtered", **other))
    f.set_series(
        r"sum by \(reason\) \(increase\(llm_d_epp_prefix_gpu_miss_tokens_total", miss_rows)
    f.set_series(
        r"sum by \(endpoint_role, reason\) \(increase\("
        r"llm_d_epp_prefix_gpu_miss_tokens_total", miss_rows)
    f.set_series(r"sum\(increase\(llm_d_epp_prefix_prompt_tokens_sum",
                 _epp_rows(OBSERVED["prompt_tokens_24h"], **own)
                 + _epp_rows(OBSERVED["decode_index_prompt_tokens"], **other))
    f.set_series(r"llm_d_epp_prefix_prompt_tokens_sum.*"
                 r"llm_d_epp_prefix_prompt_tokens_count",
                 _epp_rows(OBSERVED["avg_prompt_tokens"]))
    # Gap A: the picker uses what it is given. Gap B: read per producer on its own
    # role (R3), the filter keeps almost all of it.
    f.set_pattern(r"llm_d_epp_prefix_predicted_cached_tokens_sum.*"
                  r"llm_d_epp_prefix_best_predicted_cached_tokens_sum",
                  OBSERVED["gap_a"])
    f.set_pattern(r"llm_d_epp_prefix_best_predicted_cached_tokens_sum.*"
                  r"llm_d_epp_prefix_best_available_cached_tokens_sum",
                  OBSERVED["gap_b"])
    f.set_series(
        r"sum by \(source\) \(increase\(vllm:prompt_tokens_by_source_total",
        [{"source": "local_compute",
          "value": OBSERVED["prompt_tokens_24h"]
          * OBSERVED["local_compute_share"]},
         {"source": "local_cache",
          "value": OBSERVED["prompt_tokens_24h"]
          * (1 - OBSERVED["local_compute_share"])}])
    # Q7: load_override share of affinity-filter decisions: 0.8%.
    f.set_pattern(r"llm_d_epp_prefix_cache_affinity_filter_decisions_total"
                  r'\{[^}]*outcome="load_override"\}.*'
                  r"llm_d_epp_prefix_cache_affinity_filter_decisions_total",
                  0.008)

    # ── HL-002 prefill KV imbalance ──────────────────────────────────────
    f.set_series(r"avg by \(pod\) \(avg_over_time\(vllm:kv_cache_usage_perc",
                 PREFILL_KV_PODS + DECODE_KV_PODS)
    f.set_pattern(r"avg\(avg_over_time\(vllm:kv_cache_usage_perc.*prefill",
                  OBSERVED["kv_mean"])
    f.set_pattern(r"quantile\(0\.5, avg_over_time\(vllm:kv_cache_usage_perc",
                  OBSERVED["kv_median"])
    f.set_pattern(r"max\(avg_over_time\(vllm:kv_cache_usage_perc.*prefill.*"
                  r"min\(avg_over_time", OBSERVED["kv_spread"])
    f.set_pattern(r"max\(avg_over_time\(vllm:kv_cache_usage_perc.*decode.*"
                  r"min\(avg_over_time", OBSERVED["decode_spread"])
    f.set_pattern(r"max\(max_over_time\(vllm:kv_cache_usage_perc",
                  OBSERVED["kv_max"])
    # The most prefill pods serving at one time: every pod, all day.
    f.set_pattern(r"^max_over_time\(count\(count by \(pod\) "
                  r"\(vllm:kv_cache_usage_perc", float(OBSERVED["prefill_pods"]))
    # The saturation gate over the 24h lookback. Nothing is suffering in a
    # sustained way. The two "share of the window" reads are a ~0.1% spike,
    # well under the 1% sustained limit.
    #
    # Note the two windows carefully. The GUARD reads 7d and sees a handful of
    # preemptions, so the counter is alive. The GATE reads 24h and sees zero,
    # so nothing is saturated today. If the 7d read were also zero the guard
    # would correctly classify the counter as scraped_but_flat and demote the
    # entry to dark — which is the right behaviour, and is exactly what
    # test_scraped_but_flat_also_demotes sets up on purpose.
    f.set_pattern(r"sum\(increase\(vllm:num_preemptions_total[^[]*\[7d\]", 3.0)
    f.set_pattern(r"sum\(increase\(vllm:num_preemptions_total[^[]*\[24h\]", 0.0)
    f.set_pattern(r"^avg_over_time\(\(max\(vllm:kv_cache_usage_perc", 0.001)
    # GAUGE. No _total suffix, and the fixture would not answer one if asked.
    f.set_pattern(r"^avg_over_time\(\(max\(vllm:num_requests_waiting_by_reason",
                  0.001)
    f.set_pattern(r"llm_d_epp_std_dev_kv_cache_utilization.*"
                  r"llm_d_epp_average_kv_cache_utilization", OBSERVED["cv"])
    f.set_series(r"sum by \(pod\) \(increase\(vllm:prompt_tokens_total",
                 [{"pod": p["pod"], "value": 60_000_000.0 + 2_000_000.0 * i}
                  for i, p in enumerate(PREFILL_KV_PODS)])

    # ── HL-003 request waste: the EPP outcome counter is ABSENT ──────────
    # This is the demonstration. An absent numerator over a healthy 864k
    # denominator must go DARK, not produce a confident 0.0%.
    f.set_absent("llm_d_epp_request_outcome_total")
    f.set_pattern(r"sum\(increase\(llm_d_epp_request_total",
                  OBSERVED["total_requests_24h"])
    f.set_pattern(r"vllm:e2e_request_latency_seconds_count",
                  1_728_000.0)                   # each request twice (P/D)
    # Only a bound vLLM really writes is answered; an invented le is empty.
    f.set_pattern(r'vllm:e2e_request_latency_seconds_bucket\{[^}]*le="30\.0"',
                  1_710_720.0)                   # 99%

    # ── HL-004 NIXL expiry ───────────────────────────────────────────────
    f.set_pattern(r"sum\(increase\(vllm:nixl_num_kv_expired_reqs_total",
                  OBSERVED["nixl_expired_24h"])
    f.set_series(
        r"sum by \(pod\) \(increase\(vllm:nixl_num_kv_expired_reqs_total",
        [{"pod": "maple-decode-3", "value": 90.0},
         {"pod": "maple-decode-11", "value": 60.0}])
    # +2,500/24h. Far more notifications than expiries, which is the finding:
    # the remote side keeps answering after the local side gave up.
    f.set_pattern(
        r"sum\(increase\(vllm:nixl_num_notifications_after_expiry_total",
        2500.0)
    # Genuinely zero here. A pool may have no exposure to upstream issue
    # #3104, so this is declared `guard: optional` in the manifest and a
    # zero read does not block the entry.
    f.set_pattern(r"sum\(increase\(vllm:nixl_num_failed_transfers_total", 0.0)

    # ── HL-005 dark family ───────────────────────────────────────────────
    # THE TRAP, reproduced exactly: scraped, one series per server, increase over 7d
    # EXACTLY 0, and absent_over_time returns 0 meaning "not absent". A
    # presence check alone passes these as healthy.
    for metric in ("vllm:estimated_flops_per_gpu_total",
                   "vllm:estimated_write_bytes_per_gpu_total",
                   "vllm:estimated_read_bytes_per_gpu_total"):
        f.set_pattern(r"absent_over_time\(" + re.escape(metric), 0.0)
        f.set_pattern(r"count\(" + re.escape(metric), OBSERVED["mfu_series"])
        f.set_pattern(r"sum\(increase\(" + re.escape(metric), 0.0)

    # The predictor family: all five names absent, scoped to the active EPP.
    for metric in ("llm_d_epp_predicted_ttft_seconds",
                   "llm_d_epp_predicted_tpot_seconds",
                   "llm_d_epp_prediction_failures_total",
                   "llm_d_epp_request_slo_violation_total"):
        f.set_absent(metric)

    # DCGM: present AND moving. 160 scoped series, live. The opposite of dark-by-
    # absence, and the only entry whose fix is free.
    f.set_pattern(r"absent_over_time\(DCGM_FI_DEV_GPU_UTIL", 0.0)
    f.set_pattern(r"count\(DCGM_FI_DEV_GPU_UTIL", OBSERVED["dcgm_series"])
    f.set_pattern(r"count\(count by \(exported_pod\) \(DCGM_FI_DEV_GPU_UTIL",
                  OBSERVED["dcgm_pods"])
    f.set_pattern(r"avg\(avg_over_time\(DCGM_FI_DEV_GPU_UTIL",
                  OBSERVED["dcgm_avg_util"])
    f.set_pattern(r"sum\(increase\(DCGM_FI_DEV_GPU_UTIL", 1234.0)

    # Sampled histograms: real data, partial. Caps dependents at 'modeled'.
    for metric in ("vllm:kv_block_reuse_gap_seconds_count",
                   "vllm:kv_block_lifetime_seconds_count",
                   "vllm:kv_block_idle_before_evict_seconds_count"):
        f.set_pattern(r"absent_over_time\(" + re.escape(metric), 0.0)
        f.set_pattern(r"count\(" + re.escape(metric), 24.0)   # the prefill pods
        f.set_pattern(r"sum\(increase\(" + re.escape(metric), 500_000.0)


@pytest.fixture
def fixture() -> PromFixture:
    f = PromFixture()
    _install_baseline(f)
    return f


@pytest.fixture
def golden_fixture(fixture: PromFixture) -> PromFixture:
    """Same thing, named for the §14.8 end-to-end test."""
    return fixture


# ─────────────────────────────────────────────────────────────────────────────
# Contexts and ledgers.
# ─────────────────────────────────────────────────────────────────────────────

QUERY_END = datetime(2026, 11, 12, 16, 20, tzinfo=timezone.utc)


def make_ctx(f: PromFixture, mode: str = "tokens_and_dollars",
             at: Optional[datetime] = None,
             tier_cap: Optional[str] = None,
             overrides: Optional[dict] = None,
             window_hours: int = 24,
             pool_facts: Optional[dict] = None):
    """A RunContext wired to the fixture. No clock, no network, no filesystem.
    The pool's facts (levels, baselines, GPU type) are the test pool's, read
    as headroom reads them, unless `pool_facts` gives others."""
    from detectors.headroom import guards as guards_mod
    from detectors.headroom import headroom
    from detectors.headroom import promql as promql_mod
    from detectors.headroom.config import CostModel, Manifest
    from detectors.headroom.context import RunContext
    from detectors.headroom.windows import window_id, window_index

    if pool_facts is None:
        cluster = promql_mod.load_cluster(str(CLUSTER_FILE))
        pool_facts = headroom.pool_fact_fns(cluster, cluster.pool_ids()[0])

    cost = CostModel.load(COST_MODEL)
    manifest = Manifest.load()
    query_end = at or QUERY_END
    widx = window_index(query_end, window_hours)

    def const_fn(key: str):
        if overrides and key in overrides:
            return overrides[key]
        return cost.const(key)

    def guard_fn(metric: str):
        return guards_mod.check(
            metric, manifest.scope_for(metric), "7d",
            q=f.eval, manifest=manifest.data,
            sampled=manifest.sampled_metrics)

    return RunContext(
        query_fn=f.query_fn, guard_fn=guard_fn, const_fn=const_fn,
        query_end=query_end, window_id=window_id(widx, window_hours),
        window_index=widx, window_hours=window_hours,
        lookback="24h", guard_window="7d", mode=mode, tier_cap=tier_cap,
        tier_fn=cost.tier_of, **pool_facts,
    )


def run_all(ctx) -> list:
    """All five models, in ledger order."""
    from detectors.headroom.opportunities import (
        dark_instrumentation, nixl_expiry, prefill_kv_imbalance,
        prefix_placement, request_waste,
    )

    out = [
        prefill_kv_imbalance.run(ctx),
        prefix_placement.run(ctx),
        nixl_expiry.run(ctx),
        request_waste.run(ctx),
    ]
    out.extend(dark_instrumentation.run(ctx))
    return out


@pytest.fixture
def db(tmp_path):
    """A fresh ledger with the schema applied."""
    from detectors.headroom.state import Ledger

    ledger = Ledger.initialize(tmp_path / "headroom_state.db")
    ledger.state_dir = tmp_path  # type: ignore[attr-defined]
    try:
        yield ledger
    finally:
        ledger.close()


@pytest.fixture
def state_dir(tmp_path, monkeypatch):
    """A $HEADROOM_STATE directory with the schema applied."""
    from detectors.headroom.state import Ledger

    for sub in ("", "runs", "raw", "reports", "logs", "backups"):
        (tmp_path / sub).mkdir(parents=True, exist_ok=True)
    Ledger.initialize(tmp_path / "headroom_state.db").close()
    monkeypatch.setenv("HEADROOM_STATE", str(tmp_path))
    monkeypatch.setenv("PROM_URL", "https://prometheus.maple-serving.svc:9090")
    return tmp_path


def opportunity_modules() -> dict:
    from detectors.headroom.opportunities import (
        dark_instrumentation, nixl_expiry, prefill_kv_imbalance,
        prefix_placement, request_waste,
    )

    return {
        "prefill_kv_imbalance": prefill_kv_imbalance,
        "prefix_placement": prefix_placement,
        "nixl_expiry": nixl_expiry,
        "request_waste": request_waste,
        "dark_instrumentation": dark_instrumentation,
    }


# ─────────────────────────────────────────────────────────────────────────────
# Window-keyed state helpers. These take a WINDOW ID, never a date.
# ─────────────────────────────────────────────────────────────────────────────

ENTRY_UNITS = {
    "HL-001-prefix-placement": "tokens/day",
    "HL-002-prefill-kv-imbalance": "effective_pods",
    "HL-003-request-waste": "requests/day",
    "HL-004-nixl-expiry": "requests/day",
}


def widx_of(window_id_str: str, window_hours: int = 24) -> int:
    """Invert a window id back to its index, so tests can name windows."""
    from detectors.headroom.windows import window_index

    body = window_id_str.split("-", 1)[1]
    if "T" in body:
        day, hour = body.split("T")
        dt = datetime(int(day[:4]), int(day[4:6]), int(day[6:8]),
                      int(hour), tzinfo=timezone.utc)
    else:
        dt = datetime(int(body[:4]), int(body[4:6]), int(body[6:8]),
                      tzinfo=timezone.utc)
    return window_index(dt, window_hours)


def _rec(window_id_str: str, window_hours: int = 24,
         stale_endpoints: float = 0.0, data_trust: Optional[str] = None,
         at: Optional[str] = None, cost_model_hash: str = "h0",
         code_version: str = "test"):
    from detectors.headroom import guards as guards_mod
    from detectors.headroom.state import RunRecord
    from detectors.headroom.windows import window_bounds

    widx = widx_of(window_id_str, window_hours)
    start, _ = window_bounds(widx, window_hours)
    trust = guards_mod.classify_data_trust(stale_endpoints)
    if data_trust is not None:
        trust = {"data_trust": data_trust,
                 "tier_cap": None if data_trust == "ok" else "speculative",
                 "reason": f"forced {data_trust} by the test",
                 "blocks_close_out": data_trust != "ok"}
    query_end = (datetime.fromisoformat(at.replace("Z", "+00:00"))
                 if at else start)
    return RunRecord(
        window_index=widx, window_hours=window_hours,
        window_id=window_id_str, query_end=query_end,
        started_at=at or start.isoformat(), mode="tokens_and_dollars",
        lookback_hours=24, guard_window_days=7, code_version=code_version,
        cost_model_hash=cost_model_hash, epp_scope=EPP_SCOPE,
        prom_url="https://prometheus.test:9090",
        stale_endpoints_max=stale_endpoints,
        data_trust=trust["data_trust"], data_trust_reason=trust["reason"],
        tier_cap=trust["tier_cap"],
    )


class FakeEntry:
    """A minimal Opportunity-shaped object for state tests.

    Not a real Opportunity, because the state layer only needs the attributes
    it actually reads; constructing a real one requires full arithmetic and
    assumptions, which would make every state test a model test too.
    """

    category = "headroom"

    def __init__(self, entry_id: str, value: float,
                 unit: Optional[str] = None, tier: str = "modeled",
                 status: str = "open") -> None:
        self.entry_id = entry_id
        self.title = entry_id
        self.recoverable = value
        self.unit = unit or ENTRY_UNITS.get(entry_id, "tokens/day")
        self.recoverable_secondary: dict = {}
        self.actionable_secondary: dict = {}
        self.actionable_reason = ""
        self.tier = tier
        self.tier_map = {self.unit: tier}
        self.tier_reason = "test"
        self.assumptions: tuple = ()
        self.arithmetic: tuple = ()
        self.guards: tuple = ()
        self.caveats: tuple = ()
        self.discount_applied = None
        self.discount_reason = ""
        self.recommended_action = ""
        self.action_kind = "plugin_ordering"
        self.action_is_write = False
        self.how_to_verify = ""
        self.verify_query = ""
        self.queries: tuple = ()
        self.context_metrics: dict = {}
        self.model_version = "1"
        self.status = status
        self.suppressed_reason = "" if status == "open" else "test"

    def recoverable_in(self, unit: str):
        return self.recoverable if unit == self.unit else None

    def actionable_in(self, unit: str):
        return self.recoverable_in(unit)

    def tier_for(self, unit: str):
        return self.tier_map.get(unit)

    def all_units(self) -> list[str]:
        return [self.unit]


def apply_run(db, window: str, value: float,
              entry_id: str = "HL-001-prefix-placement",
              at: Optional[str] = None, stale_endpoints: float = 0.0,
              data_trust: Optional[str] = None, window_hours: int = 24,
              cost_model_hash: str = "h0", close_out_blocked: bool = False,
              **kwargs) -> dict:
    """Record one run landing in `window`. Window-keyed, never date-keyed."""
    rec = _rec(window, window_hours, stale_endpoints, data_trust, at,
               cost_model_hash)
    run_id = db.start_run(rec)
    db.backfill_gaps(rec.window_index, window_hours)
    coverage = db.record_coverage(run_id, rec, "ok")
    entry = FakeEntry(entry_id, value, **kwargs)
    result = db.upsert_measurement(run_id, rec, entry, coverage)
    cov = db.coverage_summary(window_hours, ending_at=rec.window_index)
    blocked = close_out_blocked or rec.data_trust != "ok" or not cov["sufficient"]
    db.update_lifecycle(run_id, rec, entry, coverage,
                        close_out_blocked=blocked,
                        close_out_block_reason="test" if blocked else "",
                        measurement_refused=result["refused"])
    db.finish_run(run_id, "ok")
    return {"run_id": run_id, "coverage": coverage, "measurement": result}


def skip_window(db, window: str, window_hours: int = 24) -> None:
    """A window nobody ran. Materialized as a gap, not inferred from absence.

    Implemented by advancing the backfill cursor past it: the next real run
    sees the hole and fills it, which is exactly the production path.
    """
    from detectors.headroom.windows import window_bounds

    widx = widx_of(window, window_hours)
    start, end = window_bounds(widx, window_hours)
    db.conn.execute(
        """INSERT OR IGNORE INTO window_coverage (
               window_index, window_hours, window_id, window_start,
               window_end, state, state_reason, run_id, run_count,
               superseded_count, data_trust, recorded_at)
           VALUES (?,?,?,?,?, 'gap',
                   'no run landed in this window — this is NOT a zero',
                   NULL, 0, 0, NULL, ?)""",
        (widx, window_hours, window, start.isoformat(), end.isoformat(),
         datetime.now(timezone.utc).isoformat()),
    )
    db.conn.commit()


def open_entry(db, entry_id: str, baseline: Optional[float] = None,
               first_seen_window: Optional[str] = None,
               window_hours: int = 24) -> str:
    """Seed an entry as already open, without running a measurement."""
    from detectors.headroom.windows import window_bounds

    widx = (widx_of(first_seen_window, window_hours)
            if first_seen_window else widx_of("W24-20261111", window_hours))
    wid = first_seen_window or "W24-20261111"
    start, _ = window_bounds(widx, window_hours)
    unit = ENTRY_UNITS.get(entry_id, "tokens/day")
    db.conn.execute(
        """INSERT OR REPLACE INTO entry_state (
               entry_id, status, judgement, first_seen_window,
               last_data_window, last_eval_window, first_seen_window_id,
               first_seen_at, age_windows, observed_windows,
               gap_windows_since_first_seen,
               consecutive_data_windows_open,
               consecutive_data_windows_below,
               current_value, current_unit, current_tier,
               baseline_value, baseline_window, peak_value, peak_window,
               updated_at)
           VALUES (?, 'open', 'sufficient_coverage', ?,?,?,?,?,
                   0, 1, 0, 1, 0, ?,?,'modeled', ?,?,?,?, ?)""",
        (entry_id, widx, widx, widx, wid, start.isoformat(),
         baseline, unit, baseline, widx, baseline, widx,
         datetime.now(timezone.utc).isoformat()),
    )
    db.conn.commit()
    return entry_id


def close_entry(db, entry_id: str, window: str = "W24-20261111") -> None:
    db.conn.execute(
        "UPDATE entry_state SET status = 'closed', closed_window = ?, "
        "close_reason = 'test' WHERE entry_id = ?",
        (widx_of(window), entry_id))
    db.conn.commit()


def fetch(db, entry_id: str) -> dict:
    row = db.entry_state(entry_id)
    return {} if row is None else dict(row)


def state_of(db, entry_id: str) -> Optional[str]:
    row = db.entry_state(entry_id)
    return None if row is None else row["status"]


def coverage_state_of(db, window: str, window_hours: int = 24) -> Optional[str]:
    row = db.conn.execute(
        "SELECT state FROM window_coverage WHERE window_id = ?",
        (window,)).fetchone()
    return None if row is None else row["state"]


def current_value(db, entry_id: str) -> Optional[float]:
    row = db.entry_state(entry_id)
    return None if row is None else row["current_value"]


def data_window_count(db, lookback: int = 7, window_hours: int = 24) -> int:
    return db.coverage_summary(window_hours, lookback)["data_windows"]


def row_count(db, table: str) -> int:
    return int(db.conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0])


def event_exists(db, window: str, event_type: str) -> bool:
    return bool(db.conn.execute(
        "SELECT 1 FROM entry_event WHERE window_id = ? AND event_type = ?",
        (window, event_type)).fetchone())


def all_entries(db) -> list[dict]:
    return [dict(r) for r in db.all_entry_states()]


def replay(steps) -> Optional[float]:
    """Re-derive the last step of shown work, via the CLI's own checker."""
    from detectors.headroom import headroom

    if not steps:
        return None
    return headroom._eval_substituted(steps[-1].substituted)


_OUT_FOLDERS = iter(range(1, 1_000_000))


def fresh_out(state_dir: Path) -> Path:
    """A new --out folder beside the state folder, one per run, so each run's
    output is its own file (--out is a folder: DIR/<data day>/opportunities.json)."""
    return state_dir.parent / f"out-{next(_OUT_FOLDERS)}"


def output_doc(out: Path) -> dict:
    """The output document a run wrote under `out`, or {} when it wrote none."""
    found = sorted(Path(out).rglob("opportunities.json"))
    assert len(found) <= 1, found
    return json.loads(found[0].read_text()) if found else {}


def package_py_files(skip: set[str] = frozenset({"tests"})):
    for path in PKG.rglob("*.py"):
        if any(part in skip for part in path.parts):
            continue
        if "__pycache__" in path.parts:
            continue
        yield path


def package_files(skip: set[str] = frozenset({"tests"}),
                  suffixes=(".py", ".yaml", ".yml", ".sql", ".md", ".sh")):
    for path in PKG.rglob("*"):
        if not path.is_file() or path.suffix not in suffixes:
            continue
        if any(part in skip for part in path.parts):
            continue
        if "__pycache__" in path.parts:
            continue
        yield path


def write_cluster(path: Path, text: str, *, cost_model: Optional[str] = None) -> Path:
    """A made-up cluster file at `path`, and a cost model for each of its
    pools beside it (cost-models/<pool>.yaml, Phase 1 step 8). The cost
    model is `cost_model` when given, else the test pool's without the line
    that names its namespace. Returns `path`."""
    import yaml as _yaml

    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    if cost_model is None:
        cost_model = "".join(line for line in COST_MODEL.read_text(encoding="utf-8")
                             .splitlines(keepends=True) if not line.startswith("cluster:"))
    doc = _yaml.safe_load(text) or {}
    for pool in doc.get("pools") or []:
        target = path.parent / "cost-models" / f"{pool['id']}.yaml"
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(cost_model, encoding="utf-8")
    # A fit that says only which pods each prefix producer's index holds
    # (R17: HL-001 reads it; no rule levels, so every level reads "not
    # recorded", as with no fit at all).
    fit = {"schema": "fitted/1", "pools": {str(pool["id"]): {
        "prefix_producers": {"from": "the test pool's fit", "index_role": {
            PREFILL_INDEX_PRODUCER: "prefill", DECODE_INDEX_PRODUCER: "decode"}},
        "rules": {}} for pool in doc.get("pools") or []}}
    (path.parent / "rules").mkdir(parents=True, exist_ok=True)
    (path.parent / "rules" / "fitted.yaml").write_text(_yaml.safe_dump(fit, sort_keys=False),
                                                       encoding="utf-8")
    return path

"""HL-002's N: the most prefill pods serving at one time, not the pod names.

A pod replaced in the window (a rollout, a move to another node) has a new
name, so the per-pod question gives it a second row. N must not grow with
that. All names are made up. No network.
"""

from __future__ import annotations

from detectors.headroom.promql import ReplyNotRecordedError

from .conftest import PREFILL_KV_PODS, make_ctx, opportunity_modules

PER_POD = r"avg by \(pod\) \(avg_over_time\(vllm:kv_cache_usage_perc"


def _run(fixture):
    return opportunity_modules()["prefill_kv_imbalance"].run(make_ctx(fixture))


def _count(entry):
    return {a.key: a for a in entry.assumptions}["prefill_pod_count"]


def _rolled_at_noon(fixture):
    """Each of the 24 prefill pods replaced by a pod with a new name; each
    name's own half day keeps its pod's average."""
    renamed = [dict(p, pod=p["pod"].replace("prefill", "prefill-new"))
               for p in PREFILL_KV_PODS]
    fixture.set_series(PER_POD, PREFILL_KV_PODS + renamed)


def test_the_day_with_no_rollout_counts_24_pods(fixture):
    entry = _run(fixture)
    assert entry.context_metrics["prefill_pods"] == 24
    assert entry.context_metrics["pods_removable"] == 9
    assert _count(entry).confidence == "measured"


def test_a_rollout_does_not_double_n_or_the_pods_removable(fixture):
    calm = _run(fixture)
    _rolled_at_noon(fixture)
    rolled = _run(fixture)
    assert rolled.context_metrics["prefill_pod_names"] == 48
    assert rolled.context_metrics["prefill_pods"] == 24
    assert (rolled.context_metrics["pods_removable"]
            == calm.context_metrics["pods_removable"] == 9)
    assert rolled.recoverable == calm.recoverable
    assert _count(rolled).value == 24 and _count(rolled).confidence == "measured"


def test_a_day_recorded_before_the_question_still_models_on_the_names(fixture):
    """No reply to the new question: the row count, as before, said."""
    _rolled_at_noon(fixture)
    asked = fixture.query_fn

    def query_fn(name, pql, window, at=None):
        if name == "Q1_pods_at_once":
            raise ReplyNotRecordedError(name, pql, "2026-11-12T00:00:00Z")
        return asked(name, pql, window, at)

    fixture.query_fn = query_fn
    entry = _run(fixture)
    assert entry.status != "suppressed"
    assert entry.context_metrics["prefill_pods"] == 48
    assert _count(entry).confidence == "modeled"
    assert any("counts twice" in c for c in entry.caveats)


def test_an_answer_above_the_names_is_not_used(fixture):
    fixture.set_pattern(r"^max_over_time\(count\(count by \(pod\) ", 30.0)
    entry = _run(fixture)
    assert entry.context_metrics["prefill_pods"] == 24
    assert _count(entry).confidence == "modeled"

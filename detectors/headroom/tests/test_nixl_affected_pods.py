"""HL-004: the affected pods are the ones with an expiry, not every pod that
serves the counter.

A pod that serves the NIXL counter gets a row in the per-pod question even
when nothing expired there: increase() over a flat counter is 0. Such a pod
is one of the unaffected ones the recommended action compares the affected
ones against.
"""

from __future__ import annotations

from .conftest import make_ctx

PER_POD = r"sum by \(pod\) \(increase\(vllm:nixl_num_kv_expired_reqs_total"


def _run(fixture, rows):
    from detectors.headroom.opportunities import nixl_expiry

    fixture.set_series(PER_POD, rows)
    return nixl_expiry.run(make_ctx(fixture))


def test_a_pod_with_no_expiry_is_not_affected(fixture):
    entry = _run(fixture, [{"pod": "maple-decode-3", "value": 90.0},
                           {"pod": "maple-decode-11", "value": 60.0},
                           {"pod": "maple-decode-4", "value": 0.0},
                           {"pod": "maple-decode-7", "value": 0.0}])
    cm = entry.context_metrics
    assert cm["affected_pods"] == ["maple-decode-11", "maple-decode-3"]
    assert cm["affected_pod_count"] == 2
    assert cm["unaffected_pods"] == ["maple-decode-4", "maple-decode-7"]


def test_every_pod_with_an_expiry_is_affected(fixture):
    entry = _run(fixture, [{"pod": "maple-decode-3", "value": 90.0},
                           {"pod": "maple-decode-11", "value": 60.0}])
    cm = entry.context_metrics
    assert cm["affected_pod_count"] == 2
    assert cm["unaffected_pods"] == []

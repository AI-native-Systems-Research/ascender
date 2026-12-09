"""cluster.yaml's `epp_mode` pool key and `Cluster.routers()` (monitoring-gaps
items 2 and 3). Made-up names only."""
from __future__ import annotations

import pytest

from detectors.core import scope


def _doc(**pool):
    return {"cluster_id": "madeup",
            "pools": [dict({"id": "pool-a", "namespace": "team-a"}, **pool)],
            "epps": [{"name": "epp-a", "pool": "pool-a", "role": "active"},
                     {"name": "epp-b", "pool": "pool-a", "role": "spare"},
                     {"name": "epp-old", "pool": "pool-a", "role": "retired",
                      "since": "2026-10-01"}]}


def test_missing_epp_mode_is_one_and_loads_as_before():
    c = scope.cluster_from_dict(_doc())
    p = c.pool("pool-a")
    assert p.epp_mode == "one"
    assert "epp_mode" not in p.extra


@pytest.mark.parametrize("mode", scope.EPP_MODES)
def test_each_mode_is_accepted(mode):
    assert scope.cluster_from_dict(_doc(epp_mode=mode)).pool("pool-a").epp_mode == mode


def test_a_bad_mode_is_refused_in_plain_words():
    with pytest.raises(scope.ClusterConfigError) as e:
        scope.cluster_from_dict(_doc(epp_mode="all-at-once"))
    msg = str(e.value)
    assert "pools[0].epp_mode" in msg and "failover" in msg and "all-at-once" in msg


def test_routers_are_the_active_and_spare_epps():
    c = scope.cluster_from_dict(_doc(epp_mode="failover"))
    assert [e.name for e in c.routers("pool-a")] == ["epp-a", "epp-b"]
    assert [e.name for e in c.active_epps("pool-a")] == ["epp-a"]

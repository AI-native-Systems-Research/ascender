"""Phase 1 step 8: the "not dark" note names the pool's spare EPPs from
cluster.yaml's roles and the traffic check, never from a list in the code."""
from __future__ import annotations

import re

from .conftest import CLUSTER_FILE

from detectors.headroom import promql
from detectors.core import scope as core_scope
from detectors.headroom.opportunities import dark_instrumentation as di


def test_todays_pool_gets_the_same_words_as_before():
    cluster = promql.load_cluster(str(CLUSTER_FILE))
    scope = core_scope.pool_scope(cluster, cluster.pool_ids()[0])
    items = di.not_dark(cluster, scope)
    assert items[0]["what"] == "Shadow EPP deployments v5, v6 emitting full metric sets at zero"
    assert "scoped to the v7 deployment" in items[0]["correct_response"]
    assert [i["what"] for i in items[1:]] == [i["what"] for i in di.NOT_DARK[1:]]


def test_a_made_up_pool_names_its_own_spares_and_none_is_left_out():
    cluster = core_scope.cluster_from_dict({
        "cluster_id": "zz", "pools": [{"id": "a", "namespace": "n1"}, {"id": "b", "namespace": "n2"}],
        "epps": [{"name": "a-epp-v2", "pool": "a", "role": "active"},
                 {"name": "a-epp-v1", "pool": "a", "role": "spare"},
                 {"name": "b-epp", "pool": "b", "role": "active"}]})
    a = di.not_dark(cluster, core_scope.pool_scope(cluster, "a"))
    assert a[0]["what"] == "Shadow EPP deployments v1 emitting full metric sets at zero"
    assert "scoped to the v2 deployment" in a[0]["correct_response"]
    b = di.not_dark(cluster, core_scope.pool_scope(cluster, "b"))
    assert len(b) == len(di.NOT_DARK) - 1 and "Shadow" not in b[0]["what"]


def test_no_epp_name_is_written_in_the_note():
    assert "{spare_epps}" in di.NOT_DARK[0]["what"]
    assert not re.search(r"\bv\d+\b", di.NOT_DARK[0]["correct_response"])


def test_after_a_rollout_the_epp_in_use_is_not_called_a_shadow():
    """Traffic moved to v6, a declared spare. v6 is the EPP in use, not a
    shadow at zero; v7, declared active but now idle, is a shadow."""
    cluster = promql.load_cluster(str(CLUSTER_FILE))
    scope = core_scope.pool_scope(cluster, cluster.pool_ids()[0], traffic={
        "status": "adapted", "epps": ["maple-production-epp-v6"]})
    items = di.not_dark(cluster, scope)
    assert items[0]["what"] == ("Shadow EPP deployments v5, v7 emitting full "
                                "metric sets at zero")
    assert "scoped to the v6 deployment" in items[0]["correct_response"]


def test_short_names_drop_the_shared_dash_ended_start():
    """No os.path.commonprefix (deprecated in Python 3.15), so this holds on
    every Python version."""
    among = ["x-epp-v5", "x-epp-v6", "x-epp-v7"]
    assert di.short_epp_names(["x-epp-v6", "x-epp-v5"], among) == ["v6", "v5"]
    # The shared start "x-epp-v" is cut back to its last dash.
    assert di.short_epp_names(["x-epp-v8"], ["x-epp-v8", "x-epp-v9"]) == ["v8"]
    # One EPP, or none: nothing is cut.
    assert di.short_epp_names(["x-epp-v5"], ["x-epp-v5"]) == ["x-epp-v5"]
    assert di.short_epp_names(["x-epp-v5"], []) == ["x-epp-v5"]
    # No shared dash-ended start: names stay whole.
    assert di.short_epp_names(["alpha", "beta"], ["alpha", "beta"]) == ["alpha", "beta"]
    # A name equal to the cut start keeps its full form.
    assert di.short_epp_names(["x-"], ["x-", "x-a"]) == ["x-"]


def test_common_prefix_is_by_string_not_by_path():
    assert di._common_prefix(["x-epp-v5", "x-epp-v6"]) == "x-epp-v"
    assert di._common_prefix(["a/bc", "a/bd"]) == "a/b"
    assert di._common_prefix(["same", "same"]) == "same"
    assert di._common_prefix(["abc", "ab"]) == "ab"
    assert di._common_prefix(["abc", "xyz"]) == ""
    assert di._common_prefix([]) == ""

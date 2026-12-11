"""A cost model that leaves values empty (issue #10).

`ascender bootstrap cost` lets the owner leave a value empty. Headroom's
own settings (config.TOOL_SETTINGS) may not be: a cost model that leaves
one empty is a ConfigError naming each, never a TypeError, and none is
filled in. An empty fleet.gpus_per_pod is allowed: HL-002 stays in
effective pods and the GPU-per-pod warnings say it is not given.
"""
from __future__ import annotations

import shutil

import pytest
import yaml

from detectors.core.tests import helpers
from detectors.headroom.opportunities.base import Opportunity
from detectors.headroom.tests.conftest import make_ctx


def _workspace(tmp_path, **windows):
    """The test workspace, with the given windows values in its cost model."""
    ws = tmp_path / "ws"
    shutil.copytree(helpers.TESTDATA, ws)
    path = ws / "cost-models" / "maple.yaml"
    doc = yaml.safe_load(path.read_text())
    doc["windows"].update(windows)
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    return ws, doc


def test_the_settings_and_their_standard_values():
    from detectors.headroom.config import TOOL_SETTINGS, CostModel, setting_problems

    cost = CostModel.load(helpers.TESTDATA / "cost-models" / "maple.yaml")
    assert setting_problems(cost.data) == {}
    # The test pool's cost model gives the standard values.
    assert {k: cost.setting(k) for k in TOOL_SETTINGS} == TOOL_SETTINGS


def test_an_unusable_setting_is_listed_a_missing_one_too():
    from detectors.headroom.config import TOOL_SETTINGS, setting_problems

    doc = {"windows": {"window_hours": None, "lookback_hours": 24,
                       "guard_window_days": "7d", "absent_window_hours": 1.5},
           "pinned_config": {"stale_after_days": 0}}
    assert setting_problems(doc) == {
        "windows.window_hours": "empty",
        "windows.guard_window_days": "'7d', not a whole number above 0",
        "windows.absent_window_hours": "1.5, not a whole number above 0",
        "pinned_config.stale_after_days": "0, not a whole number above 0"}
    # Headroom raises MissingConstant on one that is not there: missing.
    assert setting_problems({}) == {k: "missing" for k in TOOL_SETTINGS}
    assert setting_problems(["a list"]) == {k: "missing" for k in TOOL_SETTINGS}
    # A whole number written as 24.0 is one, and so is a huge one: the
    # check never converts an int to a float (10**400 once overflowed).
    whole = {"windows": {"window_hours": 24.0, "lookback_hours": 10**400,
                         "guard_window_days": 7, "absent_window_hours": 24},
             "pinned_config": {"stale_after_days": 90}}
    assert setting_problems(whole) == {}


@pytest.mark.parametrize("value", [None, 0, -1, 1.5, "24h", True, float("inf"), float("nan")])
def test_every_reader_uses_the_one_check(value):
    """The shared check (setting_problem, setting_problems), which
    `bootstrap status`, `bootstrap cost` and the recorder use, refuses
    exactly what headroom's setting() refuses (review of #10)."""
    from detectors.headroom.config import CostModel, setting_problem, setting_problems
    from detectors.headroom.errors import ConfigError

    assert setting_problem(value)
    assert "windows.lookback_hours" in setting_problems({"windows": {"lookback_hours": value}})
    with pytest.raises(ConfigError):
        CostModel({"windows": {"lookback_hours": value}}).setting("windows.lookback_hours")


@pytest.mark.parametrize("value,word", [
    (None, "windows.lookback_hours is empty"),
    ("a day", "whole number above 0"),
    (1.5, "whole number above 0"),
    (0, "whole number above 0"),
    (True, "whole number above 0"),
])
def test_a_setting_is_never_read_as_a_default(value, word):
    from detectors.headroom.config import CostModel
    from detectors.headroom.errors import ConfigError

    cost = CostModel({"windows": {"lookback_hours": value}})
    with pytest.raises(ConfigError, match=word) as exc:
        cost.setting("windows.lookback_hours")
    assert "headroom's standard is 24" in str(exc.value)


def test_the_pools_cost_model_names_every_empty_setting(tmp_path):
    from detectors.headroom import headroom, promql
    from detectors.headroom.errors import ConfigError

    ws, _doc = _workspace(tmp_path, lookback_hours=None, guard_window_days=None)
    cluster = promql.load_cluster(str(ws / "cluster-test.yaml"))
    with pytest.raises(ConfigError) as exc:
        headroom.load_pool_cost_model(cluster, "maple")
    text = str(exc.value)
    assert "has 2 headroom setting(s) headroom cannot use" in text
    assert "windows.lookback_hours is empty (headroom's standard: 24)" in text
    assert "windows.guard_window_days is empty (headroom's standard: 7)" in text


def test_the_dry_run_stops_with_a_config_error_not_a_type_error(tmp_path, capsys):
    """The crash in issue #10: `run --dry-run` on such a cost model."""
    from detectors.headroom import headroom

    ws, _doc = _workspace(tmp_path, lookback_hours=None)
    code = headroom.main(["--state", str(tmp_path / "state"), "run", "--dry-run",
                          "--cluster", str(ws / "cluster-test.yaml"), "--pool", "maple"])
    err = capsys.readouterr().err
    assert code == headroom.EXIT_CONFIG, err
    assert "windows.lookback_hours is empty (headroom's standard: 24)" in err
    assert "TypeError" not in err


def test_gpus_per_pod_not_given():
    from detectors.headroom import guards

    w = guards.check_gpus_per_pod(None, None, None)
    assert w["code"] == "gpus_per_pod_unmeasured"
    assert guards.NO_GPUS_PER_POD in w["text"]
    w = guards.check_gpus_per_pod(160.0, 40.0, None)
    assert w["code"] == "gpus_per_pod_not_given"
    assert "4.00 GPUs per pod" in w["text"] and guards.NO_GPUS_PER_POD in w["text"]
    # Given and measured alike: no warning, as before.
    assert guards.check_gpus_per_pod(160.0, 40.0, 4) is None


@pytest.mark.parametrize("mode", ["tokens_only", "tokens_and_dollars"])
def test_hl002_without_gpus_per_pod_stays_in_effective_pods(fixture, mode):
    from detectors.headroom import guards
    from detectors.headroom.opportunities import prefill_kv_imbalance

    given = prefill_kv_imbalance.run(make_ctx(fixture, mode=mode))
    entry = prefill_kv_imbalance.run(make_ctx(
        fixture, mode=mode, overrides={"fleet.gpus_per_pod": None}))
    assert isinstance(given, Opportunity) and isinstance(entry, Opportunity)
    assert entry.unit == "effective_pods" and entry.recoverable == given.recoverable
    assert "gpu_seconds/day" in given.recoverable_secondary
    assert entry.recoverable_secondary == {} and entry.actionable_secondary == {}
    assert set(entry.tier_map) == {"effective_pods"}
    assert not any("gpus_per_pod" in step.expr for step in entry.arithmetic)
    assert guards.NO_GPUS_PER_POD in entry.caveats
    assert not any("None" in str(a.source) for a in entry.assumptions)

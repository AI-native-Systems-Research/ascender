"""detectors/core/facts.py: per-pool facts read from the workspace.

Missing is never zero: every missing file, pool or bad value is a
FactsError that names the file. Made-up names only, except the test copy of
today's facts in testdata (read, never written).
"""
from __future__ import annotations

import textwrap
from pathlib import Path

import pytest
import yaml

from detectors.core import facts, scope
from detectors.core.tests import helpers

TESTDATA = helpers.TESTDATA


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(textwrap.dedent(text), encoding="utf-8")
    return path


FITTED = """\
schema: fitted/1
pools:
  alpha:
    fitted_by: a test
    fitted_on: 2026-11-13
    rules:
      r-levels:
        state: on
        why: levels for alpha
        threshold_source: hand_picked
        threshold_note: >
          picked by hand
        levels: {warn_above: 5, crit_above: 7.5, expect_zero: true}
      r-off:
        state: 'off'
        why: the metric is missing
      r-blind: {state: blind, why: frozen at zero}
"""

BASELINES = """\
schema: baselines/1
pool: alpha
rules:
  r-levels: {baseline: 64, baseline_date: 2026-11-12}
  r-labels:
    baseline_by_label: {$EPP_ACTIVE: 100.0, other: 0.0}
"""


@pytest.fixture
def ws(tmp_path):
    _write(tmp_path / "cluster.yaml", yaml.safe_dump(helpers.MULTI))
    _write(tmp_path / "rules" / "fitted.yaml", FITTED)
    _write(tmp_path / "baselines" / "alpha" / "rule-pack.yaml", BASELINES)
    return tmp_path


def test_workspace_is_the_folder_of_cluster_yaml(ws):
    cluster = scope.load_cluster(ws / "cluster.yaml")
    assert facts.workspace_of(cluster) == ws.resolve()
    assert facts.workspace_of(ws / "cluster.yaml") == ws.resolve()


def test_a_cluster_built_in_memory_has_no_workspace():
    with pytest.raises(facts.FactsError, match="not loaded from a cluster.yaml"):
        facts.workspace_of(helpers.multi())


def test_fitting_reads_states_levels_and_notes_as_written(ws):
    fit = facts.load_fitting(ws, "alpha")
    assert (fit.pool_id, fit.fitted_by, fit.fitted_on) == ("alpha", "a test", "2026-11-13")
    r = fit.rule("r-levels")
    assert r.state == "on"                           # a bare YAML `on` is true: read as "on"
    assert r.levels == {"warn_above": 5, "crit_above": 7.5, "expect_zero": True}
    assert isinstance(r.levels["warn_above"], int)   # kept as written
    assert r.threshold_note == "picked by hand\n"    # a block's own line end is kept
    assert r.rule_fields() == {"warn_above": 5, "crit_above": 7.5, "expect_zero": True,
                               "threshold_source": "hand_picked",
                               "threshold_note": "picked by hand\n"}
    assert fit.rule("r-off").state == "off" and fit.rule("r-blind").state == "blind"
    assert fit.rule("nope") is None
    assert "not fitted for pool alpha" in fit.not_fitted_reason("nope")


def test_no_fitting_file_or_no_pool_entry_is_an_error_not_a_default(ws, tmp_path):
    with pytest.raises(facts.FactsError, match="pool 'beta' is not fitted"):
        facts.load_fitting(ws, "beta")
    empty = tmp_path / "empty"
    empty.mkdir()
    with pytest.raises(facts.FactsError, match="fitted.yaml is missing"):
        facts.load_fitting(empty, "alpha")


@pytest.mark.parametrize("body,needle", [
    ({"state": "maybe", "why": "x"}, "must be one of"),
    ({"state": "on"}, "why is required"),
    ({"state": "on", "why": "x", "levels": {"warn_abov": 1}}, "not an alert level"),
    ({"state": "on", "why": "x", "levels": {"warn_above": "5"}}, "must be a number"),
    ({"state": "on", "why": "x", "levels": {"warn_above": True}}, "must be a number"),
    ({"state": "on", "why": "x", "levels": {"warn_above": float("nan")}}, "finite"),
    ({"state": "on", "why": "x", "levels": {"expect_zero": 1}}, "true or false"),
    ({"state": "on", "why": "x", "colour": "red"}, "unknown key"),
])
def test_a_bad_rule_fitting_is_refused(body, needle):
    doc = {"schema": "fitted/1", "pools": {"p": {"rules": {"r": body}}}}
    with pytest.raises(facts.FactsError, match=needle):
        facts.fitting_from_dict(doc, "p")


@pytest.mark.parametrize("body,given", [
    ({"state": "on", "why": "x", "levels": {"warn_above": 1}}, True),
    ({"state": "on", "why": "x", "levels": {}}, True),        # none, on purpose
    ({"state": "on", "why": "x"}, False),                     # missing
    ({"state": "on", "why": "x", "levels": None}, False),     # `levels:` left empty
])
def test_a_fitting_tells_no_levels_on_purpose_from_missing_levels(body, given):
    doc = {"schema": "fitted/1", "pools": {"p": {"rules": {"r": body}}}}
    fitting = facts.fitting_from_dict(doc, "p")
    assert fitting.rule("r").levels_given is given
    assert ("levels_given" in str(fitting.as_dict())) is (not given)   # in the fingerprint


def test_a_fitting_needs_its_schema():
    with pytest.raises(facts.FactsError, match="schema"):
        facts.fitting_from_dict({"pools": {}}, "p")


def test_baselines_are_per_pool_and_a_missing_one_is_none_never_zero(ws):
    b = facts.load_baselines(ws, "alpha")
    assert b.rule("r-levels").rule_fields() == {"baseline": 64, "baseline_date": "2026-11-12"}
    assert b.rule("r-labels").baseline_by_label == {"$EPP_ACTIVE": 100.0, "other": 0.0}
    assert b.rule("r-labels").baseline is None
    assert b.rule("r-none") is None


def test_a_missing_baselines_file_is_an_error_and_says_how_to_write_an_empty_one(ws):
    with pytest.raises(facts.FactsError, match=r"rules: \{\}"):
        facts.load_baselines(ws, "beta")
    _write(ws / "baselines" / "beta" / "rule-pack.yaml", "schema: baselines/1\npool: beta\n"
                                                         "rules: {}\n")
    assert facts.load_baselines(ws, "beta").rules == {}


def test_a_baseline_says_how_many_days_or_hours_it_came_from():
    doc = {"schema": "baselines/1", "pool": "p", "rules": {
        "old": {"baseline": 1.0},
        "days": {"baseline": 2.0, "baseline_days": 3},
        "week": {"baseline": 2.0, "baseline_days": 7},
        "hours": {"baseline": 4.0, "baseline_days": 1, "baseline_hours": 5.5}}}
    b = facts.baselines_from_dict(doc, "p")
    assert not b.rule("old").early and b.rule("old").baseline_days is None
    assert b.rule("days").early and b.rule("days").early_words() == "from 3 day(s)"
    assert not b.rule("week").early
    assert b.rule("hours").early_words() == "from 5.5 hours of one day"
    assert b.rule("hours").rule_fields() == {"baseline": 4.0, "baseline_days": 1,
                                             "baseline_hours": 5.5}


@pytest.mark.parametrize("key,value", [("baseline_days", 0), ("baseline_days", 2.5),
                                       ("baseline_days", True), ("baseline_hours", 0),
                                       ("baseline_hours", 25), ("baseline_hours", "3")])
def test_a_wrong_days_or_hours_value_is_refused(key, value):
    doc = {"schema": "baselines/1", "pool": "p", "rules": {"r": {"baseline": 1, key: value}}}
    with pytest.raises(facts.FactsError, match=key):
        facts.baselines_from_dict(doc, "p")


def test_a_fitting_or_baselines_file_that_is_not_utf8_is_refused_by_name(ws):
    """A byte that is not UTF-8 is a FactsError that names the file, so a
    pool is onboarding with that reason, never a crash (UnicodeDecodeError)."""
    (ws / "rules" / "fitted.yaml").write_bytes(b"schema: fitted/1\n# caf\xe9\n")
    with pytest.raises(facts.FactsError, match=r"fitted\.yaml is not UTF-8 text"):
        facts.load_fitting(ws, "alpha")
    (ws / "baselines" / "alpha" / "rule-pack.yaml").write_bytes(b"pool: alpha\n# \xff\n")
    with pytest.raises(facts.FactsError, match=r"rule-pack\.yaml is not UTF-8 text"):
        facts.load_baselines(ws, "alpha")


def test_a_baselines_file_for_another_pool_is_refused(ws):
    _write(ws / "baselines" / "beta" / "rule-pack.yaml", BASELINES)    # says pool: alpha
    with pytest.raises(facts.FactsError, match="is for pool 'alpha', not 'beta'"):
        facts.load_baselines(ws, "beta")


def test_cost_model_path_is_per_pool_and_never_borrowed(ws):
    with pytest.raises(facts.FactsError, match="alpha.*no cost model"):
        facts.cost_model_path(ws, "alpha")
    _write(ws / "cost-models" / "alpha.yaml", "schema_version: 1\n")
    assert facts.cost_model_path(ws, "alpha") == ws / "cost-models" / "alpha.yaml"
    with pytest.raises(facts.FactsError):
        facts.cost_model_path(ws, "beta")


def test_pool_model_and_expected_pods_come_from_cluster_yaml():
    doc = {"cluster_id": "x", "pools": [
        {"id": "a", "namespace": "n", "model": "org/model-a",
         "expected_pods": {"prefill": 2, "decode": 3}},
        {"id": "b", "namespace": "n2"}]}
    c = scope.cluster_from_dict(doc)
    assert facts.pool_model(c, "a") == "org/model-a"
    assert facts.pool_model(c, "b") is None               # never another pool's
    assert facts.expected_pods(c, "a") == {"prefill": 2, "decode": 3}
    assert list(facts.expected_pods(c, "a")) == ["prefill", "decode"]
    assert facts.expected_pods(c, "b") is None            # not declared, not zero


@pytest.mark.parametrize("pods", [{}, [], {"prefill": -1}, {"prefill": 1.5},
                                  {"prefill": True}, {"prefill": "2"}])
def test_bad_expected_pods_are_refused(pods):
    doc = {"cluster_id": "x", "pools": [{"id": "a", "namespace": "n", "expected_pods": pods}]}
    with pytest.raises(scope.ClusterConfigError, match="expected_pods"):
        scope.cluster_from_dict(doc)


def test_copy_facts_keeps_the_layout(ws, tmp_path):
    _write(ws / "cost-models" / "alpha.yaml", "schema_version: 1\n")
    dst = tmp_path / "copy"
    copied = facts.copy_facts(ws, dst)
    assert sorted(p.relative_to(dst).as_posix() for p in copied) == [
        "baselines/alpha/rule-pack.yaml", "cost-models/alpha.yaml", "rules/fitted.yaml"]
    assert (dst / "rules" / "fitted.yaml").read_bytes() == (ws / "rules" / "fitted.yaml").read_bytes()
    assert [p.name for p in facts.fact_files(ws, ["beta"])] == ["fitted.yaml"]


def test_the_test_copy_of_todays_facts_loads():
    """testdata holds today's real facts beside cluster-test.yaml, so the
    tools' tests run on the same values as the workspace."""
    cluster = helpers.shared()
    pool = cluster.pool_ids()[0]
    ws = facts.workspace_of(cluster)
    assert ws == TESTDATA.resolve()
    fit = facts.load_fitting(ws, pool)
    assert len(fit.rules) == 39 and {r.state for r in fit.rules.values()} == {"on"}
    assert facts.load_baselines(ws, pool).rules
    assert facts.cost_model_path(ws, pool).is_file()
    assert facts.pool_model(cluster, pool) and facts.expected_pods(cluster, pool)


def test_made_up_pools_get_their_own_fitting_not_one_shared_mapping(tmp_path):
    """write_test_facts gives each pool its own copy. One shared mapping is
    written as a YAML anchor; then a test that changes one pool's fitting
    changes every pool's, and hides a leak between pools."""
    _write(tmp_path / "cluster.yaml", "pools:\n  - {id: alpha}\n  - {id: beta}\n")
    helpers.write_test_facts(tmp_path)
    text = (tmp_path / "rules" / "fitted.yaml").read_text(encoding="utf-8")
    assert "&id" not in text and "*id" not in text
    doc = yaml.safe_load(text)
    doc["pools"]["alpha"]["rules"]["epp-ready-endpoints"]["levels"] = {"warn_below": 0.4}
    assert doc["pools"]["beta"]["rules"]["epp-ready-endpoints"]["levels"] != {"warn_below": 0.4}


def test_rewriting_a_file_keeps_its_mode(tmp_path):
    """The temp-then-rename write must not turn a 0644 cluster.yaml into
    0600 (mkstemp's mode). A new file stays private (0600)."""
    import os
    import stat

    from detectors.core import files
    path = _write(tmp_path / "cluster.yaml", "pools: []\n")
    os.chmod(path, 0o644)
    files.atomic_write_text(path, "pools: [] # rewritten\n")
    assert stat.S_IMODE(path.stat().st_mode) == 0o644
    assert path.read_text() == "pools: [] # rewritten\n"
    fresh = files.atomic_write_text(tmp_path / "new.yaml", "x: 1\n")
    assert stat.S_IMODE(fresh.stat().st_mode) == 0o600


# --- finding the workspace without naming a cluster ---------------------------

def test_the_workspace_comes_from_the_environment_first(tmp_path):
    (tmp_path / "home" / "one").mkdir(parents=True)
    (tmp_path / "home" / "one" / "cluster.yaml").write_text("pools: []\n")
    env = {facts.WORKSPACE_ENV: str(tmp_path / "elsewhere")}
    assert facts.find_workspace(env, home=tmp_path / "home") == tmp_path / "elsewhere"


def _workspace(path: Path) -> Path:
    path.mkdir(parents=True)
    (path / "cluster.yaml").write_text("pools: []\n")
    return path


def test_else_the_current_folder_when_it_is_a_workspace(tmp_path):
    # issue #150: the current folder wins over the one folder under home
    _workspace(tmp_path / "home" / "other")
    here = _workspace(tmp_path / "here")
    assert facts.find_workspace({}, home=tmp_path / "home", cwd=here) == here
    assert facts.find_workspace({facts.WORKSPACE_ENV: "  "}, home=tmp_path / "home",
                                cwd=here) == here


def test_the_environment_outranks_the_current_folder(tmp_path):
    here = _workspace(tmp_path / "here")
    env = {facts.WORKSPACE_ENV: str(tmp_path / "named")}
    assert facts.find_workspace(env, home=tmp_path / "home", cwd=here) == tmp_path / "named"


def test_the_current_folder_uses_the_real_one_when_none_is_given(tmp_path, monkeypatch):
    here = _workspace(tmp_path / "here")
    monkeypatch.chdir(here)
    assert facts.workspace_here() == here
    assert facts.find_workspace({}, home=tmp_path / "home") == here
    monkeypatch.chdir(tmp_path)
    assert facts.workspace_here() is None


@pytest.mark.parametrize("count", [0, 1, 2])
def test_outside_a_workspace_it_never_picks_one_and_names_them(tmp_path, count):
    home = tmp_path / "home"
    made = [_workspace(home / f"ws{i}") for i in range(count)]
    (tmp_path / "not-a-workspace").mkdir()
    with pytest.raises(facts.FactsError) as err:
        facts.find_workspace({}, home=home, cwd=tmp_path / "not-a-workspace")
    text = str(err.value)
    assert "not-a-workspace" in text and "is not one" in text
    for ws in made:
        assert str(ws) in text
    for way in ("inside the workspace folder", "--workspace", "$ASCENDER_WORKSPACE"):
        assert way in text
    with pytest.raises(facts.FactsError):
        facts.find_workspace({}, home=tmp_path / "missing", cwd=tmp_path)


def test_read_only_tools_still_take_the_one_workspace_under_home(tmp_path):
    one = _workspace(tmp_path / "one")
    (tmp_path / "not-a-workspace").mkdir()
    assert facts.only_workspace_to_read({}, home=tmp_path) == one
    env = {facts.WORKSPACE_ENV: str(tmp_path / "named")}
    assert facts.only_workspace_to_read(env, home=tmp_path) == tmp_path / "named"


@pytest.mark.parametrize("count", [0, 2])
def test_read_only_tools_stop_on_none_or_several(tmp_path, count):
    for i in range(count):
        _workspace(tmp_path / f"ws{i}")
    with pytest.raises(facts.FactsError, match="ASCENDER_WORKSPACE"):
        facts.only_workspace_to_read({}, home=tmp_path)
    with pytest.raises(facts.FactsError):
        facts.only_workspace_to_read({}, home=tmp_path / "missing")


def test_no_default_names_a_cluster():
    # (the tests' own conftest moves WORKSPACES_HOME away; read the default)
    src = Path(facts.__file__).read_text(encoding="utf-8")
    assert 'WORKSPACES_HOME = Path("~", "ascender-workspaces")\n' in src

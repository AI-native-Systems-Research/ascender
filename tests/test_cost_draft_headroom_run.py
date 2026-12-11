"""A cost model from the draft, with no value given, runs headroom for real (issue #19).

`ascender rules cost-draft` drafts a new pool's cost model; `ascender
bootstrap cost` puts it in use, and the owner may leave every value empty.
Issue #10 made the dry run pass on such a file; a real run still stopped
on the values the draft left empty. Here the draft is put in use with no
value given, and headroom runs for real (not a dry run) on the test pool's
made-up day: in tokens_only (the draft's mode), and asked for
tokens_and_dollars with no price. HL-002 is built past its gates, and
HL-003 has data (its live path). Made-up data only.
"""
from __future__ import annotations

import json
import re
import shutil

import pytest

import phase8_fakes as f8
from ascender import unattended
from ascender.bootstrap import cost
from ascender.rules import costdraft
from detectors.core import facts
from detectors.core import safety as core_safety
from detectors.core.tests import helpers
from detectors.headroom.config import ENTRY_SETTINGS, TOOL_SETTINGS, CostModel

DAY = "2026-11-11"
AT = "2026-11-12T16:20:00Z"
OUTCOME = "llm_d_epp_request_outcome_total"
ENTRIES = {"HL-001-prefix-placement", "HL-002-prefill-kv-imbalance",
           "HL-003-request-waste", "HL-004-nixl-expiry"}


@pytest.fixture
def ws(tmp_path, monkeypatch):
    """The test pool's workspace (its fit and baselines), with no cost model
    yet and one stored day for the draft to read."""
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    shutil.copytree(helpers.TESTDATA, w)
    (w / "cluster-test.yaml").rename(w / "cluster.yaml")
    (w / "cost-models" / "maple.yaml").unlink()
    f8.write_cluster_replies(w / "snapshots" / DAY, DAY)
    return w


@pytest.fixture
def prometheus(tmp_path, monkeypatch):
    """The made-up day's Prometheus replies (the headroom tests' recorded
    fixture), with the outcome counter there so HL-003 takes its live path.
    Nothing leaves the machine."""
    from detectors.headroom import promql
    from detectors.headroom.state import Ledger
    from detectors.headroom.tests.conftest import PromFixture, _install_baseline

    for name in core_safety.find_inference_env() + core_safety.find_write_credentials():
        monkeypatch.delenv(name, raising=False)
    f = PromFixture()
    _install_baseline(f)
    f.set_pattern(re.escape(OUTCOME), 40.0)
    f.set_pattern(r"absent_over_time\(" + re.escape(OUTCOME) + r"\{", 0.0)
    f.set_pattern(r"count\(" + re.escape(OUTCOME) + r"\{", 4.0)
    monkeypatch.setattr(promql, "instant_query", f.query_fn)
    state = tmp_path / "headroom-state"
    state.mkdir()
    Ledger.initialize(state / "headroom_state.db").close()
    monkeypatch.setenv("HEADROOM_STATE", str(state))
    monkeypatch.setenv("PROM_URL", "https://prometheus.maple-serving.svc:9090")
    allow = promql.get_allowlist()
    promql.set_allowlist({"prometheus.maple-serving.svc:9090"})
    try:
        yield state
    finally:
        promql.set_scope(None)
        promql.set_allowlist(allow)


def _put_in_use(ws) -> CostModel:
    """The draft, put in use by `bootstrap cost` with no value given."""
    costdraft.draft(ws, "maple")
    p = cost.plan(ws, "maple")
    assert p["settings_wrong"] == {}
    res = cost.write(ws, "maple", digest=p["code"], who="Avery", quote=f"yes {p['code']}",
                     environ={})
    assert res["state"] == "written"
    return CostModel.load(facts.cost_model_path(ws, "maple"))


def test_the_draft_gives_headroom_settings_and_leaves_the_owner_values(ws):
    cm = _put_in_use(ws)
    # Headroom's own settings, at their standard values.
    assert {k: cm.setting(k) for k in TOOL_SETTINGS} == TOOL_SETTINGS
    assert {k: cm.const(k) for k in ENTRY_SETTINGS} == {
        k: v["standard"] for k, v in ENTRY_SETTINGS.items()}
    # The owner's facts, empty: nothing guessed.
    for key in ("cost.usd_per_gpu_hour", "throughput.prefill_tokens_per_gpu_second",
                "pinned_config.values.engine_ttl.value",
                "pinned_config.values.engine_ttl.verified_on"):
        assert cm.const(key) is None, key
    assert cm.default_mode == "tokens_only"
    # Each value still empty says what headroom leaves out while it is.
    left = cost.empty_values(cm.data)
    assert "cost.usd_per_gpu_hour" in left and "pinned_config.values.engine_ttl" in left
    assert not set(ENTRY_SETTINGS) & set(left)


@pytest.mark.parametrize("extra", [(), ("--mode", "tokens_and_dollars")])
def test_headroom_runs_for_real_on_it(ws, prometheus, capsys, extra):
    from detectors.headroom import headroom

    _put_in_use(ws)
    capsys.readouterr()
    out = prometheus.parent / "out"
    code = headroom.main(["--state", str(prometheus), "run", "--at", AT, "--out", str(out),
                          "--cluster", str(ws / "cluster.yaml"), "--pool", "maple", *extra])
    err = capsys.readouterr().err
    assert code == 0, err
    assert "Traceback" not in err and "refusing to divide" not in err
    [path] = out.rglob("opportunities.json")
    doc = json.loads(path.read_text())
    assert doc["run"]["mode"] == "tokens_only"
    # Every entry is built, none skipped, none suppressed.
    assert {e["entry_id"] for e in doc["entries"]} == ENTRIES
    assert not doc["skipped"] and not doc["suppressed"]
    # Only what needs no owner value: no GPU-second and no dollar figure.
    for e in doc["entries"]:
        assert set(e["recoverable"]) <= {"tokens/day", "requests/day", "effective_pods"}
    codes = {w["code"] for w in doc["warnings"]}
    assert "pinned_constant_not_given" in codes
    assert ("price_not_given" in codes) == bool(extra)
    # The pinned values were not given: listed, not recorded.
    assert not any(p["given"] for p in doc["provenance"]["pinned_constants"])

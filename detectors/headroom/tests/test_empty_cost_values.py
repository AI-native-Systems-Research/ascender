"""A cost model that leaves the owner's values empty (issue #19).

`ascender rules cost-draft` leaves each fact only the owner knows empty:
the GPU-hour price, the prefill throughput, the pinned config values (and
the dates they were checked). The owner may leave any of them empty, so a
real headroom run never stops on one. It leaves out only what needs the
value, and says so:

- no price: a tokens_and_dollars run runs as tokens_only, with a warning;
- no prefill throughput: HL-001, HL-003 and HL-004 keep their token and
  request figures and show no GPU-second or dollar figure;
- a pinned value not given, or given with no date: listed, warned about,
  never stale, never recorded.

The per-entry model settings (config.ENTRY_SETTINGS) are headroom's own,
and the draft gives their standard values. One left empty or out of range
skips only the entry that needs it (an empty HL-002 gate: suppressed).
Made-up data only.
"""
from __future__ import annotations

import re
import shutil
import sqlite3
from datetime import datetime, timezone

import pytest
import yaml

from detectors.core.tests import helpers
from detectors.headroom.errors import ValueNotGiven
from detectors.headroom.opportunities.base import Opportunity
from detectors.headroom.tests.conftest import fresh_out, make_ctx, output_doc

AT = "2026-11-12T16:20:00Z"
RATE = "throughput.prefill_tokens_per_gpu_second"
PRICE = "cost.usd_per_gpu_hour"
OUTCOME = "llm_d_epp_request_outcome_total"
TOKEN_ENTRIES = ("HL-001-prefix-placement", "HL-003-request-waste", "HL-004-nixl-expiry")
#: Every value the cost draft leaves for the owner, that headroom reads.
OWNER_VALUES = (PRICE, RATE, "throughput.decode_tokens_per_gpu_second",
                "fleet.gpus_per_pod")
PINNED = ("engine_ttl", "enable_mfu_metrics", "kv_cache_metrics_sample",
          "latency_predictor_enabled")


def _outcome_present(f) -> None:
    """HL-003 takes its live path: the outcome counter is scraped and moving."""
    f.set_pattern(re.escape(OUTCOME), 40.0)
    f.set_pattern(r"absent_over_time\(" + re.escape(OUTCOME) + r"\{", 0.0)
    f.set_pattern(r"count\(" + re.escape(OUTCOME) + r"\{", 4.0)


def _models():
    from detectors.headroom.opportunities import (
        nixl_expiry, prefill_kv_imbalance, prefix_placement, request_waste,
    )
    return {"HL-001-prefix-placement": prefix_placement,
            "HL-002-prefill-kv-imbalance": prefill_kv_imbalance,
            "HL-003-request-waste": request_waste,
            "HL-004-nixl-expiry": nixl_expiry}


# ── the prefill throughput, left empty ───────────────────────────────────

@pytest.mark.parametrize("mode", ["tokens_only", "tokens_and_dollars"])
@pytest.mark.parametrize("entry_id", TOKEN_ENTRIES)
@pytest.mark.parametrize("rate", [None, 0, -5, "fast", True])
def test_no_usable_throughput_keeps_the_token_figures(fixture, mode, entry_id, rate):
    _outcome_present(fixture)
    model = _models()[entry_id]
    given = model.run(make_ctx(fixture, mode=mode))
    entry = model.run(make_ctx(fixture, mode=mode, overrides={RATE: rate}))
    assert isinstance(given, Opportunity) and isinstance(entry, Opportunity)
    # The headline and the token figures are the same as with a throughput.
    assert (entry.unit, entry.recoverable) == (given.unit, given.recoverable)
    assert entry.recoverable_in("tokens/day") == given.recoverable_in("tokens/day")
    # No GPU-second or dollar figure, in any form.
    assert "gpu_seconds/day" in given.recoverable_secondary
    assert not {"gpu_seconds/day", "usd/day"} & set(entry.recoverable_secondary)
    assert not {"gpu_seconds/day", "usd/day"} & set(entry.tier_map)
    assert not entry.actionable_secondary
    assert not any("prefill_tokens_per_gpu_second" in s.expr or "usd" in s.expr
                   for s in entry.arithmetic)
    assert not any(a.key == "prefill_tokens_per_gpu_second" and a.value is None
                   for a in entry.assumptions)
    assert entry.context_metrics.get("gpu_hours_per_day") is None
    # And it says why.
    says = [c for c in entry.caveats if "throughput.prefill_tokens_per_gpu_second" in c]
    assert len(says) == 1 and "no GPU-second or dollar figure" in says[0]
    assert ("empty" in says[0]) == (rate is None)


def test_the_throughput_given_changes_nothing(fixture):
    """With every value given, no entry carries the new caveat."""
    _outcome_present(fixture)
    for model in _models().values():
        entry = model.run(make_ctx(fixture))
        assert not any("prefill_tokens_per_gpu_second" in c for c in entry.caveats)


# ── a per-entry model setting, empty or out of range ─────────────────────

@pytest.mark.parametrize("key, entry_id", [
    ("prefix_placement.filtered_inflation_haircut", "HL-001-prefix-placement"),
    ("request_waste.wasted_prefill_fraction", "HL-003-request-waste"),
    ("nixl_expiry.reprefills_per_expiry", "HL-004-nixl-expiry"),
])
@pytest.mark.parametrize("value, says", [
    (None, "empty"), ("half", "not a number"), (True, "not a number"),
    (float("nan"), "not a number"), (-0.5, "not a number"),
])
def test_an_entry_setting_not_given_skips_its_entry(fixture, key, entry_id, value, says):
    from detectors.headroom.config import ENTRY_SETTINGS

    _outcome_present(fixture)
    with pytest.raises(ValueNotGiven) as exc:
        _models()[entry_id].run(make_ctx(fixture, overrides={key: value}))
    assert exc.value.key == key
    assert key in exc.value.reason and says in exc.value.reason
    assert f"headroom's standard: {ENTRY_SETTINGS[key]['standard']:g}" in exc.value.reason
    assert "Nothing is filled in" in exc.value.reason


def test_an_entry_setting_is_checked_against_its_range():
    from detectors.headroom.config import ENTRY_SETTINGS, entry_setting_problem

    haircut = "prefix_placement.filtered_inflation_haircut"
    assert entry_setting_problem(haircut, 0) is None
    assert entry_setting_problem(haircut, 1.0) is None
    assert entry_setting_problem(haircut, 1.5) == "1.5, not a number from 0 to 1"
    reprefills = "nixl_expiry.reprefills_per_expiry"
    assert entry_setting_problem(reprefills, 2) is None
    assert entry_setting_problem(reprefills, 0) == "0, not a number above 0"
    # The test pool's cost model gives a usable value for each.
    from detectors.headroom.config import CostModel
    cost = CostModel.load(helpers.TESTDATA / "cost-models" / "maple.yaml")
    assert all(entry_setting_problem(k, cost.const(k)) is None for k in ENTRY_SETTINGS)


def test_an_empty_hl002_gate_is_unknown_and_a_bad_one_skips_it(fixture):
    from detectors.headroom.opportunities import prefill_kv_imbalance as hl2

    gate = "prefill_kv_imbalance.pool_saturation_gate_max"
    entry = hl2.run(make_ctx(fixture, overrides={gate: None}))
    assert entry.status == "suppressed" and "saturation unknown" in entry.suppressed_reason
    with pytest.raises(ValueNotGiven, match="not a number"):
        hl2.run(make_ctx(fixture, overrides={gate: "high"}))


# ── a pinned value not given ─────────────────────────────────────────────

def test_hl004_says_when_engine_ttl_is_not_given(fixture):
    from detectors.headroom.opportunities import nixl_expiry

    given = nixl_expiry.run(make_ctx(fixture))
    entry = nixl_expiry.run(make_ctx(
        fixture, overrides={"pinned_config.values.engine_ttl.value": None}))
    assert entry.recoverable == given.recoverable
    assert any("engine_ttl is not given" in c for c in entry.caveats)
    assert not any("engine_ttl is None" in c for c in entry.caveats)
    assert "engine_ttl" not in {a.key for a in entry.assumptions}
    assert "engine_ttl" in {a.key for a in given.assumptions}


def _cost_doc() -> dict:
    return yaml.safe_load((helpers.TESTDATA / "cost-models" / "maple.yaml").read_text())


def test_a_pinned_value_not_given_is_listed_never_stale_never_recorded(db):
    from detectors.headroom.config import CostModel
    from detectors.headroom.tests.conftest import _rec

    doc = _cost_doc()
    doc["pinned_config"]["values"]["engine_ttl"] = {"value": None, "verified_on": None,
                                                    "OWNER": "give it"}
    doc["pinned_config"]["values"]["enable_mfu_metrics"]["verified_on"] = None
    doc["pinned_config"]["values"]["kv_cache_metrics_sample"]["verified_on"] = "2000-01-01"
    doc["pinned_config"]["values"]["latency_predictor_enabled"]["verified_on"] = "TODO"
    # A fixed day, so the test never depends on today's date.
    as_of = datetime(2026, 11, 12, tzinfo=timezone.utc)
    pinned = {p["key"]: p for p in CostModel(doc).pinned_constants(as_of)}
    assert (pinned["engine_ttl"]["given"], pinned["engine_ttl"]["dated"]) == (False, False)
    assert (pinned["enable_mfu_metrics"]["given"],
            pinned["enable_mfu_metrics"]["dated"]) == (True, False)
    # A date that is not one (a placeholder, a typo) is no date.
    assert (pinned["latency_predictor_enabled"]["given"],
            pinned["latency_predictor_enabled"]["dated"]) == (True, False)
    for key in ("engine_ttl", "enable_mfu_metrics", "latency_predictor_enabled"):
        assert pinned[key]["age_days"] == -1 and not pinned[key]["is_stale"]
    assert pinned["kv_cache_metrics_sample"]["is_stale"]          # given and dated, old
    run_id = db.start_run(_rec("W24-20261112"))
    stale = db.record_pinned_constants(run_id, list(pinned.values()))
    rows = {r["key"] for r in db.conn.execute(
        "SELECT key FROM pinned_constant_check WHERE run_id = ?", (run_id,))}
    assert rows == {"kv_cache_metrics_sample"}
    assert [p["key"] for p in stale] == ["kv_cache_metrics_sample"]


def test_pinned_values_missing_altogether_are_none_to_check():
    from detectors.headroom.config import CostModel

    doc = _cost_doc()
    doc["pinned_config"]["values"] = None
    assert CostModel(doc).pinned_constants() == []


# ── the price ────────────────────────────────────────────────────────────

@pytest.mark.parametrize("price, rate, mode, code", [
    (None, 1000, "tokens_and_dollars", "price_not_given"),
    ("two dollars", 1000, "tokens_and_dollars", "price_not_given"),
    (-1, 1000, "tokens_and_dollars", "price_not_given"),
    (True, 1000, "tokens_and_dollars", "price_not_given"),
    (2.5, None, "tokens_and_dollars", "throughput_not_given"),
    (2.5, 0, "tokens_and_dollars", "throughput_not_given"),
    (None, None, "tokens_and_dollars", "price_not_given"),
    (0, 1000, "tokens_and_dollars", None), (2.5, 1000, "tokens_and_dollars", None),
    (None, None, "tokens_only", None),
])
def test_dollars_only_with_a_price_and_a_throughput(price, rate, mode, code):
    """Every token entry's dollars run through the throughput, so without
    it no dollar total or ranking could be honest."""
    from detectors.headroom.config import CostModel
    from detectors.headroom.headroom import mode_for_price

    doc = _cost_doc()
    doc["cost"]["usd_per_gpu_hour"] = price
    doc["throughput"]["prefill_tokens_per_gpu_second"] = rate
    got, warning = mode_for_price(mode, CostModel(doc))
    assert got == ("tokens_only" if code else mode)
    assert (warning or {}).get("code") == code
    if code:
        assert (PRICE in warning["text"]) == (code == "price_not_given")
        assert (RATE in warning["text"]) == (rate is None or rate == 0)


def test_an_empty_default_mode_is_tokens_only():
    from detectors.headroom.config import CostModel

    doc = _cost_doc()
    doc["output"]["default_mode"] = None
    assert CostModel(doc).default_mode == "tokens_only"


@pytest.mark.parametrize("value", ["4", 0, -1, True, float("nan")])
def test_an_unusable_gpus_per_pod_is_read_as_not_given(fixture, value):
    from detectors.headroom import guards
    from detectors.headroom.opportunities import prefill_kv_imbalance

    entry = prefill_kv_imbalance.run(make_ctx(
        fixture, overrides={"fleet.gpus_per_pod": value}))
    assert entry.recoverable_secondary == {} and guards.NO_GPUS_PER_POD in entry.caveats
    assert guards.usable_gpus_per_pod(value) is None and guards.usable_gpus_per_pod(4) == 4


# ── what each empty value costs, in words ────────────────────────────────

def test_each_empty_value_says_what_it_costs():
    from detectors.headroom.config import ENTRY_SETTINGS, TOOL_SETTINGS, empty_value_effect

    assert "tokens only" in empty_value_effect(PRICE)
    assert "tokens only" in empty_value_effect(RATE)
    assert empty_value_effect("throughput.decode_tokens_per_gpu_second").startswith("nothing")
    assert "HL-002" in empty_value_effect("fleet.gpus_per_pod")
    assert "HL-004" in empty_value_effect("pinned_config.values.engine_ttl")
    assert "stale" in empty_value_effect("pinned_config.values.enable_mfu_metrics")
    assert "age" in empty_value_effect("pinned_config.values.engine_ttl.verified_on")
    assert empty_value_effect("output.default_mode") == "headroom runs as tokens_only"
    for key in TOOL_SETTINGS:
        assert "cannot run" in empty_value_effect(key)
    for key, spec in ENTRY_SETTINGS.items():
        words = empty_value_effect(key)
        assert spec["entry"][:6] in words and ("suppressed" if spec.get("gate")
                                              else "skipped") in words
    for key in ("fleet.servers", "traffic.requests_per_second", "fleet.gpu_model"):
        assert empty_value_effect(key) == "nothing: headroom does not read it"


# ── real runs, not dry runs ──────────────────────────────────────────────

def _workspace(tmp_path, change) -> object:
    """The test workspace (its fit, baselines and cost model), with
    `change(doc)` applied to the cost model."""
    ws = tmp_path / "ws"
    shutil.copytree(helpers.TESTDATA, ws)
    path = ws / "cost-models" / "maple.yaml"
    doc = yaml.safe_load(path.read_text())
    doc.pop("cluster", None)
    change(doc)
    path.write_text(yaml.safe_dump(doc, sort_keys=False))
    return ws / "cluster-test.yaml"


def _owner_values_empty(doc: dict) -> None:
    """Every value the cost draft leaves for the owner, empty, as a cost
    model written from the draft with no value given has them."""
    for key in OWNER_VALUES:
        section, leaf = key.split(".")
        doc[section][leaf] = None
    for name in PINNED:
        doc["pinned_config"]["values"][name] = {
            "value": None, "verified_on": None, "OWNER": "give the value and the date"}
    doc["output"]["default_mode"] = "tokens_only"


@pytest.fixture
def wired(fixture, state_dir, monkeypatch):
    from detectors.headroom import promql

    _outcome_present(fixture)
    monkeypatch.setattr(promql, "instant_query", fixture.query_fn)
    promql.set_allowlist({"prometheus.maple-serving.svc:9090"})
    return fixture, state_dir


def _run(state_dir, cluster, *extra) -> tuple[int, dict]:
    from detectors.headroom import headroom

    out = fresh_out(state_dir)
    code = headroom.main(["--state", str(state_dir), "run", "--at", AT, "--out", str(out),
                          "--cluster", str(cluster), "--pool", "maple", *extra])
    return code, (output_doc(out) if code == 0 else {})


def _pinned_rows(state_dir) -> int:
    conn = sqlite3.connect(str(state_dir / "headroom_state.db"))
    try:
        return conn.execute("SELECT COUNT(*) FROM pinned_constant_check").fetchone()[0]
    finally:
        conn.close()


@pytest.mark.parametrize("extra", [(), ("--mode", "tokens_and_dollars")])
def test_a_real_run_with_every_owner_value_empty(wired, tmp_path, capsys, extra):
    """The four stops in issue #19, and the price, on one cost model: none
    stops the run. HL-003 has data (its live path) and HL-002 is built."""
    _fixture, state_dir = wired
    code, doc = _run(state_dir, _workspace(tmp_path, _owner_values_empty), *extra)
    err = capsys.readouterr().err
    assert code == 0, err
    assert "Error" not in err and "refusing to divide" not in err
    assert doc["run"]["mode"] == "tokens_only"
    built = {e["entry_id"]: e for e in doc["entries"]}
    # Every entry is built: HL-002 past its gates, HL-003 on its live path.
    assert set(built) == set(TOKEN_ENTRIES) | {"HL-002-prefill-kv-imbalance"}
    assert set(built["HL-003-request-waste"]["recoverable"]) == {"requests/day"}
    assert not doc["suppressed"] and not doc["skipped"]
    for entry in doc["entries"]:
        assert set(entry["recoverable"]) <= {"tokens/day", "requests/day", "effective_pods"}
    codes = {w["code"] for w in doc["warnings"]}
    assert "pinned_constant_not_given" in codes
    assert ("price_not_given" in codes) == bool(extra)
    pinned = {p["key"]: p for p in doc["provenance"]["pinned_constants"]}
    assert set(pinned) == set(PINNED) and not any(p["given"] for p in pinned.values())
    assert _pinned_rows(state_dir) == 0


def test_a_real_run_with_the_entry_settings_empty_skips_those_entries(wired, tmp_path,
                                                                      capsys):
    """An older draft, or a hand edit: each entry whose own setting is empty
    is skipped with its reason; the run and the other entries go on."""
    from detectors.headroom.config import ENTRY_SETTINGS

    def change(doc):
        _owner_values_empty(doc)
        for key in ENTRY_SETTINGS:
            section, leaf = key.split(".")
            doc[section][leaf] = None

    _fixture, state_dir = wired
    code, doc = _run(state_dir, _workspace(tmp_path, change))
    err = capsys.readouterr().err
    assert code == 0, err
    skipped = {s["entry_id"]: s for s in doc["skipped"]}
    assert set(skipped) == set(TOKEN_ENTRIES)
    for s in skipped.values():
        assert s["kind"] == "value_not_given" and "empty" in s["reason"]
    assert [e["entry_id"] for e in doc["suppressed"]] == ["HL-002-prefill-kv-imbalance"]
    warned = [w for w in doc["warnings"] if w["code"] == "entry_skipped"]
    assert len(warned) == 3 and {w["level"] for w in warned} == {"warn"}


def test_a_real_run_with_every_value_given_is_unchanged(wired, tmp_path, capsys):
    """The test pool's own cost model: no new warning, and the pinned values
    are recorded as before."""
    _fixture, state_dir = wired
    code, doc = _run(state_dir, _workspace(tmp_path, lambda doc: None))
    assert code == 0, capsys.readouterr().err
    codes = {w["code"] for w in doc["warnings"]}
    assert not {"price_not_given", "pinned_constant_not_given"} & codes
    assert not doc["skipped"]
    assert any("usd/day" in e["recoverable"] for e in doc["entries"])
    assert _pinned_rows(state_dir) == len(PINNED)


def test_a_real_run_with_the_price_but_no_throughput(wired, tmp_path, capsys):
    """The owner gave the price and asked for dollars, but left the
    throughput empty and gave the pinned values with no date. Dollar
    figures need both, so the run is tokens_only and says why: no $0
    total, no ranking on missing figures."""
    def change(doc):
        _owner_values_empty(doc)
        doc["cost"]["usd_per_gpu_hour"] = 2.5
        doc["output"]["default_mode"] = "tokens_and_dollars"
        for name in PINNED:
            doc["pinned_config"]["values"][name]["value"] = 1

    _fixture, state_dir = wired
    code, doc = _run(state_dir, _workspace(tmp_path, change))
    assert code == 0, capsys.readouterr().err
    assert doc["run"]["mode"] == "tokens_only"
    warned = {w["code"]: w["text"] for w in doc["warnings"]}
    assert RATE in warned["throughput_not_given"] and "price_not_given" not in warned
    assert "no usable verified_on date" in warned["pinned_constant_not_given"]
    assert "Not given" not in warned["pinned_constant_not_given"]
    for entry in doc["entries"]:
        assert "usd/day" not in entry["recoverable"]
    assert doc["totals"]["sum_usd_per_day_actionable"] is None
    assert _pinned_rows(state_dir) == 0


def test_a_real_dollars_run_with_no_gpus_per_pod_says_hl002_has_no_dollars(
        wired, tmp_path, capsys):
    """Price and throughput given, GPUs per pod not: HL-002 has no dollar
    figure, so it ranks last and is not in the total. The run says so."""
    _fixture, state_dir = wired
    code, doc = _run(state_dir, _workspace(
        tmp_path, lambda doc: doc["fleet"].update(gpus_per_pod=None)),
        "--mode", "tokens_and_dollars")
    assert code == 0, capsys.readouterr().err
    warned = {w["code"]: w["text"] for w in doc["warnings"]}
    assert "HL-002-prefill-kv-imbalance" in warned["dollars_missing"]
    assert doc["totals"]["sum_usd_per_day_actionable"] is not None
    assert "1 open entry has no dollar figure" in doc["totals"]["sum_usd_per_day_note"]


def test_no_entry_with_dollars_is_no_total_not_zero(wired, tmp_path, capsys):
    """Every entry skipped or suppressed in a dollars run: no total."""
    from detectors.headroom.config import ENTRY_SETTINGS

    def change(doc):
        for key in ENTRY_SETTINGS:
            section, leaf = key.split(".")
            doc[section][leaf] = None

    _fixture, state_dir = wired
    code, doc = _run(state_dir, _workspace(tmp_path, change), "--mode", "tokens_and_dollars")
    assert code == 0, capsys.readouterr().err
    assert doc["run"]["mode"] == "tokens_and_dollars" and not doc["entries"]
    assert doc["totals"]["sum_usd_per_day_actionable"] is None
    assert "not $0" in doc["totals"]["sum_usd_per_day_note"]


@pytest.mark.parametrize("text", ["20260919", "2026-W49-1", "2026-1-5", "2026-02-30"])
def test_only_a_yyyy_mm_dd_date_is_a_date(text):
    from detectors.headroom.config import verified_date

    assert verified_date(text) is None
    assert str(verified_date("2026-09-19")) == "2026-09-19"


# ── review of PR #25 ─────────────────────────────────────────────────────

def test_hl004_calls_the_ttl_infinite_only_when_it_is(fixture):
    """The words that say the TTL is infinite (the action, the first
    caveat, the dark entry's reason) follow the pinned value: infinite only
    at -1, not known when it is not given, pinned at its value otherwise."""
    from detectors.headroom.opportunities import nixl_expiry

    def entry(ttl):
        return nixl_expiry.run(make_ctx(
            fixture, overrides={"pinned_config.values.engine_ttl.value": ttl}))

    infinite, unknown, finite = entry(-1), entry(None), entry(30)
    assert "It is already infinite" in infinite.recommended_action
    assert "with an infinite engine_ttl" in infinite.caveats[0]
    for e in (unknown, finite):
        assert "already infinite" not in e.recommended_action
        assert "with an infinite engine_ttl" not in e.caveats[0]
    assert "not known" in unknown.recommended_action and "not given" in unknown.caveats[0]
    assert "pinned at 30" in finite.recommended_action and "pinned at 30" in finite.caveats[0]
    assert "infinite" in nixl_expiry.ttl_words(-1)["dark_why"]
    assert "infinite" not in nixl_expiry.ttl_words(30)["dark_why"]
    assert "not given" in nixl_expiry.ttl_words(None)["dark_why"]
    assert "-1, meaning infinite" not in nixl_expiry.ttl_words(None)["dark_why"]


def test_a_bare_pinned_value_is_given_to_hl004_and_to_the_pinned_list(fixture):
    """`engine_ttl: -1`, with no {value:, verified_on:} around it: given
    (and undated) in the pinned list, and given to HL-004 too."""
    from detectors.headroom.config import CostModel
    from detectors.headroom.opportunities import nixl_expiry

    doc = _cost_doc()
    doc["pinned_config"]["values"]["engine_ttl"] = -1
    [p] = [p for p in CostModel(doc).pinned_constants() if p["key"] == "engine_ttl"]
    assert (p["given"], p["dated"], p["value"]) == (True, False, -1)
    entry = nixl_expiry.run(make_ctx(
        fixture, overrides={"pinned_config.values.engine_ttl": -1}))
    assert "engine_ttl" in {a.key for a in entry.assumptions}
    assert "It is already infinite" in entry.recommended_action


def test_a_dated_value_not_given_is_never_stale_and_listed_as_not_given():
    """A date with no value: still not given. It has an age, but a value
    that is not there is never stale and never recorded."""
    from detectors.headroom.config import CostModel
    from detectors.headroom.headroom import pinned_not_given_warning

    doc = _cost_doc()
    doc["pinned_config"]["values"]["engine_ttl"] = {
        "value": None, "verified_on": "2000-01-01", "OWNER": "give it"}
    as_of = datetime(2026, 11, 12, tzinfo=timezone.utc)
    pinned = {p["key"]: p for p in CostModel(doc).pinned_constants(as_of)}
    ttl = pinned["engine_ttl"]
    assert (ttl["given"], ttl["dated"]) == (False, True)
    assert ttl["age_days"] > ttl["stale_after_days"] and not ttl["is_stale"]
    warning = pinned_not_given_warning(list(pinned.values()))
    assert "engine_ttl" in warning["text"]


def test_a_dark_hl003_with_its_setting_empty_stays_dark(fixture):
    """No outcome counter: HL-003 is dark, and an empty
    wasted_prefill_fraction does not turn that into a skip."""
    from detectors.headroom.opportunities import request_waste
    from detectors.headroom.opportunities.base import DarkEntry

    entry = request_waste.run(make_ctx(
        fixture, overrides={"request_waste.wasted_prefill_fraction": None}))
    assert isinstance(entry, DarkEntry)


@pytest.mark.parametrize("key, entry_id", [
    ("prefix_placement.filtered_inflation_haircut", "HL-001-prefix-placement"),
    ("request_waste.wasted_prefill_fraction", "HL-003-request-waste"),
    ("nixl_expiry.reprefills_per_expiry", "HL-004-nixl-expiry"),
])
def test_an_entry_with_its_setting_empty_still_asks_its_questions(fixture, key, entry_id):
    """Each entry reads its setting after its questions, so a recorded day
    holds every reply the entry needs once the owner gives it."""
    _outcome_present(fixture)
    model = _models()[entry_id]
    given = make_ctx(fixture)
    model.run(given)
    empty = make_ctx(fixture, overrides={key: None})
    with pytest.raises(ValueNotGiven):
        model.run(empty)
    assert [q["name"] for q in empty.queries_run] == [q["name"] for q in given.queries_run]


def test_an_unquoted_date_that_is_not_a_day_loads_as_no_date(tmp_path):
    """`verified_on: 2026-02-30`, unquoted and typed by hand: the cost model
    still loads, and the value is undated, as a quoted one is."""
    from detectors.headroom.config import CostModel

    text = (helpers.TESTDATA / "cost-models" / "maple.yaml").read_text()
    doc = yaml.safe_load(text)
    doc["pinned_config"]["values"]["engine_ttl"]["verified_on"] = "DATE"
    path = tmp_path / "maple.yaml"
    path.write_text(yaml.safe_dump(doc, sort_keys=False).replace("'DATE'", "2026-02-30")
                    .replace("DATE", "2026-02-30"))
    with pytest.raises(ValueError):
        yaml.safe_load(path.read_text())
    pinned = {p["key"]: p for p in CostModel.load(path).pinned_constants()}
    assert (pinned["engine_ttl"]["given"], pinned["engine_ttl"]["dated"]) == (True, False)


def test_a_mode_in_the_cost_model_that_is_not_one_is_named_as_the_cost_models(
        wired, tmp_path, capsys):
    """The run stops, and says the mode came from the cost model, not from
    a --mode flag nobody passed."""
    def change(doc):
        doc["output"]["default_mode"] = "dollars"

    _fixture, state_dir = wired
    code, _doc = _run(state_dir, _workspace(tmp_path, change))
    captured = capsys.readouterr()
    assert code != 0
    said = captured.out + captured.err
    assert "output.default_mode in the pool's cost model" in said, said
    assert "--mode must" not in said


def test_the_report_says_there_is_no_dollar_total_not_nothing():
    """report.md, like the JSON: no total in a dollars run is said, so the
    missing line is never read as $0."""
    from detectors.headroom.report import _lines_totals

    totals = {"open_entries": 0, "dark_entries": 0, "suppressed_entries": 0,
              "entries_by_tier": {}, "sum_usd_per_day_actionable": None,
              "sum_usd_per_day_note": "No open entry has a dollar figure, so there is no "
                                      "total. This is not $0.",
              "sum_tokens_per_day": None, "fully_measured_entries": 0,
              "fully_measured_note": ""}
    lines = "\n".join(_lines_totals({"totals": totals, "run": {"mode": "tokens_and_dollars"}}))
    assert "Sum of ACTIONABLE $/day: none" in lines and "not $0" in lines
    lines = "\n".join(_lines_totals({"totals": totals, "run": {"mode": "tokens_only"}}))
    assert "ACTIONABLE" not in lines


# ── a section's tier, left empty or not a tier ───────────────────────────

@pytest.mark.parametrize("tier", [None, "", "Measured", "guess", 1, True])
def test_a_tier_that_is_not_one_is_read_as_speculative(tier):
    """An empty or misspelled `tier` (or `decode_tier`) is an unknown tier:
    speculative, the same as one left out, never a crash."""
    from detectors.headroom.config import CostModel

    cm = CostModel({"cost": {"tier": tier},
                    "throughput": {"tier": "modeled", "decode_tier": tier}})
    assert cm.tier_of(PRICE) == "speculative"
    assert cm.tier_of("throughput.decode_tokens_per_gpu_second") == "speculative"
    assert cm.tier_of(RATE) == "modeled"
    for good in ("measured", "modeled", "speculative"):
        assert CostModel({"cost": {"tier": good}}).tier_of(PRICE) == good


@pytest.mark.parametrize("tier", [None, "Measured"])
@pytest.mark.parametrize("section", ["cost", "throughput"])
def test_a_real_run_with_a_tier_that_is_not_one(wired, tmp_path, capsys, section, tier):
    """The price's or the throughput's section with an empty or misspelled
    tier: the run goes on, and every dollar figure is speculative."""
    def change(doc):
        doc[section]["tier"] = tier

    _fixture, state_dir = wired
    code, doc = _run(state_dir, _workspace(tmp_path, change), "--mode", "tokens_and_dollars")
    assert code == 0, capsys.readouterr().err
    dollars = [e["recoverable"]["usd/day"] for e in doc["entries"]
               if "usd/day" in e["recoverable"]]
    assert dollars and {d["tier"] for d in dollars} == {"speculative"}

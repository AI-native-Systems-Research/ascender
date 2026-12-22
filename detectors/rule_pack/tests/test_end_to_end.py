"""One full run of all 39 rules against the invented cluster fixture (cluster_fixture.py).

This is the test that would catch a change nobody meant to make. It pins the
whole verdicts.json against a golden file, so a reducer tweak or a threshold
edit shows up as a diff rather than as a number nobody re-read.

Regenerate the golden deliberately, never casually:

    REGENERATE_GOLDEN=1 python -m pytest tests/test_end_to_end.py -k golden

Read the diff before committing it. A golden file updated without reading the
diff is worse than no golden file, because it launders a regression into the
baseline.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest
from .conftest import CLUSTER_PATH, CONFIG_PATH, PACKAGE_ROOT, RULES_DIR, run_rules

GOLDEN = Path(__file__).parent / "verdicts.golden.json"

# Volatile fields: wall-clock times and machine paths. Everything else is a
# deterministic function of the rules and the fixture.
VOLATILE_RUN_KEYS = ("id", "started_at", "finished_at", "duration_s", "prom_url")


@pytest.fixture(scope="module")
def report(tmp_path_factory, fixtures_dir_module) -> dict:
    out = tmp_path_factory.mktemp("e2e") / "verdicts.json"
    code = run_rules.main(
        [
            "run",
            "--rules-dir",
            str(RULES_DIR),
            "--cluster",
            str(CLUSTER_PATH),
            "--config",
            str(CONFIG_PATH),
            "--fixtures",
            str(fixtures_dir_module),
            "--out",
            str(out),
            "--no-state",
            # The fixture cluster's day. Every run asks about one fixed moment
            # (Phase 1 step 10); without --at it is yesterday's, which moves.
            "--at",
            "2026-11-12T23:59:59Z",
        ]
    )
    doc = json.loads(out.read_text(encoding="utf-8"))
    doc["_exit_code"] = code
    return doc


@pytest.fixture(scope="module")
def fixtures_dir_module(tmp_path_factory) -> Path:
    from . import cluster_fixture
    from .conftest import write_fixture_dir

    return write_fixture_dir(
        tmp_path_factory.mktemp("fx") / "fixtures", cluster_fixture.responses()
    )


@pytest.fixture(autouse=True, scope="module")
def _clean_env_module():
    """Module-scoped equivalent of the clean_env fixture."""
    saved = {}
    for name in list(os.environ):
        if run_rules.find_inference_env_vars({name: "x"}):
            saved[name] = os.environ.pop(name)
    for name in run_rules.WRITE_CREDENTIAL_ENV_NAMES:
        if name in os.environ:
            saved[name] = os.environ.pop(name)
    saved_token = os.environ.get("PROM_TOKEN")
    os.environ["PROM_TOKEN"] = "test-token-not-a-real-credential"
    yield
    os.environ.update(saved)
    if saved_token is None:
        os.environ.pop("PROM_TOKEN", None)
    else:
        os.environ["PROM_TOKEN"] = saved_token


def normalize(doc: dict) -> dict:
    """Strip the fields that change every run."""
    out = json.loads(json.dumps(doc))
    out.pop("_exit_code", None)
    for key in VOLATILE_RUN_KEYS:
        out["run"].pop(key, None)
    out["run"].pop("rules_dir_sha256", None)
    return out


# --------------------------------------------------------------------------- #
# The run completes and the envelope is right
# --------------------------------------------------------------------------- #


def test_the_run_completes(report):
    assert report["run_complete"] is True
    assert report["schema_version"] == run_rules.SCHEMA_VERSION
    assert "abort" not in report


def test_every_rule_produced_a_verdict(report):
    assert len(report["verdicts"]) == 39
    assert report["counts"]["total"] == 39
    ids = [v["id"] for v in report["verdicts"]]
    assert len(set(ids)) == 39


def test_the_scope_is_recorded_in_the_run_block(report):
    cluster = report["run"]["cluster"]
    assert cluster["namespace"] == "maple-serving"
    assert cluster["model"] == "madeup-org/maple-lm-4"
    assert cluster["epp_scope"] == "maple-production-epp-v7"


def test_the_counts_add_up_to_the_total(report):
    counts = report["counts"]
    tallied = sum(
        counts[k] for k in ("ok", "warn", "crit", "info", "absent", "skipped", "error")
    )
    assert tallied == counts["total"], counts


def test_drift_exceeded_is_counted_separately_not_as_a_verdict(report):
    """drift is a parallel signal, so it must not be double-counted in the
    verdict tally."""
    counts = report["counts"]
    assert "drift_exceeded" in counts
    flagged = [v["id"] for v in report["verdicts"] if v.get("drift_exceeded")]
    assert len(flagged) == counts["drift_exceeded"]


def test_the_exit_code_matches_the_counts(report):
    """6 = partial/degraded: there are warns AND absents, and the coverage gap
    outranks the findings (CONVENTIONS.md section 9)."""
    assert report["counts"]["warn"] > 0
    assert report["counts"]["absent"] > 0
    assert report["_exit_code"] == run_rules.EXIT_DEGRADED == 6


# --------------------------------------------------------------------------- #
# The three absent families and the one frozen counter
# --------------------------------------------------------------------------- #


def by_id(report: dict) -> dict:
    return {v["id"]: v for v in report["verdicts"]}


def test_exactly_three_rules_report_absent(report):
    absent = sorted(v["id"] for v in report["verdicts"] if v["verdict"] == "absent")
    assert absent == [
        "admission-rejections",
        "latency-predictor-absent",
        "request-outcome-waste",
    ], absent


def test_no_absent_rule_carries_a_number(report):
    """The whole point. Three metric families are not collected, and not one
    of them produced a confident zero."""
    for verdict in report["verdicts"]:
        if verdict["verdict"] == "absent":
            assert verdict["value"] is None, verdict["id"]
            assert verdict["value_fmt"] == "not collected", verdict["id"]
            assert verdict["baseline"] is None, verdict["id"]
            assert verdict["drift_pct"] is None, verdict["id"]
            assert verdict["tripped_guards"], verdict["id"]


def test_no_verdict_anywhere_in_the_report_is_a_bare_zero_for_a_missing_metric(report):
    """Stated as a property over the whole report: a value of 0 is only ever
    allowed where no guard tripped."""
    for verdict in report["verdicts"]:
        if verdict["value"] == 0:
            assert not verdict["tripped_guards"], (
                f"{verdict['id']} reports 0 with a tripped guard, which is exactly "
                "the bug this package exists to prevent"
            )


def test_the_frozen_counter_is_caught_and_is_not_absent(report):
    """vllm:estimated_flops_per_gpu_total has 64 live series and zero
    increase over 7 days. A presence guard passes it, so if this rule read
    `absent` the liveness machinery would be doing the wrong job, and if it
    read `ok` the whole MFU family would look available."""
    mfu = by_id(report)["mfu-metrics-structurally-dead"]
    assert mfu["verdict"] == "warn"
    assert mfu["value"] == 0.0
    assert mfu["tripped_guards"] == []
    assert "--enable-mfu-metrics" in mfu["explain"]
    assert "do not compute MFU" in mfu["explain"]


def test_the_frozen_counter_rule_says_the_number_is_real(report):
    """Zero here is a true reading of a counter that is genuinely not moving.
    That is different from absent, and the note has to say which it is."""
    mfu = by_id(report)["mfu-metrics-structurally-dead"]
    assert mfu["value_fmt"] == "0"
    assert mfu["value_fmt"] != "not collected"


# --------------------------------------------------------------------------- #
# The headroom story
# --------------------------------------------------------------------------- #


def test_saturation_is_low_which_is_what_licenses_the_downgrade(report):
    sat = by_id(report)["pool-saturation-present"]
    assert sat["verdict"] == "ok"
    assert sat["value"] == pytest.approx(0.2)


def test_the_prefill_imbalance_is_downgraded_to_warn_not_crit(report):
    """A 120x spread on an unsaturated cluster is headroom. It must not read as
    an incident, and it must not vanish into `info` either."""
    rule = by_id(report)["prefill-kv-imbalance"]
    assert rule["raw_verdict"] == "crit"
    assert rule["verdict"] == "warn"
    assert rule["classification"] == "headroom"
    assert rule["downgrade_applied"] is True


def test_no_rule_ends_up_crit(report):
    """The cluster is healthy. A crit here would mean the downgrade failed."""
    crits = [v["id"] for v in report["verdicts"] if v["verdict"] == "crit"]
    assert crits == []


def test_the_ratio_free_twin_agrees_with_the_ratio_rule(report):
    """prefill-kv-imbalance-absolute exists so an idle pod cannot break the
    finding. Both must see the same shape."""
    ratio = by_id(report)["prefill-kv-imbalance"]
    absolute = by_id(report)["prefill-kv-imbalance-absolute"]
    assert ratio["verdict"] == absolute["verdict"] == "warn"
    assert absolute["value"] is not None
    assert absolute["error"] is None


def test_every_downgraded_rule_recorded_the_saturation_it_used(report):
    for verdict in report["verdicts"]:
        if verdict.get("downgrade_applied"):
            assert verdict["corroborate"], verdict["id"]


# --------------------------------------------------------------------------- #
# DCGM, scoped by exported_namespace
# --------------------------------------------------------------------------- #


def test_no_rule_errors(report):
    """The DCGM spread rule used to be the one honest error, because it was
    unscoped. Scoped by exported_namespace it computes."""
    errors = [v["id"] for v in report["verdicts"] if v["verdict"] == "error"]
    assert errors == []


def test_dcgm_rules_are_scoped_and_count_only_our_gpus(report):
    available = by_id(report)["dcgm-available"]
    assert available["value"] == 160               # 40 pods x 4 GPUs
    assert available["verdict"] == "ok"
    spread = by_id(report)["gpu-util-spread-dcgm"]
    assert spread["value"] == pytest.approx(94.0)          # 98 - 4
    for q in spread["queries"].values():
        assert 'exported_namespace="maple-serving"' in q["promql"]


# --------------------------------------------------------------------------- #
# Formatting and explain rendering
# --------------------------------------------------------------------------- #


def test_every_verdict_has_a_rendered_explain(report):
    for verdict in report["verdicts"]:
        assert verdict["explain"].strip(), verdict["id"]
        assert "{" not in verdict["explain"], f"{verdict['id']} has an unrendered template"
        assert "}" not in verdict["explain"], verdict["id"]


def test_no_explain_leaks_a_raw_float(report):
    """value_fmt is the formatted number; explain quotes it. A raw repr like
    0.30000000000000004 in prose means the template bypassed formatting."""
    for verdict in report["verdicts"]:
        for token in verdict["explain"].split():
            if len(token) > 12 and token.replace(".", "").isdigit():
                pytest.fail(f"{verdict['id']} leaks a raw float: {token}")


def test_every_medium_or_low_confidence_verdict_ships_its_note(report):
    for verdict in report["verdicts"]:
        if verdict["confidence"] in {"medium", "low"}:
            assert verdict["confidence_note"], verdict["id"]


def test_ratios_are_formatted_to_three_decimals(report):
    for verdict in report["verdicts"]:
        if verdict["unit"] == "ratio" and verdict["value"] is not None:
            assert "." in verdict["value_fmt"], verdict["id"]
            decimals = verdict["value_fmt"].split(".")[1].rstrip("x")
            assert len(decimals) == 3, f"{verdict['id']}: {verdict['value_fmt']}"


def test_no_value_fmt_is_ever_inf_or_nan(report):
    for verdict in report["verdicts"]:
        lowered = (verdict["value_fmt"] or "").lower()
        for bad in ("inf", "nan"):
            assert bad not in lowered, f"{verdict['id']}: {verdict['value_fmt']}"


# --------------------------------------------------------------------------- #
# Prefix ladder
# --------------------------------------------------------------------------- #


def test_the_ladder_count_rates_are_consistent(report):
    """prefix-cohort-consistency is the rule that licenses every ratio in
    10-cache.yaml. If the four rungs were measured over different request
    cohorts, those ratios would be comparing unlike things."""
    rule = by_id(report)["prefix-cohort-consistency"]
    assert rule["verdict"] == "ok"
    assert rule["value"] == pytest.approx(1.0)
    assert rule["thresholds"]["warn_above"] == 1.02


def test_gap_b_reads_each_producer_on_its_own_role_and_has_no_baseline(report):
    """R3/R16 (Nov 23): Gap B reads the prefill-index producer on prefill
    picks only (0.95 here; the old sum over both producers would read 0.5). Its
    old baseline measured that sum and is dropped, so there is no drift."""
    rule = by_id(report)["prefix-gap-b-filtering-loss"]
    assert rule["value"] == pytest.approx(0.95, abs=5e-4)
    assert 'plugin_name="approx-prefix-cache-producer"' in rule["queries"]["denominator"]["promql"]
    assert rule["baseline"] is None and rule["drift_pct"] is None
    assert rule["drift_exceeded"] is False


def test_reuse_availability_reads_each_producer_on_its_own_role(report):
    """#241: a producer whose index holds only the other role counts every
    prompt token but finds none cached. The share reads each producer on the
    picks of its own role, like Gap B (97% here; the old sum over every
    producer would read 96%)."""
    rule = by_id(report)["prefix-reuse-availability"]
    assert rule["value"] == pytest.approx(97.0, abs=0.05)
    for q in ("part", "whole"):
        assert 'plugin_name="approx-prefix-cache-producer"' in rule["queries"][q]["promql"]


# --------------------------------------------------------------------------- #
# Shadow EPP
# --------------------------------------------------------------------------- #


def test_the_old_router_rule_is_gone(report):
    """Phase 1 step 9: the per-pool traffic check (the header's traffic
    block) replaced the old router rule."""
    assert not [r for r in by_id(report) if r.endswith("-is-the-only-router")]
    assert report["header"]["traffic"]["status"] == "ok"


def test_a_by_label_rules_top_level_value_is_null(report):
    """A by_label rule has no single number, so it must not invent one by
    summing or by picking a sample."""
    by_label = [v for v in report["verdicts"] if v.get("by_label") and v["sub_verdicts"]]
    assert by_label, "the pack has by_label rules"
    for rule in by_label:
        assert rule["value"] is None, rule["id"]
        assert rule["value_fmt"] == "see sub_verdicts", rule["id"]


def test_no_rule_queries_epp_unscoped(rules):
    """The one rule that could (the old router rule) is gone. Reading every
    EPP in a namespace is the traffic check's job."""
    assert [r.id for r in rules if r.allow_unscoped_epp] == []


# --------------------------------------------------------------------------- #
# The golden file
# --------------------------------------------------------------------------- #


def test_golden_verdicts(report):
    """Full-report diff against a committed golden file.

    This is the regression net for everything the targeted tests above do not
    name. Set REGENERATE_GOLDEN=1 to rewrite it, then READ the diff.

    verdicts.golden.json is code output on the invented day in
    cluster_fixture.py, read and checked by hand on a sample of values.
    """
    actual = normalize(report)
    if os.environ.get("REGENERATE_GOLDEN"):
        GOLDEN.write_text(
            json.dumps(actual, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        pytest.skip("golden file regenerated; re-run without REGENERATE_GOLDEN")

    assert GOLDEN.is_file(), "golden file missing; regenerate with REGENERATE_GOLDEN=1"
    expected = json.loads(GOLDEN.read_text(encoding="utf-8"))

    # Compare rule by rule first: a per-rule failure message is readable, a
    # whole-document one is not.
    actual_by_id = {v["id"]: v for v in actual["verdicts"]}
    expected_by_id = {v["id"]: v for v in expected["verdicts"]}
    assert sorted(actual_by_id) == sorted(expected_by_id)
    for rule_id in sorted(expected_by_id):
        assert actual_by_id[rule_id] == expected_by_id[rule_id], rule_id

    assert actual["counts"] == expected["counts"]
    assert actual == expected


def test_the_golden_file_is_itself_a_valid_report():
    """A golden that could not have been produced by a real run is not a
    golden, it is a wish."""
    assert GOLDEN.is_file()
    doc = json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert doc["run_complete"] is True
    assert len(doc["verdicts"]) == 39
    assert doc["counts"]["crit"] == 0


def test_the_golden_file_contains_no_secret():
    text = GOLDEN.read_text(encoding="utf-8")
    # "token" on its own is useless here: half the metric names in this
    # cluster are about prompt tokens. Look for credential SHAPES instead.
    for shape in ("Bearer ", "eyJ", "sk-", "-----BEGIN", "Authorization"):
        assert shape not in text, f"golden file contains {shape!r}"

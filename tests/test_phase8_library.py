"""Phase 8: the generic rule library agrees with the rule pack, and each
metric says where its name is defined in source (or why it cannot)."""
from __future__ import annotations

import copy

import pytest
import yaml

from ascender.rules import libcheck, library


@pytest.fixture(scope="module")
def lib():
    return library.load()


def test_the_library_and_the_rule_pack_agree(lib):
    assert libcheck.check(lib) == []
    assert sorted(library.pack_rule_ids()) == sorted(lib.rules)


def test_every_rule_says_what_it_measures_the_goal_it_serves_and_its_defaults(lib):
    for rid, r in lib.rules.items():
        assert r.measures and r.serves, rid
        assert isinstance(r.default.levels, dict), rid


def test_every_metric_cites_file_and_line_or_says_why_not(lib):
    for name, m in lib.metrics.items():
        if m.source:
            assert m.source["path"] and int(m.source["line"]) > 0, name
            assert m.source["repo"] in lib.checked_against, name
            assert m.since, name
        else:
            assert m.note and "not" in m.note.lower(), name


def test_the_names_not_found_in_source_are_listed_plainly(lib):
    missing = sorted(n for n, m in lib.metrics.items() if not m.source)
    assert missing == ["DCGM_FI_DEV_GPU_UTIL", "vllm:admission_rejections_total",
                       "vllm:nixl_num_notifications_after_expiry_total",
                       "vllm:prompt_tokens_cached_by_source_total"]


def test_a_library_that_forgets_a_metric_is_caught(lib):
    doc = yaml.safe_load(library.LIBRARY.read_text(encoding="utf-8"))
    bad = copy.deepcopy(doc)
    bad["rules"]["preemptions"]["needs"] = []
    problems = libcheck.check(library.from_dict(bad))
    assert any(p.startswith("preemptions: needs") for p in problems)
    gone = copy.deepcopy(doc)
    del gone["rules"]["corrupted-requests"]
    assert "corrupted-requests: in the rule pack, not in the library" in \
        libcheck.check(library.from_dict(gone))


def test_every_rule_says_how_it_is_judged_on_a_busy_window(lib):
    for rid, r in lib.rules.items():
        assert r.busy in library.BUSY, rid
        assert r.busy_why, rid
    doc = yaml.safe_load(library.LIBRARY.read_text(encoding="utf-8"))
    del doc["rules"]["preemptions"]["busy"]
    assert "preemptions: says nothing about busy windows (busy: judge, context, skip or " \
           "not yet)" in libcheck.check(library.from_dict(doc))


def test_a_bad_busy_value_is_refused():
    doc = yaml.safe_load(library.LIBRARY.read_text(encoding="utf-8"))
    doc["rules"]["preemptions"]["busy"] = "sometimes"
    with pytest.raises(library.LibraryError, match="busy"):
        library.from_dict(doc)


def test_a_library_rule_naming_an_unknown_metric_is_refused():
    doc = yaml.safe_load(library.LIBRARY.read_text(encoding="utf-8"))
    doc["rules"]["preemptions"]["needs"] = ["vllm:made_up_total"]
    with pytest.raises(library.LibraryError, match="no entry under metrics"):
        library.from_dict(doc)


def test_levels_are_worked_out_from_the_pool(lib):
    # The test cluster's shape: 40 servers (24 prefill, 16 decode), 160 GPU series.
    facts = library.pool_facts(expected_servers=40, expected_pods={"prefill": 24, "decode": 16},
                               gpu_series=160)
    # round(40 x 0.95) = 38, round(40 x 0.75) = 30
    assert library.resolve_levels(lib.rules["epp-ready-endpoints"], facts)[0] == \
        {"warn_below": 38, "crit_below": 30}
    # 16, and ceil(16 x 0.8) = 13
    assert library.resolve_levels(lib.rules["decode-pod-scrape-coverage"], facts)[0] == \
        {"warn_below": 16, "crit_below": 13}
    # round(160 x 0.7) = 112
    assert library.resolve_levels(lib.rules["dcgm-available"], facts)[0] == {"warn_below": 112}
    small = library.pool_facts(expected_servers=4, expected_pods={"prefill": 2, "decode": 2},
                               gpu_series=None)
    levels, problems = library.resolve_levels(lib.rules["dcgm-available"], small)
    assert levels == {} and problems == ["warn_below needs gpu_series, which is not known for "
                                         "this pool"]


def test_the_library_names_no_cluster():
    # Real names and models are the local pre-push check's job
    # (scripts/check_no_real_values.py); these are the shapes of one.
    text = library.LIBRARY.read_text(encoding="utf-8").lower()
    for word in ("namespace=\"", "-serving", "-epp-v"):
        assert word not in text, word


def test_the_cli_checks_the_library(capsys):
    from ascender import cli
    assert cli.main(["rules", "library"]) == 0
    assert "not found in the source checked" in capsys.readouterr().out


def _doc():
    return yaml.safe_load(library.LIBRARY.read_text(encoding="utf-8"))


def test_a_library_rule_the_rule_pack_does_not_have_is_caught():
    doc = _doc()
    doc["rules"]["made-up-rule"] = copy.deepcopy(doc["rules"]["preemptions"])
    assert "made-up-rule: in the library, not in the rule pack" in \
        libcheck.check(library.from_dict(doc))


@pytest.mark.parametrize("rid, when_absent, problem", [
    ("latency-predictor-absent", "off",
     "latency-predictor-absent: when_absent off, but the rule has explain_absent"),
    ("prom-reachable", "report",
     "prom-reachable: when_absent report, but the rule has no explain_absent"),
])
def test_when_absent_must_match_the_rules_explain_absent(rid, when_absent, problem):
    doc = _doc()
    doc["rules"][rid]["when_absent"] = when_absent
    assert problem in libcheck.check(library.from_dict(doc))


@pytest.mark.parametrize("rid, when_zero, problem", [
    ("mfu-metrics-structurally-dead", "normal",
     "mfu-metrics-structurally-dead: when_zero normal, but the rule is tagged standing-known"),
    ("nixl-kv-expired-reqs", "report",
     "nixl-kv-expired-reqs: when_zero report, but the rule is not tagged standing-known"),
])
def test_when_zero_report_must_match_the_standing_known_tag(rid, when_zero, problem):
    doc = _doc()
    doc["rules"][rid]["when_zero"] = when_zero
    assert problem in libcheck.check(library.from_dict(doc))


def test_a_rule_that_expects_zero_must_take_zero_as_normal():
    doc = _doc()
    assert doc["rules"]["preemptions"]["default"]["levels"].get("expect_zero")
    doc["rules"]["preemptions"]["when_zero"] = "blind"
    assert "preemptions: expects zero, so zero must be normal" in \
        libcheck.check(library.from_dict(doc))

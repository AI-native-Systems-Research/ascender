"""The rule library loader refuses each kind of wrong entry with a message
that names the entry, and the level helpers handle every rounding and a
metric with no source. Built from a small made-up library, not the real one."""
from __future__ import annotations

import copy

import pytest

from ascender.rules import library


def _doc() -> dict:
    return {
        "schema": library.SCHEMA,
        "metrics": {
            "demo:requests_total": {
                "type": "counter", "component": "vllm", "since": "v1",
                "source": {"repo": "demo", "path": "metrics.py", "line": 7,
                           "literal": "demo:requests_total"}},
            "demo:queue": {"type": "gauge", "component": "epp", "since": "v1",
                           "source": None, "note": "not in source: made by a plugin"},
        },
        "rules": {
            "demo-rule": {
                "measures": "how many requests fail", "serves": ["reliability"],
                "needs": ["demo:requests_total"], "context": ["demo:queue"],
                "when_absent": "off", "when_zero": "normal",
                "zero_ok": ["demo:requests_total"],
                "default": {"levels": {"warn": 1}}},
        },
    }


def test_the_made_up_library_loads():
    lib = library.from_dict(_doc(), "lib.yaml")
    assert lib.rule("demo-rule").context == ("demo:queue",)


def _metric(doc, **change):
    doc["metrics"]["demo:requests_total"].update(change)


def _rule(doc, **change):
    doc["rules"]["demo-rule"].update(change)


def _drop_rule_key(key):
    def go(doc):
        del doc["rules"]["demo-rule"][key]
    return go


@pytest.mark.parametrize("change, message", [
    (lambda d: d.update(schema="rule-library/0"),
     "lib.yaml: schema must be 'rule-library/1'"),
    (lambda d: d["metrics"].update({"demo:requests_total": "counter"}),
     "lib.yaml: metrics.demo:requests_total must be a mapping"),
    (lambda d: _metric(d, source={"repo": "demo", "path": "metrics.py"}),
     "lib.yaml: metrics.demo:requests_total.source lacks ['line', 'literal']"),
    (lambda d: _metric(d, source=None),
     "lib.yaml: metrics.demo:requests_total: a metric with no source must say why in a note"),
    (lambda d: _metric(d, type="summary"),
     "lib.yaml: metrics.demo:requests_total.type must be one of"),
    (lambda d: d["rules"].update({"demo-rule": ["not", "a", "mapping"]}),
     "lib.yaml: rules.demo-rule must be a mapping"),
    (lambda d: _rule(d, threshold=3),
     "lib.yaml: rules.demo-rule: unknown key(s) ['threshold']"),
    (lambda d: _rule(d, measures="  "),
     "lib.yaml: rules.demo-rule: says nothing about what it measures"),
    (lambda d: _rule(d, serves="reliability"),
     "lib.yaml: rules.demo-rule.serves must be a list of names"),
    (lambda d: _rule(d, serves=["happiness"]),
     "lib.yaml: rules.demo-rule.serves must list some of"),
    (_drop_rule_key("serves"),
     "lib.yaml: rules.demo-rule.serves must list some of"),
    (lambda d: _rule(d, needs=["demo:unknown_total"], zero_ok=[]),
     "lib.yaml: rules.demo-rule: metric demo:unknown_total has no entry under metrics"),
    (lambda d: _rule(d, zero_ok=["demo:queue"]),
     "lib.yaml: rules.demo-rule.zero_ok names a metric that is not in needs"),
    (_drop_rule_key("default"),
     "lib.yaml: rules.demo-rule.default needs levels"),
    (lambda d: _rule(d, default={"warn": 1}),
     "lib.yaml: rules.demo-rule.default needs levels"),
    (lambda d: _rule(d, default={"levels": {}, "owner": "Avery"}),
     "lib.yaml: rules.demo-rule.default: unknown key(s) ['owner']"),
    (lambda d: _rule(d, default={"levels": {"warn": "high"}}),
     "lib.yaml: rules.demo-rule.default.levels.warn must be a number"),
    (lambda d: _rule(d, default={"levels": {"warn": {"times": 2}}}),
     "lib.yaml: rules.demo-rule.default.levels.warn must be a number"),
    (lambda d: _rule(d, default={"levels": {"warn": {"of": "gpu_series", "by": 2}}}),
     "lib.yaml: rules.demo-rule.default.levels.warn must be a number"),
    (lambda d: _rule(d, default={"levels": {"warn": {"of": "gpu_series", "round": "up"}}}),
     "lib.yaml: rules.demo-rule.default.levels.warn.round must be one of"),
    (lambda d: _rule(d, busy="sometimes"),
     "lib.yaml: rules.demo-rule.busy must be one of"),
    (lambda d: _rule(d, when_absent="ignore"),
     "lib.yaml: rules.demo-rule.when_absent must be one of"),
    (lambda d: _rule(d, when_zero="ignore"),
     "lib.yaml: rules.demo-rule.when_zero must be one of"),
])
def test_a_wrong_entry_is_refused_by_name(change, message):
    doc = copy.deepcopy(_doc())
    change(doc)
    with pytest.raises(library.LibraryError) as err:
        library.from_dict(doc, "lib.yaml")
    assert str(err.value).startswith(message)


def test_a_library_that_is_not_a_mapping_is_refused():
    with pytest.raises(library.LibraryError, match="schema must be"):
        library.from_dict(["rules"], "lib.yaml")


def test_levels_of_every_kind_are_accepted():
    doc = _doc()
    _rule(doc, busy="judge", default={"levels": {
        "on": True, "warn": 0.5, "page": {"of": "gpu_series", "times": 2, "round": "floor"},
        "count": {"of": "expected_servers"}}})
    rule = library.from_dict(doc, "lib.yaml").rule("demo-rule")
    assert rule.busy == "judge"
    assert rule.default.levels["warn"] == 0.5


def test_a_metric_says_where_it_is_defined_or_why_not():
    lib = library.from_dict(_doc(), "lib.yaml")
    assert lib.metrics["demo:requests_total"].where() == "demo metrics.py:7"
    assert lib.metrics["demo:queue"].where() == "not found in source (v1)"


@pytest.mark.parametrize("how, value", [
    ("ceil", 3), ("floor", 2), ("nearest", 3), (None, 2.5)])
def test_each_rounding_of_a_level(how, value):
    level = {"of": "gpu_series", "times": 0.5}
    if how:
        level["round"] = how
    assert library.resolve_level(level, {"gpu_series": 5}) == (value, None)


def test_a_level_whose_fact_is_unknown_says_so():
    assert library.resolve_level({"of": "expected.decode"}, {}) == (
        None, "needs expected.decode, which is not known for this pool")


def test_the_rule_pack_reader_skips_entries_without_an_id(tmp_path):
    (tmp_path / "a.yaml").write_text(
        "- id: first\n- just a note\n- {query: up}\n- id: second\n", encoding="utf-8")
    (tmp_path / "b.yaml").write_text("", encoding="utf-8")
    assert library.pack_rule_ids(tmp_path) == ["first", "second"]

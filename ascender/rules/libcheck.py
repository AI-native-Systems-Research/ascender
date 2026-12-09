"""The library against the rule pack, in full: every rule has an entry, and
each entry's `needs` and `context` are exactly the metrics the rule's
questions read. It loads the rule pack's own parser, so it lives apart from
library.py (which code the tick runs may import). Tests and `ascender rules
library` run it.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from ascender.rules.library import RULES_DIR, Library, metrics_in


def rule_pack_metrics(rules_dir: Path = RULES_DIR) -> dict[str, dict[str, Any]]:
    """rule ID -> {"value": metrics its own value questions read, "all": every
    metric any of its questions read, "explain_absent": bool, "tags": [...]}."""
    from detectors.rule_pack import run_rules
    out: dict[str, dict[str, Any]] = {}
    for r in run_rules.load_rules(Path(rules_dir)):
        value = set().union(*[metrics_in(q) for q in r.value_queries().values()]) \
            if r.value_queries() else set()
        every = set().union(*[metrics_in(q) for q in
                              r.all_queries_including_guards_and_corroborate()]) \
            if r.all_queries_including_guards_and_corroborate() else set()
        out[r.id] = {"value": value, "all": every, "explain_absent": bool(r.explain_absent),
                     "tags": list(r.tags), "title": r.title}
    return out


def check(lib: Library, rules_dir: Path = RULES_DIR) -> list[str]:
    """Every way the library and the rule pack disagree. Empty: they agree."""
    pack = rule_pack_metrics(rules_dir)
    problems = []
    for rid in sorted(set(pack) - set(lib.rules)):
        problems.append(f"{rid}: in the rule pack, not in the library")
    for rid in sorted(set(lib.rules) - set(pack)):
        problems.append(f"{rid}: in the library, not in the rule pack")
    for rid in sorted(set(pack) & set(lib.rules)):
        lr, p = lib.rules[rid], pack[rid]
        if set(lr.needs) != p["value"]:
            problems.append(f"{rid}: needs {sorted(lr.needs)}, but its value questions read "
                            f"{sorted(p['value'])}")
        if set(lr.needs) | set(lr.context) != p["all"]:
            problems.append(f"{rid}: needs + context {sorted(set(lr.needs) | set(lr.context))}, "
                            f"but its questions read {sorted(p['all'])}")
        if (lr.when_absent == "report") != p["explain_absent"]:
            problems.append(f"{rid}: when_absent {lr.when_absent}, but the rule "
                            f"{'has' if p['explain_absent'] else 'has no'} explain_absent")
        if (lr.when_zero == "report") != ("standing-known" in p["tags"]):
            problems.append(f"{rid}: when_zero {lr.when_zero}, but the rule is "
                            f"{'' if 'standing-known' in p['tags'] else 'not '}tagged standing-known")
        if lr.default.levels.get("expect_zero") and lr.when_zero != "normal":
            problems.append(f"{rid}: expects zero, so zero must be normal")
        if lr.busy is None:
            problems.append(f"{rid}: says nothing about busy windows (busy: judge, context, "
                            "skip or not yet)")
    return problems

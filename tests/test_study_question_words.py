"""Text Ascender could pass into a study avoids the words the runtime refuses.

groundwork's runtime refuses any nous-blis (simulator) request whose
question, objective, hypothesis or baseline mentions a setting the simulator
can't model, even in passing ("the known trap", plan G5). The words are
groundwork's `references/upstreams/blis.json` "not_representable" patterns,
searched case-insensitively. So a case whose text says, say, "there are no
scorer weights to tune" can never reach rung 2, although it is not about
scorer weights at all.

What this test covers:

- Ascender's own wording: every string literal in `ascender/` (docstrings
  left out). Inbox items, case and grouping text, the objective interview,
  views. Phase 4's study templates will sit here too, and get checked when
  they land.
- Detector text that already flows into signals, and from there into case
  text: each rule-pack rule's `title`, `explain` and `message`
  (`ascender/signals.py` copies `title` and `explain` into a signal), and
  every string literal in the detectors' non-test code (headroom titles,
  detection and tier text, recommended actions; peer-group text).

What it can't cover yet:

- No code writes a study's question today (Phase 4 isn't built). Text that
  is data, not a template, can't be seen here: an agent-written case title,
  the owner's typed question, goal text from objective.yaml, a signal summary
  with its numbers filled in. Phase 4 needs a check on the final text, right
  before it submits a request. `refused()` below is the check to reuse.
- Templates are scanned unfilled; a placeholder's value is not.

No hit is known today. Two were (the rule gpu-miss-placement-share's
explain and headroom's prefix_placement RECOMMENDED_ACTION); both were
reworded on Nov 23 (decision Q23), and the saved outputs were updated on
purpose. A new hit, or a fixed one still listed in KNOWN_HITS, fails this
test.

The patterns are copied below from the investigation skill's
skills/investigation/references/upstreams/blis.json (groundwork, merged into
this repo); a second test checks the copy still matches that file.
"""
from __future__ import annotations

import ast
import json
import re
from pathlib import Path

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]

#: groundwork references/upstreams/blis.json, facts.not_representable.value.
REFUSED_PATTERNS = (
    (r"scorer\W+weights?|weights?\s+(of|for)\s+the\s+\S+\s+scorer", "EPP scorer weights"),
    (r"batch[- ]gateway", "batch gateway"),
    (r"\bWVA\b|autoscal", "WVA autoscaling"),
    (r"time[- ]slic", "RL time-slicing"),
    (r"wide[- ]EP\b", "wide-EP"),
    (r"approximate[- ]prefix|maxPrefixTokensToMatch",
     "approximate-prefix LRU / maxPrefixTokensToMatch"),
)
REFUSED = tuple((re.compile(p, re.I), label) for p, label in REFUSED_PATTERNS)

#: (where, label) found today. Remove a line when its text is reworded.
#: Empty since Nov 23 (decision Q23): the rule gpu-miss-placement-share's
#: explain and headroom's prefix_placement RECOMMENDED_ACTION were reworded.
KNOWN_HITS: set[tuple[str, str]] = set()

RULE_TEXT_FIELDS = ("title", "explain", "message")


def refused(text: str) -> list[str]:
    """The labels of the refused words that `text` mentions. [] is fine."""
    return [label for rx, label in REFUSED if rx.search(text or "")]


def _docstring_nodes(tree: ast.AST) -> set[int]:
    out = set()
    for n in ast.walk(tree):
        if isinstance(n, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            body = n.body
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                out.add(id(body[0].value))
    return out


def _assigned_name(tree: ast.AST) -> dict[int, str]:
    """String node id -> the module-level name it is assigned to, if any."""
    out = {}
    for n in getattr(tree, "body", []):
        if isinstance(n, ast.Assign) and len(n.targets) == 1 and isinstance(n.targets[0], ast.Name):
            for c in ast.walk(n.value):
                out[id(c)] = n.targets[0].id
    return out


def python_sources() -> list[Path]:
    files = sorted((ROOT / "ascender").rglob("*.py"))
    files += sorted(p for p in (ROOT / "detectors").rglob("*.py")
                    if "tests" not in p.relative_to(ROOT).parts)
    return [p for p in files if "__pycache__" not in p.parts]


def python_hits() -> set[tuple[str, str]]:
    hits = set()
    for path in python_sources():
        tree = ast.parse(path.read_text(encoding="utf-8"))
        skip, names = _docstring_nodes(tree), _assigned_name(tree)
        rel = path.relative_to(ROOT).as_posix()
        for n in ast.walk(tree):
            if isinstance(n, ast.Constant) and isinstance(n.value, str) and id(n) not in skip:
                for label in refused(n.value):
                    hits.add((f"{rel}:{names.get(id(n), n.lineno)}", label))
    return hits


def rule_files() -> list[Path]:
    return sorted((ROOT / "detectors" / "rule_pack" / "rules").glob("*.yaml"))


def rule_hits() -> set[tuple[str, str]]:
    hits = set()
    for path in rule_files():
        rel = path.relative_to(ROOT).as_posix()
        for rule in yaml.safe_load(path.read_text(encoding="utf-8")) or []:
            for field in RULE_TEXT_FIELDS:
                for label in refused(str(rule.get(field) or "")):
                    hits.add((f"{rel}:{rule.get('id')}:{field}", label))
            for guard in rule.get("guards") or []:
                for label in refused(str((guard or {}).get("message") or "")):
                    hits.add((f"{rel}:{rule.get('id')}:guard-message", label))
    return hits


def test_the_scan_sees_text():
    assert len(python_sources()) > 20
    assert len(rule_files()) >= 3
    assert refused("Tune the scorer weights") == ["EPP scorer weights"]
    assert refused("a passing mention of WVA") == ["WVA autoscaling"]
    assert refused("Prefill KV imbalance") == []


def test_ascender_and_detector_text_avoids_refused_words():
    found = python_hits() | rule_hits()
    new = sorted(found - KNOWN_HITS)
    gone = sorted(KNOWN_HITS - found)
    assert not new, (
        "text that can reach a study mentions a setting the simulator can't model; the "
        f"runtime would refuse the study's simulator step: {new}. Reword it.")
    assert not gone, f"fixed, so take it out of KNOWN_HITS: {gone}"


def test_ascender_own_wording_has_no_known_hit():
    assert not {h for h in KNOWN_HITS if h[0].startswith("ascender/")}


BLIS_JSON = ROOT / "skills" / "investigation" / "references" / "upstreams" / "blis.json"


def test_copy_matches_the_skill():
    facts = json.loads(BLIS_JSON.read_text(encoding="utf-8"))["facts"]
    theirs = tuple((k["pattern"], k["label"]) for k in facts["not_representable"]["value"])
    assert theirs == REFUSED_PATTERNS, (
        f"the skill's refused list changed ({BLIS_JSON}); update REFUSED_PATTERNS and rescan")

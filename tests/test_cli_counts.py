"""The gate on whole-number options (issue 369).

A count read with plain `type=int` took any integer, and a count below
what makes sense did more, not less: `routers show --days 0` printed every
stored day, and `headroom prune --keep-windows -1 --apply` deleted every
saved window. Every whole-number option now takes
detectors.core.cli_args.at_least(n), and this test fails when one is added
with plain `type=int`.
"""
from __future__ import annotations

import argparse
import ast
import sys
from pathlib import Path

import pytest

from ascender import cli
from detectors.core import cli_args

ROOT = Path(__file__).resolve().parents[1]
#: Where command-line parsers are built (tests are left out).
SOURCES = ("ascender", "detectors", "scripts")


def _plain_ints() -> list[str]:
    """Each add_argument(..., type=int) in the sources, as file:line flag."""
    found = []
    for top in SOURCES:
        for path in sorted((ROOT / top).rglob("*.py")):
            rel = path.relative_to(ROOT)
            if "tests" in rel.parts:
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(rel))
            for node in ast.walk(tree):
                if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                        and node.func.attr == "add_argument"):
                    continue
                for kw in node.keywords:
                    if kw.arg == "type" and isinstance(kw.value, ast.Name) \
                            and kw.value.id == "int":
                        flag = next((a.value for a in node.args
                                     if isinstance(a, ast.Constant)), "?")
                        found.append(f"{rel}:{node.lineno} {flag}")
    return found


def test_no_option_takes_a_plain_int():
    """Use type=cli_args.at_least(n): the smallest value that makes sense
    (0 where 0 means something, such as --keep-windows 0 or --retries 0)."""
    assert _plain_ints() == []


def test_the_gate_sees_a_plain_int(tmp_path, monkeypatch):
    bad = tmp_path / "scripts" / "made_up.py"
    bad.parent.mkdir()
    bad.write_text('import argparse\np = argparse.ArgumentParser()\n'
                   'p.add_argument("--days", type=int, default=7)\n', encoding="utf-8")
    monkeypatch.setattr(sys.modules[__name__], "ROOT", tmp_path)
    monkeypatch.setattr(sys.modules[__name__], "SOURCES", ("scripts",))
    assert _plain_ints() == ["scripts/made_up.py:3 --days"]


@pytest.mark.parametrize("n,text,want", [(1, "1", 1), (1, "7", 7), (0, "0", 0)])
def test_at_least_takes_a_whole_number_of_n_or_more(n, text, want):
    assert cli_args.at_least(n)(text) == want


@pytest.mark.parametrize("n,text,why", [(1, "0", "must be 1 or more"),
                                        (1, "-1", "must be 1 or more"),
                                        (0, "-1", "must be 0 or more"),
                                        (1, "1.5", "is not a whole number"),
                                        (1, "x", "is not a whole number")])
def test_at_least_refuses_less_or_not_a_number(n, text, why):
    with pytest.raises(argparse.ArgumentTypeError, match=why):
        cli_args.at_least(n)(text)


def test_headroom_prune_refuses_a_negative_keep_windows(capsys):
    """-1 would put the cutoff past the newest window and --apply would
    delete every saved window; 0 keeps the newest and stays allowed."""
    from detectors.headroom import headroom
    p = headroom.build_parser()
    with pytest.raises(SystemExit) as exc:
        p.parse_args(["prune", "--keep-windows", "-1", "--apply"])
    assert exc.value.code == 2
    assert "argument --keep-windows: must be 0 or more" in capsys.readouterr().err
    assert p.parse_args(["prune", "--keep-windows", "0"]).keep_windows == 0


@pytest.mark.parametrize("argv,flag", [
    (["routers", "show", "--days", "0"], "--days"),
    (["rules", "onboard", "--pool", "oak", "--window", "0"], "--window"),
    (["rules", "baselines", "--pool", "oak", "--days", "-1"], "--days"),
    (["rules", "health", "--pool", "oak", "--days", "0"], "--days"),
])
def test_a_day_count_below_one_is_refused_before_anything_runs(argv, flag, capsys):
    with pytest.raises(SystemExit) as exc:
        cli.build_parser().parse_args(argv)
    assert exc.value.code == 2
    assert f"argument {flag}: must be 1 or more" in capsys.readouterr().err

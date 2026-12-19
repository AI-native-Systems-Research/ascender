"""ascender/sim never imports the investigation's simulator check.

ascender/investigation/sim_check.py uses the sim code (BLIS's field list,
the twin, the traffic), so the edge runs one way: the BLIS field reading
both need lives in ascender/sim/fields.py. If a module under ascender/sim/
imported sim_check again, the two would import each other, and the first
top-level import on either side would fail at start-up.

Every import statement counts, also one inside a function. The check is
proved to catch a planted import on a copy (never in the repo itself).
"""
from __future__ import annotations

import ast
import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN = "ascender.investigation.sim_check"


def _imports(path: Path) -> set[str]:
    """Every module a file imports, by its full name."""
    out: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), str(path))):
        if isinstance(node, ast.Import):
            out.update(a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            out.add(node.module)
            out.update(f"{node.module}.{a.name}" for a in node.names)
    return out


def offenders(sim_dir: Path) -> list[str]:
    """The files under sim_dir that import sim_check."""
    return sorted(str(p.relative_to(sim_dir)) for p in sim_dir.rglob("*.py")
                  if FORBIDDEN in _imports(p))


def test_sim_does_not_import_sim_check():
    assert offenders(ROOT / "ascender" / "sim") == []


def test_check_catches_a_planted_import(tmp_path):
    copy = tmp_path / "sim"
    shutil.copytree(ROOT / "ascender" / "sim", copy,
                    ignore=shutil.ignore_patterns("__pycache__"))
    target = copy / "change.py"
    target.write_text(target.read_text(encoding="utf-8")
                      + "\n\ndef _planted():\n"
                        "    from ascender.investigation import sim_check as SC\n"
                        "    return SC\n", encoding="utf-8")
    assert offenders(copy) == ["change.py"]


def test_check_catches_a_plain_import(tmp_path):
    copy = tmp_path / "sim"
    copy.mkdir()
    (copy / "x.py").write_text("import ascender.investigation.sim_check\n", encoding="utf-8")
    assert offenders(copy) == ["x.py"]

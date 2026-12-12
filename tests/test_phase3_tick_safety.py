"""Phase 3: the tick's own code cannot reach approve, launch, or GitHub, and
no code writes an inbox answer file.

The tick starts programs in three places, each pinned: the detectors
(ascender/detect.py: only `python -I detector_boot.py <entry point> run`),
the detectors' own offline dry runs (ascender/recorder/lists.py, the same
Python), and kubectl (ascender/collect/kube.py: only `get` and `logs`; its
own tests prove the rest). Everything else in the code the tick imports starts no
program, names no groundwork runtime command, and imports nothing outside
this repo but the standard library, yaml and requests.
"""
from __future__ import annotations

import ast
import re
import sys
from pathlib import Path

import pytest

from ascender import detect

ROOT = Path(__file__).resolve().parents[1]
STARTS_PROGRAMS = {"ascender/detect.py", "ascender/recorder/lists.py", "ascender/collect/kube.py"}
#: Words that would name a go, a launch, a capture, a reconcile or GitHub.
FORBIDDEN = ("ains_runtime", "runtime.py", "capture_prom", "reconcile", "approve ",
             "investigation/scripts", "github", "--source chat", "launch ",
             "investigation.runtime", "investigation/runtime", "mark_not_launched",
             "approve_launch", "study_tools", "launcher")
#: Words too short to match inside other words ("gh " is in "through one"):
#: each counts only where a word starts.
FORBIDDEN_WORDS = ("gh ",)
#: Modules the tick may never import, directly or through others (merge
#: step 4: the investigation code, its runtime and launcher, and the go
#: seam are function calls now, so the import graph is the boundary).
FORBIDDEN_MODULES = ("ascender.investigation", "ascender.study_tools", "ascender.launcher",
                     "ascender.groundwork", "ascender.seams.approvals",
                     "ascender.cases.stages", "ascender.cases.apply", "ascender.cases.rung3",
                     "ascender.cases.action")
THIRD_PARTY_OK = {"yaml", "requests", "urllib3", "certifi", "charset_normalizer", "idna"}


def _module_file(name: str, root: Path = ROOT) -> Path | None:
    parts = name.split(".")
    for cand in (root.joinpath(*parts).with_suffix(".py"), root.joinpath(*parts, "__init__.py")):
        if cand.is_file():
            return cand
    return None


def _imports(path: Path, root: Path = ROOT) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    out = set()
    pkg = ".".join(path.relative_to(root).with_suffix("").parts[:-1])
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out |= {a.name for a in node.names}
        elif isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = ".".join(pkg.split(".")[: len(pkg.split(".")) - node.level + 1]
                                + ([base] if base else []))
            out.add(base)
            out |= {f"{base}.{a.name}" for a in node.names}
    return out


def closure(start: str = "ascender.tick", root: Path = ROOT) -> dict[str, Path]:
    seen: dict[str, Path] = {}
    todo = [start]
    while todo:
        name = todo.pop()
        f = _module_file(name, root)
        if f is None or name in seen:
            continue
        seen[name] = f
        for imp in _imports(f, root):
            if imp.split(".")[0] in ("ascender", "detectors"):
                todo.append(imp)
                # a package import pulls in its __init__
                todo.append(imp.rsplit(".", 1)[0])
    return seen


@pytest.fixture(scope="module")
def tick_code():
    mods = closure()
    assert "ascender.tick" in mods and "ascender.cases.group" in mods
    # the change check runs in every tick (Q8): its code is checked too
    assert {"ascender.changes.run", "ascender.changes.recheck",
            "ascender.changes.rollout"} <= set(mods)
    return mods


def test_the_tick_imports_nothing_outside_this_repo_but_the_standard_library(tick_code):
    std = set(sys.stdlib_module_names)
    for name, f in tick_code.items():
        for imp in _imports(f):
            top = imp.split(".")[0]
            assert top in std or top in ("ascender", "detectors", "") or top in THIRD_PARTY_OK, \
                f"{name} imports {imp}"


def _docstrings(tree: ast.AST) -> set[int]:
    out = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)) \
                and node.body and isinstance(node.body[0], ast.Expr) \
                and isinstance(node.body[0].value, ast.Constant):
            out.add(id(node.body[0].value))
    return out


def forbidden_in(text: str) -> list[str]:
    low = text.lower()
    return [w for w in FORBIDDEN if w in low] + [
        w for w in FORBIDDEN_WORDS if re.search(r"(?<![a-z0-9_])" + re.escape(w), low)]


@pytest.mark.parametrize("text, words", [
    ("gh issue create", ["gh "]), ("run `gh pr list`", ["gh "]), ("/usr/bin/gh x", ["gh "]),
    ("events are not written through one", []), ("high enough load", []),
])
def test_a_short_forbidden_word_counts_only_where_a_word_starts(text, words):
    assert forbidden_in(text) == words


def test_no_tick_code_names_a_go_a_launch_a_capture_or_github(tick_code):
    """String values only; docstrings may explain what the tick never does."""
    hits = []
    for name, f in tick_code.items():
        tree = ast.parse(f.read_text(encoding="utf-8"))
        docs = _docstrings(tree)
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                    and id(node) not in docs:
                hits += [f"{name}:{node.lineno}: {w!r}" for w in forbidden_in(node.value)]
    assert hits == []


def test_only_the_pinned_files_start_programs(tick_code):
    for name, f in tick_code.items():
        rel = f.relative_to(ROOT).as_posix()
        src = f.read_text(encoding="utf-8")
        tree = ast.parse(src)
        uses = any(isinstance(n, (ast.Import, ast.ImportFrom)) and any(
            a.name.split(".")[0] in ("subprocess", "pty") for a in n.names)
            or isinstance(n, ast.ImportFrom) and (n.module or "").split(".")[0] == "subprocess"
            for n in ast.walk(tree))
        uses = uses or "os.system" in src or "os.exec" in src or "os.spawn" in src
        assert not uses or rel in STARTS_PROGRAMS, f"{rel} can start a program"


@pytest.mark.parametrize("argv0", ["gh", "/usr/bin/gh", "git"])
def test_the_detector_starter_refuses_anything_but_a_detector(argv0):
    with pytest.raises(detect.ProgramNotAllowed):
        detect.check_argv([argv0, "issue", "create"], detect.default_programs())
    with pytest.raises(detect.ProgramNotAllowed):
        detect.check_argv([sys.executable, "-I", str(detect.BOOT),
                           str(Path(__file__).resolve().parents[1] / "ascender/investigation/runtime/__main__.py"),
                           "run", "approve"], detect.default_programs())


def forbidden_modules(mods) -> list[str]:
    return sorted(m for m in mods
                  if any(m == f or m.startswith(f + ".") for f in FORBIDDEN_MODULES))


def test_the_tick_never_imports_the_investigation_code_or_the_go_seam(tick_code):
    assert forbidden_modules(tick_code) == []


def test_a_planted_import_into_the_tick_is_caught(tmp_path):
    """On a copy of the code (never the repo): the tick, made to import the
    runtime's door through another module, is caught by both checks."""
    import shutil
    root = tmp_path / "copy"
    for top in ("ascender", "detectors"):
        shutil.copytree(ROOT / top, root / top,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.json",
                                                      "*.yaml", "*.md"))
    assert forbidden_modules(closure(root=root)) == []
    (root / "ascender" / "zz_middle.py").write_text(
        "from ascender.investigation.runtime import calls  # noqa\n", encoding="utf-8")
    tick = root / "ascender" / "tick.py"
    tick.write_text(tick.read_text(encoding="utf-8") + "\nimport ascender.zz_middle  # noqa\n",
                    encoding="utf-8")
    got = forbidden_modules(closure(root=root))
    assert "ascender.investigation.runtime.calls" in got
    assert "ascender.investigation.runtime.approval" in got
    assert not (ROOT / "ascender" / "zz_middle.py").exists()


def test_the_tick_never_calls_an_owner_choice(tick_code):
    """merge, split, close, reopen and ask live in ascender.cases.edit; the
    tick's code never imports it."""
    assert "ascender.cases.edit" not in tick_code


#: Deny-rule tables that may name the answers folder, by file path under
#: ascender/ and the names they are assigned to. ascender/bootstrap/guard.py
#: holds the rules that stop an agent from writing there
#: ("Edit(/inbox/answers/**)" and the rest) in RULES, and their plain words in
#: WORDS, so those strings forbid the folder instead of writing in it.
ANSWERS_ALLOWED = {"bootstrap/guard.py": {"RULES", "WORDS"}}


def _allowed_tables(tree: ast.AST, names: set[str]) -> set[int]:
    """The ids of every node inside a top-level assignment to one of names."""
    out = set()
    for stmt in getattr(tree, "body", []):
        if isinstance(stmt, ast.Assign):
            targets = stmt.targets
        elif isinstance(stmt, ast.AnnAssign):
            targets = [stmt.target]
        else:
            continue
        if any(isinstance(t, ast.Name) and t.id in names for t in targets):
            out.update(id(n) for n in ast.walk(stmt))
    return out


def test_no_code_writes_in_the_inbox_answers_folder():
    """Only ascender/inbox.py names the answers folder, and only to show it.
    Docstrings may explain it (the investigation runtime's approval.py
    describes how an owner's answer file is read). ascender/bootstrap/guard.py
    may name it too, but only in its RULES and WORDS tables: those strings are
    the deny rules that forbid writing there. Any other string in guard.py is
    still checked, and the allowance is by full path, so a guard.py anywhere
    else is checked in full."""
    hits = []
    for f in sorted((ROOT / "ascender").rglob("*.py")):
        tree = ast.parse(f.read_text(encoding="utf-8"))
        docs = _docstrings(tree)
        allowed = _allowed_tables(
            tree, ANSWERS_ALLOWED.get(f.relative_to(ROOT / "ascender").as_posix(), set()))
        for node in ast.walk(tree):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                    and id(node) not in docs and id(node) not in allowed \
                    and (node.value == "answers" or "inbox/answers" in node.value) \
                    and f.name != "inbox.py":
                hits.append(f"{f.relative_to(ROOT)}:{node.lineno}")
    assert hits == []

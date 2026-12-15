"""Merge step 4: the import test that replaces the bridge's allow list.

Only code inside ascender/investigation/runtime/ may reach approve,
reconcile, cancel, recover or the capture code:

- no module outside the runtime package (in ascender/ or detectors/)
  imports, directly or through others, the runtime's approval.py,
  recovery.py (reconcile, cancel, recover), supervisor.py (the launch
  itself), preparation.py, its CLI, or capture_prom.py;
- the one door to approve is ascender/investigation/runtime/calls.py
  (approve_launch, the owner-go path): without it, nothing outside reaches
  approval.py at all, and calls.py names no reconcile, cancel or recover;
- the only program Ascender starts from the investigation code is the
  runtime's `launch` and `status` (ascender/launcher.py).

The checks walk the import graph from the source (every import statement,
also inside functions), as tests/test_phase3_tick_safety.py does for the
tick. They are proved to catch a violation on a copy of the code with one
planted (never in the repo itself).

Each file is parsed once per run: what the checks need from it is kept by
its text (facts()), so a copy re-reads only the file a case planted into
(issue #57). Cases that edit a real file (the door, approval.py) prove an
edited file is read again.
"""
from __future__ import annotations

import ast
import shutil
from dataclasses import dataclass
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
RUNTIME = "ascender.investigation.runtime"
#: What only the runtime itself may reach.
GUARDED = {f"{RUNTIME}.approval", f"{RUNTIME}.recovery", f"{RUNTIME}.supervisor",
           f"{RUNTIME}.preparation", f"{RUNTIME}.cli", f"{RUNTIME}.__main__",
           "ascender.investigation.capture_prom"}
#: The one module outside code may use to reach approval.py.
DOOR = f"{RUNTIME}.calls"
#: What outside code may reach through the door: approval.py, and what it
#: needs inside the runtime (its card is read from the preparation's folder;
#: preparation.py loads the engine adapters, one of which reuses a supervisor
#: helper). Never recovery.py, the CLI or the capture tool, even this way.
THROUGH_DOOR = {f"{RUNTIME}.approval", f"{RUNTIME}.preparation", f"{RUNTIME}.supervisor"}
#: Calls that import a module by name at run time.
DYNAMIC_IMPORTS = {"__import__", "import_module", "run_module", "run_path"}
#: Outside modules that may import by a name not written in the source, and
#: why (each pinned by its own tests).
DYNAMIC_OK = {"ascender.detector_boot": "runs one detector entry point file "
                                         "(detect.check_argv, tests/test_detector_safety.py)"}
#: The runtime's raw writes and stops, under approve, reconcile, cancel and
#: launch (store.py, procid.py): outside code never calls them, on any
#: object (the owner-facing checks are around them, inside the runtime).
#: insert_rule_go records an approval under the standing rule: only
#: goes.use_rule calls it, after ascender/standing_rule.py approved it.
RAW_RUNTIME = {"open_store", "insert_approval", "reserve_invocation", "set_invocation_state",
               "request_cancel", "transition", "insert_preparation", "insert_go",
               "insert_rule_go",
               "invocation_event", "mark_not_launched", "signal_if_match",
               "stop_process_groups", "main_supervise"}
#: Names the door never uses: approve's only path is approve_launch.
NEVER_IN_DOOR = {"recover", "cancel", "reconcile", "mark_not_launched", "capture_prom",
                 "launch", "main_supervise", "prepare", "submit"}


def modules(root: Path) -> dict[str, Path]:
    out = {}
    for top in ("ascender", "detectors"):
        for f in sorted((root / top).rglob("*.py")):
            parts = f.relative_to(root).with_suffix("").parts
            if parts[-1] == "__init__":
                parts = parts[:-1]
            out[".".join(parts)] = f
    return out


def _is_pkg(path: Path) -> bool:
    return path.name == "__init__.py"


@dataclass(frozen=True)
class Facts:
    """What the checks need from one file, read in one parse and one walk.

    None of it depends on which other modules exist, so it is kept by the
    file's text (see facts()); the checks match it against the module list
    every time."""
    #: Every name an import statement names, made absolute (`from a import
    #: b` gives `a` and `a.b`), before matching against the module list.
    imports: tuple[str, ...]
    #: Each imported name -> the dotted name it stands for.
    alias: dict[str, str]
    #: (line, called name, a string argument names investigation code, some
    #: argument is not a string constant, the first argument's name or None),
    #: for the calls the checks look at only.
    calls: tuple[tuple[int, str, bool, bool, str | None], ...]
    #: (line, name, attributes) for each `name.a.b` whose name is imported.
    chains: tuple[tuple[int, str, tuple[str, ...]], ...]
    #: (name, line) for each name in NEVER_IN_DOOR (checked on the door only).
    door_names: tuple[tuple[str, int | str], ...]


#: (module name, is a package, file text) -> its Facts. Parsing is most of
#: the cost (issue #57): each planted case checks a full copy of the code
#: twice, and only the planted file differs from the repo's.
_FACTS: dict[tuple[str, bool, str], Facts] = {}
_LOOKED_AT = DYNAMIC_IMPORTS | RAW_RUNTIME | {"getattr"}


def facts(name: str, path: Path) -> Facts:
    text = path.read_text(encoding="utf-8")
    key = (name, _is_pkg(path), text)
    if key not in _FACTS:
        _FACTS[key] = _read(name, path, text)
    return _FACTS[key]


def _absolute(node: ast.ImportFrom, pkg: str) -> str:
    base = node.module or ""
    if node.level:
        up = pkg.split(".")
        up = up[: len(up) - node.level + 1]
        base = ".".join(up + ([base] if base else []))
    return base


def _read(name: str, path: Path, text: str) -> Facts:
    tree = ast.parse(text, filename=str(path))
    pkg = name if _is_pkg(path) else name.rpartition(".")[0]
    names: list[str] = []
    alias: dict[str, str] = {}
    calls: list[tuple[int, str, bool, bool, str | None]] = []
    chains: list[tuple[int, str, tuple[str, ...]]] = []
    door: list[tuple[str, int | str]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for a in node.names:
                names.append(a.name)
                alias[a.asname or a.name.split(".")[0]] = a.name if a.asname else \
                    a.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom):
            base = _absolute(node, pkg)
            names += [base] + [f"{base}.{a.name}" for a in node.names]
            for a in node.names:
                alias[a.asname or a.name] = f"{base}.{a.name}"
        elif isinstance(node, ast.Call):
            fn = node.func
            called = fn.attr if isinstance(fn, ast.Attribute) else getattr(fn, "id", None)
            if called in _LOOKED_AT:
                consts = [a for a in node.args if isinstance(a, ast.Constant)
                          and isinstance(a.value, str)]
                first = node.args[0].id if node.args and isinstance(node.args[0], ast.Name) \
                    else None
                calls.append((node.lineno, called,
                              any("investigation" in a.value for a in consts),
                              len(consts) < len(node.args), first))
        elif isinstance(node, ast.Attribute):
            got = _chain(node)
            if got is not None:
                chains.append((node.lineno, got[0], tuple(got[1])))
        ident = (node.attr if isinstance(node, ast.Attribute) else
                 node.id if isinstance(node, ast.Name) else
                 node.name if isinstance(node, (ast.FunctionDef, ast.alias)) else None)
        if ident in NEVER_IN_DOOR:
            door.append((ident, getattr(node, "lineno", "?")))
    # A chain counts only if its name is imported somewhere in the file, and
    # that is known only once the whole walk is done.
    return Facts(tuple(names), alias, tuple(calls),
                 tuple(c for c in chains if c[1] in alias), tuple(door))


def _resolve(name: str, mods: dict[str, Path]) -> str:
    """A module, or the nearest package that holds it ("" if none)."""
    while name and name not in mods:
        name = name.rpartition(".")[0]
    return name


def imports(name: str, path: Path, mods: dict[str, Path]) -> set[str]:
    """The repo modules `name` imports (any import statement, anywhere in it)."""
    found = {m for m in (_resolve(c, mods) for c in facts(name, path).imports) if m}
    found.discard(name)
    return found


def graph(root: Path) -> dict[str, set[str]]:
    mods = modules(root)
    g = {n: imports(n, f, mods) for n, f in mods.items()}
    # importing a.b.c runs a and a.b too
    for n in list(g):
        parts = n.split(".")
        g[n] |= {".".join(parts[:i]) for i in range(1, len(parts)) if ".".join(parts[:i]) in g}
    return g


def _inside(name: str) -> bool:
    return name == RUNTIME or name.startswith(RUNTIME + ".")


def reach(g: dict[str, set[str]], start: str, *, without: frozenset = frozenset()
          ) -> dict[str, str]:
    """Every module `start` reaches -> the module that imports it on the way."""
    seen: dict[str, str] = {}
    todo = [start]
    while todo:
        n = todo.pop()
        for m in sorted(g.get(n, ())):
            if m in without or m in seen or m == start:
                continue
            seen[m] = n
            todo.append(m)
    return seen


def violations(root: Path) -> list[str]:
    g = graph(root)
    out = []
    door_only = frozenset({DOOR})
    for name in sorted(g):
        if _inside(name):
            continue
        # With the door shut, outside code reaches no guarded module at all.
        got = reach(g, name, without=door_only)
        for bad in sorted(GUARDED & set(got)):
            if bad != name:
                out.append(f"{name} reaches {bad} without going through {DOOR} "
                           f"(via {got[bad]})")
    # Through the door: approval.py only, directly; and, through it, no
    # more than THROUGH_DOOR.
    for bad in sorted(GUARDED & g.get(DOOR, set()) - {f"{RUNTIME}.approval"}):
        out.append(f"{DOOR} imports {bad}")
    for bad in sorted(GUARDED & set(reach(g, DOOR)) - THROUGH_DOOR):
        out.append(f"through {DOOR}, outside code reaches {bad}")
    mods = modules(root)
    for name, f in sorted(mods.items()):
        if not _inside(name):
            out += _past_the_door(name, f, mods)
    door = mods.get(DOOR)
    if door is not None:
        for ident, line in facts(DOOR, door).door_names:
            out.append(f"{DOOR} names {ident!r} (line {line})")
    return out


def _chain(node: ast.AST) -> tuple[str, list[str]] | None:
    attrs = []
    while isinstance(node, ast.Attribute):
        attrs.append(node.attr)
        node = node.value
    return (node.id, attrs[::-1]) if isinstance(node, ast.Name) else None


def _runtime_alias(target: str | None, mods: dict[str, Path]) -> bool:
    """Whether an imported name is a runtime module or one of its names."""
    if not target:
        return False
    mod = target if target in mods else target.rpartition(".")[0]
    return mod in mods and _inside(mod)


def _past_the_door(name: str, path: Path, mods: dict[str, Path]) -> list[str]:
    """Outside code uses a runtime module's own names only: `calls.go_card`,
    never `calls.A.approve` (a module the runtime module imported), and it
    imports nothing of the investigation code by a name given at run time."""
    got = facts(name, path)
    alias = got.alias
    out = []
    for line, called, names_investigation, built_name, first in got.calls:
        if called in DYNAMIC_IMPORTS and (
                names_investigation or (built_name and name not in DYNAMIC_OK)):
            out.append(f"{name}:{line} imports investigation code by name ({called})")
        if called == "getattr" and first is not None \
                and _runtime_alias(alias.get(first), mods):
            out.append(f"{name}:{line} reaches past a runtime module with getattr ({first})")
        if called in RAW_RUNTIME:
            out.append(f"{name}:{line} calls the runtime's raw {called}")
    for line, base, attrs in got.chains:
        parts = alias[base].split(".") + list(attrs)
        cut = max((i for i in range(1, len(parts) + 1) if ".".join(parts[:i]) in mods),
                  default=0)
        if not cut:
            continue
        mod, rest = ".".join(parts[:cut]), parts[cut:]
        if _inside(mod) and len(rest) >= 2:
            out.append(f"{name}:{line} reaches past {mod} ({'.'.join([mod, *rest])})")
    return sorted(set(out))


def test_nothing_outside_the_runtime_reaches_approve_reconcile_cancel_recover_or_capture():
    assert violations(ROOT) == []


def test_the_walk_sees_the_real_doors():
    """The graph is real: Ascender's approvals seam reaches calls.py and
    through it approval.py; calls.py reaches no guarded module but approval."""
    g = graph(ROOT)
    seam = reach(g, "ascender.study_tools")
    assert DOOR in seam and f"{RUNTIME}.approval" in seam
    assert f"{RUNTIME}.approval" not in reach(g, "ascender.study_tools",
                                              without=frozenset({DOOR}))
    assert GUARDED & g[DOOR] == {f"{RUNTIME}.approval"}
    assert GUARDED & set(reach(g, DOOR)) <= THROUGH_DOOR
    # Inside the runtime the CLI reaches them all, as it should.
    assert {f"{RUNTIME}.recovery", f"{RUNTIME}.supervisor"} <= set(reach(g, f"{RUNTIME}.cli"))


def _copy(tmp: Path) -> Path:
    dst = tmp / "copy"
    for top in ("ascender", "detectors"):
        shutil.copytree(ROOT / top, dst / top,
                        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", "*.json",
                                                      "*.yaml", "*.md"))
    return dst


PLANTS = {
    "a direct import of approval":
        ("ascender/zz_planted.py", "from ascender.investigation.runtime import approval\n",
         "ascender.zz_planted reaches ascender.investigation.runtime.approval without"),
    "a door that imports recovery":
        (f"{DOOR.replace('.', '/')}.py", None, f"{DOOR} imports {RUNTIME}.recovery"),
    "a function-level import of recovery":
        ("ascender/zz_planted.py",
         "def f():\n    from ascender.investigation.runtime.recovery import recover\n",
         "ascender.zz_planted reaches ascender.investigation.runtime.recovery"),
    "the capture tool, through another module":
        ("ascender/zz_planted.py", "import ascender.zz_middle\n",
         "ascender.zz_planted reaches ascender.investigation.capture_prom"),
    "the runtime CLI, relatively":
        ("ascender/cases/zz_planted.py", "from ..investigation.runtime import cli\n",
         "ascender.cases.zz_planted reaches ascender.investigation.runtime.cli"),
    "an attribute chain past the door":
        ("ascender/zz_planted.py",
         "from ascender.investigation.runtime import calls\n"
         "calls.A.approve(None, 'p', code=None, source='chat', quote=None)\n",
         "reaches past ascender.investigation.runtime.calls (ascender.investigation.runtime."
         "calls.A.approve)"),
    "a run-time import by name":
        ("ascender/zz_planted.py",
         "import importlib\nimportlib.import_module('ascender.investigation.runtime.recovery')\n",
         "imports investigation code by name (import_module)"),
    "approval.py, through the door, importing recovery":
        (f"{RUNTIME.replace('.', '/')}/approval.py", "append:from . import recovery  # noqa\n",
         f"through {DOOR}, outside code reaches {RUNTIME}.recovery"),
    "a relative import, then an attribute chain past the door":
        ("ascender/cases/zz_planted.py",
         "from ..investigation.runtime import calls\ncalls.A.approve(None, 'p')\n",
         "reaches past ascender.investigation.runtime.calls"),
    "getattr on a runtime module":
        ("ascender/zz_planted.py",
         "from ascender.investigation.runtime import calls\ngetattr(calls, 'A').approve()\n",
         "reaches past a runtime module with getattr (calls)"),
    "a run-time import of a built name":
        ("ascender/zz_planted.py",
         "import importlib\nname = 'ascender.' + 'x'\nimportlib.import_module(name)\n",
         "imports investigation code by name (import_module)"),
    "the runtime's raw insert_approval, on a store from the go record":
        ("ascender/zz_planted.py",
         "from ascender.investigation.runtime import goes\n"
         "goes.open_store('db').insert_approval('a', 'p', 'd', 'chat', 'go', who='x')\n",
         "calls the runtime's raw insert_approval"),
    "reconcile named in the door":
        (f"{DOOR.replace('.', '/')}.py", None, "names 'mark_not_launched'"),
}


@pytest.mark.parametrize("what", sorted(PLANTS))
def test_a_planted_violation_is_caught(tmp_path, what):
    root = _copy(tmp_path)
    assert violations(root) == []            # the copy is clean, like the repo
    rel, text, words = PLANTS[what]
    f = root / rel
    if text is not None and text.startswith("append:"):
        f.write_text(f.read_text(encoding="utf-8") + "\n" + text[len("append:"):],
                     encoding="utf-8")
    elif text is None:                       # add a line to the door itself
        f.write_text(f.read_text(encoding="utf-8")
                     + "\n\ndef _x(store):\n    from .recovery import mark_not_launched\n"
                       "    return mark_not_launched\n", encoding="utf-8")
    else:
        f.write_text(text, encoding="utf-8")
        (root / "ascender" / "zz_middle.py").write_text(
            "from ascender.investigation import capture_prom  # noqa\n", encoding="utf-8")
    got = violations(root)
    assert any(words in v for v in got), got
    assert not (ROOT / "ascender" / "zz_planted.py").exists()    # nothing planted here


def test_ascender_runs_only_launch_and_status_as_a_program(tmp_path):
    from ascender import launcher
    assert launcher.COMMANDS == ("launch", "status")
    for cmd in ("reconcile", "cancel", "recover", "approve", "submit", "prepare",
                "go-check", "_supervise"):
        with pytest.raises(launcher.ToolError, match="not a command Ascender runs"):
            launcher.run(tmp_path, cmd, "x", environ={})

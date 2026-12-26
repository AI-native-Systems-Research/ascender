"""Every caller of `Cluster.shares_namespace` is on purpose (issue #530).

`shares_namespace(pool)` means "more than one declared pool in the
namespace". Code that must narrow a namespace's rows to one pool's own
wants `narrows_by_label(pool)`: shared, or the pool declares a
server_label, since its namespace may hold an InferencePool the owner did
not pick. The two were mixed up three times (#351, #405, #530).

This test reads the code, not a workspace. It finds every
`.shares_namespace(` call in `ascender/` and `detectors/` and fails on a
call that is not in the list below. A new caller picks `narrows_by_label`,
or adds itself here with the reason it is right.
"""
from __future__ import annotations

import ast
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]

#: (file, function) -> (calls in it, why shares_namespace is right there).
ALLOWED: dict[tuple[str, str], tuple[int, str]] = {
    ("detectors/core/scope.py", "narrows_by_label"):
        (1, "narrows_by_label is built on it"),
    ("detectors/core/scope.py", "pool_scope"):
        (1, "ORs in the InferencePools traffic saw that no pool claims"),
    ("ascender/cluster_change.py", "_shared"):
        (1, "ORs in the InferencePools no pool claims, as pool_scope does"),
    ("ascender/detect.py", "run_detect"):
        (1, "ORs in other_inference_pools"),
    ("ascender/collect/infer.py", "selected_pods"):
        (1, "returns early for a pool with a server_label before it asks"),
    ("ascender/sim/twin.py", "servers"):
        (1, "asks only for a pool with no server_label"),
    ("ascender/sim/prediction.py", "server_count"):
        (1, "asks only for a pool with no server_label"),
    ("ascender/goals.py", "pool_views"):
        (2, "the declared server_label is used next to it; shared_namespace "
            "means declared pools only"),
    ("ascender/bootstrap/fast.py", "_capture_view"):
        (1, "the declared server_label is used next to it; shared_namespace "
            "means declared pools only"),
    ("ascender/bootstrap/status.py", "_label_notes"):
        (1, "only pools with a server_label get here; it says whether other "
            "declared pools share the namespace"),
}


def _calls(root: Path = ROOT) -> Counter:
    """(file, function) -> how many `.shares_namespace(` calls it makes."""
    found: Counter = Counter()
    for top in ("ascender", "detectors"):
        for path in sorted((root / top).rglob("*.py")):
            rel = path.relative_to(root).as_posix()
            if "/tests/" in f"/{rel}":
                continue
            tree = ast.parse(path.read_text(encoding="utf-8"), filename=rel)

            def walk(node: ast.AST, func: str) -> None:
                for child in ast.iter_child_nodes(node):
                    name = func
                    if isinstance(child, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        name = child.name
                    if (isinstance(child, ast.Call) and isinstance(child.func, ast.Attribute)
                            and child.func.attr == "shares_namespace"):
                        found[(rel, name)] += 1
                    walk(child, name)

            walk(tree, "<module>")
    return found


def test_every_shares_namespace_call_is_on_the_list():
    found = _calls()
    new = {k: n for k, n in found.items() if n > ALLOWED.get(k, (0, ""))[0]}
    assert not new, (
        "shares_namespace means 'more than one declared pool'. To narrow a "
        "namespace's rows to one pool, call narrows_by_label instead; or add "
        f"the call to ALLOWED with the reason it is right: {sorted(new.items())}")


def test_the_list_has_no_call_that_is_gone():
    found = _calls()
    gone = {k: v[0] for k, v in ALLOWED.items() if found.get(k, 0) < v[0]}
    assert not gone, f"take these off ALLOWED, or lower their count: {sorted(gone.items())}"


def test_the_check_finds_a_call(tmp_path):
    """The walk sees nested calls, names the function they are in, and
    skips the tests folders."""
    (tmp_path / "ascender").mkdir()
    (tmp_path / "ascender" / "x.py").write_text(
        "class C:\n"
        "    def f(self, c):\n"
        "        return [c.shares_namespace(p) for p in c.pools] and not c.shares_namespace('x')\n"
        "\n"
        "y = C().shares_namespace\n", encoding="utf-8")
    (tmp_path / "detectors" / "core" / "tests").mkdir(parents=True)
    (tmp_path / "detectors" / "core" / "tests" / "test_x.py").write_text(
        "c.shares_namespace('a')\n", encoding="utf-8")
    assert _calls(tmp_path) == {("ascender/x.py", "f"): 2}

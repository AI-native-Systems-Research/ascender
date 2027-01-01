"""A NaN or an infinity in a Prometheus reply is missing, never a number (#635).

Prometheus gives `NaN` for 0/0 (a sum over a count of nothing) and `+Inf`
for x/0. Read with a bare `float(...)`, either one goes on as a real number:
it compares as "the same", passes a check, or ends up as a bare `NaN` in a
JSON file. The shared reader, `detectors.core.replies.sample_value` (and
`series_value` for one series of a vector), gives None instead.

The gate: no Python file under ascender/ or detectors/ passes a reply's
sample value (`...["value"][1]`, or a scalar reply's `...["result"][1]`) to
`float(...)` outside the shared reader. A site that means to keep NaN goes on
ALLOWED, with its reason. The check is proved to catch a planted site on a
copy (never in the repo itself).
"""
from __future__ import annotations

import ast
import math
from pathlib import Path

from ascender.recorder import rawdata
from detectors.core import replies
from detectors.headroom import promql

ROOT = Path(__file__).resolve().parents[1]
PACKAGES = ("ascender", "detectors")
ALLOWED = {
    "detectors/core/replies.py": "the shared reader itself",
    "ascender/rules/promlocal.py": "compares NaN with NaN on purpose (promlocal.compare)",
}
KEYS = ("value", "result")


def _is_sample(node: ast.AST) -> bool:
    """`<x>["value"][1]` or `<x>["result"][1]`."""
    return (isinstance(node, ast.Subscript)
            and isinstance(node.slice, ast.Constant) and node.slice.value == 1
            and isinstance(node.value, ast.Subscript)
            and isinstance(node.value.slice, ast.Constant) and node.value.slice.value in KEYS)


def sites(path: Path) -> list[int]:
    """Lines in one file where float(...) reads a reply's sample value."""
    out = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), str(path))):
        if (isinstance(node, ast.Call) and isinstance(node.func, ast.Name)
                and node.func.id == "float" and node.args and _is_sample(node.args[0])):
            out.append(node.lineno)
    return out


def offenders(root: Path) -> list[str]:
    out = []
    for pkg in PACKAGES:
        for p in sorted((root / pkg).rglob("*.py")):
            rel = p.relative_to(root).as_posix()
            if "tests" in p.relative_to(root).parts or rel in ALLOWED:
                continue
            out += [f"{rel}:{n}" for n in sites(p)]
    return out


def test_no_bare_float_on_a_reply_value():
    assert offenders(ROOT) == [], (
        "read a reply's sample value with detectors.core.replies.sample_value or "
        "series_value, so a NaN or an infinity comes back as missing")


def test_check_catches_a_planted_site(tmp_path):
    (tmp_path / "detectors" / "x").mkdir(parents=True)
    (tmp_path / "ascender").mkdir()
    (tmp_path / "detectors" / "x" / "read.py").write_text(
        "def one(r):\n    return float(r['value'][1])\n\n"
        "def scalar(body):\n    return int(float(body['data']['result'][1]))\n", encoding="utf-8")
    (tmp_path / "detectors" / "x" / "tests").mkdir()
    (tmp_path / "detectors" / "x" / "tests" / "t.py").write_text(
        "v = float(r['value'][1])\n", encoding="utf-8")
    (tmp_path / "ascender" / "fine.py").write_text(
        "def ts(r):\n    return float(r['value'][0])\n", encoding="utf-8")
    assert offenders(tmp_path) == ["detectors/x/read.py:2", "detectors/x/read.py:5"]


def test_every_allowed_site_still_exists():
    for rel in ALLOWED:
        assert (ROOT / rel).is_file(), rel
    assert sites(ROOT / "ascender" / "rules" / "promlocal.py"), "drop it from ALLOWED"


def test_sample_value():
    assert replies.sample_value("1.5") == 1.5
    assert replies.sample_value("0") == 0.0
    for raw in ("NaN", "+Inf", "-Inf", "inf", "", None, "x"):
        assert replies.sample_value(raw) is None, raw
    assert replies.series_value({"value": [0, "2"]}) == 2.0
    assert replies.series_value({"value": [0, "NaN"]}) is None
    assert replies.series_value({"metric": {}}) is None
    assert replies.series_value({"value": [0]}) is None


def _vector(*values):
    return {"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": {"pod": f"p{i}"}, "value": [0, v]} for i, v in enumerate(values)]}}


def test_headroom_reads_a_nan_sample_as_empty_not_as_a_number():
    got = promql._parse("Q", "q", "1d", _vector("NaN"))
    assert got.is_empty and not got.samples


def test_headroom_leaves_out_only_the_series_that_are_not_numbers():
    got = promql._parse("Q", "q", "1d", _vector("3", "+Inf", "NaN", "4"))
    assert not got.is_empty
    assert [s["value"] for s in got.samples] == [3.0, 4.0]
    assert [s["labels"]["pod"] for s in got.samples] == ["p0", "p3"]


def test_headroom_reads_a_nan_scalar_as_empty():
    body = {"status": "success", "data": {"resultType": "scalar", "result": [0, "NaN"]}}
    assert promql._parse("Q", "q", "1d", body).is_empty
    body["data"]["result"] = [0, "7"]
    assert promql._parse("Q", "q", "1d", body).samples[0]["value"] == 7.0


def test_series_counts_leave_out_a_count_that_is_not_a_number():
    body = {"data": {"result": [{"metric": {"metric": "a"}, "value": [0, "3"]},
                                {"metric": {"metric": "a"}, "value": [0, "2"]},
                                {"metric": {"metric": "b"}, "value": [0, "NaN"]}]}}
    assert rawdata.series_counts(body) == {"a": 5}


def test_vector_rows_still_give_none_for_nan():
    rows = replies.vector_rows(_vector("1", "NaN"))
    assert rows[0][1] == 1.0 and rows[1][1] is None
    assert not any(isinstance(v, float) and math.isnan(v) for _l, v in rows)

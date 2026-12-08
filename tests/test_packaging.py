"""The three detectors are real Python packages (plan Phase 1 step 14).

- Each is importable as detectors.<tool> and has a __main__.py, so
  `python -m detectors.<tool>` is its command line.
- No file under detectors/ puts a folder on the import path: every import
  is `detectors.<tool>.<module>` or `detectors.core.<module>`.
- Every file a tool reads from its own folder (rules, settings, schemas,
  docs) is listed as package data in pyproject.toml, so an installed copy
  carries it too. A new file that is not listed fails here.
- A tool's file started by path refuses to run. Started that way, Python
  could find another checkout's detectors.core (through an installed
  copy) and mix it with this checkout's tool code.
"""
from __future__ import annotations

import ast
import importlib.util
import os
import re
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DETECTORS = ROOT / "detectors"
TOOLS = ("rule_pack", "peer_group", "headroom")


def _code_files() -> list[Path]:
    return sorted(p for p in DETECTORS.rglob("*.py")
                  if "tests" not in p.relative_to(DETECTORS).parts
                  and "__pycache__" not in p.parts)


@pytest.mark.parametrize("tool", TOOLS)
def test_each_tool_is_a_package_with_a_main(tool):
    spec = importlib.util.find_spec(f"detectors.{tool}")
    assert spec is not None and spec.submodule_search_locations
    assert Path(next(iter(spec.submodule_search_locations))) == DETECTORS / tool
    assert (DETECTORS / tool / "__init__.py").is_file()
    assert (DETECTORS / tool / "__main__.py").is_file()
    assert (DETECTORS / tool / "tests" / "__init__.py").is_file()


def _has_real_files(folder: Path) -> bool:
    """True when the folder holds a file that is not a cache.

    Git does not delete ignored files. A checkout that ran the tests before
    step 14 keeps __pycache__/ folders inside the old tool folders after
    the merge, so those folders are still on disk. That is not code coming
    back; only a real file is."""
    return any(p.is_file() and "__pycache__" not in p.relative_to(folder).parts
               and not any(part.startswith(".") for part in p.relative_to(folder).parts)
               for p in folder.rglob("*"))


def _old_folders(root: Path) -> list[str]:
    found = [root / old for old in ("llm-d-rule-pack", "llm-d-peer-group",
                                    "llm-d-headroom-ledger")]
    found += [*root.glob("*/scripts"), *root.rglob("adapters")]
    return sorted(p.relative_to(root).as_posix() for p in found
                  if p.is_dir() and _has_real_files(p))


def test_the_old_folders_are_gone():
    assert _old_folders(DETECTORS) == []


def test_old_folders_with_only_caches_left_do_not_count(tmp_path):
    for rel in ("llm-d-rule-pack/scripts/__pycache__/run_rules.cpython-311.pyc",
                "llm-d-headroom-ledger/__pycache__/ledger_run.cpython-311.pyc",
                "llm-d-peer-group/tests/__pycache__/x.pyc",
                "rule_pack/adapters/__pycache__/x.pyc"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(b"")
    assert _old_folders(tmp_path) == []
    (tmp_path / "llm-d-rule-pack" / "scripts" / "run_rules.py").write_text("x = 1\n")
    (tmp_path / "rule_pack" / "adapters" / "glue.py").write_text("x = 1\n")
    assert _old_folders(tmp_path) == ["llm-d-rule-pack", "llm-d-rule-pack/scripts",
                                      "rule_pack/adapters"]


def test_no_detector_code_changes_the_import_path():
    files = _code_files()
    assert DETECTORS / "rule_pack" / "run_rules.py" in files and len(files) >= 30
    found = []
    for path in files:
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Attribute) and node.attr == "path" \
                    and isinstance(node.value, ast.Name) and node.value.id == "sys":
                found.append(f"{path.relative_to(DETECTORS)}:{node.lineno}")
    assert found == [], found


def test_every_file_a_tool_reads_is_package_data():
    cfg = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    data = cfg["tool"]["setuptools"]["package-data"]
    missing = []
    for tool in TOOLS:
        folder = DETECTORS / tool
        listed = {p for pattern in data[f"detectors.{tool}"] for p in folder.glob(pattern)}
        for path in sorted(folder.rglob("*")):
            rel = path.relative_to(folder)
            if not path.is_file() or path.suffix in (".py", ".pyc") \
                    or rel.parts[0] == "tests" or "__pycache__" in rel.parts:
                continue
            if path not in listed:
                missing.append(f"{tool}/{rel.as_posix()}")
    assert missing == [], f"not listed as package data in pyproject.toml: {missing}"
    # The files the tools really open are among them.
    for rel in ("rule_pack/rules/00-sanity.yaml", "rule_pack/config/prometheus.yaml",
                "peer_group/config/metrics.yaml", "peer_group/config/schema.sql",
                "headroom/metrics_manifest.yaml", "headroom/schema.sql"):
        assert (DETECTORS / rel).is_file(), rel


# --------------------------------------------------------------------------- #
# Started by path, a tool refuses (it could load another checkout's core)
# --------------------------------------------------------------------------- #

ENTRY_FILES = [f"{tool}/{name}" for tool, main in
               (("rule_pack", "run_rules.py"), ("peer_group", "peer_group.py"),
                ("headroom", "headroom.py"))
               for name in (main, "__main__.py")]


def _other_checkout(tmp_path: Path) -> dict:
    """An environment whose import path finds a different `detectors`
    package first, as the venv's editable install of another checkout does.
    Loading its core is the bug: it says so loudly."""
    fake = tmp_path / "other-checkout"
    (fake / "detectors" / "core").mkdir(parents=True)
    (fake / "detectors" / "__init__.py").write_text("")
    (fake / "detectors" / "core" / "__init__.py").write_text(
        "raise RuntimeError('loaded another checkout of detectors.core')\n")
    env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
    env.update(PYTHONPATH=str(fake), PYTHONDONTWRITEBYTECODE="1")
    return env


@pytest.mark.parametrize("rel", ENTRY_FILES)
def test_a_tool_started_by_path_refuses_and_names_the_way_in(rel, tmp_path):
    tool = rel.split("/")[0]
    done = subprocess.run([sys.executable, str(DETECTORS / rel), "lint"], cwd=tmp_path,
                          env=_other_checkout(tmp_path), capture_output=True,
                          text=True, timeout=60)
    assert done.returncode != 0
    assert "another checkout" not in done.stderr, done.stderr
    assert f"python3 -m detectors.{tool}" in done.stderr, done.stderr
    assert "Traceback" not in done.stderr, done.stderr


@pytest.mark.parametrize("tool", TOOLS)
def test_python_m_from_the_checkout_root_uses_this_checkout(tool, tmp_path):
    done = subprocess.run([sys.executable, "-m", f"detectors.{tool}", "--help"], cwd=ROOT,
                          env=_other_checkout(tmp_path), capture_output=True,
                          text=True, timeout=60)
    assert done.returncode == 0, done.stderr
    assert "usage" in done.stdout.lower()


# --------------------------------------------------------------------------- #
# Install commands in the docs work from the checkout root
# --------------------------------------------------------------------------- #

def _tool_docs() -> list[Path]:
    docs = [p for tool in TOOLS for p in sorted((DETECTORS / tool).glob("*.md"))]
    docs += sorted((ROOT / "skills").glob("*/SKILL.md"))
    return docs


def test_every_install_command_names_a_file_from_the_checkout_root():
    """The docs say to run every command from the checkout root. A
    `pip install -r requirements.txt` there finds no file: each tool's
    requirements.txt sits in its own folder, so the path must say so."""
    seen = []
    for doc in _tool_docs():
        for path in re.findall(r"pip install -r (\S+?)[`)\s]", doc.read_text(encoding="utf-8")):
            seen.append(path)
            assert (ROOT / path).is_file(), f"{doc.relative_to(ROOT)}: -r {path}"
    # Each tool's README.md. The skills install nothing: they run the
    # clone's .venv, which already has what the tools need.
    assert len(seen) >= 3, seen
    for tool in TOOLS:
        assert f"detectors/{tool}/requirements.txt" in seen, tool

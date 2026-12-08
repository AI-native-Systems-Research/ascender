"""The investigation code is one package: it never changes sys.path.

Before merge step 2 the tools ran by file path and each module put its own
folder on sys.path to import its siblings by bare name (`import _config`,
`from ains_runtime import ...`). Now every tool starts as a module
(`python -m ascender.investigation.<tool>`) and imports its siblings
through the package. These tests pin that:

  * no file of the package, its tests or their fake engines touches
    sys.path, and no import names a sibling by bare name;
  * every runtime module imports in a fresh child from a folder outside the
    checkout, and the runtime's entry runs there too;
  * a child the runtime starts by module (the supervisor, the validator)
    finds this checkout through the checkout root that `_module.env()` puts
    first on PYTHONPATH, even with no install at all (`python -S`).
"""
import ast
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from ascender.investigation import _module
from ._runtime_util import REPO, SCRIPTS

TESTS = Path(__file__).resolve().parent
SIBLINGS = {p.stem for p in SCRIPTS.glob("*.py")} | {"ains_runtime", "runtime"}
RUNTIME_MODULES = sorted(
    "ascender.investigation." + ".".join(p.relative_to(SCRIPTS).with_suffix("").parts)
    for p in (SCRIPTS / "runtime").rglob("*.py")
    if p.name not in ("__init__.py", "__main__.py"))


def _python_files(root: Path):
    return sorted(p for p in root.rglob("*.py") if "__pycache__" not in p.parts)


def _clean_env() -> dict:
    return {k: v for k, v in os.environ.items()
            if k != "PYTHONPATH" and not k.startswith("PYTHON")}


class NoPathChanges(unittest.TestCase):
    def test_nothing_reads_or_changes_sys_path(self):
        hits = []
        for root in (SCRIPTS, TESTS):
            for p in _python_files(root):
                tree = ast.parse(p.read_text(encoding="utf-8"))
                for n in ast.walk(tree):
                    if isinstance(n, ast.Attribute) and n.attr == "path" \
                            and isinstance(n.value, ast.Name) and n.value.id == "sys":
                        hits.append(f"{p.relative_to(REPO)}:{n.lineno}")
        self.assertEqual(hits, [])

    def test_no_import_names_a_sibling_by_bare_name(self):
        hits = []
        for p in _python_files(SCRIPTS):
            tree = ast.parse(p.read_text(encoding="utf-8"))
            for n in ast.walk(tree):
                names = []
                if isinstance(n, ast.Import):
                    names = [a.name.split(".")[0] for a in n.names]
                elif isinstance(n, ast.ImportFrom) and n.level == 0 and n.module:
                    names = [n.module.split(".")[0]]
                hits += [f"{p.relative_to(REPO)}:{n.lineno} {m}" for m in names
                         if m in SIBLINGS]
        self.assertEqual(hits, [])


class ImportsFromOutside(unittest.TestCase):
    def setUp(self):
        self.cwd = Path(tempfile.mkdtemp(prefix="gw-import-cwd-"))
        self.addCleanup(shutil.rmtree, self.cwd, ignore_errors=True)

    def test_every_runtime_module_imports_in_a_fresh_child(self):
        self.assertIn("ascender.investigation.runtime.cli", RUNTIME_MODULES)
        for module in RUNTIME_MODULES:
            with self.subTest(module=module):
                r = subprocess.run([sys.executable, "-c", f"import {module}"],
                                   capture_output=True, text=True, env=_clean_env(),
                                   cwd=str(self.cwd), timeout=120)
                self.assertEqual(r.returncode, 0, r.stderr)

    def test_runtime_entry_runs_from_a_foreign_cwd(self):
        r = subprocess.run([*_module.argv("runtime"), "--version"], capture_output=True,
                           text=True, env=_clean_env(), cwd=str(self.cwd), timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ains-runtime", r.stdout)

    def test_a_child_finds_this_checkout_through_module_env_alone(self):
        # -S: no site-packages, so no install of any kind can help; only the
        # checkout root that _module.env() puts on PYTHONPATH can.
        argv = [sys.executable, "-S", "-m", "ascender.investigation.runtime", "--version"]
        bare = subprocess.run(argv, capture_output=True, text=True, env=_clean_env(),
                              cwd=str(self.cwd), timeout=120)
        self.assertNotEqual(bare.returncode, 0)
        self.assertIn("No module named 'ascender'", bare.stderr)
        r = subprocess.run(argv, capture_output=True, text=True,
                           env=_module.env(_clean_env()), cwd=str(self.cwd), timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("ains-runtime", r.stdout)


class ModuleHelper(unittest.TestCase):
    def test_argv_starts_a_tool_by_module(self):
        self.assertEqual(_module.argv("validate_answer", "-B"),
                         [sys.executable, "-B", "-m", "ascender.investigation.validate_answer"])
        self.assertEqual(_module.ROOT, REPO)

    def test_env_puts_the_checkout_root_first_once(self):
        root = str(REPO)
        self.assertEqual(_module.env({})["PYTHONPATH"], root)
        e = _module.env({"PYTHONPATH": os.pathsep.join(["/x", "/y"]), "A": "1"})
        self.assertEqual(e["PYTHONPATH"], os.pathsep.join([root, "/x", "/y"]))
        self.assertEqual(e["A"], "1")
        self.assertEqual(_module.env(e)["PYTHONPATH"], e["PYTHONPATH"])

    def test_env_defaults_to_this_process(self):
        with mock.patch.dict(os.environ, {"GW_PROBE": "yes"}):
            self.assertEqual(_module.env()["GW_PROBE"], "yes")


if __name__ == "__main__":
    unittest.main()

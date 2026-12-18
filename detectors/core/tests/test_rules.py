"""The rules for detectors/, checked on core's own source (A10).

Read requests only; no subprocess; no scheduling or sleeping; no agent
product names; no forbidden network or cluster libraries; every write goes
through files.py (temp file then rename); only prom.py touches the network.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

CORE = Path(__file__).resolve().parents[1]
SOURCES = sorted(p for p in [*CORE.glob("*.py"), *(CORE / "traffic").glob("*.py")])
ALL_FILES = sorted(p for p in CORE.rglob("*") if p.is_file() and "__pycache__" not in p.parts)

FORBIDDEN_IMPORTS = {"subprocess", "kubernetes", "openshift", "kubernetes_asyncio", "httpx",
                     "urllib3", "http.client", "aiohttp", "socket", "sched", "asyncio",
                     "multiprocessing", "urllib.request", "pty"}
WRITE_HTTP_ATTRS = {"post", "put", "patch", "delete"}
WRITE_HTTP_VERBS = {"POST", "PUT", "PATCH", "DELETE"}
PROCESS_CALLS = {"system", "popen", "spawnl", "spawnlp", "spawnv", "spawnvp", "execv", "execvp",
                 "execl", "execlp", "fork", "Popen", "check_output", "check_call"}
SLEEPS = {("time", "sleep"), ("threading", "Timer"), ("asyncio", "sleep")}
# Built from parts so this file does not name them whole either.
PRODUCT_WORDS = ["cla" "ude", "anthr" "opic", "open" "ai", "co" "dex", "gem" "ini", "cop" "ilot"]


def _tree(p: Path) -> ast.AST:
    return ast.parse(p.read_text(encoding="utf-8"), filename=str(p))


def _imports(tree: ast.AST) -> list[str]:
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            out += [a.name for a in node.names]
        elif isinstance(node, ast.ImportFrom):
            out.append(node.module or "")
    return out


def test_sources_found():
    names = {p.relative_to(CORE).as_posix() for p in SOURCES}
    assert {"prom.py", "safety.py", "scope.py", "traffic/__init__.py", "traffic/check.py",
            "replies.py", "timing.py", "files.py", "__init__.py"} <= names


def test_no_forbidden_imports():
    bad = [(p.name, m) for p in SOURCES for m in _imports(_tree(p))
           if m in FORBIDDEN_IMPORTS or any(m.startswith(f + ".") for f in FORBIDDEN_IMPORTS)]
    assert bad == []


def test_only_prom_imports_requests():
    users = [p.name for p in SOURCES if any(m == "requests" or m.startswith("requests.")
                                            for m in _imports(_tree(p)))]
    assert users == ["prom.py"]


def test_pure_modules_do_not_import_the_client():
    traffic = sorted(p.relative_to(CORE).as_posix() for p in (CORE / "traffic").glob("*.py"))
    for name in (*traffic, "scope.py", "timing.py", "replies.py", "safety.py", "files.py"):
        mods = _imports(_tree(CORE / name))
        assert "detectors.core.prom" not in mods, name


def _verb_problems(p: Path) -> list[str]:
    problems = []
    for node in ast.walk(_tree(p)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            attr = node.func.attr
            base = node.func.value.id if isinstance(node.func.value, ast.Name) else None
            if attr in WRITE_HTTP_ATTRS:
                problems.append(f"{p.name}:{node.lineno} .{attr}()")
            if attr in PROCESS_CALLS:
                problems.append(f"{p.name}:{node.lineno} .{attr}()")
            if (base, attr) in SLEEPS or attr == "sleep":
                problems.append(f"{p.name}:{node.lineno} {base}.{attr}()")
            if attr == "request" and node.args and isinstance(node.args[0], ast.Constant) \
                    and str(node.args[0].value).upper() in WRITE_HTTP_VERBS:
                problems.append(f"{p.name}:{node.lineno} .request()")
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value in WRITE_HTTP_VERBS:
                problems.append(f"{p.name}:{node.lineno} verb literal {node.value!r}")
            if node.value.split(" ")[0] in {"kub" "ectl", "o" "c", "g" "h", "cr" "ontab"}:
                problems.append(f"{p.name}:{node.lineno} program name {node.value!r}")
    return problems


def test_no_write_verbs_no_processes_no_sleep():
    problems = [x for p in SOURCES for x in _verb_problems(p)]
    assert problems == [], problems


def test_no_agent_product_names_anywhere_in_core():
    hits = []
    for p in ALL_FILES:
        text = p.read_text(encoding="utf-8", errors="ignore").lower()
        hits += [f"{p.relative_to(CORE)}: {w}" for w in PRODUCT_WORDS if w in text]
    assert hits == []


def _write_problems(p: Path) -> list[str]:
    problems = []
    for node in ast.walk(_tree(p)):
        if not isinstance(node, ast.Call):
            continue
        f = node.func
        name = f.attr if isinstance(f, ast.Attribute) else f.id if isinstance(f, ast.Name) else ""
        if name in {"write_text", "write_bytes", "replace", "rename", "mkstemp", "unlink"} \
                and isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) \
                and f.value.id in {"os", "tempfile", "shutil"}:
            problems.append(f"{p.name}:{node.lineno} {f.value.id}.{name}")
        if name in {"write_text", "write_bytes"}:
            problems.append(f"{p.name}:{node.lineno} .{name}()")
        if name == "open":
            mode = node.args[1] if len(node.args) > 1 else next(
                (k.value for k in node.keywords if k.arg == "mode"), None)
            if isinstance(mode, ast.Constant) and re.search(r"[wax+]", str(mode.value)):
                problems.append(f"{p.name}:{node.lineno} open({mode.value!r})")
    return problems


def test_every_write_goes_through_files_py():
    problems = [x for p in SOURCES if p.name != "files.py" for x in _write_problems(p)]
    assert problems == [], problems


def test_the_scanners_catch_known_bad_code(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text(
        "import requests, time, os\n"
        "requests.post('https://x')\n"
        "s = requests.Session(); s.delete('https://x')\n"
        "time.sleep(1)\n"
        "os.system('ls')\n"
        "m = 'PUT'\n"
        "open('x', 'w').write('y')\n"
        "os.replace('a', 'b')\n"
        "from pathlib import Path; Path('x').write_text('y')\n")
    verbs = _verb_problems(bad)
    assert len([v for v in verbs if ".post()" in v or ".delete()" in v]) == 2
    assert any("sleep" in v for v in verbs) and any(".system()" in v for v in verbs)
    assert any("'PUT'" in v for v in verbs)
    writes = _write_problems(bad)
    assert len(writes) == 3, writes


def test_no_scheduling_words_in_code():
    for p in SOURCES:
        code = "\n".join(l for l in p.read_text(encoding="utf-8").splitlines()
                         if not l.strip().startswith("#"))
        assert "while True" not in code, p.name
        assert "threading.Timer" not in code, p.name

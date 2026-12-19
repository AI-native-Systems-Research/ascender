"""Safety scans over everything under detectors/ (plan Phase 1 step 2, A10, A11).

Each scan finds its files by glob, never by a fixed path, so it keeps
working when code moves into detectors/core/, detectors/rule_pack/ and so on.
Each scan also proves it looked at something: a minimum file count, and the
three tools' main files must be in the scanned set. A scan that checks
nothing must fail, not pass.

The five scans:

1. HTTP writes: no POST/PUT/PATCH/DELETE call or verb literal.
2. Other programs (A10): no subprocess, os.system/exec/spawn/fork, pty,
   multiprocessing, eval/exec/compile/__import__, shell=True.
3. Imports: only an allowed list (the stdlib modules the tools use today,
   `requests`, `yaml`, and the detectors' own modules). Kubernetes clients and
   other HTTP clients are banned by name, whatever the allowed list says.
4. Schedulers (A10): no sched, threading.Timer, signal.alarm, event-loop
   timers, cron or `at` strings, CronJob/systemd/launchd strings, no
   `while True`, and no sleep inside a while loop.
5. Agent product names (A10): in every file under detectors/, including
   each AGENT.md, and in the file paths themselves. Also in the three
   detector skills, which sit in skills/llm-d-*/SKILL.md (a skill's folder
   must hold a hyphen, a package folder cannot).

`tests/` folders are not scanned: they hold the ban lists and the bad
examples on purpose. `__pycache__` and hidden folders (.venv) are skipped.

There is no list of known violations: every finding fails the run. The
last one (the adapters/ host glue) went with the adapters/ folders in
Phase 1 step 14.
"""
from __future__ import annotations

import ast
import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
DETECTORS = ROOT / "detectors"

# Each tool's main file and its entry point, by path under detectors/. A
# scan that does not read all of them fails: a moved file must be named
# here again, never silently left out.
MAIN_FILES = {"rule_pack/run_rules.py", "rule_pack/__main__.py",
              "peer_group/peer_group.py", "peer_group/__main__.py",
              "headroom/headroom.py", "headroom/__main__.py",
              "core/prom.py", "core/safety.py"}
MIN_PY_FILES = 30        # 37 today
MIN_ALL_FILES = 55       # 67 today


# --------------------------------------------------------------------------- #
# File discovery
# --------------------------------------------------------------------------- #

def _skipped(rel: Path) -> bool:
    return any(part == "tests" or part == "__pycache__" or part.startswith(".")
               for part in rel.parts)


def detector_files(root: Path = DETECTORS) -> list[Path]:
    return sorted(p for p in root.rglob("*")
                  if p.is_file() and not _skipped(p.relative_to(root)))


def detector_py_files(root: Path = DETECTORS) -> list[Path]:
    return [p for p in detector_files(root) if p.suffix == ".py"]


def _rel(path: Path) -> str:
    try:
        return path.relative_to(DETECTORS).as_posix()
    except ValueError:
        return path.name


def _imports(tree: ast.AST):
    """Yield (lineno, dotted name) for every import, with `from a import b`
    giving both `a` and `a.b` candidates as one tuple."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield node.lineno, alias.name, ()
        elif isinstance(node, ast.ImportFrom):
            if node.level:  # relative import: always inside the package
                continue
            yield node.lineno, node.module or "", tuple(a.name for a in node.names)


def _owner(func: ast.AST) -> str:
    """`os.system` -> 'os'; `a.b.c` -> 'b'; anything else -> ''."""
    if isinstance(func, ast.Attribute):
        base = func.value
        if isinstance(base, ast.Name):
            return base.id
        if isinstance(base, ast.Attribute):
            return base.attr
    return ""


def _parse(path: Path) -> ast.AST:
    return ast.parse(path.read_text(encoding="utf-8"), filename=str(path))


# --------------------------------------------------------------------------- #
# Scan 1: HTTP writes
# --------------------------------------------------------------------------- #

WRITE_HTTP_ATTRS = {"post", "put", "patch", "delete"}
WRITE_HTTP_VERBS = {"POST", "PUT", "PATCH", "DELETE"}


def http_write_findings(path: Path) -> list[str]:
    out = []
    for node in ast.walk(_parse(path)):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            name = node.func.attr
            if name in WRITE_HTTP_ATTRS:
                out.append(f"{_rel(path)}:{node.lineno}: .{name}() call")
            if name == "request" and node.args and isinstance(node.args[0], ast.Constant) \
                    and str(node.args[0].value).upper() in WRITE_HTTP_VERBS:
                out.append(f"{_rel(path)}:{node.lineno}: .request({node.args[0].value!r})")
        if isinstance(node, ast.keyword) and node.arg == "method" \
                and isinstance(node.value, ast.Constant) \
                and str(node.value.value).upper() in WRITE_HTTP_VERBS:
            out.append(f"{_rel(path)}:{node.value.lineno}: method={node.value.value!r}")
        if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                and node.value.strip().upper() in WRITE_HTTP_VERBS:
            out.append(f"{_rel(path)}:{node.lineno}: HTTP write verb literal {node.value!r}")
    return out


# --------------------------------------------------------------------------- #
# Scan 2: starting another program, or running generated code (A10)
# --------------------------------------------------------------------------- #

PROCESS_MODULES = {"subprocess", "pty", "multiprocessing", "popen2", "commands", "ctypes"}
OS_PROCESS_ATTRS = {"system", "popen", "fork", "forkpty", "startfile",
                    "execl", "execle", "execlp", "execlpe", "execv", "execve", "execvp", "execvpe",
                    "spawnl", "spawnle", "spawnlp", "spawnlpe", "spawnv", "spawnve", "spawnvp",
                    "spawnvpe", "posix_spawn", "posix_spawnp"}
ANY_OWNER_PROCESS_ATTRS = {"create_subprocess_exec", "create_subprocess_shell",
                           "ProcessPoolExecutor", "Popen"}
EXEC_BUILTINS = {"eval", "exec", "compile", "__import__"}


def process_findings(path: Path) -> list[str]:
    tree = _parse(path)
    out = []
    for lineno, mod, names in _imports(tree):
        if mod.split(".")[0] in PROCESS_MODULES:
            out.append(f"{_rel(path)}:{lineno}: imports {mod}")
        if mod == "os" and set(names) & OS_PROCESS_ATTRS:
            out.append(f"{_rel(path)}:{lineno}: from os import {sorted(set(names) & OS_PROCESS_ATTRS)}")
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            if _owner(node) == "os" and node.attr in OS_PROCESS_ATTRS:
                out.append(f"{_rel(path)}:{node.lineno}: os.{node.attr}")
            if node.attr in ANY_OWNER_PROCESS_ATTRS:
                out.append(f"{_rel(path)}:{node.lineno}: .{node.attr}")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) \
                and node.func.id in EXEC_BUILTINS:
            out.append(f"{_rel(path)}:{node.lineno}: {node.func.id}()")
        if isinstance(node, ast.keyword) and node.arg == "shell" \
                and isinstance(node.value, ast.Constant) and node.value.value is True:
            out.append(f"{_rel(path)}:{node.value.lineno}: shell=True")
    return out


# --------------------------------------------------------------------------- #
# Scan 3: imports outside the allowed list (A11: the Kubernetes ban covers all)
# --------------------------------------------------------------------------- #

# Exactly the stdlib modules the three tools import today. Adding one is a
# deliberate edit here, reviewed like any other safety change.
ALLOWED_STDLIB = {
    "__future__", "argparse", "ast", "concurrent.futures", "dataclasses", "datetime",
    "fcntl", "fnmatch", "gzip", "hashlib", "importlib.util", "json", "logging", "math",
    "os", "pathlib", "re", "sqlite3", "statistics", "string", "sys", "time", "tomllib",
    "typing", "urllib.parse",
    # Added for detectors/core: tempfile for temp-then-rename writes, threading for
    # locks only. threading.Timer is still banned by the scheduler scan.
    "tempfile", "threading",
    # contextlib for files.atomic_open's @contextmanager only (#203).
    "contextlib",
}
ALLOWED_THIRD_PARTY = {"requests", "yaml"}
# Banned by name. Checked first, so no allowed or local name can let one in.
BANNED_IMPORTS = {
    "kubernetes", "kubernetes_asyncio", "openshift", "httpx", "urllib3", "http",
    "http.client", "aiohttp", "urllib.request", "socket", "ssl", "ftplib", "smtplib",
    "telnetlib", "xmlrpc", "websocket", "websockets", "grpc", "boto3", "openai",
    "anthropic", "litellm", "langchain", "transformers", "vllm",
}


def _local_modules(root: Path = DETECTORS) -> set[str]:
    """Names the detectors' own code can import: each .py stem and each folder
    that holds .py files, wherever they live under detectors/."""
    names = {"detectors"}
    for p in detector_py_files(root):
        names.add(p.stem)
        names.update(part for part in p.relative_to(root).parent.parts)
    return names - BANNED_IMPORTS - PROCESS_MODULES


def _under(name: str, allowed: set[str]) -> bool:
    return any(name == a or name.startswith(a + ".") for a in allowed)


def import_findings(path: Path, local: set[str] | None = None) -> list[str]:
    local = _local_modules() if local is None else local
    ok = ALLOWED_STDLIB | ALLOWED_THIRD_PARTY
    out = []
    for lineno, mod, names in _imports(_parse(path)):
        full = [mod] if not names else [f"{mod}.{n}" for n in names]
        if _under(mod, BANNED_IMPORTS) or any(_under(f, BANNED_IMPORTS) for f in full):
            out.append(f"{_rel(path)}:{lineno}: banned import {mod}")
            continue
        if mod.split(".")[0] in local:
            continue
        if _under(mod, ok) or (names and all(_under(f, ok) for f in full)):
            continue
        out.append(f"{_rel(path)}:{lineno}: import {mod} is not on the allowed list")
    # Dynamic imports dodge the list.
    for node in ast.walk(_parse(path)):
        if isinstance(node, ast.Attribute) and node.attr == "import_module":
            out.append(f"{_rel(path)}:{node.lineno}: importlib.import_module")
    return out


# --------------------------------------------------------------------------- #
# Scan 4: schedulers (A10)
# --------------------------------------------------------------------------- #

SCHED_MODULES = {"sched", "apscheduler", "croniter", "crontab", "schedule", "watchdog",
                 "celery", "rq", "asyncio"}
SCHED_ATTRS_BY_OWNER = {("threading", "Timer"), ("sched", "scheduler"),
                        ("signal", "alarm"), ("signal", "setitimer"),
                        ("schedule", "every")}
SCHED_ATTRS_ANY = {"call_later", "call_at", "Timer", "BackgroundScheduler",
                   "BlockingScheduler", "enterabs"}
CRON_EXPR = re.compile(r"^(?=.*\*)[\d*/,\-]+(?:\s+[\d*/,\-A-Za-z]+){4,5}$")
SCHED_STRINGS = re.compile(
    r"^\s*(?:crontab|atq|atrm|systemctl|launchctl|schtasks)\s"
    r"|\bCronJob\b|OnCalendar=|StartCalendarInterval|StartInterval|LaunchAgents"
    r"|/etc/cron|\bcrontab\s+-[elr]\b")
# Whole-string only (a Python string, or a quoted value in a config file):
# an `at` job time, or a cron macro. Prose like "at 3,600 they are" is not one.
WHOLE_SCHED_STRINGS = re.compile(
    r"^at\s+(?:now|noon|midnight|teatime|\d{1,2}:\d{2}|\d{1,2}\s*[ap]m)\b"
    r"|^@(?:yearly|annually|monthly|weekly|daily|midnight|hourly|reboot)$")
QUOTED = re.compile(r"""["']([^"'\n]+)["']""")
CONFIG_SUFFIXES = {".yaml", ".yml", ".toml", ".json", ".ini", ".cfg", ".sh", ".sql"}


def _is_sleep(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and (
        (isinstance(node.func, ast.Attribute) and node.func.attr == "sleep")
        or (isinstance(node.func, ast.Name) and node.func.id == "sleep"))


def _sched_string(text: str) -> bool:
    s = text.strip()
    return bool(CRON_EXPR.match(s) or WHOLE_SCHED_STRINGS.match(s) or SCHED_STRINGS.search(s))


def scheduler_findings(path: Path) -> list[str]:
    if path.suffix != ".py":
        out = []
        for n, line in enumerate(path.read_text(encoding="utf-8", errors="replace")
                                 .splitlines(), 1):
            values = QUOTED.findall(line)
            if ":" in line:
                values.append(line.split(":", 1)[1])
            if SCHED_STRINGS.search(line) or any(
                    CRON_EXPR.match(v.strip()) or WHOLE_SCHED_STRINGS.match(v.strip())
                    for v in values):
                out.append(f"{_rel(path)}:{n}: scheduler string {line.strip()[:80]!r}")
        return out
    tree = _parse(path)
    out = []
    for lineno, mod, names in _imports(tree):
        if mod.split(".")[0] in SCHED_MODULES:
            out.append(f"{_rel(path)}:{lineno}: imports {mod}")
        if mod == "threading" and "Timer" in names:
            out.append(f"{_rel(path)}:{lineno}: from threading import Timer")
    for node in ast.walk(tree):
        if isinstance(node, ast.Attribute):
            if (_owner(node), node.attr) in SCHED_ATTRS_BY_OWNER or node.attr in SCHED_ATTRS_ANY:
                out.append(f"{_rel(path)}:{node.lineno}: {_owner(node) or '?'}.{node.attr}")
        if isinstance(node, ast.While):
            if isinstance(node.test, ast.Constant) and node.test.value:
                out.append(f"{_rel(path)}:{node.lineno}: unbounded `while True` loop")
            if any(_is_sleep(n) for n in ast.walk(node)):
                out.append(f"{_rel(path)}:{node.lineno}: sleep inside a while loop")
        if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                and _sched_string(node.value):
            out.append(f"{_rel(path)}:{node.lineno}: scheduler string {node.value[:60]!r}")
    return out


# --------------------------------------------------------------------------- #
# Scan 5: agent product names (A10), in every file and every path
# --------------------------------------------------------------------------- #

# The union of the tools' own lists (rule-pack test_safety.py and
# test_agent_md.py, peer-group test_skill_md.py, headroom test_constraints.py).
PRODUCT_WORDS = ("claude", "anthropic", "openai", "codex", "copilot", "gemini",
                 "langchain", "chatgpt")
PRODUCT_RE = re.compile(r"(?i:" + "|".join(PRODUCT_WORDS) + r"|(?<![a-z])gpt(?![a-z]))"
                        r"|\.cursor[/\\]|\.cursorrules")
# "cursor" is also a sqlite word, so in Python it is matched only as the
# host's folder; in prose a capitalised "Cursor" is the product.
PROSE_ONLY_RE = re.compile(r"\bCursor\b")


def product_findings(path: Path, root: Path = DETECTORS) -> list[str]:
    out = []
    rel = path.relative_to(root).as_posix()
    if PRODUCT_RE.search(rel):
        out.append(f"{rel}: product name in the path ({PRODUCT_RE.search(rel).group(0)})")
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeDecodeError:
        return out + [f"{rel}: not text, cannot be scanned"]
    for n, line in enumerate(text.splitlines(), 1):
        hits = [m.group(0) for m in PRODUCT_RE.finditer(line)]
        if path.suffix != ".py":
            hits += [m.group(0) for m in PROSE_ONLY_RE.finditer(line)]
        for h in hits:
            out.append(f"{rel}:{n}: product name {h!r}")
    return out


SCANS = {
    "http_writes": (http_write_findings, detector_py_files),
    "process": (process_findings, detector_py_files),
    "imports": (import_findings, detector_py_files),
    "scheduler": (scheduler_findings,
                  lambda: [p for p in detector_files()
                           if p.suffix == ".py" or p.suffix in CONFIG_SUFFIXES]),
    "products": (product_findings, detector_files),
}


def _run(scan: str) -> list[str]:
    find, files = SCANS[scan]
    return [f for p in files() for f in find(p)]


# --------------------------------------------------------------------------- #
# Each scan scans something
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("scan", sorted(SCANS))
def test_scan_covers_the_detectors(scan):
    files = SCANS[scan][1]()
    minimum = MIN_ALL_FILES if scan == "products" else MIN_PY_FILES
    assert len(files) >= minimum, f"{scan}: only {len(files)} files found under {DETECTORS}"
    names = {p.relative_to(DETECTORS).as_posix() for p in files}
    assert MAIN_FILES <= names, f"{scan}: main files not scanned: {MAIN_FILES - names}"
    assert not [p for p in files if _skipped(p.relative_to(DETECTORS))]


def test_product_scan_reads_the_agent_files():
    names = [p.name for p in SCANS["products"][1]()]
    assert names.count("AGENT.md") >= 3, names


DETECTOR_SKILLS = ("llm-d-rule-pack", "llm-d-peer-group", "llm-d-headroom")


def test_product_scan_passes_on_the_detector_skills():
    """The detector skills live outside detectors/, so the scan reads them
    by name. A missing one fails: a moved skill must be named here again."""
    files = [ROOT / "skills" / name / "SKILL.md" for name in DETECTOR_SKILLS]
    assert all(p.is_file() for p in files), files
    assert [f for p in files for f in product_findings(p, root=ROOT)] == []


def test_discovery_follows_moves(tmp_path):
    """A file in a new folder such as core/ is found; tests/ and caches are not."""
    for rel in ("core/prom.py", "rule_pack/run.py", "core/tests/test_x.py",
                "core/__pycache__/x.py", ".venv/lib/x.py", "core/SKILL.md"):
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_text("x = 1\n")
    assert {p.relative_to(tmp_path).as_posix() for p in detector_py_files(tmp_path)} == \
        {"core/prom.py", "rule_pack/run.py"}
    assert "core/SKILL.md" in {p.relative_to(tmp_path).as_posix()
                               for p in detector_files(tmp_path)}
    assert {"core", "prom", "rule_pack", "run"} <= _local_modules(tmp_path)


# --------------------------------------------------------------------------- #
# The scans pass on today's code
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("scan", sorted(SCANS))
def test_no_violations(scan):
    problems = _run(scan)
    assert problems == [], "\n".join(problems)


# --------------------------------------------------------------------------- #
# Each scanner catches known bad code
# --------------------------------------------------------------------------- #

def _write(tmp_path: Path, name: str, text: str) -> Path:
    p = tmp_path / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def test_http_write_scan_catches_known_bad(tmp_path):
    bad = _write(tmp_path, "bad.py",
                 "import requests\n"
                 "requests.post('https://x')\n"
                 "s = requests.Session(); s.put('https://x'); s.patch('u'); s.delete('u')\n"
                 "s.request('POST', 'https://x')\n"
                 "requests.request(method='delete', url='u')\n"
                 "m = 'PUT'\n")
    found = http_write_findings(bad)
    assert len([f for f in found if "() call" in f]) == 4
    assert any(".request('POST')" in f for f in found)
    assert any("method='delete'" in f for f in found)
    assert any("'PUT'" in f for f in found)
    good = _write(tmp_path, "good.py", "import requests\nrequests.get('u')\n"
                  "q = 'DELETE FROM t WHERE x = 1'\n")
    assert http_write_findings(good) == []


def test_process_scan_catches_known_bad(tmp_path):
    bad = _write(tmp_path, "bad.py",
                 "import subprocess\nimport os\nfrom multiprocessing import Pool\n"
                 "import pty\nfrom os import system\n"
                 "subprocess.run(['kubectl', 'get', 'pods'])\n"
                 "os.system('ls')\nos.execvp('ls', ['ls'])\nos.fork()\n"
                 "eval('1')\nexec('x=1')\n__import__('os')\n"
                 "f(cmd, shell=True)\n"
                 "import concurrent.futures as cf\ncf.ProcessPoolExecutor()\n")
    found = "\n".join(process_findings(bad))
    for needle in ("imports subprocess", "imports multiprocessing", "imports pty",
                   "from os import", "os.system", "os.execvp", "os.fork", "eval()",
                   "exec()", "__import__()", "shell=True", ".ProcessPoolExecutor"):
        assert needle in found, needle
    good = _write(tmp_path, "good.py", "import os, re\nos.environ.get('X')\n"
                  "re.compile('x')\nos.path.join('a', 'b')\n")
    assert process_findings(good) == []


def test_import_scan_catches_known_bad(tmp_path):
    bad = _write(tmp_path, "bad.py",
                 "import kubernetes\nfrom kubernetes import client\nimport httpx\n"
                 "import urllib3\nimport http.client\nfrom http import client\n"
                 "import aiohttp\nimport urllib.request\nfrom urllib import request\n"
                 "import socket\nimport numpy\nimport importlib\n"
                 "importlib.import_module('x')\nfrom importlib import import_module\n")
    found = import_findings(bad, local=set())
    assert len([f for f in found if "banned import" in f]) == 10, found
    assert any("import numpy is not on the allowed list" in f for f in found)
    assert any("import importlib is not" in f for f in found)
    assert any("importlib.import_module" in f for f in found)
    assert len([f for f in found if ":14:" in f]) == 1  # from importlib import import_module
    # A local module named like a banned one does not let it in.
    assert import_findings(_write(tmp_path, "b2.py", "import socket\n"),
                           local={"socket"}) != []
    good = _write(tmp_path, "good.py",
                  "from __future__ import annotations\nimport requests, yaml, json\n"
                  "from urllib.parse import urlparse\nimport importlib.util\n"
                  "from . import sibling\nfrom core.prom import Client\n")
    assert import_findings(good, local={"core"}) == []


def test_scheduler_scan_catches_known_bad(tmp_path):
    bad = _write(tmp_path, "bad.py",
                 "import sched\nimport threading\nimport time\nimport signal\n"
                 "from threading import Timer\n"
                 "s = sched.scheduler(time.time, time.sleep)\n"
                 "threading.Timer(60, f).start()\n"
                 "signal.alarm(5)\n"
                 "while True:\n    f()\n"
                 "while ok:\n    time.sleep(60)\n"
                 "SPEC = '*/5 * * * *'\n"
                 "CMD = 'crontab -l'\n"
                 "AT = 'at 10:00'\n"
                 "KIND = 'CronJob'\n")
    found = "\n".join(scheduler_findings(bad))
    for needle in ("imports sched", "from threading import Timer", "sched.scheduler",
                   "threading.Timer", "signal.alarm", "unbounded `while True`",
                   "sleep inside a while loop", "'*/5 * * * *'", "'crontab -l'",
                   "'at 10:00'", "'CronJob'"):
        assert needle in found, needle
    cfg = _write(tmp_path, "job.yaml", "kind: CronJob\nschedule: \"0 3 * * *\"\n"
                 "when: 'at 10:00'\nnote: >\n  at 3,600 they are 0.72x\n")
    assert len(scheduler_findings(cfg)) == 3
    good = _write(tmp_path, "good.py",
                  '"""No cron, no timer, at least one run. Never schedules itself."""\n'
                  "import time\nfor i in range(3):\n    time.sleep(0.1)\n"
                  "Q = 'rate(x[5m]) * 2'\n")
    assert scheduler_findings(good) == []


def test_product_scan_catches_known_bad(tmp_path):
    words = ["Claude", "ANTHROPIC_API_KEY", "OPENAI_BASE_URL", "codex", "GitHub Copilot",
             "Gemini", "LangChain", "ChatGPT", "gpt-4", "see .cursor/rules"]
    bad = _write(tmp_path, "SKILL.md", "\n".join(words) + "\nWorks in Cursor.\n")
    found = product_findings(bad, root=tmp_path)
    assert len(found) == len(words) + 1, found
    assert product_findings(_write(tmp_path, "claude/x.txt", "fine\n"), root=tmp_path) != []
    py = _write(tmp_path, "ok.py", "cur = conn.cursor()\nCursor = sqlite3.Cursor\n"
                "gpu = 'nvidia'\nAPI = 'openapi'\n")
    assert product_findings(py, root=tmp_path) == []

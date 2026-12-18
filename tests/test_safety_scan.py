"""Safety is tested, not just written down.

1. Scan the ascender/ source for write verbs: HTTP write methods, and any
   subprocess call to kubectl, oc or gh. One file may name kubectl: the
   collector's allow-list, ascender/collect/kube.py (Phase 2, A7). Its own
   tests (tests/test_collect.py) prove it refuses everything but `get` and
   `logs` on the named types and namespaces.
2. Run the recorder against a fake Prometheus (no network) and scan every
   file it wrote for secret-looking strings.
"""
from __future__ import annotations

import ast
import json
import re
from datetime import date
from pathlib import Path

import pytest

from ascender.recorder import prom, record
from ascender.recorder.model import Question, to_json

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "ascender"

WRITE_HTTP_ATTRS = {"post", "put", "patch", "delete"}
WRITE_HTTP_VERBS = {"POST", "PUT", "PATCH", "DELETE"}
CLUSTER_CLIS = {"kubectl", "oc", "gh"}
PROCESS_CALLS = {"run", "call", "check_call", "check_output", "Popen", "system", "popen",
                 "spawnl", "spawnlp", "spawnv", "spawnvp", "execv", "execvp", "execl", "execlp"}


def _sources():
    files = sorted(SRC.rglob("*.py"))
    assert files, "no source found"
    return files


def _first_word(node: ast.AST) -> str | None:
    if isinstance(node, (ast.List, ast.Tuple)) and node.elts:
        node = node.elts[0]
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        words = node.value.strip().split()
        return Path(words[0]).name if words else None
    return None


#: The files that may name a cluster CLI, and the one name each may use.
#: Phase 6: github.py may name `gh`, the GitHub CLI, for filing one issue the
#: owner approved; it runs only `gh issue list` (the marker search) and `gh
#: issue create`, refuses when unattended, and no test runs the real one
#: (tests/test_phase6_actions.py pins all three).
#: Merge step 1: the investigation skill (copied from groundwork) names
#: kubectl in three files. capture_prom.py starts only `kubectl --context C -n
#: NS port-forward svc/S LOCAL:PORT` for --port-forward, in its own process
#: group, and stops only that group (tests/investigation/test_capture_prom.py,
#: test_safety_scan.py ALLOWED). doctor.py only looks kubectl up on PATH and
#: reports it (tool("kubectl") passes no arguments, so nothing runs).
CLI_ALLOWED = {"collect/kube.py": {"kubectl"}, "github.py": {"gh"},
               "investigation/capture_prom.py": {"kubectl"},
               "investigation/doctor.py": {"kubectl"}}

#: Network modules a file may import anyway: none. Since merge step 3,
#: capture_prom.py asks Prometheus only through the recorder's client
#: (ascender/recorder/prom.py: PromClient.send, GET only, one host, allowed
#: paths, no redirects), pinned below.
IMPORT_ALLOWED: dict[str, set[str]] = {}


def _rel(path: Path) -> str | None:
    try:
        return path.relative_to(SRC).as_posix()
    except ValueError:
        return None


def _allowed_clis(path: Path) -> set[str]:
    return CLI_ALLOWED.get(_rel(path), set())


def _findings(path: Path) -> list[str]:
    allowed = _allowed_clis(path)
    allowed_imports = IMPORT_ALLOWED.get(_rel(path), set())
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    out = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
            name = node.func.attr
            if name in WRITE_HTTP_ATTRS:
                out.append(f"{path}:{node.lineno}: .{name}() call")
            if name in PROCESS_CALLS and node.args and _first_word(node.args[0]) in CLUSTER_CLIS:
                out.append(f"{path}:{node.lineno}: runs {_first_word(node.args[0])}")
            if name == "request" and node.args and isinstance(node.args[0], ast.Constant) \
                    and str(node.args[0].value).upper() in WRITE_HTTP_VERBS:
                out.append(f"{path}:{node.lineno}: .request({node.args[0].value!r})")
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            if node.value in WRITE_HTTP_VERBS:
                out.append(f"{path}:{node.lineno}: HTTP write verb literal {node.value!r}")
            if node.value in CLUSTER_CLIS and node.value not in allowed:
                out.append(f"{path}:{node.lineno}: cluster CLI name {node.value!r}")
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            mods = [a.name for a in node.names] if isinstance(node, ast.Import) else [node.module or ""]
            for m in mods:
                if m in allowed_imports:
                    continue
                if m in {"http.client", "httpx", "aiohttp", "urllib3", "kubernetes"} \
                        or m.startswith("urllib.request"):
                    out.append(f"{path}:{node.lineno}: imports {m}")
    return out


def test_no_write_verbs_in_source():
    problems = [f for p in _sources() for f in _findings(p)]
    assert problems == [], "\n".join(problems)


def test_scanner_catches_known_bad(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text(
        "import requests, subprocess\n"
        "requests.post('https://x')\n"
        "s = requests.Session(); s.delete('https://x')\n"
        "subprocess.run(['kubectl', 'apply', '-f', 'x'])\n"
        "subprocess.check_output('oc get pods', shell=True)\n"
        "subprocess.run(['/usr/local/bin/gh', 'pr', 'merge'])\n"
        "m = 'PUT'\n")
    found = _findings(bad)
    assert len([f for f in found if ".post()" in f or ".delete()" in f]) == 2
    assert len([f for f in found if "runs " in f]) == 3
    assert any("'PUT'" in f for f in found)


def test_kubectl_is_caught_outside_the_collector(tmp_path):
    """Naming kubectl anywhere but collect/kube.py is still a finding, and
    kube.py may not name oc or gh."""
    elsewhere = tmp_path / "x.py"
    elsewhere.write_text("TOOL = 'kubectl'\n")
    assert any("'kubectl'" in f for f in _findings(elsewhere))
    kube = SRC / "collect" / "kube.py"
    assert kube.is_file()
    text = kube.read_text(encoding="utf-8")
    assert "'oc'" not in text and '"oc"' not in text and '"gh"' not in text
    assert _findings(kube) == []


def test_the_cli_allow_list_is_exactly_kubectl_in_the_collector_and_gh_in_github_py():
    """Pinned: nothing else may name a cluster CLI or the GitHub CLI, and
    github.py names no cluster CLI. The three investigation files may name
    kubectl only (see CLI_ALLOWED)."""
    assert CLI_ALLOWED == {"collect/kube.py": {"kubectl"}, "github.py": {"gh"},
                           "investigation/capture_prom.py": {"kubectl"},
                           "investigation/doctor.py": {"kubectl"}}
    assert IMPORT_ALLOWED == {}
    # capture_prom.py sends only through the recorder's client: every
    # .send( call names "GET" and the range path, it builds the client only
    # with recorder_prom.PromClient, and it imports no HTTP library at all.
    cap_path = SRC / "investigation" / "capture_prom.py"
    cap = cap_path.read_text(encoding="utf-8")
    tree = ast.parse(cap)
    sends = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and isinstance(n.func, ast.Attribute) and n.func.attr == "send"]
    assert sends, "capture_prom.py no longer sends through the recorder's client"
    for n in sends:
        assert isinstance(n.args[0], ast.Constant) and n.args[0].value == "GET", ast.dump(n)
        assert ast.unparse(n.args[1]) == "recorder_prom.PATH_RANGE", ast.dump(n)
    assert "from ascender.recorder import prom as recorder_prom" in cap
    mods = {a.name for n in ast.walk(tree) if isinstance(n, ast.Import) for a in n.names} | {
        n.module or "" for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert not mods & {"requests", "http.client", "urllib.request", "urllib3", "httpx",
                       "aiohttp", "http"}, mods
    assert "urlopen" not in cap and "method=" not in cap
    gh = SRC / "github.py"
    tree = ast.parse(gh.read_text(encoding="utf-8"))
    names = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
             and isinstance(n.value, str) and n.value in CLUSTER_CLIS}
    assert names == {"gh"}
    assert _findings(gh) == []
    elsewhere_gh = [p for p in _sources() if p != gh and any(
        isinstance(n, ast.Constant) and n.value == "gh"
        for n in ast.walk(ast.parse(p.read_text(encoding="utf-8"))))]
    assert elsewhere_gh == []


def test_only_prom_module_imports_requests():
    users = [p for p in _sources() if re.search(r"^\s*(import|from)\s+requests\b",
                                                p.read_text(encoding="utf-8"), re.M)]
    # Phase 8 (B11): promlocal.py downloads the pinned Prometheus from its GitHub
    # releases and asks the local copy on 127.0.0.1; it reads nothing else.
    assert [p.relative_to(SRC).as_posix() for p in users] == ["recorder/prom.py",
                                                              "rules/promlocal.py"]

# --------------------------------------------------------------------------- #
# Secret scan of everything the recorder writes
# --------------------------------------------------------------------------- #

FAKE_TOKEN = "sha256~ScanTestTokenAbCdEfGhIjKlMnOpQrStUvWxYz012345"

SECRET_PATTERNS = [
    re.compile(r"sha256~[A-Za-z0-9_\-]{20,}"),                    # OpenShift tokens
    re.compile(r"eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}"),   # JWTs
    re.compile(r"(?i)bearer\s+(?!\*\*\*)[A-Za-z0-9._~+/\-]{8,}"),  # "Bearer ***" is scrubbed
    re.compile(r"gh[pousr]_[A-Za-z0-9]{20,}"),
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"AKIA[0-9A-Z]{16}"),
]


class _Resp:
    def __init__(self, status, body):
        self.status_code, self._body, self.text = status, body, json.dumps(body)

    def json(self):
        return self._body


class _Session:
    def __init__(self):
        self.calls = 0

    def get(self, url, params=None, headers=None, **kw):
        self.calls += 1
        if url.endswith("/buildinfo"):
            return _Resp(200, {"status": "success", "data": {"version": "2.99.0"}})
        if params.get("query") == "echo(":
            # Server echoing the request headers back in its error text.
            return _Resp(400, {"status": "error", "error": f"bad query; headers were {headers}"})
        return _Resp(200, {"status": "success", "data": {"resultType": "vector",
                     "result": [{"metric": {}, "value": [0, "1"]}]}})

    def close(self):
        pass


@pytest.fixture
def recorded(tmp_path, monkeypatch):
    for name in prom.WRITE_CREDENTIAL_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    token = tmp_path / "token"
    token.write_text(FAKE_TOKEN)
    ws = tmp_path / "ws"
    (ws / "snapshots" / "2026-11-17").mkdir(parents=True)
    (ws / "cluster.yaml").write_text(
        f"cluster_id: c\nprometheus:\n  url: https://prom.example.test\n  token_file: {token}\n")
    qs = [Question(tool="rule_pack", label="a", query="sum(up)", kind="instant",
                   time="2026-11-17T23:59:59Z"),
          Question(tool="rule_pack", label="b", query="echo(", kind="instant",
                   time="2026-11-17T23:59:59Z")]
    (ws / "snapshots" / "2026-11-17" / "questions.jsonl").write_text(
        "".join(to_json(q) + "\n" for q in qs))

    def client():
        return prom.PromClient(prom.PromSettings(url="https://prom.example.test", token_file=token),
                               session=_Session())

    quiet = dict(pause_s=0, out=lambda s: None, sleep=lambda s: None)
    record.probe_retention(ws, client=client(), capture_date=date(2026, 11, 21), **quiet)
    record.record_day("2026-11-17", ws, client=client(), **quiet)
    return ws


def test_no_secrets_in_snapshot_outputs(recorded):
    files = [p for p in (recorded / "snapshots").rglob("*") if p.is_file()]
    assert len(files) >= 6
    hits = []
    for p in files:
        text = p.read_text(encoding="utf-8", errors="replace")
        assert FAKE_TOKEN not in text
        hits += [f"{p}: {pat.pattern}" for pat in SECRET_PATTERNS if pat.search(text)]
    assert hits == [], "\n".join(hits)


# --------------------------------------------------------------------------- #
# Which ascender files may start other programs (Phase 1 step 6)
# --------------------------------------------------------------------------- #

# The recorder runs each detector's offline --dry-run; `ascender detect` runs
# each detector once per pool. Both only start `python` on a detector file.
# The collector starts kubectl, through one checked function (Phase 2, A7).
# Phase 8 (B11): the rule replay starts the pinned local prometheus and
# promtool, by full path, from the tools folder (tests/test_phase8_promlocal.py).
# Phase 4: the investigation runtime's launch and status only (launcher.py;
# merge step 4: every other investigation tool is a function call, and
# tests/test_runtime_boundary.py pins it), and git for code checkouts only
# (checkouts.py).
# Phase 6: the GitHub CLI, for filing an approved issue (github.py: only `gh issue
# list` and `gh issue create`, never unattended; tests/test_phase6_actions.py).
# Merge step 1: the investigation skill, copied from groundwork. Each file and
# what it starts:
#   _config.py, collect_spotlights.py, validate_answer.py: git (read-only
#     lookups, with a timeout)
#   doctor.py: `git --version` (kubectl and npx are only looked up on PATH)
#   capture_prom.py: kubectl port-forward (see CLI_ALLOWED)
#   runtime/procid.py: ps, read-only, to read start times (identity)
#   runtime/supervisor.py: the runtime's own supervisor and the engine a
#     go approved (tests/investigation/test_runtime_*.py)
#   runtime/results.py: the answer validator
#   runtime/adapters/spotlights_static.py: the engine's
#     dry run / doctor check before a launch
# Stopping what they start goes through procid's identity checks; the kill
# scan below holds them to groundwork's ALLOWED lines.
INVESTIGATION_STARTERS = {
    "investigation/_config.py", "investigation/collect_spotlights.py",
    "investigation/validate_answer.py", "investigation/doctor.py",
    "investigation/capture_prom.py",
    "investigation/runtime/procid.py", "investigation/runtime/supervisor.py",
    "investigation/runtime/results.py",
    "investigation/runtime/adapters/spotlights_static.py"}
#: notify.py (findings guide design, owner 2026-11-25, "Telling you") runs
#: the owner's own notify command from cluster.yaml, once per decision that
#: starts waiting: an argv list, no shell, no input, a timeout (subprocess.run
#: stops it by its own handle), and never a shell, kubectl, the GitHub CLI or
#: ascender itself (tests/test_notify.py pins each).
#: sim/facts.py runs the pinned BLIS binary (`blis version`, `blis fields`,
#: `blis router-configs`, and `blis catalog resolve` for the pool twin,
#: sim/twin.py), only after its sha256 matched the lock: an argv
#: list, no shell, a timeout, and subprocess.run stops it by its own handle
#: (tests/test_sim_facts.py, with a fake blis). sim/runcheck.py runs that
#: binary's `blis run --check` the same way, after the same sha256 check
#: (tests/investigation/test_sim_check.py, with a fake blis). sim/blisrun.py
#: runs that binary's `blis run` on the pool twin (`ascender sim check`), one
#: process at a time after the same sha256 check: an argv list, no shell,
#: a timeout, and it kills only the process it started, through its own
#: Popen handle (tests/test_sim_check_run.py, with a fake blis).
#: sim/front.py runs that binary's `blis front` on a sweep's Results (#209,
#: phase 6) the same way: after the same sha256 check, an argv list, no
#: shell, a timeout, and it kills only the process it started, through its
#: own Popen handle (tests/test_sim_sweep.py, with a fake blis).
#: sim/install.py (`ascender sim install`, #209) runs the lock's Go build of
#: the pinned BLIS commit (`go` with the lock's args: an argv list, no
#: shell, a timeout, stopped only through its own Popen handle), then the
#: new binary's `blis version --json` through sim/facts.py. Git goes
#: through checkouts.py only. Attended only (tests/test_sim_install.py,
#: with a fake go and a local git repo).
#: ui/helper.py runs the owner's own helper bot command from cluster.yaml
#: (guide.helper_command), once per question the owner asks in the page: an
#: argv list checked as the notify command is, no shell, no input, with
#: ASCENDER_UNATTENDED=1 so it can record no choice, one at a time, and
#: stopped after a timeout through its own handle (tests/test_ui_helper.py).
PROGRAM_STARTERS = {"recorder/lists.py", "detect.py", "collect/kube.py", "rules/promlocal.py",
                    "launcher.py", "checkouts.py", "github.py",
                    "notify.py", "ui/helper.py", "sim/facts.py",
                    "sim/runcheck.py", "sim/blisrun.py", "sim/front.py",
                    "sim/install.py"} | INVESTIGATION_STARTERS


def test_only_known_files_start_programs():
    scanned = {p.relative_to(SRC).as_posix() for p in _sources()}
    assert "detect.py" in scanned            # the per-pool runner is scanned
    starters = set()
    for p in _sources():
        tree = ast.parse(p.read_text(encoding="utf-8"), filename=str(p))
        for node in ast.walk(tree):
            mods = ([a.name for a in node.names] if isinstance(node, ast.Import) else
                    [node.module or ""] if isinstance(node, ast.ImportFrom) else [])
            if any(m in {"subprocess", "pty", "multiprocessing"} for m in mods):
                starters.add(p.relative_to(SRC).as_posix())
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
                    and isinstance(node.func.value, ast.Name) and node.func.value.id == "os" \
                    and (node.func.attr in {"system", "popen", "fork"}
                         or node.func.attr.startswith(("exec", "spawn"))):
                starters.add(p.relative_to(SRC).as_posix())
    assert starters == PROGRAM_STARTERS


# Code may stop only a program it started, through that program's own handle
# (proc.terminate(), proc.kill()). It may never kill by pid or by name, nor
# list the machine's processes to pick what to kill: a Phase 4 test fake once
# killed every process whose command line held the letter "w", the agent and
# the owner's apps with it. Runs groundwork launched are stopped through
# groundwork's identity-checked stop (tests/phase4_fakes.py stop_recorded_runs).
KILL_PATTERNS = [
    re.compile(r"\bos\.kill(pg)?\s*\("),
    re.compile(r"\b(pkill|killall)\b"),
    re.compile(r"""["']ps["']"""),
]


def _kill_findings(path: Path) -> list[str]:
    return [f"{path}:{n}: {line.strip()}"
            for n, line in enumerate(path.read_text().splitlines(), 1)
            if any(p.search(line) for p in KILL_PATTERNS)]


#: Groundwork's own scan (merge step 1). Its ALLOWED names, file by file and
#: line by line, each spot in the investigation code and tests that signals by
#: pid or group or reads the process table, with why it is safe; its own tests
#: fail on a new spot and on a stale entry. Here a finding passes only if it is
#: one of those exact lines in that exact file.
GW_SCAN = ROOT / "tests" / "investigation" / "test_safety_scan.py"


def _gw_allowed() -> dict[str, dict[str, str]]:
    import importlib.util
    spec = importlib.util.spec_from_file_location("_gw_safety_scan", GW_SCAN)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod.ALLOWED


def test_nothing_kills_by_pid_or_name_or_lists_processes():
    here = Path(__file__).resolve()
    # GW_SCAN holds the patterns and known-bad samples itself, as this file does.
    files = [p for d in ("ascender", "tests", "detectors", "scripts", "skills")
             for p in (ROOT / d).rglob("*.py")
             if p.resolve() not in (here, GW_SCAN.resolve()) and ".venv" not in p.parts]
    assert files
    allowed = _gw_allowed()
    found = []
    for p in files:
        rel = p.relative_to(ROOT).as_posix()
        for n, line in enumerate(p.read_text().splitlines(), 1):
            if any(pat.search(line) for pat in KILL_PATTERNS) \
                    and line.strip() not in allowed.get(rel, {}):
                found.append(f"{p}:{n}: {line.strip()}")
    assert not found, "kills by pid or name, or lists processes:\n" + "\n".join(found)


def test_the_groundwork_allow_list_covers_only_investigation_files():
    """Ascender's own code may not borrow groundwork's list."""
    assert _gw_allowed()
    for rel in _gw_allowed():
        assert rel.startswith(("ascender/investigation/",
                               "tests/investigation/")), rel


def test_kill_scan_catches_known_bad(tmp_path):
    bad = tmp_path / "bad.py"
    bad.write_text('out = subprocess.run(["ps", "-ax"])\nos.kill(1, 9)\n'
                   'os.killpg(2, 9)\nsubprocess.run(["pkill", "x"])\n')
    good = tmp_path / "good.py"
    good.write_text("proc.terminate()\nproc.kill()\nprocid.signal_if_match(p, s, None, 9)\n")
    assert len(_kill_findings(bad)) == 4
    assert not _kill_findings(good)


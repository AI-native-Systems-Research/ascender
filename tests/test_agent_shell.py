"""Phase 1 "Done when": the detectors start from inside an agent's shell.

Each detector is started the way an agent starts it, as its SKILL.md says:
a plain bash shell, `cd` to the clone, then
`<repo>/.venv/bin/python -m detectors.<tool> ...` (here: the python beside
this test's own interpreter, the .venv the tests run in). Nothing else is
set up: no PYTHONPATH, no wrapper, no runner. The shell carries what an agent host sets for
itself: model-client API keys and base URLs, and the host's own session
settings. Gap 12 was that the earlier tools refused to start in such a shell
(decision A4 removed those names from the refusal list).

Each tool runs once, from a made-up snapshot (tests/made_up_cluster.py),
with a dead Prometheus URL and no token file, so any network attempt
would fail loudly. Checked: it does not refuse (exit 3), it writes its
output, and that output says the run came from the snapshot with every
reply there. Then the same shell with a write-capable cluster credential
still refuses: the safety check is not simply off.
"""
from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

import made_up_cluster as mu
from ascender import detect
from ascender.recorder import lists

ROOT = Path(__file__).resolve().parents[1]
PYTHON_DIR = Path(sys.executable).parent
MODULES = {"rule_pack": "detectors.rule_pack", "peer_group": "detectors.peer_group",
           "headroom": "detectors.headroom"}
EXIT_REFUSED = 3

#: What an agent host puts in its own shell. The names are split so no
#: vendor name is written whole in this repo (decision A10).
AGENT_HOST_ENV = {
    "ANTHR" "OPIC_API_KEY": "sk-not-real",
    "ANTHR" "OPIC_BASE_URL": "http://127.0.0.1:9",
    "OPEN" "AI_API_KEY": "sk-not-real",
    "OPEN" "AI_BASE_URL": "http://127.0.0.1:9",
    "AGENT_SESSION_ID": "made-up-session",
    "AGENT_ENTRYPOINT": "cli",
    "TERM": "dumb",
}

pytestmark = pytest.mark.skipif(
    not (PYTHON_DIR / "python").exists() or shutil.which("bash") is None,
    reason="needs bash and a python beside this interpreter")


@pytest.fixture(scope="module")
def made_up(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    try:
        for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH"):
            mp.delenv(name, raising=False)
        mp.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
        tmp = tmp_path_factory.mktemp("agent-shell")
        ws = tmp / "ws"
        snap = mu.build(ws, lists.DEFAULT_DETECTORS, tmp / "discover")
        return {"ws": ws, "snap": snap, "tmp": tmp}
    finally:
        mp.undo()


def _shell_env(extra: dict[str, str] | None = None) -> dict[str, str]:
    """A fresh shell's settings: no PYTHONPATH and nothing from this test
    process, only the agent host's own settings and the Prometheus ones."""
    env = {"PATH": f"{PYTHON_DIR}:/usr/bin:/bin", "HOME": os.environ.get("HOME", "/tmp"),
           "PYTHONDONTWRITEBYTECODE": "1", "PROM_URL": "http://127.0.0.1:9",
           "PROM_TOKEN_FILE": "/nonexistent/token", **AGENT_HOST_ENV}
    env.update(extra or {})
    return env


def _run_in_bash(made_up, tool: str, *, extra_env: dict[str, str] | None = None):
    base = made_up["tmp"] / "runs" / tool / ("refuse" if extra_env else "ok")
    (base / "state").mkdir(parents=True, exist_ok=True)
    args = detect.tool_args(cluster_path=made_up["ws"] / "cluster.yaml", pool_id="alpha",
                            state=base / "state", out=base / "out", moment=mu.MOMENT,
                            run_kind="snapshot", snapshot=made_up["snap"])
    python = shlex.quote(str(PYTHON_DIR / "python"))
    line = f"cd {shlex.quote(str(ROOT))} && {python} -m {MODULES[tool]} run {shlex.join(args)}"
    proc = subprocess.run(["bash", "--noprofile", "--norc", "-c", line], env=_shell_env(extra_env),
                          cwd="/", capture_output=True, text=True, timeout=300, check=False)
    return proc, base / "out"


@pytest.mark.parametrize("tool", sorted(MODULES))
def test_each_detector_starts_from_a_plain_agent_shell(made_up, tool):
    proc, out = _run_in_bash(made_up, tool)
    assert proc.returncode != EXIT_REFUSED, proc.stderr[-2000:]
    outputs = sorted(p for p in out.rglob("*.json") if p.name in
                     ("verdicts.json", "findings.json", "opportunities.json"))
    assert len(outputs) == 1, (proc.returncode, proc.stderr[-2000:], sorted(out.rglob("*")))
    doc = json.loads(outputs[0].read_text(encoding="utf-8"))
    head = doc["header"]
    assert (head["tool"], head["pool_id"], head["run_kind"]) == (tool, "alpha", "snapshot")
    assert mu.not_recorded(doc) == set()
    assert "sk-not-real" not in outputs[0].read_text(encoding="utf-8")


@pytest.mark.parametrize("tool", sorted(MODULES))
def test_the_same_shell_with_a_write_credential_still_refuses(made_up, tool):
    proc, out = _run_in_bash(made_up, tool, extra_env={"KUBE_TOKEN": ""})
    assert proc.returncode == EXIT_REFUSED, (proc.returncode, proc.stderr[-2000:])
    assert "KUBE_TOKEN" in proc.stderr + proc.stdout
    assert not [p for p in out.rglob("*.json")] if out.exists() else True

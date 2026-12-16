"""scripts/refresh-prom-token.sh: the owner's script that saves the
Prometheus token for one workspace (setup step B, "logins", and each
renewal), then runs Ascender's logins check.

Each run uses a made-up workspace in a temp folder, a made-up kubeconfig and
a fake `oc` on PATH that logs every call. The token is a made-up string; no
real token is made, read or printed. The script's check is the real
`ascender bootstrap status`, from this checkout's .venv; it sends nothing.
"""
from __future__ import annotations

import json
import os
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
import yaml

import phase8_fakes as f8

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "refresh-prom-token.sh"
VENV = ROOT / ".venv" / "bin"
#: macOS's own bash is 3.2: the owner may well run the script with it.
BASH = "/bin/bash" if Path("/bin/bash").exists() else shutil.which("bash")
CTX = "made-up/api-demo:6443/me"
SERVER = "https://api.demo.example.test:6443"
OTHER = "https://api.other.example.test:6443"
TOKEN = "sha256~MadeUpOcTokenForTheScriptTest0123"
OLD = "made-up-old-token"
SYSTEM_PATH = "/usr/bin:/bin"

pytestmark = pytest.mark.skipif(
    BASH is None or not (VENV / "python").exists() or not (VENV / "ascender").exists(),
    reason="needs bash and this checkout's .venv")

FAKE_OC = """#!/bin/sh
printf '%s\\n' "$*" >> "$FAKE_OC_LOG"
case "$*" in
  "whoami --show-server")
    [ -n "${FAKE_OC_SERVER:-}" ] || { echo "error: not logged in" >&2; exit 1; }
    printf '%s\\n' "$FAKE_OC_SERVER" ;;
  "whoami -t")
    [ -n "${FAKE_OC_TOKEN:-}" ] || { echo "error: no token in use" >&2; exit 1; }
    printf '%s\\n' "$FAKE_OC_TOKEN" ;;
  *) echo "fake oc: not expected: $*" >&2; exit 99 ;;
esac
"""


class Made:
    def __init__(self, tmp: Path):
        self.tmp = tmp
        self.ws = tmp / "ws"
        self.ws.mkdir()
        self.secret = tmp / "secret"
        self.secret.mkdir(mode=0o700)
        self.token = self.secret / "prom-token"
        self.kubeconfig = tmp / "kubeconfig"
        self.bin = tmp / "bin"
        self.bin.mkdir()
        (self.bin / "oc").write_text(FAKE_OC)
        (self.bin / "oc").chmod(0o755)
        self.log = tmp / "oc-calls.log"
        self.cluster_yaml()
        self.kubeconfig.write_text(json.dumps({
            "current-context": CTX,
            "contexts": [{"name": CTX, "context": {"cluster": "c1", "user": "u1"}}],
            "clusters": [{"name": "c1", "cluster": {"server": SERVER}}],
            "users": [{"name": "u1", "user": {}}]}))

    def cluster_yaml(self, **prom):
        doc = json.loads(json.dumps(f8.CLUSTER))
        doc["prometheus"] = {"url": "http://127.0.0.1:9", "token_file": str(self.token),
                             **prom}
        doc["kubernetes"] = {"context": CTX, "server": SERVER}
        (self.ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))

    def env(self, **extra) -> dict[str, str]:
        env = {"PATH": f"{self.bin}:{SYSTEM_PATH}", "HOME": str(self.tmp),
               "KUBECONFIG": str(self.kubeconfig), "FAKE_OC_LOG": str(self.log),
               "FAKE_OC_SERVER": SERVER, "FAKE_OC_TOKEN": TOKEN,
               "PYTHONDONTWRITEBYTECODE": "1"}
        # Keep the coverage settings, so the script's Python children are measured.
        env.update({k: v for k, v in os.environ.items() if k.startswith("COVERAGE_")})
        env.update(extra)
        return {k: v for k, v in env.items() if v is not None}

    def run(self, *args: str, workspace: bool = True, **extra) -> subprocess.CompletedProcess:
        argv = [BASH, str(SCRIPT)] + (["--workspace", str(self.ws)] if workspace else [])
        proc = subprocess.run(argv + list(args), env=self.env(**extra), cwd=str(self.tmp),
                              capture_output=True, text=True, timeout=300, check=False)
        # Whatever happens, the token is never printed.
        assert TOKEN not in proc.stdout and TOKEN not in proc.stderr
        return proc

    def calls(self) -> list[str]:
        return self.log.read_text().splitlines() if self.log.exists() else []

    def leftovers(self) -> list[str]:
        return sorted(p.name for p in self.secret.iterdir() if p.name != self.token.name)


@pytest.fixture
def made(tmp_path):
    return Made(tmp_path)


def _mode(p: Path) -> int:
    return stat.S_IMODE(p.stat().st_mode)


# --------------------------------------------------------------------------- #
# It saves the token and the check passes
# --------------------------------------------------------------------------- #


def test_it_saves_the_token_privately_and_the_logins_check_passes(made):
    proc = made.run()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert made.token.read_text() == TOKEN + "\n"
    assert _mode(made.token) == 0o600
    assert made.leftovers() == []                       # no temp file left behind
    out = proc.stdout
    assert f"Token saved to {made.token}" in out and "It was not printed" in out
    assert "OK: the token file is there and only you can read it" in out
    assert "cluster-monitoring-view" in out             # the read-only advice
    # Only the local login is read: nothing else is asked of oc.
    assert made.calls() == ["whoami --show-server", "whoami -t"]


def test_a_renewal_replaces_an_old_token_and_makes_it_private(made):
    made.token.write_text(OLD + "\n")
    made.token.chmod(0o644)
    proc = made.run()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert made.token.read_text() == TOKEN + "\n" and _mode(made.token) == 0o600


def test_the_workspace_may_come_from_ascender_workspace(made):
    proc = made.run(workspace=False, ASCENDER_WORKSPACE=str(made.ws))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert made.token.read_text() == TOKEN + "\n"


def test_a_server_with_a_trailing_slash_is_the_same_server(made):
    proc = made.run(FAKE_OC_SERVER=SERVER + "/")
    assert proc.returncode == 0, proc.stdout + proc.stderr


def test_a_tilde_token_file_is_under_home(made):
    made.cluster_yaml(token_file="~/secret/prom-token")
    proc = made.run()
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert made.token.read_text() == TOKEN + "\n"


# --------------------------------------------------------------------------- #
# It stops, and writes nothing
# --------------------------------------------------------------------------- #


def _stopped(made, proc, word: str, *, before: str | None = None):
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "STOPPED:" in proc.stderr and word in proc.stderr, proc.stderr
    assert "Nothing was written." in proc.stderr
    if before is None:
        assert not made.token.exists()
    else:
        assert made.token.read_text() == before
    assert made.leftovers() == []
    assert "whoami -t" not in made.calls()              # the token was never read


def test_another_clusters_login_stops_it_and_names_both(made):
    made.token.write_text(OLD + "\n")
    made.token.chmod(0o600)
    proc = made.run(FAKE_OC_SERVER=OTHER)
    _stopped(made, proc, f"oc is logged in to {OTHER}", before=OLD + "\n")
    assert f"this workspace watches {SERVER}" in proc.stderr


def test_no_workspace_stops_it(made):
    proc = made.run(workspace=False)
    _stopped(made, proc, "give --workspace")
    assert made.calls() == []


@pytest.mark.parametrize("args,word", [
    (["--workspace"], "--workspace needs a folder"),
    (["--token-file"], "--token-file needs a path"),
    (["--server"], "--server needs the cluster's API URL"),
    (["--nope"], "unknown argument: --nope"),
])
def test_a_bad_argument_stops_it(made, args, word):
    proc = subprocess.run([BASH, str(SCRIPT)] + args, env=made.env(), capture_output=True,
                          text=True, timeout=60, check=False)
    _stopped(made, proc, word)


def test_a_folder_that_is_not_a_workspace_stops_it(made):
    proc = made.run(workspace=False, ASCENDER_WORKSPACE=str(made.tmp / "nowhere"))
    _stopped(made, proc, "is not a folder")
    (made.ws / "cluster.yaml").unlink()
    proc = made.run()
    _stopped(made, proc, "has no cluster.yaml yet")


def test_without_oc_it_stops(made):
    if any((Path(d) / "oc").exists() for d in SYSTEM_PATH.split(":")):
        pytest.skip("this machine has oc in its system folders")
    proc = made.run(PATH=SYSTEM_PATH)
    _stopped(made, proc, "'oc' is not installed")


def test_not_logged_in_stops_it(made):
    proc = made.run(FAKE_OC_SERVER="")
    _stopped(made, proc, "oc is not logged in")


def test_no_login_token_stops_it(made):
    proc = made.run(FAKE_OC_TOKEN="")
    assert proc.returncode == 2 and "no login token" in proc.stderr
    assert "Nothing was written." in proc.stderr
    assert not made.token.exists() and made.leftovers() == []


def test_an_unattended_session_is_refused(made):
    proc = made.run(ASCENDER_UNATTENDED="1")
    _stopped(made, proc, "ASCENDER_UNATTENDED is set")
    assert made.calls() == []


@pytest.mark.parametrize("prom,word", [
    ({"token_file": ""}, "names no prometheus.token_file"),
    ({"url": ""}, "names no prometheus.url"),
    ({"token_file": "relative/prom-token"}, "must be a full path"),
])
def test_a_cluster_yaml_without_what_it_needs_stops_it(made, prom, word):
    made.cluster_yaml(**prom)
    proc = made.run()
    _stopped(made, proc, word)
    assert made.calls() == []


def test_a_cluster_yaml_without_a_kubernetes_server_stops_it(made):
    doc = yaml.safe_load((made.ws / "cluster.yaml").read_text())
    del doc["kubernetes"]
    (made.ws / "cluster.yaml").write_text(yaml.safe_dump(doc))
    proc = made.run()
    _stopped(made, proc, "no kubernetes.server, so this script cannot check")
    assert "put the token in the file by hand" in proc.stderr
    assert made.calls() == []


def test_a_linked_token_file_is_not_written_through(made):
    real = made.tmp / "elsewhere"
    real.write_text(OLD + "\n")
    made.token.symlink_to(real)
    proc = made.run()
    assert proc.returncode == 2 and "is a link" in proc.stderr
    assert real.read_text() == OLD + "\n" and made.token.is_symlink()


def test_a_token_folder_that_is_not_there_stops_it(made):
    made.cluster_yaml(token_file=str(made.tmp / "no-such-folder" / "prom-token"))
    proc = made.run()
    assert proc.returncode == 2 and "is not there. Make it first" in proc.stderr
    assert not (made.tmp / "no-such-folder").exists()


def _failing(made, tool: str):
    """A fake `tool` that always fails, first on PATH."""
    (made.bin / tool).write_text("#!/bin/sh\necho \"made-up failure\" >&2\nexit 1\n")
    (made.bin / tool).chmod(0o755)


def test_a_failed_move_keeps_the_old_token_and_leaves_no_temp_file(made):
    made.token.write_text(OLD + "\n")
    made.token.chmod(0o600)
    _failing(made, "mv")
    proc = made.run()
    assert proc.returncode == 2, proc.stdout + proc.stderr
    assert "cannot move the new token" in proc.stderr and "Nothing was written." in proc.stderr
    assert made.token.read_text() == OLD + "\n"
    assert made.leftovers() == []                       # the temp copy is gone too


@pytest.mark.parametrize("how", ["SHELLOPTS", "bash -x"])
def test_a_trace_never_prints_the_token(made, how):
    if how == "SHELLOPTS":
        proc = made.run(SHELLOPTS="xtrace")
    else:
        proc = subprocess.run([BASH, "-x", str(SCRIPT), "--workspace", str(made.ws)],
                              env=made.env(), capture_output=True, text=True, timeout=300,
                              check=False)
        assert TOKEN not in proc.stdout and TOKEN not in proc.stderr
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert made.token.read_text() == TOKEN + "\n"


# --------------------------------------------------------------------------- #
# Before cluster.yaml: --token-file and --server (issue #138)
# --------------------------------------------------------------------------- #


def _flags(made, server: str = SERVER) -> list[str]:
    return ["--token-file", str(made.token), "--server", server]


@pytest.mark.parametrize("workspace", [False, True])
def test_with_no_cluster_yaml_the_flags_are_enough(made, workspace):
    (made.ws / "cluster.yaml").unlink()
    proc = made.run(*_flags(made), workspace=workspace)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert made.token.read_text() == TOKEN + "\n" and _mode(made.token) == 0o600
    assert made.leftovers() == []
    out = proc.stdout
    assert "OK: the token file is there and only you can read it" in out
    assert "no write credential is set" in out
    assert "the kubeconfig is checked later" in out
    assert "Ascender reads Prometheus at" not in out    # no URL is known yet
    assert "cluster-monitoring-view" in out             # the read-only advice
    assert made.calls() == ["whoami --show-server", "whoami -t"]
    assert not (made.ws / "cluster.yaml").exists()      # nothing else is written


def test_flags_with_a_tilde_and_a_trailing_slash(made):
    (made.ws / "cluster.yaml").unlink()
    proc = made.run("--token-file=~/secret/prom-token", f"--server={SERVER}/",
                    workspace=False)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert made.token.read_text() == TOKEN + "\n"


@pytest.mark.parametrize("give", ["--token-file", "--server"])
def test_one_flag_alone_is_not_enough_without_cluster_yaml(made, give):
    (made.ws / "cluster.yaml").unlink()
    one = _flags(made)[:2] if give == "--token-file" else _flags(made)[2:]
    proc = made.run(*one)
    _stopped(made, proc, "has no cluster.yaml yet, so give --token-file <path>")
    assert made.calls() == []
    proc = made.run(*one, workspace=False)
    _stopped(made, proc, "or --token-file <path> and --server <url>")


def test_flags_and_another_clusters_login_stop_it(made):
    (made.ws / "cluster.yaml").unlink()
    proc = made.run(*_flags(made), workspace=False, FAKE_OC_SERVER=OTHER)
    _stopped(made, proc, f"oc is logged in to {OTHER}, but --server names {SERVER}")


@pytest.mark.parametrize("server,word", [
    ("api.demo.example.test:6443", "--server must be the cluster API URL"),
])
def test_a_server_that_is_not_a_url_stops_it(made, server, word):
    (made.ws / "cluster.yaml").unlink()
    proc = made.run(*_flags(made, server=server), workspace=False)
    _stopped(made, proc, word)
    assert made.calls() == []


def test_a_relative_token_file_flag_stops_it(made):
    (made.ws / "cluster.yaml").unlink()
    proc = made.run("--token-file", "relative/prom-token", "--server", SERVER,
                    workspace=False)
    _stopped(made, proc, "--token-file must be a full path")


def test_flags_that_agree_with_cluster_yaml_are_fine(made):
    proc = made.run(*_flags(made, server=SERVER + "/"))
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert "OK: the token file is there and only you can read it" in proc.stdout
    assert "kubectl knows the context" in proc.stdout   # the full logins check ran


@pytest.mark.parametrize("flag,value,word", [
    ("--token-file", "/elsewhere/prom-token", "(prometheus.token_file)"),
    ("--server", OTHER, "(kubernetes.server)"),
])
def test_a_flag_that_disagrees_with_cluster_yaml_stops_it(made, flag, value, word):
    proc = made.run(flag, value)
    _stopped(made, proc, f"{flag} names {value}, but cluster.yaml names")
    assert word in proc.stderr
    assert made.calls() == []


def test_a_flag_fills_what_cluster_yaml_lacks(made):
    doc = yaml.safe_load((made.ws / "cluster.yaml").read_text())
    del doc["kubernetes"]
    (made.ws / "cluster.yaml").write_text(yaml.safe_dump(doc))
    proc = made.run("--server", SERVER)
    assert proc.returncode == 0, proc.stdout + proc.stderr
    assert made.token.read_text() == TOKEN + "\n"
    # The token is saved where --token-file says, but the logins check still
    # wants cluster.yaml to name it: the daily run reads it from there.
    made.cluster_yaml(token_file="")
    made.token.unlink()
    proc = made.run("--token-file", str(made.token))
    assert proc.returncode == 4, proc.stdout + proc.stderr
    assert made.token.read_text() == TOKEN + "\n"
    assert "FAILED: cluster.yaml names no prometheus token_file" in proc.stdout


def test_with_no_cluster_yaml_a_write_credential_fails_the_check(made):
    (made.ws / "cluster.yaml").unlink()
    proc = made.run(*_flags(made), workspace=False, KUBE_TOKEN="")
    assert proc.returncode == 4, proc.stdout + proc.stderr
    assert made.token.read_text() == TOKEN + "\n" and _mode(made.token) == 0o600
    assert "FAILED: a write credential is set in this shell: KUBE_TOKEN" in proc.stdout
    assert "then run this again" in proc.stderr


# --------------------------------------------------------------------------- #
# The check fails: the token is saved, and it says so
# --------------------------------------------------------------------------- #


def test_a_write_credential_in_the_shell_fails_the_check(made):
    proc = made.run(KUBE_TOKEN="")
    assert proc.returncode == 4, proc.stdout + proc.stderr
    assert made.token.read_text() == TOKEN + "\n" and _mode(made.token) == 0o600
    assert "FAILED: a write credential is set in this shell: KUBE_TOKEN" in proc.stdout
    assert "the token is saved, but Ascender's logins check does not pass" in proc.stderr


def test_a_kubeconfig_for_another_server_fails_the_check(made):
    made.kubeconfig.write_text(made.kubeconfig.read_text().replace(SERVER, OTHER))
    proc = made.run()
    assert proc.returncode == 4, proc.stdout + proc.stderr
    assert "FAILED: kubectl:" in proc.stdout


# --------------------------------------------------------------------------- #
# The script itself
# --------------------------------------------------------------------------- #


def test_the_daily_runs_expiry_hint_names_this_script():
    from ascender.recorder import daily
    assert daily.TOKEN_SCRIPT == SCRIPT


def test_the_script_is_executable_and_says_who_runs_it_and_when():
    assert os.access(SCRIPT, os.X_OK)
    text = SCRIPT.read_text(encoding="utf-8")
    head = text.split("\nstop()", 1)[0]
    for words in ("Only the owner runs this", "first token", "each time", "expires",
                  "cluster-monitoring-view", "never printed"):
        assert words in head, words
    # No defaults for one cluster: the workspace's cluster.yaml names everything.
    for word in ("prom_token", "thanos", "PROM_URL", "PROM_TOKEN_FILE", ".venv-rulepack"):
        assert word not in text, word
    assert 'umask 077' in text and 'mv -f "$tmp" "$target"' in text
    assert 'chmod 600 "$target"' in text and "unset token" in text

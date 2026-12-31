"""`ascender sim install`: the refusals and failures tests/test_sim_install.py
leaves out.

It uses that file's made-up world (a local git "code host", a fake `go` and
a fake blis, all in tmp_path). Where a refusal needs git, go or the facts
step to fail, the one call is replaced with a stub, so nothing reaches the
network, the home folder or a real workspace.
"""
from __future__ import annotations

import io
import json
import os
import subprocess
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from ascender import checkouts as G
from ascender import cli
from ascender.investigation import upstreams as U
from ascender.sim import facts as F
from ascender.sim import install as I
from test_sim_install import World, built_sha


@pytest.fixture()
def w(tmp_path, monkeypatch):
    return World(tmp_path, monkeypatch)


def run_cli(*args: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        try:
            rc = cli.main(["sim", "install", *args])
        except SystemExit as e:
            rc = e.code
    return rc, out.getvalue(), err.getvalue()


# --------------------------------------------------------------------------- #
# Small parts
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("repo, name", [
    ("https://example.org/team/sim", "sim.git"),
    ("https://example.org/team/sim.git", "sim.git"),
    ("https://example.org/team/sim/", "sim.git"),
    ("git@example.org:sim", "sim.git"),
    (None, "blis.git"),
])
def test_the_own_clone_is_named_after_the_repo(tmp_path, repo, name):
    assert I.clone_dir(tmp_path, {"repo": repo}) == tmp_path / "src" / name


@pytest.mark.parametrize("args", [
    None,
    [],
    ["build", 3, "-o", "<output>"],
    ["vet", "-o", "<output>"],
    ["build", "."],                                  # no <output>
    ["build", "-o", "<output>", "<output>"],         # <output> twice
])
def test_a_build_argv_the_lock_does_not_spell_out_is_refused(args):
    ent = {"binary": {"build": {"args": args, "env": {}}}}
    with pytest.raises(I.CantRun) as e:
        I.build_argv(ent, "go", Path("/out"))
    assert e.value.code == I.COULD_NOT_RUN and "args" in str(e.value)


@pytest.mark.parametrize("env", [["CGO_ENABLED=0"], {"lower": "1"}, {"CGO_ENABLED": 0}])
def test_a_build_env_that_is_not_names_to_text_is_refused(env):
    ent = {"binary": {"build": {"args": ["build", "-o", "<output>"], "env": env}}}
    with pytest.raises(I.CantRun) as e:
        I.build_argv(ent, "go", Path("/out"))
    assert "env" in str(e.value)


def test_the_build_argv_puts_the_output_in_place():
    ent = {"binary": {"build": {"args": ["build", "-o", "<output>", "."],
                                "env": {"CGO_ENABLED": "0"}}}}
    argv, env = I.build_argv(ent, "/bin/go", Path("/t/blis"))
    assert argv == ["/bin/go", "build", "-o", "/t/blis", "."]
    assert env == {"CGO_ENABLED": "0"}


def test_a_go_that_is_not_a_program_is_refused(tmp_path):
    plain = tmp_path / "go"
    plain.write_text("not run")
    plain.chmod(0o644)
    for go in (str(tmp_path / "missing"), str(tmp_path), str(plain)):
        with pytest.raises(I.Refused) as e:
            I.find_go(go)
        assert f"{go} is not a program" in str(e.value) and "--go PATH" in str(e.value)


def test_go_is_looked_up_on_path(w, monkeypatch):
    monkeypatch.setenv("PATH", str(w.go.parent))
    assert I.find_go(None) == str(w.go.resolve())
    monkeypatch.setenv("PATH", str(w.tmp / "empty"))
    with pytest.raises(I.Refused) as e:
        I.find_go(None)
    assert "`go` is not on PATH" in str(e.value)


def _ran(rc: int, out: str = "", err: str = ""):
    return lambda *a, **k: subprocess.CompletedProcess(a, rc, out, err)


@pytest.mark.parametrize("stub, says", [
    (_ran(0, "linux\n"), "it did not print two words"),
    (_ran(0, "linux amd64 extra\n"), "it did not print two words"),
    (_ran(1, "linux\namd64\n", "warn\nmade-up: go env broke\n"), "made-up: go env broke"),
])
def test_go_env_that_fails_or_prints_the_wrong_shape_cannot_run(tmp_path, monkeypatch,
                                                                 stub, says):
    monkeypatch.setattr(I.subprocess, "run", stub)
    with pytest.raises(I.CantRun) as e:
        I.go_platform("go", {}, tmp_path)
    assert e.value.code == I.COULD_NOT_RUN and says in str(e.value)


def test_go_env_that_hangs_cannot_run(tmp_path, monkeypatch):
    def hang(*a, **k):
        raise subprocess.TimeoutExpired(a[0], k["timeout"])
    monkeypatch.setattr(I.subprocess, "run", hang)
    with pytest.raises(I.CantRun) as e:
        I.go_platform("go", {}, tmp_path)
    assert f"longer than {I.GO_ENV_TIMEOUT} s" in str(e.value)


def test_go_env_that_does_not_start_cannot_run(tmp_path):
    with pytest.raises(I.CantRun) as e:
        I.go_platform(str(tmp_path / "no-such-go"), {}, tmp_path)
    assert "did not run" in str(e.value)


def test_go_env_sees_the_lock_env_on_top_of_this_one(w):
    assert I.go_platform(str(w.go), {}, w.tmp) == "darwin/arm64"
    assert I.go_platform(str(w.go), {"GOOS": "linux", "GOARCH": "amd64"}, w.tmp) \
        == "linux/amd64"


# --------------------------------------------------------------------------- #
# The source
# --------------------------------------------------------------------------- #


def test_a_lock_commit_that_is_not_a_full_sha_cannot_run(w):
    w.pin(built_sha(), commit=w.commit[:12])
    with pytest.raises(I.CantRun) as e:
        w.install()
    assert "not a full sha" in str(e.value)
    assert w.calls() == [] and not w.target.exists()


def test_an_own_clone_folder_that_is_not_a_clone_cannot_run(w):
    dest = I.clone_dir(w.root, w.ent)
    dest.mkdir(parents=True)
    with pytest.raises(I.CantRun) as e:
        w.install()
    assert f"{dest} is there but is not a git clone" in str(e.value)
    assert "--from-clone" in str(e.value)
    assert w.calls() == [] and not w.target.exists()


def test_a_repo_that_cannot_be_cloned_cannot_run(w):
    w.ent["repo"] = str(w.tmp / "no-such-host")
    with pytest.raises(I.CantRun) as e:
        w.install()
    assert "could not clone" in str(e.value)
    assert w.calls() == [] and not w.target.exists()


def test_a_clone_without_the_commit_cannot_run(w, monkeypatch):
    monkeypatch.setattr(G, "fetch_commit", lambda clone, commit: {
        "full": None, "fetched": False, "why": "made-up: not there", "origin": None})
    with pytest.raises(I.CantRun) as e:
        w.install()
    assert f"lacks the pinned commit {w.commit[:12]}" in str(e.value)
    assert "made-up: not there" in str(e.value)
    assert w.calls() == [] and not w.target.exists()


def test_a_clone_that_names_another_commit_cannot_run(w, monkeypatch):
    monkeypatch.setattr(G, "fetch_commit", lambda clone, commit: {
        "full": "f" * 40, "fetched": False, "why": None, "origin": None})
    with pytest.raises(I.CantRun) as e:
        w.install()
    assert f"names {'f' * 12} for the pinned commit {w.commit[:12]}" in str(e.value)
    assert w.calls() == [] and not w.target.exists()


def test_a_tag_that_cannot_be_looked_up_still_builds_the_commit(w, monkeypatch):
    monkeypatch.setattr(G, "fetch_tag", lambda clone, tag, origin_first=False: {
        "full": None, "where": None, "why": "made-up: no answer"})
    res = w.install()
    assert res["state"] == "installed" and w.target.is_file()
    assert any("could not be looked up (made-up: no answer)" in n
               and w.commit[:12] in n for n in res["notes"])


def test_no_tag_in_the_lock_skips_the_tag_check(w, monkeypatch):
    w.ent["ref"] = None

    def no(*a, **k):
        raise AssertionError("the tag was looked up")
    monkeypatch.setattr(G, "fetch_tag", no)
    assert w.install()["state"] == "installed"


# --------------------------------------------------------------------------- #
# The build and its binary
# --------------------------------------------------------------------------- #


def test_files_that_cannot_be_unpacked_cannot_run(w, monkeypatch):
    monkeypatch.setattr(G, "archive_tree", lambda clone, commit, dest: "made-up: bad tar")
    with pytest.raises(I.CantRun) as e:
        w.install()
    assert f"files of {w.commit[:12]} could not be unpacked: made-up: bad tar" in str(e.value)
    assert w.calls() == [] and w.leftovers() == [] and not w.target.exists()


def test_a_build_that_writes_no_binary_cannot_run(w, monkeypatch):
    w.go.write_text(w.go.read_text().replace(
        'if mode == "fail":', 'if mode == "nothing":\n    sys.exit(0)\nif mode == "fail":'))
    monkeypatch.setenv("FAKE_GO_MODE", "nothing")
    with pytest.raises(I.CantRun) as e:
        w.install()
    assert "wrote no binary" in str(e.value)
    assert w.leftovers() == [] and not w.target.exists()


def test_a_binary_that_does_not_run_cannot_run(w, monkeypatch):
    def broken(binary, *args):
        raise F.FactsError("made-up: exit 3")
    monkeypatch.setattr(F, "_json", broken)
    with pytest.raises(I.CantRun) as e:
        w.install()
    assert "the new binary did not run: made-up: exit 3" in str(e.value)
    assert w.leftovers() == [] and not w.target.exists()


def test_the_wrong_version_is_named_and_nothing_is_installed(w, monkeypatch):
    monkeypatch.setenv("FAKE_BLIS_WRONG", "1")
    with pytest.raises(I.Refused) as e:
        w.install()
    assert 'It printed: {"other": 1}' in str(e.value)
    assert w.leftovers() == [] and not w.target.exists()


def test_a_redo_builds_again_over_a_good_binary(w):
    w.install()
    first = len(w.calls())
    res = w.install(redo=True)
    assert res["state"] == "installed" and len(w.calls()) == first + 1


def test_a_build_that_ignores_terminate_is_killed(w, monkeypatch):
    """The build's own handle: terminate, wait GRACE, then kill."""
    monkeypatch.setattr(I, "GRACE", 0.2)
    w.go.write_text(w.go.read_text().replace(
        "import json, os, sys, time",
        "import json, os, signal, sys, time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)"))
    monkeypatch.setenv("FAKE_GO_MODE", "hang")
    state: dict = {}
    with pytest.raises(I.CantRun):
        w.install(timeout=1, state=state)
    assert state["proc"].returncode == -9
    assert w.leftovers() == []


# --------------------------------------------------------------------------- #
# The facts step
# --------------------------------------------------------------------------- #


def test_facts_already_saved_are_not_written_again(w, monkeypatch):
    monkeypatch.setattr(F, "load", lambda path: {"made": "up"})

    def no(*a, **k):
        raise AssertionError("facts were written again")
    monkeypatch.setattr(F, "write", no)
    res = w.install()
    assert res["facts"] == {"ok": True, "written": False, "path": str(w.facts)}


def test_a_failed_facts_step_is_reported_and_exits_2(w, monkeypatch):
    def broken(binary):
        raise F.FactsError("made-up: fields broke")
    monkeypatch.setattr(F, "build", broken)
    res = w.install()
    assert res["state"] == "installed" and w.target.is_file()
    assert res["facts"] == {"ok": False, "why": "`ascender sim facts` failed: "
                                                "made-up: fields broke"}
    w.target.unlink()
    rc, _, err = run_cli("--go", str(w.go))
    assert rc == I.COULD_NOT_RUN, err


def test_an_unsaved_root_with_a_lock_hash_still_makes_facts(w):
    res = w.install(root_saved=False)
    assert res["facts"]["ok"] is True and res["facts"]["written"] is True
    assert w.facts.is_file()


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def test_a_broken_machine_config_is_refused(w):
    (w.cfg / "config.yaml").write_text("blis_apparatus_root: [unclosed\n")
    rc, out, err = run_cli("--go", str(w.go))
    assert rc == I.REFUSED and out == ""
    assert err.startswith("ascender sim install: machine config:")
    assert not w.target.exists()


def test_the_command_says_why_it_refused(w):
    w.save_root(None)
    rc, out, err = run_cli("--go", str(w.go))
    assert rc == I.REFUSED and out == ""
    assert "no blis_apparatus_root" in err and "--root <folder>" in err


def test_the_command_says_the_lock_pins_the_hash(w):
    rc, out, err = run_cli("--go", str(w.go))
    assert rc == 0, err
    assert f"installed BLIS v0.0.1 at {w.target} (sha256 {built_sha()}" in out
    assert "its sha256 is the lock's for this platform" in out
    assert not U.blis_record_path(w.target).exists()


def test_the_command_json_says_whether_the_root_is_saved(w):
    rc, out, _ = run_cli("--go", str(w.go), "--json")
    doc = json.loads(out)
    assert rc == 0 and doc["root_saved"] is True and doc["state"] == "installed"
    rc, out, _ = run_cli("--go", str(w.go), "--json", "--root", str(w.tmp / "other"))
    assert rc == 0 and json.loads(out)["root_saved"] is False
    assert os.access(w.tmp / "other" / "bin" / "blis-test", os.X_OK)

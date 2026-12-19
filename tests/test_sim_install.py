"""`ascender sim install`: build the pinned BLIS binary (issue #209).

No test reaches the network, the home folder or a real workspace, and none
runs the real go or the real blis. The code host is a local git repo made
here, holding a tiny made-up source tree at a tagged commit. `go` is a fake:
a small script that "builds" by copying the tree's blis.py into the output
file, so the fake blis it makes answers `version --json` (and the facts
calls) as the lock says. The lock entry is patched to point at that repo and
commit; the machine config and the facts file live in tmp_path.
"""
from __future__ import annotations

import hashlib
import io
import json
import os
import subprocess
import sys
import textwrap
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest

from ascender import checkouts as G
from ascender import cli
from ascender.investigation import doctor
from ascender.investigation import upstreams as U
from ascender.sim import facts as F
from ascender.sim import install as I

VERSION = {"inference_sim": "(devel)+made-up", "engines": [{"kind": "vllm",
                                                           "version": "0.0.1+test"}]}
FIELDS = {"kind": "FieldList", "engine": {"kind": "vllm", "version": "0.0.1+test"},
          "fields": [{"name": "max_num_seqs", "source": "config", "status": "modelled",
                      "write_as": {"in": "engine", "path": "max_num_seqs"}}]}
ROUTER = {"router_module": "example.org/router", "version": "v0.0.1-test",
          "index": {"schema": 1, "policies": []},
          "files": {"default.yaml": {"sha256": "b" * 64}}}

#: The made-up source tree's program: the fake go copies it into the binary.
BLIS = textwrap.dedent('''\
    import json, os, sys
    VERSION, FIELDS, ROUTER = {version!r}, {fields!r}, {router!r}
    a = sys.argv[1:]
    if a[:1] == ["version"]:
        print(json.dumps({{"other": 1}} if os.environ.get("FAKE_BLIS_WRONG") else VERSION))
    elif a[:1] == ["fields"]:
        print(json.dumps(FIELDS))
    elif a[:1] == ["router-configs"]:
        print(json.dumps(ROUTER))
    else:
        sys.exit(3)
    ''').format(version=VERSION, fields=FIELDS, router=ROUTER)

#: A fake `go`: `go env GOOS GOARCH` prints the platform (GOOS and GOARCH
#: from its env, else darwin/arm64); a build logs its call, then writes the
#: tree's blis.py as the binary.
GO = textwrap.dedent('''\
    import json, os, sys, time
    from pathlib import Path
    a = sys.argv[1:]
    if a == ["env", "GOOS", "GOARCH"]:
        print(os.environ.get("GOOS") or "darwin")
        print(os.environ.get("GOARCH") or "arm64")
        sys.exit(0)
    with open(os.environ["FAKE_GO_LOG"], "a") as f:
        f.write(json.dumps({"argv": a, "cwd": os.getcwd(),
                            "cgo": os.environ.get("CGO_ENABLED")}) + "\\n")
    mode = os.environ.get("FAKE_GO_MODE", "")
    if mode == "hang":
        time.sleep(120)
    if mode == "fail":
        print("made-up: the build failed", file=sys.stderr)
        sys.exit(1)
    if a[:1] != ["build"]:
        sys.exit(2)
    out = Path(a[a.index("-o") + 1])
    out.write_text("#!" + sys.executable + "\\n" + Path("blis.py").read_text())
    out.chmod(0o755)
    ''')

ARGS = ["build", "-trimpath", "-ldflags", "-X example.org/sim/cmd.buildRelease=v0.0.1",
        "-o", "<output>", "."]


def _g(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.email=t@example.test", "-c", "user.name=t",
                           "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
                          cwd=cwd, check=True, capture_output=True, text=True, timeout=60,
                          stdin=subprocess.DEVNULL).stdout.strip()


def built_sha() -> str:
    """The sha256 the fake go's build has."""
    return hashlib.sha256(("#!" + sys.executable + "\n" + BLIS).encode()).hexdigest()


def entry(repo: Path, commit: str, sha: str | None) -> dict:
    return {"repo": str(repo), "ref": "v0.0.1", "commit": commit,
            "binary": {"file": "bin/blis-test",
                       "build": {"env": {"CGO_ENABLED": "0"}, "args": list(ARGS),
                                 "command": "CGO_ENABLED=0 go build ... (made up)"}},
            "binaries": {"darwin/arm64": {"sha256": sha}} if sha else {},
            "version": VERSION,
            "fields_scenario": {"engine": "vllm", "model": "model-x", "chip": "chip-y"},
            "generated": "blis-facts.json"}


class World:
    def __init__(self, tmp: Path, monkeypatch):
        self.tmp, self.mp = tmp, monkeypatch
        self.host = tmp / "host"
        self.host.mkdir()
        _g(self.host, "init", "-q", "-b", "main")
        (self.host / "blis.py").write_text(BLIS)
        (self.host / "go.mod").write_text("module example.org/sim\n")
        _g(self.host, "add", ".")
        _g(self.host, "commit", "-qm", "one")
        self.commit = _g(self.host, "rev-parse", "HEAD")
        _g(self.host, "tag", "-a", "v0.0.1", "-m", "v0.0.1")
        self.root = tmp / "apparatus"
        self.go = tmp / "tools" / "go"
        self.go.parent.mkdir()
        self.go.write_text(f"#!{sys.executable}\n" + GO)
        self.go.chmod(0o755)
        self.log = tmp / "go.log"
        monkeypatch.setenv("FAKE_GO_LOG", str(self.log))
        monkeypatch.delenv("FAKE_GO_MODE", raising=False)
        monkeypatch.delenv("FAKE_BLIS_WRONG", raising=False)
        monkeypatch.delenv("ASCENDER_UNATTENDED", raising=False)
        monkeypatch.delenv("GOOS", raising=False)
        monkeypatch.delenv("GOARCH", raising=False)
        self.cfg = tmp / "config"
        self.cfg.mkdir()
        monkeypatch.setenv("INVESTIGATION_CONFIG_HOME", str(self.cfg))
        self.save_root(self.root)
        self.facts = tmp / "upstreams" / "blis-facts.json"
        self.facts.parent.mkdir()
        monkeypatch.setattr(F, "facts_path", lambda entry=None: self.facts)
        self.pin(built_sha())

    def save_root(self, root) -> None:
        (self.cfg / "config.yaml").write_text(
            f"blis_apparatus_root: {root}\n" if root else "{}\n")

    def pin(self, sha: str | None, commit: str | None = None) -> dict:
        self.ent = entry(self.host, commit or self.commit, sha)
        real = U.entry
        self.mp.setattr(U, "entry", lambda name: self.ent if name == "blis" else real(name))
        return self.ent

    @property
    def target(self) -> Path:
        return self.root / "bin" / "blis-test"

    def calls(self) -> list[dict]:
        if not self.log.is_file():
            return []
        return [json.loads(x) for x in self.log.read_text().splitlines()]

    def leftovers(self) -> list[str]:
        return sorted(p.name for p in self.root.glob(".ascender-blis-install-*"))

    def install(self, **kw):
        kw.setdefault("go", str(self.go))
        return I.install(self.root, **kw)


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
# Installing
# --------------------------------------------------------------------------- #


def test_a_fresh_install_matches_the_lock_hash_for_this_platform(w):
    res = w.install()
    assert res["state"] == "installed" and res["pinned_by"] == "lock"
    assert res["sha256"] == built_sha() and U.sha256_file(w.target) == built_sha()
    assert w.target.stat().st_mode & 0o777 == 0o755
    assert res["record"] is None and res["lock_line"] is None
    assert not U.blis_record_path(w.target).exists()
    assert U.blis_pin_problems(w.target, w.root) == []
    # Ascender's own bare clone under the root, from the lock's repo URL.
    assert res["clone"] == str(w.root.resolve() / "src" / "host.git")
    assert G.full_commit(res["clone"], w.commit) == w.commit
    # The lock's build, as an argv, in a temp folder holding the commit's files.
    (call,) = w.calls()
    assert call["argv"][:5] == ARGS[:5] and call["argv"][-1] == "."
    assert call["argv"][5].endswith("/out/blis-test") and call["cgo"] == "0"
    assert Path(call["cwd"]).name == "src" and Path(call["cwd"]).parent.name.startswith(
        ".ascender-blis-install-")
    assert w.leftovers() == []
    # Then `ascender sim facts` ran for it.
    assert res["facts"] == {"ok": True, "written": True, "path": str(w.facts)}
    assert F.load()["binary_sha256"] == built_sha()


def test_an_installed_binary_is_left_alone_unless_redo(w):
    w.install()
    res = w.install()
    assert res["state"] == "already" and res["sha256"] == built_sha()
    assert len(w.calls()) == 1
    res = w.install(redo=True)
    assert res["state"] == "installed" and len(w.calls()) == 2


def test_a_pinned_binary_that_cannot_run_is_made_runnable(w):
    # An install stopped between the write and the chmod leaves the pinned
    # bytes at mode 0600: the next run fixes the mode, it does not rebuild.
    w.install()
    w.target.chmod(0o600)
    res = w.install()
    assert res["state"] == "already" and len(w.calls()) == 1
    assert w.target.stat().st_mode & 0o777 == 0o755
    assert any("made runnable" in n for n in res["notes"])


def test_a_binary_that_fails_the_pin_check_is_built_again(w):
    w.target.parent.mkdir(parents=True)
    w.target.write_text("made-up other binary\n")
    res = w.install()
    assert res["state"] == "installed" and U.sha256_file(w.target) == built_sha()
    assert w.target.stat().st_mode & 0o777 == 0o755
    assert any("fails the pin check" in n for n in res["notes"])


def test_a_build_with_another_hash_is_refused_and_not_installed(w):
    w.pin("0" * 64)
    with pytest.raises(I.Refused) as e:
        w.install()
    assert e.value.code == 1
    assert "sha256" in str(e.value) and "nothing was installed" in str(e.value)
    assert not w.target.exists() and w.leftovers() == []


def test_no_lock_hash_for_this_platform_writes_an_install_record(w):
    w.pin(None)
    res = w.install()
    assert res["state"] == "installed" and res["pinned_by"] == "install record"
    rec = json.loads(U.blis_record_path(w.target).read_text())
    assert rec["platform"] == "darwin/arm64" and rec["sha256"] == built_sha()
    assert rec["commit"] == w.commit and rec["version"] == VERSION
    assert rec["built_by"] == "ascender sim install" and rec["built_at"]
    assert res["lock_line"] == f'"darwin/arm64": {{"sha256": "{built_sha()}"}}'
    # The pin check accepts it, everywhere: one function.
    assert U.blis_pin_problems(w.target, w.root) == []
    assert U.blis_pin_problems(w.target) == []          # root from the machine config
    assert U.blis_pinned_sha256() == (built_sha(), "install record")
    assert F.binary_problems(w.target) == [] and F.pinned_sha256() == built_sha()
    assert F.load()["binary_sha256"] == built_sha()


def test_the_pin_check_refuses_a_record_of_another_build(w):
    w.pin(None)
    w.install()
    path = U.blis_record_path(w.target)
    rec = json.loads(path.read_text())
    for key, value in (("commit", "f" * 40), ("version", {"other": 1}),
                       ("platform", "linux/made-up")):
        path.write_text(json.dumps(dict(rec, **{key: value})))
        bad = U.blis_pin_problems(w.target, w.root)
        assert bad and f"another {key}" in bad[0], key
        assert U.blis_pinned_sha256(w.root)[0] is None
        with pytest.raises(F.FactsError):
            F.load()
    # A changed binary fails even with a good record.
    path.write_text(json.dumps(rec))
    w.target.write_text(w.target.read_text() + "# changed\n")
    assert "install record pins" in U.blis_pin_problems(w.target, w.root)[0]
    # A lock hash for this platform wins over any record.
    w.target.write_text("#!" + sys.executable + "\n" + BLIS)
    assert U.blis_pin_problems(w.target, w.root) == []
    w.pin("0" * 64)
    assert "the lock pins" in U.blis_pin_problems(w.target, w.root)[0]


def test_a_wrong_version_is_refused(w, monkeypatch):
    monkeypatch.setenv("FAKE_BLIS_WRONG", "1")
    with pytest.raises(I.Refused) as e:
        w.install()
    assert "blis version --json" in str(e.value) and "nothing was installed" in str(e.value)
    # What the new binary printed, so the owner moving the pin can copy it
    # into the lock's `version` (the temp build is gone).
    assert str(e.value).endswith('It printed: {"other": 1}')
    assert not w.target.exists() and w.leftovers() == []


def test_no_go_is_refused_in_plain_words(w, monkeypatch):
    monkeypatch.setenv("PATH", str(w.tmp / "empty"))
    with pytest.raises(I.Refused) as e:
        I.install(w.root)
    assert "Go is needed" in str(e.value) and "downloads the toolchain" in str(e.value)
    with pytest.raises(I.Refused) as e:
        I.install(w.root, go=str(w.tmp / "no-such-go"))
    assert "is not a program" in str(e.value)
    assert w.calls() == []


def test_no_root_is_refused_with_how_to_set_it(w):
    w.save_root(None)
    with pytest.raises(I.Refused) as e:
        I.install(None, go=str(w.go))
    assert "blis_apparatus_root: <folder>" in str(e.value)
    assert str(w.cfg / "config.yaml") in str(e.value)
    rc, _, err = run_cli("--go", str(w.go))
    assert rc == 1 and "--root" in err


def test_an_unattended_session_is_refused(w, monkeypatch):
    with pytest.raises(I.Refused) as e:
        w.install(environ={"ASCENDER_UNATTENDED": "1"})
    assert "unattended" in str(e.value)
    monkeypatch.setenv("ASCENDER_UNATTENDED", "1")
    rc, _, err = run_cli("--go", str(w.go))
    assert rc == 1 and "attended" in err
    assert w.calls() == [] and not w.root.exists()


def test_from_clone_uses_that_clone_and_fetches_the_commit(w):
    owner = w.tmp / "owner-clone"
    _g(w.tmp, "clone", "-q", f"file://{w.host}", str(owner))
    # A newer pinned commit the owner's clone lacks: fetched from its origin.
    (w.host / "blis.py").write_text(BLIS + "# two\n")
    _g(w.host, "commit", "-qam", "two")
    two = _g(w.host, "rev-parse", "HEAD")
    _g(w.host, "tag", "-a", "v0.0.2", "-m", "v0.0.2")
    w.pin(None, commit=two)["ref"] = "v0.0.2"
    res = w.install(from_clone=owner)
    assert res["clone"] == str(owner.resolve())
    assert any("fetched" in n for n in res["notes"])
    assert not (w.root / "src").exists()
    assert w.target.read_text().endswith("# two\n")


def test_a_moved_tag_is_refused(w):
    (w.host / "blis.py").write_text(BLIS + "# two\n")
    _g(w.host, "commit", "-qam", "two")
    _g(w.host, "tag", "-f", "-a", "v0.0.1", "-m", "moved")
    with pytest.raises(I.Refused) as e:
        w.install()
    assert "the tag moved" in str(e.value) and not w.target.exists()


def test_a_tag_moved_after_the_first_clone_is_refused(w):
    # The first install clones while the tag is at the lock's commit.
    w.install()
    clone = w.root.resolve() / "src" / "host.git"
    # Then the tag moves on the code host. The bare clone's own tag does not
    # follow (Ascender's fetches add no tags), so origin is asked.
    (w.host / "blis.py").write_text(BLIS + "# two\n")
    _g(w.host, "commit", "-qam", "two")
    two = _g(w.host, "rev-parse", "HEAD")
    _g(w.host, "tag", "-f", "-a", "v0.0.1", "-m", "moved")
    assert G.full_commit(str(clone), "refs/tags/v0.0.1") == w.commit
    with pytest.raises(I.Refused) as e:
        w.install(redo=True)
    assert "the tag moved" in str(e.value) and two[:12] in str(e.value)
    assert len(w.calls()) == 1                       # nothing built the second time


def test_the_clone_tag_is_used_when_origin_cant_be_asked(w):
    w.install()
    w.host.rename(w.tmp / "host-gone")
    res = w.install(redo=True)
    assert res["state"] == "installed"
    assert any("checked in the clone only" in n for n in res["notes"])


def test_from_clone_must_be_a_clone(w):
    (w.tmp / "not-a-clone").mkdir()
    with pytest.raises(I.Refused):
        w.install(from_clone=w.tmp / "not-a-clone")


def test_the_temp_folder_is_removed_when_the_build_fails(w, monkeypatch):
    monkeypatch.setenv("FAKE_GO_MODE", "fail")
    with pytest.raises(I.CantRun) as e:
        w.install()
    assert e.value.code == 2 and "made-up: the build failed" in str(e.value)
    assert w.leftovers() == [] and not w.target.exists()


def test_a_timeout_stops_only_the_build_it_started(w, monkeypatch):
    monkeypatch.setenv("FAKE_GO_MODE", "hang")
    other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"],
                             stdin=subprocess.DEVNULL)
    state: dict = {}
    try:
        with pytest.raises(I.CantRun) as e:
            w.install(timeout=1, state=state)
        assert "longer than 1 s" in str(e.value)
        assert state["proc"].poll() is not None        # its own build: stopped
        assert other.poll() is None                     # anything else: untouched
        assert w.leftovers() == []
    finally:
        other.terminate()
        other.wait(timeout=10)


def test_the_platform_is_the_hardware_not_this_python():
    # An x86_64 Python run by Rosetta on an Apple Silicon Mac.
    assert U.native_platform("darwin", "x86_64", translated=True) == "darwin/arm64"
    assert U.native_platform("darwin", "x86_64", translated=False) == "darwin/amd64"
    assert U.native_platform("darwin", "arm64", translated=False) == "darwin/arm64"
    assert U.native_platform("linux", "x86_64", translated=True) == "linux/amd64"
    assert U.native_platform("linux", "aarch64") == "linux/arm64"


@pytest.mark.parametrize("how", ["shell", "lock"])
def test_go_building_for_another_platform_is_refused(w, monkeypatch, how):
    w.pin(None)
    if how == "shell":
        monkeypatch.setenv("GOARCH", "amd64")        # exported in the owner's shell
    else:
        w.ent["binary"]["build"]["env"]["GOARCH"] = "amd64"
    with pytest.raises(I.Refused) as e:
        w.install()
    assert "Go would build for darwin/amd64, and this computer is darwin/arm64" in str(e.value)
    assert "nothing was built" in str(e.value)
    assert w.calls() == [] and not w.target.exists()
    assert not U.blis_record_path(w.target).exists()


def test_a_lock_build_that_is_not_an_argv_is_refused(w):
    ent = w.pin(built_sha())
    ent["binary"]["build"]["args"] = "build -o <output> ."
    with pytest.raises(I.CantRun):
        w.install()
    ent["binary"]["build"]["args"] = list(ARGS)
    ent["binary"]["build"]["env"] = {"bad name": "1"}
    with pytest.raises(I.CantRun):
        w.install()
    assert w.leftovers() == []


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def test_the_command_prints_the_lock_line_for_a_new_platform(w):
    w.pin(None)
    rc, out, _ = run_cli("--go", str(w.go))
    assert rc == 0
    assert "install record" in out and "upstreams.blis.binaries" in out
    assert f'"darwin/arm64": {{"sha256": "{built_sha()}"}}' in out
    rc, out, _ = run_cli("--go", str(w.go))
    assert rc == 0 and "already the pinned BLIS binary" in out
    rc, out, _ = run_cli("--go", str(w.go), "--json")
    assert rc == 0 and json.loads(out)["state"] == "already"


def test_a_root_that_is_not_saved_says_how_to_save_it(w):
    other = w.tmp / "elsewhere"
    rc, out, _ = run_cli("--go", str(w.go), "--root", str(other))
    assert rc == 0 and f"blis_apparatus_root: {other}" in out
    assert (other / "bin" / "blis-test").is_file()


def test_an_unsaved_root_with_no_lock_hash_still_exits_0(w, monkeypatch):
    # No lock hash for this platform and a --root that is not the saved one:
    # the facts step waits for the root to be saved, by design. The install
    # itself worked, so the exit code is 0. The root is given relative, and
    # the line to save is the absolute folder the binary went into.
    w.pin(None)
    w.save_root(None)
    monkeypatch.chdir(w.tmp)
    rc, out, err = run_cli("--go", str(w.go), "--root", "rel-root")
    where = (w.tmp / "rel-root").resolve()
    assert rc == 0, err
    assert (where / "bin" / "blis-test").is_file()
    assert f"    blis_apparatus_root: {where}\n" in out
    assert "BLIS facts: not made yet" in out and err == ""
    rc, out, _ = run_cli("--go", str(w.go), "--root", "rel-root", "--json")
    assert rc == 0 and json.loads(out)["root"] == str(where)


def test_a_bad_hash_exits_1_and_a_failed_build_exits_2(w, monkeypatch):
    w.pin("0" * 64)
    assert run_cli("--go", str(w.go))[0] == 1
    w.pin(built_sha())
    monkeypatch.setenv("FAKE_GO_MODE", "fail")
    assert run_cli("--go", str(w.go))[0] == 2


def test_doctor_points_to_the_command_when_the_binary_is_missing(w):
    info = doctor.blis_binary_info(str(w.root))
    assert info["present"] is False and "ascender sim install" in info["problem"]
    w.install()
    info = doctor.blis_binary_info(str(w.root))
    assert info["sha256_ok"] is True and info["facts_ok"] is True


def test_the_missing_binary_message_names_the_command(w):
    assert "ascender sim install" in F.binary_problems(w.target)[0]


# --------------------------------------------------------------------------- #
# git archive, through ascender.checkouts only
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("args", [
    ["archive", "--format=tar", "a" * 40],                         # no -C
    ["-C", "/x", "archive", "a" * 40],                             # no format
    ["-C", "/x", "archive", "--format=tar.gz", "a" * 40],          # a filter command
    ["-C", "/x", "archive", "--format=tar", "abc123"],             # short sha
    ["-C", "/x", "archive", "--format=tar", "--remote=x", "a" * 40],
    ["-C", "/x", "archive", "--format=tar", "--output=/tmp/x", "a" * 40],
    ["-C", "/x", "archive", "--format=tar", "a" * 40, "extra"],
])
def test_archive_has_one_shape(args):
    with pytest.raises(G.GitNotAllowed):
        G.check(args)


def test_archive_runs_only_through_archive_tree(w, tmp_path):
    assert G.check(["-C", "/x", "archive", "--format=tar", "a" * 40])
    with pytest.raises(G.GitNotAllowed):
        G.git("-C", str(w.host), "archive", "--format=tar", w.commit)
    dest = tmp_path / "tree"
    dest.mkdir()
    assert G.archive_tree(str(w.host), w.commit, dest) is None
    assert (dest / "blis.py").read_text() == BLIS and not (dest / ".git").exists()
    assert "not a new empty folder" in G.archive_tree(str(w.host), w.commit, dest)
    other = tmp_path / "tree2"
    other.mkdir()
    assert "git archive failed" in G.archive_tree(str(w.host), "f" * 40, other)


def test_archive_tree_without_the_data_filter(w, tmp_path, monkeypatch):
    # Python before 3.11.4 has no tarfile filters: archive_tree checks each
    # member itself instead of crashing on the filter argument.
    import tarfile
    import warnings
    monkeypatch.delattr(tarfile, "data_filter")
    dest = tmp_path / "tree"
    dest.mkdir()
    with warnings.catch_warnings():
        # Newer Pythons warn about extractall with no filter; old ones don't.
        warnings.simplefilter("ignore", DeprecationWarning)
        assert G.archive_tree(str(w.host), w.commit, dest) is None
    assert (dest / "blis.py").read_text() == BLIS


def _member(name, kind=None, link=""):
    import tarfile
    m = tarfile.TarInfo(name)
    if kind:
        m.type = kind
    m.linkname = link
    return m


def test_the_member_check_refuses_what_the_data_filter_would(tmp_path):
    import tarfile
    ok = [_member("a"), _member("d", tarfile.DIRTYPE), _member("d/b"),
          _member("d/l", tarfile.SYMTYPE, "../a"), _member("h", tarfile.LNKTYPE, "d/b")]
    assert G._unsafe_member(ok, tmp_path) is None
    for bad, words in ((_member("../x"), "outside"), (_member("/etc/x"), "outside"),
                       (_member("d/../../x"), "outside"),
                       (_member("l", tarfile.SYMTYPE, "/etc"), "links outside"),
                       (_member("l", tarfile.SYMTYPE, "../.."), "links outside"),
                       (_member("h", tarfile.LNKTYPE, "../x"), "links outside"),
                       (_member("dev", tarfile.CHRTYPE), "not a plain file")):
        why = G._unsafe_member(ok + [bad], tmp_path)
        assert why and words in why, bad.name


# --------------------------------------------------------------------------- #
# The docs name the per-platform pin, not the old single sha256
# --------------------------------------------------------------------------- #


def test_the_docs_name_the_per_platform_pin():
    refs = Path(U.__file__).resolve().parents[2] / "skills" / "investigation" / "references"
    protocol = (refs / "runtime-protocol.md").read_text()
    assert "`blis.binary.sha256`" not in protocol          # the old single pin
    assert "blis.binaries[" in protocol and "install record" in protocol
    readme = (refs / "upstreams" / "README.md").read_text()
    # The bump steps: install prints what the new binary printed, and a
    # hand build needs its own line in `binaries` (it has no install record).
    assert "prints what the new binary's `blis version --json` printed" in readme
    assert "add its line to `binaries`\n   yourself" in readme

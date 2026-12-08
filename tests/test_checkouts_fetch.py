"""Fetching and cloning (ascender.checkouts, ascender.cases.versions).

Ascender fetches a commit a clone lacks from the clone's `origin`, by sha,
and clones a repo repos.yaml gives a url for, into its own folder. It only
reads from the code host: a fetch adds objects and nothing else, and every
other shape of fetch, ls-remote or clone is refused. The code hosts here are
local repos (a path or file://); conftest.py lets git use `file` only, so no
test reaches the network.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path

import pytest

from ascender import checkouts
from ascender.cases import versions

SHA = "0123456789abcdef0123456789abcdef01234567"
OPTS = list(checkouts.FETCH_OPTIONS)
CLONE = list(checkouts.CLONE_OPTIONS)


def _g(cwd: Path, *args: str) -> str:
    env = dict(os.environ, GIT_CONFIG_NOSYSTEM="1", GIT_CONFIG_GLOBAL=os.devnull)
    return subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t",
                           "-c", "commit.gpgsign=false", "-c", "tag.gpgsign=false", *args],
                          cwd=cwd, check=True, capture_output=True, text=True, timeout=60,
                          stdin=subprocess.DEVNULL, env=env).stdout.strip()


def _commit(repo: Path, text: str) -> str:
    (repo / "f.txt").write_text(text)
    _g(repo, "add", "f.txt")
    _g(repo, "commit", "-qm", text)
    return _g(repo, "rev-parse", "HEAD")


@pytest.fixture
def host(tmp_path):
    """A fake code host, the owner's clone of it, then newer commits on the
    host the clone lacks: `side` (a branch tip), `mid` (not a tip) and an
    annotated tag `v2` on `side`."""
    up = tmp_path / "host"
    up.mkdir()
    _g(up, "init", "-q", "-b", "main")
    first = _commit(up, "one")
    clone = tmp_path / "owner-clone"
    _g(tmp_path, "clone", "-q", f"file://{up}", str(clone))
    _g(up, "checkout", "-qb", "side")
    mid = _commit(up, "two")
    side = _commit(up, "three")
    _g(up, "tag", "-a", "v2", "-m", "v2")
    _g(up, "checkout", "-q", "main")
    return {"up": up, "clone": clone, "first": first, "mid": mid, "side": side}


def _state(clone: Path) -> dict:
    """Everything in a clone but its objects: refs, settings, index, files."""
    return {p.relative_to(clone).as_posix(): p.read_bytes() for p in sorted(clone.rglob("*"))
            if p.is_file() and not p.relative_to(clone).as_posix().startswith(".git/objects/")}


def _has(clone: Path, sha: str) -> bool:
    return checkouts.full_commit(str(clone), sha) == sha


# --------------------------------------------------------------------------- #
# Only the exact shapes run; everything else is refused
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("args", [
    # fetch
    ["-C", "x", "fetch", *OPTS, "upstream", SHA],                  # another remote
    ["-C", "x", "fetch", *OPTS, "file:///tmp/r", SHA],             # a URL, not origin
    ["-C", "x", "fetch", *OPTS, "origin"],                         # no sha
    ["-C", "x", "fetch", *OPTS, "origin", SHA[:12]],               # a short sha
    ["-C", "x", "fetch", *OPTS, "origin", "main:main"],            # a refspec: moves a branch
    ["-C", "x", "fetch", *OPTS, "origin", f"{SHA}:refs/heads/x"],
    ["-C", "x", "fetch", *OPTS, "origin", "+refs/heads/*:refs/heads/*"],
    ["-C", "x", "fetch", *OPTS, "origin", SHA.upper()],
    ["-C", "x", "fetch", *OPTS, "origin", *[SHA] * (checkouts.MAX_SHAS + 1)],
    ["-C", "x", "fetch", *OPTS, "--upload-pack=sh", "origin", SHA],
    ["-C", "x", "fetch", "--upload-pack", "sh", *OPTS, "origin", SHA],
    ["-C", "x", "fetch", *OPTS, "-c", "a=b", "origin", SHA],
    ["-C", "x", "fetch", *OPTS, "--config=a=b", "origin", SHA],
    ["-C", "x", "fetch", *OPTS, "--all", SHA],
    ["-C", "x", "fetch", *OPTS[:-1], "origin", SHA],               # an option missing
    ["-C", "x", "fetch", *reversed(OPTS), "origin", SHA],          # wrong order
    ["-C", "x", "fetch", *OPTS, "--depth=1", "origin", SHA],
    ["-C", "x", "fetch", "--quiet", "origin", SHA],                # would write FETCH_HEAD
    ["fetch", *OPTS, "origin", SHA],                               # no -C
    ["-c", "protocol.ext.allow=always", "-C", "x", "fetch", *OPTS, "origin", SHA],
    ["-C", "x", "-c", "a=b", "fetch", *OPTS, "origin", SHA],
    # ls-remote
    ["-C", "x", "ls-remote", "upstream", "refs/heads/*"],
    ["-C", "x", "ls-remote", "origin"],                            # every ref
    ["-C", "x", "ls-remote", "origin", "refs/remotes/*"],
    ["-C", "x", "ls-remote", "origin", "refs/tags/../heads/x"],
    ["-C", "x", "ls-remote", "origin", "refs/tags/-x"],
    ["-C", "x", "ls-remote", "--upload-pack=sh", "origin", "refs/heads/*"],
    ["-C", "x", "ls-remote", "origin", "--upload-pack=sh"],
    ["-C", "x", "ls-remote", "file:///tmp/r", "refs/heads/*"],
    ["ls-remote", "origin", "refs/heads/*"],                       # no -C
    # clone
    ["clone", *CLONE, "--", "file:///tmp/r"],                      # no folder
    ["clone", *CLONE, "file:///tmp/r", "/tmp/new"],                # no --
    ["clone", "--quiet", "--", "file:///tmp/r", "/tmp/new"],       # not bare, with template
    ["clone", *CLONE, "--upload-pack=sh", "--", "file:///tmp/r", "/tmp/new"],
    ["clone", "-u", "sh", *CLONE, "--", "file:///tmp/r", "/tmp/new"],
    ["clone", *CLONE, "--config=core.hooksPath=/tmp", "--", "file:///tmp/r", "/tmp/new"],
    ["clone", *CLONE, "-c", "a=b", "--", "file:///tmp/r", "/tmp/new"],
    ["clone", "--bare", "--quiet", "--template=/tmp/t", "--no-recurse-submodules", "--",
     "file:///tmp/r", "/tmp/new"],
    ["clone", "--bare", "--quiet", "--template=", "--recurse-submodules", "--",
     "file:///tmp/r", "/tmp/new"],
    ["clone", *CLONE, "--", "ext::sh -c touch% /tmp/pwned", "/tmp/new"],
    ["clone", *CLONE, "--", "fd::3", "/tmp/new"],
    ["clone", *CLONE, "--", "-oProxyCommand=sh", "/tmp/new"],
    ["clone", *CLONE, "--", "ssh://-oProxyCommand=sh/x", "/tmp/new"],
    ["clone", *CLONE, "--", "git@host:-x", "/tmp/new"],
    ["clone", *CLONE, "--", "http://example.com/r.git", "/tmp/new"],   # plain http
    ["clone", *CLONE, "--", "relative/path", "/tmp/new"],
    ["clone", *CLONE, "--", "file:///tmp/r", "relative/new"],
    ["clone", *CLONE, "--", "file:///tmp/r", "/tmp/new", "extra"],
    ["-C", "x", "clone", *CLONE, "--", "file:///tmp/r", "/tmp/new"],
    # never these
    ["-C", "x", "push", "origin", "main"], ["-C", "x", "pull"], ["-C", "x", "checkout", "main"],
    ["-C", "x", "config", "a.b", "c"], ["-C", "x", "remote", "set-url", "origin", "x"],
    ["-C", "x", "tag", "v1"], ["-C", "x", "update-ref", "refs/heads/x", SHA],
])
def test_any_other_fetch_ls_remote_or_clone_is_refused(args):
    with pytest.raises(checkouts.GitNotAllowed):
        checkouts.check(args)


@pytest.mark.parametrize("args", [
    ["-C", "x", "fetch", *OPTS, "origin", SHA],
    ["-C", "x", "fetch", *OPTS, "origin", SHA, "f" * 40],
    ["-C", "x", "ls-remote", "origin", "refs/heads/*", "refs/tags/*"],
    ["-C", "x", "ls-remote", "origin", "refs/tags/v0.11.0"],
    ["clone", *CLONE, "--", "https://github.com/vllm-project/vllm.git", "/tmp/c/vllm.git"],
    ["clone", *CLONE, "--", "git@github.com:org/router.git", "/tmp/c/r.git"],
    ["clone", *CLONE, "--", "ssh://git@host:22/org/r.git", "/tmp/c/r.git"],
    ["clone", *CLONE, "--", "file:///tmp/r", "/tmp/c/r.git"],
    ["clone", *CLONE, "--", "/tmp/r", "/tmp/c/r.git"],
])
def test_the_exact_shapes_are_let_through(args):
    assert checkouts.check(args) == args


def test_push_and_pull_are_never_allowed_and_only_three_commands_reach_the_host():
    assert not [a for a in checkouts.ALLOWED if a[0] in ("push", "pull", "config", "checkout")]
    assert checkouts.NETWORK == ("fetch", "ls-remote", "clone")
    assert {"--no-tags", "--refmap=", "--no-write-fetch-head"} <= set(checkouts.FETCH_OPTIONS)
    assert {"--bare", "--template="} <= set(checkouts.CLONE_OPTIONS)


# --------------------------------------------------------------------------- #
# A fetch adds objects and nothing else
# --------------------------------------------------------------------------- #


def test_a_full_sha_fetch_adds_objects_and_nothing_else(host):
    clone = host["clone"]
    before = _state(clone)
    refs = _g(clone, "for-each-ref")
    got = checkouts.fetch_commit(str(clone), host["mid"])      # not a branch tip
    assert got == {"full": host["mid"], "fetched": True, "why": None,
                   "origin": f"file://{host['up']}"}
    assert _has(clone, host["mid"])
    assert _state(clone) == before
    assert _g(clone, "for-each-ref") == refs
    assert not (clone / ".git" / "FETCH_HEAD").exists()
    assert _g(clone, "tag") == ""                              # v2 was not pulled in
    # Held already: nothing runs.
    assert checkouts.fetch_commit(str(clone), host["mid"])["fetched"] is False


def test_a_short_sha_is_found_among_the_tips_origin_lists(host):
    clone = host["clone"]
    before = _state(clone)
    got = checkouts.fetch_commit(str(clone), host["side"][:10])
    assert (got["full"], got["fetched"]) == (host["side"], True)
    assert _state(clone) == before


def test_a_short_sha_no_tip_starts_with_needs_the_full_sha(host):
    got = checkouts.fetch_commit(str(host["clone"]), "abcdef0")
    assert got["full"] is None and "the full sha is needed" in got["why"]


def test_a_sha_the_host_does_not_have_says_so(host):
    got = checkouts.fetch_commit(str(host["clone"]), SHA)
    assert got["full"] is None and got["why"] == "the code host has no such commit"


def test_a_clone_with_no_origin_or_a_lost_origin_says_so(host, tmp_path):
    clone = host["clone"]
    _g(clone, "remote", "set-url", "origin", str(tmp_path / "gone"))
    assert checkouts.fetch_commit(str(clone), host["mid"])["why"] == \
        "the remote repository was not found"
    _g(clone, "remote", "remove", "origin")
    got = checkouts.fetch_commit(str(clone), host["mid"])
    assert got["full"] is None and "no `origin` remote" in got["why"]


def test_a_shallow_clone_is_not_fetched_into(host, tmp_path):
    shallow = tmp_path / "shallow"
    _g(tmp_path, "clone", "-q", "--depth=1", f"file://{host['up']}", str(shallow))
    before = _state(shallow)
    got = checkouts.fetch_commit(str(shallow), host["mid"])
    assert got["full"] is None and "shallow" in got["why"]
    assert _state(shallow) == before


def test_an_annotated_tag_on_origin_gives_its_commit_and_writes_no_tag(host):
    clone = host["clone"]
    before = _state(clone)
    got = checkouts.fetch_tag(str(clone), "v2")
    assert got == {"full": host["side"], "fetched": True, "where": "origin", "why": None}
    assert _g(clone, "tag") == "" and _state(clone) == before
    assert checkouts.fetch_tag(str(clone), "v9")["why"] == "origin has no tag v9 either"
    assert checkouts.fetch_tag(str(clone), "../x")["why"] == "not a tag name Ascender looks up"


def test_a_tag_the_clone_holds_is_read_from_the_clone(host):
    _g(host["clone"], "tag", "v1")
    assert checkouts.fetch_tag(str(host["clone"]), "v1") == \
        {"full": host["first"], "fetched": False, "where": "clone", "why": None}


def test_an_https_origin_in_a_test_fails_at_once_without_the_network(host):
    """conftest.py: git may use `file` only here."""
    assert os.environ["GIT_ALLOW_PROTOCOL"] == "file"
    _g(host["clone"], "remote", "set-url", "origin", "https://github.com/org/none.git")
    got = checkouts.fetch_commit(str(host["clone"]), SHA)
    assert got["why"] == "the remote's transport is not one Ascender uses"


@pytest.mark.parametrize("stderr,why", [
    ("fatal: remote error: upload-pack: not our ref " + SHA, "the code host has no such commit"),
    ("error: Server does not allow request for unadvertised object x",
     "the code host has no such commit"),
    ("fatal: could not read Username for 'https://github.com': terminal prompts disabled",
     "the code host refused access (a password or key is needed)"),
    ("git@github.com: Permission denied (publickey).",
     "the code host refused access (a password or key is needed)"),
    ("timed out after 600s", "it timed out"),
    ("fatal: transport 'https' not allowed", "the remote's transport is not one Ascender uses"),
    ("fatal: '/x' does not appear to be a git repository", "the remote repository was not found"),
    ("remote: Repository not found.", "the remote repository was not found"),
    ("fatal: unable to access 'https://x/': Could not resolve host: x",
     "the code host could not be reached"),
    ("", "the code host could not be reached"),
])
def test_failures_are_said_in_fixed_words(stderr, why):
    assert checkouts.failure(stderr) == why


# --------------------------------------------------------------------------- #
# No password prompt; git is run through its own handle
# --------------------------------------------------------------------------- #


def test_the_network_environment_never_prompts():
    env = checkouts.network_env({"GIT_ASKPASS": "/bin/askpass", "SSH_ASKPASS": "/bin/a",
                                 "HOME": "/h"})
    assert env["GIT_TERMINAL_PROMPT"] == "0" and env["GCM_INTERACTIVE"] == "never"
    assert env["SSH_ASKPASS_REQUIRE"] == "never"
    assert "GIT_ASKPASS" not in env and "SSH_ASKPASS" not in env and env["HOME"] == "/h"
    assert env["GIT_ALLOW_PROTOCOL"] == "https:ssh:git:file"
    assert checkouts.network_env({"GIT_ALLOW_PROTOCOL": "file"})["GIT_ALLOW_PROTOCOL"] == "file"


def test_network_commands_run_in_their_own_session_with_that_environment(monkeypatch):
    seen = []

    def run(cmd, **kw):
        seen.append((cmd, kw))
        if kw.get("timeout") == checkouts.TIMEOUT["fetch"]:
            raise subprocess.TimeoutExpired(cmd, kw["timeout"])
        return subprocess.CompletedProcess(cmd, 0, "", "")

    monkeypatch.setattr(checkouts.subprocess, "run", run)
    checkouts.git("-C", "/x", "rev-parse", "HEAD")
    r = checkouts.git("-C", "/x", "fetch", *OPTS, "origin", SHA)
    checkouts.git("-C", "/x", "ls-remote", "origin", "refs/heads/*")
    plain, fetch, ls = seen
    assert "env" not in plain[1] and "start_new_session" not in plain[1]
    for _, kw in (fetch, ls):
        assert kw["start_new_session"] is True and kw["stdin"] == subprocess.DEVNULL
        assert kw["env"]["GIT_TERMINAL_PROMPT"] == "0"
    assert (r.returncode, r.stderr) == (-1, "timed out after 600s")
    assert checkouts.failure(r.stderr) == "it timed out"


# --------------------------------------------------------------------------- #
# Cloning
# --------------------------------------------------------------------------- #


def test_a_new_clone_is_bare_and_has_no_hooks(host, tmp_path):
    dest = tmp_path / "own" / "r.git"
    assert checkouts.make_clone(f"file://{host['up']}", dest) == {"ok": True, "why": None}
    assert _g(dest, "rev-parse", "--is-bare-repository") == "true"
    hooks = dest / "hooks"
    assert not hooks.exists() or not any(hooks.iterdir())
    assert checkouts.origin_url(str(dest)) == f"file://{host['up']}"
    # It can give a checkout, and fetch a commit it lacks.
    assert checkouts.fetch_commit(str(dest), host["mid"])["full"] == host["mid"]
    again = checkouts.make_clone(f"file://{host['up']}", dest)
    assert again["ok"] is False and "already exists" in again["why"]


def test_a_clone_that_cannot_be_made_says_why(tmp_path):
    got = checkouts.make_clone(f"file://{tmp_path / 'none'}", tmp_path / "c" / "r.git")
    assert got == {"ok": False, "why": "the remote repository was not found"}
    got = checkouts.make_clone("ext::sh -c x", tmp_path / "c" / "e.git")
    assert got["ok"] is False and "refused" in got["why"]


# --------------------------------------------------------------------------- #
# versions: which clone a repo uses
# --------------------------------------------------------------------------- #


def _repos(ws: Path, text: str) -> None:
    ws.mkdir(parents=True, exist_ok=True)
    (ws / "repos.yaml").write_text(text)


def test_the_named_clone_is_used_when_it_is_a_clone(host, tmp_path):
    ws = tmp_path / "ws"
    _repos(ws, f"repos:\n  - name: r\n    clone: {host['clone']}\n    url: file:///nope\n"
               "    components: [x]\n")
    (repo,) = versions.load_repos(ws)
    assert versions.ensure_clone(ws, repo) == \
        {"clone": str(host["clone"]), "made": False, "note": None, "why": None}
    assert not (ws / "clones").exists()


def test_no_clone_and_no_url_is_said(tmp_path):
    ws = tmp_path / "ws"
    _repos(ws, f"repos:\n  - name: r\n    clone: {tmp_path / 'gone'}\n    components: [x]\n")
    got = versions.ensure_clone(ws, versions.load_repos(ws)[0])
    assert got["clone"] is None and "gives no url for r" in got["why"]
    assert not (tmp_path / "gone").exists() and not (ws / "clones").exists()


def test_a_url_gives_ascenders_own_clone_once(host, tmp_path):
    ws = tmp_path / "ws"
    url = f"file://{host['up']}"
    _repos(ws, f"repos:\n  - name: r\n    url: {url}\n    components: [x]\n")
    repo = versions.load_repos(ws)[0]
    got = versions.ensure_clone(ws, repo)
    own = (ws / "clones" / "r.git").resolve()
    assert got == {"clone": str(own), "made": True, "note": None, "why": None}
    assert (ws / "clones" / ".gitignore").read_text().splitlines()[-1] == "*"
    assert versions.ensure_clone(ws, repo)["made"] is False
    # repos.yaml now gives another url: Ascender does not reuse or change it.
    got = versions.ensure_clone(ws, dict(repo, url="file:///elsewhere"))
    assert got["clone"] is None and "remove" in got["why"]
    assert checkouts.origin_url(str(own)) == url


def test_a_folder_in_the_way_is_left_alone(tmp_path):
    ws = tmp_path / "ws"
    _repos(ws, "repos:\n  - name: r\n    url: file:///x\n    components: [x]\n")
    (ws / "clones" / "r.git").mkdir(parents=True)
    (ws / "clones" / "r.git" / "mine").write_text("keep")
    got = versions.ensure_clone(ws, versions.load_repos(ws)[0])
    assert got["clone"] is None and "leaves it alone" in got["why"]
    assert (ws / "clones" / "r.git" / "mine").read_text() == "keep"


def test_clones_dir_is_relative_to_the_workspace_unless_absolute(tmp_path):
    ws = tmp_path / "ws"
    _repos(ws, "repos: []\n")
    assert versions.clones_dir(ws) == (ws / "clones").resolve()
    _repos(ws, "clones_dir: mine\nrepos: []\n")
    assert versions.clones_dir(ws) == (ws / "mine").resolve()
    _repos(ws, f"clones_dir: {tmp_path / 'abs'}\nrepos: []\n")
    assert versions.clones_dir(ws) == (tmp_path / "abs").resolve()
    _repos(ws, "clones_dir: ~/c\nrepos: []\n")
    assert versions.clones_dir(ws) == (Path.home() / "c").resolve()


@pytest.mark.parametrize("entry", [
    "name: r\n    components: [x]",                                   # neither
    "name: r\n    url: 'ext::sh -c x'\n    components: [x]",
    "name: r\n    url: http://example.com/r.git\n    components: [x]",
    "name: ../r\n    url: file:///x\n    components: [x]",
])
def test_a_bad_repo_entry_is_refused(tmp_path, entry):
    ws = tmp_path / "ws"
    _repos(ws, f"repos:\n  - {entry}\n")
    with pytest.raises(versions.VersionError):
        versions.load_repos(ws)

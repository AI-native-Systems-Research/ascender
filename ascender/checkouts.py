"""git, for code checkouts and code reviews only (plan Phase 4, Open and
Close; A19; Phase 5, the code-diff review).

Ascender makes and removes one checkout per repo per case, as a linked git
worktree of a local clone, reads which commit a clone holds, and, for the
code-diff review of a new llm-d or vLLM version (ascender.codereview),
lists the commits and the changed files between two commits. When a clone
lacks a commit it needs, it fetches that commit from the clone's `origin`;
when it needs a repo it has no clone of, it makes its own clone. It runs
git only through `git()` below, and only these:

    rev-parse          which commit; does the clone hold it
    remote get-url     the clone's `origin` (a study needs one)
    worktree add       a checkout at the pool's commit (`--detach`)
    worktree remove    after safe_to_remove (below) says the checkout is safe
    log                the commits between two commits (read only)
    diff --name-status the files changed between two commits (read only)
    status --porcelain whether a checkout still holds the pool's code, unchanged
                       (read only; Phase 7: a code-change case stays at rung 1),
                       and whether it is safe to remove
    fetch              commits by their full sha, from `origin` only, with the
                       fixed options in FETCH_OPTIONS (below)
    ls-remote          the refs `origin` has (read only, writes nothing)
    clone              a new bare clone of a repo URL, into a new folder
                       Ascender owns, with the fixed options in CLONE_OPTIONS
    archive            the files of one commit, as a tar on stdout (read only:
                       `ascender sim install` unpacks it into a new empty
                       folder to build the pinned BLIS; archive_tree below)

After the command, options that would write a file, start another program,
read outside the clone or change git's settings are refused: `--output...`,
`--ext-diff`, `--textconv`, `--exec...`, `--no-index`, `-c`, `--config...`,
`--git-dir`, `--work-tree`, `--upload-pack`, `--receive-pack`,
`--show-signature` and a `%G` format (both start gpg). A `-c` before the
command is refused too: only `-C <clone>` may come first.

`fetch`, `ls-remote` and `clone` reach the code host, so each must have one
exact shape, and anything else is refused:

    -C <clone> fetch <FETCH_OPTIONS> origin <40-hex sha>...
    -C <clone> ls-remote origin <refs/heads/*|refs/tags/*|refs/tags/<tag>>...
    clone <CLONE_OPTIONS> -- <url> <absolute new folder>

`archive` reaches nothing but the clone, and has one exact shape too:

    -C <clone> archive --format=tar <40-hex sha>

(no `--remote`, no `--output`, no other format, whose filter command git
would start). They only read from the code host. A fetch by sha adds objects to the clone
and nothing else: no branch, remote-tracking ref or tag moves (`--refmap=`,
`--no-tags`), no FETCH_HEAD (`--no-write-fetch-head`), no gc, maintenance
or commit-graph run, no submodule fetch, and git's settings, the index and
the working tree are not touched. The URL of a clone must be https, ssh
(`ssh://` or `user@host:path`), git, file or an absolute path; `ext::` and
other transports that run a program are refused, and git is told the same
(GIT_ALLOW_PROTOCOL, unless it is already set). These three never wait for
a password: GIT_TERMINAL_PROMPT=0, no askpass program, and a new session
with no terminal, so ssh can't ask either; a credential helper the owner
set up still works. Never push, pull, check out a branch, or change git's
settings in a clone.
"""
from __future__ import annotations

import json
import os
import re
import sqlite3
import subprocess
from pathlib import Path
from typing import Any, Optional, Sequence

ALLOWED = (("rev-parse",), ("remote", "get-url"), ("worktree", "add"),
           ("worktree", "remove"), ("log",), ("diff", "--name-status"),
           ("status", "--porcelain"), ("fetch",), ("ls-remote",), ("clone",),
           ("archive",))
#: Refused when an argument after the command starts with one of these.
REFUSED_PREFIXES = ("--output", "--ext-diff", "--textconv", "--exec", "--config",
                    "--git-dir", "--work-tree", "--upload-pack", "--receive-pack",
                    "--show-signature")
#: Refused when an argument after the command is exactly one of these.
REFUSED_EXACT = ("--no-index",)

#: The commands that reach the code host. Each has one exact shape.
NETWORK = ("fetch", "ls-remote", "clone")
#: Every fetch runs with exactly these, in this order: objects only.
FETCH_OPTIONS = ("--quiet", "--no-tags", "--refmap=", "--no-write-fetch-head",
                 "--no-recurse-submodules", "--no-auto-gc", "--no-auto-maintenance",
                 "--no-write-commit-graph", "--no-prune", "--no-prune-tags")
#: Every clone runs with exactly these: bare (no working tree to change), and
#: no template, so the owner's template hooks are not copied in.
CLONE_OPTIONS = ("--bare", "--quiet", "--template=", "--no-recurse-submodules")
REMOTE = "origin"
MAX_SHAS = 200
FULL_SHA = re.compile(r"^[0-9a-f]{40}$")
_TAG = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._/-]{0,127}$")
_URLS = (re.compile(r"^https://[A-Za-z0-9][^\s]*$"),
         re.compile(r"^git://[A-Za-z0-9][^\s]*$"),
         re.compile(r"^ssh://([A-Za-z0-9._-]+@)?[A-Za-z0-9][A-Za-z0-9.-]*(:\d+)?/[^\s]*$"),
         re.compile(r"^[A-Za-z0-9._-]+@[A-Za-z0-9][A-Za-z0-9.-]*:[^\s-][^\s]*$"),
         re.compile(r"^file:///[^\s]*$"),
         re.compile(r"^/[^\s]*$"))
#: The transports git may use for these commands, unless the environment
#: already names its own list (the tests name `file` only: no network).
PROTOCOLS = "https:ssh:git:file"
TIMEOUT = {"fetch": 600, "ls-remote": 120, "clone": 1800}
#: The one shape of `archive`: `-C <clone> archive --format=tar <full sha>`.
ARCHIVE_OPTIONS = ("--format=tar",)
ARCHIVE_TIMEOUT = 600


class GitNotAllowed(ValueError):
    pass


def _refused(arg: str) -> bool:
    if arg.startswith(REFUSED_PREFIXES) or arg in REFUSED_EXACT:
        return True
    if arg.startswith("-c") and not arg.startswith("--"):     # -c name=value
        return True
    return "%G" in arg                                        # a signature format runs gpg


def url_ok(url: str) -> bool:
    """A URL git may clone from: https, git, ssh, file, or an absolute path;
    never a transport that runs a program (`ext::`, `fd::`, `<helper>::`)."""
    u = str(url or "")
    return "::" not in u and not u.startswith("-") and any(p.match(u) for p in _URLS)


def _pattern_ok(p: str) -> bool:
    if p in ("refs/heads/*", "refs/tags/*"):
        return True
    return p.startswith("refs/tags/") and bool(_TAG.match(p[len("refs/tags/"):])) \
        and ".." not in p


def _check_network(cmd: str, rest: list[str], has_c: bool) -> None:
    tail = rest[1:]
    if cmd == "fetch":
        n = len(FETCH_OPTIONS)
        shas = tail[n + 1:]
        if not has_c or tuple(tail[:n]) != FETCH_OPTIONS or tail[n:n + 1] != [REMOTE] \
                or not shas or len(shas) > MAX_SHAS or not all(FULL_SHA.match(s) for s in shas):
            raise GitNotAllowed("git fetch runs only as `-C <clone> fetch "
                                f"{' '.join(FETCH_OPTIONS)} origin <full sha>...`; refused")
    elif cmd == "ls-remote":
        if not has_c or tail[:1] != [REMOTE] or not tail[1:] \
                or not all(_pattern_ok(p) for p in tail[1:]):
            raise GitNotAllowed("git ls-remote runs only as `-C <clone> ls-remote origin "
                                "refs/heads/*|refs/tags/*|refs/tags/<tag>`; refused")
    else:
        n = len(CLONE_OPTIONS)
        if has_c or tuple(tail[:n]) != CLONE_OPTIONS or tail[n:n + 1] != ["--"] \
                or len(tail) != n + 3:
            raise GitNotAllowed(f"git clone runs only as `clone {' '.join(CLONE_OPTIONS)} -- "
                                "<url> <new folder>`; refused")
        url, dest = tail[n + 1], tail[n + 2]
        if not url_ok(url):
            raise GitNotAllowed(f"git clone {url}: not an https, ssh, git or file URL or an "
                                "absolute path; refused")
        if not dest.startswith("/") or dest.startswith("-"):
            raise GitNotAllowed(f"git clone into {dest}: the folder must be an absolute path")


def check(args: Sequence[str]) -> list[str]:
    a = [str(x) for x in args]
    has_c = a[:1] == ["-C"]
    rest = a[2:] if has_c else a
    found = [x for x in ALLOWED if tuple(rest[:len(x)]) == x]
    if not found:
        raise GitNotAllowed(f"git {' '.join(rest[:2])} is not something Ascender runs")
    for arg in rest[len(found[0]):]:
        if _refused(arg):
            raise GitNotAllowed(f"git {' '.join(found[0])} {arg}: refused, it could write a "
                                "file, start a program or change git's settings")
    if found[0][0] in NETWORK:
        _check_network(found[0][0], rest, has_c)
    if found[0][0] == "archive":
        tail = rest[1:]
        if not has_c or tuple(tail[:-1]) != ARCHIVE_OPTIONS or len(tail) != 2 \
                or not FULL_SHA.match(tail[-1]):
            raise GitNotAllowed("git archive runs only as `-C <clone> archive "
                                f"{' '.join(ARCHIVE_OPTIONS)} <full sha>`; refused")
    return a


def network_env(environ: Optional[dict] = None) -> dict[str, str]:
    """The environment for fetch, ls-remote and clone: no password prompt,
    and only the plain transports."""
    env = dict(os.environ if environ is None else environ)
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GCM_INTERACTIVE"] = "never"          # Git Credential Manager: no window
    env["SSH_ASKPASS_REQUIRE"] = "never"
    for name in ("GIT_ASKPASS", "SSH_ASKPASS"):
        env.pop(name, None)
    if not env.get("GIT_ALLOW_PROTOCOL"):
        env["GIT_ALLOW_PROTOCOL"] = PROTOCOLS
    return env


def git(*args: str) -> subprocess.CompletedProcess:
    a = check(args)
    cmd = (a[2:] if a[:1] == ["-C"] else a)[0]
    if cmd == "archive":
        raise GitNotAllowed("git archive prints a tar, not text: use archive_tree")
    if cmd not in NETWORK:
        return subprocess.run(["git", *a], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=120)
    try:
        return subprocess.run(["git", *a], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, env=network_env(),
                              start_new_session=True, timeout=TIMEOUT[cmd])
    except subprocess.TimeoutExpired:
        # subprocess.run stopped git itself, through its own handle.
        return subprocess.CompletedProcess(["git", *a], -1, "",
                                           f"timed out after {TIMEOUT[cmd]}s")


# --------------------------------------------------------------------------- #
# Fetching and cloning
# --------------------------------------------------------------------------- #


def failure(stderr: str) -> str:
    """Why a fetch, ls-remote or clone failed, in fixed plain words (fixed, so
    a question asked twice is the same question)."""
    s = (stderr or "").lower()
    if any(w in s for w in ("not our ref", "unadvertised object", "couldn't find remote ref",
                            "no such remote ref", "not a valid object")):
        return "the code host has no such commit"
    if any(w in s for w in ("authentication failed", "terminal prompts disabled",
                            "permission denied", "could not read username",
                            "access denied", "403")):
        return "the code host refused access (a password or key is needed)"
    if "timed out" in s:
        return "it timed out"
    if "not allowed" in s and "transport" in s:
        return "the remote's transport is not one Ascender uses"
    if any(w in s for w in ("does not appear to be a git repository", "not found",
                            "repository not found", "no such file")):
        return "the remote repository was not found"
    return "the code host could not be reached"


def origin_url(clone: str) -> Optional[str]:
    r = git("-C", str(clone), "remote", "get-url", REMOTE)
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def full_commit(clone: str, ref: str) -> Optional[str]:
    """The full commit `ref` names in the clone, or None when it holds none."""
    r = git("-C", str(clone), "rev-parse", "--verify", "--quiet", f"{ref}^{{commit}}")
    return r.stdout.strip() if r.returncode == 0 and r.stdout.strip() else None


def is_clone(path: str) -> bool:
    return Path(path).is_dir() and \
        git("-C", str(path), "rev-parse", "--absolute-git-dir").returncode == 0


def remote_refs(clone: str, patterns: Sequence[str]) -> dict[str, Any]:
    """{ok, refs: {ref: sha}, why}: what `origin` has (ls-remote writes nothing)."""
    r = git("-C", str(clone), "ls-remote", REMOTE, *patterns)
    if r.returncode != 0:
        return {"ok": False, "refs": {}, "why": failure(r.stderr)}
    refs = {}
    for line in r.stdout.splitlines():
        sha, _, ref = line.partition("\t")
        if FULL_SHA.match(sha.strip()) and ref.strip():
            refs[ref.strip()] = sha.strip()
    return {"ok": True, "refs": refs, "why": None}


def _fetch(clone: str, shas: Sequence[str]) -> Optional[str]:
    """Fetch these commits, objects only. None, or why it failed."""
    why = None
    shas = sorted(set(shas))
    for i in range(0, len(shas), MAX_SHAS):
        r = git("-C", str(clone), "fetch", *FETCH_OPTIONS, REMOTE, *shas[i:i + MAX_SHAS])
        if r.returncode != 0:
            why = failure(r.stderr)
    return why


def fetch_commit(clone: str, commit: str) -> dict[str, Any]:
    """Make sure the clone holds `commit` (7 to 40 hex digits), fetching it
    from `origin` when it does not. {full, fetched, why, origin}: `full` is
    None when the clone still lacks it, and `why` says why in plain words.

    A full sha is fetched by itself. A short one can't be asked for, so the
    branch and tag tips `origin` lists are fetched (objects only) and the
    short sha is looked for again."""
    commit = str(commit).strip().lower()
    full = full_commit(clone, commit)
    out: dict[str, Any] = {"full": full, "fetched": False, "why": None, "origin": None}
    if full:
        return out
    url = origin_url(clone)
    out["origin"] = url
    if url is None:
        out["why"] = f"the clone has no `{REMOTE}` remote to fetch from"
        return out
    r = git("-C", str(clone), "rev-parse", "--is-shallow-repository")
    if r.stdout.strip() == "true":
        out["why"] = "the clone is shallow, and Ascender does not fetch into a shallow clone"
        return out
    if FULL_SHA.match(commit):
        why = _fetch(clone, [commit])
    else:
        listed = remote_refs(clone, ["refs/heads/*", "refs/tags/*"])
        if not listed["ok"]:
            out["why"] = listed["why"]
            return out
        tips = set(listed["refs"].values())
        near = [s for s in tips if s.startswith(commit)]
        why = _fetch(clone, near or sorted(tips)) if tips else None
    out["full"] = full_commit(clone, commit)
    out["fetched"] = out["full"] is not None
    if out["full"] is None:
        out["why"] = why or ("the code host has no such commit" if FULL_SHA.match(commit) else
                             f"no branch or tag on {REMOTE} holds a commit starting "
                             f"{commit}; a short sha can't be fetched by itself, so the full "
                             "sha is needed")
    return out


def fetch_tag(clone: str, tag: str, origin_first: bool = False) -> dict[str, Any]:
    """The commit of tag `tag`: from the clone, or else from `origin` (looked
    up with ls-remote and fetched by its sha; no tag is written in the
    clone). {full, fetched, where: clone|origin|None, why}.

    With `origin_first`, `origin` is asked first, so a tag moved on the code
    host since the clone got its tags is seen (Ascender's fetches add no
    tags). Only when origin can't be asked is the clone's own tag used, and
    `why` then says why origin was not asked."""
    ref = f"refs/tags/{tag}"
    if not origin_first:
        full = full_commit(clone, ref)
        if full:
            return {"full": full, "fetched": False, "where": "clone", "why": None}
    out: dict[str, Any] = {"full": None, "fetched": False, "where": None, "why": None}
    if not _pattern_ok(ref):
        return dict(out, why="not a tag name Ascender looks up")
    if origin_url(clone) is None:
        why = f"the clone has no `{REMOTE}` remote to look it up on"
        return _clone_tag(clone, ref, why) if origin_first else dict(out, why=why)
    listed = remote_refs(clone, [ref])
    if not listed["ok"]:
        return _clone_tag(clone, ref, listed["why"]) if origin_first else \
            dict(out, why=listed["why"])
    sha = listed["refs"].get(ref)
    if sha is None:
        return dict(out, why=f"{REMOTE} has no tag {tag}" + ("" if origin_first else " either"))
    got = fetch_commit(clone, sha)          # an annotated tag's sha brings its commit
    return {"full": got["full"], "fetched": got["fetched"],
            "where": "origin" if got["full"] else None, "why": got["why"]}


def _clone_tag(clone: str, ref: str, origin_why: str) -> dict[str, Any]:
    """The clone's own tag, when origin could not be asked."""
    full = full_commit(clone, ref)
    return {"full": full, "fetched": False, "where": "clone" if full else None,
            "why": f"{REMOTE} could not be asked ({origin_why})"}


def make_clone(url: str, dest: Path) -> dict[str, Any]:
    """A new bare clone of `url` at `dest` (which must not exist yet).
    {ok, why}."""
    dest = Path(dest)
    if dest.exists():
        return {"ok": False, "why": f"{dest} already exists"}
    dest.parent.mkdir(parents=True, exist_ok=True)
    try:
        r = git("clone", *CLONE_OPTIONS, "--", str(url), str(dest))
    except GitNotAllowed as exc:
        return {"ok": False, "why": str(exc)}
    if r.returncode != 0:
        return {"ok": False, "why": failure(r.stderr)}
    return {"ok": True, "why": None}


def archive_tree(clone: str, commit: str, dest: Path) -> Optional[str]:
    """Unpack the files of `commit` (a full sha the clone holds) into `dest`,
    a new empty folder. None, or why it failed, in plain words. The tar is
    read with tarfile's `data` filter: no file lands outside `dest`, and no
    device, absolute path or link out of it is made. A Python without that
    filter (before 3.11.4) checks each member the same way itself."""
    import tarfile
    import tempfile
    dest = Path(dest)
    if not dest.is_dir() or any(dest.iterdir()):
        return f"{dest} is not a new empty folder"
    a = check(["-C", str(clone), "archive", *ARCHIVE_OPTIONS, str(commit)])
    with tempfile.TemporaryFile() as tar:
        try:
            r = subprocess.run(["git", *a], stdout=tar, stderr=subprocess.PIPE,
                               stdin=subprocess.DEVNULL, timeout=ARCHIVE_TIMEOUT)
        except subprocess.TimeoutExpired:
            # subprocess.run stopped git itself, through its own handle.
            return f"git archive timed out after {ARCHIVE_TIMEOUT}s"
        if r.returncode != 0:
            why = (r.stderr or b"").decode("utf-8", "replace").strip().splitlines()
            return f"git archive failed: {why[-1] if why else 'no message'}"
        tar.seek(0)
        try:
            with tarfile.open(fileobj=tar, mode="r:") as tf:
                if hasattr(tarfile, "data_filter"):
                    tf.extractall(dest, filter="data")
                else:
                    # Python before 3.11.4 has no filters: check each member
                    # the same way first, and refuse the whole archive.
                    members = tf.getmembers()
                    bad = _unsafe_member(members, dest)
                    if bad:
                        return f"the archive could not be unpacked: {bad}"
                    for m in members:
                        m.mode &= 0o755          # no set-user-id bits, no write for others
                    tf.extractall(dest, members=members)
        except (tarfile.TarError, OSError) as e:
            return f"the archive could not be unpacked: {e}"
    return None


def _unsafe_member(members, dest: Path) -> Optional[str]:
    """Why one of these tar members could land outside `dest` or is not a
    plain file, folder or link inside it (None: all are safe). For a Python
    whose tarfile has no `data` filter."""
    import os.path
    root = os.path.realpath(dest)

    def inside(path: str) -> bool:
        real = os.path.realpath(os.path.join(root, path))
        return real == root or real.startswith(root + os.sep)

    for m in members:
        name = m.name
        if name.startswith(("/", "\\")) or os.path.isabs(name) or not inside(name):
            return f"{name} would land outside the folder"
        if not (m.isfile() or m.isdir() or m.issym() or m.islnk()):
            return f"{name} is not a plain file, folder or link"
        if m.issym() and (os.path.isabs(m.linkname) or
                          not inside(os.path.join(os.path.dirname(name), m.linkname))):
            return f"{name} links outside the folder"
        if m.islnk() and (os.path.isabs(m.linkname) or not inside(m.linkname)):
            return f"{name} links outside the folder"
    return None


# --------------------------------------------------------------------------- #
# Is a checkout safe to remove? (A19; was groundwork's own checkout tool)
# --------------------------------------------------------------------------- #
#
# Read-only; removes nothing. A checkout is safe to remove when all of these
# hold:
#
#   1. it is a linked git worktree, not the repo's main checkout (the main
#      checkout holds the branches and the other worktrees);
#   2. it has no uncommitted or untracked changes;
#   3. it holds no study (`investigations/<slug>/` inside it would go with it);
#   4. no runtime invocation whose target is this checkout is still in flight
#      (reserved, spawning, running, exited but not classified, or needing
#      recovery), and every completed Spotlights static run on it has been
#      collected (its citations are read from the checkout's code).
#
# Worktrees old Nous runs left inside the checkout (.nous-experiments/<run>;
# Nous is gone, issue #209) are listed as notes; removing the checkout
# removes them too. A path that no longer exists
# is reported as gone (safe). The runtime DBs read are those of every study
# under <workspace>/runs/<repo>/ and under <old root>/<repo>/ for each
# pre-merge run root (the repo name is from the checkout's origin remote),
# plus each study given (study.json studies keep their DB at
# <runs_dir>/.runtime/). DBs are opened read-only and never migrated. A state
# the DB has not caught up with (an engine that finished after the last
# runtime `status`) reads as in flight.
#
# git runs only through git() above: rev-parse and status --porcelain.

IN_FLIGHT_STATES = ("reserved", "spawning", "running", "exited", "recovery_required")
#: Where old Nous runs left their worktrees (Nous is gone, issue #209).
OLD_NOUS_WORKTREES = ".nous-experiments"
COLLECT_EVENT = "collect:result"
NEEDS_CODE_TO_COLLECT = ("spotlights-static",)


class CantTell(Exception):
    """Whether a checkout is safe to remove can't be told: say so, remove nothing."""


def _git_out(checkout: Path, *args: str) -> Optional[str]:
    r = git("-C", str(checkout), *args)
    return r.stdout.strip() if r.returncode == 0 else None


def _ro_connect(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=30)
    conn.row_factory = sqlite3.Row
    return conn


def runs_using(db: Path, checkout: Path) -> list[dict]:
    """Invocations in one runtime DB whose prepared target is `checkout`."""
    try:
        conn = _ro_connect(db)
    except sqlite3.Error as e:
        raise CantTell(f"{db}: can't open read-only: {e}") from e
    out = []
    try:
        rows = conn.execute("SELECT i.inv_id, i.state, i.capability, p.record_json "
                            "FROM invocations i JOIN preparations p "
                            "ON p.prep_id = i.prep_id").fetchall()
        for r in rows:
            try:
                rec = json.loads(r["record_json"])
            except ValueError:
                raise CantTell(f"{db}: preparation record of {r['inv_id']} is not JSON")
            tp = rec.get("target_path")
            if not tp or Path(tp).resolve() != checkout:
                continue
            collected = conn.execute("SELECT 1 FROM events WHERE entity_id = ? AND event = ?",
                                     (r["inv_id"], COLLECT_EVENT)).fetchone() is not None
            out.append({"db": str(db), "inv_id": r["inv_id"], "state": r["state"],
                        "capability": r["capability"] or rec.get("capability"),
                        "collected": collected})
    except sqlite3.Error as e:
        raise CantTell(f"{db}: can't read: {e}") from e
    finally:
        conn.close()
    return out


def candidate_dbs(repo_name: str, studies: Sequence[Path],
                  runs_root: Optional[Path] = None) -> list[Path]:
    """`runs_root`: the workspace's runs/ (default: the workspace the
    environment names; CantTell when none can be told)."""
    from ascender.investigation import _config, _study
    dbs = set()
    try:
        roots = [Path(runs_root) if runs_root is not None else _config.runs_root()]
    except _config.ConfigError as e:
        raise CantTell(str(e)) from e
    # The workspace's runs/, and every place groundwork put runs before the
    # merge: an old study's DB there still counts (decision 5).
    for base in [*roots, *_config.legacy_runs_roots()]:
        root = base / repo_name
        if root.is_dir():
            dbs.update(p.resolve() for p in root.glob(f"*/.runtime/{_study.DB_NAME}"))
    for s in studies:
        try:
            info = _study.resolve(s)
        except _study.StudyFileError as e:
            raise CantTell(str(e)) from e
        if info.db_path is not None and info.db_path.is_file():
            dbs.add(info.db_path.resolve())
    return sorted(dbs)


def _repo_name(top: Path) -> str:
    """Basename of the origin remote URL (minus .git), else the folder name."""
    url = origin_url(str(top))
    if url:
        base = url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
        if base.endswith(".git"):
            base = base[:-4]
        if base:
            return base
    return top.name


def safe_to_remove(checkout: Path, studies: Sequence[Path] = (), *,
                   runs_root: Optional[Path] = None) -> dict[str, Any]:
    """Whether `checkout` is safe to remove, and why not. Raises CantTell."""
    checkout = Path(checkout).expanduser()
    if not checkout.exists():
        return {"checkout": str(checkout), "safe": True, "state": "gone",
                "reasons": [], "notes": ["the path does not exist"], "invocations": []}
    out = _git_out(checkout, "rev-parse", "--show-toplevel")
    if not out:
        raise CantTell(f"{checkout}: not a git checkout")
    top = Path(out).resolve()
    reasons, notes = [], []
    if top != checkout.resolve():
        notes.append(f"{checkout} is inside the checkout {top}; checked {top}")
    git_dir = _git_out(top, "rev-parse", "--absolute-git-dir")
    common = _git_out(top, "rev-parse", "--git-common-dir")
    if git_dir is None or common is None:
        raise CantTell(f"{top}: git rev-parse failed")
    common_p = Path(common) if Path(common).is_absolute() else top / common
    linked = Path(git_dir).resolve() != common_p.resolve()
    if not linked:
        reasons.append("this is the repo's main checkout, not a linked worktree: removing "
                       "it removes the branches and other worktrees")
    wt_name = OLD_NOUS_WORKTREES
    dirty = _git_out(top, "status", "--porcelain", "--untracked-files=normal", "--",
                     ":(top)", f":(exclude,top){wt_name}")
    if dirty is None:
        raise CantTell(f"{top}: git status failed")
    if dirty:
        lines = [ln for ln in dirty.splitlines() if ln.strip()]
        reasons.append(f"uncommitted or untracked changes ({len(lines)}): "
                       + ", ".join(ln.strip() for ln in lines[:10]))
    inv_dir = top / "investigations"
    held = sorted(p.name for p in inv_dir.iterdir() if p.is_dir()) if inv_dir.is_dir() else []
    if held:
        reasons.append(f"holds studies under investigations/: {', '.join(held)}")
    wt = top / wt_name
    if wt.is_dir():
        runs = sorted(p.name for p in wt.iterdir() if p.is_dir())
        if runs:
            notes.append(f"worktrees old Nous runs left, which go with it: "
                         f"{', '.join(runs)} (their branches stay in the main repo)")
    invs = []
    for db in candidate_dbs(_repo_name(top), [Path(s) for s in studies], runs_root):
        invs += runs_using(db, top)
    for i in invs:
        if i["state"] in IN_FLIGHT_STATES:
            reasons.append(f"invocation {i['inv_id']} ({i['capability']}) is {i['state']} "
                           f"in {i['db']} (run `python -m ascender.investigation.runtime status "
                           f"{i['inv_id']}` if it has finished)")
        elif (i["state"] == "completed" and i["capability"] in NEEDS_CODE_TO_COLLECT
              and not i["collected"]):
            reasons.append(f"invocation {i['inv_id']} ({i['capability']}) is completed "
                           "but not collected; its citations are read from this checkout")
    return {"checkout": str(top), "safe": not reasons, "state": "present",
            "linked_worktree": linked, "reasons": reasons, "notes": notes,
            "invocations": invs}


def main(argv: Optional[Sequence[str]] = None) -> int:
    """`python -m ascender.checkouts --checkout PATH [--study DIR ...] [--json]`:
    say whether a checkout is safe to remove. Exit 0 safe, 1 not safe (reasons
    listed), 2 usage error or the answer can't be told."""
    import argparse
    import sys
    ap = argparse.ArgumentParser(prog="python -m ascender.checkouts",
                                 description="Say whether a code checkout is safe to "
                                             "remove. Read-only; removes nothing.")
    ap.add_argument("--checkout", required=True, type=Path)
    ap.add_argument("--study", action="append", type=Path, default=[],
                    help="a study whose runtime DB to check too (repeatable)")
    ap.add_argument("--json", action="store_true")
    a = ap.parse_args(argv)
    try:
        res = safe_to_remove(a.checkout, a.study)
    except CantTell as e:
        print(f"checkouts: can't tell: {e}", file=sys.stderr)
        return 2
    if a.json:
        sys.stdout.write(json.dumps(res, indent=2) + "\n")
    else:
        print(f"{res['checkout']}: {'safe' if res['safe'] else 'NOT safe'} to remove"
              + (" (already gone)" if res["state"] == "gone" else ""))
        for r in res["reasons"]:
            print(f"  - {r}")
        for n in res["notes"]:
            print(f"  note: {n}")
    return 0 if res["safe"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

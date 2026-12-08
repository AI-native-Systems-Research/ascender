"""The GitHub CLI, for filing one issue the owner approved (plan Phase 6).

This is the one file in Ascender that may start the GitHub CLI (`gh`). The
safety scan allows it here and nowhere else (tests/test_safety_scan.py,
CLI_ALLOWED and PROGRAM_STARTERS). It runs only these two shapes:

    gh issue list   --repo OWNER/NAME --state all --search "<fingerprint> in:body"
                    --json number,url,title,body --limit 50
    gh issue create --repo OWNER/NAME --title TITLE --body-file FILE

Anything else (a PR, `gh api`, `gh auth`, a label, an edit, a comment, a
close) is refused before a program starts. The search runs first, so an
issue that already carries the fingerprint marker is never filed again.

Unattended (either flag set): everything here refuses, even the search,
and even when the owner's go is in the inbox (decision Q4). The caller
(ascender.cases.action) checks the owner's go first (groundwork G3) and
records it as used before filing.

Which program runs: the first `gh` on the PATH of the environment given
(the session's own PATH by default). Tests put a stand-in `gh` first on a
scratch PATH; no test runs the real one, and no test reaches GitHub.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ascender import unattended

PROGRAM = "gh"
#: The only GitHub CLI commands Ascender runs.
ALLOWED = (("issue", "list"), ("issue", "create"))
REPO = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}/[A-Za-z0-9_.][A-Za-z0-9_.-]{0,99}$")
FINGERPRINT = re.compile(r"^[0-9a-f]{12,64}$")
MARKER = "<!-- ascender-fingerprint: {fp} -->"
SEARCH_FIELDS = "number,url,title,body"
SEARCH_LIMIT = "50"
TIMEOUT_S = 120


class GitHubError(RuntimeError):
    """The GitHub CLI could not do it, or can't tell; nothing was filed."""


class NotAllowed(ValueError):
    """A GitHub CLI command Ascender does not run."""


def marker(fp: str) -> str:
    if not FINGERPRINT.match(str(fp)):
        raise NotAllowed(f"fingerprint {fp!r}: 12 to 64 lowercase hex digits")
    return MARKER.format(fp=fp)


def _repo(r: str) -> str:
    if not REPO.match(str(r)) or ".." in str(r):
        raise NotAllowed(f"repo {r!r}: give OWNER/NAME")
    return str(r)


def check(args: Sequence[str]) -> list[str]:
    """The exact argument list, or NotAllowed. Only the two shapes above."""
    a = [str(x) for x in args]
    if tuple(a[:2]) == ("issue", "list"):
        want = ["issue", "list", "--repo", None, "--state", "all", "--search", None,
                "--json", SEARCH_FIELDS, "--limit", SEARCH_LIMIT]
        if len(a) != len(want) or any(w is not None and w != x for w, x in zip(want, a)):
            raise NotAllowed("gh issue list: only the fingerprint search Ascender builds")
        _repo(a[3])
        fp, sep, rest = a[7].partition(" ")
        if not FINGERPRINT.match(fp) or rest != "in:body":
            raise NotAllowed("gh issue list --search: only \"<fingerprint> in:body\"")
        return a
    if tuple(a[:2]) == ("issue", "create"):
        if len(a) != 8 or a[2] != "--repo" or a[4] != "--title" or a[6] != "--body-file":
            raise NotAllowed("gh issue create: only --repo R --title T --body-file F")
        _repo(a[3])
        if not a[5].strip() or "\n" in a[5] or len(a[5]) > 256:
            raise NotAllowed("gh issue create --title: one line, 1 to 256 characters")
        if not Path(a[7]).is_file():
            raise NotAllowed(f"gh issue create --body-file {a[7]}: not a file")
        return a
    raise NotAllowed(f"gh {' '.join(a[:2])} is not something Ascender runs (only "
                     f"{', '.join(' '.join(x) for x in ALLOWED)})")


def program(environ: Optional[Mapping[str, str]] = None) -> str:
    env = os.environ if environ is None else environ
    found = shutil.which(PROGRAM, path=env.get("PATH", ""))
    if not found:
        raise GitHubError("the GitHub CLI (gh) is not on PATH; install it and log in "
                          "(`gh auth login`), then file again")
    return found


def run(args: Sequence[str], *, environ: Optional[Mapping[str, str]] = None
        ) -> subprocess.CompletedProcess:
    """Run one allowed command. Refuses when unattended, before anything starts."""
    unattended.refuse_if_set("filing an issue (the GitHub CLI)", environ)
    checked = check(args)
    env = dict(os.environ if environ is None else environ)
    return subprocess.run([program(env), *checked], capture_output=True, text=True,
                          stdin=subprocess.DEVNULL, timeout=TIMEOUT_S, env=env)


def search_args(repo: str, fp: str) -> list[str]:
    marker(fp)
    return ["issue", "list", "--repo", _repo(repo), "--state", "all", "--search",
            f"{fp} in:body", "--json", SEARCH_FIELDS, "--limit", SEARCH_LIMIT]


def create_args(repo: str, title: str, body_file: Path) -> list[str]:
    return ["issue", "create", "--repo", _repo(repo), "--title", title, "--body-file",
            str(body_file)]


def find_marked(repo: str, fp: str, *, environ: Optional[Mapping[str, str]] = None
                ) -> list[dict[str, Any]]:
    """Issues (open or closed) whose body holds the exact marker. Raises
    GitHubError when the search fails: then nobody can tell it is not filed."""
    r = run(search_args(repo, fp), environ=environ)
    if r.returncode != 0:
        raise GitHubError(f"the search for the marker failed, so it can't tell whether this "
                          f"was filed before; nothing filed: {(r.stderr or r.stdout).strip()}")
    try:
        rows = json.loads(r.stdout or "[]")
    except ValueError:
        raise GitHubError("the search for the marker gave no JSON; nothing filed") from None
    if not isinstance(rows, list):
        raise GitHubError("the search for the marker gave no list; nothing filed")
    want = marker(fp)
    return [{"number": x.get("number"), "url": x.get("url"), "title": x.get("title")}
            for x in rows if isinstance(x, Mapping) and want in str(x.get("body") or "")]


def create(repo: str, title: str, body_file: Path, *,
           environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    r = run(create_args(repo, title, body_file), environ=environ)
    if r.returncode != 0:
        raise GitHubError(f"gh issue create failed: {(r.stderr or r.stdout).strip()}")
    url = next((w for w in (r.stdout or "").split() if w.startswith("https://")), None)
    if url is None:
        raise GitHubError(f"gh issue create gave no issue URL: {r.stdout.strip()!r}")
    m = re.search(r"/issues/(\d+)$", url)
    return {"url": url, "number": int(m.group(1)) if m else None}

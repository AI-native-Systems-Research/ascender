"""`ascender bootstrap status`: where first-time setup stands.

    ascender bootstrap status [--workspace W] [--host claude-code|codex|other] [--json]

Read-only and offline. It reads local files only and sends nothing: no
Prometheus request, no kubectl. The one program it starts is git, on this
machine, to tell whether a clone repos.yaml names is a git folder
(ascender/checkouts.py). The .venv is checked from its files too: its
pyvenv.cfg, its site-packages and its Ascender install record; the
`ascender-bootstrap` skill's smoke check is what runs it.

- The skills step makes the same plan as `ascender skills link`, from the
  files only, under $HOME of the environment it is given (the real home
  only when HOME is not set). A link it would leave alone is a note.

- BLIS's readiness (`blis` in --json) reads the machine config, the
  pinned binary (for its sha256) and its facts file; it never runs the
  binary, and it is not a step: it never holds setup up.
- The token file is never opened: only its size, owner and mode are looked
  at (`stat`).
- Write credentials in the environment are named, never shown: only the
  names from the detectors' own list (detectors/core/safety.py).
- The kubeconfig is read as a file, for its contexts and servers only, as
  `ascender cluster discover` does. A file that is not valid YAML is named
  with its line number only: the YAML error's own text quotes the broken
  line, which can hold a token.

Each step of `steps.STEPS` lists what it needs (other steps, and for the
files step a finished day). A step is ready when it is not done and every
need is met; a need on a step is met when that step is done and its own
needs are met. Each step gets one state, with one line on why:

    done            its check passes
    next            the first ready step; the agent does it now
    waiting on you  a ready step that needs the owner (the first one is next)
    ready           a later ready step; the agent does it too, before it stops
    not yet         a need is not met: `blocked_by` names what blocks it, and
                    `until` says when, if the block is time

The one time block: Prometheus holds no finished day yet (days are UTC).
It clears when the oldest day Prometheus fully holds has ended (`until`,
00:00 UTC the next day), and then the probe is run again. Every message
about it gives the clock time in UTC and in this machine's zone
(ascender/utc_days.py).

`ready` lists every ready step, in order; `waits` lists each step that
waits on time, with its `until`. `next` is the first ready step, or None
when no step is ready (setup waits on time, or is done). Exit 0 when every
step is done (setup reaches the end of phase E), 1 otherwise.

A pool that joined after setup (named in an `add_pool` edit applied to
cluster.yaml) is listed apart while it is onboarding: the per-pool steps
leave it out, so it does not undo "done". `pools` in --json gives each
pool's state and what it still needs (issue #423).

When the records show something off the normal path (the agent's setup
notes, a day missed and recorded later), status adds one line with the
count and the `ascender bootstrap report` command that lists them;
`off_path` in --json gives the same. It does not change `done` or the exit
code (issue #426).

The workspace comes from --workspace or $ASCENDER_WORKSPACE, else the
current folder when it holds a cluster.yaml. With none, or
with no folder there yet, status still runs and says the workspace step is
next.
"""
from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import stat
import sys
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone, tzinfo
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence
from urllib.parse import unquote, urlsplit

from ascender import unattended, utc_days
from ascender.bootstrap import guard, steps

SCHEMA = "bootstrap-status/1"
DONE, NEXT, WAITING, READY, NOT_YET = "done", "next", "waiting on you", "ready", "not yet"
STATES = (DONE, NEXT, WAITING, READY, NOT_YET)
MIN_PYTHON = (3, 11)
#: The repo this module runs from (its .venv is the one checked).
REPO = Path(__file__).resolve().parents[2]
DAY = re.compile(r"^\d{4}-\d\d-\d\d$")


@dataclass
class Check:
    """One step's check. `owner`: what is left is the owner's to do.
    `who`, when set, says who does it this time, in place of the step's."""
    done: bool
    why: str
    owner: bool = False
    how: Optional[str] = None
    notes: list[str] = field(default_factory=list)
    who: Optional[str] = None


@dataclass
class Context:
    workspace: Optional[Path]           # as given (may not exist)
    environ: Mapping[str, str]
    repo: Path = REPO
    host: Optional[str] = None
    python: tuple[int, ...] = tuple(sys.version_info[:3])
    #: Filled as the checks go: the loaded cluster.yaml, or None.
    cluster: Any = None
    #: Filled by the snapshot check: the newest complete stored day, or None.
    complete_day: Optional[str] = None
    #: Today (UTC), for which days are finished. None: the clock's.
    today: Optional[date] = None
    #: The zone clock times are also shown in. None: this machine's.
    tz: Optional[tzinfo] = None
    #: Filled as the checks go: each step's check so far, by name.
    results: dict[str, "Check"] = field(default_factory=dict)
    #: Filled once cluster.yaml loads: the pools that joined later and are
    #: still onboarding, with what each needs (`_joined_later`).
    later: Optional[dict[str, list[str]]] = None

    @property
    def day(self) -> date:
        """Today, UTC."""
        return self.today or datetime.now(timezone.utc).date()

    @property
    def ws(self) -> Optional[Path]:
        """The workspace, only when the folder exists."""
        return self.workspace if self.workspace is not None and self.workspace.is_dir() \
            else None


def _which(name: str, environ: Mapping[str, str]) -> Optional[str]:
    return shutil.which(name, path=environ.get("PATH", os.defpath))


def _v(t: Sequence[int]) -> str:
    return ".".join(str(x) for x in t)


def _yaml_why(name: str, exc: BaseException) -> str:
    """A YAML error in plain words, with the line number only. Never the
    error's own text: it quotes the broken line, and in a kubeconfig that
    line can be a token."""
    mark = getattr(exc, "problem_mark", None)
    line = f" (line {mark.line + 1})" if getattr(mark, "line", None) is not None else ""
    return f"{name} is not valid YAML{line}"


def _load_why(name: str, exc: BaseException) -> str:
    """Why a file does not load, on one line. When a YAML error is under
    it, only the file and line number (`_yaml_why`)."""
    import yaml
    for e in (exc, exc.__cause__, exc.__context__):
        if isinstance(e, yaml.YAMLError):
            return _yaml_why(name, e)
    return " ".join(str(exc).split())


def _q(path: Any) -> str:
    """A path as a shell word, for a command the agent may run as shown."""
    return shlex.quote(str(path))


def _broken_kubeconfig(environ: Mapping[str, str], exc: BaseException) -> str:
    """Which kubeconfig file is not valid YAML, and on which line."""
    import yaml
    from ascender.collect import kube
    for path in kube.kubeconfig_paths(environ):
        try:
            if path.is_file():
                yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as e:
            return _yaml_why(f"the kubeconfig {path}", e)
        except OSError:
            continue
    return _yaml_why("the kubeconfig", exc)


# --------------------------------------------------------------------------- #
# The checks, one per step
# --------------------------------------------------------------------------- #


def check_tools(ctx: Context) -> Check:
    """Python 3.11 or newer, and git. The Python looked at is the one that
    runs status. Through the command that is always 3.11 or newer: on an
    older one, `ascender` stops on import (it needs tomllib) before any
    check runs. So the skill checks `python3 --version` itself before it
    runs status; this check is for status called from code."""
    missing = []
    if tuple(ctx.python[:2]) < MIN_PYTHON:
        missing.append(f"Python {_v(MIN_PYTHON)} or newer (this is {_v(ctx.python)})")
    if not _which("git", ctx.environ):
        missing.append("git")
    from ascender.collect import kube
    notes = [("kubectl is on the path" if _which(kube.KUBECTL, ctx.environ) else
              "kubectl is not on the path; it is optional (cluster config and logs)")]
    if missing:
        return Check(False, "missing: " + ", ".join(missing), owner=True, notes=notes)
    return Check(True, f"Python {_v(ctx.python)} and git are here", notes=notes)


def _venv_cfg(venv: Path) -> dict[str, str]:
    out = {}
    for line in (venv / "pyvenv.cfg").read_text(encoding="utf-8").splitlines():
        k, sep, v = line.partition("=")
        if sep:
            out[k.strip().lower()] = v.strip()
    return out


def _installed_from(site: Path) -> Optional[Path]:
    """The folder Ascender is installed from, by its install record
    (`direct_url.json`, PEP 610), or None."""
    for d in sorted(site.glob("ascender-*.dist-info")):
        try:
            doc = json.loads((d / "direct_url.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        u = urlsplit(str(doc.get("url") or ""))
        if u.scheme == "file":
            return Path(unquote(u.path))
    return None


def check_install(ctx: Context) -> Check:
    """From the .venv's files only; nothing is started. When status runs in
    that .venv, the kubernetes package is also looked for the way the
    detectors do (`safety.find_kube_modules`), which finds .pth and egg
    installs too."""
    from detectors.core import safety
    venv = ctx.repo / ".venv"
    cmd = venv / "bin" / "ascender"
    if not (venv / "bin" / "python").exists() or not (venv / "pyvenv.cfg").is_file():
        return Check(False, f"no {venv} yet")
    cfg = _venv_cfg(venv)
    version = tuple(int(x) for x in re.findall(r"\d+", cfg.get("version")
                                               or cfg.get("version_info") or "")[:3])
    if version and version[:2] < MIN_PYTHON:
        return Check(False, f"the .venv has Python {_v(version)}; make it again with Python "
                            f"{_v(MIN_PYTHON)} or newer")
    if cfg.get("include-system-site-packages", "false").lower() == "true":
        return Check(False, "the .venv also reads the system's packages, so the kubernetes "
                            "package may come in; make it again without "
                            "--system-site-packages")
    sites = sorted((venv / "lib").glob("python*/site-packages"))
    kube = {m for sp in sites for m in safety.KUBE_MODULES
            if (sp / m).is_dir() or (sp / f"{m}.py").is_file()}
    if Path(sys.prefix).resolve() == venv.resolve():
        kube |= set(safety.find_kube_modules())
    kube = sorted(kube)
    if kube:
        return Check(False, f"the .venv has the {', '.join(kube)} package; the detectors "
                            "refuse to start there. Remove it from the .venv",
                     how=f"`{_q(venv / 'bin' / 'pip')} uninstall {' '.join(kube)}`")
    reinstall = f"`{_q(venv / 'bin' / 'pip')} install -e '.[test]'` in {ctx.repo}"
    if not cmd.is_file() or not os.access(cmd, os.X_OK):
        return Check(False, f"{cmd} is not there; Ascender is not installed in the .venv",
                     how=reinstall)
    where = next((w for w in (_installed_from(sp) for sp in sites) if w), None)
    if where is None:
        return Check(False, "the .venv has no record of where Ascender is installed from",
                     how=reinstall)
    if where.resolve() != ctx.repo.resolve():
        return Check(False, f"the .venv's Ascender comes from {where}, not from this repo "
                            f"({ctx.repo}); install it again from here", how=reinstall)
    return Check(True, f"the .venv has Ascender from this repo (Python {_v(version)}), "
                       "and no kubernetes package")


#: What each kind of place the skills check counts means, one and many.
_SKILL_WORDS = {
    "missing": ("link is missing", "links are missing"),
    "broken": ("link points nowhere", "links point nowhere"),
    "other_clone": ("link points into another Ascender clone",
                    "links point into another Ascender clone"),
    "wrong_skill": ("link points at another skill", "links point at another skill"),
    "gone_skill": ("link is for a skill this clone no longer has",
                   "links are for skills this clone no longer has"),
    "stale_copy": ("stale copy (a real folder, not a link) is in the way",
                   "stale copies (real folders, not links) are in the way"),
    "lock_listed": ("stale copy is kept by the npx installer",
                    "stale copies are kept by the npx installer"),
    "folder_link": ("skills folder is reached through a link, so its links are yours to "
                    "make by hand",
                    "skills folders are reached through a link, so their links are yours "
                    "to make by hand"),
    "not_a_folder": ("skills folder is there but is not a folder",
                     "skills folders are there but are not folders"),
    "in_clone": ("skills folder is inside an Ascender clone, so it is skipped",
                 "skills folders are inside an Ascender clone, so they are skipped"),
}
SKILLS_HOW = steps.step("skills").how


def _home(environ: Mapping[str, str]) -> Path:
    """The home folder the skills are linked under: $HOME from the
    environment status was given. The real one only when HOME is not set."""
    h = environ.get("HOME")
    return Path(h) if h else Path.home()


def check_skills(ctx: Context) -> Check:
    """The same plan as `ascender skills link` (ascender/skill_links.py),
    from the files only: read-only and offline. Done when every skill is
    linked into every folder it goes in."""
    from ascender import skill_links
    res = skill_links.check(ctx.repo, _home(ctx.environ), environ=ctx.environ,
                            workspace=ctx.workspace)
    if res.get("error"):
        if not skill_links.is_ascender_clone(ctx.repo):
            return Check(False, f"{ctx.repo} is not an Ascender clone (it has no "
                                "pyproject.toml with name \"ascender\"), so there are no "
                                "skills to link from it")
        return Check(False, f"the links can't be planned: {res['error']}")
    notes = list(res["notes"])
    folders = _and([f["folder"] for f in res["folders"]]) if res["folders"] else "no folder"
    if res["done"]:
        alone = res["counts"].get("left_alone", 0)
        if not alone:
            return Check(True, f"all {len(res['skills'])} skills are linked from this clone "
                               f"into {folders}; `ascender skills link` finds nothing to do",
                         notes=notes)
        # A place left alone holds something else, so not every skill is
        # linked from this clone there: say so, and point at the note.
        places = "place is" if alone == 1 else "places are"
        return Check(True, f"every skill Ascender may link is linked from this clone into "
                           f"{folders}; {alone} {places} left alone (see the note); "
                           "`ascender skills link` finds nothing to do",
                     notes=notes)
    counts = res["counts"]
    parts = [f"{counts[k]} {_SKILL_WORDS[k][0 if counts[k] == 1 else 1]}"
             for k in _SKILL_WORDS if counts.get(k)]
    why = f"not every skill is linked into {folders} yet: " + "; ".join(parts)
    if res["todo"]:
        return Check(False, why, how=SKILLS_HOW, notes=notes)
    # Nothing Ascender may change: what is left is the owner's.
    hows = []
    if counts.get("lock_listed"):
        kept = sorted({w.rsplit("/", 1)[-1] for w in res["where"].get("lock_listed", [])})
        hows.append(f"run `npx skills remove <name> -g` for each of {', '.join(kept)} first")
    if counts.get("folder_link") or counts.get("not_a_folder") or counts.get("in_clone"):
        hows.append("fix the folders `ascender skills link` names by hand")
    if not hows:
        hows.append("do by hand what `ascender skills link` says Ascender does not do")
    return Check(False, why, owner=True, who="you",
                 how=_and(hows) + ", then run `ascender skills link` again", notes=notes)


def check_workspace(ctx: Context) -> Check:
    if ctx.workspace is None:
        return Check(False, "no workspace named: give --workspace or set ASCENDER_WORKSPACE, "
                            "once you pick the folder (or run it from inside the "
                            "workspace folder)")
    if ctx.workspace.exists() and not ctx.workspace.is_dir():
        return Check(False, f"{ctx.workspace} is there but is not a folder", owner=True)
    if not ctx.workspace.is_dir():
        return Check(False, f"{ctx.workspace} does not exist yet",
                     how=f"`mkdir -p {_q(ctx.workspace)}`")
    return Check(True, f"{ctx.workspace} exists")


def check_guard(ctx: Context) -> Check:
    ws = ctx.ws
    if ws is None:
        return Check(False, "needs the workspace folder first")
    host = ctx.host or guard.detect_host(ws)
    if host is None:
        return Check(False, "no guard file in the workspace yet; say which agent host you "
                            f"use ({', '.join(guard.HOSTS)})")
    how = f"`ascender bootstrap guard --host {host}`"
    try:
        res = guard.check(ws, host)
    except guard.GuardError as exc:
        return Check(False, str(exc), how=how)
    if res["state"] == "done":
        return Check(True, f"{host}: {res['why']}")
    if res["state"] == "owner":
        return Check(False, f"{host}: {res['why']}", owner=True, who="you",
                     how=f"set up these deny rules yourself: {', '.join(res['owner'])}; then "
                         f"{how} gives the short code to say so")
    shown = ", ".join(res["missing"][:3]) + (" and more" if len(res["missing"]) > 3 else "")
    return Check(False, f"{host}: {res['why']} ({shown})",
                 how=f"{how} shows them and a short code; the same with `--write --digest "
                     "CODE --who NAME --quote \"...\"` writes them after your yes")


def check_cluster(ctx: Context) -> Check:
    from detectors.core import scope
    ws = ctx.ws
    if ws is None:
        return Check(False, "needs the workspace folder first")
    path = ws / "cluster.yaml"
    if not path.is_file():
        from ascender import cluster_discover
        d = cluster_discover.folder(ws) / cluster_discover.DRAFT
        if (d / "draft.json").is_file():
            sha = str(json.loads((d / "draft.json").read_text(encoding="utf-8"))
                      .get("sha256") or "")
            cp = d / "cluster.yaml"
            # The same test `cluster discover approve` makes, so a yes to
            # this code can work.
            if not sha or not cp.is_file() or cluster_discover._sha(cp.read_bytes()) != sha:
                return Check(False, "the cluster discover draft changed since it was made, or "
                                    "its cluster.yaml is gone; draft it again",
                             how="`ascender cluster discover draft`")
            code = sha[:cluster_discover.CODE_LEN]
            return Check(False, f"a draft waits for your yes (short code {code})", owner=True,
                         how="`ascender cluster discover approve --digest CODE --who NAME "
                             "--quote \"...\"` on your yes")
        return Check(False, "cluster.yaml is not there yet")
    try:
        ctx.cluster = scope.load_cluster(path)
    except scope.ScopeError as exc:
        # `cluster discover approve` never writes over it, and `cluster
        # change draft` needs it to load: only the owner's edit fixes it.
        return Check(False, f"cluster.yaml does not load: {_load_why('cluster.yaml', exc)}",
                     owner=True, who="you",
                     how=f"edit {_q(path)} by hand until it loads; `ascender cluster discover` "
                         "never writes over a cluster.yaml that is there")
    return Check(True, f"cluster.yaml loads: {len(ctx.cluster.pools)} pool(s) "
                       f"({', '.join(ctx.cluster.pool_ids())})")


def _cluster_doc(ws: Path) -> dict[str, Any]:
    import yaml
    doc = yaml.safe_load((ws / "cluster.yaml").read_text(encoding="utf-8")) or {}
    return doc if isinstance(doc, dict) else {}


def token_file_problem(token_file: Any) -> Optional[str]:
    """What is wrong with the Prometheus token file, or None when it is
    there, not empty, yours and private. It looks at the file's size, owner
    and mode only: it never opens it."""
    p = Path(os.path.expanduser(str(token_file)))
    try:
        st = os.stat(p)
    except FileNotFoundError:
        return f"the token file {p} is not there yet"
    except OSError as exc:
        return f"the token file {p} cannot be looked at ({exc.strerror})"
    if not stat.S_ISREG(st.st_mode):
        return f"the token file {p} is not a file"
    if st.st_size == 0:
        return f"the token file {p} is empty"
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        return f"the token file {p} belongs to another user"
    if not st.st_mode & stat.S_IRUSR:
        return f"you cannot read the token file {p} yourself: run `chmod 600 {_q(p)}`"
    if st.st_mode & 0o077:
        return f"others can read the token file {p}: run `chmod 600 {_q(p)}`"
    return None


def check_logins(ctx: Context) -> Check:
    import yaml
    from ascender import cluster_discover
    from ascender.collect import kube
    from detectors.core import safety
    ws = ctx.ws
    if ws is None or ctx.cluster is None:
        return Check(False, "needs cluster.yaml first")
    doc = _cluster_doc(ws)
    problems, notes = [], []
    # The token file: stat only, never opened.
    tf = str((doc.get("prometheus") or {}).get("token_file") or "")
    if not tf:
        problems.append("cluster.yaml names no prometheus token_file")
    else:
        why = token_file_problem(tf)
        if why:
            problems.append(why)
    # The kubeconfig: the context cluster.yaml names, and its server.
    has_kube = isinstance(doc.get("kubernetes"), Mapping)
    if has_kube:
        try:
            settings = kube.settings_from(doc, ctx.cluster.namespaces())
            kube.check_context(settings, ctx.environ)
        except kube.KubeSetupError as exc:
            problems.append(f"kubectl: {exc}")
        except yaml.YAMLError as exc:
            problems.append(_broken_kubeconfig(ctx.environ, exc))
        except OSError as exc:
            problems.append(f"the kubeconfig cannot be read as a file ({exc.strerror})")
        else:
            cur = cluster_discover.current_context(ctx.environ)
            if cur != settings.context:
                notes.append(f"the kubeconfig's current context is {cur or 'not set'}; "
                             f"Ascender names {settings.context} on each call, so that is fine")
    else:
        notes.append("cluster.yaml has no kubernetes part, so kubectl is never run")
    # Write credentials: names only, never values.
    names = safety.find_write_credentials(ctx.environ)
    if names:
        problems.append("a write credential is set in this shell: " + ", ".join(names)
                        + " (unset it; even an empty one counts)")
    if problems:
        return Check(False, "; ".join(problems), owner=True, notes=notes)
    done = ["the token file is there and only you can read it"]
    if has_kube:
        done.append("kubectl knows the context")
    done.append("no write credential is set")
    return Check(True, "; ".join(done), notes=notes)


def _probe_failed_why(doc: Mapping[str, Any], ctx: Optional[Context] = None
                      ) -> tuple[str, bool, Optional[str]]:
    """Why a probe found no data, in plain words: (why, owner's, how).
    From the reply counts the probe keeps for its window questions
    (`record.reply_counts`); a probe saved before those were kept has only
    its first missing point."""
    again = "then run `ascender record probe`, and `--confirm` on your yes, again"
    counts = doc.get("replies")
    if not isinstance(counts, Mapping):
        gap = doc.get("first_missing_point") or {}
        err = gap.get("error") if isinstance(gap, Mapping) else None
        if not err:
            # An old probe asked the bare gauge at a few instants: a pool
            # that was off then looked like no data.
            return ("the newest probe found no data at its points (an older probe, which "
                    "asked about single moments only)", False,
                    "run `ascender record probe`, and `--confirm` on your yes, again: "
                    "it now asks about whole windows")
        counts = {"total": 1, "failed": 1, "first_error": err, "http_status": {}}
        for code in ("401", "403"):
            if str(err).startswith(f"HTTP {code}"):
                counts["http_status"] = {code: 1}
    codes = counts.get("http_status") or {}
    err = str(counts.get("first_error") or "")
    if not counts.get("failed"):
        today = ctx.day if ctx is not None else datetime.now(timezone.utc).date()
        try:
            taken = date.fromisoformat(str(doc.get("captured_at") or "")[:10])
        except ValueError:
            taken = today
        look = ("start a vLLM server, or check its metrics are scraped. The probe looks only "
                "at finished days (UTC days, up to the end of yesterday)")
        if taken < today:
            # The day it was taken has ended: a probe now reads one more day.
            how = (f"{look}. The probe is from {taken}, and that day has ended since, so once "
                   "a server has run, run `ascender record probe`, and `--confirm` on your "
                   "yes, again now")
        else:
            when = utc_days.after_day_words(taken, ctx.tz if ctx is not None else None)
            how = (f"{look}, so a second probe today finds the same; {when}, once a server "
                   "has run, run `ascender record probe`, and `--confirm` on your yes, again")
        return ("the newest probe found no data: Prometheus answered every window question, "
                "but holds no vLLM data at its points (no vLLM server ran in those windows, "
                "or its metrics are not scraped)", True, how)
    if codes.get("401") or codes.get("403"):
        return ("the newest probe found no data: Prometheus refused the token (HTTP 401/403); "
                "it may have expired", True, "log in again and renew the token file; " + again)
    if "CERTIFICATE_VERIFY_FAILED" in err:
        return ("the newest probe's requests failed: Prometheus's TLS certificate is not "
                "trusted (CERTIFICATE_VERIFY_FAILED)", False,
                "preview `ascender cluster discover ca` (one read of the cluster's CA), and "
                "`--confirm` on your yes; it prints an `ascender cluster "
                "change draft --set-ca-bundle <full-path>` that sets prometheus.ca_bundle in "
                "cluster.yaml: draft it, and approve it on your go (its short code); never "
                "edit cluster.yaml by hand; " + again)
    short = " ".join(err.split())[:160] or "no error text"
    return (f"the newest probe's requests failed ({counts.get('failed')} of "
            f"{counts.get('total')}): {short}", False, "fix that; " + again)


def _label_notes(ctx: Context) -> list[str]:
    """The newest probe's server-label checks against cluster.yaml now, as
    notes. A label that matches nothing is a note too, with its fix, not a
    step left undone (owner, 2026-12-08: "add a note")."""
    from ascender.recorder import record
    checks = record.latest_server_labels(ctx.ws)
    notes: list[str] = []
    again = "run `ascender record probe` again to check it"
    for p in ctx.cluster.pools:
        if p.server_label is None:
            continue
        lab = f"{p.server_label.name}={p.server_label.value}"
        c = checks.get(p.id)
        shared = ctx.cluster.shares_namespace(p.id)
        if c is None:
            notes.append(f"pool {p.id}'s server label {lab} is not checked yet; {again}")
        elif (c.get("name"), c.get("value")) != (p.server_label.name, p.server_label.value):
            notes.append(f"pool {p.id}'s server label is {lab} now, not the "
                         f"{c.get('name')}={c.get('value')} the probe checked; {again}")
        elif c.get("state") == "no_match" and not shared:
            # Alone in its namespace: its questions use the namespace only.
            notes.append(f"pool {p.id}'s server label {lab} matches no vLLM series, but the "
                         "pool is alone in its namespace, so its questions do not use it")
        elif c.get("state") == "no_match":
            fix = c.get("fix") or ("ascender cluster change draft --set-server-label "
                                   "POOL=LABEL=VALUE")
            notes.append(f"pool {p.id}: {c.get('why')}; until it is fixed, its questions "
                         f"match nothing. `{fix}` drafts the fix; it takes your go (its short "
                         "code), then run the probe again")
        elif c.get("state") == "not_seen":
            notes.append(f"pool {p.id}'s server label {lab} was not seen: {c.get('why')}; "
                         "the next probe checks again")
        elif c.get("state") == "no_series":
            notes.append(f"pool {p.id}'s server label {lab} cannot be checked yet: "
                         f"{c.get('why')}")
        elif c.get("state") != "matches":
            notes.append(f"pool {p.id}'s server label {lab} was not checked: {c.get('why')}")
    # The role label (issue #239): a note only when the newest probe found
    # it on none of the pool's series, and cluster.yaml still names it.
    roles = record.latest_role_labels(ctx.ws)
    for p in ctx.cluster.pools:
        c = roles.get(p.id)
        if c and c.get("state") == "no_match" and c.get("name") == p.role_label:
            notes.append(f"pool {p.id}: {c.get('why')} To fix it: {c.get('fix')}; then "
                         "run `ascender record probe` again")
    return notes


def _no_finished_day(ctx: Context) -> Optional[dict[str, Any]]:
    """When the newest probe that found data says Prometheus fully holds no
    finished day yet: {oldest, taken, until, fresh}, else None (a finished
    day is held, or no probe found data: the probe step says so). `oldest`
    is the oldest day held as of today (the files step's own reading,
    bootstrap/files.py `oldest_held`), `until` when it ends, and `fresh`
    whether the probe was taken today. A probe from an earlier day is run
    again: the day it found may have ended since."""
    from ascender.bootstrap import files as bfiles
    from ascender.recorder import record
    ws = ctx.ws
    if ws is None:
        return None
    try:
        doc = record.latest_probe(ws)
    except (OSError, ValueError, AttributeError, TypeError):
        return None                     # the probe step says the file is broken
    if not isinstance(doc, Mapping) or not doc.get("held_from"):
        return None
    today = ctx.day
    try:
        oldest, _notes = bfiles.oldest_held(ws, today)
    except bfiles.FilesError:
        return None
    if oldest <= today - timedelta(days=1):
        return None
    taken = None
    try:
        taken = date.fromisoformat(str(doc.get("captured_at") or "")[:10])
    except ValueError:
        pass
    return {"oldest": oldest, "taken": taken, "until": utc_days.day_end(oldest),
            "fresh": taken is None or taken >= today,
            "held_oldest": str(doc.get("oldest_day_fully_held") or "")}


def finished_day_block(ctx: Context) -> Optional[tuple[str, datetime]]:
    """The files step's time block: (why, until), or None when a finished
    day is held (or a probe from an earlier day must run again first: then
    the probe step is not done, and says so)."""
    nf = _no_finished_day(ctx)
    if nf is None or not nf["fresh"]:
        return None
    oldest = nf["oldest"]
    return (f"Prometheus fully holds no finished day yet: the oldest day it fully holds is "
            f"{oldest}, and days are UTC, so it is finished at "
            f"{utc_days.clock_words(nf['until'], ctx.tz)}. Then, {utc_days.LAND}, run the "
            "probe again, and then this step. " + utc_days.PART_DAY_WHY, nf["until"])


def check_probe(ctx: Context) -> Check:
    from ascender.recorder import record
    ws = ctx.ws
    if ws is None or ctx.cluster is None:
        return Check(False, "needs cluster.yaml first")
    doc = record.latest_probe(ws)
    if doc is None:
        return Check(False, "no probe yet")
    if not doc.get("held_from"):
        # latest_probe falls back to the newest probe when none found data.
        why, owner, how = _probe_failed_why(doc, ctx)
        return Check(False, why, owner=owner, how=how)
    notes = []
    newest = record.newest_probe(ws)
    if newest is not None and not newest.get("held_from"):
        why, _owner, _how = _probe_failed_why(newest, ctx)
        notes.append(f"{why}; the older probe from {doc.get('captured_at') or 'before'} "
                     "is used")
    notes += _label_notes(ctx)
    nf = _no_finished_day(ctx)
    if nf is not None and not nf["fresh"] and not (ws / "recording.yaml").is_file():
        # The files step reads the start day from the newest probe; one from
        # an earlier day that held no finished day must be taken again. When
        # a newer probe failed, its reason comes first (a token to renew).
        if newest is not None and not newest.get("held_from"):
            why, owner, how = _probe_failed_why(newest, ctx)
            return Check(False, f"{why}; the newest probe that found data, from "
                                f"{nf['taken']}, found no finished day yet", owner=owner,
                         how=how, notes=notes[1:])
        ended = (f"{nf['held_oldest']} has ended since" if _is_day(nf["held_oldest"])
                 and date.fromisoformat(nf["held_oldest"]) < ctx.day
                 else "data ages out each day")
        return Check(False, f"the newest probe that found data, from {nf['taken']}, found "
                            "no finished day "
                            f"yet ({ended}); run it again to find the first finished day",
                     how="`ascender record probe`, then `ascender record probe --confirm` "
                         "after your yes", notes=notes)
    oldest = doc.get("oldest_day_fully_held") or "unknown"
    return Check(True, f"Prometheus holds data from {doc['held_from']}; the oldest full "
                       f"day is {oldest}", notes=notes)


def check_files(ctx: Context) -> Check:
    import yaml
    from ascender import checkouts
    from ascender.cases import versions
    from ascender.collect import redact
    from ascender.recorder import daily, record
    ws = ctx.ws
    if ws is None:
        return Check(False, "needs the workspace folder first")
    missing = [n for n in ("recording.yaml", "repos.yaml", "collect.yaml")
               if not (ws / n).is_file()]
    if missing:
        from ascender.bootstrap import files
        code = files.waiting_code(ws, missing)
        if code:
            return Check(False, f"not there yet: {', '.join(missing)}; a draft waits for your "
                                f"yes (short code {code})", owner=True,
                         how="`ascender bootstrap files approve --digest CODE --who NAME "
                             "--quote \"...\"` on your yes")
        return Check(False, "not there yet: " + ", ".join(missing))
    # All three are there, so whatever is wrong is the owner's to fix:
    # `bootstrap files draft` never changes a file that is there, and the
    # agent never edits these by hand. The same readers the daily run uses.
    problems: list[str] = []
    bad: list[str] = []
    start = None
    try:
        start = daily.recording_start(ws)
        record.epp_info_from(ws)
        record.pod_traffic_from(ws)
        record.endpoint_lists_from(ws)
    except yaml.YAMLError as exc:
        problems.append(_yaml_why("recording.yaml", exc))
    except (KeyError, TypeError, AttributeError):
        problems.append("recording.yaml has no start day (it needs `start: YYYY-MM-DD`)")
    except ValueError:
        problems.append("recording.yaml's start, epp_info_from, pod_traffic_from or "
                        "endpoint_lists_from is not a date like YYYY-MM-DD")
    if problems:
        bad.append("recording.yaml")
    try:
        repos = versions.load_repos(ws)
    except versions.VersionError as exc:
        problems.append(_load_why("repos.yaml", exc))
        repos = None
    except yaml.YAMLError as exc:
        problems.append(_yaml_why("repos.yaml", exc))
        repos = None
    no_clone = False
    if repos is None:
        bad.append("repos.yaml")
    else:
        if not repos:
            # The fast path's default (owner, 2026-12-15): no clone yet, a
            # note instead of a problem.
            no_clone = True
        for r in repos:
            if r["clone"] and not checkouts.is_clone(r["clone"]):
                no_clone = True
                problems.append(f"{r['name']}: {r['clone']} is not a git folder")
    try:
        kept = redact.load_reviewed(ws)
    except redact.ReviewedListError as exc:
        problems.append(_load_why("collect.yaml", exc))
        kept = None
        bad.append("collect.yaml")
    except yaml.YAMLError as exc:
        problems.append(_yaml_why("collect.yaml", exc))
        kept = None
        bad.append("collect.yaml")
    if problems:
        how = []
        if bad:
            how.append(f"edit {', '.join(bad)} in the workspace by hand; "
                       "`ascender bootstrap files draft` never changes a file that is there")
        if no_clone:
            how.append("make each clone repos.yaml names (`git clone`), or edit its path in "
                       "repos.yaml by hand")
        return Check(False, "; ".join(problems), owner=True, who="you",
                     how="; ".join(how))
    names = ", ".join(r["name"] for r in repos or [])
    n = len(kept or ())
    if not repos:
        return Check(True, f"recording starts {start}; no clone yet (the fast path's "
                           "default; add one by hand in repos.yaml); collect.yaml keeps "
                           + (f"{n} env value(s)" if n else "no env value"))
    return Check(True, f"recording starts {start}; repos: {names}; collect.yaml keeps "
                       + (f"{n} env value(s)" if n else "no env value"))


def _complete(ws: Path, day: date, broken: list[str]) -> bool:
    from ascender.recorder import daily
    try:
        return daily.day_complete(ws, day)
    except (Exception, SystemExit) as exc:  # one broken day never hides a good one
        if isinstance(exc, unattended.OldFlagName):
            raise
        broken.append(f"{day.isoformat()}: {exc}")
        return False


def _days(first: date, last: date) -> list[date]:
    return [date.fromordinal(n) for n in range(first.toordinal(), last.toordinal() + 1)]


def check_snapshot(ctx: Context) -> Check:
    """Done when a stored day is complete and no day from the recording start
    up to the newest stored day is left part way or missing. The snapshot
    records the days oldest first, so one that stopped part way leaves its
    last day started but not complete. A day after today's yesterday (not
    finished yet) is not counted."""
    from datetime import datetime, timedelta, timezone
    from ascender.recorder import daily
    ws = ctx.ws
    if ws is None or ctx.cluster is None:
        return Check(False, "needs cluster.yaml first")
    root = ws / "snapshots"
    yesterday = (ctx.today or datetime.now(timezone.utc).date()) - timedelta(days=1)
    found = sorted(date.fromisoformat(d.name) for d in root.iterdir()
                   if d.is_dir() and DAY.match(d.name) and _is_day(d.name)) \
        if root.is_dir() else []
    found = [d for d in found if d <= yesterday]
    try:
        start: Optional[date] = daily.recording_start(ws)
    except (Exception, SystemExit) as exc:      # recording.yaml: the files step says why
        if isinstance(exc, unattended.OldFlagName):
            raise
        start = None
    # A day folder from before the recording start (an import from before
    # the setup, say) is not one the snapshot records: it is not counted.
    early = [d for d in found if start is not None and d < start]
    found = [d for d in found if start is None or d >= start]
    notes = []
    if early:
        notes.append(f"{len(early)} day folder(s) before the recording start "
                     f"{start.isoformat()} ({early[0].isoformat()} to "
                     f"{early[-1].isoformat()}) are not counted")
    if start is not None:
        from ascender.recorder import start as rstart
        try:
            notes.extend(rstart.chain_notes(ws, ctx.day))
        except Exception:  # noqa: BLE001 - one note never stops the status
            pass
    broken: list[str] = []
    done = [d for d in found if _complete(ws, d, broken)]
    cant = f" (could not read {'; '.join(broken[:2])})" if broken else ""
    from ascender.snapshot import daily as sdaily
    try:
        reused = sdaily.reused_wait_line(ws)      # a day recorded with another's list (#417)
    except (OSError, ValueError):
        reused = None
    if reused and not done:
        notes.append(reused)
    if not done:
        if found:
            return Check(False, f"{len(found)} day(s) started, none complete yet; run it "
                                "again" + cant, notes=notes)
        return Check(False, "no stored day yet", notes=notes)
    ctx.complete_day = done[-1].isoformat()
    start = start or found[0]
    have = set(done)
    left = [d for d in _days(start, found[-1]) if d not in have]
    if left:
        shown = ", ".join(d.isoformat() for d in left[:3]) + (", and more" if len(left) > 3
                                                               else "")
        return Check(False, f"{len(done)} day(s) complete, but {len(left)} day(s) up to "
                            f"{found[-1].isoformat()} are not ({shown}): the snapshot "
                            "stopped part way, or a day could not be recorded. Run the "
                            "snapshot preview again: it asks only for what is missing" + cant
                            + (f". {reused.rstrip('.')}" if reused else ""),
                     notes=notes)
    if reused:
        notes.append(reused)
    newer = _days(found[-1] + timedelta(days=1), yesterday)
    if newer:
        notes.append(f"{len(newer)} newer finished day(s) are not recorded yet (through "
                     f"{yesterday.isoformat()}). Before the fit, run the snapshot again to "
                     "record them; after setup, the daily run records them")
    return Check(True, f"{done[-1].isoformat()} is complete ({len(done)} complete day(s) "
                       "stored)" + cant, notes=notes)


def _is_day(name: str) -> bool:
    try:
        date.fromisoformat(name)
        return True
    except ValueError:
        return False


def check_pools(ctx: Context) -> Check:
    """The census `ascender rules pools` makes, on the newest complete day
    (the one the snapshot check found). A newer day that is cut short, or
    still being recorded, is not read: its missing replies would look like
    missing pools."""
    from ascender.rules import discover
    ws = ctx.ws
    if ws is None or ctx.cluster is None:
        return Check(False, "needs cluster.yaml first")
    day = ctx.complete_day
    if day is None:
        return Check(False, "needs a complete stored day first")
    doc = discover.pool_census(ws, ctx.cluster, day)
    seen: dict[str, list[Mapping[str, Any]]] = {}
    for row in doc["pools"]:
        if row.get("declared_as"):
            seen.setdefault(row["declared_as"], []).append(row)
    census = f"`ascender rules pools --day {day}`"
    if not seen and doc.get("problems"):
        return Check(False, f"the EPP replies of {day} cannot be read yet, so the pools "
                            "cannot be checked: " + "; ".join(doc["problems"][:2]),
                     how=census)
    problems, notes = [], []
    later = _joined_later(ctx)
    for pool in ctx.cluster.pools:
        if pool.id in later:
            continue
        rows = seen.get(pool.id)
        if not rows:
            problems.append(f"pool {pool.id} ({pool.namespace}): the EPPs report no such "
                            f"pool on {day}")
            continue
        active = {e.name for e in ctx.cluster.active_epps(pool.id)}
        for row in rows:
            got = row.get("active_epp")
            if got and got not in active:
                problems.append(f"pool {pool.id}: on {day} the traffic goes through EPP "
                                f"{got}, but cluster.yaml names "
                                f"{', '.join(sorted(active)) or 'no'} active EPP")
    other = [f"{r['namespace']}/{r['inference_pool']}" for r in doc["pools"]
             if not r.get("declared_as")]
    if other:
        notes.append("the EPPs also report pools not in cluster.yaml: " + ", ".join(other)
                     + " (watching one is your choice)")
    if problems:
        problems += [f"could not read: {p}" for p in doc.get("problems") or []]
        return Check(False, "; ".join(problems), notes=notes,
                     how=f"{census} shows the same day; then `ascender cluster change draft`, "
                         "and its go card on your go")
    return Check(True, f"on {day} the EPPs report every pool in cluster.yaml, through its "
                       "active EPP", notes=notes)


def _onboard_drafts(ws: Path, pool_id: str) -> list[str]:
    root = ws / "rules" / "drafts"
    pat = re.compile(rf"^onboard-{re.escape(pool_id)}-\d{{4}}-\d\d-\d\d(-so-far)?$")
    # A day's full-day draft is newer than its so-far one (made the day after).
    return sorted((d.name for d in root.iterdir()
                   if d.is_dir() and pat.match(d.name) and (d / "fitted.yaml").is_file()),
                  key=lambda n: (n.removesuffix("-so-far"), not n.endswith("-so-far"))) \
        if root.is_dir() else []


def _fitted_shape(doc: Any) -> Optional[str]:
    """What is wrong with rules/fitted.yaml as a whole, or None. An empty
    file and `pools:` with nothing under it are fine: `rules adopt` takes
    them as no pool fitted yet."""
    from detectors.core import facts
    if doc is None:
        return None
    if not isinstance(doc, Mapping):
        return "it must be a mapping"
    if doc.get("schema") != facts.FITTED_SCHEMA:
        return f"its schema must be {facts.FITTED_SCHEMA!r}"
    if doc.get("pools") is not None and not isinstance(doc["pools"], Mapping):
        return "its pools must be a mapping of pool ID to its fitting"
    return None


def check_fit(ctx: Context) -> Check:
    import yaml
    from detectors.core import facts
    ws = ctx.ws
    if ws is None or ctx.cluster is None:
        return Check(False, "needs cluster.yaml first")
    path = facts.fitted_path(ws)
    # A file that is there but wrong: `rules adopt` stops on it, so only the
    # owner's edit fixes it.
    fix = (f"edit {_q(path)} by hand until it loads; `ascender rules adopt` does not change "
           "a file of the wrong shape")
    doc: Any = None
    if path.is_file():
        try:
            doc = yaml.safe_load(path.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            return Check(False, _yaml_why("rules/fitted.yaml", exc), owner=True, who="you",
                         how=fix)
        wrong = _fitted_shape(doc)
        if wrong:
            return Check(False, f"rules/fitted.yaml has a problem: {wrong}", owner=True,
                         who="you", how=fix)
    held = (doc or {}).get("pools") or {}
    fitted, drafted, bare, bad = [], [], [], []
    for pid in _setup_ids(ctx):
        if pid in held:
            try:
                facts.fitting_from_dict(doc, pid, source="rules/fitted.yaml")
                fitted.append(pid)
            except facts.FactsError as exc:
                bad.append(f"{pid}: {_load_why('rules/fitted.yaml', exc)}")
            continue
        found = _onboard_drafts(ws, pid)
        if found:
            drafted.append((pid, f"rules/drafts/{found[-1]}"))
        else:
            bare.append(pid)
    if bad:
        return Check(False, "rules/fitted.yaml has a problem: " + "; ".join(bad), owner=True,
                     who="you", how=fix)
    waits = ", ".join(f"{pid} ({folder})" for pid, folder in drafted)
    if drafted:
        pid, folder = drafted[0]
        adopt = (f"`ascender rules adopt --pool {pid} --draft {folder}` shows what it "
                 "changes and its short code; `ascender rules adopt approve` with the same "
                 "options and `--digest CODE --who NAME --quote \"...\"` writes it after "
                 "your yes")
    if bare:
        return Check(False, f"no fit yet for: {', '.join(bare)}"
                            + (f"; a draft waits for your yes for: {waits}; {adopt}"
                               if drafted else ""),
                     how=f"`ascender rules onboard --pool {bare[0]}"
                         + (" --so-far`" if _so_far(ctx) and ctx.complete_day is None
                            else "`"))
    if drafted:
        return Check(False, f"a draft fit waits for your yes for: {waits}; {adopt}",
                     owner=True,
                     how=f"`ascender rules adopt --pool {pid} --draft {folder}`, then "
                         f"`ascender rules adopt approve --pool {pid} --draft {folder}` "
                         "with --digest, --who and --quote after your yes")
    return Check(True, f"every pool has its fit: {', '.join(fitted)}")


def check_goals(ctx: Context) -> Check:
    from ascender import objective
    ws = ctx.ws
    if ws is None or ctx.cluster is None:
        return Check(False, "needs cluster.yaml first")
    import yaml
    fix = ("edit objective.yaml in the workspace by hand; `ascender objective draft` does not "
           "write over it")
    try:
        doc = objective.load(ws)
    except yaml.YAMLError as exc:
        # `objective draft` reads the old file first, so it stops on this too.
        return Check(False, _yaml_why("objective.yaml", exc), owner=True, who="you", how=fix)
    if doc is None:
        return Check(False, "objective.yaml is not there yet; ask the questions",
                     how="`ascender objective questions`")
    doc, left = _goals_for_setup(ctx, doc)
    errs = objective.validate(doc, _setup_cluster(ctx, doc))
    if errs:
        shown = "; ".join(errs[:3]) + ("; and more" if len(errs) > 3 else "")
        if not isinstance(doc, Mapping) or doc.get("status") == "confirmed":
            # `objective draft` refuses a confirmed file, and stops on one
            # that is not a mapping: the owner edits it.
            was = "is confirmed, but" if isinstance(doc, Mapping) else "is there, and"
            return Check(False, f"objective.yaml {was} `ascender objective check` finds: "
                                f"{shown}", owner=True, who="you", how=fix)
        return Check(False, f"`ascender objective check` finds: {shown}")
    # A goal on the EPP's TTFT that the stored days show the router does
    # not send: a note, with vLLM's TTFT to read instead (2026-12-08 brief).
    notes = left + objective.ttft_goal_notes(ws, doc, ctx.cluster)
    # Confirmed: `ascender objective confirm` on the owner's yes (decision 2),
    # or the owner's own edit.
    if doc.get("status") != "confirmed":
        return Check(False, "the goals pass the check and wait for your yes (status is "
                            f"{doc.get('status')}, not confirmed)", owner=True, notes=notes,
                     how="`ascender objective confirm` reads the goals back and gives their "
                         "short code; `ascender objective confirm approve --digest CODE --who "
                         "NAME --quote \"...\"` confirms them after your yes")
    return Check(True, f"objective.yaml is confirmed for every pool "
                       f"({', '.join(_setup_ids(ctx))})", notes=notes)


def check_baselines(ctx: Context) -> Check:
    """Each pool's baselines/<pool>/rule-pack.yaml is there and loads. A new
    pool's says it has none yet (`ascender bootstrap baselines`)."""
    from detectors.core import facts
    ws = ctx.ws
    if ws is None or ctx.cluster is None:
        return Check(False, "needs cluster.yaml first")
    have, missing, bad = [], [], []
    for pid in _setup_ids(ctx):
        path = facts.baselines_path(ws, pid)
        if not (path.exists() or path.is_symlink()):
            missing.append(pid)
            continue
        try:
            got = facts.load_baselines(ws, pid)
            have.append(f"{pid} ({len(got.rules)} rule(s))" if got.rules else f"{pid} (none yet)")
        except facts.FactsError as exc:
            bad.append(f"{pid}: {_load_why(f'baselines/{pid}/rule-pack.yaml', exc)}")
    if bad:
        return Check(False, "a baselines file has a problem: " + "; ".join(bad), owner=True,
                     who="you", how="edit that file by hand until it loads; `ascender "
                                    "bootstrap baselines` never replaces a file that is there")
    if missing:
        return Check(False, f"no baselines file yet for: {', '.join(missing)}; until it is "
                            "there, no detector runs for the pool")
    return Check(True, f"every pool has its baselines file: {', '.join(have)}")


def check_cost(ctx: Context) -> Check:
    """Each pool's cost-models/<pool>.yaml is there and is a YAML mapping
    (`ascender bootstrap cost` writes it from the draft, with the owner's
    values, on their yes). Done only when every pool is watched
    (ascender/pool_state.py). A value left empty is a note, not a stop: the
    values are the owner's to give, and headroom runs without them, leaving
    out only what needs each (an empty price: tokens, not dollars; issue
    #19). Headroom's own run-wide settings are the exception
    (detectors/headroom/config.py TOOL_SETTINGS): one left empty is a
    problem, as is one that is not a whole number above 0 (the same check
    headroom makes), since headroom cannot run without it."""
    import yaml
    from ascender import pool_state
    from ascender.bootstrap import cost
    from detectors.core import facts
    from detectors.headroom.config import (
        OWNER_VALUES, empty_value_effect, entry_setting_problems, load_yaml_text,
        owner_value_problem, setting_problems, setting_problems_text,
    )
    ws = ctx.ws
    if ws is None or ctx.cluster is None:
        return Check(False, "needs cluster.yaml first")
    have, bare, drafted, bad, notes = [], [], [], [], []
    for pid in _setup_ids(ctx):
        try:
            path = facts.cost_model_path(ws, pid)
        except facts.FactsError:
            found = cost.drafts(ws, pid)
            if found:
                drafted.append((pid, f"rules/drafts/{found[-1]}/{cost.DRAFT_FILE}"))
            else:
                bare.append(pid)
            continue
        try:
            doc = load_yaml_text(path.read_text(encoding="utf-8"))
        except (OSError, ValueError, yaml.YAMLError) as exc:
            bad.append(f"{pid}: {_load_why(f'cost-models/{pid}.yaml', exc)}")
            continue
        if not isinstance(doc, Mapping):
            bad.append(f"{pid}: cost-models/{pid}.yaml must be a mapping")
            continue
        have.append(pid)
        required = setting_problems(doc)
        if required:
            bad.append(f"{pid}: cost-models/{pid}.yaml has {len(required)} headroom "
                       f"setting(s) headroom cannot use, and it cannot run without them: "
                       f"{setting_problems_text(required)}")
        left = [k for k in cost.empty_values(doc) if k not in required]
        if left:
            read = [k for k in left if not empty_value_effect(k).startswith("nothing")]
            notes.append(f"cost-models/{pid}.yaml still leaves {len(left)} value(s) empty; "
                         "headroom runs and leaves out only what needs them (no price: no "
                         "dollar figure)"
                         + (f". The ones headroom reads: {', '.join(read)}" if read else "")
                         + ". Give one by editing that file")
        # Given, but not usable: headroom runs, and reads each as not given
        # (an entry setting: that entry is skipped). A bad output.default_mode
        # stops every headroom run for the pool, so that one is a problem.
        unusable = {**entry_setting_problems(doc),
                    **{k: why for k in OWNER_VALUES
                       if (why := owner_value_problem(k, cost._get(doc, k)))}}
        if "output.default_mode" in unusable:
            bad.append(f"{pid}: cost-models/{pid}.yaml gives output.default_mode as "
                       f"{unusable.pop('output.default_mode')}, so headroom cannot run")
        if unusable:
            notes.append(f"cost-models/{pid}.yaml gives {len(unusable)} value(s) headroom "
                         "cannot use: "
                         + ", ".join(f"{k} is {why}" for k, why in unusable.items())
                         + ". Headroom runs and reads each as not given (an entry "
                         "setting: that entry is skipped). Fix it by editing that file")
    fix = "edit that file by hand until it loads and gives every headroom setting"
    if bad:
        return Check(False, "a cost model has a problem: " + "; ".join(bad), owner=True,
                     who="you", how=fix, notes=notes)
    waits = ", ".join(f"{pid} ({draft})" for pid, draft in drafted)
    if bare:
        return Check(False, f"no cost model yet for: {', '.join(bare)}"
                            + (f"; a draft waits for your values and your yes for: {waits}"
                               if drafted else ""),
                     how=f"`ascender rules cost-draft --pool {bare[0]}"
                         + (" --so-far`" if _so_far(ctx) and ctx.complete_day is None
                            else "`"), notes=notes)
    if drafted:
        pid, draft = drafted[0]
        return Check(False, f"a draft cost model waits for your values and your yes for: "
                            f"{waits}",
                     how=f"read {draft} with the owner and ask for each value it leaves "
                         f"empty; `ascender bootstrap cost --pool {pid} --set KEY=VALUE ...` "
                         "shows the file and its short code; `ascender bootstrap cost "
                         "approve` with the same options, --digest, --who and --quote "
                         "writes it after your yes",
                     notes=notes)
    states = pool_state.pool_states(ws, ctx.cluster, _setup_ids(ctx))
    off = [f"{pid}: {s.why()}" for pid, s in states.items() if not s.watched]
    # A pool is watched when its fit and baselines are there too. While one
    # of those steps is not done, it is that step's to say; this one is done.
    other = [n for n in ("fit", "baselines")
             if not (ctx.results.get(n) or _run_check(n, ctx)).done]
    if off and other:
        return Check(True, f"every pool has its cost model: {', '.join(have)}",
                     notes=notes + [f"a pool is watched once the {' and '.join(other)} "
                                    f"step{'s are' if len(other) > 1 else ' is'} done too"])
    if off:
        return Check(False, "not every pool is watched yet: " + "; ".join(off), notes=notes)
    return Check(True, f"every pool has its cost model, and is watched: {', '.join(have)}",
                 notes=notes)


# --------------------------------------------------------------------------- #
# Pools that joined after setup (issue #423)
# --------------------------------------------------------------------------- #

GOALS = "goals"


def _applied_ops(ws: Path, op: str) -> set[str]:
    """The pool IDs named in `op` edits of cluster.yaml that were applied
    (`cluster-yaml-changed` events). Empty when the log cannot be read:
    then no pool is left out, as before."""
    from ascender import cluster_change, ledger
    try:
        events = ledger.read(ledger.workspace_events(ws))
    except (OSError, ValueError):
        return set()
    out: set[str] = set()
    for e in events:
        if not isinstance(e, Mapping) or e.get("kind") != cluster_change.CHANGED:
            continue
        for o in (e.get("detail") or {}).get("ops") or []:
            if isinstance(o, Mapping) and o.get("op") == op and isinstance(o.get("pool"), str):
                out.add(o["pool"])
    return out


def _goal_pools(ws: Path) -> Optional[set[str]]:
    """The pool IDs objective.yaml gives goals for; None when it cannot be
    read (the goals step says why)."""
    import yaml
    from ascender import objective
    try:
        doc = objective.load(ws)
    except (OSError, ValueError, yaml.YAMLError):
        return None
    pools = doc.get("pools") if isinstance(doc, Mapping) else None
    return {str(k) for k in pools} if isinstance(pools, Mapping) else set()


def _pool_needs(ctx: Context, pid: str, goals: Optional[set[str]]) -> list[str]:
    """What the pool still needs to be watched, and its goals."""
    from ascender import pool_state
    need = list(pool_state.pool_state(ctx.ws, pid).missing)
    if goals is not None and pid not in goals:
        need.append(GOALS)
    return need


def _joined_later(ctx: Context) -> dict[str, list[str]]:
    """The pools that joined after setup and are still onboarding, each
    with what it still needs. A pool joined later when an `add_pool` edit
    of cluster.yaml named it and was applied (by the owner's go or under
    the standing rule); the first cluster.yaml's pools are setup's own.
    The per-pool steps leave these out, so a pool picked up later does not
    undo a finished setup. Once it has everything it is checked as the
    others are. When every pool joined later, none is left out."""
    if ctx.ws is None or ctx.cluster is None:
        return {}
    if ctx.later is not None:
        return ctx.later
    out: dict[str, list[str]] = {}
    added = _applied_ops(ctx.ws, "add_pool")
    ids = ctx.cluster.pool_ids()
    if added & set(ids):
        goals = _goal_pools(ctx.ws)
        for pid in ids:
            if pid in added:
                try:
                    need = _pool_needs(ctx, pid, goals)
                except Exception:  # noqa: BLE001 - checked as the others; its step says why
                    need = []
                if need:
                    out[pid] = need
        if len(out) == len(ids):
            out = {}
    ctx.later = out
    return out


def _setup_ids(ctx: Context) -> list[str]:
    """The pool IDs the per-pool steps check: every pool in cluster.yaml
    but the ones that joined later and are still onboarding."""
    later = _joined_later(ctx)
    return [pid for pid in ctx.cluster.pool_ids() if pid not in later]


def _setup_cluster(ctx: Context, doc: Any) -> Any:
    """cluster.yaml for the goals check: an onboarding pool that joined
    later is left out unless objective.yaml already gives it goals (then
    they are checked as the others are)."""
    from dataclasses import replace
    later = _joined_later(ctx)
    if not later:
        return ctx.cluster
    pools = doc.get("pools") if isinstance(doc, Mapping) else None
    have = set(pools) if isinstance(pools, Mapping) else set()
    return replace(ctx.cluster, pools=tuple(p for p in ctx.cluster.pools
                                            if p.id not in later or p.id in have))


def _goals_for_setup(ctx: Context, doc: Any) -> tuple[Any, list[str]]:
    """objective.yaml without the goals of pools retired by an applied
    edit of cluster.yaml, and a note for them: they are no longer read, so
    they hold nothing up. Goals for a pool that was never declared stay a
    problem."""
    pools = doc.get("pools") if isinstance(doc, Mapping) else None
    if not isinstance(pools, Mapping):
        return doc, []
    declared = set(ctx.cluster.pool_ids())
    gone = sorted((set(pools) - declared) & _applied_ops(ctx.ws, "retire_pool"), key=str)
    if not gone:
        return doc, []
    kept = dict(doc, pools={k: v for k, v in pools.items() if k not in gone})
    return kept, [f"objective.yaml still gives goals for {_and(gone)}, retired from "
                  "cluster.yaml by an applied edit; they are not read. Take them out of "
                  "objective.yaml when you like"]


def pool_rows(ctx: Context) -> list[dict[str, Any]]:
    """Each pool in cluster.yaml: its state (watched or onboarding), what
    it still needs, and whether it joined after setup. Empty until
    cluster.yaml loads."""
    from ascender import pool_state
    if ctx.ws is None or ctx.cluster is None:
        return []
    later = _joined_later(ctx)
    added = _applied_ops(ctx.ws, "add_pool")
    goals = _goal_pools(ctx.ws)
    rows = []
    for pid in ctx.cluster.pool_ids():
        need = later.get(pid)
        if need is None:
            try:
                need = _pool_needs(ctx, pid, goals)
            except Exception:  # noqa: BLE001 - its step says what is wrong
                need = []
        rows.append({"pool": pid,
                     "state": pool_state.ONBOARDING if need else pool_state.WATCHED,
                     "missing": need, "joined_later": pid in added,
                     "held_out": pid in later})
    return rows


def pool_words(doc: Mapping[str, Any]) -> list[str]:
    """A line for each pool that joined later and is still onboarding."""
    out = []
    for r in doc.get("pools") or []:
        if r.get("held_out"):
            out.append(f"Pool {r['pool']} joined after setup and is onboarding: it still "
                       f"needs {_and(r['missing'])}. Setup's steps leave it out until "
                       f"then; `ascender rules onboard --pool {r['pool']}` starts its fit.")
    return out


CHECKS: dict[str, Callable[[Context], Check]] = {
    "tools": check_tools, "install": check_install, "skills": check_skills,
    "workspace": check_workspace,
    "guard": check_guard, "cluster-yaml": check_cluster, "logins": check_logins,
    "probe": check_probe, "files": check_files, "snapshot": check_snapshot,
    "pools": check_pools, "fit": check_fit, "baselines": check_baselines,
    "goals": check_goals, "cost": check_cost,
}


# --------------------------------------------------------------------------- #
# BLIS, the simulator: set up by default, but not a setup step
# --------------------------------------------------------------------------- #

BLIS_READY, BLIS_FACTS, BLIS_INSTALL = "ready", "make facts", "install"


def blis_readiness(ctx: Context) -> dict[str, Any]:
    """Is BLIS ready for simulator runs: the pinned binary is there, passes
    the pin check, and `ascender sim facts` was run for it (issue #246)?
    Studies are planned right after setup, and with no facts every plan
    rules out a simulator run. Setup can still finish without it: it is
    not a step, and it never holds `done`.

    `state`: `ready`; `make facts` (the binary is right, the facts file is
    missing or from another binary: the agent runs `ascender sim facts`,
    local and in seconds); `install` (no root, no binary or a wrong one:
    `ascender sim install`, on the owner's yes, as it needs Go and the
    network). Reads files only: the machine config, the binary (for its
    sha256) and the facts file. Never runs the binary."""
    from ascender.investigation import _config, doctor
    try:
        root = _config.load_machine_config(ctx.environ).get("blis_apparatus_root")
    except (_config.ConfigError, UnicodeDecodeError) as exc:  # bad YAML, or not UTF-8
        return {"state": BLIS_INSTALL, "ready": False, "who": "you",
                "why": f"the machine config can't be read: {_load_why('it', exc)}",
                "how": f"fix {_config.machine_config_path(ctx.environ)}", "binary": None}
    try:
        info = doctor.blis_binary_info(root)
    except OSError as exc:  # the binary is there but can't be read (issue #272)
        where = exc.filename or "the pinned BLIS binary"
        return {"state": BLIS_INSTALL, "ready": False, "who": "you",
                "why": f"{where} can't be read ({exc.strerror or exc})",
                "how": f"make {where} readable, or `ascender sim install --redo`",
                "binary": exc.filename}
    out = {"binary": info.get("path"), "ref": info.get("tag")}
    if info.get("sha256_ok") and info.get("facts_ok"):
        return dict(out, state=BLIS_READY, ready=True, who=None, how=None,
                    why=f"the pinned binary ({info.get('tag')}) passes the pin check, and "
                        "its facts are made")
    if info.get("sha256_ok"):
        return dict(out, state=BLIS_FACTS, ready=False, who="agent",
                    why=info.get("problem") or "the BLIS facts are not made",
                    how="`ascender sim facts` (local, no network, a few seconds)")
    how = ("`ascender sim install --redo`" if info.get("present") else
           "`ascender sim install`" if root else
           "`ascender sim install --root DIR`, then save the root line it prints")
    return dict(out, state=BLIS_INSTALL, ready=False, who="agent, after your yes",
                why=info.get("problem") or "the pinned BLIS binary is not set up",
                how=f"{how} (needs Go and the network)")


def blis_words(b: Mapping[str, Any]) -> list[str]:
    """BLIS's readiness in plain words."""
    if b.get("ready"):
        return [f"BLIS (simulator runs): ready; {b['why']}."]
    return [f"BLIS (simulator runs): not ready; {b['why']}. Setup can finish without it, "
            "but until it is ready no study plan can pick a simulator run.",
            f"  How: {b['how']}; who: {b['who']}."]


# --------------------------------------------------------------------------- #
# The whole status
# --------------------------------------------------------------------------- #


def _run_check(name: str, ctx: Context) -> Check:
    try:
        return CHECKS[name](ctx)
    except unattended.OldFlagName:
        raise
    except (Exception, SystemExit) as exc:  # one broken check never stops the rest
        import yaml
        what = f"a file the {steps.step(name).label} step reads"
        if isinstance(exc, yaml.YAMLError):    # its text quotes the file's line
            return Check(False, "could not check: " + _yaml_why(what, exc))
        return Check(False, f"could not check: {_load_why(what, exc)}")


def _rows(ctx: Context) -> list[dict[str, Any]]:
    """Every step's row: its check, its needs, and its state."""
    rows: list[dict[str, Any]] = []
    by: dict[str, dict[str, Any]] = {}
    met: dict[str, bool] = {}           # done, and every need met
    first = None
    fast_done = _fast_approved(ctx)
    for s in steps.STEPS:
        c = _run_check(s.name, ctx)
        if fast_done and s.name in ("probe", "snapshot", "pools") and not c.done:
            # The fast path (owner, 2026-12-15): its probe ran inside the
            # stage, and the daily run records the finished days under A6,
            # so these are left to it, not to setup.
            c = Check(True, "left to the first daily run: the fast path probed and drafted "
                            "inside its stage, and the daily run records each finished day "
                            "(decision A6), so nothing waits on you here")
        ctx.results[s.name] = c
        blocked: list[str] = []
        until: Optional[datetime] = None
        wait = None
        for n in s.needs:
            if n == "snapshot" and s.name in steps.SO_FAR_OK and _so_far(ctx):
                # The owner chose to start from today's data so far
                # (`ascender record so-far`; owner, 2026-12-09). The capture
                # stands in for the stored day only: it needs the logins, as
                # the capture does, so the guard stays first.
                n = steps.SO_FAR_NEEDS
            if n == steps.FINISHED_DAY:
                # It only holds back the start: a done step is done.
                block = None if c.done else finished_day_block(ctx)
                if block is not None:
                    wait, until = block
                    blocked.append(n)
                continue
            if not met[n]:
                # Name the steps that hold it up: a step that can be done
                # now, or one that waits on time. Not a step between them.
                up = by[n]
                roots = up["blocked_by"] if up["state"] in (DONE, NOT_YET) and not up["until"] \
                    else [n]
                blocked += [b for b in roots if b not in blocked]
        met[s.name] = c.done and not blocked
        if c.done:
            state = DONE
        elif blocked:
            state = NOT_YET
        elif first is None:
            state = WAITING if c.owner else NEXT
        else:
            state = WAITING if c.owner else READY
        if state == NOT_YET and wait is None:
            wait = "waits on " + _and(steps.step(b).label if b != steps.FINISHED_DAY else b
                                      for b in blocked)
        row = {"step": s.name, "phase": s.phase, "label": s.label, "who": c.who or s.who,
               "state": state, "why": c.why, "how": c.how or s.how, "notes": list(c.notes),
               "needs": list(s.needs), "blocked_by": blocked,
               "until": utc_days.iso(until) if until else None,
               "until_words": (f"{utc_days.clock_words(until, ctx.tz)}, {utc_days.LAND}"
                               if until else None),
               "wait": wait}
        if first is None and state in (NEXT, WAITING):
            first = row
        by[s.name] = row
        rows.append(row)
    return rows


def _so_far(ctx: Context) -> bool:
    """A so-far capture is there (`ascender record so-far`)."""
    if ctx.ws is None:
        return False
    from ascender.recorder import so_far
    try:
        return so_far.latest(ctx.ws) is not None
    except (OSError, ValueError):
        return False


def _fast(ctx: Context) -> Optional[dict[str, Any]]:
    """The fast path's state and code (`ascender bootstrap fast`), or None."""
    if ctx.ws is None:
        return None
    from ascender.bootstrap import fastscope
    try:
        return fastscope.state(ctx.ws)
    except (OSError, ValueError):
        return None


def _fast_approved(ctx: Context) -> bool:
    """The fast path's bundle was approved (yes 2)."""
    f = _fast(ctx)
    return bool(f) and f.get("state") == "approved"


def _off_path(ctx: Context) -> Optional[dict[str, Any]]:
    """How many things the records show off the normal path, and the
    command that shows them (issue #426); None when there are none or the
    count can't be read. It never changes `done` or the exit code."""
    ws = ctx.workspace
    if ws is None or not ws.is_dir():
        return None
    from ascender.bootstrap import setup_report
    try:
        n = setup_report.off_path(ws, today=ctx.day)
    except (OSError, ValueError):
        return None
    return {"count": n, "report": setup_report.again(ws)} if n else None


def off_path_words(off: Optional[Mapping[str, Any]]) -> list[str]:
    """The one line status adds when something is off the normal path."""
    if not off:
        return []
    what = "thing is" if off["count"] == 1 else "things are"
    return [f"{off['count']} {what} off the normal path in the records; "
            f"to see them: {off['report']}"]


def _and(items: Any) -> str:
    xs = list(items)
    return xs[0] if len(xs) == 1 else ", ".join(xs[:-1]) + " and " + xs[-1]


def status(workspace: Optional[Path], *, environ: Optional[Mapping[str, str]] = None,
           host: Optional[str] = None, repo: Optional[Path] = None,
           python: Optional[Sequence[int]] = None, today: Optional[date] = None,
           tz: Optional[tzinfo] = None) -> dict[str, Any]:
    """Every step's state and why, the steps ready now, the steps that wait
    on time, and the next step (None when no step is ready). Reads local
    files only; sends nothing."""
    env = dict(os.environ if environ is None else environ)
    ctx = Context(workspace=Path(os.path.expanduser(str(workspace))) if workspace else None,
                  environ=env, repo=Path(repo or REPO), host=host,
                  python=tuple(python) if python else tuple(sys.version_info[:3]),
                  today=today, tz=tz)
    rows = _rows(ctx)
    ready = [r for r in rows if r["state"] in (NEXT, WAITING, READY)]
    done = all(r["state"] == DONE for r in rows)
    waits = [{"step": r["step"], "label": r["label"], "until": r["until"],
              "until_words": r["until_words"], "why": r["wait"]}
             for r in rows if r["until"]]
    doc = {"schema": SCHEMA, "workspace": str(ctx.workspace) if ctx.workspace else None,
           "steps": rows, "next": ready[0] if ready else None,
           "ready": [r["step"] for r in ready], "waits": waits, "done": done,
           "after": steps.AFTER if done else None,
           "fast_path": _fast(ctx), "blis": blis_readiness(ctx), "pools": pool_rows(ctx),
           "off_path": _off_path(ctx)}
    doc["summary"] = summary(doc)
    return doc


def summary(doc: Mapping[str, Any]) -> list[str]:
    """What can be done now, and what waits (and until when), in plain
    words. Empty when setup is done."""
    if doc.get("done"):
        return []
    rows = {r["step"]: r for r in doc["steps"]}
    out = []
    ready = [rows[n]["label"] for n in doc.get("ready") or []]
    out.append(f"These steps can be done now: {', '.join(ready)}." if ready
               else "No step can be done now.")
    out += _fast_words(doc.get("fast_path"))
    timed = {w["step"] for w in doc.get("waits") or []}
    for w in doc.get("waits") or []:
        after = [r["label"] for r in doc["steps"]
                 if r["state"] == NOT_YET and w["step"] in r["blocked_by"]]
        out.append(f"These wait until {w['until_words']}: {w['label']}"
                   + (f", and after it {', '.join(after)}" if after else "") + ".")
    rest: dict[str, list[str]] = {}
    for r in doc["steps"]:
        if r["state"] != NOT_YET or r["step"] in timed or set(r["blocked_by"]) & timed:
            continue
        key = _and(rows[b]["label"] for b in r["blocked_by"] if b in rows) or "an earlier step"
        rest.setdefault(key, []).append(r["label"])
    out += [f"These wait on {k}: {', '.join(v)}." for k, v in rest.items()]
    return out


def _fast_words(fast_state: Optional[Mapping[str, Any]]) -> list[str]:
    """What status says about the fast path, in plain words (owner,
    2026-12-15)."""
    from ascender.bootstrap import fastscope
    return fastscope.status_words(fast_state)


def words(doc: Mapping[str, Any]) -> list[str]:
    """The status in plain words, one line per step, then what can be done
    now, what waits, and the next step."""
    ws = doc.get("workspace") or "none named yet"
    out = [f"Setup, step by step (workspace: {ws}):"]
    wl = max(len(r["label"]) for r in doc["steps"])
    sl = max(len(s) for s in STATES)
    for r in doc["steps"]:
        why = r["wait"] or r["why"]
        if r["state"] == NOT_YET and not r["until"] and not r["why"].startswith("needs "):
            why = f"{r['wait']} ({r['why']})"
        out.append(f"  {r['label']:<{wl}}  {r['state']:<{sl}}  {why}")
        for n in r["notes"]:
            out.append(f"  {'':<{wl}}  {'':<{sl}}  (note: {n})")
    out.append("")
    out += pool_words(doc)
    if doc.get("blis"):
        out += blis_words(doc["blis"])
    out += _fast_words(doc.get("fast_path"))
    out += off_path_words(doc.get("off_path"))
    nxt = doc.get("next")
    if doc.get("done"):
        out.append("Setup is done, phases A to E: the workspace is set up. Ascender sets up "
                   "nothing more by itself.")
        out.append(f"Next: {doc['after']}.")
        return out
    out += doc.get("summary") or summary(doc)
    if nxt is None:
        out.append("Run status again when the wait is over.")
        return out
    wait = " (waiting on you)" if nxt["state"] == WAITING else ""
    out.append(f"Next: {nxt['label']}{wait}: {nxt['why']}")
    out.append(f"  Who: {nxt['who']}.")
    out.append(f"  How: {nxt['how']}")
    return out


def run(args: Any) -> int:
    from detectors.core import facts
    ws = args.workspace or os.environ.get("ASCENDER_WORKSPACE") or facts.workspace_here()
    doc = status(Path(ws) if ws else None, host=args.host)
    if args.json:
        print(json.dumps(doc, indent=1))
    else:
        for line in words(doc):
            print(line)
    return 0 if doc["done"] else 1

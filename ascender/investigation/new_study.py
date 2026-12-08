#!/usr/bin/env python3
"""Scaffold a study (in the session repo, or outside any checkout), and guard commits.

    new_study.py --slug S [--question TEXT] [--tracking fork|untracked]
    new_study.py --slug S --location DIR --target CHECKOUT [--question TEXT]
                 [--parent STUDY]
    new_study.py --commit-guard

Scaffold: creates <toplevel>/investigations/<slug>/{question.md, plan.md,
hand-score.md} from the skill's assets/, with question.md pinned to the repo's
remote URL, branch, HEAD sha and the engine versions doctor.py reports.

On the first study in a repo (no per-repo config yet) the tracking mode is
needed: --tracking, or an interactive prompt when stdin is a TTY; otherwise it
is an error.
  fork       writes investigations/config.yaml (committed, on your fork only)
  untracked  writes <config home>/repos/<repo>.yaml and adds `investigations/`
             to .git/info/exclude (local, never committed)

--location DIR --target CHECKOUT (always together) puts the study at
DIR/<slug>/, outside the code checkout, and writes DIR/<slug>/study.json
naming the target repo, the checkout's path, the study's name and its runs
dir (see _study.py). Every other script reads that file instead of asking
git where the study sits. No tracking mode is needed (the study is not in
the repo). The name can't be reused: the runs dir $RUNS/<repo>/<slug>/ must
be new, and gets an owner file naming this study. Running the same command
again for a study that already exists with the same study.json does
nothing and exits 0. new_study.py never creates or removes a checkout.
Such a study also starts with a status.json in state `planning`
(study_status.py). --parent STUDY (with --location) names the study this
one follows up; it goes into study.json and question.md.

--commit-guard exits 0 when committing investigations/ on the current branch
is allowed, 1 when it isn't (untracked mode, or the push remote is the
upstream remote, or upstream can't be determined), 2 on usage errors.
"""
from __future__ import annotations

import argparse
import datetime as dt
import re
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True  # an install inside a target repo must not dirty it (D4)
from ascender.investigation import _config  # noqa: E402
from ascender.investigation import _study  # noqa: E402
from ascender.investigation import doctor  # noqa: E402
from ascender.investigation import study_status  # noqa: E402

ASSETS = HERE.parents[1] / "skills" / "investigation" / "assets"
SLUG_RE = re.compile(r"[a-z0-9][a-z0-9._-]*")
EXCLUDE_LINE = "investigations/"
TRACKING_MODES = ("fork", "untracked")


class StudyError(Exception):
    pass


def render(template: str, values: dict) -> str:
    return re.sub(r"\{\{(\w+)\}\}", lambda m: str(values.get(m.group(1), m.group(0))), template)


def read_asset(name: str) -> str:
    return (ASSETS / name).read_text(encoding="utf-8")


def exclude_path(top: Path) -> Path:
    p = _config.git("rev-parse", "--git-path", "info/exclude", cwd=top)
    path = Path(p) if p else Path(".git/info/exclude")
    return path if path.is_absolute() else top / path


def add_exclude(top: Path) -> bool:
    """Add `investigations/` to .git/info/exclude. Idempotent; True if it was added."""
    path = exclude_path(top)
    text = path.read_text(encoding="utf-8") if path.is_file() else ""
    if any(line.strip() in (EXCLUDE_LINE, "/" + EXCLUDE_LINE) for line in text.splitlines()):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    if text and not text.endswith("\n"):
        text += "\n"
    path.write_text(text + EXCLUDE_LINE + "\n", encoding="utf-8")
    return True


def existing_repo_config(top: Path) -> tuple[Path | None, dict]:
    for p in _config.repo_config_paths(top):
        if p.is_file():
            return p, _config._load_mapping(p)
    return None, {}


def ask_tracking(repo: dict) -> str:
    print("First study in this repo: choose a tracking mode for investigations/.", file=sys.stderr)
    print(f"  remotes: {', '.join(f'{k}={v}' for k, v in repo['remotes'].items()) or 'none'}",
          file=sys.stderr)
    print(f"  upstream: {repo['upstream_remote'] or 'unknown'}; push remote: "
          f"{repo['push_remote'] or 'unknown'}", file=sys.stderr)
    print("  fork      commit investigations/ on your fork only (default)", file=sys.stderr)
    print("  untracked keep studies on disk only (.git/info/exclude)", file=sys.stderr)
    while True:
        print("tracking [fork/untracked] (fork): ", end="", file=sys.stderr, flush=True)
        line = sys.stdin.readline()
        if not line:
            raise StudyError("no tracking mode given")
        ans = line.strip().lower() or "fork"
        if ans in TRACKING_MODES:
            return ans


def ensure_repo_config(top: Path, repo: dict, tracking_flag: str | None) -> tuple[str, list[str]]:
    """Return (tracking mode, notes). Writes the repo config on the first study."""
    notes: list[str] = []
    path, cfg = existing_repo_config(top)
    if path is not None:
        mode = cfg.get("tracking")
        if mode not in TRACKING_MODES:
            raise StudyError(f"{path}: `tracking` must be fork or untracked, got {mode!r}")
        if tracking_flag and tracking_flag != mode:
            raise StudyError(f"{path} already says tracking: {mode}; edit it by hand to change "
                             f"modes (asked for {tracking_flag})")
        if mode == "untracked" and add_exclude(top):
            notes.append(f"added {EXCLUDE_LINE} to {exclude_path(top)}")
        return mode, notes

    mode = tracking_flag
    if mode is None:
        if sys.stdin.isatty():
            mode = ask_tracking(repo)
        else:
            raise StudyError("first study in this repo: pass --tracking fork|untracked "
                             "(ask the owner which; stdin is not a TTY, so I can't prompt)")
    upstream = repo.get("upstream_remote") or "upstream"
    text = render(read_asset("config.yaml.tmpl"),
                  {"repo_name": repo["name"], "tracking": mode, "upstream_remote": upstream})
    if mode == "fork":
        dest = top / "investigations" / "config.yaml"
    else:
        dest = _config.config_home() / "repos" / f"{repo['name']}.yaml"
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(text, encoding="utf-8")
    notes.append(f"wrote {dest} (tracking: {mode}, upstream_remote: {upstream})")
    if repo.get("upstream_remote") is None:
        notes.append("upstream remote could not be determined; set upstream_remote in "
                     f"{dest} before committing")
    if mode == "untracked" and add_exclude(top):
        notes.append(f"added {EXCLUDE_LINE} to {exclude_path(top)}")
    return mode, notes


def engine_rows(report: dict) -> str:
    rows = []
    for name, e in report["engines"].items():
        if e["found"]:
            parts = [e.get("version"), f"@ {e['sha'][:12]}" if e.get("sha") else None,
                     f"({e['ref']})" if e.get("ref") else None, f"via {e['source']}"]
            val = " ".join(p for p in parts if p)
            if e.get("pin"):
                val += f"; pin {e['pin']}"
            if e.get("warnings"):
                val += "; WARN: " + " | ".join(e["warnings"])
        else:
            val = "not found"
        rows.append(f"| Engine `{name}` | {val} |")
    return "\n".join(rows)


def method_lists(report: dict) -> tuple[str, str]:
    av = [n for n, m in report["methods"].items() if m["available"]]
    un = [f"{n} ({m.get('reason', '')})" for n, m in report["methods"].items() if not m["available"]]
    return ", ".join(av) or "none", "; ".join(un) or "none"


def _values(slug: str, question: str | None, report: dict, tracking: str,
            runs_dir: Path) -> dict:
    repo = report["repo"]
    available, unavailable = method_lists(report)
    return {
        "slug": slug,
        "question": question or "TODO: the question, in your words",
        "date": dt.date.today().isoformat(),
        "repo_name": repo["name"],
        "remote_url": remote_url(repo),
        "branch": repo.get("branch") or "(detached)",
        "head": repo.get("head") or "unknown",
        "tracking": tracking,
        "runs_dir": str(runs_dir),
        "engine_rows": engine_rows(report),
        "available_methods": available,
        "unavailable_methods": unavailable,
    }


def remote_url(repo: dict) -> str:
    return repo["remotes"].get(repo.get("upstream_remote") or "") \
        or repo["remotes"].get("origin") or next(iter(repo["remotes"].values()), "none")


def _write_templates(study: Path, values: dict, *, missing_only: bool = False) -> None:
    study.mkdir(parents=True, exist_ok=missing_only)
    for tmpl, out in (("question.md.tmpl", "question.md"), ("plan.md.tmpl", "plan.md"),
                      ("hand-score.md.tmpl", "hand-score.md")):
        if missing_only and (study / out).exists():
            continue
        (study / out).write_text(render(read_asset(tmpl), values), encoding="utf-8")


def _owner_problem(runs: Path, study: Path) -> str | None:
    """Why this runs dir can't be used by `study` (None = it can)."""
    owner = _study.read_owner(runs)
    if owner is None:
        return None
    if owner.get("study") == str(study):
        return None
    return (f"the name is already used: {runs} belongs to the study "
            f"{owner.get('study') or '(unreadable owner file)'}; pick another slug")


def scaffold(slug: str, question: str | None, tracking: str | None, cwd=None) -> dict:
    if not SLUG_RE.fullmatch(slug):
        raise StudyError(f"bad slug {slug!r}: lowercase letters, digits, '.', '_' and '-' only")
    report = doctor.collect(cwd=cwd, offline=True)
    if report is None:
        raise StudyError("not inside a git repo")
    top = Path(report["repo"]["toplevel"])
    repo = report["repo"]
    study = top / "investigations" / slug
    if study.exists():
        raise StudyError(f"{study} already exists; pick another slug")
    runs = _config.runs_dir(repo["name"], slug)
    problem = _owner_problem(runs, study)   # a study outside a checkout has this name
    if problem:
        raise StudyError(problem)
    mode, notes = ensure_repo_config(top, repo, tracking)
    _write_templates(study, _values(slug, question, report, mode, runs))
    if mode == "fork" and repo.get("push_is_upstream"):
        notes.append(f"push remote {repo['push_remote']!r} is the upstream remote: the commit "
                     "guard will refuse to commit investigations/ until you push to a fork")
    return {"study": str(study), "tracking": mode, "notes": notes}


def study_record(slug: str, report: dict, runs: Path) -> dict:
    repo = report["repo"]
    return {"schema": _study.SCHEMA, "name": slug,
            "target": {"repo_name": repo["name"], "path": repo["toplevel"],
                       "remote_url": remote_url(repo), "commit": repo.get("head")},
            "runs_dir": str(runs), "created": dt.date.today().isoformat()}


def parent_record(parent) -> dict:
    """The parent study, as study.json records it. It must be a study folder."""
    p = Path(parent).expanduser().resolve()
    if not (p / "question.md").is_file():
        raise StudyError(f"--parent {p}: not a study (no question.md)")
    try:
        info = _study.resolve(p)
    except _study.StudyFileError as e:
        raise StudyError(f"--parent {p}: {e}") from e
    return {"name": info.name, "path": str(p), "repo_name": info.repo_name}


def _same_study(a: dict, b: dict) -> bool:
    keys = ("schema", "name", "runs_dir", "parent")
    return (all(a.get(k) == b.get(k) for k in keys)
            and a["target"]["repo_name"] == b["target"]["repo_name"]
            and a["target"]["path"] == b["target"]["path"])


def scaffold_outside(slug: str, question: str | None, location, target,
                     parent=None, runs_root=None) -> dict:
    """The study at <location>/<slug>/, about the checkout at `target`. Its
    runs dir is <runs_root>/<repo>/<slug>/: `runs_root` is the workspace's
    runs/ (given by Ascender, which knows its workspace), else found as
    _config.runs_root() does."""
    if not SLUG_RE.fullmatch(slug):
        raise StudyError(f"bad slug {slug!r}: lowercase letters, digits, '.', '_' and '-' only")
    target = Path(target).expanduser()
    if not target.is_dir():
        raise StudyError(f"--target {target}: no such directory (new_study.py never "
                         "creates a checkout)")
    report = doctor.collect(cwd=target, offline=True)
    if report is None:
        raise StudyError(f"--target {target}: not inside a git repo")
    top = Path(report["repo"]["toplevel"]).resolve()
    location = Path(location).expanduser().resolve()
    study = location / slug
    if study == top or top in study.parents:
        raise StudyError(f"--location {location} is inside the checkout {top}; for a study "
                         "inside the repo, leave out --location and --target")
    report["repo"]["toplevel"] = str(top)
    runs = (Path(runs_root) / report["repo"]["name"] / slug if runs_root is not None
            else _config.runs_dir(report["repo"]["name"], slug)).resolve()
    record = study_record(slug, report, runs)
    if parent is not None:
        record["parent"] = parent_record(parent)
        if Path(record["parent"]["path"]) == study:
            raise StudyError("--parent is this study")
    owner = _study.read_owner(runs)
    ours = owner is not None and owner.get("study") == str(study)
    partial = False
    if study.exists():
        try:
            have = _study.load(study)
        except _study.StudyFileError as e:
            raise StudyError(f"{study} already exists with a broken study.json: {e}")
        if have is not None and _same_study(have, record) and ours:
            return {"study": str(study), "tracking": "outside", "created": False,
                    "notes": ["already created with this target and runs dir; nothing "
                              "written"]}
        if not (have is None and ours):
            raise StudyError(f"{study} already exists; pick another slug")
        partial = True        # an earlier run stopped before writing study.json
    problem = _owner_problem(runs, study)
    if problem:
        raise StudyError(problem)
    if not ours and runs.exists() and any(runs.iterdir()):
        raise StudyError(f"the name is already used: {runs} exists (a study inside a "
                         "checkout, or an older one); pick another slug")
    # Order: claim the name, write the files, then study.json last. A run that
    # stops part way is finished by running the same command again.
    _study.write_json_atomic(_study.owner_file(runs),
                             {"schema": _study.OWNER_SCHEMA, "study": str(study),
                              "target_path": str(top), "name": slug})
    _write_templates(study, _values(slug, question, report, "outside (study.json)", runs),
                     missing_only=partial)
    if parent is not None:
        par = record["parent"]
        q = study / "question.md"
        if "## Parent study" not in q.read_text(encoding="utf-8"):
            with open(q, "a", encoding="utf-8") as f:
                f.write(f"\n## Parent study\n\nThis study follows up `{par['name']}` "
                        f"(`{par['path']}`).\n")
    study_status.write_initial(study)
    _study.write_json_atomic(_study.study_file(study), record)
    notes = [f"wrote {_study.study_file(study)} (target {top}, runs dir {runs})"]
    if partial:
        notes.append("finished a study an earlier run left part way")
    return {"study": str(study), "tracking": "outside", "created": True, "notes": notes}


def commit_guard(cwd=None) -> tuple[bool, str]:
    report = doctor.collect(cwd=cwd, offline=True)
    if report is None:
        return False, "not inside a git repo"
    repo = report["repo"]
    top = Path(repo["toplevel"])
    path, cfg = existing_repo_config(top)
    mode = cfg.get("tracking") if path else None
    if mode == "untracked":
        return False, "tracking is untracked: investigations/ stays on disk and is never committed"
    if not repo.get("branch"):
        return False, "detached HEAD: no branch, so no push remote to check"
    if repo.get("upstream_remote") is None:
        return False, f"upstream remote unknown ({repo['upstream_reason']}); set upstream_remote " \
                      "in the repo config"
    if not repo.get("push_remote"):
        return False, f"branch {repo['branch']} has no push remote"
    if repo["push_is_upstream"]:
        return False, (f"branch {repo['branch']} pushes to {repo['push_remote']!r}, the upstream "
                       "remote: never commit investigations/ there (push to your fork: "
                       f"git config branch.{repo['branch']}.pushRemote <fork>)")
    note = "" if mode else " (no repo config yet; assuming fork)"
    return True, (f"ok: branch {repo['branch']} pushes to {repo['push_remote']!r}, not upstream "
                  f"{repo['upstream_remote']!r}{note}")


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--slug")
    ap.add_argument("--question")
    ap.add_argument("--tracking", choices=TRACKING_MODES)
    ap.add_argument("--location", metavar="DIR",
                    help="put the study at DIR/<slug>/, outside the checkout (needs --target)")
    ap.add_argument("--target", metavar="CHECKOUT",
                    help="the checkout the study is about (needs --location)")
    ap.add_argument("--parent", metavar="STUDY",
                    help="the study this one follows up (needs --location)")
    ap.add_argument("--commit-guard", action="store_true",
                    help="exit 0 if committing investigations/ is allowed here, else 1")
    a = ap.parse_args(argv)
    if a.commit_guard:
        ok, msg = commit_guard()
        print(f"commit-guard: {msg}", file=sys.stdout if ok else sys.stderr)
        return 0 if ok else 1
    if not a.slug:
        ap.error("--slug is required (or use --commit-guard)")
    if (a.location is None) != (a.target is None):
        ap.error("--location and --target go together")
    if a.parent is not None and a.location is None:
        ap.error("--parent needs --location and --target (it is kept in study.json)")
    if a.location is not None and a.tracking:
        ap.error("--tracking is for studies inside the repo; a study made with "
                 "--location is outside it")
    try:
        if a.location is not None:
            res = scaffold_outside(a.slug, a.question, a.location, a.target, a.parent)
        else:
            res = scaffold(a.slug, a.question, a.tracking)
    except (StudyError, _config.ConfigError, OSError) as e:
        print(f"new_study: {e}", file=sys.stderr)
        return 2
    verb = "created" if res.get("created", True) else "exists"
    print(f"{verb} {res['study']} (tracking: {res['tracking']})")
    for n in res["notes"]:
        print(f"  - {n}")
    return 0


if __name__ == "__main__":
    sys.exit(main())

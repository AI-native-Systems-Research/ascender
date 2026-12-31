"""`ascender skills link` and `ascender skills unlink`: link every Ascender
skill from this clone into the folders where the owner's agents read
skills.

    ascender skills link [--dir FOLDER ...] [--workspace W] [--json]
    ascender skills link approve [--dir FOLDER ...] --digest CODE --who NAME --quote "..."
    ascender skills unlink [--workspace W] [--json]
    ascender skills unlink approve --digest CODE --who NAME --quote "..."

**The skills** are the folders in `<repo>/skills/` that hold a SKILL.md.
`<repo>` is the clone this code runs from.

**The folders** it links them into:

1. `~/.agents/skills`, always. Made if missing.
2. A row of the table (ascender/skill_folders.py) whose agent does not
   read `~/.agents/skills`, when that agent is in use here (its own folder,
   such as `~/.claude`, is there). Today that is only Claude Code: when
   `~/.claude` is there, `~/.claude/skills` is linked too, and made if
   missing. When `~/.claude` is not there, nothing is made for it.
3. The folders the owner approved with `--dir`, remembered in
   `~/.config/ascender/skill-links.json` (one list of folders, written only
   on the owner's yes).

Every link points at `<repo>/skills/<name>`, by its full path. Nothing is
ever copied, and nothing is written inside the clone. A folder that sits
inside this clone or another Ascender clone is skipped, with a note.

**What it does with each skill in each folder** (4.3):

- nothing there: makes the link;
- a link into this clone: nothing, it is fine;
- a link into another Ascender clone (the target's folder two up holds a
  pyproject.toml with name "ascender"): moves the link to this clone;
- a link into this clone, but to another skill: points it at this skill;
- a link that points nowhere: fixes it;
- a link to something else: leaves it alone, and says so;
- a real folder with the skill's name (a stale copy): moves it aside,
  never deletes it, to `~/.local/state/ascender/stale-skills/<UTC time>/
  <folder>/<name>`, then makes the link. But when the npx installer's lock
  file (`~/.agents/.skill-lock.json`) lists it, it does not move it: it
  says to run `npx skills remove <name> -g` first, so npx does not bring
  the copy back;
- a link into this clone for a skill the clone no longer has: removes it.

A skills folder that is itself a link, or sits under a link inside the
home folder, is not written through. The plan says so, and the owner
links by hand there. The same goes for the stale-skills folder: when the
way to it goes through a link, stale copies are not moved, and the owner
moves them by hand.

**The yes.** Without `approve` it writes nothing. It shows the plan and a
short code: the first 12 characters of a sha256 over the plan and what
each folder holds now (not the time). The owner says yes with that code:

- at their own terminal, it asks "Type the code to go on", only when its
  input is a terminal and there is something to do. The typed text is the
  owner's words; their name is `--who`, or else their login name;
- in an agent session, on the owner's yes, the agent runs `ascender skills
  link approve --digest CODE --who NAME --quote "..."` (or `unlink
  approve`). The owner's words need not hold the code (issue #418). The
  yes has its own first words, so a rule in the agent tool can ask before
  it runs and not on the plan; the old `--write` form writes nothing and
  names the new one.

If anything changed since the code was shown, the code no longer fits and
nothing is written. With `--workspace W`, a `skills-linked` (or
`skills-unlinked`) event is also recorded there.

**--dir FOLDER** (4.5) is an agent's suggestion, not a fact. It is
refused when the folder does not exist, is not a folder, is not under the
home folder (after links are followed), does not end in `skills`, or sits
inside the clone, another Ascender clone, or a workspace (`--workspace`
and $ASCENDER_WORKSPACE, both when both are set).
A folder that holds no skill yet is planned with a plain warning.

**Attended only.** The preview, the write and unlink refuse when
ASCENDER_UNATTENDED is set, and stop on the old flag name, also when this
module is called directly (`preview`, `write`).

`unlink` shows the same kind of plan and takes the same yes. It removes
only the links that point straight into this clone.

**For `ascender bootstrap status`:** `check(repo, home, *, environ, workspace)`
is read-only and offline. It makes the same plan as `skills link` and
returns `{"done": bool, "counts": {...}, "todo": int, "notes": [...],
"folders": [...], "skills": [...], "where": {...}}`. `where` names, for
each kind but fine, its places ("~/.agents/skills/<name>"). `counts` has
one number for each kind in KINDS:
missing, broken, other_clone, wrong_skill, stale_copy, lock_listed,
left_alone, gone_skill, fine, plus folder_link (folders that are links with
something to do by hand), not_a_folder and in_clone (folders inside an
Ascender clone, skipped). `done` is True when nothing is left to do (a
link left alone is only a note). It does not refuse unattended, since
it only reads. `environ` gives $ASCENDER_WORKSPACE, and `workspace` the
workspace status was given, for the `--dir` checks of the remembered
folders.

Nothing here starts a program, reads the cluster or sends anything.
"""
from __future__ import annotations

import datetime as _dt
import getpass
import hashlib
import json
import os
import sys
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ascender import skill_folders

#: This code's own clone: the skills are linked from here.
REPO = Path(__file__).resolve().parents[1]

STALE = Path(".local") / "state" / "ascender" / "stale-skills"
CONFIG = Path(".config") / "ascender" / "skill-links.json"
CONFIG_SCHEMA = "skill-links/1"
LOCK = Path(".agents") / ".skill-lock.json"

LINKED = "skills-linked"
UNLINKED = "skills-unlinked"
CODE_LEN = 12

EMPTY_WARNING = "this folder holds no skills yet; is it really where your agent reads them?"

#: What a skill's place in a folder can hold.
KINDS = ("missing", "broken", "other_clone", "wrong_skill", "stale_copy", "lock_listed",
         "left_alone", "gone_skill", "fine")
#: The kinds Ascender changes on the owner's yes.
TODO = ("missing", "broken", "other_clone", "wrong_skill", "stale_copy", "gone_skill")
#: unlink: a link that points straight into this clone.
OURS = "ours"


class SkillLinkError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def _tilde(path: Path, home: Path) -> str:
    """`~/x` for a path under the home folder, else the path."""
    p = Path(path)
    try:
        rel = p.relative_to(home)
    except ValueError:
        return str(p)
    return "~" if str(rel) == "." else f"~/{rel.as_posix()}"


def _expand(text: str, home: Path) -> Path:
    t = str(text).strip()
    if t == "~":
        p = Path(home)
    elif t.startswith("~/"):
        p = Path(home) / t[2:]
    else:
        p = Path(t)
    return Path(os.path.abspath(p))


def is_ascender_clone(folder: Path) -> bool:
    """True when the folder holds a pyproject.toml whose project name is
    "ascender"."""
    import tomllib
    p = Path(folder) / "pyproject.toml"
    try:
        doc = tomllib.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return False
    proj = doc.get("project")
    return isinstance(proj, dict) and proj.get("name") == "ascender"


def skills_of(repo: Path) -> list[str]:
    """The skills: every folder in <repo>/skills/ that holds a SKILL.md."""
    d = Path(repo) / "skills"
    if not d.is_dir():
        return []
    return sorted(p.name for p in d.iterdir()
                  if not p.name.startswith(".") and p.is_dir() and (p / "SKILL.md").is_file())


def _direct(link: Path) -> Path:
    """Where a link points, as a full path (no link followed)."""
    raw = os.readlink(link)
    return Path(os.path.normpath(os.path.join(str(link.parent), raw)))


def _into(link: Path, repo_real: Path) -> bool:
    """True when the link points straight at a folder in this clone's
    skills/ (whether or not that folder is still there)."""
    try:
        t = _direct(link)
    except OSError:
        return False
    return Path(os.path.realpath(t.parent)) == repo_real / "skills"


def _link_on_way(folder: Path, home: Path) -> Optional[Path]:
    """The first link on the way from the folder up to the home folder (the
    folder itself included, the home folder not), or None."""
    p = Path(folder)
    home = Path(home)
    while p != home and p != p.parent:
        if p.is_symlink():
            return p
        p = p.parent
    return None


def _holds(folder: Path) -> Optional[list[list[str]]]:
    """What a folder holds now, for the short code: each entry's name, and
    "link" with where it points, "folder" or "file"."""
    if not folder.is_dir():
        return None
    out = []
    for p in sorted(folder.iterdir(), key=lambda x: x.name):
        if p.is_symlink():
            try:
                out.append([p.name, "link", os.readlink(p)])
            except OSError:
                out.append([p.name, "link", ""])
        elif p.is_dir():
            out.append([p.name, "folder"])
        else:
            out.append([p.name, "file"])
    return out


def _lock(home: Path) -> tuple[set[str], Optional[str]]:
    """The skill names the npx installer's lock file lists, and a note when
    it is there but can't be read (it then lists nothing)."""
    p = Path(home) / LOCK
    if not p.exists():
        return set(), None
    bad = (f"the npx lock file {_tilde(p, home)} can't be read, so it is taken to list "
           "no skill")
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return set(), bad

    def names(x: Any) -> Optional[set[str]]:
        if isinstance(x, dict):
            return {str(k) for k in x}
        if isinstance(x, list):
            return {str(o["name"]) for o in x if isinstance(o, dict) and o.get("name")}
        return None

    if isinstance(doc, dict):
        got = names(doc.get("skills"))
    elif isinstance(doc, list):
        got = names(doc)
    else:
        got = None
    return (got, None) if got is not None else (set(), bad)


def _approved(home: Path) -> tuple[list[str], Optional[str]]:
    """The --dir folders the owner approved, in "~/..." form."""
    p = Path(home) / CONFIG
    if not p.exists():
        return [], None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        doc = None
    folders = doc.get("folders") if isinstance(doc, dict) else None
    if not isinstance(folders, list) or not all(isinstance(f, str) for f in folders):
        return [], (f"{_tilde(p, home)} can't be read, so no folder you approved before is "
                    "planned")
    return list(folders), None


def _save_approved(home: Path, folders: Sequence[str]) -> None:
    from detectors.core import files as fileio
    p = Path(home) / CONFIG
    if _link_on_way(p, home):
        raise SkillLinkError(f"{_tilde(p, home)} is a link, or sits under one; it is not "
                             "written through")
    p.parent.mkdir(parents=True, exist_ok=True)
    fileio.atomic_write_json(p, {"schema": CONFIG_SCHEMA, "folders": list(folders)})


def _clone_around(folder: Path, stop: Path) -> Optional[Path]:
    """The Ascender clone the folder sits in (the folder itself or one
    above it, below `stop`), or None. Reads only."""
    p = Path(folder)
    stop = Path(stop)
    while p != stop and p != p.parent:
        if is_ascender_clone(p):
            return p
        p = p.parent
    return None


def _inside(real: Path, folder: Path) -> bool:
    return real == folder or folder in real.parents


def check_dir(text: str, repo: Path, home: Path, workspaces: Sequence[Path] = ()) -> Path:
    """An agent's --dir suggestion, checked (4.5). Returns the folder; raises
    SkillLinkError when it is refused. `workspaces`: every workspace known
    (--workspace and $ASCENDER_WORKSPACE)."""
    home = Path(home)
    p = _expand(text, home)
    shown = _tilde(p, home)
    if not p.exists():
        raise SkillLinkError(f"--dir {shown}: that folder does not exist")
    if not p.is_dir():
        raise SkillLinkError(f"--dir {shown}: that is not a folder")
    real = p.resolve()
    home_real = home.resolve()
    if real == home_real or home_real not in real.parents:
        raise SkillLinkError(f"--dir {shown}: that folder is not under your home folder")
    if real.name != "skills":
        raise SkillLinkError(f"--dir {shown}: its last part is not `skills`, as every "
                             "agent's skills folder in Ascender's table is")
    if _inside(real, Path(repo).resolve()):
        raise SkillLinkError(f"--dir {shown}: that folder is inside the Ascender clone")
    for w in workspaces:
        if _inside(real, Path(w).resolve()):
            raise SkillLinkError(f"--dir {shown}: that folder is inside the workspace "
                                 f"{_tilde(Path(w), home)}")
    clone = _clone_around(real, home_real)
    if clone is not None:
        raise SkillLinkError(f"--dir {shown}: that folder is inside another Ascender clone "
                             f"({_tilde(clone, home_real)}); its skills are that clone's own "
                             "files")
    if p == home or home in p.parents:
        return p
    return home / real.relative_to(home_real)


def _workspaces(workspace: Optional[Path], environ: Optional[Mapping[str, str]]
                ) -> list[Path]:
    """Every workspace known: --workspace and $ASCENDER_WORKSPACE (both, when
    both are set)."""
    out = [Path(workspace)] if workspace is not None else []
    env = os.environ if environ is None else environ
    w = env.get("ASCENDER_WORKSPACE")
    if w:
        e = Path(os.path.expanduser(w))
        if not any(os.path.realpath(e) == os.path.realpath(x) for x in out):
            out.append(e)
    return out


# --------------------------------------------------------------------------- #
# The plan
# --------------------------------------------------------------------------- #


def _folders(repo: Path, home: Path, dirs: Sequence[str], workspaces: Sequence[Path]
             ) -> tuple[list[dict[str, Any]], list[str]]:
    """Each folder to link into: its path, why, and whether it is a new
    --dir. A new --dir that fails its check raises; a remembered one is
    skipped with a note."""
    out: list[dict[str, Any]] = []
    notes: list[str] = []
    seen: set[str] = set()

    def add(path: Path, why: str, *, new: bool = False, from_dir: bool = False) -> None:
        key = os.path.normpath(str(path))
        if key in seen:
            if from_dir and why.startswith("new,"):
                notes.append(f"--dir {_tilde(path, home)}: that folder is planned already")
            return
        seen.add(key)
        out.append({"path": Path(key), "why": why, "new": new, "from_dir": from_dir})

    add(skill_folders.under_home(skill_folders.AGENTS_FOLDER, home),
        "always linked, since most agents read it")
    for row in skill_folders.ROWS:
        if row.reads_agents:
            continue
        in_use = skill_folders.under_home(row.in_use, home)
        if in_use.is_dir() or in_use.is_symlink():
            add(skill_folders.under_home(row.folder, home),
                f"{row.agent} is in use here, since {row.in_use} is there")
    approved, note = _approved(home)
    if note:
        notes.append(note)
    for text in approved:
        try:
            p = check_dir(text, repo, home, workspaces)
        except SkillLinkError as exc:
            notes.append(f"a folder you approved before is skipped now: {exc}")
            continue
        add(p, "you approved it with --dir before", from_dir=True)
    for text in dirs:
        p = check_dir(text, repo, home, workspaces)
        add(p, "new, from --dir", new=_tilde(p, home) not in approved,
            from_dir=True)
    return out, notes


def _entry(name: str, kind: str, path: Path, target: Path, rel: str,
           **extra: Any) -> dict[str, Any]:
    stale = f"~/{STALE.as_posix()}/<UTC time of the yes>/{rel}/{name}"
    now, do = {
        "missing": ("nothing", "make the link"),
        "fine": ("a link into this clone", ""),
        "other_clone": ("a link into another Ascender clone", "move the link to this clone"),
        "wrong_skill": ("a link into this clone, but to another skill",
                        "point the link at this skill"),
        "broken": ("a link that points nowhere", "fix the link"),
        "left_alone": ("a link to something that is not an Ascender clone", "leave it alone"),
        "stale_copy": ("a stale copy (a real folder, not a link)",
                       f"move it aside to {stale} (never deleted), then make the link"),
        "lock_listed": ("a stale copy the npx installer keeps (its lock file lists it)",
                        f"it is left as it is: first run `npx skills remove {name} -g`, "
                        "then `ascender skills link` again"),
        "gone_skill": ("a link into this clone, for a skill it no longer has",
                       "remove the link"),
        OURS: ("a link into this clone", "remove the link"),
    }[kind]
    e = {"name": name, "kind": kind, "path": str(path), "now": now, "do": do}
    if kind not in ("gone_skill", OURS):
        e["target"] = str(target)
    e.update(extra)
    return e


def _classify(name: str, path: Path, target: Path, lock: set[str]) -> tuple[str, Optional[str]]:
    if not os.path.lexists(path):
        return "missing", None
    if path.is_symlink():
        if not os.path.exists(path):
            return "broken", None
        real = Path(os.path.realpath(path))
        want = Path(os.path.realpath(target))
        if real == want:
            return "fine", None
        if real.parent.parent == want.parent.parent:
            return "wrong_skill", None
        if is_ascender_clone(real.parent.parent):
            return "other_clone", None
        return "left_alone", None
    if path.is_dir():
        return ("lock_listed" if name in lock else "stale_copy"), None
    return "left_alone", "a file, not a folder or a link"


def _in_clone(path: Path, repo_real: Path, home: Path) -> Optional[str]:
    """Which Ascender clone the folder sits in, in words, or None."""
    real = Path(os.path.realpath(path))
    if _inside(real, repo_real):
        return "this clone"
    clone = _clone_around(real, Path(os.path.realpath(home)))
    if clone is not None:
        return f"another Ascender clone ({_tilde(clone, Path(os.path.realpath(home)))})"
    return None


def _folder_plan(f: Mapping[str, Any], repo: Path, home: Path, names: Sequence[str],
                 lock: set[str], mode: str, stale_link: Optional[Path] = None
                 ) -> dict[str, Any]:
    path: Path = f["path"]
    repo_real = Path(os.path.realpath(repo))
    rel = _tilde(path, home)[2:] if _tilde(path, home).startswith("~/") else path.name
    link = _link_on_way(path, home)
    clone = _in_clone(path, repo_real, home)
    if clone is not None:
        state = "in_clone"
    elif link is not None:
        state = "link"
    elif os.path.lexists(path) and not path.is_dir():
        state = "not_a_folder"
    elif not path.exists():
        state = "make"
    else:
        state = "ok"
    out: dict[str, Any] = {"folder": _tilde(path, home), "path": str(path), "why": f["why"],
                           "new": bool(f["new"]), "state": state, "holds": _holds(path),
                           "entries": []}
    if link is not None:
        out["link"] = _tilde(link, home)
    if clone is not None:
        out["clone"] = clone
    if state in ("not_a_folder", "in_clone"):
        return out
    if f.get("from_dir") and path.is_dir() and not any(
            (p / "SKILL.md").is_file() for p in path.iterdir() if p.is_dir()):
        out["warning"] = EMPTY_WARNING
    entries: list[dict[str, Any]] = []
    if mode == "link":
        if state == "make":
            entries = [_entry(n, "missing", path / n, repo / "skills" / n, rel)
                       for n in names]
        else:
            for n in names:
                kind, why = _classify(n, path / n, repo / "skills" / n, lock)
                extra = {"note": why} if why else {}
                entries.append(_entry(n, kind, path / n, repo / "skills" / n, rel, **extra))
            if path.is_dir():
                for p in sorted(path.iterdir(), key=lambda x: x.name):
                    if p.name in names or not p.is_symlink() or not _into(p, repo_real):
                        continue
                    t = Path(os.path.realpath(_direct(p)))
                    if t.parent == repo_real / "skills" and t.name in names:
                        continue           # a link under another name to a skill still here
                    entries.append(_entry(p.name, "gone_skill", p, t, rel))
    elif path.is_dir():
        for p in sorted(path.iterdir(), key=lambda x: x.name):
            if p.is_symlink() and _into(p, repo_real):
                entries.append(_entry(p.name, OURS, p, _direct(p), rel))
    todo_kinds = TODO if mode == "link" else (OURS,)
    if state == "link":
        for e in entries:
            if e["kind"] in todo_kinds:
                e["by_hand"] = True
    elif stale_link is not None:
        for e in entries:
            if e["kind"] == "stale_copy":
                e["by_hand"] = True
                e["do"] = (f"Ascender does not move it, since {_tilde(stale_link, home)} is a "
                           "link: move it out of the way by hand, then run "
                           "`ascender skills link` again")
    out["entries"] = entries
    return out


def _sha(doc: Any) -> str:
    text = json.dumps(doc, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def plan(repo: Optional[Path] = None, home: Optional[Path] = None, *,
         dirs: Sequence[str] = (), workspace: Optional[Path] = None,
         environ: Optional[Mapping[str, str]] = None, mode: str = "link") -> dict[str, Any]:
    """The plan for `skills link` (mode "link") or `skills unlink` (mode
    "unlink"). Reads only; writes nothing and does not check the flag."""
    if mode not in ("link", "unlink"):
        raise SkillLinkError(f"mode must be link or unlink, not {mode!r}")
    repo = Path(repo) if repo is not None else REPO
    home = Path(home) if home is not None else Path.home()
    if not is_ascender_clone(repo):
        raise SkillLinkError(f"{repo} is not an Ascender clone (no pyproject.toml with name "
                             "\"ascender\")")
    if not Path(home).is_dir():
        raise SkillLinkError(f"the home folder {home} is not a folder")
    names = skills_of(repo)
    if mode == "link" and not names:
        raise SkillLinkError(f"{repo}/skills holds no skill (no folder with a SKILL.md)")
    ws = _workspaces(workspace, environ)
    folders, notes = _folders(repo, home, dirs if mode == "link" else (), ws)
    lock, lock_note = _lock(home) if mode == "link" else (set(), None)
    if lock_note:
        notes.append(lock_note)
    stale_link = _link_on_way(home / STALE, home) if mode == "link" else None
    plans = [_folder_plan(f, repo, home, names, lock, mode, stale_link) for f in folders]
    counts = {k: 0 for k in KINDS}
    counts.update(folder_link=0, not_a_folder=0, in_clone=0)
    todo_kinds = TODO if mode == "link" else (OURS,)
    todo = 0
    remember = []
    for fp in plans:
        if fp["state"] == "not_a_folder":
            counts["not_a_folder"] += 1
            notes.append(f"{fp['folder']} is there, but it is not a folder; it is skipped")
            continue
        if fp["state"] == "in_clone":
            counts["in_clone"] += 1
            notes.append(f"{fp['folder']} is inside {fp['clone']}, so Ascender writes nothing "
                         "there; it is skipped")
            continue
        if fp["state"] == "link":
            if any(e["kind"] in todo_kinds or e["kind"] == "lock_listed"
                   for e in fp["entries"]):
                counts["folder_link"] += 1
                notes.append(f"{fp['folder']} is reached through a link ({fp['link']}), so "
                             "Ascender does not write through it. Link the skills there by "
                             "hand")
            continue
        for e in fp["entries"]:
            if e["kind"] in counts:
                counts[e["kind"]] += 1
            if e["kind"] in todo_kinds and not e.get("by_hand"):
                todo += 1
        if fp["new"]:
            remember.append(fp["folder"])
            todo += 1
    left = [f"{fp['folder']}/{e['name']}" for fp in plans for e in fp["entries"]
            if e["kind"] == "left_alone"]
    if left:
        notes.append(f"{len(left)} place(s) hold a link to something that is not an Ascender "
                     f"clone. Ascender leaves them alone: {', '.join(left)}")
    if stale_link is not None and any(e.get("by_hand") for fp in plans
                                      if fp["state"] not in ("link", "in_clone")
                                      for e in fp["entries"]):
        notes.append(f"stale copies are moved aside under ~/{STALE.as_posix()}, but "
                     f"{_tilde(stale_link, home)} is a link, so Ascender does not move them "
                     "there. Move them by hand")
    if counts["lock_listed"]:
        kept = sorted({e["name"] for fp in plans for e in fp["entries"]
                       if e["kind"] == "lock_listed"})
        notes.append(f"the npx installer keeps a copy of {', '.join(kept)}; run "
                     "`npx skills remove <name> -g` for each first, then "
                     "`ascender skills link` again")
    if mode == "link":
        blocking = (sum(counts[k] for k in TODO) + counts["lock_listed"]
                    + counts["folder_link"] + counts["not_a_folder"] + counts["in_clone"])
    else:
        blocking = todo + counts["folder_link"]
    key = {"mode": mode, "repo": str(repo), "home": str(home), "skills": names,
           "remember": remember, "stale_link": str(stale_link) if stale_link else None,
           "folders": [{k: fp.get(k) for k in ("path", "state", "new", "link", "holds",
                                               "entries", "warning")} for fp in plans]}
    sha = _sha(key)
    return {"mode": mode, "repo": str(repo), "repo_shown": _tilde(repo, home),
            "skills": names, "folders": plans, "notes": notes, "counts": counts,
            "todo": todo, "remember": remember, "done": blocking == 0,
            "sha256": sha, "code": sha[:CODE_LEN] if todo else None}


def check(repo: Optional[Path] = None, home: Optional[Path] = None, *,
          environ: Optional[Mapping[str, str]] = None,
          workspace: Optional[Path] = None) -> dict[str, Any]:
    """For `ascender bootstrap status`: the same plan as `skills link`, as
    counts. Read-only and offline; never refuses (see the top)."""
    try:
        p = plan(repo, home, workspace=workspace, environ=environ)
    except SkillLinkError as exc:
        return {"done": False, "error": str(exc), "counts": {}, "todo": 0, "notes": [],
                "folders": [], "skills": [], "where": {}}
    where: dict[str, list[str]] = {}
    for fp in p["folders"]:
        for e in fp["entries"]:
            if e["kind"] != "fine":
                where.setdefault(e["kind"], []).append(f"{fp['folder']}/{e['name']}")
    return {"done": p["done"], "counts": p["counts"], "todo": p["todo"], "notes": p["notes"],
            "folders": [{"folder": fp["folder"], "why": fp["why"], "state": fp["state"]}
                        for fp in p["folders"]],
            "skills": p["skills"], "where": where}


# --------------------------------------------------------------------------- #
# The owner's yes
# --------------------------------------------------------------------------- #


def _attended(what: str, environ: Optional[Mapping[str, str]]) -> None:
    from ascender import unattended
    unattended.refuse_if_set(what, environ)


def preview(repo: Optional[Path] = None, home: Optional[Path] = None, *,
            dirs: Sequence[str] = (), workspace: Optional[Path] = None,
            environ: Optional[Mapping[str, str]] = None, mode: str = "link") -> dict[str, Any]:
    """The plan, shown to the owner. Refused unattended, as the write is."""
    _attended("linking the skills" if mode == "link" else "unlinking the skills", environ)
    return plan(repo, home, dirs=dirs, workspace=workspace, environ=environ, mode=mode)


def _stamp(at: Optional[str]) -> str:
    if at:
        return at.replace("-", "").replace(":", "")
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _link(target: Path, path: Path) -> None:
    os.symlink(str(target), str(path), target_is_directory=True)


def _replace_link(target: Path, path: Path) -> None:
    """Point a link somewhere else in one step (a new link, renamed over
    the old one). Only a link is ever replaced."""
    if not path.is_symlink():
        raise SkillLinkError(f"{path} is no longer a link; nothing more was written")
    tmp = path.with_name(f".{path.name}.ascender-new")
    if os.path.lexists(tmp):
        if not tmp.is_symlink():
            raise SkillLinkError(f"{tmp} is in the way; nothing more was written")
        os.unlink(tmp)
    _link(target, tmp)
    os.replace(tmp, path)


def _todo_paths(p: Mapping[str, Any]) -> list[str]:
    """The paths of the links a plan would still make or fix (frozen in the
    fast path's bundle, so a part-written run resumes with the same code)."""
    return [str(e.get("path")) for fp in p.get("folders") or []
            for e in fp.get("entries") or []
            if e.get("kind") in TODO and not e.get("by_hand")]


def write(repo: Optional[Path] = None, home: Optional[Path] = None, *,
          digest: Optional[str] = None, who: str = "", quote: str = "",
          dirs: Sequence[str] = (), workspace: Optional[Path] = None,
          event_workspace: Optional[Path] = None, environ: Optional[Mapping[str, str]] = None,
          at: Optional[str] = None, mode: str = "link",
          bundle: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """The owner's yes: do the plan. Refused unattended and for anyone but a
    person; writes nothing when the code does not fit the plan as it is now.
    `event_workspace`: where to record the event (only with --workspace).
    The fast path passes `bundle` (its own yes covers the write, and this
    part's sha256 is checked against it)."""
    from ascender import ledger
    from ascender.bootstrap import guard
    what = "linking the skills" if mode == "link" else "unlinking the skills"
    try:
        who = guard._yes(what, who, environ)
    except guard.GuardError as exc:
        raise SkillLinkError(str(exc)) from None
    repo = Path(repo) if repo is not None else REPO
    home = Path(home) if home is not None else Path.home()
    p = plan(repo, home, dirs=dirs, workspace=workspace, environ=environ, mode=mode)
    if not p["todo"]:
        return {"state": "already", **p}
    has_code = None
    if bundle is not None:
        from ascender.bootstrap import fastscope
        try:
            part = fastscope.part_of(bundle, "skills")
            if str(p["sha256"]) != part.get("sha256") and not set(
                    _todo_paths(p)) <= set(part.get("todo") or ()):
                # Some links may already be made by a run that stopped part
                # way: progress, not a change, when what is left is a subset
                # of what the owner approved.
                fastscope.check_part(bundle, "skills", str(p["sha256"]))
            code = str(p["sha256"])[:guard.CODE_LEN]
        except fastscope.FastError as exc:
            raise SkillLinkError(str(exc)) from None
    else:
        again = f"Show the owner the plan as it is now (`ascender skills {mode}`)"
        try:
            code, has_code = guard._code_ok(p["sha256"], digest, quote, again)
        except guard.GuardError as exc:
            raise SkillLinkError(str(exc)) from None
    stamp = _stamp(at)
    made, moved, removed, fixed = [], [], [], []
    for fp in p["folders"]:
        if fp["state"] in ("link", "not_a_folder", "in_clone"):
            continue
        path = Path(fp["path"])
        if fp["state"] == "make" and fp["entries"]:
            path.mkdir(parents=True, exist_ok=True)
        for e in fp["entries"]:
            kind, at_path = e["kind"], Path(e["path"])
            shown = _tilde(at_path, home)
            if e.get("by_hand"):
                continue
            if kind == "missing":
                _link(Path(e["target"]), at_path)
                made.append(shown)
            elif kind in ("broken", "other_clone", "wrong_skill"):
                _replace_link(Path(e["target"]), at_path)
                fixed.append(shown)
            elif kind == "stale_copy":
                rel = fp["folder"][2:] if fp["folder"].startswith("~/") else path.name
                dest = home / STALE / stamp / rel / e["name"]
                if os.path.lexists(dest):
                    raise SkillLinkError(f"{_tilde(dest, home)} is there already; nothing "
                                         "more was written")
                if at_path.is_symlink() or not at_path.is_dir():
                    raise SkillLinkError(f"{shown} changed; nothing more was written")
                if _link_on_way(dest.parent, home) is not None:
                    raise SkillLinkError(f"the way to {_tilde(dest.parent, home)} goes through "
                                         "a link; nothing more was written")
                dest.parent.mkdir(parents=True, exist_ok=True)
                os.rename(at_path, dest)
                moved.append({"from": shown, "to": _tilde(dest, home)})
                _link(Path(e["target"]), at_path)
                made.append(shown)
            elif kind in ("gone_skill", OURS):
                if at_path.is_symlink() and _into(at_path, Path(os.path.realpath(repo))):
                    os.unlink(at_path)
                    removed.append(shown)
    remembered = []
    if mode == "link" and p["remember"]:
        old, _ = _approved(home)
        new = old + [f for f in p["remember"] if f not in old]
        _save_approved(home, new)
        remembered = list(p["remember"])
    after = plan(repo, home, dirs=dirs, workspace=workspace, environ=environ, mode=mode)
    if after["todo"]:
        raise SkillLinkError(f"the links were written, but {after['todo']} thing(s) are still "
                             f"left to do; run `ascender skills {mode}` to see them")
    event = None
    if event_workspace is not None:
        ws = Path(event_workspace)
        detail = {"short_code": code, "quote": str(quote),
                  "clone": p["repo_shown"], "made": made, "fixed": fixed,
                  "moved_aside": moved, "removed": removed,
                  "remembered": remembered,
                  "folders": [fp["folder"] for fp in p["folders"]]}
        if bundle is not None:
            detail["source"] = f"fast path {str(bundle.get('code'))[:guard.CODE_LEN]}"
        else:
            detail["reply_has_code"] = has_code
        ev = ledger.make(LINKED if mode == "link" else UNLINKED, who=who, source="chat",
                         cluster_id=guard._cluster_id(ws), pool_id=ledger.CLUSTER,
                         at=at or ledger.now_text(), detail=detail)
        ledger.append(ledger.workspace_events(ws), [ev])
        event = ev["event_id"]
    return {"state": "written", "made": made, "fixed": fixed, "moved_aside": moved,
            "removed": removed, "remembered": remembered, "event": event, "code_used": code,
            **{k: v for k, v in p.items() if k != "code"}}


# --------------------------------------------------------------------------- #
# Plain words
# --------------------------------------------------------------------------- #


def _names(es: Sequence[Mapping[str, Any]]) -> str:
    return ", ".join(e["name"] for e in es)


def lines(p: Mapping[str, Any]) -> list[str]:
    """The plan in short sentences, for a person."""
    mode = p["mode"]
    out = [f"Ascender skills {mode}: the clone at {p['repo_shown']}, "
           f"{len(p['skills'])} skill(s).", ""]
    for fp in p["folders"]:
        out.append(f"{fp['folder']}: {fp['why']}.")
        if fp["state"] == "not_a_folder":
            out.append("  It is not a folder. Skipped.")
            continue
        if fp["state"] == "in_clone":
            out.append(f"  It is inside {fp['clone']}. Ascender writes nothing there. Skipped.")
            continue
        if fp["state"] == "make" and fp["entries"]:
            out.append("  It is not there yet. It will be made.")
        if fp.get("warning"):
            out.append(f"  Warning: {fp['warning']}")
        if fp["state"] == "link":
            out.append(f"  It is reached through a link ({fp['link']}). Ascender does not "
                       "write through it; any change below is yours to make by hand.")
        es = fp["entries"]
        fine = [e for e in es if e["kind"] == "fine"]
        missing = [e for e in es if e["kind"] == "missing"]
        if fine:
            out.append(f"  Already fine: {len(fine)} link(s).")
        if missing:
            out.append(f"  Make the link{'s' if len(missing) > 1 else ''}: {_names(missing)}.")
        for e in es:
            if e["kind"] in ("fine", "missing"):
                continue
            words = f"  {e['name']}: {e['now']}"
            if e.get("note"):
                words += f" ({e['note']})"
            do = e["do"]
            out.append(words + (f". {do[0].upper()}{do[1:]}." if do else "."))
        if not es:
            out.append("  Nothing here.")
        if fp["new"]:
            out.append("  On your yes, this folder is remembered for later runs.")
    if p["notes"]:
        out.append("")
        out += [f"Note: {n}." for n in p["notes"]]
    out.append("")
    if not p["todo"]:
        out.append("Nothing to do." + (" Every skill is linked." if mode == "link" and
                                       p["done"] else ""))
    else:
        out.append(f"{p['todo']} change(s) to make. Short code: {p['code']}")
    return out


def _yes_lines(p: Mapping[str, Any], dirs: Sequence[str], ws: Optional[Path]) -> list[str]:
    import shlex
    extra = "".join(f" --dir {shlex.quote(d)}" for d in dirs)
    if ws is not None:
        extra += f" --workspace {shlex.quote(str(ws))}"
    return ["In an agent session, show the owner this plan. On their yes (their reply need "
            "not hold the code), run:",
            f"  ascender skills {p['mode']} approve{extra} --digest {p['code']} "
            "--who <owner-name> --quote \"<the owner's reply, word for word>\""]


def _done_lines(res: Mapping[str, Any]) -> list[str]:
    if res["state"] == "already":
        return ["Nothing to do; nothing was written."]
    out = []
    if res["made"]:
        out.append(f"Linked {len(res['made'])}.")
    if res["fixed"]:
        out.append(f"Fixed or moved {len(res['fixed'])} link(s).")
    for m in res["moved_aside"]:
        out.append(f"Moved the stale copy {m['from']} aside to {m['to']}.")
    if res["removed"]:
        out.append(f"Removed {len(res['removed'])} link(s): {', '.join(res['removed'])}.")
    if res["remembered"]:
        out.append(f"Remembered: {', '.join(res['remembered'])}.")
    if res.get("event"):
        out.append(f"Recorded event {res['event']}.")
    if res["mode"] == "link":
        out.append("In Claude Code, type /<skill-name>; if one does not show, /reload-skills. "
                   "In Codex, type $<skill-name>; restart it if one does not show.")
    return out


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def run(args: Any) -> int:
    return run_with(args)


def run_with(args: Any, *, repo: Optional[Path] = None, home: Optional[Path] = None,
             environ: Optional[Mapping[str, str]] = None, stdin: Any = None) -> int:
    """The command, with the clone, the home folder, the environment and the
    input passed in (tests pass made-up ones)."""
    from ascender import ledger, unattended
    env = os.environ if environ is None else environ
    stdin = sys.stdin if stdin is None else stdin
    repo = Path(repo) if repo is not None else REPO
    home = Path(home) if home is not None else Path.home()
    mode = args.skills_command
    dirs = list(getattr(args, "dir", None) or [])
    event_ws = None
    if args.workspace:
        event_ws = Path(os.path.expanduser(args.workspace))
        if not event_ws.is_dir():
            print(f"STOPPED: workspace {event_ws} is not a folder")
            return 2
    from ascender import owner_words
    approve = owner_words.is_yes(args)
    if args.write and not approve:
        print(owner_words.old_form(f"ascender skills {mode}"))
        return 2
    if approve:
        if any(x is None for x in (args.digest, args.who, args.quote)):
            print("STOPPED: the owner's yes needs --digest (the short code), --who (their "
                  "name) and --quote (their words; they need not hold the code)")
            return 2
    elif args.digest is not None or args.quote is not None:
        print(f"STOPPED: --digest and --quote go with `ascender skills {mode} approve` (the "
              "owner's yes)")
        return 2
    try:
        if approve:
            res = write(repo, home, digest=args.digest, who=args.who, quote=args.quote,
                        dirs=dirs, workspace=event_ws, event_workspace=event_ws,
                        environ=env, mode=mode)
            if args.json:
                print(json.dumps(res, indent=2, default=str))
            else:
                for line in _done_lines(res):
                    print(line)
                if res["state"] == "written":
                    print(owner_words.WARNING)
            return 0
        p = preview(repo, home, dirs=dirs, workspace=event_ws, environ=env, mode=mode)
        if args.json:
            print(json.dumps(p, indent=2, default=str))
            return 0
        for line in lines(p):
            print(line)
        if not p["todo"]:
            return 0
        tty = getattr(stdin, "isatty", None)
        if not (callable(tty) and tty()):
            print()
            for line in _yes_lines(p, dirs, event_ws):
                print(line)
            return 0
        print()
        print("Type the code to go on (or just press Enter to stop): ", end="", flush=True)
        typed = (stdin.readline() or "").strip()
        if not typed:
            print("Nothing was written.")
            return 0
        who = args.who or getpass.getuser()
        res = write(repo, home, digest=typed, who=who, quote=typed, dirs=dirs,
                    workspace=event_ws, event_workspace=event_ws, environ=env, mode=mode)
        for line in _done_lines(res):
            print(line)
        return 0
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (SkillLinkError, ledger.EventError, OSError) as exc:
        print(f"STOPPED: {exc}")
        return 1


def add_parser(top: Any) -> None:
    from ascender import owner_words
    p = top.add_parser("skills", help="link Ascender's skills from this clone into the "
                                      "folders your agents read skills from (attended only)")
    sub = p.add_subparsers(dest="skills_command", required=True)
    for name, words in (("link", "link every skill into each skills folder your agents "
                                 "read, on your yes with the short code"),
                        ("unlink", "remove the links that point into this clone, on your "
                                   "yes with the short code")):
        c = sub.add_parser(name, help=words)
        owner_words.add_approve(c)
        if name == "link":
            c.add_argument("--dir", action="append", metavar="FOLDER", default=None,
                           help="another agent's skills folder, checked first; remembered "
                                "on your yes (repeat for more)")
        c.add_argument("--workspace", default=None,
                       help="the workspace folder: record the event there")
        c.add_argument("--json", action="store_true", help="the plan as JSON, for an agent")
        c.add_argument("--write", action="store_true",
                       help=f"the old form of the yes: it writes nothing and names `ascender "
                            f"skills {name} approve`")
        c.add_argument("--digest", default=None, help="the short code (12 characters)")
        c.add_argument("--who", default=None, help="the owner's name")
        c.add_argument("--quote", default=None,
                       help="the owner's reply, word for word (it need not hold the short code)")
        c.set_defaults(func=run)

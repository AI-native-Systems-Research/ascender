"""Where a study's repo, checkout and runs dir are: `study.json`, else git.

A study made with `new_study.py --location DIR --target CHECKOUT` lives
outside the code checkout and carries a `study.json`:

    {"schema": "investigation.study/v1",
     "name": "<slug>",
     "target": {"repo_name": "<repo>", "path": "<checkout toplevel>",
                "remote_url": "<url or none>", "commit": "<HEAD at creation>"},
     "runs_dir": "<absolute runs dir>",
     "created": "<YYYY-MM-DD>"}

Every script asks this module, never git, about such a study. The runtime
DB is always `<runs_dir>/.runtime/runtime.sqlite3`, so a copy of the study
folder points at the same DB (decision A18; each approval is still tied to
one exact preparation and used once).

A study without `study.json` (the old `investigations/<slug>/` layout) is
resolved as before: the repo is the study's git toplevel, the runs dir
`<workspace>/runs/<repo>/<slug>/`. Such a study made before the merge kept
its runs where groundwork put them then (the machine config's runs_dir, else
~/.cache/investigation); when the workspace has no runs dir for it and one
of those does, that one is used, so an old study still finds its DB.

The runs dir of a `study.json` study holds an owner file, `.study-owner.json`,
naming the one study folder that created it. new_study.py refuses a name
whose runs dir is already used, so a name can't be reused across checkouts.

Stdlib only (doctor.py and validate_answer.py import it).
"""
from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path

from ascender.investigation import _config

STUDY_FILE = "study.json"
SCHEMA = "investigation.study/v1"
OWNER_FILE = ".study-owner.json"
OWNER_SCHEMA = "investigation.study-owner/v1"
DB_NAME = "runtime.sqlite3"      # the same name runtime.store.DB_NAME uses
REQUIRED = ("schema", "name", "target", "runs_dir")
TARGET_REQUIRED = ("repo_name", "path")


class StudyFileError(Exception):
    """study.json exists but can't be read or has the wrong shape."""


@dataclass
class StudyInfo:
    study: Path
    name: str
    repo_name: str | None
    target: Path | None          # the checkout toplevel (it may be gone)
    runs_dir: Path | None
    from_file: bool              # True: read from study.json

    @property
    def db_path(self) -> Path | None:
        return self.runs_dir / ".runtime" / DB_NAME if self.runs_dir else None

    @property
    def target_exists(self) -> bool:
        return self.target is not None and self.target.is_dir()


def study_file(study: str | os.PathLike) -> Path:
    return Path(study) / STUDY_FILE


def load(study: str | os.PathLike) -> dict | None:
    """The parsed study.json, or None when the study has none."""
    p = study_file(study)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise StudyFileError(f"{p}: {e}") from e
    problems = check(data)
    if problems:
        raise StudyFileError(f"{p}: " + "; ".join(problems))
    return data


def check(data) -> list[str]:
    """Shape problems in a study.json mapping ([] = fine). Extra keys are allowed
    (later versions add some); the required ones must be right."""
    if not isinstance(data, dict):
        return ["top level must be an object"]
    out = [f"missing {k}" for k in REQUIRED if k not in data]
    if out:
        return out
    if data["schema"] != SCHEMA:
        out.append(f"schema is {data['schema']!r}, expected {SCHEMA!r}")
    if not isinstance(data["name"], str) or not data["name"]:
        out.append("name must be a non-empty string")
    t = data["target"]
    if not isinstance(t, dict):
        out.append("target must be an object")
    else:
        for k in TARGET_REQUIRED:
            if not isinstance(t.get(k), str) or not t.get(k):
                out.append(f"target.{k} must be a non-empty string")
        if isinstance(t.get("path"), str) and not os.path.isabs(t["path"]):
            out.append("target.path must be absolute")
    if not isinstance(data["runs_dir"], str) or not os.path.isabs(data["runs_dir"]):
        out.append("runs_dir must be an absolute path")
    return out


def resolve(study: str | os.PathLike) -> StudyInfo:
    """Where this study's repo, checkout and runs dir are. Raises StudyFileError
    for a broken study.json (never falls back to git then: a wrong guess would
    point at the wrong repo or DB)."""
    study = Path(study).expanduser()
    data = load(study)
    if data is not None:
        t = data["target"]
        return StudyInfo(study=study, name=data["name"], repo_name=t["repo_name"],
                         target=Path(t["path"]), runs_dir=Path(data["runs_dir"]),
                         from_file=True)
    name = study.resolve().name
    top = _config.repo_toplevel(study) if study.is_dir() else None
    if top is None:
        return StudyInfo(study=study, name=name, repo_name=None, target=None,
                         runs_dir=None, from_file=False)
    repo = _config.repo_name(top)
    return StudyInfo(study=study, name=name, repo_name=repo, target=top,
                     runs_dir=legacy_layout_runs_dir(repo, name), from_file=False)


def legacy_layout_runs_dir(repo: str, name: str) -> Path | None:
    """The runs dir of a study with no study.json: the workspace's, unless
    only a pre-merge location holds it (decision 5: old studies stay as they
    are). None when the workspace cannot be told and no old one exists."""
    try:
        new = _config.runs_dir(repo, name)
    except _config.ConfigError:
        new = None
    if new is not None and new.is_dir():
        return new
    for root in _config.legacy_runs_roots():
        old = root / repo / name
        if old.is_dir():
            return old
    return new


# --- the runs dir's owner file ------------------------------------------------

def owner_file(runs_dir: str | os.PathLike) -> Path:
    return Path(runs_dir) / OWNER_FILE


def read_owner(runs_dir: str | os.PathLike) -> dict | None:
    p = owner_file(runs_dir)
    if not p.is_file():
        return None
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {"study": None, "unreadable": str(p)}
    return data if isinstance(data, dict) else {"study": None, "unreadable": str(p)}


def write_json_atomic(path: Path, data: dict) -> None:
    """Write, then rename: a crash never leaves half a file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(tmp, path)

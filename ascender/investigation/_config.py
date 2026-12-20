"""Shared config loader for the investigation skill's scripts.

Two layers (see SKILL.md / references):

  machine  ~/.config/investigation/config.yaml        never committed
           keys: blis_apparatus_root, runs_dir (read only to find an old
                 study's runs; new output always goes to <workspace>/runs),
                 engines: {spotlights-engine, signal-pipeline, sim2real}  (checkout paths)
                 repos:   {<repo-name>: <path>}         (for --check-citations)
                 models:  {spotlights_claude, spotlights_codex}
                          (defaults the agent puts in runtime requests)
  repo     <toplevel>/investigations/config.yaml      committed (tracking: fork)
           or ~/.config/investigation/repos/<repo>.yaml (tracking: untracked)
           keys: tracking (fork|untracked), upstream_remote, clusters, promql_extra,
                 blis_applicable, target_metrics

The config home is $INVESTIGATION_CONFIG_HOME, else $XDG_CONFIG_HOME/investigation,
else ~/.config/investigation. PyYAML is imported lazily, only when a YAML file is
actually parsed, so stdlib-only callers (doctor.py, validate_answer.py) can import
this module and report a missing PyYAML instead of crashing on it.
"""
from __future__ import annotations

import contextvars
import os
import subprocess
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Mapping

DEFAULT_RUNS = "~/.cache/investigation"   # before the merge; read-only now


class ConfigError(Exception):
    """A config file exists but can't be read or parsed, or PyYAML is missing."""


def load_yaml(path: Path) -> Any:
    """Parse a YAML file. Raises ConfigError on a missing PyYAML or bad YAML."""
    try:
        import yaml
    except ImportError as e:
        raise ConfigError("PyYAML is not installed (pip install pyyaml)") from e
    try:
        with open(path, encoding="utf-8") as f:
            return yaml.safe_load(f)
    except (OSError, yaml.YAMLError) as e:
        raise ConfigError(f"{path}: {e}") from e


def config_home(environ: Mapping[str, str] | None = None) -> Path:
    """The config folder. `environ`: the environment to read it from (the
    process's own when None); its HOME stands for the home folder."""
    env = os.environ if environ is None else environ
    if env.get("INVESTIGATION_CONFIG_HOME"):
        return Path(env["INVESTIGATION_CONFIG_HOME"]).expanduser()
    if env.get("XDG_CONFIG_HOME"):
        return Path(env["XDG_CONFIG_HOME"]).expanduser() / "investigation"
    home = Path(env["HOME"]) if environ is not None and env.get("HOME") else Path.home()
    return home / ".config" / "investigation"


def machine_config_path(environ: Mapping[str, str] | None = None) -> Path:
    return config_home(environ) / "config.yaml"


def _load_mapping(path: Path) -> dict:
    if not path.is_file():
        return {}
    data = load_yaml(path)
    if data is None:
        return {}
    if not isinstance(data, dict):
        raise ConfigError(f"{path}: top level must be a mapping")
    return data


def load_machine_config(environ: Mapping[str, str] | None = None) -> dict:
    return _load_mapping(machine_config_path(environ))


# --- git / repo -------------------------------------------------------------

def git(*args: str, cwd: str | os.PathLike | None = None) -> str | None:
    """Run git; return stripped stdout, or None on failure / git missing."""
    try:
        r = subprocess.run(["git", *args], cwd=cwd, capture_output=True,
                           text=True, timeout=30)
    except (OSError, subprocess.TimeoutExpired):
        return None
    return r.stdout.strip() if r.returncode == 0 else None


def repo_toplevel(cwd: str | os.PathLike | None = None) -> Path | None:
    out = git("rev-parse", "--show-toplevel", cwd=cwd)
    return Path(out) if out else None


def repo_name(toplevel: Path) -> str:
    """Basename of the origin remote URL (minus .git), else the folder name."""
    url = git("remote", "get-url", "origin", cwd=toplevel)
    if url:
        base = url.rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
        if base.endswith(".git"):
            base = base[:-4]
        if base:
            return base
    return toplevel.name


def repo_config_paths(toplevel: Path, name: str | None = None) -> list[Path]:
    """Candidate per-repo config files, in precedence order. `name` (a study.json's
    target.repo_name) skips asking git, so it works after the checkout is gone."""
    return [toplevel / "investigations" / "config.yaml",
            config_home() / "repos" / f"{name or repo_name(toplevel)}.yaml"]


def load_repo_config(toplevel: Path, name: str | None = None) -> dict:
    """The first per-repo config that exists (committed file wins)."""
    for p in repo_config_paths(toplevel, name):
        if p.is_file():
            return _load_mapping(p)
    return {}


# --- runs dir ---------------------------------------------------------------

#: The workspace a caller in this process gave for the call it is making
#: (ascender/study_tools.py: the case's workspace), before the environment.
_WORKSPACE: contextvars.ContextVar = contextvars.ContextVar("ascender_workspace",
                                                            default=None)


@contextmanager
def workspace(ws):
    """Within this block (this thread or task only), runs_root() is
    <ws>/runs. A tool started as a program gets ASCENDER_WORKSPACE instead."""
    token = _WORKSPACE.set(Path(ws) if ws is not None else None)
    try:
        yield
    finally:
        _WORKSPACE.reset(token)


def runs_root() -> Path:
    """<the Ascender workspace>/runs: the one place run output goes.

    The workspace is $ASCENDER_WORKSPACE, else the current folder when it
    holds a cluster.yaml (detectors.core.facts.find_workspace).
    When it cannot be told: ConfigError, never a guess. groundwork's old
    runs variable and the machine config's runs_dir no longer choose
    where new output goes (see legacy_runs_roots for reading old studies)."""
    given = _WORKSPACE.get()
    if given is not None:
        return given / "runs"
    from detectors.core import facts
    try:
        ws = facts.find_workspace()
    except facts.FactsError as e:
        raise ConfigError(f"run output goes in the Ascender workspace's runs/ folder: {e}") from e
    return ws / "runs"


def legacy_runs_roots(machine: dict | None = None) -> list[Path]:
    """Where groundwork put run output before the merge, for READING an old
    study that has no study.json (its runs dir was never recorded): the
    machine config's runs_dir when set, then ~/.cache/investigation. Never
    used for new output. A study whose runs went to a folder groundwork's
    old runs variable named has to be given --db."""
    if machine is None:
        try:
            machine = load_machine_config()
        except ConfigError:
            machine = {}
    out = []
    if machine.get("runs_dir"):
        out.append(Path(str(machine["runs_dir"])).expanduser())
    out.append(Path(DEFAULT_RUNS).expanduser())
    return out


def runs_dir(repo: str, slug: str) -> Path:
    """<workspace>/runs/<repo>/<slug>/ — outside the code checkout, never committed."""
    return runs_root() / repo / slug

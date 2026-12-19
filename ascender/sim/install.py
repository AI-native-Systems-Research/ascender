"""`ascender sim install`: build the pinned BLIS binary on this machine.

    ascender sim install [--root DIR] [--from-clone PATH] [--go PATH] [--redo]
                         [--timeout S] [--json]

lock.json (`upstreams.blis`) pins one BLIS release: the repo, the tag
(`ref`), its commit, how to build it (`binary.build`: `env` and `args`,
plus the same command written out for people), the sha256 of the build per
platform (`binaries`), and what `blis version --json` prints. This command
does that build:

  1. Where: the lock's `binary.file` under blis_apparatus_root (machine
     config), or --root DIR. Ascender never picks a folder by itself.
  2. Source: the pinned commit, from the clone --from-clone names (fetched
     from its `origin` when it lacks the commit), else from Ascender's own
     bare clone under the root (src/<repo>.git, cloned from the lock's repo
     URL the first time). Only ascender/checkouts.py runs git. The tag must
     still point to the lock's commit on the code host (asked with
     ls-remote; the clone's own tag only when the host can't be reached): a
     moved tag is refused.
  3. Build: Go must build for this computer's platform (`go env GOOS
     GOARCH` with the build's env; a GOOS or GOARCH set in the shell that
     says otherwise is refused). The files of that commit go into a new
     empty temp folder (git archive), and the lock's build runs there: `go` with the lock's args,
     the lock's env on top of this one, an argv list (no shell), a timeout,
     stopped through its own handle only. Go downloads the toolchain the
     source's go.mod names, and the Go modules, the first time.
  4. Check: `blis version --json` must print the lock's version. Then the
     sha256: when the lock has one for this platform, the build must match
     it, or nothing is installed. When it has none, the binary is installed
     with an install record next to it (platform, sha256, commit, version,
     who built it and when), and the line to add to the lock is printed, for
     the owner to put in a pull request. The pin check
     (ascender/investigation/upstreams.py) accepts that record while its
     platform, commit and version are the lock's.
  5. The binary moves into place in one step (a rename on the same disk),
     and `ascender sim facts` runs for it when the root is the machine
     config's.

When the binary is already there and passes the pin check, nothing is done,
unless --redo. The temp folder is removed every time.

It reaches the network and builds code, so it runs only attended: an
unattended session is refused (ascender/unattended.py). The tick and
`ascender move-on` never run it; doctor and the BLIS messages point to it.

Exit 0: installed, or already fine (also when the facts step waits for the
root to be saved). 1: refused for a reason the owner can
fix (unattended, no root, no Go, a moved tag, a wrong version or sha256).
2: it could not run (git, the build or the binary failed).
"""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional

from ascender import checkouts as G
from ascender.investigation import upstreams as U
from ascender.sim import facts as F
from detectors.core import files

INSTALLED, REFUSED, COULD_NOT_RUN = 0, 1, 2
BUILD_TIMEOUT = 3600            # seconds; a first build also downloads Go and modules
GO_ENV_TIMEOUT = 300            # seconds for `go env GOOS GOARCH`
GRACE = 10                      # seconds between terminate and kill
OUTPUT = "<output>"             # the lock's args name the temp output file thus
SRC_DIR = "src"                 # Ascender's own bare clone: <root>/src/<repo>.git
_ENV_NAME = re.compile(r"^[A-Z_][A-Z0-9_]*$")


class InstallError(Exception):
    code = COULD_NOT_RUN


class Refused(InstallError):
    """A reason the owner can fix (exit 1)."""
    code = REFUSED


class CantRun(InstallError):
    """Git, the build or the binary failed (exit 2)."""
    code = COULD_NOT_RUN


def no_root_message() -> str:
    from ascender.investigation import _config
    return ("no blis_apparatus_root in the machine config, so Ascender does not know where "
            f"the BLIS binary goes. Add a line `blis_apparatus_root: <folder>` to "
            f"{_config.machine_config_path()}, or give --root <folder>")


def clone_dir(root: Path, ent: dict) -> Path:
    name = str(ent.get("repo") or "blis").rstrip("/").rsplit("/", 1)[-1].rsplit(":", 1)[-1]
    name = name if name.endswith(".git") else f"{name}.git"
    return Path(root) / SRC_DIR / name


def build_argv(ent: dict, go: str, output: Path) -> tuple[list[str], dict[str, str]]:
    """The lock's build as an argv list and the env it adds. Refuses a build
    the lock does not spell out as `env` and `args`."""
    b = (ent.get("binary") or {}).get("build") or {}
    args, env = b.get("args"), b.get("env") or {}
    if not (isinstance(args, list) and args and all(isinstance(a, str) for a in args)
            and args[0] == "build" and args.count(OUTPUT) == 1):
        raise CantRun("lock.json's blis.binary.build.args is not a `go build` argv naming "
                      f"{OUTPUT} once; Ascender builds only what the lock spells out")
    if not (isinstance(env, dict) and all(isinstance(k, str) and _ENV_NAME.match(k)
                                          and isinstance(v, str) for k, v in env.items())):
        raise CantRun("lock.json's blis.binary.build.env is not a map of names to text")
    return [go, *(str(output) if a == OUTPUT else a for a in args)], dict(env)


def find_go(go: Optional[str]) -> str:
    path = go if go else shutil.which("go")
    if not path or not Path(path).is_file() or not os.access(path, os.X_OK):
        where = f"{go} is not a program" if go else "`go` is not on PATH"
        raise Refused(f"Go is needed to build BLIS, and {where}. Install Go (go.dev/dl), "
                      "or give --go PATH. When it builds, Go downloads the toolchain "
                      "version BLIS's go.mod names and BLIS's Go modules from the internet")
    return str(Path(path).resolve())


def go_platform(go: str, env: dict[str, str], cwd: Path) -> str:
    """The platform the build would be for, as `go env GOOS GOARCH` says
    with the build's env (GOOS or GOARCH set in this shell count too)."""
    try:
        r = subprocess.run([go, "env", "GOOS", "GOARCH"], cwd=str(cwd),
                           env={**os.environ, **env}, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=GO_ENV_TIMEOUT)
    except subprocess.TimeoutExpired:
        # subprocess.run stopped go itself, through its own handle.
        raise CantRun(f"`go env GOOS GOARCH` took longer than {GO_ENV_TIMEOUT} s") from None
    except OSError as e:
        raise CantRun(f"`go env GOOS GOARCH` did not run: {e}") from None
    lines = r.stdout.split()
    if r.returncode != 0 or len(lines) != 2:
        err = (r.stderr or "").strip().splitlines()
        raise CantRun("`go env GOOS GOARCH` failed: "
                      f"{err[-1] if err else 'it did not print two words'}")
    return f"{lines[0]}/{lines[1]}"


def get_source(root: Path, ent: dict, from_clone: Optional[Path], notes: list[str]) -> str:
    """The clone that holds the pinned commit (fetched or cloned if needed)."""
    commit = str(ent.get("commit") or "")
    if not G.FULL_SHA.match(commit):
        raise CantRun("lock.json's blis.commit is not a full sha")
    if from_clone is not None:
        clone = str(Path(from_clone).expanduser().resolve())
        if not G.is_clone(clone):
            raise Refused(f"--from-clone {clone} is not a git clone")
    else:
        dest = clone_dir(root, ent)
        clone = str(dest)
        if dest.exists():
            if not G.is_clone(clone):
                raise CantRun(f"{dest} is there but is not a git clone; remove it, or give "
                              "--from-clone")
        else:
            made = G.make_clone(str(ent.get("repo")), dest)
            if not made["ok"]:
                raise CantRun(f"could not clone {ent.get('repo')}: {made['why']}")
            notes.append(f"cloned {ent.get('repo')} into {dest}")
    got = G.fetch_commit(clone, commit)
    if got["full"] is None:
        raise CantRun(f"the clone {clone} lacks the pinned commit {commit[:12]}: {got['why']}")
    if got["full"] != commit:
        raise CantRun(f"the clone names {got['full'][:12]} for the pinned commit "
                      f"{commit[:12]}")
    if got["fetched"]:
        notes.append(f"fetched {commit[:12]} into {clone}")
    tag = str(ent.get("ref") or "")
    if tag:
        # Asked of origin first: the clone's own tags are from when it was
        # made, and a tag moved on the code host since would not show.
        t = G.fetch_tag(clone, tag, origin_first=True)
        if t["full"] is not None and t["full"] != commit:
            raise Refused(f"the tag {tag} now points to {t['full'][:12]}, and the lock names "
                          f"{commit[:12]}: the tag moved. Ascender builds only the lock's "
                          "commit; the owner decides whether the pin moves")
        if t["full"] is None:
            notes.append(f"the tag {tag} could not be looked up ({t['why']}); the lock's "
                         f"commit {commit[:12]} is built")
        elif t["where"] == "clone":
            notes.append(f"the tag {tag} was checked in the clone only: {t['why']}")
    return clone


def run_build(argv: list[str], env: dict[str, str], cwd: Path, log: Path, timeout: float,
              state: dict) -> None:
    """Run the build and wait. On a timeout (or Ctrl-C) only this process is
    stopped, through its own Popen handle."""
    with open(log, "wb") as out:
        proc = subprocess.Popen(argv, cwd=str(cwd), env={**os.environ, **env},
                                stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT)
        state["proc"] = proc
        try:
            rc = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            raise CantRun(f"the Go build took longer than {timeout:g} s and was stopped; "
                          "try again with a longer --timeout") from None
        finally:
            if proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(timeout=GRACE)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    proc.wait()
    if rc != 0:
        lines = log.read_text(encoding="utf-8", errors="replace").strip().splitlines()
        raise CantRun(f"the Go build failed (exit {rc}): "
                      f"{lines[-1] if lines else 'no message'}")


def lock_line(platform: str, sha: str) -> str:
    """The entry to add under upstreams.blis.binaries in lock.json."""
    return f'"{platform}": {{"sha256": "{sha}"}}'


def _write_json(path: Path, doc: dict) -> None:
    files.atomic_write_text(path, json.dumps(doc, indent=1, sort_keys=True) + "\n")


def install(root: Optional[Path], *, from_clone: Optional[Path] = None,
            go: Optional[str] = None, redo: bool = False,
            timeout: float = BUILD_TIMEOUT, root_saved: bool = True,
            state: Optional[dict] = None, environ: Optional[dict] = None) -> dict[str, Any]:
    """Build and install the pinned BLIS binary under `root` (see the
    module doc). Returns {"state": "already" | "installed", "binary",
    "sha256", "platform", "pinned_by": "lock" | "install record", "record",
    "lock_line", "notes", "facts"}. Raises Refused or CantRun.

    `root_saved`: whether `root` is the machine config's blis_apparatus_root
    (the facts step runs only then). `state` receives the build's Popen
    handle as "proc"."""
    from ascender import unattended
    state = state if state is not None else {}
    flag = unattended.which(environ)
    if flag:
        raise Refused(f"`ascender sim install` reaches the network and builds code, so it runs "
                      f"only with the owner there, and this session runs unattended ({flag} "
                      "is set). Run it in an attended session")
    if not root:
        raise Refused(no_root_message())
    root = Path(str(root)).expanduser().resolve()
    ent = U.entry("blis")
    target = U.blis_binary_path(root)
    platform = U.blis_platform()
    notes: list[str] = []
    out: dict[str, Any] = {"root": str(root), "binary": str(target), "platform": platform,
                           "ref": ent.get("ref"),
                           "commit": ent.get("commit"), "record": None, "lock_line": None,
                           "notes": notes, "facts": None}
    if target.is_file() and not redo:
        if not U.blis_pin_problems(target, root, ent):
            sha, where = U.blis_pinned_sha256(root, ent)
            if not os.access(target, os.X_OK):
                # The pinned bytes without the run bit: an install stopped
                # between the write and the chmod below.
                target.chmod(0o755)
                notes.append(f"{target} had the pinned bytes but could not run, so it "
                             "was made runnable (mode 0755)")
            return dict(out, state="already", sha256=sha, pinned_by=where)
        notes.append(f"{target} is there but fails the pin check, so it is built again")
    go_path = find_go(go)
    _, lock_env = build_argv(ent, go_path, Path(OUTPUT))      # refuses a bad build early
    root.mkdir(parents=True, exist_ok=True)
    builds_for = go_platform(go_path, lock_env, root)
    if builds_for != platform:
        raise Refused(f"Go would build for {builds_for}, and this computer is {platform}, so "
                      "the binary would not be this computer's build; nothing was built. "
                      "Unset GOOS and GOARCH in this shell, or use a Go made for "
                      f"{platform} (--go PATH)")
    clone = get_source(root, ent, from_clone, notes)
    out["clone"] = clone
    tmp = Path(tempfile.mkdtemp(prefix=".ascender-blis-install-", dir=root))
    state["tmp"] = tmp
    try:
        src, built = tmp / "src", tmp / "out" / target.name
        src.mkdir()
        built.parent.mkdir()
        why = G.archive_tree(clone, ent["commit"], src)
        if why:
            raise CantRun(f"the files of {ent['commit'][:12]} could not be unpacked: {why}")
        argv, env = build_argv(ent, go_path, built)
        run_build(argv, env, src, tmp / "build.log", timeout, state)
        if not built.is_file():
            raise CantRun("the Go build wrote no binary")
        try:
            version = F._json(built, "version", "--json")
        except F.FactsError as e:
            raise CantRun(f"the new binary did not run: {e}") from None
        if version != ent.get("version"):
            raise Refused("the new binary's `blis version --json` differs from the lock's "
                          "blis.version, so it is not the build the lock describes; nothing "
                          "was installed. It printed: "
                          + json.dumps(version, sort_keys=True))
        sha = U.sha256_file(built)
        want = U.blis_lock_sha256(ent)
        if want and sha != want:
            raise Refused(f"the build's sha256 is {sha[:12]}, and the lock pins {want[:12]} "
                          f"for {platform}; nothing was installed. The same source and Go "
                          "should give the same bytes: check the Go toolchain and GOFLAGS")
        # Through the shared atomic writer (a temp file beside the target, then
        # one rename), then made runnable; nothing runs it until this returns.
        files.atomic_write_bytes(target, built.read_bytes())
        target.chmod(0o755)
        out.update(state="installed", sha256=sha, pinned_by="lock" if want else
                   "install record")
        if not want:
            rec = {"schema": U.INSTALL_RECORD_SCHEMA, "platform": platform, "sha256": sha,
                   "commit": ent["commit"], "ref": ent.get("ref"),
                   "version": ent.get("version"), "file": ent["binary"]["file"],
                   "built_by": "ascender sim install",
                   "built_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")}
            path = U.blis_record_path(target)
            _write_json(path, rec)
            out["record"] = str(path)
            out["lock_line"] = lock_line(platform, sha)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    out["facts"] = make_facts(target, root_saved)
    return out


def make_facts(binary: Path, root_saved: bool) -> dict[str, Any]:
    """Run `ascender sim facts` for the new binary (its existing function),
    unless the saved file already came from it."""
    path = F.facts_path()
    if not root_saved and not U.blis_lock_sha256():
        return {"ok": False, "skipped": True,
                "why": "the root is not the machine config's, so the pin check can't find "
                       "the install record yet: save the root, then run `ascender sim facts`"}
    try:
        F.load(path)
        return {"ok": True, "written": False, "path": str(path)}
    except F.FactsError:
        pass
    try:
        F.write(F.build(binary), path)
    except F.FactsError as e:
        return {"ok": False, "why": f"`ascender sim facts` failed: {e}"}
    return {"ok": True, "written": True, "path": str(path)}

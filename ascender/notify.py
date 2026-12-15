"""`ascender move-on notify`: tell the owner that a decision waits
(findings guide design, owner 2026-11-25, "Telling you").

The scheduled run ends with it, after `ascender map --top`. It does two
things, and nothing else:

1. **The daily view's top.** The newest ticked day's view
   (`views/<day>.md`, ascender/view.py) is written again, so its top says
   what waits on you after the moving-on step, not only after the tick. A
   day with no view yet is left alone (the tick writes it).
2. **The owner's own command (optional).** In `cluster.yaml`:

       guide:
         notify_command: ["notify-send", "Ascender"]

   When a decision STARTS waiting (an open go item not told before), the
   command runs once, with one short line as its last argument: "2
   decisions wait on you: <titles>" (ascender/notices.py: finding titles
   only, numbers hidden, never an item ID). It is an argv list, run
   with no shell, no input, its output not kept, in the workspace folder,
   and stopped after TIMEOUT_S seconds (by its own handle). Ascender ships
   no command and runs nothing when none is set. What the command does
   with the line is the owner's choice: nothing leaves the machine unless
   the command sends it.

**Told once.** Each run of the command adds one line to
`guide/notified.jsonl`: the items it told about, all decisions waiting
then, the line, the program's name (never its arguments: a chat command may
hold a token), and how it ended. An item in any line is never told again,
also when the command failed or timed out (a broken command must not repeat
every run); the decision still shows in the tick's output, the daily view
and the map. A decision that waits again later under a new item is new.

A command is refused (it does not run, and the output says why) when it is
not a list of plain one-line strings, or when its program is a shell or one
of the CLIs Ascender runs only through its own guarded steps (kubectl,
the GitHub CLI) or Ascender itself (SHELLS, NEVER_RUN), or a program that
runs another one from its arguments (WRAPPERS, such as env or nohup), or
when a later part names a shell, kubectl or the GitHub CLI: a notice must not
become a way round the host's block list.

Allowed in a scheduled session: it approves nothing and records no choice.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from ascender import github, ledger, notices
from ascender.collect import kube
from detectors.core import files

SCHEMA = "notified/1"
RESULT_SCHEMA = "notify/1"
#: cluster.yaml: guide.notify_command (the same `guide:` section as the
#: cost limit, standing_rule.LIMIT_SECTION).
SECTION = "guide"
KEY = "notify_command"
NOTIFIED = "notified.jsonl"
GUIDE_DIR = "guide"
#: The command is stopped after this many seconds.
TIMEOUT_S = 30
MAX_ARGS = 32
MAX_ARG_CHARS = 1024
#: Programs a notify command may not be: a shell (the design: no shell),
#: and the CLIs Ascender runs only through its own guarded steps.
SHELLS = ("sh", "bash", "zsh", "dash", "ksh", "fish", "csh", "tcsh", "cmd", "cmd.exe",
          "powershell", "powershell.exe", "pwsh")
#: The names come from the one module that may run each (collect/kube.py,
#: github.py), so no other file names them (tests/test_safety_scan.py).
NEVER_RUN = (kube.KUBECTL, github.PROGRAM, "ascender")
#: Names no later part of the command may be (see command()).
NEVER_IN_ARGS = SHELLS + (kube.KUBECTL, github.PROGRAM)
#: Programs that run another program named in their own arguments. As the
#: notify command they would get round SHELLS and NEVER_RUN (`env kubectl
#: ...`, `/usr/bin/env bash -c ...`), so they are refused too (step 6
#: review). Not a full list: the guard against a made-up program is that
#: cluster.yaml changes only with the owner's go, through `ascender cluster
#: change` (which names a new notify command on its card), or by the
#: owner's hand (references/host-setup.md).
WRAPPERS = ("env", "xargs", "nohup", "timeout", "gtimeout", "nice", "ionice", "sudo", "doas",
            "su", "runuser", "pkexec", "stdbuf", "setsid", "time", "command", "exec",
            "chroot", "nsenter", "unshare", "flock", "script", "watch", "caffeinate", "chrt",
            "taskset", "busybox", "strace", "ltrace", "arch", "parallel", "launchctl",
            "systemd-run", "at", "batch")
_BREAKS = ("\n", "\r", "\x00", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x85", "\u2028",
           "\u2029")


class NotifyError(ValueError):
    pass


def notified_path(workspace: Path) -> Path:
    return Path(workspace) / GUIDE_DIR / NOTIFIED


def command(workspace: Path) -> dict[str, Any]:
    """The owner's notify command from cluster.yaml:
    {"set": bool, "argv": [str] | None, "problem": "<text>" | None}.
    Not set: set False, no problem. Set but not usable: set False, with
    the problem (nothing runs)."""
    out: dict[str, Any] = {"set": False, "argv": None, "problem": None}
    p = Path(workspace) / "cluster.yaml"
    if not p.is_file():
        return dict(out, problem=f"{p} not found: is this an Ascender workspace?")
    try:
        import yaml
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except (OSError, UnicodeDecodeError) as exc:
        return dict(out, problem=f"cluster.yaml can't be read: {exc}")
    except Exception as exc:          # yaml.YAMLError, without importing yaml at the top
        return dict(out, problem=f"cluster.yaml is not valid YAML: {exc}")
    sec = doc.get(SECTION) if isinstance(doc, Mapping) else None
    if sec is None:
        return out
    if not isinstance(sec, Mapping):
        return dict(out, problem=f"cluster.yaml `{SECTION}:` is not a mapping")
    argv = sec.get(KEY)
    if argv is None:
        return out
    problem = check_argv(argv)
    if problem:
        return dict(out, problem=problem)
    return {"set": True, "argv": [str(a) for a in argv], "problem": None}


def check_argv(argv: Any, where: str = f"cluster.yaml `{SECTION}.{KEY}`") -> Optional[str]:
    """Why this notify command would be refused, or None when it would run.
    `ascender cluster change` checks a new command with it too, so a draft
    never writes one that is then refused."""
    if not isinstance(argv, list) or not argv:
        return (f"{where} must be a list such as [\"notify-send\", \"Ascender\"]: no shell "
                "line")
    if len(argv) > MAX_ARGS:
        return f"{where} has over {MAX_ARGS} parts"
    for a in argv:
        if not isinstance(a, str) or not a.strip():
            return f"{where} holds {a!r}: each part must be text"
        if len(a) > MAX_ARG_CHARS or any(b in a for b in _BREAKS):
            return f"{where}: each part must be one short line"
    prog = os.path.basename(argv[0]).lower()
    if prog in SHELLS:
        return (f"{where} starts a shell ({prog}); give the program and its arguments as a "
                "list instead")
    if prog in NEVER_RUN:
        return f"{where} starts {prog}, which Ascender never runs on its own; it is not run"
    if prog in WRAPPERS:
        return (f"{where} starts {prog}, which runs another program from its arguments; name "
                "the notify program itself")
    # A later part naming a shell, kubectl or the GitHub CLI is refused too: a
    # wrapper not on the list could start it. Exact name only. "ascender" is
    # left out here: an app name such as `notify-send -a ascender` is a
    # usual argument, and Ascender's own commands refuse in a scheduled
    # session by themselves.
    for a in argv[1:]:
        name = os.path.basename(a)
        if name in NEVER_IN_ARGS:
            return (f"{where} names {name} in its arguments, which a notify command may not "
                    "start; it is not run")
    return None


def read_notified(workspace: Path, problems: Optional[list[str]] = None
                  ) -> list[dict[str, Any]]:
    """The lines of guide/notified.jsonl. A link there, or a bad line, is a
    problem (the line is left out)."""
    probs = problems if problems is not None else []
    p = notified_path(workspace)
    if p.is_symlink():
        probs.append(f"{GUIDE_DIR}/{NOTIFIED} is a link; not read")
        return []
    if not p.is_file():
        return []
    out = []
    for n, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except ValueError:
            probs.append(f"{GUIDE_DIR}/{NOTIFIED} line {n} is not JSON; left out")
            continue
        if isinstance(row, dict) and isinstance(row.get("item_ids"), list):
            out.append(row)
        else:
            probs.append(f"{GUIDE_DIR}/{NOTIFIED} line {n} has no item_ids; left out")
    return out


def told(workspace: Path, problems: Optional[list[str]] = None) -> set[str]:
    """Every item ID already told about."""
    return {str(i) for row in read_notified(workspace, problems) for i in row["item_ids"]}


def _append(workspace: Path, row: Mapping[str, Any]) -> None:
    p = notified_path(workspace)
    if p.is_symlink():
        raise NotifyError(f"{GUIDE_DIR}/{NOTIFIED} is a link; nothing recorded")
    old = p.read_text(encoding="utf-8") if p.is_file() else ""
    if old and not old.endswith("\n"):
        old += "\n"
    files.atomic_write_text(p, old + json.dumps(dict(row), sort_keys=True) + "\n")


def _run(argv: list[str], text: str, cwd: Path, timeout: float,
         runner: Optional[Callable[..., Any]]) -> str:
    """Run the command once; how it ended, in a few words. The child is
    stopped by subprocess.run itself, through its own handle, on timeout."""
    run = runner or subprocess.run
    try:
        r = run([*argv, text], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL, cwd=str(cwd), timeout=timeout, shell=False,
                check=False)
    except subprocess.TimeoutExpired:
        return f"timed out after {timeout:g} s"
    except OSError as exc:
        return f"could not start: {exc.strerror or exc}"
    rc = getattr(r, "returncode", None)
    return "ok" if rc == 0 else f"failed: exit {rc}"


def _refresh_view(ws: Path, problems: list[str]) -> Optional[str]:
    """Write the newest ticked day's view again; its path, or None."""
    from ascender import tick, view
    try:
        days = sorted(k for k in tick.ticked(ws) if isinstance(k, str))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        problems.append(f"signals/{tick.TICKS} could not be read ({exc}); the daily view "
                        "was not written again")
        return None
    if not days:
        return None
    day = days[-1]
    p = ws / view.VIEWS / f"{day}.md"
    if not p.is_file() or p.is_symlink():
        return None
    try:
        view.write(ws, day, view.build(ws, day))
    except (OSError, ValueError, KeyError, TypeError) as exc:
        problems.append(f"the daily view {view.VIEWS}/{day}.md was not written again ({exc})")
        return None
    return f"{view.VIEWS}/{day}.md"


def tell(workspace: Path, *, at: Optional[str] = None, dry_run: bool = False,
         runner: Optional[Callable[..., Any]] = None, timeout: float = TIMEOUT_S,
         refresh_view: bool = True) -> dict[str, Any]:
    """Refresh the daily view's top, and run the owner's command once for
    decisions that started waiting. `dry_run`: say what would run, write
    and run nothing. `runner` stands in for subprocess.run (tests).

    {"schema": "notify/1", "set", "problem", "waiting": [item_id], "new":
    [item_id], "text", "ran": bool, "result": "<how it ended>" | None,
    "recorded": bool, "view": "views/<day>.md" | None, "dry_run",
    "problems": [..]}"""
    ws = Path(workspace)
    problems: list[str] = []
    w = notices.waiting(ws)
    problems += w["problems"]
    cmd = command(ws)
    waiting = [r["item_id"] for r in w["decisions"]]
    before = told(ws, problems)
    new = [i for i in waiting if i not in before]
    text = notices.notify_text(w)
    out: dict[str, Any] = {"schema": RESULT_SCHEMA, "set": cmd["set"], "problem": cmd["problem"],
                           "waiting": waiting, "new": new, "text": text, "ran": False,
                           "result": None, "recorded": False, "view": None,
                           "dry_run": dry_run, "problems": problems}
    if refresh_view and not dry_run:
        out["view"] = _refresh_view(ws, problems)
    if not cmd["set"] or not new or dry_run:
        return out
    result = _run(cmd["argv"], text, ws, timeout, runner)
    out.update(ran=True, result=result)
    row = {"schema": SCHEMA, "at": at or ledger.now_text(), "item_ids": new,
           "waiting": waiting, "text": text, "program": os.path.basename(cmd["argv"][0]),
           "result": result}
    try:
        _append(ws, row)
        out["recorded"] = True
    except (OSError, NotifyError) as exc:
        problems.append(f"{GUIDE_DIR}/{NOTIFIED} was not written ({exc}); the same "
                        "decisions may be told again")
    return out


def lines(res: Mapping[str, Any]) -> list[str]:
    """`ascender move-on notify`, in plain words."""
    out = []
    if res.get("view"):
        out.append(f"Daily view written again: {res['view']}.")
    n = len(res.get("waiting") or [])
    out.append(("No decision waits on you." if not n else
                f"{n} decision{'s wait' if n != 1 else ' waits'} on you; "
                f"{len(res.get('new') or [])} not told before."))
    if res.get("problem"):
        out.append(f"Notify command: not run: {res['problem']}.")
    elif not res.get("set"):
        out.append(f"Notify command: none is set (cluster.yaml `{SECTION}.{KEY}`), so "
                   "nothing runs. The notice shows in the tick's output, the daily view "
                   "and the map.")
    elif res.get("dry_run"):
        out.append("Notify command: would run with: " + (res.get("text") or "")
                   if res.get("new") else "Notify command: nothing new to tell.")
    elif res.get("ran"):
        out.append(f"Notify command ran once ({res['result']}) with: {res['text']}")
        if not res.get("recorded"):
            out.append("It was not recorded, so it may run again next time.")
    else:
        out.append("Notify command: nothing new to tell.")
    out += [f"Problem: {p}" for p in res.get("problems") or []]
    return out


def _cmd(args: argparse.Namespace, out: Callable[[str], None] = print) -> int:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    res = tell(ws, dry_run=args.dry_run)
    if args.json:
        out(json.dumps(res, indent=1, sort_keys=True))
    else:
        for line in lines(res):
            out(line)
    return 0


def add_parser(sub: "argparse._SubParsersAction") -> None:
    """`ascender move-on notify` (registered by ascender/moving_on.py)."""
    n = sub.add_parser("notify", help="write the daily view's top again, and run your notify "
                                      "command (cluster.yaml guide.notify_command) once for "
                                      "decisions that started waiting")
    # SUPPRESS: `move-on --workspace W notify` keeps the W given before.
    n.add_argument("--workspace", default=argparse.SUPPRESS)
    n.add_argument("--json", action="store_true", help="the same as data")
    n.add_argument("--dry-run", action="store_true",
                   help="say what would run; write and run nothing")
    n.set_defaults(func=_cmd)

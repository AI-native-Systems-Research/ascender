"""The one place Ascender starts the investigation runtime as a program
(merge step 4: everything else is a function call, ascender/study_tools.py).

    launch  revalidate, reserve atomically, start the supervisor; returns at once
    status  reconcile a launch with its live process, and say how it is

Both stay a separate program, `python -m ascender.investigation.runtime
--study STUDY launch|status ID`, with this Python: the supervisor owns
process groups and must outlive an Ascender crash, and the status of a
launch is read by the same runtime and engine adapter that started it.
No other command is run (a test checks it): approve is a function call
through ascender/investigation/runtime/calls.py, and reconcile, cancel,
recover, submit, prepare and the capture tool are never run by Ascender.

The program gets the session's environment (so ASCENDER_UNATTENDED reaches
it unchanged), with ASCENDER_WORKSPACE set to this workspace, and the
checkout root first on PYTHONPATH, so it is this checkout's code wherever
it runs. Tests pass `runtime_cli=` to use the test-only runtime CLI
(tests/investigation/_runtime_fake_cli.py) with its no-cost fake engine;
nothing in the environment can change which runtime runs.
"""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any, Mapping, Optional

from ascender.investigation import _module

#: The only runtime commands Ascender runs as a program.
COMMANDS = ("launch", "status")
TIMEOUT_S = 300


class ToolError(RuntimeError):
    """A study tool or the runtime can't be used as asked; the message says why."""


class Refused(ToolError):
    """The runtime refused (exit 1); `.text` is what it said."""

    def __init__(self, what: str, text: str) -> None:
        super().__init__(f"{what}: {text.strip() or 'refused'}")
        self.text = text


def env_for(environ: Mapping[str, str], workspace: Optional[Path]) -> dict[str, str]:
    env = dict(environ)
    if workspace is not None:
        env["ASCENDER_WORKSPACE"] = str(workspace)
    return _module.env(env)


def run(study: Path, command: str, ident: str, *, environ: Mapping[str, str],
        workspace: Optional[Path] = None, runtime_cli: Optional[Path] = None,
        python: Optional[str] = None) -> dict[str, Any]:
    """Run `runtime --study STUDY <command> <ident>` and read its JSON."""
    if command not in COMMANDS:
        raise ToolError(f"runtime {command} is not a command Ascender runs")
    cli = ([str(runtime_cli)] if runtime_cli else ["-m", f"{_module.PACKAGE}.runtime"])
    argv = [python or sys.executable, *cli, "--study", str(study), command, str(ident)]
    try:
        p = subprocess.run(argv, env=env_for(environ, workspace), capture_output=True,
                           text=True, stdin=subprocess.DEVNULL, timeout=TIMEOUT_S)
    except subprocess.TimeoutExpired:
        raise ToolError(f"runtime {command}: no answer in {TIMEOUT_S} s") from None
    if p.returncode == 1:
        raise Refused(f"runtime {command}", p.stderr or p.stdout)
    if p.returncode != 0:
        raise ToolError(f"runtime {command} exited {p.returncode}: "
                          f"{(p.stderr or p.stdout).strip()}")
    return json.loads(p.stdout)

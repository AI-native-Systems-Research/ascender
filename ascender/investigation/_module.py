"""How the investigation code starts one of its own tools as a child.

Every tool is a module, started as `python -m ascender.investigation.<tool>`
with the Python that runs the parent. A child may run in another folder
(the supervisor runs in the study's runtime folder), where Python would not
find this checkout by itself, so its environment carries the checkout root
first on PYTHONPATH: the child runs the same code as the parent, with or
without an install. Nothing here starts a program.
"""
from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Mapping

#: The checkout root: the folder that holds the `ascender` package.
ROOT = Path(__file__).resolve().parents[2]
PACKAGE = "ascender.investigation"


def argv(tool: str, *flags: str) -> list[str]:
    """[python, *flags, -m, ascender.investigation.<tool>]."""
    return [sys.executable, *flags, "-m", f"{PACKAGE}.{tool}"]


def env(base: Mapping[str, str] | None = None) -> dict[str, str]:
    """`base` (default: this process's environment) with the checkout root
    first on PYTHONPATH, once."""
    out = dict(os.environ if base is None else base)
    parts = [p for p in out.get("PYTHONPATH", "").split(os.pathsep) if p]
    if str(ROOT) not in parts:
        out["PYTHONPATH"] = os.pathsep.join([str(ROOT), *parts])
    return out

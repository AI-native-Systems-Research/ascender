"""Start one detector entry point the way `python -m detectors.<tool> ...` would.

The runner (ascender/detect.py) starts every detector as

    python -I ascender/detector_boot.py <entry point> run ...

where the entry point is a tool package's `__main__.py`, such as
detectors/rule_pack/__main__.py. `-I` keeps the user's settings and folders
out of the child. But it also leaves PYTHONPATH and the current folder off
the import path. The tools are packages under `detectors`, so this file puts
back one thing: the root of the checkout this file lives in. Then
`detectors.core` and the tool's own package are always this checkout's copy,
never one found through an installed package or another checkout.

The entry point's own folder is NOT put on the path. Nothing in a tool may
import a file beside it by its bare name: every import is
`detectors.<tool>.<module>`.

Then it runs the entry point as `__main__` with `sys.argv` set to
`[<entry point>, run, ...]`, what `python -m detectors.<tool> run ...` would
see.

Only the standard library is used here. Nothing else is imported, and no
program is started.
"""
from __future__ import annotations

import runpy
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    if len(sys.argv) < 2:
        print("usage: detector_boot.py <entry point> [args ...]", file=sys.stderr)
        sys.exit(2)
    entry = Path(sys.argv[1]).resolve()
    sys.argv = [str(entry), *sys.argv[2:]]
    sys.path.insert(0, str(ROOT))
    runpy.run_path(str(entry), run_name="__main__")


if __name__ == "__main__":
    main()

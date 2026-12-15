#!/usr/bin/env python3
"""Fail when any one measured file is under the per-file coverage floor.

The total floor ([report] fail_under in .coveragerc) can pass while one file
sits far below it (issue #65). This reads a `coverage json` report and checks
each file against [file_floor] fail_under in .coveragerc. It uses the number
`coverage report` prints for the file (statements + branches, rounded the
same way), and names every file under the floor.

scripts/coverage.sh runs it after the report, so CI and local runs both get it.

Usage: check_file_coverage.py coverage.json [--rcfile .coveragerc]
Exit 0 = every file meets the floor, 1 = some file is under it,
2 = the report or the floor cannot be read.

Stdlib only.
"""
from __future__ import annotations

import argparse
import configparser
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SECTION = "file_floor"


class Unreadable(Exception):
    """The report or the floor cannot be read."""


def floor_from(rcfile: Path) -> float:
    """[file_floor] fail_under from the coverage config."""
    cp = configparser.ConfigParser()
    try:
        if not cp.read(rcfile, encoding="utf-8"):
            raise Unreadable(f"{rcfile}: not found")
        floor = cp[SECTION].getfloat("fail_under")
        if floor is None:
            raise ValueError("no fail_under")
        return floor
    except KeyError:
        raise Unreadable(f"{rcfile}: no [{SECTION}] section") from None
    except (TypeError, ValueError, configparser.Error) as e:
        raise Unreadable(f"{rcfile}: [{SECTION}] fail_under is missing or not a number "
                         f"({e})") from None


def percents(report_path: Path) -> dict[str, float]:
    """Each file's percent, as `coverage report` prints it."""
    try:
        files = json.loads(report_path.read_text(encoding="utf-8"))["files"]
        out = {name: float(data["summary"]["percent_covered_display"])
               for name, data in files.items()}
    except FileNotFoundError:
        raise Unreadable(f"{report_path}: not found") from None
    except (ValueError, KeyError, TypeError, AttributeError) as e:
        raise Unreadable(f"{report_path}: not a coverage json report ({e!r})") from None
    if not out:
        raise Unreadable(f"{report_path}: no files in the report")
    return out


def under(pcts: dict[str, float], floor: float) -> list[tuple[str, float]]:
    """Files under the floor, lowest first."""
    return sorted(((n, p) for n, p in pcts.items() if p < floor), key=lambda x: (x[1], x[0]))


def _pct(p: float) -> str:
    return f"{p:g}%"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("report", type=Path, help="a `coverage json` report")
    ap.add_argument("--rcfile", type=Path, default=ROOT / ".coveragerc")
    args = ap.parse_args(argv)
    try:
        floor = floor_from(args.rcfile)
        pcts = percents(args.report)
    except Unreadable as e:
        print(f"Per-file coverage floor: cannot check: {e}", file=sys.stderr)
        return 2
    low = under(pcts, floor)
    if not low:
        name, pct = min(pcts.items(), key=lambda x: (x[1], x[0]))
        print(f"Per-file coverage floor {_pct(floor)}: every file meets it "
              f"(lowest: {name} {_pct(pct)}).")
        return 0
    print(f"Per-file coverage floor {_pct(floor)}: {len(low)} file(s) under it "
          f"([{SECTION}] in .coveragerc):")
    width = max(len(n) for n, _ in low)
    for name, pct in low:
        print(f"  {name:<{width}}  {_pct(pct)}")
    return 1


if __name__ == "__main__":
    sys.exit(main())

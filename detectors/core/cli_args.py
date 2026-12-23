"""Shared argparse types for command-line options.

A count read with plain `type=int` takes any integer, and a count below
what makes sense often did more, not less: `--days 0` read every stored
day (a `[-0:]` slice), and `headroom prune --keep-windows -1 --apply`
deleted every saved window. Every whole-number option takes `at_least(n)`
instead, so a value below `n` is refused when the command line is read,
before anything runs. tests/test_cli_counts.py checks that no option is
left on plain `type=int`.
"""
from __future__ import annotations

import argparse
from typing import Callable


def at_least(n: int) -> Callable[[str], int]:
    """An argparse type: a whole number of `n` or more, else the error
    "must be N or more"."""
    def parse(text: str) -> int:
        try:
            value = int(text)
        except ValueError:
            raise argparse.ArgumentTypeError(
                f"{text!r} is not a whole number") from None
        if value < n:
            raise argparse.ArgumentTypeError(f"must be {n} or more")
        return value
    parse.__name__ = f"at_least_{n}"
    return parse

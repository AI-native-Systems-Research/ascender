"""Each line `ascender` prints goes out at once, also into a pipe (#424).

The child runs `ascender.cli.main` with a made-up command that prints one
line and then waits for its stdin. If the line were held back in Python's
buffer, it would not reach the pipe while the command is still running.
"""
from __future__ import annotations

import io
import os
import select
import subprocess
import sys
from pathlib import Path

from ascender import cli

ROOT = Path(__file__).resolve().parents[1]

CHILD = r"""
import argparse, sys
from ascender import cli

def build():
    p = argparse.ArgumentParser(prog="ascender")
    sub = p.add_subparsers(dest="command", required=True)
    c = sub.add_parser("wait-here")

    def run(args):
        print("first line")
        print("to stderr", file=sys.stderr)
        sys.stdin.readline()
        print("last line")
        return 0

    c.set_defaults(func=run)
    return p

cli.build_parser = build
sys.exit(cli.main(["wait-here"]))
"""


def _read_line(stream, timeout: float) -> bytes:
    ready, _, _ = select.select([stream], [], [], timeout)
    if not ready:
        return b""
    return stream.readline()


def test_a_printed_line_reaches_a_pipe_before_the_command_ends():
    env = {k: v for k, v in os.environ.items() if k != "PYTHONUNBUFFERED"}
    p = subprocess.Popen([sys.executable, "-c", CHILD], cwd=ROOT, env=env,
                         stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                         stderr=subprocess.PIPE)
    try:
        first = _read_line(p.stdout, 30)
        err = _read_line(p.stderr, 30)
        # The command is still waiting on its stdin here.
        assert p.poll() is None
        assert first == b"first line\n"
        assert err == b"to stderr\n"
        out, _ = p.communicate(b"\n", timeout=60)
    finally:
        if p.poll() is None:
            p.kill()
            p.wait()
    assert out == b"last line\n"
    assert p.returncode == 0


def test_a_stream_that_cannot_be_set_is_left_as_it_is(monkeypatch):
    out, err = io.StringIO(), io.StringIO()
    monkeypatch.setattr(sys, "stdout", out)
    monkeypatch.setattr(sys, "stderr", err)
    cli._lines_out_at_once()
    print("still works")
    assert out.getvalue() == "still works\n"

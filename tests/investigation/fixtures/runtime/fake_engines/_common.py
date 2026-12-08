"""Shared bits of the test-only fake engines (never shipped, never real).

Every fake engine is invoked as
    python <engine>.py run <campaign.yaml> --run-id <run_id>
with FAKE_PARENT=<runs dir> in its environment (the fake adapter's env_set).
It writes its native output under $FAKE_PARENT/<run_id>/:
    state.json     at start, once signal handlers are installed ("ready")
    partial.txt    partial artifacts (crash_partial)
    final.json     {"status": "completed"|"failed"|"stopped"} on a clean end
and appends one line to $FAKE_PARENT/starts.log per start, so tests can
count how many engines actually started. Every engine bounds its own
lifetime (MAX_LIFETIME_S) so a leaked one can't run forever.

state.json also carries the engine's own start time ("start", read with the
runtime's procid) and, for any child it records as "<name>": <pid>, that
child's start time as "<name>_start". Test cleanup
(tests/_runtime_util.stop_started) stops only processes whose pid and start
time still match these records; it never picks processes by command line.
"""
import json
import os
import sys
import time
from pathlib import Path

MAX_LIFETIME_S = 60


def start_time(pid):
    """pid's start time as the runtime reads it (None if it can't be read)."""
    try:
        from ascender.investigation.runtime import procid
        return procid.start_time(pid)
    except Exception:
        return None


def parse():
    a = sys.argv[1:]
    run_id = a[a.index("--run-id") + 1]
    work = Path(os.environ["FAKE_PARENT"]) / run_id
    work.mkdir(parents=True, exist_ok=True)
    return work


def started(work, **extra):
    with open(work.parent / "starts.log", "a") as f:
        f.write(f"{work.name} {os.getpid()}\n")
    write(work / "state.json", {"pid": os.getpid(), "pgid": os.getpgrp(),
                                "start": start_time(os.getpid()),
                                "env_names": sorted(os.environ), **extra})


def write(path, obj):
    tmp = Path(str(path) + ".tmp")
    tmp.write_text(json.dumps(obj))
    os.replace(tmp, path)


def final(work, status):
    write(work / "final.json", {"status": status})


def sleep_bounded(stop=lambda: False):
    end = time.monotonic() + MAX_LIFETIME_S
    while time.monotonic() < end and not stop():
        time.sleep(0.02)

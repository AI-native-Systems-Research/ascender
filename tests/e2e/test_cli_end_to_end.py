"""One end-to-end run of the `ascender` command, as a user (or their agent)
runs it day to day, on a made-up workspace.

The path, each step a real `ascender` command in its own process:

1. Day one is saved. `ascender tick --snapshot DAY` checks it: one pool
   misses its errors goal, another has two rule warnings. All three flags
   wait for grouping (the default, the agent's step).
2. `ascender group draft` writes one group per flag. The agent puts the
   two warnings of the same pool into one group, then `group check` and
   `group apply`. Two findings start.
3. `ascender cases` and `ascender map` show both findings.
4. The owner (Avery) closes the warnings' finding as "nothing to do" with
   `ascender case close`.
5. Day two is saved and ticked. The goal miss joins its open finding; the
   warnings come back but their finding stays closed (a repeat). Nothing
   waits for grouping.
6. `cases`, `cases --all`, `case show` and `map --case` show the result.

Everything is made up (tests/phase3_fakes.py): the cluster, its pools, the
saved days and their numbers. The tick reads only the saved days
(--snapshot), so nothing reaches a cluster, Prometheus or the network.
Each command runs with HOME and the workspace in pytest's tmp_path, and the
test checks that nothing was written to that HOME. The only processes are
the ones `subprocess.run` starts here, and each ends before it returns.
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

import phase3_fakes as fk
from ascender import unattended

ROOT = Path(__file__).resolve().parents[2]
D1, D2 = "2026-11-14", "2026-11-15"
OWNER = "Avery"
#: Each day: pool oak fails 0.5% of requests (its goal is under 0.2%); pool
#: elm's load is spread unevenly (two rule-pack warnings); pine is fine.
ERRORS = {"oak": (10000.0, 50.0), "elm": (10000.0, 5.0), "pine": (10000.0, 5.0)}
WARNINGS = {"elm": [("kv-utilization-cv", "warn"), ("queue-size-cv", "warn")]}
#: Variables that would point a command at a real cluster, make it run as
#: an unattended session, or load other code (PYTHONPATH is set below).
DROPPED = (*unattended.NAMES, "PROM_URL", "PROM_TOKEN", "PROM_TOKEN_FILE", "KUBECONFIG",
           "PYTHONPATH")


class Ascender:
    """Runs `ascender ...` in a new process, the way a user's terminal does,
    on this test's workspace only."""

    def __init__(self, tmp: Path, ws: Path) -> None:
        self.tmp, self.ws = tmp, ws
        self.home = tmp / "home"
        self.home.mkdir()
        env = {k: v for k, v in os.environ.items() if k not in DROPPED}
        env.update({"HOME": str(self.home), "ASCENDER_WORKSPACE": str(ws),
                    # This checkout's code, whatever the venv was installed from.
                    "PYTHONPATH": str(ROOT), "PYTHONDONTWRITEBYTECODE": "1"})
        self.env = env

    def __call__(self, *args: str) -> str:
        """Its output; the command must succeed."""
        argv = [sys.executable, "-m", "ascender.cli", *args, "--workspace", str(self.ws)]
        r = subprocess.run(argv, cwd=self.tmp, env=self.env, capture_output=True, text=True,
                           timeout=120, check=False)
        assert r.returncode == 0, (args, r.stdout[-2000:], r.stderr[-2000:])
        return r.stdout


def _ids(cases_out: str) -> dict[str, str]:
    """pool -> finding ID, from `ascender cases`. A line starts with the
    short ID (F-1, issue #148), then the long ID."""
    out = {}
    for line in cases_out.splitlines():
        if line.strip() and "[" in line:
            words = line.split()
            fid = words[1] if words[0].startswith("F-") else words[0]
            out[line.split("[", 1)[1].split("]", 1)[0]] = fid
    return out


@pytest.fixture
def ascender(tmp_path):
    ws = fk.write_workspace(tmp_path / "ws", waste="on")
    return Ascender(tmp_path, ws)


def test_two_saved_days_from_flags_to_findings_to_the_owners_close(ascender):
    run, ws = ascender, ascender.ws

    # 1. Day one is saved; the tick turns what it sees into flags.
    fk.write_day(ws, D1, errors=ERRORS, rules=WARNINGS)
    tick1 = run("tick", "--snapshot", D1)
    assert "goal oak errors: missed (0.500%; target < 0.2 %)" in tick1
    assert "goal elm errors: met" in tick1 and "goal pine errors: met" in tick1
    assert "3 flags wait for grouping" in tick1
    assert run("cases").strip() == "No finding in progress."

    # 2. The agent's grouping: start from the draft, put elm's two warnings
    #    in one group, check it, apply it.
    draft = ascender.tmp / "draft.yaml"
    run("group", "draft", "--out", str(draft))
    groups = yaml.safe_load(draft.read_text())["groups"]
    assert sorted(g["pool"] for g in groups) == ["elm", "elm", "oak"]
    [oak] = [g for g in groups if g["pool"] == "oak"]
    assert oak["goal"] == "errors"
    elm_flags = sorted(s for g in groups if g["pool"] == "elm" for s in g["signals"])
    grouping = {"schema": "grouping/1", "grouped_by": "test agent", "groups": [
        oak,
        {"pool": "elm", "title": "Load spread unevenly across elm's servers",
         "cause_label": "load-spread", "goal": None,
         "goal_why": "no goal of elm measures how load is spread", "no_goal": "monitoring-gap",
         "signals": elm_flags,
         "reason": "both warnings measure the same spread across pods", "unsure": None}]}
    chosen = ascender.tmp / "grouping.yaml"
    chosen.write_text(yaml.safe_dump(grouping, sort_keys=False))
    run("group", "check", "--file", str(chosen))
    run("group", "apply", "--file", str(chosen))

    # 3. Two findings, one per pool, shown in the list and the map.
    ids = _ids(run("cases"))
    assert set(ids) == {"oak", "elm"}
    assert "goal-errors" in ids["oak"] and "load-spread" in ids["elm"]
    full = run("map")
    assert "2 findings in progress" in full and f"latest data: {D1}" in full
    assert "Under 0.2% of requests fail., on pool oak" in full
    assert "Load spread unevenly across elm's servers, on pool elm" in full

    # 4. The owner closes elm's finding: a standing spread, nothing to do.
    run("case", "close", ids["elm"], "--as", "nothing-to-do",
        "--reason", "a standing spread; the servers keep up", "--who", OWNER)

    # 5. Day two: the same flags again.
    fk.write_day(ws, D2, errors=ERRORS, rules=WARNINGS)
    tick2 = run("tick", "--snapshot", D2)
    assert "wait for grouping" not in tick2
    assert ("3 flags; 1 joined findings in progress, 2 repeated findings already done, "
            "0 waiting for grouping") in tick2

    # 6. What the user sees now.
    assert set(_ids(run("cases"))) == {"oak"}
    assert set(_ids(run("cases", "--all"))) == {"oak", "elm"}
    elm = json.loads(run("case", "show", ids["elm"]))
    assert elm["status"] == "closed" and elm["closed"]["as"] == "nothing-to-do"
    assert elm["closed"]["who"] == OWNER
    # One repeat per warning, both from day two.
    assert [r["snapshot_id"] for r in elm["repeats"]] == [D2, D2]
    oak_case = json.loads(run("case", "show", ids["oak"]))
    assert oak_case["status"] != "closed"
    assert oak_case["signals"][0]["days"] == [D1, D2]
    top = run("map", "--top")
    assert "1 finding in progress" in top and f"latest data: {D2}" in top
    assert "Seen 2 days in a row" in run("map", "--case", ids["oak"])

    # Nothing outside the workspace was touched: the HOME given stays empty.
    assert list(ascender.home.iterdir()) == []

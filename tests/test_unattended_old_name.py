"""groundwork's old unattended flag name is refused (owner decision, merge step 3).

If it is in the environment at all, with any value, even empty, every read
of the unattended flag stops the program with an error naming
ASCENDER_UNATTENDED. It never fails open: the program does not go on as
attended. The error is a SystemExit, so no `except Exception` swallows it.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

from ascender import unattended
from ascender.investigation.runtime import unattended as runtime_flag

ROOT = Path(__file__).resolve().parents[1]
OLD = unattended.OLD_NAME
CASES = {"set": {OLD: "1"}, "empty": {OLD: ""}, "off-word": {OLD: "0"},
         "both, new on": {OLD: "1", unattended.ENV: "1"},
         "both, new off": {OLD: "", unattended.ENV: "0"}}


def test_the_old_name_is_groundworks():
    assert OLD == "INVESTIGATION_" + "UNATTENDED"
    assert OLD not in unattended.NAMES


@pytest.mark.parametrize("case", sorted(CASES))
def test_every_read_of_the_flag_stops(case):
    env = CASES[case]
    for read in (lambda: unattended.which(env), lambda: unattended.is_set(env),
                 lambda: unattended.refuse_if_set("a merge", env),
                 lambda: runtime_flag.check(runtime_flag.APPROVE, source="inbox", env=env),
                 lambda: runtime_flag.check(runtime_flag.LAUNCH, source="chat", env=env)):
        with pytest.raises(unattended.OldFlagName) as exc:
            read()
        assert isinstance(exc.value, SystemExit)
        assert not isinstance(exc.value, Exception)      # no `except Exception` hides it
        assert unattended.ENV in str(exc.value) and OLD in str(exc.value)


def test_it_reads_the_live_environment_too(monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    monkeypatch.setenv(OLD, "")
    with pytest.raises(unattended.OldFlagName):
        unattended.is_set()
    monkeypatch.delenv(OLD)
    assert unattended.is_set() is False


def test_without_it_nothing_changes():
    assert unattended.which({unattended.ENV: "1"}) == unattended.ENV
    assert unattended.which({}) is None


def _clean_env(**more):
    import os
    env = {k: v for k, v in os.environ.items()
           if k not in (OLD, unattended.ENV) and not k.startswith("COVERAGE_")}
    env.update(more)
    return env


@pytest.mark.parametrize("value", ["1", ""])
def test_a_program_stops_with_the_error(tmp_path, value):
    # The capture tool reads the flag first thing; it must stop (exit 1),
    # not go on. The address is a closed port on this machine.
    r = subprocess.run([sys.executable, "-m", "ascender.investigation.capture_prom",
                        "--study", str(tmp_path), "--capture-id", "c1",
                        "--url", "http://127.0.0.1:1", "--start", "2026-11-21T00:00:00Z",
                        "--end", "2026-11-21T00:10:00Z"],
                       cwd=ROOT, env=_clean_env(**{OLD: value}), capture_output=True,
                       text=True, stdin=subprocess.DEVNULL, timeout=120)
    assert r.returncode == 1, r.stderr
    assert f"use {unattended.ENV} instead" in r.stderr
    assert not (tmp_path / "telemetry").exists()


def test_the_ascender_cli_stops_with_the_error(tmp_path):
    ws = tmp_path / "ws"
    ws.mkdir()
    (ws / "cluster.yaml").write_text("cluster_id: c1\n")
    r = subprocess.run([sys.executable, "-c", "from ascender.cli import main; main()",
                        "inbox", "apply", "--workspace", str(ws)],
                       cwd=ROOT, env=_clean_env(**{OLD: ""}), capture_output=True,
                       text=True, stdin=subprocess.DEVNULL, timeout=120)
    assert r.returncode != 0, (r.stdout, r.stderr)
    assert f"use {unattended.ENV} instead" in r.stderr, (r.stdout, r.stderr)


def test_the_runtime_cli_stops_with_the_error(tmp_path):
    r = subprocess.run([sys.executable, "-m", "ascender.investigation.runtime",
                        "--db", str(tmp_path / "x.sqlite3"), "status", "inv-x"],
                       cwd=ROOT, env=_clean_env(**{OLD: "1"}), capture_output=True,
                       text=True, stdin=subprocess.DEVNULL, timeout=120)
    assert r.returncode == 1, (r.stdout, r.stderr)
    assert f"use {unattended.ENV} instead" in r.stderr
    assert not (tmp_path / "x.sqlite3").exists()

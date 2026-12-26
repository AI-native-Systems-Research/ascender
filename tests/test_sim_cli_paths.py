"""The `ascender sim` commands' refusals and output lines (ascender/sim/cli.py).

Each test parses a real `ascender sim ...` command line with the module's own
parser, then calls its handler in-process with the box it drives (twin,
traffic, check, prediction, recheck, install) faked. No BLIS binary runs and
no real workspace is read: the workspace is an empty folder under tmp_path.
"""
from __future__ import annotations

import argparse
import json
import signal

import pytest

from ascender.cases import holds, store
from ascender.investigation import _config
from ascender.sim import check as CK
from ascender.sim import cli
from ascender.sim import fields as FD
from ascender.sim import install as I
from ascender.sim import recheck as RC
from ascender.sim import traffic as TR
from ascender.sim import twin as T
from detectors.core import facts as core_facts

CASE = "F-1"


def _args(*argv):
    top = argparse.ArgumentParser()
    cli.add_parser(top.add_subparsers(dest="command"))
    return top.parse_args(["sim", *argv])


def _run(*argv):
    args = _args(*argv)
    return args.func(args)


@pytest.fixture
def refusals(monkeypatch):
    """Record the stuck steps a refusal asks for, instead of writing them."""
    seen = []

    def record(ws, case_id, command, text, *, by):
        seen.append((case_id, command, text))
        return None

    monkeypatch.setattr(holds, "record_refusal", record)
    return seen


@pytest.fixture
def no_root(monkeypatch):
    """A machine config with no blis_apparatus_root."""
    monkeypatch.setattr(_config, "load_machine_config", lambda: {})


# --- no workspace to be found ------------------------------------------------

@pytest.mark.parametrize("argv", [
    ("twin", "--case", CASE, "--day", "2026-01-02"),
    ("traffic", "--case", CASE, "--day", "2026-01-02"),
    ("check", "--case", CASE),
    ("prediction", "--case", CASE),
    ("recheck", "--show"),
])
def test_no_workspace_is_refused(monkeypatch, capsys, argv):
    def nowhere():
        raise core_facts.FactsError("no workspace here")

    monkeypatch.setattr(core_facts, "find_workspace", nowhere)
    assert _run(*argv) == 2
    assert "no workspace here" in capsys.readouterr().err


# --- no blis_apparatus_root and no --binary -----------------------------------

def test_twin_with_no_root_is_refused_and_recorded(tmp_path, monkeypatch, capsys,
                                                   refusals, no_root):
    monkeypatch.setattr(FD, "load_facts", lambda path=None: ({"fields": {}}, None))
    assert _run("twin", "--case", CASE, "--day", "2026-01-02",
                "--workspace", str(tmp_path)) == 2
    assert cli.NO_ROOT in capsys.readouterr().err
    assert refusals == [(CASE, "sim twin", cli.NO_ROOT)]


def test_check_with_no_root_is_refused_and_recorded(tmp_path, capsys, refusals, no_root):
    assert _run("check", "--case", CASE, "--workspace", str(tmp_path)) == 2
    assert cli.NO_ROOT in capsys.readouterr().err
    assert refusals == [(CASE, "sim check", cli.NO_ROOT)]


def test_recheck_with_no_root_is_refused(tmp_path, monkeypatch, capsys, no_root):
    monkeypatch.setattr(RC, "run", lambda *a, **k: pytest.fail("ran with no binary"))
    before = signal.getsignal(signal.SIGTERM)
    assert _run("recheck", "--workspace", str(tmp_path)) == 2
    assert cli.NO_ROOT in capsys.readouterr().err
    assert signal.getsignal(signal.SIGTERM) is before


# --- a refusal that can't be recorded ----------------------------------------

def test_refusal_not_recorded_keeps_the_outcome(tmp_path, monkeypatch, capsys):
    def no_traffic(*a, **k):
        raise TR.TrafficError("no series saved that day")

    def broken(*a, **k):
        raise OSError("disk full")

    monkeypatch.setattr(TR, "build", no_traffic)
    monkeypatch.setattr(holds, "record_refusal", broken)
    assert _run("traffic", "--case", CASE, "--day", "2026-01-02",
                "--workspace", str(tmp_path)) == 2
    err = capsys.readouterr().err
    assert "ascender sim traffic: no series saved that day" in err
    assert "(the refusal could not be recorded: disk full)" in err
    assert "recorded: finding" not in err


# --- sim install ---------------------------------------------------------------

def test_install_with_unreadable_machine_config_is_refused(monkeypatch, capsys):
    def bad():
        raise _config.ConfigError("line 3 is not YAML")

    monkeypatch.setattr(_config, "load_machine_config", bad)
    monkeypatch.setattr(I, "install", lambda *a, **k: pytest.fail("installed anyway"))
    assert _run("install") == I.REFUSED
    assert "ascender sim install: machine config: line 3 is not YAML" in capsys.readouterr().err


def test_install_with_failed_facts_step_says_so(tmp_path, monkeypatch, capsys):
    root = tmp_path / "blis"
    monkeypatch.setattr(_config, "load_machine_config",
                        lambda: {"blis_apparatus_root": str(root)})
    res = {"state": "installed", "notes": [], "binary": str(root / "blis"), "ref": "v1",
           "sha256": "ab" * 32, "platform": "linux-amd64", "pinned_by": "lock",
           "root": str(root), "facts": {"ok": False, "why": "blis --version failed"}}
    monkeypatch.setattr(I, "install", lambda *a, **k: res)
    assert _run("install") == I.COULD_NOT_RUN
    out = capsys.readouterr()
    assert "installed BLIS v1" in out.out
    assert "is not saved" not in out.out
    assert "BLIS facts: not made: blis --version failed" in out.err


# --- sim traffic -------------------------------------------------------------

def test_traffic_with_no_prefix_and_a_warning(tmp_path, monkeypatch, capsys):
    rec = {"pool_id": "pool-a", "day": "2026-01-02", "requests": 120.0,
           "span": {"start": "10:00", "end": "11:00", "windows": 12, "window_seconds": 300,
                    "from": {"what": "the problem's hours"}, "warm_up_minutes": 60,
                    "parts": [{"start": "10:00", "end": "11:00"}], "notes": []},
           "rate": {"metric": "requests_total", "over": "5m", "spread": 0},
           "sizes": {}, "prefix": {"why_none": "no prefix series saved"},
           "warning": "few requests", "format": {"run_with": "blis run ..."}}
    monkeypatch.setattr(TR, "build", lambda *a, **k: {"traffic": "traffic.json", "record": rec})
    assert _run("traffic", "--case", CASE, "--day", "2026-01-02",
                "--workspace", str(tmp_path)) == 0
    out = capsys.readouterr().out
    assert "  no shared prefix: no prefix series saved" in out
    assert "  warning: few requests" in out
    assert "parts:" not in out


# --- sim check ---------------------------------------------------------------

def test_check_with_nothing_scored_and_nobody_asked(tmp_path, monkeypatch, capsys):
    doc = {"pool_id": "pool-a", "day": "2026-01-02", "check_id": "c1", "case_id": CASE,
           "seeds": [1, 2], "speed": {"requests": 10, "seconds": 3.0},
           "windows": {"scored": 0, "warm_up": 2},
           "metrics": {"ttft": {"what": "time to first token", "level": None,
                                "why": "no measured series"}},
           "scores": {"level": None, "shape": None},
           "outcome": "not scored", "why": "nothing to compare",
           "known_gaps": ["prefix caching is not simulated"]}
    res = {"check": "check.json", "doc": doc, "asked": {"why": "no owner set"}}
    monkeypatch.setattr(CK, "run", lambda *a, **k: res)
    assert _run("check", "--case", CASE, "--binary", str(tmp_path / "blis"),
                "--workspace", str(tmp_path)) == 1
    out = capsys.readouterr().out
    assert "  time to first token: not scored (no measured series)" in out
    assert "scores:" not in out
    assert "  outcome: not scored: nothing to compare" in out
    assert "  nobody was asked: no owner set" in out


# --- sim prediction ----------------------------------------------------------

def test_prediction_that_cannot_be_checked(tmp_path, monkeypatch, capsys):
    pred = {"kept_on": "2026-01-02", "compare": "compare.json", "setting": "replicas",
            "checkable": False, "why": "the change is not live yet"}

    class Queue:
        def __init__(self, ws):
            assert ws == tmp_path

        def get(self, case_id):
            return {"prediction": pred}

    monkeypatch.setattr(store, "LocalWorkQueue", Queue)
    assert _run("prediction", "--case", CASE, "--workspace", str(tmp_path)) == 0
    out = capsys.readouterr().out
    assert f"prediction of {CASE} (kept on 2026-01-02, from compare.json)" in out
    assert "  change: replicas" in out
    assert "  not checked on the cluster: the change is not live yet" in out


# --- sim recheck -------------------------------------------------------------

def test_recheck_approve_json(tmp_path, monkeypatch, capsys):
    res = {"state": "recorded", "event": "e1", "summary": "s1"}
    monkeypatch.setattr(RC, "approve", lambda *a, **k: res)
    assert _run("recheck", "--approve", "ab12", "--who", "Avery", "--quote", "yes ab12",
                "--json", "--workspace", str(tmp_path)) == 0
    assert json.loads(capsys.readouterr().out) == res


def test_recheck_approve_already(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(RC, "approve", lambda *a, **k: {"state": "already", "event": "e1"})
    assert _run("recheck", "--approve", "ab12", "--who", "Avery", "--quote", "yes ab12",
                "--workspace", str(tmp_path)) == 0
    assert capsys.readouterr().out == "already said yes (event e1); nothing new was written\n"


def test_recheck_show_json(tmp_path, monkeypatch, capsys):
    gate = {"state": "waits", "why": "no recheck yet"}
    monkeypatch.setattr(RC, "gate", lambda ws: gate)
    monkeypatch.setattr(RC, "load_summary", lambda ws: None)
    monkeypatch.setattr(RC, "run", lambda *a, **k: pytest.fail("--show ran something"))
    assert _run("recheck", "--show", "--json", "--workspace", str(tmp_path)) == 0
    assert json.loads(capsys.readouterr().out) == {"gate": gate, "summary": None}


def test_recheck_with_nothing_to_show(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(RC, "run", lambda *a, **k: {"state": "nothing", "doc": None,
                                                    "why": "no kept twin to recheck"})
    assert _run("recheck", "--binary", str(tmp_path / "blis"),
                "--workspace", str(tmp_path)) == 0
    assert capsys.readouterr().out == "no kept twin to recheck\n"


def test_recheck_stopped_by_sigterm_stops_its_runner(tmp_path, monkeypatch, capsys):
    stops = []

    class Runner:
        def stop(self):
            stops.append(True)

    def run(ws, *, binary, timeout, state):
        state["runner"] = Runner()
        handler = signal.getsignal(signal.SIGTERM)
        handler(signal.SIGTERM, None)       # what a SIGTERM would call
        assert state["stopped"] is True
        return {"state": "stopped", "doc": None, "why": "stopped part way"}

    before = signal.getsignal(signal.SIGTERM)
    monkeypatch.setattr(RC, "run", run)
    assert _run("recheck", "--binary", str(tmp_path / "blis"), "--json",
                "--workspace", str(tmp_path)) == 1
    assert stops == [True]
    assert json.loads(capsys.readouterr().out)["state"] == "stopped"
    assert signal.getsignal(signal.SIGTERM) is before

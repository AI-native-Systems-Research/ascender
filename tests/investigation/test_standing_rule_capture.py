"""capture_prom.py unattended, under the owner's standing rule (findings
guide design, owner 2026-11-25, "Where each check changes": telemetry
capture).

Unattended, a read-only capture runs only while the standing rule is on for
the workspace whose runs/ it writes to, and only for a study inside that
workspace. Otherwise it is refused, exit 1, before anything is sent or
written, as before the rule. Attended, it is as it was.

Temp workspaces only (tests/phase3_fakes.write_workspace). Prometheus is a
stdlib http.server on 127.0.0.1 in this process (test_capture_prom's
FakeProm): no real Prometheus, no cluster, no network. The one program this
file starts is the capture script itself, waited on with a timeout.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest

from ascender import standing_rule as SR, unattended
from ascender.investigation import _config, capture_prom
from detectors.core import facts

import phase3_fakes as p3

from ._runtime_util import tool_argv
from .test_capture_prom import END, QUERIES, SCRIPT, START, FakeProm


@pytest.fixture
def ws(tmp_path: Path, monkeypatch) -> Path:
    w = p3.write_workspace(tmp_path / "ws")
    monkeypatch.setenv("ASCENDER_WORKSPACE", str(w))
    monkeypatch.setenv("INVESTIGATION_CONFIG_HOME", str(tmp_path / "cfg"))
    monkeypatch.setenv("GIT_CEILING_DIRECTORIES", str(tmp_path))
    monkeypatch.delenv("INVESTIGATION_SIZE_GUARD_BYTES", raising=False)
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    return w


@pytest.fixture
def flag(monkeypatch):
    monkeypatch.setenv(unattended.ENV, "1")


def _study(root: Path) -> Path:
    s = root / "cases" / "c-1" / "studies" / "c-1"
    s.mkdir(parents=True)
    return s


def _on(ws: Path) -> dict:
    return SR.turn_on(ws, who="Pat Owner", environ={})["event"]


def _capture(study: Path, url: str, cid: str = "c1") -> int:
    return capture_prom.main(["--study", str(study), "--capture-id", cid, "--url", url,
                              "--start", START, "--end", END, "--queries", str(QUERIES)])


def _cap(study: Path, cid: str = "c1") -> dict:
    return json.loads((study / "telemetry" / cid / "capture.json").read_text())


def _refused(capsys, rc: int, study: Path, prom: FakeProm) -> str:
    err = capsys.readouterr().err
    assert rc == 1, err
    assert "refused" in err and "unattended" in err, err
    assert prom.seen == [], "a refused capture sends nothing"
    assert not (study / "telemetry").exists(), "a refused capture writes nothing"
    return err


def test_unattended_rule_off_is_refused(ws, flag, capsys):
    study = _study(ws)
    with FakeProm() as p:
        rc = _capture(study, p.url)
        err = _refused(capsys, rc, study, p)
    assert "standing rule" in err and "off" in err


def test_unattended_rule_on_study_inside_the_workspace_runs(ws, flag, capsys):
    ev = _on(ws)
    study = _study(ws)
    with FakeProm() as p:
        rc = _capture(study, p.url)
        out = capsys.readouterr()
        assert rc == 0, out.err
        assert p.seen, "the capture asked the local fake"
    assert "standing rule" in out.out and ev["event_id"] in out.out
    cap = _cap(study)
    rec = cap["standing_rule"]
    # The record names the event that turned the rule on, and who did.
    assert rec["source"] == SR.SOURCE == "standing-rule"
    assert rec["who"] == SR.WHO and rec["step"] == SR.CAPTURE
    assert rec["rule_event"] == ev["event_id"] and rec["rule_by"] == "Pat Owner"
    assert rec["rule_on_at"] == ev["at"]
    assert rec["workspace"] == str(ws.resolve())
    assert set(cap["queries"]) == {"running", "nothing"}


def test_unattended_rule_on_study_outside_the_workspace_is_refused(ws, flag, tmp_path,
                                                                    capsys):
    _on(ws)
    study = _study(tmp_path / "elsewhere")
    with FakeProm() as p:
        rc = _capture(study, p.url)
        err = _refused(capsys, rc, study, p)
    assert "not inside the workspace" in err


def test_unattended_rule_on_a_link_out_of_the_workspace_is_refused(ws, flag, tmp_path,
                                                                    capsys):
    _on(ws)
    real = _study(tmp_path / "elsewhere")
    link = ws / "cases" / "linked"
    link.parent.mkdir(parents=True, exist_ok=True)
    link.symlink_to(real, target_is_directory=True)
    with FakeProm() as p:
        rc = _capture(link, p.url)
        err = _refused(capsys, rc, real, p)
    assert "not inside the workspace" in err


def test_unattended_rule_turned_on_then_off_is_refused_again(ws, flag, capsys):
    _on(ws)
    study = _study(ws)
    with FakeProm() as p:
        assert _capture(study, p.url, cid="first") == 0
    capsys.readouterr()
    SR.turn_off(ws, who="Pat Owner", environ={})
    with FakeProm() as p:
        rc = _capture(study, p.url, cid="second")
        err = capsys.readouterr().err
        assert rc == 1 and "refused" in err and "off" in err, err
        assert p.seen == []
    assert not (study / "telemetry" / "second").exists()


def test_unattended_no_workspace_can_be_told_is_refused(ws, flag, tmp_path, monkeypatch,
                                                         capsys):
    _on(ws)                                   # on somewhere, but no workspace is named
    monkeypatch.delenv("ASCENDER_WORKSPACE")
    empty = tmp_path / "no-workspaces"
    empty.mkdir()
    monkeypatch.setattr(facts, "WORKSPACES_HOME", empty)
    assert capture_prom.rule_workspace() is None
    study = _study(ws)
    with FakeProm() as p:
        rc = _capture(study, p.url)
        err = _refused(capsys, rc, study, p)
    assert "can't be told" in err


def test_unattended_the_rule_asked_is_the_in_process_workspace(ws, flag, tmp_path, capsys):
    """runs_root() names the in-process workspace before the environment:
    the rule asked is that workspace's, the one this capture writes to."""
    other = p3.write_workspace(tmp_path / "other")
    _on(other)                                # ASCENDER_WORKSPACE (ws) has it off
    study = _study(other)
    with _config.workspace(other), FakeProm() as p:
        rc = _capture(study, p.url)
        assert rc == 0, capsys.readouterr().err
    assert _cap(study)["standing_rule"]["workspace"] == str(other.resolve())
    with FakeProm() as p:                     # outside the block: ws's rule, off
        rc = _capture(study, p.url, cid="c2")
        assert rc == 1 and p.seen == []


def test_unattended_rule_on_runs_dir_outside_the_workspace_is_refused(ws, flag, tmp_path,
                                                                      monkeypatch, capsys):
    """A large capture's bulk moves to the study's runs dir. Under the rule
    that dir must be in the workspace too: refused before anything is sent."""
    _on(ws)
    study = _study(ws)
    target = tmp_path / "checkout"
    target.mkdir()
    (study / "study.json").write_text(json.dumps({
        "schema": "investigation.study/v1", "name": "c-1",
        "target": {"repo_name": "demo", "path": str(target)},
        "runs_dir": str(tmp_path / "runs-elsewhere" / "c-1")}))
    monkeypatch.setenv("INVESTIGATION_SIZE_GUARD_BYTES", "10")
    with FakeProm() as p:
        rc = _capture(study, p.url)
        err = capsys.readouterr().err
        assert rc == 1 and "runs dir" in err and "not inside the workspace" in err, err
        assert p.seen == []
    assert not (study / "telemetry").exists()
    assert not (tmp_path / "runs-elsewhere").exists()


@pytest.mark.parametrize("rule_on", [False, True])
def test_attended_is_never_refused_and_records_the_rule_only_when_it_covered_it(
        ws, tmp_path, capsys, rule_on):
    """Attended, a study anywhere runs, as before. With the rule on and the
    study inside its workspace, the skill asks no separate go, so
    capture.json records the rule's approval, marked attended (final check,
    question (ci)). Rule off, or a study outside: nothing about the rule."""
    if rule_on:
        on = _on(ws)
    for i, study in enumerate((_study(ws), _study(tmp_path / f"elsewhere-{rule_on}"))):
        with FakeProm() as p:
            rc = _capture(study, p.url)
            out = capsys.readouterr()
            assert rc == 0, out.err
            assert p.seen
        if rule_on and i == 0:
            assert "attended, under the owner's standing rule" in out.out
            rec = _cap(study)["standing_rule"]
            assert rec["attended"] is True and rec["source"] == SR.SOURCE
            assert rec["rule_event"] == on["event_id"]
        else:
            assert "standing rule" not in out.out
            assert "standing_rule" not in _cap(study)


def test_the_program_under_the_rule_and_without_it(ws, tmp_path):
    """The script run as a program, as a scheduled session runs it: the flag
    and the workspace come from its environment."""
    study = _study(ws)
    env = {**os.environ, unattended.ENV: "1"}

    def run(cid: str, url: str) -> subprocess.CompletedProcess:
        return subprocess.run([*tool_argv(SCRIPT), "--study", str(study), "--capture-id", cid,
                               "--url", url, "--start", START, "--end", END,
                               "--queries", str(QUERIES)],
                              capture_output=True, text=True, env=env,
                              stdin=subprocess.DEVNULL, timeout=60)
    with FakeProm() as p:
        r = run("off", p.url)
        assert r.returncode == 1 and "refused" in r.stderr, r.stderr
        assert p.seen == []
        _on(ws)
        r = run("on", p.url)
        assert r.returncode == 0, r.stderr
        assert p.seen
    assert not (study / "telemetry" / "off").exists()
    assert _cap(study, "on")["standing_rule"]["rule_by"] == "Pat Owner"

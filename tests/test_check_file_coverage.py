"""The per-file coverage floor (scripts/check_file_coverage.py, issue #65).

The total floor can pass while one file sits far below it. The check reads a
`coverage json` report and fails, naming each file, when any file is under
[file_floor] fail_under in .coveragerc. Every report here is made up in a
temp folder; one test makes a real report from a tiny made-up module.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "check_file_coverage.py"


def _load():
    spec = importlib.util.spec_from_file_location("check_file_coverage", SCRIPT)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


chk = _load()


def _rc(tmp_path: Path, body: str) -> Path:
    p = tmp_path / "rc"
    p.write_text(body, encoding="utf-8")
    return p


def _report(tmp_path: Path, pcts: dict[str, str]) -> Path:
    p = tmp_path / "coverage.json"
    p.write_text(json.dumps({"files": {
        n: {"summary": {"percent_covered": float(v), "percent_covered_display": v}}
        for n, v in pcts.items()}}), encoding="utf-8")
    return p


# --- the floor ---------------------------------------------------------------

def test_the_repo_floor_is_real_and_not_above_the_total():
    floor = chk.floor_from(ROOT / ".coveragerc")
    import configparser
    cp = configparser.ConfigParser()
    cp.read(ROOT / ".coveragerc", encoding="utf-8")
    assert 50 <= floor <= cp["report"].getfloat("fail_under")


@pytest.mark.parametrize("body, says", [
    ("[report]\nfail_under = 88\n", "no [file_floor] section"),
    ("[file_floor]\n", "missing or not a number"),
    ("[file_floor]\nfail_under = most\n", "missing or not a number"),
    ("not ini at all", "missing or not a number"),
])
def test_a_floor_that_cannot_be_read_is_refused(tmp_path, body, says):
    with pytest.raises(chk.Unreadable, match=says.replace("[", r"\[").replace("]", r"\]")):
        chk.floor_from(_rc(tmp_path, body))


def test_a_missing_config_is_refused(tmp_path):
    with pytest.raises(chk.Unreadable, match="not found"):
        chk.floor_from(tmp_path / "nope")


# --- the report --------------------------------------------------------------

def test_each_file_reads_as_the_report_prints_it(tmp_path):
    rep = _report(tmp_path, {"a.py": "64", "b.py": "100"})
    assert chk.percents(rep) == {"a.py": 64.0, "b.py": 100.0}


@pytest.mark.parametrize("text, says", [
    ("{not json", "not a coverage json report"),
    ('{"totals": {}}', "not a coverage json report"),
    ('{"files": {"a.py": {"summary": {}}}}', "not a coverage json report"),
    ('{"files": []}', "not a coverage json report"),
    ('{"files": {}}', "no files in the report"),
])
def test_a_report_that_cannot_be_read_is_refused(tmp_path, text, says):
    p = tmp_path / "coverage.json"
    p.write_text(text, encoding="utf-8")
    with pytest.raises(chk.Unreadable, match=says):
        chk.percents(p)


def test_a_missing_report_is_refused(tmp_path):
    with pytest.raises(chk.Unreadable, match="not found"):
        chk.percents(tmp_path / "coverage.json")


# --- the check ---------------------------------------------------------------

def test_files_under_the_floor_come_lowest_first_and_at_the_floor_passes():
    pcts = {"c.py": 64.0, "a.py": 50.0, "b.py": 64.0, "d.py": 65.0, "e.py": 99.0}
    assert chk.under(pcts, 65) == [("a.py", 50.0), ("b.py", 64.0), ("c.py", 64.0)]
    assert chk.under(pcts, 50) == []


def test_main_passes_and_names_the_lowest_file(tmp_path, capsys):
    rc = _rc(tmp_path, "[file_floor]\nfail_under = 65\n")
    rep = _report(tmp_path, {"pkg/low.py": "67", "pkg/high.py": "98"})
    assert chk.main([str(rep), "--rcfile", str(rc)]) == 0
    out = capsys.readouterr().out
    assert "floor 65%: every file meets it" in out and "pkg/low.py 67%" in out


def test_main_fails_and_names_every_file_under_the_floor(tmp_path, capsys):
    rc = _rc(tmp_path, "[file_floor]\nfail_under = 65\n")
    rep = _report(tmp_path, {"pkg/a.py": "40", "pkg/bb.py": "64", "pkg/ok.py": "65"})
    assert chk.main([str(rep), "--rcfile", str(rc)]) == 1
    out = capsys.readouterr().out
    assert "floor 65%: 2 file(s) under it" in out
    assert out.index("pkg/a.py") < out.index("pkg/bb.py")
    assert "40%" in out and "64%" in out and "pkg/ok.py" not in out


def test_main_exits_2_when_it_cannot_check(tmp_path, capsys):
    rc = _rc(tmp_path, "[report]\nfail_under = 88\n")
    rep = _report(tmp_path, {"a.py": "10"})
    assert chk.main([str(rep), "--rcfile", str(rc)]) == 2
    err = capsys.readouterr().err
    assert "cannot check" in err and "no [file_floor] section" in err


# --- end to end, on a real coverage json report ------------------------------

MODULE = """\
def used(x):
    if x:
        return 1
    return 2


def unused():
    return 3


used(True)
"""


def test_a_real_report_is_checked_with_the_number_coverage_report_prints(tmp_path):
    (tmp_path / "mod.py").write_text(MODULE, encoding="utf-8")
    rc = _rc(tmp_path, "[run]\nbranch = true\n\n[file_floor]\nfail_under = 100\n")
    # A clean child: none of the outer run's COVERAGE_* settings.
    env = {k: v for k, v in os.environ.items() if not k.startswith("COVERAGE_")}

    def cov(*args):
        return subprocess.run([sys.executable, "-m", "coverage", *args, f"--rcfile={rc}"],
                              cwd=tmp_path, env=env, capture_output=True, text=True,
                              check=True, timeout=120).stdout

    cov("run", "mod.py")
    printed = cov("report").splitlines()[-1].split()[-1]          # e.g. "71%"
    cov("json", "-q", "-o", "coverage.json")
    pcts = chk.percents(tmp_path / "coverage.json")
    assert pcts == {"mod.py": float(printed.rstrip("%"))}
    assert 0 < pcts["mod.py"] < 100

    run = subprocess.run([sys.executable, str(SCRIPT), "coverage.json", "--rcfile", str(rc)],
                         cwd=tmp_path, env=env, capture_output=True, text=True, timeout=60)
    assert run.returncode == 1 and "mod.py" in run.stdout and printed in run.stdout

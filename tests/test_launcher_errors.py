"""How launcher.run reads the runtime's answer when it is not a plain yes.

The runtime here is a small script made in tmp_path: it prints JSON, or
refuses (exit 1), or fails (exit 2), or never answers. Each case must reach
the caller as the right error, with what the runtime said. Nothing real is
started; a test that times out stops only its own child, through
subprocess.run.
"""
from __future__ import annotations

import sys
from pathlib import Path

import pytest

from ascender import launcher

FAKE = '''\
import json, os, sys, time
mode = os.environ["FAKE_RUNTIME_MODE"]
if mode == "ok":
    print(json.dumps({"argv": sys.argv[1:],
                      "workspace": os.environ.get("ASCENDER_WORKSPACE")}))
elif mode == "refuse":
    print("study is not approved", file=sys.stderr)
    sys.exit(1)
elif mode == "refuse-quiet":
    sys.exit(1)
elif mode == "crash":
    print("something broke", file=sys.stderr)
    sys.exit(2)
elif mode == "crash-stdout":
    print("broke on stdout")
    sys.exit(3)
elif mode == "hang":
    time.sleep(30)
'''


@pytest.fixture
def fake_cli(tmp_path: Path) -> Path:
    path = tmp_path / "fake_runtime.py"
    path.write_text(FAKE)
    return path


def _run(fake_cli: Path, tmp_path: Path, mode: str, **kw):
    return launcher.run(tmp_path / "study", "status", "inv-1",
                        environ={"FAKE_RUNTIME_MODE": mode},
                        runtime_cli=fake_cli, python=sys.executable, **kw)


def test_ok_reads_json_and_passes_study_command_and_id(fake_cli, tmp_path):
    out = _run(fake_cli, tmp_path, "ok", workspace=tmp_path / "ws")
    assert out["argv"] == ["--study", str(tmp_path / "study"), "status", "inv-1"]
    assert out["workspace"] == str(tmp_path / "ws")


def test_no_workspace_leaves_the_environment_without_one(fake_cli, tmp_path):
    out = _run(fake_cli, tmp_path, "ok")
    assert out["workspace"] is None


def test_exit_1_is_a_refusal_with_the_runtime_text(fake_cli, tmp_path):
    with pytest.raises(launcher.Refused) as err:
        _run(fake_cli, tmp_path, "refuse")
    assert "study is not approved" in err.value.text
    assert str(err.value) == "runtime status: study is not approved"


def test_a_silent_refusal_still_says_refused(fake_cli, tmp_path):
    with pytest.raises(launcher.Refused) as err:
        _run(fake_cli, tmp_path, "refuse-quiet")
    assert str(err.value) == "runtime status: refused"


def test_other_exit_codes_are_tool_errors_not_refusals(fake_cli, tmp_path):
    with pytest.raises(launcher.ToolError) as err:
        _run(fake_cli, tmp_path, "crash")
    assert not isinstance(err.value, launcher.Refused)
    assert str(err.value) == "runtime status exited 2: something broke"


def test_a_failure_with_only_stdout_reports_stdout(fake_cli, tmp_path):
    with pytest.raises(launcher.ToolError, match=r"exited 3: broke on stdout$"):
        _run(fake_cli, tmp_path, "crash-stdout")


def test_no_answer_in_time_is_a_tool_error(fake_cli, tmp_path, monkeypatch):
    monkeypatch.setattr(launcher, "TIMEOUT_S", 0.5)
    with pytest.raises(launcher.ToolError) as err:
        _run(fake_cli, tmp_path, "hang")
    assert not isinstance(err.value, launcher.Refused)
    assert str(err.value) == "runtime status: no answer in 0.5 s"
    assert err.value.__suppress_context__


def test_refused_is_a_tool_error():
    # Callers that catch ToolError also catch a refusal.
    assert issubclass(launcher.Refused, launcher.ToolError)

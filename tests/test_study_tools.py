"""ascender/study_tools.py: every in-process call keeps what running the
tool as a program gave (merge step 4 review).

- the old flag name stops the call first, when it is in the environ the
  tools were given (not only in this process's environment);
- an error the tool did not expect is a refusal, as the program's exit 1;
- run output and an old study's runtime DB are the tools' workspace's,
  whatever this process's ASCENDER_WORKSPACE says.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from ascender import study_tools, unattended
from ascender.investigation import _config


def test_the_old_flag_name_in_the_given_environ_stops_every_call(tmp_path):
    tools = study_tools.StudyTools(workspace=tmp_path,
                                   environ={unattended.OLD_NAME: ""})
    for call in (lambda: tools.study_state(tmp_path),
                 lambda: tools.sim_check("max_num_seqs"),
                 lambda: tools.go_card(tmp_path, "plan", tmp_path / "plan.md",
                                       inbox=tmp_path / "inbox", header={}),
                 lambda: tools.approve_launch(tmp_path, "prep-x", source="inbox"),
                 lambda: tools.approvals(tmp_path),
                 lambda: tools.launch(tmp_path, "prep-x")):
        with pytest.raises(unattended.OldFlagName):
            call()
    assert not (tmp_path / "inbox").exists()


def test_an_unexpected_error_is_a_refusal(tmp_path, monkeypatch):
    from ascender.investigation import study_status as SS

    def boom(study):
        raise KeyError("state")
    monkeypatch.setattr(SS, "read", boom)
    tools = study_tools.StudyTools(workspace=tmp_path, environ={})
    with pytest.raises(study_tools.Refused, match="KeyError"):
        tools.study_state(tmp_path)


def test_the_tools_workspace_holds_the_runs_whatever_the_environment(tmp_path,
                                                                      monkeypatch):
    monkeypatch.setenv("ASCENDER_WORKSPACE", str(tmp_path / "another-ws"))
    seen = {}
    tools = study_tools.StudyTools(workspace=tmp_path / "ws", environ={})

    def spy(self, study):
        seen["runs"] = _config.runs_root()
        return {}
    monkeypatch.setattr(study_tools.StudyTools, "study_state",
                        study_tools._tool_call(spy))
    tools.study_state(tmp_path)
    assert seen["runs"] == tmp_path / "ws" / "runs"
    assert _config.runs_root() == tmp_path / "another-ws" / "runs"   # only inside the call


def test_an_old_studys_go_is_recorded_in_the_cases_workspace(tmp_path, monkeypatch):
    """An old study (no study.json, inside a checkout) finds its runtime DB
    in the case's workspace's runs/, for the go record too, even when this
    process's environment names another workspace."""
    import subprocess

    from ascender.investigation.runtime import goes, gocheck as G
    from ascender.seams import approvals as approvals_mod
    repo = tmp_path / "router"
    study = repo / "investigations" / "s-old"
    study.mkdir(parents=True)
    subprocess.run(["git", "init", "-q", str(repo)], check=True)
    plan = study / "plan.md"
    plan.write_text("# Plan for case c-old\n")
    ws_a, ws_b = tmp_path / "ws-a", tmp_path / "ws-b"
    with _config.workspace(ws_a):
        runs = _config.runs_dir(_config.repo_name(repo.resolve()), "s-old")
    runs.mkdir(parents=True)                      # the old study's runs, in A
    monkeypatch.setenv("ASCENDER_WORKSPACE", str(ws_b))
    monkeypatch.delenv(unattended.ENV, raising=False)
    appr = approvals_mod.local(ws_a, environ={})
    case = {"case_id": "c-old", "cluster_id": "c1", "pool_id": "p1"}
    code = G.subject("plan", plan).code
    facts = appr.check_go(case, study, "plan", plan, quote=f"go {code}", who="Avery")
    appr.use_go(case, facts, for_what="plan approval of c-old")
    assert (runs / ".runtime" / "runtime.sqlite3").is_file()
    assert not (ws_b / "runs").exists()
    with _config.workspace(ws_a):
        assert [g["case_id"] for g in goes.list_used(study)] == ["c-old"]
    with pytest.raises(approvals_mod.ApprovalError, match="already used"):
        appr.check_go(case, study, "plan", plan, quote=f"go {code}", who="Avery")

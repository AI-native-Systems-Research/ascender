"""ascender/study_tools.py: how each call says no.

A caller tells the two apart: `Refused` is the tool saying no (the program's
exit 1, `.text` is what it said), and a plain `ToolError` is the call that
can't be made as asked. ascender/cases/rung3.py, for one, turns only a
`Refused` from rung3_prepare into a Rung3Error. These tests pin which one
each call raises, and that nothing is written when a call stops early.
"""
from __future__ import annotations

import pytest

from ascender import checkouts, study_tools
from ascender.investigation import (
    _config,
    _study,
    finalize_answer as FA,
    new_study as NS,
    sim2real_handoff as H,
    sim_check as SC,
    study_status as SS,
)


@pytest.fixture
def tools(tmp_path):
    return study_tools.StudyTools(workspace=tmp_path / "ws", environ={})


def _raise(exc):
    def fn(*a, **kw):
        raise exc
    return fn


def _no_refusal(excinfo):
    assert not isinstance(excinfo.value, study_tools.Refused), excinfo.value


# -- study files ------------------------------------------------------------ #

@pytest.mark.parametrize("exc", [NS.StudyError("slug taken"),
                                 _config.ConfigError("no runs root"),
                                 OSError("disk full")])
def test_new_study_errors_are_tool_errors(tools, tmp_path, monkeypatch, exc):
    monkeypatch.setattr(NS, "scaffold_outside", _raise(exc))
    with pytest.raises(study_tools.ToolError, match=r"^new_study: ") as ei:
        tools.new_study(slug="s", location=tmp_path, target=tmp_path, question="q")
    _no_refusal(ei)
    assert str(exc) in str(ei.value)


def test_new_study_gives_the_study_folder(tools, tmp_path, monkeypatch):
    seen = {}
    monkeypatch.setattr(NS, "scaffold_outside",
                        lambda *a, **kw: seen.update(runs_root=kw["runs_root"]))
    assert tools.new_study(slug="s", location=tmp_path, target=tmp_path,
                           question="q") == tmp_path / "s"
    assert seen["runs_root"] == tmp_path / "ws" / "runs"


def test_study_state_of_a_missing_folder_is_a_tool_error(tools, tmp_path):
    with pytest.raises(study_tools.ToolError, match="is not a directory") as ei:
        tools.study_state(tmp_path / "nope")
    _no_refusal(ei)


@pytest.mark.parametrize("code,refused", [(1, True), (2, False)])
def test_a_status_error_is_a_refusal_only_with_code_1(tools, tmp_path, monkeypatch,
                                                      code, refused):
    monkeypatch.setattr(SS, "read", _raise(SS.StatusError("bad state file", code)))
    with pytest.raises(study_tools.ToolError, match="study_status: bad state file") as ei:
        tools.study_state(tmp_path)
    assert isinstance(ei.value, study_tools.Refused) is refused


def test_set_study_state_refuses_an_unknown_state_before_moving(tools, tmp_path,
                                                                monkeypatch):
    monkeypatch.setattr(SS, "move", _raise(AssertionError("moved")))
    with pytest.raises(study_tools.ToolError, match="'sleeping' is not a study state") as ei:
        tools.set_study_state(tmp_path, "sleeping")
    _no_refusal(ei)


def test_set_study_state_on_a_missing_folder_is_a_tool_error(tools, tmp_path,
                                                             monkeypatch):
    monkeypatch.setattr(SS, "move", _raise(AssertionError("moved")))
    with pytest.raises(study_tools.ToolError, match="is not a directory") as ei:
        tools.set_study_state(tmp_path / "nope", "running")
    _no_refusal(ei)


@pytest.mark.parametrize("code,refused", [(1, True), (3, False)])
def test_set_study_state_status_errors(tools, tmp_path, monkeypatch, code, refused):
    monkeypatch.setattr(SS, "move", _raise(SS.StatusError("not from here", code)))
    with pytest.raises(study_tools.ToolError, match="not from here") as ei:
        tools.set_study_state(tmp_path, "running")
    assert isinstance(ei.value, study_tools.Refused) is refused


def test_set_study_state_passes_empty_reason_and_by_as_none(tools, tmp_path,
                                                            monkeypatch):
    seen = {}
    monkeypatch.setattr(SS, "move", lambda sp, st, **kw: seen.update(kw, state=st))
    tools.set_study_state(tmp_path, "running", reason="", by="")
    assert seen == {"state": "running", "reason": None, "by": None}


def test_hand_score_without_the_table_is_a_refusal(tools, tmp_path):
    with pytest.raises(study_tools.Refused, match="hand_score: no .*hand-score.md"):
        tools.hand_score(tmp_path, by="Avery")
    assert not (tmp_path / "hand-score.json").exists()


@pytest.mark.parametrize("exc", [_study.StudyFileError("study.json is not JSON"),
                                 OSError("unreadable")])
def test_hand_score_study_file_and_os_errors_are_refusals(tools, tmp_path, monkeypatch,
                                                          exc):
    from ascender.investigation import hand_score as HS
    (tmp_path / "hand-score.md").write_text("| a | b |\n", encoding="utf-8")
    monkeypatch.setattr(HS, "parse_md", lambda text: [])
    monkeypatch.setattr(_study, "resolve", _raise(exc))
    with pytest.raises(study_tools.Refused, match=str(exc)):
        tools.hand_score(tmp_path, by="Avery")
    assert not (tmp_path / "hand-score.json").exists()


# -- read only ---------------------------------------------------------------- #

@pytest.mark.parametrize("setting", ["", "   "])
def test_sim_check_of_an_empty_setting_is_a_tool_error(tools, setting):
    with pytest.raises(study_tools.ToolError, match="the setting is empty") as ei:
        tools.sim_check(setting)
    _no_refusal(ei)


def test_sim_check_reads_the_facts_named_in_the_given_environ(tmp_path, monkeypatch):
    from blis_fakes import write_facts
    monkeypatch.delenv(SC.FACTS_ENV, raising=False)
    p = write_facts(tmp_path / "facts.json")
    t = study_tools.StudyTools(workspace=tmp_path, environ={SC.FACTS_ENV: str(p)})
    out = t.sim_check("--max-num-seqs", value=4)
    assert (out["answer"], out["field"]) == ("yes", "max_num_seqs")
    assert out["warnings"]
    assert t.sim_check("MADE_UP_PROVEN_ENV")["answer"] == "no effect"
    # A router setting with no twin waits for the twin; no binary is looked for.
    out = t.sim_check("flowControl.maxRequests")
    assert out["answer"] == "not established" and SC.TWIN_LATER in out["why"]


@pytest.mark.parametrize("how", ["missing", "another binary"])
def test_sim_check_with_missing_or_stale_facts_is_a_tool_error(tmp_path, how):
    """A setup gap is no answer: the exits refuse on it, and never take it
    for "the simulator can't model it"."""
    from blis_fakes import write_facts
    p = (tmp_path / "missing.json" if how == "missing"
         else write_facts(tmp_path / "facts.json", sha256="0" * 64))
    t = study_tools.StudyTools(workspace=tmp_path, environ={SC.FACTS_ENV: str(p)})
    with pytest.raises(study_tools.ToolError, match="ascender sim facts") as ei:
        t.sim_check("max_num_seqs")
    _no_refusal(ei)


def test_safe_to_remove_cant_tell_is_a_tool_error(tools, tmp_path, monkeypatch):
    monkeypatch.setattr(checkouts, "safe_to_remove",
                        _raise(checkouts.CantTell("the runtime DB is locked")))
    with pytest.raises(study_tools.ToolError,
                       match="can't be told: the runtime DB is locked") as ei:
        tools.safe_to_remove(tmp_path, [tmp_path / "s"])
    _no_refusal(ei)


# -- answers -------------------------------------------------------------------- #

def test_finalize_refused_is_a_refusal(tools, tmp_path, monkeypatch):
    monkeypatch.setattr(FA, "finalize", _raise(FA.Refused("no recorded go")))
    with pytest.raises(study_tools.Refused, match="finalize_answer: no recorded go") as ei:
        tools.finalize(tmp_path)
    assert ei.value.text == "no recorded go"


@pytest.mark.parametrize("code,refused", [(1, True), (2, False)])
def test_finalize_status_errors(tools, tmp_path, monkeypatch, code, refused):
    monkeypatch.setattr(FA, "finalize", _raise(SS.StatusError("state is running", code)))
    with pytest.raises(study_tools.ToolError, match="study_status: state is running") as ei:
        tools.finalize(tmp_path)
    assert isinstance(ei.value, study_tools.Refused) is refused


# -- rung 3 ----------------------------------------------------------------------- #

RUNG3 = [
    ("rung3_check", "check_case", "sim2real_handoff check",
     lambda t, p: t.rung3_check(p, p / "objective.yaml")),
    ("rung3_prepare", "prepare", "sim2real_handoff prepare",
     lambda t, p: t.rung3_prepare(p, p / "objective.yaml", name="alg", image="img:1")),
    ("rung3_show", "show", "sim2real_handoff show",
     lambda t, p: t.rung3_show(p)),
]


@pytest.mark.parametrize("exc", [H.Refused("no evidence"),
                                 _study.StudyFileError("no evidence")])
@pytest.mark.parametrize("name,attr,what,call", RUNG3, ids=[r[0] for r in RUNG3])
def test_rung3_errors_are_refusals(tools, tmp_path, monkeypatch, name, attr, what, call,
                                   exc):
    monkeypatch.setattr(H, attr, _raise(exc))
    with pytest.raises(study_tools.Refused, match=f"^{what}: no evidence$") as ei:
        call(tools, tmp_path)
    assert ei.value.text == "no evidence"


def test_rung3_check_is_enough_only_with_no_problems(tools, tmp_path, monkeypatch):
    monkeypatch.setattr(H, "check_case", lambda sp, obj: {"a": [], "b": []})
    assert tools.rung3_check(tmp_path, tmp_path / "o.yaml") == {
        "enough": True, "checks": {"a": [], "b": []}}
    monkeypatch.setattr(H, "check_case", lambda sp, obj: {"a": [], "b": ["stale"]})
    assert tools.rung3_check(tmp_path, tmp_path / "o.yaml")["enough"] is False


def test_rung3_show_gives_what_the_handoff_shows(tools, tmp_path, monkeypatch):
    monkeypatch.setattr(H, "show", lambda sp: {"study": sp.name})
    assert tools.rung3_show(tmp_path) == {"study": tmp_path.name}


# -- the runtime ---------------------------------------------------------------- #

def test_approve_under_the_rule_without_a_workspace_is_a_tool_error(tmp_path):
    t = study_tools.StudyTools(environ={})
    with pytest.raises(study_tools.ToolError, match="the workspace is not known") as ei:
        t.approve_launch_under_rule(tmp_path, "prep-x", estimate_text="1 GPU-hour")
    _no_refusal(ei)

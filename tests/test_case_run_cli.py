"""The case CLI's own logic (ascender/cases/run_cli.py), apart from the
stages it calls: how `_run` turns each kind of refusal into an exit code and
a printed line, when it records a step-stopped or "nothing changed" event
(and that recording never changes the outcome), and the option checks the
CLI makes itself before any stage runs."""
from __future__ import annotations

import argparse

import pytest

from ascender import github, unattended
from ascender.cases import apply as apply_mod, holds, run_cli, stages
from ascender.cli import main as cli_main


@pytest.fixture
def ws(tmp_path):
    d = tmp_path / "ws"
    d.mkdir()
    return d


class Holds:
    """Stands in for holds' readers and recorders, and says what it was asked."""

    def __init__(self, monkeypatch, *, before=(3, "abc"), refusal=None, no_change=None):
        self.calls = []
        self.before, self.refusal, self.no_change = before, refusal, no_change
        monkeypatch.setattr(holds, "before_step", self._before_step)
        monkeypatch.setattr(holds, "record_refusal", self._record_refusal)
        monkeypatch.setattr(holds, "record_no_change", self._record_no_change)

    @staticmethod
    def _give(what):
        if isinstance(what, Exception):
            raise what
        return what

    def _before_step(self, ws, case_id):
        self.calls.append(("before", case_id))
        return self.before

    def _record_refusal(self, ws, case_id, step, text, *, by):
        self.calls.append(("refusal", case_id, step, text, by))
        return self._give(self.refusal)

    def _record_no_change(self, ws, case_id, step, before, *, by):
        self.calls.append(("no_change", case_id, step, before, by))
        return self._give(self.no_change)

    def kinds(self):
        return [c[0] for c in self.calls]


def _args(ws, **kw):
    return argparse.Namespace(workspace=str(ws), case_id="c1", by="Avery", **kw)


def _raises(exc):
    def fn(ws, a):
        raise exc
    return fn


# --------------------------------------------------------------------------- #
# _run: exit codes and what is recorded


def test_no_workspace_is_exit_2_and_runs_nothing(tmp_path, monkeypatch, capsys):
    from detectors.core import facts
    monkeypatch.delenv(facts.WORKSPACE_ENV, raising=False)
    monkeypatch.setattr(facts, "WORKSPACES_HOME", tmp_path / "no-workspaces")
    ran = []
    a = argparse.Namespace(workspace=None, case_id="c1")
    assert run_cli._run(lambda ws, a: ran.append(ws), a, "open") == 2
    assert ran == []
    assert "ascender record:" in capsys.readouterr().err


def test_an_unattended_refusal_is_exit_2_and_never_recorded(ws, monkeypatch, capsys):
    h = Holds(monkeypatch)
    rc = run_cli._run(_raises(unattended.Refused("a person must choose")), _args(ws), "open")
    assert rc == 2
    assert capsys.readouterr().out.strip() == "REFUSED: a person must choose"
    assert "refusal" not in h.kinds()


def test_a_github_permission_refusal_is_exit_1_and_never_recorded(ws, monkeypatch, capsys):
    h = Holds(monkeypatch)
    rc = run_cli._run(_raises(github.NotAllowed("not this repo")), _args(ws), "action")
    assert rc == 1
    assert capsys.readouterr().out.strip() == "STOPPED: not this repo"
    assert "refusal" not in h.kinds()


def test_a_step_refusal_is_recorded_with_its_text(ws, monkeypatch, capsys):
    h = Holds(monkeypatch, refusal={"kind": "step-stopped"})
    rc = run_cli._run(_raises(stages.StageError("no plan yet")), _args(ws), "draft")
    assert rc == 1
    out = capsys.readouterr().out
    assert out.startswith("STOPPED: no plan yet\n")
    assert "recorded: finding c1 is stuck at this step until something changes" in out
    assert ("refusal", "c1", "draft", "no plan yet", "Avery") in h.calls


def test_a_refusal_move_on_does_not_offer_prints_no_recorded_line(ws, monkeypatch, capsys):
    Holds(monkeypatch, refusal=None)
    assert run_cli._run(_raises(stages.StageError("no plan yet")), _args(ws), "draft") == 1
    assert "recorded:" not in capsys.readouterr().out


def test_a_refusal_that_cannot_be_recorded_keeps_its_outcome(ws, monkeypatch, capsys):
    Holds(monkeypatch, refusal=OSError("disk full"))
    assert run_cli._run(_raises(stages.StageError("no plan yet")), _args(ws), "draft") == 1
    out = capsys.readouterr().out
    assert "STOPPED: no plan yet" in out
    assert "(the refusal could not be recorded: disk full)" in out


def test_a_refusal_of_a_non_step_command_is_not_recorded(ws, monkeypatch, capsys):
    h = Holds(monkeypatch)
    assert run_cli._run(_raises(stages.StageError("give --value")), _args(ws), None) == 1
    assert h.calls == []


def test_a_step_that_changed_nothing_is_recorded_as_stuck(ws, monkeypatch, capsys):
    h = Holds(monkeypatch, before=(3, "abc"), no_change={"kind": "step-stopped"})
    assert run_cli._run(lambda ws, a: None, _args(ws), "plan") == 0
    assert h.calls == [("before", "c1"),
                       ("no_change", "c1", "plan", (3, "abc"), "Avery")]
    out = capsys.readouterr().out
    assert f"is stuck at this step: {holds.NO_CHANGE}" in out


def test_a_step_that_changed_something_prints_nothing_more(ws, monkeypatch, capsys):
    Holds(monkeypatch, no_change=None)
    assert run_cli._run(lambda ws, a: None, _args(ws), "plan") == 0
    assert capsys.readouterr().out == ""


def test_a_failed_no_change_check_keeps_the_steps_success(ws, monkeypatch, capsys):
    Holds(monkeypatch, no_change=RuntimeError("case.json unreadable"))
    assert run_cli._run(lambda ws, a: None, _args(ws), "plan") == 0
    assert ("(whether the step changed anything could not be checked: case.json unreadable)"
            in capsys.readouterr().out)


def test_a_quiet_step_is_never_checked_for_change(ws, monkeypatch):
    h = Holds(monkeypatch)
    assert "sync" in holds.QUIET_OK
    assert run_cli._run(lambda ws, a: None, _args(ws), "sync") == 0
    assert "before" not in h.kinds()
    assert h.calls[0][3] is None          # record_no_change is told nothing was read


def test_a_nonzero_return_is_passed_on_and_not_checked_for_change(ws, monkeypatch):
    h = Holds(monkeypatch)
    assert run_cli._run(lambda ws, a: 3, _args(ws), "plan") == 3
    assert "no_change" not in h.kinds()


def test_the_by_of_the_args_is_who_the_record_names(ws, monkeypatch):
    h = Holds(monkeypatch)
    run_cli._run(_raises(stages.StageError("x")), _args(ws), "open")
    assert h.calls[-1][-1] == "Avery"
    a = _args(ws)
    a.by = None                           # a command without --by
    run_cli._run(_raises(stages.StageError("x")), a, "open")
    assert h.calls[-1][-1] == "agent session"


# --------------------------------------------------------------------------- #
# Option checks the CLI makes before any stage runs (through `ascender`)


def _never(name):
    def fn(*a, **k):
        raise AssertionError(f"{name} ran")
    return fn


def _verdict_cmd(ws, *extra):
    return ["case", "verdict", "c1", "--workspace", str(ws), "--level", "nothing-to-do",
            "--reason", "r", *extra]


@pytest.mark.parametrize("extra, conditions, reasons", [
    ([], {}, {}),
    (["--condition", "a=1", "--condition", " b = two "], {"a": "1", "b": "two"}, {}),
    (["--why", "k=v=w"], {}, {"k": "v=w"}),
])
def test_verdict_reads_key_value_pairs(ws, monkeypatch, capsys, extra, conditions, reasons):
    seen = {}

    def verdict(ws, cid, **k):
        seen.update(k)
        return {"state": "already", "case": {}}
    monkeypatch.setattr(stages, "verdict", verdict)
    assert cli_main(_verdict_cmd(ws, *extra)) == 0
    assert seen["conditions"] == conditions and seen["reasons"] == reasons
    assert "verdict: already written" in capsys.readouterr().out


@pytest.mark.parametrize("flag, bad", [("--condition", "novalue"), ("--why", "=v"),
                                       ("--why", " =v")])
def test_verdict_refuses_a_pair_without_a_key(ws, monkeypatch, capsys, flag, bad):
    monkeypatch.setattr(stages, "verdict", _never("verdict"))
    assert cli_main(_verdict_cmd(ws, flag, bad)) == 1
    assert f"STOPPED: {flag} {bad!r}: give KEY=VALUE" in capsys.readouterr().out


@pytest.mark.parametrize("extra", [[], ["--value", "8", "--unknown"]])
def test_supply_needs_exactly_one_of_value_or_unknown(ws, monkeypatch, capsys, extra):
    monkeypatch.setattr(stages, "supply_value", _never("supply_value"))
    rc = cli_main(["case", "supply", "c1", "--workspace", str(ws), "--key", "k",
                   "--who", "kim", *extra])
    assert rc == 1
    assert capsys.readouterr().out.strip() == "STOPPED: give --value, or --unknown"


def test_supply_passes_unknown_on(ws, monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(stages, "supply_value", lambda ws, cid, **k: seen.update(k))
    rc = cli_main(["case", "supply", "c1", "--workspace", str(ws), "--key", "k",
                   "--who", "kim", "--unknown"])
    assert rc == 0
    assert seen["choice"] == "unknown" and seen["value"] is None
    assert seen["source"] == "chat" and seen["who"] == "kim"
    assert capsys.readouterr().out.strip() == "c1: k recorded"


@pytest.mark.parametrize("extra", [[], ["--quote", "go ABC"], ["--who", "kim"]])
def test_file_without_dry_run_needs_the_owners_quote_and_who(ws, monkeypatch, capsys, extra):
    from ascender.cases import action
    monkeypatch.setattr(action, "file", _never("action.file"))
    rc = cli_main(["case", "file", "c1", "--workspace", str(ws), *extra])
    assert rc == 1
    assert "give --dry-run, or the owner's go: --quote and --who" in capsys.readouterr().out


def test_wait_for_refuses_a_day_with_clear(ws, monkeypatch, capsys):
    monkeypatch.setattr(holds, "wait_for", _never("wait_for"))
    monkeypatch.setattr(holds, "clear_wait", _never("clear_wait"))
    rc = cli_main(["case", "wait-for", "c1", "--workspace", str(ws), "--day", "2026-12-01",
                   "--clear", "--why", "w"])
    assert rc == 1
    assert "give --day or --clear, not both" in capsys.readouterr().out


@pytest.mark.parametrize("extra", [["--need", "capture"], ["--token-env", "T"],
                                   ["--seen", "403"]])
def test_ask_setup_clear_takes_nothing_else(ws, monkeypatch, capsys, extra):
    monkeypatch.setattr(stages, "clear_setup", _never("clear_setup"))
    rc = cli_main(["case", "ask-setup", "c1", "--workspace", str(ws), "--clear",
                   "--why", "w", *extra])
    assert rc == 1
    assert "--clear ends the wait: give no --need, --token-env or --seen" in \
        capsys.readouterr().out


def test_ask_setup_needs_a_need(ws, monkeypatch, capsys):
    monkeypatch.setattr(stages, "ask_setup", _never("ask_setup"))
    rc = cli_main(["case", "ask-setup", "c1", "--workspace", str(ws), "--why", "w"])
    assert rc == 1
    assert "say which ability the step needs (--need)" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# The inbox commands' own outcomes


def test_inbox_answer_turns_a_stages_value_error_into_stopped(ws, monkeypatch, capsys):
    monkeypatch.setattr(apply_mod, "answer", _raises_any(ValueError("rung 3 is closed")))
    rc = cli_main(["inbox", "answer", "it-1", "--workspace", str(ws), "--choice", "yes",
                   "--who", "kim"])
    assert rc == 1
    assert capsys.readouterr().out.strip() == "STOPPED: rung 3 is closed"


def test_inbox_answer_refused_unattended_is_exit_2(ws, monkeypatch, capsys):
    monkeypatch.setattr(apply_mod, "answer", _raises_any(unattended.Refused("unattended")))
    rc = cli_main(["inbox", "answer", "it-1", "--workspace", str(ws), "--choice", "yes",
                   "--who", "kim"])
    assert rc == 2
    assert capsys.readouterr().out.strip() == "REFUSED: unattended"


def test_inbox_answer_prints_what_was_done(ws, monkeypatch, capsys):
    monkeypatch.setattr(apply_mod, "answer", lambda ws, iid, **k: {
        "item_id": iid, "kind": "plan-go", "result": "approved"})
    rc = cli_main(["inbox", "answer", "it-1", "--workspace", str(ws), "--choice", "approve",
                   "--who", "kim", "--quote", "approve ABC"])
    assert rc == 0
    assert capsys.readouterr().out.strip() == "done: it-1 (plan-go): approved"


@pytest.mark.parametrize("left, rc", [([], 0), (["it-2"], 1)])
def test_inbox_apply_is_exit_1_while_an_answer_is_left(ws, monkeypatch, left, rc):
    monkeypatch.setattr(apply_mod, "apply", lambda ws, by: {"left": left})
    assert cli_main(["inbox", "apply", "--workspace", str(ws)]) == rc


def _raises_any(exc):
    def fn(*a, **k):
        raise exc
    return fn

"""`ascender rules ...` (ascender/rules/cli.py): what each command prints,
and its exit code, when the work behind it stops, refuses or returns.

The work itself (onboard, baselines, replay, health, sweep, notes, change
drafts) has its own tests. Here it is swapped for a small fake, so each
test checks only the command: the options it passes on, the lines it
prints and the code it exits with. A made-up workspace only; no network,
no download.
"""
from __future__ import annotations

import argparse
from pathlib import Path

import pytest

from ascender import cli, unattended
from ascender.rules import (baselines, change, costdraft, health, libcheck, onboard,
                            promlocal, replay, sweep)
from ascender.rules import cli as rules_cli
from ascender.rules import notes as notes_mod
from detectors.core import facts


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    w.mkdir()
    return w


def run(capsys, *argv):
    rc = cli.main(["rules", *argv])
    return rc, capsys.readouterr().out


def fail(exc):
    def f(*_a, **_k):
        raise exc
    return f


# --------------------------------------------------------------------------- #
# The workspace
# --------------------------------------------------------------------------- #


def test_no_workspace_given_or_found_exits_2(monkeypatch, capsys):
    monkeypatch.setattr(facts, "find_workspace", fail(facts.FactsError("no workspace")))
    args = argparse.Namespace(workspace=None)
    with pytest.raises(SystemExit) as stop:
        rules_cli._ws(args)
    assert stop.value.code == 2
    assert "no workspace" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# library, pools, onboard
# --------------------------------------------------------------------------- #


def test_library_prints_each_disagreement_and_exits_1(monkeypatch, capsys):
    monkeypatch.setattr(libcheck, "check", lambda lib: ["rule-a reads a metric not in the pack"])
    rc, out = run(capsys, "library")
    assert rc == 1
    assert "  DISAGREES: rule-a reads a metric not in the pack" in out


def test_pools_with_no_stored_replies_says_so(ws, capsys):
    rc, out = run(capsys, "pools", "--workspace", str(ws))
    assert rc == 1
    assert out == "no stored snapshot with saved replies\n"


def test_onboard_stopped_exits_1(ws, monkeypatch, capsys):
    monkeypatch.setattr(onboard, "onboard", fail(onboard.OnboardError("pool oak is not declared")))
    rc, out = run(capsys, "onboard", "--workspace", str(ws), "--pool", "oak")
    assert (rc, out) == (1, "STOPPED: pool oak is not declared\n")


def test_onboard_lists_each_rule_that_differs(ws, monkeypatch, capsys):
    folder = ws / "rules" / "drafts" / "onboard-oak-2026-02-03"
    fake = argparse.Namespace(changed=True, folder=folder, report=folder / "report.md",
                              diff={"rule-a": "off -> on"}, needs_a_look=["rule-b is blind"])
    monkeypatch.setattr(onboard, "onboard", lambda *a, **k: fake)
    rc, out = run(capsys, "onboard", "--workspace", str(ws), "--pool", "oak")
    assert rc == 0
    assert "  differs from rules/fitted.yaml on 1 rule(s):\n    rule-a: off -> on\n" in out
    assert "  needs a look: rule-b is blind\n" in out
    assert ("--draft rules/drafts/onboard-oak-2026-02-03` shows what would change" in out)


# --------------------------------------------------------------------------- #
# baselines-adopt, early-refit, baselines-refresh: the workspace is passed on
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("command,module,name", [
    ("baselines-adopt", "baselines_update", "adopt_cmd"),
    ("early-refit", "early_refit", "run_cmd"),
    ("baselines-refresh", "baselines_update", "refresh_cmd"),
])
def test_handed_on_commands_get_the_workspace_and_return_its_code(ws, monkeypatch, capsys,
                                                                    command, module, name):
    import importlib
    mod = importlib.import_module(f"ascender.rules.{module}")
    seen = {}

    def fake(args):
        seen["workspace"] = args.workspace
        return 3
    monkeypatch.setattr(mod, name, fake)
    rc, _ = run(capsys, command, "--workspace", str(ws), "--pool", "oak")
    assert rc == 3
    assert seen["workspace"] == str(ws)


# --------------------------------------------------------------------------- #
# baselines, cost-draft
# --------------------------------------------------------------------------- #


def test_baselines_stopped_exits_1(ws, monkeypatch, capsys):
    monkeypatch.setattr(baselines, "learn", fail(baselines.BaselineError("no stored day")))
    rc, out = run(capsys, "baselines", "--workspace", str(ws), "--pool", "oak")
    assert (rc, out) == (1, "STOPPED: no stored day\n")


def test_baselines_prints_its_lines_and_each_draft(ws, monkeypatch, capsys):
    seen = {}

    def learn(w, pool, **kw):
        seen.update(kw, ws=w, pool=pool)
        return {"paths": {"rule-pack": "baselines/oak/drafts/rule-pack.yaml"}}
    monkeypatch.setattr(baselines, "learn", learn)
    monkeypatch.setattr(baselines, "lines", lambda doc: ["learned 2 baselines"])
    rc, out = run(capsys, "baselines", "--workspace", str(ws), "--pool", "oak", "--days", "3",
                  "--from-replay", "replay.json")
    assert rc == 0
    assert out == ("learned 2 baselines\n"
                   "  draft rule-pack: baselines/oak/drafts/rule-pack.yaml\n")
    assert seen["window"] == 3 and seen["replay_file"] == Path("replay.json")
    assert seen["pool"] == "oak" and seen["so_far"] is False


def test_cost_draft_stopped_exits_1(ws, monkeypatch, capsys):
    monkeypatch.setattr(costdraft, "draft", fail(costdraft.CostDraftError("no stored day")))
    rc, out = run(capsys, "cost-draft", "--workspace", str(ws), "--pool", "oak")
    assert (rc, out) == (1, "STOPPED: no stored day\n")


def test_cost_draft_prints_what_was_worked_out_and_what_to_supply(ws, monkeypatch, capsys):
    monkeypatch.setattr(costdraft, "draft", lambda *a, **k: {
        "path": "baselines/oak/drafts/cost.yaml", "inferred": ["8 GPUs per pod"],
        "owner": ["the price of one GPU hour"]})
    rc, out = run(capsys, "cost-draft", "--workspace", str(ws), "--pool", "oak")
    assert rc == 0
    assert out == ("Draft cost model (not in use): baselines/oak/drafts/cost.yaml\n"
                   "  worked out: 8 GPUs per pod\n"
                   "  you supply: the price of one GPU hour\n")


# --------------------------------------------------------------------------- #
# replay, health
# --------------------------------------------------------------------------- #


def test_replay_splits_only_and_days_and_prints_its_lines(ws, tmp_path, monkeypatch, capsys):
    seen = {}

    def fake(w, pool, **kw):
        seen.update(kw)
        return {"made": "up"}
    monkeypatch.setattr(replay, "replay", fake)
    monkeypatch.setattr(replay, "lines", lambda res: ["replayed 2 days"])
    rc, out = run(capsys, "replay", "--workspace", str(ws), "--pool", "oak",
                  "--scratch", str(tmp_path / "s"), "--only", "rule-a,,rule-b",
                  "--days", "2026-02-02,2026-02-03", "--rules", "r", "--fitted", "f.yaml")
    assert (rc, out) == (0, "replayed 2 days\n")
    assert seen["only"] == ["rule-a", "rule-b"]
    assert seen["days"] == ["2026-02-02", "2026-02-03"]
    assert seen["rules"] == Path("r") and seen["fitted"] == Path("f.yaml")
    assert seen["scratch"] == tmp_path / "s"


def test_replay_with_no_days_or_only_passes_none_and_empty(ws, tmp_path, monkeypatch, capsys):
    seen = {}
    monkeypatch.setattr(replay, "replay", lambda w, p, **kw: seen.update(kw) or {})
    monkeypatch.setattr(replay, "lines", lambda res: [])
    run(capsys, "replay", "--workspace", str(ws), "--pool", "oak", "--scratch", str(tmp_path))
    assert seen["only"] == [] and seen["days"] is None
    assert seen["rules"] is None and seen["fitted"] is None


def test_replay_local_goes_through_promlocal(ws, tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(replay, "replay", fail(AssertionError("not the local replay")))
    monkeypatch.setattr(promlocal, "replay_local", lambda *a, **k: {})
    monkeypatch.setattr(promlocal, "lines", lambda res: ["local replay"])
    rc, out = run(capsys, "replay", "--workspace", str(ws), "--pool", "oak",
                  "--scratch", str(tmp_path), "--local")
    assert (rc, out) == (0, "local replay\n")


@pytest.mark.parametrize("exc", [replay.ReplayError("the scratch folder is not empty"),
                                 promlocal.ToolError("prometheus is not installed")])
def test_replay_stopped_exits_1(ws, tmp_path, monkeypatch, capsys, exc):
    monkeypatch.setattr(replay, "replay", fail(exc))
    rc, out = run(capsys, "replay", "--workspace", str(ws), "--pool", "oak",
                  "--scratch", str(tmp_path))
    assert (rc, out) == (1, f"STOPPED: {exc}\n")


def test_health_prints_its_lines_and_where_it_wrote(ws, monkeypatch, capsys):
    seen = {}

    def check(w, pool, **kw):
        seen.update(kw)
        return {"path": "baselines/oak/health.json"}
    monkeypatch.setattr(health, "check", check)
    monkeypatch.setattr(health, "lines", lambda doc: ["rule-a always fires"])
    rc, out = run(capsys, "health", "--workspace", str(ws), "--pool", "oak", "--upto",
                  "2026-02-03", "--days", "5")
    assert (rc, out) == (0, "rule-a always fires\n  written: baselines/oak/health.json\n")
    assert seen == {"upto": "2026-02-03", "window": 5}


@pytest.mark.parametrize("cmd,mod,name,flag", [
    ("onboard", onboard, "onboard", "--window"),
    ("baselines", baselines, "learn", "--days"),
    ("health", health, "check", "--days"),
])
@pytest.mark.parametrize("n", ["0", "-1"])
def test_a_day_count_below_one_is_refused(ws, monkeypatch, capsys, cmd, mod, name, flag, n):
    """A count of 0 or below is refused, never read as "every stored day"
    (a [-0:] slice) or "all but the oldest" (a negative one)."""
    called = []
    monkeypatch.setattr(mod, name, lambda *a, **k: called.append(k))
    rc, out = run(capsys, cmd, "--workspace", str(ws), "--pool", "oak", flag, n)
    assert (rc, out) == (1, f"STOPPED: {flag} must be 1 or more\n")
    assert called == []


# --------------------------------------------------------------------------- #
# tools
# --------------------------------------------------------------------------- #


def test_tools_show_when_not_installed(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(promlocal, "installed", lambda *a, **k: None)
    monkeypatch.setattr(promlocal, "tools_dir", lambda *a, **k: tmp_path)
    rc, out = run(capsys, "tools", "show")
    assert (rc, out) == (0, f"prometheus {promlocal.VERSION} in {tmp_path}: not installed\n")


def test_tools_show_names_each_installed_tool(monkeypatch, tmp_path, capsys):
    have = {"prometheus": tmp_path / "prometheus", "promtool": tmp_path / "promtool"}
    monkeypatch.setattr(promlocal, "installed", lambda *a, **k: have)
    monkeypatch.setattr(promlocal, "tools_dir", lambda *a, **k: tmp_path)
    rc, out = run(capsys, "tools", "show")
    assert rc == 0
    assert out.endswith(f": {tmp_path / 'prometheus'}, {tmp_path / 'promtool'}\n")


def test_tools_install_is_refused_when_unattended(monkeypatch, capsys):
    monkeypatch.setenv(unattended.ENV, "1")
    monkeypatch.setattr(promlocal, "install", fail(AssertionError("must not download")))
    rc, out = run(capsys, "tools", "install")
    assert rc == 1
    assert out.startswith("STOPPED: downloading prometheus and promtool is a choice only "
                          "the owner makes")


def test_tools_install_stopped_and_done(monkeypatch, tmp_path, capsys):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(promlocal, "install", fail(promlocal.ToolError("checksum differs")))
    assert run(capsys, "tools", "install") == (1, "STOPPED: checksum differs\n")
    monkeypatch.setattr(promlocal, "install",
                        lambda **k: {"prometheus": tmp_path / "prometheus"})
    assert run(capsys, "tools", "install") == (0, f"installed: {tmp_path / 'prometheus'}\n")


# --------------------------------------------------------------------------- #
# sweep: which arguments go with which action
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("argv", [
    ["prepare", "--by", "Avery"],                          # prepare without --pool
    ["prepare", "runs/x", "--pool", "oak", "--by", "Avery"],  # prepare with a run
    ["finish", "--by", "Avery"],                           # finish without the run
    ["finish", "runs/x", "--pool", "oak", "--by", "Avery"],  # finish with --pool
])
def test_sweep_refuses_the_wrong_arguments_for_its_action(ws, monkeypatch, capsys, argv):
    monkeypatch.setattr(sweep, "prepare", fail(AssertionError("must not run")))
    monkeypatch.setattr(sweep, "finish", fail(AssertionError("must not run")))
    rc, out = run(capsys, "sweep", *argv, "--workspace", str(ws))
    assert (rc, out) == (2, "prepare takes --pool; finish takes the run folder\n")


# --------------------------------------------------------------------------- #
# change list and record
# --------------------------------------------------------------------------- #


def test_change_list_prints_each_draft_or_says_there_is_none(ws, monkeypatch, capsys):
    monkeypatch.setattr(change, "status", lambda w: [])
    assert run(capsys, "change", "list", "--workspace", str(ws)) == (
        0, "no change draft (rules/drafts/change-<name>/)\n")
    monkeypatch.setattr(change, "status", lambda w: [
        {"name": "broken", "state": "does not read", "folder": "rules/drafts/change-broken"},
        {"name": "a-oak", "state": "asked", "rule": "rule-a", "pool": "oak", "from": "on",
         "to": "off", "folder": "rules/drafts/change-a-oak", "sha256": "0123456789abcdef"}])
    rc, out = run(capsys, "change", "list", "--workspace", str(ws))
    assert rc == 0
    assert out == ("broken: does not read (rules/drafts/change-broken)\n"
                   "a-oak: asked; rule-a for oak: on -> off (rules/drafts/change-a-oak, "
                   "sha256 0123456789ab)\n")


def test_change_record_passes_the_owner_and_before_file(ws, monkeypatch, capsys):
    seen = {}

    def record(w, **kw):
        seen.update(kw)
        return {"state": "recorded", "event": "ev-1", "from": {"state": "on"},
                "to": {"state": "off"}}
    monkeypatch.setattr(change, "record", record)
    monkeypatch.setattr(change, "fit_words", lambda fit: fit["state"])
    rc, out = run(capsys, "change", "record", "--workspace", str(ws), "--pool", "oak",
                  "--rule", "rule-a", "--why", "too loud", "--who", "Avery",
                  "--before-file", "before.yaml", "--at", "2026-02-03")
    assert (rc, out) == (0, "recorded: event ev-1; rule-a for oak: on -> off\n")
    assert seen["before_file"] == Path("before.yaml") and seen["source"] == "chat"
    assert seen["who"] == "Avery" and seen["at"] == "2026-02-03"


def test_change_refused_exits_2_and_stopped_exits_1(ws, monkeypatch, capsys):
    monkeypatch.setattr(change, "status", fail(unattended.Refused("unattended")))
    assert run(capsys, "change", "list", "--workspace", str(ws)) == (2, "REFUSED: unattended\n")
    monkeypatch.setattr(change, "status", fail(change.ChangeError("bad draft")))
    assert run(capsys, "change", "list", "--workspace", str(ws)) == (1, "STOPPED: bad draft\n")


# --------------------------------------------------------------------------- #
# note
# --------------------------------------------------------------------------- #


def test_note_add_says_whether_it_was_new(ws, monkeypatch, capsys):
    argv = ["note", "add", "--workspace", str(ws), "--pool", "oak", "--rule", "rule-a",
            "--why", "fires every day", "--by", "Avery"]
    monkeypatch.setattr(notes_mod, "add", lambda w, **k: {
        "state": "already", "id": "n-1", "path": "rules/notes/n-1.yaml"})
    assert run(capsys, *argv) == (0, "already noted: n-1 (rules/notes/n-1.yaml)\n")


def test_note_close_without_an_id_exits_2(ws, monkeypatch, capsys):
    monkeypatch.setattr(notes_mod, "close", fail(AssertionError("must not run")))
    rc, out = run(capsys, "note", "close", "--workspace", str(ws), "--why", "done",
                  "--by", "Avery")
    assert (rc, out) == (2, "close takes the note's ID\n")


def test_note_close_names_the_draft_it_became(ws, monkeypatch, capsys):
    monkeypatch.setattr(notes_mod, "close", lambda w, i, **k: {
        "state": "closed", "id": i, "draft": k["draft"]})
    rc, out = run(capsys, "note", "close", "n-1", "--workspace", str(ws), "--why", "done",
                  "--by", "Avery", "--draft", "a-oak")
    assert (rc, out) == (0, "closed: n-1 (draft a-oak)\n")
    monkeypatch.setattr(notes_mod, "close", lambda w, i, **k: {"state": "already", "id": i})
    rc, out = run(capsys, "note", "close", "n-1", "--workspace", str(ws), "--why", "done",
                  "--by", "Avery")
    assert (rc, out) == (0, "already closed: n-1\n")


def test_note_list_prints_problems_and_says_when_none_is_open(ws, monkeypatch, capsys):
    monkeypatch.setattr(notes_mod, "all_notes", lambda w, state=None: [])
    monkeypatch.setattr(notes_mod, "problems", lambda w: ["rules/notes/bad.yaml: not YAML"])
    rc, out = run(capsys, "note", "list", "--workspace", str(ws), "--open")
    assert (rc, out) == (0, "  does not read: rules/notes/bad.yaml: not YAML\n"
                            "no open rule note\n")


def test_note_stopped_exits_1(ws, monkeypatch, capsys):
    monkeypatch.setattr(notes_mod, "all_notes", fail(notes_mod.NoteError("bad folder")))
    rc, out = run(capsys, "note", "list", "--workspace", str(ws))
    assert (rc, out) == (1, "STOPPED: bad folder\n")

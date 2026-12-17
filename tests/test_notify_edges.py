"""`ascender move-on notify` (ascender/notify.py): the paths
tests/test_notify.py leaves out. How cluster.yaml can fail to give a
command, how a bad notified.jsonl line is left out, how the record keeps
its lines apart, how the daily view is left alone when it can't be written,
and what `lines` says in each case.

No test runs a notice program: the ones that reach the run hand `tell` a
fake runner.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import pytest
import yaml

from ascender import notify, view
from detectors.core import facts

import guide_fakes as gf


class Done:
    returncode = 0


def ok_runner(*_a, **_k):
    return Done()


def set_guide(ws: Path, guide) -> None:
    p = ws / "cluster.yaml"
    doc = yaml.safe_load(p.read_text(encoding="utf-8"))
    doc["guide"] = guide
    p.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


@pytest.fixture
def ws(tmp_path):
    w = gf.Workspace(tmp_path / "ws")
    w.case("c-1", title="Slow first replies on oak", stage="run")
    w.tick(gf.DAY, signals=1)
    return w


# -- command(): what cluster.yaml gives ------------------------------------- #

def test_no_cluster_yaml_is_a_problem(tmp_path):
    res = notify.command(tmp_path)
    assert res["set"] is False and res["argv"] is None
    assert "not found" in res["problem"]


def test_cluster_yaml_that_is_not_yaml_is_a_problem(ws):
    (ws.root / "cluster.yaml").write_text("guide: [unclosed\n", encoding="utf-8")
    res = notify.command(ws.root)
    assert res["set"] is False and "not valid YAML" in res["problem"]


def test_cluster_yaml_that_is_not_text_is_a_problem(ws):
    (ws.root / "cluster.yaml").write_bytes(b"guide: \xff\xfe\n")
    res = notify.command(ws.root)
    assert res["set"] is False and "can't be read" in res["problem"]


def test_a_guide_section_that_is_not_a_mapping_is_a_problem(ws):
    set_guide(ws.root, ["notify-send"])
    res = notify.command(ws.root)
    assert res["set"] is False and "is not a mapping" in res["problem"]


def test_a_guide_section_with_no_command_sets_nothing(ws):
    set_guide(ws.root, {"cost_limit": 5})
    assert notify.command(ws.root) == {"set": False, "argv": None, "problem": None}


def test_a_cluster_yaml_that_is_not_a_mapping_sets_nothing(ws):
    (ws.root / "cluster.yaml").write_text("- one\n- two\n", encoding="utf-8")
    assert notify.command(ws.root) == {"set": False, "argv": None, "problem": None}


def test_a_command_with_too_many_parts_is_refused():
    why = notify.check_argv(["notify-send"] * (notify.MAX_ARGS + 1))
    assert f"over {notify.MAX_ARGS} parts" in why
    assert notify.check_argv(["notify-send"] * notify.MAX_ARGS) is None


@pytest.mark.parametrize("part", ["", "   "])
def test_a_blank_part_is_refused(part):
    assert "each part must be text" in notify.check_argv(["notify-send", part])


def test_a_part_that_is_too_long_is_refused():
    why = notify.check_argv(["notify-send", "x" * (notify.MAX_ARG_CHARS + 1)])
    assert "one short line" in why


# -- the record: guide/notified.jsonl --------------------------------------- #

def test_bad_record_lines_are_left_out_and_named(ws):
    p = notify.notified_path(ws.root)
    p.parent.mkdir(parents=True)
    p.write_text("\n".join([
        json.dumps({"item_ids": ["a-1"]}),
        "",
        "not json",
        json.dumps({"item_ids": "a-2"}),
        json.dumps(["a-3"]),
        json.dumps({"item_ids": ["a-4", 5]}),
    ]) + "\n", encoding="utf-8")
    problems: list[str] = []
    assert notify.told(ws.root, problems) == {"a-1", "a-4", "5"}
    assert problems == [
        "guide/notified.jsonl line 3 is not JSON; left out",
        "guide/notified.jsonl line 4 has no item_ids; left out",
        "guide/notified.jsonl line 5 has no item_ids; left out",
    ]


def test_bad_record_lines_show_as_problems_from_tell(ws):
    p = notify.notified_path(ws.root)
    p.parent.mkdir(parents=True)
    p.write_text("not json\n", encoding="utf-8")
    res = notify.tell(ws.root, refresh_view=False)
    assert "guide/notified.jsonl line 1 is not JSON; left out" in res["problems"]
    assert "Problem: guide/notified.jsonl line 1 is not JSON; left out" in notify.lines(res)


def test_a_link_at_the_record_is_not_read(ws, tmp_path):
    elsewhere = tmp_path / "elsewhere.jsonl"
    elsewhere.write_text(json.dumps({"item_ids": ["a-1"]}) + "\n", encoding="utf-8")
    p = notify.notified_path(ws.root)
    p.parent.mkdir(parents=True)
    p.symlink_to(elsewhere)
    problems: list[str] = []
    assert notify.read_notified(ws.root, problems) == []
    assert problems == ["guide/notified.jsonl is a link; not read"]


def test_a_record_with_no_last_newline_keeps_its_lines_apart(ws):
    set_guide(ws.root, {"notify_command": ["notify-send", "Ascender"]})
    iid = ws.go_item("launch-approval", case_id="c-1")
    p = notify.notified_path(ws.root)
    p.parent.mkdir(parents=True)
    old = json.dumps({"item_ids": ["a-old"]})
    p.write_text(old, encoding="utf-8")                 # no "\n" at the end
    res = notify.tell(ws.root, runner=ok_runner, refresh_view=False)
    assert res["recorded"] is True
    text = p.read_text(encoding="utf-8")
    assert text.startswith(old + "\n") and text.endswith("\n")
    assert [r["item_ids"] for r in notify.read_notified(ws.root)] == [["a-old"], [iid]]


def test_a_link_at_the_record_raises_when_appending(ws, tmp_path):
    elsewhere = tmp_path / "elsewhere.jsonl"
    elsewhere.write_text("", encoding="utf-8")
    p = notify.notified_path(ws.root)
    p.parent.mkdir(parents=True)
    p.symlink_to(elsewhere)
    with pytest.raises(notify.NotifyError, match="is a link; nothing recorded"):
        notify._append(ws.root, {"item_ids": ["a-1"]})
    assert elsewhere.read_text(encoding="utf-8") == ""


# -- the daily view ---------------------------------------------------------- #

def _old_view(ws) -> Path:
    p = ws.root / view.VIEWS / f"{gf.DAY}.md"
    p.parent.mkdir(parents=True)
    p.write_text("old view\n", encoding="utf-8")
    return p


def test_ticks_that_cannot_be_read_leave_the_view_alone(ws):
    p = _old_view(ws)
    (ws.root / "signals" / "ticks.jsonl").write_text("not json\n", encoding="utf-8")
    res = notify.tell(ws.root)
    assert res["view"] is None and p.read_text(encoding="utf-8") == "old view\n"
    assert any(x.startswith("signals/ticks.jsonl could not be read") for x in res["problems"])


def test_no_ticked_day_writes_no_view(tmp_path):
    w = gf.Workspace(tmp_path / "ws")
    res = notify.tell(w.root)
    assert res["view"] is None and res["problems"] == []


def test_a_link_at_the_view_is_left_alone(ws, tmp_path):
    elsewhere = tmp_path / "elsewhere.md"
    elsewhere.write_text("not mine\n", encoding="utf-8")
    p = ws.root / view.VIEWS / f"{gf.DAY}.md"
    p.parent.mkdir(parents=True)
    p.symlink_to(elsewhere)
    res = notify.tell(ws.root)
    assert res["view"] is None and elsewhere.read_text(encoding="utf-8") == "not mine\n"


def test_a_view_that_cannot_be_built_is_a_problem(ws, monkeypatch):
    p = _old_view(ws)

    def broken(*_a, **_k):
        raise ValueError("made-up failure")
    monkeypatch.setattr(view, "build", broken)
    res = notify.tell(ws.root)
    assert res["view"] is None and p.read_text(encoding="utf-8") == "old view\n"
    assert (f"the daily view views/{gf.DAY}.md was not written again (made-up failure)"
            in res["problems"])


# -- lines(): what the owner reads ------------------------------------------ #

def test_lines_name_the_view_written_again(ws):
    _old_view(ws)
    res = notify.tell(ws.root)
    assert notify.lines(res)[0] == f"Daily view written again: views/{gf.DAY}.md."


def test_lines_count_waiting_and_new_decisions():
    assert notify.lines({"waiting": []})[0] == "No decision waits on you."
    assert notify.lines({"waiting": ["a"], "new": []})[0] == \
        "1 decision waits on you; 0 not told before."
    assert notify.lines({"waiting": ["a", "b"], "new": ["b"]})[0] == \
        "2 decisions wait on you; 1 not told before."


def test_lines_say_when_the_run_was_not_recorded():
    res = {"set": True, "ran": True, "result": "ok", "text": "1 decision waits on you.",
           "recorded": False, "waiting": ["a"], "new": ["a"]}
    out = notify.lines(res)
    assert "Notify command ran once (ok) with: 1 decision waits on you." in out
    assert "It was not recorded, so it may run again next time." in out


def test_lines_say_nothing_new_when_all_were_told(ws):
    set_guide(ws.root, {"notify_command": ["notify-send", "Ascender"]})
    ws.go_item("launch-approval", case_id="c-1")
    notify.tell(ws.root, runner=ok_runner, refresh_view=False)
    again = notify.tell(ws.root, runner=ok_runner, refresh_view=False)
    assert again["ran"] is False
    assert "Notify command: nothing new to tell." in notify.lines(again)
    dry = notify.tell(ws.root, dry_run=True)
    assert "Notify command: nothing new to tell." in notify.lines(dry)


def test_a_cluster_yaml_that_is_not_yaml_runs_nothing_and_says_why(ws):
    (ws.root / "cluster.yaml").write_text("guide: [unclosed\n", encoding="utf-8")
    ws.go_item("launch-approval", case_id="c-1")
    calls = []
    res = notify.tell(ws.root, runner=lambda *a, **k: calls.append(a))
    assert calls == [] and res["ran"] is False and not notify.notified_path(ws.root).exists()
    assert any(x.startswith("Notify command: not run: cluster.yaml is not valid YAML")
               for x in notify.lines(res))


# -- the command line -------------------------------------------------------- #

def test_the_command_stops_when_no_workspace_can_be_found(monkeypatch, capsys):
    def nowhere():
        raise facts.FactsError("no workspace here")
    monkeypatch.setattr(facts, "find_workspace", nowhere)
    args = argparse.Namespace(workspace=None, dry_run=False, json=False)
    printed: list[str] = []
    assert notify._cmd(args, out=printed.append) == 2
    assert printed == [] and "no workspace here" in capsys.readouterr().err

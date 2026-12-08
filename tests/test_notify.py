"""`ascender move-on notify` (ascender/notify.py; findings guide design,
owner 2026-11-25, "Telling you"): the owner's own command runs once when a
decision starts waiting, with one short line; nothing runs when none is
set; what was told is recorded so it is never told twice.

The command the tests run is their own harmless one: this Python, with a
tiny script in the test's temp folder that writes its arguments to a file
there. The tests never run a real notice program, and stop nothing.
"""
from __future__ import annotations

import io
import json
import sys
from contextlib import redirect_stdout
from pathlib import Path

import pytest
import yaml

from ascender import cli, inbox, moving_on, notify

import guide_fakes as gf


def set_command(ws: Path, argv) -> None:
    p = ws / "cluster.yaml"
    doc = yaml.safe_load(p.read_text(encoding="utf-8"))
    doc.setdefault("guide", {})["notify_command"] = argv
    p.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


def recorder(tmp_path: Path) -> tuple[list[str], Path]:
    """A harmless command the test owns: it appends its last argument, as
    one JSON line, to a file in the temp folder."""
    script = tmp_path / "bin" / "record_notice.py"
    out = tmp_path / "bin" / "told.jsonl"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text("import json, sys\n"
                      f"with open({str(out)!r}, 'a', encoding='utf-8') as fh:\n"
                      "    fh.write(json.dumps(sys.argv[1:]) + '\\n')\n", encoding="utf-8")
    return [sys.executable, "-I", str(script), "--from", "ascender"], out


def told_lines(out: Path) -> list[list[str]]:
    if not out.is_file():
        return []
    return [json.loads(l) for l in out.read_text(encoding="utf-8").splitlines() if l]


@pytest.fixture
def ws(tmp_path):
    w = gf.Workspace(tmp_path / "ws")
    w.case("c-1", title="Slow first replies on oak", stage="run")
    w.tick(gf.DAY, signals=1)
    return w


def test_nothing_runs_when_no_command_is_set(ws):
    ws.go_item("launch-approval", case_id="c-1")
    before = gf.tree(ws.root)
    res = notify.tell(ws.root, refresh_view=False)
    assert res["set"] is False and res["problem"] is None
    assert res["ran"] is False and res["new"] and not res["recorded"]
    assert gf.tree(ws.root) == before            # no record either
    assert any("none is set" in l for l in notify.lines(res))


def test_a_decision_that_starts_waiting_runs_the_command_once(ws, tmp_path):
    argv, out = recorder(tmp_path)
    set_command(ws.root, argv)
    iid = ws.go_item("launch-approval", case_id="c-1")
    res = notify.tell(ws.root, at="2026-11-25T08:00:00Z")
    assert res["ran"] and res["result"] == "ok" and res["recorded"]
    assert told_lines(out) == [["--from", "ascender",
                                '1 decision waits on you: "Slow first replies on oak".']]
    rows = notify.read_notified(ws.root)
    assert rows == [{"schema": notify.SCHEMA, "at": "2026-11-25T08:00:00Z",
                     "item_ids": [iid], "waiting": [iid], "text": res["text"],
                     "program": Path(sys.executable).name, "result": "ok"}]
    # The same decision is never told twice.
    again = notify.tell(ws.root)
    assert again["ran"] is False and again["new"] == []
    assert len(told_lines(out)) == 1 and len(notify.read_notified(ws.root)) == 1


def test_a_second_decision_tells_again_with_both_titles(ws, tmp_path):
    argv, out = recorder(tmp_path)
    set_command(ws.root, argv)
    ws.go_item("launch-approval", case_id="c-1")
    notify.tell(ws.root)
    ws.case("c-2", title="Too many errors on elm", pool="elm", stage="plan-review")
    iid2 = ws.go_item("plan-approval", case_id="c-2")
    res = notify.tell(ws.root)
    assert res["new"] == [iid2]
    assert told_lines(out)[-1][-1] == ('2 decisions wait on you: "Slow first replies on oak"; '
                                       '"Too many errors on elm".')


def test_questions_alone_tell_nothing(ws, tmp_path):
    argv, out = recorder(tmp_path)
    set_command(ws.root, argv)
    ws.item("blind-spot", case_id="c-1")
    res = notify.tell(ws.root)
    assert res["ran"] is False and told_lines(out) == []


def test_an_answered_or_handled_go_is_not_told(ws, tmp_path):
    argv, out = recorder(tmp_path)
    set_command(ws.root, argv)
    a = ws.go_item("launch-approval", case_id="c-1")
    ws.answer(a, "go")
    res = notify.tell(ws.root)
    assert res["waiting"] == [] and res["ran"] is False and told_lines(out) == []


def test_a_failing_command_is_recorded_and_not_run_again(ws, tmp_path):
    set_command(ws.root, [sys.executable, "-I", "-c", "import sys; sys.exit(3)"])
    ws.go_item("launch-approval", case_id="c-1")
    res = notify.tell(ws.root)
    assert res["result"] == "failed: exit 3" and res["recorded"]
    assert notify.tell(ws.root)["ran"] is False


def test_a_command_that_runs_too_long_is_stopped_by_its_handle(ws, tmp_path):
    set_command(ws.root, [sys.executable, "-I", "-c", "import time; time.sleep(30)"])
    ws.go_item("launch-approval", case_id="c-1")
    res = notify.tell(ws.root, timeout=0.5)
    assert res["result"] == "timed out after 0.5 s" and res["recorded"]


def test_a_command_that_cannot_start_is_recorded(ws, tmp_path):
    set_command(ws.root, [str(tmp_path / "no-such-program")])
    ws.go_item("launch-approval", case_id="c-1")
    res = notify.tell(ws.root)
    assert res["result"].startswith("could not start") and res["recorded"]


def test_the_line_is_the_last_argument_and_no_shell_reads_it(ws, tmp_path):
    argv, out = recorder(tmp_path)
    set_command(ws.root, argv)
    ws.update("c-1", title='Odd "title"; $(echo no) `x` | y')
    ws.go_item("launch-approval", case_id="c-1")
    notify.tell(ws.root)
    assert told_lines(out)[-1][-1] == \
        '1 decision waits on you: "Odd "title"; $(echo no) `x` | y".'


@pytest.mark.parametrize("argv, why", [
    ("notify-send Ascender", "must be a list"),
    ([], "must be a list"),
    (["notify-send", 5], "each part must be text"),
    (["notify-send", "a\nb"], "one short line"),
    (["/bin/sh", "-c", "echo"], "starts a shell"),
    (["bash", "-c", "echo"], "starts a shell"),
    (["/usr/local/bin/gh", "issue", "create"], "never runs on its own"),
    (["kubectl", "apply"], "never runs on its own"),
    (["/opt/bin/kubectl", "delete", "pod", "x"], "never runs on its own"),
    (["ascender", "case", "file", "c-1"], "never runs on its own"),
    # A wrapper runs the program in its arguments: it would get round the
    # checks above (step 6 review).
    (["env", "kubectl", "delete", "ns", "prod"], "runs another program"),
    (["/usr/bin/env", "bash", "-c", "echo hi"], "runs another program"),
    (["nohup", "gh", "issue", "create"], "runs another program"),
    (["sudo", "notify-send", "x"], "runs another program"),
    # A wrapper not on the list still may not be handed one of them.
    (["/opt/bin/mywrap", "kubectl", "delete", "pod", "x"], "names kubectl"),
    (["/opt/bin/mywrap", "/bin/sh", "-c", "echo"], "names sh"),
])
def test_a_command_that_is_not_allowed_never_runs(ws, argv, why):
    set_command(ws.root, argv)
    ws.go_item("launch-approval", case_id="c-1")
    calls = []
    res = notify.tell(ws.root, runner=lambda *a, **k: calls.append(a))
    assert calls == [] and res["set"] is False and why in res["problem"]
    assert not notify.notified_path(ws.root).exists()
    assert any("not run" in l for l in notify.lines(res))


def test_a_title_word_that_matches_a_program_name_only_by_case_is_fine(ws):
    set_command(ws.root, ["notify-send", "Ascender"])
    assert notify.command(ws.root) == {"set": True, "argv": ["notify-send", "Ascender"],
                                       "problem": None}


def test_the_runner_gets_an_argv_list_with_no_shell_and_a_timeout(ws):
    set_command(ws.root, ["notify-send", "Ascender"])
    ws.go_item("launch-approval", case_id="c-1")
    seen = {}

    class Done:
        returncode = 0

    def runner(argv, **kw):
        seen.update(argv=argv, **kw)
        return Done()
    notify.tell(ws.root, runner=runner)
    assert seen["argv"][:2] == ["notify-send", "Ascender"]
    assert seen["shell"] is False and seen["timeout"] == notify.TIMEOUT_S
    assert seen["cwd"] == str(ws.root)


def test_dry_run_writes_and_runs_nothing(ws, tmp_path):
    argv, out = recorder(tmp_path)
    set_command(ws.root, argv)
    ws.go_item("launch-approval", case_id="c-1")
    before = gf.tree(ws.root)
    res = notify.tell(ws.root, dry_run=True)
    assert res["ran"] is False and res["new"] and gf.tree(ws.root) == before
    assert told_lines(out) == []
    assert any("would run" in l for l in notify.lines(res))


def test_a_link_at_the_record_is_refused(ws, tmp_path):
    argv, out = recorder(tmp_path)
    set_command(ws.root, argv)
    ws.go_item("launch-approval", case_id="c-1")
    elsewhere = tmp_path / "elsewhere.jsonl"
    elsewhere.write_text("", encoding="utf-8")
    p = notify.notified_path(ws.root)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.symlink_to(elsewhere)
    res = notify.tell(ws.root)
    assert res["recorded"] is False and elsewhere.read_text(encoding="utf-8") == ""
    assert any("link" in x for x in res["problems"])


def test_the_daily_view_is_written_again_when_the_tick_wrote_one(ws):
    view_p = ws.root / "views" / f"{gf.DAY}.md"
    view_p.parent.mkdir(parents=True)
    view_p.write_text("old view\n", encoding="utf-8")
    ws.go_item("launch-approval", case_id="c-1")
    res = notify.tell(ws.root)
    assert res["view"] == f"views/{gf.DAY}.md"
    assert view_p.read_text(encoding="utf-8") != "old view\n"


def test_no_view_is_made_for_a_day_with_none(ws):
    res = notify.tell(ws.root)
    assert res["view"] is None and not (ws.root / "views").exists()


def test_the_command_is_registered_under_move_on_and_runs_last(ws, tmp_path):
    argv, out = recorder(tmp_path)
    set_command(ws.root, argv)
    ws.go_item("launch-approval", case_id="c-1")
    assert moving_on.LAST[-1] == "ascender move-on notify"
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(["move-on", "--workspace", str(ws.root), "notify"])
    assert rc == 0 and "Notify command ran once (ok)" in buf.getvalue()
    buf = io.StringIO()
    with redirect_stdout(buf):
        rc = cli.main(["move-on", "notify", "--workspace", str(ws.root), "--json"])
    doc = json.loads(buf.getvalue())
    assert rc == 0 and doc["ran"] is False and doc["new"] == []
    assert len(told_lines(out)) == 1


def test_allowed_in_a_scheduled_session(ws, tmp_path, monkeypatch):
    monkeypatch.setenv("ASCENDER_UNATTENDED", "1")
    argv, out = recorder(tmp_path)
    set_command(ws.root, argv)
    ws.go_item("launch-approval", case_id="c-1")
    assert notify.tell(ws.root)["result"] == "ok"
    assert inbox.walk(ws.root)[0]["state"] == "open"     # it answers nothing

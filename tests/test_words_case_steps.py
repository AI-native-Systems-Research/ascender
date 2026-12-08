"""The words the case steps show a person (findings guide design, owner
2026-11-25, "Words"): "finding" for case, "in progress" for an open case,
"done (how it ended)" for a closed one, "waiting on you" for an open inbox
item, "flag" for signal. The commands, flags, files and JSON keep their
names, so nothing that reads them breaks.

Each test reads what a person reads (printed output, help, a refusal, an
item's text) from a made-up temp workspace and checks no old word is left
(tests/words_check.py). The inbox items these steps write name their
finding in their first line ('Finding "<title>" (<case_id>): ...'), once.

Temp workspaces only. tests/guide_fakes.Workspace writes no process; the
phase4 World starts only its fake runtime's own processes and stops them
by the identities the runtime recorded.
"""
from __future__ import annotations

import json

import pytest

from ascender import cli, inbox, standing_rule as SR
from ascender.cases import edit, stages, store
from ascender.changes import recheck, stale
from guide_fakes import DAY, Workspace, closed
from phase4_fakes import world  # noqa: F401  (fixture)
from words_check import old_words

#: The `ascender case` subcommands (cases/cli.py and cases/run_cli.py).
CASE_SUBCOMMANDS = (
    "show", "merge", "split", "close", "reopen", "open", "plan", "review", "ask-launch",
    "launch", "approve-launch", "sync", "draft", "finalize", "return-draft", "verdict",
    "ask-value", "supply", "hand-score", "stale", "action", "file", "act", "follow-up",
    "tidy", "rung3", "rung3-go", "rung3-import", "rung3-abandon")


def _out(capsys, *args: str, rc: int = 0) -> str:
    assert cli.main(list(args)) == rc
    return capsys.readouterr().out


def _help(capsys, *args: str) -> str:
    with pytest.raises(SystemExit) as e:
        cli.main([*args, "--help"])
    assert e.value.code == 0
    return capsys.readouterr().out


def _first_line(item) -> str:
    """An item's heading: its first line after the header."""
    return next(l for l in inbox.item_text(item).splitlines() if l.strip())[2:]


@pytest.fixture
def ws(tmp_path):
    w = Workspace(tmp_path / "ws")
    w.case("c-1", title="Slow first replies on oak", stage="plan", flags=2)
    w.case("c-2", title="Errors after a restart", stage="open")
    w.case("c-3", title="A spike that went away", stage="closed", status="closed",
           closed=closed("nothing-to-do", "2026-11-24T09:00:00Z"))
    w.case("c-4", title="The same spike again", stage="closed", status="closed",
           closed=dict(closed("merged", "2026-11-24T10:00:00Z"), into="c-3"),
           links={"merged_into": "c-3", "merged_from": [], "split_from": None,
                  "split_into": [], "related": []})
    return w


# --------------------------------------------------------------------------- #
# Listings
# --------------------------------------------------------------------------- #


def test_cases_says_in_progress_and_done_with_how_it_ended(ws, capsys):
    text = _out(capsys, "cases", "--workspace", str(ws.root))
    assert old_words(text) == []
    assert "in progress (plan)  2 flags  Slow first replies on oak" in text
    assert "in progress (open)  1 flag  Errors after a restart" in text
    assert "done" not in text                    # done findings only with --all
    text = _out(capsys, "cases", "--all", "--workspace", str(ws.root))
    assert old_words(text) == []
    assert "done (nothing to do)" in text and "done (merged into c-3)" in text


def test_cases_with_none_says_so(tmp_path, capsys):
    w = Workspace(tmp_path / "ws")
    assert _out(capsys, "cases", "--workspace", str(w.root)) == "No finding in progress.\n"
    assert _out(capsys, "cases", "--all", "--workspace", str(w.root)) == "No finding.\n"


def test_case_show_prints_the_record_only_with_its_keys_kept(ws, capsys):
    # The record is data, its keys kept (case_id, "signals", status
    # "open"), as the design says; `case show` adds no words of its own.
    text = _out(capsys, "case", "show", "c-1", "--workspace", str(ws.root))
    doc = json.loads(text)
    assert doc == ws.q.get("c-1")
    assert doc["status"] == "open" and "signals" in doc
    # A finding that is not there: the refusal says "finding".
    text = _out(capsys, "case", "show", "c-9", "--workspace", str(ws.root), rc=1)
    assert text.startswith("STOPPED: no finding 'c-9'") and old_words(text) == []


def test_inbox_lists_items_waiting_on_you(ws, capsys):
    ws.item("blind-spot", case_id="c-1")
    ws.item("traffic-stop", key=["stop"])
    answered = ws.item("staleness", case_id="c-2")
    ws.answer(answered)
    ws.go_item("plan-approval", case_id="c-1")
    text = _out(capsys, "inbox", "--workspace", str(ws.root))
    assert old_words(text) == []
    assert text.count("waiting on you: answer in ") == 3
    assert "on the page, or in chat" in text
    assert "finding c-1" in text and "finding -" in text
    assert "answered: run `ascender inbox apply`" in text
    # One item: its state in words; --json keeps the stored state.
    iid = ws.item("blind-spot", case_id="c-2", key=["other"])
    text = _out(capsys, "inbox", "show", iid, "--workspace", str(ws.root))
    assert old_words(text) == []
    assert "waiting on you  finding c-2" in text.splitlines()[0]
    doc = json.loads(_out(capsys, "inbox", "show", iid, "--json", "--workspace",
                          str(ws.root)))
    assert doc["state"] == "open" and doc["case_id"] == "c-2"


def test_inbox_with_nothing_waiting(tmp_path, capsys):
    w = Workspace(tmp_path / "ws")
    assert _out(capsys, "inbox", "--workspace", str(w.root)) == "No inbox item waits on you.\n"


def test_approvals_listing(world, capsys):
    w = world
    assert _out(capsys, "approvals", "--workspace", str(w.ws)) == \
        "No approval in any finding yet.\n"
    SR.turn_on(w.ws, who="Robin Owner", environ={})
    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "opened", res
    w.write_plan()
    res = stages.record_plan(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "approved-under-rule", res
    text = _out(capsys, "approvals", "--workspace", str(w.ws))
    assert w.case_id in text and "plan" in text and "standing rule" in text
    assert old_words(text) == []


# --------------------------------------------------------------------------- #
# Help
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("args", [("case",), ("cases",), ("inbox",), ("group",),
                                  ("approvals",), ("ask",), ("inbox", "answer"),
                                  ("group", "draft"), ("memory", "facts"),
                                  ("memory", "looked-at")],
                         ids=lambda a: " ".join(a))
def test_help_says_finding_and_flag(capsys, args):
    text = _help(capsys, *args)
    assert old_words(text) == []


def test_help_of_every_case_step(capsys):
    for sub in CASE_SUBCOMMANDS:
        text = _help(capsys, "case", sub)
        assert old_words(text) == [], sub


# --------------------------------------------------------------------------- #
# Refusals and what the CLI prints after a choice
# --------------------------------------------------------------------------- #


def test_a_stage_refusal_says_finding_and_done(ws):
    with pytest.raises(stages.StageError) as e:
        stages.open_case(ws.root, "c-3", by="test agent")
    assert str(e.value) == "finding c-3 is done (nothing to do)"
    with pytest.raises(stages.StageError) as e:
        stages.record_plan(ws.root, "c-4", by="test agent")
    assert str(e.value) == "finding c-4 is done (merged into c-3)"
    with pytest.raises(store.CaseError) as e:
        store.LocalWorkQueue(ws.root).get("c-9")
    assert old_words(str(e.value)) == []
    ws.update("c-2", waiting=store.PAUSED_STALE,
              stale={"days": [DAY], "item_id": "item-1", "choice": None})
    with pytest.raises(stages.StageError) as e:
        stages.record_plan(ws.root, "c-2", by="test agent")
    assert old_words(str(e.value)) == [] and "paused" in str(e.value)


def test_an_edit_refusal_says_finding(ws):
    for call in (lambda: edit.merge(ws.root, "c-1", "c-1", who="Robin", source="chat",
                                    reason="same"),
                 lambda: edit.merge(ws.root, "c-1", "c-3", who="Robin", source="chat",
                                    reason="same"),
                 lambda: edit.split(ws.root, "c-1", ["nope"], cause_label="x-y-z",
                                    title="t", who="Robin", source="chat", reason="r"),
                 lambda: edit.close(ws.root, "c-3", as_="nothing-to-do", who="Robin",
                                    source="chat", reason="r"),
                 lambda: edit.reopen(ws.root, "c-1", who="Robin", source="chat",
                                     reason="r"),
                 lambda: edit.reopen(ws.root, "c-4", who="Robin", source="chat",
                                     reason="r")):
        with pytest.raises(edit.EditError) as e:
            call()
        assert old_words(str(e.value)) == [], str(e.value)


def test_close_and_reopen_print_done_and_in_progress(ws, capsys):
    text = _out(capsys, "case", "close", "c-2", "--as", "nothing-to-do", "--reason", "r",
                "--who", "Robin", "--workspace", str(ws.root))
    assert text == "Finding c-2 is done: nothing to do.\n"
    text = _out(capsys, "case", "reopen", "c-2", "--reason", "r", "--who", "Robin",
                "--workspace", str(ws.root))
    assert text == "Finding c-2 was reopened; it is in progress again.\n"
    text = _out(capsys, "case", "close", "c-3", "--as", "nothing-to-do", "--reason", "r",
                "--who", "Robin", "--workspace", str(ws.root), rc=1)
    assert text == "STOPPED: finding c-3 is already done\n"
    text = _out(capsys, "case", "reopen", "c-1", "--reason", "r", "--who", "Robin",
                "--workspace", str(ws.root), rc=1)
    assert text.startswith("STOPPED: ") and old_words(text) == []


def test_looked_at_says_in_progress_and_done(ws, capsys):
    text = _out(capsys, "memory", "looked-at", "--pool", "oak", "--fingerprint", "c-1-fp0",
                "--fingerprint", "c-3-fp0", "--workspace", str(ws.root))
    assert old_words(text) == []
    assert "c-1  in progress (plan)" in text and "c-3  done (nothing to do)" in text
    text = _out(capsys, "memory", "looked-at", "--pool", "oak", "--fingerprint", "none",
                "--workspace", str(ws.root))
    assert text == "No finding has looked at this.\n"


def test_group_with_nothing_waiting(tmp_path, capsys):
    w = Workspace(tmp_path / "ws")
    text = _out(capsys, "group", "draft", "--workspace", str(w.root))
    assert text == "No flag waits for grouping.\n"


# --------------------------------------------------------------------------- #
# Items the case steps write name their finding first
# --------------------------------------------------------------------------- #


def test_a_blind_spot_item_names_its_finding_once(world):
    w = world
    (w.ws / "supplied-versions.yaml").unlink()
    res = stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    (bs,) = res["case"]["blind_spots"]
    it = w.item(bs["item_id"])
    text = inbox.item_text(it)
    head = _first_line(it)
    assert head == (f'Finding "Load is spread unevenly over the pods" ({w.case_id}): '
                    "A value this finding needs: commit:router")
    assert head.count(w.case_id) == 1
    assert old_words(text) == []


def test_a_hand_score_item_names_its_finding_once(world):
    w = world
    stages.open_case(w.ws, w.case_id, by="test agent", tools=w.tools())
    path = stages.ask_hand_score(w.ws, w.case_id, by="test agent")
    it = inbox.find_item(w.ws, path.stem)
    head = _first_line(it)
    assert head.startswith('Finding "Load is spread unevenly over the pods" (')
    assert head.endswith("): Hand-score its answer") and head.count(w.case_id) == 1
    assert old_words(inbox.item_text(it)) == []


def test_a_staleness_item_names_its_finding_once(ws):
    case = ws.q.get("c-1")
    change = {"fingerprint": "chg-1", "title": "made-up config change", "pools": ["oak"],
              "key": {"change": "config"}, "component": "epp"}
    check = {"case_id": "c-1", "pool_id": "oak", "cluster_id": case["cluster_id"],
             "title": case["title"], "stage": case["stage"], "baseline_day": DAY,
             "conditions": {}, "changes": [{"fingerprint": "chg-1",
                                            "title": "made-up config change",
                                            "why": recheck.touched(case, change) or "made up"}],
             "symptoms": stale.symptoms(ws.root, case, "2026-11-26")}
    it = stale.item(check, "2026-11-26")
    for c in it["choices"]:
        assert old_words(c["means"]) == [], c
    assert old_words(stale.reason(check, "2026-11-26")) == []
    path, _ = inbox.write_item(ws.root, day="2026-11-26", kind=it["kind"], key=it["key"],
                               title=it["title"], body=it["body"], choices=it["choices"],
                               cluster_id=it["cluster_id"], pool_id=it["pool_id"],
                               case_id=it["case_id"], refs=it["refs"])
    found = inbox.find_item(ws.root, path.stem)
    head = _first_line(found)
    assert head == ('Finding "Slow first replies on oak" (c-1): Paused: a change on '
                    "2026-11-26 may have made its evidence stale")
    assert old_words(inbox.item_text(found)) == []


def test_recheck_reasons_say_finding_and_flag(ws):
    case = ws.q.get("c-3")
    for change in ({"key": {"change": "config"}, "component": "epp", "fields": ["x"]},
                   {"key": {"change": "version"}, "component": "other"}):
        why = recheck.touched(case, change)
        assert why is None or old_words(why) == [], why
    assert old_words(recheck.reason({"changes": [{"fingerprint": "f", "title": "t"}]},
                                    DAY)) == []

"""The case CLI's command handlers (ascender/cases/run_cli.py), apart from
the stages they call: that each owner's command passes the owner's own words
(`--who`, `--quote`, `--note`) on with `source="chat"`, and that each
handler prints what its stage returned. The stages are fakes that record
how they were called; tests/test_case_run_cli.py covers `_run` and the
option checks."""
from __future__ import annotations

import json

import pytest

from ascender import guide, inbox
from ascender.cases import action, apply as apply_mod, holds, rung3, staleness, stages
from ascender.cases import store
from ascender.cli import main as cli_main
from ascender.seams import approvals as approvals_mod, memory


@pytest.fixture
def ws(tmp_path):
    d = tmp_path / "ws"
    d.mkdir()
    return d


@pytest.fixture(autouse=True)
def quiet_holds(monkeypatch):
    """Step commands look at the finding before and after; here nothing
    changes and nothing is recorded."""
    monkeypatch.setattr(holds, "before_step", lambda ws, cid: None)
    monkeypatch.setattr(holds, "record_no_change", lambda *a, **k: None)
    monkeypatch.setattr(holds, "record_refusal", lambda *a, **k: None)


class Stage:
    """A stand-in for one stage function: records its call, returns `res`."""

    def __init__(self, res=None):
        self.res = res
        self.calls = []

    def __call__(self, *args, **kw):
        self.calls.append((args, kw))
        return self.res

    @property
    def args(self):
        return self.calls[-1][0]

    @property
    def kw(self):
        return self.calls[-1][1]


def _state(**extra):
    return {"case": {"case_id": "c1", "stage": "plan"}, "state": "planned", **extra}


def _run(ws, *argv):
    return cli_main([*argv[:2], *argv[2:3], "--workspace", str(ws), *argv[3:]])


# --------------------------------------------------------------------------- #
# The owner's commands pass the owner's words on, marked as typed in chat


@pytest.mark.parametrize("argv, owner, attr, pos, kw", [
    (["case", "review", "c1", "--decision", "approve", "--who", "Avery",
      "--quote", "approve QX7"], stages, "review_plan", ("approve",),
     {"source": "chat", "who": "Avery", "quote": "approve QX7", "note": None}),
    (["case", "review", "c1", "--decision", "rework", "--who", "Avery",
      "--note", "smaller load"], stages, "review_plan", ("rework",),
     {"source": "chat", "who": "Avery", "quote": None, "note": "smaller load"}),
    (["case", "finalize", "c1", "--quote", "go QX7", "--who", "Avery"], stages,
     "finalize", (), {"source": "chat", "quote": "go QX7", "who": "Avery"}),
    (["case", "return-draft", "c1", "--who", "Avery", "--note", "cite day 2"], stages,
     "return_draft", (), {"source": "chat", "who": "Avery", "note": "cite day 2"}),
    (["case", "rung3-abandon", "c1", "--who", "Avery", "--note", "no cluster"], rung3,
     "abandon", (), {"source": "chat", "who": "Avery", "note": "no cluster"}),
    (["case", "try-again", "c1", "--key", "k", "--choice", "supply", "--value", "8",
      "--who", "Avery", "--note", "n"], stages, "try_again", (),
     {"source": "chat", "who": "Avery", "key": "k", "choice": "supply", "value": "8",
      "note": "n"}),
    (["case", "stale", "c1", "--choice", "keep-going", "--who", "Avery"], staleness,
     "choose", ("keep-going",), {"source": "chat", "who": "Avery", "note": None}),
    (["case", "act", "c1", "--choice", "shipped", "--day", "2026-12-01", "--who", "Avery"],
     action, "choose", ("shipped",),
     {"source": "chat", "who": "Avery", "day": "2026-12-01", "note": None}),
    (["case", "follow-up", "c1", "--judge", "not-held", "--who", "Avery", "--note", "n"],
     action, "judge", ("not-held",),
     {"source": "chat", "who": "Avery", "day": None, "note": "n"}),
])
def test_an_owner_command_passes_the_owners_words_typed_in_chat(
        ws, monkeypatch, capsys, argv, owner, attr, pos, kw):
    fake = Stage(_state())
    monkeypatch.setattr(owner, attr, fake)
    assert _run(ws, *argv) == 0
    assert fake.args[1:] == ("c1", *pos)
    assert fake.kw == kw
    assert capsys.readouterr().out.splitlines()[-1] == "c1: planned; " + \
        store.state_words({"case_id": "c1", "stage": "plan"})


def test_approve_launch_passes_the_code_and_quote_and_prints_the_stages_record(
        ws, monkeypatch, capsys):
    fake = Stage({"prep_id": "p1", "approved": True})
    monkeypatch.setattr(stages, "approve_launch", fake)
    assert _run(ws, "case", "approve-launch", "c1", "--prep", "p1", "--code", "QX7",
                "--quote", "go QX7", "--who", "Avery") == 0
    assert fake.args[1:] == ("c1", "p1")
    assert fake.kw == {"source": "chat", "code": "QX7", "quote": "go QX7", "who": "Avery",
                       "study": None}
    assert json.loads(capsys.readouterr().out) == {"prep_id": "p1", "approved": True}


@pytest.mark.parametrize("name, attr, kw", [
    ("ask-launch", "ask_launch", {"study": "s2"}),
    ("launch", "launch", {"by": "agent session", "study": "s2"}),
])
def test_ask_launch_and_launch_print_the_stages_record(ws, monkeypatch, capsys, name, attr, kw):
    fake = Stage({"prep_id": "p1", "state": name})
    monkeypatch.setattr(stages, attr, fake)
    assert _run(ws, "case", name, "c1", "--prep", "p1", "--study", "s2") == 0
    assert fake.args[1:] == ("c1", "p1") and fake.kw == kw
    assert json.loads(capsys.readouterr().out) == {"prep_id": "p1", "state": name}


def test_rung3_go_passes_the_quote_and_names_the_results_item(ws, monkeypatch, capsys):
    fake = Stage(_state(results_item="it-9"))
    monkeypatch.setattr(rung3, "approve", fake)
    assert _run(ws, "case", "rung3-go", "c1", "--quote", "go QX7", "--who", "Avery") == 0
    assert fake.kw == {"source": "chat", "quote": "go QX7", "who": "Avery"}
    out = capsys.readouterr().out
    assert "rung 3 approved by Avery" in out
    assert "When the results are ready: inbox item it-9" in out


def test_hand_score_passes_the_owner_and_prints_the_total(ws, monkeypatch, capsys):
    fake = Stage({"hand_score": {"total": 7, "max": 10}})
    monkeypatch.setattr(stages, "record_hand_score", fake)
    assert _run(ws, "case", "hand-score", "c1", "--who", "Avery") == 0
    assert fake.kw == {"who": "Avery", "source": "chat"}
    assert capsys.readouterr().out.strip() == "c1: hand-score 7 of 10"


@pytest.mark.parametrize("found, first", [(False, "filed: https://example.test/i/4"),
                                          (True, "found filed before (nothing new filed): "
                                                 "https://example.test/i/4")])
def test_file_with_the_owners_go_files_and_says_what_it_found(
        ws, monkeypatch, capsys, found, first):
    fake = Stage(_state(filed={"url": "https://example.test/i/4", "found_existing": found},
                        checkouts=["removed checkout r1"]))
    monkeypatch.setattr(action, "file", fake)
    assert _run(ws, "case", "file", "c1", "--quote", "go QX7", "--who", "Avery") == 0
    assert fake.kw == {"source": "chat", "quote": "go QX7", "who": "Avery"}
    lines = capsys.readouterr().out.splitlines()
    assert lines[:2] == [first, "- removed checkout r1"]


# --------------------------------------------------------------------------- #
# What each handler prints


def test_print_state_lists_each_why_the_waiting_and_the_inbox_item(ws, monkeypatch, capsys):
    res = {"case": {"case_id": "c1", "stage": "plan", "waiting": "owner"}, "state": "held",
           "why": ["no day saved", "no goal"], "item_id": "it-3"}
    monkeypatch.setattr(stages, "open_case", Stage(res))
    assert _run(ws, "case", "open", "c1") == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0].startswith("c1: held; ") and lines[0].endswith(", waiting on owner")
    assert lines[1:] == ["- no day saved", "- no goal", "inbox: it-3"]


def test_recheck_commits_prints_each_kind_of_line(ws, monkeypatch, capsys):
    monkeypatch.setattr(stages, "recheck_commits", Stage({
        "found": ["abc in r1"], "folded": ["def same as abc"], "held": ["ghi"],
        "still": ["jkl"], "state": "open"}))
    assert _run(ws, "case", "recheck-commits", "c1") == 0
    assert capsys.readouterr().out.splitlines() == [
        "found: abc in r1", "same question: def same as abc", "not asked again: ghi",
        "still asked: jkl", "c1: open"]


def test_finish_reopen_names_the_round_set_aside(ws, monkeypatch, capsys):
    monkeypatch.setattr(stages, "finish_reopen", Stage({"round": 2}))
    assert _run(ws, "case", "finish-reopen", "c1") == 0
    out = capsys.readouterr().out
    assert "its old round (round 2) is set aside" in out
    assert "Next: `ascender case open c1`." in out


@pytest.mark.parametrize("extra, line", [
    ({"hand_score_item": "it-5", "hand_score": "hs.md"}, "inbox: it-5"),
    ({"hand_score": "studies/s1/hand-score.md"}, "hand-score: studies/s1/hand-score.md"),
])
def test_verdict_prints_its_close_notes_and_the_hand_score(ws, monkeypatch, capsys, extra, line):
    monkeypatch.setattr(stages, "verdict", Stage(_state(
        state="written", file="studies/s1/verdict.json", close=["closed item it-1"], **extra)))
    assert _run(ws, "case", "verdict", "c1", "--level", "nothing-to-do", "--reason", "r") == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[:3] == ["verdict: studies/s1/verdict.json", "- closed item it-1", line]


class Queue:
    """Stands in for store.LocalWorkQueue and says what was saved."""
    saved, events = [], []

    def __init__(self, ws):
        pass

    def get(self, cid):
        return {"case_id": cid}

    def save(self, case):
        Queue.saved.append(case)

    def add_events(self, cid, evs):
        Queue.events.append((cid, evs))


@pytest.mark.parametrize("name, attr", [("ask-value", "ask_value"),
                                        ("ask-try-again", "ask_try_again")])
def test_an_ask_saves_the_finding_and_its_events(ws, monkeypatch, capsys, name, attr):
    Queue.saved, Queue.events = [], []
    monkeypatch.setattr(store, "LocalWorkQueue", Queue)
    fake = Stage(("inbox/it-7.md", [{"type": "asked"}]))
    monkeypatch.setattr(stages, attr, fake)
    assert _run(ws, "case", name, "c1", "--key", "k", "--question", "q?", "--why", "w",
                "--lead", "2") == 0
    assert fake.args[1] == {"case_id": "c1"}
    assert fake.kw == {"key": "k", "question": "q?", "why": "w", "by": "agent session",
                       "lead": "2"}
    assert Queue.saved == [{"case_id": "c1"}]
    assert Queue.events == [("c1", [{"type": "asked"}])]
    assert capsys.readouterr().out.strip() == "inbox: inbox/it-7.md"


def test_try_again_prints_its_checkouts_and_state(ws, monkeypatch, capsys):
    monkeypatch.setattr(stages, "try_again", Stage(_state(checkouts=["kept r1"])))
    assert _run(ws, "case", "try-again", "c1", "--key", "k", "--choice", "end",
                "--who", "Avery") == 0
    assert capsys.readouterr().out.splitlines()[:2] == ["- kept r1", "c1: planned"]


def test_stale_prints_the_new_baseline_and_the_new_finding(ws, monkeypatch, capsys):
    monkeypatch.setattr(staleness, "choose", Stage(_state(
        checkouts=["removed r1"], baseline={"snapshot_id": "snap-9"}, new_case="c2")))
    assert _run(ws, "case", "stale", "c1", "--choice", "new-finding", "--who", "Avery") == 0
    assert capsys.readouterr().out.splitlines()[:3] == [
        "- removed r1", "new baseline: snap-9", "new finding: c2"]


def test_stale_recommend_that_keeps_going_names_the_grant(ws, monkeypatch, capsys):
    fake = Stage(_state(look={"day": "2026-12-01", "summary": "2 flags"},
                        state="kept-going", grant="g-1"))
    monkeypatch.setattr(staleness, "recommend", fake)
    assert _run(ws, "case", "stale-recommend", "c1", "--choice", "keep-going",
                "--because", "still flagged") == 0
    assert fake.kw["evidence"] == ()
    lines = capsys.readouterr().out.splitlines()
    assert lines[:2] == ["c1: recommended keep-going; its flags on 2026-12-01: 2 flags",
                         "kept going: g-1"]


def test_action_prints_the_route_file_and_text(ws, monkeypatch, capsys):
    fake = Stage(_state(route="issue", file="cases/c1/issue.md", text="Title\nBody line"))
    monkeypatch.setattr(action, "draft", fake)
    monkeypatch.setattr(action, "show_lines", lambda text: [f"| {x}" for x in text.split("\n")])
    assert _run(ws, "case", "action", "c1", "--redraft", "--repo", "org/r") == 0
    assert fake.kw == {"by": "agent session", "redraft": True, "repo": "org/r"}
    assert capsys.readouterr().out.splitlines()[:3] == [
        "issue: cases/c1/issue.md", "| Title", "| Body line"]


def test_action_with_no_text_prints_only_the_route_and_state(ws, monkeypatch, capsys):
    monkeypatch.setattr(action, "draft", Stage(_state(route="question", file="q.md", text="")))
    assert _run(ws, "case", "action", "c1") == 0
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "question: q.md" and lines[1].startswith("c1: planned; ")


@pytest.mark.parametrize("notes, out", [
    (["removed checkouts/r1"], ["- removed checkouts/r1"]),
    ([], ["c1: no checkout left to remove"]),
])
def test_tidy_lists_what_it_removed_or_says_nothing_was_left(ws, monkeypatch, capsys,
                                                             notes, out):
    monkeypatch.setattr(action, "tidy", Stage(notes))
    assert _run(ws, "case", "tidy", "c1") == 0
    assert capsys.readouterr().out.splitlines() == out


def test_act_and_follow_up_print_the_follow_up_day_and_the_new_finding(
        ws, monkeypatch, capsys):
    monkeypatch.setattr(action, "choose", Stage(_state(follow_up_on="2026-12-15",
                                                       checkouts=["r1 kept"])))
    assert _run(ws, "case", "act", "c1", "--choice", "approved", "--who", "Avery") == 0
    assert capsys.readouterr().out.splitlines()[:2] == ["follow-up due 2026-12-15", "- r1 kept"]
    monkeypatch.setattr(action, "judge", Stage(_state(new_case="c2", checkouts=["r1 kept"])))
    assert _run(ws, "case", "follow-up", "c1", "--judge", "not-held", "--who", "Avery") == 0
    assert capsys.readouterr().out.splitlines()[:2] == ["new finding: c2", "- r1 kept"]


@pytest.mark.parametrize("hold, last", [
    ({"clears": "when capture is ready"}, "Goes on: when capture is ready"),
    (None, "inbox: it-4 (setup: not a question; its one choice is `fixed`)"),
])
def test_ask_setup_names_the_item_and_when_it_goes_on(ws, monkeypatch, capsys, hold, last):
    fake = Stage({"found": {"why": "no token"}, "item_id": "it-4", "hold": hold})
    monkeypatch.setattr(stages, "ask_setup", fake)
    assert _run(ws, "case", "ask-setup", "c1", "--need", "capture", "--why", "w",
                "--no-probe") == 0
    assert fake.kw["probe"] is False and fake.kw["need"] == "capture"
    lines = capsys.readouterr().out.splitlines()
    assert lines[0] == "c1: waits for a setup fix: no token."
    assert lines[-1] == last


@pytest.mark.parametrize("state, line", [
    ("same", "c1: its own checkout is already at 0123456789ab: checkouts/r1"),
    ("already", "c1: checkout checkouts/r1 at 0123456789ab (already there)"),
    ("made", "c1: checkout checkouts/r1 at 0123456789ab"),
])
def test_checkout_says_whether_it_made_one(ws, monkeypatch, capsys, state, line):
    fake = Stage({"state": state, "path": "checkouts/r1", "commit": "0123456789abcdef"})
    monkeypatch.setattr(stages, "checkout_version", fake)
    assert _run(ws, "case", "checkout", "c1", "--repo", "r1", "--commit", "0123456") == 0
    assert fake.kw == {"repo": "r1", "commit": "0123456", "by": "agent session", "why": None}
    assert capsys.readouterr().out.strip() == line


def test_rung3_names_the_hand_off_and_its_cost(ws, monkeypatch, capsys):
    res = _state()
    res["case"]["rung3"] = {"handoff_md": "cases/c1/rung3.md", "cost_text": "about 2 GPU-hours"}
    monkeypatch.setattr(rung3, "prepare", Stage(res))
    assert _run(ws, "case", "rung3", "c1") == 0
    assert capsys.readouterr().out.splitlines()[0] == \
        "hand-off: cases/c1/rung3.md (cost about 2 GPU-hours)"


@pytest.mark.parametrize("gain, lines", [
    ({"study": "s2", "metric": "ttft", "stat": "p90", "before": 120.0, "after": 90.5,
      "change": -29.5},
     ["study: s2", "sim2real ttft p90: 120 ms -> 90.5 ms (-29.5 ms)"]),
    ({"study": "s2", "metric": "ttft", "stat": "p90", "change": None, "why": "no requests",
      "held": False, "held_why": "too few days"},
     ["study: s2", "sim2real ttft p90: not measured: no requests",
      "held: False (too few days)"]),
])
def test_rung3_import_prints_the_gain_or_why_not(ws, monkeypatch, capsys, gain, lines):
    fake = Stage(_state(state="imported", gain=gain, next="Next: draft"))
    monkeypatch.setattr(rung3, "import_results", fake)
    assert _run(ws, "case", "rung3-import", "c1", "--results", "runs/r1", "--who", "Avery",
                "--id", "t1") == 0
    assert str(fake.args[2]) == "runs/r1"
    assert fake.kw == {"who": "Avery", "source": "chat", "cap_id": "t1"}
    out = capsys.readouterr().out.splitlines()
    assert out[:len(lines) + 1] == [*lines, "Next: draft"]


def test_rung3_import_already_done_prints_only_the_state(ws, monkeypatch, capsys):
    monkeypatch.setattr(rung3, "import_results", Stage(_state(state="already")))
    assert _run(ws, "case", "rung3-import", "c1", "--results", "runs/r1", "--who", "Avery") == 0
    assert capsys.readouterr().out.splitlines()[0].startswith("c1: already; ")


# --------------------------------------------------------------------------- #
# Inbox, approvals and memory


def test_inbox_all_lists_handled_items_too(ws, monkeypatch, capsys):
    rows = [{"item_id": "it-1", "kind": "plan-go", "case_id": "c1", "state": "handled"}]
    monkeypatch.setattr(inbox, "walk", lambda ws: rows)
    assert cli_main(["inbox", "--workspace", str(ws)]) == 0
    assert capsys.readouterr().out.strip() == "No inbox item waits on you."
    assert cli_main(["inbox", "--workspace", str(ws), "--all"]) == 0
    assert capsys.readouterr().out.strip() == "it-1  [plan-go]  finding c1  handled"


def test_inbox_show_prints_the_suggestion_and_skips_a_missing_affects(ws, monkeypatch, capsys):
    item = {"item_id": "it-2", "kind": "question", "case_id": None, "short_code": None}
    monkeypatch.setattr(inbox, "find_item", lambda ws, iid: item)
    monkeypatch.setattr(inbox, "status", lambda ws, it: "open")
    monkeypatch.setattr(inbox, "item_text", lambda it: "the full words\n")
    monkeypatch.setattr(apply_mod, "choices_for", lambda it: ["yes", "no"])
    monkeypatch.setattr(guide, "item_plain_for", lambda ws, it, words: {
        "ask": "is it on?", "choices": [{"choice": "yes", "plain": "it is"},
                                        {"choice": "no", "plain": ""}],
        "suggest": "Ascender suggests yes."})
    assert cli_main(["inbox", "show", "it-2", "--workspace", str(ws)]) == 0
    assert capsys.readouterr().out.splitlines() == [
        "it-2  [question]  waiting on you  finding -", "choices: yes, no",
        "In plain words: is it on?", "  yes: it is", "Ascender suggests yes.",
        "The full text:", "the full words"]


def test_approvals_start_approved_starts_them_before_listing(ws, monkeypatch, capsys):
    order = []
    monkeypatch.setattr(approvals_mod, "local", lambda ws: "appr")
    monkeypatch.setattr(apply_mod, "start_approved",
                        lambda ws, by, appr: order.append(("start", by, appr)))
    monkeypatch.setattr(apply_mod, "listing",
                        lambda ws, appr: order.append(("list", appr)) or {"rows": []})
    monkeypatch.setattr(apply_mod, "lines", lambda doc: ["one go"])
    assert cli_main(["approvals", "--workspace", str(ws), "--start-approved"]) == 0
    assert order == [("start", "agent session", "appr"), ("list", "appr")]
    assert capsys.readouterr().out.strip() == "one go"


class Memory:
    def __init__(self, doc=None, facts=()):
        self.doc, self._facts, self.asked = doc, list(facts), []

    def for_case(self, case):
        self.asked.append(case)
        return self.doc

    def facts(self, cluster, repo=None, tags=()):
        self.asked.append((cluster, repo, tuple(tags)))
        return self._facts


def test_memory_facts_for_a_case_names_what_is_unchecked(ws, monkeypatch, capsys):
    mem = Memory(doc={"components": ["router"], "conditions": [], "left_out": [
        {"path": "k/f2.md", "why": "other repo"}], "facts": [
        {"path": "k/f1.md", "type": "limit", "title": "Queue cap", "unchecked": ["version"]}]})
    monkeypatch.setattr(memory, "local", lambda ws: mem)
    monkeypatch.setattr(store.LocalWorkQueue, "get", lambda self, cid: {"case_id": cid})
    assert cli_main(["memory", "facts", "--workspace", str(ws), "--case", "c1"]) == 0
    assert mem.asked == [{"case_id": "c1"}]
    assert capsys.readouterr().out.splitlines() == [
        "Facts for finding c1 (components: router; conditions stated: 0):",
        "k/f1.md  [limit]  Queue cap", "    unchecked here: version"]


def test_memory_facts_lists_the_clusters_facts(ws, monkeypatch, capsys):
    (ws / "cluster.yaml").write_text("cluster_id: demo-cluster\n", encoding="utf-8")
    mem = Memory(facts=[{"path": "k/f1.md", "type": "limit", "title": "Queue cap"}])
    monkeypatch.setattr(memory, "local", lambda ws: mem)
    assert cli_main(["memory", "facts", "--workspace", str(ws), "--repo", "r1",
                     "--tag", "queue"]) == 0
    assert mem.asked == [("demo-cluster", "r1", ("queue",))]
    assert capsys.readouterr().out.strip() == "k/f1.md  [limit]  Queue cap"


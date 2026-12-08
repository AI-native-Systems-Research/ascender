"""What waits on you, in a line or two (ascender/notices.py), and the
item heading that names its finding (inbox.finding_heading; findings guide
design, owner 2026-11-25, "Telling you" and "Inbox items")."""
from __future__ import annotations

from pathlib import Path

import pytest

from ascender import guide, inbox, notices

import guide_fakes as gf
import test_phase3_tick_safety as tick_safety
from words_check import old_words


@pytest.fixture
def ws(tmp_path):
    return gf.Workspace(tmp_path / "ws")


def rich(w: gf.Workspace) -> dict[str, str]:
    w.case("c-run", title="Slow first replies on oak", stage="run")
    w.case("c-plan", title="Too many errors on elm", pool="elm", stage="plan-review")
    w.case("c-ask", title="All 8 prefill pods are slow", stage="open")
    w.tick(gf.DAY, signals=3)
    ids = {"run": w.go_item("launch-approval", case_id="c-run"),
           "plan": w.go_item("plan-approval", case_id="c-plan"),
           "pods": w.go_item("draft-approval", case_id="c-ask"),
           "q": w.item("blind-spot", case_id="c-ask"),
           "other": w.item("traffic-stop", key=["oak"]),
           "answered": w.go_item("issue-approval", case_id="c-plan", key=["x"]),
           "handled": w.item("due", case_id="c-run", key=["h"])}
    w.answer(ids["answered"], "go")
    w.handle(ids["handled"])
    return ids


def test_the_decisions_and_questions_are_the_maps_item_for_item(ws):
    rich(ws)
    w = notices.waiting(ws.root)
    top = guide.build_map(ws.root)["top"]
    assert sorted(r["item_id"] for r in w["decisions"]) == \
        sorted(r["item_id"] for r in top["decisions"])
    assert sorted(r["item_id"] for r in w["questions"]) == \
        sorted(r["item_id"] for r in top["questions"])
    assert w["problems"] == []


def test_the_lines_name_the_findings_titles_and_no_item_id(ws):
    ids = rich(ws)
    text = "\n".join(notices.lines(notices.waiting(ws.root)))
    assert text.startswith("3 decisions wait on you: ")
    for t in ("Slow first replies on oak", "Too many errors on elm",
              "All 8 prefill pods are slow"):
        assert f'"{t}"' in text
    assert "2 questions wait on you: " in text
    assert "1 item not about one finding" in text
    for iid in ids.values():
        assert iid not in text
    assert old_words(text) == []


def test_nothing_waiting_says_so_in_one_line(ws):
    assert notices.lines(notices.waiting(ws.root)) == ["No decision waits on you."]
    assert notices.count_line(notices.waiting(ws.root)) == "No decision waits on you."
    assert notices.notify_text(notices.waiting(ws.root)) == ""


def test_the_notify_line_is_titles_only_with_lone_numbers_hidden(ws):
    rich(ws)
    text = notices.notify_text(notices.waiting(ws.root))
    # The order `ascender cases` uses: same goal and day here, so by ID.
    assert text == ('3 decisions wait on you: "All N prefill pods are slow"; '
                    '"Too many errors on elm"; "Slow first replies on oak".')
    assert "\n" not in text


@pytest.mark.parametrize("title, want", [
    ("TTFT p95 3100ms on chat-a, 12 of 40 pods", "TTFT p95 Nms on chat-a, N of N pods"),
    ("p95 wait 3.1s on chat-a", "p95 wait Ns on chat-a"),
    ("queue 1.5x peers", "queue Nx peers"),
    ("errors up 12% on G1", "errors up N% on G1"),
    ("M70 pool at 0,75 load", "M70 pool at N load"),
])
def test_the_notify_line_hides_numbers_with_units_too(title, want):
    """A cluster figure often has its unit joined to it; it must not leave
    through the owner's command (design: "never numbers from the cluster")."""
    w = {"decisions": [{"item_id": "i-1", "kind": "plan-approval", "case_id": "c-1",
                        "title": title, "day": "2026-11-25"}]}
    assert notices.notify_text(w) == f'1 decision waits on you: "{want}".'


def test_the_notify_line_is_cut_and_says_how_many_more(ws):
    for i in range(12):
        ws.case(f"c-{i:02d}", title=f"A rather long made-up finding title, number {chr(97 + i)} "
                + "x" * 40)
        ws.go_item("launch-approval", case_id=f"c-{i:02d}")
    text = notices.notify_text(notices.waiting(ws.root))
    assert len(text) <= notices.MAX_LINE
    assert text.startswith("12 decisions wait on you: ")
    assert "more." in text


def test_two_gos_on_one_finding_name_it_once(ws):
    ws.case("c-1", title="One finding", stage="run")
    ws.go_item("launch-approval", case_id="c-1")
    ws.go_item("rung3-approval", case_id="c-1")
    assert notices.notify_text(notices.waiting(ws.root)) == \
        '2 decisions wait on you: "One finding".'


def test_a_bad_case_file_is_a_problem_not_a_crash(ws):
    ws.case("c-1", title="One finding", stage="run")
    ws.go_item("launch-approval", case_id="c-1")
    (ws.root / "cases" / "c-bad").mkdir(parents=True)
    (ws.root / "cases" / "c-bad" / "case.json").write_text("{not json", encoding="utf-8")
    w = notices.waiting(ws.root)
    assert len(w["decisions"]) == 1 and w["problems"]


def test_notices_writes_nothing(ws):
    rich(ws)
    before = gf.tree(ws.root)
    w = notices.waiting(ws.root)
    notices.lines(w), notices.notify_text(w), notices.count_line(w)
    assert gf.tree(ws.root) == before


def test_the_tick_may_import_notices():
    """The tick's code may import it: it stays out of the case steps and
    the runtime, starts no program and names no go in its text."""
    mods = tick_safety.closure("ascender.notices")
    assert tick_safety.forbidden_modules(mods) == []
    src = Path(mods["ascender.notices"]).read_text(encoding="utf-8")
    assert "subprocess" not in src
    import ast
    tree = ast.parse(src)
    docs = tick_safety._docstrings(tree)
    words = [n.value for n in ast.walk(tree) if isinstance(n, ast.Constant)
             and isinstance(n.value, str) and id(n) not in docs]
    assert not [w for w in words if tick_safety.forbidden_in(w)]


# --------------------------------------------------------------------------- #
# The item heading names its finding
# --------------------------------------------------------------------------- #


def _heading(path: Path) -> str:
    return next(l for l in inbox.item_text({"path": str(path)}).splitlines()
                if l.startswith("# "))


def test_an_item_about_a_finding_names_it_in_its_first_line(ws):
    ws.case("c-1", title="Slow first replies on oak")
    iid = ws.item("blind-spot", case_id="c-1", title="Which commit does oak run?")
    assert _heading(inbox.inbox_dir(ws.root) / f"{iid}.md") == \
        '# Finding "Slow first replies on oak" (c-1): Which commit does oak run?'


def test_an_item_naming_a_finding_not_there_names_its_id(ws):
    iid = ws.item("due", case_id="c-gone", title="A date has come")
    assert _heading(inbox.inbox_dir(ws.root) / f"{iid}.md") == \
        "# Finding c-gone: A date has come"


def test_an_item_with_no_finding_keeps_its_title(ws):
    iid = ws.item("traffic-stop", key=["oak"], title="Pool oak: the traffic check stopped")
    assert _heading(inbox.inbox_dir(ws.root) / f"{iid}.md") == \
        "# Pool oak: the traffic check stopped"


def test_the_heading_is_one_line_and_cut():
    h = inbox.finding_heading("c-1", "a\ntitle " + "y" * 300, "what\nis asked")
    assert "\n" not in h and "\u2028" not in h
    assert h.startswith('Finding "a title ') and h.endswith(": what is asked")
    assert len(h) < 200
    assert inbox.finding_heading("c-1", None, "x") == "Finding c-1: x"


def test_an_item_text_says_page_not_case_page(ws):
    ws.case("c-1", title="One finding")
    iid = ws.item("blind-spot", case_id="c-1", title="Which commit?")
    text = (inbox.inbox_dir(ws.root) / f"{iid}.md").read_text(encoding="utf-8")
    assert "case page" not in text
    assert "ascender-guide" in text


# --------------------------------------------------------------------------- #
# The shared word check itself
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("text", [
    "1 case opened", "Open cases, most important goal first", "3 signals; 2 attached",
    "a closed case", "Inbox: 2 open items", "the open inbox item"])
def test_the_word_check_finds_old_words(text):
    assert old_words(text)


@pytest.mark.parametrize("text", [
    "run `ascender case show c-1`", "see cases/c-1/case.json", "case_id: c-1",
    "the kind which-case", "ascender cases lists them", "the ascender-case skill",
    "signals/ticks.jsonl", "a change-signal", "```\nascender case open c-1\n```",
    "2 findings in progress; 3 flags; 1 waits on you"])
def test_the_word_check_passes_what_keeps_its_name(text):
    assert old_words(text) == []

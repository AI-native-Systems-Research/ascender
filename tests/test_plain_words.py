"""Plain words for the owner (owner, 2026-11-30: "the plans and questions use
a lot of jargon; I need simpler language and a simple explanation about what
it affects, as well as easy to understand suggestions").

Every question kind and every choice gets plain words; Ascender's notes give
each finding an "In short" and a "What it affects"; the map and the page show
them first; and the item's own text is never changed (a go card is locked to
the byte).
"""
from __future__ import annotations

import hashlib

import pytest

import guide_fakes as gf
from ascender import guide, inbox, plain


@pytest.fixture
def ws(tmp_path):
    return gf.Workspace(tmp_path / "ws")


def test_every_inbox_kind_has_a_plain_ask_and_what_it_affects():
    for kind in inbox.KINDS:
        spec = plain.KINDS.get(kind)
        assert spec, kind
        assert spec["ask"].strip() and spec["affects"].strip(), kind


def _code_choices():
    """Every (kind, choice) the code writes, from the modules that write them."""
    from ascender import codereview
    from ascender.cases import apply, followup, staleness
    from ascender.changes import objective_watch
    from ascender.changes import run as changes_run
    from ascender.seams import actions
    out = [(k, c) for k, cs in apply.GO_CHOICES.items() for c in cs]
    out += [("staleness", c) for c in staleness.CHOICES]
    out += [("code-review", c["choice"]) for c in codereview.ASK_CHOICES + codereview.DRAFT_CHOICES]
    out += [("pool-change", c) for cs in changes_run._POOL_CHOICES.values() for c, _ in cs]
    out += [("objective-change", c["choice"]) for c in objective_watch.CHOICES]
    out += [("follow-up", c["choice"]) for c in followup.JUDGE_CHOICES]
    out += [("handoff", c["choice"]) for c in actions.HANDOFF_CHOICES]
    from ascender.cases import no_goal
    out += [("no-effect", c["choice"]) for c in no_goal.NO_EFFECT_CHOICES]
    out += [("waste-goal", c["choice"]) for c in no_goal.WASTE_CHOICES]
    # Written inline where the item is made (tick, changes.run, group,
    # knowledge, rules, rung3, stages).
    out += [("epp-rollout", "confirm-epp"), ("epp-rollout", "wait"),
            ("epp-rollout", "active-active"),
            ("traffic-stop", "confirm-epp"), ("traffic-stop", "wait"),
            ("change-recheck", "keep-open"), ("change-recheck", "close-again"),
            ("metric-change", "approve"), ("metric-change", "ignore"),
            ("grouping-unsure", "one-case"), ("grouping-unsure", "separate"),
            ("merge-offer", "merge"), ("merge-offer", "keep-apart"),
            ("fact-approval", "approve"), ("fact-approval", "reject"),
            ("rule-approval", "approve"), ("rule-approval", "reject"),
            ("rule-promotion", "approve"), ("rule-promotion", "decline"),
            ("rule-change", "approve"), ("rule-change", "reject"),
            ("rung3-results", "ready"), ("rung3-results", "abandon"),
            ("blind-spot", "supply"), ("blind-spot", "unknown"),
            ("hand-score", "scored"), ("due", "run"), ("due", "later"),
            ("grouping-unsure", "say"), ("setup", "fixed")]
    return out


def test_every_choice_the_code_writes_has_plain_words():
    missing = [(k, c) for k, c in _code_choices() if not plain.choice_words(k, c)]
    assert not missing


def test_a_blind_spot_on_a_commit_says_which_version_is_asked():
    it = {"kind": "blind-spot", "pool_id": "maple", "day": "2026-11-30",
          "choices": ["supply", "unknown"]}
    words = ('# Finding "A decode pod computed some prompt tokens" (maple-1): '
             "A value this finding needs: commit:vllm\n")
    p = plain.item_plain(it, words)
    assert "which version of vllm (its git commit) the pool was running" in p["ask"]
    assert '"A decode pod computed some prompt tokens" waits' in p["affects"]
    assert [c["plain"] for c in p["choices"]][0].startswith("I know it")


def test_a_grouping_question_keeps_the_agents_own_question():
    it = {"kind": "grouping-unsure", "pool_id": "oak", "choices": ["one-case", "separate"]}
    p = plain.item_plain(it, "# Grouping question: x\n\nIts question: Is this one cause?\n")
    assert p["ask"].endswith("Its question: Is this one cause?")
    assert "pool oak" in p["ask"]


def test_the_notes_plain_lines_are_read_and_left_out_of_the_details():
    notes = {"text": "In short: one pod is slow.\n- **What it affects:** time per output token (TPOT)\n\n"
                     "In plain words (item-1): which version ran?\n\nMore detail here.\n"
                     "Ascender recommends: wait, because it is small.\n"}
    assert plain.notes_plain(notes) == {
        "short": "one pod is slow.", "affects": "time per output token (TPOT)", "title": None, "why": None,
        "todo": None, "sure": None, "ruled_out": [], "not_known": []}
    assert plain.item_note(notes, "item-1") == "which version ran?"
    assert plain.item_note(notes, "item-2") is None
    rest = plain.notes_details(notes["text"])
    assert "In short" not in rest and "What it affects" not in rest
    assert "In plain words" not in rest
    assert "More detail here." in rest and "Ascender recommends: wait" in rest
    assert plain.notes_plain(None) == {
        "short": None, "affects": None, "title": None, "why": None, "todo": None,
        "sure": None, "ruled_out": [], "not_known": []}


def test_the_map_shows_in_short_and_the_question_in_plain_words(ws):
    ws.case("oak-1", stage="open", waiting="blind-spot")
    a = ws.item("blind-spot", case_id="oak-1", key=["a"])
    b = ws.item("blind-spot", case_id="oak-1", key=["b"])
    ws.notes("oak-1", f"In short: replies are a bit slow.\nWhat it affects: users' wait.\n"
                      f"In plain words ({b}): how many copies of the model run?\nDetail.\n")
    doc = guide.build_map(ws.root)
    f = doc["findings"][0]
    assert (f["plain"]["short"], f["plain"]["affects"]) == \
        ("replies are a bit slow.", "users' wait.")
    w = {x["item_id"]: x for s in f["steps"] for x in s["waits"]}
    assert w[b]["plain"]["ask"] == "how many copies of the model run?"
    assert w[a]["plain"]["ask"].startswith("Ascender needs a fact it could not find")
    t = "\n".join(guide.render(doc))
    assert "  In short: replies are a bit slow." in t
    assert "  What it affects: users' wait." in t
    assert "In plain words: how many copies of the model run?" in t
    lines = t.splitlines()
    i = lines.index("  What it means (notes by Ascender, " + f["notes"]["date"] + "):")
    assert lines[i + 1] == "    Detail."


def test_with_no_notes_in_short_says_none_is_written(ws):
    ws.case("oak-1", stage="open", waiting="blind-spot")
    t = "\n".join(guide.render(guide.build_map(ws.root)))
    assert f"In short: {plain.NO_SHORT}" in t


def test_the_page_shows_the_plain_words_first_and_leaves_the_item_as_it_is(ws):
    from ui_fakes import Running
    ws.case("oak-1", stage="open", waiting="blind-spot")
    iid = ws.item("staleness", case_id="oak-1", key=["s"])
    go = ws.go_item("draft-approval", case_id="oak-1")
    ws.notes("oak-1", "In short: replies are a bit slow.\nWhat it affects: users' wait.\n")
    paths = [inbox.inbox_dir(ws.root) / f"{x}.md" for x in (iid, go)]
    before = [hashlib.sha256(p.read_bytes()).hexdigest() for p in paths]
    r = Running(ws.root)
    try:
        cards = r.cards("needs")
        page = r.finding("oak-1")
        box = r.item(iid)
    finally:
        r.stop()
    # Needs you has a card for each ask; the finding's pane shows the plain
    # words, and so does each item's own pane, with its full text below.
    assert {iid, go} <= {c["id"] for c in cards}
    assert page["finding"]["plain"]["short"] == "replies are a bit slow."
    assert page["finding"]["plain"]["affects"] == "users' wait."
    asks = {k: (v.get("plain") or {}).get("ask") or "" for k, v in page["items"].items()}
    assert asks[iid] and "finished studying" in asks[go]      # the go's plain ask
    assert box["item"]["plain"]["ask"] and box["item"]["words"]
    assert after_same(paths, before)


def after_same(paths, before):
    return [hashlib.sha256(p.read_bytes()).hexdigest() for p in paths] == before


def test_a_plans_plain_section_is_read_without_its_comments_or_empty_lines():
    text = ("# x — method plan\n\n## In plain words\n\n<!-- For the owner.\n  more -->\n\n"
            "- **What we want to find out:** why replies got slow on one evening.\n"
            "- **What it affects:**\n"
            "- **What it costs:** nothing; it reads saved data.\n\n## Methods chosen\n- a\n")
    assert plain.plan_plain(text) == ["What we want to find out: why replies got slow on one "
                                      "evening.", "What it costs: nothing; it reads saved data."]
    assert plain.plan_plain("# no section\n") == []


def test_the_plan_template_has_the_plain_section():
    from pathlib import Path
    tmpl = (Path(__file__).resolve().parents[1] / "skills" / "investigation" / "assets"
            / "plan.md.tmpl").read_text()
    assert "## In plain words" in tmpl
    for line in ("What we want to find out", "What it affects", "What it costs",
                 "What Ascender suggests"):
        assert f"- **{line}:**" in tmpl


def test_the_go_card_shows_the_plans_plain_words_first(ws):
    from ascender.cases import store
    p = gf.plan(2, approved=gf.approval("plan"))
    p["file"] = "cases/oak-1/studies/oak-1/plan.md"
    ws.case("oak-1", stage="run", checkouts=[gf.checkout()], plan=p, rung=2)
    f = store.case_dir(ws.root, "oak-1") / "studies" / "oak-1" / "plan.md"
    f.parent.mkdir(parents=True)
    f.write_text("# plan\n\n## In plain words\n\n- **What it costs:** about $6.\n\n## Next\n")
    ws.go_item("launch-approval", case_id="oak-1", key=["launch", "oak-1"])
    doc = guide.build_map(ws.root, case_id="oak-1")
    card = next(w["card"] for x in doc["findings"] for s in x["steps"] for w in s["waits"]
                if w.get("card"))
    assert card["plan_plain"] == ["What it costs: about $6."]
    lines = guide.card_lines(card)
    i = lines.index("The plan, in plain words:")
    assert lines[i + 1] == "  What it costs: about $6."


def test_a_plan_file_outside_the_finding_is_not_read(ws):
    p = gf.plan(2, approved=gf.approval("plan"))
    p["file"] = "cluster.yaml"
    ws.case("oak-1", stage="run", checkouts=[gf.checkout()], plan=p, rung=2)
    ws.go_item("launch-approval", case_id="oak-1", key=["launch", "oak-1"])
    doc = guide.build_map(ws.root)
    card = next(w["card"] for x in doc["findings"] for s in x["steps"] for w in s["waits"]
                if w.get("card"))
    assert card["plan_plain"] == []


def test_the_skills_that_write_notes_ask_for_the_plain_lines():
    from pathlib import Path
    skills = Path(__file__).resolve().parents[1] / "skills"
    assert (skills / "ascender-tick" / "plain-words.md").is_file()
    for name in ("ascender-tick", "ascender-case", "ascender-guide"):
        t = " ".join((skills / name / "SKILL.md").read_text().split())
        assert "plain-words.md" in t, name
        assert "In short:" in t and "What it affects:" in t, name
        assert "In plain words (ITEM ID)" in t, name
    for name in ("ascender-inbox", "investigation", "ascender-bootstrap"):
        t = (skills / name / "SKILL.md").read_text()
        assert "plain" in t.lower(), name
    guide_text = (skills / "ascender-tick" / "plain-words.md").read_text()
    for line in ("In short:", "What it affects:", "Ascender recommends:",
                 "In plain words (ITEM ID):"):
        assert line in guide_text


def test_items_on_no_finding_get_plain_words_and_a_guess_from_the_other_notes(ws, capsys):
    import io
    from ascender import moving_on
    stop = ws.item("traffic-stop", case_id=None, key=["oak"])
    other = ws.item("grouping-unsure", case_id=None, key=["g"])
    text = (f"In plain words ({stop}): Which router does pool oak use now?\n"
            f"Ascender's best guess ({stop}): the new one, because all traffic goes there.\n"
            "Ascender's best guess: a line naming no item is not used here.\n")
    args = moving_on.argparse.Namespace(workspace=str(ws.root), case_id=None, other=True,
                                        by="a test")
    assert moving_on._notes_cmd(args, out=lambda *_: None, stdin=io.StringIO(text)) == 0
    doc = guide.build_map(ws.root)
    w = {x["item_id"]: x for x in doc["other"]}
    assert w[stop]["plain"]["ask"] == "Which router does pool oak use now?"
    assert w[stop]["best_guess"]["text"] == "the new one"
    assert "best_guess" not in w[other]
    t = "\n".join(guide.render(doc))
    assert "In plain words: Which router does pool oak use now?" in t
    assert "Ascender's best guess: the new one, because all traffic goes there" in t
    it = inbox.find_item(ws.root, stop)
    assert guide.item_plain_for(ws.root, it)["ask"] == "Which router does pool oak use now?"


def test_the_notes_command_wants_an_id_or_other_but_not_both(ws):
    import io
    from ascender import moving_on
    said = []
    for cid, other in ((None, False), ("oak-1", True)):
        args = moving_on.argparse.Namespace(workspace=str(ws.root), case_id=cid, other=other,
                                            by="a test")
        assert moving_on._notes_cmd(args, out=said.append, stdin=io.StringIO("x")) == 1
    assert all(x.startswith("STOPPED: give a finding ID, or --other") for x in said)


def test_the_item_page_shows_ascenders_suggestion_for_an_item(ws):
    from ui_fakes import Running
    ws.case("oak-1", stage="open", waiting="blind-spot")
    iid = ws.item("blind-spot", case_id="oak-1", key=["v"])
    ws.notes("oak-1", f"In short: x.\nAscender's best guess ({iid}): wait, because it comes "
                      "by itself.\n")
    it = inbox.find_item(ws.root, iid)
    assert guide.item_plain_for(ws.root, it)["suggest"].startswith(
        "Ascender's best guess: wait, because it comes by itself")
    r = Running(ws.root)
    try:
        box = r.item(iid)
    finally:
        r.stop()
    assert box["item"]["plain"]["suggest"].startswith(
        "Ascender's best guess: wait, because it comes by itself")
    assert box["ref"]["best_guess"]["said"].startswith(      # what the pane draws
        "Ascender's best guess: wait, because it comes by itself")

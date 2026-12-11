"""When a study can't tell, Ascender brings its own leads (draft,
2026-12-10): what it already checked, and 3 to 5 places it would look next,
first one first, each with what it would show, the data or code it uses,
what it costs, how likely it seems and what the study saw that points
there. The question shows them (item, page, map), and a try-again starts
from them and the owner's note, not from the old question alone.

Temp workspaces only (tests/phase4_fakes.World, the no-cost fake engine),
played by tests/scheduled_fakes.Session. Made-up findings and leads; no
real data, no network, no cluster.
"""
from __future__ import annotations

import copy
import json
from pathlib import Path

import pytest

from ascender import guide, inbox, moving_on as M, unattended
from ascender.cases import apply as apply_mod, stages, store
from ascender.ui import pages
from phase4_fakes import world  # noqa: F401  (fixture)
from scheduled_fakes import LEADS, Session, turn_on


def _case(w):
    return store.LocalWorkQueue(w.ws).get(w.case_id)


def _asked(w, monkeypatch):
    """Rule on, unattended: the answer can't tell, so the session asks with
    its leads (scheduled_fakes.LEADS) and gives no verdict."""
    turn_on(w)
    monkeypatch.setenv(unattended.ENV, "1")
    s = Session(w, default={"level": "cant-tell"})
    s.run()
    (iid,) = s.asked
    return iid


# --------------------------------------------------------------------------- #
# The leads document
# --------------------------------------------------------------------------- #


def test_good_leads_are_kept_in_order():
    doc = stages.check_leads(LEADS)
    assert [x["look"] for x in doc["leads"]] == [x["look"] for x in LEADS["leads"]]
    assert doc["checked"][0]["found"] == "even across pods; no pod stands out"
    assert doc["leads"][1]["not_yet"].startswith("the saved tails")


@pytest.mark.parametrize("change, says", [
    (lambda d: d["leads"][0].pop("saw"), "lead 1 has no saw"),
    (lambda d: d["leads"][0].update(cost="a lot"), "cost is one of"),
    (lambda d: d["leads"][0].update(likely="sure"), "likely is one of"),
    # look first: a free lead must say why it was not run before asking
    (lambda d: d["leads"][1].pop("not_yet"), "run it before asking"),
    (lambda d: d["leads"].pop(), "bring 3 to 5"),
    (lambda d: d["leads"].extend(copy.deepcopy(d["leads"])), "at most 5"),
    (lambda d: d["checked"][0].pop("found"), "checked 1 needs"),
])
def test_bad_leads_are_refused(change, says):
    doc = copy.deepcopy(LEADS)
    change(doc)
    with pytest.raises(stages.StageError, match=says):
        stages.check_leads(doc)


def test_fewer_leads_need_a_reason():
    doc = {"leads": LEADS["leads"][:1], "few_why": "only one thing bears on it"}
    assert stages.check_leads(doc)["few_why"] == "only one thing bears on it"
    assert "Only these leads, because: only one thing" in stages.render_leads(
        stages.check_leads(doc))


def test_the_rendered_section_starts_with_lead_1():
    text = stages.render_leads(stages.check_leads(LEADS))
    assert text.index("## What Ascender already checked") \
        < text.index("## Where Ascender would look next")
    assert "Ascender would start with lead 1." in text
    assert text.index("1. the decode pods' config") < text.index("2. the server start-up")
    assert "Cost: a read-only capture from the cluster (needs your go" in text
    assert "Not run yet because: the saved tails hold no start-up lines" in text


# --------------------------------------------------------------------------- #
# Asking: the item, the record, the map and the page
# --------------------------------------------------------------------------- #


def test_the_question_shows_the_leads_everywhere(world, monkeypatch):
    w = world
    iid = _asked(w, monkeypatch)
    (bs,) = _case(w)["blind_spots"]
    assert [x["look"] for x in bs["leads"]["leads"]] == [x["look"] for x in LEADS["leads"]]
    words = Path(w.item(iid)["path"]).read_text(encoding="utf-8")
    assert "## Where Ascender would look next" in words
    assert "3. a simulator run at two KV sizes" in words
    # the event says how many leads it brought
    ev = [e for e in store.LocalWorkQueue(w.ws).events(w.case_id)
          if e["kind"] == "blind-spot"][-1]
    assert ev["detail"]["leads"] == 3
    # the map: how many, and the one Ascender would start with
    text = "\n".join(guide.render(guide.build_map(w.ws)))
    line = next(l for l in text.splitlines() if iid in l and "YOUR INPUT" in l)
    assert "Ascender brings 3 leads; it would start with: the decode pods' config." in line
    # the page: every lead, unfolded, in the plain block
    it = inbox.find_item(w.ws, iid)
    html = pages.plain_item(guide.item_plain_for(w.ws, it))
    assert "Where Ascender would look next" in html and "What Ascender already checked" in html
    assert html.count("<li>") == 4


def test_ask_try_again_without_leads_is_refused(world, monkeypatch, capsys):
    """The command needs --leads: a question with no ideas of its own is
    what this change stops."""
    w = world
    turn_on(w)
    monkeypatch.setenv(unattended.ENV, "1")
    s = Session(w, default={"level": "cant-tell"})
    real = s.do

    def upto(e):
        if e["step"] == "verdict":
            raise KeyboardInterrupt
        return real(e)

    s.do = upto
    with pytest.raises(KeyboardInterrupt):
        s.run()
    from ascender import cli
    rc = cli.main(["case", "ask-try-again", w.case_id, "--workspace", str(w.ws), "--key",
                   "cant-tell:x", "--question", "q", "--why", "w"])
    assert rc != 0 and "give --leads FILE" in capsys.readouterr().out
    assert not _case(w)["blind_spots"]


def test_the_codes_own_question_says_it_has_no_leads(world, monkeypatch):
    """An unattended "can't tell" verdict is refused and the code asks by
    itself; it has no leads of its own, and says so."""
    w = world
    turn_on(w)
    monkeypatch.setenv(unattended.ENV, "1")
    s = Session(w)
    real = s.do

    def upto(e):
        if e["step"] == "verdict":
            raise KeyboardInterrupt
        return real(e)

    s.do = upto
    with pytest.raises(KeyboardInterrupt):
        s.run()
    with pytest.raises(unattended.Refused):
        stages.verdict(w.ws, w.case_id, level="cant-tell", reason="nobody recorded it",
                       by="t", missing=["kv-size"], conditions={"commit": w.commit},
                       workaround=False, tools=w.tools())
    (bs,) = _case(w)["blind_spots"]
    words = Path(w.item(bs["item_id"])["path"]).read_text(encoding="utf-8")
    assert "No leads, because: the session gave the verdict" in words
    text = "\n".join(guide.render(guide.build_map(w.ws)))
    assert "Ascender brings no leads." in text


# --------------------------------------------------------------------------- #
# Trying again starts from the leads and the owner's note
# --------------------------------------------------------------------------- #


def test_try_again_starts_from_the_note_and_the_leads(world, monkeypatch):
    w = world
    iid = _asked(w, monkeypatch)
    w.answer(iid, item=iid, choice="try-again", who="Avery",
             note="do lead 2 first, and also look at node moves")
    assert apply_mod.apply(w.ws, tools=w.tools(True), out=lambda x: None)["left"] == []
    c = _case(w)
    q = c["questions"][-1]
    text = q["text"]
    assert text.startswith("Try again. The owner's note (do this first, or as it says): "
                           "do lead 2 first, and also look at node moves")
    assert text.index("The owner's note") < text.index("Ascender's leads") \
        < text.index("Already checked, don't redo") < text.index("open question")
    assert "1. the decode pods' config" in text and "3. a simulator run" in text
    assert q["leads"]["leads"][0]["look"] == "the decode pods' config"
    # the new study's question carries them (Open builds it from the questions)
    assert "Ascender's leads from the last round" in stages._question(c)
    e = next(x for x in M.next_steps(w.ws)["findings"] if x["case_id"] == w.case_id)
    assert e["step"] == "open"


def test_try_again_with_no_note_still_starts_from_the_leads(world, monkeypatch):
    w = world
    iid = _asked(w, monkeypatch)
    w.answer(iid, item=iid, choice="try-again", who="Avery")
    assert apply_mod.apply(w.ws, tools=w.tools(True), out=lambda x: None)["left"] == []
    text = _case(w)["questions"][-1]["text"]
    assert "The owner's note" not in text
    assert text.startswith("Try again. Ascender's leads from the last round, first one first: "
                           "1. the decode pods' config.")


def test_an_old_question_with_no_leads_tries_again_as_before():
    b = {"question": "What KV size?"}
    assert stages.try_again_question(None, b) == "Try again: What KV size?"


# --------------------------------------------------------------------------- #
# A blind spot may bring leads too
# --------------------------------------------------------------------------- #


def test_a_blind_spot_may_bring_leads(world):
    w = world
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    path, evs = stages.ask_value(
        w.ws, c, key="decode-retries", question="Does the routing sidecar retry a reply "
        "request?", why="the code allows both", by="t",
        leads={"leads": LEADS["leads"][:1], "checked": []})
    q.save(c)
    q.add_events(w.case_id, evs)
    assert "1. the decode pods' config" in path.read_text(encoding="utf-8")
    assert _case(w)["blind_spots"][-1]["leads"]["leads"][0]["cost"] == "read-only-capture"
    # with none, as before
    c = q.get(w.case_id)
    path2, _ = stages.ask_value(w.ws, c, key="other", question="q", why="w", by="t")
    assert "Where Ascender would look next" not in path2.read_text(encoding="utf-8")


def test_the_leads_file_must_be_json(tmp_path):
    p = tmp_path / "leads.json"
    p.write_text("not json")
    with pytest.raises(stages.StageError, match="can't read"):
        stages.read_leads(str(p))
    p.write_text(json.dumps(LEADS))
    assert len(stages.read_leads(str(p))["leads"]) == 3
    assert stages.read_leads(None) is None

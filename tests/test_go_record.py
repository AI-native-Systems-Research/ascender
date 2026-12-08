"""Merge step 4, fold 8: the study's runtime database is the one record of
every go that is not a launch (ascender/investigation/runtime/goes.py).

For each kind (plan, draft, issue, rung 3; rung 3 also in
tests/test_phase7_rung3.py) and each source (inbox, chat, case page):
- using the go writes one row, naming its case, action, who and source;
- a second use is refused, by the row (one INSERT decides);
- one go never counts for two cases: an inbox item names its one case, and
  a typed go used for one case is refused for another;
- the go-used event is still written, as history (it names the go_id);
- an old go-used event (before the record, no go_id) still marks its go
  used, and the session-start listing shows both.
A launch go keeps its own row (`approvals`); nothing here changes it.
"""
from __future__ import annotations

import json

import pytest

from ascender import ledger
from ascender.cases import apply as apply_mod, stages, store
from ascender.investigation.runtime import goes
from ascender.seams import approvals as approvals_mod
from phase4_fakes import world  # noqa: F401  (fixture)
from test_phase4_cases import _final_answer, approved_plan, opened, planned


def _case(w, cid=None):
    return store.LocalWorkQueue(w.ws).get(cid or w.case_id)


def _used_events(w, cid=None):
    return [e for e in store.LocalWorkQueue(w.ws).events(cid or w.case_id)
            if e["kind"] == "go-used"]


def test_a_plan_go_from_the_inbox_is_one_row_and_its_event_is_history(world):
    w = world
    res = approved_plan(w)
    (row,) = goes.list_used(w.study())
    assert (row["kind"], row["case_id"], row["source"], row["who"], row["item_id"]) == \
        ("plan", w.case_id, "inbox", "Avery", res["item_id"])
    assert row["action"] == f"plan approval of {w.case_id}"
    (ev,) = _used_events(w)
    assert ev["detail"]["go_id"] == row["go_id"] and ev["detail"]["go"] == row
    # Used once: the row refuses the same answer again, at the check and at
    # the use itself.
    appr = approvals_mod.local(w.ws, w.tools())
    c = _case(w)
    plan_md = w.ws / c["plan"]["file"]
    with pytest.raises(approvals_mod.ApprovalError, match="already used"):
        appr.check_go(c, w.study(), "plan", plan_md, item=res["item_id"])
    facts = goes.check("plan", plan_md, item=w.ws / "inbox" / f"{res['item_id']}.md")
    with pytest.raises(approvals_mod.ApprovalError, match="already used"):
        appr.use_go(c, dict(facts, study=str(w.study())), for_what="again")
    assert len(goes.list_used(w.study())) == 1 and len(_used_events(w)) == 1


def test_a_typed_plan_go_is_used_once_and_never_for_a_second_case(world):
    w = world
    other = w.add_case("p1-20261121-y")
    res = planned(w)
    code = w.item(res["item_id"])["short_code"]
    quote = f"go {code}"
    stages.review_plan(w.ws, w.case_id, "approve", source="chat", who="Avery", quote=quote,
                       tools=w.tools())
    (row,) = goes.list_used(w.study())
    assert (row["source"], row["case_id"]) == ("chat", w.case_id)
    # The second case's study holds a plan with the same bytes (record_plan
    # refuses that, so it is put there by hand): its short code is the same,
    # and the go already used for the first case is refused for it.
    planned(w, other)
    c2 = _case(w, other)
    p2 = w.ws / c2["plan"]["file"]
    p2.write_bytes((w.ws / _case(w)["plan"]["file"]).read_bytes())
    appr = approvals_mod.local(w.ws, w.tools())
    with pytest.raises(approvals_mod.ApprovalError, match=f"already used.*{w.case_id}"):
        appr.check_go(c2, w.study(other), "plan", p2, quote=quote, who="Avery")
    facts = goes.check("plan", p2, quote=quote, who="Avery")
    with pytest.raises(goes.GoError, match=f"already used.*{w.case_id}"):
        goes.use(w.study(other), facts, case_id=other, action="x", runs_root=w.ws / "runs")
    assert goes.list_used(w.study(other)) == []


def test_an_inbox_go_names_the_one_case_it_is_for(world):
    w = world
    other = w.add_case("p1-20261121-y")
    res = planned(w)
    planned(w, other)
    w.answer(res["item_id"], item=res["item_id"], choice="go",
             code=w.item(res["item_id"])["short_code"], who="Avery")
    appr = approvals_mod.local(w.ws, w.tools())
    c2 = _case(w, other)
    with pytest.raises(approvals_mod.ApprovalError, match="is for finding"):
        appr.check_go(c2, w.study(other), "plan", w.ws / _case(w)["plan"]["file"],
                      item=res["item_id"])
    # The runtime refuses it on its own too, before anything is written.
    facts = goes.check("plan", w.ws / _case(w)["plan"]["file"],
                       item=w.ws / "inbox" / f"{res['item_id']}.md")
    with pytest.raises(goes.GoError, match="is for finding"):
        goes.use(w.study(other), facts, case_id=other, action="x", runs_root=w.ws / "runs")
    assert goes.list_used(w.study(other)) == [] and goes.list_used(w.study()) == []


def test_a_draft_go_is_its_row_and_the_case_keeps_it(world):
    w = world
    res = _final_answer(w)
    rows = goes.list_used(w.study())
    assert [g["kind"] for g in rows] == ["plan", "draft"]
    d = rows[1]
    assert (d["case_id"], d["source"], d["item_id"]) == (w.case_id, "inbox", res["item_id"])
    review = _case(w)["answer"]["review"]
    assert review["go_id"] == d["go_id"] and review["legacy"] is False
    assert not (w.study() / "reviews").exists()
    st = json.loads((w.study() / "status.json").read_text())
    assert st["history"][-1]["go"] == d["go_id"]


def test_an_issue_go_is_its_row(world):
    w = world
    approved_plan(w)
    issue = w.study() / "issue.md"
    issue.write_text(f"# The picker skips pod 0 (case {w.case_id})\n")
    appr = approvals_mod.local(w.ws, w.tools())
    card = appr.ask_go(_case(w), w.study(), "issue", issue)
    iid = card["item_path"].rsplit("/", 1)[1][:-3]
    w.answer(iid, item=iid, choice="go", code=card["short_code"], who="Avery")
    facts = appr.check_go(_case(w), w.study(), "issue", issue, item=iid)
    ev = appr.use_go(_case(w), facts, for_what="filing the issue")
    row = [g for g in goes.list_used(w.study()) if g["kind"] == "issue"]
    assert [g["go_id"] for g in row] == [ev["detail"]["go_id"]]
    with pytest.raises(approvals_mod.ApprovalError, match="already used"):
        appr.check_go(_case(w), w.study(), "issue", issue, item=iid)


def test_a_go_used_before_the_record_began_stays_used(world):
    """An old go-used event (no go_id) still marks its go used: it is never
    used again, though no row holds it."""
    w = world
    res = planned(w)
    w.answer(res["item_id"], item=res["item_id"], choice="go",
             code=w.item(res["item_id"])["short_code"], who="Avery")
    c = _case(w)
    old = ledger.make("go-used", who="Avery", source="inbox", cluster_id="c1", pool_id="p1",
                      case_id=w.case_id, key=["inbox", res["item_id"]],
                      at="2026-11-20T10:00:00Z",
                      detail={"use_key": ["inbox", res["item_id"]], "for": "plan approval",
                              "kind": "plan", "item_id": res["item_id"],
                              "short_code": c["plan"]["short_code"]})
    store.LocalWorkQueue(w.ws).add_events(w.case_id, [old])
    appr = approvals_mod.local(w.ws, w.tools())
    with pytest.raises(approvals_mod.ApprovalError, match="already used"):
        appr.check_go(c, w.study(), "plan", w.ws / c["plan"]["file"], item=res["item_id"])
    out = apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)
    assert out["done"] == [] and "already used" in out["left"][0]
    assert goes.list_used(w.study()) == [] and _case(w)["stage"] == "plan-review"
    # The session-start listing shows the old go once, from its event.
    rows = [r for r in apply_mod.listing(w.ws, appr)["approvals"] if r["what"] == "plan"]
    assert [(r["item_id"], r.get("go_id")) for r in rows] == [(res["item_id"], None)]


def test_the_listing_shows_each_go_once_from_its_row(world):
    w = world
    res = approved_plan(w)
    rows = [r for r in apply_mod.listing(w.ws, approvals_mod.local(w.ws, w.tools()))
            ["approvals"] if r["what"] == "plan"]
    (row,) = goes.list_used(w.study())
    assert [(r["item_id"], r["go_id"], r["used_for"]) for r in rows] == \
        [(res["item_id"], row["go_id"], row["action"])]


def test_unattended_a_typed_go_and_any_issue_or_rung3_go_write_no_row(world):
    w = world
    res = planned(w)
    code = w.item(res["item_id"])["short_code"]
    plan_md = w.ws / _case(w)["plan"]["file"]
    env = w.environ(unattended=True)
    for source in ("chat", "ui"):
        with pytest.raises(goes.GoError, match="(?i)unattended"):
            goes.check("plan", plan_md, quote=f"go {code}", who="Avery", source=source,
                       env=env)
    for kind in ("issue", "rung3"):
        with pytest.raises(goes.GoError):
            goes.check(kind, plan_md, item=w.ws / "inbox" / f"{res['item_id']}.md", env=env)
    assert goes.list_used(w.study()) == []


def test_a_study_db_outside_runs_is_read_too(world):
    """The cross-case read covers every case's study DB, wherever it is (an
    old study may keep its DB outside the workspace's runs/)."""
    w = world
    res = planned(w)
    code = w.item(res["item_id"])["short_code"]
    stages.review_plan(w.ws, w.case_id, "approve", source="chat", who="Avery",
                       quote=f"go {code}", tools=w.tools())
    (row,) = goes.list_used(w.study())
    db = goes.db_path(w.study())
    key = goes.use_key(row)
    empty = w.tmp / "no-runs"
    empty.mkdir()
    assert goes.used_elsewhere(key, runs_root=empty) is None
    assert goes.used_elsewhere(key, runs_root=empty, also=[db])["go_id"] == row["go_id"]
    appr = approvals_mod.local(w.ws, w.tools())
    assert db in appr._case_dbs()


@pytest.mark.parametrize("kind", ["draft", "issue"])
def test_a_typed_draft_or_issue_go_never_counts_for_a_second_case(world, kind):
    """Two cases' files with the same bytes share a short code; a typed go
    used for one is refused for the other (and an old go-used event for
    the same go blocks it too)."""
    w = world
    other = w.add_case("p1-20261121-y")
    opened(w)
    opened(w, other)
    text = f"# the same {kind} text in both cases\n"
    f1, f2 = w.study() / f"{kind}.md", w.study(other) / f"{kind}.md"
    f1.write_text(text)
    f2.write_text(text)
    appr = approvals_mod.local(w.ws, w.tools())
    code = goes.G.subject(kind, f1).code
    facts = appr.check_go(_case(w), w.study(), kind, f1, quote=f"go {code}", who="Avery")
    appr.use_go(_case(w), facts, for_what=f"{kind} of the first case")
    with pytest.raises(approvals_mod.ApprovalError, match=f"already used.*{w.case_id}"):
        appr.check_go(_case(w, other), w.study(other), kind, f2, quote=f"go {code}",
                      who="Avery")
    assert goes.list_used(w.study(other)) == []

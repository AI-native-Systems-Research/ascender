"""Routine plans, and Ascender's suggestion on a change re-check (issue #148,
part 2).

A test plan is routine when Ascender drafted it and saved it for this very
question: approving it starts nothing. It has no checks of its own, so the
map never says it "passed every check". A Spotlights round, a plan the
owner sent back, a plan that changed and a missing plan are not routine.

A change re-check gets Ascender's suggestion saved as a choice (`ascender
case recheck-recommend`), as a paused finding does; it chooses nothing.

Made-up workspaces in temp folders only; nothing here reads a real workspace.
"""
from __future__ import annotations

import hashlib

import pytest

import guide_fakes as gf
from ascender import guide, inbox, report, unattended
from ascender.cases import change_answers, stages, store
from ascender.cli import main as cli_main


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return gf.Workspace(tmp_path / "ws")


def _ref(doc, iid):
    refs = [w for f in list(doc["findings"]) + list(doc["done"]) for s in f["steps"]
            for w in s["waits"]] + list(doc["other"])
    [r] = [r for r in refs if r["item_id"] == iid]
    return r


def _planned(ws, cid="oak-1", *, methods=("code-reading",)):
    ws.case(cid, stage="plan-review")
    p = store.case_dir(ws.root, cid) / "study" / "plan.md"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"# A made-up plan for {cid}\n", encoding="utf-8")
    iid = ws.go_item("plan-approval", case_id=cid)
    ws.update(cid, plan={"file": str(p.relative_to(ws.root)),
                         "sha256": hashlib.sha256(p.read_bytes()).hexdigest(),
                         "item_id": iid, "fields": {"methods": list(methods)},
                         "approved": None})
    return iid, p


def test_a_plan_ascender_drafted_is_routine_and_claims_no_checks(ws):
    iid, _p = _planned(ws)
    ref = _ref(guide.build_map(ws.root), iid)
    r = ref["routine"]
    assert r["routine"] and ref["list"] == "routine" and r["suggests"] == inbox.GO
    assert r["own_checks"] is False and r["checks"] == []
    assert "no checks of its own" in r["why"]
    assert "passed every check" not in r["why"] and "every check" not in r["why"]
    # No condition row says yes to the rule's checks: a plan has none.
    assert [c["result"] for c in r["conditions"]] == ["yes", "yes", guide.NO_CHECKS]
    assert r["conditions"][2]["label"] == guide.PLAN_NO_CHECKS
    assert not any(c["result"] == "yes" and "check" in c["label"].lower()
                   for c in r["conditions"])
    # Nothing approved: the item still waits.
    assert inbox.status(ws.root, {"item_id": iid}) == "open"


@pytest.mark.parametrize("fields, words", [
    ({"waiting": store.PAUSED_STALE, "stale": {"item_id": "x", "days": [gf.DAY]}},
     "is paused"),
    ({"stage": "run"}, "is at run, not plan-review"),
    ({"status": "closed"}, "is done"),
])
def test_a_plan_on_a_finding_that_cant_take_a_plan_go_now_is_not_routine(ws, fields, words):
    iid, _p = _planned(ws)
    ws.update("oak-1", **fields)
    case = store.LocalWorkQueue(ws.root).get("oak-1")
    r = guide.routine(ws.root, inbox.find_item(ws.root, iid), case)
    assert not r["routine"] and r["failed"]["n"] == 3 and words in r["failed"]["detail"]
    # The owner's go would be refused too, for the same reason.
    with pytest.raises(stages.StageError, match=words):
        stages._need(case, "plan-review")


def test_a_plan_that_changed_since_it_was_saved_is_not_routine(ws):
    iid, p = _planned(ws)
    p.write_text("# A made-up plan, edited\n", encoding="utf-8")
    ref = _ref(guide.build_map(ws.root), iid)
    assert not ref["routine"]["routine"] and ref["list"] == "either-way"
    assert ref["routine"]["failed"]["n"] == 1


def test_a_plan_whose_file_is_gone_is_not_known(ws):
    iid, p = _planned(ws)
    p.unlink()
    r = _ref(guide.build_map(ws.root), iid)["routine"]
    assert not r["routine"] and r["failed"]["result"] == "not known"


def test_a_missing_plan_is_never_routine(ws):
    ws.case("oak-1", stage="plan-review")
    iid = ws.go_item("plan-approval", case_id="oak-1")
    r = _ref(guide.build_map(ws.root), iid)["routine"]
    assert not r["routine"] and r["failed"]["n"] == 1 and r["suggests"] is None
    assert not guide.routine(ws.root, inbox.find_item(ws.root, iid), None)["routine"]


def test_a_spotlights_round_is_not_routine(ws):
    iid, _p = _planned(ws, methods=("spotlights-static",))
    r = _ref(guide.build_map(ws.root), iid)["routine"]
    assert not r["routine"] and r["failed"]["n"] == 3 and "D4" in r["failed"]["detail"]


def test_a_plan_you_sent_back_is_not_routine(ws):
    iid, p = _planned(ws)
    ws.event("oak-1", stages.SENT_BACK["plan"][0], who="Avery", source="chat",
             detail={"sha256": hashlib.sha256(p.read_bytes()).hexdigest()})
    r = _ref(guide.build_map(ws.root), iid)["routine"]
    assert not r["routine"] and "sent this very plan back" in r["failed"]["detail"]


def test_with_the_rule_on_a_plan_is_still_only_read_here(ws):
    iid, _p = _planned(ws)
    ws.rule_on("Avery")
    r = _ref(guide.build_map(ws.root), iid)["routine"]
    assert r["routine"] and inbox.status(ws.root, {"item_id": iid}) == "open"


def test_other_items_on_the_map_get_their_list(ws):
    ws.case("oak-1", stage="open")
    blind = ws.item("blind-spot", case_id="oak-1")
    setup = ws.item("setup", case_id=None)
    doc = guide.build_map(ws.root)
    assert _ref(doc, blind)["list"] == "only-you"
    assert _ref(doc, setup)["list"] == "fix-here"
    assert not _ref(doc, blind)["routine"]["routine"]


def test_an_item_that_cant_be_read_is_not_known(ws, monkeypatch):
    iid, _p = _planned(ws)
    monkeypatch.setattr(guide, "_plan_routine", lambda *a: (_ for _ in ()).throw(
        OSError("made-up read error")))
    doc = guide.build_map(ws.root)
    r = _ref(doc, iid)["routine"]
    assert not r["routine"] and r["failed"]["result"] == "not known"
    assert any("made-up read error" in p for p in doc["problems"])


# --------------------------------------------------------------------------- #
# A change re-check: Ascender's suggestion, saved as a choice
# --------------------------------------------------------------------------- #

RECHECK_CHOICES = [{"choice": "keep-open", "means": "look again"},
                   {"choice": "close-again", "means": "the change does not touch it"},
                   {"choice": "say", "means": "something else"}]


def _recheck(ws, cid="oak-1"):
    ws.case(cid, stage="open")
    path, _ = inbox.write_item(
        ws.root, day=gf.DAY, kind="change-recheck", key=[cid], title="Reopened: a change",
        body="Made up for a test.", choices=RECHECK_CHOICES, cluster_id=gf.CLUSTER_ID,
        pool_id="oak", case_id=cid, at=f"{gf.DAY}T06:00:00Z")
    return path.stem


def test_the_suggestion_is_saved_as_a_choice_and_shown_beside_the_question(ws):
    iid = _recheck(ws)
    res = change_answers.recommend_recheck(ws.root, "oak-1", "close-again",
                                           because="the change is on another pool",
                                           by="agent session")
    assert res["state"] == "recommended" and res["item_id"] == iid
    rec = store.LocalWorkQueue(ws.root).get("oak-1")["recheck_recommendation"]
    assert (rec["choice"], rec["item_id"], rec["by"]) == ("close-again", iid, "agent session")
    [ev] = [e for e in store.LocalWorkQueue(ws.root).events("oak-1")
            if e["kind"] == "recheck-recommended"]
    assert ev["source"] == "agent" and ev["kind"] in report.EVENT_KINDS
    ref = _ref(guide.build_map(ws.root), iid)
    assert ref["best_guess"]["choice"] == "close-again"
    assert ref["best_guess"]["said"].startswith("Ascender recommends: close it again")
    # It chose nothing, and a change re-check is never routine.
    assert inbox.status(ws.root, {"item_id": iid}) == "open"
    assert ref["list"] == "either-way" and not ref["routine"]["routine"]


def test_a_suggestion_for_another_item_is_not_shown(ws):
    iid = _recheck(ws)
    ws.update("oak-1", recheck_recommendation={"choice": "keep-open", "item_id": "other"})
    assert guide.recheck_recommendation(store.LocalWorkQueue(ws.root).get("oak-1"),
                                        iid) is None


def test_bad_suggestions_are_refused(ws):
    with pytest.raises(stages.StageError, match="choice is one of"):
        change_answers.recommend_recheck(ws.root, "oak-1", "say", because="x", by="a")
    ws.case("oak-1", stage="open")
    with pytest.raises(stages.StageError, match="--because"):
        change_answers.recommend_recheck(ws.root, "oak-1", "keep-open", because=" ", by="a")
    with pytest.raises(stages.StageError, match="no change re-check"):
        change_answers.recommend_recheck(ws.root, "oak-1", "keep-open", because="x", by="a")
    ws.item("change-recheck", case_id="oak-1")           # offers yes and no only
    with pytest.raises(stages.StageError, match="does not offer keep-open"):
        change_answers.recommend_recheck(ws.root, "oak-1", "keep-open", because="x", by="a")
    with pytest.raises(stages.StageError, match="not a file in the workspace"):
        change_answers.recommend_recheck(ws.root, "oak-1", "keep-open", because="x", by="a",
                                         evidence=["../outside.txt"])
    ws.case("oak-2", stage="open", status="closed")
    with pytest.raises(stages.StageError, match="is done"):
        change_answers.recommend_recheck(ws.root, "oak-2", "keep-open", because="x", by="a")


def test_evidence_is_kept_as_workspace_paths(ws):
    _recheck(ws)
    (ws.root / "notes.txt").write_text("made up\n")
    change_answers.recommend_recheck(ws.root, "oak-1", "keep-open", because="x", by="a",
                                     evidence=["notes.txt"])
    rec = store.LocalWorkQueue(ws.root).get("oak-1")["recheck_recommendation"]
    assert rec["evidence"] == ["notes.txt"]


def test_the_cli(ws, capsys):
    iid = _recheck(ws)
    rc = cli_main(["case", "recheck-recommend", "oak-1", "--workspace", str(ws.root),
                   "--choice", "keep-open", "--because", "its flags moved"])
    out = capsys.readouterr().out
    assert rc in (0, None) and f"suggested keep-open on {iid}" in out

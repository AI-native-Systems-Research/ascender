"""Ascender looks before a paused finding asks the owner (owner, 2026-11-30).

A change paused a finding. The agent looks at the change and at the
finding's flags on the newest day, then records its call with `ascender
case stale-recommend`. The map and the page show that call beside the
question. A keep-going call is applied by Ascender itself only when the
standing rule covers it and the code's check passes: every touching change
touched it only by its part of the cluster, and every flag is still seen.
close-resolved and re-baseline always wait for the owner.
"""
from __future__ import annotations

import json

import pytest

from ascender import guide, inbox, ledger, report, standing_rule, unattended
from ascender.cases import apply as apply_mod, staleness, store
from ascender.cli import main as cli_main
from test_phase5_stale import D1, D2, FakeGw, _case, _events, _run, _world, ws  # noqa: F401

CID = "pine-decode-open"
FP = f"sig-{CID}-0"


def _paused(ws, *, seen=True):
    _world(ws)
    _run(ws)
    sig = ws / "signals" / f"{D2}.json"
    sig.parent.mkdir(exist_ok=True)
    sig.write_text(json.dumps({"signals": [{"fingerprint": FP}] if seen else [], "pools": {
        "pine": {"inputs": {"rule_pack": {"file": "x.json", "sha256": "0"}}}}}))
    c = _case(ws, CID)
    assert c["waiting"] == store.PAUSED_STALE
    return c


def _rule_on(ws, only=(standing_rule.STALE_KEEP_GOING,)):
    standing_rule.turn_on(ws, who="Avery", environ={}, only=list(only) if only else None)


def _recommend(ws, choice="keep-going", **kw):
    return staleness.recommend(ws, CID, choice, because=kw.pop("because", "the change is in "
                               "decode's batch size and the flag is still seen"),
                               by="agent session", tools=FakeGw(), environ={}, **kw)


def test_with_the_rule_off_the_call_is_recorded_and_the_owner_still_chooses(ws):
    _paused(ws)
    iid = _case(ws, CID)["stale"]["item_id"]
    res = _recommend(ws, evidence=[f"changes/{D2}.json"])
    assert res["state"] == "recommended"
    assert "standing rule is off" in res["asks_you_because"]
    c = _case(ws, CID)
    rec = c["stale"]["recommendation"]
    assert (rec["choice"], rec["evidence"], rec["look"]) == (
        "keep-going", [f"changes/{D2}.json"], {"day": D2, "summary": "still there"})
    assert c["waiting"] == store.PAUSED_STALE and c["stale"]["choice"] is None
    assert inbox.status(ws, {"item_id": iid}) == "open"
    [ev] = [e for e in _events(ws, CID) if e["kind"] == "stale-recommended"]
    assert (ev["source"], ev["who"]) == ("agent", "agent session")
    assert ev["kind"] in report.EVENT_KINDS
    # The map and the page say it beside the question.
    doc = guide.build_map(ws)
    f = {x["case_id"]: x for x in doc["findings"]}[CID]
    assert "Ascender recommends: go on as it was, because the change is in decode" \
        in f["state_text"]
    waits = [w for s in f["steps"] for w in s["waits"] if w["item_id"] == iid]
    assert waits and waits[0]["best_guess"]["said"].startswith("Ascender recommends: go on")


def test_before_ascender_looks_the_map_says_it_will(ws):
    _paused(ws)
    f = {x["case_id"]: x for x in guide.build_map(ws)["findings"]}[CID]
    assert f["state_text"].endswith(guide.STALE_LOOKS_FIRST)


def test_keep_going_under_the_rule_when_every_flag_is_still_seen(ws):
    _paused(ws)
    _rule_on(ws)
    iid = _case(ws, CID)["stale"]["item_id"]
    res = _recommend(ws)
    assert res["state"] == "kept-going"
    c = res["case"]
    assert (c["waiting"], c["stale"]) == (None, None)
    h = c["stale_history"][-1]["choice"]
    assert (h["choice"], h["who"], h["source"]) == ("keep-going", standing_rule.WHO,
                                                    standing_rule.SOURCE)
    assert h["rule"]["rule_by"] == "Avery" and h["rule"]["rule_event"]
    assert inbox.status(ws, {"item_id": iid}) == "handled"
    [ev] = [e for e in _events(ws, CID) if e["kind"] == "stale-choice"]
    assert (ev["source"], ev["who"], ev["detail"]["choice"]) == (
        "standing-rule", "ascender", "keep-going")
    assert c["baseline"]["snapshot_id"] == D1               # the evidence as it was
    rows = [r for r in apply_mod.listing(ws, appr=_NoGoes())["approvals"]
            if r["used_for"] == "stale-choice"]
    assert len(rows) == 1 and rows[0]["rule_by"] == "Avery" and rows[0]["case_id"] == CID
    assert guide.who_text(h["who"], h["source"]) == "by Ascender, under the standing rule"


def test_unattended_too(ws, monkeypatch):
    _paused(ws)
    _rule_on(ws)
    monkeypatch.setenv(unattended.ENV, "1")
    assert _recommend(ws)["state"] == "kept-going"


def test_a_flag_not_seen_asks_the_owner(ws):
    _paused(ws, seen=False)
    _rule_on(ws)
    res = _recommend(ws)
    assert res["state"] == "recommended" and "not seen" in res["asks_you_because"]
    assert _case(ws, CID)["waiting"] == store.PAUSED_STALE


def test_no_flags_file_asks_the_owner(ws):
    _world(ws)
    _run(ws)
    _rule_on(ws)
    res = _recommend(ws)
    assert res["state"] == "recommended" and "not known" in res["asks_you_because"]


def test_a_change_to_a_named_setting_asks_the_owner(ws):
    _paused(ws)
    _rule_on(ws)
    q = store.LocalWorkQueue(ws)
    c = q.get(CID)
    for chk in c["stale"]["checks"]:
        for h in chk["changes"]:
            h["by"] = "named"
            h["why"] = "it changes flag:--max-num-seqs, which the finding's conditions name"
    q.save(c)
    res = _recommend(ws)
    assert res["state"] == "recommended" and "flag:--max-num-seqs" in res["asks_you_because"]


def test_a_pause_recorded_before_hits_had_how_asks_the_owner(ws):
    _paused(ws)
    _rule_on(ws)
    q = store.LocalWorkQueue(ws)
    c = q.get(CID)
    for chk in c["stale"]["checks"]:
        for h in chk["changes"]:
            h.pop("by", None)
    q.save(c)
    assert _recommend(ws)["state"] == "recommended"


@pytest.mark.parametrize("choice", ["re-baseline", "close-resolved"])
def test_the_other_choices_always_wait_for_the_owner(ws, choice):
    _paused(ws)
    _rule_on(ws, only=None)
    res = _recommend(ws, choice=choice)
    assert res["state"] == "recommended" and "always your choice" in res["asks_you_because"]
    assert _case(ws, CID)["waiting"] == store.PAUSED_STALE


def _to_verdict(ws):
    q = store.LocalWorkQueue(ws)
    c = q.get(CID)
    c["stage"] = "verdict"
    q.save(c)


def test_a_choice_the_stage_does_not_allow_is_refused(ws):
    _paused(ws)
    _to_verdict(ws)
    with pytest.raises(staleness.stages.StageError, match="answer is final.*The choices at "
                       "verdict are keep-going, close-resolved, new-finding"):
        _recommend(ws, choice="re-baseline")
    c = _case(ws, CID)
    assert "recommendation" not in c["stale"]
    assert [e for e in _events(ws, CID) if e["kind"] == "stale-recommended"] == []
    # new-finding is allowed at verdict, and waits for the owner
    _rule_on(ws, only=None)
    res = _recommend(ws, choice="new-finding", because="the router move sits on the path "
                     "of the answer")
    assert res["state"] == "recommended" and "always your choice" in res["asks_you_because"]
    assert _case(ws, CID)["waiting"] == store.PAUSED_STALE
    f = {x["case_id"]: x for x in guide.build_map(ws)["findings"]}[CID]
    assert "Ascender recommends: end it and open a new finding" in f["state_text"]


def test_new_finding_is_refused_as_a_call_before_verdict(ws):
    _paused(ws)
    with pytest.raises(staleness.stages.StageError, match="re-baseline instead"):
        _recommend(ws, choice="new-finding")


def test_the_rule_on_for_other_steps_only_does_not_cover_it(ws):
    _paused(ws)
    _rule_on(ws, only=(standing_rule.PLAN,))
    assert standing_rule.covers(ws, standing_rule.PLAN).ok
    res = _recommend(ws)
    assert res["state"] == "recommended" and "before" in res["asks_you_because"]


def test_the_owner_can_still_choose_after_the_call(ws):
    _paused(ws)
    _recommend(ws, choice="re-baseline")
    res = staleness.choose(ws, CID, "keep-going", who="Avery", source="chat", tools=FakeGw(),
                           environ={})
    h = res["case"]["stale_history"][-1]
    assert h["recommendation"]["choice"] == "re-baseline" and h["choice"]["who"] == "Avery"


def test_bad_input_is_refused(ws):
    _paused(ws)
    with pytest.raises(staleness.stages.StageError, match="--because"):
        _recommend(ws, because="  ")
    with pytest.raises(staleness.stages.StageError, match="not a file in the workspace"):
        _recommend(ws, evidence=["../outside.txt"])
    with pytest.raises(staleness.stages.StageError, match="choice is one of"):
        _recommend(ws, choice="maybe")
    _recommend(ws, choice="re-baseline")
    staleness.choose(ws, CID, "keep-going", who="Avery", source="chat", tools=FakeGw(),
                     environ={})
    with pytest.raises(staleness.stages.StageError, match="not paused"):
        _recommend(ws)


def test_the_cli(ws, capsys):
    _paused(ws)
    rc = cli_main(["case", "stale-recommend", CID, "--workspace", str(ws), "--choice",
                   "keep-going", "--because", "only decode's batch size changed"])
    out = capsys.readouterr().out
    assert rc in (0, None) and "waits for the owner's choice" in out
    assert f"its flags on {D2}: still there" in out


def test_standing_rule_on_only(ws, capsys):
    rc = cli_main(["standing-rule", "on", "--who", "Avery", "--workspace", str(ws),
                   "--only", standing_rule.STALE_KEEP_GOING])
    assert rc == 0
    assert "for stale-keep-going only" in capsys.readouterr().out
    s = standing_rule.state(ws)
    assert s["on"] and s["steps"] == [standing_rule.STALE_KEEP_GOING]
    assert not standing_rule.covers(ws, standing_rule.LAUNCH).ok
    with pytest.raises(standing_rule.RuleError, match="not on the standing rule's list"):
        standing_rule.turn_on(ws, who="Avery", environ={}, only=["file-issue"])


class _NoGoes:
    def goes(self, sp):
        return []

    def launch_approvals(self, sp):
        return []


def test_an_answer_already_in_wins_over_the_rule(ws):
    _paused(ws)
    _rule_on(ws)
    iid = _case(ws, CID)["stale"]["item_id"]
    p = inbox.answers_dir(ws) / f"{iid}.yaml"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"item: {iid}\nchoice: re-baseline\nwho: Avery\n")
    res = _recommend(ws)
    assert res["state"] == "recommended" and "your answer is in" in res["asks_you_because"]
    assert _case(ws, CID)["waiting"] == store.PAUSED_STALE


def test_closing_a_paused_finding_ends_the_pause(ws):
    from ascender.cases import edit
    _paused(ws)
    edit.close(ws, CID, as_="nothing-to-do", reason="superseded", who="Avery", source="chat",
               environ={}, end_items=True)
    c = _case(ws, CID)
    assert (c["status"], c["waiting"], c["stale"]) == ("closed", None, None)
    h = c["stale_history"][-1]
    assert h["choice"] is None and h["ended_by_close"]["who"] == "Avery"

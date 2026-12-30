"""The waste check (verdict/waste.json) and the readers of a finding on the
goal `waste`, on made-up snapshots (#491)."""
from __future__ import annotations

import pytest
import yaml

import phase3_fakes as fk
from ascender import cli, goals, objective, waste, worst_first
from ascender.cases import action, group, store
from ascender.sim import traffic
from ascender.snapshot import manifest

DAY = "2026-11-14"
#: The value text of the day `_day` writes: one entry found, one blind spot.
FOUND = ("HL-002-prefill-kv-imbalance 5.75 effective_pods; "
         "can't be seen: HL-003-dark")
NO_FIGURE = "no figure, and not everything was measured"


@pytest.fixture
def ws(tmp_path):
    ws = fk.write_workspace(tmp_path / "ws")
    doc = yaml.safe_load((ws / "objective.yaml").read_text())
    doc["pools"]["oak"]["waste"] = objective.waste_key("on")
    doc["pools"]["elm"]["waste"] = objective.waste_key("off", by="Avery", at="2026-12-22")
    (ws / "objective.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    return ws


def _day(ws, **more):
    more.setdefault("headroom", {"oak": fk.headroom_doc(hl002=5.75, dark=["HL-003-dark"]),
                                 "elm": fk.headroom_doc(hl002=1.0)})
    return fk.write_day(ws, DAY, **more)


def _case(gid="waste", pool="oak"):
    return {"case_id": f"{pool}-20261114-made-up", "pool_id": pool, "title": "made up",
            "goal": {"goal_id": gid}, "baseline": {"snapshot_id": DAY},
            "signals": [{"fingerprint": "f1", "first_seen": DAY, "last_seen": DAY}]}


def test_a_pool_with_waste_on_has_each_entry_in_its_own_unit(ws):
    _day(ws)
    oak = waste.check_day(ws, DAY)["pools"]["oak"]
    assert oak["result"] == "measured" and oak["id"] == "waste"
    assert oak["entries"] == [{"entry_id": "HL-002-prefill-kv-imbalance",
                               "title": "Prefill KV imbalance",
                               "figures": {"effective_pods": {"value": 5.75,
                                                              "tier": "modeled"}}}]
    assert oak["value_text"] == FOUND
    assert oak["not_seen"] == ["HL-003-dark"]
    assert "target" not in oak and "value" not in oak


def test_waste_off_or_not_decided_has_no_result(ws):
    _day(ws)
    pools = waste.check_day(ws, DAY)["pools"]
    assert pools["elm"] == {"waste": "off", "why": "waste is off for this pool"}
    assert pools["pine"]["waste"] is None and "nobody decided" in pools["pine"]["why"]


def test_an_entry_held_back_is_listed_with_the_reason(ws):
    _day(ws, headroom={"oak": fk.headroom_doc(suppressed="saturated")})
    oak = waste.check_day(ws, DAY)["pools"]["oak"]
    assert oak["result"] == "measured" and oak["entries"] == []
    assert oak["held_back"] == [{"entry_id": "HL-002-prefill-kv-imbalance", "why": "saturated"}]
    assert oak["value_text"] == f"{NO_FIGURE}; held back: HL-002-prefill-kv-imbalance"


def _skipped_doc():
    return dict(fk.headroom_doc(), skipped=[
        {"entry_id": "HL-009-made-up", "kind": "reply_not_recorded",
         "reason": "reply not recorded"}], replies_not_recorded=[
        {"label": "q1", "needed_by": "HL-009-made-up"},
        {"label": "q2", "needed_by": "run checks"}])


def test_a_skipped_entry_and_a_missing_reply_are_listed_once_each(ws):
    _day(ws, headroom={"oak": _skipped_doc()})
    doc = waste.check_day(ws, DAY)
    oak = doc["pools"]["oak"]
    assert oak["skipped"] == [{"entry_id": "HL-009-made-up", "why": "reply not recorded"}]
    assert oak["no_reply"] == ["run checks"]
    assert "oak waste   skipped: HL-009-made-up (reply not recorded)" in waste.lines(doc)


@pytest.mark.parametrize("headroom, says", [
    (fk.headroom_doc(), "no waste found"),
    (fk.headroom_doc(suppressed="saturated"),
     f"{NO_FIGURE}; held back: HL-002-prefill-kv-imbalance"),
    (fk.headroom_doc(dark=["HL-003-dark"]), f"{NO_FIGURE}; can't be seen: HL-003-dark"),
    (_skipped_doc(), f"{NO_FIGURE}; skipped: HL-009-made-up; no saved reply for: run checks"),
], ids=["all measured", "held back", "blind spot", "skipped"])
def test_no_waste_found_is_said_only_when_everything_was_measured(ws, headroom, says):
    from ascender import guide
    _day(ws, headroom={"oak": headroom})
    waste.run(ws, DAY)
    found, _goal = guide._found(ws, _case(), store.goal_priorities(ws), DAY, [])
    assert f"measured on {DAY}: {says}." in found["text"]
    assert action._baseline_goal(ws, _case()) == f"goal waste on {DAY}: measured, {says}"


def test_no_headroom_output_is_not_known_and_says_why(ws):
    _day(ws, missing_tools={"oak": ["headroom"]})
    oak = waste.check_day(ws, DAY)["pools"]["oak"]
    assert oak["result"] == "not known"
    assert oak["why"] == "the headroom tool has no output for this pool that day"


def test_no_reader_of_the_goals_list_sees_waste(ws):
    _day(ws)
    doc = goals.check_day(ws, DAY)
    assert all(g["id"] != "waste" for p in doc["pools"].values() for g in p["goals"])


def test_the_goals_command_writes_waste_json_and_the_file_list(ws, capsys):
    _day(ws)
    assert cli.main(["goals", "--workspace", str(ws), "--day", DAY]) == 0
    out = capsys.readouterr().out
    assert f"oak waste: measured ({FOUND})" in out
    assert waste.read(ws, DAY)["pools"]["oak"]["result"] == "measured"
    assert manifest.verify(ws / "snapshots" / DAY) == []


def test_a_day_keeps_its_waste_unless_redone(ws):
    _day(ws)
    first, ran = waste.run(ws, DAY)
    assert ran
    doc = yaml.safe_load((ws / "objective.yaml").read_text())
    del doc["pools"]["oak"]["waste"]
    (ws / "objective.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    again, ran = waste.run(ws, DAY)
    assert not ran and again == first
    redone, ran = waste.run(ws, DAY, redo=True)
    assert ran and redone["pools"]["oak"]["waste"] is None


def test_waste_is_a_goal_of_a_pool_with_waste_on_and_always_last(ws):
    prios = store.goal_priorities(ws)
    assert prios["oak"]["waste"] == 5 and max(prios["oak"].values()) == 5
    assert "waste" not in prios["elm"] and "waste" not in prios["pine"]


def test_grouping_may_name_waste_only_where_waste_is_on(ws):
    def errs(pool):
        doc = {"schema": group.GROUPING_SCHEMA, "grouped_by": "agent",
               "groups": [{"signals": [], "pool": pool, "cause_label": "made-up",
                           "goal": "waste"}]}
        return [e for e in group.validate(ws, doc) if ".goal " in e]
    assert errs("oak") == []
    assert errs("elm") and "is not a goal of pool 'elm'" in errs("elm")[0]


def test_a_finding_on_waste_never_says_its_goal_was_not_checked(ws):
    from ascender import guide
    _day(ws)
    waste.run(ws, DAY)
    problems: list = []
    found, goal = guide._found(ws, _case(), store.goal_priorities(ws), DAY, problems)
    assert problems == []
    assert "was not checked" not in found["text"]
    assert ("Your goal (waste, priority 5), measured on 2026-11-14: "
            f"{FOUND}.") in found["text"]
    assert goal["result"] == "measured" and goal["day"] == DAY
    assert worst_first.label({"goal": goal}) == ("Waste measured", False)


def test_the_hand_off_reads_the_baseline_waste(ws):
    _day(ws)
    waste.run(ws, DAY)
    assert action._baseline_goal(ws, _case()) == (
        f"goal waste on 2026-11-14: measured, {FOUND}")
    assert "not in that day's waste check (waste is off for this pool)" in \
        action._baseline_goal(ws, _case(pool="elm"))


def test_the_survey_reads_the_waste_row_and_waste_has_no_missed_windows(ws):
    from ascender import survey
    _day(ws)
    waste.run(ws, DAY)
    row, p, why = survey.goal_row(survey.Context(ws, _case()), DAY, "waste")
    assert why is None and p == waste.path_for(ws.resolve(), DAY)
    assert row["result"] == "measured" and row["target"] is None
    assert traffic.goal_windows(ws, _case(), DAY, "oak") is None


def test_a_waste_row_that_cannot_be_read_says_why(ws):
    _day(ws)
    assert waste.row(ws, DAY, "oak")[2] == "the day has no waste.json"
    waste.run(ws, DAY)
    assert waste.row(ws, DAY, "nope")[2] == "waste.json has no row for pool nope"
    assert waste.row(ws, DAY, "pine")[2].startswith("objective.yaml has no waste key")
    waste.path_for(ws, DAY).write_text("{not json")
    assert waste.row(ws, DAY, "oak")[2].startswith("waste.json can't be read: ")


def test_the_lines_name_entries_held_back_and_a_pool_not_known(ws):
    _day(ws, headroom={"oak": fk.headroom_doc(suppressed="saturated")},
         missing_tools={"elm": ["headroom"]})
    doc = yaml.safe_load((ws / "objective.yaml").read_text())
    doc["pools"]["elm"]["waste"] = objective.waste_key("on")
    (ws / "objective.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    assert waste.lines(waste.check_day(ws, DAY)) == [
        f"oak waste: measured ({NO_FIGURE}; held back: HL-002-prefill-kv-imbalance)",
        "oak waste   held back: HL-002-prefill-kv-imbalance (saturated)",
        "elm waste: not known (the headroom tool has no output for this pool that day)"]


def _tick(ws, monkeypatch):
    from ascender import tick, unattended
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    out: list[str] = []
    tick.run(ws, snapshots=[DAY], at="2026-11-23T10:00:00Z", out=out.append)
    return tick, out


def test_the_tick_writes_each_day_s_waste(ws, monkeypatch):
    _day(ws)
    tick, out = _tick(ws, monkeypatch)
    assert f"  oak waste: measured ({FOUND})" in out
    assert waste.read(ws, DAY)["pools"]["oak"]["result"] == "measured"
    assert DAY in tick.ticked(ws)


def test_a_waste_check_that_stops_does_not_stop_the_day(ws, monkeypatch):
    from ascender import tick as tickmod

    def broken(*a, **k):
        raise OSError("made-up read error")
    monkeypatch.setattr(tickmod.wastemod, "run", broken)
    _day(ws)
    tick, out = _tick(ws, monkeypatch)
    assert "  waste check: STOPPED: made-up read error" in out
    assert DAY in tick.ticked(ws)
    assert waste.read(ws, DAY) is None


def _untrusted(doc, trust="untrusted"):
    return dict(doc, run={"data_trust": trust,
                          "data_trust_reason": "made-up reason: scraping was broken"})


@pytest.mark.parametrize("headroom, says", [
    (_untrusted(fk.headroom_doc()),
     f"{NO_FIGURE}; the tool's data was untrusted that day"),
    (_untrusted(fk.headroom_doc(hl002=0.0), "degraded"),
     "HL-002-prefill-kv-imbalance 0.00 effective_pods; the tool's data was degraded that day"),
], ids=["untrusted, no entry", "degraded, a zero"])
def test_a_day_the_tool_does_not_trust_never_says_no_waste_found(ws, headroom, says):
    _day(ws, headroom={"oak": headroom})
    doc = waste.check_day(ws, DAY)
    oak = doc["pools"]["oak"]
    assert oak["result"] == "measured" and oak["value_text"] == says
    assert oak["data_trust_why"] == "made-up reason: scraping was broken"
    assert (f"oak waste   data {oak['data_trust']}: made-up reason: scraping was broken"
            in waste.lines(doc))


def test_a_day_the_tool_trusts_has_no_trust_mark(ws):
    _day(ws, headroom={"oak": _untrusted(fk.headroom_doc(), "ok")})
    oak = waste.check_day(ws, DAY)["pools"]["oak"]
    assert oak["value_text"] == "no waste found" and "data_trust" not in oak

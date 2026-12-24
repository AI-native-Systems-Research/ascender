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
    assert oak["value_text"] == "HL-002-prefill-kv-imbalance 5.75 effective_pods"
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
    assert oak["value_text"] == "no waste found"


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
    assert "oak waste: measured (HL-002-prefill-kv-imbalance 5.75 effective_pods)" in out
    assert "oak waste   can't be seen: HL-003-dark" in out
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
            "HL-002-prefill-kv-imbalance 5.75 effective_pods.") in found["text"]
    assert goal["result"] == "measured" and goal["day"] == DAY
    assert worst_first.label({"goal": goal}) == ("Waste measured", False)


def test_the_hand_off_reads_the_baseline_waste(ws):
    _day(ws)
    waste.run(ws, DAY)
    assert action._baseline_goal(ws, _case()) == (
        "goal waste on 2026-11-14: measured, HL-002-prefill-kv-imbalance 5.75 effective_pods")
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
        "oak waste: measured (no waste found)",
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
    assert "  oak waste: measured (HL-002-prefill-kv-imbalance 5.75 effective_pods)" in out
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

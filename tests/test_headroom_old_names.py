"""Stored days written before headroom's files were renamed still read.

A snapshot's verdict is a record and is never renamed, so a day from before
the rename holds verdict/<pool>/headroom/ledger.json and a report titled
"Headroom Ledger". The signals, the goal check and `reproduce` read it as
they read a new day. Made-up workspace, no network.
"""
from __future__ import annotations

import json
import os

import pytest

import phase3_fakes as fk
from ascender import goals, signals
from ascender.snapshot import verdict as vd
from detectors.headroom import state_names as sn

DAY = "2026-11-14"


@pytest.fixture
def ws(tmp_path):
    return fk.write_workspace(tmp_path / "ws")


def _to_old_name(ws, pool):
    folder = ws / "snapshots" / DAY / "verdict" / pool / "headroom"
    os.rename(folder / sn.OUTPUT, folder / sn.OLD_OUTPUT)
    return folder


def test_an_old_day_gives_the_same_signals_and_goals_as_a_new_one(ws):
    fk.write_day(ws, DAY, headroom={"oak": fk.headroom_doc(hl002=5.75, dark=["HL-005"])})
    new_sig, new_goals = signals.build(ws, DAY), goals.check_day(ws, DAY)
    _to_old_name(ws, "oak")
    old_sig, old_goals = signals.build(ws, DAY), goals.check_day(ws, DAY)
    assert signals.verdict_inputs(ws, DAY, "oak")["headroom"].name == sn.OLD_OUTPUT
    assert [s["fingerprint"] for s in old_sig["signals"]] == [
        s["fingerprint"] for s in new_sig["signals"]]
    assert any(s["source"] == "headroom" for s in old_sig["signals"])
    assert old_sig["pools"]["oak"]["inputs"]["headroom"]["file"].endswith(
        "/headroom/" + sn.OLD_OUTPUT)

    def results(doc):
        return {(p, g["id"]): (g["result"], g.get("value"))
                for p, v in doc["pools"].items() for g in v["goals"]}
    assert results(old_goals) == results(new_goals)
    g = {x["id"]: x for x in old_goals["pools"]["oak"]["goals"]}["prefill-waste"]
    assert g["value"] == 5.75


def test_a_day_with_both_names_is_refused_not_picked(ws):
    fk.write_day(ws, DAY)
    folder = ws / "snapshots" / DAY / "verdict" / "oak" / "headroom"
    (folder / sn.OLD_OUTPUT).write_text(json.dumps(fk.headroom_doc(hl002=1.0)))
    with pytest.raises(sn.NameClash):
        signals.build(ws, DAY)
    with pytest.raises(sn.NameClash):
        goals.check_day(ws, DAY)


def test_reproduce_reads_an_old_verdict_under_the_new_names():
    old = {"ledger.json": {"a": 1}, "whatif/ledger.json": {"b": 2},
           "report.md": ["# Headroom Ledger — W24-20261114", "", "text"]}
    assert vd.as_new_names("headroom", old) == {
        "opportunities.json": {"a": 1}, "whatif/opportunities.json": {"b": 2},
        "report.md": ["# Headroom opportunities — W24-20261114", "", "text"]}
    # Only headroom's names and only its title line: everything else is compared as it is.
    assert vd.as_new_names("rule_pack", old) == old
    body = {"report.md": ["# x", "# Headroom Ledger — W24-20261114"]}
    assert vd.as_new_names("headroom", body) == body
    with pytest.raises(vd.VerdictError, match="both"):
        vd.as_new_names("headroom", {"ledger.json": {}, "opportunities.json": {}})

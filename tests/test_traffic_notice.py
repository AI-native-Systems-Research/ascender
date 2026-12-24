"""A traffic change is a cause, not a problem (#406 phase 5, #493): alone a
shape flag is a notice; on a problem finding's days it is a traffic lead,
found by date; growth opens a finding with the "load xk" lead. Made-up
pools and flags only, under tmp_path."""
from __future__ import annotations

import json

import pytest

import phase3_fakes as fk
from ascender import unattended
from ascender.cases import group, main_goal, stages, store
from ascender.sim import capacity as CAP
from ascender.ui import api, data

AT = "2026-11-23T10:00:00Z"
D1, D2 = "2026-11-14", "2026-11-15"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return fk.write_workspace(tmp_path / "ws")


def _shape(fp, day, dimension="tier_mix", *, value=0.5, normal=0.2, watch=False, pool="oak"):
    key = {"source": "shape", "dimension": dimension, "part": "all", "pool": pool,
           "cluster": "madeup"}
    return {"fingerprint": fp, "key": key, "key_text": fp, "source": "shape",
            "pool_id": pool, "cluster_id": "madeup", "snapshot_id": day,
            "what": f"{dimension} all", "title": "made-up traffic change", "level": "changed",
            "watch_only": watch, "dimension": dimension, "part": "all",
            "value": value, "normal": normal, "evidence": []}


def _day(ws, day, *flags):
    p = ws / "signals" / f"{day}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    doc = {"snapshot_id": day, "signals": list(flags)}
    p.write_text(json.dumps(doc), encoding="utf-8")
    return doc


def _case(ws, cid, *, day=D1, goal_link=True, closed_with=None):
    q = store.LocalWorkQueue(ws)
    c = store.new_case(case_id=cid, cluster_id="madeup", pool_id="oak", namespace="ns",
                       title=cid, cause_label=cid, baseline={"snapshot_id": day},
                       opened_by="test", opened_from="signals",
                       goal={"goal_id": None, "priority": None, "step": None, "why": "w"}, at=AT)
    goals = [main_goal.agent_link("errors", who="test agent", why="w", at=AT)] \
        if goal_link else []
    store.add_signal(c, {"fingerprint": f"sig-{cid}", "snapshot_id": day, "source": "goal",
                         "key": {"source": "goal", "goal": "errors", "pool": "oak"},
                         "pool_id": "oak", "level": "missed", "goals": goals})
    if closed_with:
        store.add_signal(c, closed_with)
        c["status"] = "closed"
        c["closed"] = {"as": "nothing-to-do"}
    q.save(c)
    return store.LocalWorkQueue(ws).get(cid)


def test_a_shape_flag_alone_opens_no_finding(ws):
    doc = _day(ws, D1, _shape("sig-mix", D1))
    out = group.triage(ws, doc, at=AT)
    assert out["notices"] == ["sig-mix"] and out["waiting"] == []
    assert group.read_pending(ws) == {}
    assert store.LocalWorkQueue(ws).all() == []
    # A rate that fell is a change, not growth: a notice too.
    doc = _day(ws, D2, _shape("sig-low", D2, "request_rate_mean", value=0.5, normal=1.0))
    assert group.triage(ws, doc, at=AT)["notices"] == ["sig-low"]
    assert group.read_pending(ws) == {}


def test_a_shape_flag_already_on_a_finding_stays_attached(ws):
    q = store.LocalWorkQueue(ws)
    c = _case(ws, "oak-a")
    store.add_signal(c, _shape("sig-mix", D1))
    q.save(c)
    out = group.triage(ws, _day(ws, D2, _shape("sig-mix", D2)), at=AT)
    assert out["attached"] == [("oak-a", "sig-mix")] and out["notices"] == []


def test_a_rate_growth_opens_a_finding_with_load_xk(ws):
    doc = _day(ws, D1, _shape("sig-rate", D1, "request_rate_peak", value=3.0, normal=1.0))
    out = group.triage(ws, doc, at=AT)
    assert out["waiting"] == ["sig-rate"] and out["notices"] == []
    res = group.apply(ws, group.draft(ws), at=AT)
    [cid] = res["opened"]
    case = store.LocalWorkQueue(ws).get(cid)
    assert [x["setting"] for x in CAP.leads_for(ws, case)] == ["load"]
    # A growth finding has no goal: it is no traffic lead on itself.
    assert CAP.traffic_words(ws, case) == ""


def test_one_shape_change_is_a_traffic_lead_on_two_findings_also_after_a_closed_one(ws):
    mix = _shape("sig-mix", D2)
    _day(ws, D1)
    # The change fires on its second day, the day after the findings' day.
    _day(ws, D2, mix, _shape("sig-watch", D2, "cached_share", watch=True),
         _shape("sig-other", D2, pool="elm"))
    _case(ws, "oak-closed", closed_with=dict(mix, snapshot_id=D2))
    a, b = _case(ws, "oak-a"), _case(ws, "oak-b")
    for c in (a, b):
        [ch] = CAP.traffic_changes(ws, c)
        assert ch == {"fingerprint": "sig-mix", "title": "tier_mix all", "days": [D2],
                      "growth": False}
        words = CAP.traffic_words(ws, c)
        assert words.startswith("Traffic lead: the traffic changed on these days "
                                f"(tier_mix all on {D2})")
        assert "may no longer fit" in words and "name the setting to sweep" in words
        assert "Traffic lead:" in stages._question(c, ws)
        # Not growth: no "load xk" lead.
        assert CAP.leads_for(ws, c) == []
    # A finding with no goal and no waste flag gets no traffic lead.
    assert CAP.traffic_changes(ws, _case(ws, "oak-none", goal_link=False)) == []


def test_a_growth_on_a_problem_finding_s_days_is_a_load_xk_lead(ws):
    _day(ws, D1, _shape("sig-rate", D1, "request_rate_mean", value=2.0, normal=1.0))
    c = _case(ws, "oak-a")
    leads = CAP.leads_for(ws, c)
    assert [x["setting"] for x in leads] == ["load"]
    assert f"request_rate_mean all (on {D1})" in leads[0]["saw"]


def test_the_pool_page_says_which_days_the_traffic_changed(ws):
    for d in (D1, D2):
        (ws / "snapshots" / d).mkdir(parents=True, exist_ok=True)
    p = ws / "snapshots" / D2 / "verdict" / "shape.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"pools": {"oak": {"settings": {"bands": {}},
                                               "values": {"tier_mix": {"parts": {"0": 0.5}}},
                                               "compare": {"dimensions": {}}}}}))
    _day(ws, D1, _shape("sig-watch", D1, watch=True))
    _day(ws, D2, _shape("sig-mix", D2))
    s = data._shape_status(ws, "oak", [D2, D1], [], [], True)
    assert s["changed_days"] == [D2]
    card = api._shape_wcard(s)
    assert card["lines"][0]["text"].startswith(f"Traffic changed on these days: {D2}.")

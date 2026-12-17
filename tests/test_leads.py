"""The finding's leads list (the cheap-loop plan, phase 3; ascender/cases/
leads.py), from PR #24's "can't tell" leads (tests/test_cant_tell_leads.py
there), moved to the new model: one list per finding, in
cases/ID/leads.json, written with `ascender case leads ID --file F`,
checked against the last version, with one event per update.

Done when: a study can rule a lead out only with a cited file, and the
page shows why each lead moved.

Made-up workspaces in temp folders (tests/guide_fakes.py, and
tests/phase4_fakes.World with its no-cost fake engine, played by
tests/scheduled_fakes.Session). Made-up findings, leads and files; fake env
vars only; the Prometheus reach check is a fake connect: no network.
"""
from __future__ import annotations

import copy
import hashlib
import json
from pathlib import Path

import pytest
import yaml

import guide_fakes as gf
from ascender import cli, guide, inbox, moving_on as M, preflight, report, survey, \
    unattended
from ascender.cases import apply as apply_mod, holds, leads, stages, store
from ascender.ui import api, data as ui_data
from phase4_fakes import world  # noqa: F401  (fixture)
from scheduled_fakes import LEADS, Session, turn_on
from test_phase4_cases import approved_plan, planned

CID = "oak-1"
STUDY = f"cases/{CID}/studies/{CID}"
KEY_ENV = "MADEUP_METRICS_KEY"
AFTER = "step 2: compared the slow servers with the others (checks/1-compare.json)"


class Answers:
    """A fake connect that always answers: no network."""

    def __call__(self, host, port, timeout):
        return None


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    monkeypatch.delenv(KEY_ENV, raising=False)
    monkeypatch.setattr(preflight, "connect", Answers())
    # The preflight's test query: a fake that says the key is taken (no network).
    monkeypatch.setattr(preflight, "query", lambda base, var, timeout: {
        "kind": "ok", "status": 200, "detail": ""})
    w = gf.Workspace(tmp_path / "ws")
    p = w.root / "cluster.yaml"
    doc = yaml.safe_load(p.read_text())
    doc["prometheus"] = {"url": "https://metrics.made-up.example.invalid"}
    p.write_text(yaml.safe_dump(doc, sort_keys=False))
    w.case(CID, stage="plan", studies=[{"slug": CID, "path": STUDY}])
    sp = w.root / STUDY
    (sp / "checks").mkdir(parents=True)
    (sp / "checks" / "1-compare.json").write_text(json.dumps(
        {"tool": "compare", "compare": {"facts": [{"what": "slow over others",
                                                   "value": 1.02}]}}))
    (sp / "floor.json").write_text(json.dumps({"change": {"facts": [
        {"what": "pod restarts near the start", "value": 0}]}, "router_moves": "none seen"}))
    return w


def lead(look, kind, **more):
    return dict({"look": look, "shows": f"whether {look} explains it, either way",
                 "uses": "the saved series", "cost": "saved-data", "likely": "medium",
                 "saw": "the floor says two of four servers are off", "kind": kind}, **more)


FIRST = {"leads": [
    lead("the node the slow servers share", "hardware", likely="high"),
    lead("the router's spread", "router"),
    lead("the load and its mix", "traffic", likely="low"),
]}


def first(w, doc=None, **kw):
    return leads.update(w.root, CID, copy.deepcopy(doc or FIRST), by="agent session", **kw)


def later(w, rows, after=AFTER, **more):
    doc = {"after": after, "leads": rows, **more}
    return leads.update(w.root, CID, doc, by="agent session")


def rows(w):
    return copy.deepcopy(leads.read(w.root, CID)["leads"])


def events(w, kind):
    return [e for e in store.LocalWorkQueue(w.root).events(CID) if e["kind"] == kind]


def run(w, *argv):
    return cli.main([*argv, "--workspace", str(w.root)])


def save_day(w, day):
    snap = w.root / "snapshots" / day
    snap.mkdir(parents=True)
    (snap / "snapshot.json").write_text(json.dumps({"schema": "snapshot/1", "files": {}}))


def block_on_day(row, day, why):
    row.update(state="blocked", blocked="day-not-saved", days=[day], why=why)


def closed_for_asking(w):
    """Every lead closed, lead 3 one only a person knows: a fact may be
    asked of the owner now (ascender.cases.exits)."""
    r = rows(w)
    r[0].update(state="ruled-out", why="the slow servers are on other nodes too",
                evidence=[{"file": "checks/1-compare.json", "value": 1.02}])
    r[1].update(state="set-aside", why="nothing points at the router now")
    r[2].update(state="blocked", blocked="needs-person",
                why="only the senders' team knows what they sent that day")
    later(w, r)


def close(w):
    q = store.LocalWorkQueue(w.root)
    c = q.get(CID)
    c["status"] = "closed"
    c["closed"] = {"as": "nothing-to-do"}
    q.save(c)


# --------------------------------------------------------------------------- #
# The first list
# --------------------------------------------------------------------------- #


def test_the_first_list_is_written_in_order_with_one_event(ws, capsys, tmp_path):
    f = tmp_path / "leads.json"
    f.write_text(json.dumps(FIRST))
    assert run(ws, "case", "leads", CID, "--file", str(f)) == 0
    out = capsys.readouterr().out
    assert "leads list version 1: 3 leads (3 open); next: lead 1, the node the slow" in out
    doc = leads.read(ws.root, CID)
    assert doc["schema"] == leads.SCHEMA and doc["version"] == 1 and doc["study"] == STUDY
    assert [(x["id"], x["look"], x["state"]) for x in doc["leads"]] == [
        (1, "the node the slow servers share", "open"), (2, "the router's spread", "open"),
        (3, "the load and its mix", "open")]
    (ev,) = events(ws, leads.LEADS_EVENT)
    assert ev["source"] == "agent" and ev["detail"]["version"] == 1
    assert [c["lead"] for c in ev["detail"]["changes"]] == [1, 2, 3]
    assert all(c["added"] for c in ev["detail"]["changes"])
    # `ascender case leads ID` alone shows it
    assert run(ws, "case", "leads", CID) == 0
    out = capsys.readouterr().out
    assert "1. Lead 1: the node the slow servers share." in out


def test_the_first_list_covers_two_kinds_of_cause(ws):
    one = {"leads": [lead("the node the slow servers share", "hardware"),
                     lead("the GPU clocks on that node", "hardware")]}
    with pytest.raises(leads.LeadsError, match="covers 1 kind of cause.*kinds_ruled_out"):
        first(ws, one)
    assert leads.read(ws.root, CID) is None and not events(ws, leads.LEADS_EVENT)
    # unless the floor or the agent's checks ruled the others out, each with its file
    cite = [{"file": "floor.json", "value": 0}]
    ruled = [{"kind": k, "why": "the floor saw no restart, move or change near the start",
              "evidence": cite} for k in ("traffic", "router", "software-settings")]
    with pytest.raises(leads.LeadsError, match=r"each of the others \(measurement\)"):
        first(ws, dict(one, kinds_ruled_out=ruled))
    ruled.append({"kind": "measurement", "why": "the routers counted are the same",
                  "evidence": [{"file": "floor.json", "value": "not a value in it"}]})
    with pytest.raises(leads.LeadsError, match="floor.json does not hold the value"):
        first(ws, dict(one, kinds_ruled_out=ruled))
    ruled[-1]["evidence"] = [{"file": "floor.json", "value": "none seen"}]
    assert first(ws, dict(one, kinds_ruled_out=ruled))["state"] == "updated"
    assert len(leads.read(ws.root, CID)["kinds_ruled_out"]) == 4


@pytest.mark.parametrize("change, says", [
    (lambda d: d["leads"][0].pop("saw"), "lead 1 .* has no saw"),
    (lambda d: d["leads"][0].update(cost="a lot"), "cost is one of"),
    (lambda d: d["leads"][0].update(likely="sure"), "likely is one of"),
    (lambda d: d["leads"][0].update(kind="luck"), "kind is one of"),
    (lambda d: d["leads"][0].update(state="maybe"), "state is one of"),
    (lambda d: d["leads"][0].update(state="set-aside"), r"is set aside: say why"),
    (lambda d: d["leads"][0].update(state="blocked", why="w"), "say why with \"blocked\""),
    (lambda d: d["leads"][0].update(id=0), "\"id\" is a whole number"),
    (lambda d: [x.update(id=1) for x in d["leads"][:2]], "lead 1 is on the list twice"),
    (lambda d: d.update(leads=[]), "a list of one lead or more"),
    (lambda d: d.update(checked=[{"look": "the pods' memory"}]), "checked 1 needs"),
    (lambda d: d["leads"][0].update(state="blocked", why="w", blocked="needs-setup",
                                    need="log-read", token_env=KEY_ENV),
     "\"token_env\" is for a lead that needs capture only"),
])
def test_bad_leads_are_refused(ws, change, says):
    doc = copy.deepcopy(FIRST)
    change(doc)
    with pytest.raises(leads.LeadsError, match=says):
        first(ws, doc)
    assert leads.read(ws.root, CID) is None


def test_what_a_step_saw_is_cut_short(ws):
    doc = copy.deepcopy(FIRST)
    doc["leads"][0].update(state="blocked", why="w", blocked="needs-setup", need="log-read",
                           seen="refused " * 100)
    res = leads.check_leads(doc, None, ws.root / STUDY, saved=lambda d: False)
    assert len(res["leads"][0]["seen"]) == preflight.MAX_SEEN


def test_a_bad_leads_file_does_not_stop_the_map_or_the_page(ws):
    leads.leads_path(ws.root, CID).write_text(json.dumps({"leads": ["x", {"id": 1}]}))
    assert leads.read(ws.root, CID)["leads"] == [{"id": 1}]
    guide.render(guide.build_map(ws.root))
    assert ui_data.case_view(ws.root, CID)["leads"]["lines"]


def test_the_leads_file_must_be_json(ws, tmp_path, capsys):
    p = tmp_path / "leads.json"
    p.write_text("not json")
    with pytest.raises(leads.LeadsError, match="can't read"):
        leads.load_file(p)
    assert run(ws, "case", "leads", CID, "--file", str(p)) == 1
    assert "can't read" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# Ruled in or out: only with a cited file (the answer's check)
# --------------------------------------------------------------------------- #


def test_a_lead_is_ruled_out_only_with_a_file_that_holds_it(ws):
    first(ws)
    r = rows(ws)
    r[1].update(state="ruled-out", why="the router spreads work as before")
    with pytest.raises(leads.LeadsError, match="is ruled out: cite the file"):
        later(ws, r)
    r[1]["evidence"] = [{"file": "checks/9-router.json", "value": 0.03}]
    with pytest.raises(leads.LeadsError, match="the file is not there"):
        later(ws, r)
    r[1]["evidence"] = [{"file": "checks/1-compare.json", "value": 7.5}]
    with pytest.raises(leads.LeadsError, match="does not hold the value 7.5"):
        later(ws, r)
    assert leads.read(ws.root, CID)["version"] == 1          # nothing written
    r[1]["evidence"] = [{"file": "checks/1-compare.json", "value": 1.02}]
    res = later(ws, r)
    assert res["state"] == "updated"
    got = leads.read(ws.root, CID)["leads"][1]
    assert (got["state"], got["evidence"][0]["root"]) == ("ruled-out", STUDY)
    assert got["cited"] == [{"file": "checks/1-compare.json", "value": 1.02, "root": STUDY}]
    (c,) = res["changes"]
    assert (c["from"], c["to"], c["evidence"]) == ("open", "ruled-out",
                                                   ["checks/1-compare.json"])


def test_a_snapshot_file_must_match_its_snapshot(ws):
    snap = ws.root / "snapshots" / gf.DAY
    (snap / "series").mkdir(parents=True)
    f = snap / "series" / "spread.json"
    f.write_text(json.dumps({"cv": 0.04}))
    (snap / "snapshot.json").write_text(json.dumps({
        "schema": "snapshot/1", "files": {"series/spread.json": hashlib.sha256(
            f.read_bytes()).hexdigest()}}))
    first(ws)
    r = rows(ws)
    r[1].update(state="ruled-out", why="work spreads evenly",
                evidence=[{"file": str(f), "value": 0.04}])
    f.write_text(json.dumps({"cv": 0.04, "edited": True}))   # changed after it was saved
    with pytest.raises(leads.LeadsError, match="snapshot changed after it was made"):
        later(ws, r)
    f.write_text(json.dumps({"cv": 0.04}))
    assert later(ws, r)["state"] == "updated"


def test_a_code_citation_must_match_its_source(ws):
    cit = ws.root / STUDY / "citations" / "picker.txt"
    cit.parent.mkdir()
    cit.write_text("no header here\nscore = 0.5\n")
    first(ws)
    r = rows(ws)
    r[1].update(state="ruled-in", why="the picker weighs the queue too little",
                evidence=[{"file": "citations/picker.txt", "value": "score = 0.5"}])
    with pytest.raises(leads.LeadsError, match="citation header missing"):
        later(ws, r)


def test_a_ruled_out_lead_comes_back_only_with_new_evidence(ws):
    first(ws)
    r = rows(ws)
    r[1].update(state="ruled-out", why="the router spreads as before",
                evidence=[{"file": "checks/1-compare.json", "value": 1.02}])
    later(ws, r)
    r = rows(ws)
    r[1].update(state="open", why="maybe after all")
    with pytest.raises(leads.LeadsError, match="comes back only with evidence it has not "
                                               "cited yet"):
        later(ws, r, after="step 3: read the router's log")
    (ws.root / STUDY / "checks" / "2-router.json").write_text(json.dumps({"stale": 2}))
    r[1]["evidence"] = [{"file": "checks/2-router.json", "value": 2}]
    res = later(ws, r, after="step 3: the router check saw two stale servers")
    (c,) = res["changes"]
    assert (c["from"], c["to"]) == ("ruled-out", "open")
    assert [x["file"] for x in leads.read(ws.root, CID)["leads"][1]["cited"]] == [
        "checks/1-compare.json", "checks/2-router.json"]


def test_a_ruled_out_lead_does_not_come_back_as_a_new_one(ws):
    first(ws)
    r = rows(ws)
    r[1].update(state="ruled-out", why="the router spreads as before",
                evidence=[{"file": "checks/1-compare.json", "value": 1.02}])
    later(ws, r)
    for again in (lead("the router's spread", "router"),
                  lead("The router's  spread", "router", id=7)):
        with pytest.raises(leads.LeadsError, match="is lead 2, which was ruled out: bring "
                                                   "lead 2 back by its id"):
            later(ws, rows(ws) + [again], after="step 3: read the router's log")
    # Sent in its place with no id, it is lead 2 sent with no id.
    r = rows(ws)
    r[1] = lead("the router's spread", "router")
    with pytest.raises(leads.LeadsError, match="the lead 'the router's spread' has no id: "
                                               "it is lead 2, give it \"id\": 2"):
        later(ws, r, after="step 3: read the router's log")
    assert len(leads.read(ws.root, CID)["leads"]) == 3


def test_a_file_changed_after_it_was_cited_is_checked_again(ws):
    """A lead moved to ruled-out has every item checked, also one it
    already cited while it was open."""
    f = ws.root / STUDY / "checks" / "1-compare.json"
    doc = copy.deepcopy(FIRST)
    doc["leads"][1]["evidence"] = [{"file": "checks/1-compare.json", "value": 1.02}]
    first(ws, doc)
    f.write_text("{}")                                       # changed since
    r = rows(ws)
    r[1].update(state="ruled-out", why="the router spreads as before")
    with pytest.raises(leads.LeadsError, match="does not hold the value 1.02"):
        later(ws, r)
    assert leads.read(ws.root, CID)["version"] == 1
    f.write_text(json.dumps({"value": 1.02}))
    assert later(ws, r)["state"] == "updated"
    # A ruled-out lead that stays as it was is not checked again: the other
    # leads still move.
    f.write_text("{}")
    r = rows(ws)
    r[0].update(state="set-aside", why="the node's servers match the others")
    assert later(ws, r, after="step 3: the node check")["state"] == "updated"


def test_the_same_evidence_spelled_another_way_is_not_new(ws):
    first(ws)
    r = rows(ws)
    r[1].update(state="ruled-out", why="the router spreads as before",
                evidence=[{"file": "checks/1-compare.json", "value": 1.02}])
    later(ws, r)
    full = str(ws.root / STUDY / "checks" / "1-compare.json")
    for again in ({"file": "./checks/1-compare.json", "value": 1.02},
                  {"file": full, "value": 1.02},
                  {"file": "checks/1-compare.json", "value": "1.02"},
                  {"file": "checks/../checks/1-compare.json", "value": " 1.02 "}):
        r = rows(ws)
        r[1].update(state="open", why="maybe after all", evidence=[again])
        with pytest.raises(leads.LeadsError, match="comes back only with evidence it has "
                                                   "not cited yet"):
            later(ws, r, after="step 3: read the router's log")
    # A reworded copy of the ruled-out lead is the same lead too.
    with pytest.raises(leads.LeadsError, match="is lead 2, which was ruled out"):
        later(ws, rows(ws) + [lead("Router's spread.", "router")],
              after="step 3: read the router's log")
    assert leads.read(ws.root, CID)["version"] == 2


def test_a_lost_or_broken_leads_file_is_refused(ws):
    first(ws)
    r = rows(ws)
    r[1].update(state="ruled-out", why="the router spreads as before",
                evidence=[{"file": "checks/1-compare.json", "value": 1.02}])
    later(ws, r)
    p = leads.leads_path(ws.root, CID)
    good = p.read_text()
    p.write_text(good[: len(good) // 2])                     # cut short
    new = {"leads": [lead("the GPU clocks", "hardware"), lead("the load", "traffic")]}
    with pytest.raises(leads.LeadsError, match="can't be read.*history is in the "
                                               "finding's events.jsonl"):
        first(ws, new)
    with pytest.raises(leads.LeadsError, match="can't be read"):
        leads.mark(ws.root, CID, 1, "pin", who="Avery", source="chat")
    p.unlink()
    with pytest.raises(leads.LeadsError, match="is gone, but finding oak-1 had a leads list"):
        first(ws, new)
    assert [e["detail"]["version"] for e in events(ws, leads.LEADS_EVENT)] == [1, 2]
    p.write_text(good)
    assert later(ws, rows(ws) + new["leads"])["doc"]["version"] == 3


def test_a_lead_is_never_dropped(ws):
    first(ws)
    r = rows(ws)
    with pytest.raises(leads.LeadsError, match="lead 3 .* was dropped"):
        later(ws, r[:2])


def test_an_old_lead_with_no_id_is_kept_by_its_look(ws):
    first(ws)
    doc = leads.read(ws.root, CID)
    doc["leads"][2].pop("id")
    leads.leads_path(ws.root, CID).write_text(json.dumps(doc))
    with pytest.raises(leads.LeadsError, match="the lead \"the load and its mix\" was "
                                               "dropped"):
        later(ws, rows(ws)[:2] + [lead("the GPU clocks", "hardware")])
    assert later(ws, rows(ws))["state"] == "updated"
    assert [x["id"] for x in leads.read(ws.root, CID)["leads"]] == [1, 2, 3]


def test_kinds_ruled_out_carry_over(ws):
    one = {"leads": [lead("the node the slow servers share", "hardware"),
                     lead("the GPU clocks on that node", "hardware")]}
    ruled = [{"kind": k, "why": "the floor saw no restart, move or change near the start",
              "evidence": [{"file": "floor.json", "value": 0}]}
             for k in ("traffic", "router", "software-settings", "measurement")]
    first(ws, dict(one, kinds_ruled_out=ruled))
    r = rows(ws)
    r[1].update(state="set-aside", why="the clocks match the other nodes")
    later(ws, r)                                   # left out: they carry over
    assert [k["kind"] for k in leads.read(ws.root, CID)["kinds_ruled_out"]] == [
        "traffic", "router", "software-settings", "measurement"]
    with pytest.raises(leads.LeadsError, match="kinds_ruled_out: traffic was ruled out "
                                               "before"):
        later(ws, rows(ws), after="step 3", kinds_ruled_out=ruled[1:])
    # with a lead of that kind on the list now, it may leave
    res = later(ws, rows(ws) + [lead("the load and its mix", "traffic")], after="step 3",
                kinds_ruled_out=ruled[1:])
    assert res["state"] == "updated"
    assert len(leads.read(ws.root, CID)["kinds_ruled_out"]) == 3


def test_an_old_lead_sent_with_no_id_is_refused_with_its_id(ws):
    # Once a list exists, a lead with no id is new; one whose look is an old
    # lead's (spelled another way, or not) is refused, named with its id.
    first(ws)                                  # the first list needs no ids
    doc = copy.deepcopy(FIRST)
    doc["leads"][1]["look"] = "The router's spread."
    doc["leads"].append(lead("the GPU clocks on that node", "hardware", cost="capture"))
    with pytest.raises(leads.LeadsError) as exc:
        later(ws, doc["leads"], after="step 2: the node check found nothing more")
    text = str(exc.value)
    for n, look in ((1, "the node the slow servers share"), (2, "The router's spread."),
                    (3, "the load and its mix")):
        assert f"the lead '{look}' has no id: it is lead {n}, give it \"id\": {n}" in text
    assert "dropped" not in text and "GPU clocks" not in text
    assert leads.read(ws.root, CID)["version"] == 1
    # A copy of an old lead next to it, with no id, needs a look of its own.
    with pytest.raises(leads.LeadsError, match="lead 1 has that look already"):
        later(ws, rows(ws) + [lead("the node the slow servers share", "hardware")])
    # With their ids, the old leads are the same; the new one is lead 4.
    new = rows(ws) + [lead("the GPU clocks on that node", "hardware", cost="capture")]
    res = later(ws, new, after="step 2: the node check found nothing more")
    assert [x["id"] for x in leads.read(ws.root, CID)["leads"]] == [1, 2, 3, 4]
    assert [(c["lead"], c.get("added")) for c in res["changes"]] == [(4, True)]


def test_an_update_says_what_step_it_follows_and_the_same_list_writes_nothing(ws, capsys,
                                                                            tmp_path):
    first(ws)
    r = rows(ws)
    r = [r[2], r[0], r[1]]
    with pytest.raises(leads.LeadsError, match="say what step this update follows"):
        leads.update(ws.root, CID, {"leads": r}, by="agent session")
    later(ws, r, after="step 2: the slow servers got the longest prompts")
    f = tmp_path / "same.json"
    f.write_text(json.dumps({"after": "again", "leads": rows(ws)}))
    n = len(events(ws, leads.LEADS_EVENT))
    assert run(ws, "case", "leads", CID, "--file", str(f)) == 0
    assert "the same as version 2; nothing written" in capsys.readouterr().out
    assert len(events(ws, leads.LEADS_EVENT)) == n


# --------------------------------------------------------------------------- #
# Blocked: a day not saved waits; a setup fix makes a setup item
# --------------------------------------------------------------------------- #


def test_blocked_on_a_day_not_saved_holds_the_finding(ws):
    first(ws)
    r = rows(ws)
    r[2].update(state="blocked", blocked="day-not-saved", days=["2026-12-30"],
                why="the day after the change is not recorded yet")
    res = later(ws, r)
    assert res["wait"]["days"] == ["2026-12-30"]
    case = store.LocalWorkQueue(ws.root).get(CID)
    assert case["wait_data"]["days"] == ["2026-12-30"]
    assert "lead 3 (the load and its mix)" in case["wait_data"]["why"]
    h = holds.waiting(ws.root, case)
    assert h and h["missing"] == ["2026-12-30"]
    e = next(x for x in M.next_steps(ws.root, environ={unattended.ENV: "1"})["findings"]
             if x["case_id"] == CID)
    assert e["stop"] == "waiting-data"
    assert [x["kind"] for x in events(ws, holds.WAITS_FOR_DATA)] == [holds.WAITS_FOR_DATA]


def test_a_day_already_saved_is_not_blocked(ws):
    snap = ws.root / "snapshots" / gf.DAY
    snap.mkdir(parents=True)
    (snap / "snapshot.json").write_text(json.dumps({"schema": "snapshot/1", "files": {}}))
    first(ws)
    r = rows(ws)
    r[2].update(state="blocked", blocked="day-not-saved", days=[gf.DAY], why="w")
    with pytest.raises(leads.LeadsError, match="that day is saved: it is not blocked"):
        later(ws, r)
    assert not store.LocalWorkQueue(ws.root).get(CID).get("wait_data")


def test_blocked_on_a_setup_fix_makes_one_setup_item(ws):
    first(ws)
    r = rows(ws)
    r[0].update(state="blocked", blocked="needs-setup", need="capture", token_env=KEY_ENV,
                why="the GPU clocks need an hour of capture, and the key is not set")
    res = later(ws, r)
    assert res["setup"]["lead"] == 1
    (it,) = [x for x in inbox.walk(ws.root) if x["kind"] == "setup"]
    assert it["item_id"] == res["setup"]["item_id"] and it["need"] == "capture"
    case = store.LocalWorkQueue(ws.root).get(CID)
    assert case["wait_setup"]["need"] == "capture" and "lead 1" in case["wait_setup"]["why"]
    assert not [x for x in inbox.walk(ws.root) if x["kind"] in ("blind-spot", "try-again")]
    assert holds.setup_hold(ws.root, case)["short"] == holds.SETUP_SHORT
    # the same list again: nothing new
    assert later(ws, rows(ws))["state"] == "same"
    assert len([x for x in inbox.walk(ws.root) if x["kind"] == "setup"]) == 1


def test_each_day_waited_for_stays_in_the_wait(ws):
    first(ws)
    # the plan already waits for a day (`ascender case wait-for`)
    holds.wait_for(ws.root, CID, days=["2027-01-02"], why="the plan needs the next week",
                   by="t")
    r = rows(ws)
    block_on_day(r[2], "2026-12-31", "the day after the change is not recorded yet")
    later(ws, r)
    r = rows(ws)
    block_on_day(r[1], "2026-12-30", "the router's day is not recorded yet")
    res = later(ws, r, after="step 3: the router check needs its own day")
    want = ["2026-12-30", "2026-12-31", "2027-01-02"]
    assert res["wait"]["days"] == want
    case = store.LocalWorkQueue(ws.root).get(CID)
    assert case["wait_data"]["days"] == want
    why = case["wait_data"]["why"]
    assert "the plan needs the next week" in why and "lead 2" in why and "lead 3" in why
    save_day(ws, "2026-12-30")
    assert holds.waiting(ws.root, case)["missing"] == ["2026-12-31", "2027-01-02"]


def test_a_vetoed_lead_waiting_for_a_day_stays_as_the_owner_left_it(ws):
    first(ws)
    r = rows(ws)
    block_on_day(r[2], "2026-12-30", "the day after the change is not recorded yet")
    later(ws, r)
    assert run(ws, "case", "leads", CID, "--veto", "3", "--who", "Avery") == 0
    save_day(ws, "2026-12-30")
    # its day is saved, but its state stays: the other leads still move
    r = rows(ws)
    r[0].update(state="set-aside", why="the node's servers match the others")
    assert later(ws, r, after="step 3: the node check")["state"] == "updated"
    got = leads.read(ws.root, CID)["leads"]
    assert (got[-1]["id"], got[-1]["state"], leads.mark_of(got[-1])) == (3, "blocked", "veto")
    # a vetoed lead holds nothing: Ascender does not run it
    r = rows(ws)
    block_on_day(r[-1], "2027-01-05", "the week after is not recorded yet")
    res = later(ws, r, after="step 4: the week after would tell")
    assert res["state"] == "updated" and res["wait"] is None
    assert holds.waiting(ws.root, store.LocalWorkQueue(ws.root).get(CID)) is None


def test_a_finding_waits_for_one_setup_fix_at_a_time(ws, monkeypatch, capsys, tmp_path):
    first(ws)
    r = rows(ws)
    r[0].update(state="blocked", blocked="needs-setup", need="capture", token_env=KEY_ENV,
                why="the GPU clocks need a capture, and the key is not set")
    later(ws, r)
    # another fix, in a later update: it waits its turn; the first wait stays
    r = rows(ws)
    r[1].update(state="blocked", blocked="needs-setup", need="log-read",
                why="the router's log would tell, and no tool here reads it")
    f = tmp_path / "v3.json"
    f.write_text(json.dumps({"after": AFTER, "leads": r}))
    assert run(ws, "case", "leads", CID, "--file", str(f)) == 0
    out = capsys.readouterr().out
    assert "lead 2 also waits for a setup fix (log-read)" in out
    assert "at the next leads update after this setup wait ends" in out
    q = store.LocalWorkQueue(ws.root)
    assert q.get(CID)["wait_setup"]["need"] == "capture"
    assert leads.setup_not_asked(ws.root, q.get(CID)) == []  # the capture wait holds it
    setup = [(x["need"], x["state"]) for x in inbox.walk(ws.root) if x["kind"] == "setup"]
    assert setup == [("capture", "open")]
    assert events(ws, leads.LEADS_EVENT)[-1]["detail"]["not_asked"] == [2]
    # the capture fix is made: the same list again asks for the log read
    monkeypatch.setenv(KEY_ENV, "made-up-key-value-for-a-test-only")
    preflight.run(ws.root)
    assert holds.setup_hold(ws.root, q.get(CID)) is None
    # the wait is over: move-on tells the session to send the list again
    assert leads.setup_not_asked(ws.root, q.get(CID)) == [2]
    monkeypatch.setattr(survey, "floor_due", lambda w, c: None)   # the floor ran
    e = next(x for x in M.next_steps(ws.root)["findings"] if x["case_id"] == CID)
    assert e["step"] == "plan"
    assert e["agent_work"].startswith(f"First, send the leads list again (`ascender case "
                                      f"leads {CID} --file F`")
    assert "lead 2 waits for a setup fix Ascender has not asked for yet" in e["agent_work"]
    res = later(ws, rows(ws))
    assert res["state"] == "updated" and res["setup"]["lead"] == 2 and res["not_asked"] == []
    assert q.get(CID)["wait_setup"]["need"] == "log-read"
    assert leads.read(ws.root, CID)["leads"][1]["asked"]["need"] == "log-read"
    # asked once: the same list again writes nothing
    assert later(ws, rows(ws))["state"] == "same"
    assert leads.setup_not_asked(ws.root, q.get(CID)) == []


def test_a_setup_fix_that_is_ready_is_not_blocked(ws, monkeypatch):
    monkeypatch.setenv(KEY_ENV, "made-up-key-value-for-a-test-only")
    first(ws)
    r = rows(ws)
    r[0].update(state="blocked", blocked="needs-setup", need="capture", token_env=KEY_ENV,
                why="w")
    with pytest.raises(leads.LeadsError, match="the preflight says capture is ready"):
        later(ws, r)
    assert leads.read(ws.root, CID)["version"] == 1
    assert not [x for x in inbox.walk(ws.root) if x["kind"] == "setup"]


# --------------------------------------------------------------------------- #
# The owner's pins and vetoes, kept by the loop
# --------------------------------------------------------------------------- #


def test_the_owner_pins_and_vetoes_and_the_loop_keeps_them(ws, capsys):
    first(ws)
    assert run(ws, "case", "leads", CID, "--pin", "3", "--who", "Avery", "--note",
               "start with the traffic") == 0
    assert "lead 3 is pinned to the top now" in capsys.readouterr().out
    assert [x["id"] for x in leads.read(ws.root, CID)["leads"]] == [3, 1, 2]
    assert leads.top(leads.read(ws.root, CID))["id"] == 3
    assert run(ws, "case", "leads", CID, "--veto", "2", "--who", "Avery") == 0
    (ev, _) = events(ws, leads.OWNER_EVENT)
    assert (ev["who"], ev["source"], ev["detail"]["mark"]) == ("Avery", "chat", "pin")
    # The agent's update puts lead 2 first: the pin stays on top, the veto last.
    r = rows(ws)
    for x in r:
        x.pop("owner", None)
    res = later(ws, [r[2], r[1], r[0]])
    assert [x["id"] for x in leads.read(ws.root, CID)["leads"]] == [3, 1, 2]
    assert res["state"] == "same"
    # It can't set or lift a mark, or move a vetoed lead.
    r = rows(ws)
    r[0]["owner"] = None
    with pytest.raises(leads.LeadsError, match="only the owner pins or vetoes"):
        later(ws, r)
    r = rows(ws)
    r[2].update(state="set-aside", why="less likely")
    with pytest.raises(leads.LeadsError, match="the owner vetoed it"):
        later(ws, r)
    # The owner clears it; then it moves.
    assert run(ws, "case", "leads", CID, "--clear", "2", "--who", "Avery") == 0
    r = rows(ws)
    r[2].update(state="set-aside", why="less likely")
    assert later(ws, r)["state"] == "updated"


def test_a_pin_is_the_owners_and_never_unattended(ws, monkeypatch, capsys):
    first(ws)
    assert run(ws, "case", "leads", CID, "--pin", "2") == 1
    assert "say who (--who)" in capsys.readouterr().out
    monkeypatch.setenv(unattended.ENV, "1")
    assert run(ws, "case", "leads", CID, "--pin", "2", "--who", "Avery") == 2
    assert "REFUSED" in capsys.readouterr().out
    assert not events(ws, leads.OWNER_EVENT)


def test_a_note_pins_or_vetoes_a_lead(ws):
    first(ws)
    done, rest = leads.from_note(ws.root, CID, "pin lead 2, veto lead 3; and look at node "
                                 "moves", who="Avery", source="inbox")
    assert done == [{"lead": 2, "mark": "pin"}, {"lead": 3, "mark": "veto"}]
    assert rest == "and look at node moves"
    assert [x["id"] for x in leads.read(ws.root, CID)["leads"]] == [2, 1, 3]
    # a mark not applied stays in the note's words: a lead the list does not
    # have, or a "not" before it
    assert leads.from_note(ws.root, CID, "pin lead 9 then look at the node", who="Avery",
                           source="inbox") == ([], "pin lead 9 then look at the node")
    assert leads.from_note(ws.root, CID, "please don't pin lead 1", who="Avery",
                           source="inbox") == ([], "please don't pin lead 1")
    assert [x["id"] for x in leads.read(ws.root, CID)["leads"]] == [2, 1, 3]


@pytest.mark.parametrize("choice", ["supply", "unknown"])
def test_a_blind_spot_answer_note_pins_or_vetoes_a_lead(ws, choice):
    first(ws)
    closed_for_asking(ws)
    q = store.LocalWorkQueue(ws.root)
    c = q.get(CID)
    path, evs = stages.ask_value(ws.root, c, key="k1", question="Was a deploy made that "
                                 "day?", why="nothing recorded says", by="t", lead=3)
    q.save(c)
    q.add_events(CID, evs)
    assert "`pin lead N` or `veto lead N`" in path.read_text(encoding="utf-8")
    stages.supply_value(ws.root, CID, key="k1", choice=choice,
                        value="v" if choice == "supply" else None,
                        note="pin lead 3, veto lead 2", who="Avery", source="inbox")
    got = {x["id"]: leads.mark_of(x) for x in leads.read(ws.root, CID)["leads"]}
    assert got == {1: None, 2: "veto", 3: "pin"}
    assert [e["who"] for e in events(ws, leads.OWNER_EVENT)] == ["Avery", "Avery"]


def test_a_done_finding_takes_no_pin(ws, capsys):
    first(ws)
    close(ws)
    assert run(ws, "case", "leads", CID, "--pin", "2", "--who", "Avery") == 1
    assert "is done" in capsys.readouterr().out
    assert leads.from_note(ws.root, CID, "pin lead 2", who="Avery", source="inbox") == (
        [], "pin lead 2")
    assert not events(ws, leads.OWNER_EVENT)


@pytest.mark.parametrize("where", ["rework", "rework at run", "edit"])
def test_a_plan_review_note_pins_or_vetoes_a_lead(world, where):
    w = world
    (approved_plan if where == "rework at run" else planned)(w)
    assert leads.update(w.ws, w.case_id, copy.deepcopy(LEADS), by="agent session")[
        "state"] == "updated"
    if where == "edit":
        with (w.study() / "plan.md").open("a") as f:
            f.write("\nThe owner added a line.\n")
    out = stages.review_plan(w.ws, w.case_id, "rework" if where != "edit" else "edit",
                             source="chat", who="Avery", note="veto lead 2, and test both "
                             "pools", tools=w.tools())
    assert out["state"] == ("edited" if where == "edit" else "reworked")
    (ev,) = [e for e in store.LocalWorkQueue(w.ws).events(w.case_id)
             if e["kind"] == leads.OWNER_EVENT]
    assert (ev["who"], ev["detail"]["lead"], ev["detail"]["mark"]) == ("Avery", 2, "veto")
    doc = leads.read(w.ws, w.case_id)
    assert doc["leads"][-1]["id"] == 2 and leads.mark_of(doc["leads"][-1]) == "veto"


# --------------------------------------------------------------------------- #
# The page shows the list and why each lead moved
# --------------------------------------------------------------------------- #


def test_the_page_shows_the_list_and_why_each_lead_moved(ws):
    first(ws)
    r = rows(ws)
    r[1].update(state="ruled-out", why="the router spreads work as before",
                evidence=[{"file": "checks/1-compare.json", "value": 1.02}])
    later(ws, [r[2], r[0], r[1]], after="step 4 found the slow servers got the longest "
                                        "prompts")
    v = ui_data.case_view(ws.root, CID)
    lv = v["leads"]
    assert lv["summary"].startswith("3 leads (2 open, 1 ruled out); next: lead 3")
    (h1, h2) = lv["history"]
    assert h1["what"] == "The first list"
    assert h2["what"] == "After step 4 found the slow servers got the longest prompts"
    assert "Lead 3 (the load and its mix) moved up from 3 to 1." in h2["lines"]
    assert ("Lead 2 (the router's spread) moved down from 2 to 3; it went from open to "
            "ruled out; it cites checks/1-compare.json, because the router spreads work as "
            "before.") in h2["lines"]
    # the reading pane's JSON: the same leads view, and the checklist in
    # the list's order
    fv = api.finding_view(ws.root, CID)
    assert fv["leads"]["summary"] == lv["summary"]
    assert any("moved up from 3 to 1" in x for x in fv["leads"]["history"][1]["lines"])
    lines = [x["line"] for x in fv["checklist"]]
    assert [x[:12] for x in lines] == ["1. Lead 3: t", "2. Lead 1: t", "3. Lead 2: t"]
    assert lines[2].startswith("3. Lead 2: the router's spread.")
    assert "Now: ruled out, because the router spreads work as before." in lines[2]
    assert [x["state"] for x in fv["checklist"]] == ["open", "open", "ruled-out"]
    # the map: the count and the top lead
    text = "\n".join(guide.render(guide.build_map(ws.root)))
    assert "Leads: 3 leads (2 open, 1 ruled out); next: lead 3, the load and its mix" in text


# --------------------------------------------------------------------------- #
# A question shows the list; trying again keeps the question short
# --------------------------------------------------------------------------- #


def _asked(w, monkeypatch):
    """Rule on, unattended: the answer can't tell, so the session brings its
    leads list up to date (scheduled_fakes.LEADS) and asks; no verdict."""
    turn_on(w)
    monkeypatch.setenv(unattended.ENV, "1")
    s = Session(w, default={"level": "cant-tell"})
    s.run()
    (iid,) = s.asked
    return iid


def _case(w):
    return store.LocalWorkQueue(w.ws).get(w.case_id)


def test_the_question_shows_the_leads_everywhere(world, monkeypatch):
    w = world
    iid = _asked(w, monkeypatch)
    (bs,) = _case(w)["blind_spots"]
    assert bs["leads_version"] == 1
    words = Path(w.item(iid)["path"]).read_text(encoding="utf-8")
    # Every lead is closed before the owner is asked (ascender.cases.exits),
    # and the question is about the lead only a person knows.
    assert "## Ascender's leads (3, 0 open)" in words
    assert "No lead is open now." in words
    assert "This question is about lead 1 (the decode pods' config)" in words
    assert "3. Lead 3: a simulator run at two KV sizes." in words
    assert "`pin lead N` or `veto lead N`" in words
    assert "## What Ascender already checked" in words
    ev = [e for e in store.LocalWorkQueue(w.ws).events(w.case_id)
          if e["kind"] == "blind-spot"][-1]
    assert ev["detail"]["leads"] == 3
    # the map: how many, and the one Ascender would start with
    text = "\n".join(guide.render(guide.build_map(w.ws)))
    line = next(l for l in text.splitlines() if iid in l and "YOUR INPUT" in l)
    assert "Ascender has 3 leads (0 open)" in line
    # the page: every lead, in the item's plain words (api.item_view)
    pl = api.item_view(w.ws, iid)["item"]["plain"]["leads"]
    assert len(pl["leads"]) == 3 and len(pl["checked"]) == 1
    assert pl["summary"]


def test_the_codes_own_question_says_it_has_no_leads(world, monkeypatch):
    """An unattended "can't tell" verdict is refused and the code asks by
    itself; with no leads list, the item and the map say so."""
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
    assert stages.NO_LEADS in words
    text = "\n".join(guide.render(guide.build_map(w.ws)))
    assert "Ascender has no leads list for it yet." in text


def test_try_again_starts_from_the_note_and_the_list_carries_over(world, monkeypatch):
    w = world
    iid = _asked(w, monkeypatch)
    w.answer(iid, item=iid, choice="try-again", who="Avery",
             note="pin lead 3, and also look at node moves")
    assert apply_mod.apply(w.ws, tools=w.tools(True), out=lambda x: None)["left"] == []
    c = _case(w)
    q = c["questions"][-1]
    # short: the owner's note (its pin applied), not the whole list
    assert q["text"] == "Try again: and also look at node moves"
    # No lead is open when the owner is asked, so none is on top.
    assert q["leads_marked"] == [{"lead": 3, "mark": "pin"}] and "top_lead" not in q
    doc = leads.read(w.ws, w.case_id)
    assert doc["leads"][0]["id"] == 3 and leads.mark_of(doc["leads"][0]) == "pin"
    (ev,) = [e for e in store.LocalWorkQueue(w.ws).events(w.case_id)
             if e["kind"] == leads.OWNER_EVENT]
    assert (ev["who"], ev["source"]) == ("Avery", "inbox")
    # the new study's question points at the list, which carries over
    assert "Its leads list carries over: 3 leads" in stages._question(c, w.ws)
    e = next(x for x in M.next_steps(w.ws)["findings"] if x["case_id"] == w.case_id)
    assert e["step"] == "open"


def test_a_try_again_supply_note_pins_a_lead(world, monkeypatch):
    w = world
    iid = _asked(w, monkeypatch)
    w.answer(iid, item=iid, choice="supply", value="512", who="Avery", note="pin lead 3")
    assert apply_mod.apply(w.ws, tools=w.tools(True), out=lambda x: None)["left"] == []
    doc = leads.read(w.ws, w.case_id)
    assert doc["leads"][0]["id"] == 3 and leads.mark_of(doc["leads"][0]) == "pin"


def test_try_again_with_no_note_starts_from_the_lead_it_was_about(world, monkeypatch):
    w = world
    iid = _asked(w, monkeypatch)
    w.answer(iid, item=iid, choice="try-again", who="Avery")
    assert apply_mod.apply(w.ws, tools=w.tools(True), out=lambda x: None)["left"] == []
    # The owner is asked only once no lead is open (ascender.cases.exits), so
    # with no note the new round starts from the lead the question was
    # about, and stays short.
    q = _case(w)["questions"][-1]
    assert q["text"] == "Try again, starting with lead 1: the decode pods' config"
    assert q["top_lead"] == 1


def test_with_no_list_try_again_keeps_the_old_question(ws):
    assert leads.try_again_text(ws.root, CID, None, "What KV size?") == (
        "Try again: What KV size?", None)


def test_a_blind_spot_shows_the_list_too(ws):
    q = store.LocalWorkQueue(ws.root)
    c = q.get(CID)
    path, _ = stages.ask_value(ws.root, c, key="other", question="q", why="w", by="t")
    assert "Ascender's leads" not in path.read_text(encoding="utf-8")
    first(ws)
    closed_for_asking(ws)
    c = q.get(CID)
    path, evs = stages.ask_value(ws.root, c, key="decode-retries", question="Does the "
                                 "routing sidecar retry a reply request?",
                                 why="the code allows both", by="t", lead=3)
    q.save(c)
    q.add_events(CID, evs)
    assert "1. Lead 1: the node the slow servers share." in path.read_text(encoding="utf-8")
    assert q.get(CID)["blind_spots"][-1]["leads_version"] == 2


def test_the_events_are_known_kinds():
    assert {leads.LEADS_EVENT, leads.OWNER_EVENT} <= set(report.EVENT_KINDS)

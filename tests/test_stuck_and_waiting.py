"""Findings that are held although their next step is allowed: stuck (a
step refused, and nothing changed since) and waiting for data (`ascender
case wait-for`) (owner, 2026-12-04; ascender/cases/holds.py).

`ascender move-on` stops them as `stuck` and `waiting-data`; the map counts
them apart from "waits on you" and "moving on", asking the same code; the
page gives each its own badge, with the reason and what ends it. Neither
writes an inbox item or tells the owner. Small made-up workspaces
(tests/guide_fakes.py): no runtime, network, cluster or GitHub.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import guide_fakes as gf
from ascender import cli, guide, inbox, ledger, moving_on as M, notify, unattended
from ascender.cases import holds, store
from ascender.ui import api

UNATTENDED = {unattended.ENV: "1"}
GPU = "no repo in repos.yaml holds component 'gpu'"
PLAN_OK = gf.approval("plan")


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return gf.Workspace(tmp_path / "ws")


def entry(ws, cid, environ=None):
    doc = M.next_steps(ws.root, environ={} if environ is None else environ)
    return next(e for e in doc["findings"] if e["case_id"] == cid)


def events(ws, cid, kind=None):
    evs = store.LocalWorkQueue(ws.root).events(cid)
    return [e for e in evs if kind is None or e["kind"] == kind]


def run(ws, *argv):
    return cli.main([*argv, "--workspace", str(ws.root)])


def save_day(ws, day):
    p = ws.root / "snapshots" / day / "snapshot.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{}\n")


def stuck_open(ws, cid="oak-1"):
    """A finding at Open whose step refuses: its component has no repo."""
    ws.case(cid, stage="open")
    assert run(ws, "case", "open", cid, "--component", "gpu") == 1


def find(doc, cid):
    return next(f for f in doc["findings"] if f["case_id"] == cid)


# --------------------------------------------------------------------------- #
# Stuck
# --------------------------------------------------------------------------- #


def test_a_refused_step_is_recorded_and_the_next_list_stops_it_as_stuck(ws, capsys):
    ws.case("oak-1", stage="open")
    assert entry(ws, "oak-1")["may_go_on"]
    assert run(ws, "case", "open", "oak-1", "--component", "gpu") == 1
    out = capsys.readouterr().out
    assert f"STOPPED: {GPU}" in out and "recorded: finding oak-1 is stuck" in out
    [ev] = events(ws, "oak-1", holds.STEP_STOPPED)
    d = ev["detail"]
    assert (d["step"], d["command"], d["stage"], d["refusal"]) == ("open", "open", "open", GPU)
    assert set(d) >= {"newest_day", "repos_sha256", "unattended"} and ev["at"]
    for environ in ({}, UNATTENDED):
        e = entry(ws, "oak-1", environ)
        assert (e["may_go_on"], e["stop"], e["step"]) == (False, "stuck", "open")
        assert GPU in e["why"] and e["hold"]["step"] == "open"
        assert e["hold"]["short"] == 'no code repo for "gpu"'
        assert "repos.yaml" in e["hold"]["clears"]
    text = "\n".join(M.lines(M.next_steps(ws.root, environ={})))
    assert "Stops: stuck" in text and "Goes on: " in text and GPU in text


def test_a_later_event_clears_it_but_a_note_or_another_refusal_does_not(ws):
    stuck_open(ws)
    ws.event("oak-1", "note", who="agent session", source="agent", at="2099-01-01T00:00:00Z")
    assert entry(ws, "oak-1")["stop"] == "stuck"
    stuck_open(ws, "oak-2")
    # Tried again, refused again (another text): still stuck, the newest says why.
    assert holds.record_refusal(ws.root, "oak-2", "open", "it refused again", by="x",
                                environ={}) is not None
    assert len(events(ws, "oak-2", holds.STEP_STOPPED)) == 2
    e = entry(ws, "oak-2")
    assert e["stop"] == "stuck" and "it refused again" in e["why"]
    ws.event("oak-1", "fact-supplied", who="Robin Owner", source="chat",
             at="2099-01-01T00:00:01Z")
    e = entry(ws, "oak-1")
    assert (e["may_go_on"], e["step"], e["stop"], e["hold"]) == (True, "open", None, None)


def test_a_repos_yaml_edit_clears_it(ws):
    stuck_open(ws)
    (ws.root / "repos.yaml").write_text("repos: []\n")
    assert entry(ws, "oak-1")["may_go_on"]
    assert run(ws, "case", "open", "oak-1", "--component", "gpu") == 1   # stuck again
    assert entry(ws, "oak-1")["stop"] == "stuck"
    (ws.root / "repos.yaml").write_text("repos: [] # edited\n")
    assert entry(ws, "oak-1")["may_go_on"]


def test_a_cluster_yaml_edit_clears_it(ws):
    # A step can wait on a pool setting in cluster.yaml (the pool twin's
    # server_label, issue #252): setting it lets the step run again.
    stuck_open(ws)
    (ws.root / "cluster.yaml").write_text("pools: []\n")
    assert entry(ws, "oak-1")["may_go_on"]
    case = {"case_id": "oak-1", "stage": "open"}
    assert holds.refused_since(ws.root, case, "open") is None
    assert run(ws, "case", "open", "oak-1", "--component", "gpu") == 1   # stuck again
    [_, ev] = events(ws, "oak-1", holds.STEP_STOPPED)
    assert ev["detail"]["cluster_sha256"] == holds.cluster_sha256(ws.root)
    assert entry(ws, "oak-1")["stop"] == "stuck"
    assert holds.refused_since(ws.root, case, "open") is not None
    (ws.root / "cluster.yaml").write_text("pools: [] # edited\n")
    assert entry(ws, "oak-1")["may_go_on"]
    assert holds.refused_since(ws.root, case, "open") is None


def test_a_refusal_saved_before_cluster_yaml_was_recorded_stays_stuck(ws):
    stuck_open(ws)
    old = [dict(e, detail={k: v for k, v in e["detail"].items() if k != "cluster_sha256"})
           for e in events(ws, "oak-1")]
    (ws.root / "cluster.yaml").write_text("pools: []\n")
    case = {"case_id": "oak-1", "stage": "open"}
    assert holds.stuck(ws.root, case, "open", events=old)["kind"] == "stuck"
    assert holds.refused_since(ws.root, case, "open", events=old) is not None


def test_a_new_snapshot_day_clears_it(ws):
    save_day(ws, "2026-12-03")
    stuck_open(ws)
    assert events(ws, "oak-1", holds.STEP_STOPPED)[0]["detail"]["newest_day"] == "2026-12-03"
    e = entry(ws, "oak-1")
    assert e["stop"] == "stuck" and "newer than Dec 3" in e["hold"]["clears"]
    save_day(ws, "2026-12-04")
    assert entry(ws, "oak-1")["may_go_on"]


def test_another_stage_clears_it(ws):
    stuck_open(ws)
    ws.update("oak-1", stage="plan", checkouts=[gf.checkout()])
    e = entry(ws, "oak-1")
    assert (e["may_go_on"], e["step"]) == (True, "plan")


def test_permission_refusals_and_out_of_turn_steps_write_nothing(ws, monkeypatch, capsys):
    # A step the standing rule doesn't cover, unattended: move-on stops it
    # as "session", so the command's refusal is not recorded.
    ws.case("oak-d", stage="draft-answer", checkouts=[gf.checkout()],
            plan=gf.plan(1, approved=PLAN_OK), rung=1, approvals=[PLAN_OK])
    assert entry(ws, "oak-d", UNATTENDED)["stop"] == "session"
    # A step move-on does not offer (the finding is at Open, not Plan).
    ws.case("oak-o", stage="open")
    # An owner-only refusal, unattended: a "can't tell" verdict is refused
    # (unattended.Refused) and asks the owner instead.
    ws.case("oak-v", stage="verdict", checkouts=[gf.checkout()],
            plan=gf.plan(1, approved=PLAN_OK), rung=1, approvals=[PLAN_OK],
            answer=gf.answer())
    monkeypatch.setenv(unattended.ENV, "1")
    assert run(ws, "case", "draft", "oak-d") == 1
    assert run(ws, "case", "plan", "oak-o") == 1
    assert run(ws, "case", "verdict", "oak-v", "--level", "cant-tell", "--reason", "r") == 2
    out = capsys.readouterr().out
    assert "REFUSED:" in out and "recorded:" not in out
    for cid in ("oak-d", "oak-o", "oak-v"):
        assert events(ws, cid, holds.STEP_STOPPED) == [], cid


def test_only_step_commands_record(ws):
    ws.case("oak-1", stage="open")
    assert holds.record_refusal(ws.root, "oak-1", "review", "no", by="x") is None
    assert holds.record_refusal(ws.root, "nobody", "open", "no", by="x") is None
    assert set(holds.COMMAND_STEPS) == {"open", "plan", "draft", "verdict", "action",
                                        "ask-launch", "sync", "rung3", "finish-reopen",
                                        "floor", "leads", "sim twin", "sim traffic",
                                        "sim check"}
    named = {c.split()[2] for c in (*M.COMMANDS.values(), M.LOOP_COMMAND)
             if c.startswith("ascender case ")}
    # The boxes before a rung 2 run (issue #209): `ascender sim twin|traffic|check`.
    named |= {"sim " + c.split()[2] for c in M.COMMANDS.values()
              if c.startswith("ascender sim ")}
    assert named - {"stale-recommend"} == set(holds.COMMAND_STEPS)
    for steps in holds.COMMAND_STEPS.values():
        assert set(steps) <= set(M.MAP_STEP)


def test_a_step_that_runs_but_changes_nothing_is_stuck(ws, monkeypatch, capsys):
    from ascender.cases import stages
    ws.case("oak-1", stage="open")
    ws.case("oak-2", stage="open")
    monkeypatch.setattr(stages, "open_case", lambda ws_, cid, **kw: {
        "case": store.LocalWorkQueue(ws_).get(cid), "state": "already"})
    assert run(ws, "case", "open", "oak-1") == 0
    assert "recorded: finding oak-1 is stuck" in capsys.readouterr().out
    [ev] = events(ws, "oak-1", holds.STEP_STOPPED)
    assert ev["detail"]["refusal"] == holds.NO_CHANGE
    e = entry(ws, "oak-1")
    assert e["stop"] == "stuck" and "nothing changed" in e["why"]

    def opens(ws_, cid, **kw):             # a step that moves the finding on
        ws.update(cid, stage="plan", checkouts=[gf.checkout()])
        return {"case": store.LocalWorkQueue(ws_).get(cid), "state": "opened"}
    monkeypatch.setattr(stages, "open_case", opens)
    assert run(ws, "case", "open", "oak-2") == 0
    assert events(ws, "oak-2", holds.STEP_STOPPED) == []
    assert entry(ws, "oak-2")["may_go_on"]


def test_a_quiet_sync_is_never_stuck(ws, monkeypatch):
    from ascender.cases import stages
    ws.case("oak-r", stage="run", checkouts=[gf.checkout()],
            plan=gf.plan(2, approved=PLAN_OK), rung=2, approvals=[PLAN_OK],
            launches=[gf.launch("running", started_at="2026-11-25T10:02:00Z")])
    monkeypatch.setattr(stages, "sync", lambda ws_, cid, **kw:
                        store.LocalWorkQueue(ws_).get(cid))
    assert run(ws, "case", "sync", "oak-r") == 0
    assert events(ws, "oak-r", holds.STEP_STOPPED) == []
    assert entry(ws, "oak-r")["stop"] == "running"


def test_a_running_test_whose_records_cant_be_copied_is_stuck(ws):
    ws.case("oak-r", stage="run", checkouts=[gf.checkout()],
            plan=gf.plan(2, approved=PLAN_OK), rung=2, approvals=[PLAN_OK],
            launches=[gf.launch("running", started_at="2026-11-25T10:02:00Z")])
    doc = M.next_steps(ws.root, environ={})
    assert "ascender case sync oak-r" in [f["command"] for f in doc["first"]]
    assert holds.record_refusal(ws.root, "oak-r", "sync", "the runtime can't be read",
                                by="agent session", environ={}) is not None
    doc = M.next_steps(ws.root, environ={})
    e = find(doc, "oak-r")
    assert (e["stop"], e["hold"]["step"]) == ("stuck", "sync")
    assert "ascender case sync oak-r" not in [f["command"] for f in doc["first"]]
    assert doc["simulator_busy"] == ["oak-r"]         # its test still runs: one at a time
    f = find(guide.build_map(ws.root), "oak-r")
    assert f["state"] == "stuck" and "the runtime can't be read" in f["state_text"]


def test_with_case_a_stuck_sync_of_another_finding_is_not_offered_first(ws):
    """`move-on --case ID` offers the same syncs first as the whole list."""
    ws.case("oak-1", stage="open")
    ws.case("oak-r", stage="run", checkouts=[gf.checkout()],
            plan=gf.plan(2, approved=PLAN_OK), rung=2, approvals=[PLAN_OK],
            launches=[gf.launch("running", started_at="2026-11-25T10:02:00Z")])
    one = M.next_steps(ws.root, case_id="oak-1", environ={})
    assert "ascender case sync oak-r" in [f["command"] for f in one["first"]]
    assert holds.record_refusal(ws.root, "oak-r", "sync", "the runtime can't be read",
                                by="agent session", environ={}) is not None
    one = M.next_steps(ws.root, case_id="oak-1", environ={})
    assert "ascender case sync oak-r" not in [f["command"] for f in one["first"]]


# --------------------------------------------------------------------------- #
# Waiting for data
# --------------------------------------------------------------------------- #


def test_wait_for_stops_it_until_the_snapshot_is_saved(ws, monkeypatch, capsys):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()])
    save_day(ws, "2026-12-03")
    monkeypatch.setenv(unattended.ENV, "1")        # safe unattended: a wait, not a choice
    before = sorted(p.name for p in inbox.inbox_dir(ws.root).glob("**/*"))
    assert run(ws, "case", "wait-for", "oak-1", "--day", "2026-12-03", "--day", "2026-12-04",
               "--why", "the plan starts once Dec 3 and Dec 4 are saved") == 0
    assert "waits for data" in capsys.readouterr().out
    assert sorted(p.name for p in inbox.inbox_dir(ws.root).glob("**/*")) == before
    [ev] = events(ws, "oak-1", holds.WAITS_FOR_DATA)
    assert ev["detail"]["days"] == ["2026-12-03", "2026-12-04"] and ev["source"] == "agent"
    for environ in ({}, UNATTENDED):
        e = entry(ws, "oak-1", environ)
        assert (e["may_go_on"], e["stop"], e["step"]) == (False, "waiting-data", "plan")
        assert e["hold"]["missing"] == ["2026-12-04"] and "Dec 4" in e["why"]
        assert e["hold"]["short"] == "until Dec 4 is saved"
        assert "the plan starts once" in e["why"]
    save_day(ws, "2026-12-04")
    e = entry(ws, "oak-1", UNATTENDED)
    assert (e["may_go_on"], e["step"], e["stop"]) == (True, "plan", None)


def test_a_wait_does_not_hide_what_waits_on_the_owner(ws):
    ws.case("oak-1", stage="plan-review", checkouts=[gf.checkout()], plan=gf.plan(2), rung=2,
            wait_data={"days": ["2026-12-04"], "why": "w", "by": "x", "at": "t"})
    iid = ws.go_item("plan-approval", case_id="oak-1")
    e = entry(ws, "oak-1")
    assert (e["stop"], e["items"]) == ("go", [iid])


def test_wait_for_refuses_and_clear_ends_it(ws, capsys):
    ws.case("oak-1", stage="plan", checkouts=[gf.checkout()])
    save_day(ws, "2026-12-03")
    for argv in (["--day", "12/04/2026", "--why", "w"], ["--day", "2026-12-03", "--why", "w"],
                 ["--why", "w"], ["--day", "2026-12-09", "--why", " "]):
        assert run(ws, "case", "wait-for", "oak-1", *argv) == 1, argv
    out = capsys.readouterr().out
    assert "already saved" in out and "not a day" in out
    assert events(ws, "oak-1", holds.WAITS_FOR_DATA) == []
    assert run(ws, "case", "wait-for", "oak-1", "--clear", "--why", "w") == 1   # nothing to end
    assert run(ws, "case", "wait-for", "oak-1", "--day", "2026-12-09", "--why", "w") == 0
    assert entry(ws, "oak-1")["stop"] == "waiting-data"
    assert run(ws, "case", "wait-for", "oak-1", "--clear", "--why", "that day won't come") == 0
    assert entry(ws, "oak-1")["may_go_on"]
    assert store.LocalWorkQueue(ws.root).get("oak-1")["wait_data"] is None
    ws.case("oak-2", stage="closed", status="closed",
            closed=gf.closed("nothing-to-do", "2026-11-24T00:00:00Z"))
    assert run(ws, "case", "wait-for", "oak-2", "--day", "2026-12-09", "--why", "w") == 1


# --------------------------------------------------------------------------- #
# The map, notify and the page
# --------------------------------------------------------------------------- #


def held_world(ws):
    stuck_open(ws, "oak-s")
    ws.case("oak-w", stage="plan", checkouts=[gf.checkout()])
    holds.wait_for(ws.root, "oak-w", days=["2026-12-04"], why="the plan waits for Dec 4",
                   by="agent session")
    ws.case("oak-m", stage="plan", checkouts=[gf.checkout()])


def test_the_top_part_counts_them_apart(ws):
    held_world(ws)
    doc = guide.build_map(ws.root)
    ip = doc["top"]["in_progress"]
    assert (ip["total"], ip["waits_on_you"], ip["stuck"], ip["waiting_data"],
            ip["moving_on"]) == (3, 0, 1, 1, 1)
    assert ip["stuck_why"] == ['no code repo for "gpu"']
    assert ip["waiting_until"] == ["until Dec 4 is saved"]
    assert doc["top"]["decisions"] == [] and doc["top"]["questions"] == []
    assert guide.top_lines(doc)[2] == (
        '  3 findings in progress: 1 stuck (no code repo for "gpu"), 1 waiting for data '
        "(until Dec 4 is saved), 1 moving on by itself.")
    s, w = find(doc, "oak-s"), find(doc, "oak-w")
    assert (s["group"], s["state"], w["group"], w["state"]) == (
        "rest", "stuck", "rest", "waiting-data")
    assert GPU in s["state_text"] and "repos.yaml" in s["next"]
    assert "the plan waits for Dec 4" in w["state_text"] and "Dec 4" in w["next"]
    assert "do-now" not in [b["do"] for b in s["buttons"] + w["buttons"]]


def test_the_map_and_move_on_never_disagree(ws):
    held_world(ws)
    doc = guide.build_map(ws.root)
    listed = {e["case_id"]: e["stop"] for e in M.next_steps(ws.root,
                                                           environ=guide.SCHEDULED)["findings"]}
    for f in doc["findings"]:
        if f["state"] in ("stuck", "waiting-data"):
            assert listed[f["case_id"]] == f["state"], f["case_id"]
        if listed[f["case_id"]] in ("stuck", "waiting-data"):
            assert f["state"] == listed[f["case_id"]], f["case_id"]


def test_they_write_no_inbox_item_and_tell_nobody(ws):
    held_world(ws)
    assert inbox.walk(ws.root) == []
    res = notify.tell(ws.root, dry_run=True)
    assert res["waiting"] == [] and res["new"] == []


def test_the_page_shows_each_badge_with_its_reason(ws):
    """In progress lists each under its own state, with the reason as the
    card's note; the reading pane has the state, its text and what ends it.
    "Waits on you" keeps its own folder, and these are not in it."""
    from ui_fakes import Running
    held_world(ws)
    doc = guide.build_map(ws.root)
    s, w = find(doc, "oak-s"), find(doc, "oak-w")
    r = Running(ws.root)
    try:
        groups = {g["key"]: g for g in r.inbox("progress")["groups"]}
        [cs] = [c for c in groups["stuck"]["cards"] if c["case_id"] == "oak-s"]
        [cw] = [c for c in groups["waiting-data"]["cards"] if c["case_id"] == "oak-w"]
        assert (cs["state"], cs["state_words"], cs["note"]) == (
            "stuck", "Stuck", 'No code repo for "gpu"')
        assert (cw["state"], cw["state_words"], cw["note"]) == (
            "waiting-data", "Waiting for data", "Until Dec 4 is saved")
        assert groups["stuck"]["name"] == "Stuck"
        assert groups["waiting-data"]["name"] == "Waiting for data"
        needs = {c.get("case_id") for c in r.cards("needs")}
        assert not needs & {"oak-s", "oak-w"}
        for cid, f in (("oak-s", s), ("oak-w", w)):
            v = r.finding(cid)
            assert v["finding"]["state"] == f["state"]
            assert v["finding"]["state_text"] == f["state_text"]
            assert v["finding"]["next"] == f["next"]
    finally:
        r.stop()
    # The pane gives each state its own tag colour, apart from the go's.
    js = (Path(api.__file__).parent / "web" / "pane.js").read_text()
    tags = js.split("const STATE_TAG = {", 1)[1].split("};", 1)[0]
    assert "stuck:" in tags and '"waiting-data":' in tags

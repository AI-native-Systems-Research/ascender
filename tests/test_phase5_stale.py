"""Phase 5 staleness of open cases, on made-up snapshots in a scratch folder.

The plan's test: two made-up snapshots with one flag changed pause the
right open case and leave the others alone, and the frozen baseline
evidence is never changed. Then the owner's three choices (close as
resolved, re-baseline, keep going), each an event, in chat and through the
inbox. The answer files here stand in for the owner, in a scratch folder
only (A3).
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import pytest

import phase3_fakes as fk
import phase5_fakes as f5
from ascender import inbox, knowledge, ledger, report, unattended
from ascender.cases import apply as apply_mod, edit, stages, staleness, store, versions
from ascender.changes import recheck, run, stale
from ascender.cli import main as cli_main
from phase4_fakes import world  # noqa: F401  (fixture)

AT = "2026-11-23T10:00:00Z"
D1, D2, D3 = "2026-11-21", "2026-11-22", "2026-11-23"
DECODE = {"source": "rule_pack", "rule": "decode-queue", "component": "decode"}
EPP = {"source": "rule_pack", "rule": "epp-thing", "component": "epp"}


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return fk.write_workspace(tmp_path / "ws")


class FakeGw:
    """Stands in for groundwork: every checkout is safe, studies are planning."""

    def __init__(self, state: str = "planning"):
        self.state = state
        self.set = []

    def safe_to_remove(self, path, studies):
        return {"safe": True}

    def study_state(self, study):
        return {"state": self.state}

    def set_study_state(self, study, state, *, reason=None, by=None):
        self.set.append((Path(study).name, state, by))
        self.state = state


def _tree(path: Path) -> dict[str, str]:
    return {p.relative_to(path).as_posix(): hashlib.sha256(p.read_bytes()).hexdigest()
            for p in sorted(path.rglob("*")) if p.is_file()} if path.is_dir() else {}


def _flag(cfg, seqs):
    return f5.changed(cfg, "pine-serving", "leaderworkersets", "pine-abc123-decode",
                      lambda o: o["spec"]["leaderWorkerTemplate"]["workerTemplate"]["spec"]
                      ["containers"][0].update(args=[f5.vllm_script(max_seqs=seqs)]))


def _open(ws, cid, *, pool="pine", signals=(DECODE,), baseline=D1):
    return f5.closed_case(ws, cid, pool=pool, signals=list(signals), last_seen=baseline,
                          status="open")


def _world(ws):
    cfg = f5.base_config()
    f5.write_snapshot(ws, D1, config=cfg, versions_doc=f5.versions())
    f5.write_snapshot(ws, D2, config=_flag(cfg, 128), versions_doc=f5.versions())
    _open(ws, "pine-decode-open")                              # touched: paused
    _open(ws, "pine-epp-open", signals=[EPP])                  # another component
    _open(ws, "oak-decode-open", pool="oak")                   # another pool
    _open(ws, "pine-decode-new", baseline=D2)                  # frozen on the new day
    f5.closed_case(ws, "pine-epp-ntd", pool="pine", signals=[EPP], last_seen=D1)
    return cfg


def _run(ws, days=None):
    out = []
    assert run.run(ws, days=days, at=AT, out=out.append) == 0
    return out


def _case(ws, cid):
    return store.LocalWorkQueue(ws).get(cid)


def _events(ws, cid):
    return store.LocalWorkQueue(ws).events(cid)


def _baselines(ws):
    return {c["case_id"]: c["baseline"] for c in store.LocalWorkQueue(ws).all()}


# --------------------------------------------------------------------------- #
# The plan's test
# --------------------------------------------------------------------------- #


def test_two_snapshots_one_flag_pause_the_right_open_case_and_leave_the_evidence(ws):
    _world(ws)
    snaps, cases, bases = _tree(ws / "snapshots"), _tree(ws / "cases"), _baselines(ws)
    lines = _run(ws)
    doc = json.loads(run.path_for(ws, D2).read_text())
    # the right case is paused, at its next stage, and the others are left alone
    assert [p["case_id"] for p in doc["stale"]] == ["pine-decode-open"]
    after = _tree(ws / "cases")
    moved = sorted({k.split("/")[0] for k in set(after) | set(cases)
                    if after.get(k) != cases.get(k)})
    assert moved == ["pine-decode-open"]
    c = _case(ws, "pine-decode-open")
    assert (c["status"], c["stage"], c["waiting"]) == ("open", "open", store.PAUSED_STALE)
    assert c["stale"]["days"] == [D2] and c["stale"]["choice"] is None
    assert c["stale"]["baseline_day"] == D1 and c["stale"]["was_waiting"] is None
    [ev] = _events(ws, "pine-decode-open")
    assert (ev["kind"], ev["source"], ev["who"], ev["snapshot_id"]) == \
        ("paused-stale", "change", "ascender changes", D2)
    assert ev["kind"] in report.EVENT_KINDS
    # the frozen evidence is never changed: no snapshot file, no baseline
    assert _tree(ws / "snapshots") == snaps
    assert _baselines(ws) == bases
    # an inbox item with the three choices, and the change that touched it
    [item] = [i for i in inbox.items(ws) if i["kind"] == "staleness"]
    assert item["case_id"] == "pine-decode-open"
    assert item["choices"] == ["close-resolved", "re-baseline", "keep-going"]
    body = Path(item["path"]).read_text()
    assert "leaderworkersets pine-abc123-decode (decode) changed" in body
    assert "not known" in body and "ascender case stale pine-decode-open" in body
    assert any("staleness: pine-decode-open" in l for l in lines)


def test_running_twice_changes_nothing_more(ws):
    _world(ws)
    _run(ws)
    cases, inb, ch = _tree(ws / "cases"), _tree(ws / "inbox"), _tree(ws / "changes")
    _run(ws)
    assert (_tree(ws / "cases"), _tree(ws / "inbox"), _tree(ws / "changes")) == (cases, inb, ch)


def test_a_half_done_pause_is_finished_on_the_next_run(ws):
    _world(ws)
    _run(ws)
    c = _case(ws, "pine-decode-open")
    rec = c["stale"]
    c["stale"], c["waiting"] = None, None            # the save was cut short
    store.LocalWorkQueue(ws).save(c)
    _run(ws)
    c = _case(ws, "pine-decode-open")
    assert c["waiting"] == store.PAUSED_STALE and c["stale"]["item_id"] == rec["item_id"]
    assert len(_events(ws, "pine-decode-open")) == 1


def test_a_later_change_adds_to_the_same_pause(ws):
    cfg = _world(ws)
    f5.write_snapshot(ws, D3, config=_flag(cfg, 256), versions_doc=f5.versions())
    _run(ws)
    c = _case(ws, "pine-decode-open")
    assert c["stale"]["days"] == [D2, D3]
    assert [e["snapshot_id"] for e in _events(ws, "pine-decode-open")] == [D2, D3]
    got = sorted((i["case_id"], i["day"]) for i in inbox.items(ws) if i["kind"] == "staleness")
    # one item for the old pause; the case frozen on D2 is paused by D3's change
    assert got == [("pine-decode-new", D3), ("pine-decode-open", D2)]
    d3 = json.loads(run.path_for(ws, D3).read_text())
    [p] = [x for x in d3["stale"] if x["case_id"] == "pine-decode-open"]
    assert p["still_paused_from"] == D2 and p["item_id"] == c["stale"]["item_id"]


def test_the_symptoms_are_read_and_missing_is_not_gone(ws):
    _world(ws)
    sig = ws / "signals" / f"{D2}.json"
    sig.parent.mkdir(exist_ok=True)
    sig.write_text(json.dumps({"signals": [], "pools": {
        "pine": {"inputs": {"rule_pack": {"file": "x.json", "sha256": "0"}}},
        "oak": {"inputs": {"rule_pack": {"missing": True}}}}}))
    case = _case(ws, "pine-decode-open")
    assert stale.symptoms(ws, case, D2)["summary"] == "gone"
    oak = _case(ws, "oak-decode-open")
    assert stale.symptoms(ws, oak, D2)["summary"] == "not known"
    sig.write_text(json.dumps({"signals": [{"fingerprint": "sig-pine-decode-open-0"}],
                               "pools": {}}))
    assert stale.symptoms(ws, case, D2)["summary"] == "still there"
    assert stale.symptoms(ws, case, D3)["summary"] == "not known"   # no file for D3


# Goal and SLO flags (issue #99): read by their own goal and tier in
# goals.json, never by "the file is there".

G1, G2, G3 = "2026-11-24", "2026-11-25", "2026-11-26"
WINDOW = {"source": "slo", "goal": "latency", "tier": "all", "kind": "window"}
BUDGET = {"source": "slo", "goal": "latency", "tier": "all", "kind": "budget"}
GOAL = {"source": "goal", "goal": "latency"}


def _goal_case(key, fp="fp-goal-0"):
    return {"case_id": "pine-goal", "pool_id": "pine",
            "signals": [{"fingerprint": fp, "title": "made-up goal", "pool_id": "pine",
                         "key": dict(key, pool="pine", cluster="c1")}]}


def _goal_day(ws, day, rows=None, *, flags=()):
    """signals/<day>.json for pool pine, and its goals.json (`rows`; None:
    the goals input is missing)."""
    rel = f"snapshots/{day}/verdict/goals.json"
    if rows is not None:
        p = ws / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"pools": {"pine": {"goals": rows}}}))
    inp = {"file": rel, "sha256": "0"} if rows is not None else {"file": rel, "missing": True}
    sig = ws / "signals" / f"{day}.json"
    sig.parent.mkdir(exist_ok=True)
    sig.write_text(json.dumps({"signals": [{"fingerprint": f, "level": "missed"}
                                           for f in flags],
                               "pools": {"pine": {"inputs": {"goals": inp}}}}))


def _row(result="met", why=None, slo=None):
    r = {"id": "latency", "result": result}
    if why:
        r["why"] = why
    if slo is not None:
        r["slo"] = slo
    return r


def _tier(result="met", why=None, period=None):
    t = {"result": result}
    if why:
        t["why"] = why
    if period is not None:
        t["period"] = period
    return {"tiers": {"all": t}}


def _look(ws, key, day=G1):
    r = stale.symptoms(ws, _goal_case(key), day)
    [row] = r["signals"]
    return r["summary"], row["seen"], row["why"]


def test_an_slo_window_flag_is_gone_only_when_its_tier_was_judged_and_met(ws):
    _goal_day(ws, G1, [_row(slo=_tier("met"))])
    summary, seen, why = _look(ws, WINDOW)
    assert (summary, seen) == ("gone", False)
    assert "judged and met" in why
    # the goal's SLO block was not judged: not known, with its why
    _goal_day(ws, G1, [_row("not known", slo={"result": "not known",
                                              "why": "made-up reason the goal was not judged"})])
    summary, seen, why = _look(ws, WINDOW)
    assert (summary, seen) == ("not known", None)
    assert "made-up reason the goal was not judged" in why
    # the tier itself not judged
    _goal_day(ws, G1, [_row(slo=_tier("not known", why="no window could be judged"))])
    assert _look(ws, WINDOW)[1:] == (None, "goal latency tier all was not judged on "
                                           f"{G1}: no window could be judged")
    # the tier not in the file, or the goal not in the file
    _goal_day(ws, G1, [_row(slo={"tiers": {"other": {"result": "met"}}})])
    assert _look(ws, WINDOW)[:2] == ("not known", None)
    _goal_day(ws, G1, [])
    assert _look(ws, WINDOW)[:2] == ("not known", None)
    # the goals input missing: as before
    _goal_day(ws, G1, None)
    assert _look(ws, WINDOW)[1:] == (None, f"the slo output for pool pine is missing on {G1}")
    # seen again: still there, before goals.json is looked at
    _goal_day(ws, G1, [], flags=["fp-goal-0"])
    assert _look(ws, WINDOW)[:2] == ("still there", True)


def test_an_slo_budget_flag_is_gone_only_when_its_period_is_within(ws):
    _goal_day(ws, G1, [_row(slo=_tier(period={"result": "within"}))])
    assert _look(ws, BUDGET)[:2] == ("gone", False)
    _goal_day(ws, G1, [_row(slo=_tier(period={"result": "not known",
                                              "why": "1 of 7 days missing"}))])
    summary, seen, why = _look(ws, BUDGET)
    assert (summary, seen) == ("not known", None) and "1 of 7 days missing" in why
    # over, yet its flag is not there: not "gone"
    _goal_day(ws, G1, [_row(slo=_tier(period={"result": "over"}))])
    assert _look(ws, BUDGET)[1] is None
    # a tier with no period at all
    _goal_day(ws, G1, [_row(slo=_tier())])
    assert _look(ws, BUDGET)[1] is None


def test_a_goal_flag_is_gone_only_when_its_goal_was_judged_and_met(ws):
    _goal_day(ws, G1, [_row("met")])
    summary, seen, why = _look(ws, GOAL)
    assert (summary, seen) == ("gone", False) and "judged and met" in why
    # before #99 these read "gone": goals.json was there
    _goal_day(ws, G1, [_row("not known", why="made-up reason")])
    summary, seen, why = _look(ws, GOAL)
    assert (summary, seen) == ("not known", None)
    assert why == f"goal latency was not judged on {G1}: made-up reason"
    _goal_day(ws, G1, [])
    assert _look(ws, GOAL)[1:] == (None, "goal latency for pool pine is not in "
                                         f"snapshots/{G1}/verdict/goals.json")


def test_the_change_watch_reads_judged_goal_days_and_not_unjudged_ones(ws):
    from ascender.changes import watch
    w = {"since": G1, "before_day": G1, "until": G3}
    # only an SLO flag, seen before the change, judged and met after: quiet
    _goal_day(ws, G1, [_row(slo=_tier("missed"))], flags=["fp-goal-0"])
    for d in (G2, G3):
        _goal_day(ws, d, [_row(slo=_tier("met"))])
    res = watch.check(ws, _goal_case(WINDOW), w, G3)
    assert res["state"] == watch.QUIET and res["read_days"] == [G2, G3]
    # only a goal flag, the goal not judged on any day after: blind
    _goal_day(ws, G1, [_row("missed")], flags=["fp-goal-0"])
    for d in (G2, G3):
        _goal_day(ws, d, [_row("not known", why="made-up reason")])
    res = watch.check(ws, _goal_case(GOAL), w, G3)
    assert res["state"] == watch.BLIND and res["read_days"] == []


# --------------------------------------------------------------------------- #
# While paused, the case moves on only after the owner's choice
# --------------------------------------------------------------------------- #


def test_every_stage_step_refuses_while_paused(ws):
    _world(ws)
    _run(ws)
    cid = "pine-decode-open"
    tools = FakeGw()
    steps = [
        lambda: stages.open_case(ws, cid, by="t", tools=tools),
        lambda: stages.record_plan(ws, cid, by="t", tools=tools),
        lambda: stages.review_plan(ws, cid, "rework", source="chat", who="Avery", tools=tools,
                                   appr=object()),
        lambda: stages.launch(ws, cid, "prep-1", by="t", appr=object()),
        lambda: stages.draft_ready(ws, cid, by="t", tools=tools),
        lambda: stages.finalize(ws, cid, source="chat", quote="go", who="Avery", tools=tools,
                                appr=object()),
        lambda: stages.verdict(ws, cid, level="nothing-to-do", reason="r", by="t", tools=tools),
    ]
    for step in steps:
        with pytest.raises(stages.StageError, match="is paused"):
            step()


# --------------------------------------------------------------------------- #
# The owner's three choices
# --------------------------------------------------------------------------- #


def _choice_events(ws, cid):
    return [e for e in _events(ws, cid) if e["kind"] == "stale-choice"]


def test_keep_going_in_chat_is_an_event_and_ends_the_pause(ws):
    _world(ws)
    _run(ws)
    cid = "pine-decode-open"
    iid = _case(ws, cid)["stale"]["item_id"]
    res = staleness.choose(ws, cid, "keep-going", who="Avery", source="chat", note="no matter",
                           tools=FakeGw(), environ={})
    c = res["case"]
    assert (c["status"], c["stage"], c["waiting"], c["stale"]) == ("open", "open", None, None)
    [h] = c["stale_history"]
    assert (h["days"], h["choice"]["choice"], h["choice"]["who"], h["choice"]["source"]) == \
        ([D2], "keep-going", "Avery", "chat")
    [ev] = _choice_events(ws, cid)
    assert (ev["who"], ev["source"], ev["detail"]["choice"]) == ("Avery", "chat", "keep-going")
    assert ev["kind"] in report.EVENT_KINDS
    assert iid in inbox.handled(ws)
    assert c["baseline"]["snapshot_id"] == D1                    # the evidence as it was
    stages.not_paused(c)                                         # moves on again
    # a second choice is refused: the pause is over
    with pytest.raises(stages.StageError, match="not paused"):
        staleness.choose(ws, cid, "keep-going", who="Avery", source="chat", environ={})
    # the same day's change does not pause it again
    _run(ws)
    assert _case(ws, cid)["waiting"] is None


def test_a_chat_choice_refuses_an_unattended_session_and_needs_who(ws):
    _world(ws)
    _run(ws)
    before = _tree(ws / "cases")
    with pytest.raises(unattended.Refused):
        staleness.choose(ws, "pine-decode-open", "keep-going", who="Avery", source="chat",
                         environ={unattended.ENV: "1"})
    with pytest.raises(stages.StageError, match="who"):
        staleness.choose(ws, "pine-decode-open", "keep-going", who=" ", source="chat",
                         environ={})
    with pytest.raises(stages.StageError, match="source"):
        staleness.choose(ws, "pine-decode-open", "keep-going", who="Avery", source="agent",
                         environ={})
    assert _tree(ws / "cases") == before


def test_the_cli_refuses_unattended(ws, monkeypatch, capsys):
    _world(ws)
    _run(ws)
    monkeypatch.setenv(unattended.ENV, "1")
    rc = cli_main(["case", "stale", "pine-decode-open", "--workspace", str(ws),
                   "--choice", "keep-going", "--who", "Avery"])
    assert rc == 2 and "REFUSED" in capsys.readouterr().out
    assert _case(ws, "pine-decode-open")["waiting"] == store.PAUSED_STALE


def _answer(ws, iid, **fields):
    p = inbox.answers_dir(ws) / f"{iid}.yaml"        # the owner's file, scratch folder only
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("".join(f"{k}: {v}\n" for k, v in fields.items()))


def test_close_resolved_from_the_inbox_closes_it_and_works_unattended(ws):
    _world(ws)
    _run(ws)
    cid = "pine-decode-open"
    iid = _case(ws, cid)["stale"]["item_id"]
    _answer(ws, iid, choice="close-resolved", who="Avery", note="the new flag fixed it")
    out = apply_mod.apply(ws, tools=FakeGw(), appr=object(), environ={unattended.ENV: "1"},
                          out=lambda s: None)
    assert out["left"] == [] and out["done"] == [f"{iid}: close-resolved"]
    c = _case(ws, cid)
    assert (c["status"], c["stage"], c["waiting"]) == ("closed", "closed", None)
    assert (c["closed"]["as"], c["closed"]["who"], c["closed"]["source"],
            c["closed"]["reason"]) == ("resolved", "Avery", "inbox", "the new flag fixed it")
    [ev] = _choice_events(ws, cid)
    assert (ev["who"], ev["source"], ev["detail"]["item_id"]) == ("Avery", "inbox", iid)
    assert [e["kind"] for e in _events(ws, cid)][-1] == "closed"
    assert inbox.handled(ws)[iid]["result"] == "close-resolved"
    # "resolved" takes no repeats: symptoms that come back open a new case
    assert "resolved" in store.CLOSED_AS and "resolved" not in store.REPEAT_INTO
    # acting twice is refused, nothing changes
    again = apply_mod.apply(ws, tools=FakeGw(), appr=object(), out=lambda s: None)
    assert again == {"done": [], "left": []}


def test_an_answer_for_another_case_is_refused(ws):
    _world(ws)
    _run(ws)
    with pytest.raises(stages.StageError, match="not the one"):
        staleness.choose(ws, "pine-decode-open", "keep-going", who="Avery", source="inbox",
                         item="2026-11-22-staleness-00000000")


def test_re_baseline_freezes_the_evidence_again_and_changes_no_snapshot(ws):
    _world(ws)
    _run(ws)
    cid = "pine-decode-open"
    c = _case(ws, cid)
    c["supplied_facts"] = [{"key": "commit:router", "value": "abc123", "who": "Avery",
                            "source": "chat", "at": AT}]
    store.LocalWorkQueue(ws).save(c)
    snaps = _tree(ws / "snapshots")
    res = staleness.choose(ws, cid, "re-baseline", who="Avery", source="chat", environ={},
                           tools=FakeGw())
    c = res["case"]
    want = hashlib.sha256((ws / "snapshots" / D2 / "snapshot.json").read_bytes()).hexdigest()
    assert c["baseline"]["snapshot_id"] == D2 and c["baseline"]["snapshot_json_sha256"] == want
    [old] = c["baseline_history"]
    assert (old["snapshot_id"], old["replaced_by"], old["replaced_with"]) == (D1, "Avery", D2)
    assert (c["stage"], c["waiting"]) == ("open", None)
    kinds = [e["kind"] for e in _events(ws, cid)]
    assert kinds == ["paused-stale", "stale-choice", "re-baselined"]
    assert all(k in report.EVENT_KINDS for k in kinds)
    assert _tree(ws / "snapshots") == snaps
    # the owner's commit was for the old baseline; it is not used for the new one
    assert versions._supplied_for_case(c, "router") is None
    # the next run does not pause it again for the day it is now frozen on
    _run(ws)
    assert _case(ws, cid)["waiting"] is None


def test_re_baseline_is_refused_at_verdict_and_while_a_launch_is_in_flight(ws):
    _world(ws)
    _run(ws)
    cid = "pine-decode-open"
    q = store.LocalWorkQueue(ws)
    c = q.get(cid)
    c["launches"] = [{"inv_id": "inv-1", "state": "running"}]
    q.save(c)
    with pytest.raises(stages.StageError, match="in flight"):
        staleness.choose(ws, cid, "re-baseline", who="Avery", source="chat", environ={},
                         tools=FakeGw())
    c = q.get(cid)
    c["launches"], c["stage"] = [], "verdict"
    q.save(c)
    with pytest.raises(stages.StageError, match="final"):
        staleness.choose(ws, cid, "re-baseline", who="Avery", source="chat", environ={},
                         tools=FakeGw())
    c = q.get(cid)
    assert c["waiting"] == store.PAUSED_STALE and c["baseline"]["snapshot_id"] == D1
    assert _choice_events(ws, cid) == []


# --------------------------------------------------------------------------- #
# From verdict on the answer is final: no re-baseline, a new finding instead
# (owner, 2026-12-02: "It makes no sense that I have inbox items for studies
# that have a final answer")
# --------------------------------------------------------------------------- #

FINAL_ANSWER = "cases/pine-decode-open/studies/s/final/answer.json"


def _at_verdict(ws, cid="pine-decode-open"):
    """The world, with `cid` at verdict (its answer final) before the run."""
    _world(ws)
    q = store.LocalWorkQueue(ws)
    c = q.get(cid)
    c["stage"] = "verdict"
    c["questions"] = [{"text": "Why does the decode queue grow?", "who": "Avery",
                       "source": "chat", "at": AT}]
    c["answer"] = {"file": FINAL_ANSWER}
    q.save(c)
    _run(ws)
    return cid


def test_the_choices_follow_the_stage():
    assert staleness.STAY + staleness.BACK_TO_PLAN == ("open", "plan", "plan-review", "run",
                                                       "draft-answer")
    for st in staleness.STAY + staleness.BACK_TO_PLAN:
        assert staleness.allowed(st) == ("close-resolved", "re-baseline", "keep-going")
    for st in ("verdict", "action", "follow-up"):
        assert staleness.allowed(st) == ("keep-going", "close-resolved", "new-finding")
    assert set(staleness.CHOICES) == set(stale.EARLY_CHOICES) | set(stale.FINAL_CHOICES)
    from ascender.cases import run_cli
    assert run_cli.STALE_CHOICES == staleness.CHOICES


def test_a_finding_paused_at_verdict_is_offered_no_re_baseline(ws):
    from ascender import guide, plain
    cid = _at_verdict(ws)
    c = _case(ws, cid)
    assert (c["stage"], c["waiting"]) == ("verdict", store.PAUSED_STALE)
    [item] = [i for i in inbox.items(ws) if i["kind"] == "staleness"]
    assert item["choices"] == ["keep-going", "close-resolved", "new-finding"]
    body = Path(item["path"]).read_text()
    assert "re-baseline" not in body and "answer is final" in body
    assert f"--choice keep-going|close-resolved|new-finding" in body
    # the plain words, the map and the paused-step message say the same
    words = plain.item_plain(item)["choices"]
    assert [w["choice"] for w in words] == item["choices"] and all(w["plain"] for w in words)
    f = {x["case_id"]: x for x in guide.build_map(ws)["findings"]}[cid]
    assert guide.STALE_CHOICES_FINAL in f["state_text"]
    assert "start again from the newest data" not in f["state_text"]
    with pytest.raises(stages.StageError, match="keep-going|close-resolved|new-finding"):
        stages.not_paused(c)
    # an early-stage finding still gets the early choices
    assert staleness.allowed(_case(ws, "pine-decode-open")["stale"]["stage"]) == \
        staleness.allowed("verdict")


def test_re_baseline_at_verdict_names_only_the_choices_it_allows(ws):
    cid = _at_verdict(ws)
    with pytest.raises(stages.StageError) as e:
        staleness.choose(ws, cid, "re-baseline", who="Avery", source="chat", environ={},
                         tools=FakeGw())
    msg = str(e.value)
    assert "answer is final" in msg
    assert msg.endswith("The choices at verdict are keep-going, close-resolved, new-finding")
    assert _case(ws, cid)["waiting"] == store.PAUSED_STALE and _choice_events(ws, cid) == []


def test_new_finding_is_refused_before_the_answer_is_final(ws):
    _world(ws)
    _run(ws)
    with pytest.raises(stages.StageError, match="re-baseline instead.*close-resolved, "
                       "re-baseline, keep-going"):
        staleness.choose(ws, "pine-decode-open", "new-finding", who="Avery", source="chat",
                         environ={}, tools=FakeGw())
    assert [c["case_id"] for c in store.LocalWorkQueue(ws).all()
            if c.get("opened_from") == staleness.OPENED_FROM] == []


def _fact(ws, slug, case_id, approve=True):
    d = knowledge.draft(ws, folder="cluster", slug=slug, title=f"Fact {slug}",
                        type_="gotcha", body=f"Pods restart when {slug} is full.\n",
                        source="made up", author="agent", by="agent", case_id=case_id)
    if approve:
        knowledge.decide(ws, d["path"], "approve", digest=d["sha256"], who="Avery",
                         source="chat")
    return d["path"]


def test_new_finding_ends_it_and_opens_a_linked_one_on_the_newest_day(ws):
    cid = _at_verdict(ws)
    mine = _fact(ws, "decode-fact", cid)
    _fact(ws, "other-fact", "pine-epp-open")                 # another finding's
    _fact(ws, "draft-fact", cid, approve=False)              # not approved
    f5.write_snapshot(ws, D3, config=_flag(f5.base_config(), 128),
                      versions_doc=f5.versions())
    iid = _case(ws, cid)["stale"]["item_id"]
    fps = store.fingerprints(_case(ws, cid))
    res = staleness.choose(ws, cid, "new-finding", who="Avery", source="chat",
                           note="the router moved", environ={}, tools=FakeGw())
    nid = res["new_case"]
    old, new = _case(ws, cid), _case(ws, nid)
    # the old one ends, its reason naming the new one
    assert (old["status"], old["closed"]["as"], old["closed"]["into"]) == \
        ("closed", "replaced", nid)
    assert nid in old["closed"]["reason"] and "the router moved" in old["closed"]["reason"]
    assert store.ended_words(old) == f"replaced by {nid}"
    assert old["stale_history"][-1]["choice"]["new_case"] == nid
    # the new one opens on the newest day, with the old question and flags
    want = hashlib.sha256((ws / "snapshots" / D3 / "snapshot.json").read_bytes()).hexdigest()
    assert (new["status"], new["stage"], new["waiting"], new["opened_from"]) == \
        ("open", "open", None, staleness.OPENED_FROM)
    assert new["baseline"] == {"snapshot_id": D3, "snapshot_json_sha256": want, "note": None}
    assert nid.startswith("pine-20261123-") and new["cause_label"] == old["cause_label"]
    assert new["questions"][0]["text"] == "Why does the decode queue grow?"
    asks = new["questions"][1]["text"]
    assert cid in asks and FINAL_ANSWER in asks and D3 in asks and D2 in asks
    assert store.fingerprints(new) == fps
    # it points at the old final answer and approved facts, linked both ways
    [back] = new["links"]["related"]
    assert (back["case_id"], back["answer"], back["facts"], back["pause_days"]) == \
        (cid, FINAL_ANSWER, [mine], [D2])
    assert [r["case_id"] for r in old["links"]["related"]] == [nid]
    grouping = (ws / "cases" / nid / "grouping.md").read_text()
    assert FINAL_ANSWER in grouping and mine in grouping
    # events, and the item is handled
    [ch] = _choice_events(ws, cid)
    assert (ch["detail"]["choice"], ch["detail"]["new_case"]) == ("new-finding", nid)
    assert [e["kind"] for e in _events(ws, cid)][-1] == "closed"
    [op] = _events(ws, nid)
    assert (op["kind"], op["who"], op["detail"]["from_case"]) == ("opened", "Avery", cid)
    assert all(e["kind"] in report.EVENT_KINDS for e in _events(ws, cid) + _events(ws, nid))
    assert iid in inbox.handled(ws)
    # later sightings go to the new one; the old one is not reopened
    q = store.LocalWorkQueue(ws)
    assert [c["case_id"] for fp in fps for c in q.with_fingerprint(fp)] == [nid] * len(fps)
    with pytest.raises(edit.EditError, match=f"replaced by {nid}"):
        edit.reopen(ws, cid, reason="look again", who="Avery", source="chat", environ={})
    # the same pause's new finding is used again, not made twice
    assert staleness._opened_for(q, cid, [D2]) == nid


def test_new_finding_from_the_inbox(ws):
    cid = _at_verdict(ws)
    iid = _case(ws, cid)["stale"]["item_id"]
    _answer(ws, iid, choice="new-finding", who="Avery")
    out = apply_mod.apply(ws, tools=FakeGw(), appr=object(), out=lambda s: None)
    [done] = out["done"]
    nid = _case(ws, cid)["closed"]["into"]
    assert out["left"] == [] and done == f"{iid}: new-finding (new finding {nid})"
    assert _case(ws, nid)["baseline"]["snapshot_id"] == D2   # the newest day there is


def test_new_finding_is_refused_while_a_launch_is_in_flight(ws):
    cid = _at_verdict(ws)
    q = store.LocalWorkQueue(ws)
    c = q.get(cid)
    c["launches"] = [{"inv_id": "inv-1", "state": "running"}]
    q.save(c)
    before = _tree(ws / "cases")
    with pytest.raises(stages.StageError, match="in flight"):
        staleness.choose(ws, cid, "new-finding", who="Avery", source="chat", environ={},
                         tools=FakeGw())
    assert _tree(ws / "cases") == before


def test_re_baseline_at_run_drafts_the_plan_again(ws):
    _world(ws)
    _run(ws)
    cid = "pine-decode-open"
    q = store.LocalWorkQueue(ws)
    c = q.get(cid)
    c["stage"] = "run"
    c["studies"] = [{"path": f"cases/{cid}/study-x"}]
    c["plan"] = {"sha256": "aaa", "item_id": "2026-11-21-plan-x", "history": [],
                 "approved": {"who": "Avery", "source": "inbox"}, "study": "s", "file": "f"}
    q.save(c)
    tools = FakeGw("running")
    res = staleness.choose(ws, cid, "re-baseline", who="Avery", source="chat", environ={},
                           tools=tools)
    c = res["case"]
    assert (c["stage"], c["draft"]) == ("plan", None)
    [h] = c["plan"]["history"]
    assert h["sha256"] == "aaa" and h["approved"]["who"] == "Avery" and D2 in h["dropped"]
    assert tools.set == [("study-x", "planning", "Avery")]
    assert "spent" in inbox.handled(ws)["2026-11-21-plan-x"]["result"]
    assert [e["kind"] for e in _events(ws, cid)][-3:] == ["stale-choice", "re-baselined",
                                                         "stage"]


def test_re_baseline_with_groundwork_sends_the_study_back_to_planning(world):
    """With groundwork's real study scripts: an approved plan's study goes
    back to planning, and the same plan bytes are refused as the old plan."""
    w = world
    stages.open_case(w.ws, w.case_id, by="t", tools=w.tools())
    plan = w.write_plan()
    res = stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())
    w.answer(res["item_id"], item=res["item_id"], choice="go",
             code=w.item(res["item_id"])["short_code"], who="Avery")
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)["left"] == []
    assert _case(w.ws, w.case_id)["stage"] == "run"
    snap = w.ws / "snapshots" / D2 / "snapshot.json"
    snap.parent.mkdir(parents=True)
    snap.write_text('{"made": "up"}\n')
    entry = {"case_id": w.case_id, "pool_id": "p1", "cluster_id": "c1", "stage": "run",
             "changes": [{"fingerprint": "sig-x", "title": "made up", "why": "test"}],
             "item_id": inbox.item_id(D2, stale.KIND, [w.case_id])}
    stale.pause(w.ws, entry, day=D2, at=AT)
    staleness.choose(w.ws, w.case_id, "re-baseline", who="Avery", source="chat",
                     tools=w.tools(), environ=w.environ())
    c = _case(w.ws, w.case_id)
    assert c["stage"] == "plan" and c["baseline"]["snapshot_id"] == D2
    assert w.tools().study_state(w.study())["state"] == "planning"
    with pytest.raises(stages.StageError, match="old evidence"):
        stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())
    plan.write_text(plan.read_text() + f"\nRe-planned on the {D2} snapshot.\n")
    again = stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())
    assert again["state"] == "drafted" and again["item_id"] != res["item_id"]


# --------------------------------------------------------------------------- #
# A closed finding reopened: its old round is set aside, and it runs again
# --------------------------------------------------------------------------- #

ANSWER = {"answer": "The picker spreads load as designed; the spread comes from traffic.",
          "deliverable": "reading", "repro": "read picker.go at the pool's commit",
          "claims": []}


def _go(w, iid):
    w.answer(iid, item=iid, choice="go", code=w.item(iid)["short_code"], who="Avery")
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)["left"] == []


def _one_round(w, *, said: str = ""):
    """Open to a nothing-to-do verdict, with the owner's go on the plan and
    the draft. The finding is closed at the end."""
    assert stages.open_case(w.ws, w.case_id, by="t", tools=w.tools())["state"] == "opened"
    w.write_plan(extra=f"# {said}" if said else "")
    _go(w, stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())["item_id"])
    (w.study() / "draft").mkdir(exist_ok=True)
    (w.study() / "draft" / "answer.json").write_text(
        json.dumps(dict(ANSWER, answer=ANSWER["answer"] + said), indent=1))
    _go(w, stages.draft_ready(w.ws, w.case_id, by="t", tools=w.tools())["item_id"])
    res = stages.verdict(w.ws, w.case_id, level="nothing-to-do", reason="traffic " + said,
                         by="t", conditions={"version:epp": w.commit}, workaround=False,
                         tools=w.tools())
    assert _case(w.ws, w.case_id)["status"] == "closed"
    return res


def _reopen(w, how):
    if how == "owner":                  # `ascender case reopen`
        edit.reopen(w.ws, w.case_id, reason="it is back", who="Avery", source="chat")
    else:                               # the change check (in the tick), then move-on's step
        r = {"case_id": w.case_id, "changes": [{"fingerprint": "sig-x", "title": "made up"}]}
        assert recheck.reopen(w.ws, r, day=D2, at=AT) is True
        assert store.held_round(_case(w.ws, w.case_id))  # move-on names finish-reopen
        assert stages.finish_reopen(w.ws, w.case_id, by="t")["state"] == "set-aside"


@pytest.mark.parametrize("how", ["owner", "change"])
def test_a_reopened_finding_plans_again_and_runs_to_a_new_verdict(world, how):
    w = world
    first = _one_round(w)
    old_study, cid = w.study(), w.case_id
    old_verdict = (w.ws / "cases" / cid / "verdict.json").read_bytes()
    fact = first["decision_fact"]
    knowledge.decide(w.ws, fact["path"], "approve", digest=fact["sha256"], who="Avery",
                     source="chat")
    _reopen(w, how)
    c = _case(w.ws, cid)
    assert (c["status"], c["stage"]) == ("open", "open")
    # The old round is kept, never deleted: what was approved before the reopen.
    assert c["plan"] == {"history": [dict(c["plan"]["history"][0])]}
    assert c["plan"]["history"][0]["approved"]["who"] == "Avery"
    assert "reopened" in c["plan"]["history"][0]["dropped"]
    assert (c["draft"], c["answer"], c["verdict"], c["approvals"]) == (None, None, None, [])
    [r1] = c["rounds"]
    assert r1["round"] == 1 and r1["plan"]["approved"]["who"] == "Avery"
    assert r1["answer"]["sha256"] and r1["draft"]["sha256"]
    assert r1["verdict"]["level"] == "nothing-to-do" and len(r1["approvals"]) == 2
    assert r1["studies"][0]["path"] == str(old_study.relative_to(w.ws))
    assert (w.ws / r1["verdict"]["file"]).read_bytes() == old_verdict
    assert not (w.ws / "cases" / cid / "verdict.json").exists()
    assert (old_study / "final" / "answer.json").is_file()       # the old study stays
    assert "set-aside" in [e["kind"] for e in _events(w.ws, cid)]
    # Like a new finding: a new study (a follow-up of the old one) and a new plan.
    assert stages.open_case(w.ws, cid, by="t", tools=w.tools())["state"] == "opened"
    c = _case(w.ws, cid)
    assert w.study() != old_study and w.study().name == f"{cid}-round-2"
    assert json.loads((w.study() / "study.json").read_text())["parent"]["path"] == \
        str(old_study)
    assert [co["removed"] for co in c["checkouts"]][-1] is None   # the checkout made again
    w.write_plan()
    with pytest.raises(stages.StageError, match="set aside when the finding was reopened"):
        stages.record_plan(w.ws, cid, by="t", tools=w.tools())   # the old plan's bytes
    w.write_plan(extra="# planned again after the reopen")
    _go(w, stages.record_plan(w.ws, cid, by="t", tools=w.tools())["item_id"])
    assert _case(w.ws, cid)["stage"] == "run"
    (w.study() / "draft").mkdir()
    (w.study() / "draft" / "answer.json").write_text(json.dumps(ANSWER, indent=1))
    with pytest.raises(stages.StageError, match="set aside when the finding was reopened"):
        stages.draft_ready(w.ws, cid, by="t", tools=w.tools())   # the old draft's bytes
    (w.study() / "draft" / "answer.json").write_text(
        json.dumps(dict(ANSWER, answer="Still the traffic, after the change."), indent=1))
    _go(w, stages.draft_ready(w.ws, cid, by="t", tools=w.tools())["item_id"])
    assert _case(w.ws, cid)["stage"] == "verdict"
    res = stages.verdict(w.ws, cid, level="nothing-to-do", reason="still the traffic",
                         by="t", conditions={"version:epp": w.commit}, workaround=False,
                         tools=w.tools())
    c = _case(w.ws, cid)
    assert c["status"] == "closed" and c["verdict"]["reason"] == "still the traffic"
    assert res["decision_fact"]["path"].endswith(f"decision-{cid}-round-2.md")
    assert (w.ws / fact["path"]).is_file()                        # the first fact stays


def test_a_finding_reopened_before_the_fix_is_finished_once(world):
    """Stuck as on 2026-12-02: reopened by the old code (only status and
    stage changed), opened again on the old, ended study, at plan with the
    old plan approved. finish_reopen sets the old round aside; then it goes
    on like any reopened finding."""
    w = world
    _one_round(w)
    cid = w.case_id
    q = store.LocalWorkQueue(w.ws)
    c = q.get(cid)
    was = c["closed"]
    c["status"], c["stage"], c["closed"] = "open", "open", None
    q.save(c)
    q.add_events(cid, [ledger.make("reopened", who="ascender changes", source="change",
                                   cluster_id="c1", pool_id="p1", case_id=cid,
                                   detail={"reason": "a change", "was_closed": was})])
    c = q.get(cid)
    c["stage"] = "plan"
    q.save(c)
    with pytest.raises(stages.StageError, match="still holds its old round.*case open"):
        stages.record_plan(w.ws, cid, by="t", tools=w.tools())
    res = stages.finish_reopen(w.ws, cid, by="t")
    assert res["state"] == "set-aside"
    c = _case(w.ws, cid)
    assert c["stage"] == "open" and c["plan"]["history"][0]["approved"]["who"] == "Avery"
    assert c["rounds"][0]["verdict"]["level"] == "nothing-to-do"
    with pytest.raises(stages.StageError, match="nothing to set aside"):
        stages.finish_reopen(w.ws, cid, by="t")                   # once only
    assert stages.open_case(w.ws, cid, by="t", tools=w.tools())["state"] == "opened"
    w.write_plan(extra="# planned again after the reopen")
    out = stages.record_plan(w.ws, cid, by="t", tools=w.tools())
    assert out["state"] == "drafted"


def _find(ws, cid):
    from ascender import guide
    doc = guide.build_map(ws, case_id=cid)
    return next(f for f in list(doc["findings"]) + list(doc["done"]) if f["case_id"] == cid)


def test_open_after_a_change_reopen_sets_the_old_round_aside_itself(world):
    """Owner, 2026-12-02: a session ran `ascender case open` on a finding a
    change had reopened, before move-on's finish-reopen. It went to Plan
    with the old plan still approved and stuck. Open now sets the old round
    aside first, so the new round gets its own study and plan."""
    w = world
    _one_round(w)
    old_study, cid = w.study(), w.case_id
    r = {"case_id": cid, "changes": [{"fingerprint": "sig-x", "title": "made up"}]}
    assert recheck.reopen(w.ws, r, day=D2, at=AT) is True
    assert stages.open_case(w.ws, cid, by="t", tools=w.tools())["state"] == "opened"
    c = _case(w.ws, cid)
    assert c["stage"] == "plan" and not store.held_round(c)
    assert c["rounds"][0]["verdict"]["level"] == "nothing-to-do"
    assert w.study() != old_study and w.study().name == f"{cid}-round-2"
    # The page shows the old answer as the last one, and the new round's path.
    f = _find(w.ws, cid)
    assert f["answer"]["kind"] == "earlier" and f["answer"]["round"] == 1
    assert f["answer"]["text"] == ANSWER["answer"] and f["answer"]["problem"] is None
    assert f["rounds_aside"] == 1
    steps = {s["step"]: s["state"] for s in f["steps"]}
    assert (steps["plan"], steps["answer"], steps["verdict"]) == ("now", "todo", "todo")
    w.write_plan(extra="# planned again after the reopen")
    assert stages.record_plan(w.ws, cid, by="t", tools=w.tools())["state"] == "drafted"


def test_the_map_shows_the_studys_answer(world):
    """Owner, 2026-12-02: the finding page did not show the study's answer.
    The map carries it: the draft until approved, then the final answer."""
    from ascender import guide
    from ascender.ui import api
    w = world
    cid = w.case_id
    assert _find(w.ws, cid)["answer"] is None
    stages.open_case(w.ws, cid, by="t", tools=w.tools())
    w.write_plan()
    _go(w, stages.record_plan(w.ws, cid, by="t", tools=w.tools())["item_id"])
    (w.study() / "draft").mkdir()
    (w.study() / "draft" / "answer.json").write_text(json.dumps(ANSWER, indent=1))
    iid = stages.draft_ready(w.ws, cid, by="t", tools=w.tools())["item_id"]
    a = _find(w.ws, cid)["answer"]
    assert (a["kind"], a["text"]) == ("draft", ANSWER["answer"])
    assert guide.answer_head(a) == ("Draft answer", "Not approved yet.")
    _go(w, iid)
    a = _find(w.ws, cid)["answer"]
    assert (a["kind"], a["text"], a["problem"]) == ("final", ANSWER["answer"], None)
    final = w.ws / _case(w.ws, cid)["answer"]["file"]
    final.write_text(json.dumps(dict(ANSWER, answer="changed by hand"), indent=1))
    a = _find(w.ws, cid)["answer"]
    assert a["text"] == "changed by hand" and "changed after" in a["problem"]
    assert guide.answer_head(a)[0] == "Answer"
    # The page's finding carries the answer, its problem, and the answer file
    # as a receipt the pane opens.
    v = api.finding_view(w.ws, cid)
    assert v["finding"]["answer"]["text"] == "changed by hand"
    assert "changed after" in v["finding"]["answer"]["problem"]
    rel = str(a["file"])[len(f"cases/{cid}/"):]
    assert {"label": "Answer", "path": rel, "kind": "answer"} in v["receipts"]
    lines = "\n".join(guide.render(guide.build_map(w.ws, case_id=cid)))
    assert "  Answer:" in lines and "changed by hand" in lines


def test_finish_reopen_refuses_a_finding_that_was_never_reopened(world):
    w = world
    with pytest.raises(stages.StageError, match="nothing to set aside"):
        stages.finish_reopen(w.ws, w.case_id, by="t")


# --------------------------------------------------------------------------- #
# The touches rule with conditions (Q31)
# --------------------------------------------------------------------------- #


def _cfg_change(**more):
    ch = {"fingerprint": "sig-1", "pools": ["pine"], "component": "decode",
          "key": {"change": "config", "component": "decode"}, "level": "changed",
          "fields": ["spec.leaderWorkerTemplate.workerTemplate.spec.containers[vllm].args"],
          "changed": ["  --max-num-seqs 64 \\", "  --max-num-seqs 128 \\"],
          "lines_left_out": 0}
    ch.update(more)
    return ch


def _cond_case(conditions, signals=(DECODE,)):
    return {"pool_id": "pine", "conditions": conditions,
            "signals": [{"key": dict(s)} for s in signals]}


@pytest.mark.parametrize("conditions,want", [
    ({}, True),                                          # by component: decode
    ({"flag:--max-num-seqs": "64"}, True),
    ({"flag:max-num-seqs": "64"}, True),
    ({"flag:max_num_seqs": "64"}, True),                 # vLLM's field name
    ({"flag:--max-num": "64"}, False),                   # a whole flag name only
    ({"flag:--max_num": "64"}, False),
    ({"flag:--block-size": "64"}, False),
    ({"env:VLLM_X": "1"}, False),
    ({"setting:max-num-seqs": "64"}, True),
    ({"version:vllm": "x"}, True),                       # no setting named: by component
    ({"workload:qps": "low"}, True),                     # likewise
    ({"max_num_seqs": "64"}, True),                      # a key of no known kind
])
def test_a_config_change_touches_the_conditions_it_names(conditions, want):
    assert bool(recheck.touched(_cond_case(conditions), _cfg_change())) is want


def test_a_flag_written_with_underscores_is_the_same_flag():
    # vLLM reads `--max_num_seqs` as `--max-num-seqs`.
    ch = _cfg_change(changed=["  --max_num_seqs 64 \\", "  --max_num_seqs=128 \\"])
    got = recheck.touched_by(_cond_case({"flag:--max-num-seqs": "64"}), ch)
    assert got is not None and got[1] == recheck.BY_NAME
    assert recheck.touched(_cond_case({"flag:--max-num": "64"}), ch) is None


def test_an_unreadable_change_falls_back_to_the_components():
    case = _cond_case({"flag:--block-size": "64"})
    for more in ({"level": "appeared"}, {"lines_left_out": 3}, {"fields": []}):
        assert "can't be told" in recheck.touched(case, _cfg_change(**more))
    epp_case = _cond_case({"flag:--block-size": "64"}, signals=(EPP,))
    assert recheck.touched(epp_case, _cfg_change(level="appeared")) is None


def test_a_version_change_touches_only_the_versions_named():
    ch = {"fingerprint": "sig-v", "pools": ["pine"], "component": "epp",
          "key": {"change": "version", "component": "epp", "entry": "pine/epp"}}
    assert recheck.touched(_cond_case({"version:epp": "a"}), ch)
    assert recheck.touched(_cond_case({"version:vllm": "a"}), ch) is None
    assert recheck.touched(_cond_case({"component:epp": "a"}), ch)
    assert recheck.hits_for(_cond_case({"version:epp": "a"}), [dict(ch, pools=["oak"])]) == []

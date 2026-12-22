"""Why this asks you (issue #36): every card the standing rule sent to the
owner says which step it was, which of its checks passed, and which one
said no.

Each `check_*` keeps its whole checklist; a refusal stores it
(Grant.explain()); the inbox item, the page and the guide show it. A rule
that is off, or does not cover the step yet, is one short reason. The
made-up example at the end is the issue's: a finding on two pools, paused
by a change, with half its flags missing because their rule was turned off
for those pools, not because anything was fixed.

Made-up names only; nothing here reads a real workspace.
"""
from __future__ import annotations

import json

import pytest
import yaml

import phase3_fakes as fk
import phase5_fakes as f5
from ascender import guide, inbox, ledger, moving_on, standing_rule as sr, unattended
from ascender.cases import staleness, store
from ascender.changes import run, stale
from ascender.ui import api
from test_phase5_stale import AT, D1, D2, FakeGw

YES, NO, NK, NC = sr.YES, sr.NO, sr.NOT_KNOWN, sr.NOT_CHECKED


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return fk.write_workspace(tmp_path / "ws")


def _on(ws, only=None):
    sr.turn_on(ws, who="Avery", environ={}, only=list(only) if only else None,
               at="2026-11-20T09:00:00Z")


def _results(g):
    return [c.result for c in g.checks]


def _shown(g):
    return "\n".join(sr.why_lines(g.explain()))


# --------------------------------------------------------------------------- #
# The rule off, or not covering the step: one short reason, no checklist
# --------------------------------------------------------------------------- #


def test_rule_off_is_stored_as_its_own_reason_and_shows_nothing(ws):
    g = sr.check_plan(ws)
    assert (g.ok, g.gate, g.checks) == (False, sr.OFF_GATE, ())
    doc = g.explain()
    assert doc["why"] == g.why and doc["step"] == sr.PLAN and doc["list"] == sr.LIST[sr.PLAN]
    # With the rule off, every card is as it was before the rule existed.
    assert sr.why_lines(doc) == []
    _on(ws)
    sr.turn_off(ws, who="Avery", environ={}, at="2026-11-21T09:00:00Z")
    g = sr.check_plan(ws)
    assert g.gate == sr.OFF_GATE and g.on["kind"] == sr.OFF and g.on["by"] == "Avery"


def test_rule_on_before_the_step_was_on_its_list_is_one_line(ws):
    _on(ws, only=[sr.PLAN])
    g = sr.check_draft(ws)
    assert (g.ok, g.gate, g.checks) == (False, sr.NOT_YET, ())
    assert g.on["by"] == "Avery" and g.on["event"]
    lines = sr.why_lines(g.explain())
    assert len(lines) == 1 and lines[0].startswith("**Why this asks you.** The standing rule "
                                                   "was turned on")


def test_not_on_the_list_and_never_covered(ws):
    g = sr.covers(ws, "file-an-issue")
    assert (g.ok, g.gate) == (False, sr.NOT_LISTED)
    for key, what in sr.NEVER_WHAT.items():
        n = sr.never(key, what)
        assert (n.ok, n.gate) == (False, sr.NEVER)
        assert sr.why_lines(n.explain(), markdown=False) == [
            f"Why this asks you. The standing rule never covers {what}; it always asks you."]


def test_cant_tell_whether_the_rule_is_on(ws, monkeypatch):
    def boom(_ws):
        raise sr.RuleError("made-up read error")
    monkeypatch.setattr(sr, "_events", boom)
    g = sr.check_capture(ws)
    assert (g.ok, g.gate) == (False, sr.UNREADABLE)
    assert "made-up read error" in _shown(g)


def test_an_approval_keeps_its_checklist_and_shows_nothing(ws):
    _on(ws)
    g = sr.check_stale_keep_going(ws, recommended="keep-going",
                                  hits=[{"by": "component", "fingerprint": "c1"}],
                                  seen=[True, True], day=D2)
    assert g.ok and _results(g) == [YES, YES, YES]
    assert g.rule_event and g.rule_by == "Avery"
    assert sr.why_lines(g.explain()) == [] and sr.why_parts(g.explain()) is None
    assert g.record()["rule_event"] == g.rule_event       # the record is as before


def test_an_old_one_line_reason_shows_nothing_new():
    assert sr.why_lines("asks you: the standing rule is off") == []
    assert sr.why_lines(None) == [] and sr.why_lines({"why": "x"}) == []


# --------------------------------------------------------------------------- #
# Every refusing path keeps the whole checklist
# --------------------------------------------------------------------------- #

COMP = [{"by": "component", "fingerprint": "c1", "title": "a made-up change"}]


@pytest.mark.parametrize("kw, results, detail", [
    (dict(recommended="close-resolved", hits=COMP, seen=[True]), [NO, NC, NC],
     "it recommends close-resolved"),
    (dict(recommended="keep-going", hits=[], seen=[True]), [YES, NO, NC],
     "the pause names no change"),
    (dict(recommended="keep-going", seen=[True],
          hits=[{"by": "named", "fingerprint": "c2", "title": "flag change",
                 "why": "it changes a flag the finding names"}]),
     [YES, NO, NC], "flag change: it changes a flag the finding names"),
    (dict(recommended="keep-going", hits=COMP, seen=[]), [YES, YES, NO],
     "the finding has no flags to look for"),
    (dict(recommended="keep-going", hits=COMP, seen=[True, False, True, False]),
     [YES, YES, NO], "half are not showing"),
    (dict(recommended="keep-going", hits=COMP, seen=[True, None, True]), [YES, YES, NK],
     "for 1 of 3 is, it can't be told"),
])
def test_stale_keep_going_refusals(ws, kw, results, detail):
    _on(ws)
    g = sr.check_stale_keep_going(ws, day=D2, **kw)
    assert not g.ok and g.gate == sr.CHECK and _results(g) == results
    failed = next(c for c in g.checks if c.result in (NO, NK))
    assert failed.detail == detail and failed.means
    assert [c.label for c in g.checks] == list(sr.STALE_CONDITIONS)
    doc = g.explain()
    assert doc["rule"]["by"] == "Avery" and doc["rule"]["at"].startswith("2026-11-20")
    text = _shown(g)
    assert "(step `stale-keep-going`, turned on by Avery on 2026-11-20)" in text
    assert f"Check {results.index(failed.result) + 1} " in text


def test_stale_keep_going_names_a_turned_off_rule_and_still_refuses(ws):
    _on(ws)
    off = {"pool": "oak", "rule": "epp-thing", "since": "2026-11-19"}
    g = sr.check_stale_keep_going(ws, recommended="keep-going", hits=COMP,
                                  seen=[True, False], day=D2, turned_off=[None, off])
    assert not g.ok and _results(g) == [YES, YES, NO]     # it still fails, as before
    assert "turned off" in g.why
    assert g.checks[2].means == ("here, those signs are missing because their rule was turned "
                                 "off for pool oak on 2026-11-19, not because anything was "
                                 "fixed")
    # Some, not all, missing because of a turned-off rule: both are said.
    g = sr.check_stale_keep_going(ws, recommended="keep-going", hits=COMP,
                                  seen=[False, False], day=D2, turned_off=[None, off])
    assert g.why.endswith("the change may have fixed it")
    assert g.checks[2].means.startswith("1 of the 2 missing signs are missing because")


@pytest.mark.parametrize("cap, before, limit, est, results", [
    ("nous", 0, {"hours": 1}, "1 h", [NO, NC, NC, NC, NC]),
    ("blis", 1, {"hours": 1}, "1 h", [YES, NO, NC, NC, NC]),
    ("blis", 0, None, "1 h", [YES, YES, NO, NC, NC]),
    ("blis", 0, {"hours": 1}, "", [YES, YES, YES, NO, NC]),
    ("blis", 0, {"hours": 1}, "3 h", [YES, YES, YES, YES, NO]),
    ("blis", 0, {"dollars": 5}, "about 2 h", [YES, YES, YES, YES, NK]),
    ("blis", 0, {"hours": 1, "dollars": 5}, "0.5 h, $2", [YES] * 5),
])
def test_launch_checklist(ws, cap, before, limit, est, results):
    if limit:
        doc = yaml.safe_load((ws / "cluster.yaml").read_text())
        doc["guide"] = {"free_run_limit": limit}
        (ws / "cluster.yaml").write_text(yaml.safe_dump(doc))
    _on(ws)
    # The estimate Ascender computed for the run (ascender/sim/cost.py).
    est = dict(guide.parse_estimate(est), computed=True) if est else None
    g = sr.check_launch(ws, capability=cap, estimate_text=est, runs_before=before)
    assert _results(g) == results and [c.label for c in g.checks] == list(sr.LAUNCH_CONDITIONS)
    assert g.ok == all(r == YES for r in results)
    if not g.ok:
        assert g.gate == sr.CHECK and "Why this asks you." in _shown(g)


def _verdict(ws, cid):
    p = ws / "cases" / cid / "verdict.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text('{"level": "made-up"}')
    import hashlib
    return hashlib.sha256(p.read_bytes()).hexdigest()


@pytest.mark.parametrize("which, results", [
    ("no-case", [NO, NC, NC, NC]),
    ("other-file", [YES, NO, NC, NC]),
    ("no-verdict", [YES, YES, NO, NC]),
    ("old-verdict", [YES, YES, YES, NO]),
    ("ok", [YES, YES, YES, YES]),
])
def test_decision_fact_checklist(ws, which, results):
    _on(ws)
    cid = "oak-made-up-1"
    rel = f"knowledge/cluster/{sr.decision_slug(cid)}.md"
    meta = {"type": "decision", "source": "case verdict (000000000000)"}
    if which in ("old-verdict", "ok"):
        sha = _verdict(ws, cid)
        if which == "ok":
            meta["source"] = f"case {cid} verdict ({sha[:12]})"
    g = sr.check_decision_fact(ws, rel="knowledge/cluster/other.md" if which == "other-file"
                               else rel, meta=meta, case_id=None if which == "no-case" else cid)
    assert _results(g) == results and g.ok == (which == "ok")


def test_sweep_rule_checklist_asks_every_condition(ws):
    _on(ws)
    g = sr.check_sweep_rule(ws, name="r1", draft_sha256="a" * 64, pools=[], replays={},
                            stored_days=[])
    assert _results(g) == [NO, NO, NC] and not g.ok
    g = sr.check_sweep_rule(ws, name="r1", draft_sha256="a" * 64, pools=["oak"],
                            replays={"oak": {"sha256": "b" * 64}}, stored_days=[D1])
    assert _results(g) == [YES, YES, NO] and "pool oak: no replay of this draft" in \
        g.checks[2].detail
    good = {"sha256": "a" * 64, "complete": True, "gaps": [], "days": [D1]}
    g = sr.check_sweep_rule(ws, name="r1", draft_sha256="a" * 64, pools=["oak"],
                            replays={"oak": good}, stored_days=[D1])
    assert g.ok and _results(g) == [YES, YES, YES]


# --------------------------------------------------------------------------- #
# symptoms(): a flag whose rule is turned off gets its own reason
# --------------------------------------------------------------------------- #

DECODE = {"source": "rule_pack", "rule": "decode-queue", "component": "decode"}
EPP = {"source": "rule_pack", "rule": "epp-thing", "component": "decode"}
OFF_DAY = "2026-11-19"


def _turn_rule_off(ws, rule, pools, day=OFF_DAY):
    """rules/fitted.yaml with `rule` off for `pools`, and the event that did
    it (made up)."""
    fit = {"schema": "fitted/1", "pools": {p: {"rules": {
        rule: {"state": "off", "why": "made-up: turned off"},
        "decode-queue": {"state": "on", "levels": {"warn": 1}}}} for p in pools}}
    (ws / "rules").mkdir(exist_ok=True)
    (ws / "rules" / "fitted.yaml").write_text(yaml.safe_dump(fit))
    evs = [ledger.make("rule-fit-changed", who="Avery", source="chat", cluster_id="madeup",
                       pool_id=p, at=f"{day}T08:00:00Z", key=["off", p, rule],
                       detail={"pool": p, "rule": rule, "from": {"state": "on"},
                               "to": {"state": "off"}, "why": "made-up"}) for p in pools]
    ledger.append(ledger.workspace_events(ws), evs)


def _signals_file(ws, day, fps, pools):
    p = ws / "signals" / f"{day}.json"
    p.parent.mkdir(exist_ok=True)
    p.write_text(json.dumps({"signals": [{"fingerprint": f} for f in fps], "pools": {
        pid: {"inputs": {"rule_pack": {"file": f"{pid}-verdicts.json", "sha256": "0"}}}
        for pid in pools}}))


def _wide_case(ws, cid="oak-wide-open"):
    """A finding on oak and pine, two kinds of flag on each."""
    q = store.LocalWorkQueue(ws)
    c = store.new_case(case_id=cid, cluster_id="madeup", pool_id="oak",
                       namespace=fk.NS["oak"], title="made-up queue build-up on two pools",
                       cause_label="made-up-cause", baseline={"snapshot_id": D1},
                       goal={"goal_id": None}, opened_by="test", opened_from="signals",
                       at="2026-10-20T00:00:00Z")
    c["also_pools"] = ["pine"]
    for pid in ("oak", "pine"):
        for key in (DECODE, EPP):
            store.add_signal(c, {"fingerprint": f"sig-{pid}-{key['rule']}",
                                 "key": dict(key, pool=pid, cluster="madeup"),
                                 "pool_id": pid, "title": f"{key['rule']} on {pid}",
                                 "snapshot_id": D1, "level": "warn"})
    q.save(c)
    return c


def test_symptoms_say_a_turned_off_rule_and_keep_it_not_seen(ws):
    c = _wide_case(ws)
    _signals_file(ws, D2, ["sig-oak-decode-queue", "sig-pine-decode-queue"], ["oak", "pine"])
    before = stale.symptoms(ws, c, D2)
    assert [r["seen"] for r in before["signals"]] == [True, False, True, False]
    assert "does not hold this flag" in before["signals"][1]["why"]
    _turn_rule_off(ws, "epp-thing", ["oak"])
    after = stale.symptoms(ws, c, D2)
    rows = after["signals"]
    assert [r["seen"] for r in rows] == [True, False, True, False]    # same pass / fail
    assert after["summary"] == before["summary"]
    assert rows[1]["why"] == f"its rule epp-thing is turned off for pool oak since {OFF_DAY}"
    assert rows[1]["rule_off"] == {"pool": "oak", "rule": "epp-thing", "since": OFF_DAY}
    assert rows[3]["rule_off"] is None and "does not hold" in rows[3]["why"]   # pine: still on


def test_turned_off_with_no_event_says_no_day(ws):
    _turn_rule_off(ws, "epp-thing", ["oak"])
    (ws / "events.jsonl").unlink()
    assert stale.turned_off(ws) == {("oak", "epp-thing"): None}
    assert stale.off_text({"pool": "oak", "rule": "epp-thing", "since": None}) == \
        "its rule epp-thing is turned off for pool oak"


# --------------------------------------------------------------------------- #
# The issue's example, end to end: inbox item, page, guide
# --------------------------------------------------------------------------- #


def _example(ws):
    """A finding on oak and pine; a change on pine pauses it; Ascender
    recommends keep going; half its flags are missing because their rule
    was turned off for these pools."""
    cfg = f5.base_config()
    f5.write_snapshot(ws, D1, config=cfg, versions_doc=f5.versions())
    f5.write_snapshot(ws, D2, config=f5.changed(
        cfg, "pine-serving", "leaderworkersets", "pine-abc123-decode",
        lambda o: o["spec"]["leaderWorkerTemplate"]["workerTemplate"]["spec"]["containers"][0]
        .update(args=[f5.vllm_script(max_seqs=128)])), versions_doc=f5.versions())
    _wide_case(ws)
    _signals_file(ws, D2, ["sig-oak-decode-queue", "sig-pine-decode-queue"], ["oak", "pine"])
    _turn_rule_off(ws, "epp-thing", ["oak", "pine"])
    assert run.run(ws, at=AT, out=lambda _l: None) == 0
    c = store.LocalWorkQueue(ws).get("oak-wide-open")
    assert c["waiting"] == store.PAUSED_STALE
    _on(ws)
    res = staleness.recommend(ws, "oak-wide-open", "keep-going",
                              because="the change is in pine's decode batch size",
                              by="agent session", tools=FakeGw(), environ={})
    return res, store.LocalWorkQueue(ws).get("oak-wide-open")


WANT_MD = [
    "**Why this asks you.** Your standing rule lets Ascender go on with a paused finding by "
    "itself (step `stale-keep-going`, turned on by Avery on 2026-11-20) only when all of "
    "these hold:",
    "",
    "1. Ascender looked and recommends keep going: **yes**",
    "2. Every change touched it only by its part of the cluster, and none named a setting or "
    "version it depends on: **yes**",
    "3. Every one of its warning signs still shows on the newest day: **no**: half are not "
    "showing",
    "",
    "Check 3 failed, so it asks you. Here, those signs are missing because their rule was "
    f"turned off for pools oak, pine on {OFF_DAY}, not because anything was fixed.",
]


def test_the_example_on_the_inbox_item_the_page_and_the_guide(ws):
    res, case = _example(ws)
    assert res["state"] == "recommended"
    rec = case["stale"]["recommendation"]
    assert rec["why_asks"]["schema"] == sr.WHY_SCHEMA
    assert [c["result"] for c in rec["why_asks"]["checks"]] == [YES, YES, NO]
    # stored on the event too
    [ev] = [e for e in store.LocalWorkQueue(ws).events("oak-wide-open")
            if e["kind"] == "stale-recommended"]
    assert ev["detail"]["why_asks"] == rec["why_asks"]

    # The inbox item .md
    iid = case["stale"]["item_id"]
    text = (inbox.inbox_dir(ws) / f"{iid}.md").read_text()
    lines = text.splitlines()
    start = lines.index(WANT_MD[0])
    assert lines[start:start + len(WANT_MD)] == WANT_MD
    assert inbox.status(ws, {"item_id": iid}) == "open"
    assert f"- epp-thing on oak: not seen (its rule epp-thing is turned off for pool oak " \
           f"since {OFF_DAY})" in text

    # The guide (the map's one-finding view) and the moving-on list
    doc = guide.build_map(ws)
    f = {x["case_id"]: x for x in doc["findings"]}["oak-wide-open"]
    text = "\n".join(guide._finding_lines(f, cards=True))
    assert "Why this asks you. Your standing rule lets Ascender go on with a paused " \
           "finding by itself" in text
    assert "3. Every one of its warning signs still shows on the newest day: no: half are " \
           "not showing" in text
    assert f"turned off for pools oak, pine on {OFF_DAY}, not because anything was fixed" \
        in text
    mo = "\n".join(moving_on.lines(moving_on.next_steps(ws)))
    assert "1. Ascender looked and recommends keep going: yes" in mo

    # The page: the reading pane's JSON has the block in parts
    pf = api.finding_view(ws, "oak-wide-open")["finding"]
    w = next(w for s in pf["steps"] for w in s["waits"] if w["item_id"] == iid)
    parts = w["best_guess"]["why_parts"]
    assert sr.WHY_HEAD == "Why this asks you."
    assert {"label": "Every one of its warning signs still shows on the newest day",
            "result": "no", "detail": "half are not showing"} in \
        [{k: r[k] for k in ("label", "result", "detail")} for r in parts["rows"]]


def test_an_old_recommendation_shows_its_one_line_as_it_is(ws):
    _res, case = _example(ws)
    q = store.LocalWorkQueue(ws)
    c = q.get("oak-wide-open")
    c["stale"]["recommendation"].pop("why_asks")
    q.save(c)
    rec = guide.stale_recommendation(c)
    assert rec["why_lines"] == [] and "It asks you because some of its flags" in rec["said"]
    assert sr.why_parts(None) is None
    assert "why_parts" not in api._svg_records({"why_asks": None})


def test_close_resolved_says_the_rule_never_covers_it(ws):
    _example(ws)
    q = store.LocalWorkQueue(ws)
    c = q.get("oak-wide-open")
    c["stale"]["recommendation"] = None
    q.save(c)
    res = staleness.recommend(ws, "oak-wide-open", "close-resolved",
                              because="made-up: it looks fixed", by="agent session",
                              tools=FakeGw(), environ={})
    assert res["why_asks"]["gate"] == sr.NEVER
    text = (inbox.inbox_dir(ws) / f"{c['stale']['item_id']}.md").read_text()
    assert ("**Why this asks you.** The standing rule never covers ending a paused finding "
            "as resolved; it always asks you.") in text


def test_rung3_and_filing_cards_say_the_rule_never_covers_them():
    for kind, key in guide.NEVER_KIND.items():
        got = guide._why_asks({}, {"kind": kind, "item_id": "x"})
        assert got["why_lines"] == [f"Why this asks you. The standing rule never covers "
                                    f"{sr.NEVER_WHAT[key]}; it always asks you."]
    assert guide._why_asks({}, {"kind": "plan-approval", "item_id": "x"}) == \
        {"why_asks": None, "why_lines": []}


def test_a_go_card_shows_what_its_step_kept(ws):
    _on(ws, only=[sr.PLAN])
    g = sr.check_draft(ws)
    case = {"case_id": "c1"}
    from ascender.cases import stages
    stages.keep_why(case, "item-1", g)
    got = guide._why_asks(case, {"kind": "draft-approval", "item_id": "item-1"})
    assert got["why_lines"] and got["why_lines"][0].startswith("Why this asks you. The "
                                                               "standing rule was turned on")
    parts = sr.why_parts(got["why_asks"])
    assert parts and got["why_lines"][0] == f"{sr.WHY_HEAD} {parts['head']}"
    card = {"finding": {"title": "t"}, "needs_you": "n", **got}
    assert any("Why this asks you." in x for x in guide.card_lines(card))

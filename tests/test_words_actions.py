"""The words a person reads in grouping, actions, rung 3, follow-ups, the
change check, code review and the go checks (findings guide design, owner
2026-11-25, "Words" and "Inbox items").

"finding", not "case"; "flag", not "signal"; "in progress" and "done", not
"open" and "closed"; and each inbox item about a finding names it in its
first line. Files, JSON keys, item kinds, choice values and command names
keep their names, so nothing that reads them breaks: old_words
(tests/words_check.py) skips those.

All on made-up workspaces in a scratch folder. No test here starts the real
GitHub CLI (filing is never reached; test_phase6_actions' stand-in is on
PATH anyway), reaches a cluster or the network.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import phase3_fakes as fk
import phase5_fakes as f5
from ascender import inbox, unattended
from ascender.cases import action, followup, group, rung3, store
from ascender.changes import run
from ascender.cli import build_parser
from ascender.investigation.runtime import goes, store as rt_store
from phase4_fakes import world  # noqa: F401  (fixture)
from test_phase5_codereview import (_folder as cr_folder, _items as cr_items,
                                    _prepare as cr_prepare, _repos, _vllm_days, make_repo)
from test_phase6_actions import FakeGh, gh, shipped, to_verdict  # noqa: F401  (gh: fixture)
from test_phase7_rung3 import approved as rung3_approved
from words_check import old_words

AT = "2026-11-23T10:00:00Z"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    return fk.write_workspace(tmp_path / "ws", waste="on")


def _item_text(path) -> str:
    return Path(path).read_text(encoding="utf-8")


def _heading(path) -> str:
    """The item's first line after its header."""
    text = _item_text(path)
    return text.split("\n---\n", 1)[1].lstrip("\n").split("\n", 1)[0]


def _item(ws, kind):
    [it] = [i for i in inbox.items(ws) if i["kind"] == kind]
    return it


def _names_its_finding(ws, it, asked: str) -> None:
    """An item about a finding names it first, then says only what is asked."""
    cid = it["case_id"]
    title = store.LocalWorkQueue(ws).get(cid)["title"]
    assert _heading(it["path"]) == f'# Finding "{title}" ({cid}): {asked}'


# --------------------------------------------------------------------------- #
# Grouping
# --------------------------------------------------------------------------- #


def _grouping(groups):
    return {"schema": "grouping/1", "grouped_by": "test agent", "groups": groups}


def test_a_merge_offer_names_its_finding_and_says_finding(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn")],
                                          "pine": [("kv-utilization-cv", "warn")]})
    from ascender import tick
    tick.run(ws, snapshots=["2026-11-14"], group_mode="agent", at=AT, out=lambda s: None)
    by_pool = {p["signal"]["pool_id"]: fp for fp, p in group.read_pending(ws).items()}
    g = dict(title="Load spread", cause_label="load-spread", goal=None, goal_why="x", no_goal="monitoring-gap",
             reason="both measure spread across pods")
    group.apply(ws, _grouping([dict(g, pool="oak", signals=[by_pool["oak"]])]), at=AT)
    group.apply(ws, _grouping([dict(g, pool="pine", signals=[by_pool["pine"]])]), at=AT)
    it = _item(ws, "merge-offer")
    other = [c for c in store.LocalWorkQueue(ws).all() if c["case_id"] != it["case_id"]][0]
    _names_its_finding(ws, it, f"Same cause in another pool: merge it with "
                               f"{other['case_id']}?")
    assert old_words(_item_text(it["path"])) == []
    assert it["choices"] == ["merge", "keep-apart"]          # the values keep their names
    # The grouping record a person reads.
    for c in store.LocalWorkQueue(ws).all():
        md = (store.case_dir(ws, c["case_id"]) / "grouping.md").read_text()
        assert old_words(md) == [] and "### Flags" in md


def test_an_unsure_group_and_a_flag_in_two_findings_ask_in_the_new_words(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn"),
                                                 ("queue-size-cv", "warn")]})
    fk.write_day(ws, "2026-11-15", rules={"oak": [("kv-utilization-cv", "warn")]})
    from ascender import tick
    tick.run(ws, snapshots=["2026-11-14"], group_mode="auto", at=AT, out=lambda s: None)
    q = store.LocalWorkQueue(ws)
    a, b = sorted(q.all(), key=lambda c: c["case_id"])
    # The same flag in both (as a careless hand edit would).
    b["signals"].append(dict(a["signals"][0]))
    q.save(b)
    tick.run(ws, snapshots=["2026-11-15"], group_mode="agent", at=AT, out=lambda s: None)
    it = _item(ws, "which-case")
    assert it["case_id"] is None          # it belongs to no one finding: no finding named
    fp = a["signals"][0]["fingerprint"]
    assert _heading(it["path"]) == f"# Which finding should flag {fp} join?"
    text = _item_text(it["path"])
    assert old_words(text) == [] and "findings in progress" in text


def test_an_unsure_group_waits_and_asks_in_the_new_words(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn")]})
    from ascender import tick
    tick.run(ws, snapshots=["2026-11-14"], group_mode="agent", at=AT, out=lambda s: None)
    pend = list(group.read_pending(ws))
    group.apply(ws, _grouping([{"pool": "oak", "title": "Spread", "cause_label": "load-spread",
                                "goal": None, "goal_why": "x", "no_goal": "monitoring-gap", "signals": pend,
                                "reason": "r", "unsure": "Is this the same as the other?"}]),
                at=AT)
    it = _item(ws, "grouping-unsure")
    assert old_words(_item_text(it["path"])) == []
    assert it["choices"] == ["one-case", "separate", "watch-only", "say"]   # the values keep their names


def test_the_grouping_draft_and_its_errors_say_flag(ws):
    fk.write_day(ws, "2026-11-14", rules={"oak": [("kv-utilization-cv", "warn")]})
    from ascender import tick
    tick.run(ws, snapshots=["2026-11-14"], group_mode="agent", at=AT, out=lambda s: None)
    doc = group.draft(ws)
    path = group.write_draft(ws, doc)
    # `signals:` is the grouping file's key, which group.validate reads: it
    # keeps its name.
    assert old_words(path.read_text(), allow=("signals:",)) == []
    [fp] = group.read_pending(ws)
    errs = group.validate(ws, _grouping([{"pool": "elm", "signals": [fp, fp]}]))
    assert errs and old_words("\n".join(errs)) == []


# --------------------------------------------------------------------------- #
# Actions: the hand-off and the issue
# --------------------------------------------------------------------------- #


def test_a_hand_off_item_and_its_write_up_say_finding(world, gh):
    w = world
    to_verdict(w, "deployment-config", reason="raise the picker's queue weight from 1 to 2")
    res = action.draft(w.ws, w.case_id, by="test agent", tools=w.tools())
    it = w.item(res["item_id"])
    _names_its_finding(w.ws, it, "A change for the operators")
    assert old_words(_item_text(it["path"])) == []
    write_up = (w.ws / store.LocalWorkQueue(w.ws).get(w.case_id)["action"]["file"]).read_text()
    assert old_words(write_up) == [] and f"Finding `{w.case_id}`" in write_up


def test_the_has_it_shipped_item_names_its_finding(world, gh):
    w = world
    to_verdict(w, "deployment-config", reason="raise the picker's queue weight from 1 to 2")
    res = action.draft(w.ws, w.case_id, by="test agent", tools=w.tools())
    w.answer(res["item_id"], choice="approved", who="Avery")
    from ascender.cases import apply as apply_mod
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)["left"] == []
    iid = store.LocalWorkQueue(w.ws).get(w.case_id)["action"]["item_id"]
    it = w.item(iid)
    _names_its_finding(w.ws, it, "Has the change shipped?")
    assert old_words(_item_text(it["path"])) == []


def test_an_issue_draft_and_its_go_item_say_finding(world, gh):
    w = world
    to_verdict(w, "project-bug", reason="the picker skips pod 0 on a tie")
    res = action.draft(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["route"] == "issue"
    # What the maintainers read: the title and the body. The header above it
    # is read by code (`case: <id>` is a key) and keeps its name.
    s = action.show(w.ws, w.case_id)
    assert old_words(s["title"] + "\n" + s["body"]) == []
    issue = (w.ws / store.LocalWorkQueue(w.ws).get(w.case_id)["action"]["file"]).read_text()
    assert f"\ncase: {w.case_id}\n" in issue
    it = w.item(res["item_id"])
    assert _heading(it["path"]).startswith('# Finding "')
    assert old_words(_item_text(it["path"])) == []
    assert old_words("\n".join(action.show_lines(s))) == []


# --------------------------------------------------------------------------- #
# The follow-up
# --------------------------------------------------------------------------- #


def test_a_follow_up_item_names_its_finding_and_says_done(world, gh):
    w = world
    shipped(w, gh_env=gh.env(w))
    res = followup.check(w.ws, w.case_id, day="2026-12-02")
    assert res["state"] == "asked"
    it = w.item(res["item_id"])
    _names_its_finding(w.ws, it, "Did the shipped change help?")
    text = _item_text(it["path"])
    assert old_words(text) == [] and "mark the finding done" in text
    assert it["choices"] == ["held", "not-held", "check-again"]


# --------------------------------------------------------------------------- #
# Rung 3
# --------------------------------------------------------------------------- #


def test_the_rung3_items_name_their_finding(world):
    w = world
    _plan, res = rung3_approved(w)
    go = w.item(res["item_id"])
    assert _heading(go["path"]).startswith('# Finding "')
    r3 = store.LocalWorkQueue(w.ws).get(w.case_id)["rung3"]
    it = w.item(r3["results_item"])
    _names_its_finding(w.ws, it, "The rung 3 results, when your test run is done")
    text = _item_text(it["path"])
    assert old_words(text) == [] and "the finding goes on" in text
    # The refusals a person reads say finding too.
    for errs in (rung3.check_case_fields(None), rung3.check_case_fields({"kind": "code"})):
        assert old_words("\n".join(errs)) == [], errs


# --------------------------------------------------------------------------- #
# The change check
# --------------------------------------------------------------------------- #


def test_a_change_recheck_item_names_its_finding_and_says_done(ws):
    cfg = f5.base_config()
    f5.write_snapshot(ws, "2026-11-21", config=cfg, versions_doc=f5.versions())
    f5.write_snapshot(ws, "2026-11-22", config=f5.changed(
        cfg, "pine-serving", "leaderworkersets", "pine-abc123-decode",
        lambda o: o["spec"]["leaderWorkerTemplate"]["workerTemplate"]["spec"]
        ["containers"][0].update(args=[f5.vllm_script(max_seqs=128)])),
        versions_doc=f5.versions())
    # A done finding with no flags to watch, whose conditions name the changed
    # setting, is reopened at once (the change watch, 2026-12-02).
    f5.closed_case(ws, "pine-seqs-ntd", pool="pine", signals=[], last_seen="2026-11-21",
                   conditions={"flag:--max-num-seqs": "64"})
    out: list[str] = []
    assert run.run(ws, at=AT, out=out.append) == 0
    it = _item(ws, "change-recheck")
    _names_its_finding(ws, it, "Reopened: a change on 2026-11-22 named something it depends on")
    assert old_words(_item_text(it["path"])) == []
    assert old_words("\n".join(out)) == [], out
    assert any("inbox (in inbox): finding pine-seqs-ntd: Reopened" in line for line in out)
    doc = json.loads(run.path_for(ws, "2026-11-22").read_text())
    assert all(old_words(s["watch_why"]) == [] for s in doc["signals"])


# --------------------------------------------------------------------------- #
# Code review
# --------------------------------------------------------------------------- #


def test_the_code_review_items_and_lines_say_finding(ws, tmp_path):
    make_repo(tmp_path / "vllm-clone")
    _repos(ws, tmp_path / "vllm-clone")
    _vllm_days(ws)
    _code, out = cr_prepare(ws, pool="pine")
    assert old_words("\n".join(out)) == [], out
    d = cr_folder(ws)
    (d / "review.md").write_text("## pine-decode-open\n\nNothing found.\n")
    from ascender import codereview
    codereview.post_review(ws, d.name, by="test agent", at=AT)
    [it] = cr_items(ws)
    assert old_words(_item_text(it["path"])) == []
    assert it["choices"] == ["noted", "open-case", "ignore"]   # the values keep their names


def test_a_code_review_question_says_finding(ws):
    _vllm_days(ws)                           # no repo named: the owner is asked
    _code, out = cr_prepare(ws, pool="pine")
    [it] = cr_items(ws)
    assert old_words(_item_text(it["path"])) == []
    assert old_words("\n".join(out)) == [], out


# --------------------------------------------------------------------------- #
# Help, and the go checks' refusals
# --------------------------------------------------------------------------- #


def _sub(parser, name):
    for a in parser._actions:
        if getattr(a, "choices", None) and name in (a.choices or {}):
            helps = {c.dest: c.help for c in a._choices_actions}
            return a.choices[name], helps.get(name) or ""
    raise AssertionError(name)


@pytest.mark.parametrize("path", [["changes"], ["changes", "code-review"], ["group"],
                                  ["group", "draft"], ["pool"]])
def test_the_help_of_changes_and_group_says_finding_and_flag(path):
    p = build_parser()
    texts = []
    for name in path:
        p, line = _sub(p, name)
        texts.append(line)
    texts.append(p.format_help())
    assert old_words("\n".join(texts)) == [], texts


def test_the_go_refusals_say_finding(tmp_path):
    facts = {"ok": True, "kind": goes.KINDS[0], "source": goes.SOURCES[0]}
    with pytest.raises(goes.GoError) as e:
        goes.use(tmp_path, facts, case_id="", action="x", runs_root=None)
    assert "one finding" in str(e.value) and old_words(str(e.value)) == []
    row = {"kind": "plan", "go_id": "g1", "used_at": "2026-11-25T10:00:00Z",
           "case_id": "pine-x", "action": "the plan of pine-x"}
    for msg in (str(goes._refused_used(row)), str(rt_store.GoUsed(row))):
        assert "for finding pine-x" in msg and old_words(msg) == [], msg
    with pytest.raises(goes.GoError) as e:
        goes.used_elsewhere(["k"], runs_root=None)
    assert old_words(str(e.value)) == []

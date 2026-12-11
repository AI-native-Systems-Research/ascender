"""The plan's scope is fixed once it is approved (the cheap-loop plan, phase
4, "Two gaps in today's code to close").

- At every plan approval (the owner's go, and the standing rule's), plan.md
  is copied to plan.approved.md beside it, and the frozen list names the
  methods and the loop limits too.
- When a study that had not ended is used again for a new round, its old
  copy is kept, never written over: plan.approved-round-N.md (reopened),
  plan.approved-sent-back-N.md (sent back at the run's go) or
  plan.approved-rebaselined-DAY.md (re-baselined); the plan's history row
  names where it went.
- stages.check_scope compares the scope part of plan.md (everything above
  `## Step log`, and the `## Case ledger` block) with the approved copy. A
  scope edit (the rung, a method, the loop limits) is refused, and the draft
  answer with it; new step-log entries are not. So is the next step of the
  cheap loop (ascender.cases.loop), which adds its own step-log entries.
- A plan approved before the copy was kept is not checked, and the check
  says so.

Temp workspaces only (tests/phase4_fakes.World). Made-up data only. The
only processes are the fake runtime's own, stopped by World.cleanup.
"""
from __future__ import annotations

import json

import pytest

from ascender import inbox, ledger, standing_rule as SR
from ascender.cases import apply as apply_mod, stages, staleness, store
from ascender.changes import stale
from phase4_fakes import world  # noqa: F401  (fixture)

TOP = """# Plan for case {case}

## In plain words

- **What we want to find out:** why replies got slow.
- **What it costs:** nothing; it reads saved data.

## Methods chosen

- code-reading
- telemetry-snapshot (saved data only)

"""

LEDGER = """## Case ledger

```yaml
rung: {rung}
rung_why: the question is answered by reading the code and the saved day
predicted_gain: "none: this reads the code, it changes nothing"
side_effects_to_watch: [ttft p95 of the pool]
cost_estimate: "none at rung 1"
methods: [code-reading, telemetry-snapshot]
loop_limits: {{steps: {steps}, captures: 2}}
```

"""

STEP_LOG = """## Step log

<!-- One entry per result, newest last. -->
"""

ENTRY = """
### 2026-01-02 - code-reading, lead {n}

- Interpretation: the picker reads every server the same way.
- Next step or stopping reason: read the saved day next.
"""

ANSWER = {"answer": "The picker spreads load as designed.", "deliverable": "reading",
          "repro": "read picker.go", "claims": []}


def _case(w):
    return store.LocalWorkQueue(w.ws).get(w.case_id)


def _events(w):
    return store.LocalWorkQueue(w.ws).events(w.case_id)


def _text(w, rung=1, steps=8, ledger_last=False):
    top, led = TOP.format(case=w.case_id), LEDGER.format(rung=rung, steps=steps)
    return top + STEP_LOG + "\n" + led if ledger_last else top + led + STEP_LOG


def _go(w, iid):
    w.answer(iid, item=iid, choice="go", code=w.item(iid)["short_code"], who="Avery")
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)["left"] == []


def _approved(w, *, ledger_last=False, rule=False):
    """Open, write the plan and approve it (the owner's go, or the rule)."""
    assert stages.open_case(w.ws, w.case_id, by="t", tools=w.tools())["state"] == "opened"
    if rule:
        SR.turn_on(w.ws, who="Robin Owner", environ={})
    plan = w.study() / "plan.md"
    plan.write_text(_text(w, ledger_last=ledger_last))
    res = stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())
    if rule:
        assert res["state"] == "approved-under-rule", res
    else:
        _go(w, res["item_id"])
    assert _case(w)["stage"] == "run"
    return plan


def _draft(w):
    d = w.study() / "draft"
    d.mkdir(exist_ok=True)
    (d / "answer.json").write_text(json.dumps(ANSWER, indent=1))
    return stages.draft_ready(w.ws, w.case_id, by="t", tools=w.tools())


# --------------------------------------------------------------------------- #
# The approved copy
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("rule", [False, True], ids=["owner", "standing-rule"])
def test_approving_the_plan_keeps_a_copy_of_it(world, rule):
    w = world
    plan = _approved(w, rule=rule)
    copy = plan.with_name(stages.APPROVED_COPY)
    assert copy.read_bytes() == plan.read_bytes()
    ap = _case(w)["plan"]["approved"]
    assert ap["copy"] == str(copy.relative_to(w.ws))
    assert set(ap["frozen"]) == {"predicted_gain", "side_effects_to_watch", "rung",
                                 "methods", "loop_limits"}
    ev = [e for e in _events(w) if e["kind"] == "plan-approved"][-1]
    assert ev["detail"]["copy"] == ap["copy"]
    assert stages.check_scope(w.ws, _case(w)) is None


def test_a_reused_study_keeps_the_old_copy_under_its_round(world):
    """A finding reopened while its study had not ended: the study is used
    again, so the old approved copy moves to plan.approved-round-1.md and
    the next approval writes a new plan.approved.md beside it."""
    w = world
    plan = _approved(w)
    first = plan.read_bytes()
    study, cid = w.study(), w.case_id
    q = store.LocalWorkQueue(w.ws)
    c = q.get(cid)
    c["status"], c["stage"] = "open", "plan"
    q.save(c)
    q.add_events(cid, [ledger.make("reopened", who="ascender changes", source="change",
                                   cluster_id="c1", pool_id="p1", case_id=cid,
                                   detail={"reason": "a change", "was_closed": None})])
    assert stages.finish_reopen(w.ws, cid, by="t")["state"] == "set-aside"
    c = _case(w)
    assert [s["path"] for s in c["studies"]] == [str(study.relative_to(w.ws))]  # reused
    old = study / "plan.approved-round-1.md"
    assert old.read_bytes() == first
    assert not (study / stages.APPROVED_COPY).exists()
    rel = str(old.relative_to(w.ws))
    assert c["plan"]["history"][-1]["approved"]["copy"] == rel
    assert c["rounds"][0]["plan"]["approved"]["copy"] == rel
    ev = [e for e in _events(w) if e["kind"] == "set-aside"][-1]
    assert ev["detail"]["approved_copies"] == [rel]
    # The new round: a new plan, its own go, its own copy; the old one stays.
    assert stages.open_case(w.ws, cid, by="t", tools=w.tools())["state"] == "opened"
    assert w.study() == study
    plan.write_text(_text(w, steps=4))
    _go(w, stages.record_plan(w.ws, cid, by="t", tools=w.tools())["item_id"])
    assert (study / stages.APPROVED_COPY).read_bytes() == plan.read_bytes() != first
    assert old.read_bytes() == first
    assert stages.check_scope(w.ws, _case(w)) is None


def _copy_and_history_row(w, plan, first):
    """The old copy kept under its new name, the history row pointing at
    it, and no plan.approved.md left to write over."""
    c = _case(w)
    row = c["plan"]["history"][-1]
    kept = w.ws / row["approved"]["copy"]
    assert kept.read_bytes() == first and kept.name != stages.APPROVED_COPY
    assert not plan.with_name(stages.APPROVED_COPY).exists()
    return c, kept


def _approve_again(w, plan, kept, first, steps=4):
    plan.write_text(_text(w, steps=steps))
    _go(w, stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())["item_id"])
    assert plan.with_name(stages.APPROVED_COPY).read_bytes() == plan.read_bytes() != first
    assert kept.read_bytes() == first
    assert stages.check_scope(w.ws, _case(w)) is None


def test_a_plan_sent_back_at_the_runs_go_keeps_its_old_copy(world):
    w = world
    plan = _approved(w)
    first = plan.read_bytes()
    res = stages.review_plan(w.ws, w.case_id, "rework", source="chat", who="Avery",
                             note="test both pools", tools=w.tools())
    assert res["state"] == "reworked"
    c, kept = _copy_and_history_row(w, plan, first)
    assert kept.name == "plan.approved-sent-back-1.md"
    ev = [e for e in _events(w) if e["kind"] == "plan-reworked"][-1]
    assert ev["detail"]["approved_copy"] == str(kept.relative_to(w.ws))
    _approve_again(w, plan, kept, first)
    # A second send-back keeps the second copy beside the first.
    second = plan.read_bytes()
    stages.review_plan(w.ws, w.case_id, "rework", source="chat", who="Avery",
                       note="again", tools=w.tools())
    _c, kept2 = _copy_and_history_row(w, plan, second)
    assert kept2.name == "plan.approved-sent-back-2.md" and kept.read_bytes() == first


def test_a_re_baselined_plan_keeps_its_old_copy(world):
    w = world
    day = "2026-01-03"
    plan = _approved(w)
    first = plan.read_bytes()
    # A copy of that name already there (made up) is not written over.
    taken = plan.with_name(f"plan.approved-rebaselined-{day}.md")
    taken.write_text("someone else's file\n")
    snap = w.ws / "snapshots" / day / "snapshot.json"
    snap.parent.mkdir(parents=True)
    snap.write_text('{"made": "up"}\n')
    entry = {"case_id": w.case_id, "pool_id": "p1", "cluster_id": "c1", "stage": "run",
             "changes": [{"fingerprint": "sig-x", "title": "made up", "why": "test"}],
             "item_id": inbox.item_id(day, stale.KIND, [w.case_id])}
    stale.pause(w.ws, entry, day=day, at="2026-01-03T10:00:00Z")
    staleness.choose(w.ws, w.case_id, "re-baseline", who="Avery", source="chat",
                     tools=w.tools(), environ=w.environ())
    c, kept = _copy_and_history_row(w, plan, first)
    assert c["stage"] == "plan" and kept.name == f"plan.approved-rebaselined-{day}-2.md"
    assert taken.read_text() == "someone else's file\n"
    _approve_again(w, plan, kept, first)


def test_an_old_round_copy_is_never_written_over(world):
    w = world
    _approved(w)
    study = w.study()
    (study / "plan.approved-round-1.md").write_text("someone else's file\n")
    first = (study / stages.APPROVED_COPY).read_bytes()
    c = _case(w)
    stages.set_aside_round(w.ws, c, why="x", who="t", source="agent",
                           at=ledger.now_text(), tools=w.tools())
    # The name is taken: the next free one is used, as for a plan sent back.
    assert (study / "plan.approved-round-1.md").read_text() == "someone else's file\n"
    kept = study / "plan.approved-round-1-2.md"
    assert kept.read_bytes() == first
    assert not (study / stages.APPROVED_COPY).exists()
    assert c["plan"]["history"][-1]["approved"]["copy"] == str(kept.relative_to(w.ws))


# --------------------------------------------------------------------------- #
# The scope check
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("ledger_last,where", [(False, "end"), (True, "above-ledger"),
                                               (True, "end"), (True, "both")],
                         ids=["ledger-first", "ledger-last-above-it", "ledger-last-at-end",
                              "ledger-last-both"])
def test_adding_step_log_entries_is_not_a_scope_change(world, ledger_last, where):
    """Entries go under `## Step log`. When the plan ends with its ledger
    (the ascender-case skill's layout), an entry added at the very end of the
    file, after the ledger block, is step log too."""
    w = world
    plan = _approved(w, ledger_last=ledger_last)
    text = plan.read_text()
    if where in ("above-ledger", "both"):
        i = text.index("## Case ledger")
        text = text[:i] + ENTRY.format(n=1) + "\n" + text[i:]
    if where in ("end", "both"):
        text += ENTRY.format(n=2) + ENTRY.format(n=3)
    plan.write_text(text)
    assert stages.check_scope(w.ws, _case(w)) is None
    assert _draft(w)["state"] == "drafted"


@pytest.mark.parametrize("edit,named", [
    (("rung: 1", "rung: 2"), "rung"),
    (("methods: [code-reading, telemetry-snapshot]", "methods: [code-reading, spotlights-static]"),
     "methods"),
    (("steps: 8", "steps: 20"), "loop_limits"),
    (("- code-reading\n", "- code-reading\n- spotlights-static\n"), "Methods chosen"),
])
def test_a_scope_edit_after_the_go_is_refused(world, edit, named):
    w = world
    plan = _approved(w)
    plan.write_text(plan.read_text().replace(*edit, 1) + ENTRY.format(n=1))
    with pytest.raises(stages.StageError) as e:
        stages.check_scope(w.ws, _case(w))
    msg = str(e.value)
    assert named in msg and "new round" in msg
    with pytest.raises(stages.StageError, match="new round"):
        _draft(w)
    c = _case(w)
    assert c["stage"] == "run" and not c.get("draft")       # nothing was written


def _code_lead(look, kind):
    return {"look": look, "shows": f"whether {look} explains it, either way",
            "uses": "the checked-out code", "cost": "code", "likely": "medium",
            "saw": "the floor says a few servers are slow", "kind": kind}


def _loop_step(w, n):
    """One step of the cheap loop (ascender.cases.loop): lead n ruled out
    with a new cited file, sent with `"ran": n`."""
    from ascender.cases import leads
    d = w.study() / "checks"
    d.mkdir(exist_ok=True)
    (d / f"{n}-code.json").write_text(json.dumps({"facts": [{"value": 10 + n}]}))
    rows = leads.read(w.ws, w.case_id)["leads"]
    for x in rows:
        if x["id"] == n:
            x.update(state="ruled-out", why="the code reads every server the same way",
                     evidence=[{"file": f"checks/{n}-code.json", "value": 10 + n}])
    return leads.update(w.ws, w.case_id, {"after": f"read the code for lead {n}", "ran": n,
                                          "leads": rows}, by="t")


@pytest.mark.parametrize("edit", [
    ("rung: 1", "rung: 2"),
    ("methods: [code-reading, telemetry-snapshot]", "methods: [code-reading, nous-blis]"),
    ("- code-reading\n", "- code-reading\n- spotlights-static\n"),
], ids=["rung", "ledger-method", "methods-chosen"])
def test_a_scope_edit_after_the_go_makes_the_next_loop_step_refuse(world, edit):
    """Editing the rung or a method after the go makes the next loop step
    refuse; adding step-log entries (by hand, or the loop's own) does not."""
    from ascender.cases import leads, loop
    w = world
    plan = _approved(w)
    leads.update(w.ws, w.case_id, {"leads": [_code_lead("the picker's scorer", "router"),
                                             _code_lead("the server's batch setting",
                                                        "software-settings")]}, by="t")
    plan.write_text(plan.read_text() + ENTRY.format(n=1))         # a step-log entry by hand
    assert _loop_step(w, 1)["loop"]["step"] == 1
    assert "### Loop step 1," in plan.read_text()                 # the loop's own entry
    assert stages.check_scope(w.ws, _case(w)) is None
    plan.write_text(plan.read_text().replace(*edit, 1))
    before = leads.read(w.ws, w.case_id)
    with pytest.raises(store.CaseError) as e:
        _loop_step(w, 2)
    assert "the loop step is refused" in str(e.value) and "new round" in str(e.value)
    assert leads.read(w.ws, w.case_id) == before                  # nothing was written
    assert _case(w)["loop"]["steps"] == 1
    assert len([ev for ev in _events(w) if ev["kind"] == loop.LOOP_EVENT]) == 1


def test_a_plan_with_no_step_log_may_add_one_at_the_end(world):
    w = world
    plan = _approved(w)
    text = plan.read_text()
    text = text[:text.index("## Step log")]
    plan.write_text(text)
    _case_now = _case(w)
    # Approved again on this text: the old copy has no step log at all.
    plan.with_name(stages.APPROVED_COPY).write_text(text)
    _case_now["plan"]["approved"]["sha256"] = stages._sha(plan)
    store.LocalWorkQueue(w.ws).save(_case_now)
    plan.write_text(text + STEP_LOG + ENTRY.format(n=1))
    assert stages.check_scope(w.ws, _case(w)) is None


def test_a_changed_or_missing_approved_copy_is_refused(world):
    w = world
    plan = _approved(w)
    copy = plan.with_name(stages.APPROVED_COPY)
    plan.write_text(plan.read_text() + ENTRY.format(n=1))
    copy.write_text(copy.read_text().replace("rung: 1", "rung: 2"))
    with pytest.raises(stages.StageError, match="not the plan that was approved"):
        stages.check_scope(w.ws, _case(w))
    copy.unlink()
    with pytest.raises(stages.StageError, match="is gone"):
        stages.check_scope(w.ws, _case(w))


def test_a_plan_approved_before_the_copy_was_kept_is_not_checked_and_says_so(world):
    w = world
    plan = _approved(w)
    plan.with_name(stages.APPROVED_COPY).unlink()
    q = store.LocalWorkQueue(w.ws)
    c = q.get(w.case_id)
    del c["plan"]["approved"]["copy"]
    q.save(c)
    # Unchanged: nothing to compare, so it passes as checked.
    assert stages.check_scope(w.ws, _case(w)) is None
    # Changed: the old plan can't be compared; the draft goes on and says so.
    plan.write_text(plan.read_text() + ENTRY.format(n=1))
    note = stages.check_scope(w.ws, _case(w))
    assert note and "not checked" in note
    res = _draft(w)
    assert res["state"] == "drafted" and note in res["why"]


def test_the_scope_parts_compare_only_what_the_go_covered():
    led = LEDGER.format(rung=1, steps=8)
    a = TOP.format(case="c-1") + led + STEP_LOG
    assert stages.scope_changes(a, a + ENTRY.format(n=1)) == []
    assert stages.scope_changes(a, a.replace("## Step log", "## Step log\n\nmore")) == []
    # Whitespace at line ends is not a change.
    assert stages.scope_changes(a, a.replace("slow.\n", "slow.   \n")) == []
    assert stages.scope_changes(a, a.replace("why replies", "why answers")) == \
        ['the "In plain words" section']
    assert stages.scope_changes(a, a.replace("# Plan for case c-1", "# Plan for c-2")) == \
        ["the top of the plan"]
    b = a.replace("## Methods chosen", "## Where to look\n\n- here\n\n## Methods chosen")
    assert stages.scope_changes(a, b) == ['the "Where to look" section (added)']
    assert stages.scope_changes(a, a.replace("rung: 1\n", "")) == ["rung in the case ledger"]
    assert stages.scope_changes(a, a.replace("## Case ledger", "## Ledger")) == \
        ['the "Case ledger" section (removed)', 'the "Ledger" section (added)',
         "the case ledger block (it is gone)"]


def test_a_second_section_of_the_same_name_and_the_ledgers_own_text_are_scope():
    led = LEDGER.format(rung=1, steps=8)
    a = (TOP.format(case="c-1") + "## Notes\n\n- first\n\n## Notes\n\n- second\n\n"
         + led.replace("```\n", "```\n\nThe block holds the go's fields.\n") + STEP_LOG)
    assert stages.scope_changes(a, a + ENTRY.format(n=1)) == []
    assert stages.scope_changes(a, a.replace("- first", "- changed")) == \
        ['the "Notes" section']
    assert stages.scope_changes(a, a.replace("- second", "- changed")) == \
        ['the "Notes" section (number 2 of that name)']
    assert stages.scope_changes(a, a.replace("go's fields", "go's own fields")) == \
        ['the "Case ledger" section']
    # The ledger after the step log: its text is scope too, the log is not,
    # and entries after its block (at the end of the file) are log.
    b = TOP.format(case="c-1") + STEP_LOG + "\n" + led
    assert stages.scope_changes(b, b.replace("## Case ledger\n", "## Case ledger\n\nhi\n")) \
        == ['the "Case ledger" section']
    assert stages.scope_changes(b, b + ENTRY.format(n=1)) == []
    assert stages.scope_changes(b, b.rstrip("\n") + ENTRY.format(n=1)) == []
    # An entry with its own yaml block: the ledger is still the first block.
    own = ENTRY.format(n=1).replace("lead 1", "lead 1\n\n```yaml\nrung: 2\n```")
    assert stages.scope_changes(b, b + own) == []
    assert stages.scope_changes(b + ENTRY.format(n=1), b.replace("rung: 1", "rung: 2")
                                + ENTRY.format(n=1)) == ["rung in the case ledger"]
    # A section after the ledger is not the ledger's: it is step log too.
    assert stages.scope_changes(b, b + "## Notes\n\n- later\n") == []


def test_a_step_log_heading_may_go_on_after_a_space():
    a = TOP.format(case="c-1") + LEDGER.format(rung=1, steps=8) + \
        STEP_LOG.replace("## Step log", "## Step log (newest last)")
    assert stages.scope_changes(a, a + ENTRY.format(n=1)) == []
    # Not after a letter: that is another section, and so scope.
    b = a.replace("## Step log (newest last)", "## Step logs")
    assert stages.scope_changes(b, b + ENTRY.format(n=1)) == ['the "Step logs" section']


# --------------------------------------------------------------------------- #
# The new ledger fields
# --------------------------------------------------------------------------- #


def test_the_methods_and_loop_limits_are_optional_and_checked():
    base = {"rung": 1, "rung_why": "x", "predicted_gain": "none: x", "cost_estimate": "none",
            "side_effects_to_watch": ["a"]}
    assert stages.check_plan_fields(base) == []
    ok = dict(base, methods=["code-reading", "spotlights-static"],
              loop_limits={"steps": 0, "captures": 3})
    assert stages.check_plan_fields(ok) == []
    for bad, word in ((dict(base, methods="code-reading"), "methods"),
                      (dict(base, methods=[]), "methods"),
                      (dict(base, methods=["saved data"]), "not a method"),
                      (dict(base, methods=["capture"]), "not a method"),
                      (dict(base, loop_limits={"steps": -1}), "loop_limits"),
                      (dict(base, loop_limits={"steps": True}), "loop_limits"),
                      (dict(base, loop_limits={"rounds": 2}), "loop_limits"),
                      (dict(base, loop_limits=5), "loop_limits")):
        errs = stages.check_plan_fields(bad)
        assert errs and word in " ".join(errs), bad


def test_each_cheap_loop_step_has_a_method_a_plan_can_name():
    """The loop checks a lead's cost against the plan's methods through
    LOOP_STEP_METHODS: every cheap step has one, and the plan may name it."""
    from ascender.investigation.doctor import METHODS
    assert set(stages.LOOP_STEP_METHODS) == {"saved-data", "code", "capture"}
    named = list(stages.LOOP_STEP_METHODS.values())
    assert set(named) - set(METHODS) == {"saved-data"}
    base = {"rung": 1, "rung_why": "x", "predicted_gain": "none: x", "cost_estimate": "none",
            "side_effects_to_watch": ["a"], "methods": named}
    assert stages.check_plan_fields(base) == []


def test_the_ledger_is_found_by_its_heading_not_by_its_words_in_the_text():
    """Text that holds the words (a step-log line, say) is never read as the
    ledger: the heading starts a line."""
    text = ("# Plan\n\n## Step log\n\n- What it found: the `## Case ledger` block is fine\n"
            "\n```yaml\nrung: 2\n```\n\n## Case ledger\n\n```yaml\nrung: 1\n```\n")
    assert stages._ledger_from_text(text, "plan.md") == {"rung": 1}

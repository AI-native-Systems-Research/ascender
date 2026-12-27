"""Phase 6: actions out and follow-up, on made-up data in a scratch folder.

No test here runs the real GitHub CLI or reaches GitHub. Filing runs a
stand-in `gh` (a short Python script in this test's own scratch folder,
first on PATH) that keeps its "issues" in a JSON file. The answer files
these tests write stand in for the owner, in the scratch folder only (A3).
"""
from __future__ import annotations

import json
import os
import sys
from pathlib import Path

import pytest

from ascender import github, inbox, report, tick, unattended
from ascender.cases import action, apply as apply_mod, edit, followup, stages, store
from ascender.seams import actions as actions_mod, approvals as approvals_mod
from phase4_fakes import CLUSTER, World, git, world  # noqa: F401  (fixture)

FAKE_GH = '''#!{python}
"""A stand-in for the GitHub CLI: logs each call and keeps issues in a file."""
import json, os, sys
from pathlib import Path
state, log = Path({state!r}), Path({log!r})
args = sys.argv[1:]
calls = json.loads(log.read_text()) if log.exists() else []
calls.append(args)
log.write_text(json.dumps(calls))
issues = json.loads(state.read_text()) if state.exists() else []
if args[:2] == ["issue", "list"]:
    fp = args[args.index("--search") + 1].split(" ")[0]
    print(json.dumps([i for i in issues if fp in i["body"]]))
elif args[:2] == ["issue", "create"]:
    if os.environ.get("FAKE_GH_FAIL_CREATE"):
        sys.stderr.write("HTTP 502: made-up failure\\n")
        sys.exit(1)
    repo = args[args.index("--repo") + 1]
    n = len(issues) + 1
    url = "https://github.com/%s/issues/%d" % (repo, n)
    issues.append({{"number": n, "url": url, "title": args[args.index("--title") + 1],
                   "body": Path(args[args.index("--body-file") + 1]).read_text()}})
    state.write_text(json.dumps(issues))
    print(url)
else:
    sys.stderr.write("stand-in gh: not handled\\n")
    sys.exit(2)
'''


class FakeGh:
    def __init__(self, root: Path):
        self.bin = root / "fakebin"
        self.bin.mkdir(parents=True, exist_ok=True)
        self.state, self.log = root / "gh-issues.json", root / "gh-calls.json"
        self.path = self.bin / "gh"
        self.path.write_text(FAKE_GH.format(python=sys.executable, state=str(self.state),
                                            log=str(self.log)))
        self.path.chmod(0o755)

    def env(self, w: World, unattended_: bool = False, **more: str) -> dict[str, str]:
        # Only the stand-in's folder is on PATH: the real gh can't be found.
        return w.environ(unattended_, PATH=str(self.bin), **more)

    def calls(self) -> list[list[str]]:
        return json.loads(self.log.read_text()) if self.log.exists() else []

    def issues(self) -> list[dict]:
        return json.loads(self.state.read_text()) if self.state.exists() else []


@pytest.fixture
def gh(tmp_path, monkeypatch):
    f = FakeGh(tmp_path / "gh")
    # A safety net: anything that falls back to this process's PATH finds
    # the stand-in first.
    monkeypatch.setenv("PATH", f"{f.bin}{os.pathsep}{os.environ.get('PATH', '')}")
    return f


def _case(w, cid=None):
    return store.LocalWorkQueue(w.ws).get(cid or w.case_id)


def _events(w, cid=None):
    return store.LocalWorkQueue(w.ws).events(cid or w.case_id)


def _kinds(w, cid=None):
    return [e["kind"] for e in _events(w, cid)]


def _tree(root: Path) -> dict[str, bytes]:
    return {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*"))
            if p.is_file()}


ANSWER = {"answer": "The picker skips the first pod when two scores tie.",
          "deliverable": "reading", "repro": "read picker.go at the pool's commit",
          "claims": ["Pick() returns index 1 for a tie of all pods"]}

GAIN_CHECK = 'gain_check: {goal: ttft-p95, change: "-10%"}'


def to_verdict(w, level, *, cid=None, extra="", reason="the picker skips pod 0 on a tie"):
    """Open, plan (with `extra` in the ledger block), the owner's plan go, a
    draft answer, the owner's draft go, then the verdict at `level`."""
    cid = cid or w.case_id
    assert stages.open_case(w.ws, cid, by="test agent", tools=w.tools())["state"] == "opened"
    w.write_plan(cid, extra=extra)
    res = stages.record_plan(w.ws, cid, by="test agent", tools=w.tools())
    w.answer(res["item_id"], item=res["item_id"], choice="go",
             code=w.item(res["item_id"])["short_code"], who="Avery")
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)["left"] == []
    d = w.study(cid) / "draft"
    d.mkdir()
    (d / "answer.json").write_text(json.dumps(dict(ANSWER, case=cid), indent=1))
    res = stages.draft_ready(w.ws, cid, by="t", tools=w.tools())
    w.answer(res["item_id"], item=res["item_id"], choice="go",
             code=w.item(res["item_id"])["short_code"], who="Avery")
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)["left"] == []
    stages.verdict(w.ws, cid, level=level, reason=reason, by="t",
                   conditions={"commit": w.commit}, workaround=False, tools=w.tools())
    assert _case(w, cid)["stage"] == "verdict"


def _apply(w, env):
    return apply_mod.apply(w.ws, tools=w.tools(), environ=env, out=lambda s: None)


def _go(w, res, choice="go"):
    it = w.item(res["item_id"])
    assert it["kind"] == "issue-approval"
    w.answer(res["item_id"], item=res["item_id"], choice=choice, code=it["short_code"],
             who="Avery")


# --------------------------------------------------------------------------- #
# The routes, the official names, the CLI allow-list
# --------------------------------------------------------------------------- #


def test_each_verdict_level_has_its_route_from_the_design_table():
    assert set(actions_mod.ROUTES) == set(stages.LEVELS)
    assert {k for k, v in actions_mod.ROUTES.items() if v == "handoff"} == \
        {"deployment-config", "infrastructure", "workload-policy", "docs-usability"}
    assert {k for k, v in actions_mod.ROUTES.items() if v == "issue"} == {"project-bug"}
    assert {k for k, v in actions_mod.ROUTES.items() if v == "question"} == \
        {"project-feature", "project-architecture", "project-direction"}
    assert {k for k, v in actions_mod.ROUTES.items() if v is None} == \
        {"nothing-to-do", "cant-tell"}
    assert actions_mod.FILED == ("issue", "question")


def test_every_phase6_event_kind_is_official():
    for k in ("action-drafted", "action-approved", "action-rejected", "filed",
              "filing-failed", "shipped", "follow-up", "code-review-answered"):
        assert k in report.EVENT_KINDS, k
    for k in ("filed", "rejected", "shipped"):
        assert k in store.CLOSED_AS


@pytest.mark.parametrize("args", [
    ["pr", "create", "--repo", "org/router", "--title", "t", "--body", "b"],
    ["api", "repos/org/router/issues"],
    ["auth", "status"],
    ["issue", "comment", "1", "--repo", "org/router", "--body", "b"],
    ["issue", "close", "1", "--repo", "org/router"],
    ["issue", "list", "--repo", "org/router", "--state", "all", "--search", "anything",
     "--json", "number,url,title,body", "--limit", "50"],
    ["issue", "list", "--repo", "../x", "--state", "all", "--search",
     "0123456789abcdef0123 in:body", "--json", "number,url,title,body", "--limit", "50"],
    ["issue", "create", "--repo", "org/router", "--title", "two\nlines", "--body-file",
     "/nope"],
])
def test_github_runs_only_the_search_and_the_create(args):
    with pytest.raises(github.NotAllowed):
        github.check(args)


def test_github_refuses_unattended_before_any_program_starts(gh, tmp_path):
    env = {"PATH": str(gh.bin), "ASCENDER_UNATTENDED": "1"}
    with pytest.raises(unattended.Refused):
        github.find_marked("org/router", "0123456789abcdef0123", environ=env)
    assert gh.calls() == []
    assert github.program({"PATH": str(gh.bin)}) == str(gh.path)
    with pytest.raises(github.GitHubError, match="not on PATH"):
        github.program({"PATH": str(tmp_path / "empty")})


def test_the_gain_check_in_the_plan_is_checked():
    assert followup.check_fields(None) == []
    assert followup.check_fields({"goal": "ttft-p95", "change": "-10%"}) == []
    assert followup.check_fields({"goal": "ttft-p95", "change": "10"})  # no sign
    assert followup.check_fields({"goal": "", "change": "-10%"})
    assert followup.check_fields({"goal": "g", "change": "-10%", "holds_if": "+5%"})
    assert followup.check_fields({"goal": "g", "change": "-10%", "holds_if": "-0.1"})
    c = {"plan": {"fields": {"gain_check": {"goal": "ttft-p95", "change": "-10%"}}}}
    assert followup.gain_check_of(c) == {"goal": "ttft-p95", "change": "-10%",
                                         "holds_if": "-5%"}
    assert followup.gain_check_of({"plan": {"fields": {}}}) is None


def test_a_plan_with_a_bad_gain_check_is_refused(world):
    w = world
    stages.open_case(w.ws, w.case_id, by="t", tools=w.tools())
    w.write_plan(extra='gain_check: {goal: ttft-p95, change: "lots"}')
    with pytest.raises(stages.StageError, match="gain_check"):
        stages.record_plan(w.ws, w.case_id, by="t", tools=w.tools())


# --------------------------------------------------------------------------- #
# Issues and questions: draft, show, file after the owner's go
# --------------------------------------------------------------------------- #


def test_a_dry_run_shows_the_exact_text_and_files_nothing(world, gh, capsys):
    w = world
    to_verdict(w, "project-bug", reason="the picker in p1-epp skips pod 0 on a tie")
    res = action.draft(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["state"] == "drafted" and res["route"] == "issue"
    c = _case(w)
    assert c["stage"] == "action" and c["status"] == "open"
    fp = action.fingerprint("org/router", c, "issue")
    assert c["action"]["repo"] == "org/router" and c["action"]["fingerprint"] == fp
    text = (w.ws / c["action"]["file"]).read_text()
    assert text.startswith(f"---\nrepo: org/router\nroute: issue\ncase: {w.case_id}\n---\n")
    assert text.rstrip().endswith(github.marker(fp))
    assert f"`router` at commit `{w.commit}`" in text
    it = w.item(res["item_id"])
    assert it["kind"] == "issue-approval" and it["case_id"] == w.case_id
    # Drafting again changes nothing.
    assert action.draft(w.ws, w.case_id, by="test agent", tools=w.tools())["state"] == "already"

    before = _tree(w.ws)
    dry = action.file(w.ws, w.case_id, source="chat", dry_run=True,
                      environ=gh.env(w, unattended_=True))
    body = text.split("\n---\n", 1)[1].split("\n", 2)[2].strip() + "\n"
    assert dry["state"] == "dry-run"
    assert dry["title"] == "Load is spread unevenly over the pods"
    assert dry["body"] == body and github.marker(fp) in dry["body"]
    assert dry["names_this_cluster"] == ["p1-epp"]
    assert dry["commands"][0] == ["gh", *github.search_args("org/router", fp)]
    assert dry["commands"][1][:6] == ["gh", "issue", "create", "--repo", "org/router",
                                      "--title"]
    # The CLI's dry run prints the same text.
    from ascender import cli
    assert cli.main(["case", "file", w.case_id, "--dry-run", "--workspace", str(w.ws)]) == 0
    out = capsys.readouterr().out
    assert "DRY RUN: nothing is filed" in out and body.rstrip("\n") in out
    assert "Check: the text names this cluster (p1-epp)" in out
    assert gh.calls() == [] and gh.issues() == []
    assert _tree(w.ws) == before
    assert _case(w)["stage"] == "action"


def test_filing_twice_gives_one_issue(world, gh, tmp_path):
    w = world
    env = gh.env(w)
    to_verdict(w, "project-bug")
    res = action.draft(w.ws, w.case_id, by="test agent", tools=w.tools())
    _go(w, res)
    out = _apply(w, env)
    assert out["left"] == [] and "filed: https://github.com/org/router/issues/1" in out["done"][0]
    assert len(gh.issues()) == 1
    fp = _case(w)["action"]["fingerprint"]
    assert github.marker(fp) in gh.issues()[0]["body"]
    # The search for the marker ran before the create.
    assert [c[:2] for c in gh.calls()] == [["issue", "list"], ["issue", "create"]]
    c = _case(w)
    assert c["status"] == "closed" and c["closed"]["as"] == "filed"
    assert c["action"]["filed"]["number"] == 1 and c["action"]["filed"]["who"] == "Avery"
    assert c["checkouts"][0]["removed"] is not None
    assert len([e for e in _events(w) if e["kind"] == "go-used"
                and e["detail"]["kind"] == "issue"]) == 1
    kinds = _kinds(w)
    assert kinds.index("go-used") < kinds.index("action-approved") < kinds.index("filed")
    ev = [e for e in _events(w) if e["kind"] == "filed"][0]
    assert ev["who"] == "Avery" and ev["source"] == "inbox"

    # Again: the same case, the same go, apply once more.
    assert action.file(w.ws, w.case_id, source="inbox", item=res["item_id"], tools=w.tools(),
                       environ=env)["state"] == "already"
    assert _apply(w, env) == {"done": [], "left": []}

    # A second case of the same cause in this workspace: found in the case
    # records, with no program started.
    n = len(gh.calls())
    w.add_case("p1-20261121-y")
    to_verdict(w, "project-bug", cid="p1-20261121-y")
    r2 = action.draft(w.ws, "p1-20261121-y", by="test agent", tools=w.tools())
    _go(w, r2)
    out = _apply(w, env)
    assert out["left"] == [] and out["done"][0].endswith(
        "found filed before: https://github.com/org/router/issues/1")
    assert len(gh.calls()) == n and len(gh.issues()) == 1
    f = _case(w, "p1-20261121-y")["action"]["filed"]
    assert f["found_existing"] is True and f["where"] == "case record"

    # Another workspace, same repo and cause: found on GitHub by the marker.
    w2 = World(tmp_path / "w2")
    try:
        to_verdict(w2, "project-bug")
        r3 = action.draft(w2.ws, w2.case_id, by="test agent", tools=w2.tools())
        _go(w2, r3)
        out = _apply(w2, gh.env(w2))
        assert out["left"] == [], out
        assert [c[:2] for c in gh.calls()[n:]] == [["issue", "list"]]
        assert len(gh.issues()) == 1
        f = _case(w2)["action"]["filed"]
        assert f["found_existing"] is True and f["where"] == "github" and f["number"] == 1
    finally:
        w2.cleanup()


def test_filing_refuses_when_unattended_even_with_an_inbox_go(world, gh):
    w = world
    to_verdict(w, "project-bug")
    res = action.draft(w.ws, w.case_id, by="test agent", tools=w.tools(unattended=True),
                       environ=w.environ(True))
    _go(w, res)
    out = _apply(w, gh.env(w, unattended_=True))
    assert out["done"] == [] and apply_mod.NEVER_UNATTENDED in out["left"][0]
    with pytest.raises(unattended.Refused):
        action.file(w.ws, w.case_id, source="inbox", item=res["item_id"], tools=w.tools(True),
                    environ=gh.env(w, unattended_=True))
    assert gh.calls() == []
    c = _case(w)
    assert c["stage"] == "action" and c["action"]["filed"] is None
    assert not [e for e in _events(w) if e["kind"] == "go-used"
                and e["detail"]["kind"] == "issue"]
    # Attended, the same go still works: it was never used.
    assert _apply(w, gh.env(w))["left"] == []
    assert len(gh.issues()) == 1


def test_a_chat_go_needs_who(world, gh):
    w = world
    to_verdict(w, "project-bug")
    res = action.draft(w.ws, w.case_id, by="test agent", tools=w.tools())
    code = w.item(res["item_id"])["short_code"]
    with pytest.raises(stages.StageError):
        action.file(w.ws, w.case_id, source="chat", quote=f"go {code}", who=None,
                    tools=w.tools(), environ=gh.env(w))
    got = action.file(w.ws, w.case_id, source="chat", quote=f"go, file it {code}",
                      who="Avery", tools=w.tools(), environ=gh.env(w))
    assert got["state"] == "filed" and len(gh.issues()) == 1
    ev = [e for e in _events(w) if e["kind"] == "action-approved"][0]
    assert ev["who"] == "Avery" and ev["source"] == "chat"


def test_a_changed_draft_needs_a_new_card_and_keeps_its_marker(world, gh):
    w = world
    to_verdict(w, "project-bug")
    res = action.draft(w.ws, w.case_id, by="test agent", tools=w.tools())
    p = w.ws / _case(w)["action"]["file"]
    p.write_text(p.read_text().replace("## Evidence", "## Evidence\n\n- one more line"))
    _go(w, res)
    out = _apply(w, gh.env(w))
    assert "changed since its card" in out["left"][0] and gh.calls() == []
    r2 = action.draft(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert r2["state"] == "drafted" and r2["item_id"] != res["item_id"]
    assert res["item_id"] in inbox.handled(w.ws)
    p.write_text(p.read_text().replace("ascender-fingerprint", "fingerprint"))
    with pytest.raises(action.ActionError, match="fingerprint marker"):
        action.draft(w.ws, w.case_id, by="test agent", tools=w.tools())


def test_a_failed_filing_files_nothing_and_the_next_try_needs_a_new_go(world, gh):
    w = world
    to_verdict(w, "project-bug")
    res = action.draft(w.ws, w.case_id, by="test agent", tools=w.tools())
    _go(w, res)
    out = _apply(w, gh.env(w, FAKE_GH_FAIL_CREATE="1"))
    assert "not filed" in out["left"][0] and gh.issues() == []
    c = _case(w)
    assert c["status"] == "open" and c["action"]["filed"] is None
    assert len(c["action"]["attempts"]) == 1 and "filing-failed" in _kinds(w)
    out = _apply(w, gh.env(w))
    assert "already used" in out["left"][0] and gh.issues() == []


def test_a_no_keeps_the_case_at_action_and_a_rejection_closes_it(world, gh):
    w = world
    to_verdict(w, "project-bug")
    res = action.draft(w.ws, w.case_id, by="test agent", tools=w.tools())
    _go(w, res, choice="no")
    out = _apply(w, gh.env(w))
    assert out["left"] == [] and "not filed" in out["done"][0]
    c = _case(w)
    assert c["stage"] == "action" and c["action"]["rejected"][0]["who"] == "Avery"
    with pytest.raises(action.ActionError, match="say why"):
        action.choose(w.ws, w.case_id, "rejected", who="Avery", source="chat", tools=w.tools())
    action.choose(w.ws, w.case_id, "rejected", who="Avery", source="chat",
                  note="upstream already knows", tools=w.tools())
    c = _case(w)
    assert c["status"] == "closed" and c["closed"]["as"] == "rejected"
    assert gh.calls() == []


def test_a_reopened_case_names_the_commit_its_new_study_read(world, gh, monkeypatch):
    # The reopen keeps round 1's checkout, marked removed, at the same path.
    # The draft must name round 2's commit, not round 1's.
    w = world
    to_verdict(w, "project-bug")
    action.draft(w.ws, w.case_id, by="test agent", tools=w.tools())
    action.choose(w.ws, w.case_id, "rejected", who="Avery", source="chat",
                  note="not now", tools=w.tools())
    later = git(w.clone, "rev-parse", "HEAD")
    assert later != w.commit
    (w.ws / "supplied-versions.yaml").write_text(
        f"- {{component: epp, value: {later}, date: '2026-11-21', note: test}}\n")
    edit.reopen(w.ws, w.case_id, reason="the pool moved on", who="Avery", source="chat")
    monkeypatch.setitem(globals(), "ANSWER", dict(ANSWER, answer=ANSWER["answer"] + " Again."))
    to_verdict(w, "project-bug", extra="# round 2: the pool moved on")
    assert [bool(c.get("removed")) for c in _case(w)["checkouts"]] == [True, False]
    action.draft(w.ws, w.case_id, by="test agent", tools=w.tools(), redraft=True)
    text = (w.ws / _case(w)["action"]["file"]).read_text()
    [version] = [ln for ln in text.splitlines() if " at commit " in ln]
    assert version == f"`router` at commit `{later}`.", version


def test_a_feature_verdict_becomes_a_question_with_evidence(world, gh):
    w = world
    to_verdict(w, "project-feature", reason="should the picker break ties at random?")
    res = action.draft(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["route"] == "question"
    s = res["text"]
    assert s["title"] == "Question: Load is spread unevenly over the pods"
    assert "## The question" in s["body"] and "## Evidence" in s["body"]
    assert "Pick() returns index 1 for a tie of all pods" in s["body"]
    with pytest.raises(action.ActionError, match="approved by its go"):
        action.choose(w.ws, w.case_id, "shipped", who="Avery", source="chat",
                      day="2026-11-25")


# --------------------------------------------------------------------------- #
# Hand-off and follow-up
# --------------------------------------------------------------------------- #


def _goals(w, day, pools):
    """A made-up goal check for one day: {pool: {goal: (target, value)}}."""
    rows = {}
    for pid, gs in pools.items():
        rows[pid] = {"goals": [
            {"id": gid, "target": tgt, "value": v, "value_text": f"{v}",
             "result": "met" if followup._meets(v, tgt) else "missed"}
            for gid, (tgt, v) in gs.items()]}
    p = w.ws / "snapshots" / day / "verdict" / "goals.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"snapshot_id": day, "pools": rows}))


def _days(first, n):
    from datetime import date, timedelta
    d = date.fromisoformat(first)
    return [(d + timedelta(days=i)).isoformat() for i in range(n)]


BEFORE = _days("2026-11-18", 7)      # the 7 days before 2026-11-25
AFTER = _days("2026-11-26", 7)       # up to the due day, 2026-12-02


def shipped(w, extra=GAIN_CHECK, gh_env=None):
    """A config verdict, its hand-off approved and shipped on 2026-11-25,
    all through the inbox."""
    to_verdict(w, "deployment-config", extra=extra,
               reason="raise the picker's queue weight from 1 to 2")
    res = action.draft(w.ws, w.case_id, by="test agent", tools=w.tools())
    assert res["route"] == "handoff"
    w.answer(res["item_id"], choice="approved", who="Avery")
    out = apply_mod.apply(w.ws, tools=w.tools(), environ=gh_env, out=lambda s: None)
    assert out["left"] == [], out
    iid = _case(w)["action"]["item_id"]
    assert iid != res["item_id"] and w.item(iid)["kind"] == "handoff"
    w.answer(iid, choice="shipped", value="2026-11-25", who="Avery")
    out = apply_mod.apply(w.ws, tools=w.tools(), environ=gh_env, out=lambda s: None)
    assert out["left"] == [] and "follow-up due 2026-12-02" in out["done"][0]
    return res


def test_a_hand_off_write_up_says_the_change_evidence_gain_and_side_effects(world, gh):
    w = world
    to_verdict(w, "deployment-config", extra=GAIN_CHECK,
               reason="raise the picker's queue weight from 1 to 2")
    res = action.draft(w.ws, w.case_id, by="test agent", tools=w.tools())
    text = (w.ws / _case(w)["action"]["file"]).read_text()
    for part in ("## The change", "raise the picker's queue weight from 1 to 2",
                 "## The evidence", "## Predicted gain", "predicted change -10%",
                 "held at -5% or better", "## Side effects to watch",
                 "ttft p95 of the pool", "## After it ships"):
        assert part in text, part
    it = w.item(res["item_id"])
    assert it["kind"] == "handoff"
    assert action.draft(w.ws, w.case_id, by="test agent", tools=w.tools())["state"] == "already"
    assert gh.calls() == []


def test_shipped_stores_a_due_date_a_week_later(world, gh):
    w = world
    shipped(w, gh_env=gh.env(w))
    c = _case(w)
    assert c["stage"] == "follow-up" and c["status"] == "open"
    assert c["action"]["shipped"]["day"] == "2026-11-25"
    assert [d for d in c["due"] if d["kind"] == "follow-up"][0]["on"] == "2026-12-02"
    for k in ("action-approved", "shipped"):
        ev = [e for e in _events(w) if e["kind"] == k][0]
        assert ev["who"] == "Avery" and ev["source"] == "inbox"
    # Not due yet: nothing happens.
    assert followup.check(w.ws, w.case_id, day="2026-12-01")["state"] == "not-due"
    with pytest.raises(action.ActionError, match="give the day"):
        action.judge(w.ws, w.case_id, "check-again", who="Avery", source="chat")
    assert gh.calls() == []


def test_a_rejected_hand_off_closes_the_case(world):
    w = world
    to_verdict(w, "deployment-config", reason="raise the picker's queue weight")
    res = action.draft(w.ws, w.case_id, by="test agent", tools=w.tools())
    w.answer(res["item_id"], choice="rejected", note="the operators won't change it",
             who="Avery")
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)["left"] == []
    c = _case(w)
    assert c["status"] == "closed" and c["closed"]["as"] == "rejected"
    ev = [e for e in _events(w) if e["kind"] == "action-rejected"][0]
    assert ev["who"] == "Avery" and ev["detail"]["closes"] is True


def test_a_follow_up_that_held_records_predicted_and_measured_gain_and_closes(world, gh):
    w = world
    shipped(w, gh_env=gh.env(w))
    for d in BEFORE:
        _goals(w, d, {"p1": {"ttft-p95": ("< 2.5 s", 2.0), "errors": ("< 1 %", 0.5)}})
    for d in AFTER:
        _goals(w, d, {"p1": {"ttft-p95": ("< 2.5 s", 1.7), "errors": ("< 1 %", 0.5)}})
    res = followup.check(w.ws, w.case_id, day="2026-12-02")
    assert res["state"] == "closed" and res["outcome"] == "held"
    c = _case(w)
    assert c["status"] == "closed" and c["closed"]["as"] == "shipped"
    mg = c["measured_gain"]["production"]
    assert mg["before"] == 2.0 and mg["after"] == 1.7 and mg["held"] is True
    assert mg["rel_change"] == pytest.approx(-0.15)
    assert c["predicted_gain"]
    assert [x["result"] for x in c["side_effects_seen"]] == ["ok"]
    ev = [e for e in _events(w) if e["kind"] == "follow-up"][0]
    assert ev["source"] == "tick" and ev["detail"]["outcome"] == "held"
    # The report pairs predicted with measured.
    prod = report.build(w.ws)["metrics"]["production"]
    assert prod["status"] == "recorded" and prod["pairs"][0]["case_id"] == w.case_id
    # The tick's close keeps the checkouts; tidy removes them, twice is fine.
    assert c["checkouts"][0]["removed"] is None
    assert action.tidy(w.ws, w.case_id, by="t", tools=w.tools())
    assert _case(w)["checkouts"][0]["removed"] is not None
    assert action.tidy(w.ws, w.case_id, by="t", tools=w.tools()) == []


def test_a_follow_up_whose_gain_is_missing_opens_a_new_linked_case(world, gh):
    w = world
    shipped(w, gh_env=gh.env(w))
    for d in BEFORE:
        _goals(w, d, {"p1": {"ttft-p95": ("< 2.5 s", 2.0)}})
    for d in AFTER:
        _goals(w, d, {"p1": {"ttft-p95": ("< 2.5 s", 1.98)}})
    # The tick's plain due-date item leaves a follow-up to the follow-up check.
    assert tick._due_items(w.ws, "2026-12-02", None) == []
    out: list[str] = []
    res = {"problems": []}
    tick._follow_ups(w.ws, "2026-12-02", res, None, out.append)
    assert res["problems"] == []
    [fu] = res["follow_ups"]
    assert fu["outcome"] == "not-held" and fu["new_case"]
    c = _case(w)
    assert c["status"] == "closed" and c["closed"]["as"] == "shipped"
    assert c["measured_gain"]["production"]["held"] is False
    assert c["measured_gain"]["production"]["rel_change"] == pytest.approx(-0.01)
    new = _case(w, fu["new_case"])
    assert new["status"] == "open" and new["opened_from"] == "follow-up"
    assert new["cause_label"] == c["cause_label"]
    assert {"case_id": w.case_id}.items() <= new["links"]["related"][0].items()
    assert any(r["case_id"] == new["case_id"] for r in c["links"]["related"])
    assert "did not help as predicted" in new["questions"][0]["text"]
    # Ticking the same day again does nothing more.
    res2 = {"problems": []}
    tick._follow_ups(w.ws, "2026-12-02", res2, None, out.append)
    assert "follow_ups" not in res2
    assert len([x for x in store.LocalWorkQueue(w.ws).all()
                if x.get("opened_from") == "follow-up"]) == 1


def test_a_side_effect_on_a_pool_sharing_nodes_counts(world, gh):
    w = world
    (w.ws / "cluster.yaml").write_text(
        CLUSTER.replace("epps:", "  - id: p2\n    namespace: ns2\nepps:")
        + "  - {name: p2-epp, pool: p2, role: active, since: null}\n")
    cc = w.ws / "snapshots" / "2026-11-21" / "cluster-config"
    for ns in ("ns1", "ns2"):
        (cc / ns).mkdir(parents=True)
        (cc / ns / "pods.json").write_text(json.dumps(
            {"items": [{"metadata": {"labels": {}}, "spec": {"nodeName": "node-a"}}]}))
    shipped(w, gh_env=gh.env(w))
    v = json.loads((w.ws / _case(w)["verdict"]["file"]).read_text())
    assert v["shares_with"]["shares"] == [{"pool_id": "p2", "nodes": ["node-a"]}]
    for d in BEFORE:
        _goals(w, d, {"p1": {"ttft-p95": ("< 2.5 s", 2.0)}, "p2": {"itl": ("< 50 ms", 40)}})
    for d in AFTER:
        _goals(w, d, {"p1": {"ttft-p95": ("< 2.5 s", 1.6)}, "p2": {"itl": ("< 50 ms", 60)}})
    res = followup.check(w.ws, w.case_id, day="2026-12-02")
    assert res["outcome"] == "not-held" and res["new_case"]
    c = _case(w)
    assert c["measured_gain"]["production"]["held"] is True
    [side] = c["side_effects_seen"]
    assert side["pool_id"] == "p2" and side["result"] == "worse"


def test_a_follow_up_with_no_data_asks_the_owner(world, gh):
    w = world
    shipped(w, gh_env=gh.env(w))
    res = followup.check(w.ws, w.case_id, day="2026-12-02")
    assert res["state"] == "asked" and res["measured"]["outcome"] == "cant-tell"
    c = _case(w)
    # Missing is never zero.
    assert c["measured_gain"]["production"] is None
    assert c["status"] == "open" and c["stage"] == "follow-up"
    it = w.item(res["item_id"])
    assert it["kind"] == "follow-up"
    assert followup.check(w.ws, w.case_id, day="2026-12-03")["state"] == "not-due"
    # The owner: check again on 12-09; then, with still no data, not held.
    w.answer(res["item_id"], choice="check-again", value="2026-12-09", who="Avery")
    assert apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)["left"] == []
    assert followup.check(w.ws, w.case_id, day="2026-12-08")["state"] == "not-due"
    r2 = followup.check(w.ws, w.case_id, day="2026-12-09")
    assert r2["state"] == "asked" and r2["item_id"] != res["item_id"]
    w.answer(r2["item_id"], choice="not-held", note="the operators saw no change",
             who="Avery")
    out = apply_mod.apply(w.ws, tools=w.tools(), out=lambda s: None)
    assert out["left"] == [] and "new finding" in out["done"][0]
    c = _case(w)
    assert c["status"] == "closed" and c["closed"]["as"] == "shipped"
    assert c["follow_up"]["judged"]["who"] == "Avery"
    assert _case(w, c["follow_up"]["new_case"])["status"] == "open"
    assert c["checkouts"][0]["removed"] is not None
    judged = [e for e in _events(w) if e["kind"] == "follow-up" and e["source"] == "inbox"]
    assert [e["detail"]["judge"] for e in judged] == ["check-again", "not-held"]

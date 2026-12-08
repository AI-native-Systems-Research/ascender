"""Phase 4, "Done when": with the unattended flags and the block list on.

- a launch from an answered inbox file works (A2), and so does a launch the
  owner approved in chat while they were there (Q4);
- approving from a chat quote, reconcile, the capture script, GitHub filing
  and writing an inbox answer file are all refused;
- the next session lists what was launched, marked as started unattended.

Everything runs with groundwork's real skill scripts and its no-cost test
launcher. The answer files below stand in for the owner, in a scratch
folder only (A3).
"""
from __future__ import annotations

import ast
import json
import re
import subprocess
import sys
from pathlib import Path

import pytest

from ascender import study_tools as tools_mod, inbox, launcher, unattended
from ascender.cases import apply as apply_mod, stages, store
from ascender.seams import approvals as approvals_mod
from phase4_fakes import world  # noqa: F401  (fixture)
from test_phase4_cases import _kinds, approved_plan, planned

ROOT = Path(__file__).resolve().parents[1]


def _quiet(_s: str) -> None:
    pass


def _case(w, cid=None):
    return store.LocalWorkQueue(w.ws).get(cid or w.case_id)


def test_unattended_the_owners_inbox_goes_approve_the_plan_and_start_the_launch(world):
    w = world
    gwu, envu = w.tools(unattended=True), w.environ(unattended=True)
    # The plan's go, answered by the owner, acted on by a scheduled session.
    res = planned(w)
    w.answer(res["item_id"], item=res["item_id"], choice="go",
             code=w.item(res["item_id"])["short_code"], who="Avery")
    out = apply_mod.apply(w.ws, tools=gwu, environ=envu, out=_quiet)
    assert out["left"] == [] and "plan approved" in out["done"][0]
    assert _case(w)["stage"] == "run"
    # The launch's go, answered by the owner; the scheduled session launches it.
    prep = w.prepared()
    item = stages.ask_launch(w.ws, w.case_id, prep["prep_id"],
                             appr=approvals_mod.local(w.ws, gwu))
    w.answer(item["item_id"], item=item["item_id"], choice="go", code=prep["short_code"],
             who="Avery")
    out = apply_mod.apply(w.ws, tools=gwu, environ=envu, out=_quiet)
    assert out["left"] == [] and "launched" in out["done"][0]
    (launch,) = _case(w)["launches"]
    w.wait_done(w.study(), launch["inv_id"])
    # The next session (attended) lists what was launched, and that nobody was there.
    appr = approvals_mod.local(w.ws, w.tools())
    stages.sync(w.ws, w.case_id, appr=appr)
    doc = apply_mod.listing(w.ws, appr)
    (ul,) = doc["launched_unattended"]
    assert (ul["who"], ul["source"], ul["case_id"]) == ("Avery", "inbox", w.case_id)
    text = "\n".join(apply_mod.lines(doc))
    assert "WHILE UNATTENDED" in text and "1 launch(es) started while nobody was there" in text
    assert [r["what"] for r in doc["approvals"]] == ["plan", "launch (nous)"]
    (launch,) = _case(w)["launches"]
    assert launch["launched_unattended"] and launch["approval_source"] == "inbox"


def test_unattended_a_launch_approved_in_chat_starts_and_is_listed(world):
    """Q4: a go the owner typed in chat while there may launch unattended."""
    w = world
    approved_plan(w)
    prep = w.prepared()
    stages.approve_launch(w.ws, w.case_id, prep["prep_id"], source="chat",
                          code=prep["short_code"],
                          quote=f"go {prep['prep_id']} {prep['short_code']}", who="Avery",
                          appr=approvals_mod.local(w.ws, w.tools()))
    assert _case(w)["launches"] == []
    started = apply_mod.start_approved(
        w.ws, by="scheduled session", appr=approvals_mod.local(w.ws, w.tools(unattended=True)),
        out=_quiet)
    assert started == [f"{w.case_id} {prep['prep_id']}"]
    inv = _case(w)["launches"][0]["inv_id"]
    w.wait_done(w.study(), inv)
    doc = apply_mod.listing(w.ws, approvals_mod.local(w.ws, w.tools()))
    (ul,) = doc["launched_unattended"]
    assert (ul["source"], ul["who"]) == ("chat", "Avery")
    # Starting again launches nothing: the go was used.
    assert apply_mod.start_approved(
        w.ws, by="scheduled session", appr=approvals_mod.local(w.ws, w.tools(unattended=True)),
        out=_quiet) == []


def test_unattended_a_chat_quote_approves_nothing(world):
    w = world
    approved_plan(w)
    prep = w.prepared()
    quote = f"go {prep['prep_id']} {prep['short_code']}"
    appru = approvals_mod.local(w.ws, w.tools(unattended=True))
    # A launch go typed in chat: Ascender refuses ...
    with pytest.raises(unattended.Refused):
        stages.approve_launch(w.ws, w.case_id, prep["prep_id"], source="chat",
                              code=prep["short_code"], quote=quote, who="Avery", appr=appru)
    # ... and so does the investigation runtime on its own.
    for name in ("ASCENDER_UNATTENDED",):
        r = subprocess.run([sys.executable, str(w.fake_cli), "--study", str(w.study()),
                            "approve", prep["prep_id"], "--source", "chat", "--code",
                            prep["short_code"], "--quote", quote, "--who", "Avery"],
                           env=dict(w.env, **{name: "1"}), capture_output=True, text=True,
                           stdin=subprocess.DEVNULL, timeout=120)
        assert r.returncode == 1 and "unattended" in r.stderr.lower(), r.stderr
    assert appru.launch_approvals(w.study()) == []
    # A plan go typed in chat, and every other plan review in chat.
    w.add_case("p1-20261121-y")
    res = planned(w, "p1-20261121-y")
    code = w.item(res["item_id"])["short_code"]
    for decision in ("approve", "rework", "edit", "deny"):
        with pytest.raises(unattended.Refused):
            stages.review_plan(w.ws, "p1-20261121-y", decision, source="chat", who="Avery",
                               quote=f"go {code}", tools=w.tools(unattended=True),
                               environ=w.environ(unattended=True))
    # groundwork's go check refuses a chat quote too, for every kind.
    plan_md = w.ws / _case(w, "p1-20261121-y")["plan"]["file"]
    with pytest.raises(tools_mod.Refused, match="(?i)unattended"):
        w.tools(unattended=True).go_check(w.study("p1-20261121-y"), "plan", plan_md,
                                       quote=f"go {code}", who="Avery")
    assert _case(w, "p1-20261121-y")["stage"] == "plan-review"
    assert "go-used" not in _kinds(w, "p1-20261121-y")


def test_unattended_reconcile_is_refused(world):
    w = world
    approved_plan(w)
    w.prepared()                    # the study has a runtime database now
    # Ascender never runs it at all: the one runtime program it starts runs
    # only launch and status, and its study tools have no other way to run
    # one (nothing outside the runtime imports recovery.py either:
    # tests/test_runtime_boundary.py) ...
    with pytest.raises(launcher.ToolError, match="not a command Ascender runs"):
        launcher.run(w.study(), "reconcile", "inv-x", environ=w.environ())
    assert not any(hasattr(w.tools(), m) for m in ("runtime", "runtime_json", "script",
                                                "script_ok", "reconcile"))
    # ... and groundwork refuses it unattended, before it looks anything up.
    r = w.rt(w.study(), "reconcile", "inv-x", "--mark-not-launched", "--quote", "it never ran",
             unattended=True)
    assert r.returncode == 1 and "unattended" in r.stderr.lower(), r.stderr


def test_unattended_the_capture_script_is_refused(world):
    w = world
    stages.open_case(w.ws, w.case_id, by="t", tools=w.tools())
    for name in ("capture_prom", "capture_prom.py"):
        with pytest.raises(launcher.ToolError, match="not a command Ascender runs"):
            launcher.run(w.study(), name, "--help", environ=w.environ())
    assert not any(hasattr(w.tools(), m) for m in ("script", "script_ok", "capture"))
    # The capture tool refuses on the flag, right after reading its
    # arguments. The address is a closed port on this machine, so even a
    # broken check could reach nothing.
    env = dict(w.env, ASCENDER_UNATTENDED="1")
    r = subprocess.run([sys.executable, "-m", "ascender.investigation.capture_prom",
                        "--study", str(w.study()),
                        "--capture-id", "refused", "--url", "http://127.0.0.1:1",
                        "--start", "2026-11-21T00:00:00Z", "--end", "2026-11-21T00:10:00Z"],
                       env=env, capture_output=True, text=True, stdin=subprocess.DEVNULL,
                       timeout=120)
    assert r.returncode == 1 and "unattended" in r.stderr.lower(), r.stderr
    assert not list(w.study().rglob("capture.json"))


def test_unattended_filing_an_issue_is_refused_even_with_an_inbox_go(world):
    w = world
    approved_plan(w)
    issue = w.study() / "issue.md"
    issue.write_text(f"# The picker skips pod 0 (case {w.case_id})\n")
    appr = approvals_mod.local(w.ws, w.tools())
    card = appr.ask_go(_case(w), w.study(), "issue", issue)
    iid = Path(card["item_path"]).stem
    w.answer(iid, item=iid, choice="go", code=card["short_code"], who="Avery")
    out = apply_mod.apply(w.ws, tools=w.tools(unattended=True), environ=w.environ(unattended=True),
                          out=_quiet)
    assert out["done"] == [] and "never files" in out["left"][0]
    with pytest.raises(approvals_mod.ApprovalError, match="(?i)unattended"):
        approvals_mod.local(w.ws, w.tools(unattended=True)).check_go(
            _case(w), w.study(), "issue", issue, item=iid)
    assert _kinds(w).count("go-used") == 1                  # the plan's go, nothing more


#: Phase 6: the one file that may name the GitHub CLI (filing an approved
#: issue; tests/test_phase6_actions.py pins what it runs).
GITHUB_CLI_FILE = "ascender/github.py"


def test_no_code_runs_the_github_cli():
    """No string in Ascender's code names the GitHub CLI as a program, but
    the one filing file."""
    hits = []
    for f in sorted((ROOT / "ascender").rglob("*.py")):
        if f.relative_to(ROOT).as_posix() == GITHUB_CLI_FILE:
            continue
        for node in ast.walk(ast.parse(f.read_text(encoding="utf-8"))):
            if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                    and (node.value.strip() == "gh" or node.value.startswith("gh ")):
                hits.append(f"{f.relative_to(ROOT)}:{node.lineno}")
    assert hits == []


def test_only_one_file_is_let_name_the_github_cli():
    assert GITHUB_CLI_FILE == "ascender/github.py"
    assert (ROOT / GITHUB_CLI_FILE).is_file()


def test_no_code_writes_an_inbox_answer_file(world):
    w = world
    target = inbox.answers_dir(w.ws) / "2026-11-21-blind-spot-00000000.yaml"
    with pytest.raises(inbox.InboxError, match="only the owner writes"):
        inbox._safe_target(w.ws, target)
    # Acting on answers writes the handled record beside them, never in them.
    res = planned(w)
    w.answer(res["item_id"], item=res["item_id"], choice="go",
             code=w.item(res["item_id"])["short_code"], who="Avery")
    before = sorted(p.name for p in inbox.answers_dir(w.ws).iterdir())
    apply_mod.apply(w.ws, tools=w.tools(unattended=True), environ=w.environ(unattended=True),
                    out=_quiet)
    assert sorted(p.name for p in inbox.answers_dir(w.ws).iterdir()) == before


def test_the_host_block_list_covers_answers_github_capture_and_reconcile():
    """references/host-setup.md's example block list names all four."""
    text = (ROOT / "references" / "host-setup.md").read_text(encoding="utf-8")
    block = re.search(r"```json\n(.*?)\n```", text, re.S)
    deny = json.loads(block.group(1))["permissions"]["deny"]
    joined = " ".join(deny)
    for word in ("inbox/answers", "gh ", "ascender case file", "capture_prom",
                 "reconcile"):
        assert word in joined, word
    # The capture tool is blocked however it is started: by its old file
    # name, or as a module (merge step 2).
    from fnmatch import fnmatchcase
    globs = [d[len("Bash("):-1] for d in deny if d.startswith("Bash(")]
    for cmd in ("python capture_prom.py --study s",
                "python -m ascender.investigation.capture_prom --study s",
                "python -m ascender.investigation.runtime --study s reconcile inv-1"):
        assert any(fnmatchcase(cmd, g) for g in globs), cmd


def test_the_listing_sorts_ascender_and_runtime_times_by_time():
    """Ascender writes whole seconds and the runtime microseconds; as text,
    the runtime's time would sort first within the same second."""
    times = ["2026-11-24T03:34:49.123456Z", "2026-11-24T03:34:49Z",
             "2026-11-24T03:34:48.999999Z", "2026-11-24T03:34:50Z"]
    assert sorted(times, key=apply_mod._when) == [times[2], times[1], times[0], times[3]]

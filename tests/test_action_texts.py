"""The action step's texts, header checks and day check (ascender/cases/action.py).

Each test calls a function directly on a made-up case and a scratch
workspace under tmp_path. Nothing here reads a real workspace or starts git.
"""
import json
import subprocess
from pathlib import Path

import pytest

from ascender import github
from ascender.cases import action, stages

CLUSTER = """cluster_id: c1
pools:
  - id: p1
    namespace: ns1
epps:
  - {name: p1-epp, pool: p1, role: active, since: null}
"""

FP = "0123456789abcdef0123"


def _case(**kw):
    c = {"case_id": "case-1", "title": "Picker skips   warm\npods", "pool_id": "p1",
         "namespace": "ns1", "cluster_id": "c1", "cause_label": "picker-skip",
         "verdict": {"level": "project-bug", "file": "cases/case-1/verdict.json"}}
    c.update(kw)
    return c


def _verdict(ws: Path, **kw):
    v = {"level": "project-bug", "goes_to": "llm-d developers",
         "reason": "  The picker skips warm pods.  ", "predicted_gain": "ttft p95 -10%"}
    v.update(kw)
    p = ws / "cases" / "case-1" / "verdict.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(v))
    return v


def _answer(ws: Path, doc):
    p = ws / "cases" / "case-1" / "answer.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc))
    return {"file": "cases/case-1/answer.json", "study": "studies/s-answer"}


TARGET = {"repo_name": "router", "clone": "/nowhere", "commit": "abc123"}


# --------------------------------------------------------------------------- #
# route_of, _answer_doc, _study
# --------------------------------------------------------------------------- #


def test_route_of_refuses_a_case_with_no_verdict():
    with pytest.raises(action.ActionError, match="case-1 has no verdict yet"):
        action.route_of({"case_id": "case-1"})
    with pytest.raises(action.ActionError, match="no verdict yet"):
        action.route_of({"case_id": "case-1", "verdict": {"level": "made-up"}})


def test_route_of_maps_levels():
    assert action.route_of(_case()) == "issue"
    assert action.route_of(_case(verdict={"level": "project-direction"})) == "question"
    assert action.route_of(_case(verdict={"level": "infrastructure"})) == "handoff"
    assert action.route_of(_case(verdict={"level": "nothing-to-do"})) is None


def test_answer_doc_none_without_answer_or_file(tmp_path):
    assert action._answer_doc(tmp_path, _case()) is None
    gone = {"file": "cases/case-1/answer.json", "study": "x"}
    assert action._answer_doc(tmp_path, _case(answer=gone)) is None
    a = _answer(tmp_path, {"answer": "yes"})
    assert action._answer_doc(tmp_path, _case(answer=a)) == {"answer": "yes"}


def test_study_comes_from_answer_then_stand_alone_then_case(tmp_path):
    a = {"file": "a.json", "study": "studies/from-answer"}
    assert action._study(tmp_path, _case(answer=a), {}) == tmp_path / "studies/from-answer"
    v = {"stands_alone": {"study": "studies/alone"}}
    assert action._study(tmp_path, _case(), v) == tmp_path / "studies/alone"
    c = _case(studies=[{"path": "studies/own", "slug": "own", "repo": "router"}])
    assert action._study(tmp_path, c, {"stands_alone": {}}) == tmp_path / "studies/own"


def test_study_with_no_study_refuses(tmp_path):
    with pytest.raises(stages.StageError, match="no study yet"):
        action._study(tmp_path, _case(), {})


# --------------------------------------------------------------------------- #
# Where an issue goes, and its fingerprint
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("url,want", [
    ("git@github.com:org/repo.git", "org/repo"),
    ("ssh://git@github.com/org/repo", "org/repo"),
    ("https://github.com/org/my.repo.git/", "org/my.repo"),
    ("  https://github.com/org/repo\n", "org/repo"),
    ("https://gitlab.com/org/repo", None),
    ("https://github.com/org", None),
    ("", None),
    (None, None),
])
def test_parse_origin(url, want):
    assert action.parse_origin(url) == want


def test_code_target_without_checkout_refuses(tmp_path):
    sp = tmp_path / "studies" / "s1"
    with pytest.raises(action.ActionError, match="no checkout, so no repo"):
        action.code_target(tmp_path, _case(), sp)


def test_code_target_picks_the_studys_own_checkout(tmp_path):
    sp = tmp_path / "studies" / "s1"
    c = _case(studies=[{"path": "studies/s1", "repo": "router", "checkout": "co/old"}],
              checkouts=[{"repo": "router", "path": "co/old", "clone": "cl", "commit": "old1"},
                         {"repo": "router", "path": "co/new", "clone": "cl", "commit": "new1"},
                         {"repo": "other", "path": "co/x", "clone": "cx", "commit": "x1"}])
    assert action.code_target(tmp_path, c, sp) == {
        "repo_name": "router", "clone": "cl", "commit": "old1"}


def test_code_target_falls_back_to_the_last_checkout(tmp_path):
    sp = tmp_path / "studies" / "s1"
    cos = [{"repo": "router", "path": "co/a", "clone": "cl", "commit": "a1"},
           {"repo": "router", "path": "co/b", "clone": "cl", "commit": "b1"}]
    # A study row that names no checkout of its own.
    c = _case(studies=[{"path": "studies/s1", "repo": "router"}], checkouts=cos)
    assert action.code_target(tmp_path, c, sp)["commit"] == "b1"
    # No study row at all: every checkout counts.
    assert action.code_target(tmp_path, _case(checkouts=cos), sp)["commit"] == "b1"


def test_code_target_ignores_other_repos(tmp_path):
    sp = tmp_path / "studies" / "s1"
    c = _case(studies=[{"path": "studies/s1", "repo": "router"}],
              checkouts=[{"repo": "other", "path": "co/x", "clone": "cx", "commit": "x1"}])
    with pytest.raises(action.ActionError, match="no checkout"):
        action.code_target(tmp_path, c, sp)


def test_github_repo_reads_the_clones_origin(tmp_path):
    clone = tmp_path / "clone"
    subprocess.run(["git", "init", "-q", str(clone)], check=True)
    assert action.github_repo(str(clone)) is None
    subprocess.run(["git", "-C", str(clone), "remote", "add", "origin",
                    "https://github.com/org/router.git"], check=True)
    assert action.github_repo(str(clone)) == "org/router"


def test_fingerprint_is_stable_and_ignores_repo_case():
    c = _case()
    fp = action.fingerprint("Org/Router", c, "issue")
    assert fp == action.fingerprint("org/router", c, "issue")
    assert len(fp) == 20 and all(ch in "0123456789abcdef" for ch in fp)
    assert fp != action.fingerprint("org/router", c, "question")
    assert fp != action.fingerprint("org/other", c, "issue")
    assert fp != action.fingerprint("org/router", _case(cause_label="other"), "issue")


# --------------------------------------------------------------------------- #
# Words that name this cluster
# --------------------------------------------------------------------------- #


def test_private_words_none_without_cluster_yaml(tmp_path):
    assert action.private_words(tmp_path) == []


def test_private_words_none_with_a_broken_cluster_yaml(tmp_path):
    (tmp_path / "cluster.yaml").write_text("cluster_id: [unclosed\n")
    assert action.private_words(tmp_path) == []
    (tmp_path / "cluster.yaml").write_text("pools: []\n")
    assert action.private_words(tmp_path) == []


def test_private_words_lists_cluster_pools_namespaces_and_epps(tmp_path):
    (tmp_path / "cluster.yaml").write_text(CLUSTER)
    assert action.private_words(tmp_path) == ["c1", "ns1", "p1", "p1-epp"]


def test_private_hits_match_whole_names_only(tmp_path):
    (tmp_path / "cluster.yaml").write_text(CLUSTER)
    assert action.private_hits(tmp_path, "pool p1 in ns1 is slow") == ["ns1", "p1"]
    # Part of a longer name is not a hit: p1 inside p1-epp or xp1 or p1_x.
    assert action.private_hits(tmp_path, "the p1-epp router") == ["p1-epp"]
    assert action.private_hits(tmp_path, "xp1 p1_x ns1x c1-b") == []


# --------------------------------------------------------------------------- #
# _claims and _baseline_goal
# --------------------------------------------------------------------------- #


def test_claims_of_each_shape():
    ans = {"claims": [{"text": "t"}, {"claim": "c"}, {"statement": "s"}, "plain",
                      {"z": 1, "a": 2}, 7]}
    assert action._claims(ans) == ["t", "c", "s", "plain", '{"a": 2, "z": 1}', "7"]
    assert action._claims(None) == []
    assert action._claims({"claims": None}) == []


def _goals(ws: Path, day: str, goals):
    p = ws / "snapshots" / day / "verdict" / "goals.json"
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"snapshot_id": day, "pools": {"p1": {"goals": goals}}}))


def test_baseline_goal_none_without_day_or_goal(tmp_path):
    assert action._baseline_goal(tmp_path, _case()) is None
    c = _case(baseline={"snapshot_id": "2026-01-02"})
    assert action._baseline_goal(tmp_path, c) is None
    assert action._baseline_goal(tmp_path, _case(goal={"goal_id": "g"})) is None


def test_baseline_goal_found(tmp_path):
    _goals(tmp_path, "2026-01-02", [
        {"id": "other", "target": "x", "result": "met"},
        {"id": "ttft-p95", "target": "< 2.5 s", "result": "missed", "value_text": "3.1 s"},
        {"id": "itl", "target": "< 50 ms", "result": "unknown", "why": "no data"},
        {"id": "tpot", "target": "< 9 ms", "result": "unknown"}])
    base = {"snapshot_id": "2026-01-02"}
    got = action._baseline_goal(tmp_path, _case(baseline=base, goal={"goal_id": "ttft-p95"}))
    assert got == "goal ttft-p95 (< 2.5 s) on 2026-01-02: missed, 3.1 s"
    got = action._baseline_goal(tmp_path, _case(baseline=base, goal={"goal_id": "itl"}))
    assert got.endswith("unknown, no data")
    got = action._baseline_goal(tmp_path, _case(baseline=base, goal={"goal_id": "tpot"}))
    assert got.endswith("unknown, not known")


def test_baseline_goal_missing_from_that_day(tmp_path):
    base = {"snapshot_id": "2026-01-02"}
    want = "goal ttft-p95 on 2026-01-02: not in that day's goal check"
    # No goal check that day at all.
    assert action._baseline_goal(tmp_path, _case(baseline=base,
                                                 goal={"goal_id": "ttft-p95"})) == want
    # A goal check that day, without this goal.
    _goals(tmp_path, "2026-01-02", [{"id": "itl"}])
    assert action._baseline_goal(tmp_path, _case(baseline=base,
                                                 goal={"goal_id": "ttft-p95"})) == want


# --------------------------------------------------------------------------- #
# render_handoff
# --------------------------------------------------------------------------- #


def test_render_handoff_plain(tmp_path):
    _verdict(tmp_path, level="infrastructure", goes_to="operators", predicted_gain=None)
    text = action.render_handoff(tmp_path, _case())
    assert text.startswith("# Operator hand-off: Picker skips   warm\npods")
    assert "Verdict: infrastructure, for operators." in text
    assert "## The change\n\nThe picker skips warm pods.\n" in text
    assert "Where it holds:" not in text
    assert "## Predicted gain\n\nnot given\n" in text
    assert "no machine check for this gain" in text
    assert "## Side effects to watch\n\n- none named\n" in text
    assert "--choice shipped --day YYYY-MM-DD" in text


def test_render_handoff_full(tmp_path):
    _verdict(tmp_path, conditions={"z": "last", "a": "first"},
             evidence_links=["studies/s1/notes.md"],
             side_effects_to_watch=["itl p95"],
             shares_with={"shares": [{"pool_id": "p2", "nodes": ["n1", "n2"]}],
                          "not_known": [{"pool_id": "p3", "why": "no pod list"}]})
    a = _answer(tmp_path, {"answer": " Set the weight to 2. ",
                           "claims": [{"text": "warm pods were skipped"}],
                           "repro": "replay day 2"})
    _goals(tmp_path, "2026-01-02", [{"id": "g1", "target": "< 2 s", "result": "missed",
                                     "value_text": "3 s"}])
    c = _case(answer=a, baseline={"snapshot_id": "2026-01-02"}, goal={"goal_id": "g1"})
    text = action.render_handoff(tmp_path, c)
    assert "The picker skips warm pods.\n\nSet the weight to 2.\n" in text
    # Conditions sorted by key.
    assert "Where it holds:\n\n- a: first\n- z: last\n" in text
    assert "- `studies/s1/notes.md`\n- warm pods were skipped\n" in text
    assert "- goal g1 (< 2 s) on 2026-01-02: missed, 3 s\n" in text
    assert "- How to see it again: replay day 2\n" in text
    assert "## Predicted gain\n\nttft p95 -10%\n" in text
    assert "- itl p95\n" in text and "- none named" not in text
    assert "- pool `p2` shares node(s) n1, n2: its goals are checked too" in text
    assert "- not known whether pool `p3` shares nodes: no pod list" in text


# --------------------------------------------------------------------------- #
# render_issue and parse_issue
# --------------------------------------------------------------------------- #


def test_render_issue_for_a_bug_round_trips(tmp_path):
    _verdict(tmp_path)
    text = action.render_issue(tmp_path, _case(), repo="org/router", route="issue",
                               fp=FP, target=TARGET)
    assert text.startswith("---\nrepo: org/router\nroute: issue\ncase: case-1\n---\n")
    # The title's spaces and newline fold to one space.
    assert "\n# Picker skips warm pods\n" in text
    assert "## What we saw\n\nThe picker skips warm pods.\n" in text
    assert "`router` at commit `abc123`." in text
    # No evidence at all: the list points back up.
    assert "## Evidence\n\n- see above\n" in text
    assert text.endswith(github.marker(FP) + "\n")
    doc = action.parse_issue(text)
    assert doc["repo"] == "org/router" and doc["route"] == "issue"
    assert doc["case"] == "case-1" and doc["title"] == "Picker skips warm pods"
    assert doc["fingerprint"] == FP and doc["body"].endswith("-->\n")


def test_render_issue_cuts_a_long_title(tmp_path):
    _verdict(tmp_path)
    text = action.render_issue(tmp_path, _case(title="x" * 300), repo="o/r", route="issue",
                               fp=FP, target=TARGET)
    assert action.parse_issue(text)["title"] == "x" * 200


def test_render_issue_question_with_workaround_and_evidence(tmp_path):
    _verdict(tmp_path, level="project-direction", workaround="pin the pods",
             conditions={"b": 2, "a": 1})
    a = _answer(tmp_path, {"answer": "It looks deliberate.", "claims": ["one claim"],
                           "repro": "replay day 2"})
    text = action.render_issue(tmp_path, _case(answer=a), repo="o/r", route="question",
                               fp=FP, target=TARGET)
    assert "\n# Question: Picker skips warm pods\n" in text
    assert "We are not asking for a change yet" in text
    assert "## The question\n\nThe picker skips warm pods.\n\nIt looks deliberate.\n" in text
    assert ("## Evidence\n\n- one claim\n- How to see it again: replay day 2\n"
            "- a: 1\n- b: 2\n- A workaround is in use on our side.\n") in text
    assert "- see above" not in text


def test_render_issue_refuses_a_bad_fingerprint(tmp_path):
    _verdict(tmp_path)
    with pytest.raises(github.NotAllowed):
        action.render_issue(tmp_path, _case(), repo="o/r", route="issue", fp="XYZ",
                            target=TARGET)


def test_parse_issue_needs_its_header():
    with pytest.raises(action.ActionError, match="must start with its header"):
        action.parse_issue("# title\nbody\n")


def test_parse_issue_refuses_an_unclosed_header():
    with pytest.raises(action.ActionError, match="the header is not closed"):
        action.parse_issue("---\nrepo: o/r\nroute: issue\n# title\nbody\n")


@pytest.mark.parametrize("after", ["# \nbody\n", "#   \nbody\n", "title\nbody\n", "\n\n"])
def test_parse_issue_refuses_an_empty_or_missing_title(after):
    with pytest.raises(action.ActionError, match="the title"):
        action.parse_issue("---\nrepo: o/r\n---\n" + after)


def test_parse_issue_without_marker_or_fields():
    doc = action.parse_issue("---\n---\n\n# T\n\nbody text\n")
    assert doc == {"repo": "", "route": None, "case": None, "title": "T",
                   "body": "body text\n", "fingerprint": None}


# --------------------------------------------------------------------------- #
# show_lines
# --------------------------------------------------------------------------- #


def _shown(**kw):
    s = {"repo": "o/r", "title": "T", "body": "the body\n\n",
         "commands": [["gh", "issue", "create", "--title", "two words", "--body", ""]]}
    s.update(kw)
    return s


def test_show_lines_plain():
    assert action.show_lines(_shown()) == [
        "Repo: o/r", "Title: T", "----- body -----", "the body",
        "----- end of body -----", "After the owner's go, filing runs:",
        '  gh issue create --title "two words" --body ""']


def test_show_lines_with_both_warnings():
    out = action.show_lines(_shown(names_this_cluster=["c1", "p1"], changed_since_card=True))
    assert ("Check: the text names this cluster (c1, p1). Edit the draft unless you mean "
            "to share these names.") in out
    assert any(x.startswith("The draft changed since its card was made") for x in out)
    assert out.index("----- end of body -----") < out.index(
        "After the owner's go, filing runs:")


# --------------------------------------------------------------------------- #
# parse_day
# --------------------------------------------------------------------------- #


def test_parse_day_takes_a_real_day():
    assert action.parse_day(" 2026-02-28 ") == "2026-02-28"
    assert action.parse_day("2028-02-29") == "2028-02-29"


@pytest.mark.parametrize("day", [None, "", "2026-2-1", "yesterday", "2026-02-28T00:00"])
def test_parse_day_needs_the_form(day):
    with pytest.raises(action.ActionError, match=r"give the day it shipped \(YYYY-MM-DD\)"):
        action.parse_day(day)


@pytest.mark.parametrize("day", ["2026-02-30", "2026-13-01", "2027-02-29", "2026-00-10"])
def test_parse_day_refuses_a_day_that_does_not_exist(day):
    with pytest.raises(action.ActionError, match=f"'{day}' is not a day"):
        action.parse_day(day)

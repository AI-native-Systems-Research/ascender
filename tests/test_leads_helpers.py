"""The leads list's small helpers and refusals (ascender/cases/leads.py):
the shape checks on one lead and on `kinds_ruled_out` and `checked`, the
evidence check's refusals, the ways one citation is spelled, the reads of
a broken leads.json, and the plain-words lines.

In-process, on made-up leads and files under tmp_path. No git, no network.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest

from ascender.cases import leads, store

CID = "elm-1"


def good(**kw):
    lead = {"id": 1, "look": "the router's spread", "shows": "an uneven split",
            "uses": "saved router series", "cost": "saved-data", "likely": "high",
            "saw": "one server is slower", "kind": "router"}
    lead.update(kw)
    return lead


def one(x, n=1):
    problems: list[str] = []
    return leads._one(x, n, problems), problems


# --------------------------------------------------------------------------- #
# One lead's shape
# --------------------------------------------------------------------------- #


def test_good_lead_has_no_problem_and_defaults_to_open():
    lead, problems = one(good())
    assert problems == []
    assert lead["state"] == "open" and lead["evidence"] == []


def test_missing_fields_are_named():
    _, problems = one({"id": 4, "look": "the nodes"})
    assert problems == ["lead 4 (the nodes) has no shows, uses, cost, likely, saw, kind"]


@pytest.mark.parametrize("field,word", [("cost", "cost"), ("likely", "likely"),
                                        ("kind", "kind")])
def test_unknown_choice_is_refused(field, word):
    _, problems = one(good(**{field: "lots"}))
    assert len(problems) == 1 and problems[0].startswith(f"lead 1 (the router's spread): "
                                                         f"{word} is one of ")


def test_unknown_state_and_no_why():
    _, problems = one(good(state="maybe"))
    assert "lead 1 (the router's spread): state is one of " + ", ".join(leads.STATES) \
        in problems
    assert "lead 1 (the router's spread) is maybe: say why (\"why\")" in problems


def test_closed_lead_needs_why():
    _, problems = one(good(state="set-aside"))
    assert problems == ["lead 1 (the router's spread) is set aside: say why (\"why\")"]
    lead, problems = one(good(state="set-aside", why="  nothing   either way "))
    assert problems == [] and lead["why"] == "nothing either way"


def test_evidence_not_a_list_is_a_problem_not_a_raise():
    lead, problems = one(good(evidence="checks/1.json"))
    assert lead["evidence"] == []
    assert problems == ["lead 1 (the router's spread): \"evidence\" is a list of "
                        "{\"file\": ..., \"value\": ...}"]


def test_blocked_needs_a_known_reason():
    lead, problems = one(good(state="blocked", why="w", blocked="later"))
    assert lead["blocked"] == "later"
    assert problems[0].startswith("lead 1 (the router's spread) is blocked: say why with "
                                  "\"blocked\", one of day-not-saved")


def test_day_not_saved_needs_real_days():
    lead, problems = one(good(state="blocked", why="w", blocked="day-not-saved",
                              days="2026-02-30"))
    assert lead["days"] == ["2026-02-30"]
    assert problems == ["lead 1 (the router's spread) waits for a day: give \"days\" as "
                        "YYYY-MM-DD (not 2026-02-30)"]
    _, problems = one(good(state="blocked", why="w", blocked="day-not-saved"))
    assert problems == ["lead 1 (the router's spread) waits for a day: give \"days\" as "
                        "YYYY-MM-DD"]
    lead, problems = one(good(state="blocked", why="w", blocked="day-not-saved",
                              days=["2026-03-01", " 2026-03-01 ", ""]))
    assert problems == [] and lead["days"] == ["2026-03-01"]


def test_needs_setup_checks_need_and_token_env():
    lead, problems = one(good(state="blocked", why="w", blocked="needs-setup",
                              need="log-read", token_env="MADEUP_KEY", seen="  a  401 "))
    assert lead["need"] == "log-read" and lead["token_env"] == "MADEUP_KEY"
    assert lead["seen"] == "a 401"
    assert problems == ["lead 1 (the router's spread): \"token_env\" is for a lead that "
                        "needs capture only"]
    _, problems = one(good(state="blocked", why="w", blocked="needs-setup", need="sudo"))
    assert problems == ["lead 1 (the router's spread) needs a setup fix: say which with "
                        "\"need\", one of capture, log-read, code-fetch"]
    lead, problems = one(good(state="blocked", why="w", blocked="needs-setup",
                              need="capture", token_env="MADEUP_KEY"))
    assert problems == [] and "seen" not in lead


@pytest.mark.parametrize("mod", ["/abs/pkg", "~/pkg", "pkg\\router", "pkg/../x", "./pkg",
                                 "pkg/*.go", "pkg/[ab]"])
def test_module_must_be_one_slash_path_in_the_checkout(mod):
    _, problems = one(good(module=mod))
    assert len(problems) == 1 and "\"module\" is one folder or file" in problems[0]


def test_exit_fields_and_owner_are_kept():
    lead, problems = one(good(setting=" max_batch ", value=8, module="pkg/router",
                              look_for="the split", owner={"mark": "pin"}))
    assert problems == []
    assert (lead["setting"], lead["value"], lead["module"], lead["look_for"]) == \
        ("max_batch", "8", "pkg/router", "the split")
    assert lead["owner_given"] == {"mark": "pin"}


def test_name_uses_position_when_no_id():
    x = good(cost="lots")
    del x["id"]
    _, problems = one(x, n=3)
    assert problems[0].startswith("lead 3 (the router's spread): cost")


# --------------------------------------------------------------------------- #
# Small parsers
# --------------------------------------------------------------------------- #


def test_evidence_parser():
    assert leads._evidence(None) == []
    assert leads._evidence({"file": "a", "value": 1, "what": "  the  p99 "}) == \
        [{"file": "a", "value": 1, "what": "the p99"}]
    assert leads._evidence(["nope", {"file": "b"}]) == \
        [{"file": None, "value": None, "bad": True}, {"file": "b", "value": None}]
    with pytest.raises(leads.LeadsError):
        leads._evidence(3)


@pytest.mark.parametrize("v,want", [(True, True), (2, 2.0), (1.5, 1.5), (" 1.02 ", 1.02),
                                    ("  two  words ", "two words"), ("inf", "inf"),
                                    ("nan", "nan"), (None, None)])
def test_value_key(v, want):
    got = leads._value_key(v)
    assert got == want and type(got) is type(want)


@pytest.mark.parametrize("v,want", [(True, None), (0, None), (-1, None), (3, 3),
                                    (" 7 ", 7), ("0", None), ("x", None), (2.0, None)])
def test_lead_number(v, want):
    assert leads.lead_number(v) == want


def test_days_and_is_day():
    assert leads._days("2026-01-02") == ["2026-01-02"]
    assert leads._days(None) == []
    assert leads._is_day("2026-01-02")
    assert not leads._is_day("2026-1-2")
    assert not leads._is_day("soon")


def test_look_key_and_raw_key():
    assert leads._look_key("The router's  spread.") == "router s spread"
    assert leads._raw_key({"file": "./a/b.json", "value": "1.0"}) == json.dumps(["a/b.json",
                                                                                1.0])
    assert leads._raw_key({"file": "", "value": 1}) == json.dumps(["", 1.0])


def test_file_key_spellings(tmp_path):
    top = tmp_path / "ws"
    study = top / "cases" / "s"
    study.mkdir(parents=True)
    assert leads._file_key({"file": None}) == "None"
    rel = leads._file_key({"file": "./checks/1.json"}, top, study)
    full = leads._file_key({"file": str(study / "checks" / "1.json")}, top)
    assert rel == full == "cases/s/checks/1.json"
    # Its own recorded root, from the workspace.
    assert leads._file_key({"file": "checks/1.json", "root": "cases/s"}, top) == rel
    # Outside the workspace: the full path.
    out = tmp_path / "elsewhere.json"
    assert leads._file_key({"file": str(out)}, top) == str(out.resolve())
    # No base and relative: as spelled, tidied.
    assert leads._file_key({"file": "a//b/./c"}) == "a/b/c"


def test_base(tmp_path):
    assert leads._base({}, tmp_path, Path("/d")) == Path("/d")
    assert leads._base({"root": " "}, tmp_path, None) is None
    assert leads._base({"root": "/abs"}, tmp_path, None) == Path("/abs")
    assert leads._base({"root": "cases/s"}, tmp_path, None) == tmp_path / "cases/s"
    assert leads._base({"root": "cases/s"}, None, None) == Path("cases/s")


def test_files_cited_reads_leads_and_kinds(tmp_path):
    doc = {"leads": [{"cited": [{"file": "a.json"}], "evidence": [{"file": "b.json"},
                                                                 {"file": 3}, "x"]},
                     "not a lead"],
           "kinds_ruled_out": [{"evidence": [{"file": "c.json"}, "y"]}, "z"]}
    assert leads.files_cited(doc) == {"a.json", "b.json", "c.json"}
    assert leads.files_cited(None) == set()


def test_kinds_ruled_out_shape():
    problems: list[str] = []
    assert leads._kinds_ruled_out(None, problems) == [] and problems == []
    assert leads._kinds_ruled_out("traffic", problems) == []
    assert problems == ["\"kinds_ruled_out\" is a list of {kind, why, evidence}"]
    problems = []
    out = leads._kinds_ruled_out(["x", {"kind": "weather"}, {"kind": "traffic",
                                                             "evidence": 5}], problems)
    assert len(out) == 2
    assert problems[0] == "kinds_ruled_out 1 is not an object"
    assert problems[1].startswith("kinds_ruled_out 2: kind is one of traffic")
    assert "kinds_ruled_out 2 (weather): say which fact ruled it out (\"why\")" in problems
    assert any(p.startswith("kinds_ruled_out 2 (weather): cite the file") for p in problems)
    assert "kinds_ruled_out 3: \"evidence\" is a list of {\"file\": ..., \"value\": ...}" \
        in problems
    problems = []
    leads._kinds_ruled_out([{}], problems)
    assert "kinds_ruled_out 1 (no kind): say which fact ruled it out (\"why\")" in problems


def test_checked_shape():
    problems: list[str] = []
    assert leads._checked("x", problems) == []
    assert problems == ["\"checked\" is a list of {look, found}"]
    problems = []
    out = leads._checked([{"look": "a", "found": "b"}, "x", {"look": "c"}], problems)
    assert out == [{"look": "a", "found": "b"}, {"look": "", "found": ""},
                   {"look": "c", "found": ""}]
    assert problems == ["checked 2 needs \"look\" and \"found\"",
                        "checked 3 needs \"look\" and \"found\""]


# --------------------------------------------------------------------------- #
# The evidence check
# --------------------------------------------------------------------------- #


@pytest.fixture
def root(tmp_path):
    r = tmp_path / "study"
    (r / "checks").mkdir(parents=True)
    (r / "checks" / "1.json").write_text('{"p99": 4100.5}\n', encoding="utf-8")
    return r


@pytest.mark.parametrize("item,want", [
    ("x", "evidence is {\"file\": ..., \"value\": ...}"),
    ({"value": 1}, "evidence needs \"file\": the file that holds it"),
    ({"file": "  ", "value": 1}, "evidence needs \"file\": the file that holds it"),
    ({"file": "checks/1.json"}, "checks/1.json: \"value\" is a number or a text found in the "
                                "file"),
    ({"file": "checks/1.json", "value": True}, "checks/1.json: \"value\" is a number or a "
                                               "text found in the file"),
    ({"file": "checks/1.json", "value": 7}, "checks/1.json does not hold the value 7"),
])
def test_evidence_problem_refusals(root, item, want):
    assert leads.evidence_problem(item, root) == want


def test_evidence_problem_file_not_there_and_not_a_file(root):
    assert leads.evidence_problem({"file": "checks/2.json", "value": 1}, root) == \
        f"checks/2.json: the file is not there ({root / 'checks' / '2.json'})"
    assert leads.evidence_problem({"file": "checks", "value": 1}, root) == \
        f"checks: not a file ({root / 'checks'})"


def test_evidence_problem_passes(root):
    assert leads.evidence_problem({"file": "checks/1.json", "value": 4100.5}, root) is None
    assert leads.evidence_problem({"file": "checks/1.json", "value": "p99"}, root) is None


def test_kind_ruled_out_problem(tmp_path, root):
    ws = tmp_path
    assert leads.kind_ruled_out_problem("x", ws, root) == "the entry is not an object"
    assert leads.kind_ruled_out_problem({"why": " "}, ws, root) == \
        "it does not say which fact ruled it out (\"why\")"
    assert leads.kind_ruled_out_problem({"why": "w", "evidence": []}, ws, root) == \
        "it cites no file (\"evidence\")"
    assert leads.kind_ruled_out_problem({"why": "w", "evidence": {"file": "a"}}, ws, root) \
        == "it cites no file (\"evidence\")"
    assert leads.kind_ruled_out_problem({"why": "w", "evidence": ["a"]}, ws, root) == \
        "evidence is {\"file\": ..., \"value\": ...}"
    ev = {"file": "checks/1.json", "value": 4100.5}
    assert leads.kind_ruled_out_problem({"why": "w", "evidence": [ev]}, ws, root) is None
    # Read from its own recorded root, not the default.
    other = tmp_path / "other"
    other.mkdir()
    assert leads.kind_ruled_out_problem({"why": "w", "evidence": [ev]}, ws, other) \
        .startswith("checks/1.json: the file is not there")
    assert leads.kind_ruled_out_problem(
        {"why": "w", "evidence": [dict(ev, root="study")]}, ws, other) is None


# --------------------------------------------------------------------------- #
# Reading leads.json
# --------------------------------------------------------------------------- #


def put(ws: Path, text: str) -> Path:
    p = leads.leads_path(ws, CID)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


@pytest.mark.parametrize("text", ["{not json", "[1, 2]", '{"leads": "x"}'])
def test_read_gives_none_for_a_broken_file(tmp_path, text):
    put(tmp_path, text)
    assert leads.read(tmp_path, CID) is None


def test_read_drops_leads_that_are_not_objects(tmp_path):
    put(tmp_path, json.dumps({"version": 2, "leads": [good(), "x", 3]}))
    doc = leads.read(tmp_path, CID)
    assert doc["version"] == 2 and doc["leads"] == [good()]


def test_read_gives_none_when_the_case_dir_cannot_be_named(tmp_path, monkeypatch):
    def boom(ws, cid):
        raise store.CaseError("bad id")
    monkeypatch.setattr(store, "case_dir", boom)
    assert leads.read(tmp_path, CID) is None


@pytest.mark.parametrize("text", ["[1]", '{"leads": {}}', '{"leads": ["x"]}'])
def test_last_version_refuses_a_file_that_is_not_a_list(tmp_path, text):
    put(tmp_path, text)
    with pytest.raises(leads.LeadsError, match="is not a leads list"):
        leads.last_version(tmp_path, CID)
    assert leads.list_problem(tmp_path, CID).startswith(
        f"cases/{CID}/leads.json is not a leads list")


def test_load_file_refusals(tmp_path):
    p = tmp_path / "l.json"
    with pytest.raises(leads.LeadsError, match="can't read"):
        leads.load_file(p)
    p.write_text("[1]", encoding="utf-8")
    with pytest.raises(leads.LeadsError, match="give a JSON object"):
        leads.load_file(p)
    p.write_text('{"leads": []}', encoding="utf-8")
    assert leads.load_file(p) == {"leads": []}


# --------------------------------------------------------------------------- #
# Plain words
# --------------------------------------------------------------------------- #


def test_state_words_blocked():
    assert leads.state_words({"state": "open"}) == "open"
    assert leads.state_words({"state": "odd"}) == "odd"
    assert leads.state_words({"state": "blocked", "blocked": "day-not-saved",
                              "days": ["2026-01-02"]}) == \
        "blocked (a day it needs is not saved yet: 2026-01-02)"
    assert leads.state_words({"state": "blocked", "blocked": "needs-setup",
                              "need": "capture"}) == \
        "blocked (it needs a setup fix first: capture)"


def test_lead_line_extras():
    line = leads.lead_line(2, good(state="ruled-out", why="flat", setting="max_batch",
                                   module="pkg/router",
                                   evidence=[{"file": "checks/1.json"}, {"file": None}],
                                   owner={"mark": "veto", "who": "Avery"}))
    assert line.startswith("2. Lead 1: the router's spread.")
    assert "Now: ruled out, because flat." in line
    assert " The setting it would change: max_batch." in line
    assert " Where in the code: pkg/router." in line
    assert " It cites: checks/1.json." in line
    assert line.endswith(" Vetoed by Avery: Ascender does not run it.")
    line = leads.lead_line(1, good(setting="max_batch", value="8", module="pkg",
                                   look_for="the split", cost="odd",
                                   owner={"mark": "pin", "who": "Avery"}))
    assert "to 8." in line and "looking for the split." in line and "Cost: odd." in line
    assert line.endswith(" Pinned to the top by Avery.")


def test_render_leads_with_none_open():
    assert leads.render_leads(None) == ""
    assert leads.render_leads({"leads": []}) == ""
    text = leads.render_leads({
        "checked": [{"look": "the GPUs", "found": "all the same"}],
        "leads": [good(state="ruled-out", why="flat")],
        "kinds_ruled_out": [{"kind": "hardware", "why": "same GPUs"}]})
    assert "## What Ascender already checked\n\n- the GPUs: all the same" in text
    assert "## Ascender's leads (1, 0 open)" in text
    assert "No lead is open now." in text
    assert text.endswith("Ruled out as a kind of cause: the servers' hardware (GPUs, nodes), "
                         "because same GPUs.")


def test_summary_words():
    assert leads.summary_words(None) == ""
    s = {"count": 1, "counts": {"open": 0, "ruled-out": 1}, "top": None}
    assert leads.summary_words(s) == "1 lead (1 ruled out); none is open"
    s = {"count": 2, "counts": {"open": 2}, "top": {"id": 3, "look": "the node",
                                                     "pinned": True}}
    assert leads.summary_words(s) == "2 leads (2 open); next: lead 3, the node (pinned by you)"


@pytest.mark.parametrize("c,want", [
    ({"lead": 1, "look": "a", "added": True, "to": "open", "rank_to": 2},
     "Lead 1 (a) was added as open at 2."),
    ({"lead": 1, "look": "a", "rank_from": 1, "rank_to": 3},
     "Lead 1 (a) moved down from 1 to 3."),
    ({"lead": 1, "look": "a", "rank_from": 3, "rank_to": 1, "from": "open",
      "to": "blocked", "blocked": "needs-go"},
     "Lead 1 (a) moved up from 3 to 1; it went from open to blocked (it needs your go)."),
    ({"lead": 1, "look": "a", "mark_to": "veto"}, "Lead 1 (a) was vetoed."),
    ({"lead": 1, "look": "a", "mark_from": "pin"}, "Lead 1 (a) was unmarked."),
    ({"lead": 1, "look": "a", "mark_to": "pin", "evidence": ["x.json"]},
     "Lead 1 (a) was pinned; it cites x.json."),
    ({"lead": 1, "look": "a", "edited": True, "why": "clearer"},
     "Lead 1 (a) was reworded, because clearer."),
])
def test_change_line(c, want):
    assert leads.change_line(c) == want

"""ascender/github.py: each refusal and each failure answer, one at a time.

tests/test_phase6_actions.py runs the happy path through a stand-in `gh`.
These tests pin what is left: the shapes `check` refuses, and what
`find_marked` and `create` say when the GitHub CLI answers badly. No
program starts here: `github.run` is swapped for a function that returns
a made-up answer.
"""
from __future__ import annotations

import json
import subprocess

import pytest

from ascender import github

FP = "0123456789abcdef0123"
REPO = "org/router"


def _answer(monkeypatch, *, code=0, out="", err=""):
    calls = []

    def fake_run(args, *, environ=None):
        calls.append(list(args))
        return subprocess.CompletedProcess(args, code, stdout=out, stderr=err)

    monkeypatch.setattr(github, "run", fake_run)
    return calls


# --- marker and check ---

@pytest.mark.parametrize("fp", ["", "0123", "0123456789ABCDEF0123", "g" * 20, "0" * 65])
def test_marker_refuses_a_fingerprint_that_is_not_12_to_64_lowercase_hex(fp):
    with pytest.raises(github.NotAllowed, match="12 to 64"):
        github.marker(fp)


def test_marker_wraps_a_good_fingerprint():
    assert github.marker(FP) == f"<!-- ascender-fingerprint: {FP} -->"


def test_check_accepts_exactly_the_search_it_builds():
    args = github.search_args(REPO, FP)
    assert github.check(args) == args


@pytest.mark.parametrize("i,value", [
    (4, "--limit"),           # a flag in the wrong place
    (5, "open"),              # --state open would miss closed issues
    (9, "number,url"),        # other fields
    (11, "500"),              # other limit
])
def test_check_refuses_a_search_with_one_word_changed(i, value):
    args = github.search_args(REPO, FP)
    args[i] = value
    with pytest.raises(github.NotAllowed, match="only the fingerprint search"):
        github.check(args)


def test_check_refuses_a_search_with_an_extra_word():
    with pytest.raises(github.NotAllowed, match="only the fingerprint search"):
        github.check(github.search_args(REPO, FP) + ["--web"])


@pytest.mark.parametrize("search", [f"{FP} in:title", f"{FP}", f"{FP} in:body extra"])
def test_check_refuses_a_search_that_is_not_fingerprint_in_body(search):
    args = github.search_args(REPO, FP)
    args[7] = search
    with pytest.raises(github.NotAllowed, match="in:body"):
        github.check(args)


def test_check_accepts_exactly_the_create_it_builds(tmp_path):
    body = tmp_path / "body.md"
    body.write_text("made-up body\n")
    args = github.create_args(REPO, "A one-line title", body)
    assert github.check(args) == args


@pytest.mark.parametrize("args", [
    ["issue", "create", "--repo", REPO, "--title", "t"],
    ["issue", "create", "--repo", REPO, "--title", "t", "--body", "b"],
    ["issue", "create", "--title", "t", "--repo", REPO, "--body-file", "f"],
    ["issue", "create", "--repo", REPO, "--label", "t", "--body-file", "f"],
    ["issue", "create", "--repo", REPO, "--title", "t", "--body-file", "f", "--web"],
])
def test_check_refuses_a_create_of_any_other_shape(args):
    with pytest.raises(github.NotAllowed, match="only --repo R --title T --body-file F"):
        github.check(args)


@pytest.mark.parametrize("title", ["", "   ", "x" * 257])
def test_check_refuses_an_empty_or_too_long_title(tmp_path, title):
    body = tmp_path / "body.md"
    body.write_text("b")
    with pytest.raises(github.NotAllowed, match="1 to 256"):
        github.check(github.create_args(REPO, title, body))


def test_check_takes_a_title_of_exactly_256_characters(tmp_path):
    body = tmp_path / "body.md"
    body.write_text("b")
    assert github.check(github.create_args(REPO, "x" * 256, body))


def test_check_refuses_a_body_file_that_is_missing_or_a_folder(tmp_path):
    for where in (tmp_path / "missing.md", tmp_path):
        with pytest.raises(github.NotAllowed, match="not a file"):
            github.check(github.create_args(REPO, "t", where))


@pytest.mark.parametrize("repo", ["router", "org/router/extra", "-org/router", "org/a..b"])
def test_create_args_refuses_a_repo_that_is_not_owner_slash_name(tmp_path, repo):
    with pytest.raises(github.NotAllowed, match="OWNER/NAME"):
        github.create_args(repo, "t", tmp_path / "b.md")


# --- find_marked ---

def test_find_marked_keeps_only_issues_whose_body_holds_the_exact_marker(monkeypatch):
    rows = [
        {"number": 1, "url": "u1", "title": "t1", "body": "x " + github.marker(FP)},
        {"number": 2, "url": "u2", "title": "t2", "body": f"mentions {FP} but no marker"},
        {"number": 3, "url": "u3", "title": "t3", "body": None},
        "not a mapping",
    ]
    calls = _answer(monkeypatch, out=json.dumps(rows))
    assert github.find_marked(REPO, FP) == [{"number": 1, "url": "u1", "title": "t1"}]
    assert calls == [github.search_args(REPO, FP)]


def test_find_marked_reads_no_output_as_no_issues(monkeypatch):
    _answer(monkeypatch, out="")
    assert github.find_marked(REPO, FP) == []


@pytest.mark.parametrize("err,out,shown", [
    ("HTTP 502: made-up failure\n", "", "HTTP 502"),
    ("", "made-up message on stdout\n", "made-up message on stdout"),
])
def test_find_marked_raises_when_the_search_fails(monkeypatch, err, out, shown):
    _answer(monkeypatch, code=1, out=out, err=err)
    with pytest.raises(github.GitHubError, match="can't tell whether") as e:
        github.find_marked(REPO, FP)
    assert shown in str(e.value)


def test_find_marked_raises_when_the_search_gives_no_json(monkeypatch):
    _answer(monkeypatch, out="not json")
    with pytest.raises(github.GitHubError, match="no JSON"):
        github.find_marked(REPO, FP)


@pytest.mark.parametrize("out", ['{"number": 1}', '"text"', "7"])
def test_find_marked_raises_when_the_search_gives_no_list(monkeypatch, out):
    _answer(monkeypatch, out=out)
    with pytest.raises(github.GitHubError, match="no list"):
        github.find_marked(REPO, FP)


# --- create ---

def test_create_takes_the_url_and_number_from_the_output(monkeypatch, tmp_path):
    _answer(monkeypatch, out="Creating issue\nhttps://github.com/org/router/issues/42\n")
    assert github.create(REPO, "t", tmp_path / "b.md") == {
        "url": "https://github.com/org/router/issues/42", "number": 42}


def test_create_gives_no_number_when_the_url_has_none(monkeypatch, tmp_path):
    _answer(monkeypatch, out="https://github.com/org/router/pull/7\n")
    assert github.create(REPO, "t", tmp_path / "b.md") == {
        "url": "https://github.com/org/router/pull/7", "number": None}


@pytest.mark.parametrize("err,out,shown", [
    ("HTTP 502: made-up failure\n", "", "HTTP 502"),
    ("", "made-up message on stdout\n", "made-up message on stdout"),
])
def test_create_raises_when_gh_fails(monkeypatch, tmp_path, err, out, shown):
    _answer(monkeypatch, code=1, out=out, err=err)
    with pytest.raises(github.GitHubError, match="gh issue create failed") as e:
        github.create(REPO, "t", tmp_path / "b.md")
    assert shown in str(e.value)


@pytest.mark.parametrize("out", ["", "created, but no link\n", "http://github.com/org/router/issues/1"])
def test_create_raises_when_gh_gives_no_issue_url(monkeypatch, tmp_path, out):
    _answer(monkeypatch, out=out)
    with pytest.raises(github.GitHubError, match="no issue URL"):
        github.create(REPO, "t", tmp_path / "b.md")

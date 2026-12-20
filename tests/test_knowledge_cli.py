"""The `ascender knowledge` command (check, draft, approve, reject) and the
front matter and path checks under it. All on scratch workspaces with
made-up names; the owner's answers are test stand-ins."""
from __future__ import annotations

import io
import json

import pytest

from ascender import cli, knowledge

CLUSTER = """cluster_id: c1
pools:
  - id: p1
    namespace: ns1
    inference_pool: p1-pool
"""


@pytest.fixture
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv("ASCENDER_UNATTENDED", raising=False)
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(CLUSTER)
    return w


def _run(ws, *args):
    return cli.main(["knowledge", *args, "--workspace", str(ws)])


def _draft_args(slug="a", *extra):
    return ["draft", "--folder", "generic", "--slug", slug, "--title", "A fact",
            "--type", "gotcha", "--source", "test", "--author", "agent-x", *extra]


# --------------------------------------------------------------------------- #
# Front matter and paths
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("text,want", [
    ("title: x\n", "no front matter"),
    ("---\ntitle: x\n", "not closed with ---"),
    ("---\ntitle: [x\n---\nbody\n", "not YAML"),
    ("---\n- a\n- b\n---\nbody\n", "not a mapping"),
])
def test_split_says_what_is_wrong_with_the_front_matter(text, want):
    meta, _body, problem = knowledge.split(text)
    assert meta is None
    assert want in problem


def test_split_reads_an_empty_front_matter_as_no_fields():
    assert knowledge.split("---\n---\nbody\n") == ({}, "body\n", None)


@pytest.mark.parametrize("rel,want", [
    ("cluster.yaml", "is not under knowledge/"),
    ("knowledge/other/a.md", "a fact is knowledge/generic/<slug>.md"),
    ("knowledge/generic/a.txt", "a fact is knowledge/generic/<slug>.md"),
    ("knowledge/generic/deep/a.md", "a fact is knowledge/generic/<slug>.md"),
])
def test_path_of_refuses_anything_but_a_fact_file(ws, rel, want):
    with pytest.raises(knowledge.KnowledgeError, match=want):
        knowledge.path_of(ws, rel)


def test_path_of_refuses_a_symlinked_fact(ws):
    (ws / "knowledge" / "generic").mkdir(parents=True)
    target = ws / "knowledge" / "generic" / "real.md"
    target.write_text("x")
    (ws / "knowledge" / "generic" / "link.md").symlink_to(target)
    with pytest.raises(knowledge.KnowledgeError, match="is a symlink; refused"):
        knowledge.path_of(ws, "knowledge/generic/link.md")


def test_cluster_id_needs_one(tmp_path):
    (tmp_path / "cluster.yaml").write_text("pools: []\n")
    with pytest.raises(knowledge.KnowledgeError, match="no cluster_id"):
        knowledge.cluster_id(tmp_path)


def test_no_cluster_yaml_means_no_watched_names(tmp_path):
    assert knowledge.watched_names(tmp_path) == []


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def test_check_on_an_empty_workspace_says_so_and_passes(ws, capsys):
    assert _run(ws, "check") == 0
    assert "0 fact(s); 0 given to agents; 0 draft(s); 0 fail the check." in \
        capsys.readouterr().out


def test_draft_from_a_body_file_then_check_lists_it_as_a_draft(ws, tmp_path, capsys):
    body = tmp_path / "body.md"
    body.write_text("The body.")
    assert _run(ws, *_draft_args("a", "--body-file", str(body), "--tag", "generic",
                                 "--cond", "pd = on")) == 0
    out = capsys.readouterr().out
    assert out.startswith("knowledge/generic/a.md: draft (written); the owner's item: ")
    text = (ws / "knowledge" / "generic" / "a.md").read_text()
    assert "state: draft" in text and "The body." in text

    # The same draft again changes nothing.
    assert _run(ws, *_draft_args("a", "--body-file", str(body), "--tag", "generic",
                                 "--cond", "pd = on")) == 0
    assert "draft (unchanged)" in capsys.readouterr().out

    assert _run(ws, "check", "--json") == 0
    doc = json.loads(capsys.readouterr().out)
    assert doc["facts"] == 1 and doc["given"] == 0
    assert doc["drafts"] == ["knowledge/generic/a.md"]


def test_draft_reads_the_body_from_stdin(ws, monkeypatch, capsys):
    monkeypatch.setattr("sys.stdin", io.StringIO("From stdin."))
    assert _run(ws, *_draft_args("b")) == 0
    capsys.readouterr()
    assert "From stdin." in (ws / "knowledge" / "generic" / "b.md").read_text()


def test_a_cond_without_a_key_stops_the_draft(ws, tmp_path, capsys):
    body = tmp_path / "body.md"
    body.write_text("The body.")
    assert _run(ws, *_draft_args("a", "--body-file", str(body), "--cond", "novalue")) == 1
    assert "STOPPED: 'novalue': give KEY=VALUE" in capsys.readouterr().out
    assert _run(ws, *_draft_args("a", "--body-file", str(body), "--cond", "=x")) == 1
    assert "STOPPED: '=x': give KEY=VALUE" in capsys.readouterr().out
    assert not (ws / "knowledge" / "generic" / "a.md").exists()


def test_approve_by_digest_makes_the_fact_given(ws, capsys):
    res = knowledge.draft(ws, folder="generic", slug="a", title="A", type_="gotcha",
                          body="The body.", source="test", author="agent-x", by="agent-x",
                          tags=("generic",))
    assert _run(ws, "approve", res["path"], "--digest", res["sha256"][:12],
                "--who", "Avery") == 0
    assert capsys.readouterr().out.strip() == "knowledge/generic/a.md: approved"
    assert _run(ws, "check") == 0
    assert "1 fact(s); 1 given to agents; 0 draft(s)" in capsys.readouterr().out


def test_reject_by_digest_deprecates_the_draft(ws, capsys):
    res = knowledge.draft(ws, folder="generic", slug="a", title="A", type_="gotcha",
                          body="The body.", source="test", author="agent-x", by="agent-x")
    assert _run(ws, "reject", res["path"], "--digest", res["sha256"], "--who", "Avery",
                "--note", "not true here") == 0
    assert capsys.readouterr().out.strip() == "knowledge/generic/a.md: deprecated"


def test_approve_of_a_missing_fact_stops(ws, capsys):
    assert _run(ws, "approve", "knowledge/generic/none.md", "--digest", "0" * 12,
                "--who", "Avery") == 1
    assert "STOPPED: no fact knowledge/generic/none.md" in capsys.readouterr().out


def test_approve_in_an_unattended_session_is_refused(ws, monkeypatch, capsys):
    res = knowledge.draft(ws, folder="generic", slug="a", title="A", type_="gotcha",
                          body="The body.", source="test", author="agent-x", by="agent-x")
    monkeypatch.setenv("ASCENDER_UNATTENDED", "1")
    assert _run(ws, "approve", res["path"], "--digest", res["sha256"],
                "--who", "Avery") == 2
    assert capsys.readouterr().out.startswith("REFUSED: ")
    assert "state: draft" in (ws / res["path"]).read_text()


def test_check_lists_a_bad_fact_and_an_approved_fact_with_no_approval(ws, capsys):
    folder = ws / "knowledge" / "generic"
    folder.mkdir(parents=True)
    (folder / "bad.md").write_text("no front matter\n")
    (folder / "claims.md").write_text(
        "---\ntitle: A\ntype: gotcha\nlayer: project\nstate: approved\n"
        "tags: [generic]\nsource: x\nauthor: x\n---\n\nBody.\n\n## Conditions\n\n- Any.\n")
    assert _run(ws, "check") == 1
    out = capsys.readouterr().out
    assert "  BAD knowledge/generic/bad.md: no front matter" in out
    assert "  NOT GIVEN knowledge/generic/claims.md: says approved, but no owner " \
        "approval names these bytes" in out

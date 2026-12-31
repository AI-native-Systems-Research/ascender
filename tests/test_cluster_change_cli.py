"""`ascender cluster change list|show|approve|reject` (cluster_change._run):
what each command prints, and its exit code, when there is no workspace,
no draft, a draft in each state, a go, a no, a refusal and a stop.

The draft, the go and the write have their own tests
(tests/test_cluster_change.py). Here only the command is checked: its
lines and its exit code. A made-up workspace in a scratch folder only.
"""
from __future__ import annotations

import json

import pytest

from ascender import cli, cluster_change as cc, ledger, unattended
from detectors.core import facts

CLUSTER = """\
# Cluster facts. Made up.
cluster_id: c1
prometheus:
  url: https://prom.example
pools:
  - id: main
    namespace: main-serving
    inference_pool: main-prod
epps:
  - {name: main-epp, pool: main, role: active, since: null}
"""


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(CLUSTER)
    return w


def run(capsys, ws, *argv):
    rc = cli.main(["cluster", "change", *argv, "--workspace", str(ws)])
    return rc, capsys.readouterr().out


def _draft(ws, name="main-decode"):
    ops = cc.parse_ops(add_inference_pool=["main=main-prod-decode"])
    return cc.draft(ws, why="main runs a decode router too", by="agent", ops=ops, name=name)


def _events(ws, kind):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == kind]


# --------------------------------------------------------------------------- #
# The workspace
# --------------------------------------------------------------------------- #


def test_no_workspace_given_or_found_exits_2(monkeypatch, capsys):
    def none(*_a, **_k):
        raise facts.FactsError("no workspace found here")
    monkeypatch.setattr(facts, "find_workspace", none)
    assert cli.main(["cluster", "change", "list"]) == 2
    got = capsys.readouterr()
    assert got.out == ""
    assert "no workspace found here" in got.err


# --------------------------------------------------------------------------- #
# list
# --------------------------------------------------------------------------- #


def test_list_with_no_draft_says_where_drafts_go(ws, capsys):
    assert run(capsys, ws, "list") == (0, "no cluster change draft (cluster-changes/<name>/)\n")


def test_list_names_a_draft_its_short_code_and_its_lines(ws, capsys):
    res = _draft(ws)
    rc, out = run(capsys, ws, "list")
    assert rc == 0
    lines = out.splitlines()
    assert lines[0] == f"main-decode: draft (sha256 {res['sha256'][:cc.CODE_LEN]})"
    want = cc.status(ws)[0]["lines"]
    assert want and lines[1:] == [f"  {line}" for line in want]


def test_list_says_an_unreadable_draft_and_skips_a_folder_with_no_change_file(ws, capsys):
    _draft(ws)
    (ws / cc.ROOT / "left-over").mkdir()                    # no change.json: not a draft
    bad = ws / cc.ROOT / "broken"
    bad.mkdir()
    (bad / "change.json").write_text(json.dumps({"schema": "cluster-change/0"}))
    rc, out = run(capsys, ws, "list")
    assert rc == 0
    assert "left-over" not in out
    [line] = [x for x in out.splitlines() if x.startswith("broken:")]
    assert line == ("broken: unreadable: cluster-changes/broken/change.json: schema must be "
                    f"{cc.SCHEMA}")
    assert "main-decode: draft (sha256 " in out


def test_list_says_a_draft_is_out_of_date_once_cluster_yaml_changed(ws, capsys):
    _draft(ws)
    (ws / "cluster.yaml").write_text(CLUSTER + "# the owner edited the file\n")
    rc, out = run(capsys, ws, "list")
    assert rc == 0
    assert out.splitlines()[0].startswith(
        "main-decode: out of date (cluster.yaml changed since; draft again) (sha256 ")


def test_list_says_rejected_and_that_the_draft_changed_after(ws, capsys):
    res = _draft(ws)
    cc.decide(ws, "main-decode", "reject", digest=res["sha256"], who="Avery", source="chat")
    assert run(capsys, ws, "list")[1].splitlines()[0].startswith("main-decode: rejected (sha256 ")
    p = ws / cc.ROOT / "main-decode" / "change.json"
    doc = json.loads(p.read_text())
    doc["new_sha256"] = "0" * 64                              # the draft is not the one decided
    p.write_text(json.dumps(doc))
    rc, out = run(capsys, ws, "list")
    assert rc == 0
    assert out.splitlines()[0].startswith("main-decode: rejected (the draft changed after) ")


# --------------------------------------------------------------------------- #
# show
# --------------------------------------------------------------------------- #


def test_show_prints_the_go_card(ws, capsys):
    _draft(ws)
    rc, out = run(capsys, ws, "show", "main-decode")
    assert rc == 0
    assert out == cc.card_text(ws, cc.load(ws, "main-decode")) + "\n"


def test_show_of_a_missing_draft_stops_with_exit_1(ws, capsys):
    assert run(capsys, ws, "show", "nope") == (
        1, "STOPPED: no cluster change draft cluster-changes/nope/change.json\n")


# --------------------------------------------------------------------------- #
# approve and reject
# --------------------------------------------------------------------------- #


def test_reject_prints_the_state_and_its_event(ws, capsys):
    res = _draft(ws)
    rc, out = run(capsys, ws, "reject", "main-decode", "--digest", res["sha256"][:12],
                  "--who", "Avery")
    [ev] = _events(ws, cc.REJECTED)
    assert (rc, out) == (0, f"cluster change main-decode: rejected (event {ev['event_id']})\n")
    assert (ws / "cluster.yaml").read_text() == CLUSTER


def test_approve_prints_the_event_and_the_kept_old_file(ws, capsys):
    res = _draft(ws)
    code = res["sha256"][:cc.CODE_LEN]
    rc, out = run(capsys, ws, "approve", "main-decode", "--digest", code, "--who", "Avery",
                  "--quote", f"yes, go {code}")
    [ev] = _events(ws, cc.CHANGED)
    backup = ev["detail"]["backup"]
    assert rc == 0
    assert (f"cluster change main-decode: approved (event {ev['event_id']}); "
            f"the old file is kept as {backup}") in out.splitlines()
    assert (ws / backup).read_text() == CLUSTER
    assert "main-prod-decode" in (ws / "cluster.yaml").read_text()
    # The same go again: said, no backup named, nothing written twice.
    rc, out = run(capsys, ws, "approve", "main-decode", "--digest", code, "--who", "Avery",
                  "--quote", f"yes, go {code}")
    assert (rc, out) == (0, f"cluster change main-decode: already (event {ev['event_id']})\n")
    assert len(_events(ws, cc.CHANGED)) == 1


def test_a_go_with_a_wrong_code_stops_with_exit_1_and_writes_nothing(ws, capsys):
    _draft(ws)
    rc, out = run(capsys, ws, "approve", "main-decode", "--digest", "0" * 12, "--who", "Avery",
                  "--quote", "yes, go 000000000000")
    assert rc == 1
    assert out.startswith("STOPPED: cluster change main-decode changed since it was asked")
    assert out.count("\n") == 1
    assert (ws / "cluster.yaml").read_text() == CLUSTER
    assert _events(ws, cc.CHANGED) == []


def test_unattended_the_go_and_the_no_are_refused_with_exit_2(ws, capsys, monkeypatch):
    res = _draft(ws)
    code = res["sha256"][:cc.CODE_LEN]
    monkeypatch.setenv(unattended.ENV, "1")
    for argv in (["approve", "main-decode", "--digest", code, "--who", "Avery",
                  "--quote", f"yes, go {code}"],
                 ["reject", "main-decode", "--digest", code, "--who", "Avery"]):
        rc, out = run(capsys, ws, *argv)
        assert rc == 2
        assert out.startswith("REFUSED: ") and out.count("\n") == 1
    assert (ws / "cluster.yaml").read_text() == CLUSTER
    assert _events(ws, cc.CHANGED) == [] and _events(ws, cc.REJECTED) == []

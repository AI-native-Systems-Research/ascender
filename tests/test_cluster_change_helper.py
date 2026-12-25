"""The helper bot's settings in cluster.yaml (guide.helper_command and
guide.helper_folder), drafted through `ascender cluster change draft`
(--set-helper-command, --set-helper-folder, --clear-helper-command) and
from the Configuration view's Helper bot form.

Made-up workspaces in temp folders only."""
from __future__ import annotations

import json

import pytest
import yaml

from ascender import cli, cluster_change as cc, ledger, unattended
from ascender.ui import actions, helper

WHO = "Avery"

CLUSTER = """\
# Made-up cluster facts. The owner's comments stay.
cluster_id: c1
prometheus:
  url: https://prom.example
  token_file: /made/up/token
pools:
  - id: main
    namespace: main-serving
    inference_pool: main-prod

guide:
  notify_command: [echo, hi]   # keep me
"""


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(CLUSTER)
    return w


def _draft(ws, **kw):
    return cc.draft(ws, why="a made-up reason", by=WHO, ops=cc.parse_ops(**kw))


def _approve(ws, res):
    return cc.decide(ws, res["name"], "approve", digest=res["sha256"], who=WHO, source="chat",
                     quote=f"go {res['code']}")


def _guide(ws):
    return yaml.safe_load((ws / "cluster.yaml").read_text()).get("guide") or {}


def test_the_keys_match_what_the_helper_reads():
    assert cc.HELPER_KEY == helper.COMMAND_KEY
    assert cc.HELPER_FOLDER_KEY == helper.FOLDER_KEY
    assert cc.GUIDE == helper.SECTION
    for op in ("set_helper_command", "set_helper_folder", "clear_helper_command",
               "default_helper_command"):
        assert op in cc.OPS and op in cc.OWNER_ONLY_OPS


def test_set_then_clear_the_helper(ws, tmp_path):
    folder = tmp_path / "agent-folder"
    folder.mkdir()
    res = _draft(ws, set_helper_command='["claude", "-p"]', set_helper_folder=str(folder))
    assert "helper" in res["name"]
    assert any("the helper bot: the local page runs [claude, -p]" in x
               for x in res["explain"]["widens"])
    assert any("guide.helper_folder" in x for x in res["explain"]["lines"])
    _approve(ws, res)
    g = _guide(ws)
    assert g["helper_command"] == ["claude", "-p"]
    assert g["helper_folder"] == str(folder)
    assert g["notify_command"] == ["echo", "hi"]
    assert "# keep me" in (ws / "cluster.yaml").read_text()
    s = helper.settings(ws)
    assert s["command"] == ["claude", "-p"] and s["folder"] == str(folder)
    assert s["problem"] is None

    res = _draft(ws, clear_helper_command=True)
    assert any("Turns the helper bot off" in x for x in res["explain"]["lines"])
    _approve(ws, res)
    g = _guide(ws)
    # Off is written: left out, the page would use the setup agent again.
    assert g["helper_command"] is False and "helper_folder" not in g
    assert g["notify_command"] == ["echo", "hi"]
    assert "# keep me" in (ws / "cluster.yaml").read_text()
    assert helper.settings(ws)["source"] == "off"


def test_turning_off_the_setup_agent_with_nothing_named(ws):
    res = _draft(ws, clear_helper_command=True)
    assert any("was the agent setup was run with" in x for x in res["explain"]["lines"])
    _approve(ws, res)
    assert _guide(ws)["helper_command"] is False
    with pytest.raises(cc.ClusterChangeError, match="already off"):
        _draft(ws, clear_helper_command=True)
    # Turned back on: the card says it was off, not "none".
    res = _draft(ws, set_helper_command='["claude", "-p"]')
    assert any("guide.helper_command): off -> [claude, -p]" in x
               for x in res["explain"]["lines"])


def test_taking_the_command_out_says_the_setup_agent_comes_back(ws, tmp_path):
    # A whole-file draft that drops helper_command: false turns the setup
    # agent back on, so the card lists it as a widening, and the go is the
    # owner's alone.
    _approve(ws, _draft(ws, clear_helper_command=True))
    whole = tmp_path / "proposed.yaml"
    whole.write_text((ws / "cluster.yaml").read_text().replace("  helper_command: false\n", ""))
    res = cc.draft(ws, why="a made-up reason", by=WHO, file=whole, name="helper-back")
    assert any("Takes the helper bot's command out (was off)" in x
               for x in res["explain"]["lines"])
    assert any("runs the agent setup was run with" in x for x in res["explain"]["widens"])
    assert "guide.helper_command" in cc.owner_only_changes(ws, cc.load(ws, res["name"]))


@pytest.mark.parametrize("kw, words", [
    ({"set_helper_command": '["kubectl", "get"]'}, "kubectl"),
    ({"set_helper_command": '["/bin/sh", "-c", "x"]'}, "shell"),
    ({"set_helper_command": "claude -p"}, "JSON list"),
    ({"set_helper_folder": "relative/folder"}, "full path"),
    ({"set_helper_folder": "/made/up/not/there"}, "not a folder"),
    ({"set_helper_folder": " "}, "needs the folder"),
    ({"set_helper_command": '["claude"]', "clear_helper_command": True}, "give it alone"),
])
def test_bad_helper_values_are_refused_before_anything_is_drafted(kw, words):
    with pytest.raises(cc.ClusterChangeError, match=words):
        cc.parse_ops(**kw)


def test_the_standing_rule_never_applies_a_helper_edit(ws):
    res = cc.draft(ws, why="w", by=WHO, ops=cc.parse_ops(set_helper_command='["claude", "-p"]'),
                   ask=False)
    grant = type("G", (), {"ok": True, "record": lambda self: {"who": "ascender",
                                                                "source": "standing-rule"}})()
    with pytest.raises(cc.ClusterChangeError, match="only the owner's go"):
        cc.apply_under_rule(ws, res["name"], grant=grant)
    assert (ws / "cluster.yaml").read_text() == CLUSTER


def test_the_command_line_drafts_the_helper(ws, tmp_path, capsys):
    folder = tmp_path / "agent-folder"
    folder.mkdir()
    rc = cli.main(["cluster", "change", "draft", "--why", "w", "--by", WHO,
                   "--set-helper-command", '["codex", "exec"]', "--set-helper-folder",
                   str(folder), "--workspace", str(ws)])
    assert rc == 0
    assert "cluster change" in capsys.readouterr().out
    drafted = [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == cc.DRAFTED]
    assert drafted
    assert (ws / "cluster.yaml").read_text() == CLUSTER        # only a draft


def test_the_form_fields_become_the_same_edits(tmp_path):
    folder = tmp_path / "agent-folder"
    folder.mkdir()
    kw, flags, keep = actions._cluster_edits({"helper_command": ["claude\n-p\n"],
                                              "helper_folder": [str(folder)]})
    assert kw == {"set_helper_command": ["claude", "-p"], "set_helper_folder": str(folder)}
    assert flags == ["--set-helper-command", json.dumps(["claude", "-p"]),
                     "--set-helper-folder", str(folder)]
    assert keep["helper_command"] == ["claude", "-p"]
    kw, flags, _ = actions._cluster_edits({"clear_helper": ["1"]})
    assert kw == {"clear_helper_command": True} and flags == ["--clear-helper-command"]
    with pytest.raises(actions.ActionError, match="not both"):
        actions._cluster_edits({"helper_command": ["claude"], "clear_helper": ["1"]})


def test_back_to_the_setup_agent_from_a_named_command(ws, tmp_path):
    folder = tmp_path / "agent-folder"
    folder.mkdir()
    _approve(ws, _draft(ws, set_helper_command='["claude", "-p"]', set_helper_folder=str(folder)))
    res = _draft(ws, default_helper_command=True)
    assert "helper" in res["name"]
    assert any("Takes the helper bot's command out (was [claude, -p])" in x
               for x in res["explain"]["lines"])
    assert any("runs the agent setup was run with" in x for x in res["explain"]["widens"])
    _approve(ws, res)
    g = _guide(ws)
    assert "helper_command" not in g and "helper_folder" not in g
    assert g["notify_command"] == ["echo", "hi"]
    assert "# keep me" in (ws / "cluster.yaml").read_text()
    # With the guard file there, the page now asks the setup agent.
    (ws / ".claude").mkdir()
    (ws / ".claude" / "settings.json").write_text("{}\n")
    s = helper.settings(ws)
    assert s["source"] == "setup" and s["command"] == helper.host_command("claude-code")
    with pytest.raises(cc.ClusterChangeError, match="already uses the agent setup was run with"):
        _draft(ws, default_helper_command=True)


def test_back_to_the_setup_agent_from_off_and_an_empty_guide_goes(ws):
    (ws / "cluster.yaml").write_text(CLUSTER.replace("  notify_command: [echo, hi]   # keep me\n",
                                                     "  helper_command: false\n"))
    res = _draft(ws, default_helper_command=True)
    assert any("(was off)" in x for x in res["explain"]["lines"])
    _approve(ws, res)
    assert "guide" not in yaml.safe_load((ws / "cluster.yaml").read_text())


def test_back_to_the_setup_agent_is_given_alone_and_is_the_owners():
    with pytest.raises(cc.ClusterChangeError, match="give it alone"):
        cc.parse_ops(default_helper_command=True, set_helper_command='["claude"]')
    with pytest.raises(cc.ClusterChangeError, match="give it alone"):
        cc.parse_ops(default_helper_command=True, clear_helper_command=True)
    assert "default_helper_command" in cc.OWNER_ONLY_OPS
    kw, flags, _ = actions._cluster_edits({"default_helper": ["1"]})
    assert kw == {"default_helper_command": True} and flags == ["--default-helper-command"]
    with pytest.raises(actions.ActionError, match="on its own"):
        actions._cluster_edits({"default_helper": ["1"], "clear_helper": ["1"]})


def test_the_command_line_drafts_the_way_back(ws, capsys):
    _approve(ws, _draft(ws, set_helper_command='["claude", "-p"]'))
    rc = cli.main(["cluster", "change", "draft", "--why", "w", "--by", WHO,
                   "--default-helper-command", "--workspace", str(ws)])
    assert rc == 0 and "cluster change" in capsys.readouterr().out

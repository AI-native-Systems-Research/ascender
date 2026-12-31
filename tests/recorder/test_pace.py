"""The pause between Prometheus requests is the owner's to lower (issue #425).

A `--pause` below the default is refused unless cluster.yaml's
prometheus.min_pause_s allows it; previews say the pace; only the owner's go
on a cluster change sets the floor, never the standing rule. Made-up
workspaces in temp folders only; nothing is sent."""
from __future__ import annotations

import argparse
import math

import pytest
import yaml

from ascender import cli, cluster_change as cc, unattended
from ascender.recorder import pace

WHO = "Avery"

CLUSTER = """\
# Made-up cluster facts.
cluster_id: c1
prometheus:
  url: https://prom.example
  token_file: /made/up/token
pools:
  - id: main
    namespace: main-serving
    server_label: {name: llm_d_ai_guide, value: main-prod}
    inference_pool: main-prod
    model: some/model
    expected_servers: 4
"""


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(CLUSTER)
    return w


def _floor(ws, value):
    (ws / "cluster.yaml").write_text(CLUSTER.replace(
        "  token_file: /made/up/token\n", f"  token_file: /made/up/token\n  min_pause_s: {value}\n"))


# --------------------------------------------------------------------------- #
# The check
# --------------------------------------------------------------------------- #


def test_the_default_pause_and_longer_ones_are_kept():
    assert pace.check_pause(pace.DEFAULT_PAUSE_S, None) == pace.DEFAULT_PAUSE_S
    assert pace.check_pause(2, {"url": "https://prom.example"}) == 2


@pytest.mark.parametrize("pause", [0, 0.1, 0.49])
def test_a_pause_below_the_default_is_refused_and_names_the_owners_command(pause):
    with pytest.raises(pace.PaceError, match="below the default pause") as e:
        pace.check_pause(pause, None)
    assert "--set-min-pause" in str(e.value)


@pytest.mark.parametrize("pause", [-1, math.nan, math.inf, "0.5", True])
def test_a_pause_that_is_not_seconds_is_refused(pause):
    with pytest.raises(pace.PaceError, match="give a number of seconds"):
        pace.check_pause(pause, {pace.MIN_PAUSE_KEY: 0})


def test_the_owners_floor_allows_a_shorter_pause_and_no_shorter():
    prom = {pace.MIN_PAUSE_KEY: 0.1}
    assert pace.check_pause(0.1, prom) == 0.1
    with pytest.raises(pace.PaceError, match="shortest pause the owner allows, 0.1 s"):
        pace.check_pause(0.05, prom)
    assert pace.check_pause(0, {pace.MIN_PAUSE_KEY: 0}) == 0


@pytest.mark.parametrize("value", [0.9, -0.1, "fast", True, math.nan, [0.1]])
def test_a_floor_that_is_not_0_to_the_default_is_refused(value):
    with pytest.raises(pace.PaceError, match="from 0 to 0.5"):
        pace.min_pause({pace.MIN_PAUSE_KEY: value})


def test_no_floor_set_means_the_default():
    assert pace.min_pause(None) == pace.min_pause({}) == pace.DEFAULT_PAUSE_S
    assert pace.min_pause({pace.MIN_PAUSE_KEY: None}) == pace.DEFAULT_PAUSE_S


def test_the_pace_in_words():
    assert pace.words() == "one at a time, with a pause of 0.5 s between them"
    assert pace.words(2) == "one at a time, with a pause of 2 s between them"


# --------------------------------------------------------------------------- #
# Every command
# --------------------------------------------------------------------------- #


def _pause_options(parser, path=()):
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            for name, sub in action.choices.items():
                yield from _pause_options(sub, path + (name,))
        elif "--pause" in action.option_strings:
            yield path, action


def test_every_pause_option_is_the_one_the_check_reads():
    found = list(_pause_options(cli.build_parser()))
    assert len(found) >= 10                      # record, snapshot, the fast path, ...
    for path, action in found:
        assert action.dest == "pause", path
        assert action.default == pace.DEFAULT_PAUSE_S, path


def test_the_check_reads_the_workspaces_floor(ws):
    args = argparse.Namespace(pause=0.2, workspace=str(ws))
    assert "below the default pause" in cli.pause_refusal(args)
    _floor(ws, 0.2)
    assert cli.pause_refusal(args) is None
    assert cli.pause_refusal(argparse.Namespace(workspace=str(ws))) is None   # no --pause


def test_with_no_cluster_yaml_yet_the_default_holds(tmp_path, monkeypatch):
    monkeypatch.delenv("ASCENDER_WORKSPACE", raising=False)
    monkeypatch.chdir(tmp_path)
    assert "below the default" in cli.pause_refusal(argparse.Namespace(pause=0, workspace=None))
    assert cli.pause_refusal(argparse.Namespace(pause=0.5, workspace=None)) is None


@pytest.mark.parametrize("argv", [
    ["record", "probe"],
    ["record", "day", "--day", "2026-01-02"],
    ["record", "daily", "--confirm"],
    ["snapshot", "--confirm"],
])
def test_a_command_with_a_short_pause_stops_before_it_does_anything(ws, capsys, argv):
    before = sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*"))
    assert cli.main(argv + ["--workspace", str(ws), "--pause", "0.1"]) == 2
    out = capsys.readouterr().out
    assert out.startswith("STOPPED: --pause 0.1 is below the default pause")
    assert sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*")) == before


def test_the_preview_says_the_pause(ws, capsys):
    _floor(ws, 0.2)
    assert cli.main(["record", "probe", "--workspace", str(ws), "--pause", "0.2"]) == 2
    assert "one at a time, with a pause of 0.2 s between them, to prom.example" \
        in capsys.readouterr().out
    assert cli.main(["record", "probe", "--workspace", str(ws)]) == 2
    assert "one at a time, with a pause of 0.5 s between them" in capsys.readouterr().out


# --------------------------------------------------------------------------- #
# The owner's setting
# --------------------------------------------------------------------------- #


def _draft(ws, **kw):
    return cc.draft(ws, why="a made-up reason", by=WHO, ops=cc.parse_ops(**kw), ask=False)


def test_a_cluster_change_sets_the_floor_and_says_it_presses_harder(ws):
    assert cc.parse_ops(set_min_pause="0.2") == [{"op": "set_min_pause", "seconds": 0.2}]
    assert cc.parse_ops(set_min_pause="0") == [{"op": "set_min_pause", "seconds": 0}]
    res = _draft(ws, set_min_pause="0.2")
    assert any("prometheus.min_pause_s): 0.5 s (the default) -> 0.2 s" in x
               for x in res["explain"]["lines"])
    assert any("presses harder on Prometheus" in x for x in res["explain"]["widens"])
    cc.decide(ws, res["name"], "approve", digest=res["sha256"], who=WHO, source="chat",
              quote=f"go {res['code']}")
    text = (ws / "cluster.yaml").read_text()
    assert "# Made-up cluster facts." in text
    prom = yaml.safe_load(text)["prometheus"]
    assert prom == {"url": "https://prom.example", "token_file": "/made/up/token",
                    "min_pause_s": 0.2}
    assert pace.check_pause(0.2, prom) == 0.2


def test_a_longer_floor_does_not_widen(ws):
    _floor(ws, 0.1)
    res = _draft(ws, set_min_pause="0.3")
    assert not any("presses harder" in x for x in res["explain"]["widens"])


@pytest.mark.parametrize("value", ["0.6", "-1", "nan", "inf", "soon", ""])
def test_a_floor_out_of_range_is_never_drafted(ws, value):
    with pytest.raises(cc.ClusterChangeError, match="--set-min-pause"):
        cc.parse_ops(set_min_pause=value)
    assert not (ws / cc.ROOT).exists()


def test_the_standing_rule_never_changes_the_floor(ws, tmp_path):
    grant = type("G", (), {"ok": True, "record": lambda self: {"who": "ascender",
                                                                "source": "standing-rule"}})()
    res = cc.draft(ws, why="w", by=WHO, ops=cc.parse_ops(set_min_pause="0"), ask=False,
                   name="rule-op")
    with pytest.raises(cc.ClusterChangeError, match="only the owner's go"):
        cc.apply_under_rule(ws, res["name"], grant=grant)
    f = tmp_path / "p.yaml"                          # a whole-file draft: read by what it says
    f.write_text(CLUSTER.replace("  token_file: /made/up/token\n",
                                 "  token_file: /made/up/token\n  min_pause_s: 0\n"))
    res = cc.draft(ws, why="w", by=WHO, file=f, ask=False, name="rule-file")
    with pytest.raises(cc.ClusterChangeError, match="changes prometheus.min_pause_s: only"):
        cc.apply_under_rule(ws, res["name"], grant=grant)
    assert (ws / "cluster.yaml").read_text() == CLUSTER


def test_the_flag_from_the_command_line(ws, capsys):
    assert cli.main(["cluster", "change", "draft", "--why", "w", "--by", WHO, "--workspace",
                     str(ws), "--set-min-pause", "0.25"]) == 0
    [d] = cc.status(ws)
    assert cc.load(ws, d["name"])["ops"] == [{"op": "set_min_pause", "seconds": 0.25}]
    assert d["name"].endswith("prometheus-pause")


@pytest.mark.parametrize("text", ["prometheus: [", "- a list", "prometheus: just-text"])
def test_a_cluster_yaml_the_check_cannot_read_keeps_the_default(ws, text):
    """The command itself says what is wrong with the file; the default
    pause still holds."""
    (ws / "cluster.yaml").write_text(text)
    assert pace.workspace_prom(ws) is None
    assert "below the default" in cli.pause_refusal(argparse.Namespace(pause=0,
                                                                       workspace=str(ws)))

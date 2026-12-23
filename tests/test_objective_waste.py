"""objective.yaml: the per-pool waste key, its three states and its defaults
(#491, phase 3 of #406). Made-up clusters and workspaces."""
from __future__ import annotations

import pytest
import yaml

import detect_fakes as fk
from ascender import cli, objective
from detectors.core import scope


@pytest.fixture
def ws(tmp_path):
    w = tmp_path / "ws"
    fk.write_cluster(w / "cluster.yaml", fk.MULTI)
    return w


def pool(pid, **more):
    p = {"priorities": ["latency", "reliability", "cost", "throughput"],
         "goals": [{"id": f"{pid}-e2e-under-10s", "what": "requests end to end under 10 s",
                    "metric": "e2e_latency_under_10s_fraction", "target": ">= 0.95",
                    "priority": 1}],
         "constraints": [], "changes_allowed": ["config"]}
    p.update(more)
    return p


ALL = ("alpha", "beta", "gamma")


def doc_with(ws, **alpha):
    return {"status": "draft", "pools": {p: pool(p, **(alpha if p == "alpha" else {}))
                                         for p in ALL}}


def problems(ws, doc):
    return objective.validate(doc, scope.load_cluster(ws / "cluster.yaml"))


@pytest.mark.parametrize("text", ["state: on", 'state: "on"', "state: true", "state: 'ON'"])
def test_on_written_any_way_reads_the_same(ws, text):
    w = yaml.safe_load(text)
    assert problems(ws, doc_with(ws, waste=w)) == []
    assert objective.waste({"waste": w}) == {"state": "on", "servers": "may-change",
                                             "keep_spare": 0}


@pytest.mark.parametrize("text", ["state: off", 'state: "off"', "state: false"])
def test_off_written_any_way_reads_the_same_and_says_who_and_when(ws, text):
    w = dict(yaml.safe_load(text), by="Avery", at="2026-12-22")
    assert problems(ws, doc_with(ws, waste=w)) == []
    assert objective.waste({"waste": w})["state"] == "off"
    errs = problems(ws, doc_with(ws, waste=yaml.safe_load(text)))
    assert any("pools.alpha.waste.by: say who" in e for e in errs)
    assert any("pools.alpha.waste.at: say on which day" in e for e in errs)


def test_no_key_means_nobody_decided_yet(ws):
    assert problems(ws, doc_with(ws)) == []
    assert objective.waste(pool("alpha")) is None


def test_a_bare_day_reads_as_the_day(ws):
    w = yaml.safe_load("state: off\nby: Avery\nat: 2026-12-22\n")
    assert problems(ws, doc_with(ws, waste=w)) == []
    assert objective.waste({"waste": w})["at"] == "2026-12-22"


def test_a_key_without_servers_or_keep_spare_means_the_defaults(ws):
    got = objective.waste({"waste": {"state": "on"}})
    assert got["servers"] == "may-change" and got["keep_spare"] == 0
    got = objective.waste({"waste": {"state": "on", "servers": "fixed",
                                     "keep_spare": {"prefill": 1}}})
    assert got["servers"] == "fixed" and got["keep_spare"] == {"prefill": 1}


def test_a_key_ascender_writes_holds_both_and_the_state_in_quotes(ws):
    said: list[str] = []
    answers = {"pools": {p: pool(p) for p in ALL}}
    answers["pools"]["alpha"]["waste"] = {"state": True}
    path = objective.draft(ws, answers, now="2026-12-22T10:00:00Z", said=said)
    text = path.read_text()
    assert "state: 'on'" in text
    doc = yaml.safe_load(text)
    assert doc["pools"]["alpha"]["waste"] == {"state": "on", "servers": "may-change",
                                              "keep_spare": 0}
    assert "waste" not in doc["pools"]["beta"]
    assert any("pool alpha" in s and "servers may-change" in s and "keep_spare 0" in s
               for s in said)
    assert objective.waste_key("off", by="Avery", at="2026-12-22") == {
        "state": "off", "by": "Avery", "at": "2026-12-22", "servers": "may-change",
        "keep_spare": 0}
    with pytest.raises(objective.ObjectiveError, match="on.*or.*off"):
        objective.waste_key("maybe")


@pytest.mark.parametrize("w, words", [
    ({"state": "maybe"}, "state 'maybe'"),
    ("on", "must be a mapping"),
    ({"state": "on", "servers": "some"}, "servers 'some'"),
    ({"state": "on", "keep_spare": -1}, "keep_spare must be a whole number"),
    ({"state": "on", "keep_spare": True}, "keep_spare must be a whole number"),
    ({"state": "on", "keep_spare": {"prefill": 1.5}}, "keep_spare must be a whole number"),
    ({"state": "on", "at": "Dec 22"}, "at 'Dec 22'"),
    ({"state": "on", "target": "< 2"}, "target: not a waste setting"),
])
def test_a_waste_key_ascender_cannot_read_is_named(ws, w, words):
    errs = problems(ws, doc_with(ws, waste=w))
    assert any(e.startswith("pools.alpha.waste") and words in e for e in errs), errs
    assert objective.waste({"waste": w}) is None


def test_no_goal_in_goals_may_take_the_id_waste(ws, capsys):
    d = doc_with(ws)
    d["pools"]["alpha"]["goals"][0]["id"] = "waste"
    assert any("goals[0].id 'waste' is kept for the pool's waste goal" in e
               for e in problems(ws, d))
    (ws / objective.FILE).write_text(yaml.safe_dump(d, sort_keys=False))
    assert cli.main(["objective", "check", "--workspace", str(ws)]) == 1
    assert "'waste' is kept" in capsys.readouterr().out


def test_the_read_back_holds_the_waste_key(ws):
    d = doc_with(ws, waste={"state": "off", "by": "Avery", "at": "2026-12-22",
                            "servers": "fixed", "keep_spare": {"prefill": 1}})
    lines = objective.goal_lines(d)
    w = [x for x in lines if "waste" in x]
    assert w == ["  waste is not a goal, decided by Avery on 2026-12-22; the number of "
                 "servers is fixed; spare servers kept: {\"prefill\": 1}"]
    assert not any(x.startswith("  also: waste") for x in lines)
    on = objective.goal_lines(doc_with(ws, waste={"state": True}))
    assert "  waste is a goal (lowest priority, no number); the number of servers may " \
           "change; spare servers kept: 0" in on

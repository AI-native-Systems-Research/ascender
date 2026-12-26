"""`ascender bootstrap baselines`: each pool's first baselines file, which
says it has none yet, written on the owner's yes (setup step E). With its
fit and its cost model, that is what makes a pool watched
(ascender/pool_state.py).

Made-up workspaces in temp folders. Nothing is sent.
"""
from __future__ import annotations

import json

import pytest
import yaml

import phase8_fakes as f8
from ascender import cli, ledger, pool_state, report, unattended
from ascender.bootstrap import baselines
from detectors.core import facts

WHO = "Robin"
POOLS = ("maple", "oak", "elm")


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(yaml.safe_dump(f8.CLUSTER, sort_keys=False))
    return w


def _yes(ws, p, **kw):
    kw.setdefault("digest", p["code"])
    kw.setdefault("who", WHO)
    kw.setdefault("quote", f"yes, {p['code']}")
    kw.setdefault("environ", {})
    return baselines.write(ws, **kw)


def _files(ws):
    return {str(p.relative_to(ws)): p.read_bytes() for p in sorted(ws.rglob("*")) if p.is_file()}


def test_the_preview_shows_each_pools_file_and_writes_nothing(ws, capsys):
    before = _files(ws)
    assert cli.main(["bootstrap", "baselines", "--workspace", str(ws)]) == 0
    out = capsys.readouterr().out
    p = baselines.plan(ws)
    assert f"short code: {p['code']}" in out
    for pid in POOLS:
        assert f"--- baselines/{pid}/rule-pack.yaml" in out
    assert _files(ws) == before


def test_the_yes_writes_a_none_yet_file_that_loads_for_each_pool(ws):
    res = _yes(ws, baselines.plan(ws))
    assert res["state"] == "written" and res["written"] == list(POOLS)
    for pid in POOLS:
        got = facts.load_baselines(ws, pid)
        assert got.pool_id == pid and dict(got.rules) == {}
    ev = [json.loads(line) for line in ledger.workspace_events(ws).read_text().splitlines()]
    assert [e["kind"] for e in ev] == [baselines.WRITTEN]
    assert ev[0]["who"] == WHO and ev[0]["detail"]["written"] == list(POOLS)
    assert baselines.WRITTEN in report.EVENT_KINDS
    # Run again: nothing to do.
    assert _yes(ws, baselines.plan(ws))["state"] == "already"


@pytest.mark.parametrize("kw,word", [
    ({"digest": "0" * 12}, "short code"),
    ({"quote": "  "}, "the owner's own words"),
    ({"who": "agent"}, "not a person"),
    ({"who": ""}, "say who"),
])
def test_no_yes_no_write(ws, kw, word):
    before = _files(ws)
    with pytest.raises(baselines.BaselinesError, match=word):
        _yes(ws, baselines.plan(ws), **kw)
    assert _files(ws) == before


@pytest.mark.parametrize("quote,has", [("yes, go ahead", False), (None, True)])
def test_a_yes_with_or_without_the_code_writes_and_says_which(ws, quote, has):
    """Issue #418: --digest names the version; the words need not hold it."""
    kw = {} if quote is None else {"quote": quote}
    assert _yes(ws, baselines.plan(ws), **kw)["state"] == "written"
    ev = [json.loads(line) for line in ledger.workspace_events(ws).read_text().splitlines()]
    assert ev[0]["detail"]["reply_has_code"] is has


def test_refused_unattended(ws, monkeypatch, capsys):
    p = baselines.plan(ws)
    before = _files(ws)
    with pytest.raises(unattended.Refused):
        _yes(ws, p, environ={unattended.ENV: "1"})
    monkeypatch.setenv(unattended.ENV, "1")
    rc = cli.main(["bootstrap", "baselines", "--workspace", str(ws), "approve", "--digest",
                   p["code"], "--who", WHO, "--quote", f"yes {p['code']}"])
    assert rc == 2 and capsys.readouterr().out.startswith("REFUSED:")
    assert _files(ws) == before


def test_a_file_that_is_there_is_never_replaced(ws, capsys):
    mine = ws / "baselines" / "maple" / "rule-pack.yaml"
    mine.parent.mkdir(parents=True)
    mine.write_text("schema: baselines/1\npool: maple\nrules:\n  r1:\n    baseline: 3\n")
    broken = ws / "baselines" / "oak" / "rule-pack.yaml"
    broken.parent.mkdir(parents=True)
    broken.write_text("schema: baselines/1\npool: elm\nrules: {}\n")   # another pool's
    p = baselines.plan(ws)
    assert list(p["todo"]) == ["elm"] and p["there"] == ["maple"] and "oak" in p["broken"]
    kept = {mine: mine.read_bytes(), broken: broken.read_bytes()}
    assert cli.main(["bootstrap", "baselines", "--workspace", str(ws), "approve", "--digest",
                     p["code"], "--who", WHO, "--quote", f"yes {p['code']}"]) == 1
    out = capsys.readouterr().out
    assert "written: the baselines file (none yet) for elm" in out
    assert "oak:" in out and "Fix it by hand" in out
    assert {f: f.read_bytes() for f in kept} == kept


def test_a_changed_pool_list_needs_a_new_code(ws):
    p = baselines.plan(ws)
    doc = yaml.safe_load((ws / "cluster.yaml").read_text())
    doc["pools"] = doc["pools"][:2]
    doc["epps"] = [e for e in doc["epps"] if e["pool"] != "elm"]
    (ws / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    with pytest.raises(baselines.BaselinesError, match="short code"):
        _yes(ws, p)


def test_with_its_fit_and_cost_model_the_pool_is_watched(ws):
    (ws / "rules").mkdir()
    (ws / "rules" / "fitted.yaml").write_text(yaml.safe_dump(
        {"schema": "fitted/1", "pools": {p: {"rules": {}} for p in POOLS}}))
    (ws / "cost-models").mkdir()
    for p in POOLS:
        (ws / "cost-models" / f"{p}.yaml").write_text("output:\n  default_mode: tokens_only\n")
    assert pool_state.pool_state(ws, "maple").missing == ("baselines",)
    _yes(ws, baselines.plan(ws))
    assert all(pool_state.pool_state(ws, p).watched for p in POOLS)


def test_the_command_needs_every_part_of_the_yes(ws, capsys):
    assert cli.main(["bootstrap", "baselines", "--workspace", str(ws), "approve",
                     "--digest", "x"]) == 2
    assert "needs --digest" in capsys.readouterr().out
    assert cli.main(["bootstrap", "baselines", "--workspace", str(ws), "--who", WHO]) == 2
    assert "go with `ascender bootstrap baselines approve`" in capsys.readouterr().out
    assert not (ws / "baselines").exists()


def test_the_old_yes_form_writes_nothing_and_names_the_new_one(ws, capsys):
    """Issue #418 part 2c: the yes has its own first words, so an ask rule
    in the agent tool can match it and never the preview."""
    p = baselines.plan(ws)
    before = _files(ws)
    assert cli.main(["bootstrap", "baselines", "--workspace", str(ws), "--write", "--digest",
                     p["code"], "--who", WHO, "--quote", "yes"]) == 2
    out = capsys.readouterr().out
    assert "nothing was written" in out
    assert "`ascender bootstrap baselines approve ...`" in out
    assert _files(ws) == before
    assert cli.main(["bootstrap", "baselines", "approve", "--workspace", str(ws), "--digest",
                     p["code"], "--who", WHO, "--quote", "yes"]) == 0
    assert _files(ws) != before

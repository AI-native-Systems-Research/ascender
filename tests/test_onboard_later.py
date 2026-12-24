"""A pool that joined after setup is drafted and asked once (issue #423,
"Onboarding the pool"; ascender.rules.early_refit). Once a full day of it is
stored, the moving-on run drafts its fit and cost model and writes one
`pool-onboarding` inbox item. Nothing in use is written. Every workspace is
a scratch folder with made-up names."""
from __future__ import annotations

import pytest
import yaml

from ascender import cluster_change, inbox, ledger, unattended
from ascender.cases import change_answers
from ascender.rules import early_refit, library
from detectors.core import facts

import phase8_fakes as f8
from test_phase8_onboard import LIVE

WHO = "Avery"
NAMES = sorted({m for r in library.load().rules.values() for m in r.needs + r.context})
DAY = f8.FIRST_DAY
IN_USE = ("rules/fitted.yaml", "objective.yaml")
IN_USE_DIRS = ("baselines", "cost-models")


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    f8.write_workspace(w)
    (w / "rules").mkdir(exist_ok=True)
    return w


def _joined(ws, *pools):
    """The events an applied `add_pool` edit of cluster.yaml leaves."""
    evs = [ledger.make(cluster_change.CHANGED, who=WHO, source="chat", cluster_id="madeup",
                       pool_id=p, key=["approve", f"change-{p}"],
                       detail={"name": f"change-{p}", "ops": [{"op": "add_pool", "pool": p}]})
           for p in pools]
    ledger.append(ledger.workspace_events(ws), evs)


def _cards(ws):
    return [it for it in inbox.walk(ws) if it["kind"] == early_refit.ONBOARD_KIND]


def _in_use(ws):
    out = {p: (ws / p).read_bytes() if (ws / p).is_file() else None for p in IN_USE}
    for d in IN_USE_DIRS:
        out[d] = f8.tree(ws / d) if (ws / d).is_dir() else None
    return out


def _check(ws, **kw):
    return early_refit.check(ws, out=lambda s: None, **kw)


def test_a_pool_that_joined_later_is_drafted_once_a_full_day_is_stored(ws):
    _joined(ws, "maple")
    doc = _check(ws)
    assert doc["asked"] == []
    assert {"pool": "maple", "why": "joined after setup; no full day of it is stored yet"} \
        in doc["nothing"]
    before = _in_use(ws)
    f8.write_day(ws, DAY, LIVE, counted=NAMES)
    doc = _check(ws)
    [asked] = doc["asked"]
    assert asked["pool"] == "maple" and asked["stage"] == "onboarding"
    folder = ws / asked["draft"]
    assert (folder / "fitted.yaml").is_file()
    assert (folder / "cost-model.yaml").is_file()
    assert asked["path"] == f"{asked['draft']}/cost-model.yaml"
    [card] = _cards(ws)
    assert card["pool_id"] == "maple"
    text = inbox.item_text(card)
    assert f"{asked['draft']}/fitted.yaml" in text
    assert f"{asked['draft']}/cost-model.yaml" in text
    assert "ascender bootstrap baselines" in text
    # nothing in use was written: no fit, baselines, cost model or goal change
    assert _in_use(ws) == before
    # pools of the first cluster.yaml with no fit are setup's, not asked here
    nothing = {n["pool"]: n["why"] for n in doc["nothing"]}
    assert nothing["oak"] == nothing["elm"] == "no fit yet"


def test_it_is_asked_once(ws):
    _joined(ws, "maple")
    f8.write_day(ws, DAY, LIVE, counted=NAMES)
    assert len(_check(ws)["asked"]) == 1
    f8.write_day(ws, f8.days(2)[1], LIVE, counted=NAMES)
    doc = _check(ws, at="2026-10-03T01:00:00Z")
    assert doc["asked"] == []
    assert {"pool": "maple", "why": "asked before"} in doc["nothing"]
    assert len(_cards(ws)) == 1


def test_dry_run_writes_nothing(ws):
    _joined(ws, "maple")
    f8.write_day(ws, DAY, LIVE, counted=NAMES)
    doc = _check(ws, dry_run=True)
    assert doc["asked"] == [{"pool": "maple", "stage": "onboarding", "would": True}]
    assert _cards(ws) == []
    assert not (ws / "rules" / "drafts").exists()


def test_no_pool_is_asked_when_every_pool_joined_later(ws):
    _joined(ws, "maple", "oak", "elm")
    f8.write_day(ws, DAY, LIVE, counted=NAMES)
    assert _check(ws)["asked"] == []
    assert _cards(ws) == []


def test_adopt_puts_the_drafted_fit_in_use(ws):
    _joined(ws, "maple")
    f8.write_day(ws, DAY, LIVE, counted=NAMES)
    _check(ws)
    [card] = _cards(ws)
    res = change_answers.act(ws, card, {"choice": "adopt", "who": WHO, "source": "chat"})
    assert "rules/fitted.yaml written" in res
    fit = yaml.safe_load(facts.fitted_path(ws).read_text())["pools"]["maple"]
    assert fit["fitted_on"] == DAY


def test_later_changes_nothing(ws):
    _joined(ws, "maple")
    f8.write_day(ws, DAY, LIVE, counted=NAMES)
    _check(ws)
    [card] = _cards(ws)
    before = _in_use(ws)
    res = change_answers.act(ws, card, {"choice": "later", "who": WHO, "source": "chat"})
    assert res == "recorded: the pool's checks stay off for now"
    assert _in_use(ws) == before


def test_adopt_is_refused_unattended(ws, monkeypatch):
    _joined(ws, "maple")
    f8.write_day(ws, DAY, LIVE, counted=NAMES)
    _check(ws)
    [card] = _cards(ws)
    monkeypatch.setenv(unattended.NAMES[0], "1")
    with pytest.raises(unattended.Refused):
        change_answers.act(ws, card, {"choice": "adopt", "who": WHO, "source": "inbox"})
    assert not facts.fitted_path(ws).exists()

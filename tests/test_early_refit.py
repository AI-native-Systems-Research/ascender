"""A refit offered for a pool fitted from little data (ascender.rules.early_refit;
owner, 2026-12-09). A fit from today's data so far is offered a refit once a
full day is stored; a fit from under 7 days once 7 are. Each is asked once,
as an inbox item; `refit` writes rules/fitted.yaml keeping the owner's
choices, `keep` changes nothing. Every workspace is a scratch folder."""
from __future__ import annotations

import shutil

import pytest
import yaml

from ascender import inbox, unattended
from ascender.cases import change_answers
from ascender.rules import adopt, early_refit, library, onboard
from detectors.core import facts

import phase8_fakes as f8
from test_phase8_onboard import LIVE
from test_so_far_readers import TODAY, _capture

WHO = "Avery"
NAMES = sorted({m for r in library.load().rules.values() for m in r.needs + r.context})


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    f8.write_workspace(w)
    (w / "rules").mkdir(exist_ok=True)
    return w


def _adopt(ws, folder):
    pv = adopt.preview(ws, pool="maple", folder=folder)
    adopt.approve(ws, pool="maple", folder=pv["folder"], digest=pv["code"], who=WHO,
                  quote=f"yes {pv['code']}")


def _items(ws):
    return [it for it in inbox.walk(ws) if it["kind"] == early_refit.KIND]


#: A few hours in, no request has reached the prefix cache yet: its metrics
#: have no series, so the rules reading them are fitted off.
EARLY = {k: v for k, v in LIVE.items() if not k.startswith("vllm:prefix_cache")}


def _fit_from_so_far(ws):
    _capture(ws)
    sw = ws / "so-far" / "ws"
    shutil.rmtree(sw / "snapshots" / TODAY / "series")
    f8.write_day(sw, TODAY, EARLY, counted=NAMES)
    res = onboard.onboard(ws, "maple", so_far=True, workers=1)
    _adopt(ws, f"rules/drafts/{res.folder.name}")


def test_a_so_far_fit_is_offered_a_refit_once_a_full_day_is_stored(ws):
    _fit_from_so_far(ws)
    assert early_refit.check(ws, pool="maple", out=lambda s: None)["asked"] == []
    f8.write_day(ws, TODAY, LIVE, counted=NAMES)
    doc = early_refit.check(ws, pool="maple", out=lambda s: None)
    [asked] = doc["asked"]
    assert asked["stage"] == "first-day"
    [item] = _items(ws)
    assert "today's data so far" in inbox.item_text(item)
    # asked once: a second run (another day) does not ask again
    assert early_refit.check(ws, pool="maple", at="2026-12-11T01:00:00Z",
                             out=lambda s: None)["asked"] == []
    res = change_answers.act(ws, item, {"choice": "refit", "who": WHO, "source": "chat"})
    assert "rules/fitted.yaml written" in res
    fit = yaml.safe_load(facts.fitted_path(ws).read_text())["pools"]["maple"]
    assert fit["fitted_on"] == TODAY


def test_keep_changes_nothing(ws):
    _fit_from_so_far(ws)
    f8.write_day(ws, TODAY, LIVE, counted=NAMES)
    early_refit.check(ws, pool="maple", out=lambda s: None)
    before = facts.fitted_path(ws).read_bytes()
    [item] = _items(ws)
    assert "kept" in change_answers.act(ws, item, {"choice": "keep", "who": WHO,
                                                   "source": "chat"})
    assert facts.fitted_path(ws).read_bytes() == before


def test_a_fit_from_few_days_is_offered_a_refit_at_a_week(ws):
    days = f8.days(7)
    f8.write_day(ws, days[0], EARLY, counted=NAMES)
    res = onboard.onboard(ws, "maple", workers=1)
    _adopt(ws, f"rules/drafts/{res.folder.name}")
    for d in days[1:6]:
        f8.write_day(ws, d, LIVE, counted=NAMES)
    assert early_refit.stage(ws, "maple", days[0], 6) is None
    assert early_refit.check(ws, pool="maple", out=lambda s: None)["asked"] == []
    f8.write_day(ws, days[6], LIVE, counted=NAMES)
    [asked] = early_refit.check(ws, pool="maple", out=lambda s: None)["asked"]
    assert asked["stage"] == "week"


def test_a_draft_that_fits_the_same_is_not_asked(ws):
    _capture(ws)
    res = onboard.onboard(ws, "maple", so_far=True, workers=1)
    _adopt(ws, f"rules/drafts/{res.folder.name}")
    f8.write_day(ws, TODAY, LIVE, counted=NAMES)
    doc = early_refit.check(ws, pool="maple", out=lambda s: None)
    assert doc["asked"] == [] and "fits the same" in doc["nothing"][0]["why"]
    assert _items(ws) == []


def test_refit_is_refused_unattended(ws):
    _fit_from_so_far(ws)
    f8.write_day(ws, TODAY, LIVE, counted=NAMES)
    early_refit.check(ws, pool="maple", out=lambda s: None)
    [item] = _items(ws)
    with pytest.raises(unattended.Refused):
        change_answers.act(ws, item, {"choice": "refit", "who": WHO, "source": "inbox"},
                           environ={unattended.NAMES[0]: "1"})

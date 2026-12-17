"""The early-refit offer's quiet paths and its command (ascender.rules.early_refit).

test_early_refit.py runs the offer end to end. These tests cover what it
does not: a workspace with no fit, a dry run, a state file or onboarding
draft that cannot be read, an onboarding that refuses, how an inbox item
finds its draft, and the command's exit codes and JSON. Every workspace is
a scratch folder with made-up pools."""
from __future__ import annotations

import argparse
import json

import pytest

from ascender import inbox
from ascender.rules import early_refit, onboard

import phase8_fakes as f8
from test_phase8_onboard import LIVE

DAY = f8.FIRST_DAY
SO_FAR = f"{DAY}{onboard.SO_FAR_TAG}"


@pytest.fixture()
def ws(tmp_path):
    w = tmp_path / "ws"
    f8.write_workspace(w, fitted={"pools": {"maple": {"fitted_on": SO_FAR}}})
    f8.write_day(w, DAY, LIVE)
    return w


def _lines():
    got: list[str] = []
    return got, got.append


def _no_onboard(monkeypatch):
    def refuse(*a, **k):
        raise AssertionError("onboard must not run")
    monkeypatch.setattr(onboard, "onboard", refuse)


def _state(ws):
    return early_refit._state_path(ws, "maple")


def test_with_no_fitted_file_no_pool_has_a_fit_yet(tmp_path):
    w = tmp_path / "ws"
    f8.write_workspace(w)
    got, out = _lines()
    doc = early_refit.check(w, out=out)
    assert doc["asked"] == []
    assert [(n["pool"], n["why"]) for n in doc["nothing"]] == [
        ("maple", "no fit yet"), ("oak", "no fit yet"), ("elm", "no fit yet")]
    assert got == ["early refit: nothing to offer"]


def test_a_dry_run_names_the_offer_and_writes_nothing(ws, monkeypatch):
    _no_onboard(monkeypatch)
    got, out = _lines()
    doc = early_refit.check(ws, pool="maple", dry_run=True, out=out)
    assert doc["dry_run"] is True
    assert doc["asked"] == [{"pool": "maple", "stage": "first-day", "would": True}]
    assert got == ["would offer pool maple a refit (first-day)"]
    assert not _state(ws).exists()
    assert list(inbox.walk(ws)) == []


def test_a_state_file_that_is_not_json_counts_as_never_asked(ws, monkeypatch):
    _no_onboard(monkeypatch)
    _state(ws).parent.mkdir(parents=True, exist_ok=True)
    _state(ws).write_text("{not json", encoding="utf-8")
    doc = early_refit.check(ws, pool="maple", dry_run=True, out=lambda s: None)
    assert [a["stage"] for a in doc["asked"]] == ["first-day"]
    assert early_refit.draft_of(ws, {"pool_id": "maple", "item_id": "x"}) is None


def test_a_refused_onboarding_is_noted_and_nothing_is_asked(ws, monkeypatch):
    def refuse(*a, **k):
        raise onboard.OnboardError("no stored day covers pool maple")
    monkeypatch.setattr(onboard, "onboard", refuse)
    got, out = _lines()
    doc = early_refit.check(ws, pool="maple", out=out)
    assert doc["asked"] == []
    assert doc["nothing"] == [{"pool": "maple", "why": "no stored day covers pool maple"}]
    assert got == ["early refit: nothing to offer"]
    assert not _state(ws).exists()


def test_a_fit_whose_onboarding_draft_is_missing_or_unreadable_is_not_offered_a_week(ws):
    assert early_refit.stage(ws, "maple", DAY, 7) is None
    p = onboard.draft_folder(ws, "maple", DAY) / "onboard.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("{not json", encoding="utf-8")
    assert early_refit.stage(ws, "maple", DAY, 7) is None
    p.write_text(json.dumps({"days": [DAY]}), encoding="utf-8")
    assert early_refit.stage(ws, "maple", DAY, 7) == "week"
    assert early_refit.stage(ws, "maple", DAY, 6) is None


def test_a_so_far_fit_with_no_stored_day_is_not_offered():
    assert early_refit.stage(None, "maple", SO_FAR, 0) is None


def test_draft_of_finds_the_draft_of_the_item_that_was_asked(ws):
    _state(ws).parent.mkdir(parents=True, exist_ok=True)
    _state(ws).write_text(json.dumps({
        f"{SO_FAR}:first-day": {"item": None, "why": "the new draft fits the same",
                                "draft": "rules/drafts/old"},
        f"{DAY}:week": {"item": "item-1", "draft": "rules/drafts/new"},
    }), encoding="utf-8")
    assert early_refit.draft_of(ws, {"pool_id": "maple", "item_id": "item-1"}) == \
        "rules/drafts/new"
    assert early_refit.draft_of(ws, {"pool_id": "maple", "item_id": "item-2"}) is None
    assert early_refit.draft_of(ws, {"pool_id": "oak", "item_id": "item-1"}) is None


def _args(ws, **kw):
    return argparse.Namespace(**{"workspace": str(ws), "pool": "maple", "dry_run": True,
                                 "json": False, **kw})


def test_the_command_prints_the_result_as_json_when_asked(ws, monkeypatch):
    _no_onboard(monkeypatch)
    got, out = _lines()
    assert early_refit.run_cmd(_args(ws, json=True), out=out) == 0
    assert got[0] == "would offer pool maple a refit (first-day)"
    doc = json.loads(got[1])
    assert doc["dry_run"] is True and doc["asked"][0]["would"] is True
    assert len(got) == 2


def test_the_command_prints_no_json_unless_asked(ws, monkeypatch):
    _no_onboard(monkeypatch)
    got, out = _lines()
    assert early_refit.run_cmd(_args(ws), out=out) == 0
    assert got == ["would offer pool maple a refit (first-day)"]


def test_the_command_stops_with_exit_2_when_the_cluster_cannot_be_read(tmp_path):
    got, out = _lines()
    assert early_refit.run_cmd(_args(tmp_path), out=out) == 2
    [line] = got
    assert line.startswith("STOPPED: ") and "cluster.yaml" in line

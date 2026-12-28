"""Fitting, the cost draft and baselines from today's data so far
(`--so-far`; owner, 2026-12-09: rules fitted on less than a day, if the
owner so chooses). The capture is made up by hand in the scratch workspace
(ascender/recorder/so_far.py makes the real one). Every workspace is a
scratch folder; nothing is read from a cluster."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from ascender import standing_rule, unattended
from ascender.recorder import so_far
from ascender.rules import adopt, baselines, baselines_update as bu, costdraft, library, onboard
from detectors.core import facts

import phase8_fakes as f8
from test_phase8_onboard import LIVE

TODAY = "2026-12-09"
MOMENT = "2026-12-09T06:00:00Z"
WHO = "Avery"


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    f8.write_workspace(w)
    (w / "rules").mkdir(exist_ok=True)
    p = facts.baselines_path(w, "maple")
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text("schema: baselines/1\npool: maple\nrules: {}\n")
    return w


def _capture(ws, hours=6.0, verdicts=None):
    sw = so_far.prepare(ws)
    names = sorted({m for r in library.load().rules.values() for m in r.needs + r.context})
    snap = f8.write_day(sw, TODAY, LIVE, counted=names)
    f8.write_cluster_replies(snap, TODAY)
    if verdicts is not None:
        f8.write_verdicts(sw, TODAY, "maple", verdicts)
    (snap / so_far.INFO).write_text(json.dumps({
        "schema": so_far.SCHEMA, "day": TODAY, "moment": MOMENT,
        "hours": {"maple": hours, "oak": None, "elm": None},
        "verdict": "ran" if verdicts is not None else "not run"}))
    return sw


def _v(rid, value, unit):
    return dict(f8.verdict(rid, "ok", value), unit=unit)


def test_a_fit_from_so_far_is_its_own_draft_and_says_so(ws):
    _capture(ws)
    res = onboard.onboard(ws, "maple", so_far=True, workers=1)
    assert res.folder == ws.resolve() / "rules" / "drafts" / f"onboard-maple-{TODAY}-so-far"
    assert res.fitted.is_file()                  # written straight to the workspace
    entry = yaml.safe_load(res.fitted.read_text())["pools"]["maple"]
    assert entry["fitted_on"] == f"{TODAY}-so-far"
    assert "today's data so far (6 hours" in res.report.read_text()
    assert not (ws / "snapshots").exists()       # no stored day was needed
    pv = adopt.preview(ws, pool="maple", folder=f"rules/drafts/onboard-maple-{TODAY}-so-far")
    adopt.approve(ws, pool="maple", folder=pv["folder"], digest=pv["code"], who=WHO,
                  quote=f"yes {pv['code']}")
    cur = yaml.safe_load(facts.fitted_path(ws).read_text())["pools"]["maple"]
    base, folder = adopt.base_fit(ws, "maple", cur)
    assert folder == f"rules/drafts/onboard-maple-{TODAY}-so-far" and base is not None


def test_without_a_capture_each_reader_says_how_to_make_one(ws):
    with pytest.raises(onboard.OnboardError, match="record so-far"):
        onboard.onboard(ws, "maple", so_far=True)
    with pytest.raises(costdraft.CostDraftError, match="record so-far"):
        costdraft.draft(ws, "maple", so_far=True)
    with pytest.raises(baselines.BaselineError, match="record so-far"):
        baselines.learn(ws, "maple", so_far=True)


def test_the_cost_draft_counts_requests_over_the_hours_held(ws):
    _capture(ws, hours=6.0)
    six = costdraft.draft(ws, "maple", so_far=True)
    assert six["path"] == str(ws.resolve() / "rules" / "drafts" /
                              f"onboard-maple-{TODAY}-so-far" / "cost-model.yaml")
    rps6 = yaml.safe_load(Path(six["path"]).read_text())["traffic"]["requests_per_second"]
    _capture(ws, hours=24.0)
    path24 = Path(costdraft.draft(ws, "maple", so_far=True)["path"])
    rps24 = yaml.safe_load(path24.read_text())["traffic"]["requests_per_second"]
    assert rps6 == pytest.approx(rps24 * 4, abs=0.005)        # rounded to 3 places


def test_the_cost_draft_says_the_seconds_it_divided_by(ws):
    _capture(ws, hours=6.0)
    six = yaml.safe_load(Path(costdraft.draft(ws, "maple", so_far=True)["path"]).read_text())
    assert "over 21,600 s." in six["traffic"]["provenance"]
    assert "86,400" not in six["traffic"]["provenance"]
    _capture(ws, hours=24.0)
    day = yaml.safe_load(Path(costdraft.draft(ws, "maple", so_far=True)["path"]).read_text())
    assert "over 86,400 s." in day["traffic"]["provenance"]


def test_baselines_from_so_far_scale_counts_and_say_the_hours(ws):
    _capture(ws, hours=6.0, verdicts=[_v("nixl-kv-expired-reqs", 10.0, "count"),
                                      _v("kv-utilization-cv", 0.5, "ratio")])
    doc = baselines.learn(ws, "maple", so_far=True)
    text = Path(doc["paths"]["baselines"]).read_text()
    draft = facts.baselines_from_dict(yaml.safe_load(text), "maple")
    count, ratio = draft.rule("nixl-kv-expired-reqs"), draft.rule("kv-utilization-cv")
    assert count.baseline == 40 and ratio.baseline == 0.5
    assert count.baseline_hours == 6.0 and count.baseline_days == 1 and count.early
    assert doc["so_far"]["scaled"] == ["nixl-kv-expired-reqs"]
    assert "counts scaled to 24 hours" in baselines.lines(doc)[0]


def test_baselines_need_the_rules_to_have_run_on_the_capture(ws):
    _capture(ws)
    with pytest.raises(baselines.BaselineError, match="Fit the pool first"):
        baselines.learn(ws, "maple", so_far=True)


def test_refresh_starts_from_so_far_and_moves_to_the_first_full_day(ws):
    standing_rule.turn_on(ws, who=WHO, environ={})
    _capture(ws, hours=6.0, verdicts=[_v("kv-utilization-cv", 0.5, "ratio")])
    bu.refresh(ws, pool="maple", out=lambda s: None)
    got = facts.load_baselines(ws, "maple").rule("kv-utilization-cv")
    assert got.baseline_hours == 6.0 and got.baseline == 0.5
    f8.write_verdicts(ws, TODAY, "maple", [_v("kv-utilization-cv", 0.7, "ratio")])
    bu.refresh(ws, pool="maple", out=lambda s: None)
    got = facts.load_baselines(ws, "maple").rule("kv-utilization-cv")
    assert got.baseline_hours is None and got.baseline_days == 1 and got.baseline == 0.7


@pytest.fixture()
def fresh(tmp_path, monkeypatch):
    """A workspace on day one: no rules/, baselines/ or cost-models/ yet."""
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "fresh"
    f8.write_workspace(w)
    assert not (w / "rules").exists()
    return w


def test_on_a_fresh_workspace_the_drafts_land_where_they_are_printed(fresh):
    """Issue #4: the capture comes before rules/ exists. The drafts still go
    to the workspace's rules/drafts/, `adopt` and `bootstrap cost` find them
    by the printed folder, and the next capture is not stopped."""
    from ascender.bootstrap import cost
    ws = fresh.resolve()
    sw = _capture(fresh)
    for name in so_far.FOLDERS:
        assert (ws / name).is_dir() and (sw / name).is_symlink()
    folder = f"rules/drafts/onboard-maple-{TODAY}-so-far"
    res = onboard.onboard(fresh, "maple", so_far=True, workers=1)
    assert res.folder == ws / folder and res.fitted.is_file()
    assert f"--draft {folder}`" in res.fitted.read_text()
    pv = adopt.preview(fresh, pool="maple", folder=folder)
    adopt.approve(fresh, pool="maple", folder=pv["folder"], digest=pv["code"], who=WHO,
                  quote=f"yes {pv['code']}")
    assert facts.fitted_path(fresh).is_file()
    got = costdraft.draft(fresh, "maple", so_far=True)
    assert got["path"] == str(ws / folder / "cost-model.yaml") and Path(got["path"]).is_file()
    assert cost.drafts(fresh, "maple") == [f"onboard-maple-{TODAY}-so-far"]
    assert cost.plan(fresh, "maple")["state"] == "todo"
    assert (sw / "rules").is_symlink()
    so_far.prepare(fresh)                                 # the next capture is not stopped
    assert (sw / "rules").is_symlink()


def test_so_far_drafts_never_go_through_the_scratch_links(fresh):
    sw = _capture(fresh)
    for name in so_far.FOLDERS:
        (sw / name).unlink()
    res = onboard.onboard(fresh, "maple", so_far=True, workers=1)
    got = costdraft.draft(fresh, "maple", so_far=True)
    ws = fresh.resolve()
    assert res.fitted.is_file() and res.fitted.is_relative_to(ws / "rules" / "drafts")
    assert Path(got["path"]).is_file()
    assert Path(got["path"]).is_relative_to(ws / "rules" / "drafts")
    assert not any((sw / name).exists() for name in so_far.FOLDERS)


def test_so_far_baselines_never_go_through_the_scratch_link(ws):
    sw = _capture(ws, hours=6.0, verdicts=[_v("kv-utilization-cv", 0.5, "ratio")])
    (sw / "baselines").unlink()
    doc = baselines.learn(ws, "maple", so_far=True)
    drafts = ws.resolve() / "baselines" / "maple" / "drafts"
    for key in ("baselines", "learned"):
        assert Path(doc["paths"][key]).is_file()
        assert Path(doc["paths"][key]).parent == drafts
    assert not (sw / "baselines").exists()


def test_a_so_far_fit_run_twice_is_unchanged(fresh):
    _capture(fresh)
    first = onboard.onboard(fresh, "maple", so_far=True, workers=1)
    again = onboard.onboard(fresh, "maple", so_far=True, workers=1)
    assert first.changed and not again.changed

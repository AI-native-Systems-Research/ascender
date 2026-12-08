"""Phase 5: a metric that goes re-runs discovery and fitting (Phase 8's
onboarding) for the pool it is about, as a draft in the inbox. Nothing in
use is written: rules/fitted.yaml stays as it was."""
from __future__ import annotations

import hashlib
import json

import pytest

import phase8_fakes as f8
from ascender import unattended
from ascender.changes import run
from ascender.rules import library

DAYS = f8.days(3)
LIVE = {
    "vllm:kv_cache_usage_perc": {"maple": "gauge", "oak": "gauge", "elm": "gauge"},
    "vllm:prefix_cache_hits_total": {"maple": "live"},
    "vllm:prefix_cache_queries_total": {"maple": "live"},
    "llm_d_epp_request_total": {"maple": "live", "oak": "live", "elm": "live"},
    "DCGM_FI_DEV_GPU_UTIL": {"maple": "gauge"},
}
FITTED = {"schema": "fitted/1", "pools": {}}


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    w = tmp_path / "ws"
    f8.write_workspace(w, fitted=FITTED)
    names = sorted({m for r in library.load().rules.values() for m in r.needs + r.context})
    for d in DAYS[:2]:
        f8.write_day(w, d, LIVE, counted=names)
    gone = {k: v for k, v in LIVE.items() if k != "vllm:prefix_cache_hits_total"}
    f8.write_day(w, DAYS[2], gone, counted=names)
    return w


def _run(ws):
    out = []
    assert run.run(ws, at="2026-11-23T10:00:00Z", out=out.append) == 0
    return out


def _sha(p):
    return hashlib.sha256(p.read_bytes()).hexdigest()


def _tree(ws):
    return {q.relative_to(ws).as_posix(): _sha(q)
            for top in ("changes", "inbox", "rules/drafts")
            for q in sorted((ws / top).rglob("*")) if q.is_file()}


def test_a_metric_gone_drafts_a_refit_for_its_pool_only(ws):
    fitted_before = _sha(ws / "rules" / "fitted.yaml")
    _run(ws)
    doc = json.loads(run.path_for(ws, DAYS[2]).read_text())
    gone = doc["metrics"]["maple-serving"]["gone"]
    assert [x["metric"] for x in gone] == ["vllm:prefix_cache_hits_total"]
    refit = doc["refit"]
    assert refit["ran"] is True and sorted(refit["pools"]) == ["maple"]
    p = refit["pools"]["maple"]
    folder = ws / p["folder"]
    assert p["folder"] == f"rules/drafts/onboard-maple-{DAYS[2]}"
    assert {f.name for f in folder.iterdir()} == {"fitted.yaml", "onboard.json", "report.md"}
    assert p["diff"]                    # the current fit has no entry for maple
    # the shared namespace saw no change: no draft for oak or elm
    assert not list((ws / "rules" / "drafts").glob("onboard-oak-*"))
    assert not list((ws / "rules" / "drafts").glob("onboard-elm-*"))
    # nothing in use is written
    assert _sha(ws / "rules" / "fitted.yaml") == fitted_before
    [item] = [i for i in doc["inbox"] if i["kind"] == "metric-change"]
    assert item["pool_id"] == "maple"
    assert f"{p['folder']}/report.md" in item["refs"]
    assert "discovery and fitting ran" in item["body"]
    assert "rules/fitted.yaml" in item["body"]
    assert [c["choice"] for c in item["choices"]] == ["approve", "ignore", "say"]
    # the days before had no metric change: no refit
    assert json.loads(run.path_for(ws, DAYS[1]).read_text())["refit"] is None


def test_running_twice_reads_the_draft_back_and_changes_nothing(ws):
    _run(ws)
    tree = _tree(ws)
    # a later change to the current fit does not change the day's file
    (ws / "rules" / "fitted.yaml").write_text("schema: fitted/1\npools: {}\n# edited\n")
    _run(ws)
    again = _tree(ws)
    assert tree and again == tree


def test_onboarding_that_cannot_run_says_why(ws):
    # no stored raw data on the day: not guessed, said
    from ascender.changes import metrics
    d = metrics.OnboardRefit().draft(ws, day="2099-01-01", metric_diff={"gone": [],
                                     "appeared": []}, versions=[], pools=["maple"])
    assert d["ran"] is False and d["pools"]["maple"]["ran"] is False
    assert "2099-01-01" in d["pools"]["maple"]["why"]
    assert "did not run" in metrics.draft_text(d)

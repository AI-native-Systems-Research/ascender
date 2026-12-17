"""The rules page (`ascender ui`, /rules): every rule and how each pool has
it set up, read only, on a made-up workspace.

Each test that starts a server stops only that server (never anything by
name)."""
from __future__ import annotations

import http.client
import threading
from pathlib import Path

import pytest
import yaml

import made_up_cluster as mu
from ascender import unattended
from ascender.ui import data, server
from detectors.core import facts

APPROVED_ID = "made-up-approved-preemptions-doubled"
APPROVED = [{
    "id": APPROVED_ID,
    "title": "Preemptions, doubled (a made-up approved cluster rule)",
    "family": "waste",
    "query": "2 * sum(increase(vllm:num_preemptions_total{$VLLM_SELECTOR}[$LOOKBACK]))",
    "compute": "passthrough", "unit": "count", "lookback": "1d", "confidence": "high",
    "explain": "Doubled preemptions {value} in {lookback}. Made up for a test.",
    "tags": ["waste", "approved"],
}]


def _fit(ws: Path) -> dict:
    return yaml.safe_load(facts.fitted_path(ws).read_text(encoding="utf-8"))


def _write_fit(ws: Path, doc: dict) -> None:
    facts.fitted_path(ws).write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    mu.write_workspace(w)
    doc = _fit(w)
    # alpha: one rule off, one blind, one with no levels, one with levels
    # missing, one not set up; gamma: not in the file at all.
    rules = doc["pools"]["alpha"]["rules"]
    rules["prefix-gap-a-picking-loss"] = {"state": "off", "why": "the metric is missing"}
    rules["dcgm-available"] = {"state": "blind", "why": "stuck at zero"}
    rules["epp-ready-endpoints"] = {"state": "on", "why": "only reports", "levels": {}}
    rules["prefill-pod-scrape-coverage"] = {"state": "on", "why": "levels forgotten"}
    del rules["decode-pod-scrape-coverage"]
    rules["pool-saturation-present"] = {
        "state": "on", "why": "<b>made up</b>", "threshold_source": "hand_picked",
        "threshold_note": "a note", "levels": {"warn_above": 0.6, "crit_above": 0.85}}
    del doc["pools"]["gamma"]
    _write_fit(w, doc)
    return w


def _rule(v, rid):
    return next(r for g in v["groups"] for r in g["rules"] if r["id"] == rid)


def test_each_pool_cell_says_how_the_rule_is_set_up(ws):
    v = data.rules_view(ws)
    assert v["problems"] == []
    assert v["pools"] == ["alpha", "beta", "gamma"]
    # grouped by the kind of goal each rule serves first, in the library's order
    assert [g["kind"] for g in v["groups"]] == [
        k for k in data.KIND_WORDS if k in {r["kind"] for g in v["groups"] for r in g["rules"]}]
    assert all(r["kind"] == g["kind"] == (r["serves"] or ["other"])[0]
               and r["also"] == r["serves"][1:] for g in v["groups"] for r in g["rules"])
    assert v["total"] == sum(len(g["rules"]) for g in v["groups"])
    a = {rid: _rule(v, rid)["fits"]["alpha"] for rid in (
        "prefix-gap-a-picking-loss", "dcgm-available", "epp-ready-endpoints",
        "prefill-pod-scrape-coverage", "decode-pod-scrape-coverage", "pool-saturation-present")}
    assert a["prefix-gap-a-picking-loss"]["state"] == "off"
    assert a["dcgm-available"]["state"] == "blind"
    assert a["epp-ready-endpoints"] == dict(a["epp-ready-endpoints"], state="on", levels=[],
                                            problem=None)
    assert "not run" in a["prefill-pod-scrape-coverage"]["problem"]
    assert a["decode-pod-scrape-coverage"]["state"] == "not set up"
    sat = a["pool-saturation-present"]
    assert sat["levels"] == ["warn above 0.6", "critical above 0.85"]
    assert sat["source"] == "picked by hand" and sat["note"] == "a note"
    assert v["counts"]["alpha"] == {"on": v["total"] - 3, "off": 1, "blind": 1, "not set up": 1}
    # gamma has no entry: every rule is not set up, and the pool says why
    assert v["counts"]["gamma"]["not set up"] == v["total"]
    assert "not fitted" in v["pool_info"]["gamma"]["problem"]
    # "what it checks" comes from the generic library
    assert _rule(v, "epp-ready-endpoints")["measures"]


def test_the_words_for_each_level():
    assert data.level_words({"warn_below": 38.0, "crit_below": 30, "expect_zero": True,
                             "expect_nonzero": True, "baseline_drift_warn_pct": 25,
                             "saturation_threshold": 0.6}) == [
        "warn below 38", "critical below 30", "should be 0", "should not be 0",
        "warn if it moves 25% from normal", "a real problem only when the pool is over 0.6 busy"]


def test_an_approved_cluster_rule_shows_in_its_own_group(ws):
    d = ws / facts.APPROVED_RULES_DIR
    d.mkdir(parents=True)
    (d / "50-made-up.yaml").write_text(yaml.safe_dump(APPROVED, sort_keys=False))
    doc = _fit(ws)
    doc["pools"]["beta"]["rules"][APPROVED_ID] = {"state": "on", "why": "approved",
                                                   "levels": {"warn_above": 0}}
    _write_fit(ws, doc)
    v = data.rules_view(ws)
    # not in the rule library: no kind, so it sits under "Other rules", last
    assert v["groups"][-1]["kind"] == data.OTHER
    assert [r["id"] for r in v["groups"][-1]["rules"]] == [APPROVED_ID]
    assert v["cluster_rules"] == 1
    r = _rule(v, APPROVED_ID)
    assert r["cluster_rule"] and r["fits"]["beta"]["levels"] == ["warn above 0"]
    assert r["fits"]["beta"]["outcome"] == "no result"          # no stored day yet
    assert r["fits"]["alpha"]["state"] == "not set up"


def test_a_broken_approved_rule_is_named_and_the_pack_still_shows(ws):
    d = ws / facts.APPROVED_RULES_DIR
    d.mkdir(parents=True)
    (d / "50-bad.yaml").write_text("- id: no-query\n  title: x\n")
    v = data.rules_view(ws)
    assert len(v["problems"]) == 1 and "cannot be read" in v["problems"][0]
    assert v["total"] > 30 and v["cluster_rules"] == 0


def test_a_watch_only_rule_is_marked(ws):
    (ws / "rules" / "watch-only.yaml").write_text(yaml.safe_dump({"pools": {"alpha": [
        {"source": "rule_pack", "id": "dcgm-available", "why": "seen every day"}]}}))
    r = _rule(data.rules_view(ws), "dcgm-available")
    assert r["watch_only"] == {"alpha": "seen every day"}


def _get(srv, path):
    c = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=10)
    c.request("GET", path, headers={"Host": f"127.0.0.1:{srv.port}",
                                    "Cookie": f"{srv.cookie}={srv.token}"})
    r = c.getresponse()
    out = r.status, r.read().decode("utf-8")
    c.close()
    return out


def test_the_page_shows_every_rule_and_escapes(ws):
    srv = server.UIServer(ws, environ={})
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    try:
        st, page = _get(srv, "/rules")
        assert st == 200
        assert 'href="/rules">Goals and rules</a>' in page  # the top bar, marked active
        assert "<th>alpha</th><th>beta</th><th>gamma</th>" in page
        for rid in ("prom-reachable", "pool-saturation-present", "dcgm-available"):
            assert f'<span class="cid">{rid}</span>' in page
        st, page = _get(srv, "/rules?pool=alpha")
        assert st == 200
        assert "warn above 0.6<br>critical above 0.85" in page
        assert "&lt;b&gt;made up&lt;/b&gt;" in page and "<b>made up</b>" not in page
        assert "no alert levels: it only reports a number" in page
        st, page = _get(srv, "/rules?pool=gamma")
        assert "gamma is not set up" in page
        st, page = _get(srv, "/rules?pool=%3Cscript%3E")       # unknown: all pools
        assert st == 200 and "<script>" not in page.split("</head>")[1]
    finally:
        srv.shutdown()
        srv.server_close()
        t.join(5)


# --------------------------------------------------------------------------- #
# The day's numbers, the goals, problems first, and the bars
# --------------------------------------------------------------------------- #

import json  # noqa: E402

from ascender.ui import pages  # noqa: E402


def _verdict(rid, verdict, value, fmt, thresholds=None, **kw):
    return dict({"id": rid, "verdict": verdict, "value": value, "value_fmt": fmt,
                 "unit": "ratio", "thresholds": thresholds or {}, "baseline": None,
                 "explain": f"{rid} said {fmt}"}, **kw)


def _write_day(ws, day, pool, rows):
    p = ws / "snapshots" / day / "verdict" / pool / "rule_pack" / "verdicts.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"verdicts": rows}), encoding="utf-8")


def _write_goals(ws, day, pools):
    p = ws / "snapshots" / day / "verdict" / "goals.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"pools": pools}), encoding="utf-8")


OBJECTIVE = {"status": "draft", "pools": {"alpha": {
    "priorities": ["latency", "reliability"],
    "goals": [
        {"id": "ttft", "what": "first token under 5 s", "target": "< 5 s", "priority": 2},
        {"id": "errors", "what": "few fail", "target": "< 0.2 %", "priority": 1},
        {"id": "newer", "what": "added after the day", "target": "< 1 s", "priority": 3}]}}}


@pytest.fixture
def day_ws(ws):
    """alpha: an older day and a newer one with rule results (the newer one
    wins), a stored day after them with none, and goals."""
    sat = "pool-saturation-present"               # on, warn above 0.6, crit above 0.85
    _write_day(ws, "2026-10-28", "alpha", [_verdict(sat, "ok", 0.1, "0.100")])
    _write_day(ws, "2026-10-29", "alpha", [
        _verdict(sat, "crit", 0.9, "0.900", {"warn_above": 0.6, "crit_above": 0.85},
                 baseline=0.3, drift_pct=200.0, drift_exceeded=True),
        _verdict("prom-reachable", "ok", 1.0, "1"),
        _verdict("prefix-gap-a-picking-loss", "ok", 0.99, "0.990"),    # off now
        _verdict("prefix-gap-b-filtering-loss", "error", None, "could not compute",
                 error="<i>no series</i>"),
        _verdict("prefix-reuse-availability", "warn", 80.0, "80.0%",
                 {"warn_below": 90.0}, unit="percent")])
    (ws / "snapshots" / "2026-10-30").mkdir(parents=True)
    _write_goals(ws, "2026-10-29", {"alpha": {"goals": [
        {"id": "ttft", "result": "missed", "value": 6.2, "value_text": "6.2 s",
         "target": "< 5 s"},
        {"id": "errors", "result": "met", "value": 0.01, "value_text": "0.01%",
         "slo": {"window": "1h", "budget_days": 7, "tiers": {
             "0": {"windows_missed": 2, "windows": [{}] * 24,
                   "period": {"result": "over", "budget_used": 1.5}},
             "60": {"windows_missed": 0, "windows": [{}] * 24,
                    "period": {"result": "not known", "why": "2 of 7 days missing"}}}}}]}})
    (ws / "objective.yaml").write_text(yaml.safe_dump(OBJECTIVE), encoding="utf-8")
    return ws


def test_each_cell_has_the_newest_days_number_and_result(day_ws):
    v = data.rules_view(day_ws)
    assert v["problems"] == []
    assert v["pool_info"]["alpha"]["day"] == "2026-10-29"
    assert v["newest_day"] == "2026-10-30"
    sat = _rule(v, "pool-saturation-present")["fits"]["alpha"]
    assert sat["outcome"] == "crit"
    assert sat["day"]["value"] == 0.9 and sat["day"]["baseline"] == 0.3
    assert sat["day"]["thresholds"] == sat["edges"] == {"warn_above": 0.6, "crit_above": 0.85}
    # off now: not judged, whatever that day said; no row that day: no result
    assert _rule(v, "prefix-gap-a-picking-loss")["fits"]["alpha"]["outcome"] == "not judged"
    assert _rule(v, "prefix-gap-b-filtering-loss")["fits"]["alpha"]["outcome"] == "error"
    assert _rule(v, "local-compute-share")["fits"]["alpha"]["outcome"] == "no result"
    # beta has no stored day at all
    assert v["pool_info"]["beta"]["day"] is None
    assert _rule(v, "prom-reachable")["fits"]["beta"]["outcome"] == "no result"
    assert sum(v["outcomes"]["alpha"].values()) == v["total"]


def test_goals_come_from_objective_yaml_with_the_days_results(day_ws):
    v = data.rules_view(day_ws)
    g = v["goals"]["alpha"]
    assert v["goals_status"] == "draft" and g["day"] == "2026-10-29"
    assert [r["id"] for r in g["rows"]] == ["errors", "ttft", "newer"]   # by priority
    errors, ttft, newer = g["rows"]
    assert ttft["result"] == "missed" and (ttft["op"], ttft["target_num"]) == ("<", 5.0)
    assert newer["result"] == "not checked" and newer["value"] is None
    assert errors["budget"]["tiers"] == [
        {"tier": "0", "used": 1.5, "over": True, "missed": 2, "windows": 24, "why": None},
        {"tier": "60", "used": None, "over": False, "missed": 0, "windows": 24,
         "why": "2 of 7 days missing"}]
    assert ttft["budget"] is None
    assert v["goals"]["beta"]["rows"] == []
    # the pool's ranked kinds lead its rule groups
    assert v["pool_info"]["alpha"]["kinds"][:2] == ["latency", "reliability"]
    assert v["pool_info"]["alpha"]["kinds"][-2:] == ["telemetry", data.OTHER]


def test_an_unreadable_day_is_named_and_the_page_still_shows(day_ws):
    p = day_ws / "snapshots" / "2026-10-29" / "verdict" / "alpha" / "rule_pack" / "verdicts.json"
    p.write_text("{not json", encoding="utf-8")
    (day_ws / "objective.yaml").write_text("pools: [unclosed", encoding="utf-8")
    v = data.rules_view(day_ws)
    assert any("alpha's rule results for 2026-10-29" in x for x in v["problems"])
    assert any("objective.yaml cannot be read" in x for x in v["problems"])
    assert v["goals"]["alpha"]["rows"] == []
    assert _rule(v, "pool-saturation-present")["fits"]["alpha"]["outcome"] == "no result"


def test_the_bar_has_its_zones_a_dot_and_normal():
    svg = pages._bar(0.9, {"warn_above": 0.6, "crit_above": 0.85}, dot="o-crit",
                     label="x", normal=0.3, unit="ratio")
    assert svg.count('class="z-ok"') == svg.count('class="z-warn"') == 1
    assert svg.count('class="z-crit"') == 1 and 'class="normal"' in svg
    assert 'class="dot o-crit"' in svg and "style" not in svg      # the CSP forbids inline style
    # a ratio that stays in 0..1 is drawn on 0..1: 0.9 sits at 90% of the width
    w = pages.BAR_W - 2 * pages.BAR_PAD
    assert f'cx="{pages.BAR_PAD + 0.9 * w:.1f}"' in svg
    # below levels: critical on the left
    low = pages._bar(80.0, {"warn_below": 90.0, "crit_below": 50.0}, dot="o-warn", label="x")
    assert low.index("z-crit") < low.index("z-warn") < low.index("z-ok")
    # no levels, no number, or OK only at one point ("warn above 0"): no bar
    assert pages._bar(3.0, {}, dot="o-ok", label="x") == ""
    assert pages._bar(None, {"warn_above": 1.0}, dot="o-ok", label="x") == ""
    assert pages._bar(0.0, {"warn_above": 0.0, "crit_above": 10.0}, dot="o-ok", label="x") == ""
    assert pages._bar(20.0, {"warn_above": 20.0, "warn_below": 20.0}, dot="o-ok", label="x") == ""


def test_the_pool_page_shows_goals_then_rules_problems_first(day_ws):
    v = data.rules_view(day_ws)
    ctx = pages.Ctx(str(day_ws), "made-up", "t", "f", "now")
    page = pages.rules_page(ctx, v, "alpha")
    body = page.split("</header>")[1]
    assert body.index("<h2>Goals") < body.index("<h2>Rules")
    assert "2026-10-30 is stored, but its rules have not run yet" in body
    assert "still a draft" in body and "6.2 s" in body and "missed" in body
    assert "150%</span> used" in body and "2 of 24 hours missed" in body
    assert "not known: 2 of 7 days missing" in body
    # latency (alpha's first kind) comes before reliability; telemetry after both
    h3 = [b.split("<")[0].strip() for b in body.split('<h3 class="group">')[1:]]
    assert h3[:2] == ["Latency", "Reliability"] and h3.index("Can the numbers be trusted") > 1
    # inside a group, a critical rule comes before an OK one
    group = next(g for g in v["groups"] if g["kind"] == _rule(v, "pool-saturation-present")["kind"])
    ids = [r["id"] for r in sorted(group["rules"], key=lambda r: pages._rank(r, ["alpha"]))]
    assert ids[0] == "pool-saturation-present"
    assert '<span class="res o-crit"' in body and '<svg class="bar"' in body
    assert "(+200%)" in body                                         # drift from normal
    assert "(it read 0.990)" in body                                 # off now, older number
    # a rule's own words are escaped, wherever they show
    assert "&lt;i&gt;no series&lt;/i&gt;" in body and "<i>no series</i>" not in body
    # the all-pools view: a column per pool, the number in each
    allp = pages.rules_page(ctx, v, "").split("</header>")[1]
    assert "<th>Pool</th>" in allp and '<span class="res o-crit"' in allp


def _busy_day(ws):
    """alpha's ttft missed in busy periods only, and the day's busy.json."""
    from datetime import datetime, timezone
    start = int(datetime(2026, 10, 29, tzinfo=timezone.utc).timestamp())
    p = ws / "snapshots" / "2026-10-29" / "verdict" / "goals.json"
    doc = json.loads(p.read_text(encoding="utf-8"))
    ttft = doc["pools"]["alpha"]["goals"][0]
    ttft.update(result="met", value=4.1, value_text="4.1 s")
    ttft["sets"] = {
        "pressure": {"result": "missed", "value": 6.8, "value_text": "6.8 s", "minutes": 42,
                     "windows": 2, "worst": {"start_text": "14:20", "end_text": "14:55"},
                     "per_window": [{"id": "pressure-1420"}]},
        "peak": {"result": "not known", "why": "fewer than 100 requests"}}
    doc["pools"]["alpha"]["goals"][1]["sets"] = {
        "pressure": {"result": "none", "why": "no busy period today"}}
    p.write_text(json.dumps(doc), encoding="utf-8")
    bp = ws / "snapshots" / "2026-10-29" / "verdict" / "busy.json"
    bp.write_text(json.dumps({"schema": "busy/1", "pools": {"alpha": {
        "result": "found", "edge": {"saturation": 0.75},
        "sets": {"pressure": [{"id": "pressure-1420", "start": start + 14 * 3600 + 1200,
                               "end": start + 14 * 3600 + 3300, "start_text": "14:20",
                               "end_text": "14:55"}],
                 "peak": [{"id": "peak-1400", "start": start + 14 * 3600,
                           "end": start + 15 * 3600, "start_text": "14:00",
                           "end_text": "15:00"}]}}}}), encoding="utf-8")


def test_the_goals_table_has_a_busy_cell_and_each_pool_a_busy_strip(day_ws):
    _busy_day(day_ws)
    v = data.rules_view(day_ws)
    assert v["problems"] == []
    g = v["goals"]["alpha"]
    errors, ttft, newer = g["rows"]
    assert [b["set"] for b in ttft["busy"]] == ["pressure", "peak"]
    assert ttft["busy"][0] == {"set": "pressure", "result": "missed", "value_text": "6.8 s",
                               "minutes": 42, "windows": 2, "why": None,
                               "worst": "14:20-14:55 UTC", "most_of_day": False}
    assert errors["busy"][0]["result"] == "none" and newer["busy"] is None
    strip = g["busy"]
    assert strip["day"] == "2026-10-29" and strip["edge"] == 0.75
    [w] = strip["pressure"]
    assert w["from"] == pytest.approx((14 * 3600 + 1200) / 86400)
    assert v["goals"]["beta"]["busy"] is None
    ctx = pages.Ctx(str(day_ws), "made-up", "t", "f", "now")
    body = pages.rules_page(ctx, v, "alpha").split("</header>")[1]
    assert "<th>Busy periods</th>" in body
    assert "<b>Busy:</b> <span class=\"tag o-crit\">missed</span> 6.8 s · 42 min" in body
    assert "worst 14:20-14:55 UTC" in body and "none today" in body
    assert "not known</span> <span class=\"muted small\">(fewer than 100 requests)" in body
    assert "not checked on busy periods" in body                    # the newer goal
    assert '<svg class="busy-strip"' in body and 'class="busy-p"' in body
    assert "busy: 14:20-14:55; busiest hour: 14:00-15:00 UTC" in body
    assert "style=" not in body.split('<svg class="busy-strip"')[1].split("</svg>")[0]


def test_no_busy_json_draws_no_strip_and_old_days_still_show(day_ws):
    v = data.rules_view(day_ws)
    assert v["goals"]["alpha"]["busy"] is None
    ctx = pages.Ctx(str(day_ws), "made-up", "t", "f", "now")
    body = pages.rules_page(ctx, v, "alpha").split("</header>")[1]
    assert "<th>Busy periods</th>" in body and "busy-strip" not in body
    assert body.count("not checked on busy periods") == 3


def _busy_set(ws, unit, value, target=None):
    """The busy set as goals.judge_set writes it: its unit and each window's value."""
    p = ws / "snapshots" / "2026-10-29" / "verdict" / "goals.json"
    doc = json.loads(p.read_text(encoding="utf-8"))
    g = doc["pools"]["alpha"]["goals"][0]
    if target:
        g["target"] = target
    g["sets"]["pressure"].update(unit=unit, per_window=[
        {"id": "pressure-1420", "value": value, "result": "missed", "value_text": "6.8 s"}])
    p.write_text(json.dumps(doc), encoding="utf-8")


def test_a_busy_goal_flag_draws_its_evidence_line(day_ws):
    _busy_day(day_ws)
    _busy_set(day_ws, "s", 6.8)
    case = {"signals": [{"source": "busy", "days": ["2026-10-29"],
                         "key": {"source": "busy", "goal": "ttft", "set": "pressure",
                                 "pool": "alpha", "cluster": "made-up"}},
                        {"source": "goal", "days": ["2026-10-29"], "key": {"goal": "ttft"}}]}
    [rec] = data.busy_lines(day_ws, case)
    assert rec["check"] == "busy" and rec["title"] == "ttft during busy periods"
    assert rec["unit"] == "seconds" and rec["target"]["value"] == 5.0 and len(rec["busy"]) == 1
    [pt] = rec["lines"][0]["points"]
    assert pt["value"] == 6.8 and pt["state"] == "missed"
    assert rec["caption"].startswith("missed during busy periods (6.8 s over 42 min")
    html = pages._busy_lines([rec])
    assert '<svg class="ev"' in html and 'class="ev-miss"' in html
    assert 'class="ev-target"' in html and 'class="ev-busy"' in html
    assert "Busy periods (the goal" in pages._section("Busy periods (the goal on each busy "
                                                     "window)", html)
    # a goal in ms is drawn in seconds, its target too (never dropped for its unit)
    _busy_set(day_ws, "ms", 6800.0, target="< 5000 ms")
    [rec] = data.busy_lines(day_ws, case)
    assert rec["unit"] == "seconds" and rec["target"]["value"] == 5.0
    assert rec["lines"][0]["points"][0]["value"] == 6.8


def test_the_judged_with_note_shows_only_when_the_levels_changed(day_ws):
    doc = _fit(day_ws)
    doc["pools"]["alpha"]["rules"]["pool-saturation-present"]["levels"] = {
        "warn_above": 0.7, "crit_above": 0.85, "baseline_drift_warn_pct": 20}
    _write_fit(day_ws, doc)
    v = data.rules_view(day_ws)
    cells = {rid: _rule(v, rid)["fits"]["alpha"] for rid in
             ("pool-saturation-present", "prefix-reuse-availability")}
    assert "warn above 0.6, critical above 0.85" in pages._levels_cell(
        cells["pool-saturation-present"])
    # same numeric levels (only words like "should be 0" added): no note
    assert "judged with" not in pages._levels_cell(cells["prefix-reuse-availability"])


# ---- the SLO check and the traffic shape: a line each -------------------- #

def _shape_doc(ws, day, pool, *, fires=(), missing=0, bands=None, why=None):
    from ascender import shape as shape_mod
    dims = {"tier_mix": {"parts": {part: {"value": 0.5, "normal": 0.2, "change": 0.3,
                                          "band": 0.1, "outside": True, "fires": True}
                                   for part in fires}}}
    vals = ({d: {"why": why} for d in shape_mod.DIMENSIONS} if why
            else {"tier_mix": {"parts": {"0": 0.5}}})
    doc = {"pools": {pool: {"settings": {"bands": bands or {}}, "values": vals,
                            "compare": {"missing_days": [{"day": "x"}] * missing,
                                        "dimensions": dims}}}}
    p = shape_mod.path_for(ws, day)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(doc), encoding="utf-8")


def _finding_with(ws, fp, *, closed=False):
    from ascender.cases import store
    q = store.LocalWorkQueue(ws)
    c = store.new_case(case_id="alpha-20261029-made-up", cluster_id="made-up", pool_id="alpha",
                       namespace=None, title="<b>Made-up</b> finding", cause_label="made-up",
                       baseline={"snapshot_id": "2026-10-29"}, goal={"goal_id": None},
                       opened_by="the agent", opened_from="signals", at="2026-10-29T00:00:00Z")
    store.add_signal(c, {"fingerprint": fp, "snapshot_id": "2026-10-29",
                         "key": {"source": "slo", "pool": "alpha"}, "level": "missed"})
    if closed:
        c["status"] = "closed"
    q.save(c)


def _flags(ws, day, flags):
    p = ws / "signals" / f"{day}.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"signals": flags}), encoding="utf-8")


def test_the_page_says_the_slo_check_and_the_shape_alert_run(day_ws):
    _shape_doc(day_ws, "2026-10-29", "alpha", fires=["0"], missing=2)
    _flags(day_ws, "2026-10-29", [{"fingerprint": "sig-x", "source": "slo", "pool_id": "alpha"}])
    _finding_with(day_ws, "sig-x", closed=True)
    v = data.rules_view(day_ws)
    w = v["watching"]["alpha"]
    assert w["slo"]["goals"] == 1 and w["slo"]["per_tier"] == ["errors"]
    assert w["slo"]["missed"] == [{"goal": "errors", "tier": "0", "hours": 2}]
    assert w["slo"]["over"] == [{"goal": "errors", "tier": "0", "used": 1.5}]
    assert w["slo"]["not_known"] == 1 and w["slo"]["on"] is False
    # Issue #148: the short ID and the measured part of the title come too.
    assert w["slo"]["findings"] == [{"id": "alpha-20261029-made-up",
                                     "case_id": "alpha-20261029-made-up",
                                     "title": "<b>Made-up</b> finding", "open": False,
                                     "short_id": "F-1",
                                     "measured": "pool alpha, first seen 2026-10-29"}]
    assert w["shape"]["changes"] == [{"what": "tier mix", "dimension": "tier_mix", "part": "0"}]
    ctx = pages.Ctx(str(day_ws), "made-up", "t", "f", "now")
    body = pages.rules_page(ctx, v, "alpha").split("</header>")[1]
    assert body.index("<h2>Goals") < body.index("<h2>Also watched every day") < body.index("<h2>Rules")
    slo, shape = body.split('<section class="wcard')[1:3]
    # the SLO card: red, with an icon and words in its pill, never colour alone
    assert slo.startswith(' o-crit"') and "SLO check" in slo
    assert '<span class="pill o-crit"><span class="pill-icon" aria-hidden="true">✕</span>1 over budget' in slo
    assert '<div class="fig-v o-warn">2</div><div class="fig-l">hours missed' in slo
    assert '<div class="fig-v o-crit">1</div><div class="fig-l">budgets spent' in slo
    assert '<div class="fig-v">1</div><div class="fig-l">goals tracked' in slo
    assert "<b>errors, tier 0</b> <span class=\"res o-crit\">150%</span> of the budget used" in slo
    assert '<svg class="bar"' in slo and "2 hours missed" in slo and "1 budget is not known" in slo
    assert 'href="/case/alpha-20261029-made-up"' in slo and ">done</span>" in slo
    assert "&lt;b&gt;Made-up&lt;/b&gt;" in slo                     # a title is escaped
    assert ("&lt;b&gt;Made-up&lt;/b&gt; finding: pool alpha, first seen 2026-10-29</a>"
            in slo and '<span class="sid">F-1</span> · ' in slo)
    assert "Checked 2026-10-29 · hour by hour · 7-day budget · per tier: errors" in slo
    assert "watch only" in slo and "turned_on: [slo]" in slo       # not turned on yet
    # the shape card: amber, its changed chip marked, the missing days counted
    assert shape.startswith(' o-warn"') and "1 changed" in shape
    assert '<div class="fig-v o-warn">5 of 7</div><div class="fig-l">days compared' in shape
    assert '<span class="chip changed" title="changed">! tier mix (0)</span>' in shape
    assert '<span class="chip" title="tracked, no change">request rate</span>' in shape
    assert "No bands set yet" in shape and "turned_on: [shape]" in shape
    # beta: no goals, no shape day
    allp = pages.rules_page(ctx, v, "").split("</header>")[1]
    assert '<h3 class="wpool">beta</h3>' in allp
    beta = allp.split('<h3 class="wpool">beta</h3>')[1].split('<h3 class="wpool">')[0]
    assert "No goals in objective.yaml" in beta and "Not checked on any stored day yet" in beta
    assert beta.count("not checked</span>") == 5      # SLO, shape, tiers, stalls, routers


def test_turned_on_checks_say_they_open_findings(day_ws):
    (day_ws / "rules").mkdir(exist_ok=True)
    (day_ws / "rules" / "watch-only.yaml").write_text(
        "turned_on: [slo, shape, tiers, stalls, routers]\n")
    _shape_doc(day_ws, "2026-10-29", "alpha", bands={"tier_mix": 0.1, "cached_share": 0.05})
    body = pages._watching_panel(data.rules_view(day_ws), "alpha")
    assert body.count("opens findings") == 5 and "turned_on" not in body
    shape = body.split('<section class="wcard')[2]
    assert shape.startswith(' o-ok"') and "No change" in shape
    assert '<div class="fig-v">2</div><div class="fig-l">bands set' in shape
    assert "No bands set yet" not in shape


def test_a_shape_day_that_could_not_be_read_says_why(day_ws):
    _shape_doc(day_ws, "2026-10-29", "alpha", why="the traffic check stopped this pool")
    body = pages._watching_panel(data.rules_view(day_ws), "alpha")
    assert "cannot be read</span>" in body
    assert "2026-10-29: the traffic check stopped this pool" in body


# ---- the tier check: a card ----------------------------------------------- #

def _tiers_doc(ws, day, pool, *, findings=(), result=None, why=None):
    from ascender import tiers as tiers_mod
    pairs = [{"level": "0.875 to 0.9375", "higher": "60", "lower": "40", "result": "protected"}]
    p = {"result": result or ("flagged" if findings else "clear"),
         "flow_control": {"summary": "flow control: on; holdback ceilings tier 60 0.9375"},
         "levels": {"edges": [0.5, 0.875, 0.9375]}, "tiers": ["60", "40", "0"],
         "checks": {"pairs": [] if why else pairs,
                    "targets": [] if why else [{"level": "0.875 to 0.9375", "tier": "40",
                                                "result": "within"}]},
         "moments": [] if why else [{"start": "02:04:30", "end": "02:05:30", "steps": 2,
                                     "peak": 0.95, "peak_at": "02:04:30",
                                     "peak_stage": "prefill",
                                     "tiers": {"60": {"requests": 1520, "slowdown": 7.7}}}],
         "findings": list(findings)}
    if why:
        p = {"result": "not known", "why": why, "flow_control": p["flow_control"]}
    path = tiers_mod.path_for(ws, day)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"pools": {pool: p}}), encoding="utf-8")


SQUEEZE = {"kind": "squeezed", "tier": "60", "lower": "40", "measure": "prefill",
           "level": "0.9375 and up", "slowdown": {"60": 7.7, "40": 2.0},
           "p95": {"60": 27.87, "40": 6.0}, "cause": {"kind": "own burst"},
           "cause_text": "tier 60's own burst: its arrivals rose and the lower tiers' did not"}


def test_the_tier_card_shows_each_tiers_state_and_its_flags(day_ws):
    _tiers_doc(day_ws, "2026-10-29", "alpha", findings=[SQUEEZE])
    _flags(day_ws, "2026-10-29", [{"fingerprint": "sig-x", "source": "tiers",
                                   "pool_id": "alpha"}])
    _finding_with(day_ws, "sig-x")
    v = data.rules_view(day_ws)
    t = v["watching"]["alpha"]["tiers"]
    assert t["day"] == "2026-10-29" and t["moments"] == 1 and t["busy_minutes"] == 1.0
    assert [(x["tier"], x["state"]) for x in t["tiers"]] == [
        ("60", "squeezed"), ("40", "ok"), ("0", "not judged")]
    assert t["findings"][0]["id"] == "alpha-20261029-made-up"
    card = pages._watching_panel(v, "alpha").split('<section class="wcard')[3]
    assert card.startswith(' o-warn"') and "Priority tiers" in card and "1 flagged" in card
    assert '<span class="chip changed" title="squeezed">! tier 60: squeezed</span>' in card
    assert '<span class="chip" title="held up">tier 40: held up</span>' in card
    assert '<span class="chip muted" title="not judged: the lowest tier' in card
    assert ">tier 0: not judged</span>" in card
    assert "tier 60 was squeezed at saturation 0.9375 and up" in card
    assert "worst at 02:04:30 to 02:05:30 UTC" in card
    assert "levels at 0.5, 0.875, 0.9375" in card and "flow control: on" in card
    assert "watch only" in card and "turned_on: [tiers]" in card
    assert 'href="/case/alpha-20261029-made-up"' in card


def test_a_calm_tier_day_says_the_tiers_held_up(day_ws):
    (day_ws / "rules").mkdir(exist_ok=True)
    (day_ws / "rules" / "watch-only.yaml").write_text("turned_on: [tiers]\n")
    _tiers_doc(day_ws, "2026-10-29", "alpha")
    card = pages._watching_panel(data.rules_view(day_ws), "alpha").split(
        '<section class="wcard')[3]
    assert card.startswith(' o-ok"') and "Tiers held up" in card and "opens findings" in card


def test_a_tier_day_that_is_not_known_says_why(day_ws):
    _tiers_doc(day_ws, "2026-10-29", "alpha", why="no saturation data: no series")
    card = pages._watching_panel(data.rules_view(day_ws), "alpha").split(
        '<section class="wcard')[3]
    assert "not known</span>" in card and "2026-10-29: no saturation data: no series" in card


def test_an_early_baseline_is_marked_beside_its_drift():
    cell = {"outcome": "problem", "day": {
        "baseline": 0.3, "unit": "ratio", "value": 0.9, "drift_pct": 200.0,
        "drift_exceeded": True, "baseline_date": "2026-10-29",
        "baseline_early": "from 2 day(s)"}}
    html = pages._normal_cell(cell)
    assert ">early<" in html and "from 2 day(s)" in html
    cell["day"]["baseline_early"] = None
    assert "early" not in pages._normal_cell(cell)


# ---- the evidence lines (ascender/evidence.py) ---------------------------- #

EV_DAY = "2026-10-29"


def _ev_day(ws):
    """alpha on 2026-10-29: a goal whose id needs escaping with hourly SLO
    windows (a miss, a gap, a wild window), a shape day with a band, and a
    tier day with a trace and a busy moment."""
    from ascender import shape as shape_mod, tiers as tiers_mod
    gid = 'lat<i>"x'
    obj = {"status": "draft", "pools": {"alpha": {"goals": [
        {"id": gid, "what": "first token", "target": "< 5 s", "priority": 1}]}}}
    (ws / "objective.yaml").write_text(yaml.safe_dump(obj), encoding="utf-8")
    wins = [{"start": f"{h:02d}:00", "requests": 500, "share": 0.02, "result": "met"}
            for h in range(24)]
    wins[3] = {"start": "03:00", "result": "not known", "why": "a <gap> in the data"}
    wins[5] = {"start": "05:00", "requests": 500, "share": 0.07, "result": "missed"}
    wins[9] = {"start": "09:00", "requests": 500, "share": 0.9, "result": "missed"}  # wild
    _write_goals(ws, EV_DAY, {"alpha": {"goals": [{
        "id": gid, "result": "met", "value": 3.0, "value_text": "3.0 s",
        "slo": {"window": "1h", "budget_days": 7, "per": "tier", "tiers": {"2": {
            "allowed_share": 0.05, "windows_missed": 2, "windows": wins,
            "worst": {"start": "09:00", "share": 0.9, "burn": 18, "requests": 500},
            "day": {"requests": 11500}, "period": {"result": "within", "budget_used": 0.4}}}}}]}})
    sp = shape_mod.path_for(ws, EV_DAY)
    sp.write_text(json.dumps({"pools": {"alpha": {
        "settings": {"bands": {"request_rate_peak": 1.5}},
        "values": {"request_rate_mean": {"parts": {"all": 2.0}, "hours": [2.0] * 24},
                   "request_rate_peak": {"parts": {"all": 3.0}},
                   "answer_tokens_p50": {"parts": {"0": 300.0}}},
        "compare": {"missing_days": [], "dimensions": {
            "request_rate_mean": {"parts": {"all": {"value": 2.0, "normal": 2.0}}},
            "request_rate_peak": {"parts": {"all": {"value": 3.0, "normal": 2.5, "band": 1.5,
                                                    "outside": False}}},
            "answer_tokens_p50": {"parts": {"0": {"value": 300.0, "normal": 290.0}}}}}}}}),
        encoding="utf-8")
    tp = tiers_mod.path_for(ws, EV_DAY)
    tp.write_text(json.dumps({"pools": {"alpha": {
        "result": "clear", "settings": {"slowdown": 1.5}, "tiers": ["60", "40"],
        "levels": {"edges": [0.5, 0.75, 1.0]}, "checks": {"pairs": [], "targets": []},
        "moments": [{"start": "05:10", "end": "05:40", "steps": 60}], "findings": [],
        "calm": {"used": {"measures": {"ttft": {"60": {"p95": 0.5}, "40": {"p95": 1.0}}}}},
        "trace": {"measure": "ttft", "length": "1h", "min_point_requests": 20, "tiers": {
            "60": {"requests": [100] * 24, "p95": [0.5] * 5 + [1.0] + [0.5] * 18},
            "40": {"requests": [100] * 24, "p95": [1.0] * 24}}}}}}), encoding="utf-8")
    return gid


def test_each_card_and_goal_row_has_its_evidence_line(day_ws):
    gid = _ev_day(day_ws)
    v = data.rules_view(day_ws)
    assert v["problems"] == []
    row = v["goals"]["alpha"]["rows"][0]
    assert list(row["evidence"]) == ["2"] and row["evidence"]["2"]["key"]["goal"] == gid
    shape_ev = v["watching"]["alpha"]["shape"]["evidence"]
    assert [(x["label"], x["show"]) for x in shape_ev] == [
        ("request rate, hour by hour", True), ("request rate, day by day", True),
        ("busiest hour's rate", True), ("typical answer size (0)", False)]
    ctx = pages.Ctx(str(day_ws), "made-up", "t", "f", "now")
    page = pages.rules_page(ctx, v, "alpha")
    body = page.split("</header>")[1]
    goals = body.split("<h2>Goals")[1].split("<h2>Also watched")[0]
    slo_card, shape_card, tier_card = body.split('<section class="wcard')[1:4]
    assert '<svg class="ev"' in goals
    assert '<svg class="ev"' in shape_card and '<svg class="ev"' in tier_card
    assert '<details class="evmore"><summary class="small">All numbers (1)' in shape_card
    assert "squeeze level" not in slo_card                  # the SLO card stays short
    # the CSP: no inline style anywhere on the page
    assert "style=" not in page
    # file text is escaped in the aria-label and the hover titles
    assert 'lat&lt;i&gt;&quot;x' in goals and 'lat<i>"x' not in goals
    assert "a &lt;gap&gt; in the data" in goals and "<gap>" not in goals
    # the SLO line: a gap at 03:00 breaks it (two pieces), the wild window is capped
    svg = goals.split('<svg class="ev"')[1].split("</svg>")[0]
    assert svg.count('<polyline class="ev-line"') == 2
    assert svg.count('class="ev-up"') == 1 and svg.count('class="ev-miss"') == 2
    assert svg.count('class="ev-hit"') == 24 and 'class="ev-target"' in svg
    assert 'class="ev-busy"' in svg                          # the tier check's busy moment
    # the tier chart: a line per tier, named by text
    assert ">tier 60</text>" in tier_card and ">tier 40</text>" in tier_card
    assert 'class="ev-base"' in tier_card and 'class="ev-target"' in tier_card
    assert "How to read the bars" in body and "ascender evidence --day D --pool P" in body


def test_the_lines_shade_the_busy_periods_from_busy_json(day_ws):
    gid = _ev_day(day_ws)
    from datetime import datetime, timezone
    t0 = datetime(2026, 10, 29, tzinfo=timezone.utc).timestamp()
    (day_ws / "snapshots" / EV_DAY / "verdict" / "busy.json").write_text(json.dumps(
        {"schema": "busy/1", "pools": {"alpha": {"result": "found", "sets": {
            "pressure": [{"id": "pressure-0800", "start": t0 + 8 * 3600,
                          "end": t0 + 8 * 3600 + 1800}], "peak": []}}}}), encoding="utf-8")
    v = data.rules_view(day_ws)
    assert v["problems"] == []
    want = [{"start": t0 + 8 * 3600, "end": t0 + 8 * 3600 + 1800}]
    row = v["goals"]["alpha"]["rows"][0]
    assert row["evidence"]["2"]["key"]["goal"] == gid and row["evidence"]["2"]["busy"] == want
    assert v["watching"]["alpha"]["tiers"]["evidence"][0]["busy"] == want
    hourly = v["watching"]["alpha"]["shape"]["evidence"][0]
    assert hourly["label"] == "request rate, hour by hour" and hourly["record"]["busy"] == want


def test_an_old_tier_day_says_how_to_add_its_line(day_ws):
    _tiers_doc(day_ws, "2026-10-29", "alpha")
    card = pages._watching_panel(data.rules_view(day_ws), "alpha").split(
        '<section class="wcard')[3]
    assert "it was checked before lines were saved" in card
    assert "ascender tiers check --day 2026-10-29 --redo adds it" in card
    assert 'class="ev-busy"' in card                         # the busy moment still shows


def test_a_broken_tier_file_names_one_problem_and_the_page_still_shows(day_ws):
    _ev_day(day_ws)
    from ascender import tiers as tiers_mod
    tiers_mod.path_for(day_ws, EV_DAY).write_text("{broken", encoding="utf-8")
    v = data.rules_view(day_ws)
    assert sum("The tier check of 2026-10-29 cannot be read" in p for p in v["problems"]) == 1
    row = v["goals"]["alpha"]["rows"][0]
    assert row["evidence"]["2"]["busy_note"] == "busy periods not known: no tier check that day"
    ctx = pages.Ctx(str(day_ws), "made-up", "t", "f", "now")
    assert '<svg class="ev"' in pages.rules_page(ctx, v, "alpha")


def test_the_pool_page_shows_the_routers_and_their_shares(day_ws):
    """Backlog item 3: an active-active pool's routers, one small line."""
    import json as _json
    p = day_ws / "snapshots" / "2026-10-29" / "verdict" / "summary.json"
    p.write_text(_json.dumps({"cluster_checks": {"traffic": {"pools": {"alpha": {
        "status": "ok", "mode": "active-active", "epps": ["alpha-epp-1", "alpha-epp-2"],
        "shares": {"alpha-epp-1": 0.52, "alpha-epp-2": 0.48}}}}}}), encoding="utf-8")
    v = data.rules_view(day_ws)
    assert v["pool_info"]["alpha"]["routers"] == (
        "Routers (active-active): alpha-epp-1 52%, alpha-epp-2 48% (2026-10-29)")
    ctx = pages.Ctx(str(day_ws), "made-up", "t", "f", "now")
    body = pages.rules_page(ctx, v, "alpha").split("</header>")[1]
    assert "Routers (active-active): alpha-epp-1 52%, alpha-epp-2 48%" in body
    assert "mixed" not in body.split("Routers (active-active)")[1].split("</p>")[0]

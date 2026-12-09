"""Phase 8: baselines learned from stored days (drafts only; early until a
week), and rule health (always fires, never fires, keeps leading to nothing
to do)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from ascender.rules import baselines, health
from detectors.core import facts

import phase8_fakes as f8
from phase4_fakes import world  # noqa: F401  (fixture)

DAYS = f8.days(8)


@pytest.fixture()
def ws(tmp_path):
    w = tmp_path / "ws"
    f8.write_workspace(w)
    for i, d in enumerate(DAYS):
        vs = [f8.verdict("kv-utilization-cv", "warn", 0.6 + i / 100),
              f8.verdict("prefill-kv-imbalance", "ok", 1.5 + (i % 3) / 10),
              f8.verdict("prom-reachable", "ok", 1.0),
              f8.verdict("mfu-metrics-structurally-dead", "warn", 0.0),
              f8.verdict("latency-predictor-absent", "absent"),
              f8.verdict("gpu-miss-reason-shares", "ok", None,
                         {"filtered": 80.0 + i, "uncached": 5.0})]
        if i >= 3:   # a rule with only 5 days of numbers
            vs.append(f8.verdict("queue-size-cv", "ok", 3.0 + i))
        else:
            vs.append(f8.verdict("queue-size-cv", "not_recorded"))
        f8.write_verdicts(w, d, "maple", vs)
    fit = {"schema": "fitted/1", "pools": {"maple": {"rules": {
        "prefill-kv-imbalance": {"state": "on", "why": "test", "levels": {"warn_above": 20}},
        "kv-utilization-cv": {"state": "on", "why": "test", "levels": {"warn_above": 0.5}}}}}}
    (w / "rules").mkdir()
    (w / "rules" / "fitted.yaml").write_text(yaml.safe_dump(fit), encoding="utf-8")
    (w / "baselines" / "maple").mkdir(parents=True)
    (w / "baselines" / "maple" / "rule-pack.yaml").write_text(yaml.safe_dump({
        "schema": "baselines/1", "pool": "maple",
        "rules": {"kv-utilization-cv": {"baseline": 0.5}}}), encoding="utf-8")
    return w


def test_baselines_are_medians_and_missing_is_never_zero(ws):
    doc = baselines.learn(ws, "maple")
    r = doc["rules"]
    assert r["kv-utilization-cv"]["median"] == pytest.approx(0.635)
    assert r["kv-utilization-cv"]["change_pct"] == pytest.approx(27.0)
    assert r["gpu-miss-reason-shares"]["by_label"]["filtered"]["median"] == pytest.approx(83.5)
    assert r["latency-predictor-absent"]["days_with_value"] == 0
    assert r["queue-size-cv"]["days_with_value"] == 5
    assert r["queue-size-cv"]["values"][DAYS[0]] is None
    draft = yaml.safe_load(Path(doc["paths"]["baselines"]).read_text(encoding="utf-8"))
    assert "latency-predictor-absent" not in draft["rules"]
    facts.baselines_from_dict(draft, "maple", "draft")


def test_a_rule_under_a_week_is_early_not_watch_only(ws):
    doc = baselines.learn(ws, "maple")
    assert doc["early"] == ["queue-size-cv"]
    assert doc["rules"]["kv-utilization-cv"]["week"] is True
    assert "watch_only" not in doc["paths"]
    assert not (ws / "rules" / "drafts" / "watch-only-maple.yaml").exists()
    draft = facts.baselines_from_dict(yaml.safe_load(
        Path(doc["paths"]["baselines"]).read_text(encoding="utf-8")), "maple", "draft")
    early = draft.rule("queue-size-cv")
    assert early.baseline_days == 5 and early.early and early.early_words() == "from 5 day(s)"
    week = draft.rule("kv-utilization-cv")
    assert week.baseline_days == 8 and not week.early and week.early_words() is None
    assert any("early (under 7 days)" in line for line in baselines.lines(doc))


def test_drafts_are_not_read_as_the_pools_facts_and_nothing_in_use_moves(ws):
    before = f8.tree(ws)
    doc = baselines.learn(ws, "maple")
    assert all("drafts" not in p.relative_to(ws).parts for p in facts.fact_files(ws))
    after = f8.tree(ws)
    assert all(after[p] == before[p] for p in before)
    assert facts.load_baselines(ws, "maple").rule("kv-utilization-cv").baseline == 0.5
    again = baselines.learn(ws, "maple")
    assert f8.tree(ws) == after and again["paths"] == doc["paths"]


def test_baselines_can_come_from_a_replay(ws, tmp_path):
    rp = tmp_path / "replay.json"
    rp.write_text(json.dumps({"by_day": [
        {"day": d, "partial_7d": None, "rules": {"new-rule": {"replay": {
            "verdict": "ok", "value": float(i)}}}} for i, d in enumerate(DAYS)]}))
    doc = baselines.learn(ws, "maple", replay_file=rp)
    assert doc["rules"]["new-rule"]["median"] == pytest.approx(3.5)


def test_health_flags_rules_that_always_fire_never_fire_or_are_never_judged(ws):
    baselines.learn(ws, "maple")
    doc = health.check(ws, "maple")
    r = doc["rules"]
    assert r["kv-utilization-cv"]["flags"] == ["always fires"]
    assert "learned median" in r["kv-utilization-cv"]["advice"]
    assert r["mfu-metrics-structurally-dead"]["flags"] == \
        ["always fires, as designed (a standing check)"]
    assert r["prefill-kv-imbalance"]["flags"] == \
        ["never fires: warn above 20, but the highest day was 1.7"]
    assert r["prom-reachable"]["flags"] == \
        ["quiet, as expected (a health check, or zero is healthy)"]
    assert r["latency-predictor-absent"]["flags"][0].startswith("never judged")
    assert "optimal" in doc["not_yet"] and "Phase 4" not in doc["not_yet"]


def test_health_needs_a_week_before_it_flags(ws):
    doc = health.check(ws, "maple", window=3)
    assert doc["rules"]["kv-utilization-cv"]["flags"] == ["only 3 day(s) read; a flag needs 7"]


def test_health_flags_a_rule_that_keeps_leading_to_nothing_to_do(ws):
    f8.write_case(ws, "maple-1", pool="maple", rules=["queue-size-cv"],
                  closed_as="nothing-to-do", repeats=2)
    f8.write_case(ws, "maple-2", pool="maple", rules=["prom-reachable"], closed_as="cant-tell")
    f8.write_case(ws, "oak-1", pool="oak", rules=["queue-size-cv"], closed_as="nothing-to-do")
    doc = health.check(ws, "maple")
    q = doc["rules"]["queue-size-cv"]
    assert q["nothing_to_do"] == {"closes": ["maple-1"], "repeats": 2,
                                  "by": {"maple-1": "owner"}}
    assert any(f.startswith("keeps leading to nothing to do (1 close(s), 2 repeat(s)")
               for f in q["flags"])
    assert doc["rules"]["prom-reachable"]["nothing_to_do"] is None


def test_a_case_whose_verdict_is_nothing_to_do_counts_for_its_rule(world):
    """The real path: a case reaches Verdict nothing-to-do (which closes it),
    another is closed by the owner. Both count; health says which."""
    from ascender.cases import edit, stages
    from test_phase4_cases import _final_answer
    w = world
    _final_answer(w)
    stages.verdict(w.ws, w.case_id, level="nothing-to-do", reason="the traffic mix",
                   by="case-agent", conditions={"traffic": "Nov 21 mix"}, workaround=False,
                   tools=w.tools())
    other = w.add_case("p1-20261122-y")
    edit.close(w.ws, other, as_="nothing-to-do", reason="same again", who="Avery",
               source="chat", environ={})
    doc = health.check(w.ws, "p1")
    r1 = doc["rules"]["r1"]
    assert r1["nothing_to_do"]["by"] == {w.case_id: "verdict", other: "owner"}
    assert any(f.startswith("keeps leading to nothing to do (2 close(s)") and
               "closed by owner and verdict" in f for f in r1["flags"]), r1["flags"]
    assert "optimal step" in r1["advice"]
    assert any("Note: A level review waits" in x for x in health.lines(doc))

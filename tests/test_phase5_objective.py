"""Phase 5: an edit to objective.yaml puts a rule-fitting review in the
inbox. The day files stay the same; nothing in rules/ is written."""
from __future__ import annotations

import hashlib
import json

import pytest
import yaml

import phase8_fakes as f8
from ascender import inbox, unattended
from ascender.changes import objective_watch as ow, run
from ascender.rules import library

DAYS = f8.days(2)
LIVE = {"llm_d_epp_request_total": {"maple": "live", "oak": "live", "elm": "live"},
        "llm_d_epp_request_error_total": {"maple": "zero"}}


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    w = tmp_path / "ws"
    f8.write_workspace(w)
    names = sorted({m for r in library.load().rules.values() for m in r.needs + r.context})
    for d in DAYS:
        f8.write_day(w, d, LIVE, counted=names)
    return w


def _run(ws, days=None):
    out = []
    assert run.run(ws, days=days, at="2026-11-23T10:00:00Z", out=out.append) == 0
    return out


def _edit(ws, fn):
    p = ws / "objective.yaml"
    doc = yaml.safe_load(p.read_text())
    fn(doc)
    p.write_text(yaml.safe_dump(doc, sort_keys=False))


def _tree(ws, top):
    return {q.relative_to(ws).as_posix(): hashlib.sha256(q.read_bytes()).hexdigest()
            for q in sorted((ws / top).rglob("*")) if q.is_file()} if (ws / top).is_dir() else {}


def test_first_seen_keeps_a_copy_and_raises_nothing(ws):
    lines = _run(ws)
    assert "  objective.yaml: " + ow.FIRST in lines
    seen = ow.read_seen(ws)
    assert seen["seen_on"] == DAYS[-1] and seen["doc"]["pools"]["maple"]["goals"]
    assert not list((ws / "inbox").glob("*objective-change*"))
    lines = _run(ws)
    assert any(l.startswith("  objective.yaml: " + ow.SAME) for l in lines)


def test_a_changed_goal_puts_a_review_in_the_inbox_once(ws):
    _run(ws)
    days_before = _tree(ws, "changes")
    rules_before = _tree(ws, "rules")
    _edit(ws, lambda d: d["pools"]["maple"]["goals"][0].update(target="< 0.1 %"))
    lines = _run(ws)
    [it] = list((ws / "inbox").glob("*objective-change*.md"))
    text = it.read_text()
    assert "pool `maple`: goals changed: errors" in text
    assert "Rule-fitting review for pool `maple`" in text
    assert "goal `errors` (< 0.1 %)" in text
    assert "no rules/fitted.yaml yet" in text
    assert "ascender rules onboard --pool <pool>" in text
    assert any("objective.yaml: changed: maple" in l for l in lines)
    # the day files did not move, and nothing in rules/ was written
    assert {k: v for k, v in _tree(ws, "changes").items() if "objective-seen" not in k} == \
        {k: v for k, v in days_before.items() if "objective-seen" not in k}
    assert _tree(ws, "rules") == rules_before
    # running again raises nothing new
    inbox_before = _tree(ws, "inbox")
    _run(ws)
    assert _tree(ws, "inbox") == inbox_before
    assert ow.read_seen(ws)["item_id"] == it.stem


def test_a_cut_short_run_writes_the_same_item_again(ws):
    _run(ws)
    seen = (ws / ow.SEEN).read_text()
    _edit(ws, lambda d: d["pools"]["maple"].update(priorities=["latency", "reliability",
                                                                "cost", "throughput"]))
    _run(ws)
    items = sorted(p.name for p in (ws / "inbox").glob("*objective-change*.md"))
    (ws / ow.SEEN).write_text(seen)            # as if the copy was never updated
    _run(ws)
    assert sorted(p.name for p in (ws / "inbox").glob("*objective-change*.md")) == items


def test_a_status_change_reviews_every_pool_with_goals(ws):
    _run(ws)
    _edit(ws, lambda d: d.update(status="confirmed"))
    _run(ws)
    [it] = list((ws / "inbox").glob("*objective-change*.md"))
    text = it.read_text()
    assert "the file's status went from 'draft' to 'confirmed'" in text
    assert "not confirmed" not in text


def test_a_pool_not_declared_is_listed_not_reviewed(ws):
    _run(ws)
    _edit(ws, lambda d: d["pools"].update(ghost={"priorities": ["cost"], "goals": []}))
    _run(ws)
    [it] = list((ws / "inbox").glob("*objective-change*.md"))
    text = it.read_text()
    assert "pool `ghost` is not declared in cluster.yaml: not reviewed" in text
    assert "Rule-fitting review for pool `ghost`" not in text


def test_missing_objective_is_not_known(ws):
    (ws / "objective.yaml").unlink()
    lines = _run(ws)
    assert "  objective.yaml: not known: objective.yaml is missing" in lines
    assert ow.read_seen(ws) is None


def test_the_kind_is_known_to_the_inbox():
    assert ow.KIND in inbox.KINDS and ow.KIND in run.KINDS


def _drop(gid):
    return lambda d: d["pools"]["maple"].update(
        goals=[g for g in d["pools"]["maple"]["goals"] if g["id"] != gid])


def test_a_goal_removed_that_no_rule_on_reads_asks_nothing(ws):
    # The fit comes from the metrics, not the goals: a refit would be the same.
    _run(ws)
    _edit(ws, lambda d: (_drop("prefill-waste")(d),
                         d["pools"]["maple"].update(notes="prefill-waste removed")))
    lines = _run(ws)
    assert not list((ws / "inbox").glob("*objective-change*"))
    [why] = [l for l in lines if "objective.yaml: pool maple:" in l]
    assert "goal prefill-waste removed" in why and "notes changed" in why
    seen = ow.read_seen(ws)
    assert "prefill-waste" not in {g["id"] for g in seen["doc"]["pools"]["maple"]["goals"]}
    assert "item_id" not in seen and "maple" in seen["quiet"]
    assert any(l.startswith("  objective.yaml: " + ow.SAME) for l in _run(ws))


def test_only_the_notes_changed_asks_nothing(ws):
    _run(ws)
    _edit(ws, lambda d: d["pools"]["maple"].update(notes="a new line"))
    lines = _run(ws)
    assert not list((ws / "inbox").glob("*objective-change*"))
    assert any("pool maple: notes changed" in l for l in lines)


def test_a_goal_removed_that_a_rule_on_still_reads_is_asked(tmp_path, monkeypatch):
    monkeypatch.delenv(unattended.ENV, raising=False)
    w = tmp_path / "ws"
    reads = sorted(rid for rid, r in library.load().rules.items()
                   if "llm_d_epp_request_error_total" in r.needs)
    assert reads
    f8.write_workspace(w, fitted={"schema": "fitted/1", "pools": {"maple": {"rules": {
        rid: {"state": "on"} for rid in reads}}}})
    names = sorted({m for r in library.load().rules.values() for m in r.needs + r.context})
    for d in DAYS:
        f8.write_day(w, d, LIVE, counted=names)
    _run(w)
    _edit(w, _drop("errors"))
    _run(w)
    [it] = list((w / "inbox").glob("*objective-change*.md"))
    assert "goals removed: errors" in it.read_text()
    assert "quiet" not in ow.read_seen(w)


def test_a_removed_goal_with_another_change_is_asked(ws):
    _run(ws)
    _edit(ws, lambda d: (_drop("prefill-waste")(d), d["pools"]["maple"].update(
        priorities=["latency", "reliability", "cost", "throughput"])))
    _run(ws)
    assert len(list((ws / "inbox").glob("*objective-change*.md"))) == 1


def test_a_quiet_pool_is_not_asked_when_another_pool_changed(ws):
    _edit(ws, lambda d: d["pools"].update(oak={"priorities": ["cost", "latency"], "goals": []}))
    _run(ws)
    _edit(ws, lambda d: (_drop("prefill-waste")(d),
                         d["pools"]["oak"].update(priorities=["latency", "cost"])))
    lines = _run(ws)
    assert any("objective.yaml: pool maple:" in l and "no question" in l for l in lines)
    [it] = list((ws / "inbox").glob("*objective-change*.md"))
    text = it.read_text()
    assert "review the rule fit for oak\n" in text
    assert 'pool_id: "oak"' in text
    assert "Rule-fitting review for pool `oak`" in text
    assert "Rule-fitting review for pool `maple`" not in text
    assert "- pool `maple`: goal prefill-waste removed" in text
    assert "maple" in ow.read_seen(ws)["quiet"]

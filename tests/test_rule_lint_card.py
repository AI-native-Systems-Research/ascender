"""One card per rule the daily run left out because its rule file fails
the lint (issue #414, ascender.rule_lint). Made-up temp workspaces only:
no cluster, no network, no program started."""
from __future__ import annotations

import json
from pathlib import Path

import pytest

import phase3_fakes as fk
from ascender import inbox, ledger, rule_lint, tick, unattended
from detectors.core import scope
from detectors.rule_pack import run_rules

AT = "2026-11-23T10:00:00Z"
DAYS = ("2026-11-14", "2026-11-15", "2026-11-16")
BROKEN = "zz-broken-rule"
WHY = ("made-up rule: not run for this pool. its rule file fails the lint (L2): the "
       "query names a namespace literal. Fix the rule in rules/zz.yaml")


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    return fk.write_workspace(tmp_path / "ws")


def _day(ws: Path, day: str, *, broken_on: tuple[str, ...] = (), has_rule: bool = True,
         parked: bool = False) -> None:
    """A day where every pool ran kv-utilization-cv ok, and BROKEN was left
    out by the lint on `broken_on` (ran ok on the other pools). `parked`:
    BROKEN is parked (enabled: false) on every pool instead."""
    rules = {p: [("kv-utilization-cv", "ok")] + ([(BROKEN, "ok")] if has_rule else [])
             for p in fk.POOLS}
    fk.write_day(ws, day, rules=rules)
    for p in broken_on:
        path = ws / "snapshots" / day / "verdict" / p / "rule_pack" / "verdicts.json"
        doc = json.loads(path.read_text())
        for v in doc["verdicts"]:
            if v["id"] == BROKEN:
                v.update(verdict="stopped", skipped_reason=run_rules.STOP_RULE_LINT,
                         explain=WHY, value_fmt="not evaluated")
        path.write_text(json.dumps(doc))
    if parked:
        for p in fk.POOLS:
            path = ws / "snapshots" / day / "verdict" / p / "rule_pack" / "verdicts.json"
            doc = json.loads(path.read_text())
            for v in doc["verdicts"]:
                if v["id"] == BROKEN:
                    v.update(verdict="skipped", skipped_reason=rule_lint.PARKED,
                             value_fmt="not evaluated")
            path.write_text(json.dumps(doc))


def _cards(ws: Path, day: str) -> dict:
    cluster = scope.load_cluster(ws / "cluster.yaml")
    return rule_lint.cards(ws, day, cluster=cluster, pools={p: {} for p in fk.POOLS}, at=AT)


def _items(ws: Path) -> list[dict]:
    return [it for it in inbox.walk(ws) if it.get("kind") == rule_lint.KIND]


def test_the_stop_code_is_the_rule_packs():
    assert rule_lint.STOP == run_rules.STOP_RULE_LINT
    assert rule_lint.KIND in inbox.KINDS


def test_one_card_per_rule_names_the_rule_the_error_and_every_pool(ws):
    _day(ws, DAYS[0], broken_on=tuple(fk.POOLS))
    got = _cards(ws, DAYS[0])
    assert len(got["written"]) == 1 and got["closed"] == []
    [it] = _items(ws)
    assert it["rule"] == BROKEN and it["pools"] == sorted(fk.POOLS)
    assert it["state"] == "open" and it["pool_id"] == ledger.CLUSTER
    text = inbox.item_text(it)
    assert BROKEN in text and "(L2)" in text and "namespace literal" in text
    for p in fk.POOLS:
        assert p in text
    # The same error on every pool is said once.
    assert text.count("namespace literal") == 1


def test_a_rule_still_left_out_is_not_asked_again_per_day(ws):
    for day in DAYS[:2]:
        _day(ws, day, broken_on=tuple(fk.POOLS))
    _cards(ws, DAYS[0])
    again = _cards(ws, DAYS[1])
    assert again == {"written": [], "closed": []}
    assert len(_items(ws)) == 1


def test_the_card_closes_by_itself_once_the_rule_runs_again(ws):
    _day(ws, DAYS[0], broken_on=tuple(fk.POOLS))
    _day(ws, DAYS[1])
    [iid] = _cards(ws, DAYS[0])["written"]
    # The same day read again closes nothing.
    assert _cards(ws, DAYS[0])["closed"] == []
    got = _cards(ws, DAYS[1])
    assert got == {"written": [], "closed": [iid]}
    h = inbox.handled(ws)[iid]
    assert h["by"] == rule_lint.BY and "lints clean" in h["result"]
    # Broken again later: a new card, as this is news again.
    _day(ws, DAYS[2], broken_on=(fk.POOLS[0],))
    again = _cards(ws, DAYS[2])
    assert len(again["written"]) == 1 and again["written"] != [iid]


def test_the_card_closes_once_no_pool_has_the_rule(ws):
    _day(ws, DAYS[0], broken_on=tuple(fk.POOLS))
    _day(ws, DAYS[1], has_rule=False)
    [iid] = _cards(ws, DAYS[0])["written"]
    assert _cards(ws, DAYS[1])["closed"] == [iid]
    assert "no longer in the rule pack" in inbox.handled(ws)[iid]["result"]


def test_a_parked_rule_closes_the_card_without_saying_it_lints_clean(ws):
    # The rule pack checks enabled: false before the lint stop, so a broken
    # rule the owner parks says "disabled": it did not run, and its file may
    # still fail the lint.
    _day(ws, DAYS[0], broken_on=tuple(fk.POOLS))
    _day(ws, DAYS[1], parked=True)
    [iid] = _cards(ws, DAYS[0])["written"]
    assert _cards(ws, DAYS[1]) == {"written": [], "closed": [iid]}
    result = inbox.handled(ws)[iid]["result"]
    assert "parked" in result and "lints clean" not in result


def test_a_day_with_no_verdicts_closes_nothing(ws):
    _day(ws, DAYS[0], broken_on=tuple(fk.POOLS))
    [iid] = _cards(ws, DAYS[0])["written"]
    cluster = scope.load_cluster(ws / "cluster.yaml")
    assert rule_lint.cards(ws, DAYS[1], cluster=cluster, pools={}, at=AT) == {
        "written": [], "closed": []}
    assert inbox.status(ws, {"item_id": iid}) == "open"


def test_the_tick_writes_the_card_once_and_closes_it(ws):
    _day(ws, DAYS[0], broken_on=tuple(fk.POOLS))
    _day(ws, DAYS[1], broken_on=tuple(fk.POOLS))
    _day(ws, DAYS[2])
    out: list[str] = []
    tick.run(ws, snapshots=list(DAYS[:2]), group_mode="agent", at=AT, out=out.append)
    [it] = _items(ws)
    assert it["state"] == "open" and it["day"] == DAYS[0]
    assert sum("says a rule was left out" in line for line in out) == 1
    out.clear()
    tick.run(ws, snapshots=[DAYS[2]], group_mode="agent", at=AT, out=out.append)
    assert [x["state"] for x in _items(ws)] == ["handled"]
    assert any("closed by itself" in line for line in out)

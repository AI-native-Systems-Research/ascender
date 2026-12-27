"""Phase 8: replay a changed or new rule from each stored day's saved replies.
The real rule pack runs unchanged, from a made-up snapshot
(tests/made_up_cluster.py), oldest day first, on scratch state. No network."""
from __future__ import annotations

import shutil

import pytest
import yaml

from ascender.recorder import lists
from ascender.rules import replay

import made_up_cluster as mu
import phase8_fakes as f8

POOL = "alpha"
DAY2 = "2026-11-18"


def _copy_day(ws, src_day, day):
    src = ws / "snapshots" / src_day
    dst = ws / "snapshots" / day
    shutil.copytree(src, dst)
    old, new = mu.MOMENT, f"{day}T23:59:59Z"
    for p in (dst / "replies" / "replies.jsonl", dst / "manifest.json"):
        p.write_text(p.read_text(encoding="utf-8").replace(old, new).replace(src_day, day),
                     encoding="utf-8")


@pytest.fixture(scope="module")
def made_up(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    try:
        for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH"):
            mp.delenv(name, raising=False)
        mp.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
        tmp = tmp_path_factory.mktemp("p8-replay")
        ws = tmp / "ws"
        mu.build(ws, lists.DEFAULT_DETECTORS, tmp / "discover")
        _copy_day(ws, mu.DAY, DAY2)
        return ws
    finally:
        mp.undo()


def _draft_rules(tmp_path, rules):
    d = tmp_path / "draft-rules"
    d.mkdir()
    (d / "draft.yaml").write_text(yaml.safe_dump(rules, sort_keys=False), encoding="utf-8")
    return d


def _fit(tmp_path, rules):
    p = tmp_path / "fitted.yaml"
    p.write_text(yaml.safe_dump({"schema": "fitted/1", "pools": {POOL: {"rules": rules}}}),
                 encoding="utf-8")
    return p


def _pack_rule(rule_id):
    for f in sorted(replay.PACK_RULES.glob("*.yaml")):
        for r in yaml.safe_load(f.read_text(encoding="utf-8")):
            if r["id"] == rule_id:
                return r
    raise KeyError(rule_id)


def test_an_unchanged_replay_runs_every_day_oldest_first(made_up, tmp_path):
    res = replay.replay(made_up, POOL, scratch=tmp_path / "s", only=["prom-reachable"])
    assert res["days"] == [mu.DAY, DAY2]
    assert [d["ran"] for d in res["by_day"]] == [True, True]
    for d in res["by_day"]:
        assert d["rules"]["prom-reachable"]["replay"]["verdict"] == "ok"
        assert d["partial_7d"].startswith("partial 7d")
    assert (tmp_path / "s" / "replay.json").is_file()
    # A what-if run leaves the rule pack's state alone (its verdicts never read
    # it), so the scratch state is still the state before the first day.
    assert list((tmp_path / "s" / "state" / POOL / "rule_pack").iterdir()) == []


def test_a_changed_fit_is_replayed_from_the_saved_replies(made_up, tmp_path):
    fit = _fit(tmp_path, {"prom-reachable": {"state": "on", "why": "replay test",
                                             "threshold_source": "structural",
                                             "levels": {"warn_above": 0.1}}})
    res = replay.replay(made_up, POOL, scratch=tmp_path / "s", fitted=fit,
                        only=["prom-reachable"])
    s = res["summary"]["prom-reachable"]
    assert s["fired_on"] == [mu.DAY, DAY2] and s["reply_not_recorded_on"] == []


def test_a_changed_question_that_was_never_saved_says_reply_not_recorded(made_up, tmp_path):
    rule = _pack_rule("decode-kv-imbalance")
    rule["lookback"] = "6h"
    res = replay.replay(made_up, POOL, scratch=tmp_path / "s",
                        rules=_draft_rules(tmp_path, [rule]))
    assert res["replaced"] == ["decode-kv-imbalance"] and res["added"] == []
    s = res["summary"]["decode-kv-imbalance"]
    assert s["reply_not_recorded_on"] == [mu.DAY, DAY2]
    assert "local Prometheus" in s["next_step"]
    assert all(d["rules"]["decode-kv-imbalance"]["replay"]["reply"] == "reply not recorded"
               for d in res["by_day"])
    assert any("Next: replay it through a local Prometheus" in x for x in replay.lines(res))


def test_a_new_rule_needs_a_fit_and_its_unsaved_question_is_loud(made_up, tmp_path):
    new = {"id": "made-up-new-rule", "title": "A new rule", "family": "imbalance",
           "query": 'max(avg_over_time(vllm:num_requests_running{$VLLM_SELECTOR}[$LOOKBACK]))',
           "unit": "count", "confidence": "high", "explain": "Value {value}.", "tags": []}
    rules = _draft_rules(tmp_path, [new])
    bare = replay.replay(made_up, POOL, scratch=tmp_path / "a", rules=rules)
    assert bare["added"] == ["made-up-new-rule"]
    assert bare["by_day"][0]["rules"]["made-up-new-rule"]["replay"]["verdict"] not in (
        "warn", "crit", "ok")
    fit = _fit(tmp_path, {"made-up-new-rule": {"state": "on", "why": "replay test",
                                               "levels": {}}})
    fitted = replay.replay(made_up, POOL, scratch=tmp_path / "b", rules=rules, fitted=fit)
    assert fitted["summary"]["made-up-new-rule"]["reply_not_recorded_on"] == [mu.DAY, DAY2]


def test_a_replay_changes_nothing_in_the_workspace(made_up, tmp_path):
    before = f8.tree(made_up)
    replay.replay(made_up, POOL, scratch=tmp_path / "s", only=["prom-reachable"])
    assert f8.tree(made_up) == before


def test_a_replay_refuses_a_used_scratch_folder_and_an_unknown_day(made_up, tmp_path):
    (tmp_path / "s").mkdir()
    (tmp_path / "s" / "x").write_text("x")
    with pytest.raises(replay.ReplayError, match="not empty"):
        replay.replay(made_up, POOL, scratch=tmp_path / "s")
    for inside in (made_up / "snapshots" / "x", made_up / "tool-state", made_up):
        with pytest.raises(replay.ReplayError, match="must not be"):
            replay.replay(made_up, POOL, scratch=inside)
    with pytest.raises(replay.ReplayError, match="no saved replies"):
        replay.replay(made_up, POOL, scratch=tmp_path / "t", days=["2026-01-01"])


def test_a_bad_draft_fit_is_refused_before_anything_runs(made_up, tmp_path):
    bad = _fit(tmp_path, {"prom-reachable": {"state": "maybe", "why": "x"}})
    with pytest.raises(Exception, match="state"):
        replay.replay(made_up, POOL, scratch=tmp_path / "s", fitted=bad)


def test_no_stored_day_with_saved_replies_is_an_empty_replay(tmp_path):
    ws = tmp_path / "ws"
    mu.write_workspace(ws)
    res = replay.replay(ws, POOL, scratch=tmp_path / "scratch")
    assert res["days"] == [] and res["by_day"] == [] and res["summary"] == {}
    assert (tmp_path / "scratch" / "replay.json").is_file()
    assert replay.lines(res) == [
        f"Replayed 0 days for pool {POOL}: no stored day has saved replies"]


@pytest.mark.parametrize("stored,want", [
    (["2026-11-0%d" % i for i in range(1, 8)], None),
    (["2026-11-01", "2026-11-03"], "partial 7d: 2 of the 7 days before it are stored"),
])
def test_partial_7d(stored, want):
    assert replay.partial_7d("2026-11-08", stored) == want


def test_state_before_reads_the_verdict_of_records_start(tmp_path):
    """Invented ledger lines only. The replay starts from the previous day's
    state-after, or the copy of the seed the pool started from; it starts
    empty for an empty seed, an old-form first day, or a day with no
    verdict of record."""
    import json
    from ascender.snapshot import seeds

    ws = tmp_path / "ws"
    after = ws / "snapshots" / "2026-01-01" / "state-after" / "p" / "rule_pack"
    after.mkdir(parents=True)
    used = seeds.seed_folder(ws, "q", "s-copy") / "rule_pack"
    used.mkdir(parents=True)
    seeds.seed_folder(ws, "r", "s-empty").mkdir(parents=True)
    lines = [
        {"day": "2026-01-01", "state_before": {"seed": "old form"}},
        {"day": "2026-01-02", "state_before": {
            "snapshot": "2026-01-01", "seeds": {"q": "s-copy", "r": "s-empty"}}},
    ]
    ledger = ws / "tool-state" / "_cluster" / "verdicts.jsonl"
    ledger.parent.mkdir(parents=True)
    ledger.write_text("".join(json.dumps(l) + "\n" for l in lines), encoding="utf-8")

    assert replay.state_before(ws, "2026-01-02", "p") == after
    assert replay.state_before(ws, "2026-01-02", "q") == used
    assert replay.state_before(ws, "2026-01-02", "r") is None
    assert replay.state_before(ws, "2026-01-01", "p") is None
    assert replay.state_before(ws, "2026-01-03", "p") is None


def test_a_replay_from_a_used_seed_works_on_a_writable_copy(made_up, tmp_path):
    """The replay's first day started the pool from a seed (read only once
    written). The scratch state is a writable copy of it, the day runs, and
    the scratch folder comes out with a plain remove. Invented seed only."""
    import json
    import stat
    from ascender.snapshot import seeds

    ws = tmp_path / "ws"
    shutil.copytree(made_up, ws)
    sid = "2026-11-16-import"
    rp = seeds.seed_folder(ws, POOL, sid) / "rule_pack"
    (rp / "history").mkdir(parents=True)
    (rp / "history" / "runs.jsonl").write_text(json.dumps(
        {"pool_id": POOL, "cluster_id": "madeup", "run_kind": "snapshot",
         "window_id": "W24-20261116", "data_at": "2026-11-16T23:59:59Z"}) + "\n")
    seeds._read_only(rp)
    ledger = ws / "tool-state" / "_cluster" / "verdicts.jsonl"
    ledger.parent.mkdir(parents=True, exist_ok=True)
    ledger.write_text(json.dumps({"day": mu.DAY, "state_before": {"seeds": {POOL: sid}}})
                      + "\n", encoding="utf-8")
    try:
        assert replay.state_before(ws, mu.DAY, POOL) == rp.resolve()
        res = replay.replay(ws, POOL, scratch=tmp_path / "s", days=[mu.DAY],
                            only=["prom-reachable"])
        assert [d["ran"] for d in res["by_day"]] == [True]
        state = tmp_path / "s" / "state" / POOL / "rule_pack"
        assert (state / "history" / "runs.jsonl").read_text() == \
            (rp / "history" / "runs.jsonl").read_text()
        for p in [state, *state.rglob("*")]:
            assert stat.S_IMODE(p.stat().st_mode) == (0o700 if p.is_dir() else 0o600), p
        shutil.rmtree(tmp_path / "s")
    finally:
        seeds._writable(rp)

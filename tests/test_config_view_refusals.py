"""The Config tab's read-only view (ascender.ui.data.config_view) when a
file can't be read: the problem is named and the rest still shows. Also the
cluster rules in rules/approved/, and how many baselines were learned and
how many put in by hand. A made-up workspace only."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from ascender import cluster_change as cc
from ascender import ledger
from ascender.rules import baselines_update as bu
from ascender.rules import change
from ascender.ui import data
import tier_fakes as tf

POOL = tf.POOL


@pytest.fixture
def ws(tmp_path) -> Path:
    w = tmp_path / "ws"
    tf.write_cluster(w)
    return w


def _write(ws: Path, name: str, doc) -> Path:
    p = ws / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(doc if isinstance(doc, str) else yaml.safe_dump(doc), encoding="utf-8")
    return p


def _baselines(ws: Path, rules: dict) -> None:
    _write(ws, f"baselines/{POOL}/rule-pack.yaml",
           {"schema": "baselines/1", "pool": POOL, "rules": rules})


def _adopted(ws: Path, wrote: dict, who: str = "Avery") -> None:
    ev = {"kind": bu.ADOPTED, "pool_id": POOL, "who": who, "at": "2026-11-02T10:00:00Z",
          "source": "draft", "detail": {"wrote": wrote}}
    with ledger.workspace_events(ws).open("a", encoding="utf-8") as f:
        f.write(json.dumps(ev) + "\n")


def test_a_cluster_yaml_that_is_not_a_mapping_is_named_and_shows_no_pools(ws):
    _write(ws, "cluster.yaml", "- just\n- a list\n")
    v = data.config_view(ws, {})
    assert v["cluster"] is None
    assert v["fitted"] == {} and v["baselines"] == {}
    assert any(p.startswith("cluster.yaml can't be read: ") and "not a mapping" in p
               for p in v["problems"])


def test_a_cluster_yaml_that_is_not_yaml_is_named(ws):
    _write(ws, "cluster.yaml", "pools: [unclosed\n")
    v = data.config_view(ws, {})
    assert v["cluster"] is None
    assert any(p.startswith("cluster.yaml can't be read: ") for p in v["problems"])


def test_the_approved_rules_show_each_files_ids_and_skip_what_is_not_a_rule_file(ws):
    _write(ws, "rules/approved/a-list.yaml",
           {"rules": [{"id": "r-one"}, {"id": "r-two"}, {"no": "id"}, "not a rule"]})
    _write(ws, "rules/approved/b-one.yml", {"id": "r-three"})
    _write(ws, "rules/approved/c-empty.yaml", "")
    _write(ws, "rules/approved/d-list-doc.yaml", ["not", "a", "mapping"])
    _write(ws, "rules/approved/notes.txt", "not yaml by name")
    (ws / "rules/approved/e-folder.yaml").mkdir()
    (ws / "rules/approved/f-link.yaml").symlink_to(ws / "rules/approved/b-one.yml")
    v = data.config_view(ws, {})
    assert v["approved"] == [
        {"file": "a-list.yaml", "ids": ["r-one", "r-two"], "problem": None},
        {"file": "b-one.yml", "ids": ["r-three"], "problem": None},
        {"file": "c-empty.yaml", "ids": [], "problem": None},
        {"file": "d-list-doc.yaml", "ids": [], "problem": None}]
    assert not any(p.startswith(str(Path("rules", "approved"))) for p in v["problems"])


def test_an_approved_rule_file_that_is_not_yaml_is_named_and_the_others_show(ws):
    _write(ws, "rules/approved/a-bad.yaml", "rules: [unclosed\n")
    _write(ws, "rules/approved/b-good.yaml", {"id": "r-good"})
    v = data.config_view(ws, {})
    bad, good = v["approved"]
    assert bad["file"] == "a-bad.yaml" and bad["ids"] == [] and bad["problem"]
    assert good == {"file": "b-good.yaml", "ids": ["r-good"], "problem": None}
    assert any(p.startswith(str(Path("rules", "approved", "a-bad.yaml")) + " can't be read: ")
               for p in v["problems"])


def test_no_approved_folder_shows_no_approved_rules(ws):
    assert data.config_view(ws, {})["approved"] == []


def test_a_pool_with_no_baselines_file_is_named_and_counts_nothing(ws):
    v = data.config_view(ws, {})
    row = v["baselines"][POOL]
    assert "has no baselines file" in row["problem"]
    assert row["rules"] == 0 and row["newest"] is None and row["adopted"] is None
    assert any(p.startswith(f"baselines/{POOL}/: ") for p in v["problems"])


def test_baselines_count_learned_ones_by_the_adopted_event_and_the_rest_by_hand(ws):
    _baselines(ws, {"r-learned": {"baseline": 2.0, "baseline_date": "2026-11-01",
                                  "baseline_days": 7},
                    "r-changed": {"baseline": 5.0, "baseline_date": "2026-10-20",
                                  "baseline_days": 7},
                    "r-hand": {"baseline": 1.0},
                    "r-early": {"baseline": 3.0, "baseline_hours": 6}})
    _adopted(ws, {"r-learned": {"baseline": 2.0, "baseline_date": "2026-11-01",
                                "baseline_days": 7},
                  "r-changed": {"baseline": 4.0, "baseline_date": "2026-10-20",
                                "baseline_days": 7}}, who="Avery")
    row = data.config_view(ws, {})["baselines"][POOL]
    assert row["problem"] is None
    assert row["rules"] == 4 and row["early"] == 1
    assert row["learned"] == 1 and row["by_hand"] == 3      # r-changed was edited since
    assert row["newest"] == "2026-11-01" and isinstance(row["age_days"], int)
    assert row["adopted"] == {"who": "Avery", "at": "2026-11-02T10:00:00Z",
                              "source": "draft"}
    assert row["draft_waits"] is False


def test_baselines_with_no_dates_have_no_newest_day_and_no_age(ws):
    _baselines(ws, {"r-hand": {"baseline": 1.0}})
    row = data.config_view(ws, {})["baselines"][POOL]
    assert row["newest"] is None and row["age_days"] is None and row["adopted"] is None


def test_an_events_file_that_cant_be_read_is_named_and_the_baselines_still_show(ws):
    _baselines(ws, {"r-hand": {"baseline": 1.0, "baseline_date": "2026-11-01"}})
    ledger.workspace_events(ws).write_text("not json\nnot json either\n", encoding="utf-8")
    v = data.config_view(ws, {})
    row = v["baselines"][POOL]
    assert row["rules"] == 1 and row["learned"] == 0 and row["adopted"] is None
    assert any(p.startswith("events.jsonl can't be read, so who put the baselines in use")
               for p in v["problems"])


@pytest.mark.parametrize("day, today, days", [
    ("2026-11-01", "2026-11-04T09:00:00Z", 3),
    ("2026-11-01T23:00:00Z", "2026-11-01", 0),
    (None, "2026-11-04", None),
    ("not a day", "2026-11-04", None)])
def test_age_days(day, today, days):
    assert data._age_days(day, today) == days


def test_drafts_that_cant_be_listed_are_named_and_none_are_shown(ws, monkeypatch):
    def broken(_ws):
        raise OSError("the drafts folder is gone")
    monkeypatch.setattr(cc, "status", broken)
    monkeypatch.setattr(change, "status", broken)
    problems: list[str] = []
    assert data.config_drafts(ws, problems) == []
    assert problems == ["the cluster.yaml drafts can't be read: the drafts folder is gone",
                        "the rule change drafts can't be read: the drafts folder is gone"]
    assert data.config_drafts(ws) == []          # no problems list: nothing to name them in
    view = data.config_view(ws, {})
    assert view["drafts"] == []
    assert "the cluster.yaml drafts can't be read: the drafts folder is gone" in view["problems"]
    assert "the rule change drafts can't be read: the drafts folder is gone" in view["problems"]


def test_drafts_that_are_not_drafts_or_cant_be_loaded_are_left_out(ws, monkeypatch):
    monkeypatch.setattr(cc, "status", lambda _ws: [
        {"state": "applied", "name": "done"},
        {"state": "draft", "name": "broken", "folder": "f"}])

    def no_load(_ws, name):
        raise cc.ClusterChangeError(f"{name}: can't be read")
    monkeypatch.setattr(cc, "load", no_load)
    monkeypatch.setattr(change, "status", lambda _ws: [{"state": "applied", "name": "x"}])
    problems: list[str] = []
    assert data.config_drafts(ws, problems) == [] and problems == []


def test_a_rule_change_draft_whose_card_cant_be_found_still_shows_with_no_card(ws, monkeypatch):
    from ascender.rules import drafts
    monkeypatch.setattr(cc, "status", lambda _ws: [])
    monkeypatch.setattr(change, "status", lambda _ws: [
        {"state": "draft", "name": "calm", "folder": "f", "sha256": "ab" * 32,
         "rule": "r-one", "pool": POOL, "from": "on", "to": "off"}])

    def no_item(*_a):
        raise ValueError("the inbox can't be read")
    monkeypatch.setattr(drafts, "_existing_item", no_item)
    assert data.config_drafts(ws) == [
        {"kind": "rules/fitted.yaml", "name": "change-calm", "item": None,
         "code": "ab" * 6, "lines": [f"r-one for pool {POOL}: on -> off"]}]

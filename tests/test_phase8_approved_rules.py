"""Approved cluster rules in the workspace's rules/approved/ (decision Q9).

`ascender detect` passes the folder to the rule pack (--extra-rules-dir),
the recorder's dry runs ask its questions, and `signals.rule_catalog()`
knows its rules. An absent or empty folder changes nothing: no flag, no
file, the same fingerprints. A rule placed there fires on the next tick
(the plan's Phase 8 "done when"), on a made-up scratch workspace.
"""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

import made_up_cluster as mu
from ascender import detect, signals, tick, unattended
from ascender.cases import store
from ascender.recorder import lists
from ascender.snapshot import verdict
from detectors.core import facts
from detectors.rule_pack import run_rules

PACK = Path(run_rules.__file__).resolve().parent / "rules"
RULE_ID = "made-up-approved-preemptions-doubled"
APPROVED = [{
    "id": RULE_ID,
    "title": "Preemptions, doubled (a made-up approved cluster rule)",
    "family": "waste",
    "query": "2 * sum(increase(vllm:num_preemptions_total{$VLLM_SELECTOR}[$LOOKBACK]))",
    "compute": "passthrough",
    "unit": "count",
    "lookback": "1d",
    "confidence": "high",
    "explain": "Doubled preemptions {value} in {lookback}. Made up for a test.",
    "tags": ["waste", "approved"],
}]
FIT = {"state": "on", "why": "approved by the owner for this test",
       "threshold_source": "hand_picked", "threshold_note": "any preemption is reported",
       "levels": {"warn_above": 0}}


def _approve(ws: Path) -> Path:
    d = ws / facts.APPROVED_RULES_DIR
    d.mkdir(parents=True, exist_ok=True)
    p = d / "50-made-up.yaml"
    p.write_text(yaml.safe_dump(APPROVED, sort_keys=False), encoding="utf-8")
    fit = yaml.safe_load(facts.fitted_path(ws).read_text(encoding="utf-8"))
    for pool in fit["pools"].values():
        pool["rules"][RULE_ID] = dict(FIT)
    facts.fitted_path(ws).write_text(yaml.safe_dump(fit, sort_keys=False), encoding="utf-8")
    return p


# --------------------------------------------------------------------------- #
# Absent or empty: nothing changes
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("make", ["absent", "empty", "not-a-rule-file"])
def test_an_absent_or_empty_folder_adds_nothing(tmp_path, make):
    ws = tmp_path / "ws"
    mu.write_workspace(ws)
    before = facts.fact_files(ws)
    d = ws / facts.APPROVED_RULES_DIR
    if make != "absent":
        d.mkdir(parents=True)
    if make == "not-a-rule-file":
        (d / "README.txt").write_text("notes")
    assert facts.approved_rules_dir(ws) is None
    assert facts.fact_files(ws) == before
    assert detect.extra_rule_args("rule_pack", ws / "cluster.yaml") == []
    # the rule pack: the same files, the same fingerprints, as with no option
    assert run_rules.rule_files(PACK, d) == run_rules.rule_files(PACK)
    assert run_rules.rules_dir_sha256(PACK, extra_dir=d) == run_rules.rules_dir_sha256(PACK)
    assert run_rules.rule_definition_hashes(PACK, extra_dir=d) == \
        run_rules.rule_definition_hashes(PACK)
    assert [r.id for r in run_rules.load_rules(PACK, extra_dir=d)] == \
        [r.id for r in run_rules.load_rules(PACK)]
    assert signals.rule_catalog(extra_dir=d) == signals.rule_catalog()


def test_a_rule_in_the_folder_is_read_after_the_pack(tmp_path):
    ws = tmp_path / "ws"
    mu.write_workspace(ws)
    p = _approve(ws)
    d = facts.approved_rules_dir(ws)
    assert d == ws / "rules" / "approved"
    assert p in facts.fact_files(ws)
    assert detect.extra_rule_args("rule_pack", ws / "cluster.yaml") == \
        ["--extra-rules-dir", str(d)]
    for other in ("peer_group", "headroom"):
        assert detect.extra_rule_args(other, ws / "cluster.yaml") == []
    ids = [r.id for r in run_rules.load_rules(PACK, extra_dir=d)]
    assert ids[-1] == RULE_ID and ids[:-1] == [r.id for r in run_rules.load_rules(PACK)]
    assert run_rules.rules_dir_sha256(PACK, extra_dir=d) != run_rules.rules_dir_sha256(PACK)
    assert RULE_ID in run_rules.rule_definition_hashes(PACK, extra_dir=d)
    assert signals.rule_catalog(extra_dir=d)[RULE_ID]["component"] == "vllm"
    # a scratch copy of the facts carries it, as a verdict's saved config does
    copied = facts.copy_facts(ws, tmp_path / "copy")
    assert tmp_path / "copy" / "rules" / "approved" / p.name in copied


def test_a_duplicate_id_in_the_folder_is_a_lint_error(tmp_path):
    d = tmp_path / "approved"
    d.mkdir()
    dup = dict(APPROVED[0], id="preemptions")
    (d / "x.yaml").write_text(yaml.safe_dump([dup], sort_keys=False))
    res = run_rules._lint_pass(PACK, extra_dir=d)
    assert not res["ok"] and any("preemptions" in e for e in res["errors"])


# --------------------------------------------------------------------------- #
# It fires on the next tick
# --------------------------------------------------------------------------- #


@pytest.fixture
def offline(monkeypatch):
    for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
    monkeypatch.delenv(unattended.ENV, raising=False)


def test_an_approved_rule_fires_on_the_next_tick(tmp_path, offline):
    ws = tmp_path / "ws"
    mu.write_workspace(ws)
    _approve(ws)
    # the recorder's list asks the approved rule's question
    asked = [q.query for q in mu.dry_run_questions(ws, lists.DEFAULT_DETECTORS)]
    assert any(q.startswith("2 * sum(increase(vllm:num_preemptions_total{") for q in asked)
    # the day's snapshot answers it; the verdict of record is made from it
    texts = asked + mu.rendered_templates(lists.DEFAULT_DETECTORS)
    snap = mu.write_snapshot(ws, texts)
    snap = mu.write_snapshot(ws, texts + mu.discover_questions(ws, snap, tmp_path / "d"))
    summary, spath = detect.run_detect(workspace=ws, snapshot=snap)
    for pid in mu.POOLS:
        rec = summary["pools"][pid]["detectors"]["rule_pack"]
        assert "--extra-rules-dir" in rec["argv"], pid
        doc = json.loads(Path(rec["output"]).read_text())
        [v] = [x for x in doc["verdicts"] if x["id"] == RULE_ID]
        assert v["verdict"] in ("warn", "crit"), (pid, v)
    verdict.copy_outputs(snap, summary, spath, mu.DAY)
    verdict.save_config(snap, ws)
    assert (snap / "verdict" / "config" / "rules" / "approved" / "50-made-up.yaml").is_file()
    # the tick turns it into a signal of a known rule, and a case
    tick.run(ws, snapshots=[mu.DAY], group_mode="auto", out=lambda s: None)
    sdoc = json.loads((ws / "signals" / f"{mu.DAY}.json").read_text())
    sigs = [s for s in sdoc["signals"] if s["what"] == RULE_ID]
    assert sorted(s["pool_id"] for s in sigs) == sorted(mu.POOLS)
    assert all(s["key"]["component"] == "vllm" and s.get("note") is None for s in sigs)
    cases = store.LocalWorkQueue(ws).all()
    assert {s["fingerprint"] for s in sigs} <= {fp for c in cases for fp in store.fingerprints(c)}

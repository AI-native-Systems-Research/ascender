"""Early baselines put in use and kept up to date (ascender.rules.baselines_update;
owner, 2026-12-09: "it's OK if they are not totally accurate because they
can evolve as we learn").

`baselines-adopt` writes a draft on the owner's yes with its short code.
`baselines-refresh` redrafts each pool's early baselines from the stored
days: under the standing rule's `baselines-refresh` step Ascender puts them
in use itself, also unattended; with the step off one inbox item asks. An
entry a person edited is kept, and a baseline with a week is left alone.
Every workspace here is a scratch folder with made-up data."""
from __future__ import annotations

import pytest
import yaml

from ascender import inbox, ledger, standing_rule, unattended
from ascender.cases import change_answers
from ascender.rules import baselines_update as bu
from detectors.core import facts

import phase8_fakes as f8

WHO = "Avery"
UNATTENDED = {unattended.NAMES[0]: "1"}


@pytest.fixture()
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    f8.write_workspace(w)
    for pool in ("maple", "oak", "elm"):
        p = facts.baselines_path(w, pool)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"# none yet\nschema: baselines/1\npool: {pool}\nrules: {{}}\n")
    return w


def _days(ws, n, *, first=0, cv=0.6):
    for i, d in enumerate(f8.days(n + first)[first:], start=first):
        f8.write_verdicts(ws, d, "maple", [f8.verdict("kv-utilization-cv", "ok", cv + i / 100),
                                           f8.verdict("queue-size-cv", "ok", 3.0 + i)])


def _rules(ws, pool="maple"):
    return yaml.safe_load(facts.baselines_path(ws, pool).read_text())["rules"]


def _events(ws):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == bu.ADOPTED]


def test_the_owner_adopts_a_draft_with_its_short_code(ws):
    _days(ws, 1)
    bu.bl.learn(ws, "maple")
    before = facts.baselines_path(ws, "maple").read_bytes()
    pv = bu.preview(ws, pool="maple")
    assert pv["changed"] and len(pv["code"]) == 12
    assert facts.baselines_path(ws, "maple").read_bytes() == before        # preview writes nothing
    with pytest.raises(bu.BaselinesUpdateError, match="short code"):
        bu.approve(ws, pool="maple", digest="000000000000", who=WHO, quote="yes 000000000000")
    with pytest.raises(bu.BaselinesUpdateError, match="owner's words"):
        bu.approve(ws, pool="maple", digest=pv["code"], who=WHO, quote=" ")
    res = bu.approve(ws, pool="maple", digest=pv["code"], who=WHO, quote=f"yes {pv['code']}")
    assert res["changed"]
    got = facts.load_baselines(ws, "maple").rule("kv-utilization-cv")
    assert got.baseline_days == 1 and got.early
    assert (facts.baselines_path(ws, "maple").parent / f"rule-pack.yaml.bak-{res['backup'][-10:]}"
            ).exists()
    [ev] = _events(ws)
    assert ev["who"] == WHO and ev["source"] == "chat" and ev["detail"]["short_code"] == pv["code"]
    assert ev["detail"]["reply_has_code"] is True
    from ascender import owner_files                                     # issue #426
    assert ev["detail"][owner_files.KEY] == [{
        "file": "baselines/maple/rule-pack.yaml", "sha256_before": owner_files.sha(before),
        "sha256_after": owner_files.sha(facts.baselines_path(ws, "maple").read_bytes())}]
    assert bu.preview(ws, pool="maple")["changed"] is False                # twice: nothing new


def test_a_plain_yes_adopts_the_draft_and_the_event_says_so(ws):
    """Issue #418: --digest names the draft; the owner's words need not hold it."""
    _days(ws, 1)
    bu.bl.learn(ws, "maple")
    pv = bu.preview(ws, pool="maple")
    assert bu.approve(ws, pool="maple", digest=pv["code"], who=WHO, quote="yes")["changed"]
    [ev] = _events(ws)
    assert ev["detail"]["reply_has_code"] is False


def test_the_owner_adopt_is_refused_unattended(ws):
    _days(ws, 1)
    bu.bl.learn(ws, "maple")
    code = bu.preview(ws, pool="maple")["code"]
    with pytest.raises(unattended.Refused):
        bu.approve(ws, pool="maple", digest=code, who=WHO, quote=code, environ=UNATTENDED)


def test_refresh_under_the_standing_rule_updates_early_baselines_unattended(ws):
    standing_rule.turn_on(ws, who=WHO, environ={})
    _days(ws, 1)
    doc = bu.refresh(ws, pool="maple", out=lambda s: None)
    assert [d["pool"] for d in doc["done"]] == ["maple"]
    assert _rules(ws)["kv-utilization-cv"]["baseline_days"] == 1
    [ev] = _events(ws)
    assert ev["who"] == standing_rule.WHO and ev["source"] == standing_rule.SOURCE
    assert ev["detail"]["standing_rule"]["step"] == standing_rule.BASELINES_REFRESH
    _days(ws, 2, first=1)
    with pytest.MonkeyPatch.context() as mp:
        mp.setenv(unattended.NAMES[0], "1")
        bu.refresh(ws, pool="maple", out=lambda s: None)
    assert _rules(ws)["kv-utilization-cv"]["baseline_days"] == 3
    assert bu.refresh(ws, pool="maple", out=lambda s: None)["done"] == []   # nothing new


def test_refresh_stops_once_a_baseline_has_a_week(ws):
    standing_rule.turn_on(ws, who=WHO, environ={})
    _days(ws, 7)
    bu.refresh(ws, pool="maple", out=lambda s: None)
    assert _rules(ws)["kv-utilization-cv"]["baseline_days"] == 7
    assert bu.still_learning(ws, "maple") is False
    _days(ws, 1, first=7, cv=5.0)
    doc = bu.refresh(ws, pool="maple", out=lambda s: None)
    assert doc["done"] == [] and "a week" in doc["nothing"][0]["why"]
    assert _rules(ws)["kv-utilization-cv"]["baseline_days"] == 7


def test_an_entry_a_person_edited_is_kept(ws):
    standing_rule.turn_on(ws, who=WHO, environ={})
    _days(ws, 1)
    bu.refresh(ws, pool="maple", out=lambda s: None)
    p = facts.baselines_path(ws, "maple")
    doc = yaml.safe_load(p.read_text())
    doc["rules"]["queue-size-cv"]["baseline"] = 99
    p.write_text(yaml.safe_dump(doc))
    _days(ws, 1, first=1)
    res = bu.refresh(ws, pool="maple", out=lambda s: None)
    assert _rules(ws)["queue-size-cv"]["baseline"] == 99
    assert _rules(ws)["kv-utilization-cv"]["baseline_days"] == 2
    assert any("keep queue-size-cv" in line for line in res["done"][0]["lines"])


def test_with_the_step_off_one_inbox_item_asks_and_its_approve_writes(ws):
    _days(ws, 1)
    doc = bu.refresh(ws, pool="maple", out=lambda s: None)
    [asked] = doc["asked"]
    assert _rules(ws) == {}
    _days(ws, 1, first=1)
    doc = bu.refresh(ws, pool="maple", out=lambda s: None)
    open_items = [it for it in inbox.walk(ws) if it["state"] == "open" and it["kind"] == bu.KIND]
    assert [it["item_id"] for it in open_items] == [doc["asked"][0]["item"]]   # older replaced
    item = open_items[0]
    res = change_answers.act(ws, item, {"choice": "approve", "who": WHO, "source": "chat"})
    assert "baselines written" in res
    assert _rules(ws)["kv-utilization-cv"]["baseline_days"] == 2
    assert _events(ws)[0]["detail"]["item"] == item["item_id"]


def test_skip_changes_nothing(ws):
    _days(ws, 1)
    bu.refresh(ws, pool="maple", out=lambda s: None)
    [item] = [it for it in inbox.walk(ws) if it["kind"] == bu.KIND]
    assert "kept" in change_answers.act(ws, item, {"choice": "skip", "who": WHO,
                                                   "source": "chat"})
    assert _rules(ws) == {}


def test_a_pool_with_no_baselines_file_is_left_for_setup(ws):
    facts.baselines_path(ws, "oak").unlink()
    doc = bu.refresh(ws, pool="oak", out=lambda s: None)
    assert "setup" in doc["nothing"][0]["why"]


def test_the_step_is_on_the_standing_rule_list():
    assert standing_rule.BASELINES_REFRESH in standing_rule.LIST
    assert "early" in standing_rule.LIST[standing_rule.BASELINES_REFRESH]

"""Phase 8: a cluster rule goes from draft to approved, and fires.

Done when: a draft rule is replayed on every stored day, approved, and seen
firing on the next tick. On a made-up scratch workspace
(tests/made_up_cluster.py), offline; the owner's answers here are test
stand-ins (A3).
"""
from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
import yaml

import made_up_cluster as mu
from ascender import cli, detect, inbox, ledger, tick, unattended
from ascender.cases import apply as apply_mod
from ascender.recorder import lists
from ascender.rules import drafts, replay
from ascender.snapshot import verdict
from detectors.core import facts

POOL = "alpha"
DAY2, DAY3 = "2026-11-18", "2026-11-19"
NAME = "preemptions-any"
RULE_ID = "made-up-preemptions-any"
FIT = {"state": "on", "why": "a made-up draft: any preemption is worth a look",
       "threshold_source": "hand_picked", "threshold_note": "any preemption",
       "levels": {"warn_above": 0}}


def _copy_day(ws, src_day, day):
    src, dst = ws / "snapshots" / src_day, ws / "snapshots" / day
    shutil.copytree(src, dst)
    old, new = mu.MOMENT, f"{day}T23:59:59Z"
    for p in (dst / "replies" / "replies.jsonl", dst / "manifest.json"):
        p.write_text(p.read_text(encoding="utf-8").replace(old, new).replace(src_day, day),
                     encoding="utf-8")
    return dst


def _pack_rule(rule_id):
    for f in sorted(replay.PACK_RULES.glob("*.yaml")):
        for r in yaml.safe_load(f.read_text(encoding="utf-8")):
            if r["id"] == rule_id:
                return r
    raise KeyError(rule_id)


def _new_rule(**over):
    """The pack's preemptions rule under a new ID: its questions are the
    pack rule's, so every stored day saved their replies."""
    r = dict(_pack_rule("preemptions"), id=RULE_ID,
             title="Any preemption (a made-up cluster rule)", tags=["waste", "made-up"])
    r.pop("requires", None)
    r.update(over)
    return r


@pytest.fixture
def offline(monkeypatch):
    for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
    monkeypatch.delenv(unattended.ENV, raising=False)


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    try:
        for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH"):
            mp.delenv(name, raising=False)
        mp.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
        tmp = tmp_path_factory.mktemp("p8-rule-drafts")
        ws = tmp / "ws"
        mu.build(ws, lists.DEFAULT_DETECTORS, tmp / "discover")
        _copy_day(ws, mu.DAY, DAY2)
        return ws
    finally:
        mp.undo()


@pytest.fixture
def ws(built, tmp_path, offline):
    w = tmp_path / "ws"
    shutil.copytree(built, w)
    return w


def _events(ws, kind):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == kind]


def _answer(ws, iid, choice):
    p = inbox.answers_dir(ws) / f"{iid}.yaml"       # the owner's file (test only)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"choice: {choice}\nwho: Avery\n")


# --------------------------------------------------------------------------- #
# Done when
# --------------------------------------------------------------------------- #


def test_a_draft_rule_is_replayed_on_every_day_approved_and_fires_on_the_next_tick(ws):
    fpath = facts.fitted_path(ws)
    fpath.write_text("# the owner's notes stay\n" + fpath.read_text(encoding="utf-8"))
    d = drafts.write(ws, NAME, rules=[_new_rule()], fits={POOL: {RULE_ID: FIT}})
    assert d["folder"] == f"rules/drafts/rule-{NAME}"
    res = drafts.propose(ws, NAME, by="agent-x", why="preemptions are waste")
    r = res["replays"][POOL]
    assert r["complete"] and r["days"] == [mu.DAY, DAY2], r
    assert drafts._fired(r, RULE_ID)[0] == [mu.DAY, DAY2]
    [ev] = _events(ws, "rule-drafted")
    assert ev["source"] == "agent" and ev["detail"]["sha256"] == res["sha256"]
    item = inbox.find_item(ws, res["item"])
    assert item["kind"] == "rule-approval" and item["refs"] == [d["folder"]]
    text = Path(item["path"]).read_text()
    assert f"Draft sha256: `{res['sha256']}`" in text and "not targets" in text
    assert f"`{RULE_ID}` fired on 2 of 2 day(s)" in text
    # A draft is not in use.
    assert facts.approved_rules_dir(ws) is None
    assert RULE_ID not in yaml.safe_load(fpath.read_text())["pools"][POOL]["rules"]
    fit_before = fpath.read_bytes()
    # Safe twice: the replay is reused, one event, one item.
    again = drafts.propose(ws, NAME, by="agent-x")
    assert again["item"] == res["item"] and len(_events(ws, "rule-drafted")) == 1
    # Only the owner approves.
    with pytest.raises(unattended.Refused):
        drafts.decide(ws, NAME, "approve", digest=res["sha256"], who="Avery", source="chat",
                      environ={"ASCENDER_UNATTENDED": "1"})
    with pytest.raises(drafts.DraftError, match="only the owner"):
        drafts.decide(ws, NAME, "approve", digest=res["sha256"], who="x", source="agent")
    # The owner answers the item; apply acts on it, even unattended.
    _answer(ws, res["item"], "approve")
    out = apply_mod.apply(ws, tools=None, out=lambda s: None,
                          environ={"ASCENDER_UNATTENDED": "1"})
    assert out["left"] == [], out
    approved = ws / "rules" / "approved" / f"{NAME}.yaml"
    assert [x["id"] for x in yaml.safe_load(approved.read_text())] == [RULE_ID]
    ftext = fpath.read_text()
    assert ftext.startswith("# the owner's notes stay\n")
    fit = yaml.safe_load(ftext)
    assert fit["pools"][POOL]["rules"][RULE_ID]["levels"] == {"warn_above": 0}
    assert RULE_ID not in fit["pools"]["beta"]["rules"]
    [ok] = _events(ws, "rule-approved")
    assert ok["source"] == "inbox" and ok["who"] == "Avery" and ok["detail"]["item"] == res["item"]
    from ascender import owner_files                                     # issue #426
    assert ok["detail"][owner_files.KEY] == [{
        "file": "rules/fitted.yaml", "sha256_before": owner_files.sha(fit_before),
        "sha256_after": owner_files.sha(fpath.read_bytes())}]
    # Twice: nothing new.
    assert apply_mod.apply(ws, tools=None, out=lambda s: None) == {"done": [], "left": []}
    assert drafts.decide(ws, NAME, "approve", digest=res["sha256"][:12], who="Avery",
                         source="chat", environ={})["state"] == "already"
    assert len(_events(ws, "rule-approved")) == 1 and fpath.read_text() == ftext
    assert drafts.status(ws) == [{"name": NAME, "folder": d["folder"],
                                  "sha256": res["sha256"], "state": "approved"}]
    # The next tick: a new day, the verdict of record, signals.
    snap = _copy_day(ws, mu.DAY, DAY3)
    summary, spath = detect.run_detect(workspace=ws, snapshot=snap)
    rec = summary["pools"][POOL]["detectors"]["rule_pack"]
    [v] = [x for x in json.loads(Path(rec["output"]).read_text())["verdicts"]
           if x["id"] == RULE_ID]
    assert v["verdict"] == "warn", v
    verdict.copy_outputs(snap, summary, spath, DAY3)
    verdict.save_config(snap, ws)
    tick.run(ws, snapshots=[DAY3], group_mode="auto", out=lambda s: None)
    sdoc = json.loads((ws / "signals" / f"{DAY3}.json").read_text())
    sigs = [s for s in sdoc["signals"] if s["what"] == RULE_ID]
    assert [s["pool_id"] for s in sigs] == [POOL]


# --------------------------------------------------------------------------- #
# What is refused
# --------------------------------------------------------------------------- #


@pytest.fixture
def bare(tmp_path, offline):
    w = tmp_path / "bare"
    mu.write_workspace(w)
    return w


def test_a_draft_adds_new_rules_only_and_leaves_levels_of_others_alone(bare):
    drafts.write(bare, "a", rules=[_new_rule(id="preemptions")],
                 fits={POOL: {"preemptions": FIT}})
    with pytest.raises(drafts.DraftError, match="is a rule pack rule"):
        drafts.load(bare, "a")
    drafts.write(bare, "b", rules=[_new_rule()],
                 fits={POOL: {RULE_ID: FIT, "kv-cache-pressure": FIT}})
    with pytest.raises(drafts.DraftError, match="waits on the \"optimal\" step"):
        drafts.load(bare, "b")
    drafts.write(bare, "c", rules=[_new_rule()], fits={"nowhere": {RULE_ID: FIT}})
    with pytest.raises(drafts.DraftError, match="not in cluster.yaml"):
        drafts.load(bare, "c")
    drafts.write(bare, "d", rules=[_new_rule(query='sum(x{namespace="prod"})', guards=[])],
                 fits={POOL: {RULE_ID: FIT}})
    with pytest.raises(drafts.DraftError, match="lint: .*a namespace is named directly"):
        drafts.load(bare, "d")
    with pytest.raises(drafts.DraftError, match="not a draft name"):
        drafts.folder(bare, "../x")


def test_approval_needs_a_complete_replay_of_this_very_draft(ws):
    drafts.write(ws, NAME, rules=[_new_rule()], fits={POOL: {RULE_ID: FIT}})
    digest = drafts.sha(drafts.folder(ws, NAME))
    with pytest.raises(drafts.DraftError, match="no replay of this draft"):
        drafts.decide(ws, NAME, "approve", digest=digest, who="Avery", source="chat",
                      environ={})
    # A question no day saved: the replay is not complete without --local.
    q = "sum(increase(vllm:num_preemptions_total{$VLLM_SELECTOR}[$LOOKBACK])) * 3"
    drafts.write(ws, NAME, rules=[_new_rule(query=q, guards=[])], fits={POOL: {RULE_ID: FIT}})
    res = drafts.propose(ws, NAME, by="agent-x")
    assert not res["complete"]
    assert "--local" in res["replays"][POOL]["gaps"][0]
    assert "NOT COMPLETE" in Path(inbox.find_item(ws, res["item"])["path"]).read_text()
    with pytest.raises(drafts.DraftError, match="not replayed on every stored day"):
        drafts.decide(ws, NAME, "approve", digest=res["sha256"], who="Avery", source="chat",
                      environ={})
    # An answer to an older draft approves nothing.
    with pytest.raises(drafts.DraftError, match="changed since it was asked"):
        drafts.decide(ws, NAME, "approve", digest=digest, who="Avery", source="chat",
                      environ={})
    assert facts.approved_rules_dir(ws) is None


def test_the_owner_rejects_in_chat_and_nothing_goes_into_use(ws, capsys):
    drafts.write(ws, NAME, rules=[_new_rule()], fits={POOL: {RULE_ID: FIT}})
    before = facts.fitted_path(ws).read_bytes()
    digest = drafts.sha(drafts.folder(ws, NAME))
    assert cli.main(["rules", "reject", NAME, "--digest", digest[:12], "--who", "Avery",
                     "--workspace", str(ws)]) == 0
    assert "rejected" in capsys.readouterr().out
    assert [e["detail"]["sha256"] for e in _events(ws, "rule-rejected")] == [digest]
    assert facts.approved_rules_dir(ws) is None and facts.fitted_path(ws).read_bytes() == before
    assert drafts.status(ws)[0]["state"] == "rejected"
    assert cli.main(["rules", "drafts", "--workspace", str(ws)]) == 0


# --------------------------------------------------------------------------- #
# The fit is added as text
# --------------------------------------------------------------------------- #

FITTED = """# header comment
schema: fitted/1
pools:
  a:
    fitted_by: x
    # a note on the producers
    prefix_producers:
      from: owner
      index_role: {p: prefill}
    rules:
      r1:
        state: 'on'
        why: one
        levels: {}
    # a trailing note for a
  b:
    rules:
      r1:
        state: 'off'
        why: missing
    fitted_on: '2026-11-21'
"""


def test_new_fit_entries_are_added_and_every_comment_stays():
    new = drafts.merge_fit_text(FITTED, {"a": {"r2": {"state": "on", "why": "two",
                                                      "levels": {"warn_above": 1}}},
                                         "b": {"r2": {"state": "off", "why": "no"}}})
    for line in FITTED.splitlines():
        assert line in new.splitlines()
    doc = yaml.safe_load(new)
    assert list(doc["pools"]["a"]["rules"]) == ["r1", "r2"]
    assert doc["pools"]["b"]["rules"]["r2"] == {"state": "off", "why": "no"}
    assert doc["pools"]["b"]["fitted_on"] == "2026-11-21"
    assert new.index("r2:") < new.index("# a trailing note for a")
    with pytest.raises(drafts.DraftError, match="rules:"):
        drafts.merge_fit_text("schema: fitted/1\npools:\n  a:\n    fitted_by: x\n",
                              {"a": {"r2": {"state": "off", "why": "no"}}})
    with pytest.raises(drafts.DraftError):
        drafts.merge_fit_text("schema: fitted/1\npools:\n  a:\n    rules: {r1: {state: 'off', "
                              "why: x}}\n", {"a": {"r2": {"state": "off", "why": "no"}}})

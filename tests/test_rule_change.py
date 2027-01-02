"""The owner changes one rule's fit for one pool: drafted, tried on every
stored day, approved by the owner only, written as a one-entry text edit
of rules/fitted.yaml, and logged.

Most tests use made-up stored days (tests/phase8_fakes.py: no rule pack
runs). A level change replays the real rule pack from a made-up snapshot
(tests/made_up_cluster.py). Offline; the owner's answers here are test
stand-ins (A3).
"""
from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path

import pytest
import yaml

import made_up_cluster as mu
import phase8_fakes as p8
from ascender import cli, inbox, ledger, plain, standing_rule, unattended
from ascender.cases import apply as apply_mod
from ascender.recorder import lists
from ascender.rules import change, drafts, replay, sweep
from detectors.core import facts
from detectors.rule_pack import run_rules

POOL = "maple"
RULE = "made-up-kv-balance"
D1, D2, D3, D4 = p8.days(4)
ON = {"state": "on", "why": "Fitted at onboarding.", "threshold_source": "typical",
      "levels": {"warn_above": 0.3, "crit_above": 0.6}}
FITTED = f"""# The owner's notes at the top stay.
schema: fitted/1
pools:
  maple:
    fitted_by: test
    rules:
      # a note on the first rule
      {RULE}:
        state: 'on'
        why: Fitted at onboarding.
        threshold_source: typical
        levels:
          warn_above: 0.3
          crit_above: 0.6
      made-up-other: {{state: 'on', why: another rule, levels: {{}}}}
    # a trailing note for maple
  oak:
    rules:
      {RULE}:
        state: 'on'
        why: Fitted at onboarding.
        levels: {{warn_above: 0.3}}
  elm:
    rules: {{}}
"""
ENV = {}
UNATTENDED = {unattended.ENV: "1"}


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for k in (unattended.ENV, "PROM_URL", "PROM_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    w = tmp_path / "ws"
    p8.write_workspace(w)
    (w / "rules").mkdir()
    facts.fitted_path(w).write_text(FITTED, encoding="utf-8")
    for d in (D1, D2, D3):
        p8.write_day(w, d, {"vllm:num_preemptions_total": {POOL: "live"}})
    p8.write_verdicts(w, D1, POOL, [p8.verdict(RULE, "warn", 0.4)])
    p8.write_verdicts(w, D2, POOL, [p8.verdict(RULE, "ok", 0.1)])
    p8.write_verdicts(w, D3, POOL, [p8.verdict(RULE, "crit", 0.7)])
    return w


def _events(ws, kind):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == kind]


def _off(ws, **over):
    args = dict(pool=POOL, rule=RULE, why="KV use does not track the work here", by="Avery",
                turn="off")
    args.update(over)
    return change.draft(ws, **args)


def _answer(ws, iid, choice):
    p = inbox.answers_dir(ws) / f"{iid}.yaml"       # the owner's file (test only)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"choice: {choice}\nwho: Avery\n")


# --------------------------------------------------------------------------- #
# Draft: what is refused
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("over,match", [
    ({"pool": "nowhere"}, "not in cluster.yaml"),
    ({"rule": "made-up-never-fitted"}, "no fit for pool maple.*new rule"),
    ({"pool": "elm"}, "no fit for pool elm"),
    ({"turn": "on"}, "no change: .* is already on"),
    ({"turn": None, "levels": ["warn_above=0.3"]}, "no change"),
    ({"turn": None, "levels": ["warn_abov=1"]}, "not an alert level"),
    ({"turn": None, "levels": ["warn_above=lots"]}, "not a number"),
    ({"turn": None, "levels": ["warn_above=nan"]}, "not a finite number"),
    ({"turn": None, "levels": ["expect_zero=maybe"]}, "true or false"),
    ({"turn": None, "levels": ["warn_above"]}, "KEY=VALUE"),
    ({"turn": None, "levels": ["warn_above=1", "warn_above=2"]}, "twice"),
    ({"levels": ["warn_above=1"]}, "--off takes no levels"),
    ({"turn": None}, "say what changes"),
    ({"why": "  "}, "say why"),
    ({"name": "../x"}, "not a draft name"),
])
def test_a_draft_is_refused_before_anything_is_written(ws, over, match):
    before = p8.tree(ws)
    with pytest.raises(change.ChangeError, match=match):
        _off(ws, **over)
    assert p8.tree(ws) == before


def test_turning_on_a_rule_with_no_levels_is_refused(ws):
    text = FITTED.replace("levels: {}}", "levels: {}}\n      made-up-bare: {state: 'off', "
                                         "why: no metric}")
    facts.fitted_path(ws).write_text(text)
    with pytest.raises(change.ChangeError, match="no alert levels.*--level"):
        _off(ws, rule="made-up-bare", turn="on")
    res = _off(ws, rule="made-up-bare", turn="on", levels=["warn_above=5"],
               why="the metric is there now")
    assert res["to"]["state"] == "on" and res["to"]["levels"] == {"warn_above": 5}


# --------------------------------------------------------------------------- #
# Off: the record is read on every stored day; nothing runs
# --------------------------------------------------------------------------- #


def test_off_reads_the_record_on_every_stored_day_and_runs_nothing(ws, monkeypatch):
    def no_run(*a, **k):
        raise AssertionError("an off change runs nothing")
    monkeypatch.setattr(replay, "replay", no_run)
    p8.write_day(ws, D4, {"vllm:num_preemptions_total": {POOL: "live"}})   # not judged
    res = _off(ws)
    r = res["result"]
    assert r["kind"] == "off" and r["days"] == [D1, D2, D3, D4] and r["complete"]
    assert r["fired_on_record"] == [D1, D3] and r["not_judged_on"] == [D4]
    assert r["sha256"] == res["sha256"]
    assert not (ws / change.REPLAY_ROOT).exists()
    assert res["name"] == f"{RULE}-{POOL}-{ledger.now_text()[:10]}"
    doc = json.loads((ws / res["folder"] / "change.json").read_text())
    assert doc["schema"] == "rule-change/1" and doc["from"] == yaml.safe_load(FITTED)[
        "pools"][POOL]["rules"][RULE]
    assert doc["to"]["state"] == "off" and doc["to"]["levels"] == ON["levels"]
    assert doc["to"]["why"].startswith("KV use does not track the work here (changed by Avery")
    assert "Fitted at onboarding." in doc["to"]["why"]
    # The item, in plain words.
    item = inbox.find_item(ws, res["item"])
    text = Path(item["path"]).read_text()
    assert item["kind"] == "rule-change" and item["refs"] == [res["folder"]]
    assert f"Draft sha256: `{res['sha256']}`" in text
    assert "Now: on: warns above 0.3, is critical above 0.6." in text
    assert "After: off (it asks nothing and never fires)." in text
    assert f"It fired on 2 of 4 stored day(s): {D1}, {D3}. After the change it asks nothing" \
        in text
    assert "not targets" not in text                  # no level changed
    words = plain.item_plain(item, text)
    assert "maple" in words["ask"] and [c["plain"] for c in words["choices"]] == \
        ["Yes, make the change", "No, keep the rule as it is"]
    [ev] = _events(ws, "rule-change-drafted")
    assert ev["source"] == "agent" and ev["detail"]["sha256"] == res["sha256"]
    # Nothing is in use yet.
    assert facts.fitted_path(ws).read_text() == FITTED
    # Safe twice: one event, one item, the same draft.
    again = _off(ws)
    assert again["item"] == res["item"] and again["sha256"] == res["sha256"]
    assert len(_events(ws, "rule-change-drafted")) == 1


# --------------------------------------------------------------------------- #
# Approve: who, and every check before the first write
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("source,who,env,match", [
    ("tick", "Avery", ENV, "only the owner"),
    ("agent", "Avery", ENV, "only the owner"),
    (standing_rule.SOURCE, standing_rule.WHO, ENV, "only the owner"),
    ("chat", "ascender", ENV, "not a person"),
    ("chat", "agent", ENV, "not a person"),
    ("chat", "tick", ENV, "not a person"),
    ("chat", "", ENV, "say who"),
])
def test_only_the_owner_approves(ws, source, who, env, match):
    res = _off(ws)
    with pytest.raises(drafts.DraftError, match=match):
        change.decide(ws, res["name"], "approve", digest=res["sha256"], who=who,
                      source=source, environ=env)
    assert facts.fitted_path(ws).read_text() == FITTED
    assert _events(ws, "rule-fit-changed") == []


def test_chat_and_the_page_are_refused_unattended(ws):
    res = _off(ws)
    for source in ("chat", "ui"):
        with pytest.raises(unattended.Refused):
            change.decide(ws, res["name"], "approve", digest=res["sha256"], who="Avery",
                          source=source, environ=UNATTENDED)
    assert facts.fitted_path(ws).read_text() == FITTED


def test_a_stale_digest_a_changed_entry_or_a_new_day_is_refused(ws):
    res = _off(ws)
    name = res["name"]
    with pytest.raises(change.ChangeError, match="changed since it was asked"):
        change.decide(ws, name, "approve", digest="0" * 64, who="Avery", source="chat",
                      environ=ENV)
    with pytest.raises(change.ChangeError, match="changed since it was asked"):
        change.decide(ws, name, "approve", digest=res["sha256"][:8], who="Avery",
                      source="chat", environ=ENV)
    # Someone changed the entry since the draft.
    fp = facts.fitted_path(ws)
    fp.write_text(FITTED.replace("warn_above: 0.3\n          crit", "warn_above: 0.4\n"
                                                                   "          crit"))
    edited = fp.read_bytes()
    with pytest.raises(change.ChangeError, match="changed since the draft; draft again"):
        change.decide(ws, name, "approve", digest=res["sha256"], who="Avery", source="chat",
                      environ=ENV)
    assert fp.read_bytes() == edited
    # A day stored after the draft was tried.
    fp.write_text(FITTED)
    p8.write_day(ws, D4, {"vllm:num_preemptions_total": {POOL: "live"}})
    with pytest.raises(change.ChangeError, match="a day was stored after"):
        change.decide(ws, name, "approve", digest=res["sha256"], who="Avery", source="chat",
                      environ=ENV)
    assert fp.read_text() == FITTED and _events(ws, "rule-fit-changed") == []
    # Drafted again, it covers the new day and is approved.
    again = _off(ws)
    assert again["sha256"] == res["sha256"] and again["result"]["days"][-1] == D4
    assert change.decide(ws, name, "approve", digest=res["sha256"], who="Avery",
                         source="chat", environ=ENV)["state"] == "approved"


def test_the_write_changes_that_one_entry_only_and_is_logged(ws, capsys):
    fp = facts.fitted_path(ws)
    before = fp.read_bytes()
    res = _off(ws)
    assert cli.main(["rules", "change", "approve", res["name"], "--digest",
                     res["sha256"][:12], "--who", "Avery", "--workspace", str(ws)]) == 0
    assert "approved" in capsys.readouterr().out
    new = fp.read_text()
    # Every line outside the entry is the same, byte for byte.
    head, tail = FITTED.split(f"      {RULE}:\n", 1)
    assert new.startswith(head + f"      {RULE}:\n")
    rest = tail.split("      made-up-other:", 1)[1]
    assert new.endswith("      made-up-other:" + rest)
    doc = yaml.safe_load(new)
    want = yaml.safe_load(FITTED)
    want["pools"][POOL]["rules"][RULE] = res["to"]
    assert doc == want
    assert doc["pools"]["oak"] == yaml.safe_load(FITTED)["pools"]["oak"]
    [ev] = _events(ws, "rule-fit-changed")
    det = ev["detail"]
    assert ev["source"] == "chat" and ev["who"] == "Avery" and ev["pool_id"] == POOL
    assert det["fitted_before_sha256"] == hashlib.sha256(before).hexdigest()
    assert det["fitted_sha256"] == hashlib.sha256(fp.read_bytes()).hexdigest()
    assert det["owner_files"] == [{"file": "rules/fitted.yaml",          # issue #426
                                   "sha256_before": hashlib.sha256(before).hexdigest(),
                                   "sha256_after": det["fitted_sha256"]}]
    assert det["from"] == yaml.safe_load(FITTED)["pools"][POOL]["rules"][RULE]
    assert det["to"] == res["to"] and det["sha256"] == res["sha256"]
    assert det["draft"] == res["folder"] and det["recorded_late"] is False
    # The chat approval closed the open item.
    assert inbox.status(ws, {"item_id": res["item"]}) == "handled"
    # The rule pack reads it as off.
    assert facts.load_fitting(ws, POOL).rule(RULE).state == "off"
    # Twice: nothing new; a later reject is refused.
    assert change.decide(ws, res["name"], "approve", digest=res["sha256"], who="Avery",
                         source="chat", environ=ENV)["state"] == "already"
    with pytest.raises(change.ChangeError, match="already approved"):
        change.decide(ws, res["name"], "reject", digest="1" * 64, who="Avery", source="chat",
                      environ=ENV)
    assert len(_events(ws, "rule-fit-changed")) == 1 and fp.read_text() == new
    assert [r["state"] for r in change.status(ws)] == ["approved"]
    assert cli.main(["rules", "change", "list", "--workspace", str(ws)]) == 0
    assert "approved; made-up-kv-balance for maple" in capsys.readouterr().out
    # Drafting it off again says it already is.
    with pytest.raises(change.ChangeError, match="already off"):
        _off(ws)


def test_an_approve_and_an_adopt_at_the_same_time_both_end_up_in_the_file(ws, monkeypatch):
    # Issue #422: both take one lock on rules/fitted.yaml, so neither write
    # is lost, and a yes to another pool's fit is not made stale by this one.
    import threading
    import time

    from ascender.rules import adopt
    fp = facts.fitted_path(ws)
    fp.write_text(FITTED.replace("  elm:\n    rules: {}\n", ""), encoding="utf-8")
    folder = "rules/drafts/onboard-elm-2026-02-03"
    (ws / folder).mkdir(parents=True)
    (ws / folder / "fitted.yaml").write_text(yaml.safe_dump({"schema": "fitted/1", "pools": {
        "elm": {"fitted_by": "a draft", "fitted_on": "2026-02-03", "rules": {
            "made-up-rule": {"state": "on", "why": "Onboarding: made up.",
                             "levels": {"warn_above": 5}}}}}}, sort_keys=False))
    res = _off(ws)
    pv = adopt.preview(ws, pool="elm", folder=folder)
    real = change.replace_fit_text

    def slow(*a, **k):                        # the approve has read the file; it waits
        out = real(*a, **k)
        time.sleep(0.4)
        return out
    monkeypatch.setattr(change, "replace_fit_text", slow)
    errors = []

    def run(fn):
        try:
            fn()
        except Exception as exc:              # noqa: BLE001 - reported below
            errors.append(exc)
    a = threading.Thread(target=run, args=(lambda: change.decide(
        ws, res["name"], "approve", digest=res["sha256"], who="Avery", source="chat",
        environ=ENV),))
    b = threading.Thread(target=run, args=(lambda: adopt.approve(
        ws, pool="elm", folder=folder, digest=pv["code"], who="Avery",
        quote=f"yes {pv['code']}", environ=ENV),))
    a.start()
    time.sleep(0.1)
    b.start()
    a.join()
    b.join()
    assert not errors
    assert facts.load_fitting(ws, POOL).rule(RULE).state == "off"
    assert facts.load_fitting(ws, "elm").rules["made-up-rule"].levels == {"warn_above": 5}
    assert len(_events(ws, "rule-fit-changed")) == 1 and len(_events(ws, "fitted-adopted")) == 1


def test_reject_changes_no_file(ws):
    res = _off(ws)
    before = p8.tree(ws)
    out = change.decide(ws, res["name"], "reject", digest=res["sha256"][:12], who="Avery",
                        source="chat", note="keep it", environ=ENV)
    assert out["state"] == "rejected"
    assert facts.fitted_path(ws).read_text() == FITTED
    changed = {k for k in set(before) | set(p8.tree(ws)) if before.get(k) != p8.tree(ws).get(k)}
    assert changed == {"events.jsonl", "inbox/handled.json"}
    [ev] = _events(ws, "rule-change-rejected")
    assert ev["detail"]["note"] == "keep it"
    assert change.decide(ws, res["name"], "reject", digest=res["sha256"], who="Avery",
                         source="chat", environ=ENV)["state"] == "already"
    assert change.status(ws)[0]["state"] == "rejected"


# --------------------------------------------------------------------------- #
# The inbox
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("choice,kind", [("approve", "rule-fit-changed"),
                                          ("reject", "rule-change-rejected")])
def test_the_inbox_answer_is_acted_on_even_unattended(ws, choice, kind):
    res = _off(ws)
    _answer(ws, res["item"], choice)
    out = apply_mod.apply(ws, tools=None, out=lambda s: None, environ=UNATTENDED)
    assert out["left"] == [], out
    [ev] = _events(ws, kind)
    assert ev["source"] == "inbox" and ev["who"] == "Avery"
    assert ev["detail"]["item"] == res["item"]
    off = facts.load_fitting(ws, POOL).rule(RULE).state == "off"
    assert off is (choice == "approve")
    assert inbox.status(ws, {"item_id": res["item"]}) == "handled"
    assert apply_mod.apply(ws, tools=None, out=lambda s: None) == {"done": [], "left": []}
    assert len(_events(ws, kind)) == 1


def test_a_live_inbox_answer_works_in_chat(ws):
    res = _off(ws)
    out = apply_mod.answer(ws, res["item"], choice="approve", who="Avery", source="chat",
                           tools=None, appr=object(), environ=ENV)
    assert out["result"].endswith("approved")
    assert facts.load_fitting(ws, POOL).rule(RULE).state == "off"
    with pytest.raises(Exception, match="already handled"):
        apply_mod.answer(ws, res["item"], choice="approve", who="Avery", source="chat",
                         tools=None, appr=object(), environ=ENV)


def test_an_answer_to_an_older_draft_approves_nothing(ws):
    res = _off(ws)
    newer = _off(ws, why="a better reason")
    assert newer["sha256"] != res["sha256"] and newer["item"] != res["item"]
    # The newer draft (same name, another sha256) replaced the older card:
    # the draft it names is gone, so nothing can act on its answer.
    assert inbox.status(ws, {"item_id": res["item"]}) == "handled"
    assert inbox.handled(ws)[res["item"]]["result"] == f"replaced by change-{newer['name']}"
    _answer(ws, res["item"], "approve")
    out = apply_mod.apply(ws, tools=None, out=lambda s: None)
    assert out == {"done": [], "left": []}
    assert facts.fitted_path(ws).read_text() == FITTED


# --------------------------------------------------------------------------- #
# A re-draft supersedes the older draft (issue #15)
# --------------------------------------------------------------------------- #


def test_a_redraft_supersedes_the_out_of_date_draft_and_closes_its_card(ws):
    """A draft a new stored day made out of date is refused with 'draft
    again'; drafting it again supersedes the old draft, closes its card, and
    approving the new draft leaves no open rule-change card for the pool."""
    first = _off(ws)
    p8.write_day(ws, D4, {"vllm:num_preemptions_total": {POOL: "live"}})
    # The refusal says drafting again closes the card.
    with pytest.raises(change.ChangeError, match="a day was stored after it was tried; draft "
                                                    "again.*closes this item's card"):
        change.decide(ws, first["name"], "approve", digest=first["sha256"], who="Avery",
                      source="chat", environ=ENV)
    # Drafted again under a new name: the same change, tried on the new day
    # set, so the same sha256.
    second = _off(ws, name="again")
    assert second["name"] != first["name"] and second["item"] != first["item"]
    assert second["sha256"] == first["sha256"]
    # The old draft is superseded and its card closed with what replaced it.
    assert inbox.status(ws, {"item_id": first["item"]}) == "handled"
    assert inbox.handled(ws)[first["item"]]["result"] == f"replaced by change-again"
    states = {r["name"]: r["state"] for r in change.status(ws)}
    assert states[first["name"]] == "superseded (by change-again)"
    assert states["again"] == "draft"
    [ev] = _events(ws, "rule-change-superseded")
    assert (ev["detail"]["name"], ev["detail"]["sha256"],
            ev["detail"]["superseded_by"]) == (first["name"], first["sha256"], "again")
    assert ev["detail"]["item"] == first["item"]
    assert ev["detail"]["why"] == "a day was stored after it was tried"
    # Safe twice: the same card, one supersede event.
    assert _off(ws, name="again")["item"] == second["item"]
    assert len(_events(ws, "rule-change-superseded")) == 1
    # The new draft is approved, and no rule-change card waits on the owner.
    assert change.decide(ws, "again", "approve", digest=second["sha256"], who="Avery",
                         source="chat", environ=ENV)["state"] == "approved"
    waiting = [i for i in inbox.walk(ws) if i["kind"] == "rule-change"
               and i["pool_id"] == POOL and i["state"] != "handled"]
    assert waiting == []
    states = {r["name"]: r["state"] for r in change.status(ws)}
    assert states[first["name"]] == "superseded (by change-again)"
    assert states["again"] == "approved"


def test_a_fresh_alternative_draft_keeps_its_card_until_one_is_approved(ws):
    first = _off(ws, name="one")
    second = _off(ws, name="two", why="a different reason")
    assert second["sha256"] != first["sha256"]
    # Both drafts are current: two drafts may ask alternatives, and both
    # cards wait on the owner.
    assert _events(ws, "rule-change-superseded") == []
    assert inbox.status(ws, {"item_id": first["item"]}) == "open"
    assert inbox.status(ws, {"item_id": second["item"]}) == "open"
    # Approving one makes the other unapprovable (rules/fitted.yaml's entry
    # changed since its draft), so it is superseded and its card closed.
    assert change.decide(ws, "one", "approve", digest=first["sha256"], who="Avery",
                         source="chat", environ=ENV)["state"] == "approved"
    assert inbox.status(ws, {"item_id": second["item"]}) == "handled"
    assert inbox.handled(ws)[second["item"]]["result"] == "replaced by change-one"
    assert {r["name"]: r["state"] for r in change.status(ws)}["two"] == \
        "superseded (by change-one)"
    # The superseded draft is still refused by the out-of-date check.
    with pytest.raises(change.ChangeError, match="changed since the draft"):
        change.decide(ws, "two", "approve", digest=second["sha256"], who="Avery",
                      source="chat", environ=ENV)


# --------------------------------------------------------------------------- #
# Record a change made by hand
# --------------------------------------------------------------------------- #


def test_record_writes_one_event_changes_no_file_and_is_safe_twice(ws, capsys):
    fp = facts.fitted_path(ws)
    backup = ws / "rules" / "fitted.yaml.bak-made-up"
    shutil.copyfile(fp, backup)
    edited = FITTED.replace(f"""      {RULE}:
        state: 'on'
        why: Fitted at onboarding.""", f"""      {RULE}:
        state: 'off'
        why: 'Turned off by hand. Was on: Fitted at onboarding.'""", 1)
    fp.write_text(edited)
    before = p8.tree(ws)
    args = ["rules", "change", "record", "--pool", POOL, "--rule", RULE, "--why",
            "KV use does not track the work here", "--who", "Avery", "--before-file",
            "rules/fitted.yaml.bak-made-up", "--at", "2026-10-02", "--workspace", str(ws)]
    assert cli.main(args) == 0
    assert capsys.readouterr().out.startswith("recorded: event ev-")
    [ev] = _events(ws, "rule-fit-changed")
    det = ev["detail"]
    assert det["recorded_late"] is True and det["changed_on"] == "2026-10-02"
    assert det["from"]["state"] == "on" and det["to"]["state"] == "off"
    assert det["before_file"] == "rules/fitted.yaml.bak-made-up"
    assert det["before_file_sha256"] == hashlib.sha256(backup.read_bytes()).hexdigest()
    assert det["fitted_now_sha256"] == hashlib.sha256(fp.read_bytes()).hexdigest()
    # Nothing is written: the file as it is, so the next write chains on (#426).
    assert det["owner_files"] == [{"file": "rules/fitted.yaml",
                                   "sha256_before": det["fitted_now_sha256"],
                                   "sha256_after": det["fitted_now_sha256"]}]
    after = p8.tree(ws)
    assert {k for k in after if before.get(k) != after[k]} == {"events.jsonl"}
    assert cli.main(args) == 0
    assert capsys.readouterr().out.startswith("already: ")
    assert len(_events(ws, "rule-fit-changed")) == 1
    # Owner only, and the same entry in both files is no change.
    with pytest.raises(drafts.DraftError, match="only the owner"):
        change.record(ws, pool=POOL, rule=RULE, why="x", who="Avery", before_file=backup,
                      source="agent")
    with pytest.raises(unattended.Refused):
        change.record(ws, pool=POOL, rule=RULE, why="x", who="Avery", before_file=backup,
                      environ=UNATTENDED)
    with pytest.raises(change.ChangeError, match="the same in both files"):
        change.record(ws, pool="oak", rule=RULE, why="x", who="Avery", before_file=backup)
    with pytest.raises(change.ChangeError, match="YYYY-MM-DD"):
        change.record(ws, pool=POOL, rule=RULE, why="x", who="Avery", before_file=backup,
                      at="Dec 1")


# --------------------------------------------------------------------------- #
# The sweep's finish check
# --------------------------------------------------------------------------- #


def test_sweep_finish_accepts_an_owner_change_made_during_the_run(ws):
    run = sweep.prepare(ws, POOL, by="sweep-agent", workers=1)["run"]
    res = _off(ws)                                    # the owner, in chat, meanwhile
    change.decide(ws, res["name"], "approve", digest=res["sha256"], who="Avery",
                  source="chat", environ=ENV)
    doc = sweep.finish(ws, run, by="sweep-agent")
    assert doc["ok"], doc["not_allowed"]
    assert doc["owner_rule_changes"] == [e["event_id"] for e in _events(ws, "rule-fit-changed")]


def test_sweep_finish_still_refuses_an_unexplained_edit(ws):
    run = sweep.prepare(ws, POOL, by="sweep-agent", workers=1)["run"]
    res = _off(ws)
    change.decide(ws, res["name"], "approve", digest=res["sha256"], who="Avery",
                  source="chat", environ=ENV)
    fp = facts.fitted_path(ws)
    fp.write_text(fp.read_text().replace("made-up-other: {state: 'on'",
                                         "made-up-other: {state: 'off'"))
    doc = sweep.finish(ws, run, by="sweep-agent")
    assert not doc["ok"] and "rules/fitted.yaml: changed" in doc["not_allowed"]


def test_sweep_finish_refuses_a_change_event_an_agent_wrote(ws):
    run = sweep.prepare(ws, POOL, by="sweep-agent", workers=1)["run"]
    fp = facts.fitted_path(ws)
    before = hashlib.sha256(fp.read_bytes()).hexdigest()
    fp.write_text(FITTED.replace("state: 'on'", "state: 'off'", 1))
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        "rule-fit-changed", who="sweep-agent", source="agent", cluster_id="madeup",
        pool_id=POOL, key=["forged"],
        detail={"name": None, "fitted_before_sha256": before,
                "fitted_sha256": hashlib.sha256(fp.read_bytes()).hexdigest()})])
    doc = sweep.finish(ws, run, by="sweep-agent")
    bad = "\n".join(doc["not_allowed"])
    assert not doc["ok"] and "rules/fitted.yaml: changed" in bad and "rule-fit-changed" in bad


def test_sweep_finish_accepts_a_change_draft_and_refuses_its_approval(ws):
    run = sweep.prepare(ws, POOL, by="sweep-agent", workers=1)["run"]
    res = _off(ws, by="sweep-agent")
    doc = sweep.finish(ws, run, by="sweep-agent")
    assert doc["ok"], doc["not_allowed"]
    assert doc["change_drafts"] == [res["name"]] and doc["problems"] == []
    assert any(p.endswith(f"{res['item']}.md") for p in doc["inbox_items"])
    # A change folder written by hand, not drafted with the command, is a problem to fix.
    run2 = sweep.prepare(ws, "oak", by="sweep-agent", workers=1)["run"]
    d = ws / "rules" / "drafts" / "change-by-hand"
    d.mkdir(parents=True)
    (d / "change.json").write_text(json.dumps(dict(json.loads(
        (ws / res["folder"] / "change.json").read_text()), why="by hand")))
    doc2 = sweep.finish(ws, run2, by="sweep-agent")
    assert doc2["ok"] and any("not drafted with" in p for p in doc2["problems"])


def test_sweep_finish_accepts_a_redraft_that_supersedes_the_older_card(ws):
    """A change draft of the sweep that replaces an older card the owner
    never answered (here: the same name drafted again, so the card names a
    draft that is gone) is the sweep's to draft: the supersede event and the
    row that closes the old card are not flagged (issue #15)."""
    first = _off(ws, by="sweep-agent")              # before the sweep, unanswered
    run = sweep.prepare(ws, POOL, by="sweep-agent", workers=1)["run"]
    second = _off(ws, by="sweep-agent", why="a better reason")
    assert second["name"] == first["name"] and second["sha256"] != first["sha256"]
    assert second["superseded"] == [first["name"]]
    doc = sweep.finish(ws, run, by="sweep-agent")
    assert doc["ok"], doc["not_allowed"]
    assert doc["change_drafts"] == [first["name"]]
    assert inbox.status(ws, {"item_id": first["item"]}) == "handled"
    assert inbox.handled(ws)[first["item"]]["result"] == f"replaced by change-{second['name']}"


@pytest.mark.parametrize("newer", ["not-drafted", "current-alternative"])
def test_sweep_finish_refuses_a_supersede_that_change_did_not_write(ws, newer):
    """A supersede event and closed row that the sweep's session wrote by
    hand, not Ascender's code, are flagged: the newer draft was not drafted
    in this run, or the card it closes is still current (an alternative the
    owner may approve) (issue #15)."""
    first = _off(ws, by="Avery")                    # current, waits on the owner
    run = sweep.prepare(ws, POOL, by="sweep-agent", workers=1)["run"]
    if newer == "not-drafted":
        by_name, by_sha = "made-up", "0" * 64
    else:
        second = _off(ws, by="sweep-agent", name="other", why="another reason")
        assert second["superseded"] == []             # change keeps the alternative
        by_name, by_sha = second["name"], second["sha256"]
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        change.SUPERSEDED, who="sweep-agent", source="agent", cluster_id="madeup",
        pool_id=POOL, key=["superseded", first["name"], first["sha256"], by_name],
        detail={"name": first["name"], "sha256": first["sha256"], "pool": POOL,
                "rule": RULE, "draft": first["folder"], "item": first["item"],
                "why": "by hand", "superseded_by": by_name,
                "superseded_by_sha256": by_sha})])
    inbox.mark_handled(ws, first["item"], by=change.CLOSED_BY,
                       result=f"replaced by change-{by_name}", answer_digest=None)
    doc = sweep.finish(ws, run, by="sweep-agent")
    assert not doc["ok"]
    assert any("rule-change-superseded" in x for x in doc["not_allowed"]), doc["not_allowed"]
    assert any("handled" in x for x in doc["not_allowed"]), doc["not_allowed"]


# --------------------------------------------------------------------------- #
# The text edit of one entry
# --------------------------------------------------------------------------- #


def test_one_entry_is_replaced_as_text_in_block_and_flow_style():
    new = change.replace_fit_text(FITTED, POOL, "made-up-other",
                                  {"state": "off", "why": "gone"})
    old_lines, new_lines = FITTED.splitlines(), new.splitlines()
    assert [l for l in old_lines if "made-up-other" not in l] == \
        [l for l in new_lines if "made-up-other" not in l and l.strip() not in
         ("state: 'off'", "why: gone")]
    doc = yaml.safe_load(new)
    assert doc["pools"][POOL]["rules"]["made-up-other"] == {"state": "off", "why": "gone"}
    assert list(doc["pools"][POOL]["rules"]) == [RULE, "made-up-other"]
    new2 = change.replace_fit_text(FITTED, "oak", RULE, {"state": "off", "why": "x",
                                                        "levels": {"warn_above": 0.3}})
    assert yaml.safe_load(new2)["pools"][POOL] == yaml.safe_load(FITTED)["pools"][POOL]
    assert new2.index("# a trailing note for maple") < new2.index("  oak:")
    with pytest.raises(change.ChangeError, match="no entry"):
        change.replace_fit_text(FITTED, "elm", RULE, {"state": "off", "why": "x"})
    inline = "schema: fitted/1\npools: {maple: {rules: {r: {state: 'on', why: x}}}}\n"
    with pytest.raises(change.ChangeError, match="by hand"):
        change.replace_fit_text(inline, POOL, "r", {"state": "off", "why": "x"})


def test_level_words():
    assert change.fit_words({"state": "on", "levels": {"warn_below": 2, "expect_zero": True}}) \
        == "on: warns below 2, expects zero"
    assert change.fit_words({"state": "on", "levels": {}}) == \
        "on: only reports (no alert levels)"
    assert change.fit_words({"state": True, "why": "x"}).startswith("on, with no alert levels")
    assert change.parse_levels(["warn_above=5", "crit_above=7.5", "expect_zero=none"]) == \
        {"warn_above": 5, "crit_above": 7.5, "expect_zero": None}


# --------------------------------------------------------------------------- #
# A level change replays the one rule on every stored day (the real rule pack)
# --------------------------------------------------------------------------- #

APOOL = "alpha"
ADAY2 = "2026-11-18"
AR = "preemptions"


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    mp = pytest.MonkeyPatch()
    try:
        for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH"):
            mp.delenv(name, raising=False)
        mp.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
        tmp = tmp_path_factory.mktemp("rule-change")
        w = tmp / "ws"
        mu.build(w, lists.DEFAULT_DETECTORS, tmp / "discover")
        src, dst = w / "snapshots" / mu.DAY, w / "snapshots" / ADAY2
        shutil.copytree(src, dst)
        for p in (dst / "replies" / "replies.jsonl", dst / "manifest.json"):
            p.write_text(p.read_text(encoding="utf-8").replace(mu.MOMENT, f"{ADAY2}T23:59:59Z")
                         .replace(mu.DAY, ADAY2), encoding="utf-8")
        # The verdicts of record: it fired on the first day, not the second.
        p8.write_verdicts(w, mu.DAY, APOOL, [p8.verdict(AR, "warn", 5)])
        p8.write_verdicts(w, ADAY2, APOOL, [p8.verdict(AR, "ok", 0)])
        return w
    finally:
        mp.undo()


@pytest.fixture
def aws(built, tmp_path, monkeypatch):
    for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH", unattended.ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
    w = tmp_path / "ws"
    shutil.copytree(built, w)
    return w


def test_a_level_change_replays_only_that_rule_and_reports_both_ways(aws):
    high = change.draft(aws, pool=APOOL, rule=AR, why="preemptions are fine up to a point",
                        by="Avery", levels=["warn_above=1000000000", "crit_above=2000000000",
                                "expect_zero=none"], name="high")
    r = high["result"]
    assert r["kind"] == "replay" and r["complete"] and r["days"] == [mu.DAY, ADAY2], r
    assert all(set(x) >= {"day", "record", "after"} for x in r["by_day"])
    saved = json.loads((aws / r["scratch"] / "replay.json").read_text())
    assert saved["watched"] == [AR] and list(saved["summary"]) == [AR]
    assert saved["by_day"][0]["rules"].keys() == {AR}
    assert r["fired_on_record"] == [mu.DAY] and r["fires_after"] == []
    assert r["fired_now_quiet"] == [mu.DAY] and r["quiet_now_fires"] == []
    assert high["to"]["threshold_source"] == "hand_picked"
    assert high["to"]["levels"]["warn_above"] == 1000000000
    text = Path(inbox.find_item(aws, high["item"])["path"]).read_text()
    assert "not targets" in text and f"Fired then, quiet now: 1: {mu.DAY}." in text
    # The other way: levels that still fire make the quiet day fire.
    low = change.draft(aws, pool=APOOL, rule=AR, why="any preemption, still", by="Avery",
                       levels=["crit_above=99"], name="low")
    lr = low["result"]
    assert lr["fires_after"] == [mu.DAY, ADAY2], lr
    assert lr["quiet_now_fires"] == [ADAY2] and lr["fired_now_quiet"] == []
    # Safe twice: the replay is reused.
    stamp = (aws / r["scratch"] / "replay.json").stat().st_mtime_ns
    again = change.draft(aws, pool=APOOL, rule=AR, why="preemptions are fine up to a point",
                         by="Avery", levels=["warn_above=1000000000", "crit_above=2000000000",
                                 "expect_zero=none"], name="high")
    assert again["item"] == high["item"]
    assert (aws / r["scratch"] / "replay.json").stat().st_mtime_ns == stamp
    # Approved, the pool's entry has the new levels; the others are untouched.
    fp = facts.fitted_path(aws)
    old = yaml.safe_load(fp.read_text())
    change.decide(aws, "high", "approve", digest=high["sha256"], who="Avery", source="chat",
                  environ=ENV)
    new = yaml.safe_load(fp.read_text())
    assert new["pools"][APOOL]["rules"][AR]["levels"] == {
        "warn_above": 1000000000, "crit_above": 2000000000}
    for pid in new["pools"]:
        if pid != APOOL:
            assert new["pools"][pid] == old["pools"][pid]
    # The older "low" draft no longer matches the file.
    with pytest.raises(change.ChangeError, match="changed since the draft"):
        change.decide(aws, "low", "approve", digest=low["sha256"], who="Avery",
                      source="chat", environ=ENV)


PACK = Path(run_rules.__file__).resolve().parent / "rules"
#: A rule whose fit is a drift band only: no alert level to describe.
ADRIFT = "cached-by-source-tier-mix"


def _lints_to(aws, rule, entry):
    """The rule pack's lint on rules/fitted.yaml with one pool's entry
    replaced by a draft's `to`: what the next daily run would read were it
    approved. An entry the pack stops for not linting (`bad_fit_entry`,
    issue #13: the pass stays ok, only that rule stops) counts as an error,
    so "ok" means the rule runs."""
    doc = yaml.safe_load(facts.fitted_path(aws).read_text(encoding="utf-8"))
    doc["pools"][APOOL]["rules"][rule] = entry
    out = run_rules._lint_pass(
        PACK, fitting=facts.fitting_from_dict(doc, APOOL, "the new fit"),
        baselines=facts.load_baselines(aws, APOOL))
    bad = [f"{r.id}: {r.fit_reason}" for r in out["fitted"]
           if getattr(r, "fit_code", None) == "bad_fit_entry"]
    return dict(out, ok=out["ok"] and not bad, errors=[*out["errors"], *bad])


def _broken_note():
    return "Levels hand-picked by Avery, not targets (decision Q13)."


def test_a_level_change_that_leaves_no_alert_level_writes_no_threshold_source(aws):
    # issue #12: taking away a rule's last alert level left
    # `threshold_source: hand_picked` with no alert level to describe; the
    # pack's lint refuses such an entry and runs none of the pool's rules
    res = change.draft(aws, pool=APOOL, rule=AR, why="preemptions only reports here",
                       by="Avery", levels=["warn_above=none", "crit_above=none",
                                           "expect_zero=none"], name="report-only")
    assert res["to"]["levels"] == {}
    assert "threshold_source" not in res["to"] and "threshold_note" not in res["to"]
    out = _lints_to(aws, AR, res["to"])
    assert out["ok"], out["errors"]
    # The entry the change wrote before the fix (a source with no alert
    # level) is what the lint refuses: the issue, as it was.
    broken = dict(res["to"], threshold_source="hand_picked", threshold_note=_broken_note())
    assert not _lints_to(aws, AR, broken)["ok"]


def test_a_drift_band_change_on_a_drift_only_rule_writes_no_threshold_source(aws):
    # issue #12, the other way in: a drift band is not an alert level, so
    # changing it on a rule with no alert level must not add a source either
    res = change.draft(aws, pool=APOOL, rule=ADRIFT, why="the band was too tight",
                       by="Avery", levels=["baseline_drift_warn_pct=40"], name="drift-band")
    assert res["to"]["levels"] == {"baseline_drift_warn_pct": 40}
    assert "threshold_source" not in res["to"] and "threshold_note" not in res["to"]
    out = _lints_to(aws, ADRIFT, res["to"])
    assert out["ok"], out["errors"]
    broken = dict(res["to"], threshold_source="hand_picked", threshold_note=_broken_note())
    assert not _lints_to(aws, ADRIFT, broken)["ok"]


def test_a_drift_band_change_keeps_a_note_that_names_no_source(aws):
    # issue #12: with no source, the note says why the rule has no alert
    # levels (onboarding writes the library's note); a drift band change
    # keeps it
    note = "Drift only; no alert levels."
    path = facts.fitted_path(aws)
    doc = yaml.safe_load(path.read_text(encoding="utf-8"))
    doc["pools"][APOOL]["rules"][ADRIFT]["threshold_note"] = note
    path.write_text(yaml.safe_dump(doc, sort_keys=False), encoding="utf-8")
    res = change.draft(aws, pool=APOOL, rule=ADRIFT, why="the band was too tight",
                       by="Avery", levels=["baseline_drift_warn_pct=40"], name="drift-note")
    assert "threshold_source" not in res["to"]
    assert res["to"]["threshold_note"] == note
    out = _lints_to(aws, ADRIFT, res["to"])
    assert out["ok"], out["errors"]


# --------------------------------------------------------------------------- #
# Step 2: rule notes, read by the sweep
# --------------------------------------------------------------------------- #

from ascender import guide                      # noqa: E402
from ascender.rules import notes                # noqa: E402

WHY = "It warns on days the pool is fine: KV use is not the work done."


def test_a_note_is_added_listed_and_closed_and_each_is_safe_twice(ws, capsys):
    ev_file = ws / "snapshots" / D1 / "snapshot.json"
    before = p8.tree(ws)
    res = notes.add(ws, pool=POOL, rule=RULE, why=WHY, by="tick-agent",
                    evidence=[f"snapshots/{D1}/snapshot.json"])
    assert res["state"] == "added" and res["path"] == f"rules/notes/{res['id']}.md"
    after = p8.tree(ws)
    assert {k for k in after if before.get(k) != after[k]} == {res["path"], "events.jsonl"}
    n = notes.read(ws, res["id"])
    assert n["state"] == "open" and n["pool"] == POOL and n["rule"] == RULE
    assert n["by"] == "tick-agent" and WHY in n["body"]
    assert f"`snapshots/{D1}/snapshot.json`" in n["body"] and ev_file.is_file()
    [ev] = _events(ws, "rule-noted")
    assert ev["source"] == "agent" and ev["detail"]["id"] == res["id"]
    # Twice: the same note, no new event.
    assert notes.add(ws, pool=POOL, rule=RULE, why=WHY, by="other")["state"] == "already"
    assert len(_events(ws, "rule-noted")) == 1
    # List, through the CLI.
    assert cli.main(["rules", "note", "list", "--open", "--workspace", str(ws)]) == 0
    assert f"{res['id']}: open; {RULE} for {POOL}" in capsys.readouterr().out
    assert notes.open_count(ws) == 1
    # Close, with the draft it became.
    ch = _off(ws, by="sweep-agent")
    assert cli.main(["rules", "note", "close", res["id"], "--why", "drafted a change",
                     "--by", "sweep-agent", "--draft", ch["name"], "--workspace",
                     str(ws)]) == 0
    assert "closed" in capsys.readouterr().out
    n2 = notes.read(ws, res["id"])
    assert n2["state"] == "closed" and n2["closed_draft"] == ch["folder"]
    assert n2["body"].startswith(n["body"].rstrip("\n")) and "## Closed" in n2["body"]
    [cl] = _events(ws, "rule-note-closed")
    assert cl["detail"]["draft"] == ch["folder"] and cl["detail"]["why"] == "drafted a change"
    assert notes.close(ws, res["id"], why="drafted a change", by="x",
                       draft=ch["name"])["state"] == "already"
    with pytest.raises(notes.NoteError, match="already closed"):
        notes.close(ws, res["id"], why="another reason", by="x")
    assert len(_events(ws, "rule-note-closed")) == 1 and notes.open_count(ws) == 0
    # A note changes no rule: rules/fitted.yaml is as it was.
    assert facts.fitted_path(ws).read_text() == FITTED


@pytest.mark.parametrize("over,match", [
    ({"pool": "nowhere"}, "not in cluster.yaml"),
    ({"rule": "made-up-no-such-rule"}, "not a rule Ascender knows"),
    ({"why": " "}, "say why"),
    ({"by": ""}, "say who"),
    ({"evidence": ["no/such/file"]}, "no such file"),
])
def test_a_bad_note_is_refused_and_writes_nothing(ws, over, match):
    before = p8.tree(ws)
    args = dict(pool=POOL, rule=RULE, why=WHY, by="x")
    args.update(over)
    with pytest.raises(notes.NoteError, match=match):
        notes.add(ws, **args)
    assert p8.tree(ws) == before


def test_close_needs_a_reason_and_a_real_draft(ws):
    nid = notes.add(ws, pool=POOL, rule="preemptions", why=WHY, by="x")["id"]
    with pytest.raises(notes.NoteError, match="say why"):
        notes.close(ws, nid, why="", by="x")
    with pytest.raises(notes.NoteError, match="no draft"):
        notes.close(ws, nid, why="done", by="x", draft="nothing-here")
    with pytest.raises(notes.NoteError, match="no note"):
        notes.close(ws, "made-up-missing", why="done", by="x")
    assert notes.read(ws, nid)["state"] == "open"


def test_a_note_is_allowed_unattended(ws, monkeypatch):
    monkeypatch.setenv(unattended.ENV, "1")
    assert notes.add(ws, pool=POOL, rule=RULE, why=WHY, by="tick-agent")["state"] == "added"


@pytest.mark.parametrize("head", ["", "id: made-up-other\n", "id: 7\n"])
def test_a_note_whose_id_is_not_its_file_name_is_named_not_a_crash(ws, capsys, head):
    """A hand-edited note with no id, or with another file's id, is left out
    and named by problems(), and the map and the list still work (#368)."""
    good = notes.add(ws, pool=POOL, rule=RULE, why=WHY, by="x")["id"]
    bad = notes.notes_dir(ws) / "made-up.md"
    bad.write_text(f"---\nschema: rule-note/1\n{head}state: open\n---\nbody\n",
                   encoding="utf-8")
    with pytest.raises(notes.NoteError, match="id must be the file's name"):
        notes.read(ws, "made-up")
    assert [n["id"] for n in notes.all_notes(ws)] == [good]
    [msg] = notes.problems(ws)
    assert msg.startswith("rules/notes/made-up.md: ") and "id must be" in msg
    assert guide.build_map(ws)["top"]["rule_notes"] == 1
    assert cli.main(["rules", "note", "list", "--workspace", str(ws)]) == 0
    out = capsys.readouterr().out
    assert f"{good}: open" in out and "rules/notes/made-up.md" in out


def test_the_map_says_how_many_notes_are_open(ws):
    assert guide.build_map(ws)["top"]["rule_notes"] == 0
    assert not any("rule note" in l for l in guide.top_lines(guide.build_map(ws)))
    notes.add(ws, pool=POOL, rule=RULE, why=WHY, by="x")
    notes.add(ws, pool="oak", rule=RULE, why=WHY, by="x")
    doc = guide.build_map(ws)
    assert doc["top"]["rule_notes"] == 2
    assert "  2 rule notes open: a session said a rule looks wrong; the next sweep reads " \
           "them." in guide.top_lines(doc)


def test_the_sweep_lists_open_notes_with_verdicts_and_accepts_closes(ws):
    nid = notes.add(ws, pool=POOL, rule=RULE, why=WHY, by="tick-agent")["id"]
    notes.add(ws, pool="oak", rule=RULE, why=WHY, by="tick-agent")
    closed = notes.add(ws, pool=POOL, rule="preemptions", why="old", by="x")["id"]
    notes.close(ws, closed, why="no longer", by="x")
    res = sweep.prepare(ws, POOL, by="sweep-agent", workers=1)
    m = res["material"]
    assert [n["id"] for n in m["rule_notes"]] == [nid]
    assert m["rule_notes"][0]["verdicts"] == {D1: "warn", D2: "ok", D3: "crit"}
    assert m["rule_notes_other_pools"] == {"oak": 1}
    text = (ws / res["run"] / "material.md").read_text()
    assert f"`{nid}`" in text and f"Fired on 2 of 3 stored day(s): {D1}, {D3}." in text
    assert "pool `oak` has 1 open note(s)" in text
    assert "must not approve anything (a change too)" in text
    # What the sweep does with it: a change draft, and the note closed.
    ch = _off(ws, by="sweep-agent")
    notes.close(ws, nid, why="drafted a change for the owner", by="sweep-agent",
                draft=ch["name"])
    other = notes.add(ws, pool="elm", rule="preemptions", why="seen on elm", by="sweep-agent")
    doc = sweep.finish(ws, res["run"], by="sweep-agent")
    assert doc["ok"], doc["not_allowed"]
    assert doc["notes_closed"] == [f"rules/notes/{nid}.md"]
    assert doc["notes_added"] == [other["path"]] and doc["change_drafts"] == [ch["name"]]
    assert facts.fitted_path(ws).read_text() == FITTED


def test_the_sweep_refuses_a_note_edited_other_than_by_closing(ws):
    nid = notes.add(ws, pool=POOL, rule=RULE, why=WHY, by="tick-agent")["id"]
    run = sweep.prepare(ws, POOL, by="sweep-agent", workers=1)["run"]
    p = notes.path_of(ws, nid)
    p.write_text(p.read_text().replace(WHY, "something else"))
    doc = sweep.finish(ws, run, by="sweep-agent")
    assert not doc["ok"] and f"rules/notes/{nid}.md: changed" in doc["not_allowed"]
    # Closing it, and changing the pool on the way, is refused too.
    run2 = sweep.prepare(ws, POOL, by="sweep-agent", workers=1)
    assert run2["run"] != run
    nid2 = notes.add(ws, pool=POOL, rule="preemptions", why="b", by="x")["id"]
    run3 = sweep.prepare(ws, POOL, by="sweep-agent", workers=1)["run"]
    notes.close(ws, nid2, why="done", by="sweep-agent")
    p2 = notes.path_of(ws, nid2)
    p2.write_text(p2.read_text().replace("pool: maple", "pool: oak"))
    doc3 = sweep.finish(ws, run3, by="sweep-agent")
    assert not doc3["ok"] and f"rules/notes/{nid2}.md: changed" in doc3["not_allowed"]

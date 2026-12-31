"""Phase 8: the open-ended sweep. Material from recent days on which no rule
fired, and a check that the agent wrote drafts only. On made-up stored days
(tests/phase8_fakes.py), offline; no agent runs here: the test writes what
an agent would.
"""
from __future__ import annotations

import json

import pytest
import yaml

import phase8_fakes as p8
from ascender import cli, inbox, knowledge, ledger, unattended
from ascender.rules import drafts, sweep

POOL = "maple"
D1, D2, D3, D4 = p8.days(4)
READ = "vllm:num_preemptions_total"            # a pack rule reads it
LIVE = "vllm:made_up_unread_total"             # no rule reads these
ZERO = "vllm:made_up_stuck_total"


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for k in (unattended.ENV, "PROM_URL", "PROM_TOKEN"):
        monkeypatch.delenv(k, raising=False)
    w = tmp_path / "ws"
    p8.write_workspace(w, fitted={"schema": "fitted/1", "pools": {
        p: {"fitted_by": "test", "rules": {}} for p in p8.NS}})
    for d in (D1, D2, D3, D4):
        p8.write_day(w, d, {READ: {POOL: "live"}, LIVE: {POOL: "live"}, ZERO: {POOL: "zero"}})
    p8.write_verdicts(w, D1, POOL, [p8.verdict("preemptions", "warn", 3)])
    for d in (D2, D3):
        p8.write_verdicts(w, d, POOL, [p8.verdict("preemptions", "ok", 0)])
    return w


def _events(ws, kind):
    return [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == kind]


def _rule():
    from ascender.rules import replay
    for f in sorted(replay.PACK_RULES.glob("*.yaml")):
        for r in yaml.safe_load(f.read_text(encoding="utf-8")):
            if r["id"] == "preemptions":
                r = dict(r, id="made-up-unread-rising", title="A made-up counter rises",
                         tags=["made-up"], guards=[], query=r["query"].replace(
                             "vllm:num_preemptions_total", LIVE))
                r.pop("requires", None)
                return r
    raise KeyError("preemptions")


def test_the_sweep_reads_quiet_days_and_accepts_drafts_only(ws, capsys):
    res = sweep.prepare(ws, POOL, by="sweep-agent", days=7, workers=1)
    m = res["material"]
    assert m["days"] == [D1, D2, D3, D4]
    assert m["quiet_days"] == [D2, D3]
    assert m["days_a_rule_fired"] == {D1: ["preemptions"]}
    assert m["days_not_judged"] == [D4]           # missing is never quiet
    rows = {r["metric"]: r for r in m["metrics_no_rule_reads"]}
    assert set(rows) == {LIVE, ZERO}
    assert rows[LIVE]["status"] == "live" and rows[ZERO]["status"] == "zero"
    assert rows[LIVE]["counted_on"] == [D2, D3]
    run = ws / res["run"]
    text = (run / "material.md").read_text()
    assert "not targets" in text and f"`{LIVE}`" in text and "must not approve" in text
    [ev] = _events(ws, "sweep-prepared")
    assert ev["source"] == "agent" and ev["detail"]["quiet_days"] == [D2, D3]
    # Safe twice: the same run, one event.
    assert sweep.prepare(ws, POOL, by="sweep-agent", workers=1)["run"] == res["run"]
    assert len(_events(ws, "sweep-prepared")) == 1
    # What an agent writes: a draft fact and a draft rule.
    fact = knowledge.draft(ws, folder="cluster", slug="unread-counter-rises", title="T",
                           type_="gotcha", body="A made-up counter no rule reads rises.",
                           source="sweep", author="sweep-agent", by="sweep-agent",
                           tags=["vllm"], conditions=None)
    drafts.write(ws, "unread-rising", rules=[_rule()],
                 fits={POOL: {"made-up-unread-rising": {
                     "state": "on", "why": "made up", "threshold_source": "hand_picked",
                     "levels": {"warn_above": 0}}}})
    doc = sweep.finish(ws, res["run"], by="sweep-agent")
    assert doc["ok"], doc["not_allowed"]
    assert doc["rule_drafts"] == ["unread-rising"]
    assert doc["draft_facts"] == [fact["path"]]
    assert len(doc["inbox_items"]) == 1
    assert any("not proposed yet" in p for p in doc["problems"]), doc["problems"]
    [chk] = _events(ws, "sweep-checked")
    assert chk["detail"]["ok"] is True
    assert sweep.finish(ws, res["run"], by="sweep-agent")["state"] == "already"
    assert len(_events(ws, "sweep-checked")) == 1
    assert json.loads((run / "checked.json").read_text())["ok"] is True


def test_anything_but_a_draft_is_reported_to_the_owner(ws, capsys):
    res = sweep.prepare(ws, POOL, by="sweep-agent", workers=1)
    fp = ws / "rules" / "fitted.yaml"
    fit = yaml.safe_load(fp.read_text())
    fit["pools"][POOL]["rules"]["x"] = {"state": "off", "why": "an agent's edit"}
    fp.write_text(yaml.safe_dump(fit))
    (ws / "rules" / "approved").mkdir()
    (ws / "rules" / "approved" / "x.yaml").write_text("[]\n")
    a = inbox.answers_dir(ws) / "some-item.yaml"
    a.parent.mkdir(parents=True)
    a.write_text("choice: approve\nwho: Avery\n")
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        "fact-approved", who="Avery", source="chat", cluster_id="madeup", pool_id="_cluster",
        detail={"fact": "knowledge/cluster/x.md"})])
    (ws / "snapshots" / D2 / "series-count.maple-serving.json").write_text("{}")
    assert cli.main(["rules", "sweep", "finish", res["run"], "--by", "sweep-agent",
                     "--workspace", str(ws)]) == 1
    out = capsys.readouterr().out
    assert "NOT OK" in out
    doc = json.loads((ws / res["run"] / "checked.json").read_text())
    bad = "\n".join(doc["not_allowed"])
    for want in ("rules/fitted.yaml: changed", "rules/approved/x.yaml: added",
                 "some-item.yaml: added", "fact-approved by Avery (chat)",
                 f"snapshots/{D2}/series-count.maple-serving.json: changed"):
        assert want in bad, bad
    [chk] = _events(ws, "sweep-checked")
    assert chk["detail"]["ok"] is False


@pytest.mark.parametrize("what", ["file", "folder"])
def test_a_link_the_agent_adds_is_reported_to_the_owner(ws, what):
    # The rule pack reads rules/approved/ through a link, so a link there to
    # a file under runs/ (not hashed: scratch) is an approved rule.
    res = sweep.prepare(ws, POOL, by="sweep-agent", workers=1)
    hidden = ws / res["run"] / "hidden"
    hidden.mkdir()
    (hidden / "x.yaml").write_text("[]\n")
    approved = ws / "rules" / "approved"
    if what == "file":
        approved.mkdir()
        (approved / "x.yaml").symlink_to(hidden / "x.yaml")
        want = "rules/approved/x.yaml: added"
    else:
        approved.symlink_to(hidden, target_is_directory=True)
        want = "rules/approved: added"
    from detectors.core import facts
    assert [p.name for p in facts.approved_rule_files(ws)] == ["x.yaml"]
    doc = sweep.finish(ws, res["run"], by="sweep-agent")
    assert not doc["ok"]
    assert doc["not_allowed"] == [want]


def test_a_sweep_with_no_quiet_day_says_so(ws, capsys):
    for d in (D2, D3):
        p8.write_verdicts(ws, d, POOL, [p8.verdict("preemptions", "crit", 9)])
    assert cli.main(["rules", "sweep", "prepare", "--pool", POOL, "--by", "sweep-agent",
                     "--workspace", str(ws)]) == 0
    out = capsys.readouterr().out
    assert "quiet days (no rule fired): none" in out
    run = out.split("material: ")[1].split("/material.md")[0]
    assert "there is nothing to sweep" in (ws / run / "material.md").read_text()
    assert cli.main(["rules", "sweep", "finish", "runs/elsewhere", "--by", "x",
                     "--workspace", str(ws)]) == 1
    assert cli.main(["rules", "sweep", "prepare", "--by", "x", "--workspace", str(ws)]) == 2


# --------------------------------------------------------------------------- #
# A propose that the standing rule approved closes the item an earlier
# propose of the same draft opened in this sweep. Fixtures copied from
# tests/test_standing_rule_rules.py (a made-up scratch workspace,
# tests/made_up_cluster.py, offline).
# --------------------------------------------------------------------------- #

SR_POOL = "alpha"
SR_NAME = "preemptions-any"
SR_RULE_ID = "made-up-preemptions-any"
SR_FIT = {"state": "on", "why": "a made-up draft: any preemption is worth a look",
          "threshold_source": "hand_picked", "threshold_note": "any preemption",
          "levels": {"warn_above": 0}}


def _sr_copy_day(ws, src_day, day):
    import shutil

    import made_up_cluster as mu
    src, dst = ws / "snapshots" / src_day, ws / "snapshots" / day
    shutil.copytree(src, dst)
    old, new = mu.MOMENT, f"{day}T23:59:59Z"
    for p in (dst / "replies" / "replies.jsonl", dst / "manifest.json"):
        p.write_text(p.read_text(encoding="utf-8").replace(old, new).replace(src_day, day),
                     encoding="utf-8")
    return dst


def _sr_rule():
    from ascender.rules import replay
    for f in sorted(replay.PACK_RULES.glob("*.yaml")):
        for r in yaml.safe_load(f.read_text(encoding="utf-8")):
            if r["id"] == "preemptions":
                r = dict(r, id=SR_RULE_ID, title="Any preemption (a made-up cluster rule)",
                         tags=["waste", "made-up"])
                r.pop("requires", None)
                return r
    raise KeyError("preemptions")


@pytest.fixture(scope="module")
def sr_built(tmp_path_factory):
    import made_up_cluster as mu
    from ascender.recorder import lists
    mp = pytest.MonkeyPatch()
    try:
        for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH"):
            mp.delenv(name, raising=False)
        mp.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
        tmp = tmp_path_factory.mktemp("sweep-standing-rule")
        w = tmp / "ws"
        mu.build(w, lists.DEFAULT_DETECTORS, tmp / "discover")
        _sr_copy_day(w, mu.DAY, "2026-11-18")
        return w
    finally:
        mp.undo()


@pytest.fixture
def sr_ws(sr_built, tmp_path, monkeypatch):
    import shutil

    from ascender.rules import promote
    for name in ("PROM_URL", "PROM_TOKEN", "PYTHONPATH", unattended.ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("PROM_TOKEN_FILE", "/nonexistent/token")
    # Never the repo's rules/generic/ from a test.
    monkeypatch.setattr(promote, "GENERIC", tmp_path / "repo-generic")
    w = tmp_path / "ws"
    shutil.copytree(sr_built, w)
    return w


def _sr_on(ws):
    from ascender import standing_rule as SR
    SR.turn_on(ws, who="Pat Owner", environ={})       # a test stand-in for the owner


def _sr_propose_twice(ws, monkeypatch):
    """The sequence seen on a real sweep: the first propose's replay is not
    complete, so it opens a rule-approval item; the second is complete and
    clean, so the standing rule approves the draft and propose marks that
    item handled. The first replay's gap is stood in for by a check that
    says "not complete" during that propose only."""
    from ascender import standing_rule as SR
    drafts.write(ws, SR_NAME, rules=[_sr_rule()], fits={SR_POOL: {SR_RULE_ID: SR_FIT}})
    with monkeypatch.context() as m:
        m.setattr(SR, "check_sweep_rule", lambda w, **kw: SR._no(
            SR.SWEEP_RULE, "the replay is not complete (a test stand-in)"))
        first = drafts.propose(ws, SR_NAME, by="sweep-agent")
    assert first["approval"] is None and first["item"]
    second = drafts.propose(ws, SR_NAME, by="sweep-agent")
    assert second["approval"]["state"] == "approved" and second["item"] is None
    row = inbox.handled(ws)[first["item"]]
    assert row["by"] == "ascender rules propose" and row["answer_digest"] is None
    assert second["approval"]["event"] in row["result"]
    return first["item"], second["approval"]["event"]


def test_the_item_propose_closes_under_the_standing_rule_is_allowed(sr_ws, monkeypatch,
                                                                     capsys):
    _sr_on(sr_ws)
    run = sweep.prepare(sr_ws, SR_POOL, by="sweep-agent", workers=1)["run"]
    iid, ev = _sr_propose_twice(sr_ws, monkeypatch)
    assert cli.main(["rules", "sweep", "finish", run, "--by", "sweep-agent",
                     "--workspace", str(sr_ws)]) == 0
    out = capsys.readouterr().out
    assert "NOT ALLOWED" not in out and "ok: drafts only" in out
    doc = json.loads((sr_ws / run / "checked.json").read_text())
    assert doc["ok"] and doc["not_allowed"] == [] and doc["rule_drafts"] == [SR_NAME]
    assert [r["event"] for r in doc["approved_under_rule"]] == [ev]
    assert doc["inbox_items"] == [f"inbox/{iid}.md"]


def test_a_handled_row_for_any_other_item_is_still_not_allowed(sr_ws, monkeypatch):
    _sr_on(sr_ws)
    run = sweep.prepare(sr_ws, SR_POOL, by="sweep-agent", workers=1)["run"]
    _iid, ev = _sr_propose_twice(sr_ws, monkeypatch)
    # A fact the sweep drafts asks the owner with its own item; an agent
    # marks it handled with the same words propose uses.
    fact = knowledge.draft(sr_ws, folder="generic", slug="preemptions-are-waste", title="T",
                           type_="gotcha", body="Any preemption wastes the work done so far.",
                           source="sweep", author="sweep-agent", by="sweep-agent",
                           tags=["vllm"], conditions=None)
    other = [i for i in inbox.items(sr_ws) if i.get("kind") == "fact-approval"]
    assert other and fact["path"]
    inbox.mark_handled(sr_ws, str(other[0]["item_id"]), by=drafts.CLOSED_BY,
                       result=drafts.closed_result(ev), answer_digest=None)
    doc = sweep.finish(sr_ws, run, by="sweep-agent")
    assert doc["ok"] is False
    [bad] = doc["not_allowed"]          # added: the made-up workspace had none
    assert bad.startswith("inbox/handled.json: ")


def test_an_item_opened_before_the_sweep_is_not_closed_by_it(sr_ws, monkeypatch):
    """The item must be new in this sweep. Proposed for real, an item from
    before the sweep means the draft was proposed before it too, so the
    approval is not this sweep's anyway; here before.json is made to list
    the item (as if there at prepare) so only the item's age differs."""
    _sr_on(sr_ws)
    run = sweep.prepare(sr_ws, SR_POOL, by="sweep-agent", workers=1)["run"]
    iid, _ev = _sr_propose_twice(sr_ws, monkeypatch)
    bp = sr_ws / run / "before.json"
    before = json.loads(bp.read_text())
    rel = f"inbox/{iid}.md"
    before["state"][rel] = sweep.state_of(sr_ws)[rel]
    bp.write_text(json.dumps(before))
    doc = sweep.finish(sr_ws, run, by="sweep-agent")
    assert doc["ok"] is False
    assert [r["name"] for r in doc["approved_under_rule"]] == [SR_NAME]
    [bad] = doc["not_allowed"]
    assert bad.startswith("inbox/handled.json: ")


@pytest.mark.parametrize("field, value", [
    ("result", "approved by Ascender under the standing rule (ev-not-this-one)"),
    ("by", "sweep-agent"),
    ("answer_digest", "0" * 64),
])
def test_a_row_with_the_wrong_event_or_who_is_still_not_allowed(sr_ws, monkeypatch,
                                                                field, value):
    _sr_on(sr_ws)
    run = sweep.prepare(sr_ws, SR_POOL, by="sweep-agent", workers=1)["run"]
    iid, _ev = _sr_propose_twice(sr_ws, monkeypatch)
    path = inbox.inbox_dir(sr_ws) / inbox.HANDLED
    rows = json.loads(path.read_text())
    rows[iid][field] = value
    path.write_text(json.dumps(rows, indent=1, sort_keys=True) + "\n")
    doc = sweep.finish(sr_ws, run, by="sweep-agent")
    assert doc["ok"] is False
    [bad] = doc["not_allowed"]          # added: the made-up workspace had none
    assert bad.startswith("inbox/handled.json: ")

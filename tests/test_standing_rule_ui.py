"""Issue #33: the Standing rule tab (see it and change it) and the read-only
Config tab of `ascender ui`, the `source` of turning the rule on or off,
the step marks of `standing-rule show`, and the cluster change edits for
the standing rule's limits (--set-cost-limit, --clear-cost-limit,
--set-loop-limits).

Made-up workspaces in temp folders only. Each page test starts its own
server on a free port, in a thread, and stops only that server, through its
own handle (tests/ui_fakes.py)."""
from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

from ascender import cli, cluster_change as cc, inbox, ledger, standing_rule as SR, unattended
from ascender.ui import actions, data
from ui_fakes import Running

WHO = "Avery"

CLUSTER = """\
# Made-up cluster facts. The owner's comments stay.
cluster_id: c1
prometheus:
  url: https://prom.example
  token_file: /made/up/token
pools:
  - id: main
    namespace: main-serving
    server_label: {name: llm_d_ai_guide, value: main-prod}
    inference_pool: main-prod
    model: some/model
    expected_servers: 4

  - id: other
    namespace: other-serving
    inference_pool: other-ip

epps:
  - {name: main-epp, pool: main, role: active, since: null}
  - {name: other-epp, pool: other, role: active, since: null}
"""

GUIDE = """\
guide:
  # The owner's cost limit.
  free_run_limit: {hours: 1, dollars: 5}   # set at setup
  notify_command: [echo, hi]
"""


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(CLUSTER)
    return w


def _with_guide(ws: Path) -> None:
    (ws / "cluster.yaml").write_text(CLUSTER + "\n" + GUIDE)


def _events(ws, kind=None):
    return [e for e in ledger.read(ledger.workspace_events(ws))
            if kind is None or e["kind"] == kind]


# --------------------------------------------------------------------------- #
# standing_rule: the source, and each step's mark
# --------------------------------------------------------------------------- #


def test_on_and_off_from_the_page_write_source_ui(ws):
    ev = SR.turn_on(ws, who=WHO, environ={}, source="ui")["event"]
    assert ev["source"] == "ui" and ev["detail"]["offered"] == list(SR.STEPS)
    assert SR.state(ws)["on"] is True                 # _good_on takes ui as live
    assert SR.covers(ws, SR.PLAN).ok
    off = SR.turn_off(ws, who=WHO, environ={}, source="ui")["event"]
    assert off["source"] == "ui" and SR.state(ws)["on"] is False


def test_the_default_source_is_still_chat(ws):
    assert SR.turn_on(ws, who=WHO, environ={})["event"]["source"] == "chat"


@pytest.mark.parametrize("bad", ["agent", "inbox", "standing-rule", "tick", ""])
def test_any_other_source_is_refused(ws, bad):
    with pytest.raises(SR.RuleError):
        SR.turn_on(ws, who=WHO, environ={}, source=bad)
    assert _events(ws) == []


def test_marks_off_covered_and_not_covered(ws):
    marks = {r["step"]: r["mark"] for r in SR.show(ws)["list"]}
    assert set(marks.values()) == {SR.OFF_MARK} and list(marks) == list(SR.STEPS)
    SR.turn_on(ws, who=WHO, environ={}, only=[SR.PLAN, SR.CAPTURE])
    doc = SR.show(ws)
    marks = {r["step"]: r["mark"] for r in doc["list"]}
    assert marks[SR.PLAN] == marks[SR.CAPTURE] == SR.COVERED
    assert marks[SR.LAUNCH] == SR.NOT_COVERED
    lines = SR._lines(doc)
    assert "Not covered (these ask you):" in lines
    assert any(SR.LIST[SR.LAUNCH] in x and "not covered" in x for x in lines)


def _append_on(ws, detail_extra, steps):
    """An on-event as an older version, or another list, would have written."""
    ev = ledger.make(SR.ON, who=WHO, source="chat", cluster_id="c1", pool_id=ledger.CLUSTER,
                     at="2026-12-01T10:00:00Z",
                     detail=dict({"steps": steps, "day": "2026-12-01"}, **detail_extra))
    ledger.append(ledger.workspace_events(ws), [ev])


def test_a_step_added_after_the_rule_was_turned_on_needs_turning_on_again(ws):
    older = [s for s in SR.STEPS if s != SR.BASELINES_REFRESH]
    _append_on(ws, {"offered": older}, older)
    marks = {r["step"]: r for r in SR.show(ws)["list"]}
    assert marks[SR.BASELINES_REFRESH]["mark"] == SR.NEEDS_ON_AGAIN
    assert "again" in marks[SR.BASELINES_REFRESH]["why"]
    assert marks[SR.PLAN]["mark"] == SR.COVERED


def test_an_old_event_with_no_offered_list_says_not_covered(ws):
    _append_on(ws, {}, [SR.PLAN])
    marks = {r["step"]: r["mark"] for r in SR.show(ws)["list"]}
    assert marks[SR.PLAN] == SR.COVERED and marks[SR.DRAFT] == SR.NOT_COVERED


# --------------------------------------------------------------------------- #
# cluster_change: the limit edits
# --------------------------------------------------------------------------- #


def test_the_guide_keys_are_the_ones_the_standing_rule_reads():
    assert (cc.GUIDE, cc.COST_KEY, cc.LOOP_KEY) == (SR.LIMIT_SECTION, SR.LIMIT_KEY,
                                                    SR.LOOP_KEY)
    assert cc.COST_PARTS == SR.LIMIT_PARTS and cc.LOOP_PARTS == SR.LOOP_PARTS


def test_parse_the_limit_flags():
    ops = cc.parse_ops(set_cost_limit="hours=2,dollars=7.5", set_loop_limits="steps=4")
    assert ops == [{"op": "set_cost_limit", "limit": {"hours": 2, "dollars": 7.5}},
                   {"op": "set_loop_limits", "limits": {"steps": 4}}]
    assert cc.parse_ops(clear_cost_limit=True) == [{"op": "clear_cost_limit"}]


@pytest.mark.parametrize("kw", [
    {"set_cost_limit": "hour=1"}, {"set_cost_limit": "hours=-1"}, {"set_cost_limit": "hours=x"},
    {"set_cost_limit": "hours=nan"}, {"set_cost_limit": "hours=1,hours=2"},
    {"set_cost_limit": ""}, {"set_loop_limits": "steps=1.5"}, {"set_loop_limits": "steps=-2"},
    {"set_loop_limits": "loops=3"}, {"set_cost_limit": "hours=1", "clear_cost_limit": True}])
def test_bad_limit_flags_are_refused(kw):
    with pytest.raises(cc.ClusterChangeError):
        cc.parse_ops(**kw)


def _apply_draft(ws, ops, name):
    res = cc.draft(ws, why="limits", by=WHO, ops=ops, name=name)
    cc.decide(ws, name, "approve", digest=res["sha256"], who=WHO, source="chat",
              quote=f"go {res['code']}")
    return res


def test_set_a_cost_limit_where_there_is_no_guide(ws):
    res = _apply_draft(ws, cc.parse_ops(set_cost_limit="hours=2,dollars=10"), "lim")
    assert SR.cost_limit(ws) == {"set": True, "hours": 2.0, "dollars": 10.0, "problem": None}
    assert any("cost limit" in w for w in res["explain"]["widens"])
    text = (ws / "cluster.yaml").read_text()
    assert text.startswith(CLUSTER)                   # the rest is kept as it was


def test_replace_a_cost_limit_keeping_the_comments(ws):
    _with_guide(ws)
    _apply_draft(ws, cc.parse_ops(set_cost_limit="dollars=20"), "lim")
    text = (ws / "cluster.yaml").read_text()
    assert "# The owner's cost limit." in text and "# set at setup" in text
    assert SR.cost_limit(ws)["dollars"] == 20.0 and SR.cost_limit(ws)["hours"] is None
    assert yaml.safe_load(text)["guide"]["notify_command"] == ["echo", "hi"]


def test_clear_the_cost_limit(ws):
    _with_guide(ws)
    res = _apply_draft(ws, cc.parse_ops(clear_cost_limit=True), "clear")
    assert SR.cost_limit(ws)["set"] is False and SR.cost_limit(ws)["problem"] is None
    assert any("Clears the cost limit" in x for x in res["explain"]["lines"])
    assert not any("cost limit" in w for w in res["explain"]["widens"])
    assert yaml.safe_load((ws / "cluster.yaml").read_text())["guide"] == {
        "notify_command": ["echo", "hi"]}


def test_clear_the_only_key_comments_out_the_guide_section(ws):
    (ws / "cluster.yaml").write_text(CLUSTER + "guide:\n  free_run_limit: {hours: 1}\n")
    _apply_draft(ws, cc.parse_ops(clear_cost_limit=True), "clear")
    assert "guide" not in yaml.safe_load((ws / "cluster.yaml").read_text())
    assert SR.cost_limit(ws)["set"] is False


def test_clear_with_no_limit_is_refused(ws):
    with pytest.raises(cc.ClusterChangeError, match="no cost limit"):
        cc.draft(ws, why="x", by=WHO, ops=cc.parse_ops(clear_cost_limit=True))


def test_set_the_loop_limits(ws):
    _with_guide(ws)
    res = _apply_draft(ws, cc.parse_ops(set_loop_limits="steps=3,captures=0"), "loop")
    lim = SR.loop_limits(ws)
    assert (lim["steps"], lim["captures"], lim["set"], lim["problem"]) == (3, 0, True, None)
    assert any("cheap loop" in x for x in res["explain"]["lines"])
    assert SR.cost_limit(ws)["hours"] == 1.0          # the cost limit is left as it was


def test_the_draft_name_says_what_it_changes(ws):
    res = cc.draft(ws, why="x", by=WHO, ops=cc.parse_ops(set_loop_limits="steps=2"))
    assert res["name"].endswith("loop-limits")


def test_the_cli_flags(ws, capsys):
    rc = cli.main(["cluster", "change", "draft", "--why", "w", "--by", WHO, "--name", "lim",
                   "--set-cost-limit", "hours=3", "--set-loop-limits", "captures=1",
                   "--workspace", str(ws)])
    assert rc == 0, capsys.readouterr().out
    ops = cc.load(ws, "lim")["ops"]
    assert [o["op"] for o in ops] == ["set_cost_limit", "set_loop_limits"]
    with pytest.raises(SystemExit):                   # one of the two, never both
        cli.main(["cluster", "change", "draft", "--why", "w", "--by", WHO,
                  "--set-cost-limit", "hours=3", "--clear-cost-limit", "--workspace", str(ws)])


# --------------------------------------------------------------------------- #
# The Configuration view: the standing rule (GET /api/config, the rule-*
# actions)
# --------------------------------------------------------------------------- #


@pytest.fixture
def ui(ws):
    r = Running(ws)
    yield r
    r.stop()


def _rule(ui):
    return ui.config()["standing_rule"]


def _fields(ui):
    """What the window sends with each rule action: the rule's version and
    cluster.yaml's digest as the view gave them, and every step ticked."""
    s = _rule(ui)
    return {"version": s["version"], "base": s["cluster_sha"], "only": list(s["steps_all"])}


def test_the_view_has_the_standing_rule_and_the_config(ui):
    v = ui.config()
    assert {"config", "rules", "standing_rule", "cluster"} <= set(v)
    s = v["standing_rule"]
    assert s["steps_all"] == list(SR.STEPS) and s["version"] is not None and s["cluster_sha"]


def test_the_standing_rule_part_says_what_show_says(ui, ws):
    _with_guide(ws)
    SR.turn_on(ws, who=WHO, environ={}, only=[SR.PLAN, SR.DRAFT])
    s = _rule(ui)
    assert s["on"] is True and s["turned_on_by"] == WHO
    assert s["event"] == SR.state(ws)["event"]["event_id"]
    assert [r["step"] for r in s["list"]] == list(SR.STEPS)
    assert {r["step"]: r["words"] for r in s["list"]} == {k: SR.LIST[k] for k in SR.STEPS}
    marks = [r["mark"] for r in s["list"]]
    assert marks.count(SR.COVERED) == 2 and SR.NOT_COVERED in marks
    assert s["still_asks"] == list(SR.STILL_ASKS)
    assert s["cost_limit_text"] == "1 h / $5" and "the defaults" in s["loop_limits_text"]


def test_turn_it_on_from_the_page(ui, ws):
    st, res = ui.act("/standing-rule/on", dict(_fields(ui), who=WHO))
    assert st == 200 and res["done"]["key"] == "rule-on"
    assert res["done"]["open"] == {"type": "view", "view": "config"}
    [ev] = _events(ws, SR.ON)
    assert ev["source"] == "ui" and ev["who"] == WHO
    assert ev["detail"]["steps"] == list(SR.STEPS)


def test_turn_it_on_for_ticked_steps_only(ui, ws):
    fields = dict(_fields(ui), who=WHO, only=[SR.CAPTURE, SR.PLAN])
    c = ui.confirm("/standing-rule/on", fields)
    assert "--only plan --only capture" in c["command"]   # the same command, in list order
    st, _ = ui.do(c)
    assert st == 200
    assert SR.state(ws)["steps"] == [SR.PLAN, SR.CAPTURE]
    assert _events(ws, SR.ON)[0]["source"] == "ui"


def test_no_ticked_step_is_refused(ui, ws):
    fields = dict(_fields(ui), who=WHO)
    fields.pop("only")
    st, res = ui.preview("/standing-rule/on", fields)
    assert st == 400 and "tick at least one" in res["error"]
    assert _events(ws) == []


def test_turn_it_off_from_the_page(ui, ws):
    SR.turn_on(ws, who=WHO, environ={})
    st, res = ui.act("/standing-rule/off", dict(_fields(ui), who=WHO))
    assert st == 200 and res["done"]["key"] == "rule-off"
    off = _events(ws, SR.OFF)[-1]
    assert off["source"] == "ui" and SR.state(ws)["on"] is False


def test_an_agent_name_is_refused(ui, ws):
    st, _ = ui.preview("/standing-rule/on", dict(_fields(ui), who="ascender"))
    assert st == 400
    assert _events(ws) == []


def test_a_rule_changed_since_the_page_loaded_is_not_acted_on(ui, ws):
    fields = dict(_fields(ui), who=WHO)
    SR.turn_on(ws, who="Sam", environ={}, only=[SR.PLAN])        # from chat, meanwhile
    st, res = ui.post(ui.action_path("rule-on"), dict(fields, step="do"))
    assert st == 409 and res["kind"] == "stale" and "changed" in res["error"]
    assert len(_events(ws, SR.ON)) == 1


def test_a_rule_action_with_no_version_is_not_acted_on(ui, ws):
    SR.turn_on(ws, who=WHO, environ={})
    fields = dict(_fields(ui), who=WHO)
    fields.pop("version")
    st, res = ui.preview("/standing-rule/on", fields)
    assert st == 409 and res["kind"] == "stale"
    assert len(_events(ws, SR.ON)) == 1


def test_unattended_refuses_on_off_and_limits(ws):
    r = Running(ws, environ={unattended.ENV: "1"})
    try:
        for name in ("rule-on", "rule-off", "rule-limits"):
            st, res = r.post(r.action_path(name), {"who": WHO, "only": [SR.PLAN],
                                                   "step": "do", "cost_hours": "1"})
            assert st == 403 and res["kind"] == "unattended", (name, res)
    finally:
        r.stop()
    assert _events(ws) == []


def test_new_limits_are_a_draft_and_the_go_on_its_card_applies_them(ui, ws):
    _with_guide(ws)
    before = (ws / "cluster.yaml").read_bytes()
    fields = dict(_fields(ui), who=WHO, cost_hours="2", cost_dollars="9", loop_steps="5")
    st, res = ui.act("/standing-rule/limits", fields)
    assert st == 200 and res["done"]["key"] == "limits-drafted"
    assert (ws / "cluster.yaml").read_bytes() == before      # nothing changed yet
    [drafted] = _events(ws, cc.DRAFTED)
    assert drafted["source"] == "ui" and drafted["who"] == WHO
    [item] = [i for i in inbox.items(ws) if i.get("kind") == cc.ITEM_KIND]
    [waits] = _rule(ui)["drafts"]
    assert waits["item"] == item["item_id"]

    # The owner's go, one click on the page then Confirm (the inbox card).
    st, res = ui.act(f"/inbox/{item['item_id']}/answer",
                     {"choice": "go", "who": WHO, "back": "inbox",
                      "digest": data.item_digest(ws, item["item_id"])})
    assert st == 200, res
    assert SR.cost_limit(ws)["hours"] == 2.0 and SR.cost_limit(ws)["dollars"] == 9.0
    assert SR.loop_limits(ws)["steps"] == 5
    [changed] = _events(ws, cc.CHANGED)
    assert changed["source"] == "ui" and changed["who"] == WHO
    assert _rule(ui)["drafts"] == []


def test_clear_the_cost_limit_from_the_page(ui, ws):
    _with_guide(ws)
    c = ui.confirm("/standing-rule/limits", dict(_fields(ui), who=WHO, clear_cost="1"))
    assert "--clear-cost-limit" in c["argv"]
    assert ui.do(c)[0] == 200
    [d] = [r for r in cc.status(ws)]
    assert cc.load(ws, d["name"])["ops"] == [{"op": "clear_cost_limit"}]


@pytest.mark.parametrize("extra,words", [
    ({}, "give a new cost limit"),
    ({"cost_hours": "1", "clear_cost": "1"}, "not both"),
    ({"cost_hours": "-1"}, "0 or more"),
    ({"loop_steps": "1.5"}, "whole number"),
])
def test_bad_limits_are_refused_before_anything_is_drafted(ui, ws, extra, words):
    _with_guide(ws)
    st, res = ui.preview("/standing-rule/limits", dict(_fields(ui), who=WHO, **extra))
    assert st == 400 and words in res["error"]
    assert not (ws / cc.ROOT).exists()


def test_the_same_limits_are_no_change(ui, ws):
    _with_guide(ws)
    st, res = ui.preview("/standing-rule/limits", dict(_fields(ui), who=WHO, cost_hours="1",
                                                       cost_dollars="5"))
    assert st == 400 and "no change" in res["error"]


def test_limits_refused_when_cluster_yaml_changed_since(ui, ws):
    fields = dict(_fields(ui), who=WHO, cost_hours="2")
    _with_guide(ws)
    st, res = ui.preview("/standing-rule/limits", fields)
    assert st == 409 and "cluster.yaml changed" in res["error"]


def test_an_unreadable_events_file_is_named_and_the_rest_shows(ui, ws):
    _with_guide(ws)
    ledger.workspace_events(ws).parent.mkdir(parents=True, exist_ok=True)
    ledger.workspace_events(ws).write_text("{not json\n")
    s = _rule(ui)
    assert any("events.jsonl" in p for p in s["problems"])
    assert s["on"] is None and "can't be told" in s["why"]
    assert {r["mark"] for r in s["list"]} == {"not known"}
    assert s["cost_limit_text"] == "1 h / $5" and s["still_asks"][0] == SR.STILL_ASKS[0]
    assert s["version"] is None                     # nothing to turn on or off from


def test_an_unreadable_limit_is_named(ui, ws):
    (ws / "cluster.yaml").write_text(CLUSTER + "guide:\n  free_run_limit: {hour: 1}\n")
    problems = _rule(ui)["problems"]
    assert any("The cost limit can't be read" in p and "hour" in p for p in problems)


# --------------------------------------------------------------------------- #
# The Config tab
# --------------------------------------------------------------------------- #


def _fitted(ws):
    (ws / "rules").mkdir(exist_ok=True)
    (ws / "rules" / "fitted.yaml").write_text(yaml.safe_dump({
        "schema": "fitted/1", "pools": {"main": {
            "fitted_by": WHO, "fitted_on": "2026-12-01", "rules": {
                "R-1": {"state": "on", "why": "x", "levels": {"warn_above": 1}},
                "R-2": {"state": "off", "why": "y"},
                "R-3": {"state": "blind", "why": "z"}}}}}))


def _baselines(ws):
    d = ws / "baselines" / "main"
    d.mkdir(parents=True)
    (d / "rule-pack.yaml").write_text(yaml.safe_dump({
        "schema": "baselines/1", "pool": "main", "rules": {
            "R-1": {"baseline": 1.0, "baseline_date": "2026-12-01", "baseline_days": 3},
            "R-2": {"baseline": 2.0, "baseline_date": "2026-11-20", "baseline_days": 9}}}))
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        "baselines-adopted", who="ascender", source="standing-rule", cluster_id="c1",
        pool_id="main", at="2026-12-02T00:00:00Z",
        detail={"wrote": {"R-1": {"baseline": 1.0, "baseline_date": "2026-12-01",
                                  "baseline_days": 3}}})])


def test_the_config_view_shows_each_part(ws, tmp_path):
    _with_guide(ws)
    _fitted(ws)
    _baselines(ws)
    (ws / "rules" / "approved").mkdir()
    (ws / "rules" / "approved" / "mine.yaml").write_text("id: CL-1\n")
    token = tmp_path / "token"
    token.write_text("made-up-secret-value")
    r = Running(ws, environ={"PROM_TOKEN_FILE": str(token), "KUBECONFIG": "/made/up/kube"})
    try:
        st, v = r.get("/api/config")
    finally:
        r.stop()
    assert st == 200
    text = json.dumps(v)
    for words in ("https://prom.example", "main-serving", "llm_d_ai_guide", "some/model",
                  "main-prod", "main-epp", "1 h / $5", "CL-1", "mine.yaml"):
        assert words in text, words
    cfg = v["config"]
    assert cfg["fitted"]["main"]["counts"] == {"on": 1, "off": 1, "blind": 1}
    bl = cfg["baselines"]["main"]
    assert (bl["rules"], bl["learned"], bl["by_hand"], bl["early"]) == (2, 1, 1, 1)
    # The environment by name; of the values, only the token file's path.
    env = {e["name"]: e for e in cfg["env"]}
    assert env["PROM_TOKEN_FILE"]["value"] == str(token)
    assert env["KUBECONFIG"]["set"] is True and env["KUBECONFIG"]["value"] is None
    assert "made-up-secret-value" not in text and "/made/up/kube" not in text
    # A pool with no fitting and no baselines is named, and the rest still shows.
    assert any("other" in p and "baselines file" in p for p in cfg["problems"])


def test_the_config_view_names_an_unreadable_cluster_yaml_and_shows_the_rest(ws):
    r = Running(ws)
    try:
        (ws / "cluster.yaml").write_text("pools: [\n")
        cfg = r.config()["config"]
    finally:
        r.stop()
    assert any("cluster.yaml can't be read" in p for p in cfg["problems"])
    assert {e["name"] for e in cfg["env"]} >= {"ASCENDER_WORKSPACE", "PROM_TOKEN_FILE"}


def test_the_config_view_reads_only(ws):
    _with_guide(ws)
    before = sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*"))
    data.config_view(ws, {})
    data.standing_rule_view(ws)
    assert sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*")) == before


def test_every_rule_action_has_a_words_entry():
    for k in ("rule-on", "rule-off", "rule-same", "limits-drafted"):
        assert k in actions.DONE
    assert set(actions.RULE_ACTIONS) == {"rule-on", "rule-off", "rule-limits"}


def test_the_view_has_a_rule_the_agent_turned_on(ui, ws):
    """The agent's route (`standing-rule set`): the view says who turned it on
    and through which agent, and the window draws those words."""
    plan = SR.plan_set(ws, "on", only=[SR.PLAN], environ={})
    res = SR.set_with_yes(ws, "on", only=[SR.PLAN], digest=plan["code"], who=WHO,
                          by="Helper Agent", quote=f"yes {plan['code']}", environ={})
    s = _rule(ui)
    assert s["on"] is True and s["event"] == res["event"]["event_id"]
    assert s["turned_on_by"] == WHO
    assert s["route"] == SR.AGENT_ROUTE and s["route_by"] == "Helper Agent"
    assert [r["step"] for r in s["list"] if r["mark"] == "covered"] == [SR.PLAN]
    js = (Path(SR.__file__).parent / "ui" / "web" / "config.js").read_text()
    assert "through the agent (${s.route_by}), on your yes with its short code" in js

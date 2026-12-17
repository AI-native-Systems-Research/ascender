"""Issue #33: the Standing rule tab (see it and change it) and the read-only
Config tab of `ascender ui`, the `source` of turning the rule on or off,
the step marks of `standing-rule show`, and the cluster change edits for
the standing rule's limits (--set-cost-limit, --clear-cost-limit,
--set-loop-limits).

Made-up workspaces in temp folders only. Each page test starts its own
server on a free port, in a thread, and stops only that server."""
from __future__ import annotations

import http.client
import re
import threading
from pathlib import Path
from urllib.parse import urlencode

import pytest
import yaml

from ascender import cli, cluster_change as cc, inbox, ledger, standing_rule as SR, unattended
from ascender.ui import actions, data, server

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
# The pages
# --------------------------------------------------------------------------- #


def _unescape(v: str) -> str:
    import html
    return html.unescape(v)


class Running:
    def __init__(self, ws: Path, environ=None) -> None:
        self.srv = server.UIServer(ws, environ=environ if environ is not None else {})
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(5)

    def req(self, method, path, *, body=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=10)
        h = {"Host": f"127.0.0.1:{self.srv.port}",
             "Cookie": f"{self.srv.cookie}={self.srv.token}"}
        if body is not None:
            h["Content-Type"] = "application/x-www-form-urlencoded"
            h["Origin"] = self.srv.origin
        c.request(method, path, body=urlencode(body, doseq=True).encode() if body else None,
                  headers=h)
        r = c.getresponse()
        out = r.status, dict(r.getheaders()), r.read().decode("utf-8")
        c.close()
        return out

    def get(self, path):
        return self.req("GET", path)

    def post(self, path, body):
        return self.req("POST", path, body=body)

    def form(self, page: str, action: str) -> dict[str, list[str]]:
        """The hidden fields of the page's form that posts to `action`."""
        m = re.search(rf'<form method="post" action="{re.escape(action)}">(.*?)</form>', page,
                      re.S)
        assert m, f"no form for {action}"
        out: dict[str, list[str]] = {}
        for k, v in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">',
                               m.group(1)):
            out.setdefault(k, []).append(_unescape(v))
        return out

    def act(self, path, fields):
        """Preview, then Confirm with the confirm page's own fields."""
        st, _, page = self.post(path, dict(fields, token=self.srv.token, step="preview"))
        assert st == 200, page
        sent = self.form(page, path)
        assert sent["step"] == ["do"]
        return self.post(path, sent)


@pytest.fixture
def ui(ws):
    r = Running(ws)
    yield r
    r.stop()


def _page_fields(ui, action):
    """The form's hidden fields and its ticked boxes, as the browser sends them."""
    st, _, page = ui.get("/standing-rule")
    assert st == 200
    f = ui.form(page, action)
    body = re.search(rf'<form method="post" action="{re.escape(action)}">(.*?)</form>', page,
                     re.S).group(1)
    for k, v in re.findall(r'<input type="checkbox" name="([^"]+)" value="([^"]*)" checked>',
                           body):
        f.setdefault(k, []).append(_unescape(v))
    return {k: v for k, v in f.items() if k not in ("token", "step")}


def test_both_tabs_are_in_the_nav_and_read_only_pages_load(ui):
    for path in ("/standing-rule", "/config"):
        st, _, page = ui.get(path)
        assert st == 200
        assert 'href="/standing-rule"' in page and 'href="/config"' in page


def test_the_standing_rule_tab_shows_what_show_says(ui, ws):
    _with_guide(ws)
    SR.turn_on(ws, who=WHO, environ={}, only=[SR.PLAN, SR.DRAFT])
    st, _, page = ui.get("/standing-rule")
    text = _unescape(page)
    assert "The rule is" in text and WHO in text
    ev = SR.state(ws)["event"]["event_id"]
    assert ev in text
    for step in SR.STEPS:
        assert f"<code>{step}</code>" in text and SR.LIST[step] in text
    assert text.count(">covered<") == 2 and ">not covered<" in text
    for x in SR.STILL_ASKS:
        assert x in text
    assert "1 h / $5" in text and "the defaults" in text


def test_turn_it_on_from_the_page(ui, ws):
    st, h, _ = ui.act("/standing-rule/on", dict(_page_fields(ui, "/standing-rule/on"),
                                                 who=WHO))
    assert st == 303 and h["Location"].startswith("/standing-rule?msg=rule-on")
    [ev] = _events(ws, SR.ON)
    assert ev["source"] == "ui" and ev["who"] == WHO
    assert ev["detail"]["steps"] == list(SR.STEPS)


def test_turn_it_on_for_ticked_steps_only(ui, ws):
    fields = dict(_page_fields(ui, "/standing-rule/on"), who=WHO)
    fields["only"] = [SR.CAPTURE, SR.PLAN]
    st, _, page = ui.post("/standing-rule/on", dict(fields, token=ui.srv.token, step="preview"))
    assert st == 200
    assert "--only plan --only capture" in _unescape(page)  # the same command, in list order
    sent = ui.form(page, "/standing-rule/on")
    assert ui.post("/standing-rule/on", sent)[0] == 303
    assert SR.state(ws)["steps"] == [SR.PLAN, SR.CAPTURE]
    assert _events(ws, SR.ON)[0]["source"] == "ui"


def test_no_ticked_step_is_refused(ui, ws):
    fields = dict(_page_fields(ui, "/standing-rule/on"), who=WHO, token=ui.srv.token,
                  step="preview")
    fields.pop("only")
    st, _, page = ui.post("/standing-rule/on", fields)
    assert st == 400 and "tick at least one" in page
    assert _events(ws) == []


def test_turn_it_off_from_the_page(ui, ws):
    SR.turn_on(ws, who=WHO, environ={})
    st, h, _ = ui.act("/standing-rule/off", dict(_page_fields(ui, "/standing-rule/off"),
                                                  who=WHO))
    assert st == 303 and "rule-off" in h["Location"]
    off = _events(ws, SR.OFF)[-1]
    assert off["source"] == "ui" and SR.state(ws)["on"] is False


def test_an_agent_name_is_refused(ui, ws):
    fields = dict(_page_fields(ui, "/standing-rule/on"), who="ascender",
                  token=ui.srv.token, step="preview")
    assert ui.post("/standing-rule/on", fields)[0] == 400
    assert _events(ws) == []


def test_a_rule_changed_since_the_page_loaded_is_not_acted_on(ui, ws):
    fields = dict(_page_fields(ui, "/standing-rule/on"), who=WHO)
    SR.turn_on(ws, who="Sam", environ={}, only=[SR.PLAN])        # from chat, meanwhile
    st, _, page = ui.post("/standing-rule/on", dict(fields, token=ui.srv.token, step="do"))
    assert st == 409 and "changed" in page
    assert len(_events(ws, SR.ON)) == 1


def test_unattended_refuses_on_off_and_limits(ws):
    r = Running(ws, environ={unattended.ENV: "1"})
    try:
        for path in ("/standing-rule/on", "/standing-rule/off", "/standing-rule/limits"):
            st, _, page = r.post(path, {"token": r.srv.token, "who": WHO, "only": SR.PLAN,
                                        "step": "do", "cost_hours": "1"})
            assert st == 403, (path, page)
    finally:
        r.stop()
    assert _events(ws) == []


def test_new_limits_are_a_draft_and_the_go_on_its_card_applies_them(ui, ws):
    _with_guide(ws)
    before = (ws / "cluster.yaml").read_bytes()
    fields = dict(_page_fields(ui, "/standing-rule/limits"), who=WHO, cost_hours="2",
                  cost_dollars="9", loop_steps="5")
    st, h, _ = ui.act("/standing-rule/limits", fields)
    assert st == 303 and "limits-drafted" in h["Location"]
    assert (ws / "cluster.yaml").read_bytes() == before      # nothing changed yet
    [drafted] = _events(ws, cc.DRAFTED)
    assert drafted["source"] == "ui" and drafted["who"] == WHO
    [item] = [i for i in inbox.items(ws) if i.get("kind") == cc.ITEM_KIND]

    st, _, page = ui.get("/standing-rule")
    assert "Waits on your go" in page and item["item_id"] in page

    # The owner's go, one click on the page then Confirm (the inbox card).
    st, h, page = ui.act(f"/inbox/{item['item_id']}/answer",
                         {"choice": "go", "who": WHO, "back": "inbox",
                          "digest": data.item_digest(ws, item["item_id"])})
    assert st == 303, page
    assert SR.cost_limit(ws)["hours"] == 2.0 and SR.cost_limit(ws)["dollars"] == 9.0
    assert SR.loop_limits(ws)["steps"] == 5
    [changed] = _events(ws, cc.CHANGED)
    assert changed["source"] == "ui" and changed["who"] == WHO
    assert "Waits on your go" not in ui.get("/standing-rule")[2]


def test_clear_the_cost_limit_from_the_page(ui, ws):
    _with_guide(ws)
    fields = dict(_page_fields(ui, "/standing-rule/limits"), who=WHO, clear_cost="1")
    st, _, page = ui.post("/standing-rule/limits", dict(fields, token=ui.srv.token,
                                                         step="preview"))
    assert st == 200 and "--clear-cost-limit" in page
    assert ui.post("/standing-rule/limits", ui.form(page, "/standing-rule/limits"))[0] == 303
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
    fields = dict(_page_fields(ui, "/standing-rule/limits"), who=WHO, token=ui.srv.token,
                  step="preview", **extra)
    st, _, page = ui.post("/standing-rule/limits", fields)
    assert st == 400 and words in _unescape(page)
    assert not (ws / cc.ROOT).exists()


def test_the_same_limits_are_no_change(ui, ws):
    _with_guide(ws)
    fields = dict(_page_fields(ui, "/standing-rule/limits"), who=WHO, cost_hours="1",
                  cost_dollars="5", token=ui.srv.token, step="preview")
    st, _, page = ui.post("/standing-rule/limits", fields)
    assert st == 400 and "no change" in page


def test_limits_refused_when_cluster_yaml_changed_since(ui, ws):
    fields = dict(_page_fields(ui, "/standing-rule/limits"), who=WHO, cost_hours="2")
    _with_guide(ws)
    st, _, page = ui.post("/standing-rule/limits", dict(fields, token=ui.srv.token,
                                                         step="preview"))
    assert st == 409 and "cluster.yaml changed" in page


def test_an_unreadable_events_file_is_named_and_the_rest_shows(ui, ws):
    _with_guide(ws)
    ledger.workspace_events(ws).parent.mkdir(parents=True, exist_ok=True)
    ledger.workspace_events(ws).write_text("{not json\n")
    st, _, page = ui.get("/standing-rule")
    text = _unescape(page)
    assert st == 200 and "events.jsonl" in text and "not known" in text
    assert "1 h / $5" in text and SR.STILL_ASKS[0] in text
    assert 'action="/standing-rule/on"' not in page


def test_an_unreadable_limit_is_named(ui, ws):
    (ws / "cluster.yaml").write_text(CLUSTER + "guide:\n  free_run_limit: {hour: 1}\n")
    text = _unescape(ui.get("/standing-rule")[2])
    assert "The cost limit can't be read" in text and "hour" in text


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


def test_the_config_tab_shows_each_part_and_the_command_that_changes_it(ws, tmp_path):
    _with_guide(ws)
    _fitted(ws)
    _baselines(ws)
    (ws / "rules" / "approved").mkdir()
    (ws / "rules" / "approved" / "mine.yaml").write_text("id: CL-1\n")
    token = tmp_path / "token"
    token.write_text("made-up-secret-value")
    r = Running(ws, environ={"PROM_TOKEN_FILE": str(token), "KUBECONFIG": "/made/up/kube"})
    try:
        st, _, page = r.get("/config")
    finally:
        r.stop()
    text = _unescape(page)
    assert st == 200
    for words in ("https://prom.example", "main-serving", "llm_d_ai_guide=main-prod",
                  "some/model", "main-prod", "main-epp", "1 h / $5", "echo, hi",
                  "1 on, 1 off, 1 blind", "CL-1", "mine.yaml",
                  "1 learned by Ascender, 1 set by a person", "1 of 2 early",
                  "ascender cluster change", "ascender rules change",
                  "ascender rules propose", "ascender rules baselines-adopt"):
        assert words in text, words
    assert 'href="/rules?pool=main"' in page
    assert str(token) in text and "made-up-secret-value" not in text
    assert "/made/up/kube" in text
    # A pool with no fitting and no baselines is named, and the rest still shows.
    assert "other" in text and "baselines file" in text


def test_the_config_tab_names_an_unreadable_cluster_yaml_and_shows_the_rest(ws):
    r = Running(ws)
    try:
        (ws / "cluster.yaml").write_text("pools: [\n")
        st, _, page = r.get("/config")
    finally:
        r.stop()
    text = _unescape(page)
    assert st == 200 and "cluster.yaml can't be read" in text and "Environment" in text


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


def test_the_tab_draws_a_rule_the_agent_turned_on(ui, ws):
    """The agent's route (`standing-rule set`): the tab still draws, and says
    who turned it on and through which agent."""
    plan = SR.plan_set(ws, "on", only=[SR.PLAN], environ={})
    res = SR.set_with_yes(ws, "on", only=[SR.PLAN], digest=plan["code"], who=WHO,
                          by="Helper Agent", quote=f"yes {plan['code']}", environ={})
    st, _, page = ui.get("/standing-rule")
    text = _unescape(page)
    assert st == 200 and res["event"]["event_id"] in text and WHO in text
    assert "through the agent (Helper Agent), on your yes with its short code" in text
    assert text.count(">covered<") == 1

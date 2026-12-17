"""Issue #34: change cluster.yaml, a rule's fit and a pool's baselines from
the Config tab of `ascender ui`, through the commands that exist today
(`ascender cluster change draft`, `ascender rules change draft`, `ascender
rules baselines-adopt`), and the new cluster change edits for what Ascender
reads from and the notify command (--set-prometheus-url, --set-kube-context,
--set-kube-server, --set-notify-command, --clear-notify-command).

Made-up workspaces in temp folders only. Each page test starts its own
server on a free port, in a thread, and stops only that server."""
from __future__ import annotations

import html
import http.client
import json
import re
import threading
from pathlib import Path
from urllib.parse import unquote, urlencode, urlsplit

import pytest
import yaml

import phase8_fakes as p8
from ascender import cli, cluster_change as cc, inbox, ledger, notify, standing_rule as SR
from ascender import unattended
from ascender.rules import baselines_update as bu, change
from ascender.ui import actions, data, server
from detectors.core import facts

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

epps:
  - {name: main-epp, pool: main, role: active, since: null}
"""

KUBE = """
kubernetes:
  context: made-up-ctx
  server: https://api.made-up.example:6443
"""

GUIDE = """
guide:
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


def _events(ws, kind=None):
    return [e for e in ledger.read(ledger.workspace_events(ws))
            if kind is None or e["kind"] == kind]


def _draft(ws, **kw):
    return cc.draft(ws, why="a made-up reason", by=WHO, ops=cc.parse_ops(**kw))


def _approve(ws, res):
    return cc.decide(ws, res["name"], "approve", digest=res["sha256"], who=WHO, source="chat",
                     quote=f"go {res['code']}")


# --------------------------------------------------------------------------- #
# cluster_change: the new edits
# --------------------------------------------------------------------------- #


def test_a_new_prometheus_url_is_drafted_and_widens(ws):
    res = _draft(ws, set_prometheus_url="https://prom2.example:9091")
    assert any("Prometheus URL: https://prom.example -> https://prom2.example:9091" in x
               for x in res["explain"]["lines"])
    assert any("another Prometheus server" in x for x in res["explain"]["widens"])
    _approve(ws, res)
    text = (ws / "cluster.yaml").read_text()
    assert "url: https://prom2.example:9091" in text
    assert "# Made-up cluster facts. The owner's comments stay." in text   # comments stay
    assert yaml.safe_load(text)["prometheus"]["token_file"] == "/made/up/token"


def test_the_kubernetes_block_is_made_with_both_parts(ws):
    res = _draft(ws, set_kube_context="made-up-ctx",
                 set_kube_server="https://api.made-up.example:6443/")
    assert any("kubectl settings" in x for x in res["explain"]["widens"])
    _approve(ws, res)
    k = yaml.safe_load((ws / "cluster.yaml").read_text())["kubernetes"]
    assert k == {"context": "made-up-ctx", "server": "https://api.made-up.example:6443"}


def test_one_kubernetes_part_alone_is_refused_when_the_other_is_missing(ws):
    with pytest.raises(cc.ClusterChangeError, match="both its context and its server"):
        _draft(ws, set_kube_context="made-up-ctx")
    assert not (ws / cc.ROOT).exists()


def test_one_kubernetes_part_changes_when_the_other_is_there(ws):
    (ws / "cluster.yaml").write_text(CLUSTER + KUBE)
    _approve(ws, _draft(ws, set_kube_context="other-ctx"))
    k = yaml.safe_load((ws / "cluster.yaml").read_text())["kubernetes"]
    assert k["context"] == "other-ctx" and k["server"] == "https://api.made-up.example:6443"


@pytest.mark.parametrize("kw,words", [
    ({"set_prometheus_url": "prom.example"}, "give a URL"),
    ({"set_kube_server": "ftp://x"}, "give a URL"),
    ({"set_kube_context": "bad name"}, "plain context name"),
    ({"set_notify_command": '["bash", "-c", "x"]'}, "starts a shell"),
    ({"set_notify_command": '["env", "x"]'}, "runs another program"),
    ({"set_notify_command": '["notify-send", "kubectl"]'}, "may not start"),
    ({"set_notify_command": "notify-send hi"}, "JSON list"),
    ({"set_notify_command": "[]"}, "must be a list"),
    ({"set_notify_command": '["a"]', "clear_notify_command": True}, "one of the two"),
])
def test_bad_values_are_refused_before_anything_is_drafted(ws, kw, words):
    with pytest.raises(cc.ClusterChangeError, match=words):
        cc.parse_ops(**kw)


def test_set_and_clear_the_notify_command(ws):
    res = _draft(ws, set_notify_command='["notify-send", "Ascender"]')
    assert any("the notify command: Ascender runs [notify-send, Ascender]" in x
               for x in res["explain"]["widens"])
    _approve(ws, res)
    assert notify.command(ws) == {"set": True, "argv": ["notify-send", "Ascender"],
                                  "problem": None}
    res = _draft(ws, clear_notify_command=True)
    assert any("Takes the notify command out" in x for x in res["explain"]["lines"])
    _approve(ws, res)
    assert notify.command(ws)["set"] is False
    with pytest.raises(cc.ClusterChangeError, match="no notify command to clear"):
        cc.parse_ops(clear_notify_command=True) and _draft(ws, clear_notify_command=True)


def test_notify_check_argv_says_what_command_says():
    assert notify.check_argv(["notify-send", "x"]) is None
    assert "starts a shell" in notify.check_argv(["/bin/sh", "-c", "x"])


def test_the_standing_rule_never_applies_an_owner_only_edit(ws):
    for kw in ({"set_prometheus_url": "https://prom2.example"},
               {"set_notify_command": '["notify-send", "x"]'}):
        res = cc.draft(ws, why="w", by=WHO, ops=cc.parse_ops(**kw), ask=False,
                       name=f"rule-{len(_events(ws))}")
        grant = type("G", (), {"ok": True, "record": lambda self: {"who": "ascender",
                                                                    "source": "standing-rule"}})()
        with pytest.raises(cc.ClusterChangeError, match="only the owner's go"):
            cc.apply_under_rule(ws, res["name"], grant=grant)
    assert (ws / "cluster.yaml").read_text() == CLUSTER


def test_the_standing_rule_reads_a_whole_file_draft_for_owner_only_edits(ws, tmp_path):
    """A `--file` draft carries no ops, so the rule also compares what the
    files say on the owner-only settings."""
    grant = type("G", (), {"ok": True, "record": lambda self: {"who": "ascender",
                                                                "source": "standing-rule"}})()
    for i, (text, what) in enumerate((
            (CLUSTER.replace("https://prom.example", "https://prom2.example"), "prometheus.url"),
            (CLUSTER + KUBE, "kubernetes"),
            (CLUSTER + GUIDE, "guide.notify_command"))):
        f = tmp_path / f"p{i}.yaml"
        f.write_text(text)
        res = cc.draft(ws, why="w", by=WHO, file=f, ask=False, name=f"file-{i}")
        assert cc.load(ws, res["name"])["ops"] == []
        with pytest.raises(cc.ClusterChangeError, match=f"changes {what}: only the owner's go"):
            cc.apply_under_rule(ws, res["name"], grant=grant)
    assert (ws / "cluster.yaml").read_text() == CLUSTER
    f = tmp_path / "pool.yaml"                       # nothing owner-only: the rule may
    f.write_text(CLUSTER.replace("expected_servers: 4", "expected_servers: 5"))
    res = cc.draft(ws, why="w", by=WHO, file=f, ask=False, name="file-pool")
    assert cc.owner_only_changes(ws, cc.load(ws, res["name"])) == []
    assert cc.apply_under_rule(ws, res["name"], grant=grant)["state"] == "approved"
    assert "expected_servers: 5" in (ws / "cluster.yaml").read_text()


def test_the_new_flags_from_the_command_line(ws, capsys):
    rc = cli.main(["cluster", "change", "draft", "--why", "w", "--by", WHO, "--workspace",
                   str(ws), "--set-prometheus-url", "https://prom2.example",
                   "--set-notify-command", '["notify-send", "Ascender"]'])
    assert rc == 0
    [d] = cc.status(ws)
    assert [o["op"] for o in cc.load(ws, d["name"])["ops"]] == ["set_prometheus_url",
                                                                 "set_notify_command"]
    with pytest.raises(SystemExit):                   # one of the two, never both
        cli.main(["cluster", "change", "draft", "--why", "w", "--by", WHO, "--workspace",
                  str(ws), "--set-notify-command", '["a"]', "--clear-notify-command"])


def test_cluster_change_preview_writes_nothing_and_refuses_no_change(ws):
    before = sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*"))
    pv = cc.preview(ws, cc.parse_ops(set_epp_mode=["main=failover"]))
    assert any("epp_mode" in x for x in pv["words"])
    assert sorted(p.relative_to(ws).as_posix() for p in ws.rglob("*")) == before
    with pytest.raises(cc.ClusterChangeError, match="no change"):
        cc.preview(ws, cc.parse_ops(set_prometheus_url="https://prom.example"))


# --------------------------------------------------------------------------- #
# rules change: the source, and a preview that writes nothing
# --------------------------------------------------------------------------- #

POOL, RULE = "maple", "made-up-kv-balance"
FITTED = {"schema": "fitted/1", "pools": {POOL: {"fitted_by": "test", "rules": {
    RULE: {"state": "on", "why": "Fitted at onboarding.", "threshold_source": "typical",
           "levels": {"warn_above": 0.3, "crit_above": 0.6}}}}}}


@pytest.fixture
def rws(tmp_path, monkeypatch):
    """A made-up workspace with a fitted rule, three stored days and a
    pool's baselines with a draft that waits."""
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    w = tmp_path / "rws"
    p8.write_workspace(w, fitted=FITTED)
    d1, d2, d3 = p8.days(3)
    for d in (d1, d2, d3):
        p8.write_day(w, d, {"vllm:num_preemptions_total": {POOL: "live"}})
    p8.write_verdicts(w, d1, POOL, [p8.verdict(RULE, "warn", 0.4),
                                    p8.verdict("kv-utilization-cv", "ok", 0.6)])
    p8.write_verdicts(w, d2, POOL, [p8.verdict(RULE, "ok", 0.1)])
    p8.write_verdicts(w, d3, POOL, [p8.verdict(RULE, "crit", 0.7)])
    for pool in ("maple", "oak", "elm"):
        p = facts.baselines_path(w, pool)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(f"# none yet\nschema: baselines/1\npool: {pool}\nrules: {{}}\n")
    return w


def test_rule_change_preview_writes_nothing(rws):
    before = sorted(p.relative_to(rws).as_posix() for p in rws.rglob("*"))
    pv = change.preview(rws, pool=POOL, rule=RULE, why="w", by=WHO, turn="off")
    assert pv["from_words"].startswith("on:") and pv["to_words"].startswith("off")
    assert sorted(p.relative_to(rws).as_posix() for p in rws.rglob("*")) == before
    with pytest.raises(change.ChangeError, match="no change"):
        change.preview(rws, pool=POOL, rule=RULE, why="w", by=WHO, turn="on")


def test_rule_change_draft_records_its_source(rws):
    change.draft(rws, pool=POOL, rule=RULE, why="w", by=WHO, turn="off", source="ui")
    assert _events(rws, change.DRAFTED)[0]["source"] == "ui"
    with pytest.raises(change.ChangeError):
        change.draft(rws, pool=POOL, rule=RULE, why="w", by=WHO, turn="off",
                     source="standing-rule", name="other")


def test_rule_change_draft_from_chat_still_says_agent(rws):
    change.draft(rws, pool=POOL, rule=RULE, why="w", by=WHO, turn="off")
    assert _events(rws, change.DRAFTED)[0]["source"] == "agent"


# --------------------------------------------------------------------------- #
# The pages
# --------------------------------------------------------------------------- #


def _unescape(v: str) -> str:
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
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=30)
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

    def form(self, page: str, action: str, nth: int = 0) -> dict[str, list[str]]:
        """The hidden fields of the page's `nth` form that posts to `action`."""
        forms = re.findall(rf'<form method="post" action="{re.escape(action)}">(.*?)</form>',
                           page, re.S)
        assert len(forms) > nth, f"no form {nth} for {action}"
        out: dict[str, list[str]] = {}
        for k, v in re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)">',
                               forms[nth]):
            out.setdefault(k, []).append(_unescape(v))
        return out

    def preview(self, path, fields):
        return self.post(path, dict(fields, token=self.srv.token, step="preview"))

    def act(self, path, fields):
        """Preview, then Confirm with the confirm page's own fields."""
        st, _, page = self.preview(path, fields)
        assert st == 200, page
        sent = self.form(page, path)
        assert sent["step"] == ["do"]
        return self.post(path, sent)


@pytest.fixture
def ui(ws):
    r = Running(ws)
    yield r
    r.stop()


@pytest.fixture
def rui(rws):
    r = Running(rws)
    yield r
    r.stop()


def _fields(ui, action, nth=0):
    st, _, page = ui.get("/config")
    assert st == 200
    return {k: v for k, v in ui.form(page, action, nth).items() if k not in ("token", "step")}


def _item_of(location: str) -> str:
    """The item a Done link opens: its own page, /item/<id> (issue #148)."""
    path = urlsplit(location).path
    assert path.startswith("/item/"), location
    return unquote(path[len("/item/"):])


def test_the_config_tab_has_a_form_for_each_part(ui, ws):
    (ws / "cluster.yaml").write_text(CLUSTER + GUIDE)
    st, _, page = ui.get("/config")
    assert st == 200
    assert page.count('action="/config/cluster"') == 5
    for name in ("server_label", "epp_mode", "inference_pools", "retire", "new_pool_id",
                 "epp_name", "prometheus_url", "ca_bundle", "kube_context", "kube_server",
                 "notify_command", "clear_notify"):
        assert f'name="{name}"' in page, name
    assert "never a plain save" in page


def test_a_pool_change_is_a_draft_and_the_go_on_its_card_applies_it(ui, ws):
    before = (ws / "cluster.yaml").read_bytes()
    fields = dict(_fields(ui, "/config/cluster", 0), who=WHO, pool="main",
                  server_label="llm_d_ai_guide=main-next", epp_mode="failover")
    st, _, page = ui.preview("/config/cluster", fields)
    text = _unescape(page)
    assert st == 200
    assert "What changes:" in text and "llm_d_ai_guide=main-next" in text
    assert "--set-server-label main=llm_d_ai_guide=main-next" in text
    assert "--set-epp-mode main=failover" in text
    st, h, _ = ui.post("/config/cluster", ui.form(page, "/config/cluster"))
    assert st == 303 and "msg=config-drafted" in h["Location"]
    assert (ws / "cluster.yaml").read_bytes() == before        # nothing changed yet
    [drafted] = _events(ws, cc.DRAFTED)
    assert drafted["source"] == "ui" and drafted["who"] == WHO
    iid = _item_of(h["Location"])
    assert inbox.status(ws, {"item_id": iid}) == "open"

    st, _, page = ui.get("/config")
    assert "Waits on your go" in page and iid in page

    st, h, page = ui.act(f"/inbox/{iid}/answer",
                         {"choice": "go", "who": WHO, "back": "inbox",
                          "digest": data.item_digest(ws, iid)})
    assert st == 303, page
    pool = yaml.safe_load((ws / "cluster.yaml").read_text())["pools"][0]
    assert pool["server_label"] == {"name": "llm_d_ai_guide", "value": "main-next"}
    assert pool["epp_mode"] == "failover"
    [changed] = _events(ws, cc.CHANGED)
    assert changed["source"] == "ui" and changed["who"] == WHO
    assert "Waits on your go" not in ui.get("/config")[2]


def test_a_new_namespace_says_it_widens_what_ascender_reads(ui, ws):
    fields = dict(_fields(ui, "/config/cluster", 1), who=WHO, new_pool_id="extra",
                  new_pool_namespace="extra-serving", new_pool_ip="extra-ip")
    st, _, page = ui.preview("/config/cluster", fields)
    text = _unescape(page)
    assert st == 200 and "a new namespace, extra-serving" in text
    assert "--add-pool extra=extra-serving:extra-ip" in text
    st, h, _ = ui.post("/config/cluster", ui.form(page, "/config/cluster"))
    assert st == 303
    st, _, card = ui.get(h["Location"])                     # the go card says it too
    assert st == 200 and "a new namespace, extra-serving" in _unescape(card)


def test_an_epp_from_the_page(ui, ws):
    fields = dict(_fields(ui, "/config/cluster", 2), who=WHO, epp_name="main-epp-2",
                  epp_pool="main", epp_role="spare", epp_since="2026-12-01")
    st, h, _ = ui.act("/config/cluster", fields)
    assert st == 303
    [d] = cc.status(ws)
    assert cc.load(ws, d["name"])["ops"] == [{"op": "set_epp", "name": "main-epp-2",
                                              "pool": "main", "role": "spare",
                                              "since": "2026-12-01"}]


def test_another_server_from_the_page_says_it_widens(ui, ws):
    fields = dict(_fields(ui, "/config/cluster", 3), who=WHO,
                  prometheus_url="https://prom2.example", kube_context="made-up-ctx",
                  kube_server="https://api.made-up.example:6443")
    st, _, page = ui.preview("/config/cluster", fields)
    text = _unescape(page)
    assert st == 200
    assert "another Prometheus server: https://prom2.example" in text
    assert "the kubectl settings (kubernetes:) change" in text
    assert ui.post("/config/cluster", ui.form(page, "/config/cluster"))[0] == 303


def test_the_notify_command_needs_the_go_card(ui, ws):
    fields = dict(_fields(ui, "/config/cluster", 4), who=WHO,
                  notify_command="notify-send\nAscender says")
    st, _, page = ui.preview("/config/cluster", fields)
    text = _unescape(page)
    assert st == 200 and "the notify command: Ascender runs" in text
    assert json.dumps(["notify-send", "Ascender says"]) in text      # the CLI's JSON list
    st, h, _ = ui.post("/config/cluster", ui.form(page, "/config/cluster"))
    assert st == 303
    assert notify.command(ws)["set"] is False                      # not saved: a card waits
    iid = _item_of(h["Location"])
    assert inbox.status(ws, {"item_id": iid}) == "open"
    st, _, page = ui.act(f"/inbox/{iid}/answer",
                         {"choice": "go", "who": WHO, "back": "inbox",
                          "digest": data.item_digest(ws, iid)})
    assert st == 303, page
    assert notify.command(ws)["argv"] == ["notify-send", "Ascender says"]


def test_a_shell_notify_command_is_refused(ui, ws):
    fields = dict(_fields(ui, "/config/cluster", 4), who=WHO, notify_command="bash\n-c\nx")
    st, _, page = ui.preview("/config/cluster", fields)
    assert st == 400 and "starts a shell" in _unescape(page)
    assert not (ws / cc.ROOT).exists()


@pytest.mark.parametrize("extra,words", [
    ({}, "fill in at least one box"),
    ({"pool": "main", "retire": "1", "epp_mode": "one"}, "change of its own"),
    ({"new_pool_id": "x"}, "ID and its namespace"),
    ({"epp_name": "x"}, "name, its pool and its role"),
    ({"notify_command": "notify-send", "clear_notify": "1"}, "not both"),
    ({"pool": "main", "epp_mode": "sideways"}, "epp_mode"),
])
def test_bad_cluster_forms_are_refused(ui, ws, extra, words):
    fields = dict(_fields(ui, "/config/cluster", 0), who=WHO)
    fields.pop("pool", None)
    st, _, page = ui.preview("/config/cluster", dict(fields, **extra))
    assert st == 400 and words in _unescape(page)
    assert not (ws / cc.ROOT).exists()


def test_cluster_form_refused_when_cluster_yaml_changed_since(ui, ws):
    fields = dict(_fields(ui, "/config/cluster", 0), who=WHO, pool="main", epp_mode="one")
    (ws / "cluster.yaml").write_text(CLUSTER + GUIDE)
    st, _, page = ui.preview("/config/cluster", fields)
    assert st == 409 and "cluster.yaml changed" in page
    assert not (ws / cc.ROOT).exists()


def test_an_agent_name_is_refused(ui, ws):
    fields = dict(_fields(ui, "/config/cluster", 0), who="ascender", pool="main",
                  epp_mode="one")
    assert ui.preview("/config/cluster", fields)[0] == 400
    assert _events(ws) == []


def test_a_get_is_not_an_action(ui):
    for path in ("/config/cluster", "/config/rule", "/config/baselines"):
        assert ui.get(path)[0] == 405


def test_unattended_refuses_every_config_form(ws):
    r = Running(ws, environ={unattended.ENV: "1"})
    try:
        for path in ("/config/cluster", "/config/rule", "/config/baselines"):
            st, _, page = r.post(path, {"token": r.srv.token, "who": WHO, "step": "do",
                                        "pool": "main", "epp_mode": "one",
                                        "base": data.cluster_sha(ws)})
            assert st == 403, (path, page)
    finally:
        r.stop()
    assert _events(ws) == [] and not (ws / cc.ROOT).exists()


def test_a_rule_change_from_the_page_ends_on_its_card_with_the_replay(rui, rws):
    before = facts.fitted_path(rws).read_bytes()
    fields = dict(_fields(rui, "/config/rule"), who=WHO, rule=RULE, how="off",
                  why="KV use does not track the work here")
    assert fields["pool"] == [POOL]
    st, _, page = rui.preview("/config/rule", fields)
    text = _unescape(page)
    assert st == 200 and "Now: on:" in text and "After: off" in text
    assert f"--pool {POOL} --rule {RULE} --off" in text
    st, h, _ = rui.post("/config/rule", rui.form(page, "/config/rule"))
    assert st == 303 and "msg=rule-drafted" in h["Location"]
    assert facts.fitted_path(rws).read_bytes() == before       # nothing changed yet
    [drafted] = _events(rws, change.DRAFTED)
    assert drafted["source"] == "ui" and drafted["who"] == WHO
    iid = _item_of(h["Location"])
    st, _, page = rui.get(h["Location"])
    assert st == 200 and "On the stored days" in _unescape(page)
    assert "It fired on 2 of 3 stored day(s)" in _unescape(page)

    st, h, page = rui.act(f"/inbox/{iid}/answer",
                          {"choice": "approve", "who": WHO, "back": "inbox",
                           "digest": data.item_digest(rws, iid)})
    assert st == 303, page
    got = yaml.safe_load(facts.fitted_path(rws).read_text())["pools"][POOL]["rules"][RULE]
    assert got["state"] == "off"
    [ev] = _events(rws, change.CHANGED)
    assert ev["source"] == "ui" and ev["who"] == WHO


def test_new_levels_from_the_page(rui, rws):
    fields = dict(_fields(rui, "/config/rule"), who=WHO, rule=RULE, how="levels",
                  levels="warn_above=0.35, crit_above=0.65", why="made-up levels")
    st, _, page = rui.preview("/config/rule", fields)
    text = _unescape(page)
    assert st == 200 and "--level warn_above=0.35 crit_above=0.65" in text
    assert "warns above 0.35" in text


@pytest.mark.parametrize("extra,code,words", [
    ({"how": "levels"}, 400, "give the new levels"),
    ({"how": "off", "levels": "warn_above=1"}, 400, "takes no levels"),
    ({"how": "on"}, 400, "no change"),
    ({"how": "levels", "levels": "nope=1"}, 400, "not an alert level"),
    ({"how": "off", "why": ""}, 400, "why"),
    ({"how": "off", "rule": "no-such-rule"}, 400, "no fit"),
])
def test_bad_rule_forms_are_refused(rui, rws, extra, code, words):
    fields = dict(_fields(rui, "/config/rule"), who=WHO, rule=RULE, why="w")
    st, _, page = rui.preview("/config/rule", dict(fields, **extra))
    assert st == code and words in _unescape(page)
    assert _events(rws, change.DRAFTED) == []


def test_rule_form_refused_when_fitted_yaml_changed_since(rui, rws):
    fields = dict(_fields(rui, "/config/rule"), who=WHO, rule=RULE, how="off", why="w")
    facts.fitted_path(rws).write_text(facts.fitted_path(rws).read_text() + "# edited\n")
    st, _, page = rui.preview("/config/rule", fields)
    assert st == 409 and "rules/fitted.yaml changed" in page


def test_adopt_a_drafted_baseline_from_the_page(rui, rws):
    assert 'action="/config/baselines"' not in rui.get("/config")[2]   # no draft yet
    bu.bl.learn(rws, POOL)
    fields = dict(_fields(rui, "/config/baselines"), who=WHO)
    assert fields["pool"] == [POOL]
    code = bu.preview(rws, pool=POOL)["code"]
    st, _, page = rui.preview("/config/baselines", fields)
    text = _unescape(page)
    assert st == 200 and code in text and "kv-utilization-cv" in text
    assert f"--digest {code}" in text
    st, h, _ = rui.post("/config/baselines", rui.form(page, "/config/baselines"))
    assert st == 303 and h["Location"] == "/config?msg=baselines-adopted"
    [ev] = [e for e in _events(rws, bu.ADOPTED)]
    assert ev["source"] == "ui" and ev["who"] == WHO
    assert ev["detail"]["short_code"] == code and code in ev["detail"]["quote"]
    assert facts.load_baselines(rws, POOL).rule("kv-utilization-cv") is not None
    st, _, page = rui.preview("/config/baselines", fields)         # twice: nothing new
    assert st == 400 and "nothing to change" in page


def test_a_baseline_draft_changed_since_the_check_is_not_adopted(rui, rws):
    bu.bl.learn(rws, POOL)
    fields = dict(_fields(rui, "/config/baselines"), who=WHO)
    st, _, page = rui.preview("/config/baselines", fields)
    sent = rui.form(page, "/config/baselines")
    p = facts.baselines_path(rws, POOL)
    p.write_text(p.read_text() + "# edited by hand\n")
    st, _, page = rui.post("/config/baselines", sent)
    assert st == 409
    assert _events(rws, bu.ADOPTED) == []


def test_every_config_action_has_its_words():
    assert set(actions.CONFIG_ACTIONS) == {"config-cluster", "config-rule", "config-baselines"}
    for k in ("config-drafted", "rule-drafted", "baselines-adopted"):
        assert k in actions.DONE
    assert set(cc.OWNER_ONLY_OPS) <= set(cc.OPS)
    assert cc.NOTIFY_KEY == notify.KEY and cc.GUIDE == notify.SECTION
    assert SR.LIMIT_SECTION == cc.GUIDE


def test_a_second_cluster_change_the_same_day_gets_the_next_name(ws):
    r1 = _draft(ws, set_epp_mode=["main=failover"])
    _approve(ws, r1)
    r2 = _draft(ws, set_epp_mode=["main=one"])
    assert r2["name"] == r1["name"] + "-2"
    assert _draft(ws, set_epp_mode=["main=one"])["name"] == r2["name"]     # open: in place


def test_a_second_rule_change_the_same_day_gets_the_next_name(rws):
    r1 = change.draft(rws, pool=POOL, rule=RULE, why="w", by=WHO, turn="off")
    change.decide(rws, r1["name"], "approve", digest=r1["sha256"], who=WHO, source="chat")
    r2 = change.draft(rws, pool=POOL, rule=RULE, why="back on", by=WHO, turn="on",
                      levels=["warn_above=0.3"])
    assert r2["name"] == r1["name"] + "-2"

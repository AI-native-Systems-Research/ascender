"""The new page's JSON API and server (ascender/ui/api.py, server.py).

Each test starts its own server on a free port, in a thread, and stops only
that server, through the handle it kept (shutdown, server_close, join);
never anything by name. Every workspace is made up, under tmp_path.
"""
from __future__ import annotations

import http.client
import json
import socket
import threading
from pathlib import Path

import pytest

import guide_fakes as gf
import ui_fakes
from ascender import inbox, ledger, unattended
from ascender.cases import store
from ascender.ui import actions, api, data, links, server
from test_findings_handoffs import made

WHO = "Avery"
DAY = gf.DAY


@pytest.fixture(autouse=True)
def _attended(monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)


class App(ui_fakes.Running):
    """One server, in a thread, stopped by its own handle."""

    def both(self, name, cid, fields):
        """The two steps: preview, then Confirm with the fields it gave."""
        path = f"/api/action/{name}" + (f"/{cid}" if cid else "")
        st, res = self.post(path, dict(fields, step="preview"))
        assert st == 200, res
        c = res["confirm"]
        to = c["action"]
        path = f"/api/action/{to['name']}" + (f"/{to['id']}" if to["id"] else "")
        return self.post(path, c["fields"])


@pytest.fixture
def app_of():
    started: list[App] = []

    def start(ws, **kw):
        a = App(ws, **kw)
        started.append(a)
        return a
    yield start
    for a in started:
        a.stop()


@pytest.fixture
def gws(tmp_path):
    w = gf.Workspace(tmp_path / "ws")
    w.tick(DAY)
    w.case("oak-1", title="Made-up errors on oak")
    w.case("oak-2", pool="elm")
    return w


def _cards(view):
    return [c for g in view["groups"] for c in g["cards"]]


# --------------------------------------------------------------------------- #
# Views
# --------------------------------------------------------------------------- #


def test_needs_you_has_a_card_per_open_item_with_its_kind(gws):
    q = gws.item("blind-spot", case_id="oak-1")
    g = gws.go_item("launch-approval", case_id="oak-1")
    s = gws.item("setup", pool="_cluster")
    v = api.inbox_view(gws.root, "needs")
    by = {c["id"]: c for c in _cards(v)}
    assert by[q]["kind"] == "question" and by[q]["kind_words"] == "Question"
    assert by[g]["kind"] == "go" and by[g]["need"] == "go"
    assert by[s]["kind"] == "setup" and by[s]["case_id"] is None
    assert by[q]["title"].startswith("Made-up errors on oak") and by[q]["pool"] == "oak"
    assert by[q]["short_id"] is None or by[q]["short_id"].startswith("F-")
    assert by[q]["age"] == 0 or isinstance(by[q]["age"], int)
    counts = {f["key"]: f["count"] for f in v["folders"]}
    assert counts["needs"] == 3 and [f["key"] for f in v["folders"]] == list(api.FOLDERS)
    # The groups are To do's lists, without the hand-offs (their own folder).
    assert "handoffs" not in [x["key"] for x in v["groups"]]


def test_the_search_and_the_pool_filter_narrow_the_cards(gws):
    gws.item("blind-spot", case_id="oak-1")
    gws.item("blind-spot", case_id="oak-2", pool="elm")
    assert {c["pool"] for c in _cards(api.inbox_view(gws.root, "needs", pool="elm"))} == {"elm"}
    # The pool filter's choices are the pool IDs, as the filter takes them
    # (not the pools' records, which showed as "[object Object]").
    ids = [p["id"] for p in data.cluster_info(gws.root)["pools"]]
    assert ids and api.inbox_view(gws.root, "needs")["pools"] == ids


def test_the_pool_filter_picks_out_what_is_about_the_whole_cluster(gws):
    # The page names ledger.CLUSTER "Whole cluster" and offers it in the
    # pool filter: it picks only the cards about no one pool.
    gws.item("blind-spot", case_id="oak-1")
    gws.item("blind-spot", pool=ledger.CLUSTER)
    got = _cards(api.inbox_view(gws.root, "needs", pool=ledger.CLUSTER))
    assert got and {c["pool"] for c in got} == {ledger.CLUSTER}
    assert ledger.CLUSTER not in api.inbox_view(gws.root, "needs")["pools"]
    assert len(_cards(api.inbox_view(gws.root, "needs", q="errors oak"))) == 1
    assert _cards(api.inbox_view(gws.root, "needs", q="no such words")) == []


def test_the_folders_hold_progress_done_and_all(gws):
    gws.item("blind-spot", case_id="oak-1")
    gws.case("oak-3", status="closed", closed=gf.closed("nothing-to-do", "2026-11-26T08:00:00Z"))
    ws = gws.root
    prog = {c["id"] for c in _cards(api.inbox_view(ws, "progress"))}
    done = _cards(api.inbox_view(ws, "done"))
    every = {c["id"] for c in _cards(api.inbox_view(ws, "all"))}
    assert "oak-2" in prog and "oak-1" not in prog
    assert [c["id"] for c in done if c["type"] == "finding"] == ["oak-3"]
    assert done[0]["kind"] == "done"
    assert {"oak-1", "oak-2", "oak-3"} <= every


def test_pinned_cards_come_first_on_the_first_page(gws, monkeypatch):
    for i in range(3):
        gws.item("blind-spot", case_id="oak-1", key=["k", i])
    monkeypatch.setattr(api, "PAGE_SIZE", 2)
    last = _cards(api.inbox_view(gws.root, "needs", page=2))[-1]
    key = f"{last['type']}:{last['id']}"
    v = api.inbox_view(gws.root, "needs", pinned=[key, "item:no-such-card"])
    first = v["groups"][0]
    assert first["key"] == "pinned" and [c["id"] for c in first["cards"]] == [last["id"]]
    assert first["cards"][0]["pinned"] is True and first["cards"][0]["group"] == last["list"]
    # Once only, and the count and the pages do not change.
    assert [c["id"] for c in _cards(v)].count(last["id"]) == 1
    assert v["total"] == 3 and v["pages"] == 2
    # A pin does not bring a card past the filters.
    assert not api.inbox_view(gws.root, "needs", q="no such words",
                              pinned=[key])["groups"][0]["cards"]


def test_a_page_of_cards_and_a_bad_folder(gws, monkeypatch):
    for i in range(3):
        gws.item("blind-spot", case_id="oak-1", key=["k", i])
    monkeypatch.setattr(api, "PAGE_SIZE", 2)
    one, two = api.inbox_view(gws.root, "needs"), api.inbox_view(gws.root, "needs", page=2)
    assert (one["pages"], len(_cards(one)), len(_cards(two)), one["total"]) == (2, 2, 1, 3)
    with pytest.raises(api.BadRequest):
        api.inbox_view(gws.root, "snoozed")


def test_a_finding_for_the_reading_pane(gws):
    go = gws.go_item("launch-approval", case_id="oak-1")
    v = api.finding_view(gws.root, "oak-1")
    assert v["case_id"] == "oak-1" and v["digest"] == data.case_digest(gws.root, "oak-1")
    assert v["title"].startswith("Made-up errors on oak")
    assert go in v["items"] and v["items"][go]["digest"]
    assert [b["do"] for b in v["finding"]["buttons"]][0] == "go"
    json.dumps(v, default=str)


def test_an_item_for_the_reading_pane(gws):
    iid = gws.item("setup", pool="_cluster", title="Fix the made-up token")
    v = api.item_view(gws.root, iid)
    assert v["item"]["item_id"] == iid and v["finding"] is None
    assert v["item"]["digest"] == data.item_digest(gws.root, iid)


def test_receipts_and_the_checklist_name_the_findings_own_files(gws):
    cid = "oak-1"
    d = store.case_dir(gws.root, cid)
    (d / "study").mkdir()
    (d / "study" / "answer.json").write_text("{}")
    gws.update(cid, studies=[{"slug": "s1", "path": f"cases/{cid}/study"}])
    gws.notes(cid, "In short: made up.\n")
    v = api.finding_view(gws.root, cid)
    paths = [r["path"] for r in v["receipts"]]
    assert "study/answer.json" in paths
    assert all(not p.startswith("/") and ".." not in p for p in paths)
    assert v["checklist"] == []


def test_a_file_opens_only_inside_the_findings_folder(gws):
    (store.case_dir(gws.root, "oak-1") / "x.txt").write_text("made up")
    assert api.file_view(gws.root, "oak-1", "x.txt")["text"] == "made up"
    for bad in ("../oak-2/case.json", "/etc/hosts", ""):
        with pytest.raises(data.NotFound):
            api.file_view(gws.root, "oak-1", bad)


def test_a_markdown_file_comes_laid_out_and_escaped_with_its_raw_text(gws):
    d = store.case_dir(gws.root, "oak-1")
    (d / "plan.md").write_text("# The plan\n\n<script>x</script> **now**\n")
    (d / "x.txt").write_text("# not markdown\n")
    v = api.file_view(gws.root, "oak-1", "plan.md")
    assert v["html"].startswith("<h3>The plan</h3>")
    assert "<script>" not in v["html"] and "&lt;script&gt;" in v["html"]
    assert "<b>now</b>" in v["html"] and v["text"].startswith("# The plan")
    assert api.file_view(gws.root, "oak-1", "x.txt")["html"] is None


def test_an_items_full_text_comes_laid_out(gws):
    iid = gws.item("setup", pool="_cluster", title="Fix the made-up token")
    v = api.item_view(gws.root, iid)
    assert v["item"]["words"] and v["item"]["words_html"].startswith("<")
    assert "<script" not in v["item"]["words_html"]


def test_the_notes_show_their_details_and_the_cut(gws, monkeypatch):
    from ascender import guide
    gws.notes("oak-1", "In short: made up.\nWhy it happened: a made-up cause.\n\n"
                       "A line kept only here.\n")
    n = api.finding_view(gws.root, "oak-1")["notes"]
    assert "A line kept only here." in n["details"]
    assert "In short:" not in n["details"] and n["cut"] is None
    assert api.finding_view(gws.root, "oak-2")["notes"] is None
    monkeypatch.setattr(guide, "MAX_NOTES_BYTES", 10)
    n = api.finding_view(gws.root, "oak-1")["notes"]
    assert n["cut"] == "[cut: the notes are over 10 bytes]"


def test_charts_are_drawn_for_evidence_records():
    rec = {"span": [0, 10], "lines": [{"name": "x", "points": [
        {"start": 0, "end": 5, "value": 1.0, "words": "one"},
        {"start": 5, "end": 10, "value": 2.0, "words": "two"}]}], "title": "t"}
    out = api._svg_records({"a": [{"record": rec}], "strip": None})
    assert out["a"][0]["record"]["svg"].startswith('<div class="evline"><svg')
    strip = {"text": "a stall", "strip": {"running": [1, None, 2], "tokens": [1, 0, 1]}}
    assert api._svg_records(strip)["strip_svg"].startswith('<svg class="strip"')


# --------------------------------------------------------------------------- #
# Actions, through the server
# --------------------------------------------------------------------------- #


def test_not_worth_it_previews_then_does(gws, app_of):
    ws = gws.root
    answers = gf.tree(inbox.answers_dir(ws))
    a = app_of(ws)
    st, res = a.post("/api/action/not-worth-it/oak-1", {
        "step": "preview", "digest": data.case_digest(ws, "oak-1"),
        "reason": "made up", "who": WHO})
    assert st == 200
    c = res["confirm"]
    assert c["action"] == {"name": "not-worth-it", "id": "oak-1"}
    assert c["fields"]["step"] == "do" and "token" not in c["fields"]
    assert c["argv"][:3] == ["ascender", "case", "close"] and "--end-items" in c["command"]
    assert c["argv_words"] == links.SAME_FROM_A_TERMINAL_TEXT
    assert store.LocalWorkQueue(ws).get("oak-1")["status"] == "open"     # only checked
    st, res = a.post("/api/action/not-worth-it/oak-1", c["fields"])
    assert st == 200 and res["done"]["key"] == "not-worth-it"
    assert res["done"]["open"] == {"type": "finding", "id": "oak-1"}
    closed = store.LocalWorkQueue(ws).get("oak-1")["closed"]
    assert (closed["source"], closed["who"]) == ("ui", WHO)
    assert gf.tree(inbox.answers_dir(ws)) == answers       # nothing written there


def test_an_answer_goes_through_the_same_code(tmp_path, app_of):
    ws = made(tmp_path / "ws")
    iid = next(c["id"] for c in _cards(api.inbox_view(ws.root, "handoffs"))
               if c["case_id"] == "oak-err")
    answers = gf.tree(inbox.answers_dir(ws.root))
    a = app_of(ws.root)
    st, res = a.both("answer", iid, {"digest": data.item_digest(ws.root, iid),
                                     "choice": "shipped", "value": "2026-11-28", "who": WHO,
                                     "back": "finding"})
    assert st == 200, res
    assert inbox.status(ws.root, inbox.find_item(ws.root, iid)) != "open"
    assert res["done"]["key"] == "answered"
    assert gf.tree(inbox.answers_dir(ws.root)) == answers


def test_hand_offs_ship_together(tmp_path, app_of):
    ws = made(tmp_path / "ws")
    v = api.inbox_view(ws.root, "handoffs")
    cards = _cards(v)
    assert cards and all(c["kind"] == "handoff" and c["digest"] for c in cards)
    a = app_of(ws.root)
    st, res = a.both(actions.HANDOFFS_SHIPPED, None, {
        "item": [links.ship_value(c["id"], c["digest"]) for c in cards[:2]],
        "day": "2026-11-28", "who": WHO})
    assert st == 200 and res["done"]["key"] == "shipped", res
    assert len(_cards(api.inbox_view(ws.root, "handoffs"))) == len(cards) - 2


def test_a_changed_finding_is_refused_as_stale(gws, app_of):
    a = app_of(gws.root)
    before = gf.tree(gws.root)
    st, res = a.post("/api/action/not-worth-it/oak-1", {
        "step": "do", "digest": "0" * 64, "reason": "r", "who": WHO})
    assert st == 409 and res["kind"] == "stale" and "reload" in res["error"]
    assert gf.tree(gws.root) == before


def test_a_file_error_in_an_action_is_an_answer_not_a_dropped_request(gws, app_of,
                                                                       monkeypatch):
    def broken(*a, **kw):
        raise FileNotFoundError("cases/x/action/handoff.md")
    monkeypatch.setattr(actions, "run", broken)
    st, res = app_of(gws.root).post("/api/action/not-worth-it/oak-1", {"step": "do"})
    assert st == 400 and res["kind"] == "not-done" and "handoff.md" in res["error"]


def test_unattended_refuses_and_writes_nothing(gws, app_of):
    a = app_of(gws.root, environ={unattended.ENV: "1"})
    before = gf.tree(gws.root)
    for step in ("preview", "do"):
        st, res = a.post("/api/action/not-worth-it/oak-1", {
            "step": step, "digest": data.case_digest(gws.root, "oak-1"), "reason": "r",
            "who": WHO})
        assert st == 403 and res["kind"] == "unattended"
    assert gf.tree(gws.root) == before


def test_a_form_the_actions_refuse_is_not_done(gws, app_of):
    a = app_of(gws.root)
    st, res = a.post("/api/action/not-worth-it/oak-1", {
        "step": "preview", "digest": data.case_digest(gws.root, "oak-1"), "reason": "r"})
    assert st == 400 and res["kind"] == "not-done" and "who" in res["error"]
    st, res = a.post("/api/action/answer/no-such-item", {"step": "preview"})
    assert st == 404


# --------------------------------------------------------------------------- #
# The server's checks
# --------------------------------------------------------------------------- #


def test_every_post_needs_the_token_origin_host_and_json(gws, app_of):
    a = app_of(gws.root)
    before = gf.tree(gws.root)
    path = "/api/action/not-worth-it/oak-1"
    body = {"step": "do", "digest": data.case_digest(gws.root, "oak-1"), "reason": "r",
            "who": WHO}
    assert a.req("POST", path, body=body, cookie=False)[0] == 403
    assert a.req("POST", path, body=body, token=False)[0] == 403
    assert a.req("POST", path, body=body, origin=False)[0] == 403
    assert a.req("POST", path, body=body, origin_value="http://elsewhere.example")[0] == 403
    assert a.req("POST", path, body=body, host="elsewhere.example")[0] == 403
    assert a.req("POST", path, body=body, ctype="application/x-www-form-urlencoded")[0] == 415
    assert a.req("POST", path, raw=b"{not json")[0] == 400
    assert a.req("POST", path, raw=b"x" * (server.MAX_BODY + 1))[0] == 413
    assert a.req("POST", "/api/action/no-such", body=body)[0] == 404
    assert a.req("GET", path)[0] == 405
    assert gf.tree(gws.root) == before


def test_every_get_needs_the_cookie_and_the_host(gws, app_of):
    a = app_of(gws.root)
    assert a.get("/api/inbox", cookie=False)[0] == 403
    assert a.get("/api/inbox", host="elsewhere.example")[0] == 403
    assert a.get("/", cookie=False)[0] == 403
    st, h, _ = a.req("GET", f"/?t={a.srv.token}", cookie=False)
    assert st == 303 and h["Location"] == "/"
    assert h["Set-Cookie"].startswith(f"{a.srv.cookie}={a.srv.token}; ")
    assert "HttpOnly" in h["Set-Cookie"] and "SameSite=Strict" in h["Set-Cookie"]
    assert a.req("GET", "/?t=wrong", cookie=False)[0] == 403


def test_the_headers_keep_the_strict_csp(gws, app_of):
    a = app_of(gws.root)
    st, h, _ = a.req("GET", "/")
    assert st == 200 and h["Content-Type"].startswith("text/html")
    csp = h["Content-Security-Policy"]
    assert "script-src 'self';" in csp and "default-src 'none'" in csp
    assert "unsafe" not in csp and "font-src 'self'" in csp
    assert h["X-Frame-Options"] == "DENY"


def test_only_the_windows_own_files_are_served(gws, app_of):
    a = app_of(gws.root)
    assert a.req("GET", "/web/app.js")[0] == 200
    st, h, _ = a.req("GET", "/web/vendor/carbon/button.min.js")
    assert st == 200 and h["Content-Type"].startswith("text/javascript")
    assert a.req("GET", "/web/vendor/fonts/IBMPlexSans-Regular.woff2")[1]["Content-Type"] \
        == "font/woff2"
    for bad in ("/web/../server.py", "/web/vendor/manifest.json", "/web/nothing.js",
                "/web/vendor/../../server.py", "/static/ui.js", "/elsewhere"):
        assert a.req("GET", bad)[0] == 404, bad


def test_the_views_answer_through_the_server(gws, app_of):
    iid = gws.item("blind-spot", case_id="oak-1")
    a = app_of(gws.root)
    st, v = a.get("/api/inbox?folder=needs")
    assert st == 200 and iid in [c["id"] for c in _cards(v)]
    assert a.get("/api/inbox?folder=nope")[0] == 400
    assert a.get("/api/finding/oak-1")[1]["case_id"] == "oak-1"
    assert a.get("/api/finding/..")[0] == 404
    assert a.get(f"/api/item/{iid}")[1]["item"]["item_id"] == iid
    assert a.get("/api/item/nope")[0] == 404
    assert a.get("/api/config")[0] == 200
    assert a.get("/api/find?q=oak-1")[1] == {"case_id": "oak-1"}
    st, s = a.get("/api/session")
    assert s["cluster_id"] == gf.CLUSTER_ID and s["helper"]["command"] is None
    assert a.get("/api/talk?case_id=oak-1")[1] == {"key": "oak-1", "turns": []}
    assert a.get("/api/nothing")[0] == 404


def test_the_fingerprints_change_when_a_tick_writes(gws, app_of):
    ws = gws.root
    a = app_of(ws)
    one = a.get("/api/changed")[1]
    gws.item("blind-spot", case_id="oak-1")
    two = a.get("/api/changed")[1]
    assert two["fingerprint"] != one["fingerprint"] and two["config"] == one["config"]
    (ws / "cluster.yaml").write_text((ws / "cluster.yaml").read_text() + "\n")
    three = a.get("/api/changed")[1]
    assert three["config"] != two["config"] and three["fingerprint"] == two["fingerprint"]
    (ws / "rules").mkdir(exist_ok=True)
    (ws / "rules" / "fitted.yaml").write_text("{}\n")
    assert a.get("/api/changed")[1]["config"] != three["config"]


def test_the_config_fingerprint_does_not_follow_a_link(gws, tmp_path):
    ws = gws.root
    outside = tmp_path / "outside"
    outside.mkdir()
    (ws / "rules").mkdir(exist_ok=True)
    import shutil
    shutil.rmtree(ws / "rules")
    (ws / "rules").symlink_to(outside)
    a = data.config_fingerprint(ws)
    (outside / "x.yaml").write_text("x")
    assert data.config_fingerprint(ws) == a


def test_ui_next_refuses_to_start_unattended(gws):
    import argparse
    said = []
    args = argparse.Namespace(workspace=str(gws.root), port=0, no_open=True, next=True)
    assert server.serve(args, out=said.append, environ={unattended.ENV: "1"}) == 2
    assert "REFUSED" in said[0]


def test_ui_next_says_when_the_folder_is_no_workspace(tmp_path, capsys):
    import argparse
    args = argparse.Namespace(workspace=str(tmp_path), port=0, no_open=True, next=True)
    assert server.serve(args, out=lambda s: None, environ={}) == 2
    assert "no cluster.yaml" in capsys.readouterr().err


# --------------------------------------------------------------------------- #
# The JSON body, the routes
# --------------------------------------------------------------------------- #


def test_to_form_takes_only_plain_fields():
    assert api.to_form({"a": "x", "b": ["1", 2], "c": True, "d": False, "e": None}) == \
        {"a": ["x"], "b": ["1", "2"], "c": ["on"], "d": [""], "e": []}
    for bad in ([1], {"A": "x"}, {"a": {"x": 1}}, {"a": [[1]]},
                {"a": ["x"] * (api.MAX_VALUES + 1)}):
        with pytest.raises(api.BadRequest):
            api.to_form(bad)


@pytest.mark.parametrize("path,want", [
    ("/ask", ("ask", None)),
    (links.SHIP_ACTION, (actions.HANDOFFS_SHIPPED, None)),
    (links.ROUTINE_ACTION, (actions.ROUTINE_APPROVE, None)),
    ("/standing-rule/on", ("rule-on", None)),
    ("/config/cluster", ("config-cluster", None)),
    ("/inbox/a%2Fb/answer", ("answer", "a/b")),
    ("/case/oak-1/close", ("close", "oak-1")),
    ("/finding/oak-1/do-now", ("do-now", "oak-1")),
])
def test_a_confirms_path_names_its_action(path, want):
    assert api.route(path) == want


@pytest.mark.parametrize("path", ["/finding/oak-1/delete", "/case/oak-1/file", "/elsewhere"])
def test_a_path_that_names_no_action_is_refused(path):
    with pytest.raises(api.BadRequest):
        api.route(path)


@pytest.mark.parametrize("redirect,want", [
    ("/case/oak-1?msg=x", {"type": "finding", "id": "oak-1"}),
    ("/item/i-1?list=routine", {"type": "item", "id": "i-1", "list": "routine"}),
    ("/standing-rule?msg=rule-on", {"type": "view", "view": "config"}),
    ("/?list=costly", {"type": "list", "list": "costly"}),
    ("/?list=nope", {"type": "list", "list": None}),
])
def test_where_a_done_action_goes(redirect, want):
    assert api.where(redirect) == want


def test_the_studys_answer_comes_with_its_head_and_file():
    f = {"answer": {"kind": "draft", "level": "operator-config", "text": "Made-up answer.",
                    "problem": None, "file": "cases/oak-1/study/answer.json"}}
    a = api._answer("oak-1", f)
    assert a["text"] == "Made-up answer." and a["file"] == "study/answer.json"
    assert a["head"].startswith("Not approved yet.") and "operator-config" in a["head"]
    assert api._answer("oak-1", {"answer": {"text": "x", "file": "/elsewhere"}})["file"] is None
    assert api._answer("oak-1", {}) is None


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def test_the_page_keeps_its_port_from_start_to_start(gws, monkeypatch):
    # The browser keeps read marks, pins and column widths per port: the
    # same workspace gets the same port each time.
    own = server.steady_port(gws.root)
    assert server.PORT_BASE <= own < server.PORT_BASE + server.PORT_SPAN
    assert server.steady_port(gws.root) == own
    port = _free_port()
    monkeypatch.setattr(server, "steady_port", lambda ws: port)
    said = []
    srv = server.make_server(gws.root, environ={}, out=said.append)
    try:
        assert srv.port == port and said == []
    finally:
        srv.server_close()


def test_a_taken_port_falls_back_to_a_free_one_and_says_so(gws, monkeypatch):
    with socket.socket() as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        port = busy.getsockname()[1]
        monkeypatch.setattr(server, "steady_port", lambda ws: port)
        said = []
        srv = server.make_server(gws.root, environ={}, out=said.append)
        try:
            assert srv.port != port
            assert len(said) == 1 and f"{port}, is in use" in said[0] and str(srv.port) in said[0]
        finally:
            srv.server_close()
    # --port still wins.
    given = _free_port()
    srv = server.make_server(gws.root, given, environ={}, out=said.append)
    try:
        assert srv.port == given
    finally:
        srv.server_close()

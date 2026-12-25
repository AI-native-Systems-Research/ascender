"""The page's server (ascender/ui/server.py) on the paths the other UI tests
do not reach: a HEAD request, an error no check expected, a bad page number
or Content-Length, a helper body that is not an object, a reply that is not
there, a vendor list that does not read, and `ascender ui` itself starting
and stopping.

Each test starts its own server on a free port, in a thread, and stops only
that server (never anything by name). The workspace is made up, under
tmp_path."""
from __future__ import annotations

import http.client
import json
from pathlib import Path

import pytest

import phase3_fakes as fk
from ascender import unattended
from ascender.ui import api, server
from ui_fakes import Running


@pytest.fixture
def ws(tmp_path, monkeypatch):
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    return fk.write_workspace(tmp_path / "ws")


@pytest.fixture
def ui(ws):
    r = Running(ws)
    yield r
    r.stop()


def _post_raw(ui, path, body: bytes, **extra):
    """A POST with every check passed but these headers as given."""
    c = http.client.HTTPConnection("127.0.0.1", ui.srv.port, timeout=10)
    h = {"Host": f"127.0.0.1:{ui.srv.port}", "Origin": ui.srv.origin,
         "Cookie": f"{ui.srv.cookie}={ui.srv.token}", server.TOKEN_HEADER: ui.srv.token,
         "Content-Type": "application/json", **extra}
    c.request("POST", path, body=body, headers=h)
    r = c.getresponse()
    out = r.status, json.loads(r.read())
    c.close()
    return out


# --------------------------------------------------------------------------- #
# GET and HEAD
# --------------------------------------------------------------------------- #


def test_head_gives_the_headers_and_no_body(ui):
    st, h, body = ui.req("HEAD", "/")
    assert st == 200 and body == b""
    assert int(h["Content-Length"]) == len(ui.req("GET", "/")[2]) > 0
    assert "script-src 'self'" in h["Content-Security-Policy"]


def test_head_is_checked_like_get(ui):
    assert ui.req("HEAD", "/", cookie=False)[0] == 403
    assert ui.req("HEAD", "/", host="evil.example:80")[0] == 403


def test_a_page_number_that_is_not_a_number_is_page_one(ui, monkeypatch):
    seen = []

    def inbox_view(ws, folder, *, pool, q, page, pinned=()):
        seen.append(page)
        return {"page": page}
    monkeypatch.setattr(api, "inbox_view", inbox_view)
    assert ui.get("/api/inbox?page=abc") == (200, {"page": 1})
    assert ui.get("/api/inbox?page=3") == (200, {"page": 3})
    assert seen == [1, 3]


def test_an_error_no_check_expected_on_a_get_is_a_500_without_the_token(ui, monkeypatch,
                                                                         capsys):
    def boom(ws):
        raise RuntimeError("the disk said no")
    monkeypatch.setattr(api, "changed", boom)
    st, res = ui.get("/api/changed")
    assert st == 500 and res["kind"] == "error"
    assert "RuntimeError: the disk said no" in res["error"]
    err = capsys.readouterr().err
    assert "the disk said no" in err and ui.srv.token not in err
    # The server still answers the next request.
    monkeypatch.undo()
    assert ui.get("/api/session")[0] == 200


# --------------------------------------------------------------------------- #
# POST
# --------------------------------------------------------------------------- #


def test_an_error_no_check_expected_on_a_post_is_a_500(ui, monkeypatch, capsys):
    def boom(*a, **kw):
        raise RuntimeError("an action broke")
    monkeypatch.setattr(api, "run_action", boom)
    st, res = ui.post(Running.action_path("ask"), {"step": "preview"})
    assert st == 500 and res["kind"] == "error" and "an action broke" in res["error"]
    assert ui.srv.token not in capsys.readouterr().err


def test_a_content_length_that_is_not_a_number_or_too_big_is_refused(ui):
    path = Running.action_path("ask")
    assert _post_raw(ui, path, b"{}", **{"Content-Length": "two"})[0] == 413
    big = str(server.MAX_BODY + 1)
    assert _post_raw(ui, path, b"{}", **{"Content-Length": big})[0] == 413


def test_a_body_that_is_not_json_is_refused(ui):
    st, res = _post_raw(ui, Running.action_path("ask"), b"{not json")
    assert st == 400 and res["kind"] == "bad-request"


def test_an_unknown_action_is_not_found(ui):
    st, res = ui.post("/api/action/no-such-action", {})
    assert st == 404 and res["kind"] == "not-found"


def test_the_helper_needs_a_json_object(ui):
    st, res = ui.post("/api/helper", ["a", "list"])
    assert st == 400 and res["kind"] == "bad-request"


def test_a_reply_that_is_not_there_is_not_found(ui):
    st, res = ui.get("/api/helper/no-such-turn")
    assert st == 404 and res["kind"] == "not-found"


# --------------------------------------------------------------------------- #
# The files the window may load
# --------------------------------------------------------------------------- #


def test_a_vendor_list_that_does_not_read_adds_no_files(tmp_path, monkeypatch):
    web = tmp_path / "web"
    (web / "vendor").mkdir(parents=True)
    (web / "vendor" / "manifest.json").write_text("{not json")
    monkeypatch.setattr(server, "WEB", web)
    assert sorted(server.web_files()) == sorted(server.WEB_FILES)
    (web / "vendor" / "manifest.json").unlink()
    assert sorted(server.web_files()) == sorted(server.WEB_FILES)


# --------------------------------------------------------------------------- #
# `ascender ui` starting and stopping
# --------------------------------------------------------------------------- #


def _stop_at_once(monkeypatch):
    """serve_forever ends as Ctrl-C ends it, so serve() returns."""
    def interrupted(self, *a, **kw):
        raise KeyboardInterrupt
    monkeypatch.setattr(server.AppServer, "serve_forever", interrupted)


def test_ui_prints_the_link_opens_it_and_stops_on_ctrl_c(ws, monkeypatch):
    _stop_at_once(monkeypatch)
    monkeypatch.setenv("HOME", str(ws.parent))
    out: list[str] = []
    opened: list[str] = []
    args = server.argparse.Namespace(workspace=str(ws), port=0, no_open=False)
    assert server.serve(args, out=out.append, environ={}, opener=opened.append) == 0
    assert out[0] == "Ascender UI for workspace ~/ws"
    assert out[1].startswith("Open: http://127.0.0.1:") and "/?t=" in out[1]
    assert opened == [out[1][len("Open: "):]]
    assert out[-1] == "Stopped."


def test_ui_still_prints_the_link_when_no_browser_opens(ws, monkeypatch):
    _stop_at_once(monkeypatch)

    def no_browser(link):
        raise RuntimeError("no browser here")
    out: list[str] = []
    args = server.argparse.Namespace(workspace=str(ws), port=0, no_open=False)
    assert server.serve(args, out=out.append, environ={}, opener=no_browser) == 0
    assert any(line.startswith("Open: ") for line in out) and out[-1] == "Stopped."


def test_no_open_leaves_the_browser_alone_and_prints_to_stdout(ws, monkeypatch, capsys):
    _stop_at_once(monkeypatch)
    opened: list[str] = []
    args = server.argparse.Namespace(workspace=str(ws), port=0, no_open=True)
    assert server.serve(args, environ={}, opener=opened.append) == 0
    assert opened == []
    printed = capsys.readouterr().out
    assert "Open: http://127.0.0.1:" in printed and printed.rstrip().endswith("Stopped.")


def test_a_workspace_outside_home_is_shown_as_given(ws, tmp_path, monkeypatch):
    _stop_at_once(monkeypatch)
    home = tmp_path / "elsewhere"
    home.mkdir()
    monkeypatch.setenv("HOME", str(home))
    out: list[str] = []
    args = server.argparse.Namespace(workspace=str(ws), port=0, no_open=True)
    assert server.serve(args, out=out.append, environ={}) == 0
    assert out[0] == f"Ascender UI for workspace {ws}"


def test_find_workspace_takes_the_given_folder(ws):
    assert server.find_workspace(str(ws)) == Path(ws)

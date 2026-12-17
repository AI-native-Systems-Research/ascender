"""A client for the page's server (ascender/ui/server.py), for tests.

`Running(ws)` starts one server on a free port, in a thread; `stop()` stops
that server through the handle it kept (shutdown, server_close, join),
never anything by name. Every request carries the cookie, and every POST
the token header and the Origin, unless a test leaves one out.

`act(path, fields)` runs both steps of one action the way the window does:
the preview, then the Confirm's own fields. `path` is the action's path as
the old pages posted it ("/case/<id>/close", "/inbox/<id>/answer",
"/finding/<id>/<name>", "/standing-rule/on", "/config/cluster", ...);
ascender.ui.api.route turns it into the action's name.
"""
from __future__ import annotations

import http.client
import json
import threading
from pathlib import Path
from typing import Any, Optional
from urllib.parse import quote, urlencode

from ascender.ui import api, server


class Running:
    """One server, in a thread, stopped by its own handle."""

    def __init__(self, ws: Path, *, environ=None, tools=None) -> None:
        self.srv = server.AppServer(ws, environ=environ if environ is not None else {},
                                    tools=tools)
        self.thread = threading.Thread(target=self.srv.serve_forever, daemon=True)
        self.thread.start()

    def stop(self) -> None:
        self.srv.shutdown()
        self.srv.server_close()
        self.thread.join(5)

    # -- requests ----------------------------------------------------------- #

    def req(self, method, path, *, body=None, cookie=True, origin=True, token=True,
            host=None, origin_value=None, ctype="application/json", raw=None):
        c = http.client.HTTPConnection("127.0.0.1", self.srv.port, timeout=30)
        h = {"Host": host or f"127.0.0.1:{self.srv.port}"}
        if cookie:
            h["Cookie"] = f"{self.srv.cookie}={self.srv.token}"
        data_ = raw
        if body is not None or raw is not None:
            h["Content-Type"] = ctype
            if origin:
                h["Origin"] = origin_value or self.srv.origin
            if token:
                h[server.TOKEN_HEADER] = self.srv.token
            if data_ is None:
                data_ = json.dumps(body).encode()
        c.request(method, path, body=data_, headers=h)
        r = c.getresponse()
        out = r.status, dict(r.getheaders()), r.read()
        c.close()
        return out

    def get(self, path, **kw):
        """(status, the JSON answer, or the text of any other answer)."""
        st, h, b = self.req("GET", path, **kw)
        if h.get("Content-Type", "").startswith("application/json"):
            return st, json.loads(b)
        return st, b.decode("utf-8", errors="replace")

    def post(self, path, body, **kw):
        st, h, b = self.req("POST", path, body=body, **kw)
        return st, json.loads(b)

    # -- actions ------------------------------------------------------------ #

    @staticmethod
    def action_path(name: str, cid: Optional[str] = None) -> str:
        return f"/api/action/{name}" + (f"/{quote(cid, safe='')}" if cid else "")

    def preview(self, path: str, fields: dict) -> tuple[int, Any]:
        """The first step of the action at the old `path`: (status, JSON).
        200 gives {"confirm": {...}}; a refusal gives {"error", "kind"}."""
        name, cid = api.route(path)
        return self.post(self.action_path(name, cid), dict(fields, step="preview"))

    def confirm(self, path: str, fields: dict) -> dict:
        """The Confirm the preview gives (asserting it gave one)."""
        st, res = self.preview(path, fields)
        assert st == 200 and "confirm" in res, (st, res)
        return res["confirm"]

    def do(self, c: dict, **change) -> tuple[int, Any]:
        """The second step: the Confirm's own fields sent back, with any
        field changed as given."""
        to = c["action"]
        return self.post(self.action_path(to["name"], to["id"]), dict(c["fields"], **change))

    def act(self, path: str, fields: dict) -> tuple[int, Any]:
        """Both steps. 200 gives {"done": {"key", "msg", "open", "extra"}}."""
        return self.do(self.confirm(path, fields))

    # -- views -------------------------------------------------------------- #

    def inbox(self, folder: str = "needs", **q) -> dict:
        st, v = self.get("/api/inbox?" + urlencode(dict(q, folder=folder)))
        assert st == 200, v
        return v

    def cards(self, folder: str = "needs", **q) -> list[dict]:
        return [c for g in self.inbox(folder, **q)["groups"] for c in g["cards"]]

    def finding(self, cid: str) -> dict:
        st, v = self.get(f"/api/finding/{quote(cid, safe='')}")
        assert st == 200, v
        return v

    def item(self, iid: str) -> dict:
        st, v = self.get(f"/api/item/{quote(iid, safe='')}")
        assert st == 200, v
        return v

    def config(self) -> dict:
        st, v = self.get("/api/config")
        assert st == 200, v
        return v

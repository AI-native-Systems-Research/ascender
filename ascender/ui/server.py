"""`ascender ui`: the local case page.

    ascender ui [--workspace PATH] [--port N] [--no-open]

A small web server on this machine only (127.0.0.1), for the owner and
their browser. It shows every finding and what needs you, read fresh from the
workspace on every page load, and records the owner's case choices (close,
reopen, merge, split, ask) and inbox answers through the same code the CLI
uses.

The findings guide (findings guide design, owner 2026-11-25; build step 4):

    /[?list=KEY]           "To do" (issue #148): only what needs you. The
                           list names and counts on the left ("Questions",
                           "Quick ones"), only the chosen list on the right.
                           Links with the old filters (show, pool, ...) go to
                           /findings
    /findings[?list=KEY]   "Findings": every finding by its state, and the
                           handled items; then the form to ask a question
    /item/<id>[?list=KEY]  one item: the question first, with the list on the
                           left and Previous / Next above (with no list in
                           the link, an open item's own To do list)
    /case/<id>[?list=KEY]  the finding's full map, above the case's sections
                           (with the list it came from, the same way)
    /find?q=TEXT           a finding by its name, short ID or full ID
    /inbox, /cases         old links: To do (or the item's page, or the
                           Handled list), and Findings (its Done list for
                           "show=closed"). Owner rules changed on
                           purpose by issue #148: "Your findings and All
                           findings are one page" and "The inbox has its own
                           page" (both 2026-12-02)
    /rules                 each pool's goals and every rule, with the newest day's numbers (read only)
    /standing-rule         the standing rule: on or off, by whom, each step and whether it is
                           covered, what always asks, the cost and loop limits (issue #33)
    /config                what Ascender reads, with the command that changes each part:
                           cluster.yaml, rules, baselines, the environment (shown only),
                           and a form for each change (issue #34)
    POST /inbox/<id>/answer        an answer; a go is one click, then Confirm:
                                   no code to type (the page takes the item's
                                   own short code), used once, `source: ui`
    POST /handoffs/shipped         the ticked hand-offs shipped on one day: each
                                   checked first, then one Confirm with your name;
                                   each is the same answer as one at a time (issue #110)
    POST /routine/approve          the ticked routine items, each with Ascender's
                                   suggested choice: each checked first (open, unchanged,
                                   same suggestion, still routine), then one Confirm with
                                   your name; each is your own answer, `source: ui`, as
                                   one at a time (issue #148)
    POST /finding/<id>/not-worth-it   ends it as "nothing to do", with a reason
    POST /finding/<id>/change-plan    the plan goes back with a note
    POST /finding/<id>/do-now         queues its next step in guide/requests/
    POST /finding/<id>/reject-fact    the undo of a decision fact the rule approved
    POST /finding/<id>/reject-work-item  rejects the drafted work item
    POST /finding/<id>/reopen-finding the undo of how a done finding ended
    POST /standing-rule/on     turn the standing rule on (every step, or the ticked
                               ones); one click, then Confirm with your name, `source: ui`
    POST /standing-rule/off    turn it off, the same way
    POST /standing-rule/limits draft new cost or loop limits: a cluster.yaml change whose
                               go is its `cluster-change` card in the inbox
    POST /config/cluster       draft a change to cluster.yaml (a pool, a new pool, an EPP,
                               the servers, the notify command): `ascender cluster change
                               draft`, `source: ui`; the go is its `cluster-change` card
    POST /config/rule          draft a change to one rule's fit for one pool: `ascender rules
                               change draft`, tried on every stored day; the approve is its
                               `rule-change` card
    POST /config/baselines     put a pool's drafted baselines in use: `ascender rules
                               baselines-adopt`, one click then Confirm, `source: ui`

Safety:

1. It refuses to start when the unattended flag is set, and each action
   checks again.
2. It listens on 127.0.0.1 only, on a free port.
3. Each start makes a new random token. It is printed once and never
   written to disk. Every request carries it (the link sets a cookie the
   first time); without it the answer is 403.
4. Every action is a POST that carries the token in the form too (not only
   the cookie), and its Origin and Host must name this server. That stops
   another web page from sending a request here.
5. Files are opened only inside a case's own folder (ascender.ui.data).
6. The host's block list names `ascender ui` for scheduled sessions
   (references/host-setup.md).
7. It writes only what the CLI writes; never in the inbox answers folder.
   An inbox answer goes through `ascender.cases.apply.answer`, as
   `ascender inbox answer` does, with `source: ui`.

One request at a time (no threads), so two actions never run at once.
"""
from __future__ import annotations

import argparse
import hmac
import json
import re
import secrets
import sys
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping, Optional
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from ascender import github, guide, guide_requests, study_tools as tools_mod, unattended
from ascender.cases import edit, store
from ascender.ui import actions, data, lists, pages

STATIC = Path(__file__).resolve().parent / "static"
STATIC_FILES = {"style.css": "text/css", "ui.css": "text/css", "ui.js": "text/javascript"}
COOKIE = "ascender_ui"     # the port is added: one cookie per running server
MAX_BODY = 64 * 1024
HEADERS = {
    "Content-Security-Policy": ("default-src 'none'; script-src 'self'; style-src 'self'; "
                                "img-src 'self'; connect-src 'self'; form-action 'self'; "
                                "base-uri 'none'; frame-ancestors 'none'"),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",  # not no-referrer: then browsers send Origin: null on our own form POSTs, and the Origin check refuses every click
    "Cache-Control": "no-store",
    "Cross-Origin-Resource-Policy": "same-origin",
}
_CASE_PATH = re.compile(r"^/case/([^/]+)(?:/(file|close|reopen|merge|split))?$")
_ITEM_PATH = re.compile(r"^/inbox/([^/]+)/answer$")
#: An item's own page (issue #148); the old /inbox?item=ID comes here.
_ITEM_PAGE = re.compile(r"^/item/([^/]+)$")
#: The All findings page's filters before issue #148: a link to `/` with
#: any of them goes to Findings.
OLD_FILTERS = ("show", "pool", "ns", "stage", "closed_as", "mine", "q", "open_page",
               "done_page")
_FINDING_PATH = re.compile(r"^/finding/([^/]+)/([a-z-]+)$")
_RULE_PATH = re.compile(r"^/standing-rule/(on|off|limits)$")
_CONFIG_PATH = re.compile(r"^/config/(cluster|rule|baselines)$")


class Refusal(Exception):
    def __init__(self, status: int, text: str) -> None:
        super().__init__(text)
        self.status = status


class UIServer(HTTPServer):
    """Holds the workspace, the token and the environment the actions check."""

    def __init__(self, workspace: Path, *, port: int = 0, token: Optional[str] = None,
                 environ: Optional[Mapping[str, str]] = None,
                 tools: Optional[tools_mod.StudyTools] = None) -> None:
        self.workspace = Path(workspace)
        self.token = token or secrets.token_urlsafe(24)
        self.environ = environ
        #: The study tools the actions use (None: the default, as the CLI's).
        #: Tests pass tools bound to the runtime's test engine, so a go given
        #: on a test page never starts a real simulator run.
        self.tools = tools
        self.cluster_id = data.cluster_info(self.workspace)["cluster_id"]
        super().__init__(("127.0.0.1", port), Handler)

    @property
    def port(self) -> int:
        return int(self.server_address[1])

    @property
    def cookie(self) -> str:
        return f"{COOKIE}_{self.port}"

    @property
    def origin(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def link(self) -> str:
        return f"{self.origin}/?t={self.token}"


class Handler(BaseHTTPRequestHandler):
    server: UIServer
    server_version = "ascender-ui"
    sys_version = ""

    def log_message(self, fmt: str, *args: Any) -> None:   # quiet: the token is in links
        pass

    # -- checks ------------------------------------------------------------ #

    def _host_ok(self) -> bool:
        host = (self.headers.get("Host") or "").strip().lower()
        return host in (f"127.0.0.1:{self.server.port}", f"localhost:{self.server.port}")

    def _cookie_token(self) -> str:
        for part in (self.headers.get("Cookie") or "").split(";"):
            k, _, v = part.strip().partition("=")
            if k == self.server.cookie:
                return v
        return ""

    def _same(self, given: str) -> bool:
        return bool(given) and hmac.compare_digest(given.encode(), self.server.token.encode())

    # -- answers ----------------------------------------------------------- #

    def _send(self, status: int, body: bytes, ctype: str,
              extra: Optional[Mapping[str, str]] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        for k, v in {**HEADERS, **(extra or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _html(self, status: int, text: str) -> None:
        self._send(status, text.encode("utf-8"), "text/html; charset=utf-8")

    def _plain(self, status: int, text: str) -> None:
        self._send(status, (text + "\n").encode("utf-8"), "text/plain; charset=utf-8")

    def _redirect(self, where: str, extra: Optional[Mapping[str, str]] = None) -> None:
        self._send(HTTPStatus.SEE_OTHER, b"", "text/plain", {"Location": where, **(extra or {})})

    def _ctx(self) -> pages.Ctx:
        return pages.Ctx(workspace=str(self.server.workspace), cluster_id=self.server.cluster_id,
                         token=self.server.token,
                         fingerprint=data.fingerprint(self.server.workspace),
                         loaded_at=time.strftime("%H:%M:%S"))

    # -- GET --------------------------------------------------------------- #

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        try:
            if not self._host_ok():
                raise Refusal(HTTPStatus.FORBIDDEN, "refused: wrong Host")
            url = urlsplit(self.path)
            q = parse_qs(url.query)
            if "t" in q:
                if not self._same(q["t"][0]):
                    raise Refusal(HTTPStatus.FORBIDDEN, "refused: wrong token")
                rest = {k: v for k, v in q.items() if k != "t"}
                self._redirect((url.path or "/") + ("?" + urlencode(rest, doseq=True)
                                                     if rest else ""),
                               {"Set-Cookie": f"{self.server.cookie}={self.server.token}; Path=/; "
                                              "HttpOnly; SameSite=Strict"})
                return
            if not self._same(self._cookie_token()):
                raise Refusal(HTTPStatus.FORBIDDEN,
                              "refused: no token. Open the link `ascender ui` printed.")
            self._get(url.path, {k: v[0] for k, v in q.items()})
        except Refusal as r:
            self._plain(r.status, str(r))

    def _get(self, path: str, q: Mapping[str, str]) -> None:
        ws = self.server.workspace
        if path.startswith("/static/"):
            name = path[len("/static/"):]
            if name not in STATIC_FILES:
                raise Refusal(HTTPStatus.NOT_FOUND, "not found")
            self._send(200, (STATIC / name).read_bytes(),
                       STATIC_FILES[name] + "; charset=utf-8")
            return
        if path == "/_changed":
            self._send(200, json.dumps({"fingerprint": data.fingerprint(ws)}).encode(),
                       "application/json")
            return
        ctx = self._ctx()
        msg = actions.DONE.get(q.get("msg", ""))
        if path == "/":
            old = self._old_link(q)
            if old is not None:
                self._redirect(old)
                return
            self._html(200, pages.todo_page(ctx, data.todo_view(ws), q.get("list"), msg=msg,
                                            done=self._done(q)))
            return
        if path == "/findings":
            self._html(200, pages.findings_page(ctx, data.findings_view(ws), q.get("list"),
                                                msg=msg, done=self._done(q)))
            return
        if path in ("/inbox", "/cases"):
            self._redirect(self._inbox_link(path, q))
            return
        im = _ITEM_PAGE.match(path)
        if im:
            try:
                v = data.item_view(ws, unquote(im.group(1)))
            except (data.NotFound, store.CaseError) as exc:
                self._html(404, pages.message_page(ctx, "Not found", str(exc), back="/"))
                return
            self._html(200, pages.item_page(ctx, v, side=data.side_view(ws, self._item_list(v, q)),
                                            msg=msg, done=self._done(q)))
            return
        if path == "/find":
            text = q.get("q", "")
            res = data.find(ws, text)
            if res.get("case_id"):
                self._redirect(pages.case_link(res["case_id"]))
                return
            self._html(200, pages.find_page(ctx, text, res))
            return
        if path == "/rules":
            self._html(200, pages.rules_page(ctx, data.rules_view(ws), q.get("pool", "")))
            return
        if path == "/standing-rule":
            self._html(200, pages.standing_rule_page(ctx, data.standing_rule_view(ws),
                                                     msg=actions.DONE.get(q.get("msg", ""))))
            return
        if path == "/config":
            self._html(200, pages.config_page(ctx, data.config_view(ws, self.server.environ),
                                              msg=actions.DONE.get(q.get("msg", ""))))
            return
        m = _CASE_PATH.match(path)
        if m and m.group(2) in (None, "file"):
            try:
                if m.group(2) == "file":
                    shown, text = data.case_file(ws, m.group(1), q.get("p", ""))
                    self._html(200, pages.file_page(ctx, m.group(1), shown, text))
                    return
                v = data.case_view(ws, m.group(1))
                self._html(200, pages.case_page(ctx, v, msg=msg, done=self._done(q),
                                                side=data.side_view(ws, q.get("list"))))
            except (data.NotFound, store.CaseError) as exc:
                self._html(404, pages.message_page(ctx, "Not found", str(exc), back="/"))
            return
        if m or path in ("/ask", actions.HANDOFFS_PATH, actions.ROUTINE_PATH) or \
                _ITEM_PATH.match(path) or _FINDING_PATH.match(path) or \
                _RULE_PATH.match(path) or _CONFIG_PATH.match(path):
            raise Refusal(HTTPStatus.METHOD_NOT_ALLOWED, "refused: an action must be a POST")
        raise Refusal(HTTPStatus.NOT_FOUND, "not found")

    def _done(self, q: Mapping[str, str]) -> Optional[Mapping[str, Any]]:
        """The item just answered (`done=<item ID>` after Confirm), for the
        line that says what was recorded; None when there is none, or when
        the item is open (an old link: nothing is recorded on it now)."""
        iid = q.get("done")
        if not iid:
            return None
        try:
            item = data.item_view(self.server.workspace, iid)["item"]
        except (data.NotFound, store.CaseError, OSError):
            return None
        return None if item.get("state") == "open" else item

    @staticmethod
    def _item_list(v: Mapping[str, Any], q: Mapping[str, str]) -> Optional[str]:
        """The list an item's page shows on the left: the one in the link,
        else, for an open item, its own To do list (the old /inbox?item=ID
        and "its own page" links name none)."""
        if lists.known(q.get("list")):
            return q.get("list")
        own = (v.get("ref") or {}).get("list")
        if v["item"].get("state") != "open" or v.get("ref") is None:
            return None
        return own if own in lists.TODO_KEYS else "either-way"

    @staticmethod
    def _old_link(q: Mapping[str, str]) -> Optional[str]:
        """Old links to `/` with the All findings filters (before issue
        #148) go to Findings; "show=closed" to its Done list; a search
        (q=) to the search page, keeping what was searched for."""
        if not any(k in q for k in OLD_FILTERS):
            return None
        if (q.get("q") or "").strip():
            return "/find?" + urlencode({"q": q["q"]})
        key = "done" if q.get("show") == "closed" or q.get("closed_as") else None
        return "/findings" + ("?" + urlencode({"list": key}) if key else "")

    @staticmethod
    def _inbox_link(path: str, q: Mapping[str, str]) -> str:
        """Old links: /inbox is To do now, /inbox?item=ID the item's page,
        /inbox?show=answered|handled|all the Handled list; /cases is
        Findings (owner rules changed on purpose by issue #148: "The inbox
        has its own page", 2026-12-02)."""
        msg = {"msg": q["msg"]} if q.get("msg") in actions.DONE else {}
        if path == "/cases":
            return Handler._old_link(q) or "/findings"
        if q.get("item"):
            return lists.item_page(q["item"], **msg)
        if q.get("show") in ("answered", "handled", "all"):
            return "/findings?" + urlencode({"list": "handled", **msg})
        return "/" + ("?" + urlencode(msg) if msg else "")

    # -- POST -------------------------------------------------------------- #

    def do_POST(self) -> None:
        try:
            if not self._host_ok():
                raise Refusal(HTTPStatus.FORBIDDEN, "refused: wrong Host")
            if (self.headers.get("Origin") or "") != self.server.origin:
                raise Refusal(HTTPStatus.FORBIDDEN, "refused: the request did not come from "
                              "this page (wrong or missing Origin)")
            if not self._same(self._cookie_token()):
                raise Refusal(HTTPStatus.FORBIDDEN, "refused: no token")
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/x-www-form-urlencoded":
                raise Refusal(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "refused: not a form")
            try:
                n = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY:
                raise Refusal(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "refused: too big")
            form = parse_qs(self.rfile.read(n).decode("utf-8", errors="replace"),
                            keep_blank_values=True)
            if not self._same((form.get("token") or [""])[0]):
                raise Refusal(HTTPStatus.FORBIDDEN, "refused: the form has no token")
            path = urlsplit(self.path).path
            m = _CASE_PATH.match(path)
            im = _ITEM_PATH.match(path)
            fm = _FINDING_PATH.match(path)
            rm = _RULE_PATH.match(path)
            cm = _CONFIG_PATH.match(path)
            if path == "/ask":
                name, cid = "ask", None
            elif path == actions.HANDOFFS_PATH:
                name, cid = actions.HANDOFFS_SHIPPED, None
            elif path == actions.ROUTINE_PATH:
                name, cid = actions.ROUTINE_APPROVE, None
            elif rm:
                name, cid = "rule-" + rm.group(1), None
            elif cm:
                name, cid = "config-" + cm.group(1), None
            elif im:
                name, cid = "answer", unquote(im.group(1))
            elif fm and fm.group(2) in actions.FINDING_ACTIONS:
                name, cid = fm.group(2), unquote(fm.group(1))
            elif m and m.group(2) in actions.CASE_ACTIONS:
                name, cid = m.group(2), m.group(1)
            else:
                raise Refusal(HTTPStatus.NOT_FOUND, "no such action")
            self._act(name, cid, form)
        except Refusal as r:
            self._plain(r.status, str(r))

    def _act(self, name: str, cid: Optional[str], form: Mapping[str, list]) -> None:
        ctx = self._ctx()
        back = actions.error_back(self.server.workspace, name, cid, form)
        try:
            res = actions.run(self.server.workspace, name, cid, form, self.server.environ,
                              tools=self.server.tools)
        except unattended.Refused as exc:
            self._html(403, pages.message_page(ctx, "Refused", str(exc), back=back))
            return
        except actions.Stale as exc:
            title = ("This changed" if name in actions.RULE_ACTIONS + actions.CONFIG_ACTIONS
                     + (actions.HANDOFFS_SHIPPED, actions.ROUTINE_APPROVE)
                     else "This finding changed")
            self._html(409, pages.message_page(ctx, title, str(exc), back=back, kind="warn"))
            return
        except data.NotFound as exc:
            self._html(404, pages.message_page(ctx, "Not found", str(exc), back="/"))
            return
        except (actions.ActionError, edit.EditError, store.CaseError, ValueError,
                tools_mod.ToolError, github.GitHubError, guide.GuideError,
                guide_requests.RequestError) as exc:
            self._html(400, pages.message_page(ctx, "Not done", str(exc), back=back))
            return
        if isinstance(res, actions.Done):
            join = "&" if "?" in res.redirect else "?"
            self._redirect(res.redirect + (join + urlencode({"msg": res.msg}) if res.msg
                                           else ""))
            return
        self._html(200, pages.confirm_page(ctx, title=res.title, summary=res.summary,
                                           argv=res.argv, action=res.action,
                                           fields=res.fields, back=res.back, card=res.card,
                                           argv_words=res.argv_words, details=res.details))


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def find_workspace(given: Optional[str], environ: Optional[Mapping[str, str]] = None,
                   home: Optional[str] = None) -> Path:
    """The same lookup as every other command. FactsError when it cannot
    tell, or the folder has no cluster.yaml."""
    from detectors.core import facts
    ws = Path(given).expanduser() if given else facts.find_workspace(environ, home)
    if not (ws / "cluster.yaml").is_file():
        raise facts.FactsError(f"{ws} has no cluster.yaml, so it is not a workspace. Pass "
                               f"--workspace or set ${facts.WORKSPACE_ENV}")
    return ws


def _say(text: str) -> None:
    print(text, flush=True)     # the link must show at once, even through a pipe


def serve(args: argparse.Namespace, *, out: Callable[[str], None] = _say,
          environ: Optional[Mapping[str, str]] = None,
          opener: Optional[Callable[[str], Any]] = None) -> int:
    from detectors.core import facts
    if getattr(args, "next", False):
        from ascender.ui import app_server
        return app_server.serve(args, out=out, environ=environ, opener=opener)
    name = unattended.which(environ)
    if name:
        out(f"REFUSED: ascender ui is for the owner, and this session runs unattended "
            f"({name} is set).")
        return 2
    try:
        ws = find_workspace(args.workspace, environ)
    except facts.FactsError as exc:
        print(f"ascender ui: {exc}", file=sys.stderr)
        return 2
    srv = UIServer(ws, port=args.port or 0, environ=environ)
    shown = str(ws).replace(str(Path.home()), "~", 1) if str(ws).startswith(str(Path.home())) \
        else str(ws)
    out(f"Ascender UI for workspace {shown}")
    out(f"Open: {srv.link()}")
    out("Ctrl-C to stop.")
    if not args.no_open:
        if opener is None:
            import webbrowser
            opener = webbrowser.open
        try:
            opener(srv.link())
        except Exception:      # no browser here: the printed link still works
            pass
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        srv.server_close()
    out("Stopped.")
    return 0


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("ui", help="the page: your findings in the browser (owner only; this machine only)")
    p.add_argument("--workspace", default=None)
    p.add_argument("--port", type=int, default=0, help="default: a free port")
    p.add_argument("--no-open", action="store_true", help="do not open the browser")
    p.add_argument("--next", action="store_true",
                   help="the new page: one window, an inbox and a reading pane")
    p.set_defaults(func=serve)

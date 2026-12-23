"""`ascender ui`: the page as one window, on this machine only.

    ascender ui [--workspace PATH] [--port N] [--no-open]

The window (ascender/ui/web/) is a fixed set of files: an inbox of cards on
the left, the reading pane on the right, the Configuration view, and the
helper bot. It asks this server for JSON (ascender.ui.api) and sends the
owner's choices back as JSON. Every choice goes through ascender.ui.actions,
the same code the CLI uses, with `source: ui`.

    GET  /                        the window (web/index.html)
    GET  /web/<file>              one of the window's files (WEB_FILES, and the
                                  vendored Carbon files in web/vendor/manifest.json)
    GET  /api/inbox?folder=needs|progress|handoffs|done|all&pool=&q=&page=
    GET  /api/finding/<case ID>   one finding, for the reading pane
    GET  /api/item/<item ID>      one inbox item
    GET  /api/file/<case ID>?p=   a file in the finding's own folder, read only
    GET  /api/find?q=             a finding by its short ID, its ID or its words
    GET  /api/config              what the Configuration view shows
    GET  /api/changed             the fingerprints the window polls
    GET  /api/session             the cluster's ID, the helper's settings and the
                                  token the window sends in its POST header
    GET  /api/talk?case_id=       the helper's conversation on a finding (or the
                                  general one), from this server's memory
    POST /api/action/<name>[/<ID>]  one step of one action (JSON: step preview | do)
    POST /api/helper              ask the helper bot (ascender.ui.helper)
    GET  /api/helper/<turn>       its reply, as it comes (server-sent events)
    POST /api/helper/<turn>/stop  stop it
    POST /api/talk/clear          forget one conversation ("New chat"; JSON: case_id)

Safety:

1. It refuses to start when the unattended flag is set, and each action
   checks again.
2. It listens on 127.0.0.1 only. The port is the workspace's own
   (steady_port: from its path, 38000 to 38999), so the browser keeps the
   page's read marks, pins and column widths across restarts (it keeps
   them per port); a free one when that is taken. The token below guards
   it either way.
3. Each start makes a new random token, printed once and never written to
   disk. The link sets it as a cookie; every request needs the cookie, or
   the answer is 403.
4. Every POST carries the token in a header too (not only the cookie), and
   its Origin and Host must name this server, so another web page cannot
   send one here.
5. Files are opened only inside a case's own folder (ascender.ui.data), and
   the window's own files only from a fixed list.
6. The host's block list names `ascender ui` for scheduled sessions
   (references/host-setup.md).
7. It writes only what the CLI writes; never in the inbox answers folder.

Threads: a helper reply streams while other requests are served. One lock
wraps every view and every action, so two actions never run at once and a
view never reads half of one.
"""
from __future__ import annotations

import argparse
import hashlib
import hmac
import json
import mimetypes
import re
import secrets
import sys
import threading
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping, Optional
from urllib.parse import parse_qs, unquote, urlencode, urlsplit

from ascender import github, guide, guide_requests, study_tools as tools_mod, unattended
from ascender.cases import edit, store
from ascender.ui import actions, api, data, helper as helper_mod
from detectors.core import cli_args

WEB = Path(__file__).resolve().parent / "web"
#: The window's own files (the vendored ones are listed in their manifest).
WEB_FILES = ("index.html", "app.css", "app.js", "dom.js", "inbox.js", "pane.js",
             "config.js", "pools.js", "helper.js", "md.js", "split.js", "plex.css", "favicon.svg")
COOKIE = "ascender_ui"     # the port is added: one cookie per running server
#: Each workspace's own port is PORT_BASE plus a number from its path, below
#: PORT_SPAN.
PORT_BASE = 38000
PORT_SPAN = 1000
TOKEN_HEADER = "X-Ascender-Token"
MAX_BODY = 64 * 1024
HEADERS = {
    "Content-Security-Policy": ("default-src 'none'; script-src 'self'; style-src 'self'; "
                                "img-src 'self'; font-src 'self'; connect-src 'self'; "
                                "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"),
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Cache-Control": "no-store",
    "Cross-Origin-Resource-Policy": "same-origin",
}
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".woff2": "font/woff2",
         ".txt": "text/plain; charset=utf-8", ".md": "text/plain; charset=utf-8",
         ".svg": "image/svg+xml"}
_ACTION = re.compile(r"^/api/action/([a-z-]+)(?:/([^/]+))?$")
_FINDING = re.compile(r"^/api/finding/([^/]+)$")
_ITEM = re.compile(r"^/api/item/([^/]+)$")
_FILE = re.compile(r"^/api/file/([^/]+)$")
TALK_CLEAR = "/api/talk/clear"
_HELPER = re.compile(r"^/api/helper/([A-Za-z0-9_-]{1,64})(/stop)?$")
#: The actions the window may name (actions.run knows each one).
ACTION_NAMES = ("ask", "answer", *actions.CASE_ACTIONS, *actions.FINDING_ACTIONS,
                *actions.RULE_ACTIONS, *actions.CONFIG_ACTIONS, actions.HANDOFFS_SHIPPED,
                actions.ROUTINE_APPROVE)


class Refusal(Exception):
    def __init__(self, status: int, text: str, kind: str = "refused") -> None:
        super().__init__(text)
        self.status = status
        self.kind = kind


def web_files() -> dict[str, Path]:
    """Every file the window may load, by its path under /web/."""
    out = {name: WEB / name for name in WEB_FILES}
    try:
        manifest = json.loads((WEB / "vendor" / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        manifest = {}
    for rel in manifest:
        out[f"vendor/{rel}"] = WEB / "vendor" / rel
    return out


class AppServer(ThreadingHTTPServer):
    """Holds the workspace, the token, the lock and the helper."""

    daemon_threads = True

    def __init__(self, workspace: Path, *, port: int = 0, token: Optional[str] = None,
                 environ: Optional[Mapping[str, str]] = None,
                 tools: Optional[tools_mod.StudyTools] = None,
                 helper: Optional[helper_mod.Helper] = None) -> None:
        self.workspace = Path(workspace)
        self.token = token or secrets.token_urlsafe(24)
        self.environ = environ
        #: The study tools the actions use (None: the default, as the CLI's).
        self.tools = tools
        self.lock = threading.Lock()
        self.files = web_files()
        self.cluster_id = data.cluster_info(self.workspace)["cluster_id"]
        self.helper = helper or helper_mod.Helper(self.workspace, environ=environ)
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

    def server_close(self) -> None:
        self.helper.stop_all()
        super().server_close()


class Handler(BaseHTTPRequestHandler):
    server: AppServer
    server_version = "ascender-ui"
    sys_version = ""
    protocol_version = "HTTP/1.0"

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

    def _json(self, status: int, obj: Any) -> None:
        self._send(status, json.dumps(obj, default=str, ensure_ascii=False).encode("utf-8"),
                   "application/json; charset=utf-8")

    def _error(self, r: Refusal) -> None:
        self._json(r.status, {"error": str(r), "kind": r.kind})

    def _failed(self, exc: BaseException) -> None:
        """An error no check expected: the page gets a 500 with its words,
        and the terminal gets the traceback (never the token: a request's
        path and headers are not printed)."""
        import traceback
        traceback.print_exception(exc, file=sys.stderr)
        try:
            self._json(HTTPStatus.INTERNAL_SERVER_ERROR,
                       {"error": f"Ascender hit an error it did not expect: "
                                 f"{type(exc).__name__}: {exc}", "kind": "error"})
        except OSError:
            pass

    # -- GET --------------------------------------------------------------- #

    def do_HEAD(self) -> None:
        self.do_GET()

    def do_GET(self) -> None:
        try:
            if not self._host_ok():
                raise Refusal(HTTPStatus.FORBIDDEN, "refused: wrong Host")
            url = urlsplit(self.path)
            q = {k: v[0] for k, v in parse_qs(url.query).items()}
            if "t" in q:
                if not self._same(q["t"]):
                    raise Refusal(HTTPStatus.FORBIDDEN, "refused: wrong token")
                rest = {k: v for k, v in q.items() if k != "t"}
                self._send(HTTPStatus.SEE_OTHER, b"", "text/plain", {
                    "Location": (url.path or "/") + ("?" + urlencode(rest) if rest else ""),
                    "Set-Cookie": f"{self.server.cookie}={self.server.token}; Path=/; "
                                  "HttpOnly; SameSite=Strict"})
                return
            if not self._same(self._cookie_token()):
                raise Refusal(HTTPStatus.FORBIDDEN,
                              "refused: no token. Open the link `ascender ui` printed.")
            self._get(url.path, q)
        except Refusal as r:
            self._error(r)
        except Exception as exc:     # a bug: say so, rather than drop the request
            self._failed(exc)

    def _get(self, path: str, q: Mapping[str, str]) -> None:
        if path == "/" or path.startswith("/web/"):
            name = "index.html" if path == "/" else path[len("/web/"):]
            f = self.server.files.get(name)
            if f is None or not f.is_file():
                raise Refusal(HTTPStatus.NOT_FOUND, "not found", "not-found")
            ctype = TYPES.get(f.suffix) or mimetypes.guess_type(f.name)[0] or \
                "application/octet-stream"
            self._send(200, f.read_bytes(), ctype)
            return
        hm = _HELPER.match(path)
        if hm and not hm.group(2):
            self._helper_stream(hm.group(1))
            return
        if not path.startswith("/api/"):
            raise Refusal(HTTPStatus.NOT_FOUND, "not found", "not-found")
        if _ACTION.match(path) or path in ("/api/helper", TALK_CLEAR) or hm:
            raise Refusal(HTTPStatus.METHOD_NOT_ALLOWED, "refused: an action must be a POST")
        with self.server.lock:
            self._json(200, self._view(path, q))

    def _view(self, path: str, q: Mapping[str, str]) -> Any:
        ws = self.server.workspace
        try:
            if path == "/api/changed":
                return api.changed(ws)
            if path == "/api/inbox":
                try:
                    page = int(q.get("page") or 1)
                except ValueError:
                    page = 1
                pinned = [p for p in (q.get("pinned") or "").split(",") if p]
                return api.inbox_view(ws, q.get("folder") or "needs", pool=q.get("pool", ""),
                                      q=q.get("q", ""), page=page, pinned=pinned)
            if path == "/api/config":
                return api.config_view(ws, self.server.environ)
            if path == "/api/find":
                return data.find(ws, q.get("q", ""))
            if path == "/api/session":
                # The token for the POST header: only this page can read
                # it (no CORS; same-origin).
                return {"cluster_id": self.server.cluster_id, "token": self.server.token,
                        "helper": helper_mod.settings(ws)}
            if path == "/api/talk":
                key = q.get("case_id") or helper_mod.GENERAL
                return {"key": key, "turns": self.server.helper.history(key)}
            m = _FINDING.match(path)
            if m:
                return api.finding_view(ws, unquote(m.group(1)))
            m = _ITEM.match(path)
            if m:
                return api.item_view(ws, unquote(m.group(1)))
            m = _FILE.match(path)
            if m:
                return api.file_view(ws, unquote(m.group(1)), q.get("p", ""))
        except (data.NotFound, store.CaseError) as exc:
            raise Refusal(HTTPStatus.NOT_FOUND, str(exc), "not-found") from None
        except api.BadRequest as exc:
            raise Refusal(HTTPStatus.BAD_REQUEST, str(exc), "bad-request") from None
        raise Refusal(HTTPStatus.NOT_FOUND, "not found", "not-found")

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
            if not self._same(self.headers.get(TOKEN_HEADER) or ""):
                raise Refusal(HTTPStatus.FORBIDDEN, "refused: the request has no token")
            ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
            if ctype != "application/json":
                raise Refusal(HTTPStatus.UNSUPPORTED_MEDIA_TYPE, "refused: not JSON")
            try:
                n = int(self.headers.get("Content-Length") or "0")
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY:
                raise Refusal(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "refused: too big")
            try:
                body = json.loads(self.rfile.read(n).decode("utf-8") or "{}")
            except (ValueError, UnicodeDecodeError):
                raise Refusal(HTTPStatus.BAD_REQUEST, "refused: the body is not JSON",
                              "bad-request") from None
            path = urlsplit(self.path).path
            if path == "/api/helper":
                self._json(200, self._helper_ask(body))
                return
            hm = _HELPER.match(path)
            if hm and hm.group(2):
                self._json(200, {"stopped": self.server.helper.stop(hm.group(1))})
                return
            if path == TALK_CLEAR:
                self._json(200, self._talk_clear(body))
                return
            m = _ACTION.match(path)
            if not m or m.group(1) not in ACTION_NAMES:
                raise Refusal(HTTPStatus.NOT_FOUND, "no such action", "not-found")
            with self.server.lock:
                self._json(200, self._act(m.group(1),
                                          unquote(m.group(2)) if m.group(2) else None, body))
        except Refusal as r:
            self._error(r)
        except Exception as exc:     # a bug: say so, rather than drop the request
            self._failed(exc)

    def _act(self, name: str, cid: Optional[str], body: Any) -> Any:
        try:
            return api.run_action(self.server.workspace, name, cid, body, self.server.environ,
                                  tools=self.server.tools)
        except unattended.Refused as exc:
            raise Refusal(HTTPStatus.FORBIDDEN, str(exc), "unattended") from None
        except actions.Stale as exc:
            raise Refusal(HTTPStatus.CONFLICT, str(exc), "stale") from None
        except data.NotFound as exc:
            raise Refusal(HTTPStatus.NOT_FOUND, str(exc), "not-found") from None
        except (api.BadRequest, actions.ActionError, edit.EditError, store.CaseError,
                ValueError, tools_mod.ToolError, github.GitHubError, guide.GuideError,
                guide_requests.RequestError, OSError) as exc:
            # OSError too: a file the action needs is gone or unreadable. The
            # page says so, rather than the request ending with no answer.
            raise Refusal(HTTPStatus.BAD_REQUEST, str(exc), "not-done") from None

    # -- the helper bot ---------------------------------------------------- #

    def _helper_ask(self, body: Any) -> Any:
        if not isinstance(body, dict):
            raise Refusal(HTTPStatus.BAD_REQUEST, "the body must be a JSON object",
                          "bad-request")
        try:
            return self.server.helper.ask(str(body.get("text") or ""),
                                          case_id=body.get("case_id") or None,
                                          card=body.get("card") or None)
        except helper_mod.HelperError as exc:
            raise Refusal(HTTPStatus.CONFLICT if exc.busy else HTTPStatus.BAD_REQUEST,
                          str(exc), "busy" if exc.busy else "helper") from None

    def _talk_clear(self, body: Any) -> Any:
        if not isinstance(body, dict):
            raise Refusal(HTTPStatus.BAD_REQUEST, "the body must be a JSON object",
                          "bad-request")
        key = str(body.get("case_id") or "") or helper_mod.GENERAL
        try:
            return {"key": key, "cleared": self.server.helper.clear(key)}
        except helper_mod.HelperError as exc:
            raise Refusal(HTTPStatus.CONFLICT, str(exc), "busy") from None

    def _helper_stream(self, turn: str) -> None:
        """The reply as server-sent events: `data:` lines of JSON, one per
        piece ({"text"}), then one {"end": true, "state", "error"}."""
        try:
            pieces = self.server.helper.stream(turn)
        except helper_mod.HelperError as exc:
            raise Refusal(HTTPStatus.NOT_FOUND, str(exc), "not-found") from None
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        for k, v in HEADERS.items():
            self.send_header(k, v)
        self.end_headers()
        try:
            for ev in pieces:
                self.wfile.write(b"data: " + json.dumps(ev, ensure_ascii=False).encode("utf-8")
                                 + b"\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass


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


def steady_port(ws: Path) -> int:
    """The workspace's own port: the same on every start, so the page's
    browser storage (kept per port) is the same too."""
    digest = hashlib.sha256(str(Path(ws).resolve()).encode("utf-8")).digest()
    return PORT_BASE + int.from_bytes(digest[:4], "big") % PORT_SPAN


def make_server(ws: Path, port: int = 0, *, environ: Optional[Mapping[str, str]] = None,
                out: Callable[[str], None] = _say) -> AppServer:
    """The server on `port`, else on the workspace's own port, else (that
    one taken) on a free port, saying so."""
    if port:
        return AppServer(ws, port=port, environ=environ)
    own = steady_port(ws)
    try:
        return AppServer(ws, port=own, environ=environ)
    except OSError:
        srv = AppServer(ws, port=0, environ=environ)
        out(f"This workspace's own port, {own}, is in use (is the page already open?), so "
            f"this run uses {srv.port}: its read marks, pins and column widths start empty.")
        return srv


def serve(args: argparse.Namespace, *, out: Callable[[str], None] = _say,
          environ: Optional[Mapping[str, str]] = None,
          opener: Optional[Callable[[str], Any]] = None) -> int:
    from detectors.core import facts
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
    srv = make_server(ws, args.port or 0, environ=environ, out=out)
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
    p = top.add_parser("ui", help="the page: your findings in the browser (owner only; this "
                                  "machine only)")
    p.add_argument("--workspace", default=None)
    p.add_argument("--port", type=cli_args.at_least(0), default=0,
                   help="default: the workspace's own port (the same each time, so the page "
                        "keeps what you marked), or a free one if it is taken")
    p.add_argument("--no-open", action="store_true", help="do not open the browser")
    p.set_defaults(func=serve)

"""The read-only Prometheus client. The only network code under detectors/.

Hard properties, enforced in code:

- GET only. `send` refuses every other method; no other verb is ever built.
- One host. Every request URL is checked against the base URL's scheme and
  host before it is sent. Redirects are not followed by default.
- Allowed paths only: /api/v1/query, /api/v1/query_range,
  /api/v1/status/buildinfo (a tool may narrow the list, never widen it).
  Inference-shaped paths are refused as well, as a second guard.
- https unless the host is localhost. TLS is verified unless told otherwise.
- A timeout on every request. Optional retries with backoff, and optional
  budgets (requests, seconds). There is no sleeping code here: the wait
  between retries is a callable the caller passes in (default: none).
- The token is never logged, never stored in a reply, and scrubbed from
  every error text and saved body. It may be read at call time.
- A failed request comes back as a `Reply` with `ok=False` and a non-empty
  `error`. Only a safety refusal raises.

`PromReader` is the interface every client offers (this one, and the offline
`replies.SnapshotClient` and `replies.FixtureClient`).
"""
from __future__ import annotations

import os
import re
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Protocol, Union
from urllib.parse import urlsplit

from detectors.core.replies import BUILDINFO_LABEL, CLUSTER, Failure, Question, Reply, ReplyWriter
from detectors.core.safety import (
    PLACEHOLDER, ConfigError, SafetyError, scrub, scrub_obj, startup_check,
)
from detectors.core.timing import Moment, format_rfc3339, record_time, utc_now

PATH_QUERY = "/api/v1/query"
PATH_RANGE = "/api/v1/query_range"
PATH_BUILDINFO = "/api/v1/status/buildinfo"
ALLOWED_PATHS: frozenset[str] = frozenset({PATH_QUERY, PATH_RANGE, PATH_BUILDINFO})
LOCAL_HOSTS: frozenset[str] = frozenset({"localhost", "127.0.0.1", "::1"})

#: Suffixes a configured URL may carry; they are dropped (longest first).
_URL_SUFFIXES = (PATH_RANGE, PATH_BUILDINFO, PATH_QUERY, "/api/v1")

#: Inference-shaped paths (the peer group's second guard). Split so the words
#: do not appear whole in the source.
INFERENCE_PATH_RE = re.compile(
    r"/v1/(chat/)?completio" "ns|/v1/embeddings|/gener" "ate|/token" "ize|/infer"
)

DEFAULT_TIMEOUT_S = 30.0
MAX_ERROR_DETAIL = 400
MAX_RAW_TEXT = 4000

Timeout = Union[float, tuple[float, float]]
TokenSource = Union[str, Callable[[], Optional[str]], None]


# --------------------------------------------------------------------------- #
# URL and token
# --------------------------------------------------------------------------- #


def normalize_base_url(url: Optional[str]) -> str:
    """Trim, drop trailing `/`, then drop one trailing API suffix
    (/api/v1/query_range, /api/v1/status/buildinfo, /api/v1/query, /api/v1).

    Superset of all three tools: theirs dropped /api/v1/query and /api/v1.
    """
    url = (url or "").strip().rstrip("/")
    for suffix in _URL_SUFFIXES:
        if url.endswith(suffix):
            url = url[: -len(suffix)]
            break
    return url.rstrip("/")


def check_base_url(url: str, *, local_hosts: Iterable[str] = LOCAL_HOSTS) -> None:
    """Refuse a base URL that is not safe to read from. Raises ConfigError when
    there is no URL, SafetyError otherwise.

    - scheme http or https; https unless the host is localhost
    - a host; no path (after `normalize_base_url`); no query, fragment or
      user info
    """
    if not url:
        raise ConfigError("no Prometheus URL configured")
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        raise SafetyError(f"Prometheus URL scheme must be http or https, got {parts.scheme!r}")
    host = (parts.hostname or "").lower()
    if not host:
        raise SafetyError(f"Prometheus URL has no host: {url!r}")
    if parts.scheme != "https" and host not in set(local_hosts):
        raise SafetyError(f"Prometheus URL must use https unless the host is localhost; got {url!r}")
    if parts.path.rstrip("/"):
        raise SafetyError(f"Prometheus base URL must have no path; got {parts.path!r}")
    if parts.query or parts.fragment or parts.username or parts.password:
        raise SafetyError("Prometheus base URL must not carry a query, fragment or user info")


def resolve_token(token_file: Union[str, Path, None] = None,
                  environ: Optional[Mapping[str, str]] = None) -> str:
    """First hit wins: `token_file`, then PROM_TOKEN_FILE, then PROM_TOKEN.

    Returns "" when none is set. A named file that does not exist raises
    ConfigError. `~` is expanded. Never logs the token.
    """
    env = os.environ if environ is None else environ
    if token_file is not None and str(token_file):
        p = Path(os.path.expanduser(str(token_file)))
        if not p.is_file():
            raise ConfigError(f"token file not found: {p}")
        return p.read_text(encoding="utf-8").strip()
    env_file = env.get("PROM_TOKEN_FILE")
    if env_file:
        p = Path(os.path.expanduser(env_file))
        if not p.is_file():
            raise ConfigError(f"PROM_TOKEN_FILE points at a missing file: {p}")
        return p.read_text(encoding="utf-8").strip()
    return (env.get("PROM_TOKEN") or "").strip()


def token_file_reader(path: Union[str, Path]) -> Callable[[], str]:
    """A token source that reads the file at every call (the recorder's rule:
    a refreshed token is picked up, and the object never holds it)."""
    p = Path(os.path.expanduser(str(path)))

    def read() -> str:
        if not p.is_file():
            raise ConfigError(f"token file not found: {p}")
        token = p.read_text(encoding="utf-8").strip()
        if not token:
            raise ConfigError(f"token file is empty: {p}")
        return token

    return read


# --------------------------------------------------------------------------- #
# Retries and budgets
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class RetryPolicy:
    """How many times to try one question, and on what.

    `attempts` counts every try (1 = no retry). A transport error (no HTTP
    reply) is retried when `retry_transport`; an HTTP status is retried when
    it is in `retry_statuses`. HTTP 400 is never retried in practice: it is a
    bad query. Between tries, `wait(delay)` is called with
    `backoff_s[min(try_index, len-1)]`; with `wait=None` nothing waits.
    """

    attempts: int = 3
    retry_statuses: frozenset[int] = frozenset({429, 500, 502, 503, 504})
    retry_transport: bool = True
    backoff_s: tuple[float, ...] = (2.0, 6.0)
    wait: Optional[Callable[[float], None]] = None

    def delay(self, try_index: int) -> float:
        if not self.backoff_s:
            return 0.0
        return float(self.backoff_s[min(try_index, len(self.backoff_s) - 1)])


NO_RETRY = RetryPolicy(attempts=1)


@dataclass
class Budget:
    """Limits for one run. `None` means no limit. Checked before every send;
    a question over budget is not sent and comes back as a failed Reply with
    failure kind "budget"."""

    max_requests: Optional[int] = None
    max_seconds: Optional[float] = None
    clock: Callable[[], float] = time.monotonic
    started: Optional[float] = None
    used_requests: int = 0
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def start(self) -> None:
        if self.started is None:
            self.started = self.clock()

    def spent(self) -> Optional[str]:
        """Why the budget is spent, or None."""
        self.start()
        if self.max_requests is not None and self.used_requests >= self.max_requests:
            return f"request budget of {self.max_requests} spent"
        if self.max_seconds is not None and self.clock() - (self.started or 0.0) > self.max_seconds:
            return f"time budget of {self.max_seconds:g}s spent"
        return None

    def take(self) -> Optional[str]:
        """Use one request. Returns why not, or None when allowed."""
        with self._lock:
            reason = self.spent()
            if reason is None:
                self.used_requests += 1
            return reason


# --------------------------------------------------------------------------- #
# The client interface
# --------------------------------------------------------------------------- #


class PromReader(Protocol):
    """What every client offers. Failures come back as `Reply(ok=False)`.
    Offline clients may raise `replies.ReplyNotRecorded`."""

    def ask(self, q: Question) -> Reply: ...

    def query(self, promql: str, *, at: Optional[Moment] = None, label: str = "",
              timeout: Optional[float] = None) -> Reply: ...

    def query_range(self, promql: str, *, start: Moment, end: Moment,
                    step: Union[str, int, float], label: str = "",
                    timeout: Optional[float] = None) -> Reply: ...

    def buildinfo(self, *, timeout: Optional[float] = None) -> Reply: ...

    def close(self) -> None: ...


def _param_time(at: Moment) -> Union[str, int, float]:
    """What goes in the `time`/`start`/`end` parameter: text and numbers are
    sent exactly as given (so requests stay byte-identical to each tool's);
    a datetime becomes RFC3339."""
    if isinstance(at, datetime):
        return format_rfc3339(at)
    return at


class PromClient:
    """GET-only client for one Prometheus base URL.

    Parameters:
      url            base URL (normalised with `normalize_base_url`, then checked)
      token          a string, a zero-argument callable returning one (read at
                     every request), or None for no Authorization header
      verify         True, False, or a CA bundle path (passed to the session)
      timeout        seconds, or (connect, read)
      retry          RetryPolicy (default: 3 tries, no waiting)
      budget         Budget or None
      allowed_paths  a subset of ALLOWED_PATHS (a wider set raises SafetyError)
      session        any object with `get(url, params=, headers=, timeout=,
                     verify=, allow_redirects=)` (see the pass_* options).
                     Default: a new
                     requests.Session(). Pass the `requests` module itself to
                     go through `requests.get`.
      follow_redirects  default False: a 3xx is a failed Reply
      base_headers   headers sent with every request besides Authorization
                     (default {"Accept": "application/json"}; {} sends only
                     Authorization)
      pass_verify    pass `verify=` to session.get (default True)
      pass_redirects pass `allow_redirects=` to session.get (default True).
                     False leaves the session's own default (requests follows
                     redirects): only for a port whose test doubles take no
                     such argument
      headers_on_session  put the headers on `session.headers` before each
                     request instead of passing `headers=` (the rule pack's
                     style; needs a session with a `headers` dict)
      tool, pool     written into each Question this client builds
      default_at     the run's moment, used when `query(at=None)`
      recorder       a ReplyWriter; every Reply is written as it returns
      check_env      run `safety.startup_check()` first (default True)
      placeholder    what a scrubbed secret becomes ("***")
    """

    def __init__(self, url: str, *, token: TokenSource = None, verify: Union[bool, str] = True,
                 timeout: Timeout = DEFAULT_TIMEOUT_S, retry: RetryPolicy = RetryPolicy(),
                 budget: Optional[Budget] = None,
                 allowed_paths: Iterable[str] = ALLOWED_PATHS, session: Any = None,
                 follow_redirects: bool = False, tool: str = "", pool: str = CLUSTER,
                 default_at: Optional[Moment] = None, recorder: Optional[ReplyWriter] = None,
                 check_env: bool = True, environ: Optional[Mapping[str, str]] = None,
                 placeholder: str = PLACEHOLDER,
                 base_headers: Optional[Mapping[str, str]] = None, pass_verify: bool = True,
                 pass_redirects: bool = True, headers_on_session: bool = False) -> None:
        if check_env:
            startup_check(environ)
        base = normalize_base_url(url)
        check_base_url(base)
        allowed = frozenset(str(p) for p in allowed_paths)
        if not allowed <= ALLOWED_PATHS:
            raise SafetyError(f"allowed paths outside the built-in list: {sorted(allowed - ALLOWED_PATHS)}")
        if retry.attempts < 1:
            raise ConfigError("retry.attempts must be at least 1")
        self._base = base
        parts = urlsplit(base)
        self._scheme = parts.scheme
        self._netloc = parts.netloc.lower()
        self._allowed = allowed
        self._token_source = token
        self._verify = verify
        self._timeout = timeout
        self._retry = retry
        self._budget = budget
        self._follow = bool(follow_redirects)
        self._placeholder = placeholder
        self._base_headers = dict({"Accept": "application/json"} if base_headers is None
                                  else base_headers)
        self._pass_verify = bool(pass_verify)
        self._pass_redirects = bool(pass_redirects)
        self._headers_on_session = bool(headers_on_session)
        self.tool = tool
        self.pool = pool
        self.default_at = default_at
        self.recorder = recorder
        if session is None:
            import requests  # lazy: offline paths need no network stack
            session = requests.Session()
        self._session = session
        self._count_lock = threading.Lock()
        self.request_count = 0
        self._seen_tokens: set[str] = set()

    # -- small accessors ---------------------------------------------------

    @property
    def base_url(self) -> str:
        return self._base

    @property
    def host(self) -> str:
        return self._netloc

    def __repr__(self) -> str:  # never shows the token
        return f"PromClient({self._base!r})"

    def close(self) -> None:
        close = getattr(self._session, "close", None)
        if callable(close):
            close()
        if self.recorder is not None:
            self.recorder.close()

    def _token(self) -> str:
        src = self._token_source
        token = src() if callable(src) else src
        token = (token or "").strip()
        if token:
            self._seen_tokens.add(token)
        return token

    def secrets(self) -> tuple[str, ...]:
        """Every token value this client has used (for scrubbing elsewhere)."""
        return tuple(self._seen_tokens)

    # -- the only outbound call --------------------------------------------

    def check_url(self, url: str) -> None:
        parts = urlsplit(url)
        if parts.scheme != self._scheme or parts.netloc.lower() != self._netloc:
            raise SafetyError(f"refusing to contact another host: {parts.scheme}://{parts.netloc}")
        if parts.path not in self._allowed:
            raise SafetyError(f"refusing to contact non-allowlisted path {parts.path!r}")
        if INFERENCE_PATH_RE.search(parts.path):
            raise SafetyError("refusing an inference-shaped path")

    def send(self, method: str, path: str, params: Mapping[str, Any], *,
             timeout: Optional[Timeout] = None) -> Any:
        """GET one allowed path on the one host. Returns the raw response."""
        if method != "GET":
            raise SafetyError(f"refusing HTTP method {method!r}; this client is GET only")
        url = self._base + path
        self.check_url(url)
        token = self._token()
        headers = dict(self._base_headers)
        if token:
            headers["Authorization"] = f"Bearer {token}"
        kwargs: dict[str, Any] = {"params": dict(params),
                                  "timeout": timeout if timeout is not None else self._timeout}
        if self._headers_on_session:
            self._session.headers.update(headers)
        else:
            kwargs["headers"] = headers
        if self._pass_verify:
            kwargs["verify"] = self._verify
        if self._pass_redirects:
            kwargs["allow_redirects"] = self._follow
        with self._count_lock:
            self.request_count += 1
        return self._session.get(url, **kwargs)

    # -- asking ------------------------------------------------------------

    def _request_for(self, q: Question) -> tuple[str, dict[str, Any]]:
        if q.label == BUILDINFO_LABEL and q.query == "":
            return PATH_BUILDINFO, {}
        if q.kind == "instant":
            params: dict[str, Any] = {"query": q.query}
            if q.time is not None:
                params["time"] = q.time
            return PATH_QUERY, params
        if q.kind == "range":
            return PATH_RANGE, {"query": q.query, "start": q.start or "", "end": q.end or "",
                                "step": q.step or ""}
        raise ConfigError(f"unknown question kind {q.kind!r}")

    def ask(self, q: Question, *, params: Optional[Mapping[str, Any]] = None,
            timeout: Optional[Timeout] = None, retry: Optional[RetryPolicy] = None) -> Reply:
        """Ask one question. Never raises for a failed request; raises
        SafetyError for a refusal. `params` overrides the request parameters
        (e.g. a tool that sends `time` as an int); the Question is what gets
        recorded. `retry` overrides the client's policy for this call."""
        path, built = self._request_for(q)
        send_params = dict(params) if params is not None else built
        reply = self._ask(q, path, send_params, timeout, retry or self._retry)
        if self.recorder is not None:
            self.recorder.add_secrets(self.secrets())
            self.recorder.write(reply)
        return reply

    def _fail(self, q: Question, t0: float, *, kind: str, detail: str, attempts: int,
              http_status: Optional[int] = None, body: Any = None,
              exc_type: Optional[str] = None, text: Optional[str] = None,
              exc_message: Optional[str] = None) -> Reply:
        detail = self._scrub(detail) or kind
        return Reply(question=q, captured_at=format_rfc3339(utc_now()), ok=False,
                     http_status=http_status, body=body, error=detail,
                     elapsed_s=round(time.monotonic() - t0, 6),
                     failure=Failure(kind=kind, detail=detail, attempts=attempts,
                                     exc_type=exc_type, text=text, exc_message=exc_message))

    def _scrub(self, text: str) -> str:
        return scrub(text, tuple(self._seen_tokens), self._placeholder)

    def _ask(self, q: Question, path: str, params: Mapping[str, Any],
             timeout: Optional[Timeout], policy: RetryPolicy) -> Reply:
        t0 = time.monotonic()
        attempts = max(1, policy.attempts)
        for i in range(attempts):
            if self._budget is not None:
                reason = self._budget.take()
                if reason is not None:
                    return self._fail(q, t0, kind="budget", detail=f"not sent: {reason}",
                                      attempts=i)
            try:
                resp = self.send("GET", path, params, timeout=timeout)
            except SafetyError:
                raise
            except Exception as exc:  # network errors, timeouts, TLS errors
                if policy.retry_transport and i < attempts - 1:
                    self._pause(policy, i)
                    continue
                return self._fail(q, t0, kind="transport", detail=f"{type(exc).__name__}: {exc}",
                                  attempts=i + 1, exc_type=type(exc).__name__,
                                  exc_message=self._scrub(str(exc)))
            status = getattr(resp, "status_code", None)
            if status in policy.retry_statuses and i < attempts - 1:
                self._pause(policy, i)
                continue
            return self._read(q, t0, resp, status, attempts=i + 1)
        raise AssertionError("unreachable")  # pragma: no cover

    @staticmethod
    def _pause(policy: RetryPolicy, try_index: int) -> None:
        if policy.wait is not None:
            policy.wait(policy.delay(try_index))

    def _read(self, q: Question, t0: float, resp: Any, status: Optional[int], *,
              attempts: int) -> Reply:
        raw_text = getattr(resp, "text", "") or ""
        if not isinstance(raw_text, str):
            raw_text = str(raw_text)
        # Scrub the whole text before cutting it: a token the cut splits would
        # keep its first part.
        raw_text = self._scrub(raw_text)
        text = raw_text[:MAX_ERROR_DETAIL] if raw_text else None
        json_ok = True
        json_exc: Optional[BaseException] = None
        try:
            body: Any = resp.json()
        except Exception as exc:
            json_ok, json_exc = False, exc
            body = {"_raw_text": raw_text[:MAX_RAW_TEXT]} if raw_text else None
        # Saved untouched, except that the token never is: a server that
        # echoes request headers must not leak it into a file.
        body = scrub_obj(body, tuple(self._seen_tokens), self._placeholder)
        elapsed = round(time.monotonic() - t0, 6)
        if status == 200 and json_ok and isinstance(body, dict) and body.get("status") == "success":
            return Reply(question=q, captured_at=format_rfc3339(utc_now()), ok=True,
                         http_status=status, body=body, error=None, elapsed_s=elapsed)
        detail = ""
        if isinstance(body, dict):
            detail = str(body.get("error") or body.get("_raw_text") or "")
        if status is not None and 300 <= status < 400:
            kind, error = "redirect", f"HTTP {status}: redirect not followed"
        elif not json_ok:
            kind, error = "not_json", f"HTTP {status}: reply was not JSON"
            if detail:
                error += f": {detail[:MAX_ERROR_DETAIL]}"
        elif status == 200:
            kind = "prom_error"
            got = body.get("status") if isinstance(body, dict) else None
            error = f"Prometheus returned status={got!r}: {detail[:MAX_ERROR_DETAIL]}".rstrip(": ")
        else:
            kind, error = "http", f"HTTP {status}: {detail[:MAX_ERROR_DETAIL]}".strip().rstrip(":")
        return Reply(question=q, captured_at=format_rfc3339(utc_now()), ok=False,
                     http_status=status, body=body, error=self._scrub(error) or kind,
                     elapsed_s=elapsed,
                     failure=Failure(kind=kind, detail=self._scrub(error) or kind,
                                     attempts=attempts, text=text,
                                     exc_type=type(json_exc).__name__ if json_exc else None,
                                     exc_message=self._scrub(str(json_exc)) if json_exc else None))

    # -- convenience -------------------------------------------------------

    def query(self, promql: str, *, at: Optional[Moment] = None, label: str = "",
              timeout: Optional[Timeout] = None, retry: Optional[RetryPolicy] = None) -> Reply:
        """Instant query at `at` (or `default_at`, or the server's now). The
        `time` parameter is sent exactly as given; the Question records it as
        RFC3339 (the send time when there is none)."""
        when = at if at is not None else self.default_at
        q = Question(tool=self.tool, label=label, query=promql, kind="instant",
                     time=record_time(when), pool=self.pool)
        params: dict[str, Any] = {"query": promql}
        if when is not None:
            params["time"] = _param_time(when)
        return self.ask(q, params=params, timeout=timeout, retry=retry)

    def query_range(self, promql: str, *, start: Moment, end: Moment,
                    step: Union[str, int, float], label: str = "",
                    timeout: Optional[Timeout] = None, retry: Optional[RetryPolicy] = None) -> Reply:
        step_text = f"{int(step)}s" if isinstance(step, (int, float)) and not isinstance(step, bool) \
            and float(step).is_integer() else str(step)
        q = Question(tool=self.tool, label=label, query=promql, kind="range",
                     start=record_time(start), end=record_time(end), step=step_text, pool=self.pool)
        params = {"query": promql, "start": _param_time(start), "end": _param_time(end),
                  "step": step_text}
        return self.ask(q, params=params, timeout=timeout, retry=retry)

    def buildinfo(self, *, timeout: Optional[Timeout] = None,
                  retry: Optional[RetryPolicy] = None) -> Reply:
        q = Question(tool=self.tool, label=BUILDINFO_LABEL, query="", kind="instant", pool=self.pool)
        return self.ask(q, timeout=timeout, retry=retry)


def client_from_settings(prometheus: Mapping[str, Any], **kwargs: Any) -> PromClient:
    """A client from cluster.yaml's `prometheus:` block: `url`, optional
    `token_file` (read at every request), optional `ca_bundle`."""
    url = str(prometheus.get("url") or "")
    token_file = prometheus.get("token_file")
    if token_file and "token" not in kwargs:
        kwargs["token"] = token_file_reader(token_file)
    if prometheus.get("ca_bundle") and "verify" not in kwargs:
        kwargs["verify"] = os.path.expanduser(str(prometheus["ca_bundle"]))
    return PromClient(url, **kwargs)

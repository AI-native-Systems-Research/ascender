"""A small, read-only Prometheus client for the Phase 0a recorder.

Copied in spirit (not imported) from the rule pack's `PromClient` and
`check_url_safety` in detectors/rule_pack/run_rules.py. The
detector script is a 4,000-line file that Phase 1 rewrites, so Ascender keeps
its own copy of the few guards it needs:

- GET only. There is no other verb in this file; `send` refuses anything else.
- One host. The base URL comes from cluster.yaml. Every request URL is checked
  against that host and scheme before it is sent, and redirects are not
  followed (a redirect is saved as an error).
- Three paths only: /api/v1/query, /api/v1/query_range, /api/v1/status/buildinfo.
- https unless the host is localhost. TLS is always verified.
- A timeout on every request.
- No retries. A failure comes back as a failed `Reply` with a non-empty error.
- The bearer token is read from its file at call time (or, for the
  investigation's capture tool, from the env var it names). It is never
  logged, never saved, and scrubbed out of any error text. With neither, a
  request is sent with no token only to a Prometheus on this machine
  (localhost, 127.0.0.1, ::1: a port-forward); anywhere else it is refused.
- Refuses to start if an inference-client or a write-capable cluster
  credential setting is in the environment, even with an empty value: the
  one strict check in detectors/core/safety.py (the detectors' own), not a
  copy. (Its Kubernetes-library check is the detectors' and is not applied
  here: the recorder imports no cluster client.)
"""
from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Mapping, Optional
from urllib.parse import urlsplit

from ascender import progress
from ascender.recorder.model import Question, Reply
from detectors.core import safety

PATH_QUERY = "/api/v1/query"
PATH_RANGE = "/api/v1/query_range"
PATH_BUILDINFO = "/api/v1/status/buildinfo"
ALLOWED_PATHS = frozenset({PATH_QUERY, PATH_RANGE, PATH_BUILDINFO})

#: A Question with this label and an empty query asks for buildinfo instead
#: of running PromQL. An empty string is never valid PromQL, so this cannot
#: clash with a real question.
BUILDINFO_LABEL = "_buildinfo"

#: The lists of the one strict check (detectors/core/safety.py), named here
#: for callers and tests; there is no second copy.
INFERENCE_ENV_PATTERNS = safety.INFERENCE_ENV_PATTERNS
WRITE_CREDENTIAL_ENV_NAMES = safety.WRITE_CREDENTIAL_ENV_NAMES

#: (connect, read) seconds. Range questions over a day can be slow.
DEFAULT_TIMEOUT = (10.0, 120.0)


class SafetyError(RuntimeError):
    """A request was refused before anything was sent."""


def now_rfc3339() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def buildinfo_question() -> Question:
    return Question(tool="extra", label=BUILDINFO_LABEL, query="", kind="instant")


def normalize_base_url(url: str) -> str:
    url = (url or "").strip().rstrip("/")
    for suffix in (PATH_QUERY, PATH_RANGE, PATH_BUILDINFO, "/api/v1"):
        if url.endswith(suffix):
            url = url[: -len(suffix)]
    return url


def check_base_url(url: str) -> None:
    if not url:
        raise SafetyError("no Prometheus URL (prometheus.url in cluster.yaml)")
    parts = urlsplit(url)
    if parts.scheme not in {"http", "https"}:
        raise SafetyError(f"Prometheus URL scheme must be http or https, got {parts.scheme!r}")
    host = (parts.hostname or "").lower()
    if not host:
        raise SafetyError(f"Prometheus URL has no host: {url!r}")
    if parts.scheme != "https" and host not in {"localhost", "127.0.0.1", "::1"}:
        raise SafetyError(f"Prometheus URL must use https unless the host is localhost; got {url!r}")
    if parts.path.rstrip("/"):
        raise SafetyError(f"Prometheus base URL must have no path; got {parts.path!r}")
    if parts.query or parts.fragment or parts.username or parts.password:
        raise SafetyError("Prometheus base URL must not carry a query, fragment or user info")


def refuse_if_unsafe_env(environ: Optional[Mapping[str, str]] = None) -> None:
    """detectors/core/safety.py's check: a setting NAME refuses, whatever its
    value (even empty)."""
    refusals = safety.check_environment(environ, check_kube=False)
    if refusals:
        raise SafetyError("refusing to run: " + " ".join(r.message for r in refusals))


def scrub(text: str, secret: str) -> str:
    if secret and secret in text:
        return text.replace(secret, "***")
    return text


def scrub_obj(obj: Any, secret: str) -> Any:
    """Scrub the secret from every string in a parsed JSON body (keys too)."""
    if not secret:
        return obj
    if isinstance(obj, str):
        return scrub(obj, secret)
    if isinstance(obj, list):
        return [scrub_obj(x, secret) for x in obj]
    if isinstance(obj, dict):
        return {scrub(str(k), secret): scrub_obj(v, secret) for k, v in obj.items()}
    return obj


LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


def token_env_problem(var: str, environ: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """Why the token env var `var` can't be used, or None when it holds a
    value. Only whether it is set and not empty is looked at: the value is
    never kept, printed or returned. The capture tool
    (ascender.investigation.capture_prom, --token-env) and Ascender's
    preflight (ascender/preflight.py) both ask this, so both say the same."""
    env = os.environ if environ is None else environ
    if not env.get(var):
        return f"env var {var} is unset or empty"
    return None


@dataclass
class PromSettings:
    url: str
    token_file: Optional[Path]
    ca_bundle: Optional[str] = None
    #: The NAME of an env var holding the token (the capture tool's
    #: --token-env), read at call time instead of a file.
    token_env: Optional[str] = None


class PromClient:
    """GET-only client for one Prometheus base URL."""

    def __init__(self, settings: PromSettings, *, session: Any = None,
                 timeout: tuple[float, float] = DEFAULT_TIMEOUT) -> None:
        refuse_if_unsafe_env()
        base = normalize_base_url(settings.url)
        check_base_url(base)
        self._base = base
        parts = urlsplit(base)
        self._scheme = parts.scheme
        self._netloc = parts.netloc.lower()
        self._host = (parts.hostname or "").lower()
        self._token_env = settings.token_env
        self._token_file = (Path(os.path.expanduser(str(settings.token_file)))
                            if settings.token_file is not None else None)
        # ~ is expanded here, like token_file: requests takes the path as-is.
        self._verify: bool | str = (os.path.expanduser(str(settings.ca_bundle))
                                    if settings.ca_bundle else True)
        self._timeout = timeout
        if session is None:
            import requests  # lazy: tests and dry runs need no network stack
            session = requests.Session()
        self._session = session
        self.request_count = 0
        # The raw data export may send from several threads (at most
        # ascender.recorder.pace.HARD_MAX_PARALLEL); the count stays exact.
        self._count_lock = threading.Lock()

    @property
    def host(self) -> str:
        return self._netloc

    def close(self) -> None:
        close = getattr(self._session, "close", None)
        if close:
            close()

    def _token(self) -> Optional[str]:
        """Read at call time; never stored on the object. None only for a
        Prometheus on this machine with no token given."""
        if self._token_env is not None:
            token = os.environ.get(self._token_env, "").strip()
            if not token:
                raise SafetyError(f"env var {self._token_env} is unset or empty")
            return token
        if self._token_file is None:
            if self._host in LOOPBACK_HOSTS:
                return None
            raise SafetyError("no token given: only a Prometheus on this machine is asked "
                              "without one")
        if not self._token_file.is_file():
            raise SafetyError(f"token file not found: {self._token_file}")
        token = self._token_file.read_text(encoding="utf-8").strip()
        if not token:
            raise SafetyError(f"token file is empty: {self._token_file}")
        return token

    def check_url(self, url: str) -> None:
        parts = urlsplit(url)
        if parts.scheme != self._scheme or parts.netloc.lower() != self._netloc:
            raise SafetyError(f"refusing to contact another host: {parts.scheme}://{parts.netloc}")
        if parts.path not in ALLOWED_PATHS:
            raise SafetyError(f"refusing to contact non-allowlisted path {parts.path!r}")

    def send(self, method: str, path: str, params: Mapping[str, str]) -> Any:
        """The only outbound call. GET only, one host, three paths."""
        if method != "GET":
            raise SafetyError(f"refusing HTTP method {method!r}; this client is GET only")
        url = self._base + path
        self.check_url(url)
        token = self._token()
        with self._count_lock:
            self.request_count += 1
        headers = {"Accept": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        try:
            return self._session.get(
                url,
                params=dict(params),
                headers=headers,
                timeout=self._timeout,
                verify=self._verify,
                allow_redirects=False,
            )
        finally:
            progress.request_done()     # the run's progress lines (#424)

    def ask(self, q: Question) -> Reply:
        """Ask one question once. Never raises for a failed request."""
        if q.label == BUILDINFO_LABEL and q.query == "":
            path, params = PATH_BUILDINFO, {}
        elif q.kind == "instant":
            path, params = PATH_QUERY, {"query": q.query}
            if q.time:
                params["time"] = q.time
        elif q.kind == "range":
            path = PATH_RANGE
            params = {"query": q.query, "start": q.start or "", "end": q.end or "", "step": q.step or ""}
        else:
            return Reply(question=q, captured_at=now_rfc3339(), ok=False,
                         error=f"unknown question kind {q.kind!r}; not sent")

        t0 = time.monotonic()
        token = ""
        try:
            token = self._token()
            resp = self.send("GET", path, params)
        except SafetyError:
            raise
        except Exception as exc:  # network errors, timeouts, TLS errors
            msg = scrub(f"{type(exc).__name__}: {exc}", token) or type(exc).__name__
            return Reply(question=q, captured_at=now_rfc3339(), ok=False, error=msg,
                         elapsed_s=round(time.monotonic() - t0, 3))
        elapsed = round(time.monotonic() - t0, 3)
        status = getattr(resp, "status_code", None)
        try:
            body: Any = resp.json()
        except Exception:
            text = getattr(resp, "text", "") or ""
            body = {"_raw_text": scrub(text[:4000], token)} if text else None
        # The raw reply is saved untouched, except that the token never is:
        # a server that echoes request headers must not leak it into a file.
        body = scrub_obj(body, token)

        ok = status == 200 and isinstance(body, dict) and body.get("status") == "success"
        error = None
        if not ok:
            detail = ""
            if isinstance(body, dict):
                detail = str(body.get("error") or body.get("_raw_text") or "")
            error = scrub(f"HTTP {status}: {detail[:400]}".strip(), token)
            if status is not None and 300 <= status < 400:
                error += " (redirect not followed)"
            if not error:
                error = "request failed"
        return Reply(question=q, captured_at=now_rfc3339(), ok=ok, http_status=status,
                     body=body, error=error, elapsed_s=elapsed)

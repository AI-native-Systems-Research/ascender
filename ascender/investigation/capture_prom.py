#!/usr/bin/env python3
"""Freeze a Prometheus query_range snapshot into a study (references/telemetry.md).

  capture_prom.py --study investigations/<slug> --capture-id <id>
                  (--url URL [--token-env VAR] | --port-forward CTX/NS/SVC[:PORT])
                  --start <rfc3339> --end <rfc3339> [--step 30s]
                  [--queries FILE] [--extra-queries FILE]

Writes <study>/telemetry/<id>/{capture.json, summary.json, prom/<name>.json,
metrics.jsonl}. It only reads Prometheus. In an attended session it still
touches an external system, so the skill runs it only after the owner's go.

Unattended (the flag ASCENDER_UNATTENDED is set; runtime/unattended.py) it
runs only under the owner's standing rule (findings guide design, owner
2026-11-25, "No longer needs you": a read-only capture changes nothing and
costs nothing). ascender/standing_rule.py alone decides whether the rule is
on and covers a capture; this script only asks it, for the workspace whose
runs/ it writes to (_config.runs_root(): the in-process workspace, else
$ASCENDER_WORKSPACE, else the current folder when it is a workspace). Under the rule the study
must lie inside that workspace, and so must the runs dir where a large
capture's bulk is moved: the rule is the owner's for that workspace, not a
pass to write anywhere. capture.json then records the approval
("standing_rule": source standing-rule, the event that turned the rule on).
With the rule off, or no workspace that can be told, it refuses to run at
all, as before: nobody is there to give the go.

Every request goes through the recorder's read-only client
(ascender/recorder/prom.py, PromClient.send): GET only, one host, the
query_range path only, redirects never followed, TLS verified, http only to
localhost, 127.0.0.1 or ::1, and a refusal when the shell holds model-client
or write-capable cluster credentials. The capture keeps its own gates: the
owner's go (the skill asks for it), and unattended only under the standing
rule (above). PyYAML is
used for the query files (F2). The bearer token is read from the named env
var only, at request time; it is never printed, logged, or written, and any
message or response body that could contain it is redacted first. With no
--token-env, a request is sent with no token, and only to this machine (a
port-forward).

Exit codes: 0 captured (empty or failed single queries are recorded, not
fatal); 1 every query failed, port-forward / network setup failed, or
the unattended flag is set and the standing rule does not allow this
capture; 2 bad arguments (including a step over the per-series point limit).
"""
from __future__ import annotations

import argparse
import datetime as dt
import ipaddress
import json
import math
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.parse
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True  # an install inside a target repo must not dirty it (D4)
from ascender.investigation import _config  # noqa: E402
from ascender.investigation import _study  # noqa: E402
from ascender.investigation.runtime import procid, unattended  # noqa: E402
from ascender.recorder import prom as recorder_prom  # noqa: E402
from ascender.investigation._telemetry import (CAPTURE_VERSION, MAX_POINTS_PER_SERIES,  # noqa: E402
                        SIZE_GUARD_BYTES, SUMMARY_VERSION, sha256_file,
                        summarize_query_range)

DEFAULT_QUERIES = HERE.parents[1] / "skills" / "investigation" / "assets" / "promql" / "starter.yaml"
DEFAULT_REMOTE_PORT = 9090
NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]*$")
HTTP_TIMEOUT = float(os.environ.get("INVESTIGATION_PROM_TIMEOUT", "60"))
PF_READY_TIMEOUT = float(os.environ.get("INVESTIGATION_PF_TIMEOUT", "20"))
# Nice steps for the "suggested step" message, in seconds.
STEP_LADDER = [1, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600,
               7200, 10800, 21600, 43200, 86400]


class CaptureError(Exception):
    """A fatal, user-facing error. Messages never contain the token."""

    def __init__(self, msg: str, code: int = 1):
        super().__init__(msg)
        self.code = code


_SECRETS: list[str] = []


def redact(s: str) -> str:
    for secret in _SECRETS:
        if secret:
            s = s.replace(secret, "***")
    return s


def redact_bytes(b: bytes) -> bytes:
    """redact() for raw response bodies, before they are written to disk.

    An error body can echo the request, token included (a misbehaving gateway,
    a verbose proxy); the written prom/<name>.json must not carry it.
    """
    for secret in _SECRETS:
        if secret:
            b = b.replace(secret.encode(), b"***")
    return b


def err(msg: str) -> None:
    print(redact(f"capture_prom: {msg}"), file=sys.stderr)


#: Why the token env var can't be used, or None (the recorder's client
#: module holds it, so Ascender's preflight asks the same check without
#: reaching the capture tool).
token_env_problem = recorder_prom.token_env_problem


# --- parsing ----------------------------------------------------------------

def parse_time(s: str, flag: str) -> dt.datetime:
    try:
        t = dt.datetime.fromisoformat(s.strip().replace("Z", "+00:00").replace("z", "+00:00"))
    except ValueError:
        raise CaptureError(f"{flag}: not an RFC 3339 time: {s!r}", 2)
    if t.tzinfo is None:
        raise CaptureError(f"{flag}: RFC 3339 needs a timezone (e.g. Z or +00:00): {s!r}", 2)
    return t.astimezone(dt.timezone.utc)


def rfc3339(t: dt.datetime) -> str:
    t = t.astimezone(dt.timezone.utc)
    s = t.isoformat(timespec="milliseconds" if t.microsecond else "seconds")
    return s.replace("+00:00", "Z")


_DUR_RE = re.compile(r"(\d+(?:\.\d+)?)(ms|y|w|d|h|m|s)")
_DUR_UNITS = {"ms": 0.001, "s": 1, "m": 60, "h": 3600, "d": 86400,
              "w": 604800, "y": 31536000}


def parse_step(s: str) -> float:
    """Prometheus duration ('30s', '1m30s', '500ms') or plain seconds ('30')."""
    s = s.strip()
    try:
        secs = float(s)
    except ValueError:
        pos, secs = 0, 0.0
        for m in _DUR_RE.finditer(s):
            if m.start() != pos:
                break
            secs += float(m.group(1)) * _DUR_UNITS[m.group(2)]
            pos = m.end()
        if pos != len(s) or not s:
            raise CaptureError(f"--step: not a duration: {s!r} (e.g. 30s, 1m, 5m)", 2)
    if not math.isfinite(secs) or secs <= 0:
        raise CaptureError(f"--step must be positive: {s!r}", 2)
    return secs


def fmt_step(secs: float) -> str:
    for unit, n in (("d", 86400), ("h", 3600), ("m", 60)):
        if secs >= n and secs % n == 0:
            return f"{int(secs // n)}{unit}"
    return f"{int(secs)}s" if secs == int(secs) else f"{secs:g}s"


def suggest_step(duration: float) -> float:
    for s in STEP_LADDER:
        if duration / s <= MAX_POINTS_PER_SERIES:
            return float(s)
    return float(math.ceil(duration / MAX_POINTS_PER_SERIES / 86400) * 86400)


def check_step(start: dt.datetime, end: dt.datetime, step: float) -> None:
    """Same rule as Prometheus: (end - start) / step must be <= 11,000. Never clamps."""
    duration = (end - start).total_seconds()
    if duration / step > MAX_POINTS_PER_SERIES:
        points = int(duration // step) + 1
        sug = suggest_step(duration)
        raise CaptureError(
            f"--step {fmt_step(step)} over a {fmt_step(duration)} window gives {points} "
            f"points per series, above Prometheus' {MAX_POINTS_PER_SERIES} limit. "
            f"Suggested step: --step {fmt_step(sug)} (or capture a shorter window). "
            f"The step is never clamped silently.", 2)


def parse_port_forward(spec: str) -> dict:
    """CTX/NS/SVC[:PORT]. The context may itself contain '/' or ':' (EKS ARNs)."""
    parts = spec.rsplit("/", 2)
    if len(parts) != 3 or not all(parts):
        raise CaptureError(f"--port-forward: expected CTX/NS/SVC[:PORT], got {spec!r}", 2)
    ctx, ns, svc = parts
    port = DEFAULT_REMOTE_PORT
    if ":" in svc:
        svc, p = svc.rsplit(":", 1)
        if not p.isdigit() or not 0 < int(p) < 65536 or not svc:
            raise CaptureError(f"--port-forward: bad service port in {spec!r}", 2)
        port = int(p)
    return {"context": ctx, "namespace": ns, "service": svc, "port": port}


def is_loopback(host: str) -> bool:
    """True for localhost (any case) or any loopback IP (127.x.x.x, ::1)."""
    if host.lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def parse_url(url: str) -> tuple[str, str]:
    """Return (base URL for requests, host for capture.json). Rejects inline creds.

    Also refuses plain http to a non-loopback host (the bearer token would
    travel in cleartext). The recorder's client then checks the base URL
    again, with its own rules (no path; http only to localhost, 127.0.0.1
    or ::1).
    """
    u = urllib.parse.urlsplit(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise CaptureError("--url must be an http(s) URL with a host", 2)
    if u.username is not None or u.password is not None:
        raise CaptureError("--url must not carry credentials; put a bearer token in an "
                           "env var and pass --token-env VAR", 2)
    if u.query or u.fragment:
        raise CaptureError("--url must not carry a query string or fragment", 2)
    if u.scheme == "http" and not is_loopback(u.hostname):
        raise CaptureError(f"--url uses plain http to non-loopback host {u.hostname}: "
                           "the bearer token would be sent in cleartext; use https", 2)
    host = u.hostname if u.port is None else f"{u.hostname}:{u.port}"
    if ":" in (u.hostname or "") and u.port is None:
        host = f"[{u.hostname}]"
    base = urllib.parse.urlunsplit((u.scheme, u.netloc, u.path.rstrip("/"), "", ""))
    return base, host


def load_queries(path: Path, what: str) -> dict[str, str]:
    if not path.is_file():
        raise CaptureError(f"{what}: no such file: {path}", 2)
    try:
        data = _config.load_yaml(path)
    except _config.ConfigError as e:
        raise CaptureError(f"{what}: {e}", 2)
    if data is None:
        return {}
    return check_query_map(data, f"{what} {path}")


def check_query_map(data, where: str) -> dict[str, str]:
    if not isinstance(data, dict):
        raise CaptureError(f"{where}: must be a flat {{name: promql}} mapping", 2)
    out = {}
    for k, v in data.items():
        k = str(k)
        if not NAME_RE.match(k):
            raise CaptureError(f"{where}: query name {k!r} must match {NAME_RE.pattern}", 2)
        if not isinstance(v, str) or not v.strip():
            raise CaptureError(f"{where}: query {k!r} must be a non-empty PromQL string", 2)
        out[k] = v.strip()
    return out


# --- HTTP -------------------------------------------------------------------

def prom_client(base: str, token_env: str | None) -> recorder_prom.PromClient:
    """The recorder's read-only client (ascender/recorder/prom.py): GET only,
    one host, the query_range path, no redirects, TLS verified, the token
    read at call time from the env var named (none only on this machine),
    and a refusal when the shell holds model-client or write credentials."""
    try:
        return recorder_prom.PromClient(
            recorder_prom.PromSettings(url=base, token_file=None, token_env=token_env),
            timeout=(10.0, HTTP_TIMEOUT))
    except recorder_prom.SafetyError as e:
        raise CaptureError(redact(str(e)), 2) from None


def query_range(client: recorder_prom.PromClient, promql: str, start: dt.datetime,
                end: dt.datetime, step: float) -> tuple[bytes | None, dict | None, str | None]:
    """Return (raw body, parsed JSON, error). error is None on status=success."""
    params = {"query": promql, "start": f"{start.timestamp():.3f}",
              "end": f"{end.timestamp():.3f}", "step": f"{step:g}"}
    try:
        resp = client.send("GET", recorder_prom.PATH_RANGE, params)
        raw = resp.content
    except recorder_prom.SafetyError as e:
        raise CaptureError(redact(str(e)), 2) from None
    except Exception as e:  # network errors, timeouts, TLS errors, a cut body
        return None, None, redact(f"request failed: {type(e).__name__}: {e}")
    status = resp.status_code
    if status != 200:
        # Prometheus answers bad queries with 400/422 and a JSON error body.
        http_err = f"HTTP {status}"
        if 300 <= status < 400:
            return None, None, f"{http_err} (redirect not followed)"
        try:
            doc = json.loads(raw or b"")
        except ValueError:
            return None, None, http_err
        if isinstance(doc, dict) and doc.get("status") == "error":
            return raw, doc, redact(f"{doc.get('errorType', http_err)}: {doc.get('error', '')}")
        return None, None, http_err
    try:
        doc = json.loads(raw)
    except ValueError:
        return None, None, "response is not JSON (an auth proxy login page?)"
    if not isinstance(doc, dict):
        return None, None, "response is not a JSON object"
    if doc.get("status") != "success":
        return raw, doc, redact(f"{doc.get('errorType', 'error')}: {doc.get('error', '')}")
    return raw, doc, None


# --- port-forward -----------------------------------------------------------

def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def port_open(port: int) -> bool:
    try:
        with socket.create_connection(("127.0.0.1", port), timeout=0.5):
            return True
    except OSError:
        return False


class PortForward:
    """`kubectl port-forward` on a random local port; always torn down on exit."""

    def __init__(self, pf: dict):
        self.pf = pf
        self.proc: subprocess.Popen | None = None
        self.log = None
        self.local_port = 0
        self.stop_wait = 5.0      # seconds per signal in close()
        self.start: str | None = None   # kubectl's start time, read at launch

    def __enter__(self) -> "PortForward":
        kubectl = shutil.which("kubectl")
        if not kubectl:
            raise CaptureError("--port-forward needs kubectl on PATH")
        self.local_port = free_port()
        self.log = tempfile.TemporaryFile()
        cmd = [kubectl, "--context", self.pf["context"], "-n", self.pf["namespace"],
               "port-forward", f"svc/{self.pf['service']}",
               f"{self.local_port}:{self.pf['port']}"]
        self.proc = subprocess.Popen(cmd, stdin=subprocess.DEVNULL, stdout=self.log,
                                     stderr=subprocess.STDOUT, start_new_session=True)
        # Read now, while nobody can have reaped it: close() uses it where
        # os.waitid is missing to tell that the pid is still this kubectl.
        self.start = procid.start_time(self.proc.pid, include_zombie=True)
        try:
            deadline = time.monotonic() + PF_READY_TIMEOUT
            while True:
                if self.proc.poll() is not None:
                    raise CaptureError(f"kubectl port-forward exited ({self.proc.returncode}) "
                                       f"before it was ready: {self._tail()}")
                if port_open(self.local_port):
                    return self
                if time.monotonic() > deadline:
                    raise CaptureError(f"kubectl port-forward not ready after "
                                       f"{PF_READY_TIMEOUT:g}s: {self._tail()}")
                time.sleep(0.2)
        except BaseException:
            self.close()
            raise

    def _tail(self) -> str:
        try:
            self.log.seek(0)
            return self.log.read()[-500:].decode(errors="replace").strip() or "(no output)"
        except (OSError, ValueError):
            return "(no output)"

    def _exit_state(self) -> bool | None:
        """One look at kubectl, never reaping it.

        True: it exited and is not reaped yet, so its pid (and the group id
        start_new_session gave it) still can't belong to any other process.
        False: still running. None: already reaped, by poll()/wait() or by
        anyone, or we can't tell; the pid may now be another process's, so
        its group must not be signalled any more.
        """
        p = self.proc
        if p.returncode is not None:
            return None
        waitid = getattr(os, "waitid", None)
        if waitid is not None and hasattr(os, "WNOWAIT"):
            try:
                return waitid(os.P_PID, p.pid,
                              os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
            except ChildProcessError:
                return None
        # No os.waitid (macOS before Python 3.13). An unreaped child keeps
        # its pid, live or zombie; the pid is still this kubectl only if the
        # start time read at launch matches. A zombie has exited.
        if self.start is None:
            return None
        held = procid.identity(p.pid, include_zombie=True)
        if held is None or held.start != self.start:
            return None
        return held.zombie

    def _exited(self, timeout: float) -> bool | None:
        """Wait up to timeout s for kubectl to exit WITHOUT reaping it.
        Same answers as _exit_state; False means still running at the end."""
        deadline = time.monotonic() + timeout
        while True:
            state = self._exit_state()
            if state is not False or time.monotonic() >= deadline:
                return state
            time.sleep(0.05)

    def close(self) -> None:
        p = self.proc
        if p is not None and p.returncode is None:
            # kubectl may be a wrapper with children: signal its whole group
            # (its own, from start_new_session=True), but only while kubectl
            # is not reaped. Never signal a group by a pid that was reaped.
            state = self._exited(0)
            if state is False:
                for sig in (signal.SIGTERM, signal.SIGKILL):
                    try:
                        os.killpg(p.pid, sig)
                    except (ProcessLookupError, PermissionError):
                        try:
                            p.send_signal(sig)
                        except ProcessLookupError:
                            pass
                    state = self._exited(self.stop_wait)
                    if state is not False:
                        break
            if state is True:
                try:
                    os.killpg(p.pid, signal.SIGKILL)   # stragglers in the group
                except (ProcessLookupError, PermissionError, OSError):
                    pass
        if p is not None:
            if p.poll() is None:
                p.kill()
            p.wait()
        if self.log is not None:
            self.log.close()
            self.log = None

    def __exit__(self, *exc) -> None:
        self.close()


# --- OTel mapping -----------------------------------------------------------

def _attr(k: str, v: str) -> dict:
    return {"key": k, "value": {"stringValue": str(v)}}


def otel_lines(capture_id: str, name: str, promql: str, doc: dict):
    """One OTLP-JSON MetricsData line per series: {"resourceMetrics": [one record]}.

    A sample whose timestamp cannot be converted to nanoseconds is skipped,
    like one whose value is not a finite float: OTLP can carry neither. ts
    hazards: an int beyond float range (json.loads parses a >308-digit JSON
    number back as a Python int), a float() of over-range/NaN text, and a
    finite float whose *1000 (ms) multiply overflows — all three raise at the
    bare conversion instead of degrading. The raw prom/ file keeps every
    sample either way."""
    for s in (doc.get("data") or {}).get("result") or []:
        labels = dict(s.get("metric") or {})
        attrs = [_attr(k, labels[k]) for k in sorted(labels)]
        attrs += [_attr("investigation.capture_id", capture_id),
                  _attr("investigation.query_name", name)]
        points = []
        for ts, v in s.get("values") or []:
            try:
                x = float(v)
            except (TypeError, ValueError, OverflowError):
                continue
            if not math.isfinite(x):       # JSON has no NaN; the raw file keeps it
                continue
            try:
                # The ts slot has the same hazards as the value slot: an int
                # beyond float range, a float() of over-range/NaN text, or a
                # finite float whose *1000 (ms) multiply overflows. OTLP's
                # int64 timeUnixNano can carry none of them, so the sample is
                # skipped and kept only in the raw prom/ file.
                t_ns = str(int(round(float(ts) * 1000)) * 1_000_000)
            except (TypeError, ValueError, OverflowError):
                continue
            points.append({"timeUnixNano": t_ns, "asDouble": x})
        rm = {"resource": {"attributes": attrs},
              "scopeMetrics": [{
                  "scope": {"name": "investigation.capture_prom",
                            "version": str(CAPTURE_VERSION)},
                  "metrics": [{"name": name, "description": promql,
                               "gauge": {"dataPoints": points}}]}]}
        yield json.dumps({"resourceMetrics": [rm]}, separators=(",", ":"))


# --- main -------------------------------------------------------------------

def size_guard() -> int:
    v = os.environ.get("INVESTIGATION_SIZE_GUARD_BYTES")
    if v is None or v == "":
        return SIZE_GUARD_BYTES
    try:
        n = int(v)
    except ValueError:
        raise CaptureError("INVESTIGATION_SIZE_GUARD_BYTES must be an integer", 2)
    return n


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(
        prog="capture_prom.py",
        description="Capture a frozen Prometheus query_range snapshot into a study.")
    ap.add_argument("--study", required=True, help="investigations/<slug>")
    ap.add_argument("--capture-id", required=True)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--url", help="Prometheus/Thanos base URL (no credentials in it)")
    src.add_argument("--port-forward", metavar="CTX/NS/SVC[:PORT]",
                     help=f"kubectl port-forward to svc (remote port default {DEFAULT_REMOTE_PORT})")
    ap.add_argument("--token-env", metavar="VAR",
                    help="name of the env var holding a bearer token (the value is never logged)")
    ap.add_argument("--start", required=True, help="RFC 3339, e.g. 2026-11-05T10:00:00Z")
    ap.add_argument("--end", required=True, help="RFC 3339")
    ap.add_argument("--step", default="30s", help="query resolution (default 30s)")
    ap.add_argument("--queries", default=str(DEFAULT_QUERIES),
                    help="YAML {name: promql} (default: assets/promql/starter.yaml)")
    ap.add_argument("--extra-queries", help="YAML {name: promql}, merged last")
    return ap


def run(args) -> int:
    study = Path(args.study).expanduser().resolve()
    if not study.is_dir():
        raise CaptureError(f"--study: not a directory: {args.study}", 2)
    if not NAME_RE.match(args.capture_id):
        raise CaptureError(f"--capture-id must match {NAME_RE.pattern}", 2)

    start = parse_time(args.start, "--start")
    end = parse_time(args.end, "--end")
    if end <= start:
        raise CaptureError("--end must be after --start", 2)
    step = parse_step(args.step)
    check_step(start, end, step)
    guard = size_guard()

    token = None
    if args.token_env:
        problem = token_env_problem(args.token_env)
        if problem:
            raise CaptureError(f"--token-env: {problem}", 2)
        token = os.environ[args.token_env]
        _SECRETS.append(token)

    if args.url:
        base, host = parse_url(args.url)
        source = {"kind": "url", "host": host}
        cluster = host
        pf = None
    else:
        pf = parse_port_forward(args.port_forward)
        source = {"kind": "port-forward",
                  "host": f"{pf['service']}.{pf['namespace']}.svc:{pf['port']}", **pf}
        cluster = pf["context"]
    if token:
        source["auth"] = "bearer"
        source["token_env"] = args.token_env

    # Queries: starter (or --queries), then repo promql_extra, then --extra-queries.
    queries = load_queries(Path(args.queries).expanduser(), "--queries")
    sources = [str(Path(args.queries).expanduser())]
    try:
        info = _study.resolve(study)
    except _study.StudyFileError as e:
        raise CaptureError(str(e), 2)
    top = info.target
    if top is not None:
        try:
            extra = _config.load_repo_config(top, name=info.repo_name).get("promql_extra")
        except _config.ConfigError as e:
            raise CaptureError(f"repo config: {e}", 2)
        if extra:
            queries.update(check_query_map(extra, "repo config promql_extra"))
            sources.append("repo-config:promql_extra")
    if args.extra_queries:
        queries.update(load_queries(Path(args.extra_queries).expanduser(), "--extra-queries"))
        sources.append(str(Path(args.extra_queries).expanduser()))
    if not queries:
        raise CaptureError("no queries to run", 2)

    cap_dir = study / "telemetry" / args.capture_id
    if cap_dir.exists() and any(cap_dir.iterdir()):
        raise CaptureError(f"{cap_dir} already exists; captures are frozen, pick a new --capture-id", 2)
    if info.from_file:
        runs_dest = info.runs_dir / f"telemetry-{args.capture_id}"
    else:
        repo = info.repo_name if top is not None else "_no-repo"
        try:
            runs_dest = _config.runs_dir(repo, study.name) / f"telemetry-{args.capture_id}"
        except _config.ConfigError as e:
            raise CaptureError(str(e), 2)
    if runs_dest.exists() and any(runs_dest.iterdir()):
        raise CaptureError(f"{runs_dest} already exists; pick a new --capture-id", 2)
    rule = getattr(args, "standing_rule", None)
    if rule and not rule.get("attended") and not _inside(runs_dest, Path(rule["workspace"])):
        # Under the standing rule a large capture's bulk may only move inside
        # the rule's workspace (findings guide design, owner 2026-11-25).
        raise CaptureError(f"unattended under the standing rule, but this study's runs dir "
                           f"{runs_dest.parent} is not inside the workspace "
                           f"{rule['workspace']}; this capture needs the owner's go in an "
                           "attended session")

    window = {"start": rfc3339(start), "end": rfc3339(end), "step": fmt_step(step)}
    print(f"capture_prom: {len(queries)} queries, {window['start']} -> {window['end']} "
          f"step {window['step']}, source {source['kind']} {source['host']}")

    if not pf:
        client = prom_client(base, args.token_env)   # checks the URL before any request
    pf_ctx = PortForward(pf) if pf else None
    results: dict[str, tuple] = {}
    try:
        if pf_ctx:
            pf_ctx.__enter__()
            client = prom_client(f"http://127.0.0.1:{pf_ctx.local_port}", args.token_env)
        try:
            for name, promql in queries.items():
                results[name] = query_range(client, promql, start, end, step)
        finally:
            client.close()
    finally:
        if pf_ctx:
            pf_ctx.close()

    failed = {n: r[2] for n, r in results.items() if r[2] is not None}
    if len(failed) == len(results):
        for n, e in failed.items():
            err(f"{n}: {e}")
        raise CaptureError(f"all {len(results)} queries failed; nothing written")

    # Write the snapshot.
    prom_dir = cap_dir / "prom"
    prom_dir.mkdir(parents=True, exist_ok=True)
    empty, summary_q = [], {}
    with open(cap_dir / "metrics.jsonl", "w", encoding="utf-8") as mj:
        for name, (raw, doc, error) in results.items():
            if raw is not None:
                # Byte-for-byte for success bodies. An error body can echo the
                # request (Authorization included); only the secret is masked.
                if error is not None:
                    raw = redact_bytes(raw)
                (prom_dir / f"{name}.json").write_bytes(raw)
            entry = {"query": queries[name]}
            if error is None:
                entry.update(summarize_query_range(doc))
                if not (doc.get("data") or {}).get("result"):
                    empty.append(name)
                for line in otel_lines(args.capture_id, name, queries[name], doc):
                    mj.write(line + "\n")
            else:
                entry.update(summarize_query_range({}))
                entry["error"] = error
            summary_q[name] = entry

    summary = {"summary_version": SUMMARY_VERSION, "capture_id": args.capture_id,
               "window": window, "queries": summary_q}
    (cap_dir / "summary.json").write_text(json.dumps(summary, indent=2) + "\n")

    bulk = sorted(p for p in prom_dir.glob("*.json")) + [cap_dir / "metrics.jsonl"]
    total = sum(p.stat().st_size for p in bulk) + (cap_dir / "summary.json").stat().st_size
    moved = {}
    if total > guard:
        runs_dest.mkdir(parents=True, exist_ok=True)
        for p in bulk:
            rel = p.relative_to(cap_dir).as_posix()
            digest = sha256_file(p)
            dest = runs_dest / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            shutil.move(str(p), str(dest))
            moved[rel] = {"sha256": digest, "path": str(dest)}
        try:
            prom_dir.rmdir()
        except OSError:
            pass

    files = {p.relative_to(cap_dir).as_posix(): sha256_file(p)
             for p in sorted(cap_dir.rglob("*")) if p.is_file() and p.name != "capture.json"}
    capture = {
        "capture_version": CAPTURE_VERSION,
        "source": source,
        "cluster": cluster,
        "window": window,
        "queries": queries,
        "query_sources": sources,
        "empty_queries": empty,
        "failed_queries": failed,
        "captured_at": rfc3339(dt.datetime.now(dt.timezone.utc).replace(microsecond=0)),
        "files": files,
        "moved": moved,
    }
    if getattr(args, "standing_rule", None):
        # Who allowed this capture: the owner's standing rule, and the event
        # that turned it on (findings guide design, owner 2026-11-25).
        capture["standing_rule"] = args.standing_rule
    (cap_dir / "capture.json").write_text(json.dumps(capture, indent=2) + "\n")

    ok = len(results) - len(failed)
    print(f"capture_prom: wrote {cap_dir} ({ok} ok, {len(empty)} empty, {len(failed)} failed)")
    for n in empty:
        print(f"  empty: {n}")
    for n, e in failed.items():
        print(redact(f"  failed: {n}: {e}"))
    if moved:
        print(f"capture_prom: {total} bytes > size guard {guard}; prom/ and metrics.jsonl "
              f"moved to {runs_dest} (sha256 in capture.json 'moved')")
    return 0


def rule_workspace() -> Path | None:
    """The workspace whose standing rule applies: the one whose runs/ this
    capture writes to (_config.runs_root()). None when it can't be told:
    then an unattended capture is refused, never guessed."""
    try:
        return _config.runs_root().parent
    except _config.ConfigError:
        return None


def _inside(path: Path, ws: Path) -> bool:
    """`path` lies in `ws`, after links are followed (a link in the
    workspace that points out of it is outside)."""
    return path.expanduser().resolve().is_relative_to(ws.expanduser().resolve())


def gate(args) -> dict | None:
    """The unattended gate (findings guide design, owner 2026-11-25).

    Not unattended: never refused, as before; attended_record() says
    whether the rule covered it, so capture.json records that too.
    Unattended: allowed only while
    the owner's standing rule is on for the workspace and covers a capture
    (runtime/unattended.py asks ascender/standing_rule.py), and only for a
    study inside that workspace. Then it returns the approval's record
    (standing_rule.Grant.record()), which run() keeps in capture.json.
    Anything else raises unattended.Refused."""
    name = unattended.which()
    if name is None:
        return attended_record(args)
    ws = rule_workspace()
    unattended.check(unattended.CAPTURE, workspace=ws)
    why = f"this session runs unattended ({name} is set)"
    if ws is None:                                 # check() already refuses this
        raise unattended.Refused(f"capture_prom.py is refused: {why}, and the workspace "
                                 "can't be told.")
    if not _inside(Path(args.study), ws):
        raise unattended.Refused(
            f"capture_prom.py is refused: {why}, and the study {args.study} is not inside "
            f"the workspace {ws}. The standing rule lets a capture run unattended only for "
            "a study that workspace holds; this one needs the owner's go in an attended "
            "session.")
    from ascender import standing_rule
    grant = standing_rule.check_capture(ws)
    if not grant.ok:                               # turned off since the check above
        raise unattended.Refused(f"capture_prom.py is refused: {why}, and {grant.why}.")
    rec = grant.record()
    rec["workspace"] = str(ws.expanduser().resolve())
    return rec


def attended_record(args) -> dict | None:
    """Attended, a capture is never refused (as before). When the owner's
    standing rule is on for the workspace and covers a capture, and the
    study lies inside that workspace, the skill asks no separate go
    (skills/investigation/references/telemetry.md), so the approval is the
    rule's: its record, with "attended": true, goes into capture.json like
    an unattended one (findings guide design, owner 2026-11-25: every
    approval under the rule is recorded; final check, question (ci)).
    Anything else, or anything that can't be read: None, and the capture
    runs as before with nothing about the rule recorded."""
    ws = rule_workspace()
    if ws is None:
        return None
    try:
        if not _inside(Path(args.study), ws):
            return None
        from ascender import standing_rule
        grant = standing_rule.check_capture(ws)
    except Exception:                      # never stop an attended capture over this
        return None
    if not grant.ok:
        return None
    rec = grant.record()
    rec["workspace"] = str(ws.expanduser().resolve())
    rec["attended"] = True
    return rec


def main(argv=None) -> int:
    args = build_parser().parse_args(argv)
    try:
        args.standing_rule = gate(args)
    except unattended.Refused as e:
        err(str(e))
        return 1
    if args.standing_rule:
        how = "attended" if args.standing_rule.get("attended") else "unattended"
        print(f"capture_prom: {how}, under the owner's standing rule (turned on by "
              f"{args.standing_rule['rule_by']}, event {args.standing_rule['rule_event']})")
    try:
        return run(args)
    except CaptureError as e:
        err(str(e))
        return e.code
    except KeyboardInterrupt:
        err("interrupted")
        return 130


if __name__ == "__main__":
    sys.exit(main())

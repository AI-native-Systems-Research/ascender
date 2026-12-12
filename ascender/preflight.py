"""`ascender preflight`: what this machine and this session can do for a
study, found before a study needs it (cheap-step rules, phase 1).

A study does every cheap step it may before it asks anyone. Some steps
need something only the host gives: a metrics key in the session, a tool,
a login. When one is missing, that is a setup problem, not a question: the
owner has nothing to decide, only something to fix. The preflight finds
them ahead of time, and says for each ability whether it is ready, and why:

    capture      capturing metrics from Prometheus with the capture tool
                 (ascender.investigation.capture_prom): doctor's
                 telemetry-snapshot method is there (PyYAML); cluster.yaml
                 names a Prometheus URL the capture tool's client takes
                 (recorder.prom.check_base_url: https unless it is on this
                 machine); the session holds no setting that client refuses
                 (recorder.prom.refuse_if_unsafe_env: a write-capable
                 cluster credential or a model endpoint setting, by NAME
                 only); the metrics key's env var is set
                 in this session (not needed for a Prometheus on this
                 machine); the host answers on its port (a plain
                 connect); and Prometheus answers ONE small read-only
                 query (QUERY) sent with the key, through the capture
                 tool's own client, so a key that is set but refused (it
                 ran out, or has no read access) shows as not ready before
                 a study needs it. `--no-probe` leaves out the connect and
                 the query: nothing is sent, and the key is not tried.
                 The capture tool reads the key from an env var it is
                 named with (`--token-env VAR`), not from the token file
                 the daily recording uses, and it uses no CA bundle file,
                 so neither is checked here
    log-read     the daily snapshot's log read: the cluster tool is on
                 PATH, cluster.yaml names the kubernetes context and server,
                 and the kubeconfig's context points at that server (read
                 as a file: no program is started)
    code-fetch   reading code at any version: doctor's code-reading method
                 is there (git on PATH) and repos.yaml names at least one
                 repo

The key's env var is `--token-env VAR`, else DEFAULT_TOKEN_ENV. A finding
that waits for capture names the env var its study's capture uses
(`ascender case ask-setup --token-env VAR`), and every run of the preflight
checks each env var a waiting finding names too (`capture_env` in
preflight.json), so the wait ends on the var the study needs.

It also lists the kinds of data no Ascender tool collects (NOT_COLLECTABLE):
asking for them is never a setup fix.

**No secret is kept or shown.** The key's env var is checked for being set
and not empty, with the capture tool's own check
(recorder.prom.token_env_problem, which ascender.investigation.capture_prom
uses for --token-env; the capture tool itself is never imported here: only
the runtime reaches it). With the probe on, the key is used once, in the
test query (`query`): the capture tool's client (recorder.prom.PromClient)
reads it from the env var only when it sends the request, and scrubs it
from any error text; the preflight itself never holds it. Its value is
never kept, printed or written. preflight.json holds the env var's NAME
only. The kubeconfig's `users` (which hold tokens) are never read
(ascender.collect.kube.context_server).

It writes `preflight.json` in the workspace, and then lets go of every
finding that waited for an ability that is ready now (`ascender case
ask-setup`, ascender.cases.stages.ask_setup): its wait ends, with a
`setup-fixed` event. A setup item that no finding waits for any more is
marked handled (fixed, or "no finding waits for it now": say, the finding
was closed another way). So a finding goes on by itself once the owner
fixes the host: `ascender move-on` names `ascender preflight` in its "first"
list while a finding waits for a setup fix or a setup item is open, and the
scheduled run runs it. The owner may also answer the setup item `fixed`:
that runs the preflight again at once (ascender.cases.apply).

Some setup problems only the step itself can see: a login that is set but
was refused, or a key the test query was not refused for but the step was
(say, the account lacks a permission one query needs). The step records
what it saw (`ask-setup --seen TEXT`). The preflight can't check that, so
such a wait does not end on the preflight alone: it
ends on the owner's `fixed` answer to its own setup item (with a preflight
that says the ability is ready), or `--clear`. A `fixed` for one ability
never ends a wait for another. A `fixed` given while the preflight in that
session still says not ready (the fix is only in the scheduled run's
session, say) is kept on the wait (`owner_fixed`), so the next preflight
that says ready lets the finding go on by itself.

A wait belongs to the stage the finding was at when it was asked. Once the
finding is at another stage (an owner's answer moved it, say), the wait no
longer holds it, and the next preflight ends it with a `setup-wait-ended`
event.

Reads only, except preflight.json, the waits it ends and the setup items it
closes. The one request it sends is the read-only test query. At the top
it imports only the standard library and ascender.ledger (itself light):
ascender.cases.holds asks `ability` and `wait_of` for every finding on
every `ascender move-on`.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import socket
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from ascender import ledger

SCHEMA = "preflight/1"
FILE = "preflight.json"
ABILITIES = ("capture", "log-read", "code-fetch")
#: Each ability in plain words (inbox items, the map, the CLI).
ABILITY_WORDS = {
    "capture": "capturing metrics from Prometheus",
    "log-read": "reading the servers' log tails each day",
    "code-fetch": "reading code at any version",
}
#: The investigation doctor's method (doctor.METHODS) each ability stands for.
DOCTOR_METHOD = {"capture": "telemetry-snapshot", "log-read": None,
                 "code-fetch": "code-reading"}
#: The metrics key's env var when --token-env names none. A study whose
#: capture uses another name says so (`ask-setup --token-env VAR`).
DEFAULT_TOKEN_ENV = "PROM_TOKEN"
#: The kinds of data no Ascender tool collects. A study that needs one names
#: it as not collectable; no setup fix brings it.
NOT_COLLECTABLE = (
    {"what": "request traces",
     "why": "the capture tool reads metrics only; no Ascender tool collects traces"},
    {"what": "a server's whole log",
     "why": "only the log tails the daily snapshot saves; no tool reads more of a log"},
    {"what": "anything from inside a running server",
     "why": "no tool runs a command in a server; Ascender only reads (gets and logs)"},
)
PROBE_TIMEOUT_S = 5.0
#: The one small read-only query the probe sends with the key (query), and
#: how long it waits for the answer (connect, then read).
QUERY = "vector(1)"
QUERY_TIMEOUT_S = 5.0
FIXED = "fixed"
SETUP_KIND = "setup"
SETUP_FIXED = "setup-fixed"
#: The same kind as ascender.cases.stages.SETUP_WAIT_ENDED: a wait ended
#: without the fix (the finding moved to another stage).
SETUP_WAIT_ENDED = "setup-wait-ended"
#: The owner answered `fixed` while the preflight still said not ready: kept
#: on the wait (mark_owner_fixed).
SETUP_SAID_FIXED = "setup-said-fixed"
#: How much of what a step saw (`ask-setup --seen`) is kept.
MAX_SEEN = 300
_ENV_NAME = re.compile(r"^[A-Za-z_][A-Za-z0-9_]{0,100}$")


class PreflightError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# Reading preflight.json and a finding's wait (nothing heavy)
# --------------------------------------------------------------------------- #


def path(workspace: Path) -> Path:
    return Path(workspace) / FILE


def read(workspace: Path) -> Optional[dict[str, Any]]:
    """preflight.json, or None when there is none or it can't be read."""
    try:
        doc = json.loads(path(workspace).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA:
        return None
    return doc


def in_doc(doc: Optional[Mapping[str, Any]], need: str,
           token_env: Optional[str] = None) -> Optional[dict[str, Any]]:
    """One preflight's entry for one ability, or None when it does not say.
    For capture with `token_env`: the check of that env var (capture_env),
    which a preflight that did not check that var does not hold."""
    if not isinstance(doc, Mapping):
        return None
    if need == "capture" and token_env:
        ab = (doc.get("capture_env") or {}).get(token_env)
    else:
        ab = (doc.get("abilities") or {}).get(need)
    return dict(ab, at=doc.get("at")) if isinstance(ab, Mapping) else None


def ability(workspace: Path, need: str,
            token_env: Optional[str] = None) -> Optional[dict[str, Any]]:
    """The newest preflight's entry for one ability ({ready, why, fix,
    checks, at, ...}), or None when no preflight says (in_doc)."""
    return in_doc(read(workspace), need, token_env)


def wait_of(case: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
    """The finding's wait for a setup fix (`wait_setup`) while it still
    holds: it names an ability, and was asked at the stage the finding is
    at now (a wait asked at another stage no longer holds it)."""
    w = case.get("wait_setup")
    if not isinstance(w, Mapping) or not w.get("need"):
        return None
    if w.get("stage") and w["stage"] != case.get("stage"):
        return None
    return w


def lets_go(ab: Optional[Mapping[str, Any]], w: Mapping[str, Any], *,
            owner: bool = False) -> bool:
    """Whether a preflight's entry `ab` ends the wait `w`: it says ready, and
    it is no older than the wait. A wait whose step saw the problem itself
    (`seen`) also needs the owner's `fixed`: given now (`owner`), or given
    before while the preflight still said not ready, and kept on the wait
    (`owner_fixed`, mark_owner_fixed). The preflight can't check what the
    step saw."""
    if not (isinstance(ab, Mapping) and ab.get("ready")):
        return False
    # A check that did not run (the reach check with --no-probe) is not a
    # fix: "ready" then only says the rest passed, so no wait ends on it.
    if ab.get("not_checked"):
        return False
    if str(ab.get("at") or "") < str(w.get("at") or ""):
        return False
    return owner or not w.get("seen") or bool(w.get("owner_fixed"))


# --------------------------------------------------------------------------- #
# The checks
# --------------------------------------------------------------------------- #


def _check(name: str, ok: bool, said: str, *, checked: bool = True) -> dict[str, Any]:
    """One check. `checked` False: it did not run (it does not block
    ready, but is listed in the result's not_checked)."""
    out = {"check": name, "ok": bool(ok), "said": said}
    if not checked:
        out["checked"] = False
    return out


def _result(name: str, checks: list[dict[str, Any]], fix: str) -> dict[str, Any]:
    bad = [c for c in checks if not c["ok"]]
    return {"ready": not bad, "words": ABILITY_WORDS[name],
            "why": ("; ".join(c["said"] for c in bad) if bad
                    else "; ".join(c["said"] for c in checks)),
            "fix": fix if bad else None, "checks": checks,
            "not_checked": [c["check"] for c in checks if c.get("checked") is False],
            "doctor_method": DOCTOR_METHOD[name]}


def _cluster(ws: Path) -> tuple[dict[str, Any], Optional[str]]:
    p = Path(ws) / "cluster.yaml"
    if not p.is_file():
        return {}, "there is no cluster.yaml in the workspace"
    try:
        import yaml
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except Exception as exc:          # OSError, yaml.YAMLError
        return {}, f"cluster.yaml can't be read ({type(exc).__name__})"
    return (dict(doc), None) if isinstance(doc, Mapping) else ({}, "cluster.yaml is not a map")


def connect(host: str, port: int, timeout: float) -> None:
    """Open a TCP connection and close it at once: nothing is sent, so no
    key and no request leaves this machine. Raises OSError when the host
    does not answer."""
    with socket.create_connection((host, port), timeout=timeout):
        pass


def token_env_name(token_env: Optional[str] = None) -> str:
    """The metrics key's env var NAME: --token-env, else DEFAULT_TOKEN_ENV.
    Refused when it is not an env var name."""
    name = str(token_env or DEFAULT_TOKEN_ENV).strip()
    if not _ENV_NAME.match(name):
        raise PreflightError(f"{name!r} is not an env var name")
    return name


def check_method(name: str) -> Optional[dict[str, Any]]:
    """Whether the investigation doctor's method for this ability
    (DOCTOR_METHOD) is there, by doctor's own rule (doctor.methods). The
    capture is given cluster.yaml's URL, so it counts as a `kind: url`
    cluster: no port-forward is needed. None when no method stands for it."""
    method = DOCTOR_METHOD[name]
    if method is None:
        return None
    from ascender.collect import kube
    from ascender.investigation import doctor
    try:
        import yaml  # noqa: F401
        pyyaml = {"available": True}
    except ImportError:
        pyyaml = {"available": False}
    tools = {"pyyaml": pyyaml, "git": doctor.tool("git"),
             kube.KUBECTL: doctor.tool(kube.KUBECTL)}
    none = {"found": False}
    m = doctor.methods(tools, {k: none for k in ("spotlights-engine", "signal-pipeline",
                                                 "nous", "sim2real")},
                       {"configured": False}, {"clusters": {"cluster.yaml": {"kind": "url"}}},
                       {})[method]
    ok = bool(m.get("available"))
    return _check("method", ok, f"doctor's {method} method is there" if ok else
                  f"doctor's {method} method is not there: {m.get('reason') or 'no reason'}")


def check_capture(ws: Path, cluster: Mapping[str, Any], problem: Optional[str], *,
                  environ: Mapping[str, str], var: str, probe: bool,
                  connect_: Callable[[str, int, float], None],
                  query_: Callable[[str, Optional[str], float], Mapping[str, Any]]
                  ) -> dict[str, Any]:
    from urllib.parse import urlsplit
    from ascender.recorder import prom as recorder_prom
    fix_key = (f"Put the read-only metrics key in the env var {var} of the session that runs "
               "Ascender (the scheduled run's too). The capture tool reads the key from this "
               "env var, not from the token file the daily recording uses. Never paste the key "
               "in chat or in a file in the workspace.")
    checks: list[dict[str, Any]] = []
    method = check_method("capture")
    if method is not None:
        checks.append(method)
    fix_method = "" if method is None or method["ok"] else "Install PyYAML for Ascender. "
    prom = cluster.get("prometheus") if isinstance(cluster.get("prometheus"), Mapping) else {}
    url = str(prom.get("url") or "").strip()
    if problem or not url:
        checks.append(_check("url", False, problem or "cluster.yaml names no Prometheus URL "
                                                      "(prometheus.url)"))
        return _result("capture", checks, fix_method + "Name the Prometheus URL in "
                                          "cluster.yaml (the ascender-cluster-setup skill "
                                          "writes it).")
    base = recorder_prom.normalize_base_url(url)
    parts = urlsplit(base)
    host = (parts.hostname or "").lower()
    try:
        port = parts.port or (443 if parts.scheme == "https" else 80)
        # The capture tool's client refuses such a URL before any request.
        recorder_prom.check_base_url(base)
        bad_url = None
    except ValueError:
        port, bad_url = None, None
    except recorder_prom.SafetyError as exc:
        bad_url = str(exc)
    if not host or port is None or bad_url:
        checks.append(_check("url", False, f"the capture tool would refuse cluster.yaml's "
                                           f"Prometheus URL: {bad_url}" if bad_url else
                             "cluster.yaml's Prometheus URL has no host and port Ascender "
                             "can read"))
        return _result("capture", checks, fix_method + "Fix the Prometheus URL in cluster.yaml"
                                          " (https unless Prometheus is on this machine, "
                                          "and no path).")
    checks.append(_check("url", True, f"cluster.yaml names Prometheus at {host}:{port}"))
    fix = fix_method + fix_key
    # The capture tool's client also refuses to run while the session holds a
    # write-capable cluster credential or a model endpoint setting. Only the
    # setting's NAME is said, never its value.
    try:
        recorder_prom.refuse_if_unsafe_env(environ)
        checks.append(_check("env", True, "this session holds no setting the capture tool "
                                          "refuses"))
    except recorder_prom.SafetyError as exc:
        checks.append(_check("env", False, f"the capture tool would refuse this session: "
                                           f"{str(exc).rstrip('.')}"))
        fix = ("Unset, in the session that runs Ascender, the settings named above. " + fix)
    loopback = host in recorder_prom.LOOPBACK_HOSTS
    bad = recorder_prom.token_env_problem(var, environ)
    if loopback:
        checks.append(_check("key", True, "no metrics key is needed: Prometheus is on this "
                                          "machine"))
    else:
        checks.append(_check("key", bad is None,
                             f"the metrics key is not in this session: {bad}" if bad else
                             f"the metrics key's env var {var} is set in this session"))
    # The test query is sent with the key when its env var is set, and with
    # none only to a Prometheus on this machine (as the capture tool does).
    keyed = bad is None
    if not probe:
        checks.append(_check("reach", True, "whether Prometheus answers was not checked "
                                            "(--no-probe)", checked=False))
        checks.append(_check("access", True, "the metrics key was not tried: no query was "
                                             "sent (--no-probe)", checked=False))
        return _result("capture", checks, fix)
    try:
        connect_(host, port, PROBE_TIMEOUT_S)
        checks.append(_check("reach", True, f"{host}:{port} answers"))
    except OSError as exc:
        checks.append(_check("reach", False, f"{host}:{port} does not answer from here "
                                             f"({type(exc).__name__})"))
        fix = ("Make sure this machine can reach Prometheus (a VPN or network that is "
               "off, say). " + fix)
    if all(c["ok"] for c in checks) and (keyed or loopback):
        ans = query_(base, var if keyed else None, QUERY_TIMEOUT_S)
        said, fix_query = _access_words(ans, var if keyed else None)
        if (keyed and ans.get("kind") == "not-sent" and environ is not os.environ
                and recorder_prom.token_env_problem(var, os.environ) is not None):
            # The key check read the env it was given; the capture tool's
            # client reads the key from this process's own environment.
            said = (f"the env var {var} is set in the env the preflight was given, but not "
                    "in this process's own environment, where the capture tool's client "
                    "reads the key, so no query was sent")
            fix_query = f"Set {var} in the environment of the process that runs Ascender."
        checks.append(_check("access", fix_query is None, said))
        if fix_query:
            # Every check before it passed, so only the query's own fix is
            # said, with how to put a fresh key in place when it was refused.
            fix = fix_query + (" " + fix_key if ans.get("kind") == "refused" else "")
    return _result("capture", checks, fix)


def query(base: str, var: Optional[str], timeout: float) -> dict[str, Any]:
    """Send ONE small read-only instant query (QUERY) to the Prometheus at
    `base`, with the key in the env var `var` (None: no key, only for a
    Prometheus on this machine). It goes through the capture tool's own
    client (recorder.prom.PromClient, with the settings
    ascender.investigation.capture_prom.prom_client gives it): GET only, one
    host, the query API path, TLS verified, no redirect followed, and the
    key read from the env var only when the request is sent. The key is
    never kept or returned: the answer holds no error text of the client's,
    only the HTTP status, the error's type name, and Prometheus's own error
    words with the key scrubbed out. Never raises.

    {"kind": ok | refused | http | timeout | failed | bad-answer | not-sent,
     "status": HTTP status or None, "detail": plain words or ""}"""
    from ascender.recorder import prom as recorder_prom
    from ascender.recorder.model import Question
    try:
        client = recorder_prom.PromClient(
            recorder_prom.PromSettings(url=base, token_file=None, token_env=var),
            timeout=(timeout, timeout))
    except recorder_prom.SafetyError as exc:
        return {"kind": "not-sent", "status": None, "detail": str(exc)}
    except ImportError:
        return {"kind": "not-sent", "status": None,
                "detail": "the requests library the capture tool uses is not installed"}
    try:
        reply = client.ask(Question(tool="extra", label="preflight", query=QUERY,
                                    kind="instant"))
    except recorder_prom.SafetyError as exc:
        return {"kind": "not-sent", "status": None, "detail": str(exc)}
    finally:
        client.close()
    status = reply.http_status
    if reply.ok:
        return {"kind": "ok", "status": status, "detail": ""}
    if status is None:
        # A network error or timeout: only the error's type name is kept (the
        # client's text names it first, then a colon).
        name = str(reply.error or "").split(":", 1)[0].strip() or "an error"
        kind = "timeout" if "timeout" in name.lower() else "failed"
        return {"kind": kind, "status": None, "detail": name}
    if status in (401, 403):
        return {"kind": "refused", "status": status, "detail": ""}
    if status == 200:
        return {"kind": "bad-answer", "status": status, "detail": ""}
    body = reply.body if isinstance(reply.body, Mapping) else {}
    detail = " ".join(str(body.get("error") or "").split())[:120]
    return {"kind": "http", "status": status,
            "detail": detail + (" (a redirect, not followed)" if 300 <= status < 400 else "")}


def _access_words(ans: Mapping[str, Any], var: Optional[str]) -> tuple[str, Optional[str]]:
    """What the test query's answer says, and its fix (None when ready)."""
    kind, status = ans.get("kind"), ans.get("status")
    detail = str(ans.get("detail") or "")
    key = f"the metrics key in {var}" if var else "no key"
    if kind == "ok":
        return (f"Prometheus answered a small read-only query sent with {key}", None)
    if kind == "refused" and not var:
        return (f"Prometheus refused a small read-only query sent with no key (HTTP "
                f"{status}): it asks for a key", "Get a read-only metrics key that can read "
                                                 "Prometheus.")
    if kind == "refused":
        return (f"Prometheus refused {key} (HTTP {status}): it may have expired, or it has "
                "no read access", f"Get a fresh read-only metrics key that can read "
                                  f"Prometheus and put it in {var}.")
    if kind == "timeout":
        return (f"Prometheus did not answer a small read-only query within "
                f"{QUERY_TIMEOUT_S:g} s ({detail})", "Check that Prometheus is up and not "
                                                     "overloaded, then try again.")
    if kind == "http":
        return (f"Prometheus answered a small read-only query with HTTP {status}"
                f"{': ' + detail if detail else ''}", "Check that Prometheus works and that "
                                                      "cluster.yaml names its URL, then try "
                                                      "again.")
    if kind == "bad-answer":
        return ("the host answered a small read-only query, but not with a Prometheus query "
                "result", "Check that cluster.yaml names the Prometheus URL itself (not a "
                          "login page or another service).")
    if kind == "not-sent":
        return (f"the capture tool's client did not send a small read-only query: {detail}",
                "Fix what is named above in the session that runs Ascender.")
    return (f"a small read-only query to Prometheus failed ({detail or 'no reason'})",
            "Check that this machine can reach Prometheus, then try again.")


def check_log_read(ws: Path, cluster: Mapping[str, Any], problem: Optional[str], *,
                   environ: Mapping[str, str]) -> dict[str, Any]:
    from ascender.collect import kube
    from ascender.investigation import doctor
    checks: list[dict[str, Any]] = []
    tool = doctor.tool(kube.KUBECTL)["path"]
    checks.append(_check("tool", bool(tool), f"{kube.KUBECTL} is on PATH" if tool else
                         f"no {kube.KUBECTL} on PATH, so no log tail is read"))
    k = cluster.get("kubernetes") if isinstance(cluster.get("kubernetes"), Mapping) else {}
    if problem or not k.get("context") or not k.get("server"):
        checks.append(_check("cluster", False, problem or "cluster.yaml has no `kubernetes: "
                                                          "{context, server}` block"))
    else:
        try:
            kube.check_context(kube.KubeSettings(context=str(k["context"]),
                                                 server=str(k["server"]).rstrip("/"),
                                                 namespaces=()), environ)
            checks.append(_check("login", True, f"the kubeconfig's context {k['context']} "
                                                "points at cluster.yaml's server"))
        except kube.KubeSetupError as exc:
            checks.append(_check("login", False, str(exc)))
        except Exception as exc:      # an unreadable kubeconfig file
            checks.append(_check("login", False, f"the kubeconfig can't be read "
                                                 f"({type(exc).__name__})"))
    return _result("log-read", checks, f"Install {kube.KUBECTL} and log in to the cluster "
                                       "cluster.yaml names, in the session that runs "
                                       "Ascender.")


def check_code_fetch(ws: Path) -> dict[str, Any]:
    from ascender.cases import versions
    checks: list[dict[str, Any]] = [check_method("code-fetch")]
    try:
        repos = versions.load_repos(ws)
        checks.append(_check("repos", bool(repos), f"{versions.REPOS_FILE} names "
                             f"{len(repos)} repo{'s' if len(repos) != 1 else ''}" if repos
                             else f"{versions.REPOS_FILE} names no code repo"))
    except (versions.VersionError, OSError) as exc:
        checks.append(_check("repos", False, f"{versions.REPOS_FILE} can't be read: {exc}"))
    except Exception as exc:          # yaml.YAMLError
        checks.append(_check("repos", False, f"{versions.REPOS_FILE} can't be read "
                                             f"({type(exc).__name__})"))
    return _result("code-fetch", checks, "Install git, and name each code repo in "
                                         f"{versions.REPOS_FILE} (a local clone or a url).")


def _once(connect_: Callable[[str, int, float], None]) -> Callable[[str, int, float], None]:
    """connect_, asked once per host and port (several env vars, one host)."""
    seen: dict[tuple[str, int], Optional[OSError]] = {}

    def call(host: str, port: int, timeout: float) -> None:
        if (host, port) not in seen:
            try:
                connect_(host, port, timeout)
                seen[(host, port)] = None
            except OSError as exc:
                seen[(host, port)] = exc
        if seen[(host, port)] is not None:
            raise seen[(host, port)]
    return call


def _query_once(query_: Callable[[str, Optional[str], float], Mapping[str, Any]]
                ) -> Callable[[str, Optional[str], float], Mapping[str, Any]]:
    """query_, sent once per host and key (with no key, a Prometheus on this
    machine is asked once, however many unset env vars are checked)."""
    seen: dict[tuple[str, Optional[str]], Mapping[str, Any]] = {}

    def call(base: str, var: Optional[str], timeout: float) -> Mapping[str, Any]:
        if (base, var) not in seen:
            seen[(base, var)] = query_(base, var, timeout)
        return seen[(base, var)]
    return call


def check(workspace: Path, *, environ: Optional[Mapping[str, str]] = None,
          token_env: Optional[str] = None, token_envs: Sequence[str] = (),
          probe: bool = True,
          connect_: Optional[Callable[[str, int, float], None]] = None,
          query_: Optional[Callable[[str, Optional[str], float], Mapping[str, Any]]] = None
          ) -> dict[str, Any]:
    """The preflight's findings, as preflight.json holds them. Writes nothing.
    `capture` is checked with `token_env`; `capture_env` holds the capture
    check for it and for each of `token_envs` (the env vars waiting
    findings name). The key checks read `environ`, but the test query's
    client (the capture tool's) reads the key from os.environ, as the
    capture tool does: a key only in `environ` is said as not sent."""
    from ascender import unattended
    ws = Path(workspace)
    env = os.environ if environ is None else environ
    cluster, problem = _cluster(ws)
    var = token_env_name(token_env)
    names = [var] + sorted({str(v) for v in token_envs if v and _ENV_NAME.match(str(v))} - {var})
    reach, ask = _once(connect_ or connect), _query_once(query_ or query)
    capture_env = {v: check_capture(ws, cluster, problem, environ=env, var=v, probe=probe,
                                    connect_=reach, query_=ask) for v in names}
    abilities = {
        "capture": capture_env[var],
        "log-read": check_log_read(ws, cluster, problem, environ=env),
        "code-fetch": check_code_fetch(ws),
    }
    return {"schema": SCHEMA, "at": ledger.now_text(), "unattended": unattended.is_set(env),
            "token_env": var, "probe": bool(probe), "abilities": abilities,
            "capture_env": capture_env,
            "not_collectable": [dict(x) for x in NOT_COLLECTABLE]}


def check_ability(workspace: Path, need: str, *, environ: Optional[Mapping[str, str]] = None,
                  token_env: Optional[str] = None, probe: bool = False,
                  connect_: Optional[Callable[[str, int, float], None]] = None,
                  query_: Optional[Callable[[str, Optional[str], float], Mapping[str, Any]]]
                  = None) -> dict[str, Any]:
    """One ability's check, as check() makes it, without the others (the
    cheap loop asks only whether this session can capture now). Writes
    nothing; with probe False (the default) nothing connects out. As in
    check(), the test query's client reads the key from os.environ."""
    if need not in ABILITIES:
        raise PreflightError(f"the ability is one of {', '.join(ABILITIES)}, not {need!r}")
    ws = Path(workspace)
    env = os.environ if environ is None else environ
    if need == "code-fetch":
        return check_code_fetch(ws)
    cluster, problem = _cluster(ws)
    if need == "log-read":
        return check_log_read(ws, cluster, problem, environ=env)
    return check_capture(ws, cluster, problem, environ=env, var=token_env_name(token_env),
                         probe=probe, connect_=connect_ or connect, query_=query_ or query)


# --------------------------------------------------------------------------- #
# Setup items and the waits they end
# --------------------------------------------------------------------------- #


def waiting_cases(ws: Path, need: str) -> list[dict[str, Any]]:
    """The findings in progress that wait for a setup fix of `need` (wait_of)."""
    from ascender.cases import store
    return [c for c in store.LocalWorkQueue(ws).open_cases()
            if (wait_of(c) or {}).get("need") == need]


def setup_items(ws: Path, need: str, states: Sequence[str] = ("open",)) -> list[dict[str, Any]]:
    """The setup items for `need` in these states (inbox.status)."""
    from ascender import inbox
    return [it for it in inbox.walk(ws) if it.get("kind") == SETUP_KIND
            and it.get("need") == need and it.get("state") in states]


def seen_text(seen: Optional[str]) -> Optional[str]:
    """What a step saw (`ask-setup --seen`), on one line and cut short."""
    text = " ".join(str(seen or "").split())
    if len(text) > MAX_SEEN:
        text = text[:MAX_SEEN - 3].rstrip() + "..."
    return text or None


def write_setup_item(ws: Path, need: str, *, why: str, found: Mapping[str, Any],
                     by: str) -> str:
    """The one setup item for `need`: written, or written again with every
    finding that waits for it now. One the owner answered and Ascender has
    not acted on yet (the preflight still said not ready) is not written
    again, and no second item is made: its answer is tried again on each
    run, and once no finding waits for it, it is done. Returns its ID."""
    from ascender import inbox
    ws = Path(ws)
    answered = setup_items(ws, need, states=("answered",))
    old = setup_items(ws, need)
    if answered and not old:
        return str(answered[0]["item_id"])
    cases = waiting_cases(ws, need)
    if old:
        day, key = str(old[0]["day"]), old[0].get("setup_key")
    else:
        day, key = ledger.now_text()[:10], [need, ledger.now_text()]
    cluster = {str(c.get("cluster_id")) for c in cases} or {ledger.CLUSTER}
    pools = sorted({str(c.get("pool_id")) for c in cases})
    rows = []
    for c in cases:
        w = c["wait_setup"]
        more = [f"the key's env var: {w['token_env']}"] if w.get("token_env") else []
        more += [f"the step saw: {w['seen']}"] if w.get("seen") else []
        rows.append(f'- {c["case_id"]}: "{inbox.heading_title(c.get("title")) or c["case_id"]}"'
                    + (f" ({'; '.join(more)})" if more else ""))
    seen = any(c["wait_setup"].get("seen") for c in cases)
    envs = sorted({str(c["wait_setup"]["token_env"]) for c in cases
                   if c["wait_setup"].get("token_env")})
    fix = str(found.get("fix") or "see what the preflight found, above")
    if seen:
        last = ("A step saw this problem itself (above), and the preflight can't check it. "
                f"So answer `choice: {FIXED}` once it is fixed: Ascender then runs its "
                f"preflight again (`ascender preflight`), and when it says `{need}` is ready, "
                "every finding above goes on.")
    else:
        last = (f"Once it is fixed, answer `choice: {FIXED}`. Ascender then runs its "
                f"preflight again (`ascender preflight`). When it says `{need}` is ready, "
                "every finding above goes on by itself. You need not answer at all: each "
                "scheduled run checks again, and goes on once it is fixed.")
    body = "\n".join([
        f"Ascender can't do a step until something on this machine, or in its access, "
        f"changes. This is not a question: there is nothing to decide, only something to "
        f"fix.",
        "",
        f"What is blocked: {ABILITY_WORDS[need]} (`{need}`).",
        f"What the study needed it for: {' '.join(str(why).split())}",
        f"What the preflight found: {found.get('why') or 'not ready'}.",
        f"What fixes it: {fix}",
        "",
        "Findings that wait for it:",
        *(rows or ["- none yet"]),
        "",
        last,
        "",
        f"In chat: `ascender inbox answer ITEM --choice {FIXED} --who <your name>`, with this "
        "item's ID."])
    header = {"need": need, "setup_key": key, "waiting": [c["case_id"] for c in cases]}
    if envs:
        header["token_envs"] = envs
    path, _ = inbox.write_item(
        ws, day=day, kind=SETUP_KIND, key=key, title=f"A setup fix is needed: "
                                                    f"{ABILITY_WORDS[need]}",
        body=body, choices=[{"choice": FIXED, "means": "I fixed it: check again now"}],
        cluster_id=sorted(cluster)[0], pool_id=pools[0] if len(pools) == 1 else ledger.CLUSTER,
        refs=[FILE] + [f"cases/{c['case_id']}" for c in cases],
        created_by=f"ascender case ask-setup ({by})", header=header, replace=True)
    return path.stem


def close_unwaited(ws: Path, *, by: str, doc: Optional[Mapping[str, Any]] = None,
                   why: Optional[str] = None, keep: Sequence[str] = (),
                   fixed: Sequence[str] = ()) -> list[str]:
    """Mark handled each open setup item that no finding waits for now: its
    ability is fixed (`doc` says ready), or its findings went another way
    (closed, moved on, or their wait cleared). Keeps the items in `keep`, and
    leaves one the owner answered for `ascender inbox apply`. `fixed`: the
    abilities whose waits `doc` just let go. Returns their IDs."""
    from ascender import inbox
    closed = []
    for need in ABILITIES:
        items = [it for it in setup_items(ws, need) if str(it["item_id"]) not in keep]
        if not items or waiting_cases(ws, need):
            continue
        ab = in_doc(doc, need) if doc is not None else None
        result = (f"fixed: the preflight says {need} is ready"
                  if need in fixed or (ab and ab.get("ready"))
                  else f"no finding waits for it now{': ' + why if why else ''}")
        for it in items:
            inbox.mark_handled(ws, str(it["item_id"]), by=str(by), result=result,
                               answer_digest=None)
            closed.append(str(it["item_id"]))
    return closed


def _event(kind: str, case: Mapping[str, Any], w: Mapping[str, Any], doc: Mapping[str, Any],
           *, by: str, why: str) -> dict[str, Any]:
    """A wait's end, as an event of its finding."""
    need = str(w["need"])
    return ledger.make(kind, who=str(by), source="agent", cluster_id=case["cluster_id"],
                       pool_id=case["pool_id"], case_id=case["case_id"],
                       key=[kind, need, w.get("at"), doc.get("at")],
                       detail={"need": need, "item_id": w.get("item_id"), "why": why})


def release(ws: Path, doc: Mapping[str, Any], *, by: str, keep: Sequence[str] = (),
            owner_need: Optional[str] = None) -> dict[str, list[str]]:
    """End every wait `doc` lets go (lets_go; `owner_need`: the ability whose
    setup item the owner answered `fixed`, which also ends a wait for that
    ability whose step saw the problem itself, and no other: the owner said
    nothing of the rest), end each wait asked at a stage the finding has
    left, and close the setup items no finding waits for now
    (close_unwaited; `keep` is the item being answered now: its answer
    records it)."""
    from ascender.cases import store
    ws = Path(ws)
    q = store.LocalWorkQueue(ws)
    released, fixed = [], set()
    for case in q.open_cases():
        w = case.get("wait_setup")
        if not isinstance(w, Mapping) or not w.get("need"):
            continue
        need = str(w["need"])
        if wait_of(case) is None:
            ev = _event(SETUP_WAIT_ENDED, case, w, doc, by=by,
                        why=f"the finding is at {case.get('stage')} now; the wait was asked "
                            f"at {w.get('stage')}")
        elif lets_go(in_doc(doc, need, w.get("token_env")), w,
                     owner=owner_need is not None and owner_need == need):
            ev = _event(SETUP_FIXED, case, w, doc, by=by,
                        why=f"the preflight ({doc.get('at')}) says {need} is ready")
            released.append(case["case_id"])
            fixed.add(need)
        else:
            continue
        case["wait_setup"] = None
        q.save(case)
        q.add_events(case["case_id"], [ev])
    return {"released": released, "closed": close_unwaited(ws, by=by, doc=doc, keep=keep,
                                                           fixed=sorted(fixed))}


def waiting_envs(ws: Path) -> list[str]:
    """The env var names the findings that wait for capture name."""
    return sorted({str(c["wait_setup"]["token_env"]) for c in waiting_cases(ws, "capture")
                   if c["wait_setup"].get("token_env")})


def run(workspace: Path, *, by: str = "ascender preflight",
        environ: Optional[Mapping[str, str]] = None, token_env: Optional[str] = None,
        probe: bool = True, connect_: Optional[Callable[[str, int, float], None]] = None,
        query_: Optional[Callable[[str, Optional[str], float], Mapping[str, Any]]] = None,
        keep: Sequence[str] = (), owner_need: Optional[str] = None) -> dict[str, Any]:
    """Check (each env var a waiting finding names too), write
    preflight.json, then end the waits it lets go. {doc, path, released,
    closed}."""
    from detectors.core import files
    ws = Path(workspace)
    doc = check(ws, environ=environ, token_env=token_env, token_envs=waiting_envs(ws),
                probe=probe, connect_=connect_, query_=query_)
    p = files.atomic_write_text(path(ws), json.dumps(doc, indent=1, sort_keys=True) + "\n")
    return {"doc": doc, "path": p, **release(ws, doc, by=by, keep=keep,
                                             owner_need=owner_need)}


def mark_owner_fixed(ws: Path, need: str, *, who: str, source: str,
                     item_id: Optional[str] = None) -> list[str]:
    """The owner said `need` is fixed, but the preflight in this session
    still says not ready (say, the key is only in the scheduled run's
    session). Keep their `fixed` on each finding that still waits for
    `need` (`owner_fixed` on its wait), so a later preflight that says ready
    lets it go on by itself, also a wait whose step saw the problem itself
    (lets_go). Each gets a `setup-said-fixed` event. A new ask (`ask-setup`)
    writes a new wait without it. Returns the findings marked."""
    from ascender.cases import store
    q = store.LocalWorkQueue(Path(ws))
    marked = []
    for case in waiting_cases(ws, need):
        w = dict(case["wait_setup"])
        if w.get("owner_fixed"):
            continue
        w["owner_fixed"] = {"who": str(who), "at": ledger.now_text(), "source": str(source)}
        case["wait_setup"] = w
        q.save(case)
        q.add_events(case["case_id"], [ledger.make(
            SETUP_SAID_FIXED, who=str(who), source=str(source),
            cluster_id=case["cluster_id"], pool_id=case["pool_id"], case_id=case["case_id"],
            at=w["owner_fixed"]["at"],
            detail={"need": need, "item_id": item_id or w.get("item_id"),
                    "why": "the owner said it is fixed; the preflight in that session "
                           "still said not ready, so a later one that says ready lets "
                           "it go on"})])
        marked.append(str(case["case_id"]))
    return marked


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def lines(res: Mapping[str, Any]) -> list[str]:
    doc = res["doc"]
    out = []
    rows = [(name, doc["abilities"][name]) for name in ABILITIES]
    rows[1:1] = [(f"capture ({var})", ab) for var, ab in (doc.get("capture_env") or {}).items()
                 if var != doc.get("token_env")]
    for name, ab in rows:
        if ab["ready"]:
            out.append(f"{name}: ready ({ab['why']}).")
        else:
            out.append(f"{name}: not ready: {ab['why']}.")
            out.append(f"  Fix: {ab['fix']}")
    out.append("No tool collects: " + "; ".join(f"{x['what']} ({x['why']})"
                                                for x in doc["not_collectable"]) + ".")
    for cid in res.get("released") or []:
        out.append(f"goes on: finding {cid} waited for a setup fix, and it is ready now.")
    for iid in res.get("closed") or []:
        out.append(f"closed: setup item {iid} (no finding waits for it now).")
    out.append(f"wrote: {FILE}")
    return out


def _cmd(args: argparse.Namespace, out: Callable[[str], None] = print) -> int:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    try:
        res = run(ws, by=args.by, token_env=args.token_env, probe=not args.no_probe)
    except PreflightError as exc:
        out(f"STOPPED: {exc}")
        return 1
    if args.json:
        out(json.dumps({**res["doc"], "released": res["released"], "closed": res["closed"]},
                       indent=1, sort_keys=True))
    else:
        for line in lines(res):
            out(line)
    return 0


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("preflight", help="check what this machine and session can do for a "
                                         "study (capture, log read, code fetch); the metrics "
                                         "key is only sent in one small read-only query, "
                                         "never shown or saved; writes preflight.json and "
                                         "lets go of the findings that waited for a fix now "
                                         "made")
    p.add_argument("--workspace", default=None)
    p.add_argument("--token-env", default=None, metavar="VAR",
                   help="the NAME of the env var that holds the metrics key for the "
                        f"capture tool (default: {DEFAULT_TOKEN_ENV}; each env var a waiting "
                        "finding names is checked too); its value is never read out")
    p.add_argument("--no-probe", action="store_true",
                   help="send nothing: don't check that Prometheus answers on its port, "
                        "and don't try the metrics key with a small read-only query")
    p.add_argument("--by", default="ascender preflight", help="who runs it")
    p.add_argument("--json", action="store_true", help="the same as data")
    p.set_defaults(func=_cmd)

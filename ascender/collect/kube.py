"""The kubectl allow-list, and the one place kubectl is started.

Only three argv shapes are ever run:

    kubectl --context CTX --namespace NS get TYPE --output json --request-timeout 30s
    kubectl --context CTX --namespace NS logs POD --container C --tail N
            --limit-bytes B --timestamps --request-timeout 30s
    kubectl --context CTX --namespace NS logs POD --container C
            --limit-bytes B --timestamps --request-timeout 30s

The third is the start of a log (no --tail: kubectl gives the first B
bytes). vLLM writes its version there when it starts, and the tail never
holds it. It is read once per new image (ascender.collect.vllm_info),
capped at HEAD_LIMIT_BYTES (owner's go, Nov 30, widening A7).

- The verb is `get` or `logs`. Nothing else (no apply, edit, exec, cp,
  port-forward, proxy, auth, config, ...).
- TYPE is one of RESOURCE_TYPES. Secrets are never on it, and are refused
  by name in every spelling.
- NS is a namespace of a declared pool (cluster.yaml). Adding one needs the
  owner's go, also under the standing rule, since it widens the daily reads
  (A6, A7). No --all-namespaces, no -A.
- CTX is the one context cluster.yaml names. Before the first call its
  server is read from the kubeconfig file (no program is started for that)
  and must match cluster.yaml's `kubernetes.server`.
- No shell. stdin is closed. The child gets only HOME, PATH and KUBECONFIG
  from the environment, so no Prometheus token reaches it.

`check_argv` enforces all of this and is called right before every start,
with a fake runner in tests too, so the tests prove the refusals.

**Discovery** (`ascender cluster discover`, owner 2026-12-07: writing
cluster.yaml "shouldn't be hand done"). Before cluster.yaml exists no
namespace is declared, so the first look needs three more reads. They are
allowed only with settings made by `discovery_settings` (never from
cluster.yaml, so the daily run never has them), and nothing else is
widened:

    kubectl --context CTX get inferencepools --all-namespaces
            --output json --request-timeout 30s
    kubectl --context CTX --namespace RNS
            get routes.route.openshift.io --output json --request-timeout 30s
    kubectl --context CTX --namespace openshift-config-managed
            get configmaps default-ingress-cert --output json --request-timeout 30s

The first lists every InferencePool (each one names its namespace, pod
selector and EPP). When the owner names the namespaces to look in (owner,
2026-12-07: "add a namespace option -- and allow more than one"), it is
not sent: `get inferencepools` in each named namespace goes by the usual
rules instead. The second finds the Prometheus (Thanos querier) URL on
OpenShift. RNS is `openshift-monitoring` unless the owner names others
(`route_namespaces`). The third (`ascender cluster discover ca`) is the
one named get: that one ConfigMap in that one namespace, for the CA that
signs the cluster's routes (OpenShift), so the Thanos route can be
trusted. Only its `ca-bundle.crt` is kept. After the owner picks pools,
`get` in the picked namespaces follows the usual rules. Discovery never
reads logs.

**The namespace listing** (owner, 2026-12-17). When the account may not
list InferencePools across every namespace (Forbidden) and the owner named
none, discovery lists the namespaces the account can reach, so the owner
can say which ones hold the pools:

    kubectl --context CTX get projects.project.openshift.io
            --output json --request-timeout 30s
    kubectl --context CTX get namespaces --output json --request-timeout 30s

The first is OpenShift's own list: only the namespaces the user may use.
The second is sent only when that type does not exist. Both carry names
only, and both are allowed only with discovery settings that name no
namespace. Nothing else is read across every namespace.
"""
from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

KUBECTL = "kubectl"
VERBS = ("get", "logs")

#: The resource types `get` may read (owner's go, Nov 21). Widening it needs a go.
RESOURCE_TYPES = (
    "pods",
    "deployments.apps",
    "statefulsets.apps",
    "leaderworkersets.leaderworkerset.x-k8s.io",
    "configmaps",
    "services",
    "httproutes.gateway.networking.k8s.io",
    "events",
    "inferencepools",
    "inferenceobjectives",
)
#: Never read, in any spelling. Checked on top of the allow-list.
NEVER = re.compile(r"^(secrets?|sec)(\..*)?$|serviceaccount|token", re.I)

REQUEST_TIMEOUT = "30s"
LOG_TAIL_LINES = 2000
LOG_LIMIT_BYTES = 1_000_000
#: The start of a log (no --tail): only this much is read.
HEAD_LIMIT_BYTES = 500_000
#: How long one kubectl call may take before it is stopped.
CALL_TIMEOUT_S = 60.0

#: Kubernetes names (DNS-1123 labels and subdomains).
NAME = re.compile(r"^[a-z0-9]([-a-z0-9.]{0,251}[a-z0-9])?$")
#: kubeconfig context names. `#` is in because an IBM Cloud IAM `oc login`
#: writes names like `default/c1-e-...:31234/IAM#avery@example.com`. The
#: context is its own argv item (no shell), and cluster.yaml writes it with
#: yaml.safe_dump, so none of these characters is read as anything else.
CONTEXT = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.:/@#-]{0,252}$")
_CONTEXT_FIRST = re.compile(r"[A-Za-z0-9]")
_CONTEXT_CHAR = re.compile(r"[A-Za-z0-9_.:/@#-]")
ENV_PASSED = ("HOME", "PATH", "KUBECONFIG")


class NotAllowed(RuntimeError):
    """A kubectl call outside the allow-list. Nothing was started."""


class KubeSetupError(RuntimeError):
    """cluster.yaml has no usable kubernetes block, or the kubeconfig's
    context points at another server. Nothing was started."""


#: Discovery only: the one type read across every namespace, and the one
#: namespace and type read to find Prometheus (OpenShift's Thanos querier).
DISCOVER_ALL_NAMESPACES_TYPE = "inferencepools"
PROM_ROUTE_NAMESPACE = "openshift-monitoring"
PROM_ROUTE_TYPE = "routes.route.openshift.io"
#: Discovery only: the one ConfigMap read by name, for the ingress CA (OpenShift).
INGRESS_CA_NAMESPACE = "openshift-config-managed"
INGRESS_CA_TYPE = "configmaps"
INGRESS_CA_NAME = "default-ingress-cert"
#: Discovery only, with no namespace named: the lists of the namespaces the
#: account can reach (OpenShift projects first, else namespaces).
NAMESPACE_LIST_TYPES = ("projects.project.openshift.io", "namespaces")


@dataclass(frozen=True)
class KubeSettings:
    context: str
    server: str
    namespaces: tuple[str, ...]
    #: True only from `discovery_settings`: the discovery reads are
    #: allowed, and logs are not.
    discovery: bool = False
    #: Discovery only: the namespaces whose routes may be read (Prometheus).
    route_namespaces: tuple[str, ...] = ()


def check_context_name(context: str, label: str) -> None:
    """Raise KubeSetupError unless `context` is a plain context name. The
    message says what is wrong with it and how to rename it."""
    if CONTEXT.fullmatch(context):
        return
    if not context:
        why = "it is empty"
    elif len(context) > 253:
        why = f"it is {len(context)} characters long (at most 253)"
    elif not _CONTEXT_FIRST.fullmatch(context[0]):
        why = f"it starts with {context[0]!r} (it must start with a letter or digit)"
    else:
        bad = next(ch for ch in context if not _CONTEXT_CHAR.fullmatch(ch))
        why = f"it holds {bad!r} (allowed: letters, digits and _ . : / @ # -)"
    raise KubeSetupError(
        f"{label} {context!r} is not a plain context name: {why}. Rename it with "
        f"`kubectl config rename-context {shlex.quote(context)} <plain-name>` and use "
        "the new name (nothing was read)")


def discovery_settings(context: str, server: str, namespaces: Sequence[str] = (),
                       route_namespaces: Sequence[str] = ()) -> KubeSettings:
    """Settings for `ascender cluster discover`: the kubeconfig's context
    and server (no cluster.yaml yet), the namespaces the owner picked or
    named (none at first), and the namespaces whose routes may be read to
    find Prometheus (default: openshift-monitoring)."""
    check_context_name(context, "context")
    rns = tuple(dict.fromkeys(route_namespaces)) or (PROM_ROUTE_NAMESPACE,)
    for ns in (*namespaces, *rns):
        if not NAME.match(ns):
            raise KubeSetupError(f"namespace {ns!r} is not a valid name")
    return KubeSettings(context=context, server=server.rstrip("/"),
                        namespaces=tuple(sorted(set(namespaces))), discovery=True,
                        route_namespaces=rns)


def settings_from(cluster_doc: Mapping[str, Any], namespaces: Sequence[str]) -> KubeSettings:
    """From cluster.yaml's `kubernetes: {context, server}` and the declared
    pools' namespaces."""
    k = cluster_doc.get("kubernetes")
    if not isinstance(k, Mapping) or not k.get("context") or not k.get("server"):
        raise KubeSetupError("cluster.yaml has no `kubernetes: {context: ..., server: ...}` "
                             "block; the collector does not guess which cluster to read")
    ctx, server = str(k["context"]), str(k["server"]).rstrip("/")
    check_context_name(ctx, "kubernetes.context")
    if not namespaces:
        raise KubeSetupError("no declared pool, so no namespace to read")
    for ns in namespaces:
        if not NAME.match(ns):
            raise KubeSetupError(f"namespace {ns!r} is not a valid name")
    return KubeSettings(context=ctx, server=server, namespaces=tuple(sorted(set(namespaces))))


# --------------------------------------------------------------------------- #
# The kubeconfig check (read as a file; no program is started)
# --------------------------------------------------------------------------- #


def kubeconfig_paths(environ: Optional[Mapping[str, str]] = None) -> list[Path]:
    env = os.environ if environ is None else environ
    raw = env.get("KUBECONFIG")
    if raw:
        return [Path(p).expanduser() for p in raw.split(os.pathsep) if p]
    return [Path(env.get("HOME", "~")).expanduser() / ".kube" / "config"]


def context_server(context: str, environ: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """The API server the context points at, from the kubeconfig files.
    Only `contexts` and `clusters` are read; `users` (which hold tokens) are
    never looked at or kept."""
    import yaml
    contexts: dict[str, str] = {}
    clusters: dict[str, str] = {}
    for path in kubeconfig_paths(environ):
        if not path.is_file():
            continue
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        for c in doc.get("contexts") or []:
            if isinstance(c, Mapping) and c.get("name") and isinstance(c.get("context"), Mapping):
                contexts.setdefault(str(c["name"]), str(c["context"].get("cluster") or ""))
        for c in doc.get("clusters") or []:
            if isinstance(c, Mapping) and c.get("name") and isinstance(c.get("cluster"), Mapping):
                clusters.setdefault(str(c["name"]), str(c["cluster"].get("server") or ""))
    cl = contexts.get(context)
    if not cl:
        return None
    server = clusters.get(cl)
    return server.rstrip("/") if server else None


def check_context(settings: KubeSettings, environ: Optional[Mapping[str, str]] = None) -> None:
    got = context_server(settings.context, environ)
    if got is None:
        raise KubeSetupError(f"context {settings.context!r} is not in the kubeconfig; log in "
                             "first (nothing was read)")
    if got != settings.server:
        raise KubeSetupError(f"context {settings.context!r} points at {got}, not at "
                             f"{settings.server} (cluster.yaml); nothing was read")


# --------------------------------------------------------------------------- #
# The allow-list
# --------------------------------------------------------------------------- #


def get_argv(settings: KubeSettings, namespace: str, rtype: str) -> list[str]:
    argv = [KUBECTL, "--context", settings.context, "--namespace", namespace, "get", rtype,
            "--output", "json", "--request-timeout", REQUEST_TIMEOUT]
    check_argv(argv, settings)
    return argv


def logs_argv(settings: KubeSettings, namespace: str, pod: str, container: str, *,
              tail: int = LOG_TAIL_LINES, limit_bytes: int = LOG_LIMIT_BYTES) -> list[str]:
    argv = [KUBECTL, "--context", settings.context, "--namespace", namespace, "logs", pod,
            "--container", container, "--tail", str(tail), "--limit-bytes", str(limit_bytes),
            "--timestamps", "--request-timeout", REQUEST_TIMEOUT]
    check_argv(argv, settings)
    return argv


def head_argv(settings: KubeSettings, namespace: str, pod: str, container: str, *,
              limit_bytes: int = HEAD_LIMIT_BYTES) -> list[str]:
    """The start of a container's log: the first `limit_bytes` bytes."""
    argv = [KUBECTL, "--context", settings.context, "--namespace", namespace, "logs", pod,
            "--container", container, "--limit-bytes", str(limit_bytes),
            "--timestamps", "--request-timeout", REQUEST_TIMEOUT]
    check_argv(argv, settings)
    return argv


def all_pools_argv(settings: KubeSettings) -> list[str]:
    """Discovery: every InferencePool, in every namespace."""
    argv = [KUBECTL, "--context", settings.context, "get", DISCOVER_ALL_NAMESPACES_TYPE,
            "--all-namespaces", "--output", "json", "--request-timeout", REQUEST_TIMEOUT]
    check_argv(argv, settings)
    return argv


def prom_route_argv(settings: KubeSettings,
                    namespace: str = PROM_ROUTE_NAMESPACE) -> list[str]:
    """Discovery: the routes in one namespace (default openshift-monitoring,
    for the Thanos querier)."""
    argv = [KUBECTL, "--context", settings.context, "--namespace", namespace, "get",
            PROM_ROUTE_TYPE, "--output", "json", "--request-timeout", REQUEST_TIMEOUT]
    check_argv(argv, settings)
    return argv


def ingress_ca_argv(settings: KubeSettings) -> list[str]:
    """Discovery: the one ConfigMap that holds the cluster's ingress CA."""
    argv = [KUBECTL, "--context", settings.context, "--namespace", INGRESS_CA_NAMESPACE, "get",
            INGRESS_CA_TYPE, INGRESS_CA_NAME, "--output", "json", "--request-timeout",
            REQUEST_TIMEOUT]
    check_argv(argv, settings)
    return argv


def namespace_list_argv(settings: KubeSettings, rtype: str) -> list[str]:
    """Discovery, with no namespace named: the namespaces the account can
    reach (`rtype` is one of NAMESPACE_LIST_TYPES)."""
    argv = [KUBECTL, "--context", settings.context, "get", rtype, "--output", "json",
            "--request-timeout", REQUEST_TIMEOUT]
    check_argv(argv, settings)
    return argv

def _discovery_shape(a: list[str], settings: KubeSettings) -> bool:
    """True for one of the discovery reads, with discovery settings."""
    if not settings.discovery:
        return False
    if not settings.namespaces and any(
            a == [KUBECTL, "--context", settings.context, "get", t, "--output", "json",
                  "--request-timeout", REQUEST_TIMEOUT] for t in NAMESPACE_LIST_TYPES):
        return True
    if a == [KUBECTL, "--context", settings.context, "get", DISCOVER_ALL_NAMESPACES_TYPE,
             "--all-namespaces", "--output", "json", "--request-timeout", REQUEST_TIMEOUT]:
        return True
    if a == [KUBECTL, "--context", settings.context, "--namespace", INGRESS_CA_NAMESPACE,
             "get", INGRESS_CA_TYPE, INGRESS_CA_NAME, "--output", "json", "--request-timeout",
             REQUEST_TIMEOUT]:
        return True
    return any(a == [KUBECTL, "--context", settings.context, "--namespace", ns, "get",
                     PROM_ROUTE_TYPE, "--output", "json", "--request-timeout", REQUEST_TIMEOUT]
               for ns in settings.route_namespaces)


def check_argv(argv: Sequence[str], settings: KubeSettings) -> None:
    """Raise NotAllowed unless argv is exactly one of the three shapes (or,
    with discovery settings, one of the discovery reads)."""
    a = list(argv)
    if not all(isinstance(x, str) for x in a):
        raise NotAllowed("every argument must be text")
    if _discovery_shape(a, settings):
        return
    if len(a) < 7 or a[0] != KUBECTL or a[1] != "--context" or a[3] != "--namespace":
        raise NotAllowed(f"refusing {a[:6]!r}: must start "
                         "`kubectl --context CTX --namespace NS <get|logs>`")
    if a[2] != settings.context:
        raise NotAllowed(f"context {a[2]!r} is not the declared one ({settings.context!r})")
    ns, verb = a[4], a[5]
    if ns not in settings.namespaces:
        raise NotAllowed(f"namespace {ns!r} is not a declared pool's namespace "
                         f"({', '.join(settings.namespaces)}); adding one needs a go (A7)")
    if verb not in VERBS:
        raise NotAllowed(f"verb {verb!r} is not allowed; only {', '.join(VERBS)}")
    if settings.discovery and verb != "get":
        raise NotAllowed("discovery reads no logs")
    if any(x in ("-A", "--all-namespaces") or x.startswith("--all-namespaces") for x in a):
        raise NotAllowed("--all-namespaces is never allowed")
    if verb == "get":
        rtype = a[6]
        want = [KUBECTL, "--context", settings.context, "--namespace", ns, "get", rtype,
                "--output", "json", "--request-timeout", REQUEST_TIMEOUT]
        if NEVER.search(rtype) or any(NEVER.search(p) for p in rtype.split(",")):
            raise NotAllowed(f"{rtype!r}: Secrets and tokens are never read")
        if rtype not in RESOURCE_TYPES:
            raise NotAllowed(f"resource type {rtype!r} is not on the list "
                             f"({', '.join(RESOURCE_TYPES)}); widening it needs a go")
        if a != want:
            raise NotAllowed(f"refusing {a!r}: `get` takes exactly one type, json output, "
                             "and nothing else (no names, selectors or other flags)")
        return
    # logs: the tail (16 arguments) or the start (14)
    if len(a) == 14:
        _check_head(a)
        return
    if len(a) != 16:
        raise NotAllowed(f"refusing {a!r}: not one of the two `logs` shapes")
    pod, container = a[6], a[8]
    if not NAME.match(pod) or not NAME.match(container):
        raise NotAllowed(f"pod {pod!r} or container {container!r} is not a valid name")
    if not (a[7] == "--container" and a[9] == "--tail" and a[11] == "--limit-bytes"
            and a[13] == "--timestamps" and a[14] == "--request-timeout"
            and a[15] == REQUEST_TIMEOUT):
        raise NotAllowed(f"refusing {a!r}: not the one `logs` shape")
    try:
        tail, limit = int(a[10]), int(a[12])
    except ValueError:
        raise NotAllowed("--tail and --limit-bytes must be numbers") from None
    if not (0 < tail <= LOG_TAIL_LINES and 0 < limit <= LOG_LIMIT_BYTES):
        raise NotAllowed(f"log caps too large: tail {tail} (max {LOG_TAIL_LINES}), "
                         f"bytes {limit} (max {LOG_LIMIT_BYTES})")


def _check_head(a: list[str]) -> None:
    pod, container = a[6], a[8]
    if not NAME.match(pod) or not NAME.match(container):
        raise NotAllowed(f"pod {pod!r} or container {container!r} is not a valid name")
    if not (a[7] == "--container" and a[9] == "--limit-bytes" and a[11] == "--timestamps"
            and a[12] == "--request-timeout" and a[13] == REQUEST_TIMEOUT):
        raise NotAllowed(f"refusing {a!r}: not one of the two `logs` shapes")
    try:
        limit = int(a[10])
    except ValueError:
        raise NotAllowed("--limit-bytes must be a number") from None
    if not 0 < limit <= HEAD_LIMIT_BYTES:
        raise NotAllowed(f"log start cap too large: bytes {limit} (max {HEAD_LIMIT_BYTES})")


# --------------------------------------------------------------------------- #
# Starting kubectl
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Result:
    argv: tuple[str, ...]
    exit_code: Optional[int]
    stdout: str
    stderr: str
    failed_to: Optional[str] = None       # None, "start" or "timeout"
    elapsed_s: float = 0.0


Runner = Callable[[Sequence[str], Mapping[str, str], float], Result]


def child_env(environ: Optional[Mapping[str, str]] = None) -> dict[str, str]:
    env = os.environ if environ is None else environ
    return {k: env[k] for k in ENV_PASSED if k in env}


def subprocess_runner(argv: Sequence[str], env: Mapping[str, str], timeout: float) -> Result:
    import time
    exe = shutil.which(KUBECTL, path=env.get("PATH"))
    if exe is None:
        return Result(tuple(argv), None, "", "kubectl not found on PATH", "start")
    t0 = time.monotonic()
    try:
        done = subprocess.run([exe, *argv[1:]], shell=False, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", timeout=timeout, check=False, env=dict(env))
    except subprocess.TimeoutExpired:
        return Result(tuple(argv), None, "", f"stopped after {timeout:g} seconds", "timeout",
                      time.monotonic() - t0)
    except OSError as exc:
        return Result(tuple(argv), None, "", f"{type(exc).__name__}: {exc}", "start")
    return Result(tuple(argv), done.returncode, done.stdout or "", done.stderr or "", None,
                  time.monotonic() - t0)


def run_kubectl(argv: Sequence[str], settings: KubeSettings, *,
                runner: Runner = subprocess_runner, timeout: float = CALL_TIMEOUT_S,
                environ: Optional[Mapping[str, str]] = None) -> Result:
    """Check argv, then start kubectl. The only place it is started."""
    check_argv(argv, settings)
    return runner(list(argv), child_env(environ), timeout)


# --------------------------------------------------------------------------- #
# Reading a reply: never empty-means-zero
# --------------------------------------------------------------------------- #

LOGIN_EXPIRED = "login expired or missing"
#: The account may not make this read (RBAC). Discovery falls back on it.
FORBIDDEN = "Forbidden"


def why_failed(r: Result) -> Optional[str]:
    """None when kubectl answered. Otherwise a short reason."""
    if r.failed_to == "start":
        return f"kubectl could not start: {r.stderr}"
    if r.failed_to == "timeout":
        return f"timed out: {r.stderr}"
    if r.exit_code == 0:
        return None
    err = r.stderr.strip()
    low = err.lower()
    if "forbidden" in low:
        return FORBIDDEN
    if "unauthorized" in low or "must be logged in" in low or "provide credentials" in low:
        return LOGIN_EXPIRED
    if "doesn't have a resource type" in low or "the server could not find the requested" in low:
        return "no such resource type on this cluster"
    first = err.splitlines()[0] if err else f"exit code {r.exit_code}"
    return f"kubectl failed: {first[:300]}"

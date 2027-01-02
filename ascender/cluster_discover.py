"""Draft cluster.yaml from the cluster itself (owner, 2026-12-07: writing
cluster.yaml "shouldn't be hand done -- the agent with kubectl access
should be able to do it").

    ascender cluster discover find  --workspace W [--context CTX] [--namespace NS ...]
          [--route-namespace NS ...] [--from-deployments] [--confirm]
    ascender cluster discover draft --workspace W --pick NS/NAME ... --cluster-id ID
          --token-file PATH --by WHO [--id NS/NAME=ID ...] [--prometheus-url URL]
          [--ca-bundle PATH] [--confirm]
    ascender cluster discover ca --workspace W [--context CTX] [--out PATH]
          [--cluster-id ID] [--replace] [--confirm]
    ascender cluster discover approve --workspace W --digest D --who W --quote "..."

**1. Find.** Reads the kubeconfig file for the context (default: its
current context) and the server it points at. No program is started for
that, and the `users` part (tokens) is never read. Then read-only kubectl
calls (ascender.collect.kube, discovery settings): every InferencePool in
every namespace, or, with `--namespace` (repeat it), only in those; and, on
OpenShift, the routes in openshift-monitoring (or the `--route-namespace`
ones), for the Prometheus URL: the `thanos-querier` route first, else a
route whose name holds `thanos` or `prometheus`. Writes
`cluster-discover/found.json` and lists the pools. Without `--confirm` it
only says which reads it would make.

With `--from-deployments --namespace NS ...` no InferencePool is read
(owner, 2026-12-16: for an account with no InferencePool read). The pools
come from the EPP deployments' `--pool-name` arguments in the named
namespaces; each pool's servers are the role its EPPs name (their
component label, else the word prefill or decode in a name), split by
name when two pools could take the same servers; its pod selector is the
one label that separates its servers from the rest of the namespace, and
its EPP service the service in front of its own EPPs. The reads
are the draft step's four types per named namespace, plus the routes.
found.json then carries `pools_from: "deployments"` and the notes say what
was derived and what a name gave away.

**The fallback** (owner, 2026-12-17). When the InferencePool read answers
Forbidden (and only then: a missing type, an expired login, a timeout or
any other error stops as before), `find` falls back by itself:

- With `--namespace`: if the read is Forbidden in any named namespace,
  the InferencePools it did read are dropped, and the pools come from the
  EPP deployments in every named namespace, as with `--from-deployments`.
  One source only, never both. found.json says `pools_from: "deployments"`
  and `fell_back` (where it read, where it was Forbidden, and the one line
  the owner is told). The yes for the find covers this: the preview shows
  these reads under "only if the InferencePool read answers Forbidden".
- With no namespace named: it stops (NeedNamespaces). It lists the
  namespaces the account can reach (OpenShift projects, else namespaces;
  names only), so the owner can say which ones hold the pools, and the
  find is shown again with `--namespace`. It never reads deployments
  across every namespace.

**2. Draft.** The owner picks pools (each one an InferencePool, by
`namespace/name` or its number in the list). Two InferencePools given the
same `--id` are one pool behind two routers (prefill and decode). Only the
picked namespaces are read, with `get` of deployments, statefulsets,
leaderworkersets and services. From them:

- the pool's servers: workloads whose pod template carries every label of
  the InferencePool's selector; `expected_servers` and `expected_pods` (by
  the role label) from their replica counts. The StatefulSets a
  LeaderWorkerSet makes are not counted again;
- `model`: the vLLM container's `--served-model-name`, else `--model`,
  else the word after `serve`;
- `gpu_type`: the pod template's `nvidia.com/gpu.product` node selector or
  affinity (often not there; the cost draft reads it from DCGM later);
- `server_label`: only when the namespace holds another InferencePool,
  picked or not, one selector label that tells them apart (an unpicked
  pool's vLLM servers carry the same namespace, and the pool twin needs
  the label to find its own pods). It is taken from the pod
  selector, not from the metrics, so the probe (`ascender record probe`)
  checks that the vLLM series carry it;
- EPPs: the InferencePool's EPP service, then the deployments that service
  selects: `active`. Other deployments with `--pool-name` of the pool:
  `spare`. The EPP name is the pod's `app.kubernetes.io/name` label (what
  the Prometheus series carry), else the deployment's name.

- overlaps: each set of InferencePools in one read namespace whose
  selectors match the same workloads, picked or not (issue #421). The
  notes say how many servers they share, all or part of each, and which
  was not picked, and ask the owner once per set: one pool (the same
  `--id`), drop one, or keep both. Nothing extra is read for it.

What cannot be told is left out and said. The draft is
`cluster-discover/draft/cluster.yaml`, checked with the loader every
command uses, and `draft.json` (its sha256 and the plain words). Nothing
is in use yet.

With `--ca-bundle PATH` the draft's `prometheus:` block also gets
`ca_bundle:` (the full path), for a Thanos route signed by the cluster's
own CA.

**The CA (`ca`).** A Thanos route signed by the cluster's own CA (common
on OpenShift) fails every Prometheus request with
`CERTIFICATE_VERIFY_FAILED: self-signed certificate in certificate chain`
until `prometheus.ca_bundle` names that CA. `ca` reads it with one named
get: the `default-ingress-cert` ConfigMap in `openshift-config-managed`.
Only its `ca-bundle.crt` is kept; nothing else of the reply is printed or
saved. The text must be PEM certificates and nothing else. It is written
(mode 0644, atomic) to `--out`, by default
`~/.ascender/<cluster_id>-ingress-ca.pem`, never over another file
without `--replace`. Each certificate's subject and issuer are printed,
then the next step: `cluster change draft --set-ca-bundle` (or, before
cluster.yaml exists, `discover draft --ca-bundle`). Once cluster.yaml
names a `kubernetes.server`, a context that points elsewhere is refused,
in the preview too. With no `--context`, it reads with cluster.yaml's
`kubernetes.context` (else the kubeconfig's current one).
Without `--confirm` it only says which read it would make.

**3. The owner's yes.** `approve` writes it as the workspace's
cluster.yaml: the owner's name, their words word for word, holding the
draft's short code (the sha256's first 12 characters). Refused unattended,
for anyone but a person, and when cluster.yaml already exists: then the
draft goes through `ascender cluster change draft --file` (a diff and the
owner's go, as for every other change). Writes a `cluster-yaml-created`
event.

Every step is safe to run twice. Nothing here writes to the cluster.
"""
from __future__ import annotations

import binascii
import hashlib
import json
import os
import re
import ssl
import tempfile
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from ascender import ledger, unattended
from ascender.collect import infer, kube
from detectors.core import files, scope

ROOT = "cluster-discover"
FOUND = "found.json"
DRAFT = "draft"
SCHEMA_FOUND = "cluster-discover-found/1"
SCHEMA_DRAFT = "cluster-discover-draft/1"
CREATED = "cluster-yaml-created"
CODE_LEN = 12
#: What the draft step reads in each picked namespace.
DRAFT_TYPES = ("deployments.apps", "statefulsets.apps",
               "leaderworkersets.leaderworkerset.x-k8s.io", "services")
#: The types the daily run reads in a declared namespace (for the words).
DAILY_TYPES = kube.RESOURCE_TYPES
ROLE_KEY = "llm-d.ai/role"
GPU_KEY = "nvidia.com/gpu.product"
EPP_APP_LABEL = "app.kubernetes.io/name"
THANOS_ROUTE = "thanos-querier"
#: A route with one of these in its name may be a Prometheus (after thanos-querier).
PROM_ROUTE_WORDS = ("thanos", "prometheus")
_POOL_SUFFIXES = ("-inference-pool", "-inferencepool", "-pool", "-ip")


class DiscoverError(ValueError):
    pass


class NeedNamespaces(DiscoverError):
    """The InferencePool read across every namespace answered Forbidden.
    `namespaces`: the namespaces the account can reach (None when they
    could not be listed; `why` then says why)."""

    def __init__(self, message: str, namespaces: Optional[list[str]], why: str = ""):
        super().__init__(message)
        self.namespaces = namespaces
        self.why = why


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def folder(ws: Path) -> Path:
    return Path(ws) / ROOT


def _meta(obj: Mapping[str, Any]) -> Mapping[str, Any]:
    return obj.get("metadata") or {}


def _y(value: Any) -> str:
    """One YAML value on one line (flow style)."""
    s = yaml.safe_dump(value, default_flow_style=True, width=10 ** 6, sort_keys=False)
    if s.endswith("\n...\n"):
        s = s[:-5]
    return s.strip()


def current_context(environ: Optional[Mapping[str, str]] = None) -> Optional[str]:
    """The kubeconfig's current-context (first file that names one)."""
    for path in kube.kubeconfig_paths(environ):
        if not path.is_file():
            continue
        doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        cc = doc.get("current-context") if isinstance(doc, Mapping) else None
        if cc:
            return str(cc)
    return None


def _read(argv: Sequence[str], settings: kube.KubeSettings, runner: kube.Runner,
          environ: Optional[Mapping[str, str]]) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """(the reply as JSON, None) or (None, why it failed)."""
    r = kube.run_kubectl(argv, settings, runner=runner, environ=environ)
    why = kube.why_failed(r)
    if why:
        return None, why
    try:
        doc = json.loads(r.stdout or "{}")
    except json.JSONDecodeError:
        return None, "kubectl did not return JSON"
    return (doc if isinstance(doc, dict) else {}), None


# --------------------------------------------------------------------------- #
# Reading an InferencePool (v1 and v1alpha2)
# --------------------------------------------------------------------------- #


def pool_entry(obj: Mapping[str, Any]) -> dict[str, Any]:
    """What discovery keeps of one InferencePool."""
    spec = obj.get("spec") or {}
    ref = spec.get("endpointPickerRef") or spec.get("extensionRef") or {}
    epp = str(ref.get("name")) if isinstance(ref, Mapping) and ref.get("name") else None
    ports = spec.get("targetPorts")
    port = None
    if isinstance(ports, list) and ports and isinstance(ports[0], Mapping):
        port = ports[0].get("number")
    elif spec.get("targetPortNumber") is not None:
        port = spec.get("targetPortNumber")
    return {"namespace": str(_meta(obj).get("namespace") or ""),
            "name": str(_meta(obj).get("name") or ""),
            "api_version": str(obj.get("apiVersion") or ""),
            "selector": infer.pool_selector(obj), "epp_service": epp, "port": port}


def thanos_url(routes: Optional[Mapping[str, Any]]) -> Optional[str]:
    for r in infer.items(routes):
        if _meta(r).get("name") == THANOS_ROUTE:
            host = (r.get("spec") or {}).get("host")
            if host:
                return f"https://{host}"
    return None


def prom_routes(ns: str, routes: Optional[Mapping[str, Any]]) -> list[dict[str, str]]:
    """The routes in one namespace that may be a Prometheus, thanos-querier first."""
    out = []
    for r in infer.items(routes):
        name = str(_meta(r).get("name") or "")
        host = (r.get("spec") or {}).get("host")
        if host and (name == THANOS_ROUTE or any(w in name.lower() for w in PROM_ROUTE_WORDS)):
            out.append({"namespace": ns, "name": name, "url": f"https://{host}"})
    return sorted(out, key=lambda c: c["name"] != THANOS_ROUTE)


# --------------------------------------------------------------------------- #
# 1. Find
# --------------------------------------------------------------------------- #


def _pool_argvs(s: kube.KubeSettings) -> list[list[str]]:
    """Every namespace, or only the named ones."""
    if not s.namespaces:
        return [kube.all_pools_argv(s)]
    return [kube.get_argv(s, ns, kube.DISCOVER_ALL_NAMESPACES_TYPE) for ns in s.namespaces]


def find_reads(context: str, namespaces: Sequence[str] = (),
               route_namespaces: Sequence[str] = ()) -> list[str]:
    s = kube.discovery_settings(context, "https://unused", namespaces, route_namespaces)
    return ([" ".join(a) for a in _pool_argvs(s)]
            + [" ".join(kube.prom_route_argv(s, ns)) for ns in s.route_namespaces])


def fallback_reads(context: str, namespaces: Sequence[str] = ()) -> list[str]:
    """The reads `find` makes only if the InferencePool read answers
    Forbidden: with namespaces, the draft step's four types in each of them
    (the pools then come from the EPP deployments); with none, the lists of
    the namespaces the account can reach."""
    s = kube.discovery_settings(context, "https://unused", namespaces)
    if s.namespaces:
        return [" ".join(kube.get_argv(s, ns, t)) for ns in s.namespaces for t in DRAFT_TYPES]
    return [" ".join(kube.namespace_list_argv(s, t)) for t in kube.NAMESPACE_LIST_TYPES]


def settings_for(context: Optional[str], environ: Optional[Mapping[str, str]] = None,
                 namespaces: Sequence[str] = (),
                 route_namespaces: Sequence[str] = ()) -> kube.KubeSettings:
    ctx = context or current_context(environ)
    if not ctx:
        raise DiscoverError("the kubeconfig names no current context; give --context (log in "
                            "first)")
    server = kube.context_server(ctx, environ)
    if not server:
        raise DiscoverError(f"context {ctx!r} is not in the kubeconfig; log in first (nothing "
                            "was read)")
    return kube.discovery_settings(ctx, server, namespaces, route_namespaces)


def find(ws: Path, *, context: Optional[str] = None, namespaces: Sequence[str] = (),
         route_namespaces: Sequence[str] = (), runner: kube.Runner = kube.subprocess_runner,
         environ: Optional[Mapping[str, str]] = None, at: Optional[str] = None) -> dict[str, Any]:
    """The discovery reads; writes cluster-discover/found.json. With
    `namespaces`, InferencePools are listed only there; with
    `route_namespaces`, routes are read there instead of openshift-monitoring.

    When the InferencePool read answers Forbidden: with `namespaces`, the
    pools come from the EPP deployments in all of them instead
    (`pools_from: "deployments"`, with `fell_back`); with none, it stops
    with NeedNamespaces, which lists the namespaces the account can reach."""
    from ascender.bootstrap import fastscope
    s = settings_for(context, environ, namespaces, route_namespaces)
    fastscope.gate_read(ws, "the InferencePool find", server=s.server, find="inferencepools",
                        find_namespaces=s.namespaces)
    pools: list[dict[str, Any]] = []
    forbidden_in: list[str] = []
    for argv in _pool_argvs(s):
        doc, why = _read(argv, s, runner, environ)
        if why == kube.FORBIDDEN and s.namespaces:
            forbidden_in.append(argv[4])
            continue
        if why == kube.FORBIDDEN:
            _need_namespaces(ws, s, runner, environ)
        if why:
            if why == "no such resource type on this cluster":
                why = ("this cluster has no InferencePool type; Ascender watches "
                       "InferencePools, so there is nothing to find")
            where = f" in {argv[4]}" if s.namespaces else ""
            raise DiscoverError(f"could not list the InferencePools{where}: {why}")
        pools.extend(pool_entry(o) for o in infer.items(doc))
    if forbidden_in:
        return _fall_back(ws, s, forbidden_in, runner, environ, at)
    pools = sorted((p for p in pools if p["namespace"] and p["name"]),
                   key=lambda p: (p["namespace"], p["name"]))
    url, prom_from, candidates = _prom_lookup(s, runner, environ)
    for i, p in enumerate(pools, 1):
        p["number"] = i
    out = {"schema": SCHEMA_FOUND, "at": at or ledger.now_text(), "context": s.context,
           "server": s.server, "namespaces": list(s.namespaces),
           "route_namespaces": list(s.route_namespaces), "pools": pools,
           "pools_from": "inferencepools",
           "prometheus_url": url, "prometheus_from": prom_from,
           "prometheus_candidates": candidates}
    files.atomic_write_text(folder(ws) / FOUND, json.dumps(out, indent=2, sort_keys=True) + "\n")
    return out


def fell_back_note(namespaces: Sequence[str], forbidden_in: Sequence[str]) -> str:
    """The one line the owner is told when the pools came from the EPP
    deployments because the InferencePool read answered Forbidden."""
    where = "" if set(forbidden_in) >= set(namespaces) else f" in {', '.join(forbidden_in)}"
    return (f"Your account may not list InferencePools{where}, so Ascender found the pools "
            f"from the EPP deployments in {', '.join(namespaces)} instead.")


def _fall_back(ws: Path, s: kube.KubeSettings, forbidden_in: Sequence[str],
               runner: kube.Runner, environ: Optional[Mapping[str, str]],
               at: Optional[str]) -> dict[str, Any]:
    """The InferencePool read answered Forbidden in `forbidden_in`: the
    pools come from the EPP deployments in every named namespace instead,
    never from both. The fast path's yes covers this only when it named
    the fallback (`find_fallback`)."""
    from ascender.bootstrap import fastscope
    fastscope.gate_read(ws, "the find from the EPP deployments", server=s.server,
                        find="deployments", find_namespaces=s.namespaces, find_fallback=True)
    replies, notes, first = _deployments_reads(s, s.namespaces, runner, environ)
    if not replies:
        raise DiscoverError(
            f"could not list the InferencePools in {', '.join(forbidden_in)} (Forbidden), "
            "and nothing could be read from the EPP deployments either (first: "
            f"{first or 'no reply'}); ask the owner which namespaces their login can read")
    fell_back = {"namespaces": list(s.namespaces), "forbidden_in": list(forbidden_in),
                 "why": kube.FORBIDDEN, "note": fell_back_note(s.namespaces, forbidden_in)}
    return _write_deployments_found(ws, s, replies, notes, runner, environ, at,
                                    fell_back=fell_back)


def reachable_namespaces(s: kube.KubeSettings, runner: kube.Runner,
                         environ: Optional[Mapping[str, str]]
                         ) -> tuple[Optional[list[str]], str]:
    """(the namespaces the account can reach, "") or (None, why they could
    not be listed). OpenShift projects first (only the namespaces the user
    may use); when that type does not exist, the namespaces. A projects
    read that is refused (Forbidden or any other error) stops here on
    purpose, without trying the namespaces: an account refused its own
    project list is almost always refused the wider namespace list too,
    and the owner names the namespaces either way."""
    why = "no reply"
    for rtype in kube.NAMESPACE_LIST_TYPES:
        doc, why = _read(kube.namespace_list_argv(s, rtype), s, runner, environ)
        if why == "no such resource type on this cluster" \
                and rtype != kube.NAMESPACE_LIST_TYPES[-1]:
            continue
        if why:
            return None, f"{rtype}: {why}"
        return sorted({str(_meta(o).get("name")) for o in infer.items(doc)
                       if _meta(o).get("name")}), ""
    return None, why or "no reply"


def _need_namespaces(ws: Path, s: kube.KubeSettings, runner: kube.Runner,
                     environ: Optional[Mapping[str, str]]) -> None:
    """The InferencePool read across every namespace answered Forbidden.
    List the namespaces the account can reach, and stop: the owner names
    the ones that hold the pools."""
    from ascender.bootstrap import fastscope
    fastscope.gate_read(ws, "the namespace list", server=s.server, find="list-namespaces",
                        find_fallback=True)
    nss, why = reachable_namespaces(s, runner, environ)
    head = ("your account may not list InferencePools across every namespace "
            "(Forbidden). ")
    if nss is None:
        got = f"Ascender could not list the namespaces it can reach either ({why}). "
    elif not nss:
        got = "The list of namespaces it can reach is empty. "
    else:
        got = f"It can reach these namespaces: {', '.join(nss)}. "
    raise NeedNamespaces(
        head + got + "Ask the owner which ones hold the pools, then show the reads again "
        "with --namespace NS (repeat it for each): `ascender cluster discover find "
        "--workspace <folder> --namespace NS`. Nothing was saved", nss, why)


def _prom_lookup(s: kube.KubeSettings, runner: kube.Runner,
                 environ: Optional[Mapping[str, str]]) -> tuple[Optional[str], str,
                                                                list[dict[str, str]]]:
    """(the Prometheus URL, where it came from, every candidate), from the
    routes in the route namespaces."""
    candidates: list[dict[str, str]] = []
    failed: list[str] = []
    no_type = False
    for ns in s.route_namespaces:
        routes, rwhy = _read(kube.prom_route_argv(s, ns), s, runner, environ)
        if rwhy == "no such resource type on this cluster":
            no_type = True
            break
        if rwhy:
            failed.append(f"{ns}: {rwhy}")
            continue
        candidates.extend(prom_routes(ns, routes))
    candidates.sort(key=lambda c: c["name"] != THANOS_ROUTE)
    where = ", ".join(s.route_namespaces)
    url = candidates[0]["url"] if candidates else None
    if url:
        prom_from = f"route {candidates[0]['name']} in {candidates[0]['namespace']}"
    elif no_type:
        prom_from = "not OpenShift (no routes); ask the owner for the URL"
    elif failed:
        prom_from = (f"the route read failed ({'; '.join(failed)}); ask the owner for the "
                     "URL")
    else:
        prom_from = f"no Prometheus or Thanos route in {where}; ask the owner"
    return url, prom_from, candidates


def load_found(ws: Path) -> dict[str, Any]:
    p = folder(ws) / FOUND
    if not p.is_file():
        raise DiscoverError(f"no {ROOT}/{FOUND} yet; run `ascender cluster discover find "
                            "--confirm` first")
    doc = json.loads(p.read_text(encoding="utf-8"))
    if doc.get("schema") != SCHEMA_FOUND:
        raise DiscoverError(f"{ROOT}/{FOUND} is not a {SCHEMA_FOUND} file; run find again")
    return doc


def found_words(found: Mapping[str, Any]) -> list[str]:
    lines = [f"context {found['context']} ({found['server']})"]
    fell_back = found.get("fell_back")
    if isinstance(fell_back, Mapping) and fell_back.get("note"):
        lines.append(str(fell_back["note"]))
    elif found.get("pools_from") == "deployments":
        lines.append("pools from the EPP deployments' --pool-name arguments (no "
                     "InferencePool was read)")
    if not found["pools"]:
        nss = found.get("namespaces") or []
        where = ", ".join(nss) if nss else "any namespace you can read"
        if found.get("pools_from") == "deployments":
            lines.append(f"no EPP deployment (no --pool-name argument) in {where}")
        else:
            lines.append(f"no InferencePool found in {where}")
    for p in found["pools"]:
        sel = ", ".join(f"{k}={v}" for k, v in sorted(p["selector"].items())) or "no selector"
        lines.append(f"{p['number']}. {p['namespace']}/{p['name']}: pods with {sel}; EPP "
                     f"service {p['epp_service'] or 'not named'}")
    for n in found.get("notes") or []:
        lines.append(f"  note: {n}")
    lines.append("Prometheus: " + (found["prometheus_url"] or "not found")
                 + f" ({found['prometheus_from']})")
    others = (found.get("prometheus_candidates") or [])[1:]
    for c in others:
        lines.append(f"  also: {c['url']} (route {c['name']} in {c['namespace']})")
    return lines


# --------------------------------------------------------------------------- #
# 1b. Find without the InferencePool read: the pools from the EPP deployments
# --------------------------------------------------------------------------- #


def _is_role_key(key: str) -> bool:
    """A label key that may hold the server role: llm-d.ai/role, or any key
    whose last part is `role` or ends in `_role` or `-role` (for example
    `pd_role`, `example.com/pd-role`). The caller still checks the value."""
    tail = key.rsplit("/", 1)[-1]
    return key == ROLE_KEY or tail == "role" or tail.endswith(("_role", "-role"))


def _tpl_role(tpl: Mapping[str, Any]) -> Optional[str]:
    """This template's prefill/decode role label, else None."""
    for k, v in _labels(tpl).items():
        if _is_role_key(k) and v in ("prefill", "decode"):
            return str(v)
    return None


def _is_server_template(tpl: Mapping[str, Any]) -> bool:
    """Does this pod template look like a vLLM server: a prefill/decode role
    label, or a model argument? EPPs, proxies, coordinators and test bots
    carry neither, and llm-d's own components (a tokenizer, a renderer) say
    so with the `llm-d.ai/component` label even when they name a model."""
    if _labels(tpl).get("llm-d.ai/component"):
        return False
    if _tpl_role(tpl) is not None:
        return True
    return model_of(tpl) is not None


def _epp_component_role(d: Mapping[str, Any]) -> Optional[str]:
    """The pool's role from the EPP deployment's component label
    (`epp-prefill` / `epp-decode`), else None."""
    v = _labels((d.get("spec") or {}).get("template") or {}).get(
        "app.kubernetes.io/component")
    if v == "epp-prefill":
        return "prefill"
    if v == "epp-decode":
        return "decode"
    return None


def _selector_for(servers: Sequence[Mapping[str, Any]],
                  others: Sequence[Mapping[str, Any]],
                  non_servers: Sequence[Mapping[str, Any]]) -> dict[str, str]:
    """The pool's pod selector, as the InferencePool would have given it:
    the one label every server template carries with one value that no
    other pool's server and no non-server workload carries. Empty when no
    one label separates the pool (the first key in alphabetical order
    wins, so the choice is stable)."""
    keys = sorted({k for t in servers for k, v in _labels(t).items()
                   if isinstance(v, str)})
    taken = {(k, v) for t in (*others, *non_servers) for k, v in _labels(t).items()
             if isinstance(v, str)}
    for k in keys:
        vals = {_labels(t).get(k) for t in servers}
        if len(vals) == 1 and None not in vals:
            v = next(iter(vals))
            if (k, v) not in taken:
                return {k: str(v)}
    return {}


def _pool_role(pn: str, ds: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """The role a pool's EPPs name: their component label, else the word
    prefill or decode in the pool's or an EPP's name, else None (a pool
    that serves both). EPPs whose labels name both roles make a pool that
    serves both, whatever its name says."""
    roles = {_epp_component_role(d) for d in ds} - {None}
    if len(roles) == 1:
        return next(iter(roles))
    if len(roles) > 1:
        return None
    for word in ("prefill", "decode"):
        if word in pn or any(word in str(_meta(d).get("name") or "") for d in ds):
            return word
    return None


def _names_pool(pn: str, workload: str, tpl: Mapping[str, Any]) -> bool:
    """Does this server name pool `pn`: its workload name is the pool name
    or starts with it (then a dash), or one of its labels has the pool name
    as its value?"""
    if workload == pn or workload.startswith(pn + "-"):
        return True
    return any(v == pn for v in _labels(tpl).values())


def _pools_from_deployments(namespaces: Sequence[str],
                            replies: Mapping[str, Mapping[str, Any]]
                            ) -> tuple[list[dict[str, Any]], list[str]]:
    """(pool entries, notes) from each namespace's workloads and services:
    one pool per --pool-name the EPP deployments give. A server goes to the
    pools whose role it has (`_pool_role`; a pool with no role takes either);
    when that leaves more than one, to the one it names (`_names_pool`; the
    longest pool name wins). Its selector comes from the servers' labels;
    its EPP service is the service in front of its own EPPs and nothing
    else."""
    out: list[dict[str, Any]] = []
    notes: list[str] = []
    for ns in namespaces:
        reps = replies.get(ns) or {}
        workloads = _workloads(reps)
        templates = [t for kind, w in workloads for t, _n in _templates(w, kind)]
        deploys = [w for kind, w in workloads if kind == "deploy"]
        by_pool: dict[str, list[Mapping[str, Any]]] = {}
        for d in deploys:
            pn = infer.pool_name_arg(d)
            if pn is not None:
                by_pool.setdefault(str(pn), []).append(d)
        if "deployments.apps" not in reps:
            notes.append(f"{ns}: its deployments could not be read, so no EPP and no pool "
                         "could be found here")
            continue
        if not by_pool:
            notes.append(f"{ns}: no EPP deployment here (none has a --pool-name argument), "
                         "so no pool")
            continue
        servers = [(str(_meta(w).get("name") or ""), t) for kind, w in workloads
                   for t, _n in _templates(w, kind) if _is_server_template(t)]
        non_servers = [t for t in templates if not _is_server_template(t)]
        role_of = {pn: _pool_role(pn, ds) for pn, ds in by_pool.items()}
        mine_by_pool: dict[str, list[Mapping[str, Any]]] = {pn: [] for pn in by_pool}
        by_name: set[str] = set()
        unclaimed: dict[str, list[Mapping[str, Any]]] = {}
        for wname, t in servers:
            claim = [pn for pn in sorted(by_pool)
                     if role_of[pn] is None or role_of[pn] == _tpl_role(t)]
            if not claim:
                unclaimed.setdefault(wname, []).append(t)
                continue
            if len(claim) > 1:
                linked = [pn for pn in claim if _names_pool(pn, wname, t)]
                if linked:
                    best = max(len(pn) for pn in linked)
                    claim = [pn for pn in linked if len(pn) == best]
                    by_name.update(claim)
            for pn in claim:
                mine_by_pool[pn].append(t)
        # A server no pool claims (no role, or a role no pool here has) is
        # in no pool: its labels are taken too, so no pool's selector takes
        # it, and the owner is told.
        non_servers += [t for ts in unclaimed.values() for t in ts]
        for wname, ts in sorted(unclaimed.items()):
            role = _tpl_role(ts[0])
            notes.append(f"{ns}: {wname} looks like a server, but "
                         + (f"its role ({role}) is no pool's here"
                            if role else "it has no role label and every pool here names one")
                         + ", so no pool claims it and no pool's selector takes it; check it")
        for pn in sorted(by_pool):
            ds = by_pool[pn]
            role = role_of[pn]
            mine = mine_by_pool[pn]
            # What another pool in this namespace also claims: the selector
            # has to tell the pools apart, so those labels are taken. A
            # server two pools both claim stays in `others`, so neither gets
            # a selector that also takes the other's servers.
            others = [t for qn, ts in mine_by_pool.items() if qn != pn for t in ts]
            shared = any(t is m for t in others for m in mine)
            # api_version and port come from the InferencePool, which is not
            # read here; nothing reads them from a found entry today.
            entry = {"namespace": ns, "name": pn, "api_version": "",
                     "selector": _selector_for(mine, others, non_servers),
                     "epp_service": None, "port": None}
            if not mine:
                notes.append(f"{ns}/{pn}: no server workload was found for it, so no pod "
                             "selector, server count or model")
            elif not entry["selector"]:
                why = ("another pool here claims the same servers (no role or name tells "
                       "them apart)" if shared else "no one label tells its servers apart "
                       "from the rest of the namespace")
                notes.append(f"{ns}/{pn}: {why}, so no pod selector could be derived; its "
                             "server count and model will be left out")
            if role and not any(_epp_component_role(d) for d in ds):
                notes.append(f"{ns}/{pn}: its role ({role}) was taken from a name, not from "
                             "the EPPs' component labels; check it")
            if pn in by_name:
                notes.append(f"{ns}/{pn}: its servers were told apart from the other pools' "
                             "by a name (a workload name or a label value that is the pool "
                             "name); check them")
            # The EPP service: the one whose selector matches this pool's
            # EPPs' pods and nothing else (not another pool's EPPs either).
            own = {str(_meta(d).get("name")) for d in ds}
            cands: list[tuple[int, str]] = []
            for svc in infer.items(reps.get("services")):
                ssel = {str(k): str(v) for k, v in
                        ((svc.get("spec") or {}).get("selector") or {}).items()}
                if not ssel or not any(
                        _matches(_labels((d.get("spec") or {}).get("template") or {}), ssel)
                        for d in ds):
                    continue
                behind = {str(_meta(w).get("name")) for kind, w in workloads
                          if any(_matches(_labels(t), ssel) for t, _n in _templates(w, kind))}
                if behind - own:
                    continue
                cands.append((len(ssel), str(_meta(svc).get("name"))))
            if cands:
                entry["epp_service"] = sorted(cands, key=lambda c: (-c[0], c[1]))[0][1]
            else:
                notes.append(f"{ns}/{pn}: no service was found in front of its EPP "
                             "deployment(s)")
            out.append(entry)
    out.sort(key=lambda p: (p["namespace"], p["name"]))
    return out, notes


def find_from_deployments(ws: Path, *, context: Optional[str] = None,
                          namespaces: Sequence[str] = (),
                          route_namespaces: Sequence[str] = (),
                          runner: kube.Runner = kube.subprocess_runner,
                          environ: Optional[Mapping[str, str]] = None,
                          at: Optional[str] = None) -> dict[str, Any]:
    """The discovery reads without reading InferencePools (owner,
    2026-12-16: for an account with no InferencePool read). The pools come
    from the EPP deployments' --pool-name arguments in the namespaces the
    owner names; each selector is derived from the servers' labels and each
    EPP service from the services. Reads the same four types per named
    namespace as the draft step, plus the routes for Prometheus. Writes
    cluster-discover/found.json like `find`."""
    from ascender.bootstrap import fastscope
    if not namespaces:
        raise DiscoverError("name at least one namespace (--namespace NS): the pools come "
                            "from the EPP deployments there")
    s = settings_for(context, environ, namespaces, route_namespaces)
    fastscope.gate_read(ws, "the deployments find", server=s.server, find="deployments",
                        find_namespaces=s.namespaces)
    replies, notes, first = _deployments_reads(s, s.namespaces, runner, environ)
    if not replies:
        raise DiscoverError(f"nothing could be read in any named namespace (first: "
                            f"{first or 'no reply'})")
    return _write_deployments_found(ws, s, replies, notes, runner, environ, at)


def _deployments_reads(s: kube.KubeSettings, namespaces: Sequence[str], runner: kube.Runner,
                       environ: Optional[Mapping[str, str]]
                       ) -> tuple[dict[str, dict[str, Any]], list[str], Optional[str]]:
    """The draft step's four types in each namespace: (the replies by
    namespace, notes on what could not be read, the first failure). A
    namespace where nothing could be read is noted and skipped, so one
    unreadable namespace does not stop the find. No LeaderWorkerSet type
    on the cluster is not a gap."""
    replies: dict[str, dict[str, Any]] = {}
    skipped: list[str] = []
    gaps: list[str] = []
    for ns in namespaces:
        replies[ns] = {}
        first: Optional[str] = None
        for t in DRAFT_TYPES:
            doc, why = _read(kube.get_argv(s, ns, t), s, runner, environ)
            if why:
                if t.startswith("leaderworkersets") and why.startswith("no such"):
                    continue
                if first is None:
                    first = f"{t} in {ns}: {why}"
                gaps.append(f"{t} in {ns}: {why}")
                continue
            replies[ns][t] = doc
        if first is not None and not replies[ns]:
            # Nothing could be read there (no permission, usually): say so
            # and go on.
            del replies[ns]
            skipped.append(f"{ns}: nothing could be read ({first}); the namespace was "
                           "skipped")
    return replies, skipped + gaps, (gaps[0] if gaps else None)


def _write_deployments_found(ws: Path, s: kube.KubeSettings,
                             replies: Mapping[str, Mapping[str, Any]], notes: Sequence[str],
                             runner: kube.Runner, environ: Optional[Mapping[str, str]],
                             at: Optional[str],
                             fell_back: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """found.json from the EPP deployments' replies, plus the routes for
    Prometheus."""
    pools, derived = _pools_from_deployments(sorted(replies), replies)
    for i, p in enumerate(pools, 1):
        p["number"] = i
    url, prom_from, candidates = _prom_lookup(s, runner, environ)
    out = {"schema": SCHEMA_FOUND, "at": at or ledger.now_text(), "context": s.context,
           "server": s.server, "namespaces": list(s.namespaces),
           "route_namespaces": list(s.route_namespaces), "pools": pools,
           "pools_from": "deployments", "notes": list(notes) + derived,
           "prometheus_url": url, "prometheus_from": prom_from,
           "prometheus_candidates": candidates}
    if fell_back is not None:
        out["fell_back"] = dict(fell_back)
    files.atomic_write_text(folder(ws) / FOUND, json.dumps(out, indent=2, sort_keys=True) + "\n")
    return out


# --------------------------------------------------------------------------- #
# 2. Draft: reading the picked namespaces
# --------------------------------------------------------------------------- #


def _templates(w: Mapping[str, Any], kind: str) -> list[tuple[Mapping[str, Any], int]]:
    """(pod template, pods it makes) for one workload. A LeaderWorkerSet
    makes `replicas` leaders and `replicas * (size - 1)` workers."""
    spec = w.get("spec") or {}
    reps = spec.get("replicas")
    reps = 1 if reps is None else int(reps)
    if kind != "lws":
        return [(spec.get("template") or {}, reps)]
    lwt = spec.get("leaderWorkerTemplate") or {}
    size = int(lwt.get("size") or 1)
    worker = lwt.get("workerTemplate") or {}
    leader = lwt.get("leaderTemplate") or worker
    out = [(leader, reps)]
    if size > 1:
        out.append((worker, reps * (size - 1)))
    return out


def _labels(tpl: Mapping[str, Any]) -> dict[str, str]:
    return {str(k): str(v) for k, v in (_meta(tpl).get("labels") or {}).items()}


def _matches(labels: Mapping[str, str], selector: Mapping[str, str]) -> bool:
    return bool(selector) and all(labels.get(k) == v for k, v in selector.items())


def _containers(tpl: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    return [c for c in ((tpl.get("spec") or {}).get("containers") or [])
            if isinstance(c, Mapping)]


#: `$(NAME)` (Kubernetes), `${NAME}` and `$NAME` (shell).
_ENV_REF = re.compile(r"\$\(([A-Za-z_][A-Za-z0-9_]*)\)|\$\{([A-Za-z_][A-Za-z0-9_]*)\}"
                      r"|\$([A-Za-z_][A-Za-z0-9_]*)")


def _env_of(c: Mapping[str, Any]) -> dict[str, str]:
    """The container's env entries with a plain `value` (not `valueFrom`)."""
    return {str(e["name"]): str(e["value"]) for e in (c.get("env") or [])
            if isinstance(e, Mapping) and e.get("name") and e.get("value") is not None}


def _expand(word: str, env: Mapping[str, str]) -> str:
    """Fill in env references from the container's env; unknown ones stay as written."""
    word = word.strip("\"'")
    return _ENV_REF.sub(lambda m: env.get(m.group(1) or m.group(2) or m.group(3), m.group(0)),
                        word)


def model_of(tpl: Mapping[str, Any]) -> Optional[str]:
    """The model a vLLM container serves, from its arguments.

    `--model $MODEL_NAME` is filled in from the container's env. A value
    still holding an env reference (say one from `valueFrom`) is not kept,
    so the model is left out rather than written as `$MODEL_NAME`.
    """
    for c in _containers(tpl):
        env = _env_of(c)
        words: list[str] = []
        for a in [str(x) for x in (c.get("command") or []) + (c.get("args") or [])]:
            # `sh -c "vllm serve M --port 8000"` holds the words in one string.
            if " " in a and not a.lstrip().startswith("{"):
                words.extend(a.split())
            else:
                words.append(a)
        words = [_expand(w, env) for w in words]
        found: dict[str, str] = {}
        for i, w in enumerate(words):
            flag, eq, val = w.partition("=")
            # vLLM reads `--served_model_name` as `--served-model-name`.
            name = flag.lstrip("-").replace("_", "-")
            if flag.startswith("-") and name in ("served-model-name", "model"):
                v = val if eq else (words[i + 1] if i + 1 < len(words) else "")
                if v and not v.startswith("-"):
                    found.setdefault(name, v)
            if w == "serve" and i + 1 < len(words) and not words[i + 1].startswith("-"):
                found.setdefault("serve", words[i + 1])
        for k in ("served-model-name", "model", "serve"):
            if found.get(k) and not _ENV_REF.search(found[k]):
                return found[k]
    return None


def gpu_of(tpl: Mapping[str, Any]) -> Optional[str]:
    spec = tpl.get("spec") or {}
    ns = spec.get("nodeSelector") or {}
    if isinstance(ns, Mapping) and ns.get(GPU_KEY):
        return str(ns[GPU_KEY])
    terms = (((spec.get("affinity") or {}).get("nodeAffinity") or {})
             .get("requiredDuringSchedulingIgnoredDuringExecution") or {}).get(
                 "nodeSelectorTerms") or []
    for t in terms:
        for e in (t or {}).get("matchExpressions") or []:
            if e.get("key") == GPU_KEY and e.get("operator") == "In" and e.get("values"):
                return str(e["values"][0])
    return None


def _role_key(templates: Sequence[Mapping[str, Any]]) -> Optional[str]:
    """The label that holds prefill/decode: llm-d.ai/role, else any role
    key (`_is_role_key`, such as `pd_role`) whose values are roles."""
    keys = set()
    for t in templates:
        for k, v in _labels(t).items():
            if k == ROLE_KEY or (_is_role_key(k) and v in ("prefill", "decode")):
                keys.add(k)
    if ROLE_KEY in keys:
        return ROLE_KEY
    return sorted(keys)[0] if len(keys) == 1 else None


def safe_id(name: str) -> str:
    s = re.sub(r"[^a-z0-9_-]+", "-", name.lower()).strip("-_")
    for suf in _POOL_SUFFIXES:
        if s.endswith(suf) and len(s) > len(suf):
            s = s[: -len(suf)]
            break
    s = s[:80] or "pool"
    return s if scope.SAFE_POOL_ID.match(s) else "pool"


def _pick(found: Mapping[str, Any], text: str) -> Mapping[str, Any]:
    text = text.strip()
    for p in found["pools"]:
        if text == str(p["number"]) or text == f"{p['namespace']}/{p['name']}":
            return p
    raise DiscoverError(f"{text!r} is not a pool in the list (give namespace/name or its "
                        "number; run find again if the cluster changed)")


def plan(found: Mapping[str, Any], picks: Sequence[str],
         ids: Sequence[str] = ()) -> list[dict[str, Any]]:
    """The picked pools: [{id, namespace, inference_pools: [entry, ...]}]."""
    if not picks:
        raise DiscoverError("pick at least one pool (--pick namespace/name)")
    chosen = []
    for t in picks:
        p = _pick(found, t)
        if p not in chosen:
            chosen.append(p)
    given: dict[str, str] = {}
    for x in ids:
        ref, eq, pid = x.partition("=")
        if not eq or not pid.strip():
            raise DiscoverError(f"--id {x!r}: give namespace/name=ID")
        p = _pick(found, ref)
        if not scope.SAFE_POOL_ID.match(pid.strip()):
            raise DiscoverError(f"--id {pid!r} cannot be a pool ID (letters, digits, '-' and "
                                "'_', starting with a letter or digit)")
        if p not in chosen:
            raise DiscoverError(f"--id names {ref}, which is not picked")
        given[f"{p['namespace']}/{p['name']}"] = pid.strip()
    out: dict[str, dict[str, Any]] = {}
    for p in chosen:
        key = f"{p['namespace']}/{p['name']}"
        pid = given.get(key) or safe_id(p["name"])
        if pid in out and key not in given:
            pid = safe_id(f"{p['namespace']}-{p['name']}")
        if pid in out and out[pid]["namespace"] != p["namespace"]:
            raise DiscoverError(f"pool {pid!r} would hold InferencePools from two namespaces; "
                                "one pool lives in one namespace")
        out.setdefault(pid, {"id": pid, "namespace": p["namespace"], "inference_pools": []})
        out[pid]["inference_pools"].append(p)
    return list(out.values())


def draft_reads(found: Mapping[str, Any], pools: Sequence[Mapping[str, Any]]) -> list[str]:
    s = kube.discovery_settings(found["context"], found["server"],
                                [p["namespace"] for p in pools])
    return [" ".join(kube.get_argv(s, ns, t)) for ns in s.namespaces for t in DRAFT_TYPES]


def read_namespaces(found: Mapping[str, Any], pools: Sequence[Mapping[str, Any]], *,
                    runner: kube.Runner, environ: Optional[Mapping[str, str]]
                    ) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """namespace -> {type: reply}, and what could not be read."""
    s = kube.discovery_settings(found["context"], found["server"],
                                [p["namespace"] for p in pools])
    kube.check_context(s, environ)
    got: dict[str, dict[str, Any]] = {}
    gaps: list[str] = []
    for ns in s.namespaces:
        got[ns] = {}
        for t in DRAFT_TYPES:
            doc, why = _read(kube.get_argv(s, ns, t), s, runner, environ)
            if why:
                if t.startswith("leaderworkersets") and why.startswith("no such"):
                    continue
                if t == "deployments.apps":
                    raise DiscoverError(f"could not read deployments in {ns}: {why}")
                gaps.append(f"{t} in {ns}: {why}")
                continue
            got[ns][t] = doc
    return got, gaps


#: The label a LeaderWorkerSet puts on the StatefulSets it makes.
LWS_NAME_LABEL = "leaderworkerset.sigs.k8s.io/name"


def _made_by_lws(sts: Mapping[str, Any], lws_names: set[str]) -> bool:
    """Is this StatefulSet one a read LeaderWorkerSet made? Its leader set
    is owned by the LeaderWorkerSet; its worker sets are owned by a leader
    pod. Both carry the LeaderWorkerSet's name label."""
    m = _meta(sts)
    named = (m.get("labels") or {}).get(LWS_NAME_LABEL)
    if named is not None and str(named) in lws_names:
        return True
    return any(isinstance(o, Mapping) and o.get("kind") == "LeaderWorkerSet"
               and str(o.get("name")) in lws_names
               for o in m.get("ownerReferences") or [])


def _workloads(replies: Mapping[str, Any]) -> list[tuple[str, Mapping[str, Any]]]:
    """(kind, workload) for each Deployment, StatefulSet and LeaderWorkerSet.
    A StatefulSet a LeaderWorkerSet made is left out: its pods are already
    counted with the LeaderWorkerSet. When the LeaderWorkerSets could not
    be read, the StatefulSets stay in."""
    lws = infer.items(replies.get("leaderworkersets.leaderworkerset.x-k8s.io"))
    lws_names = {str(_meta(w).get("name")) for w in lws}
    out: list[tuple[str, Mapping[str, Any]]] = []
    out += [("deploy", w) for w in infer.items(replies.get("deployments.apps"))]
    out += [("sts", w) for w in infer.items(replies.get("statefulsets.apps"))
            if not _made_by_lws(w, lws_names)]
    out += [("lws", w) for w in lws]
    return out


def _epp_name(d: Mapping[str, Any]) -> tuple[str, bool]:
    """(name, has the app label)."""
    tpl = (d.get("spec") or {}).get("template") or {}
    v = _labels(tpl).get(EPP_APP_LABEL)
    return (v, True) if v else (str(_meta(d).get("name")), False)


def neighbours(found: Mapping[str, Any], drafted: Sequence[Mapping[str, Any]],
               entry: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The other pools in `entry`'s namespace, for `build_pool`: the other
    drafted pools, then every InferencePool of the find that no drafted pool
    holds. A pool the owner did not pick, or dropped, still has its servers
    in the namespace (#252), so the drafted pool needs a server_label. The
    two halves of a joined prefill/decode pair are one drafted pool, so
    neither counts as the other's neighbour."""
    ns = entry["namespace"]
    others: list[Mapping[str, Any]] = [o for o in drafted
                                       if o is not entry and o["namespace"] == ns]
    held = {(ip["namespace"], ip["name"]) for e in drafted for ip in e["inference_pools"]}
    others += [{"inference_pools": [ip]} for ip in found.get("pools") or []
               if ip.get("namespace") == ns and (ip.get("namespace"), ip.get("name")) not in held]
    return others


def overlaps(found: Mapping[str, Any], replies: Mapping[str, Mapping[str, Any]],
             picks: Sequence[str]) -> list[dict[str, Any]]:
    """The sets of InferencePools in one read namespace whose selectors match
    the same workloads (issue #421), one per exact set, as the daily
    overlap card groups them: a workload three of them match is in the set
    of the three, not in that of two. Each: {set: "NS/A+NS/B", namespace,
    inference_pools, servers (the shared ones), of (each one's own
    servers), not_picked}. A set none of whose InferencePools is picked is
    left out. Uses only what was read: no new kubectl read."""
    picked = {str(p).strip() for p in picks}
    out: list[dict[str, Any]] = []
    for ns in sorted(replies):
        ips = [p for p in found.get("pools") or [] if p.get("namespace") == ns]
        if len(ips) < 2:
            continue
        own: dict[str, int] = {}
        shared: dict[tuple[str, ...], int] = {}
        for kind, w in _workloads(replies[ns]):
            for tpl, n in _templates(w, kind):
                hit = tuple(sorted(str(p["name"]) for p in ips
                                   if _matches(_labels(tpl), p.get("selector") or {})))
                for name in hit:
                    own[name] = own.get(name, 0) + n
                if len(hit) > 1:
                    shared[hit] = shared.get(hit, 0) + n
        for names, n in sorted(shared.items()):
            refs = [f"{ns}/{x}" for x in names]
            left = [x for x, r in zip(names, refs) if r not in picked]
            if len(left) == len(names):
                continue
            out.append({"set": "+".join(refs), "namespace": ns, "inference_pools": list(names),
                        "servers": n, "of": {x: own[x] for x in names}, "not_picked": left})
    return out


def overlap_words(s: Mapping[str, Any]) -> str:
    """One set of `overlaps` in plain words: what they share, all or part of
    each, and which was not picked."""
    n = int(s["servers"])
    names = list(s["inference_pools"])
    each = [f"all of {x}'s {s['of'][x]}" if int(s["of"][x]) == n
            else f"{n} of {x}'s {s['of'][x]}" for x in names]
    text = (f"InferencePools {' and '.join(names)} in {s['namespace']} select the same "
            f"servers: {n} server{'s' if n != 1 else ''} ({'; '.join(each)})")
    left = list(s.get("not_picked") or [])
    if left:
        text += f"; {' and '.join(left)} {'was' if len(left) == 1 else 'were'} not picked"
    return text + "."


def build_pool(entry: Mapping[str, Any], replies: Mapping[str, Any],
               others_in_ns: Sequence[Mapping[str, Any]]) -> tuple[dict[str, Any],
                                                                     list[dict[str, Any]],
                                                                     list[str]]:
    """(the cluster.yaml pool entry, its EPP entries, notes)."""
    notes: list[str] = []
    pid, ns = entry["id"], entry["namespace"]
    ips = entry["inference_pools"]
    pool: dict[str, Any] = {"id": pid, "namespace": ns}
    pool["inference_pool"] = ips[0]["name"] if len(ips) == 1 else [p["name"] for p in ips]
    # Servers: workloads whose template matches any of the pool's selectors.
    matched: list[tuple[str, Mapping[str, Any], Mapping[str, Any], int]] = []
    for kind, w in _workloads(replies):
        for tpl, n in _templates(w, kind):
            if any(_matches(_labels(tpl), p["selector"]) for p in ips):
                matched.append((kind, w, tpl, n))
    if not matched:
        notes.append(f"pool {pid}: no workload in {ns} carries the InferencePool's labels, so "
                     "no server count, model or GPU was found")
    tpls = [m[2] for m in matched]
    # A server label, only when the namespace holds another pool, picked or not.
    if others_in_ns:
        keys = sorted({k for p in ips for k in p["selector"]})
        pick = None
        for k in keys:
            mine = {p["selector"].get(k) for p in ips}
            theirs = {q["selector"].get(k) for o in others_in_ns for q in o["inference_pools"]}
            if None not in mine and not mine & theirs and len(mine) == 1:
                pick = k
                break
        if pick:
            pool["server_label"] = {"name": infer.prom_label(pick),
                                    "value": str(ips[0]["selector"][pick])}
            notes.append(f"pool {pid}: server_label {pool['server_label']['name']}="
                         f"{pool['server_label']['value']} is taken from the pod selector; "
                         "the probe (`ascender record probe`) checks it against the metrics")
        else:
            notes.append(f"pool {pid}: no selector label tells it apart from the other pools "
                         f"in {ns}; its vLLM questions cannot be scoped until a server_label "
                         "is set")
    models = sorted({m for m in (model_of(t) for t in tpls) if m})
    if len(models) == 1:
        pool["model"] = models[0]
    elif models:
        notes.append(f"pool {pid}: its servers serve several models ({', '.join(models)}); "
                     "model left out")
    elif matched:
        notes.append(f"pool {pid}: no --model or --served-model-name in its servers' "
                     "arguments; model left out")
    gpus = sorted({g for g in (gpu_of(t) for t in tpls) if g})
    if len(gpus) == 1:
        pool["gpu_type"] = gpus[0]
    elif matched:
        notes.append(f"pool {pid}: the pod spec does not name the GPU model; gpu_type left out "
                     "(the cost draft reads it from the GPU metrics once a day is stored)")
    if matched:
        pool["expected_servers"] = sum(m[3] for m in matched)
        rk = _role_key(tpls)
        if rk:
            if infer.prom_label(rk) != scope.DEFAULT_ROLE_LABEL:
                pool["role_label"] = infer.prom_label(rk)
            by: dict[str, int] = {}
            for _, _, tpl, n in matched:
                r = _labels(tpl).get(rk)
                if r:
                    by[r] = by.get(r, 0) + n
            if by:
                pool["expected_pods"] = dict(sorted(by.items()))
        zero = [str(_meta(m[1]).get("name")) for m in matched if m[3] == 0]
        if zero:
            notes.append(f"pool {pid}: scaled to 0 now: {', '.join(sorted(set(zero)))}")
    # EPPs.
    epps: list[dict[str, Any]] = []
    deploys = infer.items(replies.get("deployments.apps"))
    services = {str(_meta(s).get("name")): s for s in infer.items(replies.get("services"))}
    active: set[str] = set()
    serving: dict[str, list[str]] = {}
    for p in ips:
        svc_name = p.get("epp_service")
        svc = services.get(svc_name) if svc_name else None
        if svc is None:
            notes.append(f"pool {pid}: InferencePool {p['name']}'s EPP service "
                         f"{svc_name or '(not named)'} was not found in {ns}")
            continue
        sel = {str(k): str(v) for k, v in ((svc.get("spec") or {}).get("selector") or {}).items()}
        hits = [d for d in deploys
                if _matches(_labels((d.get("spec") or {}).get("template") or {}), sel)]
        if not hits:
            notes.append(f"pool {pid}: no deployment behind EPP service {svc_name}")
        for d in hits:
            active.add(str(_meta(d).get("name")))
        ready = sorted({_epp_name(d)[0] for d in hits if _ready(d) > 0})
        if len(ready) > 1:
            serving[p["name"]] = ready
    named: set[str] = set()
    ip_names = {p["name"] for p in ips}
    for d in sorted(deploys, key=lambda d: str(_meta(d).get("name"))):
        dn = str(_meta(d).get("name"))
        is_active = dn in active
        if not is_active and infer.pool_name_arg(d) not in ip_names:
            continue
        name, app = _epp_name(d)
        if name in named:
            continue
        named.add(name)
        epps.append({"name": name, "pool": pid, "role": "active" if is_active else "spare"})
        if not app:
            notes.append(f"EPP {name}: its pods have no {EPP_APP_LABEL} label; the daily check "
                         "finds which label its metrics carry")
    if not any(e["role"] == "active" for e in epps):
        notes.append(f"pool {pid}: no EPP in use was found")
    if serving:
        # Several routers with ready pods behind one EPP service share the
        # traffic (backlog item 3). The owner's yes on the draft is the yes
        # for the mode; with one router nothing is written (`one`).
        pool["epp_mode"] = "active-active"
        for ip, names in sorted(serving.items()):
            notes.append(f"pool {pid}: {len(names)} routers with ready pods ({', '.join(names)}) "
                         f"sit behind InferencePool {ip}'s EPP service, so they share its "
                         "traffic: epp_mode active-active, every one of them measured")
    return pool, epps, notes


def _ready(d: Mapping[str, Any]) -> int:
    try:
        return int((d.get("status") or {}).get("readyReplicas") or 0)
    except (TypeError, ValueError):
        return 0


# --------------------------------------------------------------------------- #
# 2. Draft: writing the file
# --------------------------------------------------------------------------- #


def render(*, cluster_id: str, prometheus: Mapping[str, Any], context: str, server: str,
           pools: Sequence[Mapping[str, Any]], epps: Sequence[Mapping[str, Any]],
           day: str) -> str:
    out = [f"# Drafted by `ascender cluster discover` on {day}, from read-only kubectl reads.",
           "# Check each line; `ascender cluster change` changes it later.",
           f"cluster_id: {_y(cluster_id)}",
           "prometheus:",
           f"  url: {_y(prometheus['url'])}",
           f"  token_file: {_y(prometheus['token_file'])}   # a path, never the token itself"]
    if prometheus.get("ca_bundle"):
        out.append(f"  ca_bundle: {_y(prometheus['ca_bundle'])}   # the CA that signs the route")
    out += ["kubernetes:",
           f"  context: {_y(context)}",
           f"  server: {_y(server)}",
           "pools:"]
    order = ("id", "namespace", "inference_pool", "server_label", "model", "gpu_type",
             "expected_servers", "expected_pods", "role_label", "epp_mode")
    for p in pools:
        first = True
        for k in order:
            if k not in p:
                continue
            out.append(f"  {'- ' if first else '  '}{k}: {_y(p[k])}")
            first = False
    if epps:
        out.append("epps:")
        for e in epps:
            out.append(f"  - {_y(dict(e))}")
    return "\n".join(out) + "\n"


def explain(found: Mapping[str, Any], pools: Sequence[Mapping[str, Any]],
            epps: Sequence[Mapping[str, Any]], prom: Mapping[str, Any]) -> list[str]:
    lines = [f"Kubernetes: context {found['context']}, server {found['server']} (from the "
             "kubeconfig).",
             f"Prometheus: {prom['url']} ({prom['from']}); token file {prom['token_file']}"
             + (f"; CA bundle {prom['ca_bundle']}" if prom.get("ca_bundle") else "") + "."]
    for p in pools:
        ips = p["inference_pool"] if isinstance(p["inference_pool"], list) else [p["inference_pool"]]
        bits = [f"Pool {p['id']}: InferencePool {' and '.join(ips)} in {p['namespace']}"]
        if p.get("model"):
            bits.append(f"model {p['model']}")
        if p.get("expected_pods"):
            bits.append("pods " + ", ".join(f"{v} {k}" for k, v in p["expected_pods"].items()))
        elif p.get("expected_servers") is not None:
            bits.append(f"{p['expected_servers']} servers")
        if p.get("gpu_type"):
            bits.append(f"GPU {p['gpu_type']}")
        if p.get("server_label"):
            bits.append(f"told apart by {p['server_label']['name']}={p['server_label']['value']}")
        mine = [e for e in epps if e["pool"] == p["id"]]
        if mine:
            bits.append("EPPs " + ", ".join(f"{e['name']} ({e['role']})" for e in mine))
        if p.get("epp_mode") == "active-active":
            bits.append("its routers serve together (epp_mode active-active): every router "
                        "with traffic is measured, and a split is not a rollout")
        lines.append("; ".join(bits) + ".")
    nss = sorted({p["namespace"] for p in pools})
    lines.append("What the daily run will read: Prometheus metrics for "
                 f"{', '.join(nss)}, and kubectl get of {', '.join(DAILY_TYPES)} plus a few log "
                 "tails there. No other namespace.")
    return lines


def draft(ws: Path, *, picks: Sequence[str], cluster_id: str, token_file: str, by: str,
          ids: Sequence[str] = (), prometheus_url: Optional[str] = None,
          ca_bundle: Optional[str] = None, runner: kube.Runner = kube.subprocess_runner,
          environ: Optional[Mapping[str, str]] = None,
          at: Optional[str] = None) -> dict[str, Any]:
    ws = Path(ws)
    found = load_found(ws)
    from ascender.bootstrap import fastscope
    if not str(by or "").strip():
        raise DiscoverError("say who drafts it (--by)")
    cid = str(cluster_id or "").strip()
    if not cid:
        raise DiscoverError("give the cluster a name (--cluster-id); it is the owner's choice")
    tf = str(token_file or "").strip()
    if not tf:
        raise DiscoverError("give the Prometheus token file's path (--token-file); the agent "
                            "never reads or writes the token")
    url = (prometheus_url or "").strip() or found.get("prometheus_url")
    if not url:
        raise DiscoverError(f"no Prometheus URL ({found.get('prometheus_from')}); give "
                            "--prometheus-url")
    prom_from = "given" if prometheus_url else found.get("prometheus_from")
    ca = ca_bundle_path(ca_bundle) if ca_bundle else None
    chosen = plan(found, picks, ids)
    fastscope.gate_read(ws, "the draft's namespace reads", server=found.get("server"),
                   namespaces=[e["namespace"] for e in chosen])
    replies, gaps = read_namespaces(found, chosen, runner=runner, environ=environ)
    pools, epps, notes = [], [], []
    for entry in chosen:
        p, e, n = build_pool(entry, replies[entry["namespace"]],
                             neighbours(found, chosen, entry))
        pools.append(p)
        epps.extend(e)
        notes.extend(n)
    sets = overlaps(found, replies, [f"{ip['namespace']}/{ip['name']}" for e in chosen
                                     for ip in e["inference_pools"]])
    for s in sets:
        refs = {f"{s['namespace']}/{x}" for x in s["inference_pools"]}
        one = [e["id"] for e in chosen
               if refs <= {f"{ip['namespace']}/{ip['name']}" for ip in e["inference_pools"]}]
        s["one_pool"] = one[0] if one else None
        notes.append(overlap_words(s) + (
            f" They are drafted as one pool, {one[0]}." if one else
            " Ask the owner once for this set: one pool (give them the same --id), drop one "
            "(leave it unpicked), or keep both. Keeping both means the same servers are "
            "checked twice, and one problem may show up as two findings."))
    notes.extend(f"not read: {g}" for g in gaps)
    day = (at or ledger.now_text())[:10]
    prom = {"url": url, "token_file": tf}
    if ca:
        prom["ca_bundle"] = ca
    text = render(cluster_id=cid, prometheus=prom, context=found["context"],
                  server=found["server"], pools=pools, epps=epps, day=day)
    try:
        scope.cluster_from_dict(yaml.safe_load(text) or {}, source="draft")
    except (yaml.YAMLError, scope.ScopeError) as exc:
        raise DiscoverError(f"the drafted cluster.yaml does not load ({exc}); nothing was "
                            "written") from None
    sha = _sha(text.encode("utf-8"))
    lines = explain(found, pools, epps, dict(prom, **{"from": prom_from}))
    d = folder(ws) / DRAFT
    files.atomic_write_text(d / "cluster.yaml", text)
    meta = {"schema": SCHEMA_DRAFT, "at": at or ledger.now_text(), "by": str(by).strip(),
            "sha256": sha, "cluster_id": cid, "picks": list(picks), "lines": lines,
            "notes": notes, "found_at": found["at"], "overlaps": sets}
    files.atomic_write_text(d / "draft.json", json.dumps(meta, indent=2, sort_keys=True) + "\n")
    exists = (ws / "cluster.yaml").exists()
    return {"folder": f"{ROOT}/{DRAFT}", "sha256": sha, "code": sha[:CODE_LEN], "lines": lines,
            "notes": notes, "text": text, "cluster_yaml_exists": exists, "overlaps": sets}


# --------------------------------------------------------------------------- #
# The CA that signs the cluster's routes (OpenShift)
# --------------------------------------------------------------------------- #

#: The one key kept from the ConfigMap.
CA_KEY = "ca-bundle.crt"
CA_FOLDER = "~/.ascender"
CA_MODE = 0o644
_PEM_CERT = re.compile(r"-----BEGIN CERTIFICATE-----(.*?)-----END CERTIFICATE-----", re.S)
_B64 = re.compile(r"^[A-Za-z0-9+/]+={0,2}$")
_FILE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,99}$")
#: Short names for a certificate's name parts, as openssl prints them.
_SHORT = {"commonName": "CN", "organizationName": "O", "organizationalUnitName": "OU",
          "countryName": "C", "localityName": "L", "stateOrProvinceName": "ST"}


def ca_read(context: str) -> str:
    """The one read `ca` sends, as text."""
    return " ".join(kube.ingress_ca_argv(kube.discovery_settings(context, "https://unused")))


def pem_certificates(text: Any) -> list[str]:
    """Each certificate in `text`, as one PEM block. Refused unless the text
    is one or more BEGIN/END CERTIFICATE blocks and nothing else (so never a
    key), and each loads as a certificate with the TLS library requests
    uses. The error never quotes the text."""
    if not isinstance(text, str):
        raise DiscoverError("the CA is not text")
    certs: list[str] = []
    rest: list[str] = []
    at = 0
    for m in _PEM_CERT.finditer(text):
        rest.append(text[at:m.start()])
        at = m.end()
        body = "".join(m.group(1).split())
        try:
            ok = bool(_B64.match(body)) and bool(binascii.a2b_base64(body))
        except (binascii.Error, ValueError):
            ok = False
        if not ok:
            raise DiscoverError(f"certificate {len(certs) + 1} is not valid PEM; nothing was "
                                "written")
        lines = [body[i:i + 64] for i in range(0, len(body), 64)]
        certs.append("-----BEGIN CERTIFICATE-----\n" + "\n".join(lines)
                     + "\n-----END CERTIFICATE-----\n")
    rest.append(text[at:])
    if not certs:
        raise DiscoverError("the text holds no PEM certificate (no BEGIN/END CERTIFICATE "
                            "block); nothing was written")
    if "".join(rest).strip():
        raise DiscoverError("the text holds more than PEM certificates; nothing was written")
    for i, c in enumerate(certs, 1):
        try:
            ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT).load_verify_locations(cadata=c)
        except (ssl.SSLError, ValueError):
            raise DiscoverError(f"certificate {i} does not load as a certificate; nothing "
                                "was written") from None
    return certs


def _name_words(name: Any) -> str:
    parts = []
    for rdn in name or ():
        for k, v in rdn:
            parts.append(f"{_SHORT.get(k, k)}={v}")
    return ", ".join(parts) or "(empty)"


def cert_names(cert: str) -> tuple[str, str]:
    """(subject, issuer) of one PEM certificate. Python's own ssl module
    reads them, so no new package and no program is needed: the context's
    list of CA certificates, else (a certificate that is not a CA) the ssl
    module's decoder on a temporary file."""
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.load_verify_locations(cadata=cert)
    got = ctx.get_ca_certs()
    info = got[0] if got else None
    decode = getattr(getattr(ssl, "_ssl", None), "_test_decode_cert", None)
    if info is None and decode is not None:
        with tempfile.TemporaryDirectory(prefix="ascender-ca-") as tmp:
            p = Path(tmp) / "cert.pem"
            p.write_text(cert, encoding="utf-8")
            try:
                info = decode(str(p))
            except (ssl.SSLError, ValueError, OSError):
                info = None
    if not info:
        return "not shown", "not shown"
    return _name_words(info.get("subject")), _name_words(info.get("issuer"))


def ca_bundle_path(path: str) -> str:
    """The full path of a CA file the owner gives (~ expanded), checked to
    hold PEM certificates."""
    p = Path(os.path.abspath(os.path.expanduser(str(path).strip())))
    if not p.is_file():
        raise DiscoverError(f"no CA file {p}")
    try:
        pem_certificates(p.read_text(encoding="utf-8"))
    except UnicodeDecodeError:
        raise DiscoverError(f"{p} is not PEM text") from None
    except DiscoverError as exc:
        raise DiscoverError(f"{p}: {exc}") from None
    return str(p)


def ca_target(ws: Path, out: Optional[str] = None, cluster_id: Optional[str] = None) -> Path:
    """Where `ca` writes: --out, else ~/.ascender/<cluster_id>-ingress-ca.pem,
    with the cluster's name from cluster.yaml, else from --cluster-id."""
    if out and str(out).strip():
        p = Path(os.path.abspath(os.path.expanduser(str(out).strip())))
    else:
        cid = str(cluster_id or "").strip() or None
        cy = Path(ws) / "cluster.yaml"
        if cy.is_file():
            try:
                have = scope.load_cluster(cy).cluster_id
            except scope.ScopeError as exc:
                raise DiscoverError(f"cluster.yaml does not load ({exc}); give --out PATH") \
                    from None
            if cid and cid != have:
                raise DiscoverError(f"cluster.yaml names cluster {have}, --cluster-id says "
                                    f"{cid}; give one of them, or --out PATH")
            cid = have
        if not cid:
            raise DiscoverError("no cluster.yaml yet, so no cluster name for the file: give "
                                "--cluster-id ID or --out PATH")
        if not _FILE_ID.match(cid):
            raise DiscoverError(f"cluster name {cid!r} cannot be part of a file name; give "
                                "--out PATH")
        p = Path(os.path.abspath(os.path.expanduser(CA_FOLDER))) / f"{cid}-ingress-ca.pem"
    if p.is_dir():
        raise DiscoverError(f"{p} is a folder; give a file path (--out)")
    return p


def fetch_ca(*, context: Optional[str] = None, runner: kube.Runner = kube.subprocess_runner,
             environ: Optional[Mapping[str, str]] = None,
             expect_server: Optional[str] = None) -> str:
    """The ConfigMap's ca-bundle.crt. Every other key of the reply is dropped
    here, and the reply is never printed or saved. With `expect_server`
    (cluster.yaml's kubernetes.server), a context that points elsewhere is
    refused before anything is read."""
    s = settings_for(context, environ)
    if expect_server and s.server != str(expect_server).rstrip("/"):
        raise DiscoverError(f"context {s.context!r} points at {s.server}, not at "
                            f"{str(expect_server).rstrip('/')} (cluster.yaml); give --context; "
                            "nothing was read")
    doc, why = _read(kube.ingress_ca_argv(s), s, runner, environ)
    where = f"{kube.INGRESS_CA_NAMESPACE}/{kube.INGRESS_CA_NAME}"
    if why:
        hint = ""
        if why.startswith("no such resource") or "notfound" in why.lower().replace(" ", ""):
            hint = " (this may not be OpenShift: ask the owner for the CA file)"
        raise DiscoverError(f"could not read the ConfigMap {where}: {why}{hint}")
    data = (doc or {}).get("data")
    pem = data.get(CA_KEY) if isinstance(data, Mapping) else None
    doc = data = None
    if not isinstance(pem, str) or not pem.strip():
        raise DiscoverError(f"the ConfigMap {where} has no {CA_KEY}; nothing was written")
    return pem


def write_ca(path: Path, certs: Sequence[str], *, replace: bool = False) -> str:
    """"written", "replaced" or "already". Never over another file unless
    `replace`."""
    data = "".join(certs).encode("utf-8")
    path = Path(path)
    state = "written"
    if path.exists() or path.is_symlink():
        same = False
        if path.is_file():
            try:
                same = pem_certificates(path.read_text(encoding="utf-8")) == list(certs)
            except (DiscoverError, UnicodeDecodeError, OSError):
                same = False
        if same:
            return "already"
        if not replace:
            raise DiscoverError(f"{path} already holds another file; nothing was written. Give "
                                "another --out, or --replace to write over it")
        state = "replaced"
    try:
        files.atomic_write_bytes(path, data)
        os.chmod(path, CA_MODE)
    except OSError as exc:
        raise DiscoverError(f"could not write {path}: {exc}") from None
    return state


def ca_next_words(ws: Path, path: Path) -> list[str]:
    """What the owner does next with the file: its full path into cluster.yaml."""
    import shlex
    full, w = shlex.quote(str(path)), shlex.quote(str(ws))
    if (Path(ws) / "cluster.yaml").is_file():
        first = [f"Next, draft a cluster change that sets prometheus.ca_bundle to {path}:",
                 f"  ascender cluster change draft --workspace {w} --set-ca-bundle {full} "
                 "--why \"the Thanos route is signed by the cluster's own CA\" --by <you>",
                 "It prints the change and its short code. cluster.yaml changes only on the "
                 "owner's go (the agent passes the code), with the `ascender cluster change "
                 "approve` it names."]
    else:
        first = ["Next: cluster.yaml does not exist yet, so add the CA to its draft:",
                 f"  ascender cluster discover draft --workspace {w} ... --ca-bundle {full}"]
    return first + ["Then preview the probe again:",
                    f"  ascender record probe --workspace {w}"]


def ca_context(ws: Path, context: Optional[str] = None,
               environ: Optional[Mapping[str, str]] = None) -> tuple[str, Optional[str]]:
    """(the context `ca` reads with, cluster.yaml's kubernetes.server). With
    no --context: cluster.yaml's kubernetes.context when the kubeconfig has
    it, else the kubeconfig's current context. Only the local kubeconfig is
    read, so the preview checks the same: a context that points elsewhere
    than cluster.yaml's server is refused before anything is sent."""
    server = want = None
    cy = Path(ws) / "cluster.yaml"
    if cy.is_file():
        try:
            k = (yaml.safe_load(cy.read_text(encoding="utf-8")) or {}).get("kubernetes")
        except (yaml.YAMLError, OSError, AttributeError):
            k = None
        if isinstance(k, Mapping):
            server, want = k.get("server"), k.get("context")
    if not context and want and kube.context_server(str(want), environ):
        context = str(want)
    context = context or current_context(environ)
    if not context:
        raise DiscoverError("the kubeconfig names no current context; give --context")
    if server:
        at = kube.context_server(context, environ)
        if at is not None and at.rstrip("/") != str(server).rstrip("/"):
            raise DiscoverError(f"context {context!r} points at {at.rstrip('/')}, not at "
                                f"{str(server).rstrip('/')} (cluster.yaml); give --context "
                                "with a context for that cluster; nothing was read")
    return context, server


def ca(ws: Path, *, context: Optional[str] = None, out: Optional[str] = None,
       cluster_id: Optional[str] = None, replace: bool = False,
       runner: kube.Runner = kube.subprocess_runner,
       environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """Read the ingress CA, check it, write it to a file."""
    ws = Path(ws)
    from ascender.bootstrap import fastscope
    _ctx, srv = ca_context(ws, context, environ)
    if srv is None:
        srv = settings_for(context, environ).server
    fastscope.gate_read(ws, "the ingress CA read", server=srv)
    target = ca_target(ws, out, cluster_id)
    context, server = ca_context(ws, context, environ)
    certs = pem_certificates(fetch_ca(context=context, runner=runner, environ=environ,
                                      expect_server=server))
    state = write_ca(target, certs, replace=replace)
    names = [cert_names(c) for c in certs]
    return {"path": str(target), "state": state, "count": len(certs),
            "names": [{"subject": a, "issuer": b} for a, b in names],
            "next": ca_next_words(ws, target)}


# --------------------------------------------------------------------------- #
# 3. The owner's yes
# --------------------------------------------------------------------------- #


def approve(ws: Path, *, digest: Optional[str] = None, who: str = "", quote: str = "",
            environ: Optional[Mapping[str, str]] = None,
            at: Optional[str] = None, bundle: Optional[Mapping[str, Any]] = None,
            draft_ws: Optional[Path] = None) -> dict[str, Any]:
    """Write the draft as the workspace's first cluster.yaml. The fast path
    passes `bundle` (its own yes covers the write, and this part's sha256 is
    checked against it) and `draft_ws` (the folder the draft lives in)."""
    from ascender import cluster_change
    unattended.refuse_if_set("writing cluster.yaml", environ)
    try:
        who = cluster_change._person(who, "writing cluster.yaml")
    except cluster_change.ClusterChangeError as exc:
        raise DiscoverError(str(exc)) from None
    ws = Path(ws)
    d = folder(Path(draft_ws) if draft_ws else ws) / DRAFT
    mp, cp = d / "draft.json", d / "cluster.yaml"
    if not mp.is_file() or not cp.is_file():
        raise DiscoverError(f"no draft in {ROOT}/{DRAFT}; run `ascender cluster discover draft`")
    meta = json.loads(mp.read_text(encoding="utf-8"))
    data = cp.read_bytes()
    sha = meta.get("sha256", "")
    target = ws / "cluster.yaml"
    if target.exists():
        if _sha(target.read_bytes()) == sha:
            return {"state": "already", "sha256": sha}
        raise DiscoverError("cluster.yaml already exists; nothing was written. Use `ascender "
                            f"cluster change draft --file {ROOT}/{DRAFT}/cluster.yaml --why ... "
                            "--by ...` so the owner sees the diff and gives their go")
    if _sha(data) != sha:
        raise DiscoverError(f"{ROOT}/{DRAFT}/cluster.yaml is not the file that was drafted; "
                            "nothing was written. Draft again")
    has_code = None
    if bundle is not None:
        from ascender.bootstrap import fastscope
        fastscope.check_part(bundle, "cluster.yaml", sha)
    else:
        from ascender import owner_words
        want = str(digest or "").strip().lower()
        if len(want) < CODE_LEN or not sha.startswith(want):
            raise DiscoverError(f"the draft's short code is {sha[:CODE_LEN]}, the answer names "
                                f"{want or 'none'}; show the owner the newer draft")
        has_code = owner_words.check(sha[:CODE_LEN], quote, DiscoverError)
    try:
        cid = scope.cluster_from_dict(yaml.safe_load(data.decode("utf-8")) or {},
                                      source=str(target)).cluster_id
    except (yaml.YAMLError, scope.ScopeError) as exc:
        raise DiscoverError(f"the draft no longer loads ({exc}); nothing was written") from None
    from ascender import owner_files
    before = owner_files.read(target)
    files.atomic_write_text(target, data.decode("utf-8"))
    detail = {"draft": f"{ROOT}/{DRAFT}", "sha256": sha, "quote": str(quote),
              owner_files.KEY: [owner_files.stamp(ws, target, before)],
              "short_code": sha[:CODE_LEN], "by": meta.get("by"),
              "lines": meta.get("lines") or [], "notes": meta.get("notes") or []}
    if bundle is not None:
        detail["source"] = f"fast path {str(bundle.get('code'))[:CODE_LEN]}"
    else:
        detail["reply_has_code"] = has_code
    ev = ledger.make(CREATED, who=who, source="chat", cluster_id=cid, pool_id=ledger.CLUSTER,
                     key=["created", sha], at=at, detail=detail)
    ledger.append(ledger.workspace_events(ws), [ev])
    return {"state": "written", "sha256": sha, "event": ev["event_id"]}


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def _workspace(args: Any) -> Optional[Path]:
    import os
    w = args.workspace or os.environ.get("ASCENDER_WORKSPACE")
    if not w:
        print("STOPPED: give --workspace (or set ASCENDER_WORKSPACE); before cluster.yaml exists "
              "the workspace cannot be found by itself")
        return None
    p = Path(os.path.expanduser(w))
    if not p.is_dir():
        print(f"STOPPED: workspace {p} is not a folder; make it first")
        return None
    return p


def _run(args: Any) -> int:
    from ascender.bootstrap.fastscope import FastError as _FastError
    ws = _workspace(args)
    if ws is None:
        return 2
    try:
        if args.action == "find":
            if args.from_deployments and not (args.namespace or []):
                raise DiscoverError("--from-deployments needs --namespace NS (repeat): the "
                                    "pools come from the EPP deployments there")
            if not args.confirm:
                ctx = args.context or current_context()
                if not ctx:
                    raise DiscoverError("the kubeconfig names no current context; give "
                                        "--context")
                print(f"would read, with context {ctx} (add --confirm to send):")
                if args.from_deployments:
                    s = settings_for(ctx, None, args.namespace or [],
                                     args.route_namespace or [])
                    for ns in s.namespaces:
                        for t in DRAFT_TYPES:
                            print("  " + " ".join(kube.get_argv(s, ns, t)))
                    for ns in s.route_namespaces:
                        print("  " + " ".join(kube.prom_route_argv(s, ns)))
                else:
                    for r in find_reads(ctx, args.namespace or [], args.route_namespace or []):
                        print(f"  {r}")
                    if args.namespace:
                        print("only if the InferencePool read answers Forbidden: these reads "
                              "in each named namespace instead (the pools then come from the "
                              "EPP deployments' --pool-name arguments):")
                    else:
                        print("only if the InferencePool read answers Forbidden, to list the "
                              "namespaces your account can reach (nothing else is read):")
                    for r in fallback_reads(ctx, args.namespace or []):
                        print(f"  {r}")
                return 0
            if args.from_deployments:
                res = find_from_deployments(ws, context=args.context,
                                            namespaces=args.namespace or [],
                                            route_namespaces=args.route_namespace or [])
            else:
                res = find(ws, context=args.context, namespaces=args.namespace or [],
                           route_namespaces=args.route_namespace or [])
            for line in found_words(res):
                print(line)
            print(f"saved {ROOT}/{FOUND}")
            return 0
        if args.action == "draft":
            if not args.confirm:
                found = load_found(ws)
                chosen = plan(found, args.pick or [], args.id or [])
                if args.ca_bundle:
                    ca_bundle_path(args.ca_bundle)
                print("would read (add --confirm to send):")
                for r in draft_reads(found, chosen):
                    print(f"  {r}")
                return 0
            res = draft(ws, picks=args.pick or [], cluster_id=args.cluster_id,
                        token_file=args.token_file, by=args.by, ids=args.id or [],
                        prometheus_url=args.prometheus_url, ca_bundle=args.ca_bundle)
            print(f"draft {res['folder']}/cluster.yaml (short code {res['code']})")
            for line in res["lines"]:
                print(f"  {line}")
            if res["notes"]:
                print("left out or unsure:")
                for n in res["notes"]:
                    print(f"  - {n}")
            print()
            print(res["text"], end="")
            print()
            if res["cluster_yaml_exists"]:
                print("cluster.yaml already exists: to use this draft, run `ascender cluster "
                      f"change draft --file {res['folder']}/cluster.yaml --why ... --by ...`")
            else:
                print(f"nothing is in use until the owner says yes (the agent "
                      f"passes {res['code']} with --digest; their reply need not hold it)")
            return 0
        if args.action == "ca":
            if not args.confirm:
                # The same context and server check the read makes (the
                # kubeconfig file only; nothing is sent).
                ctx, _server = ca_context(ws, args.context)
                settings_for(ctx)
                target = ca_target(ws, args.out, args.cluster_id)
                print(f"would read, with context {ctx} (add --confirm to send):")
                print(f"  {ca_read(ctx)}")
                print(f"and write its {CA_KEY} (nothing else) to {target}")
                return 0
            res = ca(ws, context=args.context, out=args.out, cluster_id=args.cluster_id,
                     replace=args.replace)
            done = {"written": "wrote", "replaced": "replaced"}.get(res["state"])
            print(f"{done} {res['path']}" if done else
                  f"{res['path']} already holds this CA; nothing to do")
            print(f"{res['count']} certificate(s):")
            for i, n in enumerate(res["names"], 1):
                print(f"  {i}. subject {n['subject']}; issuer {n['issuer']}")
            for line in res["next"]:
                print(line)
            return 0
        res = approve(ws, digest=args.digest, who=args.who, quote=args.quote)
        if res["state"] == "already":
            print("cluster.yaml is already this draft; nothing to do")
        else:
            print(f"cluster.yaml written (event {res['event']})")
            from ascender import owner_words
            print(owner_words.WARNING)
        return 0
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (DiscoverError, kube.KubeSetupError, kube.NotAllowed, ledger.EventError,
            scope.ScopeError, _FastError) as exc:
        print(f"STOPPED: {exc}")
        return 1


def add_parser(sub: Any) -> None:
    q = sub.add_parser("discover", help="draft cluster.yaml from the cluster itself (read-only "
                                        "kubectl), then the owner's yes writes it")
    dsub = q.add_subparsers(dest="action", required=True)

    def ws(c: Any) -> Any:
        c.add_argument("--workspace", default=None)
        c.set_defaults(func=_run)
        return c

    c = ws(dsub.add_parser("find", help="list every InferencePool, and look up the Prometheus "
                                        "URL (OpenShift)"))
    c.add_argument("--context", default=None, help="the kubeconfig context (default: its "
                                                   "current context)")
    c.add_argument("--namespace", action="append", metavar="NS",
                   help="list InferencePools only in this namespace (default: every "
                        "namespace); if that read answers Forbidden, the pools come from "
                        "the EPP deployments there; repeat")
    c.add_argument("--from-deployments", action="store_true",
                   help="find the pools from the EPP deployments' --pool-name arguments, "
                        "not from InferencePools (for an account with no InferencePool "
                        "read); needs --namespace")
    c.add_argument("--route-namespace", action="append", metavar="NS",
                   help="read routes here to find Prometheus (default: openshift-monitoring); "
                        "repeat")
    c.add_argument("--confirm", action="store_true", help="actually send the reads")
    c = ws(dsub.add_parser("draft", help="read the picked pools' namespaces and draft "
                                         "cluster.yaml"))
    c.add_argument("--pick", action="append", metavar="NS/NAME",
                   help="a pool to watch (namespace/name or its number); repeat")
    c.add_argument("--id", action="append", metavar="NS/NAME=ID",
                   help="the pool's ID (default from its name); the same ID on two "
                        "InferencePools makes them one pool")
    c.add_argument("--cluster-id", required=True, help="the cluster's name (the owner's choice)")
    c.add_argument("--token-file", required=True,
                   help="the path of the Prometheus token file (never the token)")
    c.add_argument("--prometheus-url", default=None, help="when find did not find it")
    c.add_argument("--ca-bundle", default=None, metavar="PATH",
                   help="the CA file for the Prometheus route (from `discover ca`); written "
                        "as prometheus.ca_bundle, full path")
    c.add_argument("--by", required=True, help="who drafts it")
    c.add_argument("--confirm", action="store_true", help="actually send the reads")
    c = ws(dsub.add_parser("ca", help="read the CA that signs the cluster's routes "
                                      "(OpenShift) and write it to a file, for "
                                      "prometheus.ca_bundle"))
    c.add_argument("--context", default=None, help="the kubeconfig context (default: "
                                                   "cluster.yaml's kubernetes.context, else "
                                                   "the kubeconfig's current context)")
    c.add_argument("--out", default=None, metavar="PATH",
                   help="where to write it (default: ~/.ascender/<cluster_id>-ingress-ca.pem)")
    c.add_argument("--cluster-id", default=None,
                   help="the cluster's name for the default path, when there is no "
                        "cluster.yaml yet")
    c.add_argument("--replace", action="store_true",
                   help="write over a different file already at the path")
    c.add_argument("--confirm", action="store_true", help="actually send the read")
    c = ws(dsub.add_parser("approve", help="the owner's yes: write the draft as cluster.yaml "
                                           "(first time only)"))
    c.add_argument("--digest", required=True, help="the draft's short code (12+ characters)")
    c.add_argument("--who", required=True, help="the owner's name")
    c.add_argument("--quote", required=True, help="the owner's reply, word for word, with the "
                                                  "short code")

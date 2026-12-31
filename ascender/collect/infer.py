"""Values worked out from what kubectl returned, not declared (plan Phase 2).

- Pool membership: which pods belong to which declared pool, from the pods'
  labels. With one pool in a namespace, the namespace is enough (C2). With
  several, the pool's server label decides. Prometheus spells a label
  `llm-d.ai/guide` as `llm_d_ai_guide`; both spellings are matched.
- The pods a pool's own InferencePool selects, for a pool that shares its
  namespace and declares no server label.
- The pool name each EPP serves, from its `--pool-name` argument.
- Each pod's component: the role label (prefill, decode, ...), or "epp" for
  an EPP's pods.

Every value is returned with `"inferred": true` (manifest.build adds it)
and compared with cluster.yaml. A difference is a change for the owner to
confirm, never a silent fix (C2, C4).
"""
from __future__ import annotations

import re
from typing import Any, Iterable, Mapping, Optional, Sequence

from detectors.core import scope


def prom_label(key: str) -> str:
    """A Kubernetes label key as Prometheus spells it."""
    return re.sub(r"[^A-Za-z0-9_]", "_", key)


def label(labels: Mapping[str, str], prom_name: str) -> Optional[str]:
    for k, v in (labels or {}).items():
        if k == prom_name or prom_label(k) == prom_name:
            return str(v)
    return None


def items(doc: Optional[Mapping[str, Any]]) -> list[Mapping[str, Any]]:
    if not isinstance(doc, Mapping):
        return []
    return [x for x in doc.get("items") or [] if isinstance(x, Mapping)]


def _meta(obj: Mapping[str, Any]) -> Mapping[str, Any]:
    return obj.get("metadata") or {}


EPP_NAME_LABEL = "app_kubernetes_io_name"


def epp_name_of(obj: Mapping[str, Any], known: Iterable[str]) -> Optional[str]:
    """The EPP an object belongs to: its app.kubernetes.io/name label when
    that names a known EPP, else its own name when that does."""
    known = set(known)
    v = label(_meta(obj).get("labels") or {}, EPP_NAME_LABEL)
    if v in known:
        return v
    n = _meta(obj).get("name")
    return n if n in known else None


def pool_name_arg(deploy: Mapping[str, Any]) -> Optional[str]:
    """The value of `--pool-name` (or `-pool-name`) in any container's args."""
    tpl = ((deploy.get("spec") or {}).get("template") or {}).get("spec") or {}
    for c in tpl.get("containers") or []:
        args = [str(a) for a in (c.get("args") or []) + (c.get("command") or [])]
        for i, a in enumerate(args):
            flag, eq, val = a.partition("=")
            if flag.lstrip("-") == "pool-name":
                if eq:
                    return val
                if i + 1 < len(args):
                    return args[i + 1]
    return None


def epp_pool_names(deployments: Optional[Mapping[str, Any]], cluster: scope.Cluster,
                   namespace: str) -> list[dict[str, Any]]:
    """One inferred value per EPP deployment that has a --pool-name."""
    out = []
    for d in items(deployments):
        pn = pool_name_arg(d)
        if pn is None:
            continue
        name = str(_meta(d).get("name"))
        epp = epp_name_of(d, [e.name for e in cluster.epps]) or name
        out.append({"what": "epp_pool_name", "namespace": namespace, "epp": epp,
                    "value": pn, "from": f"deployment {name}: --pool-name"})
    return out


def pod_pools(pods: Optional[Mapping[str, Any]], cluster: scope.Cluster,
              namespace: str) -> dict[str, list[str]]:
    """pool id -> its pod names in this namespace; "" -> pods in no pool;
    "*two*" -> pods two pools' labels both claim (should never happen).
    A pool alone in cluster.yaml for its namespace gets every pod there,
    unless it declares a server_label: the namespace may hold an
    InferencePool the owner did not pick, so its label says which pods are
    the pool's (issue #351)."""
    pools = cluster.pools_in_namespace(namespace)
    out: dict[str, list[str]] = {p.id: [] for p in pools}
    out[""] = []
    for pod in items(pods):
        name = str(_meta(pod).get("name"))
        labels = _meta(pod).get("labels") or {}
        if len(pools) == 1 and pools[0].server_label is None:
            out[pools[0].id].append(name)
            continue
        hits = [p.id for p in pools if p.server_label is not None
                and label(labels, p.server_label.name) == p.server_label.value]
        if len(hits) == 1:
            out[hits[0]].append(name)
        elif not hits:
            out[""].append(name)
        else:
            out.setdefault("*two*", []).append(name)
    return {k: sorted(v) for k, v in out.items()}


def membership(pods: Optional[Mapping[str, Any]], cluster: scope.Cluster,
               namespace: str) -> list[dict[str, Any]]:
    got = pod_pools(pods, cluster, namespace)
    out = []
    for p in cluster.pools_in_namespace(namespace):
        by = (f"label {p.server_label.name}={p.server_label.value}" if p.server_label
              else "namespace (one pool in it)" if len(cluster.pools_in_namespace(namespace)) == 1
              else "no server label declared")
        out.append({"what": "pool_pods", "pool": p.id, "namespace": namespace,
                    "value": got.get(p.id, []), "from": by})
    return out


def pool_selector(obj: Mapping[str, Any]) -> dict[str, str]:
    """The labels an InferencePool selects its pods by (v1 and v1alpha2)."""
    sel = (obj.get("spec") or {}).get("selector") or {}
    if isinstance(sel, Mapping) and isinstance(sel.get("matchLabels"), Mapping):
        sel = sel["matchLabels"]
    return {str(k): str(v) for k, v in (sel or {}).items()
            if not isinstance(v, (dict, list))} if isinstance(sel, Mapping) else {}


def selected_pods(pods: Optional[Mapping[str, Any]], cluster: scope.Cluster, pool: scope.Pool,
                  inference_pools: Optional[Mapping[str, Any]]
                  ) -> tuple[list[str], Optional[str]]:
    """The pods the pool's own InferencePool selects, and the selector in
    words, for a pool that shares its namespace and declares no
    server_label (issue #252). Without the label, the pool's pods can't be
    told apart by it, but the saved InferencePool says which pods it
    serves. A pod another InferencePool of the namespace also selects is
    left out: it can't be told which pool it is. ([], None) when the pool
    has a server_label, is alone in its namespace, declares no
    InferencePool, or none of its InferencePools was saved with a
    selector."""
    if (pool.server_label is not None or not cluster.shares_namespace(pool.id)
            or not pool.inference_pools or not inference_pools):
        return [], None
    entries = [{"name": str(_meta(o).get("name") or ""), "selector": pool_selector(o)}
               for o in items(inference_pools)]
    mine = [e for e in entries if e["name"] in pool.inference_pools and e["selector"]]
    theirs = [e["selector"] for e in entries
              if e["name"] not in pool.inference_pools and e["selector"]]
    if not mine:
        return [], None

    def picks(labels: Mapping[str, Any], sel: Mapping[str, str]) -> bool:
        return all(str(labels.get(k)) == v for k, v in sel.items())
    names = []
    for p in items(pods):
        labels = _meta(p).get("labels") or {}
        if (any(picks(labels, e["selector"]) for e in mine)
                and not any(picks(labels, s) for s in theirs)):
            names.append(str(_meta(p).get("name")))
    words = "; ".join(f"InferencePool {e['name']}: "
                      + ", ".join(f"{k}={v}" for k, v in sorted(e["selector"].items()))
                      for e in mine)
    return sorted(names), words


def component_of(pod: Mapping[str, Any], pool: scope.Pool, epp_names: Iterable[str]) -> str:
    if epp_name_of(pod, epp_names):
        return "epp"
    role = label(_meta(pod).get("labels") or {}, pool.role_label)
    return role or "other"


def changes(cluster: scope.Cluster, inferred: Sequence[Mapping[str, Any]],
            namespace: str) -> list[dict[str, str]]:
    """What the owner should confirm, as {kind, pool_id, message}."""
    out = []
    for x in inferred:
        if x["what"] == "epp_pool_name":
            # By name in this namespace: two namespaces may each declare an
            # EPP of the same name (scope.cluster_from_dict).
            e = cluster.epp(x["epp"], namespace)
            if e is None:
                out.append({"kind": "undeclared_epp", "pool_id": "_cluster",
                            "message": f"EPP {x['epp']} in {namespace} serves pool name "
                                       f"{x['value']!r} and is not in cluster.yaml for "
                                       "this namespace"})
                continue
            want = cluster.pool(e.pool).inference_pools
            if want and x["value"] not in want:
                said = " or ".join(repr(w) for w in want)
                out.append({"kind": "epp_pool_name_differs", "pool_id": e.pool,
                            "message": f"EPP {e.name} serves {x['value']!r}, cluster.yaml says "
                                       f"{said}"})
        if x["what"] == "pool_pods":
            pool = cluster.pool(x["pool"])
            if pool.expected_servers is not None and not x["value"]:
                out.append({"kind": "pool_has_no_pods", "pool_id": pool.id,
                            "message": f"no pods found for pool {pool.id} in {namespace}"})
    return out

"""Snapshot diff: cluster config and code versions, day against day.

**Config** is what kubectl returned (`cluster-config/<namespace>/<type>.json`).
These types are compared: deployments, statefulsets (not the ones another
object owns, such as a LeaderWorkerSet's: they copy it), leaderworkersets, configmaps,
services, httproutes. Pods are left out (they come and go with every
rollout; their images are in versions.json). Events are not settings.
`inferencepools` and `inferenceobjectives` are Forbidden.

Each object is flattened to `path -> value`. A list of named things
(containers, env, volumes, ports) is keyed by name, so one new env var is
one change. A list of plain strings (args, command) is one text, so a
changed flag shows as a changed line.

Each object gets a stable key, its component and its pools:

    EPP deployment       key by EPP name; component epp
    a role's workload    key by role (prefill, decode) when one object of
                         that type has the role; component is the role
    configmap            key by name; component and pools of the
                         workloads that mount it
    anything else        key by name; component other

With one pool in a namespace every object there is that pool's. With
several, an object goes to the pool its labels name; when that can't be
told it goes to every pool in the namespace, marked "pool not told".

**Versions** come from versions.json: per pool and component, each
container's image digests, and any version the owner supplied. A
container is a vLLM server (`vllm_server`, so its image is code, whatever
the container is called: `vllm`, `modelserver`, ...) when the day's
`vllm_info` names a vLLM version for it, or its image digest is one the
workspace's image-versions.json knows as vLLM (ascender.collect.vllm_info).

Missing is never "unchanged": a type or part not collected on either day
is "not known", with why. An env value withheld on either day is "can't
tell".

A first record is not a change either. A version no earlier day recorded
is "first-seen" (diff_versions). A configmap that no workload in its
namespace mounts or reads env from is still listed when it changes, but
marked `no_user`: no finding depends on it (Kubernetes' own
`kube-root-ca.crt` and the like).
"""
from __future__ import annotations

import difflib
import json
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from ascender.collect import vllm_info

from ascender.collect import infer, redact
from ascender.snapshot import not_collected as nc
from detectors.core import scope

WITHHELD = redact.WITHHELD
WORKLOADS = ("deployments", "statefulsets", "leaderworkersets")
CONFIG_TYPES = WORKLOADS + ("configmaps", "services", "httproutes")
#: Containers whose image is llm-d or vLLM code.
CODE_CONTAINERS = ("vllm", "epp")
#: Fields that are set by the cluster, not by anyone's choice.
_SERVICE_DROP = ("clusterIP", "clusterIPs")
_CLIP = 300
_MAX_LINES = 20

NOT_COLLECTED = "not collected"
COLLECTED = "collected"


def _load(path: Path) -> Optional[Any]:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def _nc_reasons(folder: Path) -> dict[str, str]:
    doc = _load(Path(folder) / nc.FILE) or []
    return {str(e.get("what")): str(e.get("why")) for e in doc if isinstance(e, Mapping)}


def part_why(folder: Path, part: str) -> str:
    """Why a part is not in the snapshot, from its not-collected list."""
    reasons = _nc_reasons(folder)
    return reasons.get(part) or f"no {part} in the snapshot"


# --------------------------------------------------------------------------- #
# Flattening
# --------------------------------------------------------------------------- #


def flatten(value: Any, prefix: str = "") -> dict[str, Any]:
    out: dict[str, Any] = {}
    if isinstance(value, Mapping):
        if not value:
            out[prefix] = {}
        for k in sorted(value):
            out.update(flatten(value[k], f"{prefix}.{k}" if prefix else str(k)))
    elif isinstance(value, list):
        if not value:
            out[prefix] = []
        elif all(isinstance(x, str) for x in value):
            out[prefix] = "\n".join(value)
        elif all(isinstance(x, Mapping) and isinstance(x.get("name"), str) for x in value) \
                and len({x["name"] for x in value}) == len(value):
            for x in value:
                rest = {k: v for k, v in x.items() if k != "name"}
                out.update(flatten(rest, f"{prefix}[{x['name']}]") if rest
                           else {f"{prefix}[{x['name']}]": {}})
        else:
            for i, x in enumerate(value):
                out.update(flatten(x, f"{prefix}[{i}]"))
    else:
        out[prefix] = value
    return out


def _template(obj: Mapping[str, Any], rtype: str) -> Mapping[str, Any]:
    spec = obj.get("spec") or {}
    if rtype == "leaderworkersets":
        return (spec.get("leaderWorkerTemplate") or {}).get("workerTemplate") or {}
    return spec.get("template") or {}


def _fields(obj: Mapping[str, Any], rtype: str) -> dict[str, Any]:
    meta = obj.get("metadata") or {}
    if rtype == "configmaps":
        keep = {"data": obj.get("data") or {}}
        if obj.get("binaryData"):
            keep["binaryData"] = obj["binaryData"]
        return flatten(keep)
    if rtype == "services":
        spec = {k: v for k, v in (obj.get("spec") or {}).items() if k not in _SERVICE_DROP}
        return flatten({"spec": spec})
    if rtype == "httproutes":
        return flatten({"spec": obj.get("spec") or {}})
    ann = {k: v for k, v in (meta.get("annotations") or {}).items() if k != redact.LAST_APPLIED}
    return flatten({"labels": meta.get("labels") or {}, "annotations": ann,
                    "spec": obj.get("spec") or {}})


def _configmap_refs(obj: Mapping[str, Any], rtype: str) -> set[str]:
    """The configmaps a workload mounts or reads env from. A
    LeaderWorkerSet's leader template counts as well as its worker's."""
    names = _pod_configmap_refs(_template(obj, rtype).get("spec") or {})
    if rtype == "leaderworkersets":
        leader = ((obj.get("spec") or {}).get("leaderWorkerTemplate") or {}).get(
            "leaderTemplate") or {}
        names |= _pod_configmap_refs(leader.get("spec") or {})
    return names


def _pod_configmap_refs(spec: Mapping[str, Any]) -> set[str]:
    names = {str((v.get("configMap") or {}).get("name")) for v in spec.get("volumes") or []
             if isinstance(v, Mapping) and v.get("configMap")}
    for v in spec.get("volumes") or []:
        for src in ((v.get("projected") or {}).get("sources") or []) if isinstance(v, Mapping) \
                else []:
            if isinstance(src, Mapping) and src.get("configMap"):
                names.add(str(src["configMap"].get("name")))
    for c in (spec.get("containers") or []) + (spec.get("initContainers") or []):
        for ef in c.get("envFrom") or []:
            if (ef.get("configMapRef") or {}).get("name"):
                names.add(str(ef["configMapRef"]["name"]))
        for e in c.get("env") or []:
            ref = ((e.get("valueFrom") or {}).get("configMapKeyRef") or {}).get("name")
            if ref:
                names.add(str(ref))
    return names


# --------------------------------------------------------------------------- #
# One snapshot's config
# --------------------------------------------------------------------------- #


def _is_epp(obj: Mapping[str, Any], rtype: str, declared: Iterable[str]) -> Optional[str]:
    """The EPP this workload is, or None."""
    if rtype != "deployments":
        return None
    meta = obj.get("metadata") or {}
    name = infer.epp_name_of(obj, declared)
    if name:
        return name
    tl = (_template(obj, rtype).get("metadata") or {}).get("labels") or {}
    if infer.pool_name_arg(obj) is not None or infer.label(tl, "llm_d_ai_component") == "epp":
        return infer.label(meta.get("labels") or {}, infer.EPP_NAME_LABEL) or str(meta.get("name"))
    return None


def _pools_for(obj: Mapping[str, Any], rtype: str, ns: str, cluster: scope.Cluster,
               epp: Optional[str]) -> tuple[list[str], bool]:
    """(pool ids, told): the pools an object belongs to."""
    here = cluster.pools_in_namespace(ns)
    if len(here) == 1:
        return [here[0].id], True
    if epp is not None:
        e = cluster.epp(epp, ns)
        if e is not None:
            return [e.pool], True
        pn = infer.pool_name_arg(obj)
        hits = [p.id for p in here if pn and pn in p.inference_pools]
        if len(hits) == 1:
            return hits, True
    if rtype in WORKLOADS:
        tl = (_template(obj, rtype).get("metadata") or {}).get("labels") or {}
        hits = [p.id for p in here if p.server_label is not None
                and infer.label(tl, p.server_label.name) == p.server_label.value]
        if len(hits) == 1:
            return hits, True
    return sorted(p.id for p in here), False


def workload_pools(obj: Mapping[str, Any], rtype: str, ns: str,
                   cluster: scope.Cluster) -> tuple[list[str], bool]:
    """(pool ids, told): the pools a workload belongs to, as the config
    diff places it (an EPP by its pool, else by its labels)."""
    epp = _is_epp(obj, rtype, [e.name for e in cluster.epps])
    return _pools_for(obj, rtype, ns, cluster, epp)


def config_facts(folder: Path, cluster: scope.Cluster) -> dict[str, Any]:
    """One snapshot's cluster config, flattened and keyed. Status
    "not collected" (with why) when the snapshot holds none."""
    folder = Path(folder)
    if not nc.part_present(folder, "cluster-config"):
        return {"status": NOT_COLLECTED, "why": part_why(folder, "cluster-config"),
                "types": {}, "objects": {}}
    reasons = _nc_reasons(folder)
    declared = [e.name for e in cluster.epps]
    types: dict[str, str] = {}
    raw: list[dict[str, Any]] = []
    for ns in cluster.namespaces():
        for rtype in CONFIG_TYPES:
            p = folder / "cluster-config" / ns / f"{rtype}.json"
            where = f"{ns}/{rtype}"
            doc = _load(p)
            if doc is None:
                why = reasons.get(f"cluster-config:{where}") or reasons.get("cluster-config") \
                    or "not in the snapshot"
                types[where] = f"{NOT_COLLECTED}: {why}"
                continue
            types[where] = COLLECTED
            for obj in infer.items(doc):
                meta = obj.get("metadata") or {}
                if rtype == "statefulsets" and meta.get("ownerReferences"):
                    continue          # made and kept by its owner (a LeaderWorkerSet)
                epp = _is_epp(obj, rtype, declared)
                pools, told = _pools_for(obj, rtype, ns, cluster, epp)
                if epp is not None:
                    comp = "epp"
                elif rtype in WORKLOADS:
                    tl = (_template(obj, rtype).get("metadata") or {}).get("labels") or {}
                    roles = {infer.label(tl, cluster.pool(p).role_label) for p in pools}
                    roles.discard(None)
                    comp = roles.pop() if len(roles) == 1 else "other"
                else:
                    comp = "other"
                raw.append({"namespace": ns, "type": rtype, "name": str(meta.get("name")),
                            "epp": epp, "component": comp, "pools": pools, "pool_told": told,
                            "refs": sorted(_configmap_refs(obj, rtype)) if rtype in WORKLOADS
                            else [], "fields": _fields(obj, rtype)})
    # configmaps take the component and pools of the workloads that mount them
    users: dict[tuple[str, str], list[dict[str, Any]]] = {}
    for o in raw:
        for r in o["refs"]:
            users.setdefault((o["namespace"], r), []).append(o)
    for o in raw:
        if o["type"] != "configmaps":
            continue
        us = users.get((o["namespace"], o["name"])) or []
        if us:
            comps = sorted({u["component"] for u in us})
            o["component"] = comps[0] if len(comps) == 1 else "+".join(comps)
            o["pools"] = sorted({p for u in us for p in u["pools"]})
            o["pool_told"] = all(u["pool_told"] for u in us)
            o["used_by"] = sorted(f"{u['type']}/{u['name']}" for u in us)
    # keys: an EPP by its name, a role's one workload by its role
    count: dict[tuple, int] = {}
    for o in raw:
        if o["epp"] is None and o["component"] not in ("other",) and o["type"] in WORKLOADS:
            k = (o["namespace"], o["type"], o["component"], tuple(o["pools"]))
            count[k] = count.get(k, 0) + 1
    objects: dict[str, Any] = {}
    for o in raw:
        if o["epp"] is not None:
            ident = f"epp={o['epp']}"
        elif o["type"] in WORKLOADS and o["component"] != "other" and \
                count[(o["namespace"], o["type"], o["component"], tuple(o["pools"]))] == 1:
            ident = f"role={o['component']}"
            if len(cluster.pools_in_namespace(o["namespace"])) > 1:
                ident += f",pools={'+'.join(o['pools'])}"
        else:
            ident = o["name"]
        key = f"{o['namespace']}/{o['type']}/{ident}"
        o.pop("refs", None)
        objects[key] = o
    return {"status": COLLECTED, "why": None, "types": types, "objects": objects}


# --------------------------------------------------------------------------- #
# One snapshot's versions
# --------------------------------------------------------------------------- #


def version_facts(folder: Path) -> dict[str, Any]:
    """pool/component/container -> sorted image digests (or images when no
    digest), plus versions the owner supplied."""
    folder = Path(folder)
    doc = _load(folder / "versions.json")
    if doc is None:
        return {"status": NOT_COLLECTED, "why": part_why(folder, "versions"), "items": {}}
    items: dict[str, Any] = {}
    servers = {(str(r.get("pool")), str(r.get("component")), str(r.get("container")))
               for r in doc.get("vllm_info") or [] if isinstance(r, Mapping) and r.get("version")}
    ws = folder.parent.parent
    cache = vllm_info.load(ws if (ws / vllm_info.CACHE_FILE).is_file() else None)
    for pid, comps in (doc.get("pools") or {}).items():
        for comp, rows in (comps or {}).items():
            per: dict[str, set[str]] = {}
            for r in rows or []:
                per.setdefault(str(r.get("container")), set()).add(
                    str(r.get("image_id") or r.get("image")))
            for cont, ids in per.items():
                items[f"{pid}/{comp}/{cont}"] = {"pool": pid, "component": comp,
                                                 "container": cont, "images": sorted(ids)}
                if comp not in vllm_info.NOT_SERVERS and (
                        (pid, comp, cont) in servers
                        or any(vllm_info.known(cache, i) for i in ids)):
                    items[f"{pid}/{comp}/{cont}"]["vllm_server"] = True
    for s in doc.get("supplied") or []:
        if isinstance(s, Mapping) and s.get("component"):
            items[f"supplied/{s['component']}"] = {
                "pool": s.get("pool"), "component": str(s["component"]), "container": None,
                "images": [str(s.get("value"))], "supplied_on": s.get("date")}
    return {"status": COLLECTED, "why": None, "items": items}


# --------------------------------------------------------------------------- #
# Diffs
# --------------------------------------------------------------------------- #


def _clip(v: Any) -> Any:
    if isinstance(v, str) and len(v) > _CLIP:
        return v[:_CLIP] + f"... ({len(v)} characters)"
    return v


def _withheld(v: Any) -> bool:
    return isinstance(v, str) and (v == WITHHELD or v.endswith("=" + WITHHELD))


def field_changes(was: Mapping[str, Any], now: Mapping[str, Any]
                  ) -> tuple[list[dict[str, Any]], list[str], int]:
    """(changes, paths that can't be told, paths withheld on both days)."""
    changes, cant, both = [], [], 0
    for path in sorted(set(was) | set(now)):
        a, b = was.get(path, _ABSENT), now.get(path, _ABSENT)
        if _withheld(a) and _withheld(b):
            both += 1
            continue
        if _withheld(a) or _withheld(b):
            if a is _ABSENT or b is _ABSENT:
                changes.append({"path": path, "was": "absent" if a is _ABSENT else "set",
                                "now": "absent" if b is _ABSENT else "set",
                                "note": "the value is withheld; only its presence is compared"})
            else:
                cant.append(path)
            continue
        if a == b:
            continue
        if isinstance(a, str) and isinstance(b, str) and ("\n" in a or "\n" in b):
            rm, add = [], []
            for line in difflib.ndiff(a.splitlines(), b.splitlines()):
                if line.startswith("- "):
                    rm.append(_clip(line[2:]))
                elif line.startswith("+ "):
                    add.append(_clip(line[2:]))
            changes.append({"path": path, "lines_removed": rm[:_MAX_LINES],
                            "lines_added": add[:_MAX_LINES],
                            "lines_left_out": max(0, len(rm) - _MAX_LINES)
                            + max(0, len(add) - _MAX_LINES)})
            continue
        changes.append({"path": path, "was": "absent" if a is _ABSENT else _clip(a),
                        "now": "absent" if b is _ABSENT else _clip(b)})
    return changes, cant, both


class _Absent:
    def __repr__(self) -> str:
        return "absent"


_ABSENT = _Absent()


def diff_config(was: Mapping[str, Any], now: Mapping[str, Any]) -> dict[str, Any]:
    """What changed from `was` to `now` (two config_facts). Objects whose
    type was not collected on either day are "not known"."""
    out: dict[str, Any] = {"changes": [], "not_known": [], "cant_tell": [],
                           "withheld_both_days": 0}
    if was.get("status") != COLLECTED or now.get("status") != COLLECTED:
        out["not_known"].append({"what": "cluster-config", "why": now.get("why")
                                 if now.get("status") != COLLECTED else was.get("why")})
        return out
    wo, no = was.get("objects") or {}, now.get("objects") or {}

    def type_ok(key: str) -> Optional[str]:
        ns, rtype = key.split("/", 2)[:2]
        for side, facts in (("before", was), ("now", now)):
            st = (facts.get("types") or {}).get(f"{ns}/{rtype}")
            if st != COLLECTED:
                return f"{ns}/{rtype} {side}: {st or 'not collected: namespace not read'}"
        return None

    for key in sorted(set(wo) | set(no)):
        a, b = wo.get(key), no.get(key)
        why = type_ok(key)
        if why is not None:
            out["not_known"].append({"what": key, "why": why})
            continue
        base = {k: (b or a)[k] for k in ("namespace", "type", "name", "component", "pools",
                                         "pool_told", "epp")}
        if base["type"] == "configmaps":
            used = sorted(set((a or {}).get("used_by") or []) | set((b or {}).get("used_by")
                                                                    or []))
            base["used_by"] = used
            if not used:
                base["no_user"] = True
        if a is None or b is None:
            out["changes"].append(dict(base, object=key, kind="appeared" if a is None else "gone"))
            continue
        ch, cant, both = field_changes(a["fields"], b["fields"])
        out["withheld_both_days"] += both
        if cant:
            out["cant_tell"].append(dict(base, object=key, paths=cant))
        if ch:
            out["changes"].append(dict(base, object=key, kind="changed", fields=ch))
    return out


#: A version on record for the first time: no earlier day recorded it.
FIRST_SEEN = "first-seen"


def diff_versions(was: Mapping[str, Any], now: Mapping[str, Any],
                  look_back: Optional[Callable[[str], Optional[tuple[str, Mapping[str, Any]]]]]
                  = None, pool_before: Optional[Callable[[Any], bool]] = None
                  ) -> dict[str, Any]:
    """What changed from `was` to `now` (two version_facts).

    A record is not a change. An item `was` lacks is compared with the
    newest older day that recorded it (`look_back(key)` gives that day and
    its item). When no day did, it "appeared" if `was`, or an older day
    (`pool_before(pool)`), recorded any version of its pool: a new
    container or router in a known pool, even when the day between missed
    the pool. Otherwise it is "first-seen" (a new pool), listed apart and
    never a change. Likewise an item `now` lacks is
    "gone" only when `now` records some version of its pool; otherwise it
    is "not known". A supplied version is the owner's own record: its
    first record is "first-seen", its removal "gone"."""
    out: dict[str, Any] = {"changes": [], "not_known": [], "first_seen": []}
    if was.get("status") != COLLECTED or now.get("status") != COLLECTED:
        out["not_known"].append({"what": "versions", "why": now.get("why")
                                 if now.get("status") != COLLECTED else was.get("why")})
        return out
    wi, ni = was.get("items") or {}, now.get("items") or {}

    def held(items: Mapping[str, Any]) -> set[Any]:
        """The pools with some version recorded."""
        return {i.get("pool") for k, i in items.items() if not k.startswith("supplied/")}

    held_was, held_now = held(wi), held(ni)
    for key in sorted(set(wi) | set(ni)):
        a, b = wi.get(key), ni.get(key)
        was_day = None
        if a is None and look_back is not None:
            got = look_back(key)
            if got is not None:
                was_day, a = got
        if a is not None and b is not None and a["images"] == b["images"]:
            continue
        base = dict(b or a)
        base["code"] = (base.get("container") in CODE_CONTAINERS or bool(base.get("vllm_server"))
                        or key.startswith("supplied/"))
        if a is None:
            if not key.startswith("supplied/") and (
                    base.get("pool") in held_was
                    or (pool_before is not None and pool_before(base.get("pool")))):
                # new in a pool recorded before: a real change
                out["changes"].append(dict(base, object=key, kind="appeared", was=None,
                                           now=b["images"]))
            else:
                out["first_seen"].append(dict(base, object=key, kind=FIRST_SEEN))
            continue
        if b is None and not key.startswith("supplied/") and a.get("pool") not in held_now:
            out["not_known"].append({"what": key, "why": f"pool {a.get('pool')} has no "
                                     "version recorded on this day; not called gone"})
            continue
        ch = dict(base, object=key, kind="gone" if b is None else "changed",
                  was=a["images"], now=None if b is None else b["images"])
        if was_day is not None:
            ch["was_day"] = was_day
        out["changes"].append(ch)
    return out

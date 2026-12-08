"""Which pods each prefix producer's index holds, read from a recorded EPP config.

Onboarding calls `infer`. It writes the answer into the draft fit as
`pools.<pool>.prefix_producers`; the owner approves it with the rest of the
fit. The rule pack and headroom read it from rules/fitted.yaml and fill
$PREFILL_INDEX_PRODUCERS and $DECODE_INDEX_PRODUCERS (detectors.core.scope).

Why it matters. `llm_d_epp_prefix_gpu_miss_tokens_total{reason="filtered"}`
counts tokens another pod held that a filter removed. Each producer looks at
every candidate pod, so a producer whose index holds decode pods, recorded
against a prefill pick, counts every token on decode pods as `filtered`. That
is not a loss: a decode pod can never serve the prefill. `filtered` is read
only for a producer whose index holds the role the pick is recorded under.

How it is read, offline, from the day's snapshot (cluster-config/<namespace>/):

1. The EPPs in use that day (the snapshot's pool record, else cluster.yaml's
   active EPPs).
2. Each EPP's Deployment: the `--config-file` path, the volume mounted there,
   and the ConfigMap and key behind it.
3. In that config, each plugin with a `kvEventsConfig`: its name (or type),
   and the role in `podDiscoveryConfig.podLabelSelector`. The role key is the
   Kubernetes label whose Prometheus name is the pool's role label
   (cluster.yaml `role_label`, default llm_d_ai_role).
4. One role (`=`, `==`, or `in` with one value): that role. No role term, or
   both roles: "all". A pool with one scheduling profile has no role split:
   its picks are recorded as "decode", so an index of every pod is "decode".

Anything it cannot read for sure (no recorded config, a selector it cannot
parse, EPPs that disagree) is listed under "needs a look", and that producer
is left out. When no producer can be read, there is no block at all: the
rules that need it then ask nothing and say why. Nothing is guessed.
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from ascender.rules import discover
from detectors.core import scope

ROLES = ("prefill", "decode")
GPU_MISS = "llm_d_epp_prefix_gpu_miss_tokens_total"


def prom_name(label: str) -> str:
    """A Kubernetes label key as Prometheus writes it (llm-d.ai/role ->
    llm_d_ai_role)."""
    return re.sub(r"[^A-Za-z0-9_]", "_", label)


def _terms(selector: str) -> list[str]:
    """Split a label selector on the commas outside parentheses."""
    out, depth, cur = [], 0, ""
    for ch in selector:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        if ch == "," and depth == 0:
            out.append(cur.strip())
            cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out


_EQ = re.compile(r"^([^=!\s]+)\s*(==|=|!=)\s*(\S*)$")
_SET = re.compile(r"^(\S+)\s+(in|notin)\s*\(([^)]*)\)$")


def selector_role(selector: Optional[str], role_label: str) -> tuple[Optional[str], str]:
    """(index role, how it was read) for one podLabelSelector. The role is
    None when it cannot be read for sure."""
    if selector is None or not str(selector).strip():
        return "all", "no podLabelSelector: the index holds every discovered pod"
    found = None
    for term in _terms(str(selector)):
        m, s = _EQ.match(term), _SET.match(term)
        key = (m or s).group(1) if (m or s) else term.lstrip("!").strip()
        if prom_name(key) != role_label:
            continue
        if found is not None:
            return None, f"the role label appears twice in {selector!r}"
        if m and m.group(2) in ("=", "=="):
            found = {m.group(3)}
        elif s and s.group(2) == "in":
            found = {v.strip() for v in s.group(3).split(",") if v.strip()}
        else:
            return None, f"a role term {term!r} that does not name the role it keeps"
    if found is None:
        return "all", f"no {role_label} term in {selector!r}: the index holds every role"
    if found == {"prefill"} or found == {"decode"}:
        role = next(iter(found))
        return role, f"{role_label} {role} in {selector!r}"
    if found == set(ROLES):
        return "all", f"both roles in {selector!r}"
    return None, f"role value(s) {sorted(found)} in {selector!r} are neither prefill nor decode"


def _config_of(deployment: Mapping[str, Any], configmaps: Mapping[str, Mapping[str, Any]]
               ) -> tuple[Optional[str], str]:
    """(the EPP config text, where it came from) for one EPP Deployment."""
    spec = ((deployment.get("spec") or {}).get("template") or {}).get("spec") or {}
    volumes = {v.get("name"): v for v in spec.get("volumes") or []}
    for c in spec.get("containers") or []:
        args = [str(a) for a in c.get("args") or []]
        path = None
        for i, a in enumerate(args):
            if a == "--config-file" and i + 1 < len(args):
                path = args[i + 1]
            elif a.startswith("--config-file="):
                path = a.split("=", 1)[1]
        if path is None:
            continue
        for mnt in c.get("volumeMounts") or []:
            base = str(mnt.get("mountPath") or "").rstrip("/")
            if not path.startswith(base + "/"):
                continue
            cm = (volumes.get(mnt.get("name")) or {}).get("configMap") or {}
            key = path[len(base) + 1:]
            data = (configmaps.get(cm.get("name")) or {}).get("data") or {}
            if key in data:
                return data[key], f"configmap {cm.get('name')} key {key}"
            return None, f"configmap {cm.get('name')!r} key {key!r} is not in the recorded configmaps"
        return None, f"no recorded volume holds --config-file {path}"
    return None, "no container passes --config-file"


def _items(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    doc = json.loads(path.read_text(encoding="utf-8"))
    return list(doc.get("items") or []) if isinstance(doc, Mapping) else []


def producers_in_config(text: str, role_label: str) -> dict[str, Any]:
    """{"index_role": {name: role}, "how": {name: why}, "look": [..]} for one
    EPP config text."""
    try:
        cfg = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        return {"index_role": {}, "how": {}, "look": [f"the EPP config is not YAML: {exc}"]}
    roles: dict[str, str] = {}
    how: dict[str, str] = {}
    look: list[str] = []
    one_profile = len(cfg.get("schedulingProfiles") or []) == 1
    for p in cfg.get("plugins") or []:
        params = p.get("parameters") or {}
        kv = params.get("kvEventsConfig")
        if not isinstance(kv, Mapping):
            continue
        name = str(p.get("name") or p.get("type"))
        if kv.get("discoverPods") is False:
            look.append(f"producer {name}: discoverPods is false, so its pods are not chosen "
                        "by a selector; left out")
            continue
        sel = (kv.get("podDiscoveryConfig") or {}).get("podLabelSelector")
        role, why = selector_role(sel, role_label)
        if role is None:
            look.append(f"producer {name}: {why}; left out")
            continue
        if role == "all" and one_profile:
            role, why = "decode", why + "; one scheduling profile (no prefill/decode split), " \
                                        "so its picks are recorded as decode"
        roles[name], how[name] = role, why
    return {"index_role": roles, "how": how, "look": look}


def producers_in_data(snapshot: Path, epps: Sequence[str], namespace: str) -> Optional[list[str]]:
    """The plugin_name values on the day's raw gpu-miss series for these EPPs
    (None: no raw data for it)."""
    folder = Path(snapshot) / "series" / discover.metric_dir(GPU_MISS)
    if not folder.is_dir():
        return None
    names: set[str] = set()
    for f in sorted(folder.glob("*.json.gz")):
        for r in discover._results(f):
            lab = r.get("metric") or {}
            if lab.get("namespace") == namespace and lab.get(discover.EPP_LABEL) in set(epps):
                if lab.get("plugin_name"):
                    names.add(str(lab["plugin_name"]))
    return sorted(names)


def infer_newest(workspace: Path, cluster: scope.Cluster, pool_id: str,
                 days: Sequence[str]) -> dict[str, Any]:
    """`infer` on the newest of `days` that has a recorded EPP config."""
    res: dict[str, Any] = {}
    for day in sorted(days, reverse=True):
        res = infer(workspace, cluster, pool_id, day)
        if res["config_found"]:
            return res
    if days:
        res["needs_a_look"] = [
            f"prefix producers: no recorded EPP config on any day read ({min(days)}..{max(days)}),"
            " so which pods each prefix producer indexes is not known; the rules that need it "
            "ask nothing"]
    return res


def infer(workspace: Path, cluster: scope.Cluster, pool_id: str, day: str) -> dict[str, Any]:
    """The pool's prefix producers on `day`. Keys: index_role (name -> role;
    empty when nothing could be read), from (the source, in words), how
    (name -> why), needs_a_look (list), block (the fitted.yaml block, or
    None)."""
    pool = cluster.pool(pool_id)
    snap = Path(workspace) / "snapshots" / day
    epps = discover.epps_in_use(snap, pool_id) or [e.name for e in cluster.active_epps(pool_id)]
    out: dict[str, Any] = {"index_role": {}, "how": {}, "needs_a_look": [], "from": None,
                           "block": None, "epps": list(epps), "day": day,
                           "config_found": False}
    folder = snap / "cluster-config" / pool.namespace
    deps = {d.get("metadata", {}).get("name"): d for d in _items(folder / "deployments.json")}
    cms = {c.get("metadata", {}).get("name"): c for c in _items(folder / "configmaps.json")}
    if not deps or not cms:
        out["needs_a_look"].append(
            f"prefix producers: no recorded EPP config for {day} (cluster-config/"
            f"{pool.namespace}/ has no deployments or configmaps), so which pods each prefix "
            "producer indexes is not known; the rules that need it ask nothing")
        return out
    out["config_found"] = True
    if not epps:
        out["needs_a_look"].append(f"prefix producers: no EPP in use for pool {pool_id} on {day}")
        return out
    found: dict[str, dict[str, Any]] = {}
    sources = []
    for epp in sorted(epps):
        dep = deps.get(epp)
        if dep is None:
            out["needs_a_look"].append(f"prefix producers: EPP {epp} has no recorded Deployment")
            continue
        text, where = _config_of(dep, cms)
        if text is None:
            out["needs_a_look"].append(f"prefix producers: EPP {epp}: {where}")
            continue
        got = producers_in_config(text, pool.role_label)
        out["needs_a_look"] += [f"prefix producers: EPP {epp}: {x}" for x in got["look"]]
        found[epp] = got
        sources.append(f"EPP {epp} ({where})")
    maps = {json.dumps(g["index_role"], sort_keys=True) for g in found.values()}
    if len(maps) > 1:
        out["needs_a_look"].append(
            "prefix producers: the EPPs in use disagree on which pods each producer indexes ("
            + "; ".join(f"{e}: {g['index_role']}" for e, g in sorted(found.items()))
            + "); left out until it is clear")
        return out
    if not found:
        return out
    first = next(iter(found.values()))
    out["index_role"], out["how"] = dict(sorted(first["index_role"].items())), first["how"]
    seen = producers_in_data(snap, epps, pool.namespace)
    if seen is not None:
        extra = sorted(set(seen) - set(out["index_role"]))
        if extra:
            out["needs_a_look"].append(
                f"prefix producers: the {day} data has producer(s) {', '.join(extra)} that the "
                "config does not show; their series are not read")
    if not out["index_role"]:
        out["needs_a_look"].append("prefix producers: no producer's index role could be read")
        return out
    out["from"] = (f"onboarding, snapshot {day}: {'; '.join(sources)}, each prefix producer's "
                   "kvEventsConfig podLabelSelector")
    out["block"] = {"from": out["from"], "index_role": out["index_role"]}
    return out

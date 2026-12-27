"""Is the router's flow control on for a pool, and how does it hold tiers back?

Read offline, for one pool on one day, from the stored config of each EPP in
use (`cluster-config/<namespace>/{deployments,configmaps}.json`, read with
`ascender/rules/producers.py`). The tier check (`ascender/tiers.py`) and the
recorder's flow-control group (`ascender/recorder/summed.py`) use it.

Per EPP:

    on                   `flowControl` is in `featureGates` and a
                         `flowControl:` block is there
    bands                the configured `priorityBands` (priority,
                         maxRequests, fairness and ordering policies)
    default_band         a `defaultPriorityBand` is there: a request with a
                         priority not listed gets a band made for it then
    ttl_s                `defaultRequestTTL`: how long a request may wait in
                         the queue (the EPP's default when not set)
    saturation_detector  the detector the flow control gates on; for a
                         `max-saturation-detector`, its detectors and stages
    holdback             when `usageLimitPolicyPluginRef` names a
                         `priority-holdback-policy`: its shape, domain and
                         ceilings, and each tier's ceiling

Each tier's ceiling, as the EPP computes it (llm-d-router, pinned in
skills/investigation/references/upstreams/lock.json,
pkg/epp/framework/plugins/flowcontrol/usagelimits/priorityholdback/
priority_holdback.go). Above its ceiling a tier waits in the queue while
higher tiers go on:

    value   c = cMin + (p - pMin) / (pMax - pMin) * (cMax - cMin)
    rank    c_i = cMax - i * (cMax - cMin) / (N - 1), i = 0 for the highest

The priorities that go into pMin, pMax and N are every band the EPP holds at
that moment (`FlowRegistry.AllOrderedPriorityLevels`). The configured bands
are always held (they are never removed). A band made on the fly for an
unlisted priority is held while it has requests, and for a while after
(10 minutes by default). So:

    value   exact when every tier seen that day lies between the lowest and
            highest configured band; otherwise approximate (computed with
            the tiers seen that day added)
    rank    exact only when no band is made on the fly (no default band, or
            every tier seen is configured); otherwise approximate
    one band only: every tier gets cMax (the EPP turns the holdback off)

`tiers_seen` are the `priority` values with requests that day on the pool's
EPPs (`llm_d_epp_request_total`). When the EPPs in use disagree, each one's
result is given and `agree` is false: each EPP gates on its own saturation,
and on a split prefill/decode pool the holdback may sit on one EPP only.

Missing is never "off": no stored config is "not known", with why. Same
input, same output: sorted output, rounded figures, no clock time.
"""
from __future__ import annotations

import json
import math
import re
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from ascender import windows as wr

HOLDBACK = "priority-holdback-policy"
MAX_DETECTOR = "max-saturation-detector"
#: The EPP's default request TTL when `defaultRequestTTL` is not set
#: (registry/config.go at the pinned commit).
DEFAULT_TTL_S = 60.0
#: The EPP's defaults for the holdback (priorityholdback/config.go).
DEFAULT_DOMAIN = "rank"
DEFAULT_SHAPE = "linear"
DEFAULT_MAX_CEILING = 1.0
REQUESTS = ("llm_d_epp_request_total", "inference_objective_request_total")
TIER_LABEL = "priority"
EPP_LABEL = "app_kubernetes_io_name"
_ROUND = 6
_DURATION = re.compile(r"(\d+(?:\.\d*)?|\.\d+)(ns|us|µs|ms|s|m|h)")
_UNIT_S = {"ns": 1e-9, "us": 1e-6, "µs": 1e-6, "ms": 1e-3, "s": 1.0, "m": 60.0, "h": 3600.0}


def _r(x: Optional[float]) -> Optional[float]:
    return None if x is None else round(float(x), _ROUND)


def duration_s(text: Any) -> Optional[float]:
    """A Go duration ("900s", "1m30s", "500ms", ".5s", "0") in seconds, or None."""
    if isinstance(text, (int, float)) and not isinstance(text, bool):
        return float(text)
    s = str(text or "").strip()
    if s == "0":
        return 0.0                  # Go takes a bare 0 with no unit
    if not s:
        return None
    pos, total = 0, 0.0
    for m in _DURATION.finditer(s):
        if m.start() != pos:
            return None
        total += float(m.group(1)) * _UNIT_S[m.group(2)]
        pos = m.end()
    return total if pos == len(s) and pos > 0 else None


# --------------------------------------------------------------------------- #
# One EPP's config
# --------------------------------------------------------------------------- #


def _plugins(cfg: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """name -> plugin; a plugin with no name goes by its type, as in the EPP."""
    out = {}
    for p in cfg.get("plugins") or []:
        if isinstance(p, Mapping):
            out[str(p.get("name") or p.get("type"))] = dict(p)
    return out


def _band(b: Mapping[str, Any]) -> dict[str, Any]:
    return {"priority": b.get("priority"), "max_requests": b.get("maxRequests"),
            "fairness": b.get("fairnessPolicyRef"), "ordering": b.get("orderingPolicyRef")}


def from_config(text: str) -> dict[str, Any]:
    """What one EPP config text says about flow control."""
    try:
        cfg = yaml.safe_load(text) or {}
    except yaml.YAMLError as exc:
        return {"on": None, "why": f"the EPP config is not YAML: {exc}"}
    if not isinstance(cfg, Mapping):
        return {"on": None, "why": "the EPP config is not a mapping"}
    gates = [str(g) for g in cfg.get("featureGates") or []]
    fc = cfg.get("flowControl")
    if "flowControl" not in gates or not isinstance(fc, Mapping):
        why = ("featureGates has no flowControl" if "flowControl" not in gates
               else "featureGates names flowControl, but there is no flowControl: block")
        return {"on": False, "why": why}
    plugins = _plugins(cfg)
    bands = sorted((_band(b) for b in fc.get("priorityBands") or [] if isinstance(b, Mapping)),
                   key=lambda b: -(b["priority"] if isinstance(b["priority"], int) else 0))
    ttl_text = fc.get("defaultRequestTTL")
    ttl = duration_s(ttl_text) if ttl_text is not None else DEFAULT_TTL_S
    out: dict[str, Any] = {
        "on": True,
        "bands": bands,
        "default_band": isinstance(fc.get("defaultPriorityBand"), Mapping),
        "default_negative_band": isinstance(fc.get("defaultNegativePriorityBand"), Mapping),
        "ttl_s": _r(ttl),
        "ttl_from": "defaultRequestTTL" if ttl_text is not None else "the EPP's default",
        "saturation_detector": _detector(fc, plugins),
        "usage_limit": None,
        "holdback": None,
    }
    ref = fc.get("usageLimitPolicyPluginRef")
    if ref:
        p = plugins.get(str(ref))
        out["usage_limit"] = {"plugin": str(ref), "type": p.get("type") if p else None}
        if p is None:
            out["usage_limit"]["why"] = f"no plugin named {ref} in the config"
        elif p.get("type") == HOLDBACK:
            out["holdback"] = _holdback(str(ref), p.get("parameters") or {})
    else:
        out["usage_limit"] = {"plugin": None, "type": "static",
                              "why": "no usageLimitPolicyPluginRef: every tier is gated at the "
                                     "same level"}
    return out


def _detector(fc: Mapping[str, Any], plugins: Mapping[str, Mapping[str, Any]]
              ) -> Optional[dict[str, Any]]:
    sd = fc.get("saturationDetector")
    ref = sd.get("pluginRef") if isinstance(sd, Mapping) else None
    if not ref:
        return {"plugin": None, "why": "no saturationDetector.pluginRef: the EPP's default"}
    p = plugins.get(str(ref))
    if p is None:
        return {"plugin": str(ref), "type": None, "why": f"no plugin named {ref} in the config"}
    out: dict[str, Any] = {"plugin": str(ref), "type": p.get("type")}
    if p.get("type") == MAX_DETECTOR:
        params = p.get("parameters") or {}
        dets = [str(d) for d in params.get("detectors") or []]
        out["detectors"] = [{"plugin": d, "type": (plugins.get(d) or {}).get("type")}
                            for d in dets]
        out["stages"] = {str(k): sorted(str(s) for s in v or [])
                         for k, v in sorted((params.get("stages") or {}).items())}
    return out


def _holdback(name: str, params: Mapping[str, Any]) -> dict[str, Any]:
    out = {"plugin": name, "shape": params.get("shape", DEFAULT_SHAPE),
           "domain": params.get("domain", DEFAULT_DOMAIN),
           "min_ceiling": params.get("minCeiling"),
           "max_ceiling": params.get("maxCeiling", DEFAULT_MAX_CEILING)}
    problems = []
    if out["shape"] != "linear":
        problems.append(f"shape {out['shape']!r}: only linear is known")
    if out["domain"] not in ("rank", "value"):
        problems.append(f"domain {out['domain']!r}: only rank and value are known")
    lo, hi = out["min_ceiling"], out["max_ceiling"]
    if not isinstance(lo, (int, float)) or not isinstance(hi, (int, float)) or not lo < hi:
        problems.append(f"minCeiling {lo!r} and maxCeiling {hi!r} must be numbers, min below max")
    if problems:
        out["why"] = "; ".join(problems)
    return out


def ceilings(holdback: Mapping[str, Any], configured: Sequence[int], tiers_seen: Sequence[int],
             *, default_band: bool, default_negative_band: bool = False) -> dict[str, Any]:
    """{"by_tier": {tier: ceiling}, "approximate": bool, "why": ..., "priorities": [...]}
    for the tiers seen (and the configured bands), as the EPP computes them."""
    if holdback.get("why"):
        return {"by_tier": {}, "approximate": None, "why": holdback["why"], "priorities": []}
    conf = sorted({int(p) for p in configured})
    seen = sorted({int(t) for t in tiers_seen})
    # a tier with no configured band gets one made for it from the default
    # band (the negative default for a negative priority)
    unlisted = [t for t in seen if t not in conf]
    made = [t for t in unlisted if (default_band if t >= 0 else default_negative_band)]
    if len(made) < len(unlisted):
        lost = sorted(set(unlisted) - set(made))
        return {"by_tier": {}, "approximate": None, "priorities": [],
                "why": f"tier(s) {', '.join(map(str, lost))} have requests but no configured "
                       "band and no default band for them, so how the EPP placed them is not "
                       "known"}
    held = sorted(set(conf) | set(made), reverse=True)
    lo, hi = float(holdback["min_ceiling"]), float(holdback["max_ceiling"])
    if not held:
        return {"by_tier": {}, "approximate": None, "why": "no band configured and no tier seen",
                "priorities": []}
    if holdback["domain"] == "value":
        inside = bool(conf) and all(min(conf) <= t <= max(conf) for t in made)
        approximate = not inside
        why = ("every tier seen lies between the lowest and highest configured band, which "
               "the EPP always holds, so the range is fixed" if inside else
               "a tier seen lies outside the configured bands (or none is configured), so the "
               "range moves with the bands that hold requests; computed with the tiers seen "
               "that day")
    else:
        approximate = bool(made)
        why = ("only the configured bands are held, so the ranks are fixed" if not made else
               "bands are made on the fly for tiers not configured, so the ranks move with the "
               "bands that hold requests; computed with the tiers seen that day")
    vals = _compute(lo, hi, held, holdback["domain"])
    if len(held) == 1:
        why = "one band only: the EPP gives it maxCeiling (no holdback)"
    return {"by_tier": {str(p): _r(c) for p, c in sorted(vals.items())},
            "approximate": approximate, "why": why, "priorities": held}


def _compute(lo: float, hi: float, held: Sequence[int], domain: str) -> dict[int, float]:
    """The EPP's ComputeLimit: `held` from highest to lowest."""
    if len(held) == 1:
        return {held[0]: hi}
    if domain == "rank":
        n = len(held) - 1
        return {p: hi - i * (hi - lo) / n for i, p in enumerate(held)}
    p_max, p_min = held[0], held[-1]
    if p_max == p_min:
        return {p: hi for p in held}
    return {p: lo + (p - p_min) / (p_max - p_min) * (hi - lo) for p in held}


# --------------------------------------------------------------------------- #
# One pool on one day
# --------------------------------------------------------------------------- #


def _json(p: Path) -> Any:
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def epps_of(workspace: Path, cluster: Any, pool_id: str, day: str) -> dict[str, Any]:
    """The pool's EPPs that day: {"in_use", "twins", "label", "why"}. In use:
    the day's verdict, else the snapshot record. Twins: the user-side EPPs the
    goal check swaps in (ascender/epp_twins.py); they carry the same requests."""
    snap = Path(workspace) / "snapshots" / day
    summary = (_json(snap / "verdict" / "summary.json") or {}).get("pools", {}).get(pool_id) or {}
    in_use = list(summary.get("epps_in_use") or [])
    match = summary.get("epp_match") or None
    why = None
    if not in_use:
        from ascender.rules import discover
        in_use = list(discover.epps_in_use(snap, pool_id) or [])
        match = match or discover.epp_match_of(snap, pool_id)
        if not in_use:
            why = "neither the day's verdict nor its snapshot names an EPP in use for this pool"
    label = str(match["label"]) if match else EPP_LABEL
    names = list(match.get("values") or in_use) if match else in_use
    twins: list[str] = []
    if names:
        from ascender import epp_twins
        pool = cluster.pool(pool_id)
        used, _notes = epp_twins.user_side(wr.Series(snap).scoped(pool.namespace), day,
                                           pool.namespace, label, names)
        twins = sorted(set(used) - set(names))
    return {"in_use": sorted(in_use), "label": label, "values": sorted(names),
            "twins": twins, "why": why}


def tiers_seen(series: wr.Series, day: str, namespace: str, label: str,
               epps: Sequence[str]) -> Optional[list[str]]:
    """The priority values with requests that day on these EPPs, or None
    when no request counter is stored."""
    name = next((n for n in REQUESTS if series.files(n)), None)
    if name is None:
        return None
    want = set(epps)

    def keep(lab: Mapping[str, str]) -> bool:
        return lab.get("namespace") in (None, namespace) and lab.get(label) in want

    t = wr.counter_table(series, name, day, "1d", by=(TIER_LABEL,), keep=keep,
                         max_step_s=math.inf)
    if not t.known:
        return []
    return sorted((g[0] for g, row in t.groups.items()
                   if row[0].known and (row[0].value or 0) > 0 and g[0] != ""), key=_tier_key)


def _tier_key(t: str) -> tuple:
    try:
        return (0, -int(t))
    except ValueError:
        return (1, t)


def config_days(workspace: Path, namespace: str, day: str) -> list[str]:
    """The stored days whose EPP config may stand for `day`, best first: the
    day itself, then earlier days newest first, then later days oldest first
    (the config is read only on some days)."""
    root = Path(workspace) / "snapshots"

    def has(d: str) -> bool:
        f = root / d / "cluster-config" / namespace
        return (f / "deployments.json").is_file() and (f / "configmaps.json").is_file()
    days = sorted(p.name for p in root.glob("20[0-9][0-9]-[0-9][0-9]-[0-9][0-9]")
                  if p.is_dir() and has(p.name))
    return ([d for d in days if d == day] + [d for d in reversed(days) if d < day]
            + [d for d in days if d > day])


def _deployment_of_pod(pod: str) -> Optional[str]:
    """A Deployment's pod is named <deployment>-<replica set hash>-<id>."""
    parts = pod.rsplit("-", 2)
    return parts[0] if len(parts) == 3 else None


def deployments_by_pods(series: wr.Series, day: str, namespace: str, label: str,
                        values: Sequence[str]) -> dict[str, list[str]]:
    """{label value: the Deployments its pods belong to}, from the pod label
    on the day's EPP request counter."""
    name = next((n for n in REQUESTS if series.files(n)), None)
    out: dict[str, set[str]] = {}
    if name is None:
        return {}
    want = set(values)
    for chunk in series.chunks(name):
        for lab, _pts in chunk:
            v = lab.get(label)
            if v in want and lab.get("namespace") in (None, namespace) and lab.get("pod"):
                d = _deployment_of_pod(lab["pod"])
                if d:
                    out.setdefault(v, set()).add(d)
    return {v: sorted(ds) for v, ds in sorted(out.items())}


def pool_day(workspace: Path, cluster: Any, pool_id: str, day: str, *,
             series: Optional[wr.Series] = None) -> dict[str, Any]:
    """Flow control for one pool on one day (see the module doc)."""
    from ascender.rules import producers
    ws = Path(workspace)
    pool = cluster.pool(pool_id)
    snap = ws / "snapshots" / day
    series = series or wr.Series(snap)
    who = epps_of(ws, cluster, pool_id, day)
    out: dict[str, Any] = {"pool": pool_id, "day": day, "namespace": pool.namespace,
                           "epps_in_use": who["in_use"], "twins": who["twins"], "epps": {},
                           "notes": []}
    seen = tiers_seen(series, day, pool.namespace, who["label"], who["values"] + who["twins"])
    out["tiers_seen"] = seen if seen is not None else {"not known": "no EPP request counter stored"}
    if who["why"]:
        return dict(out, on="not known", why=who["why"])
    cdays = config_days(ws, pool.namespace, day)
    if not cdays:
        return dict(out, on="not known",
                    why=f"no stored day has the EPP config for {pool.namespace} "
                        f"(cluster-config/{pool.namespace}/ deployments and configmaps)")
    by_pods = None
    out["config_days"] = {}
    # the EPPs that carried the pool's requests: in use, and their user-side twins
    for epp in sorted(set(who["in_use"]) | set(who["twins"])):
        if by_pods is None:
            by_pods = deployments_by_pods(series, day, pool.namespace, who["label"],
                                          who["values"] + who["twins"])
        # an EPP named by a label value (a twin, or an in-use value) goes by
        # its own pods, never by another EPP's
        own = who["label"] == EPP_LABEL or epp in who["twins"] or epp in who["values"]
        vals = [epp] if own else who["values"]
        found = None
        for cday in cdays:
            got = _epp_config(ws / "snapshots" / cday / "cluster-config" / pool.namespace,
                              epp, sorted({d for v in vals for d in by_pods.get(v, [])}))
            if got.get("text") is not None:
                found = (cday, got)
                break
        if found is None:
            out["epps"][epp] = {"on": None, "why": got.get("why") + (
                f" (on any of the {len(cdays)} stored days with a config)" if len(cdays) > 1 else "")}
            continue
        cday, got = found
        out["config_days"][epp] = cday
        if cday != day:
            out["notes"].append(f"{epp}: no EPP config was stored for {day}; the one stored on "
                                f"{cday} is used")
        res = from_config(got["text"])
        res["config"] = got["where"]
        if res.get("holdback") and isinstance(seen, list):
            conf = [b["priority"] for b in res["bands"] if isinstance(b["priority"], int)]
            res["holdback"]["ceilings"] = ceilings(
                res["holdback"], conf, [int(t) for t in seen if _is_int(t)],
                default_band=res["default_band"],
                default_negative_band=res["default_negative_band"])
        elif res.get("holdback"):
            res["holdback"]["ceilings"] = {"by_tier": {}, "approximate": None,
                                           "why": "the tiers seen are not known", "priorities": []}
        out["epps"][epp] = res
    return _sum_up(out)


def _epp_config(folder: Path, epp: str, pod_deployments: Sequence[str]) -> dict[str, Any]:
    """{"text", "where"} for one EPP from one day's stored config, or {"why"}.
    The Deployment named as the EPP, else the one Deployment its pods belong to."""
    from ascender.rules import producers
    deps = {d.get("metadata", {}).get("name"): d
            for d in producers._items(folder / "deployments.json")}
    cms = {c.get("metadata", {}).get("name"): c
           for c in producers._items(folder / "configmaps.json")}
    dep, how = deps.get(epp), None
    if dep is None:
        cands = [d for d in pod_deployments if d in deps]
        if len(cands) != 1:
            return {"why": f"no recorded Deployment named {epp}" + (
                f", and its pods match {len(cands)} Deployments ({', '.join(cands)})" if cands
                else ", and no recorded Deployment owns its pods")}
        dep = deps[cands[0]]
        how = f"no Deployment is named {epp}; its pods belong to Deployment {cands[0]}"
    text, where = producers._config_of(dep, cms)
    if text is None:
        return {"why": where}
    return {"text": text, "where": where if how is None else f"{where} ({how})"}


def namespace_state(workspace: Path, namespace: str, day: str) -> dict[str, Any]:
    """For the recorder: is flow control on in any EPP config of the
    namespace? Read from the best stored day with a config (`config_days`):
    {"on": True, False or None (not known), "config_day", "epps_on", "why"}.
    Every EPP with a config counts, spare ones too: their metrics cost little
    and a spare may take traffic tomorrow."""
    from ascender.rules import producers
    days = config_days(workspace, namespace, day)
    if not days:
        return {"on": None, "config_day": None, "epps_on": [],
                "why": f"no stored day has the EPP config for {namespace}"}
    cday = days[0]
    folder = Path(workspace) / "snapshots" / cday / "cluster-config" / namespace
    deps = {d.get("metadata", {}).get("name"): d
            for d in producers._items(folder / "deployments.json")}
    cms = {c.get("metadata", {}).get("name"): c
           for c in producers._items(folder / "configmaps.json")}
    states = {}
    for name, dep in sorted(deps.items()):
        text, _where = producers._config_of(dep, cms)
        if text is None:
            continue
        r = from_config(text)
        if r.get("on") is not None:
            states[str(name)] = bool(r["on"])
    if not states:
        return {"on": None, "config_day": cday, "epps_on": [],
                "why": f"no EPP config could be read in {namespace} ({cday})"}
    on = sorted(n for n, v in states.items() if v)
    return {"on": bool(on), "config_day": cday, "epps_on": on,
            "why": (f"flow control on in {', '.join(on)}" if on else
                    f"flow control off in every EPP config ({', '.join(sorted(states))})")}


def _is_int(t: Any) -> bool:
    try:
        int(t)
        return True
    except (TypeError, ValueError):
        return False


def _sum_up(out: dict[str, Any]) -> dict[str, Any]:
    states = {e: r.get("on") for e, r in out["epps"].items()}
    known = {e: s for e, s in states.items() if s is not None}
    if not known:
        whys = "; ".join(f"{e}: {r.get('why')}" for e, r in sorted(out["epps"].items()))
        return dict(out, on="not known", why=whys or "no EPP config could be read")
    vals = set(known.values())
    out["on"] = "on" if vals == {True} else "off" if vals == {False} else "mixed"
    if len(known) < len(states):
        out["notes"].append("the config of " + ", ".join(sorted(set(states) - set(known)))
                            + " could not be read: " + "; ".join(
                                str(out["epps"][e].get("why")) for e in sorted(set(states) - set(known))))
    holders = sorted(e for e, r in out["epps"].items() if r.get("holdback"))
    out["holdback_epps"] = holders
    # what the EPPs say, with the config path left out, for the agreement check
    shapes = {json.dumps({k: v for k, v in r.items() if k != "config"}, sort_keys=True)
              for r in out["epps"].values() if r.get("on") is not None}
    out["agree"] = len(shapes) <= 1
    if not out["agree"]:
        out["notes"].append(
            "the EPPs in use differ in their flow-control set-up; each gates on its own "
            "saturation" + (f", and only {', '.join(holders)} "
                            + ("holds" if len(holders) == 1 else "hold") + " tiers back"
                            if holders else ""))
    if holders:
        first = out["epps"][holders[0]]["holdback"]["ceilings"]
        if len(holders) > 1 and any(out["epps"][e]["holdback"]["ceilings"]["by_tier"]
                                    != first["by_tier"] for e in holders[1:]):
            out["notes"].append("the EPPs that hold tiers back give different ceilings; the "
                                "tier check uses the lowest per tier")
        by_tier: dict[str, float] = {}
        for e in holders:
            for t, c in out["epps"][e]["holdback"]["ceilings"]["by_tier"].items():
                by_tier[t] = min(c, by_tier.get(t, math.inf))
        out["ceilings"] = {"by_tier": dict(sorted(by_tier.items(), key=lambda kv: _tier_key(kv[0]))),
                           "approximate": any(out["epps"][e]["holdback"]["ceilings"]["approximate"]
                                              for e in holders),
                           "from": holders}
    else:
        out["ceilings"] = None
    return out


def summary_line(doc: Mapping[str, Any]) -> str:
    """One short line for a pool's flow control."""
    if doc.get("on") == "not known":
        return f"flow control: not known ({doc.get('why')})"
    if doc.get("on") == "off":
        return "flow control: off (the router does not enforce priority)"
    part = f"flow control: {doc['on']}"
    c = doc.get("ceilings")
    if c and c.get("by_tier"):
        part += ("; holdback ceilings " + ", ".join(f"tier {t} {v:g}"
                                                    for t, v in c["by_tier"].items())
                 + (" (approximate)" if c.get("approximate") else "")
                 + f" from {', '.join(c['from'])}")
    else:
        part += "; no priority holdback"
    return part

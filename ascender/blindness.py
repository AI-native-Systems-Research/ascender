"""The daily blindness number (issue 177 step 1, watch only).

"% of the cluster's requests whose pool was not fully judged." A request
counts as judged only when its pool's checks ran with every selector they
need ($VLLM_SELECTOR, $DCGM_SELECTOR and $EPP_SELECTOR,
detectors.core.scope.pool_scope) available. Not judged:

- requests to an InferencePool in no pool;
- requests to a pool whose vLLM, GPU or router (EPP) selector was
  unavailable (the rule pack stops every rule that asks an EPP question);
- requests to a pool whose checks did not run that day (still onboarding,
  left out of the day's list, or a detector gave no output).

The unit is the requests the EPPs counted, summed per router (the traffic
check's `cluster.epps` rows). A request two routers both count (prefill
and decode) is counted twice. The selectors are worked out as the recorder
scopes a pool: `pool_scope` from cluster.yaml and the day's traffic check,
with no server names, so a pool in a namespace with several pools has no
GPU selector.

Missing data is never zero: when the number cannot be worked out (a
traffic input not read, a router with no request count, a run of only some
pools or detectors), the summary says so and gives no number.

Pure: no files, no network. It changes no pool, check, case or exit code.
"""
from __future__ import annotations

from typing import Any, Mapping, Optional, Union

from detectors.core import scope

SCHEMA = "blindness/1"
UNIT = "requests the EPPs counted"
SELECTORS_FROM = ("pool_scope from cluster.yaml and the day's traffic check, as the recorder "
                  "scopes a pool (no server names)")
KINDS = ("in_no_pool", "checks_did_not_run", "scope_error", "vllm_selector", "gpu_selector",
         "epp_selector")


def _num(x: float) -> str:
    return f"{x:.0f}"


def _pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def _router(row: Mapping[str, Any]) -> str:
    name = row.get("display") or row.get("name")
    return f"router {name}" if name else "a router with no name"


def _pool_verdict(cluster: scope.Cluster, pid: str, checks: Mapping[str, Any],
                  entry: Optional[Mapping[str, Any]], left_out: Mapping[str, str]
                  ) -> Optional[tuple[str, str]]:
    """None when the pool was fully judged, else (kind, words)."""
    from ascender.detect import GOOD_OUTCOMES
    if entry is None:
        return "checks_did_not_run", f"pool {pid}: its checks did not run"
    if "onboarding" in entry:
        return "checks_did_not_run", f"pool {pid}: checks did not run (still onboarding)"
    if pid in left_out:
        return "checks_did_not_run", (f"pool {pid}: checks did not run (its questions were left "
                                      f"out of the day's list: {left_out[pid]})")
    for tool, rec in (entry.get("detectors") or {}).items():
        outcome = (rec or {}).get("outcome")
        if outcome not in GOOD_OUTCOMES:
            return "checks_did_not_run", f"pool {pid}: {tool} gave no output ({outcome})"
    block = ((checks.get("traffic") or {}).get("pools") or {}).get(pid)
    try:
        ps = scope.pool_scope(cluster, pid, traffic=block)
    except scope.ScopeError as exc:
        return "scope_error", f"pool {pid}: its scope could not be worked out ({exc})"
    if "VLLM_SELECTOR" in ps.unavailable:
        return "vllm_selector", (f"pool {pid}: vLLM selector unavailable "
                                 f"({ps.unavailable['VLLM_SELECTOR']})")
    if "DCGM_SELECTOR" in ps.unavailable:
        return "gpu_selector", (f"pool {pid}: GPU selector unavailable "
                                f"({ps.unavailable['DCGM_SELECTOR']})")
    if "EPP_SELECTOR" in ps.unavailable:
        return "epp_selector", (f"pool {pid}: router (EPP) selector unavailable "
                                f"({ps.unavailable['EPP_SELECTOR']})")
    return None


def compute(cluster: scope.Cluster, checks: Mapping[str, Any], pools_out: Mapping[str, Any], *,
            full_run: bool, left_out: Union[Mapping[str, str], str]) -> dict[str, Any]:
    """The day's blindness summary.

    checks     ascender.detect.cluster_checks' result
    pools_out  the run summary's "pools" (each pool's detectors, or
               "onboarding")
    full_run   every declared pool and every detector ran
    left_out   {pool: why} the day's list left out (recorder.lists
               .pools_left_out), or the reason it could not be read

    Status "ok" (with the numbers), "no_requests", "not_worked_out" (only
    some pools or detectors ran) or "cannot_tell" (data missing)."""
    base: dict[str, Any] = {"schema": SCHEMA, "unit": UNIT}
    if not full_run:
        return {**base, "status": "not_worked_out", "why": "only some pools or detectors ran"}
    if isinstance(left_out, str):
        return {**base, "status": "cannot_tell", "why": left_out}
    cl = (checks.get("traffic") or {}).get("cluster") or {}
    inputs = cl.get("inputs") or {}
    if inputs.get("traffic") != "ok":
        return {**base, "status": "cannot_tell",
                "why": f"request counts not read: {inputs.get('traffic') or 'not asked'}"}
    if inputs.get("epp_pools") != "ok":
        return {**base, "status": "cannot_tell",
                "why": ("which InferencePool each EPP reports was not read: "
                        f"{inputs.get('epp_pools') or 'not asked'}")}
    rows = [r for r in cl.get("epps") or [] if r.get("traffic") != 0]
    for r in rows:
        if not isinstance(r.get("traffic"), (int, float)):
            return {**base, "status": "cannot_tell",
                    "why": (f"{_router(r)} in namespace {r.get('namespace')} has no request "
                            "count that day")}
    if not rows:
        return {**base, "status": "no_requests", "why": "no requests that day"}

    verdicts: dict[str, Optional[tuple[str, str]]] = {}

    def verdict(pid: str) -> Optional[tuple[str, str]]:
        if pid not in verdicts:
            verdicts[pid] = _pool_verdict(cluster, pid, checks, pools_out.get(pid), left_out)
        return verdicts[pid]

    pods_form = cl.get("form") == "pods"
    ips = {(i.get("namespace"), i.get("name")): i for i in cl.get("inference_pools") or []}
    total = 0.0
    blind = 0.0
    groups: dict[tuple[str, ...], dict[str, Any]] = {}
    provisional: dict[tuple[str, ...], float] = {}
    for r in rows:
        t = float(r["traffic"])
        total += t
        pools = list(r["pools"]) if "pools" in r else ([r["pool"]] if r.get("pool") else [])
        names = list(r.get("inference_pools") or [])
        # On a pods-form day a router's `pools` lists only its placed pools.
        # A router that also reports an InferencePool in no pool is not
        # judged: its requests cannot be split by InferencePool (the legacy
        # form's "ambiguous" EPP).
        unplaced = names if not pools else (
            [n for n in names if (r.get("namespace"), n) in ips
             and not ips[(r.get("namespace"), n)].get("pool")] if pods_form else [])
        if not pools or unplaced:
            if unplaced:
                what = (f"InferencePool{'s' if len(unplaced) > 1 else ''} {', '.join(unplaced)} "
                        f"{'are' if len(unplaced) > 1 else 'is'} in no pool")
                if pools:
                    what += (f" (it also routes for pool {', '.join(pools)}; its requests "
                             "cannot be split by InferencePool)")
            else:
                what = "it reports no InferencePool, so it is in no pool"
            found: Optional[tuple[str, Optional[str], str]] = (
                "in_no_pool", None, f"{_router(r)} in namespace {r.get('namespace')}: {what}")
            if pods_form:
                # Rule d: a pool runs on this InferencePool provisionally.
                # Said only when every such pool's checks ran that day.
                cands: set[str] = set()
                for n in unplaced:
                    ip = ips.get((r.get("namespace"), n)) or {}
                    if ip.get("rule") == "d":
                        cands |= set(ip.get("candidates") or [])
                if cands and all(verdict(pid) is None for pid in cands):
                    key = tuple(sorted(cands))
                    provisional[key] = provisional.get(key, 0.0) + t
        else:
            found = None
            for pid in pools:
                v = verdict(pid)
                if v is not None:
                    found = (v[0], pid, v[1])
                    break
        if found is None:
            continue
        blind += t
        kind, pid, words = found
        key = (kind, pid) if pid else (kind, words)
        g = groups.setdefault(key, {"kind": kind, "pool": pid, "why": words, "epps": [],
                                    "requests": 0.0})
        g["requests"] += t
        g["epps"].append(str(r.get("display") or r.get("name") or ""))
    by_reason = sorted(groups.values(), key=lambda g: (-g["requests"], g["kind"], g["why"]))
    for g in by_reason:
        g["share"] = g["requests"] / total
    prov = [{"pools": list(k), "requests": v, "share": v / total}
            for k, v in sorted(provisional.items(), key=lambda kv: (-kv[1], kv[0]))]
    return {**base, "status": "ok", "requests": total, "not_judged": blind,
            "share": blind / total, "by_reason": by_reason, "provisional": prov,
            "selectors_from": SELECTORS_FROM}


# --------------------------------------------------------------------------- #
# Words, for the daily view and the CLI
# --------------------------------------------------------------------------- #


def blindness_lines(b: Mapping[str, Any]) -> list[str]:
    head = "- Requests not fully judged: "
    status = b.get("status")
    if status == "ok":
        out = [f"{head}{_pct(b['share'])} of {_num(b['requests'])} {b.get('unit') or UNIT}."]
        out += [f"  - {_num(g['requests'])} ({_pct(g['share'])}): {g['why']}."
                for g in b.get("by_reason") or []]
        out += [f"  - Of these, {_num(p['requests'])} ({_pct(p['share'])}) ran provisionally on "
                f"pool {', '.join(p['pools'])} (watch only)." for p in b.get("provisional") or []]
        return out
    if status == "no_requests":
        return [f"{head}no requests that day."]
    if status == "not_worked_out":
        return [f"{head}not worked out: {b.get('why')}."]
    return [f"{head}cannot be worked out: {b.get('why')}."]


def endpoint_lines(ep: Mapping[str, Any]) -> list[str]:
    if ep.get("status") != "ok":
        return [f"- Endpoint lists: {ep.get('why') or ep.get('status')}."]
    items = [e["words"] for e in ep.get("epps") or []] + \
        [u["words"] for u in ep.get("unmatched") or []]
    if not items:
        return ["- Endpoint lists: the reply holds none, and the traffic check saw no EPP."]
    return ["- Endpoint lists (do the names map to pods?):"] + [f"  - {w}" for w in items]


def lines(summary: Mapping[str, Any]) -> list[str]:
    """The watch-only lines of a run summary, as markdown list items: the
    blindness number, then each EPP's endpoint list. Nothing for a summary
    that has neither (an older day)."""
    out: list[str] = []
    b = summary.get("blindness")
    if isinstance(b, Mapping):
        out += blindness_lines(b)
    ep = (summary.get("cluster_checks") or {}).get("endpoints")
    if isinstance(ep, Mapping):
        out += endpoint_lines(ep)
    return out

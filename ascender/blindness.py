"""The daily blindness number (issue 177, watch only).

"% of the cluster's requests whose pool was not fully judged." A request
counts as judged only when its pool's checks ran with every selector they
need ($VLLM_SELECTOR, $DCGM_SELECTOR and $EPP_SELECTOR,
detectors.core.scope.pool_scope) available. Not judged:

- requests to an InferencePool in no pool;
- requests to a pool whose vLLM, GPU or router (EPP) selector was
  unavailable (the rule pack stops every rule that asks an EPP question);
- requests to a pool whose checks did not run that day (still onboarding,
  left out of the day's list, or a detector gave no output).

A provisional pool (issue 177 step 2: an InferencePool with traffic that no
pool holds, watched from its first day with generic rules and early
baselines) is a pool: its requests are judged when its checks ran with every
selector, and its share is shown on its own line, so the owner sees how
much traffic is watched but not set up yet.

The unit is the requests the EPPs counted, summed per router (the traffic
check's `cluster.epps` rows). A request two routers both count (prefill
and decode) is counted twice. The selectors are worked out as the recorder
scopes a pool: `pool_scope` from cluster.yaml and the day's traffic check.
On a day scoped by the endpoint lists (issue 177 step 2) the traffic block
carries each pool's servers, so the vLLM and GPU selectors are there in
every namespace. On any other day there are no server names, so a pool in
a namespace with several pools has no GPU selector.

Missing data is never zero: when the number cannot be worked out (a
traffic input not read, a router with no request count, a run of only some
pools or detectors), the summary says so and gives no number.

Pure: no files, no network. It changes no pool, check, case or exit code.
"""
from __future__ import annotations

from typing import Any, Mapping, Optional, Union

from ascender import provisional as prov_mod
from detectors.core import scope

SCHEMA = "blindness/1"
UNIT = "requests the EPPs counted"
SELECTORS_FROM = ("pool_scope from cluster.yaml and the day's traffic check, as the recorder "
                  "scopes a pool (no server names)")
SELECTORS_FROM_LISTS = ("pool_scope from cluster.yaml and the day's traffic check, as the "
                        "recorder scopes a pool, and the day's endpoint lists")
KINDS = ("in_no_pool", "checks_did_not_run", "scope_error",
         "vllm_selector", "gpu_selector", "epp_selector")


def _num(x: float) -> str:
    return f"{x:.0f}"


def _pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def _router(row: Mapping[str, Any]) -> str:
    name = row.get("display") or row.get("name")
    return f"router {name}" if name else "a router with no name"


def _pool_verdict(cluster: scope.Cluster, pid: str, checks: Mapping[str, Any],
                  entry: Optional[Mapping[str, Any]], left_out: Mapping[str, str],
                  block: Optional[Mapping[str, Any]] = None) -> Optional[tuple[str, str]]:
    """None when the pool was fully judged, else (kind, words). `block`:
    the pool's traffic block, when it is not under the check's `pools` (a
    provisional pool's)."""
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
    if block is None:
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
            full_run: bool, left_out: Union[Mapping[str, str], str],
            provisional_out: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """The day's blindness summary.

    checks     ascender.detect.cluster_checks' result
    pools_out  the run summary's "pools" (each pool's detectors, or
               "onboarding")
    full_run   every declared pool and every detector ran
    left_out   {pool: why} the day's list left out (recorder.lists
               .pools_left_out), or the reason it could not be read
    provisional_out  the run summary's "provisional_pools" (each
               provisional pool's detectors)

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
    prov_blocks = (checks.get("traffic") or {}).get("provisional_pools") or {}
    with_prov = prov_mod.with_provisional(cluster, checks.get("traffic"))

    def prov_verdict(pid: str) -> Optional[tuple[str, str]]:
        key = "provisional:" + pid
        if key not in verdicts:
            # The day's list may leave a provisional pool out too (its dry
            # run failed): then its checks did not run, as for a pool.
            v = _pool_verdict(with_prov, pid, checks, (provisional_out or {}).get(pid),
                              left_out, block=prov_blocks.get(pid) or {})
            verdicts[key] = (v[0], "provisional " + v[1]) if v else None
        return verdicts[key]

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
    prov_pools: dict[tuple[str, ...], float] = {}
    found: Optional[tuple[str, Optional[str], str]]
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
        prov_of = {n: ips[(r.get("namespace"), n)]["provisional_pool"] for n in unplaced
                   if (ips.get((r.get("namespace"), n)) or {}).get("provisional_pool")}
        if not pools and unplaced and len(prov_of) == len(unplaced):
            # Watched as provisional pools: judged like a pool, and shown on
            # their own line (not set up yet).
            pids = sorted(set(prov_of.values()))
            key = tuple(pids)
            prov_pools[key] = prov_pools.get(key, 0.0) + t
            found = None
            for pid in pids:
                v = prov_verdict(pid)
                if v is not None:
                    found = (v[0], pid, v[1])
                    break
        elif not pools or unplaced:
            if unplaced:
                what = (f"InferencePool{'s' if len(unplaced) > 1 else ''} {', '.join(unplaced)} "
                        f"{'are' if len(unplaced) > 1 else 'is'} in no pool")
                if pools:
                    what += (f" (it also routes for pool {', '.join(pools)}; its requests "
                             "cannot be split by InferencePool)")
            else:
                what = "it reports no InferencePool, so it is in no pool"
            unwatched = sorted({str(ips[(r.get("namespace"), n)]["unwatched_why"])
                                for n in unplaced
                                if (ips.get((r.get("namespace"), n)) or {}).get("unwatched_why")})
            if unwatched:
                what += f"; not watched: {'; '.join(unwatched)}"
            found = (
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
    out = {**base, "status": "ok", "requests": total, "not_judged": blind,
           "share": blind / total, "by_reason": by_reason, "provisional": prov,
           "selectors_from": SELECTORS_FROM_LISTS if "endpoint_lists" in cl else SELECTORS_FROM}
    if prov_pools:
        out["provisional_pools"] = [
            {"pools": list(k), "requests": v, "share": v / total}
            for k, v in sorted(prov_pools.items(), key=lambda kv: (-kv[1], kv[0]))]
    return out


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
        prov = b.get("provisional_pools") or []
        if prov:
            out.append("- Watched as provisional pools, not set up yet: " + "; ".join(
                f"{_num(p['requests'])} ({_pct(p['share'])}): {', '.join(p['pools'])}"
                for p in prov) + ".")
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


def member_lines(checks: Mapping[str, Any], summary: Mapping[str, Any]) -> list[str]:
    """Where each pool's servers came from that day (issue 177 step 2), the
    provisional pools, and the InferencePools carrying traffic that are not
    watched. For a summary with endpoint lists only."""
    result = checks.get("traffic") or {}
    cl = result.get("cluster") or {}
    if not cl:
        return []
    if cl.get("form") != "pods":
        return ["- Pool members: by label for every pool (legacy traffic form)."]
    lists = cl.get("endpoint_lists")
    if not isinstance(lists, Mapping):
        return ["- Pool members: by label for every pool (endpoint lists not used this day)."]
    if lists.get("status") != "ok":
        return [f"- Pool members: by label for every pool (endpoint lists not read: "
                f"{lists.get('status')})."]
    servers = (checks.get("servers") or {}).get("pools") or {}
    out = ["- Pool members:"]
    for pid, b in sorted((result.get("pools") or {}).items()):
        ns = b.get("namespace")
        if b.get("servers_from") == "endpoint_lists":
            n = len(b.get("endpoint_servers") or [])
            out.append(f"  - {pid} ({ns}): from endpoint lists, {n} server{'s' if n != 1 else ''}.")
        else:
            got = (servers.get(pid) or {}).get("servers_counted")
            count = f", {got} counted" if isinstance(got, int) else ""
            out.append(f"  - {pid} ({ns}): by label{count}: "
                       f"{b.get('servers_why') or 'no usable endpoint list'}.")
    prov = result.get("provisional_pools") or {}
    if prov:
        ran = (summary.get("provisional_pools") or {})
        out.append("- Provisional pools (watch only; never in cluster.yaml):")
        for pid, b in sorted(prov.items()):
            n = len(b.get("endpoint_servers") or [])
            tools = sorted((ran.get(pid) or {}).get("detectors") or {})
            did = (f" {' and '.join(tools)} ran; headroom did not (no cost model)."
                   if tools else "")
            out.append(f"  - {pid} (namespace {b.get('namespace')}, InferencePool "
                       f"{b.get('inference_pool')}): watched since {b.get('since')} from its "
                       f"endpoint list ({n} server{'s' if n != 1 else ''}).{did} Name it, or "
                       "merge it into a pool, in cluster.yaml.")
    for row in cl.get("inference_pools") or []:
        if row.get("unwatched_why"):
            t = row.get("traffic")
            how = f"{t:.0f}" if isinstance(t, (int, float)) else "an unknown number of"
            out.append(f"- Not watched: InferencePool {row.get('name')} in namespace "
                       f"{row.get('namespace')} carries {how} requests, but "
                       f"{row['unwatched_why']}.")
    return out + unrouted_lines(checks.get("servers") or {})


def _hours(x: Any) -> str:
    return f"{float(x):.1f}"


def unrouted_lines(servers: Mapping[str, Any]) -> list[str]:
    """The servers in no endpoint list (issue 177 step 3, Rule 2): a
    footnote per namespace, never a card, and the cluster's unrouted GPU
    waste. Nothing on a day without the endpoint lists."""
    un = servers.get("unrouted")
    if not isinstance(un, Mapping):
        return []
    out: list[str] = []
    shown = False
    for ns, e in sorted((un.get("namespaces") or {}).items()):
        st = e.get("state")
        if st == "unrouted":
            pods = list(e.get("pods") or [])
            n = len(pods)
            shown = True
            line = (f"- {n} pod{'s' if n != 1 else ''} in no endpoint list we saw (namespace "
                    f"{ns}): {', '.join(pods)}. No router Ascender sees sends "
                    f"{'them' if n != 1 else 'it'} requests, so {'they are' if n != 1 else 'it is'}"
                    " in no pool.")
            if isinstance(e.get("gpu_hours"), (int, float)):
                g = e.get("gpus")
                line += (f" {'They' if n != 1 else 'It'} held {g} GPU{'s' if g != 1 else ''} for "
                         f"{_hours(e['gpu_hours'])} GPU-hours, counted as unrouted waste, not "
                         "as any pool's.")
            elif e.get("gpu_why"):
                line += (f" {'Their' if n != 1 else 'Its'} GPU-hours are not known "
                         f"({e['gpu_why']}).")
            out.append(line)
        elif st == "not_placed":
            n = int(e.get("servers") or 0)
            where = f"namespace {ns}"
            vals = [v for v in e.get("label_values") or []]
            if vals and not e.get("pods"):
                where += (f", label {e.get('label_name') or 'value'}="
                          + ", ".join(v or "(none)" for v in vals))
            named = f": {', '.join(e['pods'])}" if e.get("pods") else ""
            why = "; ".join(f"EPP {x.get('epp')} {x.get('why')}" for x in e.get("epps") or [])
            out.append(f"- {n} server{'s' if n != 1 else ''} not placed ({where}){named}. "
                       f"{why[:1].upper()}{why[1:]}. They are not counted as strays or as "
                       "waste.")
        elif st == "names_not_known":
            shown = True
            out.append(f"- Pods in no endpoint list (namespace {ns}): not known; "
                       f"{e.get('why') or 'no pod names for this day'}.")
    if shown:
        if isinstance(un.get("gpu_hours"), (int, float)):
            nss = sorted(ns for ns, e in (un.get("namespaces") or {}).items()
                         if e.get("state") == "unrouted")
            out.append(f"- Unrouted waste, whole cluster: {_hours(un['gpu_hours'])} GPU-hours"
                       f" ({', '.join(nss)}). Not part of any pool's numbers.")
        else:
            out.append(f"- Unrouted waste, whole cluster: not known "
                       f"({un.get('gpu_why') or 'no GPU figures'}).")
    return out


def lines(summary: Mapping[str, Any]) -> list[str]:
    """The watch-only lines of a run summary, as markdown list items: the
    blindness number, then each EPP's endpoint list, then (issue 177 step 2)
    where each pool's servers came from, then (step 3) the servers in no
    endpoint list and the cluster's unrouted waste. Nothing for a summary
    that has none of these (an older day)."""
    out: list[str] = []
    b = summary.get("blindness")
    if isinstance(b, Mapping):
        out += blindness_lines(b)
    checks = summary.get("cluster_checks") or {}
    ep = checks.get("endpoints")
    if isinstance(ep, Mapping):
        out += endpoint_lines(ep)
        out += member_lines(checks, summary)
    return out

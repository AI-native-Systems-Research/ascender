"""The pod checks (_check_pods) and which servers belong to which pool
(infer_servers, C2)."""
from __future__ import annotations

from typing import Any, Iterable, Mapping, Optional, Sequence, Union

from detectors.core.scope import Cluster, Pool, ServerLabel
from detectors.core.traffic.questions import (DEFAULT_SERVER_LABEL, DISCOVERY_SCHEMA, PODS_CHECK,
                                              SCOPE_BY_ENDPOINTS, SERVERS_SCHEMA,
                                              TRAFFIC_CLUSTER_SCHEMA, TRAFFIC_SCHEMA, EppKey,
                                              Source, _fmt, _pct, read_rows)
from detectors.core.traffic.placement import (RouterKey, _ip_facts, _routers_and_names,
                                              carry_from_previous, place_inference_pools,
                                              result_block)
from detectors.core.traffic.endpoints import (_servers_from_lists, endpoint_servers_by_ip,
                                              provisional_pools)


def pool_block(result: Mapping[str, Any], pool_id: str) -> dict[str, Any]:
    """One pool's block of a check_traffic result: a declared pool's
    (`pools`), else a provisional pool's (`provisional_pools`). A pool in
    neither gets a stopped block that says so (a provisional pool is
    watched only on the days the check names it)."""
    block = result_block(result, pool_id)
    if block is not None:
        return block
    block = {"schema": TRAFFIC_SCHEMA, "pool_id": pool_id, "namespace": None,
             "status": "unknown", "epp_rules_stopped": False, "epps": [], "reasons": [],
             "changes": [], "to_confirm": [], "inference_pools": [],
             "other_inference_pools": []}
    _stop(block, "not_in_check", f"provisional pool {pool_id} is not in this check")
    return block


def _stop(block: dict[str, Any], kind: str, reason: str) -> None:
    block["status"] = "unknown"
    block["epp_rules_stopped"] = True
    block["stop_kind"] = kind
    block["reasons"].append(reason)


def _check_pods(cluster: Cluster, traffic: Source, epp_pools: Union[Source, Sequence[Source]], *,
                previous: Optional[Mapping[str, Any]], min_share: float,
                default_namespace: Optional[str],
                carry: Optional[Mapping[str, Any]],
                endpoints: Source = None) -> dict[str, Any]:
    """The traffic check for a pods-form day (check_traffic(form="pods")).

    traffic    reply to POD_TRAFFIC_QUERY
    epp_pools  the which-pool replies (EPP_POOL_QUERY and
               EPP_POOL_FALLBACK_QUERY); usable if any one is usable
    carry      the day's frozen carry; else `previous` when it is a carry
               or a legacy result (which seeds one), else no history

    Each pool's block holds today's keys in today's order, then: form,
    stop_kind, provisional, provisional_why, traffic_complete, routers,
    epp_pods, epp_selector, waiting_inference_pools, report. Statuses are
    ok, adapted, mixed or unknown, never setup_error; `to_confirm` is
    always empty (placements are report lines; rule d is one finding).
    A router whose traffic is missing stays measured: the block's
    `traffic_complete` is false and its status unknown, and nothing stops.
    A provisional block (rule d) is ok or unknown, with no `changes` and no
    `router_changes`: its routers are not the pool's own, so the one item
    is the possible new pool, and the discovery's active_epps leave it out.

    Endpoint lists (issue 177 step 2): when the carry says so
    (`scope_by_endpoints`) and the endpoint-list reply was read, each
    block also says where its servers come from: `servers_from`
    "endpoint_lists" with `endpoint_servers` (the pods the EPPs of every
    InferencePool of the pool listed that day), or "label" with
    `servers_why`. All or nothing per pool: a partial list would count too
    few servers. An InferencePool that carries traffic, is not placed
    (rule d, no candidate pool) and stem-matches no single declared pool
    in a namespace that holds one is watched as a provisional pool
    (provisional_pools): its block is under `provisional_pools`, never
    under `pools`. With the gate off, or the reply not read, nothing of
    this is added: the result is exactly as before.
    """
    if carry is None:
        carry = carry_from_previous(previous)
    carry = dict(carry or {})
    day = carry.get("day")
    first_day = carry.get("from_form") == "legacy" or bool(carry.get("seed"))

    traffic_rows, traffic_why = read_rows(traffic)
    sources = list(epp_pools) if isinstance(epp_pools, (list, tuple)) else [epp_pools]
    pool_rows: Optional[list] = None
    pool_whys: list[str] = []
    for src in sources:
        rows, why = read_rows(src)
        if rows is None:
            pool_whys.append(why)
            continue
        pool_rows = (pool_rows or []) + rows
    pool_why = "ok" if pool_rows is not None else ("; ".join(pool_whys) or "not asked")

    routers, names = _routers_and_names(traffic_rows, pool_rows,
                                        default_namespace=default_namespace)
    facts = _ip_facts(routers)
    stop_kind: Optional[str] = None
    if traffic_rows is None:
        stop_kind = "traffic_reply"
    elif pool_rows is None:
        stop_kind = "which_pool_reply"
    placements = place_inference_pools(cluster, facts if stop_kind is None else {},
                                       carry if stop_kind is None else None, day=day)

    # Each InferencePool's servers from its EPPs' endpoint lists, only on a
    # day the carry marks so (its questions were asked with these scopes).
    lists: Optional[dict[tuple[str, str], dict[str, Any]]] = None
    lists_why: Optional[str] = None
    if carry.get(SCOPE_BY_ENDPOINTS):
        ep_rows, lists_why = read_rows(endpoints)
        if ep_rows is not None:
            lists = endpoint_servers_by_ip(ep_rows)
    provisional: dict[tuple[str, str], dict[str, Any]] = {}
    unwatched: dict[tuple[str, str], str] = {}
    if lists is not None and stop_kind is None:
        provisional, unwatched = provisional_pools(cluster, placements, facts, lists, carry,
                                                   day)

    def value(rk: RouterKey) -> Optional[float]:
        return routers[rk]["traffic"]

    def ips_of(rk: RouterKey) -> list[str]:
        return sorted(routers[rk]["ips"])

    total = None
    if traffic_rows is not None:
        total = float(sum(v for v in (value(k) for k in routers) if v is not None and v > 0))

    own_of: dict[str, list[tuple[str, str]]] = {}
    prov_of: dict[str, list[tuple[str, str]]] = {}
    for k, pl in sorted(placements.items()):
        if pl["pool"]:
            own_of.setdefault(pl["pool"], []).append(k)
        for pid in pl.get("candidates") or []:
            prov_of.setdefault(pid, []).append(k)
    for k, e in sorted(provisional.items()):
        own_of[e["pool"]] = [k]

    blocks: dict[str, dict[str, Any]] = {}
    prov_blocks: dict[str, dict[str, Any]] = {}
    serving_of: dict[str, list[str]] = {}
    todo = [(p, None) for p in cluster.pools] + [
        (Pool(id=e["pool"], namespace=k[0], inference_pools=(k[1],)), (k, e))
        for k, e in sorted(provisional.items())]
    for pool, prov_entry in todo:
        pid, ns = pool.id, pool.namespace
        declared_active = sorted(e.name for e in cluster.active_epps(pid))
        last_main = (carry.get("main_routers") or {}).get(pid)
        if last_main:
            expected, expected_from = sorted(last_main), "last_stored_day"
        else:
            expected, expected_from = declared_active, "cluster.yaml"
        own = own_of.get(pid, [])
        prov = prov_of.get(pid, [])
        pool_keys = own + prov
        members = sorted({rk for k in pool_keys for rk in (facts.get(k) or {}).get("routers", [])})
        prov_routers = {rk for k in prov for rk in (facts.get(k) or {}).get("routers", [])}
        block: dict[str, Any] = {
            "schema": TRAFFIC_SCHEMA,
            "pool_id": pid,
            "namespace": ns,
            "status": "unknown",
            "epp_rules_stopped": False,
            "epps": [],
            "expected_epps": expected,
            "expected_from": expected_from,
            "declared_active": declared_active,
            "min_share": min_share,
            "pool_traffic": None,
            "pool_share_of_cluster": None,
            "previous_pool_share_of_cluster": (carry.get("pool_share") or {}).get(pid),
            "top_epp": None,
            "top_share": None,
            "mode": pool.epp_mode,
            "primary_epp": None,
            "primary_epps": [],
            "router_changes": None,
            "shares": {},
            "traffic": {},
            "roles": {},
            "inference_pools": [],
            "other_inference_pools": [],
            "changes": [],
            "to_confirm": [],
            "reasons": [],
            "form": "pods",
            "stop_kind": None,
            "provisional": False,
            "provisional_why": [],
            "traffic_complete": traffic_rows is not None,
            "routers": {},
            "epp_pods": [],
            "epp_selector": None,
            "waiting_inference_pools": [],
            "report": [],
        }
        (blocks if prov_entry is None else prov_blocks)[pid] = block
        if prov_entry is not None:
            block.update(provisional_pool=True, inference_pool=prov_entry[0][1],
                         since=prov_entry[1]["since"])
        if lists is not None:
            block.update(_servers_from_lists(pid, own, prov, placements, facts, lists))
        by_lists = block.get("servers_from") == "endpoint_lists"
        reasons, report = block["reasons"], block["report"]
        for k in pool_keys:
            pl = placements[k]
            item = {"name": k[1], "source": pl["source"], "rule": pl["rule"],
                    "confirmed": pl["confirmed"], "why": pl["why"]}
            if k in prov:
                item["provisional"] = True
            block["inference_pools"].append(item)
            if pl["rule"] in ("b", "c"):
                report.append(f"InferencePool {k[1]} placed in pool {pid} by rule {pl['rule']}: "
                              f"{pl['why']}")
        if first_day and own and carry.get("seed"):
            seeded = [k[1] for k in own if placements[k]["rule"] == "carried"]
            if seeded:
                report.append(f"first pods day: InferencePool {_fmt(seeded)} carried over from "
                              f"the last legacy day ({carry.get('from_day') or 'not known'})")
        for k, pl in sorted(placements.items()):
            if k[0] != ns or pl["rule"] not in ("waiting", "d") or k in prov or k in own:
                continue
            t = (facts.get(k) or {}).get("traffic", 0.0)
            if pl["rule"] == "waiting" and pl.get("waiting_for") == pid:
                block["waiting_inference_pools"].append(k[1])
                report.append(f"InferencePool {k[1]} is waiting to be placed in pool {pid}: "
                              f"{pl['why']}; the pool keeps its own router today")
            if t != 0:
                block["other_inference_pools"].append(k[1])
                reasons.append(
                    f"namespace {ns} also holds InferencePool {k[1]}, which no declared pool "
                    f"claims; pool {pid}'s vLLM and GPU questions are scoped by "
                    + ("its servers in the day's endpoint lists" if by_lists else
                       "its server label and server names")
                    + ", not by namespace alone")
        for rk in members:
            n = names[rk][0]
            block["traffic"][n] = value(rk)
            e = cluster.epp(n, ns)
            block["roles"][n] = e.role if e is not None and e.pool == pid else "undeclared"

        if stop_kind == "traffic_reply":
            block["traffic_complete"] = False
            _stop(block, stop_kind, f"traffic per router is not available ({traffic_why}); "
                                    "cannot tell which router serves this pool")
            continue
        if stop_kind == "which_pool_reply":
            _stop(block, stop_kind, f"which InferencePool each router reports is not available "
                                    f"({pool_why}); cannot tell which routers belong to this pool")
            continue

        vals = {rk: value(rk) for rk in members}
        live = [rk for rk in members if (vals[rk] or 0) > 0]
        missing = [rk for rk in members if vals[rk] is None]
        pool_traffic = float(sum(vals[rk] for rk in live))
        block["pool_traffic"] = pool_traffic if members else None
        if pool_traffic > 0:
            shares = {rk: (max(v, 0.0) / pool_traffic if v is not None else None)
                      for rk, v in vals.items()}
            block["shares"] = {names[rk][0]: s for rk, s in shares.items()}
            top = max((rk for rk in members if shares[rk] is not None),
                      key=lambda rk: (shares[rk], names[rk][0]))
            block["top_epp"], block["top_share"] = names[top][0], shares[top]
        else:
            block["shares"] = {names[rk][0]: None for rk in members}
        if total:
            block["pool_share_of_cluster"] = pool_traffic / total if pool_traffic else 0.0
        if not live and not missing:
            seen = ", ".join(names[rk][0] for rk in members) or "none seen"
            unplaced = [f"{k[1]} ({pl['rule']})" for k, pl in sorted(placements.items())
                        if k[0] == ns and pl["rule"] in ("waiting", "d")]
            _stop(block, "no_router_traffic",
                  f"no router of pool {pid} carried traffic over the window (routers: {seen})"
                  + (f"; InferencePools in {ns} not placed: {', '.join(unplaced)}"
                     if unplaced else ""))
            continue
        if prov:
            block["provisional"] = True
            for k in prov:
                pl = placements[k]
                line = (f"pool {pid}'s own routers carried no traffic today, and InferencePool "
                        f"{k[1]} in {ns} could not be placed ({pl['why']}); its routers are "
                        f"measured as pool {pid}'s provisionally")
                block["provisional_why"].append(line)
                report.append(line)

        # The bridge (first pods day): a name from the legacy day that no
        # router in the namespace goes by today is not compared.
        if first_day and expected_from == "last_stored_day":
            today = {names[rk][0] for rk in routers if rk[0] == ns}
            dropped = [n for n in expected if n not in today]
            if dropped:
                expected = [n for n in expected if n in today]
                report.append(f"first pods day: expected router {_fmt(dropped)} is not a router "
                              "name under the new naming, so it is not compared")

        groups: dict[tuple[str, ...], list[RouterKey]] = {}
        for rk in members:
            groups.setdefault(tuple(i for i in ips_of(rk) if (ns, i) in pool_keys), []).append(rk)
        several = len(groups) > 1
        main: list[RouterKey] = []
        also: list[RouterKey] = []
        primaries: list[str] = []
        split: list[str] = []
        by_ip: dict[str, dict[str, Any]] = {}
        for ips, rks in sorted(groups.items()):
            label = " + ".join(ips) if ips else "(none reported)"
            t = float(sum(vals[rk] for rk in rks if (vals[rk] or 0) > 0))
            if t <= 0:
                if not any(vals[rk] is None for rk in rks):
                    reasons.append(f"no router of InferencePool {label} carried traffic over the "
                                   f"window (routers: {', '.join(names[rk][0] for rk in rks)})")
                continue
            gshares = {rk: (max(vals[rk], 0.0) / t if vals[rk] is not None else None)
                       for rk in rks}
            gtop = max((rk for rk in rks if gshares[rk] is not None),
                       key=lambda rk: (gshares[rk], names[rk][0]))
            if several:
                by_ip[label] = {"traffic": t, "top_epp": names[gtop][0],
                                "top_share": gshares[gtop],
                                "shares": {names[rk][0]: s for rk, s in gshares.items()}}
            glive = sorted((rk for rk in rks if (vals[rk] or 0) > 0), key=lambda rk: names[rk][0])
            if pool.epp_mode == "active-active":
                main += glive
                if gshares[gtop] >= min_share:
                    primaries.append(names[gtop][0])
                where = f", InferencePool {label}" if several else ""
                reasons.append(f"routers serving together (active-active{where}): "
                               + _fmt([f"{names[rk][0]} ({_pct(gshares[rk])})" for rk in glive]))
            elif gshares[gtop] >= min_share:
                main.append(gtop)
                primaries.append(names[gtop][0])
                also += [rk for rk in glive if rk != gtop]
                reasons.append(f"{names[gtop][0]} carries {_pct(gshares[gtop])} of "
                               + (f"InferencePool {label}'s" if several else f"pool {pid}'s")
                               + f" EPP traffic (limit {_pct(min_share)})")
            else:
                main += glive
                split.append(label)
                reasons.append(("traffic is split across " if not several else
                                f"InferencePool {label}'s traffic is split across ")
                               + _fmt([f"{names[rk][0]} ({_pct(gshares[rk])})" for rk in glive])
                               + f"; none carries {_pct(min_share)}; using all of them")
        if several:
            block["inference_pool_shares"] = by_ip
        main_names = sorted({names[rk][0] for rk in main})
        measured = sorted(set(main) | set(also) | set(missing), key=lambda rk: names[rk][0])
        measured_names = sorted({names[rk][0] for rk in measured})
        block["epps"] = measured_names
        block["primary_epps"] = sorted(set(primaries))
        block["primary_epp"] = primaries[0] if len(set(primaries)) == 1 else None
        also_names = sorted({names[rk][0] for rk in also})
        if also_names:
            reasons.append("also measured: " + _fmt([f"{n} ({_pct(block['shares'].get(n))})"
                                                     for n in also_names]))
        if first_day and expected_from == "last_stored_day" and not expected:
            expected = list(main_names)
            report.append("first pods day: nothing left to compare with, so the routers in use "
                          "are taken as expected")
        block["expected_epps"] = sorted(expected)
        if missing:
            block["traffic_complete"] = False
            block["status"] = "unknown"
            reasons.append(f"traffic of router {_fmt([names[rk][0] for rk in missing])} (pool "
                           f"{pid}) is missing; the shares are not complete, so the status "
                           "cannot be told. Every router of the pool is still measured")
        elif prov_entry is not None:
            # A provisional pool has no routers of its own to compare with:
            # the ones in use are its own.
            block["status"] = "mixed" if split else "ok"
            block["expected_epps"] = list(main_names)
            block["expected_from"] = "provisional_pool"
            serving_of[pid] = main_names
        elif prov:
            # Rule d: the routers are measured for the pool, but they are not
            # its own, so no change of its routers is judged (one item: the
            # possible new pool). The carry keeps the pool's own routers.
            block["status"] = "ok"
            if set(main_names) != set(expected):
                report.append(f"routers {_fmt(main_names)} are not compared with pool {pid}'s "
                              f"own ({_fmt(sorted(expected)) or 'none'}) while it runs "
                              "provisionally")
        elif pool.epp_mode == "active-active":
            joined = [n for n in main_names if n not in set(expected)]
            left = sorted(n for n in expected if n not in main_names)
            block["router_changes"] = {"joined": joined, "left": left}
            for n in joined:
                block["changes"].append(f"router {n} joined pool {pid}: it carried "
                                        f"{_pct(block['shares'].get(n))} of the traffic and was "
                                        "not in use on the last stored day")
            for n in left:
                block["changes"].append(f"router {n} carried no traffic: it left pool {pid}'s "
                                        "routers, or is down (the router check judges it)")
            block["status"] = "adapted" if joined else "ok"
            serving_of[pid] = main_names
        elif split:
            block["status"] = "mixed"
            if set(main_names) != set(expected):
                block["changes"].append(f"EPPs in use changed from {_fmt(sorted(expected))} to "
                                        f"{_fmt(main_names)}")
            serving_of[pid] = main_names
        elif set(main_names) == set(expected):
            block["status"] = "ok"
            serving_of[pid] = main_names
        else:
            block["status"] = "adapted"
            block["changes"].append(f"active EPP changed from {_fmt(sorted(expected))} to "
                                    f"{_fmt(main_names)}")
            serving_of[pid] = main_names

        main_set, also_set = set(main), set(also)
        for rk in members:
            r = routers[rk]
            v = vals[rk]
            serving = ("main" if rk in main_set else "also" if rk in also_set else
                       "not_known" if v is None else "quiet")
            block["routers"][names[rk][0]] = {
                "deployment": r["deployment"], "kind": r["kind"], "named_by": r["named_by"],
                "name_basis": names[rk][1], "pods": sorted(r["pods"]),
                "inference_pools": ips_of(rk), "ip_source": r["ip_source"], "traffic": v,
                "traffic_basis": ("requests" if "requests" in r["basis"]
                                  else "no_request_series"),
                "served_models": sorted(m for m, x in r["models"].items()
                                        if x is not None and x > 0),
                "models_complete": all(x is not None for x in r["models"].values()),
                "serving": serving, "provisional": rk in prov_routers,
                "jobs": sorted(r["jobs"]), "gateways": sorted(r["gateways"]),
            }
        block["epp_pods"] = sorted({p for rk in measured for p in routers[rk]["pods"]})
        if all(names[rk][1] == "app_label" for rk in measured):
            block["epp_selector"] = {"form": "app", "routers": [
                {"name": names[rk][0], "kind": "app_label"} for rk in measured]}
        else:
            with_pods = [rk for rk in measured if routers[rk]["pods"]]
            no_pods = [names[rk][0] for rk in measured if not routers[rk]["pods"]]
            others = sorted({p for rk, r in routers.items() if rk[0] == ns and rk not in measured
                             for p in r["pods"]})
            block["epp_selector"] = {"form": "pods", "routers": [
                {"name": routers[rk]["deployment"], "kind": routers[rk]["kind"],
                 "pods": sorted(routers[rk]["pods"])} for rk in with_pods],
                "other_pods": others}
            if block["epp_pods"]:
                block["epp_match"] = {"label": "pod", "values": block["epp_pods"],
                                      "source": "pods", "confirmed": True}
            if no_pods:
                reasons.append(f"router {_fmt(no_pods)} has no pod label on its series, so the "
                               "pod selector cannot hold it; it is measured in the traffic "
                               "check only")

    # A pool whose EPP rules stopped is listed with cluster.yaml's routers
    # and no block (the recorder's dry runs): it is scoped by label, so the
    # list and the snapshot run ask the same texts.
    for b in blocks.values():
        if b["epp_rules_stopped"] and b.get("servers_from") == "endpoint_lists":
            b.pop("endpoint_servers", None)
            b.update(servers_from="label",
                     servers_why="its EPP rules stopped today, so the day's list asks it by label")

    # Cluster-wide view and findings
    pools_of: dict[RouterKey, list[str]] = {}
    for k, pl in placements.items():
        for rk in (facts.get(k) or {}).get("routers", []):
            if pl["pool"]:
                pools_of.setdefault(rk, [])
                if pl["pool"] not in pools_of[rk]:
                    pools_of[rk].append(pl["pool"])
    findings: list[dict[str, Any]] = []
    if stop_kind is None:
        for k, pl in sorted(placements.items()):
            f = facts.get(k)
            if pl["rule"] != "d" or f is None or f["traffic"] == 0:
                continue
            rnames = sorted(names[rk][0] for rk in f["routers"])
            t = f["traffic"]
            how = f"{t:.0f}" if t is not None else "an unknown number of"
            cands = pl["candidates"]
            pp = (provisional.get(k) or {}).get("pool")
            findings.append({
                "kind": "possible_new_pool", "namespace": k[0], "inference_pool": k[1],
                "epps": rnames, "traffic": t, "rule": "d", "why": pl["why"],
                "provisional_for": list(cands),
                "message": f"namespace {k[0]}: router {_fmt(rnames)} carries {how} requests for "
                           f"InferencePool {k[1]}, which could not be placed in a pool "
                           f"({pl['why']}). "
                           + (f"Pool {_fmt(cands)} runs on it provisionally until it is placed."
                              if cands else
                              f"Watched from today as provisional pool {pp} (not in "
                              "cluster.yaml); name it, or merge it into a pool, in cluster.yaml."
                              if pp else "Possible new pool; not watched until it is "
                                         "added to cluster.yaml."),
                **({"provisional_pool": pp} if pp else {}),
            })
        for rk in sorted(routers):
            r = routers[rk]
            if r["ips"] or not ((r["traffic"] or 0) > 0):
                continue
            findings.append({
                "kind": "unmapped_epp_with_traffic", "namespace": rk[0], "epp": names[rk][0],
                "traffic": r["traffic"],
                "message": f"router {names[rk][0]} in namespace {rk[0]} carries "
                           f"{r['traffic']:.0f} requests but reports no InferencePool, so its "
                           "pool cannot be told",
            })

    def pool_source(rk: RouterKey) -> str:
        pls = [pl for k, pl in placements.items() if rk in (facts.get(k) or {}).get("routers", [])]
        if not pls:
            return "unmapped"
        if any(pl["pool"] for pl in pls):
            return sorted({pl["source"] for pl in pls if pl["pool"]})[0]
        return "undeclared"

    def rule_of(rk: RouterKey) -> Optional[str]:
        rules = sorted({pl["rule"] for k, pl in placements.items()
                        if rk in (facts.get(k) or {}).get("routers", [])})
        return " + ".join(rules) if rules else None

    cluster_block = {
        "schema": TRAFFIC_CLUSTER_SCHEMA,
        "inputs": {"traffic": traffic_why, "epp_pools": pool_why},
        "total_traffic": total,
        "epps": [{
            "namespace": rk[0], "name": names[rk][0], "display": names[rk][0],
            "traffic": value(rk), "inference_pools": ips_of(rk),
            "pool": pools_of[rk][0] if len(pools_of.get(rk) or []) == 1 else None,
            "pool_source": pool_source(rk),
            "declared_pool": (cluster.epp(names[rk][0], rk[0]).pool
                              if cluster.epp(names[rk][0], rk[0]) else None),
            "declared_role": (cluster.epp(names[rk][0], rk[0]).role
                              if cluster.epp(names[rk][0], rk[0]) else None),
            "pools": sorted(pools_of.get(rk) or []), "placement_rule": rule_of(rk),
        } for rk in sorted(routers, key=lambda rk: (rk[0], names[rk][0]))],
        "inference_pools": [{
            "namespace": k[0], "name": k[1], "pool": pl["pool"], "source": pl["source"],
            "confirmed": pl["confirmed"], "claimed_by": [pl["pool"]] if pl["pool"] else [],
            "rule": pl["rule"], "why": pl["why"], "placed_on": pl["placed_on"],
            "seen": k in facts, "traffic": (facts.get(k) or {}).get("traffic"),
            "ready": (facts.get(k) or {}).get("ready"),
            "served_models": (facts.get(k) or {}).get("served_models", []),
            "candidates": list(pl["candidates"]), "waiting_for": pl["waiting_for"],
            **({"provisional_pool": provisional[k]["pool"],
                "provisional_since": provisional[k]["since"]} if k in provisional else {}),
            **({"unwatched_why": unwatched[k]} if k in unwatched else {}),
        } for k, pl in sorted(placements.items())],
        "findings": findings,
        "form": "pods",
        "routers": [{
            "namespace": rk[0], "name": names[rk][0], "deployment": routers[rk]["deployment"],
            "kind": routers[rk]["kind"], "named_by": routers[rk]["named_by"],
            "name_basis": names[rk][1], "pods": sorted(routers[rk]["pods"]),
            "inference_pools": ips_of(rk), "ip_source": routers[rk]["ip_source"],
            "traffic": value(rk), "jobs": sorted(routers[rk]["jobs"]),
            "gateways": sorted(routers[rk]["gateways"]),
        } for rk in sorted(routers, key=lambda rk: (rk[0], names[rk][0]))],
    }
    if carry.get(SCOPE_BY_ENDPOINTS):
        cluster_block["endpoint_lists"] = (
            {"status": "ok", "inference_pools": {
                f"{k[0]}/{k[1]}": dict(v) for k, v in sorted((lists or {}).items())}}
            if lists is not None else {"status": lists_why})
    discovery = {
        "schema": DISCOVERY_SCHEMA,
        "active_epps": {pid: v for pid, v in serving_of.items() if v and pid in blocks},
        "inference_pools": {f"{k[0]}/{k[1]}": pl["pool"] for k, pl in sorted(placements.items())
                            if pl["pool"]},
        "epp_pools": {f"{rk[0]}/{names[rk][0]}": pools_of[rk][0] for rk in sorted(routers)
                      if len(pools_of.get(rk) or []) == 1},
        "pool_share": {pid: b["pool_share_of_cluster"] for pid, b in blocks.items()
                       if b["pool_share_of_cluster"] is not None},
    }
    out = {"schema": "traffic-check/1", "pools": blocks, "cluster": cluster_block,
           "discovery": discovery, "form": "pods", "check": PODS_CHECK}
    if prov_blocks:
        out["provisional_pools"] = prov_blocks
    return out


# --------------------------------------------------------------------------- #
# Which servers belong to which pool (C2)
# --------------------------------------------------------------------------- #


def infer_servers(cluster: Cluster, *, by_label: Source = None, server_pods: Source = None,
                  epp_servers: Optional[Mapping[Any, Iterable[str]]] = None,
                  traffic_result: Optional[Mapping[str, Any]] = None,
                  label_name: str = DEFAULT_SERVER_LABEL,
                  seen_pods: Optional[Mapping[str, Iterable[str]]] = None,
                  endpoints: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """Work out which servers belong to which pool. Pure.

    by_label      reply to SERVERS_BY_LABEL_QUERY: server counts per
                  (namespace, <label_name>)
    server_pods   optional reply with one series per server, labels
                  namespace, pod and <label_name>
    epp_servers   optional {EPP name or (namespace, EPP name): [server names]},
                  each EPP's own server list
    traffic_result  a check_traffic result: gives each EPP's pool and each
                  pool's InferencePool name (the label value to infer)

    One pool in a namespace: the namespace is enough; every server there is
    the pool's. Several pools in a namespace: a server belongs to a pool by
    its label value; the value comes from cluster.yaml (confirmed) or is
    inferred from the pool's InferencePool name ("inferred, not confirmed").
    A server in no pool, or in two, is reported. Nothing is silent.

    Endpoint lists (issue 177 step 2): a pool whose traffic block says
    `servers_from: "endpoint_lists"` gets its members from the day's
    endpoint lists (`endpoint_servers`), in any namespace. The label then
    gates nothing for it: no label note, and `servers_counted` is the list's
    count (the label count is kept as `servers_counted_by_label`). The label
    count rows (servers in no pool, in two by label) are worked out as
    before, with two exceptions: a pod an endpoint list names is left out of
    the pod rows, and a namespace where every pool and every InferencePool
    with traffic is scoped by the lists reports no count row (the label
    decides nothing there). The label stays the hint for servers no EPP
    routes to. A pod in two pools' endpoint lists is in two pools (its row
    says `"from": "endpoint_lists"`), and so is a pod in the lists of two
    InferencePools of different pools, also when one of those pools is
    counted by label for another reason. Provisional pools (the result's
    `provisional_pools`) are listed under `provisional_pools`.

    Servers in no endpoint list (issue 177 step 3, Rule 2): on a day whose
    endpoint lists were read (`endpoint_lists` status "ok"), a server in no
    list is not asked about. `unrouted` holds, per declared namespace:

      unrouted         every EPP the traffic check saw there gave a usable
                       list, and the namespace is scoped by the lists (or
                       the day's pod names are known and every pool there
                       has usable lists): the pods in no list (`pods`),
                       from `seen_pods` (the day's vLLM pods per namespace)
                       or the pod rows. A pod in some list is routed and
                       not reported, also when no pool owns its list yet
      names_not_known  the same, but no pod names were given for the day
      not_placed       an EPP there gave no endpoint list, or one whose
                       names are not pod names (`epps`, each with why;
                       also an unusable list no traffic row names): the
                       servers no pool claims by label (`servers`,
                       `label_values`) are not strays and not waste

    None of these goes to `unassigned`. A namespace where every EPP gave a
    usable list but a pool is still counted by label (for another reason)
    keeps today's `unassigned` rows only when the day's pod names are not
    known. `endpoints` is the day's endpoint_report: it says which EPP gave
    no list at all. A day without the lists has no `unrouted` key.
    """
    count_rows, count_why = read_rows(by_label)
    pod_rows, pod_why = read_rows(server_pods)
    pools_out: dict[str, dict[str, Any]] = {}
    unassigned: list[dict[str, Any]] = []
    in_two: list[dict[str, Any]] = []
    findings: list[str] = []

    epp_owner: dict[EppKey, str] = {}
    for e in cluster.epps:
        epp_owner[(cluster.pool(e.pool).namespace, e.name)] = e.pool
    if traffic_result:
        for row in traffic_result.get("cluster", {}).get("epps", []):
            if row.get("pool") and row.get("name"):
                epp_owner[(row["namespace"], row["name"])] = row["pool"]

    def others_in(pid: str) -> bool:
        block = ((traffic_result or {}).get("pools") or {}).get(pid) or {}
        return bool(block.get("other_inference_pools"))

    def ns_shared(ns: str) -> bool:
        """Several declared pools, or traffic saw an undeclared one there."""
        pools = cluster.pools_in_namespace(ns)
        return len(pools) > 1 or any(others_in(p.id) for p in pools)

    blocks = dict((traffic_result or {}).get("pools") or {})
    prov_blocks = dict((traffic_result or {}).get("provisional_pools") or {})

    def listed(block: Any) -> Optional[list[str]]:
        if isinstance(block, Mapping) and block.get("servers_from") == "endpoint_lists" \
                and block.get("endpoint_servers"):
            return sorted(str(x) for x in block["endpoint_servers"])
        return None

    by_lists = {pid: v for pid, v in ((pid, listed(b)) for pid, b in
                                      [*blocks.items(), *prov_blocks.items()]) if v is not None}

    labels: dict[str, Optional[ServerLabel]] = {}
    label_source: dict[str, str] = {}
    for pool in cluster.pools:
        shared = ns_shared(pool.namespace)
        if not shared:
            labels[pool.id], label_source[pool.id] = pool.server_label, "not_needed"
            continue
        if pool.server_label is not None:
            labels[pool.id], label_source[pool.id] = pool.server_label, "cluster.yaml"
            continue
        ips: list[str] = []
        if traffic_result:
            block = traffic_result.get("pools", {}).get(pool.id) or {}
            ips = [ip["name"] for ip in block.get("inference_pools", [])]
        ips += [ip for ip in pool.inference_pools if ip not in ips]
        if len(ips) == 1:
            labels[pool.id], label_source[pool.id] = ServerLabel(label_name, ips[0]), "inferred"
        else:
            labels[pool.id], label_source[pool.id] = None, "unknown"

    def pools_for_value(ns: str, val: str) -> list[str]:
        pools = cluster.pools_in_namespace(ns)
        if len(pools) == 1 and not ns_shared(ns):
            return [pools[0].id]
        return sorted(p.id for p in pools
                      if labels.get(p.id) is not None and labels[p.id].name == label_name
                      and labels[p.id].value == val)

    # A pod two pools' endpoint lists both name is in two pools.
    list_owner: dict[tuple[str, str], set[str]] = {}
    for pid, pods in by_lists.items():
        ns = (cluster.pool(pid).namespace if pid in cluster.pool_ids()
              else str((prov_blocks.get(pid) or {}).get("namespace") or ""))
        for pod in pods:
            list_owner.setdefault((ns, pod), set()).add(pid)
    ip_rows = [r for r in (((traffic_result or {}).get("cluster") or {})
                           .get("inference_pools") or []) if isinstance(r, Mapping)]

    def list_scoped(ns: str) -> bool:
        """Every declared pool in the namespace, and every InferencePool
        with traffic there, is scoped by the endpoint lists: the label
        decides nothing there, so its count rows report nothing."""
        here = cluster.pools_in_namespace(ns)
        if not here or any(p.id not in by_lists for p in here):
            return False
        for r in ip_rows:
            if r.get("namespace") != ns or r.get("traffic") == 0:
                continue
            cands = list(r.get("candidates") or [])
            owner = r.get("pool") or r.get("provisional_pool") or (
                cands[0] if len(cands) == 1 else None)
            if owner not in by_lists:
                return False
        return True

    # Rule 2 (issue 177 step 3): which namespaces' servers in no list are
    # not asked about, and why.
    lists_block = ((traffic_result or {}).get("cluster") or {}).get("endpoint_lists") or {}
    lists_status = lists_block.get("status") if isinstance(lists_block, Mapping) else None
    ip_lists: dict[tuple[str, str], Mapping[str, Any]] = {}
    for k, v in ((lists_block.get("inference_pools") or {}) if lists_status == "ok"
                 else {}).items():
        lns, _, lip = str(k).partition("/")
        if isinstance(v, Mapping):
            ip_lists[(lns, lip)] = v
    listed_in: dict[str, set[str]] = {}
    for (lns, _lip), v in ip_lists.items():
        if v.get("state") == "usable":
            listed_in.setdefault(lns, set()).update(str(x) for x in v.get("servers") or [])
    gave_none: dict[str, list[dict[str, str]]] = {}
    if lists_status == "ok":
        rep = endpoints if isinstance(endpoints, Mapping) and endpoints.get("status") == "ok" \
            else {}
        no_list = {(str(e.get("namespace")), str(e.get("epp"))) for e in rep.get("epps") or []
                   if isinstance(e, Mapping) and e.get("state") == "no_list"}
        for r in ((traffic_result or {}).get("cluster") or {}).get("epps") or []:
            if not isinstance(r, Mapping):
                continue
            ens = str(r.get("namespace") or "")
            name = str(r.get("display") or r.get("name") or "(no name)")
            if (ens, name) in no_list:
                gave_none.setdefault(ens, []).append({"epp": name, "why": "gave no endpoint list"})
                continue
            for ip in r.get("inference_pools") or []:
                e = ip_lists.get((ens, str(ip)))
                if e is None:
                    gave_none.setdefault(ens, []).append(
                        {"epp": name, "why": f"gave no endpoint list for InferencePool {ip}"})
                elif e.get("state") != "usable":
                    gave_none.setdefault(ens, []).append(
                        {"epp": name, "why": f"gave an endpoint list for InferencePool {ip} "
                                             f"that is not usable ({e.get('why')})"})
        # From the lists themselves: an unusable list no traffic row names
        # (its EPP is in the endpoint report, or matches no EPP), and an
        # unmatched entry with no InferencePool, also leave pods unplaced.
        told = {(ns, w) for ns, es in gave_none.items() for x in es
                for w in [str(x.get("why") or "")]}
        who: dict[tuple[str, str], str] = {}
        for e in rep.get("epps") or []:
            if isinstance(e, Mapping):
                for ip in e.get("inference_pools") or []:
                    who.setdefault((str(e.get("namespace") or ""), str(ip)), str(e.get("epp")))
        for e in rep.get("unmatched") or []:
            if not isinstance(e, Mapping):
                continue
            ens, eip = str(e.get("namespace") or ""), str(e.get("inference_pool") or "")
            name = str(e.get("epp_app") or e.get("epp_pod") or "(no name)")
            if not eip:
                gave_none.setdefault(ens, []).append(
                    {"epp": name, "why": "gave an endpoint list that names no InferencePool"})
            else:
                who.setdefault((ens, eip), name)
        for (lns, lip), v in sorted(ip_lists.items()):
            why = (f"gave an endpoint list for InferencePool {lip} that is not usable "
                   f"({v.get('why')})")
            if v.get("state") == "usable" or (lns, why) in told:
                continue
            gave_none.setdefault(lns, []).append(
                {"epp": who.get((lns, lip), f"(of InferencePool {lip})"), "why": why})

    # Pod names the day gives per namespace: from `seen_pods`, or the pod rows.
    names_seen: dict[str, set[str]] = {}
    for k, v in (seen_pods or {}).items():
        if v:
            names_seen.setdefault(str(k), set()).update(str(p) for p in v)
    for lab, _v in pod_rows or []:
        if lab.get("namespace") and lab.get("pod"):
            names_seen.setdefault(str(lab["namespace"]), set()).add(str(lab["pod"]))

    def lists_cover(ns: str) -> bool:
        """Every declared pool in the namespace is scoped by the lists, or
        each of its InferencePools has a usable list: a pod in no list is
        then routed by no EPP we see."""
        for p in cluster.pools_in_namespace(ns):
            if p.id in by_lists:
                continue
            ips = [str(x.get("name")) for x in (blocks.get(p.id) or {}).get("inference_pools")
                   or [] if isinstance(x, Mapping)] + [str(x) for x in p.inference_pools]
            if not ips or any((ip_lists.get((ns, ip)) or {}).get("state") != "usable"
                              for ip in ips):
                return False
        return True

    def ns_state(ns: str) -> Optional[str]:
        """"not_placed", "unrouted" or None (today's rules). A namespace not
        scoped by the lists is "unrouted" too when its pods' names are known
        and the lists cover every pool there: a pod in some list is routed
        (no card), a pod in no list is a footnote."""
        if lists_status != "ok":
            return None
        if gave_none.get(ns):
            return "not_placed"
        if list_scoped(ns):
            return "unrouted"
        return "unrouted" if names_seen.get(ns) and lists_cover(ns) else None

    not_placed_rows: dict[str, list[tuple[str, int]]] = {}
    row_pods: dict[str, dict[str, set[str]]] = {"unrouted": {}, "not_placed": {}}

    counted: dict[str, Optional[int]] = {p.id: None for p in cluster.pools}
    if count_rows is not None:
        for p in cluster.pools:
            counted[p.id] = 0
        for lab, v in count_rows:
            ns = lab.get("namespace") or ""
            if not cluster.pools_in_namespace(ns):
                continue
            val = lab.get(label_name) or ""
            n = int(v) if v is not None else 0
            owners = pools_for_value(ns, val)
            if list_scoped(ns):
                if len(owners) == 1:
                    counted[owners[0]] = (counted[owners[0]] or 0) + n
                elif not owners and ns_state(ns) == "not_placed":
                    not_placed_rows.setdefault(ns, []).append((val, n))
                continue
            if not owners and ns_state(ns) == "not_placed":
                not_placed_rows.setdefault(ns, []).append((val, n))
            elif not owners and ns_state(ns) == "unrouted":
                pass   # split by pod name: in a list is routed, in none a footnote
            elif not owners:
                unassigned.append({"namespace": ns, "label_value": val, "servers": n, "pod": None,
                                   "message": f"{n} server(s) in {ns} with {label_name}="
                                              f"{val or '(none)'} belong to no declared pool"})
            elif len(owners) > 1:
                in_two.append({"namespace": ns, "label_value": val, "servers": n, "pod": None,
                               "pools": owners,
                               "message": f"{n} server(s) in {ns} with {label_name}={val} match "
                                          f"pools {_fmt(owners)}"})
            else:
                counted[owners[0]] = (counted[owners[0]] or 0) + n
        # In a shared namespace a pool with no label, or a label other than
        # the counted one, matches no count row: its servers are in
        # `unassigned`, so its count is not known, never 0.
        for p in cluster.pools:
            lab = labels.get(p.id)
            if ns_shared(p.namespace) and (lab is None or lab.name != label_name):
                counted[p.id] = None

    members: dict[str, set[str]] = {p.id: set() for p in cluster.pools}
    pod_pools: dict[tuple[str, str], set[str]] = {}
    pod_values: dict[tuple[str, str], str] = {}
    if pod_rows is not None:
        for lab, _v in pod_rows:
            ns, pod = lab.get("namespace") or "", lab.get("pod") or ""
            if not pod or not cluster.pools_in_namespace(ns) or (ns, pod) in list_owner \
                    or pod in listed_in.get(ns, set()):
                continue   # an endpoint list names it: the label is not asked
            val = lab.get(label_name) or ""
            if ns_state(ns) == "unrouted" and (list_scoped(ns) or not pools_for_value(ns, val)):
                row_pods["unrouted"].setdefault(ns, set()).add(pod)
                continue   # in no list, and every EPP there gave one
            pod_values[(ns, pod)] = val
            pod_pools.setdefault((ns, pod), set()).update(pools_for_value(ns, val))
    for epp, pods in (epp_servers or {}).items():
        if isinstance(epp, tuple):
            key = (str(epp[0]), str(epp[1]))
        else:
            e = cluster.epp(str(epp))
            key = (cluster.pool(e.pool).namespace, e.name) if e else ("", str(epp))
        owner = epp_owner.get(key)
        for pod in pods:
            ns = key[0] or (cluster.pool(owner).namespace if owner else "")
            entry = pod_pools.setdefault((ns, str(pod)), set())
            if owner:
                entry.add(owner)
    # Each usable list's owner (placed, provisional, or its one candidate
    # pool): a pod listed under InferencePools of different pools is in two
    # pools, also when one of them is counted by label for another reason.
    ip_owner: dict[tuple[str, str], set[str]] = {}
    for r in ip_rows:
        key = (str(r.get("namespace") or ""), str(r.get("name") or ""))
        e = ip_lists.get(key)
        if e is None or e.get("state") != "usable":
            continue
        cands = list(r.get("candidates") or [])
        owner = r.get("pool") or r.get("provisional_pool") or (
            cands[0] if len(cands) == 1 else None)
        if not owner:
            continue
        for pod in e.get("servers") or []:
            ip_owner.setdefault((key[0], str(pod)), set()).add(str(owner))
    for k, owners in ip_owner.items():
        if len(owners) > 1:
            list_owner.setdefault(k, set()).update(owners)
    for (ns, pod), owners in sorted(list_owner.items()):
        if len(owners) > 1:
            in_two.append({"namespace": ns, "label_value": None, "servers": 1, "pod": pod,
                           "pools": sorted(owners), "from": "endpoint_lists",
                           "message": f"server {pod} in {ns} is in the endpoint lists of pools "
                                      f"{_fmt(sorted(owners))}"})
    for (ns, pod), owners in sorted(pod_pools.items()):
        if not owners and ns_state(ns) == "not_placed":
            row_pods["not_placed"].setdefault(ns, set()).add(pod)
        elif not owners:
            unassigned.append({"namespace": ns, "label_value": pod_values.get((ns, pod)),
                               "servers": 1, "pod": pod,
                               "message": f"server {pod} in {ns} belongs to no declared pool"})
        elif len(owners) > 1:
            in_two.append({"namespace": ns, "label_value": pod_values.get((ns, pod)), "servers": 1,
                           "pod": pod, "pools": sorted(owners),
                           "message": f"server {pod} in {ns} is claimed by pools {_fmt(sorted(owners))}"})
        else:
            members[next(iter(owners))].add(pod)

    for pool in cluster.pools:
        lab = labels.get(pool.id)
        notes: list[str] = []
        src = label_source[pool.id]
        eps = by_lists.get(pool.id)
        if eps is not None:
            # The endpoint lists say which servers are the pool's: the label
            # gates nothing here.
            n = len(eps)
            if pool.expected_servers is not None and n != pool.expected_servers:
                notes.append(f"{n} servers in the endpoint lists; cluster.yaml expects "
                             f"{pool.expected_servers}")
            pools_out[pool.id] = {
                "namespace": pool.namespace,
                "shared_namespace": ns_shared(pool.namespace),
                "server_label": None,
                "server_label_source": "not_needed",
                "servers_counted": n,
                "servers_counted_by_label": counted[pool.id],
                "expected_servers": pool.expected_servers,
                "servers": list(eps),
                "servers_from": "endpoint_lists",
                "notes": notes,
            }
            continue
        if src == "inferred" and lab is not None:
            notes.append(f"server label {lab.name}={lab.value} is inferred, not confirmed; "
                         "confirm it as server_label in cluster.yaml")
        if src == "unknown":
            notes.append(f"namespace {pool.namespace} holds several pools and pool {pool.id}'s "
                         "server label cannot be inferred; declare server_label in cluster.yaml")
        if src == "cluster.yaml" and lab is not None and lab.name != label_name and count_rows is not None:
            notes.append(f"cluster.yaml's label {lab.name} is not the counted label {label_name}; "
                         "counts cannot be matched")
        if counted[pool.id] is None:
            if count_rows is None:
                notes.append(f"server counts are not available ({count_why})")
        elif pool.expected_servers is not None and counted[pool.id] != pool.expected_servers:
            notes.append(f"{counted[pool.id]} servers counted; cluster.yaml expects "
                         f"{pool.expected_servers}")
        pools_out[pool.id] = {
            "namespace": pool.namespace,
            "shared_namespace": ns_shared(pool.namespace),
            "server_label": ({"name": lab.name, "value": lab.value, "source": src,
                              "confirmed": src == "cluster.yaml"} if lab is not None and
                             src != "not_needed" else None),
            "server_label_source": src,
            "servers_counted": counted[pool.id],
            "expected_servers": pool.expected_servers,
            "servers": sorted(members[pool.id]) if pod_pools else None,
            "notes": notes,
        }
        why = (blocks.get(pool.id) or {}).get("servers_why")
        if why:
            pools_out[pool.id]["servers_from"] = "label"
            pools_out[pool.id]["servers_why"] = str(why)
    findings.extend(u["message"] for u in unassigned)
    findings.extend(t["message"] for t in in_two)
    out = {"schema": SERVERS_SCHEMA, "label_name": label_name,
           "inputs": {"by_label": count_why, "server_pods": pod_why,
                      "epp_servers": "ok" if epp_servers else "not given"},
           "pools": pools_out, "unassigned": unassigned, "in_two_pools": in_two,
           "findings": findings}
    if lists_status is not None:
        out["inputs"]["endpoint_lists"] = lists_status
    if lists_status == "ok":
        out["unrouted"] = {"namespaces": _unrouted_namespaces(
            cluster, ns_state, list_scoped, seen_pods, listed_in, row_pods, not_placed_rows,
            gave_none, pod_rows is not None, label_name,
            {k for k, owners in pod_pools.items() if owners})}
    if prov_blocks:
        out["provisional_pools"] = {
            pid: {"namespace": b.get("namespace"), "inference_pool": b.get("inference_pool"),
                  "servers": by_lists.get(pid) or []}
            for pid, b in sorted(prov_blocks.items())}
    return out


def _unrouted_namespaces(cluster: Cluster, ns_state: Any, list_scoped: Any,
                         seen_pods: Optional[Mapping[str, Iterable[str]]],
                         listed_in: Mapping[str, set[str]],
                         row_pods: Mapping[str, Mapping[str, set[str]]],
                         not_placed_rows: Mapping[str, list[tuple[str, int]]],
                         gave_none: Mapping[str, list[dict[str, str]]],
                         have_pod_rows: bool, label_name: str,
                         owned: Iterable[tuple[str, str]] = ()) -> dict[str, dict[str, Any]]:
    """infer_servers' `unrouted` namespaces (Rule 2): only those with
    something to say. In a namespace scoped by the lists every pool's
    servers are listed, so a seen pod in no list is in no pool: named as
    unrouted, or as not placed when an EPP there gave no usable list."""
    out: dict[str, dict[str, Any]] = {}
    for ns in cluster.namespaces():
        st = ns_state(ns)
        seen = None if seen_pods is None or not seen_pods.get(ns) else \
            {str(p) for p in seen_pods[ns]}
        if st == "unrouted":
            pods = set(row_pods["unrouted"].get(ns) or ())
            if seen is not None:
                pods |= seen - set(listed_in.get(ns) or ())
            elif not have_pod_rows:
                out[ns] = {"state": "names_not_known",
                           "why": "no stored vLLM series for this day"}
                continue
            if not list_scoped(ns):
                # A pod a pool counted by label claims by its label is that pool's.
                pods -= {p for n2, p in owned if n2 == ns}
            if pods:
                out[ns] = {"state": "unrouted", "pods": sorted(pods)}
        elif st == "not_placed":
            rows = list(not_placed_rows.get(ns) or [])
            entry: dict[str, Any] = {
                "state": "not_placed", "servers": sum(n for _v, n in rows),
                "label_name": label_name,
                "label_values": sorted({v for v, _n in rows}),
                "epps": [dict(e) for e in gave_none.get(ns) or []]}
            pods = set(row_pods["not_placed"].get(ns) or ())
            if seen is not None and list_scoped(ns):
                pods |= seen - set(listed_in.get(ns) or ())
            if pods:
                entry["pods"] = sorted(pods)
                entry["servers"] = max(entry["servers"], len(pods))
            if entry["servers"]:
                out[ns] = entry
    return out


def server_label_for(servers_result: Mapping[str, Any], pool_id: str) -> Optional[ServerLabel]:
    """The label to pass to scope.pool_scope(server_label=...), or None."""
    lab = (servers_result.get("pools", {}).get(pool_id) or {}).get("server_label")
    return ServerLabel(lab["name"], lab["value"]) if lab else None


def servers_for(servers_result: Mapping[str, Any], pool_id: str) -> Optional[list[str]]:
    """The pool's server names (for scope.pool_scope(servers=...)), or None."""
    return (servers_result.get("pools", {}).get(pool_id) or {}).get("servers")

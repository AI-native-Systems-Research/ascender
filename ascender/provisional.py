"""Provisional pools (issue 177 step 2): watched from the day they appear.

An InferencePool that carries traffic but is in no pool, and that the
traffic check cannot place, is watched as a provisional pool
(detectors/core/traffic/endpoints.py, `provisional_pools`). It has no line in
cluster.yaml, no fitted rules, no baselines and no cost model. To run the
detectors on it, the recorder (its day's list) and the runner (its verdict)
make a temporary folder that looks like a workspace:

    <dest>/cluster.yaml                     the real cluster.yaml plus
                                            `provisional_pools:`
    <dest>/rules/fitted.yaml                the real one plus each provisional
                                            pool's generic fit
    <dest>/baselines/<pool>/rule-pack.yaml  empty (the list), or early
                                            baselines from the pool's stored
                                            verdicts (the verdict run)
    the rest of the facts                   copied as they are

Nothing here writes the workspace's cluster.yaml, rules/fitted.yaml or
baselines/: naming a provisional pool, or merging it into a pool, is a
cluster.yaml change, for the owner or the standing rule's cluster-change
step. Headroom does not run on a provisional pool: it has no cost model.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from detectors.core import facts as core_facts
from detectors.core import files
from detectors.core import scope as core_scope

#: Who fitted a provisional pool's rules, as fitted.yaml says it.
FITTED_BY = "Ascender: provisional pool, generic rules"
#: The tools that run on a provisional pool (headroom needs a cost model).
TOOLS = ("rule_pack", "peer_group")
#: How many stored days its early baselines are learned from, at most.
EARLY_DAYS = 7


def pools_of(result: Optional[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """{pool id: its block} of a traffic check's provisional pools."""
    return dict(((result or {}).get("provisional_pools") or {}))


def with_provisional(cluster: core_scope.Cluster, result: Optional[Mapping[str, Any]]
                     ) -> core_scope.Cluster:
    """The cluster with the check's provisional pools added (`provisional`)."""
    import dataclasses
    prov = tuple(core_scope.Pool(id=pid, namespace=str(b.get("namespace")),
                                 inference_pools=(str(b.get("inference_pool")),))
                 for pid, b in sorted(pools_of(result).items()))
    return dataclasses.replace(cluster, provisional=prov) if prov else cluster


def generic_fit(pool_id: str, servers: Sequence[str]) -> dict[str, Any]:
    """A fitted.yaml entry for a provisional pool: every library rule fitted
    as onboarding fits it with no data read yet (no metric checked, no
    server count declared; the servers in its endpoint list are counted)."""
    from ascender.rules import library as lib_mod
    from ascender.rules import onboard
    lib = lib_mod.load()
    pf = lib_mod.pool_facts(expected_servers=None, expected_pods=None, gpu_series=None)
    rules: dict[str, Any] = {}
    for rid in lib_mod.pack_rule_ids():
        if rid not in lib.rules:
            continue
        entry = onboard.fit_rule(lib.rules[rid], {"metrics": {}, "days": []}, pf,
                                 library=lib, counted_servers=len(servers))
        entry.pop("_look", None)
        why = str(entry.get("why") or "")
        if why.startswith("Onboarding: "):
            entry["why"] = ("Provisional pool, generic rules (no data checked yet): "
                            + why[len("Onboarding: "):])
        rules[rid] = entry
    return {"fitted_by": FITTED_BY, "rules": rules}


def early_baselines(workspace: Path, pool_id: str, upto: Optional[str]) -> dict[str, Any]:
    """The rules of a baselines/1 document for a provisional pool, learned
    from its verdicts of record on the stored days before `upto` (at most
    EARLY_DAYS). Every entry is early (it says how many days it is from).
    None stored yet (its first day): no entry."""
    from ascender.rules import baselines as bl
    from ascender.rules import discover
    days = [d for d in discover.stored_days(Path(workspace), need="verdict")
            if upto is None or d < upto][-EARLY_DAYS:]
    out: dict[str, Any] = {}
    for rid, per in sorted(bl.from_verdicts(Path(workspace), pool_id, days).items()):
        r = bl.learn_rule(per)
        if not r["days_with_value"]:
            continue
        entry: dict[str, Any] = {}
        if "median" in r:
            entry["baseline"] = r["median"]
        if r.get("by_label"):
            entry["baseline_by_label"] = {k: b["median"] for k, b in r["by_label"].items()}
        entry["baseline_date"] = r["last_day"]
        entry["baseline_days"] = r["days_with_value"]
        out[rid] = entry
    return out


def effective_dir(base_cluster: Path, result: Mapping[str, Any], dest: Path, *,
                  baselines: Optional[Mapping[str, Mapping[str, Any]]] = None) -> Path:
    """Write the temporary workspace for the check's provisional pools into
    `dest` (see the module doc) and return its cluster.yaml. `baselines`:
    {pool id: rules} (early_baselines); none given: empty."""
    base_cluster, dest = Path(base_cluster), Path(dest)
    prov = pools_of(result)
    doc = yaml.safe_load(base_cluster.read_text(encoding="utf-8")) or {}
    doc["provisional_pools"] = [
        {"id": pid, "namespace": b.get("namespace"), "inference_pool": b.get("inference_pool")}
        for pid, b in sorted(prov.items())]
    core_scope.cluster_from_dict(doc, source="provisional")    # checks the ids
    core_facts.copy_facts(base_cluster.parent, dest)
    fitted_path = core_facts.fitted_path(dest)
    fitted = (yaml.safe_load(fitted_path.read_text(encoding="utf-8"))
              if fitted_path.is_file() else None)
    if not isinstance(fitted, dict) or not isinstance(fitted.get("pools"), dict):
        fitted = {"schema": core_facts.FITTED_SCHEMA, "pools": {}}
    for pid, b in sorted(prov.items()):
        fitted["pools"][pid] = generic_fit(pid, list(b.get("endpoint_servers") or []))
        bdoc = {"schema": core_facts.BASELINES_SCHEMA, "pool": pid,
                "rules": dict((baselines or {}).get(pid) or {})}
        files.atomic_write_text(core_facts.baselines_path(dest, pid),
                                yaml.safe_dump(bdoc, sort_keys=False))
    files.atomic_write_text(fitted_path, yaml.safe_dump(fitted, sort_keys=False))
    path = dest / "cluster.yaml"
    files.atomic_write_text(path, yaml.safe_dump(doc, sort_keys=False))
    return path

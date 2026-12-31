"""Draft a pool's cost model: what can be worked out, and what the owner supplies. Offline.

    ascender rules cost-draft --pool P [--day D]

Headroom prices a pool with its own cost-models/<pool>.yaml (Phase 1 step 8);
nothing is borrowed from another pool. For a new pool this writes a DRAFT
with every key headroom reads (detectors/headroom: `ctx.const(...)`), in
the same layout as an existing cost model:

- a value worked out from the stored snapshots, with where it came from
  (`tier: measured`, `provenance` naming the file and question);
- `null`, with an `OWNER:` note saying exactly what to supply, for every
  fact about the pool no stored data gives: the GPU price, the prefill
  throughput, the pinned config values kubectl cannot read (each with the
  date it was checked). Never a guessed number. Each may stay empty:
  headroom then leaves out only what needs it, and says so
  (detectors/headroom/config.py empty_value_effect; issue #19).

Headroom's own settings are not facts about the pool: they are drafted
with the tool's standard values, with that provenance, and the owner may
change them. The run-wide ones (the observation windows and
`pinned_config.stale_after_days`, TOOL_SETTINGS) may not be left empty.
The per-entry ones (the judgment constants and HL-002's gate levels,
ENTRY_SETTINGS): one left empty skips the one entry that needs it (an
empty gate level: HL-002 is suppressed, its saturation unknown).

`output.default_mode` is `tokens_only` while the price is not supplied, so
the pool's headroom never shows a dollar figure built on a missing price.

Written to rules/drafts/onboard-<pool>-<day>/cost-model.yaml (temp +
rename; the same inputs give the same bytes). Nothing in use is written:
`ascender bootstrap cost` fills in the owner's values (--set) and, on the
owner's yes, writes it as cost-models/<pool>.yaml.
"""
from __future__ import annotations

import gzip
import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Mapping, Optional

import yaml

from ascender.rules import discover
from detectors.core import files, scope, traffic
from detectors.headroom.config import ENTRY_SETTINGS, TOOL_SETTINGS

SCHEMA = "cost-draft/1"
DRAFTS = Path("rules") / "drafts"
SETTINGS_PROVENANCE = ("headroom's standard setting (detectors/headroom/config.py "
                       "TOOL_SETTINGS); change it with --set if this pool needs another. "
                       "Not a fact to look up, and never left empty.")
ENTRY_PROVENANCE = ("headroom's standard setting for this entry's model "
                    "(detectors/headroom/config.py ENTRY_SETTINGS); change it with --set "
                    "if this pool needs another. Not a fact to look up. Left empty, the "
                    "entry that needs it is skipped (a gate level: HL-002 is suppressed, "
                    "its saturation unknown).")


def _entry(key: str) -> Any:
    """The standard value of one of headroom's per-entry settings."""
    return ENTRY_SETTINGS[key]["standard"]


class CostDraftError(RuntimeError):
    pass


def _owner(what: str) -> dict[str, Any]:
    return {"value": None, "OWNER": what}


def _rows(reply: Any) -> Optional[list]:
    rows, _why = traffic.read_rows(reply)
    return rows


def _gpu_facts(snap: Path, ns: str, pods: Optional[frozenset[str]] = None) -> dict[str, Any]:
    """From the day's raw DCGM data, when stored: the GPU model and GPUs per
    pod. `pods`: only these pods' rows (`discover.own_pods`); None: every
    row in the namespace."""
    folder = snap / "series" / "DCGM_FI_DEV_GPU_UTIL"
    models: set[str] = set()
    per_pod: dict[str, set[str]] = defaultdict(set)
    for f in sorted(folder.glob("*.json.gz")) if folder.is_dir() else []:
        doc = json.loads(gzip.decompress(f.read_bytes()))
        body = doc.get("body", doc)
        for r in ((body or {}).get("data") or {}).get("result") or []:
            lab = r.get("metric") or {}
            if lab.get("exported_namespace") != ns:
                continue
            if pods is not None and lab.get("exported_pod") not in pods:
                continue
            if lab.get("modelName"):
                models.add(lab["modelName"])
            if lab.get("exported_pod"):
                per_pod[lab["exported_pod"]].add(str(lab.get("gpu") or lab.get("UUID") or ""))
    counts = sorted({len(v) for v in per_pod.values()})
    return {"models": sorted(models), "gpus_per_pod": counts, "pods": len(per_pod)}


def draft(workspace: Path, pool_id: str, *, day: Optional[str] = None,
          cluster: Optional[scope.Cluster] = None, so_far: bool = False) -> dict[str, Any]:
    """Write the draft and return {"path", "inferred": [...], "owner": [...]}.

    `so_far`: from the newest "so far" capture (`ascender record so-far`),
    beside its onboarding draft in the workspace's
    rules/drafts/onboard-<pool>-<day>-so-far/.
    Requests per second are then over the hours the capture holds."""
    real = Path(workspace).resolve()
    capture = None
    if so_far:
        from ascender.recorder import so_far as sf
        try:
            workspace, capture = sf.need(workspace)
        except sf.SoFarError as exc:
            raise CostDraftError(str(exc)) from None
        day = capture["day"]
    ws = Path(workspace).resolve()
    cluster = cluster or scope.load_cluster(ws / "cluster.yaml")
    if pool_id not in cluster.pool_ids():
        raise CostDraftError(f"pool {pool_id!r} is not in cluster.yaml")
    pool = cluster.pool(pool_id)
    days = discover.stored_days(ws, upto=day, need="replies/replies.jsonl")
    if not days:
        raise CostDraftError("no stored snapshot with saved replies")
    day = day or days[-1]
    snap = ws / "snapshots" / day
    ns = pool.namespace
    inferred: list[str] = []
    owner: list[str] = []
    src = f"snapshots/{day}/replies/replies.jsonl"

    # requests per second: the shared traffic question, the pool's namespace.
    # A namespace other pools share, or one that may hold an InferencePool
    # the owner did not pick (the pool declares a server_label), holds other
    # routers too: only the rows of the pool's own EPPs (by their app label)
    # are its requests.
    shared = cluster.narrows_by_label(pool_id)
    own_epps = {e.name for e in cluster.epps if e.pool == pool_id}
    req = None
    hours = ((capture.get("hours") or {}).get(pool_id) if capture else None) or 24
    traffic_label, traffic_reply = discover.traffic_reply(snap)
    rows = _rows(traffic_reply)
    if rows is not None:
        vals = [v for lab, v in rows if (lab.get("namespace") or "") == ns
                and (not shared or lab.get(traffic.EPP_LABEL) in own_epps)]
        if vals and all(v is not None for v in vals):
            req = round(sum(vals) / (hours * 3600.0), 3)
    # servers (with the pool's server label, as onboarding counts them) and EPP pods
    servers = discover.servers_counted(snap, pool)
    epp_pods = None
    rows = _rows(discover._reply(snap, traffic.EPP_POOL_FALLBACK_QUERY))
    if rows is not None:
        # By InferencePool name when the pool declares one. A pool that
        # declares none and shares its namespace takes only its own EPPs'
        # pods (by their app label): never the other pools'. With no
        # declared EPP either, its count is not known.
        pods = {lab.get("pod") for lab, _v in rows
                if (lab.get("namespace") or "") == ns and lab.get("pod")
                and (lab.get("name") in pool.inference_pools if pool.inference_pools
                     else not shared or lab.get(traffic.EPP_LABEL) in own_epps)}
        epp_pods = len(pods) if pods else None
    gpu = _gpu_facts(snap, ns, discover.own_pods(snap, cluster, pool_id)) if day in discover.pool_days(ws, ns, upto=day) else None

    fleet: dict[str, Any] = {}
    if gpu and len(gpu["models"]) == 1:
        fleet["gpu_model"] = gpu["models"][0]
        inferred.append(f"fleet.gpu_model {gpu['models'][0]!r}: DCGM modelName in "
                        f"snapshots/{day}/series")
    elif pool.gpu_type:
        fleet["gpu_model"] = pool.gpu_type
        inferred.append(f"fleet.gpu_model {pool.gpu_type!r}: cluster.yaml gpu_type")
    else:
        fleet["gpu_model"] = None
        owner.append("fleet.gpu_model: the GPU type (DCGM's modelName); recorded raw data "
                     "shows it once the pool's DCGM series are stored, or put gpu_type in "
                     "cluster.yaml")
    if gpu and len(gpu["gpus_per_pod"]) == 1 and gpu["gpus_per_pod"][0]:
        fleet["gpus_per_pod"] = gpu["gpus_per_pod"][0]
        inferred.append(f"fleet.gpus_per_pod {gpu['gpus_per_pod'][0]}: DCGM series per pod")
    else:
        fleet["gpus_per_pod"] = None
        owner.append("fleet.gpus_per_pod: GPUs per server pod (the raw DCGM data shows it "
                     "once stored; headroom also re-measures it each run)")
    fleet["servers"] = servers
    fleet["epp_pods"] = epp_pods
    if servers is not None:
        inferred.append(f"fleet.servers {servers}: vllm_servers.by_pool_label in {src}")
    if epp_pods is not None:
        inferred.append(f"fleet.epp_pods {epp_pods}: epp_pool.ready_endpoints in {src}")
    for role, n in (pool.expected_pods or {}).items():
        fleet[f"{role}_pods"] = n
    if not pool.expected_pods:
        owner.append("fleet roles: prefill/decode pod counts, or say it is one aggregated "
                     "role (cluster.yaml expected_pods)")
    fleet.update(provenance=f"Worked out by `ascender rules cost-draft` from {src}.",
                 verified_on=day, tier="measured")

    tr: dict[str, Any] = {"requests_per_second": req,
                          "generated_tokens_per_second": None, "ttft_p50_seconds": None,
                          "ttft_p99_seconds": None, "tpot_p50_ms": None,
                          "provenance": f"requests_per_second: {traffic_label} "
                                        f"in {src}"
                                        + ((f", the pool's own EPPs ({', '.join(sorted(own_epps))})"
                                            if own_epps else ", no declared EPPs")
                                           if shared else "")
                                        + f", over {hours * 3600:,.0f} s. The rest: from raw data "
                                        "once stored (rate context only).",
                          "verified_on": day, "tier": "measured"}
    if req is not None:
        inferred.append(f"traffic.requests_per_second {req}: {traffic_label}")

    owner += [
        "cost.usd_per_gpu_hour: the price of one GPU-hour of this pool's GPU type. Until "
        "then the pool is tokens_only",
        "throughput.prefill_tokens_per_gpu_second: prefill tokens per GPU-second for this "
        "model and GPU (a literature figure or a benchmark; not measurable without "
        "inference requests)",
        "throughput.decode_tokens_per_gpu_second: worked out from generated tokens over "
        "decode GPUs once raw data is stored; confirm it",
        "pinned_config.values (engine_ttl, enable_mfu_metrics, kv_cache_metrics_sample, "
        "latency_predictor_enabled): kubectl cannot read them (Forbidden); give each, with "
        "the date it was checked (its verified_on)",
    ]
    doc = {
        "schema_version": 1,
        "cluster": ns,
        "fleet": fleet,
        "traffic": tr,
        "throughput": {"prefill_tokens_per_gpu_second": None, "weakest_link": True,
                       "tier": "speculative",
                       "OWNER": "prefill tokens per GPU-second for this model and GPU",
                       "decode_tokens_per_gpu_second": None,
                       "decode_OWNER": "generated tok/s over decode GPUs, from raw data"},
        "cost": {"usd_per_gpu_hour": None, "weakest_link": True, "tier": "speculative",
                 "OWNER": "this pool's GPU-hour price"},
        "prefix_placement": {
            "filtered_inflation_haircut": _entry("prefix_placement.filtered_inflation_haircut"),
            "tier": "speculative", "provenance": ENTRY_PROVENANCE},
        "prefill_kv_imbalance": {
            "saturation_gate_max_util": _entry("prefill_kv_imbalance.saturation_gate_max_util"),
            "pool_saturation_gate_max": _entry("prefill_kv_imbalance.pool_saturation_gate_max"),
            "tier": "modeled", "provenance": ENTRY_PROVENANCE},
        "request_waste": {
            "wasted_prefill_fraction": _entry("request_waste.wasted_prefill_fraction"),
            "tier": "speculative", "provenance": ENTRY_PROVENANCE},
        "nixl_expiry": {
            "reprefills_per_expiry": _entry("nixl_expiry.reprefills_per_expiry"),
            "tier": "speculative", "provenance": ENTRY_PROVENANCE},
        "pinned_config": {"stale_after_days": TOOL_SETTINGS["pinned_config.stale_after_days"],
                          "stale_after_days_provenance": SETTINGS_PROVENANCE,
                          "values": {
            k: {**_owner("kubectl cannot read it; give the value, and in verified_on the "
                         "date it was checked"), "verified_on": None}
            for k in ("engine_ttl", "enable_mfu_metrics", "kv_cache_metrics_sample",
                      "latency_predictor_enabled")}},
        "windows": {"window_hours": TOOL_SETTINGS["windows.window_hours"],
                    "epoch_utc": "1970-01-01T00:00:00Z",
                    "lookback_hours": TOOL_SETTINGS["windows.lookback_hours"],
                    "guard_window_days": TOOL_SETTINGS["windows.guard_window_days"],
                    "absent_window_hours": TOOL_SETTINGS["windows.absent_window_hours"],
                    "provenance": SETTINGS_PROVENANCE, "tier": "modeled"},
        "output": {"default_mode": "tokens_only",
                   "why": "no price is supplied yet, so no dollar figure"},
    }
    inferred.append("windows.* and pinned_config.stale_after_days: headroom's standard "
                    "settings (" + ", ".join(f"{k.split('.')[-1]} {v}"
                                             for k, v in TOOL_SETTINGS.items())
                    + "); change one with --set if this pool needs another")
    inferred.append("the judgment constants and HL-002's gate levels: headroom's standard "
                    "settings (" + ", ".join(f"{k} {v['standard']:g}"
                                             for k, v in ENTRY_SETTINGS.items())
                    + "); change one with --set if this pool needs another")
    text = (f"# DRAFT cost model for pool {pool_id} (namespace {ns}), from {src}.\n"
            "# Not in use. Give each null you can (each says OWNER: what to give; one left\n"
            "# empty only leaves out what needs it), then put it in use as\n"
            f"# cost-models/{pool_id}.yaml. Values here were worked out from stored data or\n"
            "# are headroom's standard settings; nothing was borrowed from another pool and\n"
            "# no number was guessed.\n"
            + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True))
    label = day + ("-so-far" if capture else "")
    # A so-far one goes straight to the workspace's rules/drafts/, never
    # through the scratch workspace's rules/ link, so the path printed is the
    # path written (issue #4).
    path = (real if capture else ws) / DRAFTS / f"onboard-{pool_id}-{label}" / "cost-model.yaml"
    files.atomic_write_text(path, text)
    return {"schema": SCHEMA, "pool_id": pool_id, "day": day, "path": str(path),
            "inferred": inferred, "owner": owner}

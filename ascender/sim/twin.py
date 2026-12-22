"""The pool twin: the BLIS copy of one pool, built from one saved day (#209).

    ascender sim twin --case ID --day D

writes `twin/` in the finding's study folder (its run folder):

  scenario.yaml  BLIS's Scenario and Deployment. The pool's servers and
                 their roles come from the saved pod specs and the pool's
                 members (collect/infer.membership). Each server's vLLM
                 settings come from its container args (vllm_args.py): only
                 the fields BLIS's field list (`blis fields`, saved by
                 `ascender sim facts`) writes in the `engine:` block or the
                 pool's `parallel:` block are kept. The model comes from
                 the args (`vllm serve MODEL`, `--model`; else cluster.yaml
                 `model`) through `blis catalog resolve --model`. A model
                 the catalog does not know by that name is tried again by
                 the repo name its local path holds (`/models/org/name`,
                 a Hugging Face cache's `models--org--name`), then by the
                 name alone, each also in lowercase (#252). The chip
                 from cluster.yaml `gpu_type` through `blis catalog resolve
                 --chip`; a GPU product name the catalog does not know
                 (`NVIDIA-H100-80GB-HBM3`) is tried again without the
                 vendor and by its shorter leading parts (`h100`). GPUs per node come from the chip's catalog
                 packaging, otherwise from the parallel widths (one server's
                 GPUs). The scenario names its router file.
  router.yaml    the EPP's config text, as it was saved (the ConfigMap key
                 behind its `--config-file`, rules/producers._config_of).
  flags.json     the run flags: the instance counts (`--num-instances`, and
                 `--prefill-instances` and `--decode-instances` for a
                 prefill/decode pool) and the vLLM settings BLIS takes as
                 run flags (`--api-server-count`).
  twin.json      every value with the saved file it came from, every arg
                 left out and why (not modelled, unknown, redacted, no
                 place in BLIS, or KV offload, which waits for open question
                 5 on issue #209), the BLIS pin, and `blis run --check`'s
                 answer.

The same folder holds the day's traffic (`traffic.yaml`, `traffic.json`),
which `ascender sim traffic` writes (ascender/sim/traffic.py). A rebuild
keeps traffic built for the same day and drops traffic built for another
day; twin.json's notes say which.

The config is the one saved on the day, else the newest saved before it
(flow_control.config_days). It is the config live on the problem's day,
not today's.

Then `blis run --check` runs on the twin. A refusal stops there, with
BLIS's own message (kept in twin.json too). When the check itself could not
run (the binary did not start or timed out, printed no check document, or
BLIS exited 2, "could not run"), the twin is `not-checked`, never
`refused`: a setup gap is never "BLIS can't model it".

**Roles.** A server's role is its pod's role label (cluster.yaml
`role_label`). Servers labelled `prefill` and `decode` make a
prefill/decode twin; servers with neither label a colocated one. When every
server is labelled `decode`, there is no prefill server, and the EPP config
has one scheduling profile, the pool has no prefill/decode split (llm-d's
usual layout with only a decode Deployment): the twin is colocated, as
rules/producers.py reads such a pool. Any other mix stops, with why. So
does a pod that runs more than one vLLM server (two vLLM containers, or a
shell script that starts two): the twin counts one server per pod. And so
does a parallel width (`--tensor-parallel-size $TP`) whose value the saved
spec does not resolve: it is never taken as vLLM's default.

**What Ascender can't tell, it asks.** No model, a model BLIS's catalog
does not have, no `gpu_type`, a chip the catalog does not have, or no
fabric for a twin of more than one node: Ascender stops and asks the owner
one question, as a blind spot of the finding (`twin:model`, `twin:chip`,
`twin:fabric`; the owner answers with `ascender case supply`). It never
guesses. The chip question lists what the saved pod specs say about the
GPU (node selector, node, image, GPUs asked for) and the GPU model the
day's saved DCGM series name for its servers, so the owner can confirm a
name instead of looking it up. The owner's answer is a name from BLIS's
catalog, and the next run uses it.

**KV offload.** No Deployment offload block is written yet: the offload
args are listed in twin.json as left out, until the owner answers open
question 5 on issue #209.

Reads saved data only. Runs only the pinned BLIS binary (`catalog resolve`
and `run --check`, each one process, waited for). Needs no go. After the
owner moved the BLIS pin, it refuses until `ascender sim recheck` has run
and the owner said yes to it (ascender/sim/recheck.py).
"""
from __future__ import annotations

import json
import math
import re
import shutil
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

import yaml

from ascender import ledger
from ascender.sim import facts as F, vllm_args as A

SCHEMA = "pool-twin/1"
TWIN_DIR = "twin"
SCENARIO, ROUTER, FLAGS, RECORD = "scenario.yaml", "router.yaml", "flags.json", "twin.json"
#: The owner's answers, as the finding's supplied facts.
FACT_KEYS = {"model": "twin:model", "chip": "twin:chip", "fabric": "twin:fabric"}
OFFLOAD_REASON = "waits for open question 5 on issue #209"
#: Why an arg was left out.
NOT_MODELLED, UNKNOWN, REDACTED, NO_PLACE = ("not modelled", "unknown", "redacted",
                                             "no place in BLIS")
#: The roles in the order the Deployment lists its pools.
ROLES = ("prefill", "decode", "colocated")
#: Where BLIS takes a field (`write_as.in`) -> the part of the twin.
KEPT = ("engine", "pool.parallel", "flag")
PARALLEL_DEFAULTS = {"tp": 1, "pp": 1, "dp": 1, "enable_expert_parallel": False}


class TwinError(Exception):
    """The twin can't be built; the message says why."""


class Unfit(TwinError):
    """The pool, as its config was saved for the day, can't be made into a
    BLIS twin, and trying again will not change that (servers that
    disagree, a layout BLIS has no place for, a fact the owner said nobody
    can tell). Not a missing input that may come later: the reason is the
    round's answer (cases/exits.twin_failed), never a stuck step. build()
    records it in the study (UNFIT)."""


#: A box that can't represent the pool, recorded in the finding's study:
#: {"schema", "case_id", "box" (twin | traffic | check), "day", "why", "at",
#: "by"}; a check's also has "inputs" and "binary_sha256" (check.note_unfit).
UNFIT, UNFIT_SCHEMA = "twin-unfit.json", "pool-twin-unfit/1"


def read_unfit(study: Optional[Path]) -> Optional[dict[str, Any]]:
    """The study's record of a box that can't represent the pool, or None."""
    if study is None:
        return None
    try:
        doc = json.loads((Path(study) / UNFIT).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) and doc.get("schema") == UNFIT_SCHEMA else None


def note_unfit(ws: Path, case_id: str, box: str, day: str, why: str, *, by: str,
               **extra: Any) -> None:
    """Record that `box` (twin, traffic or check) can't represent the
    finding's pool on `day`, in its study (`extra`: more fields, such as the
    check's inputs). Never raises: the error itself is the outcome."""
    from ascender.cases import store
    try:
        case = store.LocalWorkQueue(Path(ws)).get(case_id)
        study = study_of(ws, case)
        if study is None or not study.is_dir():
            return
        doc = {**extra, "schema": UNFIT_SCHEMA, "case_id": case["case_id"], "box": box,
               "day": day, "why": why, "at": ledger.now_text(), "by": by}
        (study / UNFIT).write_text(json.dumps(doc, indent=1) + "\n", encoding="utf-8")
    except Exception:          # noqa: BLE001 - recording never changes the outcome
        return


def clear_unfit(study: Path, box: str) -> None:
    """Drop the study's record for `box` once that box was built."""
    doc = read_unfit(study)
    if doc is not None and doc.get("box") == box:
        try:
            (Path(study) / UNFIT).unlink()
        except OSError:
            pass


# --------------------------------------------------------------------------- #
# Where the twin is
# --------------------------------------------------------------------------- #


def twin_dir(study: Path) -> Path:
    return Path(study) / TWIN_DIR


def found(study: Optional[Path]) -> Optional[Path]:
    """The study's twin folder when it holds a scenario, else None."""
    if study is None:
        return None
    t = twin_dir(study)
    return t if (t / SCENARIO).is_file() else None


def study_of(ws: Path, case: Mapping[str, Any]) -> Optional[Path]:
    """The finding's study folder (the one its plan is in, else its one
    study; cases/exits.study_row), or None."""
    from ascender.cases import exits
    row = exits.study_row(case)
    return Path(ws) / str(row["path"]) if row and row.get("path") else None


def for_case(ws: Path, case: Mapping[str, Any]) -> Optional[Path]:
    """The finding's pool twin, when one was built in its study."""
    return found(study_of(ws, case))


def built_for(twin: Optional[Path]) -> Optional[str]:
    """The day the twin was built for (twin.json's `day`), or None."""
    if twin is None:
        return None
    try:
        doc = json.loads((Path(twin) / RECORD).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return str(doc["day"]) if isinstance(doc, Mapping) and doc.get("day") else None


def of_day(study: Optional[Path], day: Optional[str]) -> Optional[Path]:
    """The study's twin when it was built for `day`, else None. A twin of
    another day (built before a re-baseline) says nothing about this one
    (plan decision 3). With no day, any twin."""
    t = found(study)
    if t is None or not day:
        return t
    return t if built_for(t) == str(day) else None


def for_problem_day(ws: Path, case: Mapping[str, Any]) -> Optional[Path]:
    """The finding's pool twin when it was built for the finding's problem
    day (its baseline snapshot), else None."""
    return of_day(study_of(ws, case), (case.get("baseline") or {}).get("snapshot_id"))


# --------------------------------------------------------------------------- #
# BLIS's catalog
# --------------------------------------------------------------------------- #


def resolve(binary: Path, kind: str, name: str) -> dict[str, Any]:
    """`blis catalog resolve --<kind> NAME` (facts.catalog_resolve)."""
    try:
        return F.catalog_resolve(binary, kind, name)
    except F.FactsError as e:
        raise TwinError(str(e)) from None


# --------------------------------------------------------------------------- #
# The saved config
# --------------------------------------------------------------------------- #


def config_day(ws: Path, namespace: str, day: str) -> str:
    """The saved day whose config stands for `day`: the day, else the newest
    saved before it with the pods, Deployments and ConfigMaps."""
    from ascender import flow_control
    for d in flow_control.config_days(ws, namespace, day):
        if d <= day and (Path(ws) / "snapshots" / d / "cluster-config" / namespace
                         / "pods.json").is_file():
            return d
    raise TwinError(f"no saved day on or before {day} has the config of {namespace} "
                    f"(snapshots/<day>/cluster-config/{namespace}/ pods.json, deployments.json "
                    "and configmaps.json)")


def router_config(ws: Path, cluster: Any, pool_id: str, day: str, folder: Path
                  ) -> tuple[str, str, list[str]]:
    """(the EPP config text, where it came from, the EPPs) for the pool's EPPs
    in use that day (the snapshot's record, else cluster.yaml's active EPPs).
    Every EPP must have the same config."""
    from ascender import flow_control
    from ascender.rules import discover
    snap = Path(ws) / "snapshots" / day
    epps = discover.epps_in_use(snap, pool_id) or [e.name for e in cluster.active_epps(pool_id)]
    if not epps:
        raise TwinError(f"no EPP is in use for pool {pool_id} on {day}, and cluster.yaml names "
                        "no active EPP, so the twin has no router config")
    got: dict[str, tuple[str, str]] = {}
    whys = []
    for epp in sorted(epps):
        r = flow_control._epp_config(folder, epp, [])
        if r.get("text") is None:
            whys.append(f"{epp}: {r.get('why')}")
        else:
            got[epp] = (r["text"], r["where"])
    if not got:
        raise TwinError("no EPP config of the pool could be read: " + "; ".join(whys))
    if whys:
        raise TwinError("the config of some EPPs of the pool could not be read ("
                        + "; ".join(whys) + "), so which router config the twin takes "
                        "can't be told")
    texts = {t for t, _w in got.values()}
    if len(texts) > 1:
        raise Unfit(f"the pool's EPPs ({', '.join(sorted(got))}) have different configs; "
                        "a twin takes one router config")
    text, where = next(iter(got.values()))
    return text, where, sorted(got)


def _role(pod: Mapping[str, Any], pool: Any, epp_names: Sequence[str]) -> tuple[str, str]:
    """(the twin's role, the pod's role label value)."""
    from ascender.collect import infer
    comp = infer.component_of(pod, pool, epp_names)
    if comp in ("prefill", "decode", "epp"):
        return comp, comp
    return "colocated", comp


def profiles(text: str) -> Optional[int]:
    """How many scheduling profiles an EPP config has (None: not YAML)."""
    try:
        cfg = yaml.safe_load(text) or {}
    except yaml.YAMLError:
        return None
    return len(cfg.get("schedulingProfiles") or []) if isinstance(cfg, Mapping) else None


def selected_pods(pods: Mapping[str, Any], cluster: Any, pool: Any,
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
    from ascender import cluster_discover as CD
    from ascender.collect import infer
    if (pool.server_label is not None or not cluster.shares_namespace(pool.id)
            or not pool.inference_pools or not inference_pools):
        return [], None
    entries = [CD.pool_entry(o) for o in infer.items(inference_pools)]
    mine = [e for e in entries if e["name"] in pool.inference_pools and e["selector"]]
    theirs = [e["selector"] for e in entries
              if e["name"] not in pool.inference_pools and e["selector"]]
    if not mine:
        return [], None

    def picks(labels: Mapping[str, Any], sel: Mapping[str, str]) -> bool:
        return all(str(labels.get(k)) == v for k, v in sel.items())
    names = []
    for p in infer.items(pods):
        labels = (p.get("metadata") or {}).get("labels") or {}
        if (any(picks(labels, e["selector"]) for e in mine)
                and not any(picks(labels, s) for s in theirs)):
            names.append(str((p.get("metadata") or {}).get("name")))
    words = "; ".join(f"InferencePool {e['name']}: "
                      + ", ".join(f"{k}={v}" for k, v in sorted(e["selector"].items()))
                      for e in mine)
    return sorted(names), words


def servers(pods: Mapping[str, Any], cluster: Any, pool: Any, src: str, *,
            one_profile: bool = False,
            inference_pools: Optional[Mapping[str, Any]] = None
            ) -> tuple[dict[str, dict[str, Any]], list[str]]:
    """{role: {"pods", "container", "parsed"}} for the pool's running vLLM
    servers, and notes. The servers of one role must run the same command
    line. `one_profile`: the EPP config has one scheduling profile, so a
    pool whose servers are all labelled decode has no prefill/decode
    split. `inference_pools`: the day's saved InferencePools of the
    namespace; a pool that shares its namespace and declares no
    server_label takes the pods its own InferencePool selects
    (`selected_pods`)."""
    from ascender.collect import infer
    members = next((m["value"] for m in infer.membership(pods, cluster, pool.namespace)
                    if m["pool"] == pool.id), [])
    by_name = {str((p.get("metadata") or {}).get("name")): p for p in infer.items(pods)}
    epp_names = [e.name for e in cluster.epps]
    notes: list[str] = []
    if not members:
        members, words = selected_pods(pods, cluster, pool, inference_pools)
        if members:
            notes.append(f"pool {pool.id} shares namespace {pool.namespace} and declares no "
                         f"server_label, so its servers are the pods its own InferencePool "
                         f"selects ({words}). Setting server_label in cluster.yaml lets every "
                         "check tell its pods apart the same way")
    roles: dict[str, dict[str, Any]] = {}
    for name in sorted(members):
        pod = by_name.get(name) or {}
        phase = (pod.get("status") or {}).get("phase")
        if phase not in (None, "Running"):
            notes.append(f"pod {name} was {phase}, not running: not counted")
            continue
        role, label = _role(pod, pool, epp_names)
        if role == "epp":
            continue
        cs = [c for c in (pod.get("spec") or {}).get("containers") or [] if A.is_vllm(c)]
        if not cs:
            notes.append(f"pod {name} runs no vLLM server (no `vllm serve` in a container's "
                         "command or args): not counted")
            continue
        runs = [c.get("name") for c in cs for _cmd in A.vllm_commands(c)]
        if len(runs) > 1:
            raise Unfit(f"pod {name} runs {len(runs)} vLLM servers (containers "
                            f"{', '.join(sorted({str(x) for x in runs}))}, in {src}); the "
                            "twin counts one server per pod, so it can't tell how many "
                            "servers the pool has or which settings they run")
        parsed = A.parse(A.argv_of(cs[0]))
        r = roles.setdefault(role, {"pods": [], "container": cs[0].get("name"),
                                    "parsed": parsed, "role_label": label})
        if _same(parsed) != _same(r["parsed"]):
            raise Unfit(f"the {role} servers do not all run the same vLLM command line "
                            f"(pod {r['pods'][0]} and pod {name} differ, in {src}); a twin "
                            "pool runs one set of settings")
        r["pods"].append(name)
    if not roles:
        why = f"no running vLLM server of pool {pool.id} is in {src}"
        if not members and pool.server_label is None and cluster.shares_namespace(pool.id):
            why += (f": pool {pool.id} shares namespace {pool.namespace} with other pools and "
                    "declares no server_label, and no saved InferencePool of it selects its "
                    "pods. Set server_label in cluster.yaml to the label its InferencePool "
                    "selects on")
        raise TwinError(why)
    if "colocated" in roles and len(roles) > 1:
        raise Unfit(f"pool {pool.id} has servers with a prefill or decode role and servers "
                        f"with neither ({', '.join(sorted(roles))}); Ascender can't tell which "
                        "layout the twin takes")
    if set(roles) == {"decode"} and one_profile:
        roles = {"colocated": roles["decode"]}
        notes.append(f"every server of pool {pool.id} is labelled decode and the EPP config has "
                     "one scheduling profile, so the pool has no prefill/decode split: the twin "
                     "is colocated")
    if set(roles) in ({"prefill"}, {"decode"}):
        raise Unfit(f"pool {pool.id} has only {next(iter(roles))} servers, and the EPP "
                        "config does not have one scheduling profile; a prefill/decode twin "
                        "needs both prefill and decode servers")
    return roles, notes


def _same(parsed: Mapping[str, Any]) -> str:
    return json.dumps([parsed.get("model"), [{k: a.get(k) for k in ("name", "value", "values",
                                                                     "redacted")}
                                             for a in parsed.get("args") or []]],
                      sort_keys=True, default=str)


# --------------------------------------------------------------------------- #
# The args -> the twin's settings
# --------------------------------------------------------------------------- #


def _field_index(facts: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    return {str(f.get("name")).lower(): dict(f) for f in facts.get("fields") or []
            if isinstance(f, Mapping) and f.get("source", "config") == "config"}


def _set_path(block: dict[str, Any], path: str, value: Any) -> None:
    keys = str(path).split(".")
    for k in keys[:-1]:
        nxt = block.get(k)
        if not isinstance(nxt, dict):
            nxt = block[k] = {}
        block = nxt
    block[keys[-1]] = value


def _pieces(arg: Mapping[str, Any], idx: Mapping[str, Any]) -> list[tuple[str, Any]]:
    """The field names and values one arg sets: the arg's own name when the
    field list has it, else each key of a JSON value as a dotted name."""
    name, value = str(arg["name"]), arg.get("value")
    if name in idx or not isinstance(value, Mapping):
        return [(name, value)]
    return A.flatten(name, value)


def settings(role: str, parsed: Mapping[str, Any], facts: Mapping[str, Any], *,
             src: str, pod: str, container: str, pd: bool) -> dict[str, Any]:
    """One role's settings: {"engine", "parallel", "flags", "connector",
    "values", "left_out", "warnings"}."""
    from ascender.sim import fields as FD
    idx = _field_index(facts)
    engine: dict[str, Any] = {}
    parallel: dict[str, Any] = {}
    flags: dict[str, Any] = {}
    values: list[dict[str, Any]] = []
    left: list[dict[str, Any]] = []
    warnings: list[str] = []
    connector = None
    where = f"{src}: pod {pod}, container {container}"

    def leave(arg: Mapping[str, Any], field: Optional[str], reason: str, why: str,
              value: Any = None, has_value: bool = False) -> None:
        """One arg (or one key of its JSON value) left out. The row holds
        that piece's value, never a redacted one."""
        row = {"role": role, "arg": arg["flag"], "field": field, "reason": reason, "why": why}
        if reason != REDACTED:
            if has_value:
                row["value"] = value
            elif "value" in arg:
                row["value"] = arg["value"]
        left.append(row)

    for arg in parsed.get("args") or []:
        if arg.get("redacted"):
            leave(arg, arg["name"], REDACTED, "its value looks secret or was redacted, so it "
                                              "is never kept")
            continue
        if arg.get("unknown_value"):
            f = idx.get(str(arg["name"]).lower()) or {}
            if (f.get("write_as") or {}).get("in") == "pool.parallel":
                raise Unfit(f"the {role} servers' {arg['flag']} is {arg.get('value')!r} "
                                f"({where}), which the saved spec does not resolve; the twin "
                                "can't tell how many GPUs a server uses")
            leave(arg, arg["name"], UNKNOWN, "its value is a Kubernetes variable ($(NAME)), or "
                                             "one the shell fills in ($NAME, ${NAME}), that "
                                             "the saved spec does not resolve")
            continue
        for k in arg.get("redacted_keys") or []:
            leave(arg, f"{arg['name']}.{k}", REDACTED, "this key of its JSON value looks "
                                                        "secret or was redacted, so it is "
                                                        "never kept")
        note = []
        if arg.get("times", 1) > 1:
            note.append(f"given {arg['times']} times; the last one is used, as vLLM's parser "
                        "does")
        if arg.get("note"):
            note.append(str(arg["note"]))
        for fname, value in _pieces(arg, idx):
            f = idx.get(fname.lower())
            if pd and fname == "kv_transfer_config.kv_connector":
                connector = value
                values.append({"role": role, "what": "pd_transfer.connector", "value": value,
                               "from": f"{where}, arg {arg['flag']}", "note": "; ".join(note)
                               or None})
                continue
            if FD.is_kv_offload(fname):
                leave(arg, fname, OFFLOAD_REASON,
                      "BLIS models KV offload from the Deployment's offload block, not from "
                      "vLLM's own field; whether the twin writes that block waits for the owner",
                      value, True)
                continue
            if f is None:
                leave(arg, fname, UNKNOWN, "BLIS's field list has no vLLM setting of this name",
                      value, True)
                continue
            w = f.get("write_as") or {}
            if f.get("status") == "not_modelled":
                ev = (f.get("evidence") or {}).get("issue")
                leave(arg, fname, NOT_MODELLED, "BLIS does not model it"
                      + (f" (BLIS issue {ev})" if ev else ""), value, True)
                continue
            if w.get("in") not in KEPT:
                leave(arg, fname, NO_PLACE, FD.where_words(w), value, True)
                continue
            if w["in"] == "engine":
                _set_path(engine, w["path"], value)
                what = f"engine.{w['path']}"
            elif w["in"] == "pool.parallel":
                parallel[w["path"]] = value
                what = f"parallel.{w['path']}"
            else:
                flags[str(w["path"])] = value
                what = f"flag {w['path']}"
            values.append({"role": role, "what": what, "value": value,
                           "from": f"{where}, arg {arg['flag']}", "status": f.get("status"),
                           "note": "; ".join(note) or None})
            warn = FD.outside_tested(value, f.get("value_classes"))
            if warn:
                warnings.append(f"{role} {fname}: {warn}")
    for k, v in PARALLEL_DEFAULTS.items():
        if k not in parallel:
            parallel[k] = v
            values.append({"role": role, "what": f"parallel.{k}", "value": v,
                           "from": "vLLM's default (the args do not give it)"})
    return {"engine": engine, "parallel": parallel, "flags": flags, "connector": connector,
            "values": values, "left_out": left, "warnings": warnings}


def width(parallel: Mapping[str, Any]) -> int:
    """GPUs one server uses: tp x pp x dp x pcp."""
    n = 1
    for k in ("tp", "pp", "dp", "pcp"):
        try:
            n *= max(int(parallel.get(k) or 1), 1)
        except (TypeError, ValueError):
            raise Unfit(f"parallel.{k} is {parallel.get(k)!r}, not a whole number") from None
    return n


def nodes_for(count: int, w: int, gpn: int) -> int:
    if w <= gpn:
        return math.ceil(count / (gpn // w))
    return count * math.ceil(w / gpn)


# --------------------------------------------------------------------------- #
# Facts only the owner can give
# --------------------------------------------------------------------------- #


def supplied(case: Mapping[str, Any], what: str) -> Optional[dict[str, Any]]:
    """The owner's latest answer for a twin fact, or None."""
    key = FACT_KEYS[what]
    for f in reversed(case.get("supplied_facts") or []):
        if f.get("key") == key:
            return dict(f)
    return None


class Ask(Exception):
    """Ascender can't tell a fact the twin needs: ask the owner."""

    def __init__(self, what: str, question: str) -> None:
        super().__init__(question)
        self.what, self.question = what, question


def _owner_gave(case: Mapping[str, Any], what: str) -> Optional[str]:
    f = supplied(case, what)
    if f is None:
        return None
    if f.get("choice") != "supply" or not f.get("value"):
        raise Unfit(f"the owner said nobody can tell the twin's {what} "
                        f"({FACT_KEYS[what]}), so the twin can't be built")
    return str(f["value"]).strip()


_HF_CACHE = re.compile(r"^models--([^/]+?)--(.+)$")


def model_names(given: str) -> list[str]:
    """Other names to try for a model BLIS's catalog does not know as
    `given`, most exact first (#252). A local path is read for the repo it
    holds: a Hugging Face cache folder `models--org--name` gives `org/name`;
    otherwise its last two parts are `org/name` and its last part is the
    name. Each name is also tried in lowercase (Hugging Face repo names
    ignore case). BLIS's catalog still decides: a name it does not resolve
    is never used."""
    names: list[str] = []
    parts = [p for p in given.replace("\\", "/").split("/") if p and p not in (".", "..", "~")]
    if given.startswith(("/", "./", "../", "~/")) and parts:
        cache = next((m for m in map(_HF_CACHE.match, reversed(parts)) if m), None)
        if cache:
            names.append(f"{cache.group(1)}/{cache.group(2)}")
        else:
            if len(parts) >= 2:
                names.append("/".join(parts[-2:]))
            names.append(parts[-1])
    out: list[str] = []
    for n in [given, *names]:
        for c in (n, n.lower()):
            if c not in out:
                out.append(c)
    return out[1:]


_CHIP_VENDORS = ("nvidia", "tesla")


def chip_names(given: str) -> list[str]:
    """Other names to try for a chip BLIS's catalog does not know as
    `given`, most exact first (#252). cluster.yaml often holds the GPU
    product name from the node label (`NVIDIA-H100-80GB-HBM3`), while the
    catalog knows a short name (`h100`). The name is lowercased, a leading
    vendor word is dropped, and then its leading parts are tried, longest
    first: `h100-80gb-hbm3`, `h100-80gb`, `h100`. BLIS's catalog still
    decides: a name it does not resolve is never used."""
    parts = [p for p in re.split(r"[-_\s]+", given.strip().lower()) if p]
    while parts and parts[0] in _CHIP_VENDORS:
        parts = parts[1:]
    out: list[str] = []
    for c in [given.lower(), *("-".join(parts[:k]) for k in range(len(parts), 0, -1))]:
        if c and c != given and c not in out:
            out.append(c)
    return out


#: Values of one kind chip_clues shows before it says "and N more".
MAX_CLUES = 3


#: The DCGM series whose `modelName` label names a pod's GPU (the cost
#: draft reads the same one, rules/costdraft.py).
DCGM_SERIES = "DCGM_FI_DEV_GPU_UTIL"


def dcgm_models(ws: Path, day: str, namespace: str, pod_names: Sequence[str]) -> list[str]:
    """The GPU models (DCGM's `modelName`) the day's saved GPU series give
    for these pods, sorted. Only rows of the namespace and of one of the
    pods count, so another pool sharing the namespace adds nothing. [] when
    the day saved no such series, or a file of it does not read."""
    import gzip
    import zlib
    want = set(pod_names)
    folder = Path(ws) / "snapshots" / day / "series" / DCGM_SERIES
    models: set[str] = set()
    for f in sorted(folder.glob("*.json.gz")) if folder.is_dir() else []:
        try:
            doc = json.loads(gzip.decompress(f.read_bytes()))
        except (OSError, EOFError, ValueError, zlib.error):
            continue
        body = doc.get("body", doc) if isinstance(doc, dict) else None
        for r in ((body or {}).get("data") or {}).get("result") or []:
            lab = r.get("metric") or {}
            if (lab.get("exported_namespace") == namespace and lab.get("exported_pod") in want
                    and lab.get("modelName")):
                models.add(str(lab["modelName"]))
    return sorted(models)


def chip_clues(binary: Path, pods: Mapping[str, Any], roles: Mapping[str, Mapping[str, Any]],
               src: str, *, metrics: Sequence[str] = (), metrics_src: str = "") -> str:
    """What the saved pod specs of the pool's servers say about their GPU,
    in words, for the question that asks the owner for the chip (#252):
    the node selector `nvidia.com/gpu.product` (with the catalog name it
    resolves to, read as chip_names reads it), the nodes they ran on, the
    vLLM container's image and the GPUs it asks for. Then `metrics`: the
    GPU models the day's saved DCGM series name (dcgm_models, from
    `metrics_src`), with their catalog names. Each value once, at most
    MAX_CLUES of a kind. "" when neither says any of these. Only shown to
    the owner: never used as the chip."""
    from ascender.cluster_discover import gpu_of
    from ascender.collect import infer
    by_name = {str((p.get("metadata") or {}).get("name")): p for p in infer.items(pods)}
    seen: dict[str, list[str]] = {"product": [], "node": [], "image": [], "gpus": []}
    for r in roles.values():
        for name in r["pods"]:
            pod = by_name.get(name) or {}
            spec = pod.get("spec") or {}
            c = next((x for x in spec.get("containers") or []
                      if x.get("name") == r["container"]), {})
            res = c.get("resources") or {}
            gpus = ((res.get("limits") or {}).get("nvidia.com/gpu")
                    or (res.get("requests") or {}).get("nvidia.com/gpu"))
            for k, v in (("product", gpu_of(pod)), ("node", spec.get("nodeName")),
                         ("image", c.get("image")), ("gpus", gpus)):
                if v not in (None, "") and str(v) not in seen[k]:
                    seen[k].append(str(v))

    def some(vals: list[str]) -> str:
        more = len(vals) - MAX_CLUES
        return ", ".join(vals[:MAX_CLUES]) + (f" and {more} more" if more > 0 else "")

    def catalog_name(product: str) -> str:
        known = next((n for n in [product, *chip_names(product)]
                      if resolve(binary, "chip", n).get("identity")), None)
        return f" (BLIS's catalog knows it as {known})" if known else ""

    words = []
    for product in seen["product"][:MAX_CLUES]:
        words.append(f"node selector `nvidia.com/gpu.product` {product}"
                     + catalog_name(product))
    if len(seen["product"]) > MAX_CLUES:
        words.append(f"{len(seen['product']) - MAX_CLUES} more GPU products")
    if seen["node"]:
        words.append(("node " if len(seen["node"]) == 1 else "nodes ") + some(seen["node"]))
    if seen["image"]:
        words.append(("image " if len(seen["image"]) == 1 else "images ")
                     + some(seen["image"]))
    if seen["gpus"]:
        words.append(f"{some(seen['gpus'])} GPUs per server")
    ms = list(metrics)
    named = some([m + catalog_name(m) for m in ms[:MAX_CLUES]] + ms[MAX_CLUES:]) if ms else ""
    if not words and not named:
        return ""
    text = f" The saved pod specs ({src}) may name it: {'; '.join(words)}." if words else ""
    if named:
        text += (f" The GPU metrics saved for the day ({metrics_src}) name its GPU model: "
                 f"{named}.")
    return text + " If one of these is the chip, answer with its name in BLIS's catalog."


def _catalog(binary: Path, case: Mapping[str, Any], what: str, kind: str,
             given: Optional[str], given_from: str,
             clues: Callable[[], str] = lambda: "") -> tuple[dict[str, Any], str, str]:
    """(BLIS's resolve answer, the name, where it came from) for the model or
    chip: the owner's answer first, then `given`. A model given by the
    servers or cluster.yaml that the catalog does not know is tried again
    by the names model_names reads from it, a chip by chip_names. When the
    owner is asked, `clues()` is added to the question (chip_clues)."""
    owner = _owner_gave(case, what)
    name, src = (owner, f"the owner ({FACT_KEYS[what]})") if owner else (given, given_from)
    if not name:
        raise Ask(what, f"The pool twin needs the {what}, and {given_from}. Which name in "
                        f"BLIS's catalog is it? (`blis catalog resolve --{kind} NAME` says "
                        "whether BLIS has it.)" + clues())
    r = resolve(binary, kind, name)
    if r.get("identity"):
        return r, name, src
    tried = [name]
    if not owner:
        for other in (model_names(name) if kind == "model" else chip_names(name)):
            o = resolve(binary, kind, other)
            if o.get("identity"):
                return o, other, f"{src}, read as {other}"
            tried.append(other)
    if owner:
        raise TwinError(f"the {what} you gave ({name}) is not in BLIS's catalog: "
                        f"{r.get('reason')}. Give another with `ascender case supply "
                        f"{case['case_id']} --key {FACT_KEYS[what]} --value NAME --who <your "
                        "name>`")
    also = (f" It also tried {', '.join(tried[1:])}, and found none of them."
            if len(tried) > 1 else "")
    raise Ask(what, f"The pool twin needs the {what}. It is {name} ({src}), and BLIS's "
                    f"catalog says: {r.get('reason')}.{also} Which name in BLIS's catalog is it? "
                    f"If BLIS has no entry for it, answer `unknown`: the twin can't be "
                    "built then." + clues())


def _ask(ws: Path, case_id: str, ask: Ask, *, by: str) -> dict[str, Any]:
    """Write the one question as a blind spot of the finding, once."""
    from ascender.cases import stages, store
    q = store.LocalWorkQueue(ws)
    case = q.get(case_id)
    key = FACT_KEYS[ask.what]
    open_ = [b for b in case.get("blind_spots") or [] if b.get("key") == key
             and not b.get("answered")]
    if open_:
        return {"state": "waits", "item": open_[-1]["item_id"], "key": key,
                "question": open_[-1].get("question")}
    if case.get("status") != "open":
        raise TwinError(f"{ask.question} (the finding is done, so nobody is asked)")
    path, evs = stages.ask_value(
        ws, case, key=key, question=ask.question,
        why="the pool twin is built from the saved config only, and Ascender never guesses a "
            "fact it can't read there", by=by, about_twin=True)
    q.save(case)
    q.add_events(case_id, evs)
    return {"state": "asked", "item": path.stem, "key": key, "question": ask.question}


# --------------------------------------------------------------------------- #
# Build
# --------------------------------------------------------------------------- #


def carry_traffic(old: Path, new: Path, day: str) -> Optional[str]:
    """Keep the traffic `ascender sim traffic` built in the old twin folder
    when it is for the same day (copied into the new one); drop it when it
    is for another day. Words for twin.json's notes, or None."""
    from ascender.sim import traffic as TR
    rec = old / TR.RECORD
    if not rec.is_file() and not (old / TR.TRAFFIC).is_file():
        return None
    try:
        tday = json.loads(rec.read_text(encoding="utf-8")).get("day")
    except (OSError, ValueError, AttributeError):
        tday = None
    if tday == day:
        for name in TR.FILES:
            if (old / name).is_file():
                shutil.copy2(old / name, new / name)
        return f"the traffic built for {day} ({TR.TRAFFIC}) is kept"
    return (f"the traffic built for {tday or 'an unknown day'} was dropped: the twin is now "
            f"for {day}, so build its traffic again (`ascender sim traffic`)")


def _rel(ws: Path, p: Path) -> str:
    try:
        return Path(p).relative_to(Path(ws)).as_posix()
    except ValueError:
        return str(p)


def build(ws: Path, case_id: str, day: str, *, binary: Path, facts: Mapping[str, Any],
          by: str = "ascender sim twin") -> dict[str, Any]:
    """_build, and the study's record of a twin that can't represent the
    pool (UNFIT): written when Unfit is raised, dropped once a twin is
    built."""
    try:
        out = _build(ws, case_id, day, binary=binary, facts=facts, by=by)
    except Unfit as e:
        note_unfit(ws, case_id, "twin", day, str(e), by=by)
        raise
    if out.get("twin"):
        clear_unfit(Path(out["twin"]).parent, "twin")
    return out


def _build(ws: Path, case_id: str, day: str, *, binary: Path, facts: Mapping[str, Any],
           by: str = "ascender sim twin") -> dict[str, Any]:
    """Build the finding's pool twin for `day`. Returns {"state", ...}:

      built        the files are written and `blis run --check` accepts them
      refused      the files are written and BLIS refuses them (exit 1; "why"
                   is BLIS's own message, in twin.json too)
      not-checked  the files are written, but `blis run --check` could not
                   run (it did not start or timed out, printed no check
                   document, or exited 2): a setup gap, never a refusal
      asked    a fact is missing: one question went to the owner ("item")
      waits    that question is still open; nothing new is asked

    Raises TwinError when the twin can't be built (no study, no saved
    config, ...), with why; Unfit when the pool as saved can't be a twin
    (servers that disagree, ...)."""
    from ascender.cases import store
    from ascender.sim import runcheck
    from detectors.core import scope
    ws = Path(ws)
    if not re.match(r"^\d{4}-\d{2}-\d{2}$", str(day)):
        raise TwinError(f"--day {day!r} is not a day (YYYY-MM-DD)")
    try:
        case = store.LocalWorkQueue(ws).get(case_id)
    except (store.CaseError, OSError, ValueError, KeyError) as e:
        raise TwinError(f"finding {case_id}: {e}") from None
    study = study_of(ws, case)
    if study is None or not study.is_dir():
        raise TwinError(f"{case_id} has no study folder to build the twin in (its plan names "
                        "none, or it has more than one): open the finding first")
    bad = F.binary_problems(Path(binary))
    if bad:
        raise TwinError("; ".join(bad))
    from ascender.sim import recheck as RC
    gate = RC.gate(ws)
    if gate["state"] != "ok":
        # After the owner moved the BLIS pin, building a twin (catalog
        # resolve, `blis run --check`) waits for the recheck and their yes.
        raise TwinError(gate["why"])
    try:
        cluster = scope.load_cluster(ws / "cluster.yaml")
        pool = cluster.pool(str(case["pool_id"]))
    except scope.ScopeError as e:
        raise TwinError(str(e)) from None
    cday = config_day(ws, pool.namespace, day)
    folder = ws / "snapshots" / cday / "cluster-config" / pool.namespace
    src = _rel(ws, folder / "pods.json")
    pods = json.loads((folder / "pods.json").read_text(encoding="utf-8"))
    text, where, epps = router_config(ws, cluster, pool.id, day, folder)
    ip_file = folder / "inferencepools.json"
    ips = json.loads(ip_file.read_text(encoding="utf-8")) if ip_file.is_file() else None
    roles, notes = servers(pods, cluster, pool, src, one_profile=profiles(text) == 1,
                           inference_pools=ips)
    if cday != day:
        notes.insert(0, f"no config was saved on {day}; the one saved on {cday} is used")
    pd = "colocated" not in roles
    per: dict[str, dict[str, Any]] = {}
    for role in ROLES:
        if role in roles:
            r = roles[role]
            per[role] = settings(role, r["parsed"], facts, src=src, pod=r["pods"][0],
                                 container=str(r["container"]), pd=pd)
    flag_sets = {json.dumps(s["flags"], sort_keys=True, default=str) for s in per.values()}
    if len(flag_sets) > 1:
        raise Unfit("the roles give different values for settings BLIS takes as run flags ("
                        + "; ".join(f"{r}: {s['flags']}" for r, s in per.items())
                        + "); a run has one value for each")
    connector = None
    if pd:
        conns = {str(s["connector"]) for s in per.values() if s["connector"] is not None}
        if len(conns) != 1:
            raise Unfit("a prefill/decode twin needs the KV connector the servers use "
                            "(kv_transfer_config's kv_connector), and the args give "
                            + (f"{len(conns)}: {', '.join(sorted(conns))}" if conns else "none"))
        connector = conns.pop()
    try:
        models = {(r["parsed"]["model"], r["parsed"]["model_from"]) for r in roles.values()}
        if len({m for m, _f in models}) > 1:
            raise Unfit("the roles serve different models ("
                            + ", ".join(sorted(str(m) for m, _f in models)) + ")")
        arg_model, how = next(iter(models))
        if arg_model:
            m_given, m_from = arg_model, f"the servers' args ({how}, in {src})"
        elif pool.model:
            m_given, m_from = pool.model, "cluster.yaml (`model`; the args name none)"
        else:
            m_given, m_from = None, "neither the servers' args nor cluster.yaml names it"
        model, model_name, model_src = _catalog(binary, case, "model", "model", m_given, m_from)
        chip, chip_name, chip_src = _catalog(
            binary, case, "chip", "chip", pool.gpu_type,
            "cluster.yaml (`gpu_type`)" if pool.gpu_type else
            "cluster.yaml gives the pool no `gpu_type`",
            clues=lambda: chip_clues(
                binary, pods, roles, src,
                metrics=dcgm_models(ws, day, pool.namespace,
                                    [n for r in roles.values() for n in r["pods"]]),
                metrics_src=f"snapshots/{day}/series/{DCGM_SERIES}"))
        pk = chip.get("packaging") or {}
        widths = {r: width(s["parallel"]) for r, s in per.items()}
        gpn = pk.get("gpus_per_node") or max(widths.values())
        layout = {r: {"count": len(roles[r]["pods"]), "width": widths[r],
                      "nodes": nodes_for(len(roles[r]["pods"]), widths[r], int(gpn))}
                  for r in per}
        total = sum(x["nodes"] for x in layout.values())
        fabric = None
        if total > 1:
            fabric = _owner_gave(case, "fabric")
            if not fabric:
                raise Ask("fabric", f"The pool twin has {total} nodes, and BLIS needs the "
                                    "network between nodes (the fabric) for a cluster of more "
                                    "than one node. The saved config does not say it. Which "
                                    "fabric in BLIS's catalog is it (`blis catalog list` lists "
                                    "them)?")
    except Ask as ask:
        return dict(_ask(ws, case_id, ask, by=by), case_id=case_id, day=day)

    name = re.sub(r"[^A-Za-z0-9_.-]+", "-", f"{pool.id}-{day}")
    scenario = {"kind": "Scenario", "name": name,
                "engine": {"kind": (facts.get("engine") or {}).get("kind") or "vllm"},
                "model": model["identity"],
                "coefficients": list(F.COEFFICIENTS) + ([F.FABRIC_SET] if fabric else []),
                "cluster": {"hardware": chip["identity"],
                            **({"fabric": fabric} if fabric else {}), "nodes": total,
                            **({} if pk.get("gpus_per_node") else {"gpus_per_node": int(gpn)})}}
    deployment: dict[str, Any] = {
        "kind": "Deployment", "name": name,
        "pools": [{"role": r, "nodes": layout[r]["nodes"], "parallel": per[r]["parallel"],
                   "engine": per[r]["engine"]} for r in per]}
    if connector:
        deployment["pd_transfer"] = {"connector": connector}
    deployment["router"] = {"endpoint_picker_config": ROUTER}
    flags: dict[str, Any] = {}
    if pd:
        flags["--num-instances"] = sum(x["count"] for x in layout.values())
        flags["--prefill-instances"] = layout["prefill"]["count"]
        flags["--decode-instances"] = layout["decode"]["count"]
    else:
        flags["--num-instances"] = layout["colocated"]["count"]
    flags.update(next(iter(per.values()))["flags"])

    record = {
        "schema": SCHEMA, "case_id": case_id, "pool_id": pool.id, "namespace": pool.namespace,
        "day": day, "config_day": cday, "built_at": ledger.now_text(), "built_by": by,
        "blis": {"ref": facts.get("ref"), "commit": facts.get("commit"),
                 "binary_sha256": facts.get("binary_sha256"), "engine": facts.get("engine")},
        "files": {"scenario": SCENARIO, "router": ROUTER, "flags": FLAGS},
        "model": {"name": model_name, "from": model_src, "identity": model["identity"],
                  "reason": model.get("reason")},
        "chip": {"name": chip_name, "from": chip_src, "identity": chip["identity"],
                 "reason": chip.get("reason"), "packaging": pk},
        "gpus_per_node": {"value": int(gpn),
                          "from": "the chip's catalog packaging" if pk.get("gpus_per_node")
                          else "the parallel widths (one server's GPUs)"},
        "fabric": ({"name": fabric, "from": f"the owner ({FACT_KEYS['fabric']})"}
                   if fabric else None),
        "router": {"file": ROUTER, "from": f"{_rel(ws, folder / 'configmaps.json')}: {where}",
                   "epps": epps},
        "servers": {r: dict(layout[r], pods=roles[r]["pods"], container=roles[r]["container"],
                            role_label=roles[r]["role_label"]) for r in per},
        "flags": flags,
        "values": [v for s in per.values() for v in s["values"]],
        "left_out": [x for s in per.values() for x in s["left_out"]],
        "warnings": [w for s in per.values() for w in s["warnings"]],
        "notes": notes,
        "check": None}

    target = twin_dir(study)
    fresh = target.with_name(TWIN_DIR + ".new")
    if fresh.exists():
        shutil.rmtree(fresh)
    fresh.mkdir(parents=True)
    head = (f"# The pool twin of {pool.id} on {day} (config saved on {cday}), built by "
            "`ascender sim twin`.\n# twin.json says where each value came from and what was "
            "left out.\n")
    (fresh / SCENARIO).write_text(head + yaml.safe_dump_all([scenario, deployment],
                                                           sort_keys=False), encoding="utf-8")
    (fresh / ROUTER).write_text(text, encoding="utf-8")
    (fresh / FLAGS).write_text(json.dumps(flags, indent=1) + "\n", encoding="utf-8")
    note = carry_traffic(target, fresh, day)
    if note:
        notes.append(note)
    if target.exists():
        shutil.rmtree(target)
    fresh.rename(target)
    try:
        check = runcheck.run_check(Path(binary), target, SCENARIO, flags=flags)
    except F.FactsError as e:
        check = {"valid": False, "refusals": [], "warnings": [], "exit": None,
                 "could_not_run": str(e)}
    record["check"] = check
    (target / RECORD).write_text(json.dumps(record, indent=1, default=str) + "\n",
                                 encoding="utf-8")
    out = {"case_id": case_id, "day": day, "twin": str(target), "record": record}
    if check["valid"]:
        return dict(out, state="built")
    if check.get("could_not_run"):
        return dict(out, state="not-checked", why=check["could_not_run"])
    msg = "; ".join(check["refusals"]) or "no message"
    if check["exit"] not in (runcheck.VALID, runcheck.REFUSED):
        return dict(out, state="not-checked",
                    why=f"`blis run --check` could not run (exit {check['exit']}): {msg}")
    return dict(out, state="refused", why=msg if check["refusals"]
                else f"exit {check['exit']}, no message")

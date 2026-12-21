"""Check the prediction after a real change (#209, phase 8).

A finding's `blis` run predicts what one change would do to every goal of
its pool (compare.json, ascender/sim/run.py). This module keeps that
prediction at the verdict, and checks it against the cluster once the
change is live. It needs no BLIS run: it reads saved data only, so it
needs no go.

**At the verdict** (stages.verdict, `keep`), the finding keeps its
prediction (`prediction` in case.json, and a `prediction-kept` event):
the setting, the value, and for each goal BLIS could read the value before
and after and the expected change, with its range over the seeds. It comes
from the compare.json of one of the finding's finished `blis` runs
(copied into its study, `sim/<run>/compare.json`): the newest one that can
be checked, else the newest one; the other runs are listed. For a sweep
("what value is best?") it is the value the sweep picked, with that value's
goals.

Not every prediction can be checked this way; the record says why:

  load xk        the traffic is not a setting the owner changes, so the
                 cluster never "makes" this change
  a sweep that   keeps the current value: no change is predicted
  picks none
  no goal        BLIS could read no goal of the pool, so there is nothing
                 to compare

A server count (and one server fewer or more) is checked through the
pool's pod counts: in a pool with prefill and decode servers, the side its
flag (`--prefill-instances`, `--decode-instances`) or role names.

**After the change ships** (the tick, `due` and `check`; the finding is at
Follow-up, or done as "shipped"), each day:

1. **Did the change land?** The change watch (ascender/changes/run.py)
   writes `changes/<day>.json`: each config object of the pool that
   changed since the last day that saved the config (`compared_with`).
   The daily run reads day d's config during day d+1
   (ascender/snapshot/daily.py), so a change made on the verdict's own day
   can first show in the day before's file: that file is read too (when
   the config's read time is saved, it must be after the verdict).
   A change there is this setting's when it matches the setting's place:

     a vLLM setting   a server workload of the pool (Deployment,
                      StatefulSet or LeaderWorkerSet; the prediction's role
                      when it has one) whose container args or command
                      changed (the changed line need not name the flag: in
                      `["--max-num-seqs", "64"]` only the "64" changes)
     a server count   a server workload of the pool whose `replicas` changed
     a router setting the pool's EPP Deployment, or a ConfigMap it mounts

   A change the watch can't read closely (the object appeared, or its
   diff was cut short) counts as a match too. Then the setting's value is
   read on that day and on the day it was compared with: the args of that
   workload's vLLM containers (ascender/sim/vllm_args.py, as the twin reads
   them), the pool's running vLLM pods (a server count), or the value at
   the path in the EPP's config (a router setting). The change landed on
   the first day the value differs.
2. **The value.** Landed with another value than predicted: the check
   ends as "changed to another value", and nothing is compared (the
   prediction was for the predicted value only).
3. **Three days.** Ascender waits until 3 days wholly with the change
   have their goal check saved (`verdict/goals.json`) with a value for
   each predicted goal. It compares them with the 3 such days up to the
   day the change was compared with (the last day the config showed the
   old value; within WAIT_DAYS days before it). The change was made after
   that day's config was read (during the next day) and before the
   landing day's was (during the day after the landing day), so every day
   from the day after the compared day to the day after the landing day
   is left out: the change may have been made during any of them. With
   fewer than 3 such days before, the check ends as "too few days
   before", and nothing is compared.
4. **Each goal.** The median of the goal's daily value (the goal check's,
   ascender/goals.py, read as the follow-up reads it) before and after,
   and the share it moved. The prediction is for the problem's windows
   (and a server step's for the busiest window only), and the daily value
   is the whole day's, so the shares are compared, not the values: within
   the predicted range, the same way but outside it, or the other way.
5. **Confounders.** Every other change the watch saw for the pool from the
   first day before to the last day after (config, versions, metric names,
   pools), and any other vLLM arg changed in the same edit, is listed: any
   of them may have moved the goals too.

The check writes `measured_gain.production` in the finding (the report
pairs it with the predicted gain, ascender/report.py; the follow-up's own
due-day check leaves it in place), one line in `sim/predictions.jsonl` in
the workspace (predicted and measured side by side), and a
`prediction-checked` event. When the change was not seen within
WAIT_DAYS days after it shipped (or 3 days with it were not saved within
WAIT_DAYS days after it landed), the check ends as "not seen" and writes
the line and the event with why.

Safe to run twice. It starts nothing, asks nothing and writes no inbox
item.
"""
from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from ascender import goals as goalmod, ledger
from ascender.cases import followup, store
from ascender.changes import diff
from ascender.collect import infer
from ascender.sim import vllm_args as A

SCHEMA = "sim-prediction/1"
LINE_SCHEMA = "sim-prediction-line/1"
LOG_DIR, LOG_FILE = "sim", "predictions.jsonl"
COMPARE_FILE = "compare.json"
#: Days with the change, and days before it, that are compared.
DAYS = 3
#: How long after the shipped day the change may take to land (and after
#: the landing day, the days with it to be saved) before the check ends.
WAIT_DAYS = 14
KEPT_EVENT = "prediction-kept"
CHECKED_EVENT = "prediction-checked"
#: measured_gain.production written by this check says so.
SOURCE = followup.PREDICTION_SOURCE
#: The check's states. FINAL ones end it.
WAITING_CHANGE = "waiting for the change"
WAITING_DAYS = "waiting for days"
COMPARED = "compared"
OTHER_VALUE = "changed to another value"
NOT_SEEN = "not seen"
TOO_FEW_BEFORE = "too few days before"
FINAL = (COMPARED, OTHER_VALUE, NOT_SEEN, TOO_FEW_BEFORE)
#: A setting the args (or the router config) do not set: vLLM's default.
NOT_SET = "not set"
CHECKABLE_KINDS = ("vllm", "server-count", "server-step", "router")
LOAD_WHY = ("load xk is not a setting the owner changes: the cluster's traffic is what it "
            "is, so no real change can be checked against it")
WINDOW_NOTE = ("the simulator's values are for the problem's windows of its day, and the "
               "measured ones for whole days, so the shares they moved are compared, not "
               "the values")
STEP_NOTE = ("the server step was simulated on the day's busiest window only, so its shares "
             "say most about busy hours")
#: The instance flag of each side of a pool with prefill and decode servers
#: (sim_check.INSTANCE_FLAGS; not imported, as the tick imports this module
#: and never the investigation code).
SIDE_FLAGS = {"--prefill-instances": "prefill", "--decode-instances": "decode"}
_SEGMENT = re.compile(r"^([^\[\]]+)((?:\[\d+\])*)$")


class PredictionError(ValueError):
    pass


def _q(ws: Path) -> store.LocalWorkQueue:
    return store.LocalWorkQueue(ws)


def _load(p: Path) -> Optional[Any]:
    try:
        return json.loads(Path(p).read_text(encoding="utf-8")) if Path(p).is_file() else None
    except ValueError:
        return None


def _ev(kind: str, case: Mapping[str, Any], **kw: Any) -> dict[str, Any]:
    return ledger.make(kind, cluster_id=case["cluster_id"], pool_id=case["pool_id"],
                       case_id=case["case_id"], **kw)


# --------------------------------------------------------------------------- #
# The prediction, kept at the verdict
# --------------------------------------------------------------------------- #


def finished_compares(ws: Path, case: Mapping[str, Any]) -> list[tuple[dict, str]]:
    """(the launch row, compare.json's path in the workspace) of each of the
    finding's finished `blis` runs whose compare.json is in its study,
    newest first."""
    out = []
    for row in reversed(list(case.get("launches") or [])):
        if row.get("capability") != "blis" or row.get("state") != "completed":
            continue
        if not row.get("study") or not row.get("inv_id"):
            continue
        rel = f"{row['study']}/sim/{row['inv_id']}/{COMPARE_FILE}"
        if (Path(ws) / rel).is_file():
            out.append((dict(row), rel))
    return out


def _goal(g: Mapping[str, Any]) -> dict[str, Any]:
    return {"id": g.get("id"), "unit": g.get("unit"), "better": g.get("better"),
            "before": (g.get("before") or {}).get("value"),
            "after": (g.get("after") or {}).get("value"),
            "difference": g.get("difference"), "difference_share": g.get("difference_share"),
            "worse": g.get("worse")}


def _role(change: Mapping[str, Any]) -> Optional[str]:
    """The servers the change is for. A server count's flag names its side
    (`--prefill-instances`, `--decode-instances`), also when the record
    gives no role."""
    role = change.get("role")
    if role is None and change.get("kind") in ("server-count", "server-step"):
        role = SIDE_FLAGS.get(str(change.get("flag")))
    return role


def from_compare(doc: Mapping[str, Any]) -> dict[str, Any]:
    """The prediction in a compare.json: what changes, to what, and each goal
    BLIS could read. `checkable` False, with why, when no real change can
    be checked against it."""
    out: dict[str, Any] = {"schema": SCHEMA, "sim_day": doc.get("day"),
                           "blis": (doc.get("blis") or {}).get("ref"), "notes": [WINDOW_NOTE]}
    if doc.get("load"):
        return dict(out, kind="load", setting=(doc.get("load") or {}).get("setting") or "load",
                    checkable=False, why=LOAD_WHY, goals=[])
    if doc.get("sweep"):
        best = doc.get("best") or {}
        sw = doc.get("sweep") or {}
        if best.get("is_current"):
            return dict(out, kind="vllm", setting=sw.get("setting"), checkable=False,
                        why="the sweep's best value is the current one, so it predicts no "
                            "change", goals=[])
        cand = next((c for c in doc.get("candidates") or [] if best.get("id") is not None
                     and c.get("id") == best.get("id")), None)
        if cand is None:
            return dict(out, kind="vllm", setting=sw.get("setting"), checkable=False,
                        why=f"the sweep picked no best value ({best.get('why') or 'not given'})",
                        goals=[])
        change, goals = cand.get("change") or {}, cand.get("goals") or []
        out["picked"] = (f"the sweep's best value for goal {best.get('goal_id')}: "
                         f"{best.get('words')}")
    else:
        change, goals = doc.get("change") or {}, doc.get("goals") or []
    kind = change.get("kind")
    out.update(kind=kind, setting=change.get("setting"), value=change.get("value"),
               role=_role(change), what=change.get("what"))
    for k in ("field", "flag", "path", "from", "step"):
        if change.get(k) is not None:
            out[k] = change[k]
    out["goals"] = [_goal(g) for g in goals if g.get("known")]
    if kind == "server-step":
        out["notes"].append(STEP_NOTE)
    if kind not in CHECKABLE_KINDS:
        return dict(out, checkable=False,
                    why=f"the run's change ({kind or 'not named'}) is not one Ascender can "
                        "see on the cluster")
    if not out["goals"]:
        return dict(out, checkable=False,
                    why="the simulator could read no goal of the pool, so there is nothing to "
                        "compare")
    return dict(out, checkable=True, why=None)


def keep(ws: Path, case_id: str, *, by: str, at: Optional[str] = None
         ) -> Optional[dict[str, Any]]:
    """Keep the prediction of one of the finding's finished `blis` runs in
    the finding (at its verdict): the newest one that can be checked, else
    the newest one. A round may run a setting's before/after and then a
    capacity run (load xk) to see the headroom; the setting's prediction is
    the one the verdict acts on. The other runs are listed (`other_runs`).
    None when it has no such run. Safe to run twice: a prediction already
    kept from that run is left as it is."""
    ws = Path(ws)
    q = _q(ws)
    case = q.get(case_id)
    runs = []
    for row, rel in finished_compares(ws, case):
        doc = _load(ws / rel)
        runs.append((row, rel, from_compare(doc) if isinstance(doc, Mapping) else
                     {"schema": SCHEMA, "checkable": False, "goals": [],
                      "why": f"{rel} can't be read as JSON"}))
    if not runs:
        return None
    row, rel, pred = next((r for r in runs if r[2].get("checkable")), runs[0])
    old = case.get("prediction")
    if isinstance(old, Mapping) and old.get("inv_id") == row["inv_id"]:
        return dict(old)
    at = at or ledger.now_text()
    others = [{"inv_id": r["inv_id"], "kind": p.get("kind"), "setting": p.get("setting"),
               "value": p.get("value"), "checkable": p.get("checkable")}
              for r, _rel, p in runs if r["inv_id"] != row["inv_id"]]
    if others:
        pred.setdefault("notes", []).append(
            f"the finding has {len(others)} other finished blis run(s) "
            f"({', '.join(o['inv_id'] for o in others)}); this one is kept because it is the "
            + ("newest one that can be checked" if pred.get("checkable") else "newest one"))
    pred.update(case_id=case_id, pool_id=case["pool_id"], inv_id=row["inv_id"], compare=rel,
                other_runs=others, kept_on=at[:10], kept_at=at, kept_by=by, check=None)
    case["prediction"] = pred
    q.save(case)
    q.add_events(case_id, [_ev(KEPT_EVENT, case, who=by, source="agent", at=at,
                               key=["prediction", row["inv_id"]],
                               detail={"inv_id": row["inv_id"], "compare": rel,
                                       "kind": pred.get("kind"), "setting": pred.get("setting"),
                                       "value": pred.get("value"),
                                       "checkable": pred.get("checkable"),
                                       "why": pred.get("why")})])
    return pred


# --------------------------------------------------------------------------- #
# Reading the setting on a saved day
# --------------------------------------------------------------------------- #


def _cfg_items(ws: Path, day: str, ns: str, rtype: str) -> Optional[list[Mapping[str, Any]]]:
    doc = _load(Path(ws) / "snapshots" / day / "cluster-config" / ns / f"{rtype}.json")
    return None if doc is None else infer.items(doc)


def arg_value(parsed: Mapping[str, Any], field: str) -> tuple[bool, Any]:
    """(known, value) of a vLLM field in parsed args (vllm_args.parse).
    A field the args do not set is NOT_SET; a redacted value, or one the
    saved spec does not hold, is not known. vLLM also takes a JSON arg's
    key in dotted form (`--compilation-config.cudagraph_mode FULL`): the
    arg that names most of the field is read."""
    parts = str(field).split(".")
    best, rest = None, []
    for a in parsed.get("args") or []:
        name = str(a.get("name")).split(".")
        if name != parts[:len(name)]:
            continue
        if best is None or len(name) > len(str(best.get("name")).split(".")):
            best, rest = a, parts[len(name):]
    if best is None:
        return True, NOT_SET
    if best.get("redacted") or best.get("unknown_value"):
        return False, None
    v = best.get("value")
    for k in rest:
        if not isinstance(v, Mapping) or k not in v:
            return True, NOT_SET
        v = v[k]
    return True, v


def workload_value(ws: Path, day: str, ns: str, rtype: str, name: str, field: str
                   ) -> tuple[bool, Any, str]:
    """(known, value, why) of a vLLM field in one saved workload's vLLM
    containers on `day`. Every container must agree."""
    items = _cfg_items(ws, day, ns, rtype)
    if items is None:
        return False, None, f"no {rtype} saved for {ns} on {day}"
    obj = next((o for o in items if str((o.get("metadata") or {}).get("name")) == name), None)
    if obj is None:
        return True, NOT_SET, f"{rtype}/{name} is not there on {day}"
    cs = [c for c in (diff._template(obj, rtype).get("spec") or {}).get("containers") or []
          if A.is_vllm(c)]
    if not cs:
        return False, None, f"{rtype}/{name} runs no vLLM server on {day}"
    vals = []
    for c in cs:
        ok, v = arg_value(A.parse(A.argv_of(c)), field)
        if not ok:
            return False, None, (f"{field} of {rtype}/{name} on {day} is not in the saved spec "
                                 "(redacted, or filled in when the pod starts)")
        vals.append(v)
    if any(not same(v, vals[0]) for v in vals):
        return False, None, f"the vLLM containers of {rtype}/{name} disagree on {field}"
    return True, vals[0], f"{rtype}/{name} on {day}"


def other_args(ws: Path, was: str, now: str, ns: str, rtype: str, name: str, field: str
               ) -> list[str]:
    """The other vLLM args of one workload whose value changed from `was` to
    `now` (the same edit changed them too)."""
    def args(day: str) -> Optional[dict[str, Any]]:
        items = _cfg_items(ws, day, ns, rtype) or []
        obj = next((o for o in items if str((o.get("metadata") or {}).get("name")) == name),
                   None)
        if obj is None:
            return None
        cs = [c for c in (diff._template(obj, rtype).get("spec") or {}).get("containers") or []
              if A.is_vllm(c)]
        if not cs:
            return None
        p = A.parse(A.argv_of(cs[0]))
        return {a["name"]: ("(redacted)" if a.get("redacted") else a.get("value"))
                for a in p.get("args") or []} | {"(model)": p.get("model")}
    a, b = args(was), args(now)
    if a is None or b is None:
        return []
    head = A.split_dotted(str(field))[0]
    return sorted(k for k in set(a) | set(b) if k != head and a.get(k) != b.get(k))


def server_count(ws: Path, day: str, cluster: Any, pool: Any, role: Optional[str]
                 ) -> tuple[bool, Any, str]:
    """(known, value, why): the pool's running vLLM pods on `day` (of
    `role` when given; else every server)."""
    folder = Path(ws) / "snapshots" / day / "cluster-config" / pool.namespace
    pods = _load(folder / "pods.json")
    if pods is None:
        return False, None, f"no pods saved for {pool.namespace} on {day}"
    members = next((m["value"] for m in infer.membership(pods, cluster, pool.namespace)
                    if m["pool"] == pool.id), [])
    if not members and pool.server_label is None and cluster.shares_namespace(pool.id):
        # Its pods can't be told apart by a label: take the ones its own
        # InferencePool selects, as the twin does (twin.servers). None: not
        # known, never 0.
        from ascender.sim import twin
        members, _ = twin.selected_pods(pods, cluster, pool,
                                        _load(folder / "inferencepools.json"))
        if not members:
            return False, None, (f"pool {pool.id} shares namespace {pool.namespace} and "
                                 "declares no server_label, and no saved InferencePool of "
                                 f"it selects its pods on {day}")
    epps = [e.name for e in cluster.epps]
    n = 0
    for pod in infer.items(pods):
        if str((pod.get("metadata") or {}).get("name")) not in members:
            continue
        if (pod.get("status") or {}).get("phase") not in (None, "Running"):
            continue
        comp = infer.component_of(pod, pool, epps)
        if comp == "epp" or (role in ("prefill", "decode") and comp != role):
            continue
        if any(A.is_vllm(c) for c in (pod.get("spec") or {}).get("containers") or []):
            n += 1
    return True, n, f"the running vLLM pods of pool {pool.id}" + (
        f" ({role})" if role else "") + f" on {day}"


def _parts(path: str) -> Optional[list]:
    parts: list = []
    for seg in str(path).split("."):
        m = _SEGMENT.match(seg.strip())
        if not m:
            return None
        parts.append(m.group(1))
        parts += [int(i) for i in re.findall(r"\[(\d+)\]", m.group(2))]
    return parts


def _walk(node: Any, parts: Sequence[Any]) -> Any:
    for k in parts:
        if isinstance(k, int):
            if not isinstance(node, list) or not 0 <= k < len(node):
                return NOT_SET
            node = node[k]
        elif isinstance(node, Mapping) and k in node:
            node = node[k]
        else:
            return NOT_SET
    return node


def router_path_value(cfg: Any, path: str) -> tuple[bool, Any]:
    """(known, value) at a router path in an EndpointPickerConfig, read the
    way sim_check.router_places places it: a path from the config's top, a
    scorer's weight (`weight.<plugin>`, in every scheduling profile), or a
    plugin's parameter (`<plugin>.<parameter>`, by its name, else its
    type)."""
    parts = _parts(path)
    if not parts or not isinstance(cfg, Mapping):
        return False, None
    head = parts[0]
    if head in cfg:
        return True, _walk(cfg, parts)
    if head == "weight" and len(parts) == 2:
        ws_ = [x.get("weight", NOT_SET) for prof in cfg.get("schedulingProfiles") or []
               if isinstance(prof, Mapping) for x in prof.get("plugins") or []
               if isinstance(x, Mapping) and x.get("pluginRef") == parts[1]]
        if not ws_:
            return True, NOT_SET
        return (True, ws_[0]) if all(same(w, ws_[0]) for w in ws_) else (False, None)
    plugins = [x for x in cfg.get("plugins") or [] if isinstance(x, Mapping)]
    mine = ([x for x in plugins if x.get("name") == head]
            or [x for x in plugins if x.get("type") == head])
    if len(mine) != 1:
        return (True, NOT_SET) if not mine else (False, None)
    return True, _walk(mine[0].get("parameters") or {}, parts[1:])


def router_value(ws: Path, day: str, cluster: Any, pool: Any, path: str
                 ) -> tuple[bool, Any, str]:
    """(known, value, why) of a router setting in the config of the pool's
    EPPs on `day`. Every EPP must agree."""
    from ascender import flow_control
    from ascender.rules import discover
    snap = Path(ws) / "snapshots" / day
    folder = snap / "cluster-config" / pool.namespace
    epps = discover.epps_in_use(snap, pool.id) or [e.name for e in cluster.active_epps(pool.id)]
    if not epps:
        return False, None, f"no EPP of pool {pool.id} is known on {day}"
    vals = []
    for epp in sorted(epps):
        r = flow_control._epp_config(folder, epp, [])
        if r.get("text") is None:
            return False, None, f"the config of EPP {epp} on {day}: {r.get('why')}"
        try:
            cfg = yaml.safe_load(r["text"])
        except yaml.YAMLError:
            return False, None, f"the config of EPP {epp} on {day} is not YAML"
        ok, v = router_path_value(cfg, path)
        if not ok:
            return False, None, f"{path} can't be read in the config of EPP {epp} on {day}"
        vals.append(v)
    if any(not same(v, vals[0]) for v in vals):
        return False, None, f"the pool's EPPs disagree on {path} on {day}"
    return True, vals[0], f"the config of EPP {', '.join(sorted(epps))} on {day}"


def same(a: Any, b: Any) -> bool:
    """One value, however it was written ("8" and 8, "True" and true)."""
    def norm(x: Any) -> Any:
        if isinstance(x, str) and x != NOT_SET:
            try:
                return float(x)          # YAML reads 1e-3 as text; vLLM as a number
            except ValueError:
                pass
            try:
                x = yaml.safe_load(x)
            except yaml.YAMLError:
                return x.strip().lower()
        if isinstance(x, bool):
            return x
        if isinstance(x, (int, float)):
            return float(x)
        return x.strip().lower() if isinstance(x, str) else x
    return norm(a) == norm(b)


# --------------------------------------------------------------------------- #
# Did the change land?
# --------------------------------------------------------------------------- #


def change_days(ws: Path) -> list[str]:
    d = Path(ws) / "changes"
    return sorted(p.stem for p in d.glob("*.json") if p.stem[:1].isdigit()) \
        if d.is_dir() else []


def _unreadable(entry: Mapping[str, Any]) -> bool:
    return entry.get("kind") in ("appeared", "gone") or any(
        f.get("lines_left_out") for f in entry.get("fields") or [])


def _server_side(entry: Mapping[str, Any], role: Optional[str]) -> bool:
    if entry.get("type") not in diff.WORKLOADS or entry.get("epp") or \
            entry.get("component") == "epp":
        return False
    return role not in ("prefill", "decode") or entry.get("component") in (role, "other")


def matches(entry: Mapping[str, Any], pred: Mapping[str, Any]) -> bool:
    """Whether a change the watch saw (one of changes/<day>.json's
    config.changes) may be the predicted setting's (module docstring)."""
    if pred.get("pool_id") not in (entry.get("pools") or []) or entry.get("no_user"):
        return False
    kind = pred.get("kind")
    if kind == "vllm":
        if not _server_side(entry, pred.get("role")):
            return False
        return _unreadable(entry) or any(
            str(f.get("path") or "").endswith((".args", ".command"))
            for f in entry.get("fields") or [])
    if kind in ("server-count", "server-step"):
        if not _server_side(entry, pred.get("role")):
            return False
        return _unreadable(entry) or any(str(f.get("path") or "").endswith("replicas")
                                         for f in entry.get("fields") or [])
    if kind == "router":
        comp = str(entry.get("component") or "")
        return "epp" in comp.split("+") or bool(entry.get("epp"))
    return False


def value_on(ws: Path, day: str, pred: Mapping[str, Any], entry: Mapping[str, Any],
             cluster: Any, pool: Any) -> tuple[bool, Any, str]:
    kind = pred.get("kind")
    if kind == "vllm":
        return workload_value(ws, day, str(entry.get("namespace")), str(entry.get("type")),
                              str(entry.get("name")), str(pred.get("field") or pred["setting"]))
    if kind in ("server-count", "server-step"):
        return server_count(ws, day, cluster, pool, pred.get("role"))
    return router_value(ws, day, cluster, pool, str(pred.get("path")))


def _moment(text: Any) -> Optional[datetime]:
    from detectors.core import timing
    try:
        return timing.parse_moment(text) if text else None
    except (timing.TimingError, ValueError, TypeError):
        return None


def config_at(ws: Path, day: str) -> Optional[datetime]:
    """When day `day`'s cluster config was read (snapshot.json's
    `captured.cluster_config_at`), or None when not saved."""
    doc = _load(Path(ws) / "snapshots" / day / "snapshot.json")
    return _moment(((doc or {}).get("captured") or {}).get("cluster_config_at")) \
        if isinstance(doc, Mapping) else None


def may_follow(ws: Path, d: str, pred: Mapping[str, Any]) -> bool:
    """Whether a change first seen in day `d`'s config may have been made
    after the prediction was kept. The daily run reads day d's config
    during day d+1 (ascender/snapshot/daily.py), so a change made on the
    verdict's own day can first show in the day before's config. When the
    read time is saved, it must be after the verdict."""
    kept = _moment(pred.get("kept_at"))
    read = config_at(ws, d)
    if kept is not None and read is not None:
        return read > kept
    kept_on = str(pred.get("kept_on") or "")
    return not kept_on or d >= _later(kept_on, -1)


def landing(ws: Path, pred: Mapping[str, Any], *, day: str, cluster: Any, pool: Any
            ) -> tuple[Optional[dict[str, Any]], list[str]]:
    """(the change's landing, notes): the first day up to `day` whose config
    may show a change made after the prediction was kept (may_follow), on
    which the watch saw a change that matches the setting and the value
    read differs from the day it was compared with. None when there is
    none yet."""
    notes: list[str] = []
    for d in change_days(ws):
        if d > day or not may_follow(ws, d, pred):
            continue
        doc = _load(Path(ws) / "changes" / f"{d}.json") or {}
        prev = (doc.get("compared_with") or {}).get("config")
        if not prev or not str((doc.get("status") or {}).get("config") or "").startswith(
                "compared"):
            continue
        found = []
        for entry in (doc.get("config") or {}).get("changes") or []:
            if not matches(entry, pred):
                continue
            ok_b, before, why_b = value_on(ws, prev, pred, entry, cluster, pool)
            ok_a, after, why_a = value_on(ws, d, pred, entry, cluster, pool)
            if not (ok_a and ok_b):
                notes.append(f"{d}: {entry.get('object')} changed, and the value can't be told "
                             f"({why_b if not ok_b else why_a})")
                continue
            if same(before, after):
                continue
            found.append({"day": d, "compared_with": prev, "object": entry.get("object"),
                          "before": before, "after": after, "read_from": why_a,
                          "entry": {k: entry.get(k) for k in ("namespace", "type", "name",
                                                              "component", "kind")}})
        if found:
            # A workload that went (renamed, say) and its new one: the one
            # that took the predicted value is the change's.
            return next((f for f in found if same(f["after"], pred.get("value"))),
                        found[0]), notes
    return None, notes


# --------------------------------------------------------------------------- #
# Measuring
# --------------------------------------------------------------------------- #


def goal_days(ws: Path) -> list[str]:
    d = Path(ws) / "snapshots"
    return sorted(p.parent.parent.name for p in d.glob(f"*/verdict/{goalmod.FILE}")
                  if p.parent.parent.name[:1].isdigit()) if d.is_dir() else []


def valued_days(ws: Path, pred: Mapping[str, Any]) -> list[str]:
    """The days whose saved goal check has a value for each goal the
    prediction names, on its pool (a day of "no data" does not count)."""
    pid = str(pred["pool_id"])
    ids = [str(g.get("id")) for g in pred.get("goals") or []]
    return [d for d in goal_days(ws)
            if ids and all(not followup._window(ws, [d], pid, g)["missing"] for g in ids)]


def last_day_without(ws: Path, land: Mapping[str, Any]) -> str:
    """The last day wholly before the change: the day it was compared with,
    whose config the daily run read during the next day, so the change was
    made after that day ended. (When the read time is saved and falls on
    that day itself, the day before.)"""
    prev = str(land["compared_with"])
    read = config_at(ws, prev)
    return min(prev, _later(read.date().isoformat(), -1)) if read is not None else prev


def first_day_with(ws: Path, land: Mapping[str, Any]) -> str:
    """The first day wholly with the change. The daily run reads day d's
    config during day d+1 (ascender/snapshot/daily.py), so a change first
    seen in day d's config may have been made on day d, or on day d+1
    before that read: both are left out. When the read time is saved, the
    day after it."""
    d = str(land["day"])
    read = config_at(ws, d)
    return max(_later(d, 1), _later(read.date().isoformat(), 1)) if read is not None \
        else _later(d, 2)


def agreement(pg: Mapping[str, Any], rel: Optional[float]) -> tuple[str, str]:
    """How the measured share compares with the predicted one."""
    ds = pg.get("difference_share") or {}
    if rel is None:
        return "not known", "no measured share (no value on one side, or a value of zero before)"
    if not ds or ds.get("value") is None:
        return "not known", "the prediction gives no share for this goal"
    lo, hi, pv = float(ds.get("low", ds["value"])), float(ds.get("high", ds["value"])), \
        float(ds["value"])
    shown = (f"measured {rel * 100:+.1f}%, predicted {pv * 100:+.1f}% (from {lo * 100:+.1f}% "
             f"to {hi * 100:+.1f}% over the seeds)")
    if lo - 1e-9 <= rel <= hi + 1e-9:
        return "within the predicted range", shown
    if pv != 0 and rel != 0 and (rel > 0) == (pv > 0):
        return "the same way, outside the range", shown
    if pv == 0 or rel == 0:
        return "outside the range", shown
    return "the other way", shown


def measure(ws: Path, pred: Mapping[str, Any], before_days: list[str],
            after_days: list[str]) -> list[dict[str, Any]]:
    out = []
    pid = str(pred["pool_id"])
    for pg in pred.get("goals") or []:
        gid = str(pg.get("id"))
        b = followup._window(ws, before_days, pid, gid)
        a = followup._window(ws, after_days, pid, gid)
        bm, am = b["median"], a["median"]
        change = None if bm is None or am is None else am - bm
        rel = None if change is None or not bm else change / abs(bm)
        agrees, why = agreement(pg, rel)
        out.append({"goal": gid, "unit": pg.get("unit"),
                    "predicted": {"share": pg.get("difference_share"),
                                  "difference": pg.get("difference"),
                                  "before": pg.get("before"), "after": pg.get("after")},
                    "measured": {"before": bm, "after": am, "change": change,
                                 "rel_change": rel, "before_days": b["days"],
                                 "after_days": a["days"], "missing": b["missing"] + a["missing"]},
                    "agrees": agrees, "why": why})
    return out


def confounders(ws: Path, pool_id: str, days: list[str], land: Mapping[str, Any]
                ) -> list[dict[str, Any]]:
    """Every other change the watch saw for the pool on `days`."""
    out = []
    for d in days:
        doc = _load(Path(ws) / "changes" / f"{d}.json") or {}
        for s in doc.get("signals") or []:
            if s.get("pool_id") != pool_id:
                continue
            if d == land["day"] and s.get("what") == land.get("object"):
                continue
            out.append({"day": d, "change": (s.get("key") or {}).get("change"),
                        "what": s.get("title") or s.get("what")})
    return out


def _days_between(first: str, last: str) -> list[str]:
    out, d = [], date.fromisoformat(first)
    while d.isoformat() <= last:
        out.append(d.isoformat())
        d += timedelta(days=1)
    return out


def _later(day: str, n: int) -> str:
    return (date.fromisoformat(day) + timedelta(days=n)).isoformat()


# --------------------------------------------------------------------------- #
# The check
# --------------------------------------------------------------------------- #


def shipped_day(case: Mapping[str, Any]) -> Optional[str]:
    return ((case.get("action") or {}).get("shipped") or {}).get("day")


def due(case: Mapping[str, Any]) -> bool:
    """A prediction the tick checks today: checkable, not ended, and its
    change shipped (the finding is at Follow-up, or done as shipped)."""
    pred = case.get("prediction")
    if not isinstance(pred, Mapping) or not pred.get("checkable"):
        return False
    if ((pred.get("check") or {}).get("state")) in FINAL or not shipped_day(case):
        return False
    return (case.get("status") == "open" and case.get("stage") == "follow-up") or \
        (case.get("status") == "closed" and (case.get("closed") or {}).get("as") == "shipped")


def log_path(ws: Path) -> Path:
    return Path(ws) / LOG_DIR / LOG_FILE


def read_log(ws: Path) -> list[dict[str, Any]]:
    p = log_path(ws)
    if not p.is_file() or p.is_symlink():
        return []
    out = []
    for line in p.read_text(encoding="utf-8").splitlines():
        try:
            row = json.loads(line)
        except ValueError:
            continue
        if isinstance(row, dict):
            out.append(row)
    return out


def append_log(ws: Path, line: Mapping[str, Any]) -> bool:
    """Add the check's line to sim/predictions.jsonl, as sim/checks.jsonl is
    written (ascender/sim/check.py): once per check_id, the file written
    whole, temp then rename, so a reader never sees half a line."""
    from detectors.core import files
    p = log_path(ws)
    if p.is_symlink():
        raise PredictionError(f"{LOG_DIR}/{LOG_FILE} is a symlink; not written")
    if any(r.get("check_id") == line["check_id"] for r in read_log(ws)):
        return False
    old = p.read_text(encoding="utf-8") if p.is_file() else ""
    body = old if not old or old.endswith("\n") else old + "\n"
    p.parent.mkdir(parents=True, exist_ok=True)
    files.atomic_write_text(p, body + json.dumps(dict(line), sort_keys=True, default=str)
                            + "\n")
    return True


def _check_id(pred: Mapping[str, Any], state: str, land: Optional[Mapping[str, Any]]) -> str:
    key = json.dumps([pred.get("case_id"), pred.get("inv_id"), state,
                      (land or {}).get("day")], default=str)
    return "pc-" + hashlib.sha256(key.encode("utf-8")).hexdigest()[:16]


def _line(pred: Mapping[str, Any], rec: Mapping[str, Any], at: str) -> dict[str, Any]:
    land = rec.get("landed") or {}
    return {"schema": LINE_SCHEMA, "check_id": rec["check_id"], "case_id": pred.get("case_id"),
            "pool_id": pred.get("pool_id"), "inv_id": pred.get("inv_id"),
            "compare": pred.get("compare"), "sim_day": pred.get("sim_day"),
            "blis": pred.get("blis"), "kind": pred.get("kind"), "setting": pred.get("setting"),
            "predicted_value": pred.get("value"), "landed_value": land.get("after"),
            "landed_on": land.get("day"), "outcome": rec["state"], "why": rec.get("why"),
            "before_days": rec.get("before_days"), "after_days": rec.get("after_days"),
            "goals": [{"goal": g["goal"], "predicted_share": g["predicted"]["share"],
                       "measured_share": g["measured"]["rel_change"],
                       "measured_before": g["measured"]["before"],
                       "measured_after": g["measured"]["after"], "agrees": g["agrees"]}
                      for g in rec.get("goals") or []],
            "confounders": rec.get("confounders") or [], "written_at": at}


def check(ws: Path, case_id: str, *, day: str, by: str = "ascender tick",
          source: str = "tick", at: Optional[str] = None) -> dict[str, Any]:
    """Check the finding's prediction on `day` (module docstring). Returns
    {"state", "why", "case"}; "state" is a check state, "none" (no
    prediction), "not checkable" or "not shipped". Safe to run twice."""
    from detectors.core import scope
    ws = Path(ws)
    q = _q(ws)
    case = q.get(case_id)
    pred = case.get("prediction")
    if not isinstance(pred, Mapping):
        return {"state": "none", "why": "the finding kept no prediction", "case": case}
    if not pred.get("checkable"):
        return {"state": "not checkable", "why": pred.get("why"), "case": case}
    old = dict(pred.get("check") or {})
    if old.get("state") in FINAL:
        return dict(old, case=case)
    shipped = shipped_day(case)
    if not shipped:
        return {"state": "not shipped", "why": "the change has not shipped yet", "case": case}
    cluster = scope.load_cluster(ws / "cluster.yaml")
    pool = cluster.pool(str(case["pool_id"]))
    land, notes = landing(ws, pred, day=day, cluster=cluster, pool=pool)
    rec: dict[str, Any] = {"notes": notes}
    if land is None:
        if day > _later(shipped, WAIT_DAYS):
            rec.update(state=NOT_SEEN, why=f"the change watch saw no change of "
                       f"{pred.get('setting')} on pool {pred['pool_id']} in the {WAIT_DAYS} "
                       f"days after it shipped ({shipped})")
        else:
            rec.update(state=WAITING_CHANGE, why=f"the change watch has not seen "
                       f"{pred.get('setting')} change on pool {pred['pool_id']} yet")
    elif not same(land["after"], pred.get("value")):
        rec.update(state=OTHER_VALUE, landed=land,
                   why=f"{pred.get('setting')} changed from {land['before']!r} to "
                       f"{land['after']!r} on {land['day']}, not to the predicted "
                       f"{pred.get('value')!r}; the prediction is for that value only, so "
                       "nothing is compared")
    else:
        saved = valued_days(ws, pred)
        start, end = first_day_with(ws, land), last_day_without(ws, land)
        after = [d for d in saved if start <= d <= day][:DAYS]
        before = [d for d in saved if _later(end, -WAIT_DAYS) < d <= end][-DAYS:]
        rec["landed"] = land
        if len(before) < DAYS:
            rec.update(state=TOO_FEW_BEFORE, why=f"only {len(before)} of the {WAIT_DAYS} days "
                       f"up to {end} (before the change) have a saved goal check with a value "
                       f"for each predicted goal; {DAYS} are needed, so nothing is compared")
        elif len(after) < DAYS:
            if day > _later(land["day"], WAIT_DAYS):
                rec.update(state=NOT_SEEN, why=f"only {len(after)} day(s) with the change, from "
                           f"{start}, have a saved goal check with a value for each predicted "
                           f"goal in the {WAIT_DAYS} days after it landed ({land['day']}); "
                           f"{DAYS} are needed")
            else:
                rec.update(state=WAITING_DAYS, why=f"the change landed on {land['day']}; "
                           f"{len(after)} of {DAYS} days with it, from {start}, have a saved "
                           "goal check with a value for each predicted goal")
        else:
            span = _days_between(before[0], after[-1])
            rec.update(state=COMPARED, before_days=before, after_days=after,
                       left_out=[d for d in span if before and before[-1] < d < after[0]],
                       goals=measure(ws, pred, before, after),
                       confounders=confounders(ws, str(pred["pool_id"]), span, land))
            if pred.get("kind") == "vllm" and land["entry"].get("kind") == "changed":
                e = land["entry"]
                more = other_args(ws, land["compared_with"], land["day"], str(e["namespace"]),
                                  str(e["type"]), str(e["name"]),
                                  str(pred.get("field") or pred.get("setting")))
                if more:
                    rec["confounders"].append({"day": land["day"], "change": "config",
                                               "what": "the same edit also changed "
                                                       + ", ".join(more)})
            agree = [g["agrees"] for g in rec["goals"]]
            rec["why"] = (f"{len(agree)} goal(s): "
                          + "; ".join(f"{g['goal']} {g['agrees']}" for g in rec["goals"])
                          + (f"; {len(rec['confounders'])} other change(s) in the same days"
                             if rec["confounders"] else ""))
    if old.get("state") == rec["state"] and old.get("why") == rec["why"]:
        return dict(old, case=case)
    at = at or ledger.now_text()
    rec.update(checked_on=day, since=old.get("since") if old.get("state") == rec["state"]
               else day)
    if rec["state"] in FINAL:
        rec["check_id"] = _check_id(pred, rec["state"], land)
        rec["line"] = f"{LOG_DIR}/{LOG_FILE}"
        append_log(ws, _line(pred, rec, at))
    case["prediction"] = dict(pred, check=rec)
    if rec["state"] == COMPARED:
        case.setdefault("measured_gain", {"sim2real": None, "production": None})
        case["measured_gain"]["production"] = {
            "source": SOURCE, "setting": pred.get("setting"), "value": pred.get("value"),
            "landed_on": land["day"], "before_days": rec["before_days"],
            "after_days": rec["after_days"],
            "goals": [{"goal": g["goal"], "before": g["measured"]["before"],
                       "after": g["measured"]["after"], "change": g["measured"]["change"],
                       "rel_change": g["measured"]["rel_change"],
                       "predicted_share": (g["predicted"]["share"] or {}).get("value"),
                       "agrees": g["agrees"]} for g in rec["goals"]],
            "confounders": len(rec["confounders"]), "check_id": rec["check_id"]}
    q.save(case)
    if rec["state"] in FINAL:
        q.add_events(case_id, [_ev(CHECKED_EVENT, case, who=by, source=source, at=at,
                                   snapshot_id=day, key=["prediction-check", rec["check_id"]],
                                   detail={"state": rec["state"], "why": rec["why"],
                                           "setting": pred.get("setting"),
                                           "predicted_value": pred.get("value"),
                                           "landed": land, "check_id": rec["check_id"],
                                           "confounders": rec.get("confounders") or []})])
    return dict(rec, case=case)


def lines(res: Mapping[str, Any]) -> list[str]:
    """The check's result in plain words."""
    out = [f"{res.get('state')}: {res.get('why')}"]
    for g in res.get("goals") or []:
        out.append(f"goal {g['goal']}: {g['agrees']} ({g['why']})")
    for c in res.get("confounders") or []:
        out.append(f"other change on {c['day']} ({c['change']}): {c['what']}")
    for n in res.get("notes") or []:
        out.append(f"note: {n}")
    return out

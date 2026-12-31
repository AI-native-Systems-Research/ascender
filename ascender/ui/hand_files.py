"""The hand-edited config files, read only, for the Config tab (issue #35).

Many settings have no command after the first write: the owner edits the
file by hand. For each such file, `view` says what each setting is now,
whether the file sets it or it is the default, and the problem the file's
own loader reports. It calls the loaders the runs call, so the page and the
next run agree. A file that can't be read is named with its loader's reason,
and the other files still show. Nothing is written.

Each section is

    {"file", "what", "exists", "problem", "note", "watched",
     "groups": [{"name", "problem", "rows": [{"key", "value", "set", "note"}]}],
     "lines": [...]}

`set` says where the value comes from: "this pool" (the pool's own entry),
"file defaults" (the file's defaults: block), "file" (the file sets it),
"default" (nothing in the file sets it: the built-in value applies) or
"empty" (a cost model leaves it empty: `note` says what that costs).
"""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

import yaml

HAND_NOTE = "Edit this file by hand; the next run reads it."
#: The errors a loader may stop on: its own (each a ValueError), a file it
#: can't open or decode, and YAML that does not parse.
_READ_ERRORS = (ValueError, OSError, yaml.YAMLError)


def _text(v: Any) -> str:
    if v is None:
        return "empty"
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, float):
        return f"{v:g}"
    if isinstance(v, (list, tuple)):
        return ", ".join(_text(x) for x in v) if v else "none"
    if isinstance(v, Mapping):
        return json.dumps(v, sort_keys=True, default=str)
    return str(v)


def _key(k: Any) -> str:
    # YAML 1.1 reads a bare `on:` key as True and `off:` as False
    return "on" if k is True else "off" if k is False else str(k)


def _flat(m: Any, prefix: str = "") -> dict[str, Any]:
    """Nested mappings as {dotted key: value}."""
    out: dict[str, Any] = {}
    if not isinstance(m, Mapping):
        return out
    for k, v in m.items():
        key = prefix + _key(k)
        if isinstance(v, Mapping) and v:
            out.update(_flat(v, key + "."))
        else:
            out[key] = v
    return out


def _get(data: Any, dotted: str) -> tuple[bool, Any]:
    node = data
    for part in dotted.split("."):
        if not isinstance(node, Mapping) or part not in node:
            return False, None
        node = node[part]
    return True, node


def _raw(path: Path) -> Any:
    """The file's YAML as it is (read only after its loader took it)."""
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _section(file: str, what: str, path: Path, **kw: Any) -> dict[str, Any]:
    out = {"file": file, "what": what, "exists": path.is_file(), "problem": None,
           "note": HAND_NOTE, "watched": None, "groups": [], "lines": []}
    out.update(kw)
    return out


def _pool_name(pid: str, declared: Sequence[str]) -> str:
    return f"pool {pid}" if pid in declared else f"pool {pid} (not in cluster.yaml)"


# --------------------------------------------------------------------------- #
# Files with defaults: and pools: (tiers, stalls, routers, windows.yaml busy:)
# --------------------------------------------------------------------------- #


def _layered(ws: Path, pools: Sequence[str], file: str, what: str,
             load: Callable[[Path], tuple[dict[str, Any], Any]],
             settings: Callable[[Mapping[str, Any], str], dict[str, Any]],
             section: Optional[str] = None,
             raw_key: Callable[[str], str] = lambda k: k) -> dict[str, Any]:
    path = ws / file
    sec = _section(file, what, path)
    try:
        cfg, _ = load(ws)
        raw = (_raw(path) or {}) if path.is_file() else {}
    except _READ_ERRORS as exc:
        sec["problem"] = str(exc)
        return sec
    if section is not None:
        raw = raw.get(section) or {}
    raw_def = _flat(raw.get("defaults"))
    raw_pools = {str(k): _flat(v) for k, v in (raw.get("pools") or {}).items()}

    def rows(eff: Mapping[str, Any], own: Mapping[str, Any]) -> list[dict[str, Any]]:
        out = []
        for k, v in _flat(eff).items():
            rk = raw_key(k)
            src = "this pool" if rk in own else "file defaults" if rk in raw_def else "default"
            out.append({"key": k, "value": _text(v), "set": src, "note": None})
        return out

    sec["groups"].append({"name": "every pool, unless it says its own", "problem": None,
                          "rows": rows(cfg["defaults"], {})})
    for pid in sorted(set(pools) | set(raw_pools)):
        sec["groups"].append({"name": _pool_name(pid, pools), "problem": None,
                              "rows": rows(settings(cfg, pid), raw_pools.get(pid) or {})})
    return sec


def _busy_raw_key(k: str) -> str:
    # busy.pool_settings gives lengths in seconds (min_length_s); the file
    # says min_length.
    return k[:-2] if k.endswith("_s") else k


def _room_settings(cfg: Mapping[str, Any], pid: str) -> dict[str, Any]:
    # room.pool_settings also gives the window in seconds; the file says window.
    from ascender import room
    return {k: v for k, v in room.pool_settings(cfg, pid).items() if k != "window_s"}


def _windows(ws: Path, pools: Sequence[str]) -> dict[str, Any]:
    """windows.yaml: its busy: section, and its room: section's levels as
    `room.<key>` rows in the same groups (one section per file)."""
    from ascender import busy, room
    sec = _layered(ws, pools, busy.CONFIG, "the busy-period check's settings and the "
                   "room-at-peak check's levels (its busy: and room: sections)",
                   busy.load_config, busy.pool_settings, section=busy.SECTION,
                   raw_key=_busy_raw_key)
    lev = _layered(ws, pools, room.CONFIG, "", room.load_config, _room_settings,
                   section=room.SECTION)
    if lev["problem"]:
        sec["problem"] = "; ".join(p for p in (sec["problem"], lev["problem"]) if p)
    groups = {g["name"]: g for g in sec["groups"]}
    for g in lev["groups"]:
        rows = [dict(r, key=f"{room.SECTION}.{r['key']}") for r in g["rows"]]
        if g["name"] in groups:
            groups[g["name"]]["rows"].extend(rows)
        else:
            sec["groups"].append(dict(g, rows=rows))
    return sec


# --------------------------------------------------------------------------- #
# Each file
# --------------------------------------------------------------------------- #


def _watch_only(ws: Path) -> dict[str, Any]:
    from ascender import signals
    path = ws / signals.WATCH_ONLY
    sec = _section(str(signals.WATCH_ONLY), "which new checks open findings, and the flags "
                   "each pool only watches", path)
    try:
        on = signals.load_turned_on(ws)
        watch = signals.load_watch_only(ws)
    except (signals.SignalError, *_READ_ERRORS) as exc:
        sec["problem"] = str(exc)
        return sec
    sec["groups"].append({"name": "turned_on", "problem": None, "rows": [
        {"key": src, "value": "on" if src in on else "watch only",
         "set": "file" if src in on else "default",
         "note": None if src in on else f"turn it on: add {src} under turned_on:"}
        for src in signals.NEW_SOURCES]})
    for pid, entries in sorted(watch.items()):
        sec["groups"].append({"name": f"pool {pid}: watch only", "problem": None, "rows": [
            {"key": f"{e['source']} {e['id']}", "value": "watch only", "set": "file",
             "note": str(e["why"])} for e in entries]})
    return sec


def _objective(ws: Path, pools: Sequence[str]) -> dict[str, Any]:
    from ascender import objective, slo
    from detectors.core import scope
    path = ws / objective.FILE
    sec = _section(objective.FILE, "each pool's priorities, goals, constraints, allowed "
                   "changes and SLO settings", path,
                   watched=("The change check watches this file (changes/objective_watch.py): "
                            "an edit to a pool's goals puts a rule-fitting review in Needs you."))
    try:
        doc = objective.load(ws)
    except _READ_ERRORS as exc:
        sec["problem"] = str(exc)
        return sec
    if doc is None:
        sec["lines"] = ["No objective.yaml yet: no pool has goals. `ascender objective draft` "
                        "writes the first one."]
        return sec
    try:
        cluster = scope.load_cluster(ws / "cluster.yaml")
    except (scope.ScopeError, *_READ_ERRORS) as exc:
        cluster = None
        sec["problem"] = f"not checked, as cluster.yaml can't be read: {exc}"
    if cluster is not None:
        try:
            errs = objective.checked(doc, cluster)
        except objective.ObjectiveError as exc:
            errs = [str(exc)]
        if errs:
            sec["problem"] = "; ".join(errs)
    if not isinstance(doc, Mapping):
        return sec
    sec["groups"].append({"name": "the file", "problem": None, "rows": [
        {"key": "status", "value": _text(doc.get("status")),
         "set": "file" if "status" in doc else "default", "note": None}]})
    file_pools = doc.get("pools") if isinstance(doc.get("pools"), Mapping) else {}
    for pid in sorted(set(pools) | {str(p) for p in file_pools}):
        g = file_pools.get(pid)
        if not isinstance(g, Mapping):
            sec["groups"].append({"name": _pool_name(pid, pools), "rows": [],
                                  "problem": "no goals for this pool in the file"})
            continue
        own = g.get("slo") if isinstance(g.get("slo"), Mapping) else {}
        rows = [{"key": "priorities", "value": _text(g.get("priorities")), "set": "file",
                 "note": "most important first"},
                {"key": "changes_allowed", "value": _text(g.get("changes_allowed")),
                 "set": "file" if "changes_allowed" in g else "default", "note": None},
                {"key": "constraints", "value": _text(g.get("constraints") or []),
                 "set": "file" if "constraints" in g else "default", "note": None}]
        for k, std in (("window", slo.DEFAULT_WINDOW), ("budget_days", slo.DEFAULT_BUDGET_DAYS)):
            rows.append({"key": f"slo.{k}", "value": _text(own.get(k, std)),
                         "set": "file" if k in own else "default",
                         "note": "for every goal that does not give its own"})
        for goal in g.get("goals") or []:
            if not isinstance(goal, Mapping):
                continue
            words = [f"{goal.get('metric')} {goal.get('target')}",
                     f"priority {goal.get('priority')}"]
            words += [f"{k} {_text(goal[k])}" for k in ("window", "budget_days", "tiers")
                      if k in goal]
            rows.append({"key": f"goal {goal.get('id')}", "value": "; ".join(words),
                         "set": "file", "note": _text(goal.get("what"))})
        sec["groups"].append({"name": _pool_name(pid, pools), "problem": None, "rows": rows})
    return sec


def _cost_models(ws: Path, pools: Sequence[str]) -> dict[str, Any]:
    from detectors.core import facts
    from detectors.headroom import config as hc
    folder = ws / facts.COST_MODELS_DIR
    sec = _section(f"{facts.COST_MODELS_DIR}/<pool>.yaml", "each pool's cost model: the "
                   "owner's facts, the run-wide windows and the per-entry settings", folder)
    sec["exists"] = folder.is_dir()
    for pid in pools:
        grp: dict[str, Any] = {"name": f"pool {pid} ({facts.COST_MODELS_DIR}/{pid}.yaml)",
                               "problem": None, "rows": []}
        sec["groups"].append(grp)
        try:
            cm = hc.CostModel.load(facts.cost_model_path(ws, pid))
            off = cm.entries_off()
        except (facts.FactsError, hc.ConfigError, *_READ_ERRORS) as exc:
            grp["problem"] = str(exc)
            continue
        tool = hc.setting_problems(cm.data)

        def row(key: str, problem: Optional[str], *, empty_ok: bool) -> dict[str, Any]:
            found, v = _get(cm.data, key)
            if not found or v is None:
                note = hc.empty_value_effect(key)
                return {"key": key, "value": "empty" if found else "missing", "set": "empty",
                        "note": note if found or empty_ok else f"missing: {note}"}
            return {"key": key, "value": _text(v), "set": "file", "note": problem}

        for key in hc.OWNER_VALUES:
            grp["rows"].append(row(key, hc.owner_value_problem(key, _get(cm.data, key)[1]),
                                   empty_ok=True))
        for key in hc.TOOL_SETTINGS:
            grp["rows"].append(row(key, tool.get(key), empty_ok=False))
        for key in hc.ENTRY_SETTINGS:
            why = hc.entry_setting_problem(key, _get(cm.data, key)[1])
            grp["rows"].append(row(key, None if why == "empty" else why, empty_ok=True))
        pinned = _get(cm.data, "pinned_config.values")[1]
        for name in sorted(pinned or {}) if isinstance(pinned, Mapping) else []:
            v = pinned[name]
            value = v.get("value") if isinstance(v, Mapping) else v
            day = v.get("verified_on") if isinstance(v, Mapping) else None
            grp["rows"].append({"key": f"pinned_config.values.{name}", "value": _text(value),
                                "set": "file" if value is not None else "empty",
                                "note": f"checked {day}" if day else
                                hc.empty_value_effect(f"pinned_config.values.{name}.verified_on")})
        for eid, why in sorted(off.items()):
            grp["rows"].append({"key": f"entries_off.{eid}", "value": "off", "set": "file",
                                "note": str(why)})
    return sec


def _shape(ws: Path, pools: Sequence[str]) -> dict[str, Any]:
    from ascender import shape
    path = ws / shape.CONFIG
    sec = _section(shape.CONFIG, "the workload shape check's bands, per pool", path)
    try:
        cfg, _ = shape.load_config(ws)
        raw = (_raw(path) or {}) if path.is_file() else {}
    except _READ_ERRORS as exc:
        sec["problem"] = str(exc)
        return sec
    raw_def = raw.get("defaults") or {}
    raw_pools = {str(k): v or {} for k, v in (raw.get("pools") or {}).items()}

    def rows(s: Mapping[str, Any], own: Mapping[str, Any]) -> list[dict[str, Any]]:
        # A pool's own bands: replace the defaults' bands: whole, as shape._check does.
        def src(k: str) -> str:
            return "this pool" if k in own else "file defaults" if k in raw_def else "default"
        out = [{"key": f"bands.{d}", "value": _text(s["bands"][d]), "set": src("bands"),
                "note": None} if d in s["bands"] else
               {"key": f"bands.{d}", "value": "no band", "set": src("bands"),
                "note": "measured and written; fires nothing"} for d in shape.DIMENSIONS]
        out += [{"key": k, "value": _text(s[k]), "set": src(k), "note": None}
                for k in ("new_share", "min_requests")]
        return out

    # The pools shape.yaml does not list take its defaults: (shape._settings).
    sec["groups"].append({"name": "every pool, unless it says its own", "problem": None,
                          "rows": rows(shape._settings(cfg, shape.DEFAULTS_KEY), {})})
    for pid in sorted((set(pools) | set(cfg)) - {shape.DEFAULTS_KEY}):
        sec["groups"].append({"name": _pool_name(pid, pools), "problem": None,
                              "rows": rows(shape._settings(cfg, pid), raw_pools.get(pid) or {})})
    return sec


def _recording(ws: Path) -> dict[str, Any]:
    from ascender.recorder import daily
    path = ws / "recording.yaml"
    sec = _section("recording.yaml", "the first day each group of questions is recorded", path)
    if not path.is_file():
        sec["lines"] = ["No recording.yaml: the daily run records nothing yet "
                        "(`ascender bootstrap files` writes it)."]
        return sec
    try:
        doc = _raw(path) or {}
        if not isinstance(doc, Mapping):
            raise ValueError("recording.yaml must be a mapping")
        daily.recording_start(ws)
        bad = []
        for k, v in doc.items():
            if v not in (None, ""):
                try:
                    dt.date.fromisoformat(str(v))
                except ValueError:
                    bad.append(f"{k}: {v!r} is not a day like 2026-01-31")
    except (KeyError, SystemExit) as exc:
        sec["problem"] = f"recording.yaml has no start day ({exc})"
        return sec
    except _READ_ERRORS as exc:
        sec["problem"] = str(exc)
        return sec
    if bad:
        sec["problem"] = "; ".join(bad)
    sec["groups"].append({"name": "start days", "problem": None, "rows": [
        {"key": _key(k), "value": _text(v), "set": "file" if v not in (None, "") else "empty",
         "note": None if v not in (None, "") else "not recorded"} for k, v in doc.items()]})
    return sec


def _repos(ws: Path) -> dict[str, Any]:
    from ascender.cases import versions
    path = ws / versions.REPOS_FILE
    sec = _section(versions.REPOS_FILE, "the code repos Ascender reads for each component",
                   path)
    try:
        repos = versions.load_repos(ws)
    except _READ_ERRORS as exc:
        sec["problem"] = str(exc)
        return sec
    if not repos:
        sec["lines"] = ["No code repos named: code is not looked up for a finding."]
    sec["groups"] += [{"name": f"repo {r['name']}", "problem": None, "rows": [
        {"key": "clone", "value": _text(r["clone"]), "set": "file" if r["clone"] else "empty",
         "note": None},
        {"key": "url", "value": _text(r["url"]), "set": "file" if r["url"] else "empty",
         "note": None},
        {"key": "components", "value": _text(r["components"]), "set": "file", "note": None},
        {"key": "pools", "value": _text(r["pools"]) if r["pools"] else "every pool",
         "set": "file" if r["pools"] else "default", "note": None}]} for r in repos]
    return sec


def _collect(ws: Path) -> dict[str, Any]:
    from ascender.collect import redact
    path = ws / "collect.yaml"
    sec = _section("collect.yaml", "the environment variables whose values may be stored",
                   path)
    try:
        names = redact.load_reviewed(ws)
        raw = (_raw(path) or {}) if path.is_file() else {}
    except _READ_ERRORS as exc:
        sec["problem"] = str(exc)
        return sec
    listed = "env_values" in raw if isinstance(raw, Mapping) else False
    sec["groups"].append({"name": "the file", "problem": None, "rows": [
        {"key": "env_values", "value": _text(sorted(names)),
         "set": "file" if listed else "default",
         "note": None if names else "every env value is withheld"}]})
    return sec


def _supplied(ws: Path) -> dict[str, Any]:
    from ascender.cases import versions
    path = ws / versions.SUPPLIED_FILE
    sec = _section(versions.SUPPLIED_FILE, "the versions the owner gave by hand", path)
    if not path.is_file():
        return sec
    try:
        doc = _raw(path) or []
        if not isinstance(doc, list):
            raise ValueError(f"{versions.SUPPLIED_FILE} must be a list of versions")
    except _READ_ERRORS as exc:
        sec["problem"] = str(exc)
        return sec
    sec["groups"].append({"name": "versions", "problem": None, "rows": [
        {"key": _text(x.get("component")), "value": _text(x.get("value")), "set": "file",
         "note": "; ".join(_text(x[k]) for k in ("date", "note") if x.get(k)) or None}
        for x in doc if isinstance(x, Mapping)]})
    return sec


def view(workspace: Path, pools: Sequence[str]) -> list[dict[str, Any]]:
    """One section per hand-edited file, for the pools cluster.yaml
    declares (`pools`). A file that can't be read has its loader's reason
    in `problem`; the other files still show."""
    from ascender import routers, stalls, tiers
    ws = Path(workspace)
    pools = [str(p) for p in pools]
    return [
        _watch_only(ws),
        _objective(ws, pools),
        _cost_models(ws, pools),
        _layered(ws, pools, tiers.CONFIG, "the tier check's settings", tiers.load_config,
                 tiers.pool_settings),
        _shape(ws, pools),
        _layered(ws, pools, stalls.CONFIG, "the stall check's thresholds", stalls.load_config,
                 stalls.pool_settings),
        _layered(ws, pools, routers.CONFIG, "the router check's handoff, error, latency and "
                 "recovery thresholds", routers.load_config, routers.pool_settings),
        _windows(ws, pools),
        _recording(ws),
        _repos(ws),
        _collect(ws),
        _supplied(ws),
    ]

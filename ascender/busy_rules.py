"""The busy rules pass: the unchanged rule pack on a pool's busy windows, offline.

    ascender busy rules --day D --pool P [--scratch DIR]

A rule's saved reply answers its own 24-hour question only. To judge a rule
on a busy window (ascender/busy.py), this loads the day's stored raw data
into a local Prometheus (ascender/rules/promlocal.py: the pinned build, on
127.0.0.1 only, no scrape targets), checks it against the day's saved
replies, and runs the rule pack, unchanged, once per window: `--at` the
window's end and `--lookback` its length, into scratch state, with the
pool's fitted levels (ascender/rules/replay.py). Nothing is asked of the
cluster's Prometheus.

Which rules run is decided once, at the source: each rule's `busy:` value in
`rules/generic/library.yaml`:

    judge     a share, ratio, spread or CV: its level does not depend on the
              window's length, so it is judged on the window
    context   a count with levels per day: the busy figure is "N of the day's
              M fell in busy windows" (not known when a window gives no
              number); it raises no flag
    skip      it defines busy itself, or is a setup check
    not yet   it reads one instant; it needs a window in its question first

Steps:

1. The day's `pressure` windows, up to `max_rule_windows` (3), longest
   first. None: nothing runs.
2. The raw data of the rules' metrics (and the day before when a question
   reaches back past midnight) goes into the local Prometheus.
3. The check: every saved counter-rate question of the day is asked again.
   If any differs by more than 1%, or none could be asked, every busy rule
   result that day is "not known: the local copy did not answer like the
   real one". It is never assumed.
4. The rule pack runs per window. No drift test: baselines are whole-day
   figures.
5. Each window's verdicts go to
   `verdict/<pool>/rule_pack_busy/<window id>/verdicts.json`, the summary
   to `verdict/busy-rules.json`.

A `judge` rule is flagged (flag source `busy`, watch-only until turned on)
when it is warn or crit in a busy window but ok on the day, or crit in a
busy window when the day was softened to warn.

This module starts no program itself: promlocal.py starts the pinned
Prometheus and promtool, and replay.py the rule pack. The tick never runs it
(it says when it is due).
"""
from __future__ import annotations

import json
import shutil
import tempfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

import yaml

from ascender import busy as busymod
from ascender.recorder import traffic_carry
from ascender.rules import discover, promlocal, replay as rp
from detectors.core import facts, files, scope

SCHEMA = "busy-rules/1"
JUDGE, CONTEXT, SKIP, NOT_YET = "judge", "context", "skip", "not yet"
FIRES = ("warn", "crit")
OUT_DIR = "rule_pack_busy"
NOT_ALIKE = "the local copy did not answer like the real one"


class BusyRulesError(RuntimeError):
    pass


def rule_modes(lib: Any = None) -> dict[str, str]:
    """rule ID -> its `busy:` value in the library."""
    from ascender.rules import library
    lib = lib or library.load()
    return {rid: r.busy for rid, r in lib.rules.items() if r.busy}


def choose(wins: Sequence[Mapping[str, Any]], n: int) -> list[Mapping[str, Any]]:
    """Up to n windows, longest first (the earliest on a tie), in time order."""
    best = sorted(wins, key=lambda w: (-(w["end"] - w["start"]), w["start"]))[:n]
    return sorted(best, key=lambda w: w["start"])


def _moment(t: float) -> str:
    return datetime.fromtimestamp(t, tz=timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _alike(check: Optional[Mapping[str, Any]]) -> tuple[bool, str]:
    if not check:
        return False, "no saved reply of the day could be asked again"
    ex = check.get("exact") or {}
    if not ex.get("asked"):
        return False, ("no saved counter-rate question of the day could be asked again, so "
                       "the local copy is not checked")
    if ex.get("same") != ex.get("asked"):
        return False, (f"{ex.get('asked', 0) - ex.get('same', 0)} of {ex.get('asked')} saved "
                       "counter-rate answers differ by more than "
                       f"{promlocal.REL_TOL * 100:g}%")
    return True, f"{ex.get('same')} of {ex.get('asked')} saved counter-rate answers the same"


def _row(v: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    if v is None:
        return None
    return {"verdict": v.get("verdict"), "value": v.get("value"),
            "value_fmt": v.get("value_fmt"),
            **({"downgraded": True} if v.get("downgrade_applied") else {})}


def judge_rules(modes: Mapping[str, str], day_rows: Mapping[str, Any],
                per_window: Mapping[str, Mapping[str, Any]], catalog: Mapping[str, Any]
                ) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """({rule: its busy result}, flags). `per_window`: window id -> {rule: row}."""
    rules: dict[str, Any] = {}
    flags: list[dict[str, Any]] = []
    for rid in sorted(modes):
        mode = modes[rid]
        d = day_rows.get(rid)
        wins = {wid: rows.get(rid) for wid, rows in sorted(per_window.items())}
        entry: dict[str, Any] = {"busy": mode, "day": d, "windows": wins}
        got = [w for w in wins.values() if w and w.get("verdict")]
        if mode == CONTEXT:
            # Every window must give a number: a window not known makes the
            # busy part of the day not known, never a smaller sum.
            vals = [w.get("value") for w in wins.values()
                    if w and isinstance(w.get("value"), (int, float))]
            unread = [wid for wid, w in wins.items()
                      if not (w and isinstance(w.get("value"), (int, float)))]
            dv = (d or {}).get("value")
            if vals and unread:
                entry["words"] = f"not known: no value from {', '.join(unread)}"
            elif vals and isinstance(dv, (int, float)):
                entry["in_busy"] = round(sum(vals), 6)
                entry["of_day"] = dv
                entry["words"] = (f"{sum(vals):g} of the day's {dv:g} fell in busy windows")
            else:
                entry["words"] = "not known: no value from the day or the windows"
            rules[rid] = entry
            continue
        levels = [w["verdict"] for w in got]
        worst = ("crit" if "crit" in levels else "warn" if "warn" in levels
                 else levels[0] if levels else None)
        entry["worst"] = worst
        dverd = (d or {}).get("verdict")
        why = None
        if worst in FIRES and dverd == "ok":
            why = f"{worst} in a busy window, ok over the day"
        elif worst == "crit" and dverd == "warn" and (d or {}).get("downgraded"):
            why = "crit in a busy window, while the day was softened to warn (a quiet day)"
        if why:
            hit = [wid for wid, w in wins.items() if w and w.get("verdict") in FIRES]
            info = catalog.get(rid) or {}
            vals = ", ".join(f"{wid} {wins[wid].get('value_fmt') or wins[wid].get('value')}"
                             for wid in hit)
            entry["flag"] = why
            flags.append({"rule": info.get("id", rid),
                          "component": info.get("component", "unknown-rule"),
                          "title": info.get("title"), "level": worst,
                          "value": next((wins[w].get("value") for w in hit), None),
                          "windows": hit,
                          "summary": (f"{why}: day {(d or {}).get('value_fmt') or dverd}; "
                                      f"busy {vals}")})
        rules[rid] = entry
    return rules, flags


def run(workspace: Path, day: str, pool_id: str, *, scratch: Optional[Path] = None,
        rules: Optional[Path] = None, fitted: Optional[Path] = None,
        only: Sequence[str] = (), tools: Optional[Mapping[str, Path]] = None,
        say: Callable[[str], None] = lambda s: None) -> dict[str, Any]:
    """The busy rules pass for one pool and day. Writes the window verdicts
    and verdict/busy-rules.json; returns the pool's part of it."""
    from detectors.rule_pack import run_rules
    from ascender import signals
    ws = Path(workspace).resolve()
    cluster = scope.load_cluster(ws / "cluster.yaml")
    if pool_id not in cluster.pool_ids():
        raise BusyRulesError(f"pool {pool_id!r} is not in cluster.yaml")
    bdoc = busymod.read(ws, day)
    if bdoc is None:
        bdoc, _ran = busymod.run(ws, day, cluster=cluster)
    bpool = (bdoc.get("pools") or {}).get(pool_id) or {}
    config, _digest = busymod.load_config(ws)
    s = busymod.pool_settings(config, pool_id)
    modes = rule_modes()
    if only:
        modes = {rid: modes.get(rid, JUDGE) for rid in only}
    modes = {rid: m for rid, m in modes.items() if m in (JUDGE, CONTEXT)}
    wins = (bpool.get("sets") or {}).get("pressure") or []
    out: dict[str, Any] = {"busy_file": f"snapshots/{day}/verdict/{busymod.FILE}",
                           "rules_run": sorted(modes)}
    if not wins:
        res = bpool.get("result")
        out.update(result="none" if res == "none" else "not known",
                   why=(busymod.none_words(bpool) if res == "none"
                        else f"busy periods not known: {bpool.get('why')}"),
                   windows=[], rules={}, flags=[])
        return _save(ws, day, cluster.cluster_id, pool_id, out)
    chosen = choose(wins, s["max_rule_windows"])
    out["windows"] = [{"id": w["id"], "start_text": w["start_text"],
                       "end_text": w["end_text"], "at": _moment(w["end"]),
                       "lookback": f"{int(w['end'] - w['start'])}s"} for w in chosen]
    if len(chosen) < len(wins):
        out["windows_left_out"] = [w["id"] for w in wins if w not in chosen]
    tools = tools or promlocal.installed()
    if not tools:
        raise promlocal.ToolError("prometheus and promtool are not installed: run "
                                  "`ascender rules tools install` first")
    own_scratch = scratch is None
    scratch = Path(scratch or tempfile.mkdtemp(prefix="ascender-busy-rules-")).resolve()
    try:
        rp.check_scratch(ws, scratch)
        res = _pass(ws, day, pool_id, cluster, scratch, rules, fitted, modes, chosen, tools,
                    run_rules, say)
    finally:
        if own_scratch:
            shutil.rmtree(scratch, ignore_errors=True)
    out.update(res)
    if out.get("result") == "judged":
        catalog = signals.rule_catalog(extra_dir=signals.approved_dir_for(ws, day))
        record = rp.record_of(ws, day, pool_id) or {}
        day_rows = {str(v["id"]): _row(v) for v in record.get("verdicts") or [] if v.get("id")}
        out["day_verdicts"] = ("verdict of record" if record else
                               "not known: the day has no rule pack verdict of record")
        out["rules"], out["flags"] = judge_rules(modes, day_rows, res["per_window"], catalog)
        del out["per_window"]
    else:
        out.update(rules={rid: {"busy": m, "result": "not known", "why": out.get("why")}
                          for rid, m in sorted(modes.items())}, flags=[])
    return _save(ws, day, cluster.cluster_id, pool_id, out)


def _pass(ws: Path, day: str, pool_id: str, cluster: Any, scratch: Path,
          rules: Optional[Path], fitted: Optional[Path], modes: Mapping[str, str],
          chosen: Sequence[Mapping[str, Any]], tools: Mapping[str, Path], run_rules: Any,
          say: Callable[[str], None]) -> dict[str, Any]:
    rules_dir, _replaced, _added = rp.build_rules_dir(scratch / "rules", rules)
    templates = {r.id: r for r in run_rules.load_rules(rules_dir)}
    missing = sorted(r for r in modes if r not in templates)
    if missing:
        raise BusyRulesError(f"not in the rule pack: {', '.join(missing)}")
    run = list(modes)
    for rid in run:
        run += [r for r in templates[rid].requires if r not in run]
    queries = [q for rid in run
               for q in templates[rid].all_queries_including_guards_and_corroborate()]
    need = sorted(set().union(*[promlocal.metric_names(q) for q in queries])
                  | set(promlocal.TRAFFIC_METRICS))
    longest = max(int(w["end"] - w["start"]) for w in chosen)
    back = promlocal.days_back(queries, f"{longest}s")
    stored = discover.pool_days(ws, cluster.pool(pool_id).namespace)
    want = [(date.fromisoformat(day) - timedelta(days=i)).isoformat()
            for i in range(back, -1, -1)]
    load = [d for d in want if d in stored]
    if day not in load:
        return {"result": "not known", "why": f"no stored raw data for {day} on this pool"}
    raw = {m: any((ws / "snapshots" / d / "series" / discover.metric_dir(m)).is_dir()
                  for d in load) for m in need}
    loaded = promlocal.build_tsdb(tools, ws, cluster, pool_id, load,
                                  [m for m in need if raw[m]], scratch / "local", say=say)
    over = yaml.safe_load(Path(fitted).read_text(encoding="utf-8")) if fitted else None
    token = scratch / "local" / "token"
    files.atomic_write_text(token, "local-replay\n")
    per_window: dict[str, dict[str, Any]] = {}
    out: dict[str, Any] = {"prometheus": promlocal.VERSION, "loaded_days": load,
                           "metrics_with_no_raw_data": sorted(m for m, ok in raw.items()
                                                              if not ok)}
    snap = ws / "snapshots" / day
    with promlocal.serve(tools, Path(loaded["tsdb"]), scratch / "local") as url:
        say(f"local Prometheus at {url}")
        check = None
        if (snap / "replies" / "replies.jsonl").is_file():
            check = promlocal.check_day(url, ws, day, pool_id, {m for m in need if raw[m]},
                                        load[0])
        ok, words = _alike(check)
        out["check"] = {"alike": ok, "words": words,
                        **({k: check[k] for k in ("exact", "approximate")} if check else {})}
        if not ok:
            return dict(out, result="not known", why=f"{NOT_ALIKE}: {words}")
        for w in chosen:
            wid = w["id"]
            cy = rp.stage_workspace(scratch / "ws" / wid, rp.day_config(ws, day), pool_id, over)
            # No drift test: the baselines are whole-day figures, so the
            # scratch copy's baselines for this pool are empty.
            files.atomic_write_text(cy.parent / facts.BASELINES_DIR / pool_id / "rule-pack.yaml",
                                    f"schema: baselines/1\npool: {pool_id}\nrules: {{}}\n")
            env = rp._env()
            env.update({"PROM_URL": url, "PROM_TOKEN_FILE": str(token)})
            state = scratch / "state" / wid / pool_id / "rule_pack"
            state.mkdir(parents=True)
            say(f"{wid}: the rule pack at {_moment(w['end'])}, lookback "
                f"{int(w['end'] - w['start'])}s")
            # The day keeps its traffic form (a legacy day as before; a pods
            # day with its carry, or none when its carry file cannot be
            # used: the note says so, once).
            form, prev, carry_note = traffic_carry.replay_inputs(ws, day, scratch / "ws" / wid)
            if carry_note and "traffic_carry" not in out:
                out["traffic_carry"] = carry_note
                say(f"{day}: {carry_note}")
            doc, log = rp.run_day(cluster_yaml=cy, pool_id=pool_id, snapshot=None,
                                  moment=_moment(w["end"]), state=state,
                                  out=scratch / "out" / wid, rules_dir=rules_dir, only=run,
                                  cwd=scratch, env=env, run_kind="live",
                                  lookback=f"{int(w['end'] - w['start'])}s",
                                  traffic_form=form, traffic_previous=prev)
            files.atomic_write_text(scratch / "logs" / f"{wid}.txt", log)
            if doc is not None:
                dest = snap / "verdict" / pool_id / OUT_DIR / wid / "verdicts.json"
                files.atomic_write_text(dest, json.dumps(doc, indent=1, sort_keys=True,
                                                         default=str) + "\n")
            got = {str(v["id"]): v for v in (doc or {}).get("verdicts") or [] if v.get("id")}
            per_window[wid] = {rid: (_row(got.get(rid)) if doc is not None else
                                     {"verdict": None, "why": "the rule pack wrote no output"})
                               for rid in modes}
    return dict(out, result="judged", per_window=per_window)


def _save(ws: Path, day: str, cluster_id: str, pool_id: str, pool_doc: Mapping[str, Any]
          ) -> dict[str, Any]:
    from ascender.snapshot import manifest
    path = busymod.rules_path_for(ws, day)
    doc = busymod.read_rules(ws, day) or {"schema": SCHEMA, "snapshot_id": day,
                                          "cluster_id": cluster_id, "pools": {}}
    doc["pools"][pool_id] = dict(pool_doc)
    files.atomic_write_text(path, json.dumps(doc, indent=1, sort_keys=True, default=str) + "\n")
    manifest.refresh_files(path.parents[1])
    return doc["pools"][pool_id]


def lines(pool_id: str, res: Mapping[str, Any]) -> list[str]:
    if res.get("result") != "judged":
        return [f"{pool_id}: busy rules not known ({res.get('why')})"
                if res.get("result") == "not known" else f"{pool_id}: {res.get('why')}"]
    out = [f"{pool_id}: {len(res.get('rules_run') or [])} rule(s) on "
           f"{len(res.get('windows') or [])} busy window(s) "
           f"({', '.join(w['start_text'] + '-' + w['end_text'] for w in res['windows'])} UTC); "
           f"local check: {(res.get('check') or {}).get('words')}"]
    if res.get("traffic_carry"):
        out.append(f"{pool_id}   {res['traffic_carry']}")
    for f in res.get("flags") or []:
        out.append(f"{pool_id}   flag {f['rule']}: {f['summary']}")
    for rid, r in sorted((res.get("rules") or {}).items()):
        if r.get("busy") == CONTEXT and r.get("words"):
            out.append(f"{pool_id}   {rid} (context): {r['words']}")
    return out

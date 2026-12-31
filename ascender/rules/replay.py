"""Replay a changed rule on every stored day, from the day's saved replies.

    ascender rules replay --pool P [--rules DIR] [--fitted FILE] [--only IDS]
                          [--from D] [--to D] [--scratch DIR]

The real rule pack runs, unchanged, once per stored day, oldest first, as a
what-if run from the day's saved replies: no network, no token. It runs on a
scratch copy, never on the real state:

    <scratch>/ws/cluster.yaml          the cluster.yaml the day's verdict ran with
    <scratch>/ws/rules/fitted.yaml     that day's fit, with --fitted's pool entries on top
    <scratch>/ws/baselines/...         that day's baselines
    <scratch>/rules/                   the rule pack's rules, with --rules on top
    <scratch>/state/<pool>/rule_pack/  the state before the first day. A what-if
                                       run leaves it alone (the rule pack's verdicts
                                       never read it), so every day sees the same
    <scratch>/out/<day>/               each day's output

`--rules DIR` holds rule files in the rule pack's format. A rule with the ID
of a pack rule replaces it; a new ID is added. `--fitted FILE` is a
fitted.yaml whose pool entries replace that day's (a new rule needs one, or it
is "not fitted" and asks nothing), and whose pool `prefix_producers`, when
given, replaces the day's.

For each day and each replayed rule: the verdict, the value, and the
verdict of record beside it. A rule whose question was never saved shows
"reply not recorded": it needs the local Prometheus (`ascender rules replay
--local`, promlocal.py). A day without 7 stored days before it is marked
"partial 7d": the chain's history there is short.

The program is started only through ascender.detect (tool_argv, start_tool):
the rule pack's own entry point, `python -I detector_boot.py ... run`.
"""
from __future__ import annotations

import json
import os
import shutil
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

import yaml

from ascender.rules import discover
from detectors.core import facts, files, scope

SCHEMA = "rule-replay/1"
PACK_RULES = Path(__file__).resolve().parents[2] / "detectors" / "rule_pack" / "rules"
DRAFT_FILE = "90-drafts.yaml"
FIRES = ("warn", "crit")
NOT_RECORDED = "not_recorded"
WEEK = 7


class ReplayError(RuntimeError):
    pass


# --------------------------------------------------------------------------- #
# Inputs
# --------------------------------------------------------------------------- #


def _rule_entries(folder: Path) -> list[dict[str, Any]]:
    out = []
    for f in sorted(Path(folder).glob("*.yaml")):
        doc = yaml.safe_load(f.read_text(encoding="utf-8")) or []
        if not isinstance(doc, list):
            raise ReplayError(f"{f}: a rule file is a YAML list of rules")
        out += [r for r in doc if isinstance(r, Mapping)]
    return out


def build_rules_dir(dest: Path, drafts: Optional[Path]) -> tuple[Path, list[str], list[str]]:
    """The pack's rules with the drafts on top: (dir, replaced IDs, added IDs).
    The pack's own files are copied byte for byte; a replaced rule is taken
    out of its file and the draft version goes in DRAFT_FILE."""
    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest)
    dest.mkdir(parents=True)
    draft = _rule_entries(drafts) if drafts else []
    ids = [str(r.get("id")) for r in draft]
    if len(set(ids)) != len(ids):
        raise ReplayError("the draft rules repeat an ID")
    replaced: list[str] = []
    for f in sorted(PACK_RULES.glob("*.yaml")):
        text = f.read_text(encoding="utf-8")
        doc = yaml.safe_load(text) or []
        mine = [str(r.get("id")) for r in doc if isinstance(r, Mapping)]
        hit = [i for i in mine if i in ids]
        if not hit:
            files.atomic_write_text(dest / f.name, text)
            continue
        replaced += hit
        kept = [r for r in doc if str(r.get("id")) not in ids]
        files.atomic_write_text(dest / f.name, yaml.safe_dump(kept, sort_keys=False))
    added = [i for i in ids if i not in replaced]
    if draft:
        files.atomic_write_text(dest / DRAFT_FILE, yaml.safe_dump(draft, sort_keys=False))
    return dest, replaced, added


#: Pool-level keys of a fitted.yaml overlay that replace the day's own
#: (beside the per-rule entries).
POOL_OVERLAY_KEYS = ("prefix_producers",)


def _fit_overlay(base: Mapping[str, Any], over: Optional[Mapping[str, Any]],
                 pool_id: str) -> dict[str, Any]:
    doc = json.loads(json.dumps(base))
    if over:
        entry = (over.get("pools") or {}).get(pool_id) or {}
        doc["pools"][pool_id]["rules"].update(entry.get("rules") or {})
        for key in POOL_OVERLAY_KEYS:
            if key in entry:
                doc["pools"][pool_id][key] = json.loads(json.dumps(entry[key], default=str))
    return doc


def day_config(workspace: Path, day: str) -> Path:
    """The folder that holds the cluster.yaml and facts the day's verdict ran
    with, else the workspace itself (a day with no verdict of record)."""
    saved = Path(workspace) / "snapshots" / day / "verdict" / "config"
    return saved if (saved / "cluster.yaml").is_file() else Path(workspace)


def _cluster_text(src: Path) -> str:
    from ascender.recorder import lists
    if src.parent.name == "config":
        return (src / "cluster.yaml").read_text(encoding="utf-8")
    return lists.cluster_names_text(src / "cluster.yaml")


def stage_workspace(dest: Path, src: Path, pool_id: str,
                    fitted_over: Optional[Mapping[str, Any]]) -> Path:
    """A scratch workspace: cluster.yaml and facts from `src`, the fit with
    the overlay on top. Returns its cluster.yaml."""
    dest = Path(dest)
    if dest.exists():
        shutil.rmtree(dest)
    facts.copy_facts(src, dest)
    files.atomic_write_text(dest / "cluster.yaml", _cluster_text(src))
    fit = yaml.safe_load(facts.fitted_path(dest).read_text(encoding="utf-8"))
    fit = _fit_overlay(fit, fitted_over, pool_id)
    facts.fitting_from_dict(fit, pool_id, "replay fit")   # refuse a bad overlay now
    files.atomic_write_text(facts.fitted_path(dest), yaml.safe_dump(fit, sort_keys=False))
    return dest / "cluster.yaml"


def state_before(workspace: Path, day: str, pool_id: str) -> Optional[Path]:
    """The rule pack's state for `pool_id` before `day`: the previous day's
    state-after, or the copy of the seed the pool started from that day.
    None: start empty (an empty seed, a first day in the old form, or no
    verdict of record for `day`)."""
    from ascender.snapshot import verdict
    return verdict.state_before_path(workspace, day, pool_id, "rule_pack")


def partial_7d(day: str, stored: Iterable[str]) -> Optional[str]:
    """Why `day` is "partial 7d", or None: fewer than 7 stored days in the 7
    days before it."""
    d = date.fromisoformat(day)
    want = {(d - timedelta(days=i)).isoformat() for i in range(1, WEEK + 1)}
    have = sorted(want & set(stored))
    if len(have) < WEEK:
        return f"partial 7d: {len(have)} of the {WEEK} days before it are stored"
    return None


# --------------------------------------------------------------------------- #
# Running
# --------------------------------------------------------------------------- #


def _env() -> dict[str, str]:
    env = {k: v for k, v in os.environ.items()
           if not k.startswith(("PROM_", "REQUESTS_CA_BUNDLE"))}
    return env


def run_day(*, cluster_yaml: Path, pool_id: str, snapshot: Optional[Path], moment: str,
            state: Path, out: Path, rules_dir: Path, only: Sequence[str] = (),
            cwd: Path, env: Optional[Mapping[str, str]] = None,
            run_kind: str = "whatif", timeout: float = 1800.0,
            lookback: Optional[str] = None, traffic_form: Optional[str] = None,
            traffic_previous: Optional[Path] = None) -> tuple[Optional[dict], str]:
    """Run the rule pack once. (its verdicts.json, or None; the log).
    `lookback`: the rule pack's global $LOOKBACK (a busy window's length,
    ascender/busy_rules.py); None: each rule's own. `traffic_form` and
    `traffic_previous`: a stored day replayed live keeps its traffic form
    and history (ascender.recorder.traffic_carry.replay_inputs)."""
    from ascender import detect
    args = detect.tool_args(cluster_path=cluster_yaml, pool_id=pool_id, state=state, out=out,
                            moment=moment, run_kind=run_kind, snapshot=snapshot)
    args += ["--rules-dir", str(rules_dir)]
    if traffic_form is not None:
        args += ["--traffic-form", traffic_form]
    if traffic_previous is not None:
        args += ["--traffic-previous", str(traffic_previous)]
    if only:
        args += ["--only", ",".join(only)]
    if lookback is not None:
        args += ["--lookback", str(lookback)]
    argv = detect.tool_argv("rule_pack", args)
    launch = detect.start_tool(argv, programs=detect.default_programs(), cwd=cwd,
                               timeout=timeout, env=dict(env) if env is not None else _env())
    found = sorted(Path(out).rglob("verdicts.json"))
    doc = json.loads(found[-1].read_text(encoding="utf-8")) if len(found) == 1 else None
    log = (launch.stdout or "") + (launch.stderr or "")
    if launch.failed_to:
        log += f"\n{launch.failed_to}: {launch.reason}"
    return doc, log


def _moment(snapshot: Path) -> str:
    rec = json.loads((snapshot / "snapshot.json").read_text(encoding="utf-8")) \
        if (snapshot / "snapshot.json").is_file() else {}
    return str(rec.get("moment") or f"{snapshot.name}T23:59:59Z")


def _row(v: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    if v is None:
        return None
    out = {"verdict": v.get("verdict"), "value": v.get("value"), "value_fmt": v.get("value_fmt")}
    if v.get("sub_verdicts"):
        out["by_label"] = {s.get("label"): s.get("value") for s in v["sub_verdicts"]}
    if v.get("verdict") == NOT_RECORDED or v.get("replies_not_recorded"):
        out["reply"] = "reply not recorded"
    return out


def record_of(workspace: Path, day: str, pool_id: str) -> Optional[dict[str, Any]]:
    p = Path(workspace) / "snapshots" / day / "verdict" / pool_id / "rule_pack" / "verdicts.json"
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def check_scratch(ws: Path, scratch: Path) -> None:
    """A replay writes only to an empty scratch folder: never the workspace
    itself, its snapshots or its real detector state."""
    if scratch == ws:
        raise ReplayError("the scratch folder must not be the workspace itself")
    for real in (ws / "snapshots", ws / "tool-state"):
        if scratch == real or real in scratch.parents:
            raise ReplayError(f"the scratch folder must not be inside {real}")
    if scratch.exists() and any(scratch.iterdir()):
        raise ReplayError(f"{scratch} is not empty; give an empty scratch folder")


def replay(workspace: Path, pool_id: str, *, scratch: Path, rules: Optional[Path] = None,
           fitted: Optional[Path] = None, only: Sequence[str] = (),
           days: Optional[Sequence[str]] = None, say=lambda s: None) -> dict[str, Any]:
    """Replay on every stored day with saved replies (or `days`), oldest
    first, as one chain on `scratch`. Returns the result and writes it to
    <scratch>/replay.json."""
    ws = Path(workspace).resolve()
    scratch = Path(scratch).resolve()
    check_scratch(ws, scratch)
    cluster = scope.load_cluster(ws / "cluster.yaml")
    if pool_id not in cluster.pool_ids():
        raise ReplayError(f"pool {pool_id!r} is not in cluster.yaml")
    stored = discover.stored_days(ws, need="replies/replies.jsonl")
    days = list(days) if days else stored
    missing = [d for d in days if d not in stored]
    if missing:
        raise ReplayError(f"no saved replies for {', '.join(missing)}")
    days = sorted(days)
    rules_dir, replaced, added = build_rules_dir(scratch / "rules", rules)
    over = yaml.safe_load(Path(fitted).read_text(encoding="utf-8")) if fitted else None
    if over is not None:
        facts.fitting_from_dict(over, pool_id, str(fitted))
    watch = list(only) or (replaced + added)
    state = scratch / "state" / pool_id / "rule_pack"
    # No stored day with saved replies: nothing to replay, an empty result
    # (drafts.py and change.py report that as a gap).
    first = state_before(ws, days[0], pool_id) if days else None
    if first is not None:
        # Writable, as reproduce copies it: a seed's own folder is read only.
        from ascender.snapshot import seeds
        seeds.copy_tool(first, state)
    else:
        state.mkdir(parents=True)
    result_days = []
    for day in days:
        snap = ws / "snapshots" / day
        cy = stage_workspace(scratch / "ws" / day, day_config(ws, day), pool_id, over)
        out = scratch / "out" / day
        say(f"{day}: rule pack from the saved replies")
        doc, log = run_day(cluster_yaml=cy, pool_id=pool_id, snapshot=snap, moment=_moment(snap),
                           state=state, out=out, rules_dir=rules_dir, only=(), cwd=scratch)
        files.atomic_write_text(scratch / "logs" / f"{day}.txt", log)
        rec = record_of(ws, day, pool_id)
        got = {v["id"]: v for v in (doc or {}).get("verdicts") or []}
        had = {v["id"]: v for v in (rec or {}).get("verdicts") or []}
        ids = watch or sorted(got)
        rows = {rid: {"replay": _row(got.get(rid)), "record": _row(had.get(rid))} for rid in ids}
        same_others = None
        if rec is not None and doc is not None:
            same_others = sorted(rid for rid in had if rid not in watch and rid in got and
                                 (_row(had[rid]) or {}).get("verdict") !=
                                 (_row(got[rid]) or {}).get("verdict"))
        result_days.append({
            "day": day, "ran": doc is not None,
            "partial_7d": partial_7d(day, stored),
            "verdict_of_record": rec is not None,
            "rules": rows,
            "others_that_moved": same_others,
            "replies_not_recorded": (doc or {}).get("replies_not_recorded"),
            "counts": (doc or {}).get("counts")})
    summary = summarize(result_days, watch)
    res = {"schema": SCHEMA, "pool_id": pool_id, "cluster_id": cluster.cluster_id,
           "days": days, "replaced": replaced, "added": added, "watched": watch,
           "rules_from": str(rules) if rules else None,
           "fitted_from": str(fitted) if fitted else None,
           "summary": summary, "by_day": result_days}
    files.atomic_write_text(scratch / "replay.json",
                            json.dumps(res, indent=1, sort_keys=True, default=str) + "\n")
    return res


def summarize(by_day: Sequence[Mapping[str, Any]], watch: Sequence[str]) -> dict[str, Any]:
    out = {}
    for rid in watch:
        verdicts = {d["day"]: ((d["rules"].get(rid) or {}).get("replay") or {}).get("verdict")
                    for d in by_day}
        not_rec = [day for day, v in verdicts.items() if v == NOT_RECORDED]
        fired = [day for day, v in verdicts.items() if v in FIRES]
        changed = [d["day"] for d in by_day if d["verdict_of_record"] and
                   ((d["rules"].get(rid) or {}).get("record") or {}).get("verdict")
                   != ((d["rules"].get(rid) or {}).get("replay") or {}).get("verdict")]
        out[rid] = {"verdicts": verdicts, "fired_on": fired, "reply_not_recorded_on": not_rec,
                    "differs_from_record_on": changed,
                    "next_step": ("replay it through a local Prometheus loaded with the "
                                  "stored raw data (ascender rules replay --local)"
                                  if not_rec else None)}
    return out


def lines(res: Mapping[str, Any]) -> list[str]:
    if not res["days"]:
        return [f"Replayed 0 days for pool {res['pool_id']}: no stored day has saved replies"]
    out = [f"Replayed {len(res['days'])} day(s) for pool {res['pool_id']}: "
           f"{res['days'][0]} .. {res['days'][-1]}"]
    if res["replaced"] or res["added"]:
        out.append(f"Changed rules: {', '.join(res['replaced']) or 'none'}; new rules: "
                   f"{', '.join(res['added']) or 'none'}")
    for d in res["by_day"]:
        flags = [d["partial_7d"]] if d["partial_7d"] else []
        if not d["ran"]:
            flags.append("the rule pack wrote no output (see logs/)")
        if d["others_that_moved"]:
            flags.append(f"other rules moved: {', '.join(d['others_that_moved'])}")
        cells = []
        for rid, r in d["rules"].items():
            rp = r["replay"] or {}
            rc = r["record"] or {}
            word = rp.get("reply") or rp.get("verdict") or "no verdict"
            cells.append(f"{rid}={word}" + (f" (record {rc.get('verdict')})" if rc else ""))
        out.append(f"  {d['day']}: {'; '.join(cells)}" + (f"  [{'; '.join(flags)}]" if flags else ""))
    for rid, s in res["summary"].items():
        out.append(f"{rid}: fired on {len(s['fired_on'])} day(s); differs from the record on "
                   f"{len(s['differs_from_record_on'])}; reply not recorded on "
                   f"{len(s['reply_not_recorded_on'])}" + (f". Next: {s['next_step']}"
                                                          if s["next_step"] else ""))
    return out

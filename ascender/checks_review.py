"""The one-time checks question: which of the six new checks stay on (issue
#192, points 5 and 6).

Six checks start watch-only (signals.NEW_SOURCES): their flags are saved,
but they open no finding until the owner names them under `turned_on:` in
rules/watch-only.yaml. Setup turns four of them on for a new workspace
and leaves tiers and busy only watching (signals.SETUP_OFF). Either way
the owner is asked once, with what each check found, and picks which stay
on:

- **A new workspace (point 5).** Setup turned the checks on. Once a week of
  days is stored, this is the look-back: what each check found in the
  first week. The owner keeps them, turns some off, or turns tiers and
  busy on.
- **A workspace set up before (point 6).** Some checks are still off. At
  the next tick with a week of days stored, the same item lists what each
  one would have opened, from the watch-only flags already saved in
  signals/<day>.json. The owner picks which to turn on.

A workspace where all six are on and setup did not turn them on (the owner
did it by hand) is not asked.

**What the item shows.** For each check, whether it is on now and the
flags it raised on the last 7 days with flags saved (signals/<day>.json),
by pool. For a pool with no shape band set, the shape check can raise only
a new tier or model, so the item also tries the default bands
(shape.DEFAULT_BANDS) on those days, in memory, and says what they would
have fired. Shape needs 4 of the 7 days before a day and 2 days in a row
outside a band, so in the first week it can fire only on the last days.

**The answer.** `keep`: nothing changes. `all-on`: all six on. `pick`:
only the checks `value:` lists are on (`value: slo, tiers`; `value: none`
turns all six off). rules/watch-only.yaml is written whole, keeping its
per-pool entries, with a dated copy of the old file. Turning shape on when
there is no shape.yaml also writes shape.yaml with the default bands. One
`checks-changed` event says who, the source and what changed. A person's
answer, so it is refused unattended (the answer waits for a session). The
answer is acted on by ascender.checks_answer, which the tick never imports.

Asked once: an item of this kind that exists, in any state, means the
question was asked. Later the owner edits `turned_on:` by hand.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ascender import inbox, ledger, shape, signals
from detectors.core import scope

KIND = "checks-review"
BY = "ascender tick"
#: The event setup's files step writes (ascender.bootstrap.files WRITTEN).
SETUP_WRITTEN = "bootstrap-files-written"
CHECKS = tuple(signals.NEW_SOURCES)
#: Days with flags saved before the question is asked, and how far it looks back.
WEEK = 7
#: How many example flags each check shows.
EXAMPLES = 3
WHAT = {"slo": "the SLO check: missed hourly goal windows and error budget, per tier",
        "shape": "the traffic shape check: request rate, prompt and answer sizes, tier and "
                 "model mix against the week before",
        "tiers": "the tier check: priority tiers squeezed at busy moments",
        "stalls": "the stall check: vLLM servers that hung while holding requests",
        "routers": "the router check: which router served each pool, and how each takeover "
                   "went",
        "busy": "the busy-period check: each pool's busy windows, and the goals and rules "
                "judged on them"}
CHOICES = [
    {"choice": "keep", "means": "leave each check as it is now"},
    {"choice": "all-on", "means": "turn all six on: each opens findings"},
    {"choice": "pick", "means": "have on only the checks you list in `value:` (for example "
                                "`value: slo, tiers`; `value: none` turns all six off); the "
                                "others only watch"},
]


class ChecksError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# When to ask
# --------------------------------------------------------------------------- #


def asked(ws: Path) -> Optional[str]:
    """The item that asked already (any state), or None."""
    for it in inbox.items(ws):
        if it.get("kind") == KIND:
            return str(it["item_id"])
    return None


def flag_days(ws: Path, up_to: str) -> list[str]:
    """The days with flags saved (signals/<day>.json), up to and with `up_to`."""
    root = Path(ws) / signals.SIGNALS_DIR
    out = []
    for p in sorted(root.glob("*.json")) if root.is_dir() else []:
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", p.stem) and p.stem <= up_to:
            out.append(p.stem)
    return out


def set_up_on(ws: Path) -> bool:
    """Setup wrote rules/watch-only.yaml (the bootstrap files event says so)."""
    for e in ledger.read(ledger.workspace_events(ws)):
        if e.get("kind") == SETUP_WRITTEN and \
                str(signals.WATCH_ONLY) in ((e.get("detail") or {}).get("written") or []):
            return True
    return False


def due(ws: Path, snap_id: str) -> tuple[bool, str]:
    """(ask now, why or why not)."""
    ws = Path(ws)
    if asked(ws):
        return False, f"asked already ({asked(ws)})"
    days = flag_days(ws, snap_id)
    if len(days) < WEEK:
        return False, f"{len(days)} of {WEEK} days with flags stored"
    on = signals.load_turned_on(ws)
    if set(CHECKS) <= on and not set_up_on(ws):
        return False, "all six are on, turned on by hand"
    return True, "a week of days is stored"


# --------------------------------------------------------------------------- #
# What each check found
# --------------------------------------------------------------------------- #


def _flag_words(sig: Mapping[str, Any]) -> str:
    return f"{sig.get('pool_id')}: {sig.get('title') or sig.get('what')}"


def found(ws: Path, days: Sequence[str]) -> dict[str, dict[str, Any]]:
    """check -> {flags, days, pools: {pool: n}, examples}: the distinct flags
    (by fingerprint) each check raised on `days`, on or watch-only."""
    out = {c: {"flags": 0, "days": 0, "pools": {}, "examples": []} for c in CHECKS}
    seen: dict[str, set[str]] = {c: set() for c in CHECKS}
    for d in days:
        doc = signals.read(ws, d) or {}
        hit: set[str] = set()
        for sig in doc.get("signals") or []:
            c = sig.get("source")
            if c not in out:
                continue
            hit.add(c)
            fp = str(sig.get("fingerprint"))
            if fp in seen[c]:
                continue
            seen[c].add(fp)
            row = out[c]
            row["flags"] += 1
            pid = str(sig.get("pool_id"))
            row["pools"][pid] = row["pools"].get(pid, 0) + 1
            if len(row["examples"]) < EXAMPLES:
                row["examples"].append(f"{d} {_flag_words(sig)}")
        for c in hit:
            out[c]["days"] += 1
    return out


def _has_normal(doc: Mapping[str, Any], pool_id: str) -> bool:
    """Some number of the pool was compared with a known normal that day."""
    dims = ((((doc.get("pools") or {}).get(pool_id) or {}).get("compare") or {})
            .get("dimensions") or {})
    return any(row.get("normal") is not None
               for d in dims.values() for row in (d.get("parts") or {}).values())


def default_band_trial(ws: Path, cluster: scope.Cluster, days: Sequence[str]
                       ) -> Optional[dict[str, Any]]:
    """What the default bands would have fired on `days` for each pool with
    no band set, in memory. None when every pool has bands."""
    config, _ = shape.load_config(ws)
    bare = [pid for pid in cluster.pool_ids()
            if not shape._settings(config, pid)["bands"]]
    if not bare:
        return None
    trial = shape.default_bands_config()
    keep = shape.Days(ws, cluster, trial)
    out: dict[str, Any] = {"pools": bare, "fires": 0, "days": 0, "judged": 0,
                           "examples": [], "why": None}
    try:
        for d in days:
            doc = shape.check_day(ws, d, cluster=cluster, days=keep, config=trial)
            if any(_has_normal(doc, pid) for pid in bare):
                out["judged"] += 1
            hits = [f for f in shape.fires(doc) if f["pool"] in bare]
            if hits:
                out["days"] += 1
            out["fires"] += len(hits)
            for f in hits[:max(0, EXAMPLES - len(out["examples"]))]:
                out["examples"].append(f"{d} {f['pool']}: {shape._row_text(f)}")
    except (shape.ShapeError, OSError, ValueError, KeyError) as exc:
        out["why"] = str(exc)
    return out


def _n(count: int, one: str) -> str:
    return f"{count} {one}{'' if count == 1 else 's'}"


def body(on: set[str], rows: Mapping[str, Mapping[str, Any]], days: Sequence[str],
         trial: Optional[Mapping[str, Any]], set_up: bool) -> str:
    off = [c for c in CHECKS if c not in on]
    if set_up and not off:
        head = ("All six checks are on, so each opens findings. A week of days is stored "
                "now: here is what each found. Keep them, or turn some off.")
    elif set_up and set(off) == set(signals.SETUP_OFF):
        head = (f"Setup turned {', '.join(c for c in CHECKS if c in on)} on, so each opens "
                f"findings, and left {' and '.join(off)} only watching. A week of days is "
                "stored now: here is what each found. Keep them, turn some off, or turn "
                f"{' and '.join(off)} on.")
    elif not off:
        head = "All six checks are on. A week of days is stored now: here is what each found."
    else:
        head = (f"{_n(len(off), 'check')} only watch{'es' if len(off) == 1 else ''} now "
                f"({', '.join(off)}): their flags are saved but open no finding. Here is "
                "what each check found, so you can pick which to turn on.")
    out = [head, "", f"The last {len(days)} days with flags stored ({days[0]} to {days[-1]}):",
           ""]
    for c in CHECKS:
        r = rows[c]
        state = "on" if c in on else "off, only watching"
        if r["flags"]:
            pools = ", ".join(f"{p} {n}" for p, n in sorted(r["pools"].items()))
            line = (f"- **{c}** ({state}): {_n(r['flags'], 'flag')} on "
                    f"{_n(r['days'], 'day')} ({pools}). {WHAT[c]}.")
        else:
            line = f"- **{c}** ({state}): no flags. {WHAT[c]}."
        out.append(line)
        out += [f"  - {e}" for e in r["examples"]]
        if c == "shape" and trial is not None:
            pools = ", ".join(trial["pools"])
            if trial["why"]:
                out.append(f"  - The default bands could not be tried on {pools}: "
                           f"{trial['why']}.")
            elif not trial["judged"]:
                out.append(f"  - {pools} {'has' if len(trial['pools']) == 1 else 'have'} no "
                           "shape band set, so only a new tier or model can fire there. The "
                           "default bands could not be tried yet: each day needs "
                           f"{shape.MIN_NORMAL_DAYS} of the {shape.NORMAL_DAYS} days before "
                           "it stored.")
            else:
                out.append(f"  - {pools} {'has' if len(trial['pools']) == 1 else 'have'} no "
                           "shape band set, so only a new tier or model can fire there. With "
                           f"the default bands it would have fired {_n(trial['fires'], 'time')}"
                           f" on {_n(trial['days'], 'day')} ({trial['judged']} of "
                           f"{len(days)} days could be judged).")
                out += [f"    - {e}" for e in trial["examples"]]
    out += ["", "Shape compares each day with the 7 days before and fires only on 2 days in a "
            "row, so in the first week it can fire only on the last days.",
            "",
            "To change a shape band, edit shape.yaml; `ascender shape replay --bands FILE` "
            "tries one on the stored days first. Turning shape on with no shape.yaml writes "
            "one with the default bands.",
            "",
            "Ascender asks this once. Later, add a check to `turned_on:` in "
            "rules/watch-only.yaml to turn it on, or take it out to turn it off."]
    return "\n".join(out)


def ask(ws: Path, snap_id: str, *, cluster: Optional[scope.Cluster] = None,
        at: Optional[str] = None) -> Optional[str]:
    """Write the item when it is due. Returns its ID, or None."""
    ws = Path(ws)
    ok, _why = due(ws, snap_id)
    if not ok:
        return None
    cluster = cluster or scope.load_cluster(ws / "cluster.yaml")
    days = flag_days(ws, snap_id)[-WEEK:]
    on = signals.load_turned_on(ws)
    rows = found(ws, days)
    trial = default_band_trial(ws, cluster, days)
    text = body(on, rows, days, trial, set_up_on(ws))
    iid = inbox.item_id(snap_id, KIND, ["checks"])
    inbox.write_item(ws, day=snap_id, kind=KIND, key=["checks"],
                     title="Which checks should open findings?", body=text, choices=CHOICES,
                     cluster_id=cluster.cluster_id, pool_id=ledger.CLUSTER,
                     refs=[str(signals.WATCH_ONLY), shape.CONFIG], created_by=BY, at=at)
    return iid

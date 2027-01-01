"""The workload shape alert: a flag when a pool's traffic moves away from its
recent normal.

Offline, from stored snapshots only, like the goal check. For each pool
and day it writes `verdict/shape.json` in the snapshot:

    values    the day's numbers, from the EPP's request counter and its
              per-request histograms, on the EPPs that carried the pool's
              traffic (`goals.pool_views`)
    compare   each number against its normal, and whether it fires

The day's numbers (DIMENSIONS):

    request_rate_mean, request_rate_peak, peak_to_mean
              requests per second over the day, and in its busiest hour;
              request_rate_mean also keeps each hour's rate (`hours`, 24
              entries from 00:00 UTC, null when not read) for the
              evidence line (ascender/evidence.py)
    prompt_tokens_p50/p95, answer_tokens_p50/p95
              per tier (the `priority` label), from the token histograms.
              Their buckets double at each edge, so these are coarse. A tier
              with fewer than `min_requests` requests that day is not
              known; so is a size above the highest bucket edge (the
              answer histogram stops at 8192)
    tier_mix, model_mix, api_mix
              each tier's, model's (`model_name`) and API type's
              (`api_surface`) share of the day's requests. A series with no
              requests is no share
    cached_share
              cached prompt tokens / prompt tokens

Normal is the median of the 7 days before. A day missing from them is
skipped and said, never counted as zero; with fewer than MIN_NORMAL_DAYS of
them, normal is not known. A mix share a known day does not list is 0 that
day (no requests).

A number is outside its band when, for a ratio band r, it is over r times
normal or under normal / r; for a share band d (the mixes and the cached
share), when it is more than d away from normal. It fires when it is outside
on the day and on the day before, the same way both days: over normal both
days, or under it both days (2 days in a row; the day before is judged
against its own 7 days). A drop then a rise, such as a quiet Sunday then a
busy Monday, fires nothing (owner, issue #192). A day before that cannot be
judged fires nothing. When the days before are not read, a change can become
the new normal before the check can judge it.

A tier or model is new when its share is over `new_share` (default 1%) while
its normal is not: `new_tier`, `new_model`. Also 2 days in a row.

Bands are the owner's to set, in the workspace's `shape.yaml`; nothing here
derives them from past data. A number with no band is still compared and
written, and fires nothing. `ascender shape replay` shows what each band
would have fired on the stored days:

    defaults:                   # for every pool, each optional
      bands:
        request_rate_peak: 2.0
    pools:
      <pool id>:
        bands:                  # any of DIMENSIONS, each optional
          request_rate_peak: 2.0     # ratio: over 2x or under 1/2 of normal
          tier_mix: 0.10             # share: more than 10 points away
        new_share: 0.01
        min_requests: 100            # per tier, for the token sizes

A pool's own setting replaces the one in `defaults:`, as in tiers.yaml: a
pool with its own `bands:` uses only those bands, not the default ones.

DEFAULT_BANDS are cautious bands for five numbers, round on purpose. They
are used only when the owner puts them in shape.yaml, or asks the replay to
try them (`ascender shape replay --default-bands`). The other numbers have
none: request_rate_mean and peak_to_mean move with the peak rate, the p50
sizes are coarse (a small change can look like 2x), and cached_share and
api_mix move with routing and server settings, not only with traffic.

Fingerprint (`ascender/signals.py`, source `shape`): dimension + part (the
tier, model or API type; `all` for the pool) + pool + cluster.

Same input, same output: no clock time, sorted output, rounded figures.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import statistics
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

import yaml

from ascender import windows as wr
from detectors.core import scope

SCHEMA = "shape/1"
FILE = "shape.json"
CONFIG = "shape.yaml"
ALL = "all"
NONE_PART = "(none)"
NORMAL_DAYS = 7
MIN_NORMAL_DAYS = 4
DEFAULT_NEW_SHARE = 0.01
DEFAULT_MIN_REQUESTS = 100
#: The `defaults:` settings, under a key no pool id can take (scope.SAFE_POOL_ID).
DEFAULTS_KEY = "*"
_ROUND = 6

REQUESTS = ("llm_d_epp_request_total", "inference_objective_request_total")
PROMPT = ("llm_d_epp_request_input_tokens", "inference_objective_input_tokens")
ANSWER = ("llm_d_epp_request_output_tokens", "inference_objective_output_tokens")
CACHED = ("llm_d_epp_request_cached_tokens", "inference_objective_prompt_cached_tokens")

RATIO = ("request_rate_mean", "request_rate_peak", "peak_to_mean", "prompt_tokens_p50",
         "prompt_tokens_p95", "answer_tokens_p50", "answer_tokens_p95")
SHARE = ("tier_mix", "model_mix", "api_mix", "cached_share")
NEW = {"new_tier": "tier_mix", "new_model": "model_mix"}
DIMENSIONS = RATIO + SHARE
#: Labels of the request counter for the mixes.
MIX_LABELS = {"tier_mix": "priority", "model_mix": "model_name", "api_mix": "api_surface"}
#: Cautious bands for five numbers; see the module notes.
DEFAULT_BANDS = {"request_rate_peak": 2.0, "prompt_tokens_p95": 2.0, "answer_tokens_p95": 2.0,
                 "tier_mix": 0.15, "model_mix": 0.15}


class ShapeError(ValueError):
    pass


def _r(x: Optional[float]) -> Optional[float]:
    return None if x is None else round(float(x), _ROUND)


# --------------------------------------------------------------------------- #
# Settings
# --------------------------------------------------------------------------- #


def load_config(workspace: Path) -> tuple[dict[str, Any], Optional[str]]:
    """({pool: {bands, new_share, min_requests}}, sha256 of shape.yaml or None).
    The `defaults:` settings, when shape.yaml has them, are under DEFAULTS_KEY."""
    p = Path(workspace) / CONFIG
    if not p.is_file():
        return {}, None
    try:
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as exc:
        # A typo in a hand-edited file stops this check only, not the tick
        mark = getattr(exc, "problem_mark", None)
        line = f" (line {mark.line + 1})" if getattr(mark, "line", None) is not None else ""
        raise ShapeError(f"{CONFIG} is not valid YAML{line}") from None
    return pool_settings(doc), hashlib.sha256(p.read_bytes()).hexdigest()


def _check(where: str, p: Any, base: Mapping[str, Any]) -> dict[str, Any]:
    """One pool's (or the defaults') settings, each one not given taken from `base`."""
    p = p or {}
    if not isinstance(p, Mapping):
        raise ShapeError(f"{where} must be a mapping")
    bands = p.get("bands", base["bands"]) or {}
    if not isinstance(bands, Mapping):
        raise ShapeError(f"{where}.bands must be a mapping of dimension to band")
    clean = {}
    for dim, band in bands.items():
        if dim not in DIMENSIONS:
            raise ShapeError(f"{where}.bands.{dim}: not one of {', '.join(DIMENSIONS)}")
        if isinstance(band, bool) or not isinstance(band, (int, float)):
            raise ShapeError(f"{where}.bands.{dim}: a number")
        if dim in RATIO and not band > 1:
            raise ShapeError(f"{where}.bands.{dim}: a ratio band is over 1 (2.0: double "
                             "or half)")
        if dim in SHARE and not 0 < band < 1:
            raise ShapeError(f"{where}.bands.{dim}: a share band is between 0 and 1 "
                             "(0.10: ten points)")
        clean[str(dim)] = float(band)
    ns = p.get("new_share", base["new_share"])
    if isinstance(ns, bool) or not isinstance(ns, (int, float)) or not 0 < ns < 1:
        raise ShapeError(f"{where}.new_share: a share between 0 and 1")
    mr = p.get("min_requests", base["min_requests"])
    if isinstance(mr, bool) or not isinstance(mr, int) or mr < 1:
        raise ShapeError(f"{where}.min_requests: a whole number, 1 or more")
    return {"bands": dict(sorted(clean.items())), "new_share": float(ns), "min_requests": mr}


def _plain() -> dict[str, Any]:
    return {"bands": {}, "new_share": DEFAULT_NEW_SHARE, "min_requests": DEFAULT_MIN_REQUESTS}


def pool_settings(doc: Any) -> dict[str, Any]:
    if not isinstance(doc, Mapping) or not isinstance(doc.get("pools") or {}, Mapping):
        raise ShapeError(f"{CONFIG}: pools must be a mapping of pool id to its bands")
    out = {}
    base = _plain()
    if doc.get("defaults") is not None:
        base = _check(f"{CONFIG}: defaults", doc["defaults"], base)
        out[DEFAULTS_KEY] = base
    for pid, p in (doc.get("pools") or {}).items():
        out[str(pid)] = _check(f"{CONFIG}: pools.{pid}", p, base)
    return out


def default_bands_config() -> dict[str, Any]:
    """Settings with DEFAULT_BANDS for every pool, as `pool_settings` gives them."""
    return pool_settings({"defaults": {"bands": DEFAULT_BANDS}})


def _settings(config: Mapping[str, Any], pool_id: str) -> dict[str, Any]:
    return config.get(pool_id) or config.get(DEFAULTS_KEY) or _plain()


# --------------------------------------------------------------------------- #
# One day's numbers
# --------------------------------------------------------------------------- #


def _first(series: wr.Series, names: Iterable[str], suffix: str) -> Optional[str]:
    for n in names:
        if series.files(n + suffix):
            return n
    return None


def _nk(why: str) -> dict[str, Any]:
    return {"why": why}


def values(view: Any, series: wr.Series, day: str, *, min_requests: int) -> dict[str, Any]:
    """The pool's numbers for one day: {dimension: {"parts": {part: value},
    "not_known": {part: why}}}, or {dimension: {"why": ...}}."""
    from ascender import goals
    if view.epps is None:
        why = view.epp_why or "the EPPs that carried the pool's traffic are not known"
        return {d: _nk(why) for d in DIMENSIONS}
    keep = goals.epp_keep(view)
    out: dict[str, Any] = {}

    # the request counter: hourly for the rate, the whole day for the mixes
    name = _first(series, REQUESTS, "")
    if name is None:
        for d in ("request_rate_mean", "request_rate_peak", "peak_to_mean") + tuple(MIX_LABELS):
            out[d] = _nk(f"no {REQUESTS[0]} stored")
    else:
        hours = wr.counter_table(series, name, day, "1h", keep=keep)
        if not hours.known:
            for d in ("request_rate_mean", "request_rate_peak", "peak_to_mean"):
                out[d] = _nk(hours.why)
        else:
            (row,) = hours.groups.values()
            read = [r.value for r in row if r.known]
            note = (f"{len(row) - len(read)} of 24 hours could not be read"
                    if len(read) < len(row) else None)
            if not read:
                for d in ("request_rate_mean", "request_rate_peak", "peak_to_mean"):
                    out[d] = _nk("no hour could be read")
            else:
                mean = sum(read) / (3600.0 * len(read))
                peak = max(read) / 3600.0
                for d, v in (("request_rate_mean", mean), ("request_rate_peak", peak),
                             ("peak_to_mean", peak / mean if mean > 0 else None)):
                    out[d] = ({"parts": {ALL: _r(v)}, **({"note": note} if note else {})}
                              if v is not None else _nk("no requests that day"))
                # each hour's rate, for the evidence line (null: not read)
                out["request_rate_mean"]["hours"] = [_r(r.value / 3600.0) if r.known else None
                                                     for r in row]
        by = tuple(MIX_LABELS.values())
        day_t = wr.counter_table(series, name, day, "1d", by=by, keep=keep, max_step_s=math.inf)
        if not day_t.known:
            for d in MIX_LABELS:
                out[d] = _nk(day_t.why)
        else:
            counts = {g: row[0].value for g, row in day_t.groups.items() if row[0].known}
            total = sum(counts.values())
            for d, label in MIX_LABELS.items():
                if total <= 0:
                    out[d] = _nk("no requests that day")
                    continue
                i = by.index(label)
                mix: dict[str, float] = {}
                for g, n in counts.items():
                    part = g[i] or NONE_PART
                    mix[part] = mix.get(part, 0.0) + n
                out[d] = {"parts": {k: _r(v / total) for k, v in sorted(mix.items()) if v > 0},
                          "requests": _r(total)}

    # token sizes per tier
    for key, names in (("prompt_tokens", PROMPT), ("answer_tokens", ANSWER)):
        fam = _first(series, names, "_bucket")
        dims = (f"{key}_p50", f"{key}_p95")
        if fam is None:
            for d in dims:
                out[d] = _nk(f"no {names[0]}_bucket stored")
            continue
        t = wr.bucket_table(series, fam, day, "1d", by=("priority",), keep=keep,
                            max_step_s=math.inf)
        if not t.known:
            for d in dims:
                out[d] = _nk(t.why)
            continue
        for d, q in zip(dims, (0.5, 0.95)):
            parts, nk = {}, {}
            for (tier,), (r,) in t.groups.items():
                tier = tier or NONE_PART
                n = wr.requests(r.value) if r.known else None
                if not r.known:
                    nk[tier] = r.why
                elif n is None or n < min_requests:
                    nk[tier] = f"{n or 0:g} requests, fewer than min_requests ({min_requests})"
                else:
                    v = wr.quantile(r.value, q)
                    if v is None:
                        nk[tier] = ("the histogram has only a +Inf bucket" if n
                                    else "no requests that day")
                        continue
                    top = max(le for le in r.value if not math.isinf(le))
                    if v >= top and r.value.get(top, 0.0) < q * n:
                        nk[tier] = f"above the highest bucket edge ({top:g}): at least {top:g}"
                    else:
                        parts[tier] = _r(v)
            out[d] = {"parts": parts, **({"not_known": nk} if nk else {})}

    # cached share of prompt tokens
    cfam = _first(series, CACHED, "_sum")
    pfam = _first(series, PROMPT, "_sum")
    if cfam is None or pfam is None:
        out["cached_share"] = _nk("no cached or prompt token sums stored")
    else:
        a = wr.counter_table(series, cfam + "_sum", day, "1d", keep=keep, max_step_s=math.inf)
        b = wr.counter_table(series, pfam + "_sum", day, "1d", keep=keep, max_step_s=math.inf)
        if not a.known or not b.known:
            out["cached_share"] = _nk(a.why if not a.known else b.why)
        else:
            (ra,), (rb,) = a.groups[()], b.groups[()]
            if not ra.known or not rb.known or rb.value <= 0:
                out["cached_share"] = _nk("no prompt tokens counted that day")
            else:
                out["cached_share"] = {"parts": {ALL: _r(ra.value / rb.value)}}
    return {d: out[d] for d in DIMENSIONS}


# --------------------------------------------------------------------------- #
# Against normal
# --------------------------------------------------------------------------- #


class Days:
    """Each day's values for one pool: from its shape.json, else read from its
    snapshot, else missing. Read once per check."""

    def __init__(self, ws: Path, cluster: scope.Cluster, config: Mapping[str, Any]) -> None:
        self.ws, self.cluster, self.config = Path(ws), cluster, config
        self._got: dict[tuple[str, str], tuple[Optional[dict], Optional[str], str]] = {}

    def get(self, day: str, pool_id: str) -> tuple[Optional[dict[str, Any]], Optional[str], str]:
        """(values, why missing, from)."""
        key = (day, pool_id)
        if key not in self._got:
            self._got[key] = self._read(day, pool_id)
        return self._got[key]

    def remember(self, day: str, pool_id: str, vals: Mapping[str, Any]) -> None:
        self._got[(day, pool_id)] = (dict(vals), None, "this day")

    def _read(self, day: str, pool_id: str) -> tuple[Optional[dict], Optional[str], str]:
        from ascender import goals
        mr = _settings(self.config, pool_id)["min_requests"]
        doc = read(self.ws, day)
        p = ((doc or {}).get("pools") or {}).get(pool_id) or {}
        if doc and doc.get("schema") == SCHEMA and p.get("values") is not None \
                and p.get("min_requests") == mr:
            return p["values"], None, FILE
        snap = self.ws / "snapshots" / day
        if not (snap / "series").is_dir() or not (snap / "verdict" / "summary.json").is_file():
            return None, "no stored snapshot with raw data and a verdict", "missing"
        view = goals.pool_views(self.ws, day, self.cluster)[pool_id]
        return values(view, wr.Series(snap), day, min_requests=mr), None, "snapshot"


def _days_before(day: str, n: int) -> list[str]:
    d = date.fromisoformat(day)
    return [(d - timedelta(days=i)).isoformat() for i in range(n, 0, -1)]


def _parts_on(vals: Mapping[str, Any], dim: str) -> Optional[dict[str, float]]:
    """A known day's parts of one dimension; None when the dimension was not known."""
    d = vals.get(dim) or {}
    if "parts" not in d:
        return None
    return dict(d["parts"])


def _judge(day: str, pool_id: str, days: Days, settings: Mapping[str, Any]
           ) -> tuple[dict[str, Any], dict[tuple[str, str], Any]]:
    """(compare doc, {(dimension, part): "up" or "down" when outside, False when
    inside, None when not judged})."""
    vals, why, _src = days.get(day, pool_id)
    before = _days_before(day, NORMAL_DAYS)
    known_before, missing = [], []
    for d in before:
        v, w, _ = days.get(d, pool_id)
        (known_before.append((d, v)) if v is not None else missing.append({"day": d, "why": w}))
    out: dict[str, Any] = {"normal_from": before[0], "normal_to": before[-1],
                           "missing_days": missing, "dimensions": {}}
    outside: dict[tuple[str, str], Optional[bool]] = {}
    if vals is None:
        out["why"] = why
        return out, outside
    bands = settings["bands"]
    for dim in DIMENSIONS + tuple(NEW):
        src = NEW.get(dim, dim)
        today = _parts_on(vals, src)
        if today is None:
            out["dimensions"][dim] = {"why": (vals.get(src) or {}).get("why", "not known")}
            continue
        share_dim = src in SHARE
        history: dict[str, list[float]] = {}
        known_days = 0
        # a mix part seen on any known day, or today, is 0 on a known day that
        # does not list it
        every = set(today)
        for _d, v in known_before:
            every |= set(_parts_on(v, src) or {})
        for _d, v in known_before:
            parts = _parts_on(v, src)
            if parts is None:
                continue
            known_days += 1
            names = set(parts) | (every if src in MIX_LABELS else set())
            for part in names:
                if part in parts:
                    history.setdefault(part, []).append(parts[part])
                elif src in MIX_LABELS:
                    history.setdefault(part, []).append(0.0)   # a known day, no requests
        rows = {}
        for part in sorted(set(today) | (set(history) if src in MIX_LABELS else set())):
            value = today.get(part, 0.0 if src in MIX_LABELS else None)
            hist = history.get(part, [])
            row: dict[str, Any] = {"value": value, "normal_days": len(hist)}
            if len(hist) < MIN_NORMAL_DAYS:
                row["why"] = (f"normal needs {MIN_NORMAL_DAYS} of the {NORMAL_DAYS} days before; "
                              f"{len(hist)} had it")
                rows[part] = row
                outside[(dim, part)] = None
                continue
            normal = statistics.median(hist)
            row["normal"] = _r(normal)
            if dim in NEW:
                ns = settings["new_share"]
                row["new_share"] = ns
                o = value > ns and normal <= ns
            elif share_dim:
                row["change"] = _r(value - normal)
                band = bands.get(dim)
                o = None if band is None else abs(value - normal) > band + 1e-12
                row["band"] = band
            else:
                row["change"] = _r(value / normal) if normal > 0 else None
                band = bands.get(dim)
                if band is None or normal <= 0:
                    o = None
                else:
                    o = value > normal * band + 1e-12 or value < normal / band - 1e-12
                row["band"] = band
            row["outside"] = o
            rows[part] = row
            # outside: which way ("up" over normal, "down" under it)
            outside[(dim, part)] = ("up" if value > normal else "down") if o else o
        out["dimensions"][dim] = {"parts": rows, "normal_days": known_days}
    return out, outside


def compare(day: str, pool_id: str, days: Days, settings: Mapping[str, Any]) -> dict[str, Any]:
    """The day against its normal, and what fires (outside today and the day
    before, the same way both days)."""
    doc, today = _judge(day, pool_id, days, settings)
    prev = _days_before(day, 1)[0]
    _pdoc, yesterday = _judge(prev, pool_id, days, settings)
    for dim, d in doc["dimensions"].items():
        for part, row in (d.get("parts") or {}).items():
            if "outside" not in row:
                continue
            t, y = today.get((dim, part)), yesterday.get((dim, part))
            row["outside_day_before"] = bool(y) if y is not None else None
            if t:
                row["direction"] = t
            if y:
                row["direction_day_before"] = y
            row["fires"] = bool(t) and y == t
    return doc


# --------------------------------------------------------------------------- #
# One day, every pool
# --------------------------------------------------------------------------- #


def check_day(workspace: Path, snap_id: str, *, cluster: Optional[scope.Cluster] = None,
              days: Optional[Days] = None, config: Optional[Mapping[str, Any]] = None
              ) -> dict[str, Any]:
    from ascender import goals
    ws = Path(workspace).resolve()
    cluster = cluster or scope.load_cluster(ws / "cluster.yaml")
    digest = None
    if config is None:
        config, digest = load_config(ws)
    days = days or Days(ws, cluster, config)
    views = goals.pool_views(ws, snap_id, cluster)
    series = wr.Series(ws / "snapshots" / snap_id)
    doc: dict[str, Any] = {"schema": SCHEMA, "snapshot_id": snap_id,
                           "cluster_id": cluster.cluster_id,
                           "config": {"file": CONFIG, "sha256": digest}, "pools": {}}
    for pool in cluster.pools:
        s = _settings(config, pool.id)
        vals = values(views[pool.id], series.scoped(pool.namespace), snap_id,
                      min_requests=s["min_requests"])
        days.remember(snap_id, pool.id, vals)
        doc["pools"][pool.id] = {"settings": s, "min_requests": s["min_requests"],
                                 "values": vals, "compare": compare(snap_id, pool.id, days, s),
                                 **({"epp_swaps": list(views[pool.id].epp_swaps)}
                                    if views[pool.id].epp_swaps else {})}
    return doc


def fires(doc: Mapping[str, Any]) -> list[dict[str, Any]]:
    """[{pool, dimension, part, row}] of everything that fires, sorted."""
    out = []
    for pid, p in sorted((doc.get("pools") or {}).items()):
        for dim, d in sorted(((p.get("compare") or {}).get("dimensions") or {}).items()):
            for part, row in sorted((d.get("parts") or {}).items()):
                if row.get("fires"):
                    out.append({"pool": pid, "dimension": dim, "part": part, "row": row})
    return out


def path_for(workspace: Path, snap_id: str) -> Path:
    return Path(workspace) / "snapshots" / snap_id / "verdict" / FILE


def read(workspace: Path, snap_id: str) -> Optional[dict[str, Any]]:
    p = path_for(workspace, snap_id)
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def write(workspace: Path, doc: Mapping[str, Any]) -> Path:
    """verdict/shape.json, then the snapshot's file list. Unchanged content
    leaves both as they are."""
    from ascender.snapshot import manifest
    return manifest.write_verdict(path_for(workspace, str(doc["snapshot_id"])), doc)


def run(workspace: Path, snap_id: str, *, redo: bool = False,
        cluster: Optional[scope.Cluster] = None) -> tuple[dict[str, Any], bool]:
    """(the day's result, whether it was checked now). A day with a result
    keeps it unless `redo`, or unless shape.yaml changed since."""
    old = read(workspace, snap_id)
    _cfg, digest = load_config(workspace)
    if old is not None and not redo and (old.get("config") or {}).get("sha256") == digest:
        return old, False
    if not (Path(workspace) / "snapshots" / snap_id / "verdict" / "summary.json").is_file():
        raise ShapeError(f"{snap_id} has no verdict of record yet")
    doc = check_day(workspace, snap_id, cluster=cluster)
    write(workspace, doc)
    return doc, True


def _row_text(f: Mapping[str, Any]) -> str:
    row, dim = f["row"], f["dimension"]
    part = "" if f["part"] == ALL else f" {f['part']}"
    if dim in NEW:
        return (f"{dim}{part}: {row['value']:.1%} of requests, normal {row['normal']:.1%} "
                f"(over {row['new_share']:.0%} two days in a row)")
    if dim in SHARE:
        return (f"{dim}{part}: {row['value']:.1%}, normal {row['normal']:.1%} "
                f"({row['change']:+.1%}, band {row['band']:.0%}, two days in a row)")
    return (f"{dim}{part}: {row['value']:g}, normal {row['normal']:g} "
            f"(x{row['change']:.2f}, band x{row['band']:g}, two days in a row)")


def lines(doc: Mapping[str, Any]) -> list[str]:
    out = []
    hits = fires(doc)
    for pid, p in sorted((doc.get("pools") or {}).items()):
        c = p.get("compare") or {}
        mine = [f for f in hits if f["pool"] == pid]
        miss = len(c.get("missing_days") or [])
        bands = (p.get("settings") or {}).get("bands") or {}
        head = (f"{pid}: {len(mine)} shape change(s)"
                + (f"; {miss} of {NORMAL_DAYS} days before missing" if miss else "")
                + ("" if bands else "; no bands set in shape.yaml (only new tiers and "
                                    "models can fire)"))
        out.append(head)
        out += [f"{pid}   {_row_text(f)}" for f in mine]
    return out


# --------------------------------------------------------------------------- #
# Replay: what the SLO check and the shape alert would have fired
# --------------------------------------------------------------------------- #


def stored_days(workspace: Path) -> list[str]:
    root = Path(workspace) / "snapshots"
    out = []
    for p in sorted(root.iterdir()) if root.is_dir() else []:
        try:
            date.fromisoformat(p.name)
        except ValueError:
            continue
        if (p / "verdict" / "summary.json").is_file() and (p / "series").is_dir():
            out.append(p.name)
    return out


def replay(workspace: Path, day_list: list[str], *, config: Optional[Mapping[str, Any]] = None,
           cluster: Optional[scope.Cluster] = None, progress=None) -> list[dict[str, Any]]:
    """Each day through both checks, in memory: nothing is written. Earlier
    days are read once and kept, so a replay reads each stored day once.
    `config`: bands to try instead of shape.yaml's."""
    from ascender import goals, signals, slo
    ws = Path(workspace).resolve()
    cluster = cluster or scope.load_cluster(ws / "cluster.yaml")
    if config is None:
        config, _ = load_config(ws)
    days = Days(ws, cluster, config)
    slo_cache = slo.Cache(ws, cluster)
    rows = []
    for d in day_list:
        if progress:
            progress(d)
        g = goals.check_day(ws, d, cluster=cluster, cache=slo_cache)
        s = check_day(ws, d, cluster=cluster, days=days, config=config)
        slo_cache.release(d)
        slo_flags = []
        for pid in cluster.pool_ids():
            for f in signals.slo_signals(g, ws=ws, path=goals.path_for(ws, d), snap_id=d,
                                         cluster_id=cluster.cluster_id, pool_id=pid, watch={},
                                         turned_on=("slo",)):
                slo_flags.append({"pool": pid, "what": f["what"],
                                  "summary": f"{f['goal']}: {f['summary']}"})
        rows.append({"day": d, "slo": slo_flags,
                     "shape": [{"pool": f["pool"], "what": f"{f['dimension']} {f['part']}",
                                "summary": _row_text(f)} for f in fires(s)],
                     "shape_doc": s})
    return rows


def replay_text(rows: list[dict[str, Any]]) -> str:
    """The replay as a table a person reads, then each number's change from
    normal, to help set bands."""
    out = ["# What the SLO check and the shape alert would have fired", "",
           "Read from the stored days only; nothing was written. Flags below would be "
           "only for watching until turned on.", "",
           "| Day | SLO flags | Shape flags |", "| --- | --- | --- |"]
    for r in rows:
        a = "<br>".join(f"{x['pool']}: {x['summary']}" for x in r["slo"]) or "none"
        b = "<br>".join(f"{x['pool']}: {x['summary']}" for x in r["shape"]) or "none"
        out.append(f"| {r['day']} | {a} | {b} |")
    out += ["", "## Each number against its normal", "",
            "The change is value / normal for sizes and rates, value - normal for shares. "
            "Use it to choose bands; a band is yours to set.", "",
            "| Pool | Dimension | Part | Days compared | Smallest change | Largest change |",
            "| --- | --- | --- | --- | --- | --- |"]
    spread: dict[tuple[str, str, str], list[float]] = {}
    for r in rows:
        for pid, p in (r["shape_doc"].get("pools") or {}).items():
            for dim, d in ((p.get("compare") or {}).get("dimensions") or {}).items():
                if dim in NEW:
                    continue
                for part, row in (d.get("parts") or {}).items():
                    if row.get("change") is not None:
                        spread.setdefault((pid, dim, part), []).append(row["change"])
    for (pid, dim, part), xs in sorted(spread.items()):
        fmt = "{:+.1%}" if dim in SHARE else "x{:.2f}"
        out.append(f"| {pid} | {dim} | {part} | {len(xs)} | {fmt.format(min(xs))} | "
                   f"{fmt.format(max(xs))} |")
    return "\n".join(out) + "\n"


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _ws(args: argparse.Namespace) -> Optional[Path]:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return None
    return Path(os.path.expanduser(args.workspace))


def _cmd_check(args: argparse.Namespace) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    try:
        doc, ran = run(ws, args.day, redo=args.redo)
    except ShapeError as exc:
        print(f"STOPPED: {exc}")
        return 1
    print(f"Workload shape for {args.day}"
          + ("" if ran else " (already checked; --redo to check again)") + ":")
    for line in lines(doc):
        print(f"  {line}")
    return 0


def _cmd_replay(args: argparse.Namespace) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    every = stored_days(ws)
    pick = [d for d in every if (args.since is None or d >= args.since)
            and (args.until is None or d <= args.until)]
    if not pick:
        print("STOPPED: no stored day in that range")
        return 1
    if args.bands and args.default_bands:
        print("STOPPED: give --bands or --default-bands, not both")
        return 2
    try:
        config = (pool_settings(yaml.safe_load(Path(args.bands).read_text(encoding="utf-8")))
                  if args.bands else default_bands_config() if args.default_bands else None)
    except (OSError, ShapeError) as exc:
        print(f"STOPPED: {exc}")
        return 1
    rows = replay(ws, pick, config=config,
                  progress=lambda d: print(f"  reading {d}", flush=True))
    text = replay_text(rows)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
        print(f"Wrote {args.out}")
    else:
        print(text, end="")
    return 0


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("shape", help="the workload shape alert (offline)")
    sub = p.add_subparsers(dest="shape_command", required=True)
    c = sub.add_parser("check", help="check one day's shape against its normal")
    c.add_argument("--workspace", default=None)
    c.add_argument("--day", required=True, help="the snapshot day, YYYY-MM-DD")
    c.add_argument("--redo", action="store_true", help="check again even if checked before")
    c.set_defaults(func=_cmd_check)
    r = sub.add_parser("replay", help="what the SLO check and the shape alert would have "
                                      "fired on the stored days (writes nothing)")
    r.add_argument("--workspace", default=None)
    r.add_argument("--from", dest="since", default=None, help="first day, YYYY-MM-DD")
    r.add_argument("--to", dest="until", default=None, help="last day, YYYY-MM-DD")
    r.add_argument("--bands", default=None, help="a shape.yaml to try instead of the "
                                                 "workspace's")
    r.add_argument("--default-bands", action="store_true",
                   help="try the cautious default bands on every pool instead of the "
                        "workspace's shape.yaml")
    r.add_argument("--out", default=None, help="write the table to this file, not the screen")
    r.set_defaults(func=_cmd_replay)

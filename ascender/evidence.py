"""Evidence lines: what each check judged, window by window, as a receipt.

Read only. It turns the saved check files (`snapshots/<day>/verdict/*.json`)
into "evidence" records that the page draws (ascender/ui/charts.py
`evidence_line`) and `ascender evidence` prints. It never reads the raw
series, so it adds no Prometheus query and no recording.

One record (a plain dict):

    check      slo | shape | tiers (and later checks that call from_windows)
    title      what the line is about, in words
    key        what it is for (goal and tier, dimension and part, ...), so a
               flag can find its line
    axis       day (one UTC day) | days (several days)
    span       [t0, t1], epoch seconds on the x-axis
    unit       share | factor | per_s | tokens | seconds
    lines      [{"name", "points": [{"start", "end", "value", "state", "words"}]}]
    target     {"value", "words"} drawn dashed, or None
    band       {"low", "high", "words"} shaded, or None
    baseline   {"value", "words"} drawn dotted, or None
    busy       [{"start", "end"}] shaded behind
    busy_note  None, or why busy periods are not known or there were none
    marks      [{"at", "words"}] small ticks
    caption    one short line of words

A point's `state` is met, missed, too few or not known (SLO, tiers), or
inside, outside, not known or not checked (shape). A point with `value`
None is always a gap: missing data is never drawn as zero.

    from_windows   the generic maker: any windows, any length, gaps allowed
    slo            per goal and tier, from goals.json's `slo` blocks
    shape          per number and part, across the day and the 7 before it,
                   from each day's shape.json (plus the day's hourly request
                   rate, when shape.json saved it)
    tiers          per pool, a slowdown line per tier from tiers.json's `trace`
    busy_spans     the day's busy periods, as spans: busy.json's pressure
                   windows (the busy-period check), else the tier check's
                   busy moments (a day checked before busy.json existed)
    for_day        every record of one pool and day, read from the workspace
"""
from __future__ import annotations

import json
import math
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

DAY_S = 24 * 3600
CHECKS = ("slo", "shape", "tiers")
UNITS = ("share", "factor", "per_s", "tokens", "seconds")
#: States a point with no value has.
GAP_STATES = ("too few", "not known", "not checked")
BAD_STATES = ("missed", "outside")
NORMAL_DAYS = 7
REDO = ("no line for this day: it was checked before lines were saved "
        "(ascender tiers check --day {day} --redo adds it)")


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def day_start(day: str) -> float:
    from datetime import datetime, timezone
    d = date.fromisoformat(day)
    return datetime(d.year, d.month, d.day, tzinfo=timezone.utc).timestamp()


def at(day: str, hhmm: Any) -> Optional[float]:
    """"HH:MM" or "HH:MM:SS" joined to the day; None when it is not a time."""
    parts = str(hhmm or "").split(":")
    if len(parts) not in (2, 3):
        return None
    try:
        nums = [int(x) for x in parts]
    except ValueError:
        return None
    h, m, s = (nums + [0])[:3]
    if not (0 <= h < 24 and 0 <= m < 60 and 0 <= s < 60):
        return None
    return day_start(day) + h * 3600 + m * 60 + s


def clock(t: float) -> str:
    """HH:MM (HH:MM:SS when not on a minute), UTC."""
    from datetime import datetime, timezone
    x = datetime.fromtimestamp(t, tz=timezone.utc)
    return x.strftime("%H:%M:%S").removesuffix(":00") if x.second else x.strftime("%H:%M")


def _span_words(start: float, end: float, axis: str = "day") -> str:
    if axis == "days":
        from datetime import datetime, timezone
        return datetime.fromtimestamp(start, tz=timezone.utc).strftime("%Y-%m-%d")
    e = "24:00" if end - day_start(_date_of(start)) >= DAY_S else clock(end)
    return f"{clock(start)}-{e} UTC"


def _date_of(t: float) -> str:
    from datetime import datetime, timezone
    return datetime.fromtimestamp(t, tz=timezone.utc).date().isoformat()


def fmt(value: Optional[float], unit: str) -> str:
    """A value in its unit, short."""
    if value is None:
        return "not known"
    if unit == "share":
        p = value * 100
        return f"{p:.1f}%" if abs(p) >= 1 or p == 0 else f"{p:.2g}%"
    if unit == "factor":
        return f"x{value:.2f}"
    if unit == "per_s":
        return f"{value:.3g}/s"
    if unit == "tokens":
        return f"{value:,.0f} tokens"
    if unit == "seconds":
        return f"{value:.2f} s"
    return f"{value:g}"


def _num(x: Any) -> Optional[float]:
    if isinstance(x, bool) or not isinstance(x, (int, float)):
        return None
    x = float(x)
    return None if math.isnan(x) or math.isinf(x) else x


def _days_before(day: str, n: int) -> list[str]:
    d = date.fromisoformat(day)
    return [(d - timedelta(days=i)).isoformat() for i in range(n, 0, -1)]


# --------------------------------------------------------------------------- #
# The generic maker
# --------------------------------------------------------------------------- #


def _point(w: Sequence[Any]) -> dict[str, Any]:
    start, end, value, state, words = w
    value = _num(value)
    state = str(state or ("not known" if value is None else "met"))
    if state in GAP_STATES:
        value = None
    if value is None and state not in GAP_STATES:
        state = "not known"
    return {"start": float(start), "end": float(end), "value": value, "state": state,
            "words": str(words or "")}


def line(name: str, windows: Iterable[Sequence[Any]]) -> dict[str, Any]:
    """One line: each window (start, end, value, state, words), sorted by start."""
    pts = sorted((_point(w) for w in windows), key=lambda p: (p["start"], p["end"]))
    return {"name": str(name), "points": pts}


def _default_caption(lines: Sequence[Mapping[str, Any]], unit: str,
                     target: Optional[Mapping[str, Any]], axis: str) -> str:
    pts = [(ln["name"], p) for ln in lines for p in ln["points"]]
    known = [(n, p) for n, p in pts if p["value"] is not None]
    if not known:
        few = sum(1 for _n, p in pts if p["state"] == "too few")
        nk = len(pts) - few
        return (f"no window could be judged: {few} too few, {nk} not read" if pts
                else "no window to show")
    bad = [(n, p) for n, p in known if p["state"] in BAD_STATES]
    many = len(lines) > 1
    tw = f", {target['words']}" if target else ""
    if bad:
        n, p = max(bad, key=lambda x: (x[1]["value"], -x[1]["start"]))
        who = f"{n} " if many else ""
        return f"worst {who}{_span_words(p['start'], p['end'], axis)}: {fmt(p['value'], unit)}{tw}"
    n, p = max(known, key=lambda x: (x[1]["value"], -x[1]["start"]))
    who = f"{n} " if many else ""
    return f"highest {who}{_span_words(p['start'], p['end'], axis)}: {fmt(p['value'], unit)}{tw}"


def _record(check: str, title: str, lines: list[dict[str, Any]], *, unit: str,
            axis: str = "day", span: Optional[Sequence[float]] = None,
            target: Optional[Mapping[str, Any]] = None,
            band: Optional[Mapping[str, Any]] = None,
            baseline: Optional[Mapping[str, Any]] = None,
            busy: Iterable[Mapping[str, Any]] = (), busy_note: Optional[str] = None,
            marks: Iterable[Mapping[str, Any]] = (), caption: Optional[str] = None,
            key: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    if unit not in UNITS:
        raise ValueError(f"unit {unit!r}: one of {', '.join(UNITS)}")
    if axis not in ("day", "days"):
        raise ValueError(f"axis {axis!r}: day or days")
    if span is None:
        pts = [p for ln in lines for p in ln["points"]]
        span = ([min(p["start"] for p in pts), max(p["end"] for p in pts)] if pts else [0.0, 1.0])
    t = {"value": float(target["value"]), "words": str(target.get("words") or "")} \
        if target and _num(target.get("value")) is not None else None
    b = ({"low": float(band["low"]), "high": float(band["high"]),
          "words": str(band.get("words") or "")}
         if band and _num(band.get("low")) is not None and _num(band.get("high")) is not None
         else None)
    base = ({"value": float(baseline["value"]), "words": str(baseline.get("words") or "")}
            if baseline and _num(baseline.get("value")) is not None else None)
    return {"check": str(check), "title": str(title), "key": dict(key or {}), "axis": axis,
            "span": [float(span[0]), float(span[1])], "unit": unit, "lines": lines,
            "target": t, "band": b, "baseline": base,
            "busy": [{"start": float(x["start"]), "end": float(x["end"])} for x in busy],
            "busy_note": busy_note,
            "marks": [{"at": float(m["at"]), "words": str(m.get("words") or "")} for m in marks],
            "caption": caption if caption is not None else _default_caption(lines, unit, t, axis)}


def from_windows(check: str, title: str, windows: Iterable[Sequence[Any]], *, unit: str,
                 target: Optional[Mapping[str, Any]] = None,
                 band: Optional[Mapping[str, Any]] = None,
                 baseline: Optional[Mapping[str, Any]] = None,
                 busy: Iterable[Mapping[str, Any]] = (),
                 marks: Iterable[Mapping[str, Any]] = (), caption: Optional[str] = None,
                 name: Optional[str] = None, axis: str = "day",
                 span: Optional[Sequence[float]] = None, busy_note: Optional[str] = None,
                 key: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """One record with one line. Each window is (start, end, value, state,
    words): any length, and they need not touch (a gap between two is drawn
    as a gap). A value of None, or a state of too few, not known or not
    checked, is a gap. `span` defaults to the first start to the last end."""
    return _record(check, title, [line(name or title, windows)], unit=unit, axis=axis,
                   span=span, target=target, band=band, baseline=baseline, busy=busy,
                   busy_note=busy_note, marks=marks, caption=caption, key=key)


# --------------------------------------------------------------------------- #
# Busy periods
# --------------------------------------------------------------------------- #


def busy_spans(tiers_doc: Optional[Mapping[str, Any]], pool_id: str, day: str, *,
               busy_doc: Optional[Mapping[str, Any]] = None
               ) -> tuple[list[dict[str, float]], str]:
    """(spans, note): the day's busy periods. From `busy_doc` (that day's
    verdict/busy.json, its pressure windows) when it has the pool, so every
    shaded band comes from one place; else from the tier check's busy
    `moments` (days checked before busy.json was written). Never an empty
    list without a note saying why."""
    if isinstance(busy_doc, Mapping):
        bp = (busy_doc.get("pools") or {}).get(pool_id)
        if isinstance(bp, Mapping):
            return _busy_json_spans(bp, day)
    return _tier_spans(tiers_doc, pool_id, day)


def _busy_json_spans(bp: Mapping[str, Any], day: str) -> tuple[list[dict[str, float]], str]:
    if bp.get("result") == "not known":
        return [], f"busy periods not known: {bp.get('why') or 'not known'}"
    t0, t_end = day_start(day), day_start(day) + DAY_S
    spans = []
    for w in (bp.get("sets") or {}).get("pressure") or []:
        if not isinstance(w, Mapping):
            continue
        a, b = _num(w.get("start")), _num(w.get("end"))
        if a is None or b is None or b <= a or b <= t0 or a >= t_end:
            continue
        spans.append({"start": max(a, t0), "end": min(b, t_end)})
    if not spans:
        if bp.get("result") == "none":
            from ascender import busy
            return [], busy.none_words(bp).replace("today", "that day")
        return [], "no busy period that day"
    spans.sort(key=lambda x: x["start"])
    mins = round(sum(x["end"] - x["start"] for x in spans) / 60.0, 1)
    return spans, f"{len(spans)} busy period{'s' if len(spans) != 1 else ''}, {mins:g} min"


def _tier_spans(tiers_doc: Optional[Mapping[str, Any]], pool_id: str, day: str
                ) -> tuple[list[dict[str, float]], str]:
    """The tier check's busy moments, as spans."""
    if not isinstance(tiers_doc, Mapping):
        return [], "busy periods not known: no tier check that day"
    p = (tiers_doc.get("pools") or {}).get(pool_id)
    if not isinstance(p, Mapping):
        return [], "busy periods not known: the tier check has no result for this pool that day"
    if "moments" not in p:
        why = str(p.get("why") or "not known")
        if "saturation" in why:
            why = "no saturation data that day"
        return [], f"busy periods not known: {why}"
    t0, t_end = day_start(day), day_start(day) + DAY_S
    spans = []
    for m in p.get("moments") or []:
        if not isinstance(m, Mapping):
            continue
        a, b = at(day, m.get("start")), at(day, m.get("end"))
        if a is None:
            continue
        if b is None or b <= a:           # an end of "00:00": the end of the day
            b = t_end
        spans.append({"start": max(a, t0), "end": min(b, t_end)})
    if not spans:
        return [], "no busy moment that day"
    spans.sort(key=lambda s: s["start"])
    mins = sum(s["end"] - s["start"] for s in spans) / 60.0
    return spans, f"{len(spans)} busy moment{'s' if len(spans) != 1 else ''}, {mins:g} min"


def _busy_part(tiers_doc: Optional[Mapping[str, Any]], pool_id: str, day: str,
               busy_doc: Optional[Mapping[str, Any]] = None
               ) -> tuple[list[dict[str, float]], Optional[str]]:
    spans, note = busy_spans(tiers_doc, pool_id, day, busy_doc=busy_doc)
    return spans, (None if spans else note)


# --------------------------------------------------------------------------- #
# The SLO check
# --------------------------------------------------------------------------- #


def _window_s(text: Any) -> Optional[int]:
    from ascender import windows as wr
    try:
        return wr.window_seconds(str(text or "1h"))
    except ValueError:
        return None


def slo(goals_doc: Optional[Mapping[str, Any]], pool_id: str, day: str, *,
        tiers_doc: Optional[Mapping[str, Any]] = None,
        busy_doc: Optional[Mapping[str, Any]] = None) -> list[dict[str, Any]]:
    """One record per goal and tier that has an `slo` block with windows.
    Each point is the window's share over the target; the target line is the
    tier's allowed share. A daily-only goal has no record. `tiers_doc` (that
    day's tiers.json) and `busy_doc` (its busy.json) give the busy bands."""
    if not isinstance(goals_doc, Mapping):
        return []
    pool = (goals_doc.get("pools") or {}).get(pool_id) or {}
    busy, busy_note = _busy_part(tiers_doc, pool_id, day, busy_doc)
    t0, t_end = day_start(day), day_start(day) + DAY_S
    out = []
    for g in pool.get("goals") or []:
        if not isinstance(g, Mapping):
            continue
        block = g.get("slo")
        if not isinstance(block, Mapping) or not isinstance(block.get("tiers"), Mapping):
            continue
        length = _window_s(block.get("window"))
        for tier, t in sorted(block["tiers"].items()):
            if not isinstance(t, Mapping):
                continue
            rec = _slo_tier(str(g.get("id")), str(tier), t, day, length, t0, t_end,
                            block.get("window"))
            if rec is None:
                continue
            out.append(_record("slo", rec["title"], rec["lines"], unit="share",
                               span=[t0, t_end], target=rec["target"], busy=busy,
                               busy_note=busy_note, caption=rec["caption"],
                               key={"goal": str(g.get("id")), "tier": str(tier)}))
    return out


def _slo_tier(gid: str, tier: str, t: Mapping[str, Any], day: str, length: Optional[int],
              t0: float, t_end: float, window: Any) -> Optional[dict[str, Any]]:
    title = f"{gid}, the pool" if tier == "all" else f"{gid}, tier {tier}"
    allowed = _num(t.get("allowed_share"))
    target = ({"value": allowed, "words": f"allowed {fmt(allowed, 'share')}"}
              if allowed is not None else None)
    rows = t.get("windows")
    if not isinstance(rows, list) or not rows:
        return {"title": title, "lines": [], "target": target,
                "caption": f"not known: {t.get('why') or 'no windows'}"}
    if length is None:
        return {"title": title, "lines": [], "target": target,
                "caption": f"not known: the window length {window!r} cannot be read"}
    mr = t.get("min_requests")
    pts = []
    for i, w in enumerate(rows):
        if not isinstance(w, Mapping):
            continue
        start = at(day, w.get("start"))
        start = t0 + i * length if start is None else start
        end = min(start + length, t_end)
        when = _span_words(start, end)
        share, req = _num(w.get("share")), _num(w.get("requests"))
        res = w.get("result")
        if res in ("met", "missed") and share is not None:
            words = (f"{when}: {fmt(share, 'share')} of {req or 0:,.0f} requests over the "
                     f"target" + (f" (allowed {fmt(allowed, 'share')})" if allowed is not None
                                  else "") + (": missed" if res == "missed" else ""))
            pts.append((start, end, share, res, words))
        elif req is not None:
            fewer = f", fewer than {mr}" if mr is not None else ""
            pts.append((start, end, None, "too few", f"{when}: {req:,.0f} requests{fewer}"))
        else:
            pts.append((start, end, None, "not known",
                        f"{when}: not known: {w.get('why') or 'could not be read'}"))
    ln = line(title if tier == "all" else f"tier {tier}", pts)
    return {"title": title, "lines": [ln], "target": target,
            "caption": _slo_caption(t, ln, allowed)}


def _slo_caption(t: Mapping[str, Any], ln: Mapping[str, Any], allowed: Optional[float]) -> str:
    aw = f"allowed {fmt(allowed, 'share')}" if allowed is not None else "allowed not known"
    day = t.get("day") or {}
    if _num(day.get("requests")) == 0 and (t.get("windows_not_read") or 0) == 0:
        return "no requests that day"
    worst = t.get("worst")
    if isinstance(worst, Mapping) and _num(worst.get("share")) is not None:
        n = t.get("windows_missed")
        many = f" ({n} missed)" if isinstance(n, int) and n > 1 else ""
        return f"worst {worst.get('start')} UTC: {fmt(worst['share'], 'share')} over, {aw}{many}"
    known = [p for p in ln["points"] if p["value"] is not None]
    if not known:
        few = sum(1 for p in ln["points"] if p["state"] == "too few")
        return (f"no window could be judged: {few} too few, "
                f"{len(ln['points']) - few} not read")
    p = max(known, key=lambda p: (p["value"], -p["start"]))
    one = " (one window)" if len(ln["points"]) == 1 else ""
    return f"closest {clock(p['start'])} UTC: {fmt(p['value'], 'share')}, {aw}{one}"


# --------------------------------------------------------------------------- #
# The tier check
# --------------------------------------------------------------------------- #


def tiers(tiers_doc: Optional[Mapping[str, Any]], pool_id: str, day: str, *,
          busy_doc: Optional[Mapping[str, Any]] = None) -> list[dict[str, Any]]:
    """One record for the pool: a line per tier, the slowdown per window (the
    window's p95 / the tier's calm p95), against 1.0 (its own calm level,
    dotted) and the pool's squeeze level (`slowdown`, dashed)."""
    if not isinstance(tiers_doc, Mapping):
        return []
    p = (tiers_doc.get("pools") or {}).get(pool_id)
    if not isinstance(p, Mapping):
        return []
    from ascender import tiers as tiers_mod
    busy, busy_note = _busy_part(tiers_doc, pool_id, day, busy_doc)
    t0, t_end = day_start(day), day_start(day) + DAY_S
    s = p.get("settings") or {}
    sd = _num(s.get("slowdown")) or tiers_mod.DEFAULTS["slowdown"]
    target = {"value": sd, "words": f"squeeze level x{sd:g}"}
    base = {"value": 1.0, "words": "its own calm level"}
    head = dict(unit="factor", span=[t0, t_end], target=target, baseline=base, busy=busy,
                busy_note=busy_note, key={"pool": pool_id})
    title = "Slowdown per tier against its calm level"
    tr = p.get("trace")
    if not isinstance(tr, Mapping):
        why = (f"not known: {p.get('why')}" if p.get("result") == "not known" and p.get("why")
               and "moments" not in p else REDO.format(day=day))
        return [_record("tiers", title, [], caption=why, **head)]
    if tr.get("why"):
        return [_record("tiers", title, [], caption=f"no line: {tr['why']}", **head)]
    length = _window_s(tr.get("length"))
    if length is None:
        return [_record("tiers", title, [],
                        caption=f"no line: the window length {tr.get('length')!r} cannot be read",
                        **head)]
    measure = str(tr.get("measure") or p.get("squeeze_measure") or "ttft")
    calm = (((p.get("calm") or {}).get("used") or {}).get("measures") or {}).get(measure) or {}
    mpr = tr.get("min_point_requests")
    lines, notes = [], []
    every_req = []
    for tier in tiers_mod.tier_order((tr.get("tiers") or {}).keys()):
        arr = (tr.get("tiers") or {}).get(tier) or {}
        reqs, p95s = list(arr.get("requests") or []), list(arr.get("p95") or [])
        every_req += [x for x in reqs if x is not None]
        c = calm.get(tier) or {}
        cp = _num(c.get("p95")) if isinstance(c, Mapping) else None
        if not cp:
            why = (c.get("not known") if isinstance(c, Mapping) else None) or "not known"
            notes.append(f"tier {tier}: no line, its calm level is not known ({why})")
            continue
        pts = []
        for i, n in enumerate(reqs):
            start = t0 + i * length
            end = min(start + length, t_end)
            when = _span_words(start, end)
            v = _num(p95s[i]) if i < len(p95s) else None
            n = _num(n)
            if n is None:
                pts.append((start, end, None, "not known", f"{when}: not read"))
            elif v is None:
                fewer = f", fewer than {mpr}" if mpr is not None else ""
                pts.append((start, end, None, "too few", f"{when}: {n:,.0f} requests{fewer}"))
            else:
                slow = v / cp
                pts.append((start, end, slow, "missed" if slow >= sd - 1e-12 else "met",
                            f"{when}: {fmt(slow, 'factor')} its calm level (p95 {v:.2f} s, "
                            f"calm {cp:.2f} s), {n:,.0f} requests"))
        lines.append(line(f"tier {tier}", pts))
    cap = _tier_caption(lines, sd, every_req)
    if not lines and not notes:
        cap = "no tier had requests on this measure that day"
    if notes:
        cap = "; ".join([cap] + notes) if cap else "; ".join(notes)
    return [_record("tiers", title, lines, caption=cap,
                    **dict(head, key={"pool": pool_id, "measure": measure,
                                      "length": str(tr.get("length"))}))]


def _tier_caption(lines: Sequence[Mapping[str, Any]], sd: float, reqs: list) -> str:
    if not lines:
        return ""
    if reqs and not any(reqs):
        return "no requests that day"
    known = [(ln["name"], p) for ln in lines for p in ln["points"] if p["value"] is not None]
    if not known:
        pts = [p for ln in lines for p in ln["points"]]
        few = sum(1 for p in pts if p["state"] == "too few")
        return f"no window could be judged: {few} too few, {len(pts) - few} not read"
    n, p = max(known, key=lambda x: (x[1]["value"], -x[1]["start"]))
    word = "worst" if p["value"] >= sd - 1e-12 else "highest"
    return (f"{word} {n} at {clock(p['start'])} UTC: {fmt(p['value'], 'factor')} its calm level, "
            f"squeeze level x{sd:g}")


# --------------------------------------------------------------------------- #
# The traffic shape
# --------------------------------------------------------------------------- #


def _shape_unit(dim: str) -> str:
    if dim.startswith("request_rate"):
        return "per_s"
    if dim == "peak_to_mean":
        return "factor"
    if "tokens" in dim:
        return "tokens"
    return "share"


def _read_json(path: Path) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    if not path.is_file():
        return None, None
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        return None, f"{path.name} cannot be read: {exc}"
    return (doc, None) if isinstance(doc, dict) else (None, f"{path.name} is not a mapping")


def shape(ws: Path, pool_id: str, day: str, *, docs: Optional[Mapping[str, Any]] = None,
          tiers_doc: Optional[Mapping[str, Any]] = None,
          busy_doc: Optional[Mapping[str, Any]] = None) -> list[dict[str, Any]]:
    """One record per number and part of the day's shape check, across the 8
    days (the 7 normal days and the day itself): one point per day from that
    day's own shape.json. The baseline is the day's normal; the band is the
    owner's band around it. A day with no shape.json is a gap (not checked).
    `docs`: {day: shape.json doc or None} already read (else read here).
    With the day's hourly request rates saved, also one record of the day's
    request rate by hour against its normal."""
    from ascender import shape as shape_mod
    every = _days_before(day, NORMAL_DAYS) + [day]
    got: dict[str, Optional[Mapping[str, Any]]] = {}
    for d in every:
        if docs is not None and d in docs:
            got[d] = docs[d]
        else:
            got[d], why = _read_json(shape_mod.path_for(ws, d))
            if why:
                got[d] = {"unreadable": why}
    today = ((got.get(day) or {}).get("pools") or {}).get(pool_id)
    if not isinstance(today, Mapping):
        return []
    span = [day_start(every[0]), day_start(day) + DAY_S]
    dims = ((today.get("compare") or {}).get("dimensions") or {})
    marks = [{"at": day_start(day) + DAY_S / 2, "words": "the day checked"},
             {"at": day_start(every[-2]) + DAY_S / 2,
              "words": "the day before (a flag needs both outside)"}]
    out = []
    hours = _hours_record(today, day, tiers_doc, pool_id, busy_doc)
    if hours:
        out.append(hours)
    for dim in [d for d in shape_mod.DIMENSIONS + tuple(shape_mod.NEW) if d in dims]:
        d = dims[dim]
        if not isinstance(d, Mapping) or not isinstance(d.get("parts"), Mapping):
            continue
        src = shape_mod.NEW.get(dim, dim)
        unit = _shape_unit(src)
        for part, row in sorted(d["parts"].items()):
            if not isinstance(row, Mapping):
                continue
            out.append(_shape_record(dim, src, part, row, unit, every, got, pool_id, span,
                                     marks))
    return out


def _shape_record(dim: str, src: str, part: str, row: Mapping[str, Any], unit: str,
                  every: list[str], got: Mapping[str, Any], pool_id: str, span: list[float],
                  marks: list[dict[str, Any]]) -> dict[str, Any]:
    from ascender import shape as shape_mod
    mix = src in shape_mod.MIX_LABELS
    pts = []
    for d in every:
        start = day_start(d)
        doc = got.get(d)
        p = ((doc or {}).get("pools") or {}).get(pool_id) if isinstance(doc, Mapping) else None
        if not isinstance(p, Mapping):
            if isinstance(doc, Mapping) and doc.get("unreadable"):
                pts.append((start, start + DAY_S, None, "not known",
                            f"{d}: not known: {doc['unreadable']}"))
                continue
            pts.append((start, start + DAY_S, None, "not checked", f"{d}: not checked"))
            continue
        v = (p.get("values") or {}).get(src) or {}
        parts = v.get("parts") if isinstance(v, Mapping) else None
        if not isinstance(parts, Mapping):
            why = v.get("why") if isinstance(v, Mapping) else None
            pts.append((start, start + DAY_S, None, "not known",
                        f"{d}: not known: {why or 'not read'}"))
            continue
        val = _num(parts.get(part, 0.0 if mix else None))
        if val is None:
            why = ((v.get("not_known") or {}).get(part) if isinstance(v, Mapping) else None)
            pts.append((start, start + DAY_S, None, "not known",
                        f"{d}: not known: {why or 'no value for it'}"))
            continue
        crow = ((((p.get("compare") or {}).get("dimensions") or {}).get(dim) or {})
                .get("parts") or {}).get(part) or {}
        state = "outside" if crow.get("outside") is True else "inside"
        words = f"{d}: {fmt(val, unit)}" + (", outside its band" if state == "outside" else "")
        pts.append((start, start + DAY_S, val, state, words))
    normal = _num(row.get("normal"))
    baseline = ({"value": normal, "words": f"normal {fmt(normal, unit)} (median of the "
                                           f"{NORMAL_DAYS} days before)"}
                if normal is not None else None)
    band = None
    b = _num(row.get("band"))
    if normal is not None and b is not None:
        if src in shape_mod.SHARE:
            band = {"low": max(0.0, normal - b), "high": min(1.0, normal + b),
                    "words": f"band ±{b * 100:g} points"}
        elif b > 0:
            band = {"low": normal / b, "high": normal * b, "words": f"band x{b:g}"}
    # a new tier or model is judged against new_share; it is said in the
    # caption, not drawn as a target (the shares around it are far bigger)
    title = dim if part == shape_mod.ALL else f"{dim}, {part}"
    return _record("shape", title, [line(title, pts)], unit=unit, axis="days", span=span,
                   band=band, baseline=baseline, marks=marks,
                   caption=_shape_caption(row, unit, band, normal, dim),
                   key={"dimension": dim, "part": str(part)})


def _shape_caption(row: Mapping[str, Any], unit: str, band: Optional[Mapping[str, Any]],
                   normal: Optional[float], dim: str) -> str:
    v = _num(row.get("value"))
    if normal is None:
        why = row.get("why") or "too few days before"
        return f"normal not known: {why}; the day {fmt(v, unit)}"
    head = f"the day {fmt(v, unit)}, normal {fmt(normal, unit)}"
    if band is None:
        ns = _num(row.get("new_share"))
        if ns is not None:
            return head + f"; new when over {fmt(ns, 'share')} while normal is not" + (
                ": new" if row.get("outside") else "")
        return head + "; no band set"
    where = "outside" if row.get("outside") else "inside"
    before = row.get("outside_day_before")
    turned = before is True and row.get("direction_day_before") not in (
        None, row.get("direction"))
    bw = ("; the day before outside the other way" if turned else
          "; the day before outside too" if before is True else
          "; the day before inside" if before is False else
          "; the day before could not be judged")
    return f"{head}, {where} its band ({fmt(band['low'], unit)} to {fmt(band['high'], unit)}){bw}"


def _hours_record(p: Mapping[str, Any], day: str, tiers_doc: Optional[Mapping[str, Any]],
                  pool_id: str, busy_doc: Optional[Mapping[str, Any]] = None
                  ) -> Optional[dict[str, Any]]:
    v = (p.get("values") or {}).get("request_rate_mean") or {}
    hours = v.get("hours") if isinstance(v, Mapping) else None
    if not isinstance(hours, list) or not hours:
        return None
    t0 = day_start(day)
    length = DAY_S / len(hours)
    pts = []
    for i, x in enumerate(hours):
        start, end = t0 + i * length, t0 + (i + 1) * length
        x = _num(x)
        when = _span_words(start, end)
        pts.append((start, end, x, "inside" if x is not None else "not known",
                    f"{when}: {fmt(x, 'per_s')}" if x is not None else f"{when}: not read"))
    row = ((((p.get("compare") or {}).get("dimensions") or {}).get("request_rate_mean") or {})
           .get("parts") or {}).get("all") or {}
    normal = _num(row.get("normal"))
    busy, busy_note = _busy_part(tiers_doc, pool_id, day, busy_doc)
    known = [(s, x) for s, _e, x, _st, _w in pts if x is not None]
    if not known:
        cap = "no hour could be read"
    else:
        s, x = max(known, key=lambda k: (k[1], -k[0]))
        cap = f"busiest hour {clock(s)} UTC: {fmt(x, 'per_s')}" + (
            f", normal day mean {fmt(normal, 'per_s')}" if normal is not None else "")
        if all(x == 0 for _s, x in known):
            # Missing is never zero: an hour not read may hold the requests.
            gone = len(pts) - len(known)
            cap = ("no requests that day" if not gone else
                   f"no requests in the hours read; {gone} of {len(pts)} hours could not "
                   "be read")
    return _record("shape", "request rate by hour", [line("request rate", pts)], unit="per_s",
                   span=[t0, t0 + DAY_S],
                   baseline=({"value": normal, "words": "normal day mean"}
                             if normal is not None else None),
                   busy=busy, busy_note=busy_note, caption=cap,
                   key={"dimension": "request_rate_mean", "part": "all", "view": "hours"})


# --------------------------------------------------------------------------- #
# One pool, one day, from the workspace
# --------------------------------------------------------------------------- #


def for_day(ws: Path, pool_id: str, day: str, check: Optional[str] = None
            ) -> tuple[list[dict[str, Any]], list[str]]:
    """(every record of one pool and day, problems). `check`: only that
    check's. A file that cannot be read is named in problems; the rest still
    comes back."""
    from ascender import busy as busy_mod, goals, tiers as tiers_mod
    if check is not None and check not in CHECKS:
        raise ValueError(f"check {check!r}: one of {', '.join(CHECKS)}")
    ws = Path(ws)
    problems: list[str] = []
    tdoc, why = _read_json(tiers_mod.path_for(ws, day))
    if why:
        problems.append(f"{day}: {why}")
    bdoc, why = _read_json(busy_mod.path_for(ws, day))
    if why:
        problems.append(f"{day}: {why}")
    out: list[dict[str, Any]] = []
    if check in (None, "slo"):
        gdoc, why = _read_json(goals.path_for(ws, day))
        if why:
            problems.append(f"{day}: {why}")
        out += slo(gdoc, pool_id, day, tiers_doc=tdoc, busy_doc=bdoc)
    if check in (None, "shape"):
        try:
            out += shape(ws, pool_id, day, tiers_doc=tdoc, busy_doc=bdoc)
        except (OSError, ValueError, TypeError, AttributeError) as exc:
            problems.append(f"{day}: the traffic shape lines cannot be made: {exc}")
    if check in (None, "tiers"):
        out += tiers(tdoc, pool_id, day, busy_doc=bdoc)
    return out, problems


def for_flag(ws: Path, flag: Mapping[str, Any], day: str,
             cache: Optional[dict] = None) -> tuple[Optional[dict[str, Any]], list[str]]:
    """The record a flag's key points at, on that day: (record or None, problems).
    slo: by goal and tier; shape: by dimension and part; tiers: the pool's."""
    key = flag.get("key") or {}
    source = str(flag.get("source") or key.get("source") or "")
    pool = str(flag.get("pool_id") or key.get("pool") or "")
    if source not in CHECKS or not pool:
        return None, []
    ck = (pool, day, source)
    if cache is not None and ck in cache:
        recs, problems = cache[ck]
    else:
        recs, problems = for_day(ws, pool, day, source)
        if cache is not None:
            cache[ck] = (recs, problems)
    for r in recs:
        k = r.get("key") or {}
        if source == "slo" and (k.get("goal"), k.get("tier")) == (
                str(key.get("goal")), str(key.get("tier"))):
            return r, problems
        if source == "shape" and not k.get("view") and (k.get("dimension"), k.get("part")) == (
                str(key.get("dimension")), str(key.get("part"))):
            return r, problems
        if source == "tiers":
            return r, problems
    return None, problems


# --------------------------------------------------------------------------- #
# Text, for the CLI
# --------------------------------------------------------------------------- #


def text(records: Sequence[Mapping[str, Any]]) -> list[str]:
    """A short table per record: one row per window (time, value, state, words)."""
    out = []
    for r in records:
        out.append(f"{r['check']}: {r['title']}")
        extra = [x for x in (r.get("target") or {}, r.get("baseline") or {}, r.get("band") or {})
                 if x.get("words")]
        if extra:
            out.append("  " + "; ".join(x["words"] for x in extra))
        if r.get("busy"):
            out.append("  busy: " + ", ".join(_span_words(b["start"], b["end"])
                                              for b in r["busy"]))
        elif r.get("busy_note"):
            out.append(f"  {r['busy_note']}")
        for ln in r.get("lines") or []:
            for p in ln["points"]:
                when = _span_words(p["start"], p["end"], r.get("axis", "day"))
                who = f"{ln['name']:<10} " if len(r["lines"]) > 1 else ""
                val = fmt(p["value"], r["unit"]) if p["value"] is not None else "-"
                out.append(f"  {who}{when:<19} {val:>14}  {p['state']:<11} {p['words']}")
        out.append(f"  {r.get('caption') or ''}")
    return out


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def _cmd(args: Any) -> int:
    import os
    from ascender.recorder import cli as rcli
    from detectors.core import scope
    if not rcli.resolve_workspace(args):
        return 2
    ws = Path(os.path.expanduser(args.workspace))
    try:
        date.fromisoformat(args.day)
    except ValueError:
        print(f"STOPPED: --day {args.day!r} is not a day like 2026-11-14")
        return 1
    try:
        pools = scope.load_cluster(ws / "cluster.yaml").pool_ids()
    except (OSError, ValueError) as exc:
        print(f"STOPPED: cluster.yaml cannot be read: {exc}")
        return 1
    if args.pool not in pools:
        print(f"STOPPED: {args.pool!r} is not a pool in cluster.yaml ({', '.join(pools)})")
        return 1
    if not (ws / "snapshots" / args.day / "verdict").is_dir():
        print(f"STOPPED: {args.day} has no stored verdict")
        return 1
    records, problems = for_day(ws, args.pool, args.day, args.check)
    if args.json:
        print(json.dumps({"day": args.day, "pool": args.pool, "records": records,
                          "problems": problems}, indent=1, sort_keys=True, allow_nan=False))
        return 0
    which = f" ({args.check})" if args.check else ""
    print(f"Evidence for {args.pool} on {args.day}{which}:")
    for p in problems:
        print(f"  problem: {p}")
    if not records:
        print("  no line: no SLO, shape or tier check result with windows that day")
    for ln in text(records):
        print(f"  {ln}")
    return 0


def add_parser(top: Any) -> None:
    p = top.add_parser("evidence", help="what the SLO, shape and tier checks judged, window "
                                        "by window, for one pool and day (read only)")
    p.add_argument("--workspace", default=None)
    p.add_argument("--day", required=True, help="the snapshot day, YYYY-MM-DD")
    p.add_argument("--pool", required=True, help="the pool id in cluster.yaml")
    p.add_argument("--check", choices=CHECKS, default=None, help="only this check's lines")
    p.add_argument("--json", action="store_true", help="the records as JSON")
    p.set_defaults(func=_cmd)

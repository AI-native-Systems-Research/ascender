"""The evidence charts: small SVGs drawn on the server, styled by CSS
classes only (the page's CSP forbids a style attribute).

`evidence_line` draws what a check judged, window by window
(ascender/evidence.py records); `stall_strip` draws one stall event; `bar`
draws a number against its levels; `busy_strip` draws a pool's busy
windows across one day. Every
value from the workspace is escaped. No file reads, no page frame: the
pages and the JSON API both send these strings as they are.
"""
from __future__ import annotations

from html import escape
from typing import Any, Mapping, Optional, Sequence


def e(v: Any) -> str:
    return escape("" if v is None else str(v), quote=True)


EV_PAD_TOP, EV_PAD_BOTTOM, EV_PAD_LEFT, EV_PAD_RIGHT = 5, 3, 2, 4
#: Room for each line's name at its end, when a chart has several lines.
EV_NAME_W = 40
#: The y scale runs up to at most this many times the target.
EV_CAP = 5.0


def ev_top(ev: Mapping[str, Any]) -> float:
    """The y scale's top: the greater of 2 x target and the highest value,
    capped at 5 x target; with no target, the highest of what is drawn."""
    vals = [p["value"] for ln in ev.get("lines") or [] for p in ln["points"]
            if p.get("value") is not None]
    for k in ("baseline",):
        if ev.get(k):
            vals.append(ev[k]["value"])
    if ev.get("band"):
        vals.append(ev["band"]["high"])
    hi = max(vals, default=0.0)
    t = (ev.get("target") or {}).get("value")
    if t is not None and t > 0:
        return min(max(2 * t, hi), EV_CAP * t)
    return hi * 1.1 if hi > 0 else 1.0


def evidence_line(ev: Optional[Mapping[str, Any]], width: int = 180, height: int = 36) -> str:
    """A small, faint line of what a check judged (ascender/evidence.py):
    busy spans shaded behind, the band pale, the target dashed, the baseline
    dotted, each line broken at every gap (never joined across one, never a
    zero), missed or outside points marked by shape, a point above the
    scale on the top edge with an up-mark. Each window has an invisible
    rectangle whose <title> is its words, so hover shows them with no
    script. CSS classes only, no style attribute (the page's CSP)."""
    if not ev:
        return ""
    cap = f'<div class="ev-cap">{e(ev.get("caption") or "")}</div>' if ev.get("caption") else ""
    lines = [ln for ln in ev.get("lines") or [] if ln.get("points")]
    if not lines and not ev.get("busy"):
        return f'<div class="evline">{cap}</div>' if cap else ""
    t0, t1 = ev["span"]
    if t1 <= t0:
        t1 = t0 + 1.0
    names = len(lines) > 1
    pr = EV_PAD_RIGHT + (EV_NAME_W if names else 0)
    plot_w = max(10.0, width - EV_PAD_LEFT - pr)
    plot_h = max(6.0, height - EV_PAD_TOP - EV_PAD_BOTTOM)
    top = ev_top(ev)

    def x(t: float) -> float:
        return EV_PAD_LEFT + (min(max(t, t0), t1) - t0) / (t1 - t0) * plot_w

    def y(v: float) -> float:
        return EV_PAD_TOP + (1 - min(max(v, 0.0), top) / top) * plot_h
    bottom = EV_PAD_TOP + plot_h
    out = [f'<line class="ev-axis" x1="{EV_PAD_LEFT}" x2="{EV_PAD_LEFT + plot_w:.1f}" '
           f'y1="{bottom:.1f}" y2="{bottom:.1f}"/>']
    for b in ev.get("busy") or []:
        a, z = x(b["start"]), x(b["end"])
        out.append(f'<rect class="ev-busy" x="{a:.1f}" y="{EV_PAD_TOP}" '
                   f'width="{max(z - a, 0.5):.1f}" height="{plot_h:.1f}"/>')
    band = ev.get("band")
    if band:
        hi, lo = y(band["high"]), y(band["low"])
        out.append(f'<rect class="ev-band" x="{EV_PAD_LEFT}" y="{hi:.1f}" width="{plot_w:.1f}" '
                   f'height="{max(lo - hi, 0.5):.1f}"/>')
    base = ev.get("baseline")
    if base and base["value"] <= top:
        yb = y(base["value"])
        out.append(f'<line class="ev-base" x1="{EV_PAD_LEFT}" x2="{EV_PAD_LEFT + plot_w:.1f}" '
                   f'y1="{yb:.1f}" y2="{yb:.1f}"/>')
    tg = ev.get("target")
    if tg and tg["value"] <= top:
        yt = y(tg["value"])
        out.append(f'<line class="ev-target" x1="{EV_PAD_LEFT}" x2="{EV_PAD_LEFT + plot_w:.1f}" '
                   f'y1="{yt:.1f}" y2="{yt:.1f}"/>')
    hover: dict[tuple[float, float], list[str]] = {}
    for ln in lines:
        segs: list[list[tuple[float, float]]] = []
        last_end: Optional[float] = None
        end_at: Optional[tuple[float, float]] = None
        for p in ln["points"]:
            words = f'{ln["name"]}: {p["words"]}' if names else p["words"]
            hover.setdefault((p["start"], p["end"]), []).append(words)
            v = p.get("value")
            if v is None:
                last_end = None                  # a gap: the line breaks here
                continue
            cx, cy = x((p["start"] + p["end"]) / 2), y(v)
            if last_end is None or p["start"] > last_end + 1e-6 or not segs:
                segs.append([])                  # after a gap, or a space between windows
            segs[-1].append((cx, cy))
            last_end = p["end"]
            end_at = (cx, cy)
            if v > top:
                out.append(f'<polygon class="ev-up" points="{cx - 3:.1f},{EV_PAD_TOP + 3:.1f} '
                           f'{cx + 3:.1f},{EV_PAD_TOP + 3:.1f} {cx:.1f},{EV_PAD_TOP - 2:.1f}"/>')
            if p.get("state") in ("missed", "outside"):
                out.append(f'<polygon class="ev-miss" points="{cx:.1f},{cy - 3:.1f} '
                           f'{cx + 3:.1f},{cy:.1f} {cx:.1f},{cy + 3:.1f} {cx - 3:.1f},{cy:.1f}"/>')
        for s in segs:
            if len(s) == 1:
                out.append(f'<circle class="ev-dot" cx="{s[0][0]:.1f}" cy="{s[0][1]:.1f}" r="1.6"/>')
            else:
                pts = " ".join(f"{a:.1f},{b:.1f}" for a, b in s)
                out.append(f'<polyline class="ev-line" points="{pts}"/>')
        if names and end_at:
            out.append(f'<text class="ev-name" x="{EV_PAD_LEFT + plot_w + 3:.1f}" '
                       f'y="{end_at[1] + 3:.1f}">{e(ln["name"])}</text>')
    for m in ev.get("marks") or []:
        xm = x(m["at"])
        out.append(f'<g class="ev-mark"><line x1="{xm:.1f}" x2="{xm:.1f}" y1="{bottom - 4:.1f}" '
                   f'y2="{bottom + 2:.1f}"/><title>{e(m.get("words"))}</title></g>')
    for (a, z), words in sorted(hover.items()):
        xa, xz = x(a), x(z)
        out.append(f'<rect class="ev-hit" x="{xa:.1f}" y="0" width="{max(xz - xa, 1.0):.1f}" '
                   f'height="{height}"><title>{e(chr(10).join(words))}</title></rect>')
    label = ev.get("caption") or ev.get("title") or ""
    return (f'<div class="evline"><svg class="ev" viewBox="0 0 {width} {height}" width="{width}" '
            f'height="{height}" role="img" aria-label="{e(label)}"><title>{e(ev.get("title"))}'
            f'</title>{"".join(out)}</svg>{cap}</div>')


STRIP_W, STRIP_H = 220, 30


def stall_strip(strip: Optional[Mapping[str, Any]], label: str) -> str:
    """One faint strip per event: requests running as a line, tokens as bars,
    steps with no metrics shaded. A receipt, not a dashboard. An SVG with
    classes only (the page's CSP forbids inline style). Its own drawing, not
    evidence_line: it is a line and bars on two scales, per 30 s step."""
    if not strip or not strip.get("running"):
        return ""
    run = list(strip["running"])
    tok = list(strip.get("tokens") or [None] * len(run))
    n = len(run)
    w = STRIP_W / n
    top_r = max([v for v in run if v is not None] or [0]) or 1.0
    top_t = max([v for v in tok if v is not None] or [0]) or 1.0
    out = []
    for i in range(n):
        x = i * w
        if run[i] is None:
            out.append(f'<rect class="gap" x="{x:.1f}" y="0" width="{w:.1f}" height="{STRIP_H}"/>')
        if tok[i]:
            h = (STRIP_H - 4) * tok[i] / top_t
            out.append(f'<rect class="tok" x="{x:.1f}" y="{STRIP_H - h:.1f}" '
                       f'width="{max(w - 0.4, 0.4):.1f}" height="{h:.1f}"/>')
    pts: list[str] = []
    line: list[str] = []
    for i, v in enumerate(run):
        if v is None:
            if len(pts) > 1:
                line.append(" ".join(pts))
            pts = []
            continue
        pts.append(f"{i * w + w / 2:.1f},{STRIP_H - 2 - (STRIP_H - 6) * v / top_r:.1f}")
    if len(pts) > 1:
        line.append(" ".join(pts))
    out += [f'<polyline class="run" points="{p}"/>' for p in line]
    return (f'<svg class="strip" viewBox="0 0 {STRIP_W} {STRIP_H}" width="{STRIP_W}" '
            f'height="{STRIP_H}" role="img" aria-label="{e(label)}"><title>{e(label)}</title>'
            + "".join(out) + "</svg>")


# -- a number against its levels ------------------------------------------- #

BAR_W, BAR_H, BAR_PAD = 180, 16, 6


def short(x: float, unit: Optional[str] = None) -> str:
    """A number in a few digits, with % or x for its unit."""
    a = abs(x)
    if a >= 1000:
        s = f"{x:,.0f}"
    elif a >= 100:
        s = f"{x:.0f}"
    elif a >= 10:
        s = f"{x:.1f}"
    elif a >= 1:
        s = f"{x:.2f}".rstrip("0").rstrip(".")
    else:
        s = f"{x:.3g}"
    return s + {"percent": "%", "factor": "x"}.get(unit or "", "")


def zone(x: float, th: Mapping[str, float]) -> str:
    if x > th.get("crit_above", float("inf")) or x < th.get("crit_below", float("-inf")):
        return "crit"
    if x > th.get("warn_above", float("inf")) or x < th.get("warn_below", float("-inf")):
        return "warn"
    return "ok"


def bar(value: Optional[float], th: Mapping[str, float], *, dot: str, label: str,
        normal: Optional[float] = None, unit: Optional[str] = None,
        width: int = BAR_W) -> str:
    """A bar with its OK, warn and critical zones, a dot at the value and a
    tick at normal. No bar when there are no levels, or when OK is a single
    point (warn above 0, say): the words say it better."""
    if value is None or not th:
        return ""
    cuts = sorted(set(th.values()))
    pts = [value, *cuts] + ([normal] if normal is not None else [])
    lo, hi = min(0.0, *pts), max(pts)
    if unit == "ratio" and lo >= 0 and hi <= 1:
        hi = 1.0
    else:
        hi = hi + (hi - lo) * 0.15
    if hi <= lo:
        hi = lo + 1.0
    edges = [lo, *(c for c in cuts if lo < c < hi), hi]
    segs = [(a, b, zone((a + b) / 2, th)) for a, b in zip(edges, edges[1:]) if b > a]
    if not any(z == "ok" for _a, _b, z in segs):
        return ""

    def x(v: float) -> float:
        return BAR_PAD + (v - lo) / (hi - lo) * (width - 2 * BAR_PAD)
    out = [f'<rect class="z-{z}" x="{x(a):.1f}" y="5" width="{x(b) - x(a):.1f}" height="6"/>'
           for a, b, z in segs]
    if normal is not None:
        out.append(f'<line class="normal" x1="{x(normal):.1f}" x2="{x(normal):.1f}" '
                   f'y1="1" y2="15"/>')
    out.append(f'<circle class="dot {e(dot)}" cx="{x(value):.1f}" cy="8" r="5"/>')
    return (f'<svg class="bar" viewBox="0 0 {width} {BAR_H}" width="{width}" height="{BAR_H}" '
            f'role="img" aria-label="{e(label)}"><title>{e(label)}</title>{"".join(out)}</svg>')


# -- a pool's busy windows across one day ---------------------------------- #

#: A busy window set's name (ascender/busy.py).
BUSY_SET_WORDS = {"pressure": "Busy", "peak": "Busiest hour"}


def busy_strip(pool: str, s: Optional[Mapping[str, Any]]) -> Optional[dict[str, str]]:
    """{"svg", "text"}: a thin 24-hour strip of the pool's busy windows on
    the day shown, busy (pressure) and the busiest hour (peak), each named
    in words too; {"text"} alone when they are not known; None with no
    busy data."""
    if not s:
        return None
    res = s.get("result")
    if res in ("not known", None) and not s.get("pressure"):
        why = f": {s['why']}" if s.get("why") else ""
        return {"svg": "", "text": f"busy periods on {s.get('day')} not known{why}"}
    rects: list[str] = []
    words: list[str] = []
    for name, cls in (("pressure", "busy-p"), ("peak", "busy-k")):
        for w in s.get(name) or []:
            x = w["from"] * STRIP_W
            wd = max(1.0, (w["to"] - w["from"]) * STRIP_W)
            y, h = (0, STRIP_H) if name == "pressure" else (STRIP_H - 4, 4)
            rects.append(f'<rect class="{cls}" x="{x:.1f}" y="{y}" width="{wd:.1f}" '
                         f'height="{h}"><title>{e(BUSY_SET_WORDS[name])} '
                         f'{e(w["text"])}</title></rect>')
        if s.get(name):
            words.append(f"{BUSY_SET_WORDS[name].lower()}: "
                         + ", ".join(w["text"].replace(" UTC", "") for w in s[name]))
    ticks = "".join(f'<line class="busy-t" x1="{STRIP_W * h / 24:.1f}" y1="0" '
                    f'x2="{STRIP_W * h / 24:.1f}" y2="{STRIP_H}"/>' for h in (6, 12, 18))
    text = ("; ".join(words) + " UTC") if words else "no busy period"
    label = f"{pool} busy periods on {s.get('day')}: " + ("; ".join(words) + " UTC"
                                                          if words else "none")
    svg = (f'<svg class="busy-strip" viewBox="0 0 {STRIP_W} {STRIP_H}" width="{STRIP_W}" '
           f'height="{STRIP_H}" role="img" aria-label="{e(label)}"><title>{e(label)}</title>'
           f'<rect class="busy-day" x="0" y="0" width="{STRIP_W}" height="{STRIP_H}"/>'
           f'{ticks}{"".join(rects)}</svg>')
    return {"svg": svg, "text": text}

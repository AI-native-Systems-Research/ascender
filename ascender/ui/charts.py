"""The evidence charts: small SVGs drawn on the server, styled by CSS
classes only (the page's CSP forbids a style attribute).

`evidence_line` draws what a check judged, window by window
(ascender/evidence.py records); `stall_strip` draws one stall event. Every
value from the workspace is escaped. No file reads, no page frame: the
pages and the JSON API both send these strings as they are.
"""
from __future__ import annotations

from html import escape
from typing import Any, Mapping, Optional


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

"""Which EPP's numbers stand for a pool when two EPPs see the same requests.

The owner, 2026-12-01: for each number, use the EPP that actually recorded
it; when two EPPs see the same requests, use the one that shows the user's
side.

With prefill and decode split across two EPPs, each EPP sees every request.
The prefill one asks the model for one token, so its answers average about
one token, and it records every request as non-streaming (for which the
EPP's TTFT is the whole request time). The other one records what the user
got: streaming TTFT and the real answer.

The traffic check may name either as the pool's EPP in use. So, for each
EPP in use:

    prefill side   its answers that day average at most PREFILL_ANSWER_MAX
                   tokens (output-token sum / count)
    its twin       another EPP in the pool's namespace whose answers were
                   read and average more than PREFILL_ANSWER_MAX tokens,
                   and whose request count that day is within
                   TWIN_TOLERANCE of its own (an EPP whose answer size was
                   not read is never taken for the user's side)

With exactly one twin, the twin is used in its place, for every EPP number
(the request and error counts are the same requests either way). With no
single twin, two or more user-side EPPs whose request counts add up to the
prefill side's, within TWIN_TOLERANCE, are used together: routers that
serve together on the decode side (backlog item 3). They are taken from the
EPPs in use when any is a user side, else from the namespace. Otherwise the
EPP in use stays and the reason is said. An EPP that is not a prefill side
is never changed.

Read from the stored day only (small counters). Same input, same output.
"""
from __future__ import annotations

import math
from typing import Any, Mapping, Optional

from ascender import windows as wr

TWIN_TOLERANCE = 0.02
PREFILL_ANSWER_MAX = 1.5

REQUESTS = ("llm_d_epp_request_total", "inference_objective_request_total")
ANSWER = ("llm_d_epp_request_output_tokens", "inference_objective_output_tokens")


def _first(series: wr.Series, names: tuple[str, ...], suffix: str = "") -> Optional[str]:
    for n in names:
        if series.files(n + suffix):
            return n
    return None


def activity(series: wr.Series, day: str, namespace: str, label: str
             ) -> dict[str, dict[str, Optional[float]]]:
    """{EPP: {"requests", "answer_mean"}} for the EPPs in the namespace that
    day, each told apart by `label`."""
    def keep(lab: Mapping[str, str]) -> bool:
        return lab.get("namespace") in (None, namespace) and bool(lab.get(label))

    def per_epp(metric: Optional[str]) -> dict[str, float]:
        if metric is None:
            return {}
        t = wr.counter_table(series, metric, day, "1d", by=(label,), keep=keep,
                             max_step_s=math.inf)
        return {g[0]: row[0].value for g, row in t.groups.items() if row[0].known}

    req = per_epp(_first(series, REQUESTS))
    fam = _first(series, ANSWER, "_sum")
    tok = per_epp(fam + "_sum" if fam else None)
    cnt = per_epp(fam + "_count" if fam else None)
    out = {}
    for e, n in sorted(req.items()):
        c = cnt.get(e)
        t = tok.get(e)
        # No tokens read (the _sum series not saved for this EPP) is not 0
        # tokens: a 0.0 here would make the EPP look like the prefill side.
        out[e] = {"requests": n,
                  "answer_mean": (t / c) if c and t is not None else None}
    return out


def _prefill_side(a: Mapping[str, Optional[float]]) -> bool:
    m = a.get("answer_mean")
    return m is not None and (a.get("requests") or 0) > 0 and m <= PREFILL_ANSWER_MAX


def _shows_user_side(a: Mapping[str, Optional[float]]) -> bool:
    """Its answers were read and are real answers. An EPP whose answer size
    was not read is neither side: it is never taken for the user's side."""
    m = a.get("answer_mean")
    return m is not None and (a.get("requests") or 0) > 0 and m > PREFILL_ANSWER_MAX


def _unread(a: Mapping[str, Optional[float]]) -> bool:
    return a.get("answer_mean") is None and (a.get("requests") or 0) > 0


def _group(act: Mapping[str, Mapping[str, Optional[float]]], e: str, n: float,
           in_use: list[str]) -> list[str]:
    """Two or more user-side EPPs whose requests add up to the prefill
    side's (active-active routers on the decode side, backlog item 3): from
    the EPPs in use when any of them is a user side, else from the
    namespace. [] when they do not add up."""
    def user(o: str) -> bool:
        b = act.get(o)
        return o != e and b is not None and _shows_user_side(b)
    pick = [o for o in in_use if user(o)] or [o for o in act if user(o)]
    pick = sorted(dict.fromkeys(pick))
    if len(pick) < 2:
        return []
    total = sum(float(act[o]["requests"] or 0) for o in pick)
    return pick if abs(total - n) <= TWIN_TOLERANCE * max(total, n) else []


def user_side(series: wr.Series, day: str, namespace: str, label: str,
              in_use: list[str]) -> tuple[list[str], list[dict[str, Any]]]:
    """(the EPPs to use, [what was changed or kept, and why])."""
    act = activity(series, day, namespace, label)
    used, notes = [], []
    for e in in_use:
        a = act.get(e)
        if a is None or not _prefill_side(a):
            used.append(e)
            continue
        n = a["requests"]
        def same(b: Mapping[str, Optional[float]]) -> bool:
            return abs(b["requests"] - n) <= TWIN_TOLERANCE * max(b["requests"], n)
        twins = sorted(o for o, b in act.items()
                       if o != e and _shows_user_side(b) and same(b))
        # Same requests, but the answer size was not read: which side it
        # shows is not known, so it is not a twin and no swap is made.
        unread = sorted(o for o, b in act.items() if o != e and _unread(b) and same(b))
        head = (f"{e} sees only the prefill side (its answers average "
                f"{a['answer_mean']:.2f} tokens)")
        group = [] if len(twins) == 1 or unread else _group(act, e, n, in_use)
        if unread:
            used.append(e)
            notes.append({"in_use": e, "used": e,
                          "why": f"{head}; {', '.join(unread)} saw the same requests but "
                                 "its answer size was not read, so which EPP shows the "
                                 "user's side is not known; it stays"})
        elif len(twins) == 1:
            used.append(twins[0])
            notes.append({"in_use": e, "used": twins[0],
                          "why": f"{head}; {twins[0]} saw the same requests "
                                 f"({n:g} and {act[twins[0]]['requests']:g}) and shows the "
                                 "user's side, so its numbers are used"})
        elif group:
            total = sum(act[o]["requests"] for o in group)
            used.extend(group)
            notes.append({"in_use": e, "used": " + ".join(group),
                          "why": f"{head}; {' + '.join(group)} together saw the same requests "
                                 f"({n:g} and {total:g}): routers that serve together on the "
                                 "user's side, so their numbers are used"})
        else:
            used.append(e)
            notes.append({"in_use": e, "used": e,
                          "why": head + ("; no other EPP in the namespace saw the same "
                                         "requests, so it stays" if not twins else
                                         f"; {len(twins)} EPPs saw about the same requests "
                                         f"({', '.join(twins)}), so which is the user's side "
                                         "cannot be told; it stays")})
    return list(dict.fromkeys(used)), notes

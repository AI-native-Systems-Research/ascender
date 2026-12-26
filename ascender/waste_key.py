"""One pool's `waste` key in objective.yaml, as Ascender reads it (#491).

Here, apart from ascender/objective.py, because the tick reads the key
(ascender/waste.py, the goal priorities) and objective.py loads code the
tick must not. objective.py keeps every name below, and writes the key
(`objective.waste_key`).
"""
from __future__ import annotations

import datetime as dt
import re
from typing import Any, Mapping, Optional

_DAY = re.compile(r"^\d{4}-\d\d-\d\d$")
#: The waste goal's ID (#491): kept for it, so no goal in `goals:` takes it.
WASTE = "waste"
WASTE_ON, WASTE_OFF = "on", "off"
#: How each state may be written. YAML reads a bare on/off as true/false.
_WASTE_STATES = {WASTE_ON: (WASTE_ON, True), WASTE_OFF: (WASTE_OFF, False)}
#: `servers`: may the number of servers change. The first is the default.
WASTE_SERVERS = ("may-change", "fixed")
WASTE_DEFAULTS = {"servers": WASTE_SERVERS[0], "keep_spare": 0}
_WASTE_KEYS = ("state", "by", "at", "servers", "keep_spare")


def waste_state(value: Any) -> Optional[str]:
    """"on" or "off" for a `state` written any way it may be (a bare on is
    true in YAML), else None. Text is read without case or spaces."""
    if isinstance(value, str):
        value = value.strip().lower()
    for state, forms in _WASTE_STATES.items():
        if any(type(value) is type(f) and value == f for f in forms):
            return state
    return None


def _spare_ok(v: Any) -> bool:
    def whole(n: Any) -> bool:
        return isinstance(n, int) and not isinstance(n, bool) and n >= 0
    if isinstance(v, Mapping):
        return all(isinstance(k, str) and k.strip() and whole(n) for k, n in v.items())
    return whole(v)


def _waste_day_as_text(w: Mapping[str, Any]) -> dict[str, Any]:
    """`w` with a bare `at: 2026-12-22` (a date to YAML) as its text."""
    w = dict(w)
    if isinstance(w.get("at"), dt.date):
        w["at"] = w["at"].isoformat()
    return w


def waste_problems(w: Any, where: str) -> list[str]:
    """Problems with one pool's `waste` key. Empty: fine."""
    if not isinstance(w, Mapping):
        return [f"{where} must be a mapping with a state (\"on\" or \"off\")"]
    errs = []
    w = _waste_day_as_text(w)
    state = waste_state(w.get("state"))
    if state is None:
        errs.append(f"{where}.state {w.get('state')!r}: \"on\" or \"off\"")
    for k in ("by", "at"):
        if k in w and (not isinstance(w[k], str) or not w[k].strip()):
            errs.append(f"{where}.{k} must be text")
    if isinstance(w.get("at"), str) and w["at"].strip() and not _DAY.match(w["at"]):
        errs.append(f"{where}.at {w['at']!r}: a day like '2026-12-22'")
    if state == WASTE_OFF:
        for k, word in (("by", "who"), ("at", "on which day")):
            if not w.get(k):
                errs.append(f"{where}.{k}: say {word} waste was turned off")
    if "servers" in w and w["servers"] not in WASTE_SERVERS:
        errs.append(f"{where}.servers {w['servers']!r}: one of {', '.join(WASTE_SERVERS)}")
    if "keep_spare" in w and not _spare_ok(w["keep_spare"]):
        errs.append(f"{where}.keep_spare must be a whole number of servers, 0 or more, or "
                    "one per role (like {prefill: 1})")
    for k in sorted(set(w) - set(_WASTE_KEYS), key=str):
        errs.append(f"{where}.{k}: not a waste setting (use {', '.join(_WASTE_KEYS)})")
    return errs


def waste(pool: Any) -> Optional[dict[str, Any]]:
    """One pool's waste key as Ascender reads it: `state` "on" or "off",
    `by` and `at` when given, and `servers` and `keep_spare` with their
    defaults filled in. None when the pool has no waste key (nobody
    decided yet) or the key cannot be read (`objective check` names it)."""
    w = pool.get(WASTE) if isinstance(pool, Mapping) else None
    if not isinstance(w, Mapping) or waste_problems(w, WASTE):
        return None
    w = _waste_day_as_text(w)
    out: dict[str, Any] = {"state": waste_state(w["state"])}
    for k in ("by", "at"):
        if w.get(k):
            out[k] = w[k]
    for k, default in WASTE_DEFAULTS.items():
        v = w.get(k, default)
        out[k] = dict(v) if isinstance(v, Mapping) else v
    return out

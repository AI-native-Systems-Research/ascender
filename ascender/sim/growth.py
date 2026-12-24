"""Whether a day's shape flag is traffic growth (#493): a leaf module the
tick's grouping (cases/group.py) can import without the twin's code.
sim/capacity.py uses the same rule for its traffic leads."""

from __future__ import annotations

from typing import Any, Mapping

#: The shape alert's request rate numbers (ascender/shape.py DIMENSIONS).
RATE_DIMENSIONS = ("request_rate_mean", "request_rate_peak")


def is_growth(sig: Mapping[str, Any]) -> bool:
    """Whether a day's shape flag is traffic growth: a request rate number
    (RATE_DIMENSIONS) above its normal. Growth opens a finding; any other
    shape change alone is a notice (group.triage)."""
    key = sig.get("key") or {}
    if (sig.get("source") or key.get("source")) != "shape" or \
            (sig.get("dimension") or key.get("dimension")) not in RATE_DIMENSIONS:
        return False
    v, n = sig.get("value"), sig.get("normal")
    return isinstance(v, (int, float)) and isinstance(n, (int, float)) and v > n

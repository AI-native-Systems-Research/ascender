"""Which label names a snapshot's raw data carries, per metric (offline).

Used for the one-off Phase 2 check "is any EPP metric labelled by
objective?". It reads only the snapshot's `series/` files; it asks nothing
new. `share_by` adds up a counter's increase over the day, per value of one
label, for one EPP.

    ascender snapshot labels --day D [--prefix llm_d_epp] [--share METRIC LABEL --epp NAME]
"""
from __future__ import annotations

import gzip
import json
from collections import defaultdict
from pathlib import Path
from typing import Any, Iterable, Iterator, Optional

#: Label names that would say a series is split by objective or by class
#: of traffic. Checked for by name.
OBJECTIVE_LIKE = ("objective", "inference_objective", "inferenceobjective", "priority",
                  "criticality", "fairness_id", "flow_id", "band")
COMMON = {"__name__", "instance", "job", "pod", "namespace", "endpoint", "service",
          "container", "prometheus"}


def _results(path: Path) -> list[dict[str, Any]]:
    doc = json.loads(gzip.decompress(path.read_bytes()))
    body = doc.get("body", doc) if isinstance(doc, dict) else {}
    return ((body or {}).get("data") or {}).get("result") or []


def series_files(snapshot: Path, metric: Optional[str] = None) -> Iterator[tuple[str, Path]]:
    root = Path(snapshot) / "series"
    for d in sorted(root.iterdir()) if root.is_dir() else []:
        if d.is_dir() and (metric is None or d.name == metric):
            for f in sorted(d.glob("*.json.gz")):
                yield d.name, f


def label_names(snapshot: Path, prefix: str = "") -> dict[str, list[str]]:
    """metric -> its label names (common ones left out)."""
    out: dict[str, set[str]] = defaultdict(set)
    for metric, f in series_files(snapshot):
        if metric.startswith(prefix):
            for r in _results(f):
                out[metric].update(set(r.get("metric", {})) - COMMON)
    return {m: sorted(v) for m, v in sorted(out.items())}


def objective_like(names: dict[str, list[str]]) -> dict[str, list[str]]:
    return {m: [l for l in ls if l in OBJECTIVE_LIKE] for m, ls in names.items()
            if any(l in OBJECTIVE_LIKE for l in ls)}


def share_by(snapshot: Path, metric: str, label: str, *, epp: Optional[str] = None,
             epp_label: str = "app_kubernetes_io_name") -> dict[str, dict[str, Any]]:
    """label value -> {"increase", "share", "series"}: a counter's increase
    over the saved range, per value. A reset counts its new value."""
    pts: dict[tuple, list[tuple[float, float]]] = defaultdict(list)
    for _m, f in series_files(snapshot, metric):
        for r in _results(f):
            m = r.get("metric", {})
            if epp is not None and m.get(epp_label) != epp:
                continue
            pts[tuple(sorted(m.items()))] += [(float(t), float(v)) for t, v in r.get("values", [])]
    by: dict[str, float] = defaultdict(float)
    count: dict[str, int] = defaultdict(int)
    for key, p in pts.items():
        p.sort()
        inc = sum((b - a) if b >= a else b for (_, a), (_, b) in zip(p, p[1:]))
        v = str(dict(key).get(label))
        by[v] += inc
        count[v] += 1
    total = sum(by.values())
    return {v: {"increase": round(x), "share": round(x / total, 4) if total else None,
                "series": count[v]} for v, x in sorted(by.items())}

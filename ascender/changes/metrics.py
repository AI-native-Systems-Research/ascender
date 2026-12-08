"""Metric names in the daily series count, and the refit seam.

Each day's `series-count.json` asks how many series each of the
detectors' metric names has, in the pool's namespace. A name that was
asked on both days and had series before but none now has gone (renamed
or removed, say after an llm-d upgrade). A name with series now and none
before has appeared. A name asked on only one of the two days is not a
cluster change: the question list changed. A day whose count failed or
was not recorded is "not known".

A metric change, or a new llm-d or vLLM version (diff.py), re-runs metric
discovery and rule fitting (design, "Rules lifecycle"). That is Phase 8's
onboarding (ascender.rules.onboard), run here for each pool the change is
about, as a **draft only**: it writes
rules/drafts/onboard-<pool>-<day>/ (fitted.yaml, onboard.json, report.md)
and never rules/fitted.yaml. The owner's `approve` on the item writes it
into rules/fitted.yaml, keeping the rules they changed (ascender.rules.adopt).

The change is handed to a **refit seam**: `Refit.draft(...)` returns what
the inbox item says. `local()` is the onboarding one (OnboardRefit). A pool
onboarding can't run for (no stored raw data for its namespace on the day,
say) says why; nothing is guessed.

A pool's draft for a day is made once. When its onboard.json is already
there it is read back, not made again, so the day's changes file stays the
same when rules/fitted.yaml changes later (`ascender rules onboard --pool P
--day D` drafts it again).
"""
from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Protocol

from ascender.recorder import rawdata
from ascender.snapshot import not_collected as nc

FILE = "series-count.json"
_NAMES = re.compile(r'__name__=~"\^\(([^)]*)\)\$"')
_NS = re.compile(r'(?:exported_)?namespace="([^"]+)"')
COLLECTED, NOT_COLLECTED = "collected", "not collected"
DETECTORS = Path(__file__).resolve().parents[2] / "detectors"


def count_file(folder: Path, namespace: Optional[str] = None) -> Path:
    """The day's series count: series-count.json, or with `namespace` the
    one for that namespace (series-count.<namespace>.json on a day that
    records several namespaces, or the plain file when it asked about that
    namespace)."""
    if namespace is None:
        return Path(folder) / FILE
    return rawdata.count_files(Path(folder)).get(namespace) or \
        Path(folder) / f"series-count.{namespace}.json"


def count_facts(folder: Path, namespace: Optional[str] = None) -> dict[str, Any]:
    """{status, why, asked: [names], counts: {name: n}, namespaces}."""
    p = count_file(folder, namespace)
    if not p.is_file():
        reasons = {e.get("what"): e.get("why") for e in
                   (json.loads((Path(folder) / nc.FILE).read_text(encoding="utf-8"))
                    if (Path(folder) / nc.FILE).is_file() else [])}
        return {"status": NOT_COLLECTED, "why": reasons.get("series-count")
                or "no series count in the snapshot", "asked": [], "counts": {}}
    doc = json.loads(p.read_text(encoding="utf-8"))
    if not doc.get("ok"):
        return {"status": NOT_COLLECTED, "why": f"the count failed: {doc.get('error')}",
                "asked": [], "counts": {}}
    query = str((doc.get("question") or {}).get("query") or "")
    asked = sorted({n for grp in _NAMES.findall(query) for n in grp.split("|") if n})
    return {"status": COLLECTED, "why": None, "asked": asked,
            "namespaces": sorted(set(_NS.findall(query))),
            "counts": rawdata.series_counts(doc.get("body"))}


def diff_counts(was: Mapping[str, Any], now: Mapping[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {"gone": [], "appeared": [], "count_changed": [],
                           "asked_only_before": [], "asked_only_now": [], "not_known": []}
    if was.get("status") != COLLECTED or now.get("status") != COLLECTED:
        out["not_known"].append({"what": "series count", "why": now.get("why")
                                 if now.get("status") != COLLECTED else was.get("why")})
        return out
    a_asked, b_asked = set(was["asked"]), set(now["asked"])
    out["asked_only_before"] = sorted(a_asked - b_asked)
    out["asked_only_now"] = sorted(b_asked - a_asked)
    for name in sorted(a_asked & b_asked):
        a, b = was["counts"].get(name, 0), now["counts"].get(name, 0)
        if a and not b:
            out["gone"].append({"metric": name, "was": a, "now": 0})
        elif b and not a:
            out["appeared"].append({"metric": name, "was": 0, "now": b})
        elif a != b:
            out["count_changed"].append({"metric": name, "was": a, "now": b})
    return out


# --------------------------------------------------------------------------- #
# Which rules read a metric
# --------------------------------------------------------------------------- #


def _spellings(name: str) -> set[str]:
    return {name, name.replace(":", "_"), name.replace("vllm_", "vllm:", 1)}


def readers(names: Iterable[str], detectors: Path = DETECTORS) -> dict[str, dict[str, Any]]:
    """metric -> {rules: [rule pack rule IDs whose questions name it],
    files: [other detector config files that name it]}."""
    import yaml
    names = list(names)
    out = {n: {"rules": [], "files": []} for n in names}
    for f in sorted((detectors / "rule_pack" / "rules").glob("*.yaml")):
        for rule in yaml.safe_load(f.read_text(encoding="utf-8")) or []:
            if not isinstance(rule, Mapping) or "id" not in rule:
                continue
            text = json.dumps({k: rule.get(k) for k in ("query", "queries", "guards")})
            for n in names:
                if any(s in text for s in _spellings(n)):
                    out[n]["rules"].append(str(rule["id"]))
    others = [detectors / "peer_group" / "config" / "metrics.yaml",
              detectors / "headroom" / "metrics_manifest.yaml"]
    for f in others:
        if not f.is_file():
            continue
        text = f.read_text(encoding="utf-8")
        for n in names:
            if any(s in text for s in _spellings(n)):
                out[n]["files"].append(f.relative_to(detectors.parent).as_posix())
    return out


# --------------------------------------------------------------------------- #
# The refit seam
# --------------------------------------------------------------------------- #


class Refit(Protocol):
    def draft(self, workspace: Path, *, day: str, metric_diff: Mapping[str, Any],
              versions: Iterable[Mapping[str, Any]], pools: Iterable[str] = (),
              cluster: Any = None) -> dict[str, Any]:
        """A draft for the inbox: what discovery and fitting found for each
        pool, or why they did not run."""
        ...


def _base(day: str, metric_diff: Mapping[str, Any], versions: Iterable[Mapping[str, Any]]
          ) -> dict[str, Any]:
    changed = [x["metric"] for k in ("gone", "appeared") for x in metric_diff.get(k) or []]
    return {"day": day,
            "metrics": {k: list(metric_diff.get(k) or []) for k in ("gone", "appeared")},
            "versions": [dict(v) for v in versions],
            "readers": readers(changed)}


def _rel(ws: Path, p: Path) -> str:
    try:
        return Path(p).resolve().relative_to(Path(ws).resolve()).as_posix()
    except ValueError:
        return str(p)


class OnboardRefit:
    """Runs onboarding (discovery and fitting) for each pool, as a draft."""

    built = True

    def _one(self, ws: Path, pid: str, day: str, cluster: Any) -> dict[str, Any]:
        from ascender.rules import onboard
        folder = onboard.draft_folder(ws, pid, day)
        data = folder / "onboard.json"
        if data.is_file():
            try:
                doc = json.loads(data.read_text(encoding="utf-8"))
                return {"ran": True, "folder": _rel(ws, folder), "report": _rel(ws, folder / "report.md"),
                        "fitted": _rel(ws, folder / "fitted.yaml"),
                        "diff": doc.get("diff_from_current_fit") or {},
                        "needs_a_look": list(doc.get("needs_a_look") or [])}
            except (OSError, ValueError):
                pass                      # unreadable: draft it again
        try:
            # workers=1: no extra processes from a tick
            res = onboard.onboard(ws, pid, day=day, cluster=cluster, workers=1)
        except onboard.OnboardError as exc:
            return {"ran": False, "why": str(exc)}
        return {"ran": True, "folder": _rel(ws, res.folder),
                "report": _rel(ws, res.report), "fitted": _rel(ws, res.fitted),
                "diff": res.diff, "needs_a_look": list(res.needs_a_look)}

    def draft(self, workspace: Path, *, day: str, metric_diff: Mapping[str, Any],
              versions: Iterable[Mapping[str, Any]], pools: Iterable[str] = (),
              cluster: Any = None) -> dict[str, Any]:
        out = _base(day, metric_diff, versions)
        per = {pid: self._one(Path(workspace), pid, day, cluster) for pid in sorted(set(pools))}
        out["pools"] = per
        out["ran"] = any(p["ran"] for p in per.values())
        if not per:
            out["why"] = "no declared pool is named by the change"
        elif not out["ran"]:
            out["why"] = "onboarding could not run for any pool named (see each pool)"
        return out


def local() -> Refit:
    return OnboardRefit()


def draft_text(d: Mapping[str, Any]) -> str:
    """The draft in plain words, for the inbox item's body."""
    lines = []
    for k, what in (("gone", "had series before and has none now"),
                    ("appeared", "had no series before and has some now")):
        for x in (d.get("metrics") or {}).get(k) or []:
            r = (d.get("readers") or {}).get(x["metric"]) or {}
            who = ", ".join(r.get("rules") or []) or "no rule pack rule"
            also = f"; also named in {', '.join(r['files'])}" if r.get("files") else ""
            lines.append(f"- `{x['metric']}` {what} ({x['was']} -> {x['now']} series). "
                         f"Read by: {who}{also}.")
    for v in d.get("versions") or []:
        was = ", ".join(v.get("was") or ["none"])
        now = ", ".join(v.get("now") or ["none"])
        lines.append(f"- {v.get('component')} `{v.get('container')}` image {v.get('kind')}: "
                     f"{was} -> {now}")
    lines.append("")
    for pid, p in sorted((d.get("pools") or {}).items()):
        if not p.get("ran"):
            lines.append(f"- pool `{pid}`: discovery and fitting did not run: {p.get('why')}")
            continue
        diff = p.get("diff") or {}
        what = (f"{len(diff)} difference(s) from rules/fitted.yaml: "
                + ", ".join(sorted(diff)[:8]) + (" ..." if len(diff) > 8 else "")
                if diff else "no difference from rules/fitted.yaml")
        look = (f"; {len(p['needs_a_look'])} thing(s) need a look"
                if p.get("needs_a_look") else "")
        lines.append(f"- pool `{pid}`: discovery and fitting ran. Draft in "
                     f"`{p.get('folder')}/` (read `{p.get('report')}`): {what}{look}.")
    if not d.get("ran"):
        lines.append("")
        lines.append("Metric discovery and rule fitting did not run: " + str(d.get("why")) + ".")
    else:
        lines.append("")
        lines.append("Nothing is in use until you answer `approve`: Ascender then writes "
                     "each pool's draft into rules/fitted.yaml, keeping every rule you "
                     "changed, and keeps a dated copy of the old file.")
    return "\n".join(lines)

"""The fast path's read scope and bundle check.

`ascender/bootstrap/fast.py` is the command; this module is the part the
recorder, `cluster discover` and the writers call: the read gate, the two
events, the bundle's part check, and what `bootstrap status` shows of the
fast path.

It is split out on purpose: the words in this module are kept free of the
ones the tick's own code may never name (tests/test_phase3_tick_safety.py
lists them), so the gate can sit in the recorder's import graph without
dragging the whole fast path -- whose command strings must say what they
say -- into the tick's reach.
"""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import urlsplit

import yaml

from ascender import ledger
from detectors.core import scope

ROOT = "bootstrap/fast"
STAGE = "stage"
BUNDLE = "bundle.json"
ANSWERS = "answers.yaml"
SCHEMA_BUNDLE = "bootstrap-fast-bundle/1"
SCHEMA_ANSWERS = "bootstrap-fast-answers/1"
#: The two events: yes 1 (the reads) and yes 2 (every file).
READS = "fast-reads"
APPROVED = "fast-approved"
CODE_LEN = 12
#: How long yes 1 lasts, in hours, when yes 2 does not come first.
HOURS = 24


class FastError(ValueError):
    pass


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha_text(text: str) -> str:
    return _sha(text.encode("utf-8"))


def stage(ws: Path) -> Path:
    """The stage folder: a small workspace of its own, inside the real one."""
    return Path(ws) / ROOT / STAGE


def bundle_path(ws: Path) -> Path:
    return Path(ws) / ROOT / BUNDLE


def real_workspace(ws: Path) -> Path:
    """The workspace a path belongs to: itself, unless it is the stage."""
    ws = Path(ws).resolve()
    if ws.name == STAGE and ws.parent.name == "fast" and ws.parent.parent.name == "bootstrap":
        return ws.parents[2]
    return ws


# --------------------------------------------------------------------------- #
# The two events, and the read scope they carry
# --------------------------------------------------------------------------- #


def _events(ws: Path, kind: str) -> list[dict[str, Any]]:
    p = ledger.workspace_events(real_workspace(ws))
    if not p.is_file():
        return []
    try:
        return [e for e in ledger.read(p) if e.get("kind") == kind]
    except (OSError, ValueError, ledger.EventError):
        return []


def reads_event(ws: Path) -> Optional[dict[str, Any]]:
    """The newest `fast-reads` event (yes 1), or None."""
    got = _events(ws, READS)
    return got[-1] if got else None


def approved_event(ws: Path) -> Optional[dict[str, Any]]:
    """The `fast-approved` event (yes 2), or None."""
    got = _events(ws, APPROVED)
    return got[-1] if got else None


def _parse_at(text: Any) -> datetime:
    return datetime.strptime(str(text)[:19], "%Y-%m-%dT%H:%M:%S").replace(tzinfo=timezone.utc)


def _ran_out(ev: Mapping[str, Any], now: Optional[datetime]) -> bool:
    t = _parse_at(ev.get("at"))
    return (now or datetime.now(timezone.utc)) >= t + timedelta(hours=HOURS)


def _run_out_words(ev: Mapping[str, Any]) -> str:
    return _parse_at(ev.get("at")).strftime("%Y-%m-%dT%H:%M UTC")


def _stage_cluster(ws: Path) -> Optional[scope.Cluster]:
    cp = stage(real_workspace(ws)) / "cluster-discover" / "draft" / "cluster.yaml"
    try:
        return scope.load_cluster(cp) if cp.is_file() else None
    except (scope.ScopeError, OSError, ValueError):
        return None


def _stage_host(ws: Path) -> Optional[str]:
    """The Prometheus host the stage's cluster.yaml names, if it is drafted."""
    try:
        raw = yaml.safe_load((stage(real_workspace(ws)) / "cluster-discover" / "draft" /
                              "cluster.yaml").read_text(encoding="utf-8")) or {}
        url = str((raw.get("prometheus") or {}).get("url") or "")
    except (OSError, ValueError, yaml.YAMLError):
        return None
    return urlsplit(url).netloc or None


def _scope_namespaces(ws: Path) -> set[str]:
    """The namespaces the fast path may read: those the find saw, plus those
    the stage's cluster.yaml drafts."""
    out: set[str] = set()
    real = real_workspace(ws)
    found = stage(real) / "cluster-discover" / "found.json"
    try:
        doc = json.loads(found.read_text(encoding="utf-8"))
        out |= {str(p.get("namespace")) for p in doc.get("pools") or [] if p.get("namespace")}
    except (OSError, ValueError):
        pass
    c = _stage_cluster(ws)
    if c is not None:
        out |= {p.namespace for p in c.pools}
    return out


def gate_read(ws: Path, what: str, *, host: Optional[str] = None,
              server: Optional[str] = None,
              namespaces: Sequence[str] = (), covered_by: Optional[Mapping[str, Any]] = None,
              find: Optional[str] = None, find_namespaces: Sequence[str] = (),
              find_fallback: bool = False, now: Optional[datetime] = None,
              environ: Optional[Mapping[str, str]] = None) -> None:
    """Refuse a read the fast path's read yes does not cover. Only gates
    when a fast path is in progress for this workspace tree: with no
    `fast-reads` event, once the bundle is approved, or once the workspace
    has a cluster.yaml (the fast path is over, or was left for the
    interview path), reads are gated by their own yeses, as today.
    `covered_by`: the yes that covers this read (the fast path itself), in
    place of the newest one. `server`: the Kubernetes server a kubectl read
    would go to, checked against the one the yes named. `find`: which find
    this is (`inferencepools` or `deployments`), with the namespaces it
    reads (`find_namespaces`, empty for every one); both are checked
    against the yes (`_gate_find`). `find_fallback`: this find (`deployments`,
    or `list-namespaces`) runs only because the InferencePool find, in
    the same call, answered Forbidden; only `cluster_discover.find` sets
    it."""
    ev = covered_by if covered_by is not None else reads_event(ws)
    if ev is None:
        return
    if covered_by is None and approved_event(ws) is not None:
        return
    if covered_by is None and (real_workspace(ws) / "cluster.yaml").is_file():
        return
    if _ran_out(ev, now):
        raise FastError(
            f"{what} is not covered: the fast path's read yes ran out at "
            f"{_run_out_words(ev)} (it lasts until the bundle is approved, or {HOURS} hours, "
            "whichever comes first). Show the owner the reads again (`ascender bootstrap fast "
            "start`) for a new yes")
    if server is not None:
        want = str((ev.get("detail") or {}).get("server") or "").rstrip("/")
        if want and str(server).rstrip("/") != want:
            raise FastError(f"{what} would read Kubernetes at {server}, but the fast path's "
                            f"yes covers {want} only (the cluster the kubeconfig named when "
                            "the owner said yes). Show the owner the reads again for a new "
                            "yes, with the right context")
    if host is not None:
        want = _stage_host(ws)
        if want is not None and str(host) != want:
            raise FastError(f"{what} would read {host}, but the fast path's yes covers "
                            f"{want} only (the Prometheus the find found). Show the owner the "
                            "reads again for a new yes, or draft with the right cluster")
    if find is not None:
        _gate_find(ev, what, find, find_namespaces, fallback=find_fallback)
    if namespaces:
        allowed = _scope_namespaces(ws)
        bad = sorted({str(n) for n in namespaces} - allowed)
        if bad:
            raise FastError(f"{what} would read namespace(s) {', '.join(bad)}, which the fast "
                            "path's yes does not cover (only the namespaces of the pools the "
                            "owner picks, and those the find saw)")


#: The two finds, and the namespace list, in the owner's words.
FIND_WORDS = {"inferencepools": "the InferencePool find",
              "deployments": "the find from the EPP deployments",
              "list-namespaces": "the list of the namespaces the account can reach"}


def _gate_find(ev: Mapping[str, Any], what: str, kind: str,
               namespaces: Sequence[str], fallback: bool = False) -> None:
    """A find is covered only when it is the find the yes named (the
    InferencePool find, or the one from the EPP deployments) and reads
    only the namespaces the yes named. A yes that named no namespace
    covers every one.

    The fallback: under a yes for the InferencePool find, the find from
    the EPP deployments (or, with no namespace named, the namespace list)
    is covered only when `fallback` is set (the InferencePool find, in
    this same call, answered Forbidden) and the yes named that fallback
    (`detail.fallback`). A yes from before the fallback existed names
    none, so it is refused: the owner sees the reads again."""
    detail = ev.get("detail") or {}
    want = str(detail.get("pools_from") or "inferencepools")
    if fallback and want == "inferencepools" and kind in ("deployments", "list-namespaces"):
        if detail.get("fallback") != kind:
            raise FastError(f"{what} is not covered: the fast path's yes covers the "
                            "InferencePool find only, not "
                            f"{FIND_WORDS[kind]} when that read answers Forbidden. Show the "
                            "owner the reads again (`ascender bootstrap fast start`) for a "
                            "new yes")
    elif kind != want:
        raise FastError(f"{what} is not covered: the fast path's yes covers "
                        f"{FIND_WORDS.get(want, want)} only. Show the owner the reads again "
                        "(`ascender bootstrap fast start`) for a new yes")
    allowed = {str(n) for n in detail.get("namespaces") or []}
    if not allowed:
        return
    asked = {str(n) for n in namespaces}
    if not asked:
        raise FastError(f"{what} would read every namespace, but the fast path's yes covers "
                        f"{', '.join(sorted(allowed))} only. Name those with --namespace, or "
                        "show the owner the reads again for a new yes")
    bad = sorted(asked - allowed)
    if bad:
        raise FastError(f"{what} would read namespace(s) {', '.join(bad)}, which the fast "
                        f"path's yes does not cover (it covers {', '.join(sorted(allowed))} "
                        "only). Show the owner the reads again for a new yes")


def part_of(bundle: Mapping[str, Any], name: str) -> Mapping[str, Any]:
    """One part of a bundle, or FastError saying there is none."""
    for part in bundle.get("parts") or []:
        if part.get("name") == name:
            return part
    raise FastError(f"the bundle has no part {name!r}; nothing was written. Draft again "
                    "(`ascender bootstrap fast draft`)")


def check_part(bundle: Mapping[str, Any], name: str, sha: str) -> None:
    """A writer's bundle check: this part must still be what the owner
    approved. Raises FastError naming the part when it is not."""
    want = part_of(bundle, name).get("sha256")
    if want is None:
        raise FastError(f"the bundle has no part {name!r}; nothing was written. Draft again "
                        "(`ascender bootstrap fast draft`)")
    if str(sha) != str(want):
        raise FastError(f"the {name} part changed since the owner's yes (the bundle's sha256 "
                        f"no longer matches); nothing was written. Draft again, and show the "
                        "owner the new code")


def part_names(bundle: Mapping[str, Any]) -> list[str]:
    return [str(p.get("name")) for p in bundle.get("parts") or []]


def kept_for_code(kept: Any) -> list[Any]:
    """The sets the owner said to keep as separate pools (issue #421), as the
    bundle's code covers them: all that yes 2 records and the daily check
    reads. Only `at` is left out, so that the same answer given again
    drafts the same code."""
    return [{k: v for k, v in x.items() if k != "at"} if isinstance(x, dict) else x
            for x in (kept if isinstance(kept, list) else [kept])]


def _load_bundle(ws: Path) -> dict[str, Any]:
    p = bundle_path(ws)
    if not p.is_file():
        raise FastError(f"no fast-path draft in {ROOT}/{BUNDLE}; run `ascender bootstrap fast "
                        "draft` first")
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except ValueError:
        raise FastError(f"{ROOT}/{BUNDLE} is not JSON; draft again") from None
    if not isinstance(doc, dict) or doc.get("schema") != SCHEMA_BUNDLE \
            or not isinstance(doc.get("parts"), list) or not doc.get("code"):
        raise FastError(f"{ROOT}/{BUNDLE} is not a {SCHEMA_BUNDLE} file; draft again")
    code_doc = {"parts": [{"name": p.get("name"), "sha256": p.get("sha256")}
                          for p in doc["parts"]],
                "left": doc.get("left") or [], "cluster_id": doc.get("cluster_id"),
                "workspace": doc.get("workspace")}
    if doc.get("overlaps_kept"):
        code_doc["kept"] = kept_for_code(doc["overlaps_kept"])
    want = _sha_text(json.dumps(code_doc, sort_keys=True))[:CODE_LEN]
    if want != doc["code"]:
        raise FastError(f"{ROOT}/{BUNDLE} does not match its own code; draft again")
    return doc


def state(ws: Optional[Path]) -> Optional[dict[str, Any]]:
    """None, or the fast path's state and code, for `bootstrap status`."""
    if ws is None:
        return None
    ws = Path(ws)
    try:
        ap = approved_event(ws)
        if ap is not None:
            return {"state": "approved", "code": ap["detail"].get("code"),
                    "left": list(ap["detail"].get("left") or []),
                    "at": ap.get("at")}
        if bundle_path(ws).is_file():
            b = _load_bundle(ws)
            return {"state": "drafting", "code": b["code"], "at": b.get("at")}
        ev = reads_event(ws)
        if ev is not None:
            return {"state": "started", "code": ev["detail"].get("short_code"),
                    "at": ev.get("at"), "ran_out": _ran_out(ev, None)}
    except (FastError, OSError, ValueError):
        return {"state": "broken", "code": None}
    return None


def status_words(fast_state: Optional[Mapping[str, Any]]) -> list[str]:
    """The one line status adds about the fast path, in plain words."""
    if not fast_state:
        return []
    s = fast_state.get("state")
    if s == "started":
        return ["The fast path has its read yes (nothing drafted yet): `ascender bootstrap "
                "fast draft` drafts everything and shows one short code."]
    if s == "drafting":
        return [f"A fast-path draft waits for your yes (short code "
                f"{fast_state.get('code')}): `ascender bootstrap fast draft` shows it again, "
                "and yes 2 writes every file at once."]
    if s == "broken":
        return ["A fast-path draft is here but cannot be read; draft again (`ascender "
                "bootstrap fast draft`)."]
    return []

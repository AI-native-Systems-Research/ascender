"""A made-up three-pool cluster and a made-up snapshot for it, for running
the real runner and the real detectors with no real data.

The cluster (no real names):

- alpha and beta share the namespace `shared-serving`, serve different
  models, and are told apart by their server label (llm_d_ai_guide) and
  their InferencePool. alpha has an active EPP and a spare one.
- gamma has its own namespace, `gamma-serving`. Its EPP carries no traffic
  that day: the loop cannot tell which EPP serves it, so its EPP rules stop.
- `mystery-epp` in `other-serving` is in no pool and carries traffic: a
  possible new pool, reported and never watched.

The snapshot answers every question the detectors ask for these pools: the
recorder's own question list (the real dry runs, one per pool), the shared
traffic questions with the made-up traffic above, and any question a real
run asks beyond the dry run (found by running the tools: a question with no
saved reply is listed loudly in each output, and is then answered). Each
answer is a small made-up vector; server names are the asking pool's own.
"""
from __future__ import annotations

import json
import re
from datetime import date
from pathlib import Path
from typing import Any, Iterable, Optional

import yaml

from detectors.core import replies, timing, traffic
from detectors.core.tests import helpers

DAY = "2026-11-17"
MOMENT = timing.moment_for_day(DAY)
EPOCH = timing.RunMoment.of(MOMENT).epoch

CLUSTER = {
    "cluster_id": "madeup",
    "prometheus": {"url": "http://127.0.0.1:9", "token_file": "/nonexistent/token"},
    "pools": [
        {"id": "alpha", "namespace": "shared-serving", "model": "alpha-model-7b",
         "server_label": {"name": "llm_d_ai_guide", "value": "alpha-guide"},
         "inference_pool": "alpha-pool", "expected_servers": 4, "gpu_type": "MADE-UP GPU",
         "expected_pods": {"prefill": 2, "decode": 2}},
        {"id": "beta", "namespace": "shared-serving", "model": "beta-model-70b",
         "server_label": {"name": "llm_d_ai_guide", "value": "beta-guide"},
         "inference_pool": "beta-pool", "expected_servers": 3, "gpu_type": "MADE-UP GPU",
         "expected_pods": {"prefill": 2, "decode": 1}},
        {"id": "gamma", "namespace": "gamma-serving", "model": "gamma-model-13b",
         "inference_pool": "gamma-pool", "expected_servers": 2, "gpu_type": "MADE-UP GPU",
         "expected_pods": {"prefill": 1, "decode": 1}},
    ],
    "epps": [
        {"name": "alpha-epp-v2", "pool": "alpha", "role": "active"},
        {"name": "alpha-epp-v1", "pool": "alpha", "role": "spare"},
        {"name": "beta-epp-v5", "pool": "beta", "role": "active"},
        {"name": "gamma-epp-v3", "pool": "gamma", "role": "active"},
    ],
}

#: (namespace, EPP, InferencePool, requests that day)
EPPS = [
    ("shared-serving", "alpha-epp-v2", "alpha-pool", 9000.0),
    ("shared-serving", "alpha-epp-v1", "alpha-pool", 0.0),
    ("shared-serving", "beta-epp-v5", "beta-pool", 4000.0),
    ("gamma-serving", "gamma-epp-v3", "gamma-pool", 0.0),
    ("other-serving", "mystery-epp", "mystery-pool", 1500.0),
]
SERVERS = {"alpha": ("shared-serving", "alpha-guide", ["alpha-srv-0", "alpha-srv-1",
                                                       "alpha-srv-2", "alpha-srv-3"]),
           "beta": ("shared-serving", "beta-guide", ["beta-srv-0", "beta-srv-1", "beta-srv-2"]),
           "gamma": ("gamma-serving", "gamma-guide", ["gamma-srv-0", "gamma-srv-1"])}

POOLS = [p["id"] for p in CLUSTER["pools"]]


def names_of(pool_id: str) -> set[str]:
    """Every name that belongs to one pool alone: its EPPs, InferencePool,
    server label value and server names."""
    out = {e["name"] for e in CLUSTER["epps"] if e["pool"] == pool_id}
    p = next(p for p in CLUSTER["pools"] if p["id"] == pool_id)
    out.add(p["inference_pool"])
    if p.get("server_label"):
        out.add(p["server_label"]["value"])
    out.update(SERVERS[pool_id][2])
    return out


def _vector(rows: Iterable[tuple[dict[str, str], float]]) -> dict[str, Any]:
    return {"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": dict(m), "value": [EPOCH, repr(float(v))]} for m, v in rows]}}


#: A traffic move, for the move test (tests/test_detect_made_up.py):
#: - alpha's traffic moves from its active EPP (v2) to its spare (v1). The
#:   loop can tell which EPP serves alpha, so it follows the move (adapted)
#:   and reports it; alpha's EPP rules keep running, on v1.
#: - gamma's traffic moves to `gamma-epp-x`, a new EPP in gamma's namespace
#:   that reports no InferencePool. The loop cannot tell which pool it
#:   serves, so gamma's EPP rules stop.
#: - beta does not move.
EPPS_MOVED = [
    ("shared-serving", "alpha-epp-v2", "alpha-pool", 0.0),
    ("shared-serving", "alpha-epp-v1", "alpha-pool", 9000.0),
    ("shared-serving", "beta-epp-v5", "beta-pool", 4000.0),
    ("gamma-serving", "gamma-epp-v3", "gamma-pool", 0.0),
    ("gamma-serving", "gamma-epp-x", None, 2500.0),
    ("other-serving", "mystery-epp", "mystery-pool", 1500.0),
]


def traffic_bodies(epps: Iterable[tuple] = None) -> dict[str, dict[str, Any]]:
    """The shared questions' replies, from EPPS (or `epps`) and SERVERS. An
    EPP whose InferencePool is None reports no pool."""
    epps = list(EPPS if epps is None else epps)
    return {
        traffic.TRAFFIC_QUERY: _vector(
            ({"namespace": ns, "app_kubernetes_io_name": app}, req) for ns, app, _ip, req in epps),
        traffic.EPP_POOL_QUERY: _vector(
            ({"namespace": ns, "app_kubernetes_io_name": app, "name": ip}, 1)
            for ns, app, ip, _r in epps if ip is not None),
        traffic.EPP_POOL_FALLBACK_QUERY: _vector(
            ({"namespace": ns, "app_kubernetes_io_name": app, "name": ip}, 2)
            for ns, app, ip, _r in epps if ip is not None),
        traffic.SERVERS_BY_LABEL_QUERY: _vector(
            ({"namespace": ns, "llm_d_ai_guide": label}, len(pods))
            for ns, label, pods in SERVERS.values()),
    }


def pool_of_text(query: str) -> Optional[str]:
    """The pool a question text names (by its server label, EPP or
    namespace), or None when it names none or several."""
    hits = {pid for pid in POOLS if any(n in query for n in names_of(pid))}
    if len(hits) == 1:
        return hits.pop()
    if not hits:
        ns_hits = {pid for pid in POOLS if f'"{SERVERS[pid][0]}"' in query}
        if len(ns_hits) == 1:
            return ns_hits.pop()
    return None


_BY = re.compile(r"\bby\s*\(([^)]*)\)")


def answer(query: str) -> dict[str, Any]:
    """A small made-up reply. Each row carries every label the query groups
    by; server names are the asking pool's own; a text that names no single
    pool gets neutral names."""
    if query.startswith(("absent(", "absent_over_time(")):
        return _vector([])                                   # the metric is there
    pid = pool_of_text(query)
    ns, label, pods = SERVERS[pid] if pid else ("shared-serving", "none", ["srv-0", "srv-1"])
    grouped = {g.strip() for m in _BY.finditer(query) for g in m.group(1).split(",") if g.strip()}
    # Counters (requests, tokens) get whole-number sizes; gauges a share.
    counter = bool(re.search(r"\b(increase|rate|count)\(", query))
    if not grouped:
        return _vector([({}, 1200.0 if counter else 0.5)])
    rows = []
    for i, pod in enumerate(pods):
        role = "prefill" if i % 2 == 0 else "decode"
        known = {"namespace": ns, "pod": pod, "exported_pod": pod, "node": f"node-{pod}",
                 "instance": f"{pod}:8000", "modelName": "MADE-UP GPU", "llm_d_ai_role": role,
                 "llm_d_ai_guide": label, "stage": "effective", "reason": "capacity",
                 "app_kubernetes_io_name": "made-up-epp"}
        value = 1000.0 + 100 * i if counter else 0.25 + 0.05 * i
        rows.append(({g: known.get(g, f"{g}-{i}") for g in grouped}, value))
    return _vector(rows)


def rendered_templates(detectors: Path) -> list[str]:
    """Every rule-pack and peer-group template filled for every pool, with
    the pool's servers known. The dry runs cannot fill $DCGM_SELECTOR for a
    pool that shares its namespace (the server names come from a reply), so
    the recorder's list lacks those; a real run asks them."""
    from detectors.core import scope
    cluster = scope.cluster_from_dict(CLUSTER)
    templates: list[tuple[str, str]] = []
    for f in sorted((detectors / "rule_pack" / "rules").glob("*.yaml")):
        for rule in yaml.safe_load(f.read_text(encoding="utf-8")) or []:
            lb = str(rule.get("lookback") or "1d")
            for t in [*(rule.get("queries") or {}).values(), rule.get("query"),
                      *(rule.get("corroborate") or {}).values(),
                      *[g.get("query") for g in rule.get("guards") or [] if isinstance(g, dict)]]:
                if isinstance(t, str):
                    templates.append((t, lb))
    metrics = yaml.safe_load((detectors / "peer_group" / "config" / "metrics.yaml")
                             .read_text(encoding="utf-8"))
    templates += [(m["promql_template"], "24h") for m in metrics["metrics"]
                  if isinstance(m.get("promql_template"), str)]
    out: list[str] = []
    for pid in POOLS:
        for t, lb in templates:
            sc = scope.pool_scope(cluster, pid, lookback=lb, servers=SERVERS[pid][2])
            try:
                out.append(" ".join(scope.substitute(t, sc).split()))
            except scope.ScopeError:
                continue
    return out


def write_workspace(ws: Path) -> Path:
    """cluster.yaml in a new workspace folder, and each pool's facts beside
    it (Phase 1 step 8): rule fitting, baselines and cost model, the same
    values for every pool (decision C7). Returns its path."""
    ws.mkdir(parents=True, exist_ok=True)
    path = ws / "cluster.yaml"
    path.write_text(yaml.safe_dump(CLUSTER, sort_keys=False), encoding="utf-8")
    helpers.write_test_facts(ws)
    return path


def write_snapshot(ws: Path, questions: Iterable[str],
                   epps: Optional[Iterable[tuple]] = None) -> Path:
    """snapshots/<DAY>/ with a manifest and one reply per question text."""
    snap = ws / "snapshots" / DAY
    (snap / "replies").mkdir(parents=True, exist_ok=True)
    bodies = traffic_bodies(epps)
    texts = list(dict.fromkeys([*bodies, *questions]))
    lines = [replies.Reply(question=replies.Question(tool="extra", label="_buildinfo", query=""),
                           captured_at=MOMENT, ok=True, http_status=200,
                           body={"status": "success", "data": {"version": "made-up"}})]
    for i, q in enumerate(texts):
        lines.append(replies.Reply(
            question=replies.Question(tool="extra", label=f"q{i:04d}", query=q, time=MOMENT),
            captured_at=MOMENT, ok=True, http_status=200,
            body=bodies.get(q) or answer(q)))
    replies.write_replies(snap / "replies" / "replies.jsonl", lines)
    (snap / "manifest.json").write_text(json.dumps(
        {"cluster_id": CLUSTER["cluster_id"], "moment": MOMENT, "snap_id": DAY}),
        encoding="utf-8")
    return snap


def dry_run_questions(ws: Path, detectors: Path) -> list[Any]:
    """The recorder's question list for the made-up cluster (the real dry
    runs, one per pool)."""
    from ascender.recorder import lists
    return lists._build(date.fromisoformat(DAY), detectors, ws).questions


def _strings(obj: Any) -> Iterable[str]:
    if isinstance(obj, str):
        yield obj
    elif isinstance(obj, dict):
        for k, v in obj.items():
            yield from _strings(k)
            yield from _strings(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _strings(v)


_QUERY_LIKE = re.compile(r"[A-Za-z_:][A-Za-z0-9_:]*\s*\{[^{}]*\}|\(\s*[a-z_]+\(")


def query_texts(obj: Any) -> set[str]:
    """Every string in a JSON value that looks like PromQL."""
    return {s for s in _strings(obj) if _QUERY_LIKE.search(s) and "(" in s}


#: Where each detector lists the questions with no saved reply: the rule
#: pack and headroom at the top level, the peer group under `trust`.
NOT_RECORDED_KEYS = ("replies_not_recorded", "not_recorded", "missing")
NOT_RECORDED_PARENTS = ((), ("trust",))


def not_recorded(doc: Any) -> set[str]:
    """Question texts a detector output says had no saved reply."""
    out: set[str] = set()
    vals = []
    for parent in NOT_RECORDED_PARENTS:
        node = doc
        for step in parent:
            node = node.get(step) if isinstance(node, dict) else None
        if not isinstance(node, dict):
            continue
        for key in NOT_RECORDED_KEYS:
            val = node.get(key)
            if isinstance(val, list):
                vals.append(val)
    for val in vals:
        for item in val:
            if isinstance(item, dict):
                q = item.get("query") or item.get("promql") or (item.get("question") or {}).get("query")
                if isinstance(q, str) and q:
                    out.add(q)
            elif isinstance(item, str):
                out.add(item)
    return out


#: Runs one detector entry point the way the runner does (this checkout's
#: root on the path), but every question the snapshot does not
#: hold gets a made-up answer and is written to a file. Test-only.
_DISCOVER = r"""
import json, runpy, sys
from pathlib import Path
log, mode, tests, root, entry = sys.argv[1:6]
sys.argv = [entry, *sys.argv[6:]]
sys.path[0:0] = [root, tests]
from detectors.core import replies
import made_up_cluster as mu
seen = []
original = replies.SnapshotClient.ask
def ask(self, q):
    if mode == "all":
        seen.append(q.query)
    try:
        return original(self, q)
    except replies.ReplyNotRecorded:
        if mode == "all":
            raise
        seen.append(q.query)  # mode "missing": answer it and note it
        return replies.Reply(question=q, captured_at=mu.MOMENT, ok=True, http_status=200,
                             body=mu.answer(q.query))
replies.SnapshotClient.ask = ask
try:
    runpy.run_path(entry, run_name="__main__")
except SystemExit:
    pass
finally:
    Path(log).write_text(json.dumps(seen), encoding="utf-8")
"""


def discover_questions(ws: Path, snapshot: Path, scratch: Path, *,
                       every: bool = False) -> Any:
    """Each real tool once per pool from `snapshot`, with the runner's
    arguments, on scratch state and output folders, offline. Returns the
    questions the snapshot did not hold (each given a made-up answer), or
    with `every`, {pool: {tool: [every question asked]}} (nothing made up)."""
    import os
    import subprocess
    import sys

    from ascender import detect
    tests = Path(__file__).resolve().parent
    root = tests.parent
    found: list[str] = []
    per_pool: dict[str, dict[str, list[str]]] = {}
    env = {k: v for k, v in os.environ.items() if k not in ("PROM_TOKEN", "PYTHONPATH")}
    env.update({"PROM_URL": "http://127.0.0.1:9", "PROM_TOKEN_FILE": "/nonexistent/token",
                "PYTHONDONTWRITEBYTECODE": "1"})
    for pid in POOLS:
        for tool, entry in detect.default_programs().items():
            base = scratch / pid / tool
            (base / "state").mkdir(parents=True, exist_ok=True)
            log = base / "asked.json"
            args = detect.tool_args(cluster_path=ws / "cluster.yaml", pool_id=pid,
                                    state=base / "state", out=base / "out", moment=MOMENT,
                                    run_kind="snapshot", snapshot=snapshot)
            subprocess.run([sys.executable, "-I", "-B", "-c", _DISCOVER, str(log),
                            "all" if every else "missing", str(tests), str(root), str(entry),
                            "run", *args], cwd=str(base), env=env,
                           capture_output=True, text=True, timeout=600, check=False)
            asked = json.loads(log.read_text(encoding="utf-8")) if log.is_file() else []
            per_pool.setdefault(pid, {})[tool] = asked
            found += asked
    return per_pool if every else list(dict.fromkeys(found))


def build(ws: Path, detectors: Path, scratch: Path,
          epps: Optional[Iterable[tuple]] = None) -> Path:
    """The made-up workspace and a snapshot that answers every question the
    detectors ask for its pools. `epps` replaces EPPS (the traffic that
    day). Returns the snapshot folder."""
    write_workspace(ws)
    texts = [q.query for q in dry_run_questions(ws, detectors)] + rendered_templates(detectors)
    snap = write_snapshot(ws, texts, epps)
    extra = discover_questions(ws, snap, scratch)
    return write_snapshot(ws, texts + extra, epps)

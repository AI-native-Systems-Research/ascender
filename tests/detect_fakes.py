"""Made-up clusters, snapshots and fake detector programs for the
`ascender detect` tests. Every name here is invented.

A fake detector is a small Python file, started by the runner exactly like
a real one (through ascender/detector_boot.py under `python -I`). It notes
which copy of detectors.core it would load, and whether a module that sits
next to it (fake_helper.py) can be imported by its bare name. It must not:
the boot puts only the checkout's root on the import path, so a tool can
only import `detectors.<tool>.<module>`. It follows the
shared CLI contract: it reads --pool, --state, --out, --at, --run-kind and
writes one output JSON with the core output header. What it does is set by
a plan file named in the FAKE_DETECTOR_PLAN setting:

    {"cluster_id": ..., "calls": <path of a log, one line per process>,
     "traffic": {pool: <traffic block>},
     "behaviour": {"<pool>/<tool>": {"crash": true} | {"exit": 3} | {"sleep": 5}
                                    | {"traffic": <block written instead>}}}
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Optional

from detectors.core import files, traffic
from detectors.core.replies import CLUSTER, Question, Reply, write_replies

MOMENT = "2026-11-17T23:59:59Z"
MOMENT_EPOCH = 1794959999
DAY2_MOMENT = "2026-11-18T23:59:59Z"
TOOLS = ("rule_pack", "peer_group", "headroom")

FAKE_TOOL = r'''
import json, os, sys, time
from pathlib import Path

try:
    import fake_helper                  # a module next to this file: must NOT be importable
    HELPER = fake_helper.NAME
except ImportError:
    HELPER = None

TOOL = __TOOL__


def core_file():
    try:
        import detectors.core
    except ImportError as exc:
        return "not importable: " + str(exc)
    return detectors.core.__file__


def main():
    argv = sys.argv[1:]
    if not argv or argv[0] != "run":
        print("usage: run --cluster ... --pool ...", file=sys.stderr)
        return 2
    opts = {}
    rest = argv[1:]
    for i in range(0, len(rest), 2):
        opts[rest[i]] = rest[i + 1]
    plan = json.loads(Path(os.environ["FAKE_DETECTOR_PLAN"]).read_text())
    pool = opts["--pool"]
    with open(plan["calls"], "a", encoding="utf-8") as f:
        f.write(json.dumps({"tool": TOOL, "pool": pool, "pid": os.getpid(), "argv": sys.argv,
                            "isolated": sys.flags.isolated, "cwd": os.getcwd(),
                            "name": __name__, "helper": HELPER,
                            "core": core_file(), "prom_url": os.environ.get("PROM_URL"),
                            "prom_token_file": os.environ.get("PROM_TOKEN_FILE"),
                            "has_prom_token": "PROM_TOKEN" in os.environ}) + "\n")
    what = plan.get("behaviour", {}).get(pool + "/" + TOOL, {})
    if what.get("sleep"):
        time.sleep(what["sleep"])
    if what.get("crash"):
        raise RuntimeError("made-up crash in " + TOOL + " for " + pool)
    state = Path(opts["--state"])
    out = Path(opts["--out"])
    (state / "seen.txt").write_text(pool + "\n")
    at = opts["--at"]
    header = {"schema": "detector-header/1", "cluster_id": plan["cluster_id"],
              "pool_id": what.get("say_pool", pool), "moment": at, "data_day": at[:10],
              "run_kind": opts["--run-kind"], "counts_for_history": True,
              "snapshot_id": None, "tool": TOOL, "versions": {},
              "traffic": what["traffic"] if "traffic" in what
              else plan.get("traffic", {}).get(pool)}
    doc = {"header": header, "pool": pool, "tool": TOOL,
           "traffic_previous": opts.get("--traffic-previous")}
    target = out / at[:10] / (TOOL + ".json")
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name("." + target.name + ".tmp")
    tmp.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n")
    os.replace(tmp, target)
    return int(what.get("exit", 0))


if __name__ == "__main__":
    sys.exit(main())
'''


def write_programs(folder: Path) -> dict[str, Path]:
    """One fake program per tool, each with its tool name baked in, plus a
    helper module beside them that they must not be able to import."""
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "fake_helper.py").write_text('NAME = "fake helper"\n', encoding="utf-8")
    out = {}
    for tool in TOOLS:
        p = folder / f"fake_{tool}.py"
        p.write_text(FAKE_TOOL.replace("__TOOL__", repr(tool)), encoding="utf-8")
        out[tool] = p
    return out


# --------------------------------------------------------------------------- #
# Clusters
# --------------------------------------------------------------------------- #

# One pool, one namespace: the shape of today's real cluster, made-up names.
SINGLE = {
    "cluster_id": "solo",
    "pools": [{"id": "main", "namespace": "main-serving",
               "server_label": {"name": "llm_d_ai_guide", "value": "main-prod"},
               "expected_servers": 4}],
    "epps": [{"name": "main-epp-v4", "pool": "main", "role": "active"},
             {"name": "main-epp-v3", "pool": "main", "role": "spare"}],
}

# Three pools. alpha and beta share a namespace (different models); gamma has
# its own. alpha has a spare EPP. beta has no server label (it is inferred).
MULTI = {
    "cluster_id": "acme",
    "pools": [
        {"id": "alpha", "namespace": "shared-serving", "model": "model-a",
         "server_label": {"name": "llm_d_ai_guide", "value": "alpha-prod"}, "expected_servers": 4},
        {"id": "beta", "namespace": "shared-serving", "model": "model-b", "expected_servers": 2},
        {"id": "gamma", "namespace": "gamma-serving", "model": "model-c", "expected_servers": 3},
    ],
    "epps": [
        {"name": "alpha-epp-v2", "pool": "alpha", "role": "active"},
        {"name": "alpha-epp-v1", "pool": "alpha", "role": "spare"},
        {"name": "beta-epp-v7", "pool": "beta", "role": "active"},
        {"name": "gamma-epp-v1", "pool": "gamma", "role": "active"},
    ],
}


def write_cluster(path: Path, doc: Mapping[str, Any], *, facts: bool = True) -> Path:
    """cluster.yaml, written as JSON (which is valid YAML). With `facts`,
    every pool also gets its facts beside it (a watched pool; without them
    it is onboarding and runs no detector, see ascender.pool_state)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")
    if facts:
        from detectors.core import scope
        from detectors.core.tests import helpers
        # only safe pool IDs: an unsafe one names folders outside the workspace
        helpers.write_test_facts(path.parent, [
            str(p["id"]) for p in doc.get("pools") or []
            if isinstance(p, Mapping) and scope.SAFE_POOL_ID.match(str(p.get("id") or ""))])
    return path


# --------------------------------------------------------------------------- #
# Reply bodies and snapshots
# --------------------------------------------------------------------------- #


def vector(rows, ts: int = MOMENT_EPOCH) -> dict[str, Any]:
    return {"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": dict(m), "value": [ts, str(v)]} for m, v in rows]}}


def traffic_body(per_epp: Mapping[tuple[str, Optional[str]], float]) -> dict[str, Any]:
    rows = []
    for (ns, app), v in per_epp.items():
        m = {"namespace": ns}
        if app:
            m["app_kubernetes_io_name"] = app
        rows.append((m, v))
    return vector(rows)


def pools_body(per_epp: Mapping[tuple[str, Optional[str]], str]) -> dict[str, Any]:
    rows = []
    for (ns, app), ip in per_epp.items():
        m = {"namespace": ns, "name": ip}
        if app:
            m["app_kubernetes_io_name"] = app
        rows.append((m, 1))
    return vector(rows)


def servers_body(counts: Mapping[tuple[str, str], int]) -> dict[str, Any]:
    rows = []
    for (ns, val), n in counts.items():
        m = {"namespace": ns}
        if val:
            m["llm_d_ai_guide"] = val
        rows.append((m, n))
    return vector(rows)


def single_bodies(*, rollout: bool = False) -> dict[str, dict[str, Any]]:
    """Day 1: v4 carries the pool's traffic. With rollout=True: a new EPP v5
    (not in cluster.yaml) reports the same pool and carries all of it."""
    t = {("main-serving", "main-epp-v4"): 0.0 if rollout else 5000.0,
         ("main-serving", "main-epp-v3"): 0.0}
    p = {("main-serving", "main-epp-v4"): "main-prod", ("main-serving", "main-epp-v3"): "main-prod"}
    if rollout:
        t[("main-serving", "main-epp-v5")] = 5200.0
        p[("main-serving", "main-epp-v5")] = "main-prod"
    return {"traffic": traffic_body(t), "epp_pools": pools_body(p),
            "servers_by_label": servers_body({("main-serving", "main-prod"): 4})}


def multi_bodies() -> dict[str, dict[str, Any]]:
    t = {("shared-serving", "alpha-epp-v2"): 9000.0,
         ("shared-serving", "alpha-epp-v1"): 0.0,          # the spare
         ("shared-serving", "beta-epp-v7"): 3000.0,
         ("gamma-serving", "gamma-epp-v1"): 500.0,
         ("delta-serving", None): 700.0}                   # undeclared EPP with traffic
    p = {("shared-serving", "alpha-epp-v2"): "alpha-prod",
         ("shared-serving", "alpha-epp-v1"): "alpha-prod",
         ("shared-serving", "beta-epp-v7"): "beta-prod",
         ("gamma-serving", "gamma-epp-v1"): "gamma-pool",
         ("delta-serving", None): "delta-pool"}
    s = {("shared-serving", "alpha-prod"): 4, ("shared-serving", "beta-prod"): 2,
         ("shared-serving", "stray-thing"): 1,              # a server in no pool
         ("gamma-serving", ""): 3, ("delta-serving", ""): 1}
    return {"traffic": traffic_body(t), "epp_pools": pools_body(p),
            "servers_by_label": servers_body(s)}


def endpoints_reply(rows, *, moment: str = MOMENT, ok: bool = True) -> Reply:
    """A saved reply to the endpoint-list question (core.traffic.ENDPOINTS_QUERY).
    `rows`: (namespace, InferencePool, EPP pod or None, EPP app or None,
    endpoint name). With ok=False, a failed reply."""
    out = []
    for ns, ip, pod, app, ep in rows:
        m = {"namespace": ns, "name": ip, "model_server_endpoint": ep}
        if pod:
            m["pod"] = pod
        if app:
            m["app_kubernetes_io_name"] = app
        out.append((m, 1))
    q = traffic.endpoints_question(moment)
    if not ok:
        return Reply(question=q, captured_at=moment, ok=False, http_status=503,
                     error="made-up failure")
    return Reply(question=q, captured_at=moment, ok=True, http_status=200, body=vector(out),
                 elapsed_s=0.1)


def multi_endpoint_rows():
    """Endpoint lists for MULTI: alpha's active EPP lists pod names, beta's
    rank-suffixed pod names, gamma's IP:port. alpha's spare lists none."""
    return ([("shared-serving", "alpha-prod", None, "alpha-epp-v2", f"alpha-decode-6fd477d685-{x}")
             for x in ("4njlx", "5mkzq", "7prtv", "9wxbc")]
            + [("shared-serving", "beta-prod", None, "beta-epp-v7", f"beta-decode-{i}-rank-{r}")
               for i in (0, 1) for r in (0, 1)]
            + [("gamma-serving", "gamma-pool", None, "gamma-epp-v1", f"192.0.2.{n}:8000")
               for n in (10, 11, 12)])


def write_snapshot(folder: Path, *, cluster_id: str, moment: str,
                   bodies: Mapping[str, Mapping[str, Any]],
                   extra_replies: Optional[list[Reply]] = None) -> Path:
    """A snapshot folder: replies/replies.jsonl (core format) and manifest.json.
    `bodies` maps core.traffic.QUESTION_LABELS keys to reply bodies; keys left
    out are not recorded. `extra_replies` are saved too (other questions)."""
    labels = traffic.QUESTION_LABELS
    by_label = {labels[k]: v for k, v in bodies.items()}
    replies = [Reply(question=Question(tool="", label="_buildinfo", query="", kind="instant"),
                     captured_at=moment, ok=True, http_status=200,
                     body={"status": "success", "data": {"version": "9.9.9"}})]
    for q in traffic.traffic_questions(moment):
        if q.label in by_label:
            replies.append(Reply(question=q, captured_at=moment, ok=True, http_status=200,
                                 body=by_label[q.label], elapsed_s=0.1))
    replies += list(extra_replies or [])
    write_replies(folder / "replies" / "replies.jsonl", replies)
    files.atomic_write_json(folder / "manifest.json",
                            {"cluster_id": cluster_id, "moment": moment, "snap_id": folder.name,
                             "pools": [CLUSTER]})
    return folder


def blocks_for(cluster, bodies, previous=None) -> dict[str, Any]:
    """Each pool's traffic block as core computes it (what a real detector
    would put in its output header)."""
    r = traffic.check_traffic(cluster, bodies.get("traffic"), [bodies.get("epp_pools")],
                              previous=previous)
    return r["pools"]


def write_plan(path: Path, *, cluster_id: str, calls: Path, traffic_blocks: Mapping[str, Any],
               behaviour: Optional[Mapping[str, Any]] = None) -> Path:
    path.write_text(json.dumps({"cluster_id": cluster_id, "calls": str(calls),
                                "traffic": dict(traffic_blocks),
                                "behaviour": dict(behaviour or {})}), encoding="utf-8")
    return path


def read_calls(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]

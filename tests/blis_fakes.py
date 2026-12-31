"""Made-up BLIS facts and a fake `blis` for the simulator tests (issue #209).

`facts_doc()` is a made-up `ascender sim facts` file: a few vLLM fields,
one of each status, and a router index with one made-up plugin. It names
the lock's own binary sha256 (or the one given), so facts.load accepts it.
No real field list is read and no real binary is run.

`make_fake_blis()` writes a small Python script that answers `blis run
--check` the way BLIS v0.26.0 does (cmd/check.go): one JSON document,
exit 0 valid, 1 refused, 2 could not run. What it answers comes from the
scenario text: a line `# fake: refuse` refuses, `# fake: broken` could not
run. It also reads the router config file the scenario names
(`endpoint_picker_config: FILE`): a value `refuse-me` in it refuses,
`break-me` could not run (exit 2), and `garble-me` prints no check
document.
Every call is logged to $FAKE_BLIS_LOG when it is set. It also answers
`blis catalog resolve --model|--chip NAME --json` from a made-up catalog:
models model-x (also by the source name example-org/Model-X), chips
chip-y (packaging leaves GPUs per node open) and chip-y-packed (4 per node);
`made-up-twice` is refused, as a name two entries claim.

It answers `blis run` (no --check) as BLIS v0.26.0 does (cmd/result_output.go):
a Result document (kind Result, schema_version 4) written to --output and
printed. Its request rows come from the workload spec's lifecycle windows:
ceil(trace_rate x 300) requests per window, evenly spaced, each with a
made-up TTFT of (100 + 20 x trace_rate + seed) ms, a TPOT of (20 + 5 x
trace_rate) ms, 50 output tokens and a scheduling delay of 50 x trace_rate
ms; rows past --horizon are left out. $FAKE_BLIS_RUN picks a failure:
`fail` (exit 1, a message), `killed` (ends on SIGKILL with no message, as
when the system kills it for memory), `hang` (sleeps, for a timeout), `no-result`
(writes no --output), `old-result` (schema_version 3), `engine-refusal`
(exit 0, but instance_1's engine refuses at the second half of the rows,
which are dropped as unservable, as BLIS does with `engine_refusals`).
The Result is named as BLIS names it (cmd/result_build.go resultName): the
scenario's Deployment name (else "blis-run"), then `.-s<seed>`. With
$FAKE_BLIS_BEST=N, the TTFT grows by |max_num_seqs - N| ms, where
max_num_seqs is the first pool's engine value in the scenario (so a sweep
over it has a best value, N); a pool with max_num_seqs N+1000 refuses
mid-run, as `engine-refusal` does. $FAKE_BLIS_FAIL_AT=N:S fails (as
`fail` does) only the run of a pool with max_num_seqs N and seed S, so one
value of a sweep can fail partway through. $FAKE_BLIS_PREEMPT=N gives
each row a `preemptions` field: 1 when max_num_seqs is below N, else 0
(with no $FAKE_BLIS_PREEMPT the rows have no such field). With `--detectors settle` the
Result has `reports.saturation` as BLIS v0.26.0 writes it (cmd/
result_emit.go): `final.settle` and `detail` (state, reason, ...). The
state is OVERLOADED when a window's trace_rate is above
$FAKE_BLIS_OVERLOAD (a number), else SETTLED.

It answers `blis front --context FILE RESULT ...` as BLIS v0.26.0 does
(cmd/front_command.go): a FrontReport (kind FrontReport, schema_version 2)
on stdout, one point per Result, named by the Result's name. The point
with the lowest mean TTFT is on every front with score 1.0; every other
is off them with score 0.5. Two Results with one name are refused (exit
1). $FAKE_BLIS_FRONT=refuse refuses as BLIS does when the case figures
can't be filled (exit 1, the message on stderr); `garble` prints no JSON.

`make_twin()` writes a made-up pool twin: scenario.yaml naming router.yaml,
a made-up EndpointPickerConfig (ROUTER_CONFIG), and flags.json.
"""
from __future__ import annotations

import json
import sys
import textwrap
from pathlib import Path
from typing import Any, Optional

from ascender.investigation import upstreams as U

FIELDS = [
    {"name": "max_num_seqs", "source": "config", "status": "modelled",
     "write_as": {"in": "engine", "path": "max_num_seqs"},
     "evidence": {"traces": ["made/up/one.json", "made/up/two.json"]},
     "value_classes": {"type": "numeric", "covered_classes": [1, 2],
                       "thresholds": [{"closed": "above", "value": 8},
                                      {"closed": "above", "value": 64},
                                      {"closed": "above", "value": 512}]}},
    {"name": "enable_prefix_caching", "source": "config", "status": "modelled",
     "write_as": {"in": "engine", "path": "enable_prefix_caching"},
     "evidence": {"traces": ["made/up/three.json"]},
     "value_classes": {"type": "boolean", "covered": ["true"]}},
    {"name": "api_server_count", "source": "config", "status": "modelled",
     "write_as": {"in": "flag", "path": "--api-server-count"},
     "evidence": {"traces": ["made/up/four.json"]},
     "value_classes": {"type": "numeric", "covered_classes": [1],
                       "thresholds": [{"closed": "above", "value": 1}]}},
    {"name": "made_up_unmodelled", "source": "config", "status": "not_modelled",
     "write_as": {"in": "none"}, "evidence": {"issue": "example-org/sim#11"}},
    {"name": "MADE_UP_PROVEN_ENV", "source": "env", "status": "proven_inert",
     "write_as": {"in": "engine.env", "path": "MADE_UP_PROVEN_ENV"},
     "evidence": {"proof": "made/up/inertness/MADE_UP_PROVEN_ENV.json"}},
    {"name": "made_up_unproven", "source": "config", "status": "inert_unproven",
     "write_as": {"in": "none"}, "evidence": {"note": "made-up note: no proof yet"}},
    {"name": "kv_offloading_size", "source": "config", "status": "not_modelled",
     "write_as": {"in": "none"}, "evidence": {"issue": "example-org/sim#12"}},
    {"name": "kv_transfer_config.kv_connector_extra_config", "source": "config",
     "status": "not_modelled", "write_as": {"in": "none"},
     "evidence": {"issue": "example-org/sim#13"}},
    {"name": "kv_transfer_config.kv_connector", "source": "config", "status": "modelled",
     "write_as": {"in": "derived", "from": "pd_transfer.connector"},
     "evidence": {"traces": ["made/up/five.json"]},
     "value_classes": {"type": "enumerated", "covered": ["MadeUpConnector"]}},
    {"name": "made_up_odd", "source": "config", "status": "made_up_status",
     "write_as": {"in": "none"}},
]

ROUTER_INDEX = {"schema": 1, "policies": [
    {"name": "default", "knobs": [
        {"id": "weight.made-up-scorer", "kind": "scorer_weight", "plugin": "made-up-scorer"},
        {"id": "made-up-scorer.threshold", "kind": "plugin_parameter",
         "plugin": "made-up-scorer", "parameter": "threshold"}]}]}


def facts_doc(sha256: Optional[str] = None, fields: Optional[list] = None) -> dict:
    """A made-up facts file from the lock's binary (or `sha256`)."""
    ent = U.entry("blis")
    return {"schema": "blis-facts/1", "_doc": "made up for a test",
            "binary_sha256": sha256 or U.blis_lock_sha256(ent), "ref": ent["ref"],
            "commit": ent["commit"], "engine": {"kind": "vllm", "version": "0.0.1+test"},
            "router_configs": {"router_module": "example.org/router",
                               "version": "v0.0.1-test", "index": ROUTER_INDEX,
                               "files": {"default.yaml": "b" * 64}},
            "fields": list(FIELDS if fields is None else fields)}


def write_facts(path: Path, **kw: Any) -> Path:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(facts_doc(**kw)), encoding="utf-8")
    return path


FAKE = textwrap.dedent('''\
    import json, os, sys
    from pathlib import Path
    log = os.environ.get("FAKE_BLIS_LOG")
    if log:
        with open(log, "a") as f:
            f.write(json.dumps(sys.argv[1:]) + "\\n")
    a = sys.argv[1:]


    def run(a):
        """`blis run` with a workload spec: a made-up Result (see make_fake_blis)."""
        import math, time
        import yaml
        mode = os.environ.get("FAKE_BLIS_RUN", "")
        if mode == "fail":
            print("made-up failure: the run broke", file=sys.stderr)
            sys.exit(1)
        if mode == "killed":
            import signal
            signal.raise_signal(signal.SIGKILL)   # only itself
        if mode == "hang":
            time.sleep(120)
        seed, horizon = int(a[a.index("--seed") + 1]), int(a[a.index("--horizon") + 1])
        spec = yaml.safe_load(Path(a[a.index("--workload-spec") + 1]).read_text())
        scen = Path(a[a.index("--scenarios") + 1]) / a[a.index("--scenario") + 1]
        dep = [d for d in yaml.safe_load_all(scen.read_text()) if isinstance(d, dict)
               and d.get("kind") == "Deployment"]
        dname = (dep[0].get("name") if dep else None) or "blis-run"
        seqs = None
        if dep and dep[0].get("pools"):
            seqs = ((dep[0]["pools"][0].get("engine") or {}).get("max_num_seqs"))
        fail_at = os.environ.get("FAKE_BLIS_FAIL_AT")
        if fail_at and fail_at == f"{seqs}:{seed}":
            print("made-up failure: the run broke", file=sys.stderr)
            sys.exit(1)
        best = os.environ.get("FAKE_BLIS_BEST")
        extra = abs(int(seqs) - int(best)) if best and isinstance(seqs, int) else 0
        if best and isinstance(seqs, int) and seqs == int(best) + 1000:
            mode = "engine-refusal"
            extra = 0
        rows, k = [], 0
        for w in spec["clients"][0]["lifecycle"]["windows"]:
            rate = float(w["trace_rate"])
            n = math.ceil(rate * 300 - 1e-9)
            for j in range(n):
                arrival = w["start_us"] + int((j + 0.5) * (w["end_us"] - w["start_us"]) / n)
                ttft = int((100 + 20 * rate + seed + extra) * 1000)
                tpot = (20 + 5 * rate) * 1000.0
                e2e = ttft + int(tpot * 49)
                k += 1
                rows.append({"id": f"request_{k}", "fate": "completed", "arrival_us": arrival,
                             "ttft_us": ttft, "tpot_us": tpot, "e2e_us": e2e,
                             "scheduling_delay_us": int(50000 * rate),
                             "ended_us": arrival + e2e, "completion_index": k,
                             "prompt_tokens": 100, "output_tokens": 50,
                             "instance": "instance_0"})
                preempt = os.environ.get("FAKE_BLIS_PREEMPT")
                if preempt and isinstance(seqs, int):
                    rows[-1]["preemptions"] = 1 if seqs < int(preempt) else 0
        rows = [r for r in rows if r["arrival_us"] < horizon]
        refusals, dropped = [], rows[len(rows) // 2:] if mode == "engine-refusal" else []
        for r in dropped:
            for k in ("ttft_us", "tpot_us", "e2e_us", "scheduling_delay_us",
                      "completion_index"):
                r.pop(k, None)
            r.update(fate="dropped", drop_reason="unservable", ended_us=r["arrival_us"],
                     output_tokens=0, instance="instance_1")
        if dropped:
            refusals.append({"member": "instance_1", "at_us": dropped[0]["arrival_us"],
                             "cause": "made-up: a behaviour this engine does not model",
                             "held_requests": 0, "dropped_requests": len(dropped)})
        doc = {"kind": "Result", "schema_version": 3 if mode == "old-result" else 4,
               "name": f"{dname}.-s{seed}",
               "requests": {"generated": len(rows), "completed": len(rows) - len(dropped),
                            "timed_out": 0, "in_flight_at_horizon": 0,
                            "queued_at_horizon": 0, "not_started": 0, "length_capped": 0},
               "request_rows": rows}
        if dropped:
            doc["requests"]["dropped"] = {"unservable": len(dropped)}
            doc["engine_refusals"] = refusals
        if "--detectors" in a and a[a.index("--detectors") + 1] == "settle":
            top = max(float(w["trace_rate"]) for w in spec["clients"][0]["lifecycle"]["windows"])
            limit = os.environ.get("FAKE_BLIS_OVERLOAD")
            over = limit is not None and top > float(limit)
            state = "OVERLOADED" if over else "SETTLED"
            reason = ("made-up: the backlog grows by 9.0 requests across the window" if over
                      else "made-up: the backlog has no trend")
            doc["reports"] = {"saturation": {
                "final": {"settle": state},
                "detail": {"state": state, "reason": reason, "completions": len(rows),
                           "mean_in_system": 1.5, "growth_requests": 9.0 if over else 0.0,
                           "p_value": 0.001 if over else 0.5, "tail_index": 3.0}}}
        if mode != "no-result":
            Path(a[a.index("--output") + 1]).write_text(json.dumps(doc))
        print(json.dumps(doc))
        sys.exit(0)


    def front(a):
        """`blis front`: a made-up FrontReport (see make_fake_blis)."""
        mode = os.environ.get("FAKE_BLIS_FRONT", "")
        if mode == "refuse":
            print("Error: front: the case figures m_tot, m_act cannot be filled for point "
                  "made-up (model model-x is not in the artifact's case context)",
                  file=sys.stderr)
            sys.exit(1)
        if mode == "garble":
            print("made-up crash, not a report")
            sys.exit(0)
        files = [x for i, x in enumerate(a[1:], 1) if not x.startswith("--")
                 and a[i - 1] != "--context"]
        pts, means = [], {}
        for f in files:
            doc = json.loads(Path(f).read_text())
            if doc["name"] in means:
                print(f"Error: front: two documents name the point {doc['name']!r}",
                      file=sys.stderr)
                sys.exit(1)
            t = [r["ttft_us"] for r in doc["request_rows"] if "ttft_us" in r]
            means[doc["name"]] = sum(t) / len(t) if t else float("inf")
        top = min(means, key=means.get)
        for n in means:
            on = n == top
            pts.append({"name": n, "basis": "simulated",
                        "fronts": {f: {"answered": True, "on_front": on,
                                       "front_score": 1.0 if on else 0.5}
                                   for f in ("XI", "XT", "IT", "XIT")}})
        print(json.dumps({"kind": "FrontReport", "schema_version": 2,
                          "artifact": {"dir": "the shipped artifact"}, "epsilon": 0.05,
                          "points": pts, "certification": {"available": False}}))
        sys.exit(0)


    if a[:1] == ["front"]:
        front(a)
    if a[:2] == ["catalog", "resolve"]:
        kind, name = a[2].lstrip("-"), a[3]
        if name == "made-up-twice":
            print(f"Error: {kind} {name!r} is the source repository of 2 catalog entries",
                  file=sys.stderr)
            sys.exit(1)
        known = {"model": {"model-x": "model-x", "example-org/Model-X": "model-x"},
                 "chip": {"chip-y": "chip-y", "chip-y-packed": "chip-y-packed"}}[kind]
        doc = {"query": name, "identity": known.get(name),
               "reason": "made-up: known" if name in known else "made-up: no entry"}
        if kind == "chip" and name in known:
            doc["packaging"] = {"gpus_per_node": 4 if name == "chip-y-packed" else None,
                                "gpus_per_rack": None}
        print(json.dumps(doc))
        sys.exit(0)
    if a[:1] == ["run"] and "--check" not in a:
        run(a)
    if a[:1] != ["run"] or "--check" not in a:
        sys.exit(3)
    folder = Path(a[a.index("--scenarios") + 1])
    text = (folder / a[a.index("--scenario") + 1]).read_text()
    for line in text.splitlines():
        if "endpoint_picker_config:" in line:
            name = line.split("endpoint_picker_config:", 1)[1].strip(" {}")
            router = (folder / name).read_text()
            if "refuse-me" in router:
                print(json.dumps({"valid": False, "refusals": [
                    "made-up refusal: bad router value"], "warnings": []}))
                sys.exit(1)
            if "break-me" in router:
                print(json.dumps({"valid": False, "refusals": [
                    "made-up: could not read the router file"], "warnings": []}))
                sys.exit(2)
            if "garble-me" in router:
                print("made-up crash, not a check document")
                sys.exit(2)
    if "# fake: refuse" in text:
        print(json.dumps({"valid": False, "refusals": ["made-up refusal: bad router file"],
                          "warnings": []}))
        sys.exit(1)
    if "# fake: broken" in text:
        print(json.dumps({"valid": False, "refusals": ["made-up: could not read it"],
                          "warnings": []}))
        sys.exit(2)
    if "# fake: garbage" in text:
        print("not json")
        sys.exit(0)
    print(json.dumps({"valid": True, "refusals": [], "warnings": ["made-up warning"]}))
    ''')


def make_fake_blis(folder: Path) -> Path:
    p = Path(folder) / "bin" / "blis-test"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(f"#!{sys.executable}\n" + FAKE, encoding="utf-8")
    p.chmod(0o755)
    return p


def pin_fake(monkeypatch, binary: Path) -> dict:
    """Patch the lock's BLIS entry to pin this fake binary (the lock file is
    never edited). Returns the entry."""
    real = U.entry
    ent = dict(real("blis"), binary={"file": "bin/blis-test"},
               binaries={U.blis_platform(): {"sha256": U.sha256_file(binary)}})
    monkeypatch.setattr(U, "entry", lambda name: ent if name == "blis" else real(name))
    return ent


#: A made-up pool twin's scenario: it names its router config file.
TWIN_SCENARIO = "kind: Scenario\nrouter: {endpoint_picker_config: router.yaml}\n"
#: A made-up EndpointPickerConfig.
ROUTER_CONFIG = """\
kind: EndpointPickerConfig
plugins:
- type: made-up-scorer
  parameters:
    threshold: 4
- type: other-scorer
- name: picker-a
  type: made-up-picker
flowControl:
  priorityBands:
  - priority: 0
    maxRequests: 100
schedulingProfiles:
- name: default
  plugins:
  - pluginRef: made-up-scorer
    weight: 2
  - pluginRef: picker-a
"""


def make_twin(folder: Path, *, scenario: str = TWIN_SCENARIO,
              router: Optional[str] = ROUTER_CONFIG, flags: Optional[dict] = None) -> Path:
    """A made-up pool twin folder: scenario.yaml, router.yaml (unless
    `router` is None) and flags.json."""
    t = Path(folder)
    t.mkdir(parents=True, exist_ok=True)
    (t / "scenario.yaml").write_text(scenario, encoding="utf-8")
    if router is not None:
        (t / "router.yaml").write_text(router, encoding="utf-8")
    if flags is not None:
        (t / "flags.json").write_text(json.dumps(flags), encoding="utf-8")
    return t

"""Shared helpers for tests/test_runtime_*.py (not a test module)."""
import copy
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
SCRIPTS = REPO / "ascender/investigation"
RUNTIME = SCRIPTS / "runtime" / "__main__.py"
SCHEMAS = REPO / "skills/investigation/references/runtime-schemas"
EXAMPLES = SCHEMAS / "examples"



def tool_argv(path) -> list:
    """[python, -m, <module>] for a tool file under ascender/investigation/:
    every tool starts by module, never by path (`.../runtime/__main__.py`
    is `ascender.investigation.runtime`)."""
    rel = Path(path).resolve().relative_to(SCRIPTS.resolve()).with_suffix("")
    parts = [p for p in rel.parts if p != "__main__"]
    return [sys.executable, "-m", ".".join(["ascender", "investigation", *parts])]


COMMIT = "0123456789abcdef0123456789abcdef01234567"
DIGEST = "sha256:" + "ab" * 32
TARGET = {"repo_name": "demo-repo", "commit": COMMIT}


def envelope(mtype, message_id="m-1", body=None, *, work_id="w-1", revision=1,
             reply_to=None, artifacts=None):
    m = {"schema": f"ains.{mtype}/v1", "message_id": message_id, "work_id": work_id,
         "revision": revision, "target": dict(TARGET), "artifacts": artifacts or [],
         "body": body if body is not None else {}}
    if reply_to is not None:
        m["reply_to"] = reply_to
    return m


def request(message_id="req-1", *, work_id="w-1", revision=1, **body_over):
    body = {"capability": "telemetry-capture", "question": "Does weight 2 beat weight 1?",
            "task_type": "verify", "objective": "minimize p99 TTFT",
            "baseline": "weight 1", "hypothesis": "weight 2 lowers p99 TTFT",
            "locks": {}, "limits": {"max_iterations": 3},
            "semantics": {"models": {"session": "model-x"}, "run_id": "r1"}}
    body.update(body_over)
    return envelope("experiment-request", message_id, body, work_id=work_id,
                    revision=revision)


def mutate(msg, fn):
    m = copy.deepcopy(msg)
    fn(m)
    return m


def stop_started(root: Path, *, grace: float = 0.5) -> list[str]:
    """Test cleanup: stop what this test started under root, and nothing else.

    It never picks a process by name or by text in its command line, and it
    never lists the machine's processes to choose what to signal (a test fake
    that did that once killed the agent, the shell and the owner's apps and
    rebooted the Mac). Every signal is one of:

      * a supervisor this process spawned, through its own Popen handle
        (supervisor._SPAWNED), when the study DB under root recorded its pid
      * a supervisor recorded in a study DB under root, by pid + start time
        + argv (procid.signal_if_match)
      * an engine recorded in a study DB under root, or a fake engine that
        wrote its own pid + start time into a state.json under root, through
        procid.stop_process_groups (identity-checked; it signals the
        engine's group and its descendants' groups, never our own group)
      * a fake engine's child whose pid + start time the engine wrote into
        its state.json (procid.signal_if_match)

    This process and its parent are never signalled, whatever a record says.

    Supervisors go first (SIGKILL, so none writes into the DB being removed),
    then engine trees. Returns a line per signal sent, for debugging.
    """
    import json
    import os
    import signal
    from ascender.investigation.runtime import procid
    from ascender.investigation.runtime import store as S
    from ascender.investigation.runtime import supervisor as SV

    sent: list[str] = []
    never = {os.getpid(), os.getppid()}   # this test process and its parent
    root = Path(root)
    invs: list[tuple] = []
    for db in sorted(root.rglob(S.DB_NAME)):
        try:
            st = S.open_store(db, create=False)
        except Exception:
            continue
        try:
            for inv in st.list_invocations():
                invs.append((inv, SV.supervisor_argv(st, inv["inv_id"])))
        finally:
            st.close()

    # 1. Supervisors: our own Popen handles first, then recorded identities.
    sup_pids = {inv.get("supervisor_pid") for inv, _ in invs} - {None}
    for p in list(SV._SPAWNED):
        if p.pid in sup_pids and p.poll() is None:
            p.kill()
            sent.append(f"own supervisor handle {p.pid}: SIGKILL")
    for inv, sargv in invs:
        if inv.get("supervisor_pid") in never:
            continue
        if procid.signal_if_match(inv.get("supervisor_pid"), inv.get("supervisor_start"),
                                  sargv, signal.SIGKILL):
            sent.append(f"recorded supervisor {inv['supervisor_pid']}: SIGKILL")

    # 2. Engine trees: recorded in the DB, or self-recorded by fake engines.
    engines: list[tuple] = []
    for inv, _ in invs:
        if inv.get("engine_pid") and inv.get("engine_start"):
            engines.append((inv["engine_pid"], inv["engine_start"],
                            (inv.get("launch") or {}).get("argv")))
    children: list[tuple] = []
    for f in sorted(root.rglob("state.json")):
        try:
            rec = json.loads(f.read_text())
        except (OSError, ValueError):
            continue
        if not isinstance(rec, dict):
            continue
        if isinstance(rec.get("pid"), int) and isinstance(rec.get("start"), str):
            engines.append((rec["pid"], rec["start"], None))
        for k, v in rec.items():
            start = rec.get(f"{k}_start")
            if k != "pid" and isinstance(v, int) and isinstance(start, str):
                children.append((v, start))
    for pid, start, argv in engines:
        if pid in never:
            continue
        res = procid.stop_process_groups(pid, start, argv, grace=grace)
        if res["signalled"]:
            sent.append(f"engine {pid}: {res['signalled']}")
    for pid, start in children:
        if pid in never:
            continue
        if procid.signal_if_match(pid, start, None, signal.SIGKILL):
            sent.append(f"engine child {pid}: SIGKILL")
    return sent


def wait_for(fn, timeout=15.0, interval=0.02, what="condition"):
    """Poll fn() until it returns a truthy value; fail after timeout seconds."""
    import time
    end = time.monotonic() + timeout
    while True:
        v = fn()
        if v:
            return v
        if time.monotonic() > end:
            raise AssertionError(f"timed out after {timeout}s waiting for {what}")
        time.sleep(interval)

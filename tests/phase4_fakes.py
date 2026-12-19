"""A made-up workspace for Phase 4: one pool, one case, a local clone, and
the investigation skill's real tools (ascender/investigation/) with the
test-only runtime CLI tests/investigation/_runtime_fake_cli.py (the fake
engine: no simulator, no cost, nothing leaves the machine).

The answer files these tests write stand in for the owner, in a scratch
folder only. No agent session writes one in a real workspace (A3).
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

import pytest

from ascender import study_tools, inbox
from ascender.cases import store

CLUSTER = """cluster_id: c1
pools:
  - id: p1
    namespace: ns1
epps:
  - {name: p1-epp, pool: p1, role: active, since: null}
"""

PLAN = """# Plan for case {case}

Read the router's picker and the recorded day; no launch is needed.

## Case ledger

```yaml
rung: {rung}
rung_why: the question is answered by reading the code and the recorded day
predicted_gain: "none: this reads the code, it changes nothing"
side_effects_to_watch: [ttft p95 of the pool]
cost_estimate: "none at rung 1; a fake launch costs nothing"
{extra}
```
"""


#: The test-only runtime CLI with the no-cost fake engine.
FAKE_CLI = Path(__file__).resolve().parent / "investigation" / "_runtime_fake_cli.py"


def stop_recorded_runs(root: Path) -> None:
    """Stop the launcher, supervisor and engine of every invocation recorded in
    a runtime database under `root` (this test's own scratch folder), each only
    if its recorded start time still matches the live process."""
    import signal
    import sqlite3

    from ascender.investigation.runtime import procid
    for db in sorted(root.rglob("runtime.sqlite3")):
        try:
            conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True)
            conn.row_factory = sqlite3.Row
            rows = conn.execute("SELECT * FROM invocations").fetchall()
            conn.close()
        except sqlite3.Error:
            continue
        for r in rows:
            if r["engine_pid"] and r["engine_start"]:
                procid.stop_process_groups(r["engine_pid"], r["engine_start"], None,
                                           grace=2.0)
            for who in ("supervisor", "launcher"):
                pid, start = r[f"{who}_pid"], r[f"{who}_start"]
                if pid and start and pid not in (os.getpid(), os.getppid()):
                    procid.signal_if_match(pid, start, None, signal.SIGKILL)


def git(cwd: Path, *args: str) -> str:
    return subprocess.run(["git", "-c", "user.email=t@example.com", "-c", "user.name=t",
                           "-c", "commit.gpgsign=false", *args], cwd=cwd, check=True,
                          capture_output=True, text=True).stdout.strip()


def make_clone(path: Path, origin: str = "git@github.com:org/router.git") -> tuple[Path, str]:
    path.mkdir(parents=True)
    git(path, "init", "-q", "-b", "main")
    (path / "picker.go").write_text("package picker\n\nfunc Pick() int { return 1 }\n")
    git(path, "add", "picker.go")
    git(path, "commit", "-qm", "picker")
    first = git(path, "rev-parse", "HEAD")
    (path / "picker.go").write_text("package picker\n\nfunc Pick() int { return 2 }\n")
    git(path, "commit", "-qam", "later")
    git(path, "remote", "add", "origin", origin)
    return path, first


class World:
    """tmp/ws (the workspace), tmp/router (a local clone), groundwork env."""

    def __init__(self, tmp: Path, *, supplied: bool = True, case_id: str = "p1-20261121-x"):
        self.tmp = Path(tmp).resolve()
        self.fake_cli = FAKE_CLI
        self.ws = self.tmp / "ws"
        self.ws.mkdir(parents=True)
        (self.ws / "cluster.yaml").write_text(CLUSTER)
        self.clone, self.commit = make_clone(self.tmp / "router")
        (self.ws / "repos.yaml").write_text(
            f"repos:\n  - name: router\n    clone: {self.clone}\n    components: [epp]\n")
        if supplied:
            (self.ws / "supplied-versions.yaml").write_text(
                f"- {{component: epp, value: {self.commit}, date: '2026-11-21', "
                "note: test}\n")
        self.env = {k: v for k, v in os.environ.items()
                    if not k.startswith(("INVESTIGATION_", "ASCENDER_"))}
        # BLIS's field list, made up (tests/blis_fakes.py), so sim_check
        # answers from it and never reads a machine's own.
        from blis_fakes import write_facts
        self.env.update(ASCENDER_WORKSPACE=str(self.ws),
                        INVESTIGATION_CONFIG_HOME=str(self.tmp / "cfg"),
                        ASCENDER_BLIS_FACTS=str(write_facts(self.tmp / "blis-facts.json")),
                        GIT_CONFIG_NOSYSTEM="1")
        self.case_id = self.add_case(case_id)
        self.n = 0

    def add_case(self, case_id: str, title: str = "Load is spread unevenly over the pods"
                 ) -> str:
        q = store.LocalWorkQueue(self.ws)
        c = store.new_case(case_id=case_id, cluster_id="c1", pool_id="p1", namespace="ns1",
                           title=title, cause_label="x-cause",
                           baseline={"snapshot_id": "2026-11-21", "note": "made up"},
                           goal={"goal_id": "ttft-p95", "priority": 1, "why": None},
                           opened_by="test", opened_from="signals")
        c["signals"] = [{"fingerprint": f"sig-{case_id}", "key": {"component": "epp",
                                                                  "rule": "r1"},
                         "days": ["2026-11-21"], "levels": {}, "source": "rule_pack"}]
        q.save(c)
        return case_id

    def tools(self, unattended: bool = False, **more) -> study_tools.StudyTools:
        return study_tools.StudyTools(workspace=self.ws, runtime_cli=self.fake_cli,
                                     environ=self.environ(unattended, **more))

    def environ(self, unattended: bool = False, **more) -> dict[str, str]:
        env = dict(self.env, **more)
        if unattended:
            env.update(ASCENDER_UNATTENDED="1")
        return env

    # -- the owner (tests only, in a scratch folder) ------------------------- #

    def answer(self, iid: str, **fields: str) -> Path:
        p = inbox.answers_dir(self.ws) / f"{iid}.yaml"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text("".join(f"{k}: {v}\n" for k, v in fields.items()))
        return p

    def item(self, iid: str) -> dict:
        return inbox.find_item(self.ws, iid)

    # -- the investigation skill's part ------------------------------------- #

    def study(self, case_id: str | None = None) -> Path:
        c = store.LocalWorkQueue(self.ws).get(case_id or self.case_id)
        return self.ws / c["studies"][0]["path"]

    def write_plan(self, case_id: str | None = None, rung: int = 1, extra: str = "") -> Path:
        p = self.study(case_id) / "plan.md"
        p.write_text(PLAN.format(case=case_id or self.case_id, rung=rung, extra=extra))
        return p

    def rt(self, study: Path, *args: str, unattended: bool = False) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, str(self.fake_cli), "--study", str(study), *args],
                              env=self.environ(unattended), capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=120)

    def prepared(self, case_id: str | None = None, experiment: str = "succeed",
                 cost: str | None = None, warnings: list[str] | None = None) -> dict:
        """Submit and prepare a no-cost launch, as the skill would. It is a
        simulator run (capability `blis`, issue #209), and as the blis
        adapter computes its cost into the preparation, the fake adapter puts
        the plan's cost estimate there (semantics `cost`), or `cost` when
        given. `warnings`: the warnings the blis adapter would give the
        value the run sets (semantics `warnings`, into the material)."""
        study = self.study(case_id)
        sj = json.loads((study / "study.json").read_text())
        case = store.LocalWorkQueue(self.ws).get(case_id or self.case_id)
        if cost is None:
            cost = ((case.get("plan") or {}).get("fields") or {}).get("cost_estimate")
        self.n += 1
        msg = {"schema": "ains.experiment-request/v1", "message_id": f"req-{self.n}-{study.name}",
               "work_id": f"w-{self.n}-{study.name}", "revision": 1,
               "target": {"repo_name": sj["target"]["repo_name"],
                          "commit": sj["target"]["commit"]},
               "artifacts": [],
               "body": {"capability": "blis", "question": "Does the picker spread load?",
                        "task_type": "verify", "objective": "lower ttft p95",
                        "baseline": "the shipped picker", "hypothesis": "it spreads load",
                        "locks": {}, "limits": {"max_iterations": 1},
                        "semantics": {"models": {"session": "model-x"},
                                      "run_id": f"fakerun{self.n:04d}{study.name[-6:]}",
                                      "experiment": experiment,
                                      **({"cost": str(cost)} if cost is not None else {}),
                                      **({"warnings": list(warnings)} if warnings else {})}}}
        f = self.tmp / f"req-{self.n}.json"
        f.write_text(json.dumps(msg))
        r = self.rt(study, "submit", str(f))
        assert r.returncode == 0, r.stderr
        r = self.rt(study, "prepare", msg["work_id"], "--json")
        assert r.returncode == 0, r.stderr
        return json.loads(r.stdout)

    def wait_done(self, study: Path, inv_id: str, timeout: float = 30) -> dict:
        end = time.monotonic() + timeout
        while True:
            r = self.rt(study, "status", inv_id)
            st = json.loads(r.stdout) if r.returncode == 0 else {}
            if st.get("terminal") or time.monotonic() > end:
                return st
            time.sleep(0.2)

    def cleanup(self) -> None:
        # Stop only the runs this test launched, by the process IDs and start
        # times groundwork's runtime recorded for them, through groundwork's own
        # identity-checked stop. Never list the machine's processes and kill by
        # matching text: that once killed every process whose command line held
        # the letter "w", and took the machine down with it.
        stop_recorded_runs(self.tmp)
        for p in self.tmp.rglob("*"):
            try:
                if not p.is_symlink():
                    p.chmod(0o755 if p.is_dir() else 0o644)
            except OSError:
                pass
        shutil.rmtree(self.tmp, ignore_errors=True)


@pytest.fixture
def world(tmp_path, monkeypatch):
    for k in list(os.environ):
        if k.startswith(("INVESTIGATION_", "ASCENDER_UNATTENDED")):
            monkeypatch.delenv(k, raising=False)
    w = World(tmp_path / "w")
    monkeypatch.setenv("ASCENDER_WORKSPACE", w.env["ASCENDER_WORKSPACE"])
    monkeypatch.setenv("INVESTIGATION_CONFIG_HOME", w.env["INVESTIGATION_CONFIG_HOME"])
    yield w
    w.cleanup()

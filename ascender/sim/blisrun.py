"""Run the pool twin in BLIS, one seed at a time, and read the Results (#209).

The check (`ascender sim check`, ascender/sim/check.py) runs the twin on
its traffic with SEEDS; the before/after run (`python -m ascender.sim.run`,
ascender/sim/run.py) runs it the same way, with the same seeds. This
module is the one place that starts a BLIS simulation.

**One run** (inference-sim v0.26.0, cmd/root.go and cmd/result_output.go):

    blis run --scenarios TWIN --scenario scenario.yaml <flags.json>
             --workload-spec TWIN/traffic.yaml --seed S --horizon H
             --output RESULT --log error

- The scenario names its router file itself; `flags.json` holds the
  instance counts and the settings BLIS takes as run flags
  (runcheck.flag_args).
- The workload spec has no seed and no horizon (BLIS refuses a field
  stated in both places), so the run sets them: `--seed` (it overrides the
  spec's) and `--horizon`, in ticks, which are microseconds of simulated
  time (the lifecycle windows' `start_us`). BLIS refuses a workload with
  neither `num_requests` nor a horizon. The horizon is the end of the
  traffic plus DRAIN_S, so the last windows' requests can finish.
- `--output` writes the Result document (JSON, the same bytes stdout
  carries). stdout is thrown away (it can be tens of MB), and stderr goes
  to a log file next to the Result.
- `--replications N` is not used: with it, BLIS keeps the request rows of
  the first replication only (result.IntervalEstimate: "the sections of
  the document other than metrics ... are those of the first
  replication"). Each seed is its own run, so each seed has its rows.

**The Result** (substrate/contracts/spec/result/result.go, `blis schema
result`): `kind: Result`, `schema_version: 4`, `requests` (the count of
each fate) and `request_rows`, one row per generated request, times in
microseconds on the simulated clock: `arrival_us`, `fate`, and where the
request produced them `ttft_us`, `tpot_us`, `e2e_us`, `ended_us`,
`scheduling_delay_us`, `gateway_queue_delay_us`, `output_tokens`.
`preemptions` is how many times the engine preempted the request; BLIS
leaves it out when it is 0, so a row without it means 0. At v0.26.0,
`queue_entry_us` and `first_token_us` are in the schema but not
written. `engine_refusals` lists each server whose engine met a behaviour
BLIS does not model mid-run and stopped scheduling (its `member`, `pool`,
`at_us`, `cause`, `held_requests`, `dropped_requests`). The run still
exits 0 then, and every request that server held or got later is dropped
as unservable, so the reader must look at it. read_result refuses a
document of another kind or version. A run with `--detectors settle` (a
load xk run, #209 phase 7) also has `reports.saturation`: the settle
detector's verdict (capacity.verdict_of), kept as the seed's `saturation`.

**Memory.** BLIS makes every request of the traffic before the run
starts and keeps each one to the end (its tokens, and its row in the
Result), so a run's memory grows with its requests. A busy day can need
more memory than this computer has, and then the system kills the run
(exit -9) and BLIS writes nothing. So before the first seed, the runner
counts the requests the traffic makes (each window's
ceil(trace_rate x seconds), as BLIS does), estimates the memory at
BYTES_PER_REQUEST each, and does not start when that is over
MEMORY_SHARE of this computer's memory (TooBig: it says how many
requests would fit, so the traffic can be built smaller with `ascender
sim traffic --max-requests N` or `--busiest N`). The estimate is rough: it
comes from one run the system killed for lack of memory (#252), and it is
there to stop a run that can't fit, not to size one closely.

**Processes.** One BLIS process at a time, started here with its own
Popen handle, waited for with a timeout. On a timeout, or when stop() is
called (from another thread), the process it started is killed through
that handle and waited for. Nothing is ever stopped by name or by process
ID. The binary must be the pinned one (its sha256 is the lock's), checked
before each run.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from ascender.sim import facts as F, runcheck

#: The seeds every run uses: the check, and both sides of a before/after run.
SEEDS = (1, 2, 3, 4, 5)
#: Simulated seconds after the traffic ends, so the last requests can finish.
DRAIN_S = 600
#: Wall seconds one seed may take before it is stopped.
TIMEOUT_S = 1800
#: The Result this reads (substrate/contracts/spec/result, SchemaVersion).
RESULT_KIND, RESULT_VERSION = "Result", 4
#: The lines of BLIS's log kept when a run fails.
LOG_TAIL = 5
#: The rough memory one request of the traffic takes in a BLIS run (see the
#: module doc). Rough: from one run the system killed for lack of memory.
BYTES_PER_REQUEST = 512 * 1024
#: The share of this computer's memory a run may be estimated to need.
MEMORY_SHARE = 0.8
GB = 1024 ** 3


class RunError(Exception):
    """A BLIS run could not be made or read; the message says why."""


class TooBig(RunError):
    """The run's traffic would likely need more memory than this computer
    has, so the run does not start. `requests` is the traffic's, `need` and
    `have` are bytes, and `fits` is about how many requests would fit."""

    def __init__(self, message: str, *, requests: int, need: int, have: int,
                 fits: int) -> None:
        super().__init__(message)
        self.requests, self.need, self.have, self.fits = requests, need, have, fits


@dataclass
class SeedRun:
    """One seed's run: what ran, how it ended, and its rows."""
    seed: int
    argv: list[str]
    exit: Optional[int] = None
    seconds: float = 0.0
    result: Optional[Path] = None
    log: Optional[Path] = None
    requests: dict[str, Any] = field(default_factory=dict)
    rows: list[dict[str, Any]] = field(default_factory=list)
    refusals: list[dict[str, Any]] = field(default_factory=list)
    saturation: Optional[dict[str, Any]] = None

    def summary(self) -> dict[str, Any]:
        """For a record: no rows, no paths."""
        out = {"seed": self.seed, "exit": self.exit, "seconds": round(self.seconds, 3),
               "requests": dict(self.requests), "rows": len(self.rows),
               "engine_refusals": [dict(x) for x in self.refusals]}
        if self.saturation is not None:
            out["saturation"] = dict(self.saturation)
        return out


def drop_results(runs: Sequence[SeedRun]) -> None:
    """Remove the Result files `runs` kept (they can be large)."""
    for r in runs:
        if r.result is not None and Path(r.result).is_file():
            Path(r.result).unlink()
        r.result = None


def traffic_requests(twin: Path, workload: str = "traffic.yaml") -> Optional[int]:
    """How many requests BLIS makes from the twin's traffic: each lifecycle
    window's count by capacity.window_count, the one copy of BLIS's rule
    (ceil(trace_rate x seconds), generator.go generateRequestsForWindow at
    v0.26.0). None when the file can't be read or has no such windows."""
    import yaml
    from ascender.sim import capacity as CAP
    try:
        doc = yaml.safe_load((Path(twin) / workload).read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError):
        return None
    total, seen = 0, False
    clients = doc.get("clients") if isinstance(doc, Mapping) else None
    for c in clients if isinstance(clients, list) else []:
        life = c.get("lifecycle") if isinstance(c, Mapping) else None
        wins = life.get("windows") if isinstance(life, Mapping) else None
        for w in wins if isinstance(wins, list) else []:
            try:
                total += CAP.window_count(w)
            except (CAP.CapacityError, KeyError, TypeError, ValueError, AttributeError):
                return None
            seen = True
    return total if seen else None


def machine_memory() -> Optional[int]:
    """This computer's memory in bytes, or None when it can't be told."""
    try:
        n = os.sysconf("SC_PAGE_SIZE") * os.sysconf("SC_PHYS_PAGES")
    except (AttributeError, OSError, ValueError):
        return None
    return n if isinstance(n, int) and n > 0 else None


def memory_check(requests: Optional[int], have: Optional[int]) -> Optional[TooBig]:
    """TooBig when `requests` would likely need more than MEMORY_SHARE of
    `have` bytes, else None (also when either is not known: a run is never
    stopped on a guess about nothing)."""
    if not requests or not have:
        return None
    need = requests * BYTES_PER_REQUEST
    room = int(have * MEMORY_SHARE)
    if need <= room:
        return None
    fits = room // BYTES_PER_REQUEST
    return TooBig(
        f"the BLIS run would likely run out of memory, so it does not start: its traffic has "
        f"{requests} requests, and BLIS keeps every request in memory to the end. That needs "
        f"about {need / GB:.0f} GB (rough: about {BYTES_PER_REQUEST // 1024} KB a request), "
        f"and this computer has {have / GB:.0f} GB, of which a run may use "
        f"{MEMORY_SHARE:.0%}. About {fits} requests fit: build the traffic smaller "
        f"(`ascender sim traffic --max-requests {fits}`, or `--busiest N` for the N busiest "
        "problem windows)", requests=requests, need=need, have=have, fits=fits)


def horizon_us(traffic_end_us: int, drain_s: float = DRAIN_S) -> int:
    """The run's horizon: the end of the traffic plus the drain."""
    return int(traffic_end_us) + int(drain_s * 1_000_000)


def argv(binary: Path, twin: Path, *, seed: int, horizon: int, output: Path,
         flags: Optional[Mapping[str, Any]] = None, scenario: str = "scenario.yaml",
         workload: str = "traffic.yaml") -> list[str]:
    """The command line of one run (see the module doc)."""
    twin = Path(twin).resolve()
    return [str(binary), "run", "--scenarios", str(twin), "--scenario", scenario,
            *runcheck.flag_args(flags), "--workload-spec", str(twin / workload),
            "--seed", str(int(seed)), "--horizon", str(int(horizon)),
            "--output", str(Path(output).resolve()), "--log", "error"]


def _read_doc(path: Path) -> Any:
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise RunError(f"the Result {Path(path).name} can't be read: {e}") from None


def read_result(path: Path
                ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    """(the fate counts, the request rows, the engine refusals) of a Result
    file. Raises RunError for a file that is not a Result Ascender knows."""
    return _parse(_read_doc(path), path)


def _parse(doc: Any, path: Path
           ) -> tuple[dict[str, Any], list[dict[str, Any]], list[dict[str, Any]]]:
    if not isinstance(doc, Mapping) or doc.get("kind") != RESULT_KIND:
        raise RunError(f"{Path(path).name} is not a BLIS Result")
    if doc.get("schema_version") != RESULT_VERSION:
        raise RunError(f"{Path(path).name} is a Result of schema version "
                       f"{doc.get('schema_version')!r}; Ascender reads version {RESULT_VERSION}")
    rows = doc.get("request_rows") or []
    if not isinstance(rows, list) or any(not isinstance(r, Mapping) for r in rows):
        raise RunError(f"{Path(path).name}: request_rows is not a list of rows")
    for r in rows:
        if not isinstance(r.get("arrival_us"), int) or isinstance(r.get("arrival_us"), bool):
            raise RunError(f"{Path(path).name}: a request row has no whole arrival_us")
    refusals = doc.get("engine_refusals") or []
    if not isinstance(refusals, list) or any(not isinstance(x, Mapping) for x in refusals):
        raise RunError(f"{Path(path).name}: engine_refusals is not a list of refusals")
    req = doc.get("requests") if isinstance(doc.get("requests"), Mapping) else {}
    return dict(req), [dict(r) for r in rows], [dict(x) for x in refusals]


def _tail(path: Optional[Path]) -> str:
    try:
        lines = [x for x in Path(path).read_text(encoding="utf-8",  # type: ignore[arg-type]
                                                 errors="replace").splitlines() if x.strip()]
    except (OSError, TypeError):
        return "no message"
    return " | ".join(lines[-LOG_TAIL:]) or "no message"


def _killed(code: Optional[int]) -> str:
    """Why a run ended on a signal, in words, or "" for a normal exit. The
    system kills a process that runs it out of memory with SIGKILL, and BLIS
    then writes nothing, so its log alone says no more than "no message"."""
    if not isinstance(code, int) or code >= 0:
        return ""
    try:
        name = signal.Signals(-code).name
    except ValueError:
        name = f"signal {-code}"
    if -code == 9:
        return f", killed by {name}: most likely the system stopped it for lack of memory"
    return f", stopped by {name}"


class Runner:
    """Runs one twin folder in BLIS with each seed, one process at a time.

    `out`: the folder the Results and logs go in (made if missing).
    `keep`: keep the Result files after reading them (they can be large):
    True for every seed, or the seeds whose Result to keep (a sweep keeps
    its first seed's, for `blis front`; ascender/sim/front.py).
    `memory`: this computer's memory in bytes, for the memory check (see
    the module doc); the default reads it, and None skips the check.
    `popen`: for tests; the default is subprocess.Popen."""

    def __init__(self, binary: Path, twin: Path, out: Path, *, horizon: int,
                 flags: Optional[Mapping[str, Any]] = None, seeds: Sequence[int] = SEEDS,
                 timeout: float = TIMEOUT_S, keep: Any = False,
                 memory: Any = "machine",
                 popen: Callable[..., subprocess.Popen] = subprocess.Popen) -> None:
        self.binary, self.twin, self.out = Path(binary), Path(twin), Path(out)
        self.horizon, self.flags, self.seeds = int(horizon), dict(flags or {}), list(seeds)
        self.timeout, self.keep, self.popen = float(timeout), keep, popen
        self.memory = machine_memory() if memory == "machine" else memory
        # Re-entrant: stop() may be called from a signal handler while the
        # same thread is inside the lock (ascender/sim/run.py's cancel).
        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen] = None
        self._stopped = False

    def stop(self) -> None:
        """Stop the run: kill the BLIS process this runner started, through its
        own handle, and start no other."""
        with self._lock:
            self._stopped = True
            proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.kill()

    def run(self) -> list[SeedRun]:
        """Run every seed in turn. Raises RunError when a run fails, times out,
        is stopped, or writes no Result Ascender can read; TooBig (a RunError)
        before any seed when the traffic would likely not fit in memory."""
        bad = F.binary_problems(self.binary)
        if bad:
            raise RunError("; ".join(bad))
        too_big = memory_check(traffic_requests(self.twin), self.memory)
        if too_big is not None:
            raise too_big
        self.out.mkdir(parents=True, exist_ok=True)
        done: list[SeedRun] = []
        try:
            for s in self.seeds:
                done.append(self._one(s))
        except BaseException:
            drop_results(done)          # a failed run keeps no Result
            raise
        return done

    def _one(self, seed: int) -> SeedRun:
        result = self.out / f"result-seed-{seed}.json"
        log = self.out / f"blis-seed-{seed}.log"
        for p in (result, log):
            if p.exists():
                p.unlink()
        run = SeedRun(seed=seed, argv=argv(self.binary, self.twin, seed=seed,
                                           horizon=self.horizon, output=result,
                                           flags=self.flags), result=result, log=log)
        start = time.monotonic()
        with open(log, "w", encoding="utf-8") as err:
            with self._lock:
                if self._stopped:
                    raise RunError("the run was stopped")
                try:
                    proc = self.popen(run.argv, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=err)
                except OSError as e:
                    raise RunError(f"BLIS did not start: {e}") from None
                self._proc = proc
            try:
                run.exit = proc.wait(timeout=self.timeout)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
                raise RunError(f"the BLIS run with seed {seed} took over {self.timeout:g} s "
                               "and was stopped") from None
            finally:
                if proc.poll() is None:     # an interrupt: never leave it running
                    proc.kill()
                    proc.wait()
                with self._lock:
                    self._proc = None
        run.seconds = time.monotonic() - start
        if self._stopped:
            raise RunError("the run was stopped")
        if run.exit != 0:
            raise RunError(f"the BLIS run with seed {seed} failed (exit {run.exit}"
                           f"{_killed(run.exit)}): {_tail(log)}")
        if not result.is_file():
            raise RunError(f"the BLIS run with seed {seed} wrote no Result: {_tail(log)}")
        doc = _read_doc(result)
        run.requests, run.rows, run.refusals = _parse(doc, result)
        from ascender.sim import capacity
        run.saturation = capacity.verdict_of(doc)
        if not (self.keep is True or (not isinstance(self.keep, bool)
                                      and seed in self.keep)):
            result.unlink()
            run.result = None
        return run

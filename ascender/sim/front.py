"""`blis front` on a sweep's candidates (#209, phase 6).

A sweep (a `blis` run that tries several values of one setting) feeds one
Result per value to `blis front`, which says, for each value and each of
four fronts, whether BLIS's decision stage puts it on the front and its
front score (inference-sim v0.26.0, cmd/front_command.go):

    blis front --context CONTEXT RESULT ...

- Each Result is one point, named by the Result's own `name` (BLIS names a
  Result after its Deployment and seed, so the sweep names each value's
  Deployment apart: change.rename). Two points with one name are refused.
  The sweep gives the Result of its first seed for each value.
- A point's objectives come from its Result: throughput per GPU
  (`total_tokens_per_second_per_gpu`), interactivity (1000 over
  `tpot_p90_ms`) and `ttft_p90_ms`. The fronts: XI (throughput and
  interactivity), XT (throughput and TTFT), IT (interactivity and TTFT) and
  XIT (all three).
- The stage also needs the case's figures: the model's and the chip's (from
  the artifact BLIS ships, by the scenario's model and chip) and the
  workload's input and output lengths. A run from a workload spec states no
  single length, so Ascender gives them with --context, as logs of the mean
  prompt and output tokens of the twin's simulated requests (the before
  run's first seed): {"*": {"lisl": ..., "losl": ...}}. The model's and the
  chip's figures are never made up: when BLIS's artifact does not hold
  them, BLIS refuses with a message naming them, and the sweep records
  that `blis front` gave no answer, with BLIS's message. The best pick
  (compare.best) does not need the front.
- It prints one JSON document, `kind: FrontReport`, `schema_version: 2`,
  and exits 0; an error exits 1 with BLIS's message on stderr. It writes no
  file.

**What a front score means.** BLIS: "an uncalibrated ranking score ...
Compare it between the points of one report only". So the scores only rank
the values within this run (NOTE): they are not probabilities and can't be
compared with another run's. The answer says so.

One process, started here with its own Popen handle and waited for with a
timeout; on a timeout or stop() it is killed through that handle. Nothing
is stopped by name or by process ID.
"""
from __future__ import annotations

import json
import math
import subprocess
import threading
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

FRONTS = ("XI", "XT", "IT", "XIT")
FRONT_WORDS = {"XI": "throughput and interactivity", "XT": "throughput and TTFT",
               "IT": "interactivity and TTFT", "XIT": "throughput, interactivity and TTFT"}
KIND, VERSION = "FrontReport", 2
TIMEOUT_S = 600
#: What the answer must say about the front scores (BLIS's own words: "an
#: uncalibrated ranking score ... Compare it between the points of one report
#: only").
NOTE = ("blis front's front scores only rank the values tried in this run: they are not "
        "probabilities, and they can't be compared with the scores of another run")


class FrontError(Exception):
    """`blis front` gave no answer; the message says why (BLIS's own when it
    gave one)."""


def lengths(rows: Sequence[Mapping[str, Any]]) -> Optional[dict[str, float]]:
    """{"lisl", "losl"}: the logs of the mean prompt and output tokens of
    the simulated requests that have them, or None when none does."""
    p = [float(r["prompt_tokens"]) for r in rows
         if isinstance(r.get("prompt_tokens"), (int, float))
         and not isinstance(r.get("prompt_tokens"), bool) and r["prompt_tokens"] > 0]
    o = [float(r["output_tokens"]) for r in rows
         if isinstance(r.get("output_tokens"), (int, float))
         and not isinstance(r.get("output_tokens"), bool) and r["output_tokens"] > 0]
    if not p or not o:
        return None
    return {"lisl": round(math.log(sum(p) / len(p)), 6),
            "losl": round(math.log(sum(o) / len(o)), 6)}


def result_name(path: Path) -> Optional[str]:
    try:
        doc = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    n = doc.get("name") if isinstance(doc, Mapping) else None
    return str(n) if n else None


def argv(binary: Path, files: Sequence[Path], context: Optional[Path]) -> list[str]:
    return [str(binary), "front", *(["--context", str(context)] if context else []),
            *[str(Path(f).resolve()) for f in files]]


class Front:
    """Runs `blis front` once. `popen`: for tests."""

    def __init__(self, binary: Path, *, timeout: float = TIMEOUT_S,
                 popen: Callable[..., subprocess.Popen] = subprocess.Popen) -> None:
        self.binary, self.timeout, self.popen = Path(binary), float(timeout), popen
        self._lock = threading.RLock()
        self._proc: Optional[subprocess.Popen] = None
        self._stopped = False

    def stop(self) -> None:
        """Kill the `blis front` process this started, through its own handle."""
        with self._lock:
            self._stopped = True
            proc = self._proc
        if proc is not None and proc.poll() is None:
            proc.kill()

    def run(self, files: Sequence[Path], context: Optional[Mapping[str, Any]],
            folder: Path) -> dict[str, Any]:
        """The FrontReport for these Result files. Raises FrontError."""
        from ascender.sim import facts as F
        bad = F.binary_problems(self.binary)
        if bad:
            raise FrontError("; ".join(bad))
        ctx = None
        if context:
            ctx = Path(folder) / "front-context.json"
            ctx.write_text(json.dumps(context, indent=1) + "\n", encoding="utf-8")
        cmd = argv(self.binary, files, ctx)
        with self._lock:
            if self._stopped:
                raise FrontError("the run was stopped")
            try:
                proc = self.popen(cmd, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                  stderr=subprocess.PIPE, text=True)
            except OSError as e:
                raise FrontError(f"`blis front` did not start: {e}") from None
            self._proc = proc
        try:
            out, err = proc.communicate(timeout=self.timeout)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.communicate()
            raise FrontError(f"`blis front` took over {self.timeout:g} s and was stopped") \
                from None
        finally:
            if proc.poll() is None:          # an interrupt: never leave it running
                proc.kill()
                proc.communicate()
            with self._lock:
                self._proc = None
        if self._stopped:
            raise FrontError("the run was stopped")
        if proc.returncode != 0:
            lines = [x for x in (err or "").splitlines() if x.strip()]
            raise FrontError(f"`blis front` refused (exit {proc.returncode}): "
                             f"{lines[-1].strip() if lines else 'no message'}")
        try:
            doc = json.loads(out)
        except ValueError:
            raise FrontError("`blis front` printed no report") from None
        if not isinstance(doc, Mapping) or doc.get("kind") != KIND:
            raise FrontError("`blis front` printed a document that is not a FrontReport")
        if doc.get("schema_version") != VERSION:
            raise FrontError(f"`blis front` printed a FrontReport of schema version "
                             f"{doc.get('schema_version')!r}; Ascender reads version {VERSION}")
        return dict(doc)


def points(report: Mapping[str, Any], names: Mapping[str, str]) -> dict[str, dict[str, Any]]:
    """Each point of the report, by the sweep's point id (`names`: Result
    name -> point id): {"basis", "on_front": {front: bool}, "front_score":
    {front: score}, "estimated": [front, ...], "why"}."""
    out: dict[str, dict[str, Any]] = {}
    for p in report.get("points") or []:
        if not isinstance(p, Mapping):
            continue
        pid = names.get(str(p.get("name")))
        if pid is None:
            continue
        fr = p.get("fronts") if isinstance(p.get("fronts"), Mapping) else {}
        e: dict[str, Any] = {"result": p.get("name"), "basis": p.get("basis"),
                             "on_front": {}, "front_score": {}, "estimated": []}
        for f in FRONTS:
            m = fr.get(f)
            if not isinstance(m, Mapping) or not (m.get("answered") or m.get("estimated")):
                continue
            e["on_front"][f] = bool(m.get("on_front"))
            e["front_score"][f] = m.get("front_score")
            if m.get("estimated"):
                e["estimated"].append(f)
        why = p.get("excluded") or p.get("estimated_because")
        if why:
            e["why"] = str(why)
        out[pid] = e
    return out


def summary(report: Mapping[str, Any], names: Mapping[str, str]) -> dict[str, Any]:
    """What compare.json keeps of a FrontReport: each point by its id, and
    the report's own words on how far it can be trusted."""
    keep = {k: report.get(k) for k in ("epsilon", "front_basis", "extrapolated",
                                         "dimensions", "certification", "artifact")
            if report.get(k) is not None}
    return {"ran": True, "fronts": {f: FRONT_WORDS[f] for f in FRONTS},
            "points": points(report, names), **keep, "note": NOTE}

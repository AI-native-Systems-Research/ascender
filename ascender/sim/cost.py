"""What a before/after run costs, computed by Ascender (#209, phase 5).

A simulator run's cost estimate is not the plan's free text any more.
Ascender works it out from what it measured:

    CPU minutes = requests x seeds x runs / speed / 60

  requests  the requests in the twin's traffic (traffic.json `requests`)
  seeds     the seeds of each run (blisrun.SEEDS)
  runs      2: before and after; for a sweep (#209, phase 6), 1 + the
            candidate values (the twin as it is, then each value)

Capacity questions (#209, phase 7): a load xk run gives each run's own
request count (today's, then each k's), and the minutes are their sum x
seeds / speed. One server fewer or more counts the requests of the busiest
window and its warm-up only, the part of the traffic the run covers.
  speed     the requests per second BLIS simulated on this computer in
            the twin's check (check.json `speed.requests_per_second`)

BLIS runs on this computer's CPU, one process at a time, so the CPU
minutes are about the wall minutes too. Dollars are 0: no GPU, no cloud,
no API. The estimate is written into the preparation (its material, so the
approval is bound to it) and into the finding's plan record, and the
standing rule's cost limit (cluster.yaml `guide.free_run_limit`) is checked
against it, never against text an agent wrote.

With no measured speed, the estimate gives no figure, and the run asks the
owner, as any run with no estimate does.
"""
from __future__ import annotations

from typing import Any, Mapping, Optional, Sequence

#: The runs of a before/after run.
RUNS = 2


def _count(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and x >= 0


def estimate(*, requests: Any, seeds: int, speed: Any, runs: int = RUNS,
             which: Optional[str] = None, per_run: Optional[Sequence[Any]] = None
             ) -> dict[str, Any]:
    """The computed estimate: {"computed": True, "text", "hours", "dollars",
    "cpu_minutes", "how"}. "hours" is "not known" when a figure is missing.
    `per_run`: each run's own request count (a load xk run), in place of
    `requests` x `runs`; `which` names the runs."""
    from ascender import guide
    ok_speed = isinstance(speed, (int, float)) and not isinstance(speed, bool) and speed > 0
    if which is None:
        which = ("before and after" if runs == RUNS else
                 f"the twin as it is and {runs - 1} candidate values")
    if per_run is not None:
        ok_req = bool(per_run) and all(_count(x) for x in per_run)
        total = sum(per_run) if ok_req else None
        what = (f"{' + '.join(str(x) for x in per_run)} requests ({which})" if ok_req
                else f"unknown requests ({which})")
        how = (f"{what} x {seeds} seeds / {speed if ok_speed else 'an unknown'} requests per "
               "second (the speed BLIS ran at in the twin's check, on this computer)")
    else:
        ok_req = _count(requests)
        total = float(requests) * int(runs) if ok_req else None
        how = (f"{requests if ok_req else 'unknown'} requests x {seeds} seeds x {runs} runs "
               f"({which}) / {speed if ok_speed else 'an unknown'} requests per second (the "
               "speed BLIS ran at in the twin's check, on this computer)")
    if not (ok_req and ok_speed):
        return {"computed": True, "text": None, "hours": guide.NOT_KNOWN, "dollars": 0,
                "cpu_minutes": guide.NOT_KNOWN, "how": how,
                "why_not": "the check measured no speed, or the traffic gives no request "
                           "count, so Ascender can't compute the cost"}
    minutes = float(total) * int(seeds) / float(speed) / 60.0
    minutes = max(round(minutes, 2), 0.01)
    hours = round(minutes / 60.0, 4)
    text = (f"about {minutes:g} CPU minutes ({hours:g} h) on this computer, $0: computed by "
            f"Ascender from {how}")
    return {"computed": True, "text": text, "hours": hours, "dollars": 0,
            "cpu_minutes": minutes, "how": how}


def for_twin(traffic: Mapping[str, Any], check: Mapping[str, Any], seeds: int,
             runs: int = RUNS, *, requests: Any = None, which: Optional[str] = None,
             per_run: Optional[Sequence[Any]] = None) -> dict[str, Any]:
    """The estimate from the twin's traffic.json and check.json. `requests`
    (the part of the traffic a run covers) replaces traffic.json's count."""
    sp = check.get("speed") if isinstance(check.get("speed"), Mapping) else {}
    return estimate(requests=traffic.get("requests") if requests is None else requests,
                    seeds=seeds, speed=sp.get("requests_per_second"), runs=runs, which=which,
                    per_run=per_run)


def is_computed(est: Any) -> bool:
    return isinstance(est, Mapping) and est.get("computed") is True


def text(est: Optional[Mapping[str, Any]]) -> str:
    if not is_computed(est):
        return "none computed"
    return str(est.get("text") or est.get("why_not") or "none computed")

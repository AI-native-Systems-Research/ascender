"""Each declared pool's state: watched, or onboarding (gap 13, decision Q25).

A pool is **watched** when its facts beside cluster.yaml are all there: its
entry in rules/fitted.yaml, its baselines/<pool>/rule-pack.yaml and its
cost-models/<pool>.yaml (Phase 1 step 8). Then the detectors run for it and
its findings can open cases.

A pool is **onboarding** while any of them is missing. It is worked out on
every run, never declared, so approving a fit (or adding a cost model) is
all it takes to move on. An onboarding pool:

- is recorded: the shared questions, its namespace's EPP build info, and raw
  data for the metrics the rule library reads (ascender.recorder.rawdata),
  so `ascender rules onboard --pool <id>` can fit it from stored days;
- runs no detector, so no rule that needs a fit runs and no case opens;
- never holds back another pool's verdicts (its days are not waited for).

Nothing is borrowed from another pool: a missing fact stays missing.
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Iterable, Mapping

from detectors.core import facts, scope

WATCHED = "watched"
ONBOARDING = "onboarding"

#: The facts a pool needs to be watched, in the order they are named.
FACTS = ("rule fitting", "baselines", "cost model")


@dataclass(frozen=True)
class PoolState:
    pool_id: str
    state: str
    missing: tuple[str, ...]           # the facts not there yet (see FACTS)
    reasons: tuple[str, ...]           # why each one is missing, in plain words

    @property
    def watched(self) -> bool:
        return self.state == WATCHED

    def why(self) -> str:
        """One line: what the state means for the pool, and what is missing."""
        if self.watched:
            return "watched: its rule fitting, baselines and cost model are there"
        missing = (", ".join(self.missing[:-1]) + " and " + self.missing[-1]
                   if len(self.missing) > 1 else self.missing[0])
        return (f"onboarding: records data only; no detector runs and no finding starts until "
                f"its {missing} {'is' if len(self.missing) == 1 else 'are'} there")

    def as_dict(self) -> dict[str, object]:
        return {"pool_id": self.pool_id, "state": self.state, "missing": list(self.missing),
                "reasons": list(self.reasons), "why": self.why()}


def pool_state(workspace: Path, pool_id: str) -> PoolState:
    ws = Path(workspace)
    missing: list[str] = []
    reasons: list[str] = []
    for what, check in (("rule fitting", lambda: facts.load_fitting(ws, pool_id)),
                        ("baselines", lambda: facts.load_baselines(ws, pool_id)),
                        ("cost model", lambda: facts.cost_model_path(ws, pool_id))):
        try:
            check()
        except facts.FactsError as exc:
            missing.append(what)
            reasons.append(str(exc))
    return PoolState(pool_id=pool_id, state=ONBOARDING if missing else WATCHED,
                     missing=tuple(missing), reasons=tuple(reasons))


def pool_states(workspace: Path, cluster: scope.Cluster,
                pool_ids: Iterable[str] | None = None) -> dict[str, PoolState]:
    """pool id -> its state, in cluster.yaml order."""
    ids = list(pool_ids) if pool_ids is not None else cluster.pool_ids()
    return {pid: pool_state(workspace, pid) for pid in ids}


def watched(states: Mapping[str, PoolState]) -> list[str]:
    return [pid for pid, s in states.items() if s.watched]


def onboarding(states: Mapping[str, PoolState]) -> list[str]:
    return [pid for pid, s in states.items() if not s.watched]

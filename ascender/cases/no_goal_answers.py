"""The owner's answers to the two questions of ascender/cases/no_goal.py (#494).

Apart from no_goal.py because the tick imports that module, and the code
these answers call (naming a goal, closing a finding, drafting an objective
change) is the owner's, which the tick must never reach.

    no-effect   goal: `ascender case goal` with the goal in `value:`.
                add-goal: recorded, with the two steps. close: `ascender
                case close` as nothing to do. Naming a goal and closing keep
                their unattended refusal
    waste-goal  yes / no: an `ascender objective change` draft that sets the
                pool's waste key on / off. The draft is not the change: the
                owner still approves it with its short code
"""
from __future__ import annotations

import os
import tempfile
from pathlib import Path
from typing import Any, Mapping, Optional

import yaml

from ascender import ledger, waste_key
from ascender.cases.no_goal import KINDS, NO_EFFECT_CHOICES, NO_EFFECT_KIND, WASTE_KIND

__all__ = ["KINDS", "NoGoalError", "answer"]


class NoGoalError(ValueError):
    pass


def answer_no_effect(workspace: Path, item: Mapping[str, Any], ans: Mapping[str, Any], *,
                     environ: Optional[Mapping[str, str]] = None) -> str:
    """goal: `ascender case goal` with the goal in `value:`. add-goal:
    recorded, with the two steps. close: `ascender case close` as nothing
    to do. Naming a goal and closing keep their unattended refusal."""
    from ascender.cases import edit
    ws = Path(workspace)
    cid = str(item.get("case_id") or "")
    choice = str(ans.get("choice") or "").strip()
    who = str(ans.get("who") or "").strip()
    src = str(ans.get("source") or "inbox")
    note = str(ans.get("note") or "").strip()
    said = note or f"answering inbox item {item['item_id']}"
    try:
        if choice == "goal":
            gid = str(ans.get("value") or "").strip()
            if not gid:
                raise NoGoalError("choice 'goal': name the goal in `value:`")
            edit.name_goal(ws, cid, gid, who=who, source=src, reason=said, environ=environ)
            return f"{cid}: its goal is {gid}"
        if choice == "close":
            edit.close(ws, cid, as_="nothing-to-do", reason=said, who=who, source=src,
                       environ=environ)
            return f"{cid}: closed, nothing to do"
    except edit.EditError as exc:
        raise NoGoalError(str(exc)) from None
    if choice == "add-goal":
        return (f"recorded: add the goal with `ascender objective change draft`, then name "
                f"it with `ascender case goal {cid} --goal G`")
    raise NoGoalError(f"choice {choice!r} is not one of "
                      f"{[c['choice'] for c in NO_EFFECT_CHOICES]}")


def answer_waste(workspace: Path, item: Mapping[str, Any], ans: Mapping[str, Any], *,
                 environ: Optional[Mapping[str, str]] = None) -> str:
    """yes / no: draft an objective change that sets the pool's waste key
    on / off. The draft is not the change: the owner approves it."""
    from ascender import objective, objective_change
    ws = Path(workspace)
    pool = str(item.get("pool_id") or "")
    choice = str(ans.get("choice") or "").strip()
    if choice not in ("yes", "no"):
        raise NoGoalError(f"choice {choice!r} is not one of yes, no")
    who = str(ans.get("who") or "").strip()
    state = waste_key.WASTE_ON if choice == "yes" else waste_key.WASTE_OFF
    p = ws / objective.FILE
    try:
        doc = yaml.safe_load(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise NoGoalError(f"{objective.FILE} can't be read: {exc}") from None
    pools = doc.get("pools") if isinstance(doc, Mapping) else None
    if not isinstance(pools, dict) or not isinstance(pools.get(pool), dict):
        raise NoGoalError(f"pool {pool} is not in {objective.FILE}")
    if waste_key.waste(pools[pool]) is not None:
        return f"nothing drafted: pool {pool} has a waste key already"
    at = ledger.now_text()
    pools[pool][waste_key.WASTE] = objective.waste_key(state, by=who, at=at[:10])
    fd, tmp = tempfile.mkstemp(prefix="waste-", suffix=".yaml")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            yaml.safe_dump(doc, fh, sort_keys=False, allow_unicode=True)
        dr = objective_change.draft(
            ws, file=Path(tmp), by=who, at=at,
            # Named by its question: under the day's default name, the answer
            # for a second pool would replace the first pool's draft.
            name=str(item["item_id"]),
            why=f"{who} said waste is {'a goal' if state == 'on' else 'not a goal'} for pool "
                f"{pool} (inbox item {item['item_id']})")
    except objective_change.ObjectiveChangeError as exc:
        raise NoGoalError(str(exc)) from None
    finally:
        os.unlink(tmp)
    return (f"drafted objective change {dr['name']} (waste: {state} for pool {pool}); it "
            f"changes objective.yaml after the owner's yes: `ascender objective change "
            f"approve {dr['name']} --digest {dr['code']} --who NAME --quote \"...\"`")


def answer(workspace: Path, item: Mapping[str, Any], ans: Mapping[str, Any], *,
           environ: Optional[Mapping[str, str]] = None) -> str:
    """Act on the owner's answer to a no-effect or a waste question."""
    if item.get("kind") == NO_EFFECT_KIND:
        return answer_no_effect(workspace, item, ans, environ=environ)
    if item.get("kind") == WASTE_KIND:
        return answer_waste(workspace, item, ans, environ=environ)
    raise NoGoalError(f"not a question about a finding with no goal: {item.get('kind')}")

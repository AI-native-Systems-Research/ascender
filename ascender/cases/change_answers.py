"""The owner's answers to Phase 5's change items, a traffic stop and a merge card.

`ascender changes` writes five kinds of item that name no case, or name a
case only to say a change touched it. Until now `ascender inbox apply` left
them as they were ("answered in chat, with the command it names"), and the
commands they name never marked them handled, so they stayed in the inbox
for good. This module acts on the answer, from an answer file or live
(chat, the case page), and every answer ends with a `change-answered`
event in the workspace's events. `ascender.cases.apply` marks the item
handled once this returns.

    epp-rollout     confirm-epp: `ascender pool confirm-epp` for the pool,
                    the item's day and its EPP (on a split day, `value:`
                    names the EPP; an EPP already active from an earlier
                    day is left as it is). active-active (a split): the
                    routers serve together on purpose: the pool's epp_mode
                    becomes active-active and each router active, at once,
                    as the owner's go (unattended, only under the standing
                    rule); nothing is demoted. wait: nothing now; the next
                    tick asks again if traffic still says so. say: the note.
    change-recheck  keep-open: a note on the case. close-again: `ascender
                    case close` as the case was closed before the change,
                    with the note as the reason. say: a note on the case.
    metric-change   approve (refit on older items): each pool's refit draft
                    goes into rules/fitted.yaml, keeping every rule the
                    owner changed (ascender.rules.adopt; owner, 2026-12-03);
                    `value:` names one pool. ignore / say: recorded.
                    Refused unattended (the answer waits for a session).
    pool-change     declare, retire, fix: the owner's answer is the go: the
                    matching cluster.yaml edit is made at once, with a dated
                    copy of the old file (ascender.cluster_change
                    apply_pool_change; owner, 2026-12-03). Unattended, only
                    while the standing rule covers cluster changes; else it
                    is drafted with a go card, as before. A pool in a
                    namespace no pool is in is refused unattended: it waits
                    for a session (issue #423). `declare` with
                    `value:` naming a declared pool adds the InferencePool
                    to that pool (a second router of it); a `fix` names its
                    edit in `value:`. active-active (epps-together): the
                    pool's epp_mode and its routers, as above. add
                    (router-joined): the router active from that day.
                    retire (router-left): the router retired from that day.
                    wait, not-watched, say: recorded.
                    Most never reach the owner: `ascender cluster pick-up`
                    makes the edits Ascender can tell.
    objective-change  refit: onboarding drafts each named pool's fit again,
                    and it goes into rules/fitted.yaml as for metric-change.
                    keep / say: recorded.
    baselines-update  approve: a pool's early baselines are drafted again from
                    the stored days and put in use, keeping every entry a
                    person edited (ascender.rules.baselines_update; owner,
                    2026-12-09). skip: recorded. Refused unattended.
    early-refit     refit: the draft the item names (onboarding from the stored
                    days) goes into rules/fitted.yaml, as for metric-change
                    (ascender.rules.early_refit; owner, 2026-12-09). keep:
                    recorded. Refused unattended.
    pool-onboarding adopt: the fit drafted for a pool that joined after setup
                    goes into rules/fitted.yaml, as for early-refit (issue
                    #423). later: recorded. Refused unattended.
    checks-review   all-on, pick: rules/watch-only.yaml's turned_on becomes
                    all six, or the checks `value:` lists, keeping its
                    other entries (ascender.checks_answer; issue #192).
                    keep: recorded. Refused unattended.
    traffic-stop    confirm-epp: `ascender pool confirm-epp` for the pool and
                    the item's day, with the router the owner names in
                    `value:` (or a one-word note). wait / say: recorded.
                    (owner, 2026-12-03)
    merge-offer     merge: `ascender case merge`, the finding the card names
                    into the other one, with the note as the reason (a
                    merge made since is left as it is). keep-apart:
                    recorded. (owner, 2026-12-03)

A confirm, a close and a merge keep their own unattended refusal: an unattended
`inbox apply` leaves those items answered, for an attended session.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Mapping, Optional

from ascender import ledger

KINDS = ("epp-rollout", "change-recheck", "metric-change", "pool-change", "objective-change",
         "traffic-stop", "merge-offer", "baselines-update", "early-refit", "checks-review",
         "pool-onboarding")
#: Choices that only make sense with a note saying what.
NEEDS_NOTE = ("say",)


class AnswerError(ValueError):
    pass


def _key(ws: Path, item: Mapping[str, Any]) -> Optional[list[Any]]:
    """The item's key, as `ascender changes` kept it in changes/<day>.json
    (the item's header does not hold it). None when it is not there."""
    p = Path(ws) / "changes" / f"{item.get('day')}.json"
    if not p.is_file():
        return None
    for rec in json.loads(p.read_text(encoding="utf-8")).get("inbox") or []:
        if rec.get("item_id") == item.get("item_id"):
            return list(rec.get("key") or [])
    return None


def _record(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], src: str,
            result: str) -> None:
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        "change-answered", who=ans["who"], source=src,
        cluster_id=str(item.get("cluster_id") or ""), pool_id=str(item.get("pool_id") or ""),
        case_id=item.get("case_id"),
        key=["change-answered", item["item_id"], ans.get("answer_digest")],
        snapshot_id=item.get("day"),
        detail={"item_id": item["item_id"], "kind": item.get("kind"),
                "choice": ans["choice"], "note": ans.get("note"),
                "value": ans.get("value"), "result": result,
                # A card about servers a set of pools share: what it showed
                # (the pools, the count and the pod names; issue #420).
                **({"shown": dict(item["overlap"])}
                   if isinstance(item.get("overlap"), Mapping) else {})})])


def _case_note(ws: Path, case: Mapping[str, Any], ans: Mapping[str, Any], src: str,
               text: str) -> None:
    from ascender.cases import store
    store.LocalWorkQueue(ws).add_events(case["case_id"], [ledger.make(
        "note", who=ans["who"], source=src, cluster_id=case["cluster_id"],
        pool_id=case["pool_id"], case_id=case["case_id"],
        key=["change-answered", ans["item_id"], ans.get("answer_digest")],
        detail={"text": text, "item_id": ans["item_id"], "note": ans.get("note")})])


# --------------------------------------------------------------------------- #
# Each kind
# --------------------------------------------------------------------------- #


def _epp_rollout(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], src: str,
                 environ: Optional[Mapping[str, str]]) -> str:
    choice = ans["choice"]
    if choice == "wait":
        return "waiting; the next tick asks again if traffic still says so"
    if choice == "active-active":
        return _active_active(ws, item, ans, src, environ)
    if choice != "confirm-epp":
        return f"recorded: {ans.get('note')}"
    from detectors.core import scope
    pool_id, day = str(item.get("pool_id") or ""), str(item.get("day") or "")
    key = _key(ws, item) or []
    seen = str(key[1]) if len(key) > 1 else ""
    named = [n for n in seen.split("+") if n]
    # Already active from this day or before: confirmed earlier, left as it is.
    cluster = scope.load_cluster(Path(ws) / "cluster.yaml")
    already = {e.name: e.since for e in cluster.active_epps(pool_id)
               if e.since and e.since <= day}
    epp = str(ans.get("value") or "").strip()
    if not epp:
        done = [n for n in named if n in already]
        if len(named) > 1 and len(done) == 1:
            epp = done[0]
        elif len(named) != 1:
            raise AnswerError(
                (f"traffic was split across {' + '.join(named)}" if named else
                 "the item's EPP is not known (changes/" + day + ".json does not list it)")
                + "; write `value:` with the EPP that is active now")
        else:
            epp = named[0]
    return _confirm(ws, pool_id, epp, day, already, ans, src, environ)


def _active_active(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], src: str,
                   environ: Optional[Mapping[str, str]]) -> str:
    """active-active on a split's epp-rollout item: the routers it names
    serve together on purpose. The pool's epp_mode becomes active-active and
    each of them active, at once, as the owner's go (unattended, only under
    the standing rule, as for a pool-change answer). Nothing is demoted."""
    from ascender import cluster_change, standing_rule, unattended
    from detectors.core import scope
    pool_id, day = str(item.get("pool_id") or ""), str(item.get("day") or "")
    key = _key(ws, item) or []
    named = [n for n in (str(key[1]) if len(key) > 1 else "").split("+") if n]
    want = [n.strip() for n in str(ans.get("value") or "").replace("+", ",").split(",")
            if n.strip()]
    epps = want or named
    cluster = scope.load_cluster(Path(ws) / "cluster.yaml")
    alone = unattended.is_set(environ)
    grant = standing_rule.covers(ws, standing_rule.CLUSTER_CHANGE) if alone else None
    try:
        ops = cluster_change.ops_active_active(cluster, pool_id, epps, day or None)
        why = (f"pool {pool_id}'s routers {' + '.join(epps)} serve together: active-active, "
               f"as the owner answered on {item['item_id']}")
        if alone and not (grant is not None and grant.ok):
            unattended.refuse_if_set("changing cluster.yaml", environ)
        res = cluster_change.apply_ops(ws, item, ans, ops, why, source=src, grant=grant,
                                       environ=environ)
    except cluster_change.ClusterChangeError as exc:
        if str(exc).startswith("no change"):
            return f"pool {pool_id} is already active-active with {' + '.join(epps)}; left as it is"
        raise AnswerError(f"active-active: the cluster.yaml edit could not be made: {exc}") \
            from None
    return (f"recorded (active-active); cluster.yaml changed "
            f"({'; '.join(res['explain']['lines'])}); the old file is kept as {res['backup']}")


def _confirm(ws: Path, pool_id: str, epp: str, day: str, already: Mapping[str, str],
             ans: Mapping[str, Any], src: str, environ: Optional[Mapping[str, str]]) -> str:
    """`ascender pool confirm-epp` for the pool, the item's day and `epp`,
    unless `epp` is already active from that day or before."""
    from ascender.changes import rollout
    if epp in already:
        return f"{epp} is already pool {pool_id}'s active EPP since {already[epp]}; left as it is"
    try:
        res = rollout.confirm_epp(ws, pool_id=pool_id, epp=epp, since=day, who=ans["who"],
                                  source=src, environ=environ)
    except rollout.RolloutError as exc:
        raise AnswerError(str(exc)) from None
    return (f"confirmed {epp} as pool {pool_id}'s active EPP since {day}"
            + ("" if res["changed"] else " (cluster.yaml already said so)")
            + (f"; {day} marked mixed" if res["marked_mixed"] else ""))


def _traffic_stop(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], src: str,
                  environ: Optional[Mapping[str, str]]) -> str:
    """confirm-epp: `ascender pool confirm-epp` with the router the owner
    names, in `value:` or as a one-word note. wait / say: recorded."""
    choice = ans["choice"]
    if choice == "wait":
        return "recorded: the router checks stay off for that day; a later day asks again " \
               "if they stop again"
    if choice != "confirm-epp":
        return f"recorded: {ans.get('note')}"
    from detectors.core import scope
    pool_id, day = str(item.get("pool_id") or ""), str(item.get("day") or "")
    epp = str(ans.get("value") or "").strip()
    note = str(ans.get("note") or "").strip()
    if not epp and note and len(note.split()) == 1:
        epp = note
    if not epp:
        raise AnswerError("name the router (EPP) that is the main one now: write `value:` "
                          "with its name")
    cluster = scope.load_cluster(Path(ws) / "cluster.yaml")
    if pool_id not in cluster.pool_ids():
        raise AnswerError(f"pool {pool_id!r} is not in cluster.yaml")
    already = {e.name: e.since for e in cluster.active_epps(pool_id)
               if e.since and e.since <= day}
    return _confirm(ws, pool_id, epp, day, already, ans, src, environ)


def _merge_offer(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], src: str,
                 environ: Optional[Mapping[str, str]]) -> str:
    """merge: `ascender case merge` as the card's words say (the finding it
    names goes into the other one), with the note as the reason.
    keep-apart: recorded."""
    from ascender.cases import edit, merge_offers, store
    pair = merge_offers.offer_pair(item)
    if pair is None:
        raise AnswerError("the card does not name its two findings")
    gone = str(item.get("case_id"))
    [keep] = sorted(pair - {gone})
    if ans["choice"] != "merge":
        return f"recorded: {gone} and {keep} stay two findings"
    q = store.LocalWorkQueue(ws)
    for a, b in ((gone, keep), (keep, gone)):
        if q.get(a)["links"].get("merged_into") == b:
            return f"{a} was already merged into {b}; left as it is"
    done = [c for c in (q.get(gone), q.get(keep)) if c["status"] != "open"]
    if done:
        return "nothing merged: " + "; ".join(merge_offers.done_words(c) for c in done)
    reason = str(ans.get("note") or "").strip()
    if not reason:
        raise AnswerError("merging: write `note:` with why they are one problem")
    try:
        edit.merge(ws, keep, gone, who=ans["who"], source=src, reason=reason,
                   environ=environ, answering=ans["item_id"])
    except edit.EditError as exc:
        raise AnswerError(str(exc)) from None
    return f"merged {gone} into {keep}"


def _change_recheck(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], src: str,
                    environ: Optional[Mapping[str, str]]) -> str:
    from ascender.cases import edit, store
    cid = str(item.get("case_id") or "")
    if not cid:
        raise AnswerError("the item names no finding")
    q = store.LocalWorkQueue(ws)
    case = q.get(cid)
    choice = ans["choice"]
    if choice == "close-again":
        if case["status"] != "open":
            return f"{cid} is already done; left as it is"
        reason = str(ans.get("note") or "").strip()
        if not reason:
            raise AnswerError("closing it again: write `note:` with why the change does not "
                              "touch it")
        was = next((e["detail"].get("was_closed") or {} for e in reversed(q.events(cid))
                    if e.get("kind") == "reopened"), {})
        as_ = was.get("as") if was.get("as") in edit.OWNER_CLOSE else "nothing-to-do"
        try:
            edit.close(ws, cid, as_=as_, reason=reason, who=ans["who"], source=src,
                       environ=environ)
        except edit.EditError as exc:
            raise AnswerError(str(exc)) from None
        return f"{cid} done again, as {as_}"
    if case["status"] != "open":
        _case_note(ws, case, ans, src, f"change re-check {item['item_id']}: {choice} (the "
                                       "finding was already done)")
        return f"recorded; {cid} is done, left as it is"
    if choice == "keep-open":
        _case_note(ws, case, ans, src, f"change re-check {item['item_id']}: kept in progress")
        return f"{cid} stays in progress"
    _case_note(ws, case, ans, src, f"change re-check {item['item_id']}: {ans.get('note')}")
    return f"recorded on {cid}: {ans.get('note')}"


#: The refit choices that put the drafted fit into rules/fitted.yaml
#: (`refit` on items written before 2026-12-03 meant the same).
ADOPTS = ("approve", "refit")


def _refit_pools(ws: Path, item: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    """pool -> its refit draft ({ran, folder, why}), from changes/<day>.json."""
    p = Path(ws) / "changes" / f"{item.get('day')}.json"
    if not p.is_file():
        return {}
    doc = json.loads(p.read_text(encoding="utf-8"))
    return {str(k): dict(v) for k, v in ((doc.get("refit") or {}).get("pools") or {}).items()
            if isinstance(v, Mapping)}


def _adopt(ws: Path, pool: str, folder: str, ans: Mapping[str, Any], src: str,
           environ: Optional[Mapping[str, str]]) -> str:
    from ascender.rules import adopt
    try:
        res = adopt.adopt(ws, pool=pool, folder=folder, who=ans["who"], source=src,
                          item=ans.get("item_id"), environ=environ)
    except adopt.AdoptError as exc:
        raise AnswerError(f"pool {pool}: {exc}") from None
    said = "; ".join(res["lines"])
    if not res["changed"]:
        return (f"pool {pool}: nothing to change in rules/fitted.yaml"
                + (f" ({said})" if said else " (the draft fits the same)"))
    return (f"pool {pool}: rules/fitted.yaml written from {folder}: {said}; the old file is "
            f"kept as {res['backup']}")


def _metric_change(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], src: str,
                   environ: Optional[Mapping[str, str]]) -> str:
    """approve: each pool's drafted fit goes into rules/fitted.yaml, keeping
    the owner's own choices (ascender.rules.adopt)."""
    choice = ans["choice"]
    if choice == "say":
        return f"recorded: {ans.get('note')}"
    if choice == "ignore":
        return "recorded: the current fit is kept"
    if choice not in ADOPTS:
        return f"recorded ({choice})"
    from ascender import unattended
    unattended.refuse_if_set("changing rules/fitted.yaml", environ)
    drafts = _refit_pools(ws, item)
    want = str(ans.get("value") or "").strip()
    if want:
        if want not in drafts:
            raise AnswerError(f"value {want!r}: the item's pools are {sorted(drafts) or 'none'}")
        drafts = {want: drafts[want]}
    out, skipped = [], []
    for pool, d in sorted(drafts.items()):
        if not d.get("ran") or not d.get("folder"):
            skipped.append(f"pool {pool}: no draft ({d.get('why') or 'onboarding did not run'})")
            continue
        out.append(_adopt(ws, pool, str(d["folder"]), ans, src, environ))
    if not out:
        raise AnswerError("no pool of this item has a draft fit to put in rules/fitted.yaml"
                          + (f": {'; '.join(skipped)}" if skipped else ""))
    return "; ".join(out + skipped)


def _objective_change(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], src: str,
                      environ: Optional[Mapping[str, str]]) -> str:
    """refit: onboarding drafts the pool's fit again on the item's day, and
    the draft goes into rules/fitted.yaml (ascender.rules.adopt)."""
    choice = ans["choice"]
    if choice == "say":
        return f"recorded: {ans.get('note')}"
    if choice != "refit":
        return "recorded: the current fit is kept"
    from ascender import unattended
    unattended.refuse_if_set("changing rules/fitted.yaml", environ)
    from ascender.changes import metrics
    from detectors.core import scope
    pool = str(ans.get("value") or item.get("pool_id") or "").strip()
    cluster = scope.load_cluster(Path(ws) / "cluster.yaml")
    pools = [pool] if pool and pool != "_cluster" else cluster.pool_ids()
    out = []
    for pid in pools:
        if pid not in cluster.pool_ids():
            raise AnswerError(f"pool {pid} is not in cluster.yaml")
        d = metrics.OnboardRefit()._one(Path(ws), pid, str(item.get("day")), cluster)
        if not d.get("ran"):
            out.append(f"pool {pid}: onboarding could not draft it ({d.get('why')})")
            continue
        out.append(_adopt(ws, pid, str(d["folder"]), ans, src, environ))
    return "; ".join(out)


def _early_refit(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], src: str,
                 environ: Optional[Mapping[str, str]]) -> str:
    """refit: the item's draft goes into rules/fitted.yaml, keeping the
    owner's own choices (ascender.rules.adopt)."""
    if ans["choice"] != "refit":
        return "recorded: the current fit is kept"
    from ascender import unattended
    from ascender.rules import early_refit
    unattended.refuse_if_set("changing rules/fitted.yaml", environ)
    folder = early_refit.draft_of(ws, item)
    if not folder:
        raise AnswerError(f"item {item.get('item_id')} names no draft (rules/drafts/"
                          f"early-refit-{item.get('pool_id')}.json)")
    return _adopt(ws, str(item.get("pool_id")), folder, ans, src, environ)


def _pool_onboarding(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], src: str,
                     environ: Optional[Mapping[str, str]]) -> str:
    """adopt: the fit drafted for a pool that joined after setup goes into
    rules/fitted.yaml (ascender.rules.adopt)."""
    if ans["choice"] != "adopt":
        return "recorded: the pool's checks stay off for now"
    from ascender import unattended
    from ascender.rules import early_refit
    unattended.refuse_if_set("changing rules/fitted.yaml", environ)
    folder = early_refit.draft_of(ws, item)
    if not folder:
        raise AnswerError(f"item {item.get('item_id')} names no draft (rules/drafts/"
                          f"early-refit-{item.get('pool_id')}.json)")
    return _adopt(ws, str(item.get("pool_id")), folder, ans, src, environ)


#: The pool-change choices that edit cluster.yaml (active-active on an
#: epps-together item, add on router-joined, retire on router-left too).
DRAFTS_EDIT = ("declare", "retire", "fix", "active-active", "add")


def _pool_change(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], src: str,
                 environ: Optional[Mapping[str, str]]) -> str:
    """declare, retire, fix: the owner's answer is their go (owner,
    2026-12-03), so the edit is drafted and made at once, with a dated copy
    of the old file. In an unattended run (an answer file), the edit is made
    when the standing rule covers cluster changes; otherwise it is drafted
    with its go card, as before. A pool in a namespace no pool is in is
    refused unattended: it waits for a session (issue #423). The other
    choices are recorded."""
    choice = ans["choice"]
    if choice == "say":
        return f"recorded: {ans.get('note')}"
    if choice not in DRAFTS_EDIT:
        return f"recorded ({choice}); nothing was changed"
    from ascender import cluster_change, standing_rule, unattended
    alone = unattended.is_set(environ)
    grant = standing_rule.covers(ws, standing_rule.CLUSTER_CHANGE) if alone else None
    if alone:
        # A pool in a namespace no pool is in waits for the owner's own yes
        # in a session, also under the standing rule (issue #423).
        try:
            ops, _why = cluster_change.ops_for_pool_change(ws, item, choice, ans.get("value"))
        except cluster_change.ClusterChangeError:
            ops = []
        added = cluster_change.ops_add_namespace(ws, ops)
        if added:
            unattended.refuse_if_set(f"adding namespace {', '.join(added)} to cluster.yaml",
                                     environ)
    try:
        if not alone or (grant is not None and grant.ok):
            res = cluster_change.apply_pool_change(ws, item, ans, source=src, grant=grant,
                                                   environ=environ)
            return (f"recorded ({choice}); cluster.yaml changed "
                    f"({'; '.join(res['explain']['lines'])}); the old file is kept as "
                    f"{res['backup']}")
        res = cluster_change.draft_for_pool_change(ws, item, ans)
    except cluster_change.ClusterChangeError as exc:
        if str(exc).startswith("no change"):
            return f"recorded ({choice}); nothing to change: cluster.yaml already says so"
        raise AnswerError(f"{choice}: the cluster.yaml edit could not be made: {exc}") from None
    return (f"recorded ({choice}); drafted cluster change {res['name']} "
            f"({'; '.join(res['explain']['lines'])}). Its go card is {res['item']} (short code "
            f"{res['code']}); cluster.yaml is not changed until you give your go there"
            + (f" (the standing rule does not cover it: {grant.why})"
               if grant is not None and not grant.ok else ""))


# --------------------------------------------------------------------------- #
# The one entry
# --------------------------------------------------------------------------- #


def act(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], *,
        environ: Optional[Mapping[str, str]] = None) -> str:
    """Act on the owner's answer to one change item. Returns what happened;
    raises AnswerError (or the unattended refusal) when nothing may be done,
    and then nothing is recorded."""
    ws = Path(ws)
    kind = item.get("kind")
    if kind not in KINDS:
        raise AnswerError(f"not a change item: {kind}")
    src = str(ans.get("source") or "inbox")
    choice = str(ans.get("choice") or "").strip()
    allowed = [str(c) for c in item.get("choices") or []]
    if choice not in allowed:
        raise AnswerError(f"choice {choice!r} is not one of {allowed}")
    if choice in NEEDS_NOTE and not str(ans.get("note") or "").strip():
        raise AnswerError(f"choice {choice!r}: write `note:` with what")
    ans = dict(ans, choice=choice, item_id=item["item_id"])
    if kind == "epp-rollout":
        result = _epp_rollout(ws, item, ans, src, environ)
    elif kind == "change-recheck":
        result = _change_recheck(ws, item, ans, src, environ)
    elif kind == "metric-change":
        result = _metric_change(ws, item, ans, src, environ)
    elif kind == "objective-change":
        result = _objective_change(ws, item, ans, src, environ)
    elif kind == "traffic-stop":
        result = _traffic_stop(ws, item, ans, src, environ)
    elif kind == "merge-offer":
        result = _merge_offer(ws, item, ans, src, environ)
    elif kind == "early-refit":
        result = _early_refit(ws, item, ans, src, environ)
    elif kind == "pool-onboarding":
        result = _pool_onboarding(ws, item, ans, src, environ)
    elif kind == "checks-review":
        from ascender import checks_answer
        try:
            result = checks_answer.answer(ws, item, ans, src, environ)
        except checks_answer.ChecksError as exc:
            raise AnswerError(str(exc)) from None
    elif kind == "baselines-update":
        from ascender.rules import baselines_update
        try:
            result = baselines_update.answer(ws, item, ans, src, environ)
        except ValueError as exc:
            raise AnswerError(str(exc)) from None
    else:
        result = _pool_change(ws, item, ans, src, environ)
    _record(ws, item, ans, src, result)
    return result


# --------------------------------------------------------------------------- #
# Ascender's suggestion on a change re-check (issue #148)
# --------------------------------------------------------------------------- #

#: The choices Ascender may suggest on a `change-recheck` item. `say` is
#: "something else", so it is no suggestion.
RECHECK_SUGGESTS = ("keep-open", "close-again")
RECHECK_KIND = "change-recheck"
#: Where the suggestion is kept on the finding (case.json).
RECHECK_FIELD = "recheck_recommendation"
EVIDENCE_MAX = 12


def _open_recheck(ws: Path, case_id: str) -> Optional[dict[str, Any]]:
    """The newest open `change-recheck` item about this finding, or None."""
    from ascender import inbox
    rows = [it for it in inbox.items(ws) if it.get("kind") == RECHECK_KIND
            and it.get("case_id") == case_id and inbox.status(ws, it) == "open"]
    rows.sort(key=lambda it: (str(it.get("day")), str(it["item_id"])))
    return rows[-1] if rows else None


def recommend_recheck(ws: Path, case_id: str, choice: str, *, because: str, by: str,
                      evidence: Any = (), at: Optional[str] = None) -> dict[str, Any]:
    """Save Ascender's suggestion on the open change re-check of a finding
    a change reopened, as a choice, not only a sentence (issue #148; as
    `ascender case stale-recommend` does for a paused finding):

        ascender case recheck-recommend <case> --choice keep-open|close-again
                                        --because <why> [--evidence FILE ...]

    It is a `recheck-recommended` event (source `agent`) and the finding's
    `recheck_recommendation` (the choice, why, the evidence, who, when and
    the item it is for). The map and the page show it beside the question.
    It chooses nothing: the owner still answers the item. `because` is the
    reason a close-again would give. May run unattended. Returns {state,
    case, item_id}."""
    from ascender.cases import stages, store
    if choice not in RECHECK_SUGGESTS:
        raise stages.StageError(f"choice is one of {', '.join(RECHECK_SUGGESTS)}")
    because = " ".join(str(because or "").split())
    if not because:
        raise stages.StageError("say why (--because): what you looked at, and what it showed")
    ws = Path(ws)
    ev_files = []
    for e in list(evidence or ())[:EVIDENCE_MAX]:
        rel = str(e).strip()
        p = (ws / rel).resolve()
        if not rel or not p.is_file() or ws.resolve() not in p.parents:
            raise stages.StageError(f"--evidence {rel!r} is not a file in the workspace")
        ev_files.append(p.relative_to(ws.resolve()).as_posix())
    q = store.LocalWorkQueue(ws)
    case = q.get(case_id)
    if case["status"] != "open":
        raise stages.StageError(f"finding {case_id} is done ({store.ended_words(case)})")
    item = _open_recheck(ws, case_id)
    if item is None:
        raise stages.StageError(f"no change re-check about finding {case_id} waits on the "
                                "owner")
    offered = [str(c) for c in item.get("choices") or []]
    if choice not in offered:
        raise stages.StageError(f"item {item['item_id']} does not offer {choice} (it offers "
                                f"{', '.join(offered) or 'nothing'})")
    at = at or ledger.now_text()
    rec = {"choice": choice, "because": because, "evidence": ev_files, "by": by, "at": at,
           "item_id": item["item_id"]}
    case[RECHECK_FIELD] = rec
    q.save(case)
    q.add_events(case_id, [stages._ev(
        "recheck-recommended", case, who=by, source="agent", at=at,
        key=["recheck-recommended", item["item_id"], choice, because],
        detail=dict(rec))])
    return {"state": "recommended", "case": q.get(case_id), "item_id": item["item_id"]}

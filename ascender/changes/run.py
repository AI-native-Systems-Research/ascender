"""One snapshot day through the change signals: `changes/<day>.json` and the
inbox items it raises.

For each part (config, versions, metric names, pools) the day is compared
with the last earlier day that holds that part. No earlier day: "first
collected; nothing to compare with". Not held today: "not known", with
why. Never "unchanged".

Then:

- every change becomes a **change signal**, shaped like a Phase 3 signal
  (fingerprint, key, evidence) with `source: change`. It is only for
  watching: it opens no case. Two are listed but make no signal, so they
  touch no finding: a change to a configmap no workload uses (such as
  Kubernetes' own `kube-root-ca.crt`), and a version no earlier day
  recorded ("first-seen": a new pool, or one the capture missed).
- config and version changes **re-check** closed "nothing to do" and
  "can't tell" cases they touch (recheck.py). A change that names
  something the case depends on starts a **watch** (watch.py); a weaker
  touch only leaves a note on the case. The watch **reopens** the case
  only when its own flags show up or get worse after the change (or it
  has none, or none could be read): a "reopened" event (source `change`)
  and an inbox item saying what moved. Otherwise it ends quietly. This
  works unattended too; it launches nothing (the owner, 2026-12-02,
  replacing decision Q7's reopen on any touch).
- a metric name that went or came, or a new llm-d or vLLM image, re-runs
  metric discovery and rule fitting for each pool it names (Phase 8's
  onboarding, through the refit seam in metrics.py) as a draft under
  rules/drafts/, with an inbox item. rules/fitted.yaml is never written.
- an edit to objective.yaml puts a rule-fitting review in the inbox
  (objective_watch.py; kept apart from the day file).
- pools appearing or going, and a new active EPP, each raise an inbox item
  asking whether to declare, retire or fix a pool in cluster.yaml, or to
  confirm the EPP with `ascender pool confirm-epp`. Nothing here edits
  cluster.yaml: `ascender cluster pick-up` (ascender/cluster_pickup.py) runs
  next and, under the owner's standing rule, makes the edits it can tell
  and marks those items handled (owner, 2026-12-03).

The tick runs this for each day it goes through, after triage (Q8).

Each inbox item is also kept, whole, under `inbox` in the day's file, with
where it was written.

The day's file holds no clock time: the same snapshots always give the
same file. Safe to run twice.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

from ascender import inbox, ledger, routers, signals as sigmod
from ascender import windows as wr
from ascender.changes import (diff, metrics, objective_watch, placed, pools as poolmod,
                              recheck, rollout, stale, watch)
from ascender.cases import store
from ascender.seams import work_queue
from detectors.core import files, scope

SCHEMA = "changes/1"
CHANGES_DIR = "changes"
KINDS = ("change-recheck", "staleness", "metric-change", "pool-change", "epp-rollout",
         "objective-change")
FIRST = "first collected; nothing to compare with"
COMPARED = "compared"
NOT_YET = [
]


def path_for(ws: Path, day: str) -> Path:
    return Path(ws) / CHANGES_DIR / f"{day}.json"


def snapshot_days(ws: Path) -> list[str]:
    d = Path(ws) / "snapshots"
    return sorted(p.parent.name for p in d.glob("*/snapshot.json")
                  if p.parent.name[:1].isdigit()) if d.is_dir() else []


# --------------------------------------------------------------------------- #
# Change signals
# --------------------------------------------------------------------------- #


def change_signal(*, change: str, entry: str, component: str, pool: str, cluster_id: str,
                  day: str, level: str, title: str, evidence: list[dict[str, str]],
                  **extra: Any) -> dict[str, Any]:
    key = {"source": "change", "change": change, "entry": entry, "component": component,
           "pool": pool, "cluster": cluster_id}
    sig = {"fingerprint": sigmod.fingerprint(key), "key": key, "key_text": sigmod.key_text(key)
           + f" change={change}", "source": "change", "pool_id": pool, "cluster_id": cluster_id,
           "snapshot_id": day, "what": entry, "title": title, "level": level,
           "watch_only": True,
           "watch_why": "a change flag re-checks done findings and asks the owner; it opens "
                        "no finding", "evidence": evidence}
    sig.update(extra)
    return sig


def _config_signals(d: Mapping[str, Any], *, day: str, was: Optional[str], cid: str
                    ) -> list[dict[str, Any]]:
    out = []
    ev = [{"file": f"snapshots/{day}/cluster-config", "at": "compared with "
           + f"snapshots/{was}/cluster-config"}]
    for ch in d.get("changes") or []:
        if ch.get("no_user"):
            continue        # no workload uses it, so no finding depends on it
        n = len(ch.get("fields") or [])
        title = (f"{ch['type']} {ch['name']} ({ch['component']}) {ch['kind']}"
                 + (f": {n} field(s)" if n else ""))
        for pid in ch["pools"]:
            out.append(change_signal(
                change="config", entry=ch["object"], component=ch["component"], pool=pid,
                cluster_id=cid, day=day, level=ch["kind"], title=title, evidence=ev,
                pools=[pid], pool_told=ch.get("pool_told"),
                fields=[f.get("path") for f in ch.get("fields") or []],
                changed=_changed_text(ch.get("fields") or []),
                lines_left_out=sum(int(f.get("lines_left_out") or 0)
                                   for f in ch.get("fields") or [])))
    return out


def _changed_text(fields: Iterable[Mapping[str, Any]]) -> list[str]:
    """Each changed line or value, as text, for the "touches" rule."""
    out: list[str] = []
    for f in fields:
        out += [str(x) for x in (f.get("lines_removed") or []) + (f.get("lines_added") or [])]
        for k in ("was", "now"):
            if k in f and not isinstance(f[k], (dict, list)):
                out.append(str(f[k]))
    return out


def _version_signals(d: Mapping[str, Any], *, day: str, was: Optional[str], cid: str,
                     cluster: scope.Cluster) -> list[dict[str, Any]]:
    out = []
    for ch in d.get("changes") or []:
        ev = [{"file": f"snapshots/{day}/versions.json", "at": "compared with snapshots/"
               f"{ch.get('was_day') or was}/versions.json"}]
        pools = [ch["pool"]] if ch.get("pool") else cluster.pool_ids()
        for pid in pools:
            out.append(change_signal(
                change="version", entry=ch["object"], component=str(ch.get("component")),
                pool=pid, cluster_id=cid, day=day, level=ch["kind"],
                title=f"{ch.get('component')} {ch.get('container') or ''} image {ch['kind']}"
                .replace("  ", " "), evidence=ev, pools=[pid], code=ch.get("code"),
                was=ch.get("was"), now=ch.get("now")))
    return out


# --------------------------------------------------------------------------- #
# Inbox items
# --------------------------------------------------------------------------- #


def _item(*, kind: str, key: Any, title: str, body: str, choices: list[dict[str, str]],
          cluster_id: str, pool_id: str, case_id: Optional[str] = None,
          refs: Iterable[str] = (), value_hint: Optional[str] = None,
          header: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    out = {"kind": kind, "key": key, "title": title, "body": body, "choices": choices,
           "cluster_id": cluster_id, "pool_id": pool_id, "case_id": case_id,
           "refs": list(refs)}
    if value_hint:
        out["value_hint"] = value_hint
    if header:
        out["header"] = dict(header)
    return out


def _raise(ws: Path, day: str, item: Mapping[str, Any], at: Optional[str]) -> dict[str, Any]:
    iid = inbox.item_id(day, item["kind"], item["key"])
    rec = dict(item, item_id=iid)
    path, _ = inbox.write_item(ws, day=day, kind=item["kind"], key=item["key"],
                               title=item["title"], body=item["body"], choices=item["choices"],
                               cluster_id=item["cluster_id"], pool_id=item["pool_id"],
                               case_id=item.get("case_id"), refs=item.get("refs") or (),
                               created_by="ascender changes", at=at,
                               value_hint=item.get("value_hint"),
                               header=item.get("header"))
    rec.pop("header", None)
    rec["status"] = "in inbox"
    rec["path"] = Path(path).relative_to(Path(ws)).as_posix()
    return rec


def _watch_lines(r: Mapping[str, Any], day: str) -> tuple[str, list[str]]:
    """(title, the lines that say why) for a reopen by the watch."""
    w = r["watch"]
    days = sorted({str(c.get("day")) for c in r["changes"] if c.get("day")}) or [day]
    when = days[0] if len(days) == 1 else f"{days[0]} to {days[-1]}"
    lines = [f"This finding was done, as **{r['closed_as']}**: "
             f"{r.get('closed_reason') or 'no reason given'}.", "",
             f"Its evidence goes up to {r.get('evidence_day') or 'an unknown day'}. On {when} "
             "these changes named something it depends on:", ""]
    lines += [f"- {c.get('title')} (`{c['fingerprint']}`, {c.get('day') or day}): {c['why']}"
              for c in r["changes"]]
    lines.append("")
    if w["state"] == watch.MOVED:
        title = f"Reopened: its flags moved after a change on {when}"
        lines += [f"After the change, its own flags moved (compared with "
                  f"{w.get('before_day') or 'no day'}, the last day before it):", ""]
        lines += [f"- {x}" for x in watch.moved_lines(w)]
    elif w["state"] == watch.NO_FLAGS:
        title = f"Reopened: a change on {when} named something it depends on"
        lines += ["It has no flags to watch, so whether the change moved anything can't be "
                  "told from the numbers."]
    else:
        title = f"Reopened: its flags could not be read after a change on {when}"
        lines += [f"Ascender watched it up to {w.get('until')}, but could not read its flags "
                  "on any day after the change, so it can't tell whether anything moved."]
    return title, lines


def _recheck_item(r: Mapping[str, Any], day: str) -> dict[str, Any]:
    if r.get("watch"):
        title, lines = _watch_lines(r, day)
        return _recheck_doc(r, day, title, lines)
    lines = [f"This finding was done, as **{r['closed_as']}**: "
             f"{r.get('closed_reason') or 'no reason given'}.", "",
             f"Its evidence goes up to {r.get('evidence_day') or 'an unknown day'}. On {day} "
             "these changes were seen, and they may touch it:", ""]
    lines += [f"- {c.get('title')} (`{c['fingerprint']}`): {c['why']}" for c in r["changes"]]
    return _recheck_doc(r, day, f"Reopened: a change on {day} may touch it", lines)


def _recheck_doc(r: Mapping[str, Any], day: str, title: str, lines: list[str]
                 ) -> dict[str, Any]:
    lines = list(lines)
    conds = sorted(r.get("conditions") or {})
    lines += ["", ("Its conditions (written at Verdict): " + ", ".join(f"`{c}`" for c in conds)
                   + ". \"Touches\" means: same pool, after the finding's evidence, and a "
                   "setting, version or component those conditions name.") if conds else
              ("It has no recorded conditions, so \"touches\" means: same pool, after the "
               "finding's evidence, and a component the finding's flags name."),
              "See changes/" + day + ".json for each change.",
              "", "So the loop reopened the finding (a \"reopened\" event, source `change`). "
              "It launched nothing."]
    return _item(kind="change-recheck", key=[r["case_id"]], title=title,
                 body="\n".join(lines),
                 choices=[{"choice": "keep-open", "means": "look again: leave it in progress"},
                          {"choice": "close-again", "means": "the change does not touch it: "
                           f"run `ascender case close {r['case_id']} --as {r['closed_as']} "
                           "--who <you> --reason \"...\"`"},
                          {"choice": "say", "means": "something else; write it in note"}],
                 cluster_id=r.get("cluster_id") or "", pool_id=r["pool_id"],
                 case_id=r["case_id"], refs=[f"changes/{day}.json",
                                             f"cases/{r['case_id']}/case.json"])


_POOL_CHOICES = {
    "possible-new-pool": [
        ("declare", "watch it: add it to cluster.yaml. Give `value:` a declared pool's ID to add "
                    "the InferencePool to that pool, or a new ID to name a new pool; with no "
                    "value it is named after the InferencePool (a new namespace widens the "
                    "daily reads, so it is your go, A6, A7)"),
        ("not-watched", "leave it out; it is not asked about again unless it changes")],
    "unmapped-epp": [("fix", "say which pool it serves in cluster.yaml"),
                     ("not-watched", "leave it out")],
    "epp-reports-other": [("fix", "fix the EPP's pool or role, or the pool's inference_pool, "
                                  "in cluster.yaml"),
                          ("wait", "look again on the next tick")],
    # No `declare`: a server label says nothing about which pool, namespace
    # and InferencePool to add (the body says how to draft a new pool).
    "server-in-no-pool": [("fix", "they are one pool's servers: set its server label; give "
                                  "`value: server_label <POOL>=<label>=<value>`"),
                          ("wait", "look again on the next tick")],
    "server-in-two-pools": [("fix", "make the pools' server labels differ: give "
                                    "`value: server_label POOL=LABEL=VALUE` for one of them"),
                            ("wait", "look again on the next tick")],
    # A server two pools' endpoint lists both name: the InferencePools' pod
    # selectors overlap, which cluster.yaml cannot fix (kept for the cards
    # written one per pod before issue #420).
    "server-in-two-pools/lists": [
        ("wait", "the two InferencePools' pod selectors overlap; fix that in the cluster. This "
                 "card closes by itself on the first day the server is in one pool's list")],
    # Servers a set of pools' endpoint lists all name, one card per set
    # (issue #420). Neither choice edits anything.
    "server-in-two-pools/set": [
        ("wait", "Ascender stops asking about these pools while the overlap lasts, and the "
                 "daily view still shows it. This card closes by itself on the first day no "
                 "server is in all of their endpoint lists")],
    # One of the two is a provisional pool (a new InferencePool not in
    # cluster.yaml): adding it to the other pool settles it, on its own
    # possible-new-pool card or with a draft, not on this card.
    "server-in-two-pools/provisional": [
        ("wait", "add the new InferencePool to the pool it belongs to (its possible-new-pool "
                 "card's `declare` with `value:` that pool, or `ascender cluster change "
                 "draft --why TEXT --by NAME --add-inference-pool POOL=IP`), or fix the pod selectors in the cluster. This card closes by itself "
                 "on the first day the server is in one pool's list")],
    "servers-undeclared-ns": [
        ("declare", "watch it: add its pool to cluster.yaml. Give `value:` a new ID to name "
                    "the pool; with no value it is named after the namespace (this widens the "
                    "daily reads, so it is your go, A6, A7)"),
        ("not-watched", "leave it out; it is not asked about again, also when its servers go "
                        "and come back")],
    "pool-no-servers": [("retire", "the pool is gone: retire it (and its EPPs) in "
                                   "cluster.yaml"),
                        ("fix", "its servers carry another label: give "
                                "`value: server_label POOL=LABEL=VALUE`"),
                        ("wait", "look again; this card closes by itself when servers come "
                                 "back")],
    "epps-together": [("active-active", "these routers serve together on purpose: set the "
                                        "pool's epp_mode to active-active and make each of "
                                        "them active in cluster.yaml"),
                      ("wait", "not yet; look again on the next tick")],
    "router-joined": [("add", "it is one of the pool's routers now: make it active in "
                              "cluster.yaml from that day (nothing is demoted)"),
                      ("wait", "look again on the next tick")],
    "router-left": [("retire", "it is gone: make it retired in cluster.yaml from that day"),
                    ("wait", "look again on the next tick; Ascender retires it by itself "
                             "after 3 stored days with no traffic")],
}

#: The pool-change choices that make their cluster.yaml edit at once
#: (ascender.cases.change_answers, ascender.cluster_change).
EDIT_CHOICES = ("declare", "retire", "fix", "active-active", "add")

#: What each router item says beside the change, in plain words.
_ROUTER_WORDS = {
    "epps-together": "Several routers serving at once on purpose is called active-active. "
                     "With `epp_mode: active-active`, Ascender measures every router of the "
                     "pool each day with no 90% rule, and a day they share the traffic is not "
                     "mixed and asks nothing. `ascender pool routers --pool {pool} --day {day}` "
                     "shows the routers' shares hour by hour.",
    "router-joined": "In an active-active pool, a new router is added, not swapped in: no "
                     "other router is demoted. It was measured that day already.",
    "router-left": "A router of an active-active pool that stops carrying traffic may be a "
                   "failover. Whether it went cleanly (gaps, errors, recovery) is judged by "
                   "the router check (backlog item 2), on the pool's findings, not here. "
                   "Ascender does not offer confirm-epp for it.",
}


def _pool_item(t: Mapping[str, Any], day: str, cid: str) -> dict[str, Any]:
    kind = t["kind"]
    first = ("\n\nThis is the first day with this data, so it may have been there before."
             if t.get("first_seen") else "")
    if kind in ("active-epp-changed", "epps-split"):
        pid = t["pool_id"]
        epp = t.get("epp") or "+".join(t.get("epps") or [])
        body = (f"Pool `{pid}`: {t['message']}.\n\nShares by EPP: "
                f"{json.dumps(t.get('shares') or {}, sort_keys=True)}\n\nTo confirm:\n\n"
                + "\n".join(f"- {x}" for x in t.get("to_confirm") or ["(nothing listed)"])
                + first)
        cmd = (f"`ascender pool confirm-epp --pool {pid} --epp {t.get('epp') or '<EPP>'} "
               f"--since {day} --who <you>`")
        what = ("a new active EPP" if kind == "active-epp-changed"
                else "traffic split across EPPs")
        choices = [{"choice": "confirm-epp", "means": f"it is the pool's active EPP "
                    f"now: run {cmd}. cluster.yaml records the date and the day is "
                    "marked mixed"}]
        if kind == "epps-split":
            body += ("\n\nOn a pool with one router serving, a split is often a takeover: the "
                     "new router took over part way through the day. If these routers serve "
                     "together on purpose, answer `active-active`. Ascender also proposes "
                     "it by itself once they serve together 3 stored days in a row "
                     f"(`ascender pool routers --pool {pid} --day {day}`).")
            choices.append({"choice": "active-active", "means": "these routers serve together "
                            "on purpose: set the pool's epp_mode to active-active and make each "
                            "of them active in cluster.yaml (nothing is demoted)"})
        choices += [{"choice": "wait", "means": "not yet; look again on the next tick"},
                    {"choice": "say", "means": "something else; write it in note"}]
        return _item(kind="epp-rollout", key=[pid, epp], title=f"Pool {pid}: {what} on {day}",
                     body=body, cluster_id=cid, pool_id=pid, choices=choices,
                     refs=[f"snapshots/{day}/verdict/summary.json", f"changes/{day}.json"])
    if poolmod.by_lists(t):
        return _overlap_item(t, day, cid)
    table = kind
    if kind == "server-in-two-pools" and t.get("from") == "endpoint_lists":
        table = f"{kind}/provisional" if t.get("provisional") else f"{kind}/lists"
    choices = [{"choice": c, "means": m} for c, m in _POOL_CHOICES[table]]
    choices.append({"choice": "say", "means": "something else; write it in note"})
    extra = _ROUTER_WORDS.get(kind)
    extra = ("\n\n" + extra.format(pool=t["pool_id"], day=day)) if extra else ""
    clears = _clears(t)
    if clears:
        extra += ("\n\nAscender looks at this again on each new day and closes this card by "
                  f"itself, saying why, once {clears}.")
    if kind == "server-in-no-pool":
        extra += ("\nTo watch them as a pool of their own, draft it with "
                  "`ascender cluster change draft --add-pool ID=NAMESPACE`.")
    edits = [c for c, _m in _POOL_CHOICES[table] if c in EDIT_CHOICES]
    for pv in t.get("provisional") or []:
        others = [p for p in t.get("pools") or [] if p != pv.get("pool")]
        extra += (f"\n\nInferencePool {pv.get('inference_pool')} is watched as provisional "
                  f"pool {pv.get('pool')} (not in cluster.yaml). If it is another router of pool "
                  f"{', '.join(others)}, adding it to that pool in cluster.yaml settles this: "
                  "answer its possible-new-pool card with `declare` and `value:` the pool, or "
                  "draft it with `ascender cluster change draft --add-inference-pool "
                  f"POOL={pv.get('inference_pool')}`.")
    tail = ("While your standing rule covers cluster changes, Ascender puts the ones it can "
            "tell into cluster.yaml by itself (`ascender cluster pick-up`, run first after the "
            "tick) and this item never waits on you. If it does, Ascender could not tell the "
            "edit: " + ", ".join(f"`{c}`" for c in edits)
            + " makes it at once, with a dated copy of the old file." if edits else
            ("Ascender never edits cluster.yaml for this card." if t.get("provisional") else
             "Nothing in cluster.yaml can settle this, so Ascender never edits it for this card."))
    if kind == "servers-undeclared-ns":
        tail = ("Ascender never adds this pool by itself, also while your standing rule covers "
                "cluster changes: it asks you first (issue #423). `declare` makes the edit at "
                "once, with a dated copy of the old file; an answer a scheduled run reads waits "
                "for a session with you. " + new_namespace_words(str(t.get("namespace") or "")))
    elif kind == "possible-new-pool":
        tail += (f" If namespace {t.get('namespace')} holds no pool yet, Ascender never adds it "
                 "by itself: it asks you first (issue #423), and an answer a scheduled run "
                 "reads waits for a session with you. "
                 + new_namespace_words(str(t.get("namespace") or "")))
    return _item(kind="pool-change", key=[t["kind"], *t["key"]],
                 title=f"{kind.replace('-', ' ')}: {' '.join(str(x) for x in t['key'])} ({day})",
                 body=f"{t['message']}{first}{extra}\n\n{tail}",
                 choices=choices, cluster_id=cid, pool_id=t["pool_id"],
                 refs=[f"snapshots/{day}/verdict/summary.json", f"changes/{day}.json"],
                 value_hint=_value_hint(t, table))


def new_namespace_words(ns: str) -> str:
    """What a yes to a pool in a namespace no pool is in widens, for its
    card (issue #423): the new daily reads, and the days it misses."""
    from ascender import namespace_reads
    from ascender.collect import kube
    return (f"Watching namespace {ns} widens the daily reads (A6, A7). From the next run: "
            f"{namespace_reads.PROM_READS}; and, when kubectl is set up, "
            + namespace_reads.KUBE_READS.format(types=", ".join(kube.RESOURCE_TYPES))
            + ". Days before your yes are not recorded for the pool.")


def _overlap_item(t: Mapping[str, Any], day: str, cid: str, *,
                  first: Optional[Mapping[str, Any]] = None,
                  counted_on: Optional[str] = None) -> dict[str, Any]:
    """The one card for servers a set of pools' endpoint lists all name
    (issue #420): its pods are evidence. `day`: the day it was first seen;
    `first`: that day's thing, when `t` is a later day's (`counted_on`)."""
    ns, pools = str(t.get("namespace") or ""), [str(p) for p in t.get("pools") or []]
    pods = [str(p) for p in t.get("pods") or []]
    first = first or t
    n0 = int(first.get("servers") or len(first.get("pods") or []))
    on = counted_on or day
    lines = [f"{poolmod.overlap_message(ns, pools, pods)} (on {on})."]
    if on != day:
        lines.append(f"When first seen, on {day}: {n0} server{'s' if n0 != 1 else ''}.")
    if t.get("first_seen"):
        lines.append("This is the first day with this data, so it may have been there before.")
    lines += ["", "One card for the whole set: the pods are listed as evidence. The card stays "
              "the same while the overlap lasts, also when a rollout gives the pods new names."]
    lines += ["", "The InferencePools' pod selectors overlap, so the same servers are checked "
              "for each of these pools, and one problem may show up as a finding of each."]
    ips = t.get("inference_pools") or {}
    keep, *rest = pools
    add = [f"--add-inference-pool {keep}={ip}" for p in rest for ip in ips.get(p) or ["<IP>"]]
    lines += ["", f"Merging helps only when pools {poolmod._and(pools)} are really one pool "
              "behind several routers. Then declare their InferencePools under one pool, and "
              "retire the others: `ascender cluster change draft --why TEXT --by NAME "
              + " ".join(add + [f"--retire-pool {p}" for p in rest])
              + "`, and give your go on its card. If they are different pools, fix the pod "
              "selectors in the cluster."]
    for pv in t.get("provisional") or []:
        others = [p for p in pools if p != pv.get("pool")]
        lines += ["", f"InferencePool {pv.get('inference_pool')} is watched as provisional "
                  f"pool {pv.get('pool')} (not in cluster.yaml). If it is another router of pool "
                  f"{poolmod._and(others)}, adding it to that pool in cluster.yaml settles this: "
                  "answer its possible-new-pool card with `declare` and `value:` the pool, or "
                  "draft it with `ascender cluster change draft --add-inference-pool "
                  f"POOL={pv.get('inference_pool')}`."]
    lines += ["", "Ascender looks at this again on each new day whose endpoint lists were usable "
              "for each of these pools. It updates the count here, and closes this card by "
              "itself, saying why, once no server is in all of their lists. A day whose lists "
              "could not be read changes nothing.", "",
              "Ascender never edits cluster.yaml for this card: `wait` and `say` only record "
              "your answer."]
    choices = [{"choice": c, "means": m} for c, m in _POOL_CHOICES["server-in-two-pools/set"]]
    choices.append({"choice": "say", "means": "something else; write it in note"})
    shown = pods[:poolmod.SHOWN_PODS]
    header = {"overlap": {"namespace": ns, "pools": pools, "servers": len(pods),
                          "pods": pods, "shown": shown, "more": len(pods) - len(shown),
                          "counted_on": on, "first_day": day, "first_servers": n0}}
    return _item(kind="pool-change", key=[t["kind"], *t["key"]],
                 title=f"servers in two pools: {ns}, shared by pools {poolmod._and(pools)} "
                       f"({day})",
                 body="\n".join(lines), choices=choices, cluster_id=cid, pool_id=t["pool_id"],
                 refs=[f"snapshots/{on}/verdict/summary.json", f"changes/{day}.json"],
                 header=header)


def _overlap_cards(ws: Path, day: str, pnow: Mapping[str, Any], new: list[dict[str, Any]],
                   cid: str, at: Optional[str]) -> list[dict[str, Any]]:
    """For each set of pools whose endpoint lists share servers on `day`
    and is not new: bring its open card's count up to `day` (an answered
    card is never written again, and an older day never changes a newer
    count). Returns the sets to raise a card for today: one with no card of
    an earlier day while an older card for one of its pods waits (cards
    were one per pod before issue #420)."""
    kept = poolmod.kept_sets(ws)
    want = [t for t in (pnow.get("things") or {}).values()
            if poolmod.by_lists(t) and not poolmod.kept(t, kept)
            and not any(n.get("kind") == t["kind"] and n.get("key") == t["key"] for n in new)]
    if not want:
        return []
    cards = placed.pool_cards(ws)
    done = inbox.handled(ws)
    raise_now = []
    for t in sorted(want, key=lambda x: list(x["key"])):
        it = placed.card_of(cards, t["kind"], t["key"], before=day)
        if it is None:
            ns = str(t.get("namespace") or "")
            if any(str(x.get("namespace") or "") == ns and x.get("pod") in (t.get("pods") or [])
                   and x.get("kind") == t["kind"] and x.get("from") == "endpoint_lists"
                   and not poolmod.by_lists(x) and str(o.get("day")) < day
                   and (o.get("state") == "open" or str((done.get(str(o["item_id"])) or {})
                                                        .get("result") or "")
                        .startswith("replaced by"))
                   for o, x in cards):
                raise_now.append(dict(t, replaces_pod_cards=True))
            continue
        if it.get("state") != "open":
            continue
        ov = it.get("overlap") if isinstance(it.get("overlap"), Mapping) else {}
        if str(ov.get("counted_on") or it.get("day")) >= day:
            continue
        first = next((x for o, x in cards if o["item_id"] == it["item_id"]), t)
        rec = _overlap_item(t, str(it["day"]), cid, first=first, counted_on=day)
        inbox.write_item(ws, day=str(it["day"]), kind=rec["kind"], key=rec["key"],
                         title=rec["title"], body=rec["body"], choices=rec["choices"],
                         cluster_id=rec["cluster_id"], pool_id=rec["pool_id"],
                         refs=rec["refs"], created_by="ascender changes", at=at,
                         header=rec["header"], replace=True)
    return raise_now


def _quiet_kept(ws: Path, new: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Servers a set of pools' endpoint lists all name, for a set the owner
    said at setup to keep as separate pools (issue #421): quiet, so no card
    asks again. The day's view still shows its one line."""
    sets = poolmod.kept_sets(ws)
    out = []
    for t in new:
        ev = poolmod.kept(t, sets)
        if ev is not None:
            d = ev.get("detail") or {}
            t = dict(t, quiet=True, quiet_why=f"kept as separate pools on {d.get('who')}'s "
                                              f"word ({str(ev.get('at'))[:10]}): "
                                              f"\"{d.get('quote')}\"")
        out.append(t)
    return out


def _quiet_not_watched(ws: Path, day: str, new: list[dict[str, Any]]
                       ) -> list[dict[str, Any]]:
    """Servers in a namespace no pool is in, for a namespace the owner
    answered `not-watched` on an earlier day's card (issue #423): quiet, so
    no new card asks again when its servers go and come back. The day's
    view still shows its line, and `ascender cluster change draft` still
    adds the pool if the owner changes their mind."""
    if not any(t.get("kind") == "servers-undeclared-ns" for t in new):
        return new
    said = {str((e.get("detail") or {}).get("item_id")): e
            for e in ledger.read(ledger.workspace_events(ws))
            if e.get("kind") == "change-answered"
            and (e.get("detail") or {}).get("kind") == "pool-change"
            and (e.get("detail") or {}).get("choice") == "not-watched"}
    if not said:
        return new
    left_out: dict[tuple[str, ...], Mapping[str, Any]] = {}
    for it, t in placed.pool_cards(ws):
        ev = said.get(str(it.get("item_id")))
        if ev is not None and t.get("kind") == "servers-undeclared-ns" \
                and str(it.get("day")) < day:
            left_out.setdefault(tuple(str(x) for x in t.get("key") or []), ev)
    out = []
    for t in new:
        ev = left_out.get(tuple(str(x) for x in t.get("key") or [])) \
            if t.get("kind") == "servers-undeclared-ns" else None
        if ev is not None:
            t = dict(t, quiet=True, quiet_why=f"left out on {ev.get('who')}'s word "
                                              f"({str(ev.get('at'))[:10]}): not-watched")
        out.append(t)
    return out


def _clears(t: Mapping[str, Any]) -> Optional[str]:
    """When the card's question is gone (ascender/changes/expiry.py), in
    words; None for a kind that does not close by itself."""
    kind, ns = t["kind"], t.get("namespace")
    if kind == "possible-new-pool":
        return ("a later day's traffic check places its InferencePool in a pool, or watches it "
                "as a provisional pool")
    if kind == "unmapped-epp":
        return "a later day's traffic check places its InferencePools in one pool"
    if kind == "server-in-no-pool":
        if t.get("pod"):
            return f"server {t['pod']} in {ns} is in a pool or gone"
        return f"no server in {ns} with that label is left out of a pool"
    if kind == "server-in-two-pools":
        return "the server is in one pool only" if t.get("pod") else \
            f"no server in {ns} with that label matches two pools"
    if kind == "pool-no-servers":
        return (f"pool {t['pool_id']} has servers again, with your standing rule on or off "
                "(retiring the pool is still yours, or the standing rule's)")
    return None


def _value_hint(t: Mapping[str, Any], table: str) -> Optional[str]:
    """The answer template's commented `value:` line for the card's choice
    that needs one, filled in from what was seen."""
    label = t.get("label_name") or "<LABEL>"
    if table == "possible-new-pool":
        return ("<POOL>    # optional, for declare: remove the first # and put a pool's ID in "
                "place of <POOL>")
    if table == "servers-undeclared-ns":
        return ("<POOL>    # optional, for declare: remove the first # and put the new pool's ID "
                "in place of <POOL>")
    if table == "server-in-no-pool":
        value = t.get("label_value") or "<VALUE>"
        return (f"server_label <POOL>={label}={value}    # for fix: remove the first # and put "
                "the pool's ID in place of <POOL>")
    if table == "server-in-two-pools":
        return (f"server_label <POOL>={label}=<VALUE>    # for fix: remove the first # and put "
                "one pool's ID and its own label value in place of <POOL> and <VALUE>")
    if table == "pool-no-servers":
        return (f"server_label {t['pool_id']}={label}=<VALUE>    # for fix: remove the first # "
                "and put the servers' label value in place of <VALUE>")
    return None


def _metric_item(draft: Mapping[str, Any], day: str, cid: str, pools: list[str]
                 ) -> dict[str, Any]:
    return _item(kind="metric-change", key=["refit", *pools],
                 title=f"Metric names or llm-d/vLLM versions changed on {day}: re-fit the rules",
                 body=("These changed against the last day that had them:\n\n"
                       + metrics.draft_text(draft)
                       + ("\n\nA new llm-d or vLLM image also gets a code-diff review (the "
                          f"agent runs `ascender changes code-review --day {day}`); its draft "
                          "comes as its own item." if draft.get("versions") else "")),
                 choices=[{"choice": "approve", "means": "use the drafts: Ascender writes "
                           "each pool's draft into rules/fitted.yaml, keeping every rule you "
                           "changed (a dated copy of the old file is kept; `value:` names one "
                           "pool)"},
                          {"choice": "ignore", "means": "keep the current fit"},
                          {"choice": "say", "means": "something else; write it in note"}],
                 cluster_id=cid, pool_id=pools[0] if len(pools) == 1 else "_cluster",
                 refs=[f"changes/{day}.json"] + sorted(
                     p["folder"] + "/report.md" for p in (draft.get("pools") or {}).values()
                     if p.get("ran")))


# --------------------------------------------------------------------------- #
# One day
# --------------------------------------------------------------------------- #


def _metric_parts(ws: Path, day: str) -> list[str]:
    """The series-count parts to compare for a day: "metrics" (its one
    series-count.json), or, on a day that recorded several namespaces (one
    series-count.<namespace>.json each, gap 13), "metrics:<namespace>" for
    each. A per-namespace part compared with an older day reads that day's
    plain count when it asked about the same namespace."""
    from ascender.recorder import rawdata
    folder = ws / "snapshots" / day
    found = rawdata.count_files(folder)
    if not any(p.name != metrics.FILE for p in found.values()):
        return ["metrics"]
    return [f"metrics:{ns}" for ns in sorted(found)]


def _ns_of(part: str) -> Optional[str]:
    return part.split(":", 1)[1] if ":" in part else None


def _merged(mdiffs: Mapping[str, Optional[Mapping[str, Any]]]) -> Optional[dict[str, Any]]:
    """Per-namespace metric diffs as one, each item naming its namespace."""
    out: dict[str, Any] = {}
    for part, d in sorted(mdiffs.items()):
        for k, items in (d or {}).items():
            out.setdefault(k, [])
            for x in items:
                out[k].append(dict(x, namespace=_ns_of(part)) if isinstance(x, dict)
                              else {"metric": x, "namespace": _ns_of(part)})
    if not out:
        return None
    for k in ("gone", "appeared"):
        out.setdefault(k, [])
    return out


class _Facts:
    """Each day's facts per part, worked out once."""

    def __init__(self, ws: Path, cluster: scope.Cluster,
                 days: Optional[list[str]] = None) -> None:
        self.ws, self.cluster = ws, cluster
        self.days = list(days) if days is not None else snapshot_days(ws)
        self.cache: dict[tuple[str, str], dict[str, Any]] = {}

    def get(self, part: str, day: str) -> dict[str, Any]:
        k = (part, day)
        if k not in self.cache:
            folder = self.ws / "snapshots" / day
            self.cache[k] = {"config": lambda: diff.config_facts(folder, self.cluster),
                             "versions": lambda: diff.version_facts(folder),
                             "metrics": lambda: metrics.count_facts(folder, _ns_of(part)),
                             "pools": lambda: self._pools(folder, day)}[part.split(":")[0]]()
        return self.cache[k]

    def _pools(self, folder: Path, day: str) -> dict[str, Any]:
        f = poolmod.pool_facts(folder, self.cluster)
        if not f.get("traffic_ok"):
            return f
        today = self.routers(day)
        streaks = {pid: self.together_streak(pid, day) for pid in today}
        return poolmod.with_routers(f, today, streaks, day=day,
                                    together_days=routers.TOGETHER_DAYS)

    def routers(self, day: str) -> dict[str, dict[str, Any]]:
        """{pool: its routers' class that day} (ascender/routers.py), for
        each declared pool not in active-active mode whose traffic check
        found a split or measured more than one EPP. Worked out once."""
        k = ("routers", day)
        if k not in self.cache:
            s = poolmod.summary(self.ws / "snapshots" / day) or {}
            blocks = (((s.get("cluster_checks") or {}).get("traffic") or {}).get("pools")
                      or {})
            out: dict[str, dict[str, Any]] = {}
            series = wr.Series(self.ws / "snapshots" / day)
            for pid in self.cluster.pool_ids():
                b = blocks.get(pid) or {}
                if b.get("mode") == "active-active" or \
                        self.cluster.epp_mode(pid) == "active-active" or not routers.wanted(b):
                    continue
                out[pid] = routers.pool_day(self.ws, day, pid, self.cluster.pool(pid).namespace,
                                            series=series)
            self.cache[k] = out
        return self.cache[k]

    def together_streak(self, pid: str, day: str) -> tuple[int, list[str]]:
        """(stored days in a row up to `day`, the pool's routers served
        together over the same EPPs, those EPPs)."""
        back = [self.routers(d).get(pid) for d in reversed([x for x in self.days if x <= day])
                ][:routers.TOGETHER_DAYS]
        return routers.together_streak(back)

    def mixed(self, pool_id: str) -> dict[str, list[str]]:
        k = ("mixed", pool_id)
        if k not in self.cache:
            self.cache[k] = rollout.mixed_days(self.ws, pool_id)
        return self.cache[k]

    def previous(self, part: str, day: str, days: list[str]) -> Optional[str]:
        for d in reversed([x for x in days if x < day]):
            if self.get(part, d).get("status") == "collected":
                return d
        return None

    def version_look_back(self, before: Optional[str], days: list[str]
                          ) -> Callable[[str], Optional[tuple[str, dict[str, Any]]]]:
        """For diff_versions: the newest day before `before` that recorded
        a version item, and that item."""
        def find(key: str) -> Optional[tuple[str, dict[str, Any]]]:
            for d in reversed([x for x in days if before is not None and x < before]):
                got = (self.get("versions", d).get("items") or {}).get(key)
                if got is not None:
                    return d, got
            return None
        return find

    def version_pool_before(self, before: Optional[str], days: list[str]
                            ) -> Callable[[Any], bool]:
        """For diff_versions: whether a day before `before` recorded some
        version of a pool."""
        def seen(pool: Any) -> bool:
            return any(i.get("pool") == pool and not k.startswith("supplied/")
                       for d in days if before is not None and d < before
                       for k, i in (self.get("versions", d).get("items") or {}).items())
        return seen


def process_day(ws: Path, day: str, *, cluster: scope.Cluster, days: list[str],
                facts: Optional[_Facts] = None, refit: Optional[metrics.Refit] = None,
                cases: Optional[list[dict[str, Any]]] = None, at: Optional[str] = None
                ) -> dict[str, Any]:
    ws = Path(ws)
    facts = facts or _Facts(ws, cluster)
    refit = refit or metrics.local()
    cid = cluster.cluster_id
    doc: dict[str, Any] = {"schema": SCHEMA, "snapshot_id": day, "cluster_id": cid,
                           "compared_with": {}, "status": {}}
    prev = {}
    mparts = _metric_parts(ws, day)
    for part in ("config", "versions", *mparts, "pools"):
        now = facts.get(part, day)
        p = facts.previous(part, day, days)
        prev[part] = p
        doc["compared_with"][part] = p
        if now.get("status") != "collected":
            doc["status"][part] = f"not known: {now.get('why')}"
        elif p is None:
            doc["status"][part] = FIRST
        else:
            doc["status"][part] = COMPARED + (" (days between did not hold it)"
                                              if days.index(p) != days.index(day) - 1 else "")

    def compared(part: str) -> bool:
        return doc["status"][part].startswith(COMPARED)

    cdiff = (diff.diff_config(facts.get("config", prev["config"]), facts.get("config", day))
             if compared("config") else {"changes": [], "not_known": [], "cant_tell": [],
                                         "withheld_both_days": 0})
    vdiff = (diff.diff_versions(facts.get("versions", prev["versions"]),
                                facts.get("versions", day),
                                look_back=facts.version_look_back(prev["versions"], days),
                                pool_before=facts.version_pool_before(prev["versions"], days))
             if compared("versions") else {"changes": [], "not_known": [], "first_seen": []})
    mdiffs = {part: (metrics.diff_counts(facts.get(part, prev[part]), facts.get(part, day))
                     if compared(part) else None) for part in mparts}
    mdiff = mdiffs["metrics"] if mparts == ["metrics"] else {
        _ns_of(part): d for part, d in mdiffs.items()}
    pnow = facts.get("pools", day)

    def look_back(t: Mapping[str, Any]) -> Optional[Mapping[str, Any]]:
        for d in reversed([x for x in days if x < day]):
            f = facts.get("pools", d)
            if f.get("status") == poolmod.COLLECTED and poolmod.known(f, t):
                return f
        return None

    if pnow.get("status") == "collected":
        new, gone, unknown = poolmod.new_things(
            facts.get("pools", prev["pools"]) if prev["pools"] else None, pnow,
            look_back=look_back)
        new += _overlap_cards(ws, day, pnow, new, cid, at)
        new = _quiet_kept(ws, new)
        new = _quiet_not_watched(ws, day, new)
    else:
        new, gone, unknown = [], [], []
    doc["config"], doc["versions"], doc["metrics"] = cdiff, vdiff, mdiff
    doc["pools"] = {"new": new, "gone": gone, "not_known": unknown,
                    "traffic_not_known": pnow.get("traffic_not_known") or []}

    sigs = _config_signals(cdiff, day=day, was=prev["config"], cid=cid)
    sigs += _version_signals(vdiff, day=day, was=prev["versions"], cid=cid, cluster=cluster)
    refit_pools: set[str] = set()
    for part in mparts:
        ns = _ns_of(part)
        mpools = (sorted(p.id for p in cluster.pools_in_namespace(ns)) if ns else
                  sorted({p.id for n in (facts.get(part, day).get("namespaces") or [])
                          for p in cluster.pools_in_namespace(n)}) or cluster.pool_ids())
        now_file = metrics.count_file(ws / "snapshots" / day, ns).name
        was_file = (metrics.count_file(ws / "snapshots" / prev[part], ns).name
                    if prev[part] else now_file)
        if (mdiffs[part] or {}).get("gone") or (mdiffs[part] or {}).get("appeared"):
            refit_pools.update(mpools)
        for k in ("gone", "appeared"):
            for x in (mdiffs[part] or {}).get(k) or []:
                for pid in mpools:
                    sigs.append(change_signal(
                        change="metric", entry=x["metric"], component="metric", pool=pid,
                        cluster_id=cid, day=day, level=k, title=f"metric {x['metric']} {k}",
                        evidence=[{"file": f"snapshots/{day}/{now_file}",
                                   "at": f"compared with snapshots/{prev[part]}/"
                                         f"{was_file}"}], pools=[pid], metric=x["metric"]))
    for t in new:
        sigs.append(change_signal(
            change="pool", entry=f"{t['kind']}:{'/'.join(str(x) for x in t['key'])}",
            component="pool", pool=t["pool_id"], cluster_id=cid, day=day,
            level="first-seen" if t.get("first_seen") else "appeared", title=t["message"],
            evidence=[{"file": f"snapshots/{day}/verdict/summary.json", "at": "cluster_checks"}],
            pools=[t["pool_id"]]))
    doc["signals"] = sorted(sigs, key=lambda s: (s["pool_id"], s["key"]["change"],
                                                 s["fingerprint"]))

    # re-checks of closed cases (watch.py). A case a change on this day
    # already reopened is read back from its event.
    done = recheck.reopened_on(ws, day)
    touching = [s for s in doc["signals"] if s["key"]["change"] in ("config", "version")]
    _watch_day(ws, day, touching, done, cases=cases, at=at)
    rechecks = [dict(done[k], reopened=True, reopen_why=_reopen_why(done[k], day))
                for k in sorted(done)]
    doc["rechecks"] = rechecks
    doc["watch"] = watch.on_day(ws, day)

    # the staleness check of open cases (stale.py): each one a change touches
    # pauses at its next stage. One already paused for this day is read back.
    paused = stale.paused_on(ws, day)
    later = recheck.reopened_after(ws, day)
    opened = [c for c in work_queue.local(ws).open_cases()
              if c["case_id"] not in done and c["case_id"] not in paused
              and c["case_id"] not in later]
    for e in stale.find(ws, opened, touching, day=day):
        got = stale.pause(ws, e, day=day, at=at)
        if got is not None:
            paused[e["case_id"]] = got
    doc["stale"] = [dict(paused[k], reason=stale.reason(paused[k], day))
                    for k in sorted(paused)]

    # the refit seam: discovery and fitting, as a draft, for each pool named
    code = [c for c in vdiff.get("changes") or [] if c.get("code")]
    for c in code:
        refit_pools.update([c["pool"]] if c.get("pool") else cluster.pool_ids())
    refit_pools &= set(cluster.pool_ids())
    merged = mdiffs.get("metrics") if mparts == ["metrics"] else _merged(mdiffs)
    if (merged and (merged["gone"] or merged["appeared"])) or code:
        doc["refit"] = refit.draft(ws, day=day, metric_diff=merged or {}, versions=code,
                                   pools=sorted(refit_pools), cluster=cluster)
    else:
        doc["refit"] = None

    mixed = {}
    for pid in cluster.pool_ids():
        why = facts.mixed(pid).get(day)
        if why:
            mixed[pid] = why
    doc["mixed"] = mixed
    doc["not_yet"] = NOT_YET
    doc["routers"] = facts.routers(day) if pnow.get("traffic_ok") else {}
    doc["measured"] = _measured_notes(ws, day, cluster, facts, prev["pools"], at=at)

    items = [_recheck_item(r, day) for r in rechecks]
    items += [stale.item(p, day) for p in doc["stale"] if not p.get("still_paused_from")]
    if doc["refit"] is not None:
        items.append(_metric_item(doc["refit"], day, cid, sorted(refit_pools)))
    items += [_pool_item(t, day, cid) for t in new
              if t["kind"] not in poolmod.QUIET_KINDS and not t.get("quiet")]
    doc["inbox"] = [_raise(ws, day, it, at) for it in items]

    path = path_for(ws, day)
    text = json.dumps(doc, indent=1, sort_keys=True) + "\n"
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        files.atomic_write_text(path, text)
    return doc


#: The event written once per pool, on the first day the traffic check
#: measured every EPP with traffic (backlog item 3).
WIDENED = "epps-measured-widened"


def _block(ws: Path, day: Optional[str], pid: str) -> Optional[dict[str, Any]]:
    if not day:
        return None
    s = poolmod.summary(ws / "snapshots" / day) or {}
    b = (((s.get("cluster_checks") or {}).get("traffic") or {}).get("pools") or {}).get(pid)
    return dict(b) if isinstance(b, Mapping) else None


def _measured_notes(ws: Path, day: str, cluster: scope.Cluster, facts: "_Facts",
                    was: Optional[str], *, at: Optional[str]) -> list[dict[str, Any]]:
    """One-time notes for the day the traffic check first measured every EPP
    with traffic (its blocks carry `primary_epps`; the last day before did
    not): per pool, "the measured set grew; pool sums rise by about X%"
    (and an epps-measured-widened event), and, for a pool that declares two
    or more active EPPs in one InferencePool and no epp_mode, that Ascender
    proposes active-active only from the data. Old days are not judged
    again; `ascender rules baselines-refresh` is offered."""
    out: list[dict[str, Any]] = []
    s = poolmod.summary(ws / "snapshots" / day) or {}
    tr = (s.get("cluster_checks") or {}).get("traffic") or {}
    rows = (tr.get("cluster") or {}).get("epps") or []
    together = {t["pool_id"] for t in (facts.get("pools", day).get("things") or {}).values()
                if t.get("kind") == "epps-together"}
    for pid in cluster.pool_ids():
        b = (tr.get("pools") or {}).get(pid)
        if not isinstance(b, Mapping) or "primary_epps" not in b:
            continue
        before = _block(ws, was, pid)
        first = before is None or "primary_epps" not in before
        if not first:
            continue
        shares = b.get("shares") or {}
        main = [str(e) for e in b.get("primary_epps") or []]
        extra = [str(e) for e in b.get("epps") or [] if e not in main]
        if (b.get("mode") or "one") != "active-active" and main and extra and \
                before is not None and not b.get("epp_rules_stopped"):
            top = sum(float(shares.get(e) or 0.0) for e in main)
            more = sum(float(shares.get(e) or 0.0) for e in extra)
            rise = (more / top) if top > 0 else None
            text = (f"pool {pid}: the measured set grew: {', '.join(extra)} "
                    f"{'is' if len(extra) == 1 else 'are'} measured beside "
                    f"{', '.join(main)}; pool sums rise by about "
                    + (f"{rise * 100:.1f}%" if rise is not None else "an unknown share")
                    + ". Older days are not judged again; `ascender rules baselines-refresh "
                      f"--pool {pid}` drafts the baselines again from the stored days.")
            out.append({"pool_id": pid, "kind": "widened", "epps": extra, "rise": rise,
                        "text": text})
            ledger.append(ledger.workspace_events(ws), [ledger.make(
                WIDENED, who="ascender", source="change", cluster_id=cluster.cluster_id,
                pool_id=pid, at=at, snapshot_id=day, key=[WIDENED, pid],
                detail={"day": day, "main": main, "also_measured": extra, "rise": rise,
                        "text": text})])
        if cluster.epp_mode(pid) != "one" or pid in together:
            continue
        per_ip: dict[str, list[str]] = {}
        for r in rows:
            if r.get("pool") == pid and r.get("declared_role") == "active" and r.get("name"):
                per_ip.setdefault(" + ".join(sorted(r.get("inference_pools") or [])),
                                  []).append(str(r["name"]))
        if not per_ip:
            per_ip = {"": [e.name for e in cluster.active_epps(pid)]}
        for ip, names in sorted(per_ip.items()):
            if len(names) < 2:
                continue
            out.append({"pool_id": pid, "kind": "two-active", "epps": sorted(names),
                        "text": f"pool {pid} declares {len(names)} active EPPs "
                                f"({', '.join(sorted(names))})"
                                + (f" for InferencePool {ip}" if ip else "")
                                + " and no epp_mode, so it is read as one router serving. If "
                                  "they serve together, Ascender proposes epp_mode "
                                  "active-active once 3 stored days in a row show it "
                                  "(`ascender pool routers`); it never sets the mode silently."})
    return out


def _reopen_why(r: Mapping[str, Any], day: str) -> str:
    w = r.get("watch")
    if not w:
        return recheck.reason(r, day)
    if w["state"] == watch.MOVED:
        return "its flags moved after a change: " + "; ".join(watch.moved_lines(w))
    if w["state"] == watch.NO_FLAGS:
        return ("a change named something it depends on, and it has no flags to watch: "
                + "; ".join(str(c.get("title") or c["fingerprint"]) for c in r["changes"]))
    return f"its flags could not be read on any day after the change, up to {w.get('until')}"


def _recheck_entry(c: Mapping[str, Any], changes: list[dict[str, Any]],
                   res: Mapping[str, Any]) -> dict[str, Any]:
    return {"case_id": c["case_id"], "pool_id": c["pool_id"],
            "cluster_id": c.get("cluster_id"), "title": c.get("title"),
            "closed_as": c["closed"]["as"], "closed_reason": c["closed"].get("reason"),
            "evidence_day": recheck.evidence_day(c),
            "components": sorted({recheck.signal_component(s)
                                  for s in c.get("signals") or []}) or [recheck.ANY],
            "conditions": dict(c.get("conditions") or {}), "changes": changes,
            "watch": dict(res)}


def _watch_day(ws: Path, day: str, touching: list[dict[str, Any]],
               done: dict[str, dict[str, Any]], *, cases: Optional[list[dict[str, Any]]],
               at: Optional[str]) -> None:
    """One day for the done findings (watch.py): check each watch on, then
    start or extend a watch for each named touch, and note each weaker
    one. A reopen is added to `done`."""
    q = work_queue.local(ws)
    closed = [c for c in q.closed_cases() if c["case_id"] not in done
              and (c.get("closed") or {}).get("as") in store.REPEAT_INTO]
    for c in closed:
        w = watch.active(q.events(c["case_id"]))
        if w is None or w["since"] >= day:
            continue
        res = watch.check(ws, c, w, day)
        if res["state"] in (watch.MOVED, watch.BLIND):
            r = _recheck_entry(c, w["changes"], res)
            if recheck.reopen(ws, r, day=day, at=at):
                done[c["case_id"]] = r
        elif res["state"] == watch.QUIET:
            watch.end(ws, c, res, day=day, at=at)
    if cases is None:
        cases = q.closed_cases()
    by_id = {c["case_id"]: c for c in cases}
    for r in recheck.find([c for c in cases if c["case_id"] not in done], touching, day=day):
        c = by_id[r["case_id"]]
        named = [h for h in r["changes"] if h["by"] in recheck.STARTS_WATCH]
        weak = [h for h in r["changes"] if h["by"] not in recheck.STARTS_WATCH]
        if weak:
            watch.note(ws, c, weak, day=day, at=at)
        if not named:
            continue
        if not c.get("signals"):
            entry = _recheck_entry(c, [dict(h, day=day) for h in named],
                                   {"state": watch.NO_FLAGS, "since": day})
            if recheck.reopen(ws, entry, day=day, at=at):
                done[c["case_id"]] = entry
            continue
        watch.start(ws, c, named, day=day, at=at)


def lines(doc: Mapping[str, Any]) -> list[str]:
    """A short plain summary of one day."""
    st = doc["status"]
    out = [f"{doc['snapshot_id']}:"]
    parts = ["config", "versions"] + sorted(k for k in st if k.startswith("metrics")) + ["pools"]
    for part in parts:
        was = doc["compared_with"].get(part)
        out.append(f"  {part}: {st[part]}" + (f" ({was})" if was and
                                              st[part].startswith(COMPARED) else ""))
    c = doc["config"]
    used = [x for x in c["changes"] if not x.get("no_user")]
    unused = [x for x in c["changes"] if x.get("no_user")]
    if used:
        out.append(f"  config changes: {len(used)} object(s): "
                   + ", ".join(f"{x['object']} {x['kind']}" for x in used[:6])
                   + (" ..." if len(used) > 6 else ""))
    if unused:
        out.append(f"  config: {len(unused)} configmap(s) changed that no workload uses, so "
                   "no finding depends on them: "
                   + ", ".join(sorted({x['name'] for x in unused})))
    if c.get("cant_tell"):
        out.append(f"  config: {len(c['cant_tell'])} object(s) with a value withheld on one "
                   "day: can't tell")
    for x in doc["versions"]["changes"]:
        out.append(f"  version: {x['object']} {x['kind']}"
                   + (f" (compared with {x['was_day']})" if x.get("was_day") else ""))
    for x in doc["versions"].get("first_seen") or []:
        out.append(f"  version: {x['object']} first seen: no earlier day recorded it, so it "
                   "is not counted as a change")
    if any(x.get("code") for x in doc["versions"]["changes"]):
        out.append(f"  code-diff review due: ascender changes code-review --day "
                   f"{doc['snapshot_id']}")
    m = doc.get("metrics") or {}
    # several namespaces: {namespace: diff}; one: the diff itself
    per = ({None: m} if not m or "gone" in m else
           {ns: d for ns, d in sorted(m.items()) if d})
    for ns, d in per.items():
        where = f" ({ns})" if ns else ""
        for k in ("gone", "appeared"):
            if d.get(k):
                out.append(f"  metrics {k}{where}: {', '.join(x['metric'] for x in d[k])}")
        for k in ("asked_only_before", "asked_only_now"):
            if d.get(k):
                out.append(f"  question list changed ({k.replace('_', ' ')}){where}: "
                           f"{', '.join(d[k])}")
        if d.get("count_changed"):
            out.append(f"  series counts changed for {len(d['count_changed'])} metric(s){where}")
    for t in doc["pools"]["new"]:
        out.append(f"  pools: {t['kind']} {'/'.join(str(x) for x in t['key'])}"
                   + (" (first day with this data)" if t.get("first_seen") else ""))
    for t in doc["pools"]["gone"]:
        out.append(f"  pools: no longer seen: {t['kind']} {'/'.join(str(x) for x in t['key'])}")
    nk = doc["pools"].get("traffic_not_known") or []
    if nk:
        out.append(f"  pools: {len(nk)} undeclared EPP(s) report a pool, but their traffic is "
                   "not known (not counted as none)")
    for r in doc["rechecks"]:
        out.append(f"  re-check: {r['case_id']} (done as {r['closed_as']}): reopened: "
                   f"{r['reopen_why']}")
    w = doc.get("watch") or {}
    for x in w.get("started") or []:
        out.append(f"  watch: {x['case_id']} (done): a change named something it depends on; "
                   f"watched until {x.get('until')}, reopened only if its flags move")
    for x in w.get("ended") or []:
        out.append(f"  watch: {x['case_id']}: nothing moved after the change; it stays done")
    if w.get("seen"):
        out.append(f"  change noted on {len(w['seen'])} done finding(s); it names nothing they "
                   "depend on, so nothing is asked")
    for p in doc.get("stale") or []:
        out.append(f"  staleness: {p['case_id']} (at {p.get('stage')}): paused"
                   + (f", still paused from {p['still_paused_from']}"
                      if p.get("still_paused_from") else "")
                   + f"; symptoms {(p.get('symptoms') or {}).get('summary')}")
    for pid, why in doc["mixed"].items():
        out.append(f"  mixed day for {pid}: {'; '.join(why)}")
    for pid, r in sorted((doc.get("routers") or {}).items()):
        out.append(f"  routers of {pid}: {r.get('class')}: {r.get('why')}")
    for t in doc["pools"]["new"]:
        if t["kind"] == "epps-split-watching":
            out.append(f"  watching {t['pool_id']}: its traffic is split across "
                       f"{' + '.join(t.get('epps') or [])}, and its routers served together; "
                       "nothing is asked yet")
    for m in doc.get("measured") or []:
        out.append(f"  measured set: {m['text']}")
    for it in doc["inbox"]:
        # An item about a finding says which one; its title says only what is asked.
        out.append(f"  inbox ({it['status']}): "
                   + (f"finding {it['case_id']}: " if it.get("case_id") else "") + it["title"])
    return out


def run(ws: Path, *, days: Optional[list[str]] = None, at: Optional[str] = None,
        refit: Optional[metrics.Refit] = None, out: Callable[[str], None] = print) -> int:
    ws = Path(ws).expanduser().resolve()
    cluster = scope.load_cluster(ws / "cluster.yaml")
    all_days = snapshot_days(ws)
    todo = list(days) if days else all_days
    for d in todo:
        if d not in all_days:
            out(f"STOPPED: no snapshot {d}")
            return 2
    facts = _Facts(ws, cluster)
    for d in todo:
        # closed cases are read again for each day: a day may reopen some
        doc = process_day(ws, d, cluster=cluster, days=all_days, facts=facts, refit=refit,
                          at=at)
        for line in lines(doc):
            out(line)
    if todo:
        # objective.yaml is the owner's file, not a snapshot's: compared once
        # per run with the copy last seen (objective_watch.py)
        for line in objective_watch.lines(objective_watch.check(ws, day=todo[-1],
                                                                cluster=cluster, at=at)):
            out(line)
    return 0

"""One snapshot day through the change signals: `changes/<day>.json` and the
inbox items it raises.

For each part (config, versions, metric names, pools) the day is compared
with the last earlier day that holds that part. No earlier day: "first
collected; nothing to compare with". Not held today: "not known", with
why. Never "unchanged".

Then:

- every change becomes a **change signal**, shaped like a Phase 3 signal
  (fingerprint, key, evidence) with `source: change`. It is only for
  watching: it opens no case.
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

from ascender import inbox, signals as sigmod
from ascender.changes import (diff, metrics, objective_watch, pools as poolmod, recheck,
                              rollout, stale, watch)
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
    ev = [{"file": f"snapshots/{day}/versions.json", "at": f"compared with snapshots/{was}/"
           "versions.json"}]
    for ch in d.get("changes") or []:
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
          refs: Iterable[str] = ()) -> dict[str, Any]:
    return {"kind": kind, "key": key, "title": title, "body": body, "choices": choices,
            "cluster_id": cluster_id, "pool_id": pool_id, "case_id": case_id,
            "refs": list(refs)}


def _raise(ws: Path, day: str, item: Mapping[str, Any], at: Optional[str]) -> dict[str, Any]:
    iid = inbox.item_id(day, item["kind"], item["key"])
    rec = dict(item, item_id=iid)
    path, _ = inbox.write_item(ws, day=day, kind=item["kind"], key=item["key"],
                               title=item["title"], body=item["body"], choices=item["choices"],
                               cluster_id=item["cluster_id"], pool_id=item["pool_id"],
                               case_id=item.get("case_id"), refs=item.get("refs") or (),
                               created_by="ascender changes", at=at)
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
        ("declare", "watch it: add it as a pool in cluster.yaml (this widens the daily reads, "
                    "so it is your go, A6)"),
        ("not-watched", "leave it out; it is not asked about again unless it changes")],
    "unmapped-epp": [("fix", "say which pool it serves in cluster.yaml"),
                     ("not-watched", "leave it out")],
    "epp-reports-other": [("fix", "fix the EPP's pool or role, or the pool's inference_pool, "
                                  "in cluster.yaml"),
                          ("wait", "look again on the next tick")],
    "server-in-no-pool": [("fix", "declare server_label for the pool these servers belong to"),
                          ("declare", "they are a pool nobody declared: add it"),
                          ("wait", "look again on the next tick")],
    "server-in-two-pools": [("fix", "make the pools' server_label values different"),
                            ("wait", "look again on the next tick")],
    "servers-undeclared-ns": [
        ("declare", "watch it: add its pool to cluster.yaml (this widens the daily reads, so it "
                    "is your go, A6)"),
        ("not-watched", "leave it out; it is asked about again only if it goes and comes back")],
    "pool-no-servers": [("retire", "the pool is gone: retire it (and its EPPs) in "
                                   "cluster.yaml"),
                        ("fix", "its servers carry another label: fix server_label"),
                        ("wait", "look again on the next tick")],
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
        return _item(kind="epp-rollout", key=[pid, epp], title=f"Pool {pid}: {what} on {day}",
                     body=body, cluster_id=cid, pool_id=pid,
                     choices=[{"choice": "confirm-epp", "means": f"it is the pool's active EPP "
                               f"now: run {cmd}. cluster.yaml records the date and the day is "
                               "marked mixed"},
                              {"choice": "wait", "means": "not yet; look again on the next tick"},
                              {"choice": "say", "means": "something else; write it in note"}],
                     refs=[f"snapshots/{day}/verdict/summary.json", f"changes/{day}.json"])
    choices = [{"choice": c, "means": m} for c, m in _POOL_CHOICES[kind]]
    choices.append({"choice": "say", "means": "something else; write it in note"})
    return _item(kind="pool-change", key=[t["kind"], *t["key"]],
                 title=f"{kind.replace('-', ' ')}: {' '.join(str(x) for x in t['key'])} ({day})",
                 body=f"{t['message']}{first}\n\nWhile your standing rule covers cluster "
                      "changes, Ascender puts the ones it can tell into cluster.yaml by itself "
                      "(`ascender cluster pick-up`, run first after the tick) and this item "
                      "never waits on you. If it does, Ascender could not tell the edit: "
                      "`declare`, `retire` or `fix` makes it at once, with a dated copy of the "
                      "old file.", choices=choices, cluster_id=cid, pool_id=t["pool_id"],
                 refs=[f"snapshots/{day}/verdict/summary.json", f"changes/{day}.json"])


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

    def __init__(self, ws: Path, cluster: scope.Cluster) -> None:
        self.ws, self.cluster = ws, cluster
        self.cache: dict[tuple[str, str], dict[str, Any]] = {}

    def get(self, part: str, day: str) -> dict[str, Any]:
        k = (part, day)
        if k not in self.cache:
            folder = self.ws / "snapshots" / day
            self.cache[k] = {"config": lambda: diff.config_facts(folder, self.cluster),
                             "versions": lambda: diff.version_facts(folder),
                             "metrics": lambda: metrics.count_facts(folder, _ns_of(part)),
                             "pools": lambda: poolmod.pool_facts(folder, self.cluster)}[part.split(":")[0]]()
        return self.cache[k]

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
                                facts.get("versions", day))
             if compared("versions") else {"changes": [], "not_known": []})
    mdiffs = {part: (metrics.diff_counts(facts.get(part, prev[part]), facts.get(part, day))
                     if compared(part) else None) for part in mparts}
    mdiff = mdiffs["metrics"] if mparts == ["metrics"] else {
        _ns_of(part): d for part, d in mdiffs.items()}
    pnow = facts.get("pools", day)
    if pnow.get("status") == "collected":
        new, gone, unknown = poolmod.new_things(
            facts.get("pools", prev["pools"]) if prev["pools"] else None, pnow)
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

    items = [_recheck_item(r, day) for r in rechecks]
    items += [stale.item(p, day) for p in doc["stale"] if not p.get("still_paused_from")]
    if doc["refit"] is not None:
        items.append(_metric_item(doc["refit"], day, cid, sorted(refit_pools)))
    items += [_pool_item(t, day, cid) for t in new]
    doc["inbox"] = [_raise(ws, day, it, at) for it in items]

    path = path_for(ws, day)
    text = json.dumps(doc, indent=1, sort_keys=True) + "\n"
    if not path.is_file() or path.read_text(encoding="utf-8") != text:
        files.atomic_write_text(path, text)
    return doc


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
    if c["changes"]:
        out.append(f"  config changes: {len(c['changes'])} object(s): "
                   + ", ".join(f"{x['object']} {x['kind']}" for x in c["changes"][:6])
                   + (" ..." if len(c["changes"]) > 6 else ""))
    if c.get("cant_tell"):
        out.append(f"  config: {len(c['cant_tell'])} object(s) with a value withheld on one "
                   "day: can't tell")
    for x in doc["versions"]["changes"]:
        out.append(f"  version: {x['object']} {x['kind']}")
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

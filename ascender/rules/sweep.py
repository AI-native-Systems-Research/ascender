"""The open-ended sweep (plan Phase 8): an agent reads recent stored days on
which no rule fired and asks "what is off that our rules do not catch?".
What it finds becomes a draft rule or a draft fact. Nothing else.

    ascender rules sweep prepare --pool P [--days N] --by WHO
    ascender rules sweep finish RUN --by WHO

`prepare` is offline, from stored snapshots. It writes, under
runs/sweep/<pool>-<newest day>-<sha8>/:

    material.json, material.md   the newest N stored days (default 7): which
        had no rule firing for the pool (the quiet days the agent reads),
        which had one (and which rules), which were not judged (no verdicts:
        never called quiet); the metrics the day's series count holds for
        the pool's namespace that no rule reads (the pack's, the approved
        cluster rules' and the rule drafts'), with their state on the quiet
        days (live, zero, flat, absent); the open rule notes for the pool
        (rules/notes/: a session said a rule looks wrong), each with the
        rule's verdicts on every stored day; the approved facts the agent
        may read; the rule drafts and draft facts there already; and what
        the agent may write
    before.json                  what the workspace held, to check it after

and a `sweep-prepared` event. The skill (skills/ascender-sweep/SKILL.md)
runs the agent on it. `finish` checks that the agent wrote only drafts:

    allowed     rules/drafts/rule-<name>/...   (then `ascender rules propose`)
                rules/drafts/change-<name>/... (`ascender rules change draft`: a
                                               change for the owner to approve)
                knowledge/<folder>/<slug>.md   new or changed, state: draft
                rules/notes/<id>.md            a new open note, or an open note
                                               closed (nothing else in it changed)
                inbox items of kind fact-approval, rule-approval or rule-change
                events fact-drafted, rule-drafted, rule-change-drafted,
                rule-noted, rule-note-closed
                runs/... (scratch)
                a rule draft of this sweep approved under the standing rule:
                its rules/approved/<name>.yaml, the fit entries it inserted in
                rules/fitted.yaml, and its rule-approved event (see below)
    not allowed anything else: an approved rule or fact, an approved change,
                rules/fitted.yaml,
                baselines, cluster.yaml, the objective, cases, an inbox
                answer, a snapshot, or an approval event

**Under the standing rule** (findings guide design, owner 2026-11-25): a
sweep rule whose replay ran on every stored day with no day left unrecorded
is approved by Ascender, not the owner, when the agent proposes it (`ascender
rules propose`, which asks ascender.standing_rule). A bad rule only makes
noisy flags, which the owner can see and turn off. So finish allows exactly
the writes of such an approval, and only when all of these hold:

    - its rule-approved event is new in this sweep, has source standing-rule
      and who ascender, and stood (standing_rule.stood: the event it names
      turned the rule on for sweep rules, and it was not turned off since);
    - it names a rule draft of this sweep (its folder changed here, and a
      rule-drafted event of this sweep names it) at the draft's sha256 now,
      and standing_rule.check_sweep_rule, asked again now, says its replay
      is clean (each pool's replay of that sha256 complete, on every day
      stored now; only standing_rule.py judges that);
    - rules/approved/<name>.yaml is new and its sha256 is the one the event
      names;
    - rules/fitted.yaml changed only by those approvals' inserts: the events'
      fitted.yaml sha256 before and after chain from what the sweep found to
      what is there now;
    - inbox/handled.json may get one new row for the rule-approval item an
      earlier propose of that draft opened in this sweep (its replay was not
      complete then), which propose closes as now pointless: `by` is
      `ascender rules propose`, no answer, and the result names the
      approval's event. An item opened before the sweep, any other row, or
      a changed or removed row is still not allowed.

They are listed in checked.json as `approved_under_rule`. Any other
approval, approved file or fitted.yaml change is still not allowed.

**The owner's own rule change during a sweep** (ascender.rules.change) is
not the sweep's, and is not flagged: a `rule-fit-changed` or
`rule-change-rejected` event of this run from a human source (chat, the
inbox, the page), its change draft's files (rules/drafts/change-<name>/),
its `rule-change-drafted` event, its new rule-change inbox item, the
item marked handled, and an `inbox-answered` event for it. A change draft
of this run (or the owner's approval in it) may also supersede an older
draft of the same pool and rule that could no longer be approved: its
`rule-change-superseded` event and the row that closes the older card
(`ascender rules change`, no answer, the result naming the new draft) are
not flagged either, but only when finish can check each: the newer draft
was drafted (or approved) in this run, the card is a rule-change card
asking about the older draft for that pool and rule, and the older draft
can no longer be approved. Any other supersede event or closed row is
flagged. rules/fitted.yaml
may then change only along the chain of these writes and the standing
rule's approvals, in the order the events were written: each one's sha256
before is the one the last left. A change recorded late (`record`) writes
no file and is not in the chain. An answer file in inbox/answers/ is still
not allowed: finish cannot tell the owner's file from one an agent wrote,
so the owner looks. The sweep itself never writes any of these. A fact
the sweep drafts still asks the owner: it becomes a draft with its
fact-approval item, never approved here (a new claim every later finding
trusts).

It writes checked.json beside the material and a `sweep-checked` event
saying what was drafted and what was not allowed, and exits 1 when anything
was not allowed: the owner looks. finish itself approves nothing, and
undoes nothing: a change that was not allowed is reported, not reverted.

The sweep is meant to run on a schedule (weekly, say). Ascender has no
scheduler; the owner runs the skill, or an agent's own schedule does.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Mapping, Optional

import yaml

from ascender import inbox, ledger, standing_rule
from ascender.rules import discover, health
from detectors.core import facts, files, scope

SCHEMA = "sweep/1"
ROOT = Path("runs") / "sweep"
DEFAULT_DAYS = 7
#: Folders whose files are not hashed: scratch, tools, a git repo, and the
#: snapshots (listed by size and time only: they are large).
SKIP = (".git", "runs", "tool-state", "worktrees", ".claude")
BIG = 4 * 1024 * 1024
ALLOWED_EVENTS = ("fact-drafted", "rule-drafted", "rule-change-drafted", "rule-noted",
                  "rule-note-closed")
ALLOWED_ITEMS = ("fact-approval", "rule-approval", "rule-change")


class SweepError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# What the workspace holds
# --------------------------------------------------------------------------- #


def _stamp(p: Path) -> str:
    st = p.stat()
    if st.st_size > BIG:
        return f"size {st.st_size} mtime {st.st_mtime_ns}"
    return hashlib.sha256(p.read_bytes()).hexdigest()


def state_of(ws: Path) -> dict[str, str]:
    """relative path -> sha256 (or size and time, for a big or snapshot
    file). Folders in SKIP are left out. A link, to a file or a folder, is
    listed by where it points ("link <target>") and not followed: a link an
    agent adds, say rules/approved/x.yaml to a file under runs/, is read
    like the file by the rule pack, so it must show as added."""
    ws = Path(ws)
    out: dict[str, str] = {}
    for root, dirs, names in os.walk(ws):
        rel_root = Path(root).relative_to(ws)
        if rel_root == Path("."):
            dirs[:] = sorted(d for d in dirs if d not in SKIP)
        else:
            dirs.sort()
        for d in [d for d in dirs if (Path(root) / d).is_symlink()]:
            dirs.remove(d)
            out[(rel_root / d).as_posix()] = f"link {os.readlink(Path(root) / d)}"
        snap = rel_root.parts[:1] == ("snapshots",)
        for n in sorted(names):
            p = Path(root) / n
            if p.is_symlink():
                out[(rel_root / n).as_posix()] = f"link {os.readlink(p)}"
                continue
            if not p.is_file():
                continue
            rel = (rel_root / n).as_posix()
            if snap:
                st = p.stat()
                out[rel] = f"size {st.st_size} mtime {st.st_mtime_ns}"
            else:
                out[rel] = _stamp(p)
    return out


# --------------------------------------------------------------------------- #
# Prepare
# --------------------------------------------------------------------------- #


def _rules_dir_of(ws: Path, tmp: Path) -> Path:
    """A folder with the pack's rules, the approved cluster rules and every
    rule draft's rules, to learn which metrics some rule reads."""
    from ascender.rules import drafts, replay
    d = tmp / "rules"
    d.mkdir()
    for f in sorted(replay.PACK_RULES.glob("*.yaml")):
        shutil.copyfile(f, d / f.name)
    for i, f in enumerate(facts.approved_rule_files(ws)):
        shutil.copyfile(f, d / f"zz-approved-{i:03d}-{f.name}")
    root = Path(ws) / drafts.DRAFTS
    for i, f in enumerate(sorted(root.glob(f"{drafts.PREFIX}*/rules/*.yaml"))
                          if root.is_dir() else []):
        shutil.copyfile(f, d / f"zz-draft-{i:03d}-{f.name}")
    return d


def metrics_read(ws: Path) -> tuple[set[str], list[str]]:
    """(every metric some rule's questions read, rule draft files that do
    not load, which are left out)."""
    from ascender.rules import libcheck
    with tempfile.TemporaryDirectory(prefix="ascender-sweep-") as tmp:
        d = _rules_dir_of(ws, Path(tmp))
        try:
            got = libcheck.rule_pack_metrics(d)
            bad: list[str] = []
        except Exception as exc:  # noqa: BLE001  (a draft the pack's parser refuses)
            for f in sorted(d.glob("zz-draft-*")):
                f.unlink()
            got = libcheck.rule_pack_metrics(d)
            bad = [f"a rule draft does not load, so its metrics are not counted: {exc}"]
    return set().union(*[r["all"] for r in got.values()]) if got else set(), bad


def _fired(ws: Path, pool_id: str, day: str) -> Optional[list[str]]:
    """Rules that fired that day for the pool; None when the day has no
    verdicts for it (not judged: never called quiet)."""
    p = Path(ws) / "snapshots" / day / "verdict" / pool_id / "rule_pack" / "verdicts.json"
    if not p.is_file():
        return None
    doc = json.loads(p.read_text(encoding="utf-8"))
    return sorted({str(v["id"]) for v in doc.get("verdicts") or []
                   if str(v.get("verdict")) in health.FIRES})


def _drafts_now(ws: Path) -> dict[str, list[str]]:
    from ascender import knowledge
    from ascender.rules import drafts
    rules = [r["name"] for r in drafts.status(ws)]
    fs = []
    root = Path(ws) / "knowledge"
    for p in sorted(root.rglob("*.md")) if root.is_dir() else []:
        meta, _b, err = knowledge.split(p.read_text(encoding="utf-8"))
        if not err and (meta or {}).get("state") == "draft":
            fs.append(p.relative_to(ws).as_posix())
    return {"rule_drafts": rules, "draft_facts": fs}


def prepare(ws: Path, pool_id: str, *, by: str, days: int = DEFAULT_DAYS,
            upto: Optional[str] = None, workers: Optional[int] = None) -> dict[str, Any]:
    ws = Path(ws)
    cluster = scope.load_cluster(ws / "cluster.yaml")
    pool = cluster.pool(pool_id)
    if days < 1:
        raise SweepError("--days must be 1 or more")
    stored = discover.stored_days(ws, upto=upto, need="replies/replies.jsonl")
    if not stored:
        raise SweepError("no stored day: nothing to sweep")
    recent = stored[-days:]
    quiet, firing, unjudged = [], {}, []
    for d in recent:
        f = _fired(ws, pool_id, d)
        if f is None:
            unjudged.append(d)
        elif f:
            firing[d] = f
        else:
            quiet.append(d)
    read, bad = metrics_read(ws)
    counted: dict[str, set[str]] = {}
    for d in quiet:
        got, _asked = discover.counted_names(ws / "snapshots" / d, pool.namespace)
        for n in (got or {}):
            counted.setdefault(n, set()).add(d)
    unread = sorted(set(counted) - read)
    census = (discover.metric_census(ws, cluster, pool_id, days=quiet, names=unread,
                                     workers=workers)["metrics"] if unread else {})
    unread_rows = [{"metric": n, "status": census[n]["status"], "type": census[n]["type"],
                    "component": census[n]["component"], "series": census[n]["series"],
                    "live_days": census[n]["live_days"], "counted_on": sorted(counted[n])}
                   for n in unread]
    order = {s: i for i, s in enumerate(("live", "flat", "present", "zero", "absent",
                                         "not_checked"))}
    unread_rows.sort(key=lambda r: (order.get(r["status"], 9), r["metric"]))
    from ascender.rules import notes as notes_mod
    open_notes = notes_mod.all_notes(ws, state="open")
    rule_notes = [{"id": n["id"], "path": n["path"], "rule": n["rule"], "by": n["by"],
                   "when": str(n["when"]), "text": n["body"].strip(),
                   "verdicts": notes_mod.verdicts(ws, pool_id, str(n["rule"]))}
                  for n in open_notes if n["pool"] == pool_id]
    elsewhere: dict[str, int] = {}
    for n in open_notes:
        if n["pool"] != pool_id:
            elsewhere[str(n["pool"])] = elsewhere.get(str(n["pool"]), 0) + 1
    from ascender.seams import memory
    given = [{"path": f["path"], "title": f["title"]}
             for f in memory.local(ws).facts(cluster.cluster_id)]
    material = {
        "schema": SCHEMA, "pool_id": pool_id, "namespace": pool.namespace,
        "days": recent, "quiet_days": quiet, "days_a_rule_fired": firing,
        "days_not_judged": unjudged, "metrics_no_rule_reads": unread_rows,
        "notes": bad, "facts_given": given, **_drafts_now(ws),
        "rule_notes": rule_notes, "rule_notes_other_pools": elsewhere,
        "snapshots": {d: f"snapshots/{d}" for d in quiet},
        "may_write": [
            "draft facts: `ascender knowledge draft --folder generic|cluster ...` (one per "
            "finding; a generic fact names nothing of this cluster)",
            "draft rules: files in rules/drafts/rule-<name>/rules/ and its fitted.yaml (this "
            "pool's levels for the new rule only), then `ascender rules propose <name> --by "
            "<you>`",
            "for each open rule note: a change draft (`ascender rules change draft --pool P "
            "--rule R (--off | --on | --level K=V ...) --why ... --by <you>`; the owner "
            "approves it), a new rule draft (as above), or neither; then close the note "
            "(`ascender rules note close ID --why ... --by <you> [--draft NAME]`)",
            "a rule note, for a rule that looks wrong on another pool or for something you "
            "cannot settle (`ascender rules note add`)",
        ],
        "must_not": "approve anything (a change too), edit an approved rule or fact, "
                    "rules/fitted.yaml, "
                    "baselines, cluster.yaml, the objective, a case, an inbox answer or a "
                    "snapshot. Levels learned from these days are typical, not targets "
                    "(decision Q13).",
    }
    digest = hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()
    run = ws / ROOT / f"{pool_id}-{recent[-1]}-{digest[:8]}"
    if not (run / "before.json").is_file():
        run.mkdir(parents=True, exist_ok=True)
        files.atomic_write_text(run / "material.json",
                                json.dumps(material, indent=1, sort_keys=True) + "\n")
        files.atomic_write_text(run / "material.md", render(material))
        ledger.append(ledger.workspace_events(ws), [ledger.make(
            "sweep-prepared", who=by, source="agent", cluster_id=cluster.cluster_id,
            pool_id=pool_id, key=["sweep", pool_id, digest],
            detail={"run": run.relative_to(ws).as_posix(), "quiet_days": quiet,
                    "days_not_judged": unjudged, "metrics_no_rule_reads": len(unread_rows)})])
        # Last: what the workspace holds now, its own event included.
        nd = notes_mod.notes_dir(ws)
        before = {"state": state_of(ws), "draft_facts": material["draft_facts"],
                  "events": len(ledger.read(ledger.workspace_events(ws))),
                  "handled": inbox.handled(ws),
                  "notes": {p.relative_to(ws).as_posix(): p.read_text(encoding="utf-8")
                            for p in sorted(nd.glob("*.md")) if p.is_file()}
                  if nd.is_dir() else {}}
        files.atomic_write_text(run / "before.json", json.dumps(before, sort_keys=True) + "\n")
    return {"run": run.relative_to(ws).as_posix(), "material": material}


def render(m: Mapping[str, Any]) -> str:
    lines = [f"# Sweep material: pool `{m['pool_id']}`", "",
             "Read the quiet days and ask: what is off that our rules do not catch? Write "
             "what you find as a draft fact or a draft rule. Nothing else.", "",
             f"Days read: {', '.join(m['days'])}.", ""]
    lines.append("Quiet days (no rule fired): " + (", ".join(m["quiet_days"]) or
                                                   "none. Every recent day had a rule firing "
                                                   "or was not judged; there is nothing to "
                                                   "sweep"))
    for d, rs in m["days_a_rule_fired"].items():
        lines.append(f"- {d}: fired {', '.join(rs)} (not a quiet day)")
    for d in m["days_not_judged"]:
        lines.append(f"- {d}: no verdicts for this pool (not judged, so not called quiet)")
    lines += ["", "## Metrics the series count holds that no rule reads", ""]
    for r in m["metrics_no_rule_reads"]:
        lines.append(f"- `{r['metric']}` ({r['type']}, {r['component']}): {r['status']}, "
                     f"live on {r['live_days']} of {len(r['counted_on'])} quiet day(s)")
    if not m["metrics_no_rule_reads"]:
        lines.append("- none")
    for n in m["notes"]:
        lines.append(f"- note: {n}")
    lines += ["", "## Open rule notes for this pool", ""]
    if m.get("rule_notes"):
        lines.append("A session said each of these rules looks wrong. Check each on every "
                     "stored day, then draft a change, draft a new rule, or neither, and close "
                     "the note with a reason.")
    for n in m.get("rule_notes") or []:
        v = n["verdicts"]
        fired = [d for d, x in v.items() if x in health.FIRES]
        unjudged = [d for d, x in v.items() if x is None]
        lines += ["", f"### `{n['id']}`: rule `{n['rule']}` (by {n['by']}, "
                      f"{str(n['when'])[:10]})", "", n["text"], "",
                  f"Fired on {len(fired)} of {len(v)} stored day(s)"
                  + (f": {', '.join(fired)}" if fired else "") + "."]
        if unjudged:
            lines.append(f"Not judged (no verdicts) on {len(unjudged)}: {', '.join(unjudged)}.")
        lines.append("Each day: " + (", ".join(f"{d} {x or 'not judged'}" for d, x in v.items())
                                     or "no stored day") + ".")
    if not m.get("rule_notes"):
        lines.append("- none")
    for pool, k in sorted((m.get("rule_notes_other_pools") or {}).items()):
        lines.append(f"- pool `{pool}` has {k} open note(s): a sweep of that pool reads them")
    lines += ["", "## Facts you may read (approved)", ""]
    lines += [f"- {f['path']}: {f['title']}" for f in m["facts_given"]] or ["- none"]
    lines += ["", "## Drafts there already (do not repeat them)", ""]
    lines += [f"- rule draft `{n}`" for n in m["rule_drafts"]]
    lines += [f"- draft fact {p}" for p in m["draft_facts"]]
    if not m["rule_drafts"] and not m["draft_facts"]:
        lines.append("- none")
    lines += ["", "## You may write", ""] + [f"- {w}" for w in m["may_write"]]
    lines += ["", f"You must not {m['must_not']}", ""]
    return "\n".join(lines)


# --------------------------------------------------------------------------- #
# Finish
# --------------------------------------------------------------------------- #

_RULE_DRAFT = re.compile(r"^rules/drafts/rule-[a-z0-9][a-z0-9._-]*/")
_CHANGE_DRAFT = re.compile(r"^rules/drafts/change-([a-z0-9][a-z0-9-]*)/")
_FACT = re.compile(r"^knowledge/(generic|cluster)/[a-z0-9][a-z0-9-]*\.md$")


def _is_draft_fact(ws: Path, rel: str) -> bool:
    from ascender import knowledge
    p = Path(ws) / rel
    if not p.is_file():
        return False
    meta, _b, err = knowledge.split(p.read_text(encoding="utf-8"))
    return not err and (meta or {}).get("state") == "draft"


def finish(ws: Path, run: str, *, by: str) -> dict[str, Any]:
    from ascender import knowledge
    from ascender.rules import drafts
    ws = Path(ws)
    rd = (ws / run).resolve()
    if rd.parent != (ws / ROOT).resolve() or not (rd / "before.json").is_file():
        raise SweepError(f"{run} is not a prepared sweep under {ROOT}/")
    if (rd / "checked.json").is_file():
        return dict(json.loads((rd / "checked.json").read_text(encoding="utf-8")),
                    state="already")
    before = json.loads((rd / "before.json").read_text(encoding="utf-8"))
    old, new = before["state"], state_of(ws)
    from ascender.rules import change as change_mod
    changed = sorted(p for p in set(old) | set(new) if old.get(p) != new.get(p))
    items_dir = inbox.inbox_dir(ws).relative_to(ws).as_posix() + "/"
    kinds = {Path(i["path"]).relative_to(ws).as_posix(): i.get("kind")
             for i in inbox.items(ws)}
    not_allowed, rule_drafts, draft_facts, items = [], set(), [], []
    for rel in changed:
        m = _RULE_DRAFT.match(rel)
        if m:
            rule_drafts.add(m.group(0).split("/")[2][len(drafts.PREFIX):])
    evs = ledger.read(ledger.workspace_events(ws))[int(before["events"]):]
    ruled = _approved_under_rule(ws, evs, rule_drafts)
    ruled_files = {r["approved_file"] for r in ruled}
    owner = _owner_changes(evs)
    owner_drafts = {str(e["detail"]["name"]) for e in owner if e["detail"].get("name")}
    order = {e["event_id"]: i for i, e in enumerate(evs)}
    chain = sorted([dict(r, _at=order[r["event"]]) for r in ruled] +
                   [dict(e["detail"], _at=order[e["event_id"]]) for e in owner
                    if e["kind"] == change_mod.CHANGED and not e["detail"].get("recorded_late")],
                   key=lambda r: r["_at"])
    fitted_rel = facts.fitted_path(ws).relative_to(ws).as_posix()
    fit_ok = _fit_chain(chain, old.get(fitted_rel), new.get(fitted_rel))
    from ascender.rules import notes as notes_mod
    change_drafts: set[str] = set()
    notes_added, notes_closed = [], []
    notes_rel = notes_mod.NOTES.as_posix() + "/"
    owner_refs = {f"{drafts.DRAFTS.as_posix()}/{change_mod.PREFIX}{n}" for n in owner_drafts}
    owner_items = {Path(i["path"]).relative_to(ws).as_posix(): str(i["item_id"])
                   for i in inbox.items(ws) if i.get("kind") == change_mod.ITEM_KIND
                   and len(i.get("refs") or []) == 1 and i["refs"][0] in owner_refs}
    handled_rel = (inbox.inbox_dir(ws) / inbox.HANDLED).relative_to(ws).as_posix()
    superseded, superseded_events = _superseded_items(ws, evs, owner)
    for rel in changed:
        if rel == ledger.workspace_events(ws).relative_to(ws).as_posix():
            continue
        if _RULE_DRAFT.match(rel):
            continue
        if rel in ruled_files and rel not in old and rel in new:
            continue
        if rel == fitted_rel and chain and fit_ok:
            continue
        m = _CHANGE_DRAFT.match(rel)
        if m:
            change_drafts.add(m.group(1))
            continue
        if rel.startswith(notes_rel) and rel in new and _note_ok(ws, before, rel, old,
                                                                 notes_added, notes_closed):
            continue
        if rel in owner_items and rel not in old:
            continue
        if rel == handled_rel and _handled_ok(ws, before, set(owner_items.values()),
                                              _closed_under_rule(ws, ruled, old),
                                              superseded):
            continue
        if _FACT.match(rel) and _is_draft_fact(ws, rel) and \
                (rel not in old or old_was_draft(before, rel)):
            draft_facts.append(rel)
            continue
        if rel.startswith(items_dir) and rel not in old and kinds.get(rel) in ALLOWED_ITEMS:
            items.append(rel)
            continue
        not_allowed.append(f"{rel}: " + ("removed" if rel not in new else
                                         "added" if rel not in old else "changed"))
    ruled_events = {r["event"] for r in ruled} | {e["event_id"] for e in owner}
    for e in evs:
        det = e.get("detail") or {}
        if e["kind"] == "inbox-answered" and e.get("source") in ledger.HUMAN_SOURCES and \
                det.get("item_id") in set(owner_items.values()):
            continue
        if e["kind"] not in ALLOWED_EVENTS and e["event_id"] not in ruled_events and \
                e["event_id"] not in superseded_events:
            not_allowed.append(f"event {e['event_id']}: {e['kind']} by {e.get('who')} "
                               f"({e.get('source')})")
    problems = []
    for rel in draft_facts:
        text = (ws / rel).read_text(encoding="utf-8")
        folder = rel.split("/")[1]
        probs = knowledge.problems(text, folder=folder, slug=Path(rel).stem,
                                   names=knowledge.watched_names(ws))
        problems += [f"{rel}: {p}" for p in probs]
    drafted = {(e["detail"].get("draft"), e["detail"].get("sha256"))
               for e in ledger.read(ledger.workspace_events(ws))
               if e["kind"] == change_mod.DRAFTED}
    for name in sorted(change_drafts):
        try:
            cd = change_mod.load(ws, name)
        except (drafts.DraftError, ValueError) as exc:
            problems.append(f"change draft {name}: {exc}")
            continue
        if (cd["folder"].relative_to(ws).as_posix(), cd["sha256"]) not in drafted:
            problems.append(f"change draft {name}: not drafted with `ascender rules change "
                            "draft`, so it was not tried on the stored days and asks nobody")
    asked = {(e["detail"].get("draft"), e["detail"].get("sha256"))
             for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == "rule-drafted"}
    for name in sorted(rule_drafts):
        try:
            drafts.load(ws, name)
        except drafts.DraftError as exc:
            problems.append(f"rule draft {name}: {exc}")
            continue
        folder = drafts.folder(ws, name)
        if (folder.relative_to(ws).as_posix(), drafts.sha(folder)) not in asked:
            problems.append(f"rule draft {name}: not proposed yet (`ascender rules propose "
                            f"{name} --by <you>`)")
    doc = {"schema": SCHEMA, "run": rd.relative_to(ws.resolve()).as_posix(),
           "ok": not not_allowed, "rule_drafts": sorted(rule_drafts),
           "draft_facts": draft_facts, "inbox_items": items, "not_allowed": not_allowed,
           "approved_under_rule": ruled, "problems": problems,
           "owner_rule_changes": [e["event_id"] for e in owner],
           "change_drafts": sorted(change_drafts), "notes_added": notes_added,
           "notes_closed": notes_closed}
    cid = scope.load_cluster(ws / "cluster.yaml").cluster_id
    material = json.loads((rd / "material.json").read_text(encoding="utf-8"))
    ev = ledger.make("sweep-checked", who=by, source="agent", cluster_id=cid,
                     pool_id=material["pool_id"], key=["sweep-checked", doc["run"]],
                     detail={k: doc[k] for k in ("run", "ok", "rule_drafts", "draft_facts",
                                                 "change_drafts", "notes_added",
                                                 "notes_closed", "not_allowed",
                                                 "approved_under_rule", "problems")})
    ledger.append(ledger.workspace_events(ws), [ev])
    files.atomic_write_text(rd / "checked.json", json.dumps(doc, indent=1, sort_keys=True)
                            + "\n")
    return dict(doc, state="checked")


def _approved_under_rule(ws: Path, evs: list[dict[str, Any]],
                         rule_drafts: set[str]) -> list[dict[str, Any]]:
    """The rule-approved events of this sweep (`evs`, the events written
    since prepare) that are a standing-rule approval of a rule draft
    proposed in this sweep, with every check in the module docstring met.
    The rest are left out, so they stay not allowed."""
    from ascender.rules import drafts
    proposed = {(e["detail"].get("draft"), e["detail"].get("sha256"))
                for e in evs if e.get("kind") == "rule-drafted"}
    out = []
    for e in evs:
        det = e.get("detail") or {}
        name = str(det.get("name") or "")
        if e.get("kind") != "rule-approved" or e.get("source") != standing_rule.SOURCE \
                or e.get("who") != standing_rule.WHO or name not in rule_drafts:
            continue
        if not drafts.by_rule(ws, e):
            continue
        try:
            d = drafts.folder(ws, name)
            fit = yaml.safe_load((d / "fitted.yaml").read_text(encoding="utf-8"))
            pools = sorted(str(p) for p in (fit or {}).get("pools") or {})
        except (drafts.DraftError, OSError, ValueError, AttributeError, yaml.YAMLError):
            continue
        draft, digest = d.relative_to(ws).as_posix(), drafts.sha(d)
        if det.get("draft") != draft or det.get("sha256") != digest \
                or (draft, digest) not in proposed or list(det.get("pools") or []) != pools:
            continue
        replays: dict[str, Any] = {}
        for pid in pools:
            rp = d / "replay" / f"{pid}.json"
            try:
                replays[pid] = json.loads(rp.read_text(encoding="utf-8")) \
                    if rp.is_file() else None
            except ValueError:
                replays[pid] = None
        # Whether the replay is clean is standing_rule.py's to say, here as
        # at propose: asked again on what is there now (every stored day).
        clean = standing_rule.check_sweep_rule(
            ws, name=name, draft_sha256=digest, pools=pools, replays=replays,
            stored_days=discover.stored_days(ws, need="replies/replies.jsonl")).ok
        rel = drafts.approved_path(ws, name).relative_to(ws).as_posix()
        ap = ws / rel
        if not clean or det.get("approved_file") != rel or not ap.is_file() or \
                ap.is_symlink() or hashlib.sha256(ap.read_bytes()).hexdigest() != \
                det.get("approved_sha256"):
            continue
        out.append({"name": name, "event": e["event_id"], "approved_file": rel,
                    "sha256": digest, "rule_event": det.get("rule_event"),
                    "fitted_before_sha256": det.get("fitted_before_sha256"),
                    "fitted_sha256": det.get("fitted_sha256")})
    return out


def _owner_changes(evs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The owner's rule changes in this run: `rule-fit-changed` and
    `rule-change-rejected` events from a human source that name a person."""
    from ascender.rules import change
    return [e for e in evs if e.get("kind") in (change.CHANGED, change.REJECTED)
            and e.get("source") in ledger.HUMAN_SOURCES
            and str(e.get("who") or "").strip().lower() not in ledger.NOT_A_PERSON]


def _note_ok(ws: Path, before: Mapping[str, Any], rel: str, old: Mapping[str, str],
             added: list[str], closed: list[str]) -> bool:
    """A rule note may be new (open, or closed in the same run), or an open note closed with
    nothing else in it changed (its text before is in before.json). A run
    prepared before notes were saved there cannot tell a close: no."""
    from ascender.rules import notes
    if not re.match(r"^rules/notes/[a-z0-9][a-z0-9-]*\.md$", rel):
        return False
    text = (Path(ws) / rel).read_text(encoding="utf-8")
    if rel not in old:
        try:
            meta, _b = notes.split(text)
        except (notes.NoteError, yaml.YAMLError):
            return False
        if meta.get("id") == Path(rel).stem:
            added.append(rel)
            return True
        return False
    was = (before.get("notes") or {}).get(rel)
    if was is not None and notes.same_but_closed(was, text):
        closed.append(rel)
        return True
    return False


def _closed_under_rule(ws: Path, ruled: list[Mapping[str, Any]],
                       old: Mapping[str, str]) -> dict[str, str]:
    """{item ID: the result its handled row must name} for the rule-approval
    items that `ascender rules propose` closed when the standing rule
    approved their draft (`ruled`: the approvals this sweep accepts). The
    item is the one propose itself closes (drafts._existing_item: this
    draft, at the approved sha256), and it must be new in this sweep: an
    item from before the sweep was asked of the owner outside it, so its
    close is not the sweep's to wave through."""
    from ascender.rules import drafts
    out = {}
    for r in ruled:
        ref = drafts.folder(ws, r["name"]).relative_to(ws).as_posix()
        iid = drafts._existing_item(ws, drafts.ITEM_KIND, ref, str(r["sha256"]))
        it = inbox.find_item(ws, iid) if iid else None
        if it and Path(it["path"]).relative_to(ws).as_posix() not in old:
            out[iid] = drafts.closed_result(r["event"])
    return out


def _handled_ok(ws: Path, before: Mapping[str, Any], allowed: set[str],
                closed: Mapping[str, str], superseded: Mapping[str, str]) -> bool:
    """inbox/handled.json changed only by new rows: for the owner's items in
    `allowed`, for an item in `closed` marked handled by `ascender rules
    propose` with no answer and the result naming its approval event, or for
    an item in `superseded` marked handled by `ascender rules change` with
    no answer and the result naming the draft that replaced it. No
    row there before changed or went. A run prepared before handled.json was
    saved in before.json cannot tell: no."""
    from ascender.rules import change as change_mod
    from ascender.rules import drafts
    if "handled" not in before:
        return False
    was, now = dict(before["handled"]), inbox.handled(ws)
    if any(now.get(k) != v for k, v in was.items()):
        return False
    for k in set(now) - set(was):
        row = now[k]
        if k in allowed:
            continue
        if k in closed and row.get("by") == drafts.CLOSED_BY and \
                row.get("result") == closed[k] and row.get("answer_digest") is None:
            continue
        if k in superseded and row.get("by") == change_mod.CLOSED_BY and \
                row.get("result") == superseded[k] and row.get("answer_digest") is None:
            continue
        return False
    return True


def _superseded_items(ws: Path, evs: list[dict[str, Any]],
                      owner: list[dict[str, Any]]) -> tuple[dict[str, str], set[str]]:
    """The supersedes of this run that Ascender's own code would write
    (ascender.rules.change._supersede_older): ({item ID: the result its
    handled row must name}, {their event IDs}). A `rule-change-superseded`
    event counts only when the newer draft it names was drafted in this run
    (or approved by the owner in it), for the same pool and rule; the card
    it closes is a rule-change card that asks about the replaced draft, for
    that pool and rule; and that draft can no longer be approved. Any other
    such event, and the row that closes its card, is not the sweep's."""
    from ascender.rules import change as change_mod
    newer = {(str(d.get("name")), str(d.get("sha256")), str(d.get("pool")),
              str(d.get("rule")))
             for d in ([e.get("detail") or {} for e in evs
                        if e.get("kind") == change_mod.DRAFTED] +
                       [e.get("detail") or {} for e in owner
                        if e.get("kind") == change_mod.CHANGED])}
    cards = {str(i.get("item_id")): i for i in inbox.items(ws)}
    items: dict[str, str] = {}
    ids: set[str] = set()
    for e in evs:
        if e.get("kind") != change_mod.SUPERSEDED:
            continue
        det = e.get("detail") or {}
        name, digest = str(det.get("name")), str(det.get("sha256"))
        pool, rule, item = str(det.get("pool")), str(det.get("rule")), str(det.get("item"))
        by_name, by_sha = str(det.get("superseded_by")), str(det.get("superseded_by_sha256"))
        if (by_name, by_sha, pool, rule) not in newer or (name, digest) == (by_name, by_sha):
            continue
        card = cards.get(item)
        if card is None or card.get("pool_id") != pool or \
                change_mod.card_draft(ws, card) != (name, digest, pool, rule):
            continue
        if change_mod.replaced_why(ws, name, digest) is None:
            continue                         # still current: not the sweep's to close
        items[item] = f"replaced by change-{by_name}"
        ids.add(str(e["event_id"]))
    return items, ids


def _fit_chain(ruled: list[Mapping[str, Any]], was: Optional[str],
               now: Optional[str]) -> bool:
    """rules/fitted.yaml changed only by these writes (the standing rule's
    approvals and the owner's rule changes, in event order): each one's
    sha256 before is the one the last left (the first: what the sweep
    found), and the last one's after is the file now. Each write was checked
    to read back as intended when it was made."""
    at = was
    for r in ruled:
        if not at or r.get("fitted_before_sha256") != at:
            return False
        at = r.get("fitted_sha256")
    return bool(at) and at == now


def old_was_draft(before: Mapping[str, Any], rel: str) -> bool:
    """A fact that was there before may change during a sweep only if it was
    a draft then: its draft list in the material says so."""
    return rel in set(before.get("draft_facts") or [])

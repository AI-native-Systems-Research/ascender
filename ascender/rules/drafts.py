"""A cluster rule from draft to approved (plan Phase 8; decision Q9).

    ascender rules propose NAME --by WHO [--why TEXT] [--local]
    ascender rules approve NAME --digest D --who W [--note N]     (chat; the owner)
    ascender rules reject  NAME --digest D --who W [--note N]

A draft is one folder, written by an agent or by hand:

    rules/drafts/rule-<name>/rules/*.yaml    new rules, in the rule pack's format
    rules/drafts/rule-<name>/fitted.yaml     fitted/1: for each pool it is for, the
                                             new rules' fit (state, why, levels)
    rules/drafts/rule-<name>/draft.json      who, why, the pools (written by propose)
    rules/drafts/rule-<name>/replay/<pool>.json   the replay of this draft, per pool

Its sha256 is over its rule files and its fitted.yaml (names and bytes), so
any change to what would be approved makes a new draft.

**Propose** checks it (lint with the pack and the approved rules; only new
rule IDs; a fit for the draft's own rules only, since a level change to an
existing rule waits on the "optimal" step, decision Q13), replays it on
every stored day for each of its pools (`replay.py`, from the saved
replies, into runs/rule-replay/), and, where a question was never saved,
through the local Prometheus when `--local` is given (`promlocal.py`).
Then it writes a `rule-drafted` event and a `rule-approval` inbox item
naming the draft's sha256 and what the replay found. A replay saved for
this draft is reused only while it covers the days stored now; after a new
day is stored, propose replays again (else "propose again" could never
help).

**Under the standing rule** (findings guide design, owner 2026-11-25: "a
sweep rule is approved by Ascender once its replay on every stored day is
complete and clean; a bad rule only makes noisy flags, which you can see
and turn off"), propose then asks ascender.standing_rule.check_sweep_rule,
which alone decides. When it says yes, Ascender approves the draft itself
instead of writing the item: the same writes as the owner's approval (one
code path, `_approve`), the approved file's header naming the standing
rule and its event, and a `rule-approved` event with source
`standing-rule`, who `ascender`, and the event that turned the rule on.
An open item already asking about this very draft is marked handled. When
it says no (the rule is off, a day was left at "reply not recorded", a day
was stored since the replay, any gap), propose asks the owner exactly as
before, and says why the rule did not approve it. The rule never approves a
draft the owner rejected, or one whose item the owner has answered and
that waits to be acted on: the owner's own say comes first.

**Approve** by the owner: in chat (refused while unattended) or by
answering the item. It needs a complete replay of this very draft (every
stored day ran, and no day is left at "reply not recorded"). It writes
rules/approved/<name>.yaml, adds the fit entries to rules/fitted.yaml (a
text insert: the file's comments stay; refused if the result would not
read back as exactly the old fit plus the new entries), and writes a
`rule-approved` event. Every check runs before the first write, so a
refused approval leaves no file behind. The next tick runs the rule
(`ascender detect` passes rules/approved/ to the rule pack). Reject writes
`rule-rejected` and changes no rule file. `decide` stays the owner's only:
it refuses any source but chat, the inbox or the page.

An approval counts (`_approved`, `decide`'s "already", `status`) when it
came from the owner, or from the standing rule and
standing_rule.stood says the rule was the rule's to give (the event it
names turned the rule on for sweep rules, and it was not turned off
before). A `standing-rule` approval that does not stand is not counted.

Levels in a draft are hand-picked or typical, never targets (Q11, Q13,
R16); the item says so. Every step is safe to run twice.
"""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import tempfile
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

import yaml

from ascender import inbox, ledger, standing_rule, unattended
from ascender.rules import discover, replay as rp
from detectors.core import facts, files, scope

DRAFTS = Path("rules", "drafts")
PREFIX = "rule-"
SCHEMA = "rule-draft/1"
ITEM_KIND = "rule-approval"
#: Who marks a rule-approval item handled when the standing rule approved
#: its draft (`_under_rule`). The sweep's finish checks the row against it.
CLOSED_BY = "ascender rules propose"
REPLAY_ROOT = Path("runs", "rule-replay")
_NAME = re.compile(r"^[a-z0-9][a-z0-9-]{0,62}$")
LEVELS_NOTE = ("The levels in this draft are hand-picked or typical values, not targets. "
               "Choosing optimal levels is a later step that is not built yet (decision "
               "Q13); approving this rule does not make its levels optimal.")


class DraftError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# The draft folder
# --------------------------------------------------------------------------- #


def folder(ws: Path, name: str) -> Path:
    if not _NAME.match(str(name or "")):
        raise DraftError(f"{name!r} is not a draft name (lowercase letters, digits, dashes)")
    return Path(ws) / DRAFTS / f"{PREFIX}{name}"


def _rel(ws: Path, p: Path) -> str:
    return str(Path(p).relative_to(Path(ws))).replace("\\", "/")


def rule_files(d: Path) -> list[Path]:
    return sorted(p for p in (d / "rules").glob("*.yaml") if p.is_file() and not p.is_symlink())


def sha(d: Path) -> str:
    """sha256 over the draft's rule files and fitted.yaml: what is approved."""
    h = hashlib.sha256()
    for p in rule_files(d) + [d / "fitted.yaml"]:
        if p.is_file():
            h.update(_rel(d, p).encode("utf-8") + b"\0")
            h.update(p.read_bytes() + b"\0")
    return h.hexdigest()


def write(ws: Path, name: str, *, rules: Sequence[Mapping[str, Any]],
          fits: Mapping[str, Mapping[str, Mapping[str, Any]]]) -> dict[str, Any]:
    """Write a draft folder (what an agent or the sweep does). `fits`: pool ->
    rule ID -> fit. A draft the owner approved is not rewritten. Safe twice."""
    d = folder(ws, name)
    if _approved(ws, name) is not None:
        raise DraftError(f"rule-{name} is approved; draft the next change under a new name")
    rtext = yaml.safe_dump([dict(r) for r in rules], sort_keys=False)
    ftext = yaml.safe_dump({"schema": facts.FITTED_SCHEMA, "pools": {
        str(p): {"rules": {str(k): dict(v) for k, v in rs.items()}} for p, rs in fits.items()}},
        sort_keys=False)
    written = False
    for p, text in ((d / "rules" / f"{name}.yaml", rtext), (d / "fitted.yaml", ftext)):
        if not p.is_file() or p.read_text(encoding="utf-8") != text:
            p.parent.mkdir(parents=True, exist_ok=True)
            files.atomic_write_text(p, text)
            written = True
    return {"folder": _rel(ws, d), "sha256": sha(d), "written": written}


def load(ws: Path, name: str) -> dict[str, Any]:
    """The draft's rules, fit and pools, checked. DraftError when wrong."""
    ws = Path(ws)
    d = folder(ws, name)
    if not d.is_dir() or d.is_symlink():
        raise DraftError(f"no draft folder {_rel(ws, d)}")
    rfiles = rule_files(d)
    if not rfiles:
        raise DraftError(f"{_rel(ws, d)}/rules/ holds no rule file (*.yaml)")
    rules: list[dict[str, Any]] = []
    for p in rfiles:
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or []
        if not isinstance(doc, list) or not all(isinstance(r, Mapping) for r in doc):
            raise DraftError(f"{_rel(ws, p)}: a rule file is a YAML list of rules")
        rules += [dict(r) for r in doc]
    ids = [str(r.get("id") or "") for r in rules]
    if "" in ids or len(set(ids)) != len(ids):
        raise DraftError("every draft rule needs an id, and no id twice")
    fpath = d / "fitted.yaml"
    if not fpath.is_file():
        raise DraftError(f"{_rel(ws, fpath)} is missing: say each pool's fit for the new rules")
    fit = yaml.safe_load(fpath.read_text(encoding="utf-8"))
    if not isinstance(fit, Mapping) or not isinstance(fit.get("pools"), Mapping) \
            or not fit["pools"]:
        raise DraftError(f"{_rel(ws, fpath)}: fitted/1 with at least one pool")
    cluster = scope.load_cluster(ws / "cluster.yaml")
    pools = sorted(str(p) for p in fit["pools"])
    problems = []
    for pid in pools:
        if pid not in cluster.pool_ids():
            problems.append(f"pool {pid!r} is not in cluster.yaml")
            continue
        entry = fit["pools"][pid] or {}
        extra = sorted(set(entry) - {"rules"})
        if extra:
            problems.append(f"pools.{pid}: a rule draft sets only rules, not {', '.join(extra)}")
        try:
            facts.fitting_from_dict(fit, pid, _rel(ws, fpath))
        except facts.FactsError as exc:
            problems.append(str(exc))
            continue
        other = sorted(set((entry.get("rules") or {})) - set(ids))
        if other:
            problems.append(
                f"pools.{pid} fits {', '.join(other)}, which this draft does not add. A level "
                "change to an existing rule waits on the \"optimal\" step (decision Q13); "
                "a draft fits its own new rules only")
        unfit = sorted(set(ids) - set(entry.get("rules") or {}))
        if unfit:
            problems.append(f"pools.{pid} has no fit for {', '.join(unfit)}")
    problems += _collisions(ws, name, ids)
    lint = _lint(ws, name, d)
    problems += [f"lint: {e}" for e in lint]
    if problems:
        raise DraftError(f"rule-{name}: " + "; ".join(problems))
    return {"name": name, "folder": d, "rules": rules, "ids": ids, "fit": fit,
            "pools": pools, "sha256": sha(d), "cluster_id": cluster.cluster_id}


def _pack_ids() -> set[str]:
    return {str(r.get("id")) for r in rp._rule_entries(rp.PACK_RULES)}


def _collisions(ws: Path, name: str, ids: Sequence[str]) -> list[str]:
    out = []
    pack = _pack_ids() & set(ids)
    if pack:
        out.append(f"{', '.join(sorted(pack))} is a rule pack rule. A changed pack rule is a "
                   "code change to the pack, not an approved cluster rule")
    mine = approved_path(ws, name)
    for p in facts.approved_rule_files(ws):
        if p == mine:
            continue
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or []
        theirs = {str(r.get("id")) for r in doc if isinstance(r, Mapping)} & set(ids)
        if theirs:
            out.append(f"{', '.join(sorted(theirs))} is already approved in {_rel(ws, p)}")
    return out


def _lint(ws: Path, name: str, d: Path) -> list[str]:
    from detectors.rule_pack import run_rules
    with tempfile.TemporaryDirectory(prefix="ascender-rule-draft-") as tmp:
        extra = Path(tmp)
        mine = approved_path(ws, name)
        for p in facts.approved_rule_files(ws):
            if p != mine:
                shutil.copyfile(p, extra / p.name)
        for p in rule_files(d):
            shutil.copyfile(p, extra / f"zz-draft-{p.name}")
        res = run_rules._lint_pass(rp.PACK_RULES, extra_dir=extra)
    return [] if res.get("ok") else [str(e) for e in res.get("errors") or ["lint failed"]]


def approved_path(ws: Path, name: str) -> Path:
    return Path(ws) / facts.APPROVED_RULES_DIR / f"{name}.yaml"


# --------------------------------------------------------------------------- #
# Propose: replay on every stored day, then ask
# --------------------------------------------------------------------------- #


def _replay_pool(ws: Path, dr: Mapping[str, Any], pid: str, *, local: bool,
                 say: Callable[[str], None]) -> dict[str, Any]:
    d, digest, name = dr["folder"], dr["sha256"], dr["name"]
    root = Path(ws) / REPLAY_ROOT / f"{name}-{pid}-{digest[:12]}"
    saved = root / "saved"
    if (saved / "replay.json").is_file():
        old = json.loads((saved / "replay.json").read_text(encoding="utf-8"))
        if list(old.get("days") or []) != discover.stored_days(ws, need="replies/replies.jsonl"):
            shutil.rmtree(root)                   # a day was stored since: replay again (ours)
    if not (saved / "replay.json").is_file():
        if saved.exists():
            shutil.rmtree(saved)                  # a run that stopped half way (ours)
        rp.replay(ws, pid, scratch=saved, rules=d / "rules", fitted=d / "fitted.yaml",
                  say=say)
    res = json.loads((saved / "replay.json").read_text(encoding="utf-8"))
    days = list(res["days"])
    not_ran = [x["day"] for x in res["by_day"] if not x["ran"]]
    not_rec = sorted({day for s in res["summary"].values() for day in s["reply_not_recorded_on"]})
    out: dict[str, Any] = {
        "schema": "rule-draft-replay/1", "pool_id": pid, "sha256": digest,
        "days": days, "saved_replies": {"scratch": _rel(ws, saved), "summary": res["summary"],
                                        "did_not_run_on": not_ran,
                                        "reply_not_recorded_on": not_rec},
        "local": None}
    if not_rec and local:
        from ascender.rules import promlocal
        lroot = root / "local"
        if not (lroot / "replay-local.json").is_file():
            if lroot.exists():
                shutil.rmtree(lroot)
            promlocal.replay_local(ws, pid, scratch=lroot, rules=d / "rules",
                                   fitted=d / "fitted.yaml", days=not_rec, say=say)
        loc = json.loads((lroot / "replay-local.json").read_text(encoding="utf-8"))
        out["local"] = {"scratch": _rel(ws, lroot), "summary": loc["summary"],
                        "days": loc["days"], "check_summary": loc["check_summary"],
                        "metrics_with_no_raw_data": loc["metrics_with_no_raw_data"],
                        "did_not_run_on": [x["day"] for x in loc["by_day"] if not x["ran"]]}
    gaps = []
    if not days:
        gaps.append("no stored day has saved replies")
    if not_ran:
        gaps.append(f"the rule pack wrote no output on {', '.join(not_ran)}")
    left = not_rec
    if out["local"] is not None:
        loc_ran = set(out["local"]["days"]) - set(out["local"]["did_not_run_on"])
        left = [x for x in not_rec if x not in loc_ran]
    if left:
        gaps.append(f"a question was never saved on {', '.join(left)}: propose again with "
                    "--local (the local Prometheus loaded with the stored raw data)")
    out["complete"] = not gaps
    out["gaps"] = gaps
    files.atomic_write_text(d / "replay" / f"{pid}.json",
                            json.dumps(out, indent=1, sort_keys=True) + "\n")
    return out


def _fired(doc: Mapping[str, Any], rid: str) -> tuple[list[str], list[str]]:
    s = doc["saved_replies"]["summary"].get(rid) or {}
    fired = list(s.get("fired_on") or [])
    if doc.get("local"):
        fired += (doc["local"]["summary"].get(rid) or {}).get("fired_on") or []
    return sorted(set(fired)), list(s.get("differs_from_record_on") or [])


def propose(ws: Path, name: str, *, by: str, why: Optional[str] = None, local: bool = False,
            say: Callable[[str], None] = lambda s: None) -> dict[str, Any]:
    """Check, replay on every stored day for each pool, write the event, then
    approve it under the standing rule when its check says the replay is
    clean ("item" None, "approval" set), or else write the owner's item, as
    before the rule ("standing_rule" says why the rule did not approve it).
    Safe to run twice (a replay of the same draft is reused while no day was
    stored since)."""
    ws = Path(ws)
    dr = load(ws, name)
    d = dr["folder"]
    meta_p = d / "draft.json"
    meta = json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.is_file() else {}
    meta = {"schema": SCHEMA, "name": name, "why": why or meta.get("why"),
            "drafted_by": meta.get("drafted_by") or by, "pools": dr["pools"],
            "rules": dr["ids"]}
    if meta != (json.loads(meta_p.read_text(encoding="utf-8")) if meta_p.is_file() else None):
        files.atomic_write_text(meta_p, json.dumps(meta, indent=1, sort_keys=True) + "\n")
    replays = {pid: _replay_pool(ws, dr, pid, local=local, say=say) for pid in dr["pools"]}
    complete = all(r["complete"] for r in replays.values())
    pool_id = dr["pools"][0] if len(dr["pools"]) == 1 else ledger.CLUSTER
    digest = dr["sha256"]
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        "rule-drafted", who=by, source="agent", cluster_id=dr["cluster_id"], pool_id=pool_id,
        key=["rule", name, digest],
        detail={"draft": _rel(ws, d), "rules": dr["ids"], "pools": dr["pools"],
                "sha256": digest, "why": meta["why"], "replay_complete": complete,
                "replays": {p: _rel(ws, d / "replay" / f"{p}.json") for p in replays}})])
    out = {"name": name, "folder": _rel(ws, d), "sha256": digest, "rules": dr["ids"],
           "pools": dr["pools"], "replays": replays, "complete": complete}
    ruled = _under_rule(ws, dr, by=by)
    if ruled["approval"] is not None:
        return dict(out, item=None, approval=ruled["approval"], standing_rule=ruled["why"])
    why = ruled.get("why_asks")
    item = _ask(ws, dr, meta, replays, by=by, pool_id=pool_id,
                why=standing_rule.why_lines(why))
    return dict(out, item=item, approval=None, standing_rule=ruled["why"], why_asks=why)


def _owner_said(ws: Path, name: str, ref: str, digest: str) -> Optional[str]:
    """Why the owner's own say about this very draft comes before the
    standing rule, or None: they rejected it, or they answered its item and
    the answer waits to be acted on (`ascender inbox apply`)."""
    for e in _events(ws):
        det = e.get("detail") or {}
        if e.get("kind") == "rule-rejected" and det.get("name") == name and \
                det.get("sha256") == digest and e.get("source") in ledger.HUMAN_SOURCES:
            return f"you rejected this draft ({e.get('event_id')}), so it is not approved"
    iid = _existing_item(ws, ITEM_KIND, ref, digest)
    if iid and inbox.status(ws, {"item_id": iid}) == "answered":
        return f"your answer to item {iid} waits to be acted on, so the choice is yours"
    return None


def _under_rule(ws: Path, dr: Mapping[str, Any], *, by: str) -> dict[str, Any]:
    """Approve the draft under the standing rule when
    standing_rule.check_sweep_rule says its replay is clean (findings guide
    design, owner 2026-11-25). {"approval": what was approved or None,
    "why": one line a person reads}. The check reads the replay docs as
    saved in replay/<pool>.json and the days stored now, so what it judges is
    what the owner would see. Nothing here decides what qualifies: only the
    check does. Safe twice: an approval already given under the rule for this
    sha256 is returned as it is."""
    d, digest, name = dr["folder"], dr["sha256"], dr["name"]
    ref = _rel(ws, d)
    had = _approved(ws, name)
    if had is not None:
        det = had.get("detail") or {}
        if had.get("source") == standing_rule.SOURCE and det.get("sha256") == digest:
            return {"approval": _approval_of(had, "already"),
                    "why": f"already approved by Ascender under the standing rule "
                           f"({had['event_id']})"}
        return {"approval": None,
                "why": f"rule-{name} was approved before ({had['event_id']}); the standing "
                       "rule does not approve it again"}
    said = _owner_said(ws, name, ref, digest)
    if said:
        return {"approval": None, "why": f"asks you: {said}"}
    replays: dict[str, Optional[dict[str, Any]]] = {}
    for pid in dr["pools"]:
        p = d / "replay" / f"{pid}.json"
        try:
            replays[pid] = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None
        except ValueError:
            replays[pid] = None
    grant = standing_rule.check_sweep_rule(
        ws, name=name, draft_sha256=digest, pools=dr["pools"], replays=replays,
        stored_days=discover.stored_days(ws, need="replies/replies.jsonl"))
    if not grant.ok:
        return {"approval": None, "why": grant.text(), "why_asks": grant.explain()}
    rec = grant.record()
    head = (f"# Approved by Ascender under the standing rule {rec['rule_by']} turned on on "
            f"{str(rec['rule_on_at'])[:10]} (event {rec['rule_event']}), on "
            f"{ledger.now_text()[:10]}, from {ref} (sha256 {digest}).\n# Its replay was clean "
            "on every stored day. Its fit is in rules/fitted.yaml. Levels are hand-picked or "
            "typical, not targets (Q13).\n")
    try:
        ev = _approve(ws, dr, who=standing_rule.WHO, source=standing_rule.SOURCE, head=head,
                      key=["standing-rule", "approve", name, digest], item=None, note=None,
                      extra={"rule_event": rec["rule_event"], "rule_by": rec["rule_by"],
                             "rule_on_at": rec["rule_on_at"], "why": rec["why"],
                             "step": rec["step"], "proposed_by": by})
    except DraftError as exc:
        return {"approval": None, "why": f"asks you: the standing rule could not approve it "
                                         f"({exc})"}
    old = _existing_item(ws, ITEM_KIND, ref, digest)
    if old and inbox.status(ws, {"item_id": old}) == "open":
        inbox.mark_handled(ws, old, by=CLOSED_BY, result=closed_result(ev["event_id"]),
                           answer_digest=None)
    return {"approval": _approval_of(ev, "approved"), "why": grant.text()}


def closed_result(event_id: str) -> str:
    """The result of the handled row for an item the standing rule's
    approval (`event_id`) made pointless."""
    return f"approved by Ascender under the standing rule ({event_id})"


def _approval_of(ev: Mapping[str, Any], state: str) -> dict[str, Any]:
    det = ev.get("detail") or {}
    return {"state": state, "event": ev["event_id"], "source": ev.get("source"),
            "who": ev.get("who"), "approved_file": det.get("approved_file"),
            "rule_event": det.get("rule_event")}


def _existing_item(ws: Path, kind: str, ref: str, digest: str) -> Optional[str]:
    for it in inbox.items(ws):
        if it.get("kind") == kind and list(it.get("refs") or []) == [ref] and \
                f"Draft sha256: `{digest}`" in Path(it["path"]).read_text(encoding="utf-8"):
            return str(it["item_id"])
    return None


def _ask(ws: Path, dr: Mapping[str, Any], meta: Mapping[str, Any],
         replays: Mapping[str, Mapping[str, Any]], *, by: str, pool_id: str,
         why: Sequence[str] = ()) -> str:
    """The owner's item for this draft. `why`: the "Why this asks you"
    block (standing_rule.why_lines), when the standing rule's check is the
    reason it asks (issue #36)."""
    d, digest, name = dr["folder"], dr["sha256"], dr["name"]
    ref = _rel(ws, d)
    old = _existing_item(ws, ITEM_KIND, ref, digest)
    if old:
        return old
    lines = [f"An agent drafted the cluster rule(s) {', '.join(f'`{i}`' for i in dr['ids'])} "
             f"in `{ref}`, for pool(s) {', '.join(dr['pools'])}.", ""]
    if meta.get("why"):
        lines += [f"Why: {meta['why']}", ""]
    lines += [f"Draft sha256: `{digest}`", "", "## Replay on every stored day", ""]
    for pid, r in replays.items():
        days = r["days"]
        lines.append(f"Pool `{pid}`, {len(days)} stored day(s)"
                     + (f" ({days[0]} .. {days[-1]})" if days else "") + ":")
        for rid in dr["ids"]:
            fired, differs = _fired(r, rid)
            lines.append(f"- `{rid}` fired on {len(fired)} of {len(days)} day(s)"
                         + (f": {', '.join(fired)}" if fired else ""))
        if r["local"]:
            cs = r["local"]["check_summary"]
            lines.append(f"- the local Prometheus answered {cs['exact']['same']} of "
                         f"{cs['exact']['asked']} saved counter questions the same")
        for g in r["gaps"]:
            lines.append(f"- NOT COMPLETE: {g}")
        lines.append(f"- details: `{_rel(ws, d / 'replay' / f'{pid}.json')}`")
        lines.append("")
    lines += [LEVELS_NOTE, ""]
    for p in rule_files(d) + [d / "fitted.yaml"]:
        lines += [f"`{_rel(ws, p)}`:", "", "```yaml", p.read_text(encoding="utf-8").rstrip(),
                  "```", ""]
    if why:
        lines += list(why) + [""]
    lines += ["Approved, the rule file goes to `rules/approved/" + name + ".yaml` and the fit "
              "entries are added to `rules/fitted.yaml`; the next tick runs it.", "",
              f"In chat instead: `ascender rules approve {name} --digest {digest[:12]} --who "
              "<you>` (or `reject`). If the draft changes, this item no longer approves it."]
    ipath, _new = inbox.write_item(
        ws, day=ledger.now_text()[:10], kind=ITEM_KIND, key=[name, digest[:12]],
        title=f"Approve the cluster rule draft {name}?", body="\n".join(lines),
        choices=[{"choice": "approve", "means": "the rules and their fit go into use as drafted"},
                 {"choice": "reject", "means": "nothing goes into use; the draft stays as a "
                                               "record"}],
        cluster_id=dr["cluster_id"], pool_id=pool_id, refs=[ref], created_by=by)
    return ipath.stem


# --------------------------------------------------------------------------- #
# The owner's choice
# --------------------------------------------------------------------------- #


def _events(ws: Path) -> list[dict[str, Any]]:
    return ledger.read(ledger.workspace_events(ws))


def by_rule(ws: Path, e: Mapping[str, Any]) -> bool:
    """A `rule-approved` event from the standing rule that was the rule's to
    give: the event it names turned the rule on for sweep rules, before this
    approval, and the rule was not turned off in between (standing_rule.stood).
    A forged one, or one after the rule was turned off, is not counted."""
    if e.get("kind") != "rule-approved" or e.get("source") != standing_rule.SOURCE:
        return False
    ok, _why = standing_rule.stood(ws, (e.get("detail") or {}).get("rule_event"),
                                   at=e.get("at"), step=standing_rule.SWEEP_RULE)
    return ok


def _counts(ws: Path, e: Mapping[str, Any]) -> bool:
    """An approval or rejection that counts: the owner's, or the standing
    rule's when it stood."""
    return e.get("source") in ledger.HUMAN_SOURCES or by_rule(ws, e)


def _approved(ws: Path, name: str) -> Optional[dict[str, Any]]:
    for e in reversed(_events(ws)):
        if e.get("kind") == "rule-approved" and (e.get("detail") or {}).get("name") == name \
                and _counts(ws, e):
            return e
    return None


def _human(source: str, who: Optional[str], what: str,
           environ: Optional[Mapping[str, str]]) -> str:
    if source not in ledger.HUMAN_SOURCES:
        raise DraftError(f"{what}: only the owner does this, in chat, the inbox or the page")
    if source in ledger.LIVE_SOURCES:
        unattended.refuse_if_set(what, environ)
    who = str(who or "").strip()
    if not who:
        raise DraftError(f"{what}: say who chose (--who)")
    if who.lower() in ("tick", "agent", "ascender"):
        raise DraftError(f"{what}: `{who}` is not a person")
    return who


def merge_fit_text(text: str, add: Mapping[str, Mapping[str, Mapping[str, Any]]]) -> str:
    """rules/fitted.yaml's text with new rule entries inserted at the end of
    each pool's `rules:` block. Comments stay. DraftError unless the result
    reads back as exactly the old fit plus the new entries."""
    old = yaml.safe_load(text)
    want = json.loads(json.dumps(old, default=str))
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"

    def indent(s: str) -> int:
        return len(s) - len(s.lstrip(" "))

    def content(s: str) -> bool:
        return bool(s.strip()) and not s.lstrip().startswith("#")

    inserts: list[tuple[int, str]] = []
    for pid, rules in add.items():
        have = ((want.get("pools") or {}).get(pid) or {}).get("rules")
        if not isinstance(have, dict):
            raise DraftError(f"rules/fitted.yaml: pool {pid!r} has no `rules:` block")
        for rid, fit in rules.items():
            have[rid] = json.loads(json.dumps(fit, default=str))
        try:
            top = next(i for i, s in enumerate(lines) if re.match(r"^pools:\s*(#.*)?$", s))
            pl = next(i for i in range(top + 1, len(lines))
                      if content(lines[i]) and indent(lines[i]) > 0
                      and re.match(rf"^\s+['\"]?{re.escape(pid)}['\"]?:\s*(#.*)?$", lines[i]))
            pin = indent(lines[pl])
            rl = next(i for i in range(pl + 1, len(lines))
                      if content(lines[i]) and (indent(lines[i]) <= pin or
                                                re.match(r"^\s+rules:\s*(#.*)?$", lines[i])))
        except StopIteration:
            raise DraftError(f"rules/fitted.yaml: no block `rules:` under pool {pid!r} "
                             "found to add to") from None
        if indent(lines[rl]) <= pin:
            raise DraftError(f"rules/fitted.yaml: pool {pid!r} has no `rules:` block")
        rin = indent(lines[rl])
        end = next((i for i in range(rl + 1, len(lines))
                    if content(lines[i]) and indent(lines[i]) <= rin), len(lines))
        while end > rl + 1 and not content(lines[end - 1]):
            end -= 1                              # keep a comment or blank line after it
        child = next((indent(lines[i]) for i in range(rl + 1, end) if content(lines[i])),
                     rin + 2)
        block = yaml.safe_dump({str(k): dict(v) for k, v in rules.items()}, sort_keys=False,
                               default_flow_style=False, allow_unicode=True)
        inserts.append((end, "".join(" " * child + s + "\n" for s in block.splitlines())))
    for at, block in sorted(inserts, reverse=True):
        lines.insert(at, block)
    new = "".join(lines)
    if json.loads(json.dumps(yaml.safe_load(new), default=str)) != want:
        raise DraftError("rules/fitted.yaml: adding the entries as text would not give the "
                         "old fit plus the new entries; add them by hand")
    return new


def decide(ws: Path, name: str, choice: str, *, digest: str, who: str, source: str,
           note: Optional[str] = None, item: Optional[str] = None,
           environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """The owner approves or rejects a rule draft, named by its sha256 (12+
    characters). Safe to run twice. The owner's only: any source but chat,
    the inbox or the page is refused, the standing rule's included (it
    approves in propose, through the same writes). A draft already approved
    under the standing rule (and it stood) is "already"."""
    if choice not in ("approve", "reject"):
        raise DraftError("the choice is approve or reject")
    who = _human(source, who, f"{choice} a cluster rule", environ)
    ws = Path(ws)
    d = folder(ws, name)
    want = str(digest or "").strip().lower()
    for e in reversed(_events(ws)):
        det = e.get("detail") or {}
        if e.get("kind") in ("rule-approved", "rule-rejected") and det.get("name") == name \
                and _counts(ws, e):
            if len(want) >= 12 and str(det.get("sha256", "")).startswith(want):
                return {"state": "already", "name": name, "event": e["event_id"],
                        "was": e["kind"]}
            if e["kind"] == "rule-approved":
                raise DraftError(f"rule-{name} is already approved (sha256 "
                                 f"{str(det.get('sha256'))[:12]}...); a change is a new draft")
            break
    if not d.is_dir():
        raise DraftError(f"no draft folder {_rel(ws, d)}")
    now = sha(d)
    if len(want) < 12 or not now.startswith(want):
        raise DraftError(f"rule-{name} changed since it was asked (its sha256 is {now[:12]}..., "
                         f"the answer names {want or 'none'}); answer the newer item")
    cid = scope.load_cluster(ws / "cluster.yaml").cluster_id
    if choice == "reject":
        ev = ledger.make("rule-rejected", who=who, source=source, cluster_id=cid,
                         pool_id=ledger.CLUSTER, key=["reject", name, now],
                         detail={"name": name, "draft": _rel(ws, d), "sha256": now,
                                 "item": item, "note": note})
        ledger.append(ledger.workspace_events(ws), [ev])
        return {"state": "rejected", "name": name, "event": ev["event_id"]}
    dr = load(ws, name)
    gaps = []
    for pid in dr["pools"]:
        p = d / "replay" / f"{pid}.json"
        r = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None
        if r is None or r.get("sha256") != now:
            gaps.append(f"pool {pid}: no replay of this draft (run `ascender rules propose "
                        f"{name}`)")
        elif not r.get("complete"):
            gaps.append(f"pool {pid}: " + "; ".join(r.get("gaps") or ["replay not complete"]))
        elif r["days"] != discover.stored_days(ws, need="replies/replies.jsonl"):
            gaps.append(f"pool {pid}: a day was stored after the replay; propose again")
    if gaps:
        raise DraftError(f"rule-{name} is not replayed on every stored day: " + "; ".join(gaps))
    head = (f"# Approved by {who} ({source}) on {ledger.now_text()[:10]}, from "
            f"{_rel(ws, d)} (sha256 {now}).\n# Its fit is in rules/fitted.yaml. "
            "Levels are hand-picked or typical, not targets (Q13).\n")
    ev = _approve(ws, dr, who=who, source=source, head=head, key=["approve", name, now],
                  item=item, note=note)
    return {"state": "approved", "name": name, "event": ev["event_id"],
            "approved_file": ev["detail"]["approved_file"]}


def _approve(ws: Path, dr: Mapping[str, Any], *, who: str, source: str, head: str,
             key: Sequence[Any], item: Optional[str], note: Optional[str],
             extra: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """The writes of an approval, the owner's (decide) or the standing
    rule's (propose): one path, so both get the same checks. Every check
    runs before the first write. The rule file goes to rules/approved/, the
    fit entries into rules/fitted.yaml (as text; refused unless it reads back
    as exactly the old fit plus the new entries), then the `rule-approved`
    event. Its detail names fitted.yaml's sha256 before and after, so the
    sweep's check can tell that the file changed by these inserts only.
    All of it runs under rules.change.fitted_locked, as an adopted fit and
    an approved change do, so a write between the read and the write is
    never lost (issue #475)."""
    from ascender.rules import change as rc   # change imports drafts at module level
    with rc.fitted_locked(ws):                # read, check and write as one (issue #475)
        name, d, now = dr["name"], dr["folder"], dr["sha256"]
        # The rule file.
        target = approved_path(ws, name)
        write_rules = not target.exists()
        if not write_rules:
            doc = yaml.safe_load(target.read_text(encoding="utf-8")) or []
            if doc != dr["rules"]:
                raise DraftError(f"{_rel(ws, target)} is there and differs from the draft")
        # The fit.
        fpath = facts.fitted_path(ws)
        text = fpath.read_text(encoding="utf-8")
        cur = yaml.safe_load(text)
        add: dict[str, dict[str, Any]] = {}
        for pid in dr["pools"]:
            have = ((cur.get("pools") or {}).get(pid) or {}).get("rules") or {}
            for rid, fit in dr["fit"]["pools"][pid]["rules"].items():
                if rid in have:
                    if json.loads(json.dumps(have[rid], default=str)) != \
                            json.loads(json.dumps(fit, default=str)):
                        raise DraftError(f"rules/fitted.yaml already fits {rid} for {pid}, "
                                         "differently from the draft")
                    continue
                add.setdefault(pid, {})[rid] = fit
        new = None
        if add:
            new = merge_fit_text(text, add)
            for pid in dr["pools"]:
                facts.fitting_from_dict(yaml.safe_load(new), pid, "rules/fitted.yaml")
        from ascender import owner_files
        before_bytes = fpath.read_bytes()
        before = hashlib.sha256(before_bytes).hexdigest()
        if write_rules:
            target.parent.mkdir(parents=True, exist_ok=True)
            files.atomic_write_text(target, head + yaml.safe_dump(dr["rules"], sort_keys=False))
        if new is not None:
            files.atomic_write_text(fpath, new)
        ev = ledger.make(
            "rule-approved", who=who, source=source, cluster_id=dr["cluster_id"],
            pool_id=dr["pools"][0] if len(dr["pools"]) == 1 else ledger.CLUSTER,
            key=list(key),
            detail={"name": name, "draft": _rel(ws, d), "sha256": now, "rules": dr["ids"],
                    "pools": dr["pools"], "approved_file": _rel(ws, target),
                    "approved_sha256": hashlib.sha256(target.read_bytes()).hexdigest(),
                    "fitted_before_sha256": before,
                    "fitted_sha256": hashlib.sha256(fpath.read_bytes()).hexdigest(),
                    owner_files.KEY: [owner_files.stamp(ws, fpath, before_bytes)],
                    "item": item, "note": note, **dict(extra or {})})
        ledger.append(ledger.workspace_events(ws), [ev])
        return ev


def answer(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any],
           environ: Optional[Mapping[str, str]] = None) -> str:
    """Act on the owner's answer to a rule-approval item."""
    refs = list(item.get("refs") or [])
    if len(refs) != 1 or not Path(refs[0]).name.startswith(PREFIX):
        raise DraftError("the item names no rule draft")
    name = Path(refs[0]).name[len(PREFIX):]
    text = Path(str(item.get("path") or inbox.inbox_dir(ws) / f"{item['item_id']}.md")) \
        .read_text(encoding="utf-8")
    m = re.search(r"^Draft sha256: `([0-9a-f]{64})`$", text, re.MULTILINE)
    if not m:
        raise DraftError(f"item {item['item_id']} names no draft sha256")
    res = decide(ws, name, ans["choice"], digest=m.group(1), who=ans["who"], source=ans.get("source") or "inbox",
                 note=ans.get("note"), item=str(item["item_id"]), environ=environ)
    return f"rule-{name}: {res['state']}"


def status(ws: Path) -> list[dict[str, Any]]:
    """Every rule draft and where it stands. Only an approval or rejection
    that counts (`_counts`, as for `_approved` and `decide`) is shown: the
    owner's, or the standing rule's when it stood. An approval under the
    standing rule shows as "approved by Ascender under the standing rule";
    any other source is left out."""
    out = []
    root = Path(ws) / DRAFTS
    evs = _events(ws)
    for d in sorted(root.glob(f"{PREFIX}*")) if root.is_dir() else []:
        if not d.is_dir():
            continue
        name = d.name[len(PREFIX):]
        now = sha(d)
        mine = [e for e in evs if (e.get("detail") or {}).get("name") == name
                and e.get("kind") in ("rule-approved", "rule-rejected")
                and _counts(ws, e)]
        state = "draft"
        if mine:
            last = mine[-1]
            same = last["detail"].get("sha256") == now
            state = ("approved" if last["kind"] == "rule-approved" else "rejected") + \
                (" by Ascender under the standing rule"
                 if last.get("source") == standing_rule.SOURCE else "") + \
                ("" if same else " (the draft changed after)")
        out.append({"name": name, "folder": _rel(ws, d), "sha256": now, "state": state})
    return out

"""Put a pool's drafted baselines in use, and keep early ones up to date.

    ascender rules baselines-adopt --pool P [--draft FILE]
    ascender rules baselines-adopt approve --pool P [--draft FILE] --digest CODE --who NAME
                                           --quote "..."
    ascender rules baselines-refresh [--pool P] [--dry-run]

Until now the owner approved a baselines draft by copying entries from
baselines/<pool>/drafts/rule-pack.yaml into baselines/<pool>/rule-pack.yaml
by hand, and nothing ever drafted them again. The owner (2026-12-09) wants
rough baselines at once on a fresh cluster, improved as days come in.

**Adopt.** The first form changes nothing: it says what would change and
gives a short code, the first 12 characters of a sha256 over the pool, the
draft's bytes, the current file's bytes and the plan. The second form
writes it, on the owner's yes with that code (source `chat`), and is
refused unattended. The inbox's `baselines-update` item and the standing
rule's `baselines-refresh` step use the same write.

What is taken: each draft entry that differs from the file, except an entry
a person wrote. An entry is Ascender's when it is exactly what the newest
`baselines-adopted` event wrote for that rule; any other entry that is
there was written or edited by a person, and is kept (`kept`, with why).
A rule in the file and not in the draft stays. The file is written whole
(a dated copy of the old one is kept as `rule-pack.yaml.bak-<day>`), it
must load (facts.baselines_from_dict), and one `baselines-adopted` event
says who, the source, what changed, what was kept, the entries written and
both files' sha256. Nothing changes when nothing would.

**Refresh.** Run in the moving-on run, after `ascender cluster pick-up`.
For each declared pool whose baselines file is there and still learning
(no entries yet, or an early one: under 7 days or from part of a day):
draft again from the stored days (ascender.rules.baselines.learn), and
take only the rules that are missing or early in the file. A rule with a
week of baseline is the owner's from then on: refresh never changes it.
With the standing rule's `baselines-refresh` step on, Ascender adopts the
draft itself (who `ascender`, source `standing-rule`) and says so. With it
off, one `baselines-update` item asks the owner (approve or skip); a newer
draft replaces an older open item.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

import yaml

from ascender import inbox, ledger, standing_rule, unattended
from ascender.rules import baselines as bl
from detectors.core import facts, files, scope

ADOPTED = "baselines-adopted"
KIND = "baselines-update"
CODE_LEN = 12
BY = "ascender rules baselines-refresh"
CHOICES = [
    {"choice": "approve", "means": "put the new baselines in use (entries you edited are kept)"},
    {"choice": "skip", "means": "keep the baselines as they are; a later day asks again"},
]


class BaselinesUpdateError(ValueError):
    pass


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _plain(x: Any) -> Any:
    return json.loads(json.dumps(x, default=str))


def draft_path(ws: Path, pool: str) -> Path:
    return Path(ws) / facts.BASELINES_DIR / pool / "drafts" / "rule-pack.yaml"


def _rel(ws: Path, p: Path) -> str:
    try:
        return p.resolve().relative_to(Path(ws).resolve()).as_posix()
    except ValueError:
        raise BaselinesUpdateError(f"{p} is not in the workspace") from None


def _load(data: bytes, pool: str, name: str) -> dict[str, Any]:
    try:
        doc = yaml.safe_load(data.decode("utf-8")) if data else None
    except (UnicodeDecodeError, yaml.YAMLError) as exc:
        raise BaselinesUpdateError(f"{name} can't be read: {exc}") from None
    try:
        facts.baselines_from_dict(doc, pool, name)
    except facts.FactsError as exc:
        raise BaselinesUpdateError(str(exc)) from None
    return {str(k): _plain(v) for k, v in (doc.get("rules") or {}).items()}


def last_written(ws: Path, pool: str) -> dict[str, Any]:
    """rule -> the entry the newest baselines-adopted event wrote for it."""
    out: dict[str, Any] = {}
    for e in ledger.read(ledger.workspace_events(ws)):
        if e.get("kind") == ADOPTED and e.get("pool_id") == pool:
            out.update((e.get("detail") or {}).get("wrote") or {})
    return out


def plan(ws: Path, pool: str, current: Mapping[str, Any], draft: Mapping[str, Any], *,
         only_learning: bool = False) -> dict[str, Any]:
    """{"take": {rule: entry}, "add": [...], "kept": {rule: why}}. With
    `only_learning`, a rule whose current entry has a week is left alone."""
    ours = last_written(ws, pool)
    take: dict[str, Any] = {}
    kept: dict[str, str] = {}
    for rid in sorted(draft):
        new = draft[rid]
        cur = current.get(rid)
        if cur == new:
            continue
        if cur is not None and ours.get(rid) != cur:
            kept[rid] = "written or edited by a person"
            continue
        if cur is not None and only_learning and not _learning(cur, pool, rid):
            continue
        take[rid] = new
    return {"take": take, "add": sorted(r for r in take if r not in current), "kept": kept}


def _learning(entry: Mapping[str, Any], pool: str, rid: str) -> bool:
    b = facts.baselines_from_dict({"schema": facts.BASELINES_SCHEMA, "pool": pool,
                                   "rules": {rid: dict(entry)}}, pool).rule(rid)
    return b is not None and b.early


def still_learning(ws: Path, pool: str) -> Optional[bool]:
    """None: the pool has no baselines file (setup writes it first)."""
    try:
        b = facts.load_baselines(ws, pool)
    except facts.FactsError:
        return None
    return not b.rules or any(r.early for r in b.rules.values())


def words(p: Mapping[str, Any]) -> list[str]:
    out = []
    for rid, e in p["take"].items():
        how = (f"from {e['baseline_hours']:g} hours" if e.get("baseline_hours") is not None
               else f"from {e.get('baseline_days', '?')} day(s)")
        val = e.get("baseline", e.get("baseline_by_label"))
        out.append(f"{'add' if rid in p['add'] else 'update'} {rid}: {val} ({how})")
    out += [f"keep {rid}: {why}" for rid, why in p["kept"].items()]
    return out


def _text(pool: str, rules: Mapping[str, Any], draft_rel: str, day: str) -> str:
    body = yaml.safe_dump({"schema": facts.BASELINES_SCHEMA, "pool": pool,
                           "rules": dict(sorted(rules.items()))}, sort_keys=False)
    return (f"# Baselines for pool {pool}: what is typical for each rule, not a target.\n"
            f"# Last written from {draft_rel} on {day} (`ascender rules baselines-adopt`).\n"
            "# An entry with under 7 days (baseline_days) or from part of a day\n"
            "# (baseline_hours) is early and is redrafted as days come in. An entry you\n"
            "# edit by hand is kept. The old file is kept as rule-pack.yaml.bak-<day>.\n"
            + body)


def _read(ws: Path, pool: str, draft: Optional[str]) -> tuple[Path, bool, bytes, dict, Path,
                                                               bytes, dict]:
    ws = Path(ws)
    fp = facts.baselines_path(ws, pool)
    had = fp.is_file()
    data = fp.read_bytes() if had else b""
    current = _load(data, pool, _rel(ws, fp)) if had else {}
    dp = (Path(draft) if draft and Path(draft).is_absolute()
          else ws / draft if draft else draft_path(ws, pool))
    if not dp.is_file():
        raise BaselinesUpdateError(f"there is no draft at {_rel(ws, dp)}; draft one with "
                                   f"`ascender rules baselines --pool {pool}`")
    ddata = dp.read_bytes()
    drafted = _load(ddata, pool, _rel(ws, dp))
    return fp, had, data, current, dp, ddata, drafted


def code_sha(pool: str, draft_rel: str, ddata: bytes, had: bool, data: bytes,
             p: Mapping[str, Any]) -> str:
    doc = {"pool": pool, "draft": draft_rel, "draft_sha256": _sha(ddata),
           "baselines_sha256": _sha(data) if had else None, "take": p["take"],
           "kept": p["kept"]}
    return _sha(json.dumps(_plain(doc), sort_keys=True).encode("utf-8"))


def _declared(ws: Path, pool: str) -> scope.Cluster:
    cp = Path(ws) / "cluster.yaml"
    if not cp.is_file():
        raise BaselinesUpdateError("there is no cluster.yaml yet")
    cluster = scope.load_cluster(cp)
    if pool not in cluster.pool_ids():
        raise BaselinesUpdateError(f"pool {pool} is not in cluster.yaml (its pools: "
                                   f"{', '.join(cluster.pool_ids()) or 'none'})")
    return cluster


def preview(ws: Path, *, pool: str, draft: Optional[str] = None) -> dict[str, Any]:
    """What `approve` would write, and its short code. Changes nothing."""
    ws = Path(ws)
    _declared(ws, pool)
    fp, had, data, current, dp, ddata, drafted = _read(ws, pool, draft)
    p = plan(ws, pool, current, drafted)
    sha = code_sha(pool, _rel(ws, dp), ddata, had, data, p)
    return {"changed": bool(p["take"]), "plan": p, "lines": words(p), "sha256": sha,
            "code": sha[:CODE_LEN], "draft": _rel(ws, dp), "exists": had}


def approve(ws: Path, *, pool: str, digest: str, who: str, quote: str,
            draft: Optional[str] = None, environ: Optional[Mapping[str, str]] = None,
            at: Optional[str] = None) -> dict[str, Any]:
    """The owner's yes in chat, naming the short code `preview` gave."""
    unattended.refuse_if_set("changing a pool's baselines", environ)
    if not str(digest or "").strip():
        raise BaselinesUpdateError("a yes names the short code (--digest CODE); nothing was "
                                   "written")
    if not str(quote or "").strip():
        raise BaselinesUpdateError("a yes needs the owner's words (--quote); nothing was "
                                   "written")
    return adopt(ws, pool=pool, draft=draft, who=who, source="chat", digest=digest,
                 quote=quote, environ=environ, at=at)


def adopt(ws: Path, *, pool: str, who: str, source: str, draft: Optional[str] = None,
          digest: Optional[str] = None, quote: Optional[str] = None,
          item: Optional[str] = None, only_learning: bool = False,
          grant: Optional[standing_rule.Grant] = None,
          environ: Optional[Mapping[str, str]] = None,
          at: Optional[str] = None) -> dict[str, Any]:
    """Write the draft's entries into baselines/<pool>/rule-pack.yaml, keeping
    a person's entries. A person's yes (chat, inbox, ui) is refused
    unattended; the standing rule's (`grant`) is not, as the tick runs it."""
    if source == standing_rule.SOURCE:
        if grant is None or not grant.ok:
            raise BaselinesUpdateError("the standing rule does not cover baselines-refresh")
        who = standing_rule.WHO
    else:
        unattended.refuse_if_set("changing a pool's baselines", environ)
        if source not in ledger.HUMAN_SOURCES:
            raise BaselinesUpdateError(f"source {source!r} is not one of "
                                       f"{ledger.HUMAN_SOURCES}")
        who = str(who or "").strip()
        if not who or who.lower() in ledger.NOT_A_PERSON or who.startswith("<"):
            raise BaselinesUpdateError("say who approves it (the person's name)")
    ws = Path(ws)
    cluster = _declared(ws, pool)
    day = (at or ledger.now_text())[:10]
    fp, had, data, current, dp, ddata, drafted = _read(ws, pool, draft)
    p = plan(ws, pool, current, drafted, only_learning=only_learning)
    lines = words(p)
    if not p["take"]:
        return {"changed": False, "plan": p, "lines": lines, "backup": None, "event": None}
    sha = code_sha(pool, _rel(ws, dp), ddata, had, data, p)
    has_code = None
    if digest is not None:
        want = str(digest or "").strip().lower()
        if len(want) < CODE_LEN or not sha.startswith(want):
            raise BaselinesUpdateError(
                f"the short code of what would be written is {sha[:CODE_LEN]}, the answer "
                f"names {want or 'none'}; nothing was written. Show the owner what would "
                "change now (`ascender rules baselines-adopt`, without approve)")
        from ascender import owner_words
        has_code = owner_words.check(sha[:CODE_LEN], quote, BaselinesUpdateError)
    rules = dict(current)
    rules.update(p["take"])
    out = _text(pool, rules, _rel(ws, dp), day)
    facts.baselines_from_dict(yaml.safe_load(out), pool, "the new baselines")   # must load
    backup = fp.with_name(f"rule-pack.yaml.bak-{day}")
    if backup.exists() and backup.read_bytes() != data:
        backup = fp.with_name(f"rule-pack.yaml.bak-{day}-{_sha(data)[:8]}")
    if had and not backup.exists():
        files.atomic_write_text(backup, data.decode("utf-8"))
    from ascender import owner_files
    before = owner_files.read(fp)
    files.atomic_write_text(fp, out)
    detail: dict[str, Any] = {
        "draft": _rel(ws, dp), "item": item, "changed": sorted(set(p["take"]) - set(p["add"])),
        "added": p["add"], "kept": p["kept"], "wrote": p["take"],
        "baselines_before_sha256": _sha(data) if had else None,
        "baselines_sha256": _sha(out.encode("utf-8")),
        owner_files.KEY: [owner_files.stamp(ws, fp, before)],
        "backup": _rel(ws, backup) if had else None}
    if digest is not None:
        detail.update(short_code=sha[:CODE_LEN], sha256=sha, quote=str(quote),
                      reply_has_code=has_code)
    if grant is not None:
        detail["standing_rule"] = grant.record()
    ev = ledger.make(ADOPTED, who=who, source=source, cluster_id=cluster.cluster_id,
                     pool_id=pool, at=at, detail=detail)
    ledger.append(ledger.workspace_events(ws), [ev])
    return {"changed": True, "plan": p, "lines": lines, "event": ev["event_id"],
            "backup": detail["backup"]}


# --------------------------------------------------------------------------- #
# Refresh
# --------------------------------------------------------------------------- #

def _open_items(ws: Path, pool: str) -> list[dict[str, Any]]:
    return [it for it in inbox.walk(ws) if it["state"] == "open" and it.get("kind") == KIND
            and it.get("pool_id") == pool]


def _ask(ws: Path, pool: str, cluster: scope.Cluster, p: Mapping[str, Any], ddata: bytes,
         why: str, at: Optional[str]) -> str:
    day = (at or ledger.now_text())[:10]
    key = _sha(ddata)[:16]
    iid = inbox.item_id(day, KIND, [pool, key])
    for it in _open_items(ws, pool):
        if it["item_id"] != iid:
            inbox.mark_handled(ws, it["item_id"], by=BY, result="replaced by a newer draft "
                               f"({iid})", answer_digest=None, at=at)
    body = "\n".join([
        f"Pool {pool}'s baselines are still early (learned from under 7 days). A new day",
        "of data gives a better draft. Approve to put it in use:", "",
        *[f"- {line}" for line in words(p)], "",
        f"The draft: baselines/{pool}/drafts/rule-pack.yaml. Entries you edited are kept.",
        f"Ascender asks because {why}. Turn on the standing rule's `baselines-refresh`",
        "step to let Ascender do this itself."])
    inbox.write_item(ws, day=day, kind=KIND, key=[pool, key],
                     title=f"Early baselines for pool {pool} can be updated", body=body,
                     choices=CHOICES, cluster_id=cluster.cluster_id, pool_id=pool,
                     refs=[f"baselines/{pool}/drafts/rule-pack.yaml"], created_by=BY, at=at)
    return iid


def _learn(ws: Path, pool: str) -> dict[str, Any]:
    """Draft from the stored days; before any full day has a value, from the
    newest so-far capture (`ascender record so-far`), when there is one."""
    try:
        return bl.learn(ws, pool)
    except bl.BaselineError as first:
        from ascender.recorder import so_far
        if so_far.latest(ws) is None:
            raise first
        return bl.learn(ws, pool, so_far=True)


def refresh(ws: Path, *, pool: Optional[str] = None, dry_run: bool = False,
            at: Optional[str] = None, out: Callable[[str], None] = print) -> dict[str, Any]:
    """Redraft each still-learning pool's baselines and put them in use under
    the standing rule, or ask in the inbox. {"done", "asked", "nothing"}."""
    ws = Path(ws).expanduser().resolve()
    cluster = scope.load_cluster(ws / "cluster.yaml")
    pools = [pool] if pool else list(cluster.pool_ids())
    grant = standing_rule.covers(ws, standing_rule.BASELINES_REFRESH)
    doc: dict[str, Any] = {"rule": grant.text(), "covered": grant.ok, "done": [],
                           "asked": [], "nothing": [], "dry_run": dry_run}
    for pid in pools:
        learning = still_learning(ws, pid)
        if learning is None:
            doc["nothing"].append({"pool": pid, "why": "no baselines file yet (setup writes it)"})
            continue
        if not learning:
            doc["nothing"].append({"pool": pid, "why": "every baseline has a week; they are "
                                                       "yours now"})
            continue
        try:
            _learn(ws, pid)
        except bl.BaselineError as exc:
            doc["nothing"].append({"pool": pid, "why": str(exc)})
            continue
        fp, had, data, current, dp, ddata, drafted = _read(ws, pid, None)
        p = plan(ws, pid, current, drafted, only_learning=True)
        if not p["take"]:
            doc["nothing"].append({"pool": pid, "why": "the new draft changes nothing"})
            continue
        if dry_run:
            doc["done"].append({"pool": pid, "lines": words(p), "would": True})
            out(f"would update pool {pid}'s baselines: " + "; ".join(words(p)))
            continue
        if grant.ok:
            res = adopt(ws, pool=pid, who=standing_rule.WHO, source=standing_rule.SOURCE,
                        only_learning=True, grant=grant, at=at)
            for it in _open_items(ws, pid):
                inbox.mark_handled(ws, it["item_id"], by=BY, result="updated by Ascender under "
                                   "your standing rule", answer_digest=None, at=at)
            doc["done"].append({"pool": pid, "lines": res["lines"], "event": res["event"]})
            out(f"updated pool {pid}'s early baselines under your standing rule: "
                + "; ".join(res["lines"]))
        else:
            iid = _ask(ws, pid, cluster, p, ddata, grant.why, at)
            doc["asked"].append({"pool": pid, "item": iid, "why": grant.why,
                                 "why_asks": grant.explain()})
            out(f"waits on you: {iid}: pool {pid}'s early baselines can be updated "
                f"({grant.why})")
    if not doc["done"] and not doc["asked"]:
        out("baselines refresh: nothing to update")
    return doc


def answer(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], src: str,
           environ: Optional[Mapping[str, str]] = None) -> str:
    """The owner's answer to a baselines-update item."""
    if ans["choice"] == "skip":
        return "recorded: the baselines are kept as they are"
    pool = str(item.get("pool_id") or "")
    try:
        _learn(ws, pool)
        res = adopt(ws, pool=pool, who=str(ans.get("who") or ""), source=src,
                    item=str(item.get("item_id")), only_learning=True, environ=environ)
    except (BaselinesUpdateError, bl.BaselineError) as exc:
        raise ValueError(f"pool {pool}: {exc}") from None
    if not res["changed"]:
        return f"pool {pool}: nothing to change in its baselines"
    return (f"pool {pool}: baselines written: " + "; ".join(res["lines"])
            + (f"; the old file is kept as {res['backup']}" if res["backup"] else ""))


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def adopt_cmd(args: argparse.Namespace, out: Callable[[str], None] = print) -> int:
    from ascender import owner_words
    ws = Path(args.workspace).expanduser().resolve()
    try:
        if not owner_words.is_yes(args):
            if args.digest is not None:
                out(owner_words.old_form("ascender rules baselines-adopt"))
                return 2
            if args.who or args.quote:
                out("STOPPED: --who and --quote go with `ascender rules baselines-adopt "
                    "approve` (the owner's yes)")
                return 2
            res = preview(ws, pool=args.pool, draft=args.draft)
            if not res["changed"]:
                out(f"nothing to change in pool {args.pool}'s baselines")
                for line in res["lines"]:
                    out(f"  {line}")
                return 0
            out(f"would put these baselines from {res['draft']} in use for pool {args.pool}:")
            for line in res["lines"]:
                out(f"  {line}")
            out(f"short code: {res['code']}")
            out(f"nothing changes until the owner says yes (the agent "
                f"passes {res['code']} with --digest; their reply need not hold it). Then:")
            out(f"  ascender rules baselines-adopt approve --pool {args.pool} "
                f"--digest {res['code']} "
                "--who <name> --quote \"<their words>\"")
            return 0
        if args.digest is None or args.who is None or args.quote is None:
            out("STOPPED: the owner's yes needs --digest (the short code), --who (their name) "
                "and --quote (their words; they need not hold the code)")
            return 2
        res = approve(ws, pool=args.pool, draft=args.draft, digest=args.digest, who=args.who,
                      quote=args.quote)
    except (BaselinesUpdateError, unattended.Refused, scope.ScopeError,
            OSError) as exc:
        out(f"STOPPED: {exc}")
        return 2
    if not res["changed"]:
        out(f"nothing to change in pool {args.pool}'s baselines")
        return 0
    out(f"pool {args.pool}'s baselines written: " + "; ".join(res["lines"]))
    if res["backup"]:
        out(f"the old file is kept as {res['backup']}")
    out(owner_words.WARNING)
    return 0


def refresh_cmd(args: argparse.Namespace, out: Callable[[str], None] = print) -> int:
    ws = Path(args.workspace).expanduser().resolve()
    try:
        doc = refresh(ws, pool=args.pool, dry_run=args.dry_run, out=out)
    except (BaselinesUpdateError, scope.ScopeError, inbox.InboxError, OSError) as exc:
        out(f"STOPPED: {exc}")
        return 2
    if args.json:
        out(json.dumps(doc, indent=1, sort_keys=True, default=str))
    return 0

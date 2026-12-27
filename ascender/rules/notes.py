"""Rule notes: any session leaves a note that a rule looks wrong; the sweep
reads the open ones.

    ascender rules note add   --pool P --rule R --why TEXT --by WHO [--evidence PATH ...]
    ascender rules note list  [--open]
    ascender rules note close ID --why TEXT --by WHO [--draft NAME]

A note is one file, `rules/notes/<id>.md`: a header (`---`, YAML, `---`)
with the pool, the rule, who wrote it, when, and its state (open or
closed), then the reason and the evidence paths in plain words. Adding one
writes a `rule-noted` event; closing one, a `rule-note-closed` event, with
the reason and, when the note became a draft, the draft's name.

Any session may add or close a note, unattended too: a note changes
nothing else. It is not a change to a rule. The sweep (ascender.rules.sweep)
lists the open notes for its pool, each with the rule's verdicts on the
stored days, and turns each into a change draft (`ascender rules change
draft`), a new rule draft, or a close with a reason. Only the owner approves
a change (ascender.rules.change).

The ID comes from the pool, the rule and the reason, so adding the same
note twice writes nothing new. Closing a closed note with the same reason
is "already"; with another reason it is refused.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from ascender import ledger
from ascender.rules import discover, drafts, replay as rp
from detectors.core import facts, files, scope

NOTES = Path("rules", "notes")
SCHEMA = "rule-note/1"
NOTED = "rule-noted"
CLOSED = "rule-note-closed"
STATES = ("open", "closed")
_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,90}$")
#: How much of the rule and pool goes in the ID (the rest is a hash).
_SLUG = 60


class NoteError(ValueError):
    pass


def notes_dir(ws: Path) -> Path:
    return Path(ws) / NOTES


def path_of(ws: Path, nid: str) -> Path:
    if not _ID.match(str(nid or "")):
        raise NoteError(f"{nid!r} is not a note ID")
    return notes_dir(ws) / f"{nid}.md"


def note_id(pool: str, rule: str, why: str) -> str:
    h = hashlib.sha256(json.dumps([pool, rule, why]).encode("utf-8")).hexdigest()[:8]
    slug = re.sub(r"[^a-z0-9-]+", "-", f"{rule}-{pool}".lower()).strip("-")[:_SLUG].strip("-")
    return f"{slug}-{h}" if slug else h


def split(text: str) -> tuple[dict[str, Any], str]:
    """(header, body). NoteError when the file is not a note."""
    if not text.startswith("---\n") or "\n---\n" not in text[4:]:
        raise NoteError("a note starts with a --- header")
    head, body = text[4:].split("\n---\n", 1)
    meta = yaml.safe_load(head) or {}
    if not isinstance(meta, Mapping) or meta.get("schema") != SCHEMA:
        raise NoteError(f"the header must say schema {SCHEMA}")
    if meta.get("state") not in STATES:
        raise NoteError(f"state must be one of {STATES}")
    return dict(meta), body


def _render(meta: Mapping[str, Any], body: str) -> str:
    return "---\n" + yaml.safe_dump(dict(meta), sort_keys=False, allow_unicode=True) \
        + "---\n" + body


def read(ws: Path, nid: str) -> dict[str, Any]:
    p = path_of(ws, nid)
    if not p.is_file() or p.is_symlink():
        raise NoteError(f"no note {nid} ({p.relative_to(ws).as_posix()})")
    meta, body = split(p.read_text(encoding="utf-8"))
    if str(meta.get("id") or "") != nid:
        raise NoteError(f"the header's id must be the file's name, {nid}")
    return dict(meta, path=p.relative_to(ws).as_posix(), body=body)


def all_notes(ws: Path, *, state: Optional[str] = None) -> list[dict[str, Any]]:
    """Every note that reads, oldest first. One that does not read is left
    out (`problems` lists it)."""
    out = []
    d = notes_dir(ws)
    for p in sorted(d.glob("*.md")) if d.is_dir() else []:
        try:
            n = read(ws, p.stem)
        except (NoteError, yaml.YAMLError):
            continue
        if state is None or n["state"] == state:
            out.append(n)
    return sorted(out, key=lambda n: (str(n.get("when")), n["id"]))


def problems(ws: Path) -> list[str]:
    out = []
    d = notes_dir(ws)
    for p in sorted(d.glob("*.md")) if d.is_dir() else []:
        try:
            read(ws, p.stem)
        except (NoteError, yaml.YAMLError) as exc:
            out.append(f"{p.relative_to(ws).as_posix()}: {exc}")
    return out


def open_count(ws: Path) -> int:
    return len(all_notes(ws, state="open"))


def _known_rules(ws: Path, pool: str) -> set[str]:
    ids = drafts._pack_ids()
    for p in facts.approved_rule_files(ws):
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or []
        ids |= {str(r.get("id")) for r in doc if isinstance(r, Mapping)}
    fp = facts.fitted_path(ws)
    if fp.is_file():
        doc = yaml.safe_load(fp.read_text(encoding="utf-8")) or {}
        ids |= set(((doc.get("pools") or {}).get(pool) or {}).get("rules") or {})
    return ids


def _shown(ws: Path, p: Path) -> str:
    try:
        return p.resolve().relative_to(Path(ws).resolve()).as_posix()
    except ValueError:
        return str(p)


def add(ws: Path, *, pool: str, rule: str, why: str, by: str,
        evidence: Sequence[str] = ()) -> dict[str, Any]:
    """Write the note and its event. Safe twice."""
    ws = Path(ws)
    why, by = str(why or "").strip(), str(by or "").strip()
    if not why:
        raise NoteError("say why the rule looks wrong (--why)")
    if not by:
        raise NoteError("say who writes the note (--by)")
    cluster = scope.load_cluster(ws / "cluster.yaml")
    if pool not in cluster.pool_ids():
        raise NoteError(f"pool {pool!r} is not in cluster.yaml")
    if rule not in _known_rules(ws, pool):
        raise NoteError(f"{rule} is not a rule Ascender knows (the rule pack, the approved "
                        f"cluster rules, or pool {pool}'s fit)")
    ev_paths = []
    for e in evidence:
        p = Path(str(e)).expanduser()
        if not p.is_absolute():
            p = ws / p
        if not p.exists():
            raise NoteError(f"evidence {e!r}: no such file or folder")
        ev_paths.append(_shown(ws, p))
    nid = note_id(pool, rule, why)
    p = path_of(ws, nid)
    if p.is_file():
        old = read(ws, nid)
        return {"state": "already", "id": nid, "path": old["path"], "note": old}
    meta = {"schema": SCHEMA, "id": nid, "pool": pool, "rule": rule, "by": by,
            "when": ledger.now_text(), "state": "open"}
    body = [f"\n# Rule note: `{rule}` for pool `{pool}`", "", why, ""]
    body += ["## Evidence", ""] + ([f"- `{x}`" for x in ev_paths] or ["- none given"]) + [""]
    p.parent.mkdir(parents=True, exist_ok=True)
    files.atomic_write_text(p, _render(meta, "\n".join(body)))
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        "rule-noted", who=by, source="agent", cluster_id=cluster.cluster_id, pool_id=pool,
        key=["rule-note", nid],
        detail={"id": nid, "path": p.relative_to(ws).as_posix(), "pool": pool, "rule": rule,
                "why": why, "evidence": ev_paths})])
    return {"state": "added", "id": nid, "path": p.relative_to(ws).as_posix(),
            "note": read(ws, nid)}


def close(ws: Path, nid: str, *, why: str, by: str,
          draft: Optional[str] = None) -> dict[str, Any]:
    """Close a note with a reason, and the draft it became (a change draft
    or a rule draft), if any. Safe twice."""
    ws = Path(ws)
    why, by = str(why or "").strip(), str(by or "").strip()
    if not why:
        raise NoteError("say why the note is closed (--why)")
    if not by:
        raise NoteError("say who closes it (--by)")
    n = read(ws, nid)
    ref = None
    if draft:
        hits = [ws / drafts.DRAFTS / f"{pre}{draft}" for pre in ("change-", drafts.PREFIX)]
        hits = [h for h in hits if h.is_dir()]
        if not hits:
            raise NoteError(f"no draft {draft!r} (rules/drafts/change-{draft}/ or "
                            f"rules/drafts/rule-{draft}/)")
        ref = hits[0].relative_to(ws).as_posix()
    if n["state"] == "closed":
        if n.get("closed_why") == why and n.get("closed_draft") == ref:
            return {"state": "already", "id": nid, "path": n["path"]}
        raise NoteError(f"note {nid} is already closed ({n.get('closed_by')}: "
                        f"{n.get('closed_why')})")
    meta = {k: v for k, v in n.items() if k not in ("path", "body")}
    meta.update(state="closed", closed_by=by, closed_at=ledger.now_text(), closed_why=why,
                closed_draft=ref)
    body = n["body"].rstrip("\n") + "\n\n## Closed\n\n" + why \
        + (f" (draft `{ref}`)" if ref else "") + f"\n\nBy {by}, {meta['closed_at'][:10]}.\n"
    files.atomic_write_text(path_of(ws, nid), _render(meta, body))
    cid = scope.load_cluster(ws / "cluster.yaml").cluster_id
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        "rule-note-closed", who=by, source="agent", cluster_id=cid, pool_id=str(n["pool"]),
        key=["rule-note-closed", nid],
        detail={"id": nid, "path": n["path"], "pool": n["pool"], "rule": n["rule"],
                "why": why, "draft": ref})])
    return {"state": "closed", "id": nid, "path": n["path"], "draft": ref}


def verdicts(ws: Path, pool: str, rule: str) -> dict[str, Optional[str]]:
    """The rule's verdict of record for the pool on every stored day (None:
    the day has no verdict of record for the pool, so it was not judged)."""
    out: dict[str, Optional[str]] = {}
    for day in discover.stored_days(ws, need="replies/replies.jsonl"):
        rec = rp.record_of(ws, day, pool)
        if rec is None:
            out[day] = None
            continue
        v = {x["id"]: x for x in rec.get("verdicts") or []}.get(rule)
        out[day] = str(v.get("verdict")) if v else "no verdict"
    return out


def same_but_closed(old_text: str, new_text: str) -> bool:
    """The new text is the old open note, closed: the same header fields,
    state closed with who, when and why, and the old body with a Closed part
    after it. Anything else: False."""
    try:
        om, ob = split(old_text)
        nm, nb = split(new_text)
    except (NoteError, yaml.YAMLError):
        return False
    if om.get("state") != "open" or nm.get("state") != "closed":
        return False
    extra = {"closed_by", "closed_at", "closed_why", "closed_draft"}
    if {k: v for k, v in nm.items() if k not in extra | {"state"}} != \
            {k: v for k, v in om.items() if k != "state"}:
        return False
    return bool(nm.get("closed_why")) and nb.startswith(ob.rstrip("\n") + "\n\n## Closed\n")

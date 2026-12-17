"""Knowledge facts: check, draft, approve, and select (plan Phase 8, Knowledge).

A fact is one markdown file in Hive's format (`~/git/hive/src/docs/
knowledge-entries.md`), in one of two folders of the workspace:

    knowledge/generic/<slug>.md    holds on any llm-d cluster; first tag `generic`
    knowledge/cluster/<slug>.md    holds on this cluster only; first tag `cluster:<id>`

Its front matter has `title`, `type`, `layer: project`, `state`, `tags`
(an inline list), `source` and `author`. `state` is always written; a fact
with none is rejected. Conditions are `cond:<key>=<value>` tags plus a
`## Conditions` section in the body. A generic fact carries no `cluster:`
tag and names nothing of the watched cluster (its id, namespaces, pools or
EPPs) (decisions Q16-Q21, R1, R2, R20). A `repo:<org>/<name>` tag is added
where clear.

**Draft and approve.** Anything an agent writes is a draft (`state:
draft`), with a `fact-drafted` event and a `fact-approval` inbox item that
names the draft's sha256. Only the owner approves (but for the decision
fact under the standing rule, below): in chat (`ascender knowledge approve
PATH --digest D --who W`, refused while unattended) or by answering the
item. Approving turns the file's state to `approved` and writes a
`fact-approved` event with the approved file's sha256. A fact is given to
an agent only when its file says `approved`, it passes the check, and the
newest approval event for its path is a human one (or one under the
standing rule that still stands, below) that names this file's bytes. So an
agent that writes `state: approved` itself, or edits an approved fact,
gives nothing out. The seed facts' approvals of Nov 23 name no sha256
(they were written before this module); they are taken as they are, by
path, and the check lists them so.

**The decision fact, under the standing rule** (findings guide design,
owner 2026-11-25, "Facts and rules"). The decision fact drafted at a
verdict only restates a verdict already made, so when the owner has turned
the standing rule on, Ascender approves it itself: `draft_decision` writes
the draft and its `fact-drafted` event as always, then asks
`ascender.standing_rule.check_decision_fact`. When that says yes, the file's
state turns to `approved` (the same change the owner's approval makes) and a
`fact-approved` event with source `standing-rule`, who `ascender`, names the
event that turned the rule on, the finding and its verdict's sha256. No
inbox item is written. When it says no (the rule is off, or the fact does
not restate this finding's verdict), the draft asks the owner exactly as
before. Only standing_rule.py decides what qualifies.

Every other fact still asks the owner with the rule on: a fact drafted by
the sweep or by hand (`draft`, `ascender knowledge draft`), even one of type
decision. `decide` (the owner's path, `ascender knowledge approve`) still
takes only a human source and is refused unattended for chat.

When a fact is read, an approval under the rule counts only when
`standing_rule.stood` says the event it names turned the rule on for
decision facts and the rule was not turned off before it; the file is the
decision fact of the finding the event names (knowledge/cluster/
decision-<case>.md, type decision, its source naming the verdict's sha256,
which the finding's verdict.json still has, or its verdict-round-N.json
once the finding was reopened); and the file's bytes are the ones
approved. Turning the rule off later does not undo an approval given
while it was on.

**Selection.** For a case, the approved facts that hold on its cluster
(generic ones and its own cluster's), that touch its components, and whose
conditions its own conditions do not contradict. A fact's conditions the
case does not state are given with the fact, as "unchecked": not known is
not "holds" and not "fails" (missing is never zero). A fact that names no
component holds for any component; a case with a signal that names no
component (a goal, a headroom entry, a typed question, a rule about the
pool) can't be told apart, so every component's facts are given.

Every write is safe to run twice.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

import yaml

from ascender import inbox, ledger, standing_rule, unattended
from detectors.core import files

KNOWLEDGE = "knowledge"
FOLDERS = ("generic", "cluster")
STATES = ("draft", "approved", "deprecated", "superseded")
REQUIRED = ("title", "type", "layer", "state", "tags", "source", "author")
ITEM_KIND = "fact-approval"
#: Fact tags that name a component, and what component each is about.
COMPONENT_TAGS = {"epp": "epp", "vllm": "vllm", "gpu": "gpu", "dcgm": "gpu",
                  "nixl": "vllm", "prefill": "vllm", "decode": "vllm"}
#: A case signal's component -> the fact components it reads.
CASE_COMPONENTS = {"epp": {"epp"}, "gpu": {"gpu"}, "vllm": {"vllm"}, "prefill": {"vllm"},
                   "decode": {"vllm"}, "prefill+decode": {"vllm"}}
_SLUG = re.compile(r"^[a-z0-9][a-z0-9._-]*$")
_COND = re.compile(r"^cond:([^=\s]+)=(\S+)$")
_REPO = re.compile(r"^repo:[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")


class KnowledgeError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# Reading and checking
# --------------------------------------------------------------------------- #


def root(ws: Path) -> Path:
    return Path(ws) / KNOWLEDGE


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def split(text: str) -> tuple[Optional[dict[str, Any]], str, Optional[str]]:
    """(front matter, body, problem)."""
    if not text.startswith("---\n"):
        return None, text, "no front matter (the file must start with ---)"
    try:
        _, head, body = text.split("---\n", 2)
    except ValueError:
        return None, text, "the front matter is not closed with ---"
    try:
        meta = yaml.safe_load(head) or {}
    except yaml.YAMLError as exc:
        return None, body, f"the front matter is not YAML: {exc}".splitlines()[0]
    if not isinstance(meta, Mapping):
        return None, body, "the front matter is not a mapping"
    return dict(meta), body, None


def watched_names(ws: Path) -> list[str]:
    """What a generic fact must not name: the cluster's id, namespaces,
    pools, InferencePools and EPPs, all from cluster.yaml (never built in)."""
    p = Path(ws) / "cluster.yaml"
    if not p.is_file():
        return []
    from detectors.core import scope
    c = scope.load_cluster(p)
    names = {c.cluster_id}
    for pool in c.pools:
        names |= {pool.id, pool.namespace or "", *pool.inference_pools}
    names |= {e.name for e in c.epps}
    return sorted(n for n in names if n)


def cluster_id(ws: Path) -> str:
    doc = yaml.safe_load((Path(ws) / "cluster.yaml").read_text(encoding="utf-8")) or {}
    cid = str(doc.get("cluster_id") or "").strip()
    if not cid:
        raise KnowledgeError("cluster.yaml has no cluster_id")
    return cid


def _named(text: str, names: Iterable[str]) -> list[str]:
    out = []
    for n in names:
        pat = re.compile(rf"(?<![A-Za-z0-9_-]){re.escape(n)}(?![A-Za-z0-9_-])", re.IGNORECASE)
        if pat.search(text):
            out.append(n)
    return out


def problems(text: str, *, folder: Optional[str], slug: Optional[str] = None,
             names: Sequence[str] = ()) -> list[str]:
    """Everything wrong with one fact's text. Empty: it passes."""
    meta, body, bad = split(text)
    if bad:
        return [bad]
    out = []
    for k in REQUIRED:
        if k not in meta or meta[k] in (None, "", []):
            out.append(f"no `{k}`" + (" (a fact's state is always written)" if k == "state"
                                      else ""))
    state = meta.get("state")
    if state not in (None, "") and state not in STATES:
        out.append(f"state {state!r} is not one of {', '.join(STATES)}")
    if state == "superseded" and not meta.get("superseded_by"):
        out.append("a superseded fact names what replaced it (`superseded_by`)")
    if meta.get("layer") not in (None, "", "project"):
        out.append(f"layer is {meta.get('layer')!r}; facts here are `project`")
    if "scope" in meta:
        out.append("a `scope:` block is not used here; conditions are cond: tags")
    tags = meta.get("tags")
    if tags not in (None, "", []) and not (isinstance(tags, list)
                                           and all(isinstance(t, str) for t in tags)):
        out.append("tags is not a list of words")
        tags = []
    tags = [t.strip() for t in tags or []] if isinstance(tags, list) else []
    first = tags[0] if tags else ""
    clusters = [t for t in tags if t.startswith("cluster:")]
    if tags:
        if first == "generic":
            if clusters:
                out.append("a generic fact carries no cluster: tag (Q16)")
        elif first.startswith("cluster:"):
            if not first.split(":", 1)[1].strip():
                out.append("the first tag cluster: names no cluster")
            if len(clusters) > 1:
                out.append("a fact names one cluster")
            if "generic" in tags:
                out.append("a cluster fact is not also generic")
        else:
            out.append(f"the first tag is {first!r}; it must be `generic` or `cluster:<id>`")
    for t in tags:
        if t.startswith("cond:") and not _COND.match(t):
            out.append(f"condition tag {t!r} is not cond:<key>=<value>")
        if t.startswith("repo:") and not _REPO.match(t):
            out.append(f"repo tag {t!r} is not repo:<org>/<name>")
    if folder is not None and tags:
        want = "generic" if folder == "generic" else "cluster:"
        if folder not in FOLDERS:
            out.append(f"facts live in knowledge/generic or knowledge/cluster, not {folder}")
        elif not first.startswith(want):
            out.append(f"a fact in knowledge/{folder} has first tag {want}"
                       + ("" if folder == "generic" else "<id>"))
    if slug is not None and not _SLUG.match(slug):
        out.append(f"the file name {slug!r} is not a slug (lowercase, digits, - . _)")
    if not body.strip():
        out.append("the body is empty")
    elif not re.search(r"^## Conditions\s*$", body, re.MULTILINE):
        out.append("the body has no `## Conditions` section")
    if first == "generic" and names:
        hit = _named(text, names)
        if hit:
            out.append("a generic fact names the watched cluster: " + ", ".join(hit))
    return out


def _events(ws: Path) -> list[dict[str, Any]]:
    return [e for e in ledger.read(ledger.workspace_events(ws))
            if e.get("kind") in ("fact-approved", "fact-rejected")]


def approval(ws: Path, rel: str, data: bytes,
             events: Optional[list[dict[str, Any]]] = None) -> dict[str, Any]:
    """Whether the owner approved these bytes, or the standing rule did and
    its approval still stands: {approved, why, event, legacy}."""
    rows = [e for e in (events if events is not None else _events(ws))
            if (e.get("detail") or {}).get("fact") == rel]
    if not rows:
        return {"approved": False, "why": "no approval event names it"}
    last = rows[-1]
    if last["kind"] != "fact-approved":
        return {"approved": False, "why": f"the owner rejected it ({last.get('at')})",
                "event": last["event_id"]}
    if last.get("source") == standing_rule.SOURCE:
        return _rule_approval(ws, rel, data, last)
    if last.get("source") not in ledger.HUMAN_SOURCES:
        return {"approved": False, "why": f"its approval came from {last.get('source')}, "
                                          "not the owner in chat or the inbox"}
    want = (last.get("detail") or {}).get("sha256")
    if want is None:
        return {"approved": True, "legacy": True, "event": last["event_id"],
                "why": f"approved by {last.get('who')} ({last.get('at')}); the event names "
                       "no sha256 (written before Phase 8), so it is taken by path"}
    if want != sha(data):
        return {"approved": False, "event": last["event_id"],
                "why": "the file changed since the owner approved it"}
    return {"approved": True, "legacy": False, "event": last["event_id"],
            "why": f"approved by {last.get('who')} ({last.get('at')})"}


def _rule_approval(ws: Path, rel: str, data: bytes, ev: Mapping[str, Any]) -> dict[str, Any]:
    """An approval under the standing rule counts only when it was the
    rule's to give, for this very file: the event it names turned the rule
    on for decision facts and the rule was not off at the time
    (standing_rule.stood); the file is the decision fact of the finding the
    event names (its path, type decision, its source naming that verdict's
    sha256, and that finding's verdict.json still has it, or the fact's
    round's verdict-round-N.json after a reopen); and its bytes are the
    approved ones. Anything else gives nothing out: an agent that writes
    such an event by hand for another fact, or after the owner turned the
    rule off, gains nothing (findings guide design, owner 2026-11-25)."""
    d = ev.get("detail") or {}
    eid = ev.get("event_id")

    def no(why: str) -> dict[str, Any]:
        return {"approved": False, "event": eid, "standing_rule": True,
                "why": f"its approval under the standing rule does not stand: {why}"}

    if ev.get("who") != standing_rule.WHO:
        return no(f"it names {ev.get('who')!r}, not {standing_rule.WHO}")
    case_id = str(d.get("case_id") or "").strip()
    if not case_id:
        return no("it names no finding")
    want = f"{KNOWLEDGE}/cluster/{decision_slug(case_id)}.md"
    if not standing_rule.is_decision_fact(rel, case_id):
        return no(f"it is for finding {case_id}, and this is not that finding's decision "
                  f"fact ({want})")
    meta, _body, bad = split(data.decode("utf-8", errors="replace"))
    if bad or str((meta or {}).get("type")) != "decision":
        return no("the file is not a decision fact")
    vsha = str(d.get("verdict_sha256") or "")
    if len(vsha) < 12 or vsha[:12] not in str((meta or {}).get("source") or ""):
        return no(f"the fact's source does not name the verdict of {case_id} it was "
                  "approved for")
    if not any(p.is_file() and not p.is_symlink() and sha(p.read_bytes()) == vsha
               for p in _round_verdicts(ws, case_id, rel)):
        return no(f"finding {case_id} has no verdict.json (nor this round's "
                  "verdict-round-N.json) with the sha256 it was approved for")
    ok, why = standing_rule.stood(ws, d.get("rule_event"), at=ev.get("at"),
                                  step=standing_rule.DECISION_FACT)
    if not ok:
        return no(why)
    if d.get("sha256") != sha(data):
        return no("the file changed since it was approved")
    return {"approved": True, "legacy": False, "event": eid, "standing_rule": True,
            "why": f"approved by Ascender ({ev.get('at')}), {why}: it restates the verdict "
                   f"of {case_id}"}


def _round_verdicts(ws: Path, case_id: str, rel: str) -> list[Path]:
    """Where the verdict a decision fact restates may be: verdict.json while
    its round is the newest, and verdict-round-N.json once the finding was
    reopened and that round set aside (stages.set_aside_round). N is the
    fact's own round: its slug ends in `-round-N`, or round 1."""
    folder = Path(ws) / "cases" / case_id
    m = re.search(r"-round-([0-9]+)$", Path(str(rel)).stem)
    n = int(m.group(1)) if m and Path(str(rel)).stem != decision_slug(case_id) else 1
    return [folder / "verdict.json", folder / f"verdict-round-{n}.json"]


def fact_paths(ws: Path) -> list[Path]:
    """The fact files of the two folders (a backup folder beside them is not
    read)."""
    return sorted(p for f in FOLDERS for p in (root(ws) / f).glob("*.md"))


def read_all(ws: Path) -> list[dict[str, Any]]:
    """Every fact file with its state, problems and approval."""
    ws = Path(ws)
    names = watched_names(ws)
    events = _events(ws)
    out = []
    for p in fact_paths(ws):
        data = p.read_bytes()
        text = data.decode("utf-8", errors="replace")
        rel = str(p.relative_to(ws))
        meta, body, _bad = split(text)
        meta = meta or {}
        probs = problems(text, folder=p.parent.name, slug=p.stem, names=names)
        appr = approval(ws, rel, data, events)
        state = meta.get("state")
        given = state == "approved" and not probs and appr["approved"]
        why = ("" if given else
               f"state is {state!r}" if state != "approved" else
               "it fails the check" if probs else appr["why"])
        out.append({"path": rel, "slug": p.stem, "folder": p.parent.name,
                    "title": meta.get("title"), "type": meta.get("type"), "state": state,
                    "tags": [str(t) for t in meta.get("tags") or []]
                    if isinstance(meta.get("tags"), list) else [],
                    "source": meta.get("source"), "author": meta.get("author"),
                    "sha256": sha(data), "problems": probs, "approval": appr,
                    "given": given, "not_given_why": why, "body": body.strip()})
    return out


def check(ws: Path) -> dict[str, Any]:
    rows = read_all(ws)
    approved_no_event = [r["path"] for r in rows
                         if r["state"] == "approved" and not r["approval"]["approved"]]
    return {"facts": len(rows), "given": sum(r["given"] for r in rows),
            "bad": [{"path": r["path"], "problems": r["problems"]} for r in rows
                    if r["problems"]],
            "approved_without_event": approved_no_event,
            "legacy_approvals": [r["path"] for r in rows if r["approval"].get("legacy")],
            "drafts": [r["path"] for r in rows if r["state"] == "draft"]}


# --------------------------------------------------------------------------- #
# Writing a draft
# --------------------------------------------------------------------------- #


def _scalar(v: Any) -> str:
    text = yaml.safe_dump(v, allow_unicode=True, width=10 ** 6, default_flow_style=True)
    text = text.strip()
    if text.endswith("\n..."):
        text = text[:-4].strip()
    elif text.endswith("..."):
        text = text[:-3].strip()
    return text


def cond_tag(key: str, value: Any) -> str:
    """`cond:<key>=<value>`, the value as one short word (the full text stays
    in the body's Conditions section)."""
    k = re.sub(r"[\s=,\[\]]+", "-", str(key).strip()).strip("-")
    v = re.sub(r"[^A-Za-z0-9.+/_:-]+", "-", str(value).strip()).strip("-")[:48] or "yes"
    if not k:
        raise KnowledgeError(f"condition {key!r} has no key")
    return f"cond:{k}={v}"


def render(*, title: str, type_: str, state: str, tags: Sequence[str], source: str,
           author: str, body: str, conditions: Mapping[str, Any],
           conditions_note: Optional[str] = None) -> str:
    head = ["---", f"title: {_scalar(str(title))}", f"type: {_scalar(str(type_))}",
            "layer: project", f"state: {state}",
            "tags: [" + ", ".join(_scalar(str(t)) for t in tags) + "]",
            f"source: {_scalar(str(source))}", f"author: {_scalar(str(author))}", "---", ""]
    text = body.strip() + "\n"
    if not re.search(r"^## Conditions\s*$", text, re.MULTILINE):
        lines = [f"- `{k}`: {v}" for k, v in sorted(conditions.items(), key=lambda x: str(x[0]))]
        if conditions_note:
            lines.append(f"- {conditions_note}")
        if not lines:
            lines = ["- None named."]
        section = "## Conditions\n\n" + "\n".join(lines) + "\n"
        m = re.search(r"^## Source\s*$", text, re.MULTILINE)
        text = (text[:m.start()] + section + "\n" + text[m.start():] if m
                else text + "\n" + section)
    return "\n".join(head) + "\n" + text


def _rel(ws: Path, p: Path) -> str:
    return str(Path(p).relative_to(Path(ws)))


def path_of(ws: Path, rel: str) -> Path:
    """A fact path inside the workspace's knowledge folders; refused otherwise."""
    p = (Path(ws) / rel)
    try:
        r = p.resolve().relative_to(root(ws).resolve())
    except ValueError:
        raise KnowledgeError(f"{rel} is not under {KNOWLEDGE}/") from None
    if len(r.parts) != 2 or r.parts[0] not in FOLDERS or r.suffix != ".md":
        raise KnowledgeError(f"{rel}: a fact is knowledge/generic/<slug>.md or "
                             "knowledge/cluster/<slug>.md")
    if os.path.islink(p):
        raise KnowledgeError(f"{rel} is a symlink; refused")
    return Path(ws) / KNOWLEDGE / r


def _draft_text(ws: Path, *, folder: str, slug: str, title: str, type_: str, body: str,
                source: str, author: str, tags: Sequence[str] = (),
                conditions: Optional[Mapping[str, Any]] = None,
                conditions_note: Optional[str] = None) -> tuple[Path, str, str]:
    """(path, the draft's text, cluster id) for one fact; refused when the
    text fails the check. Writes nothing."""
    if folder not in FOLDERS:
        raise KnowledgeError(f"folder is one of {', '.join(FOLDERS)}")
    cid = cluster_id(ws)
    first = "generic" if folder == "generic" else f"cluster:{cid}"
    rest = [t for t in (str(x).strip() for x in tags) if t and t not in ("generic", first)]
    conditions = dict(conditions or {})
    conds = [cond_tag(k, v) for k, v in sorted(conditions.items(), key=lambda x: str(x[0]))]
    all_tags = [first] + [t for t in rest if t.startswith("repo:")] + conds \
        + [t for t in rest if not t.startswith("repo:") and t not in conds]
    text = render(title=title, type_=type_, state="draft", tags=all_tags, source=source,
                  author=author, body=body, conditions=conditions,
                  conditions_note=conditions_note)
    path = path_of(ws, f"{KNOWLEDGE}/{folder}/{slug}.md")
    probs = problems(text, folder=folder, slug=slug, names=watched_names(ws))
    if probs:
        raise KnowledgeError(f"{_rel(ws, path)} is refused: " + "; ".join(probs))
    return path, text, cid


def _put_draft(ws: Path, path: Path, text: str) -> bool:
    """Write the draft's text. A fact that is not a draft is never
    rewritten. True when the file changed."""
    if path.is_file():
        old = path.read_text(encoding="utf-8")
        meta, _b, _p = split(old)
        if (meta or {}).get("state") != "draft":
            raise KnowledgeError(f"{_rel(ws, path)} is {(meta or {}).get('state')!r}, not a "
                                 "draft; it is not rewritten (draft a new fact, with "
                                 "`supersedes:` in its body if it replaces this one)")
        if old == text:
            return False
        files.atomic_write_text(path, text)
        return True
    path.parent.mkdir(parents=True, exist_ok=True)
    files.atomic_write_text(path, text)
    return True


def draft(ws: Path, *, folder: str, slug: str, title: str, type_: str, body: str,
          source: str, author: str, by: str, tags: Sequence[str] = (),
          conditions: Optional[Mapping[str, Any]] = None,
          conditions_note: Optional[str] = None, case_id: Optional[str] = None,
          pool_id: str = ledger.CLUSTER, day: Optional[str] = None) -> dict[str, Any]:
    """Write one fact as a draft, record it, and ask the owner. Safe to run
    twice. A fact that is not a draft (approved, deprecated) is never
    rewritten: draft a new one. This always asks, with the standing rule on
    too: a fact drafted by the sweep or by hand is a new claim every later
    finding trusts, so only the owner approves it (findings guide design,
    owner 2026-11-25)."""
    ws = Path(ws)
    path, text, cid = _draft_text(ws, folder=folder, slug=slug, title=title, type_=type_,
                                  body=body, source=source, author=author, tags=tags,
                                  conditions=conditions, conditions_note=conditions_note)
    written = _put_draft(ws, path, text)
    data, digest, meta = _drafted(ws, path, by=by, cid=cid, pool_id=pool_id, case_id=case_id)
    return dict(_ask(ws, path, data, digest, meta, by=by, cid=cid, pool_id=pool_id,
                     case_id=case_id, day=day),
                path=_rel(ws, path), written=written)


def _drafted(ws: Path, path: Path, *, by: str, cid: str, pool_id: str,
             case_id: Optional[str]) -> tuple[bytes, str, dict[str, Any]]:
    """Record the draft as written (a `fact-drafted` event, once per
    bytes). (its bytes, their sha256, its front matter)."""
    rel = _rel(ws, path)
    data = path.read_bytes()
    digest = sha(data)
    meta, _body, _p = split(data.decode("utf-8"))
    meta = meta or {}
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        "fact-drafted", who=by, source="agent", cluster_id=cid, pool_id=pool_id,
        case_id=None, key=["fact", rel, digest],
        detail={"fact": rel, "slug": path.stem, "sha256": digest,
                "title": meta.get("title"), "type": meta.get("type"),
                "case_id": case_id})])
    return data, digest, meta


def _ask(ws: Path, path: Path, data: bytes, digest: str, meta: Mapping[str, Any], *,
         by: str, cid: str, pool_id: str, case_id: Optional[str],
         day: Optional[str], why: Sequence[str] = ()) -> dict[str, Any]:
    """The owner's fact-approval item for this draft (the same item when it
    was asked on an earlier day). `why`: the "Why this asks you" block
    (standing_rule.why_lines), when the standing rule is the reason."""
    rel = _rel(ws, path)
    body = "\n".join([
        f"An agent drafted the {meta.get('type')} fact `{rel}`. A draft reaches no "
        "agent. Approved, it is given to agents whose finding it matches (its cluster, its "
        "components, its conditions).", "",
        f"Draft sha256: `{digest}`", "", "The fact, as drafted:", "", "````markdown",
        data.decode("utf-8").rstrip(), "````", ""] + ((list(why) + [""]) if why else []) + [
        "In chat instead: `ascender knowledge approve "
        f"{rel} --digest {digest[:12]} --who <you>` (or `reject`). If the draft changes, "
        "this item no longer approves it; the new draft gets its own item."])
    old = _item_for(ws, rel, digest)        # asked on an earlier day: the same item
    if old is not None:
        return {"item": old, "sha256": digest}
    ipath, _new = inbox.write_item(
        ws, day=day or ledger.now_text()[:10], kind=ITEM_KIND, key=[rel, digest[:12]],
        # With a finding, inbox.write_item names it first (its title and
        # ID), so the title here says only what is asked (findings guide
        # design, owner 2026-11-25, "Inbox items").
        title=(f"Approve the {meta.get('type')} fact drafted for it?" if case_id else
               f"Approve the fact \"{meta.get('title')}\"?"), body=body,
        choices=[{"choice": "approve", "means": "the fact is approved as drafted"},
                 {"choice": "reject", "means": "it is set to deprecated; it reaches no agent"}],
        cluster_id=cid, pool_id=pool_id, case_id=case_id, refs=[rel],
        created_by=by)
    return {"item": ipath.stem, "sha256": digest}


def _item_for(ws: Path, rel: str, digest: str) -> Optional[str]:
    """The fact-approval item already asking about this very draft, or None."""
    for it in inbox.items(ws):
        if it.get("kind") == ITEM_KIND and list(it.get("refs") or []) == [rel] and \
                f"Draft sha256: `{digest}`" in Path(it["path"]).read_text(encoding="utf-8"):
            return str(it["item_id"])
    return None


def decision_slug(case_id: str, round_: int = 1) -> str:
    """One per round: a reopened finding's later rounds end in `-round-N`
    (standing_rule.decision_slug; a test holds them equal)."""
    base = re.sub(r"[^a-z0-9._-]+", "-", f"decision-{case_id}".lower()).strip("-")
    return base if round_ <= 1 else f"{base}-round-{round_}"


def draft_decision(ws: Path, case: Mapping[str, Any], verdict: Mapping[str, Any], *,
                   by: str, verdict_sha256: str) -> dict[str, Any]:
    """The `decision` fact a case's verdict teaches, as a draft with the
    case's conditions (plan Phase 8: "a fact from each verdict"). A cluster
    fact: the verdict was reached on this cluster. Safe to run twice.

    The draft and its `fact-drafted` event are written as always. Then, when
    the standing rule approves it (standing_rule.check_decision_fact: the
    rule is on, and this is the finding's own decision fact naming its
    verdict's sha256), it is approved under the rule, with no inbox item:
    it only restates a verdict already made (findings guide design, owner
    2026-11-25, "Facts and rules"). It is approved unattended too: the rule
    is the owner's choice, made earlier in an attended session. Otherwise it
    asks the owner, exactly as before the rule. An item that asked about
    this same draft before the rule was on is closed when the rule approves
    it; one the owner already answered (the answer not acted on yet) keeps
    the owner's say, and the rule does not approve it.

    Returns "path", "item" (None when approved under the rule), "sha256"
    (the draft's, as the fact-drafted event names it) and "written"; under
    the rule also "state", "approved_under_rule" (the fact-approved event
    id), "approved_sha256" and "why"."""
    ws = Path(ws)
    case_id = str(case["case_id"])
    cid, cond = str(case["cluster_id"]), dict(verdict.get("conditions") or {})
    comps = case_components(case) or set()
    level = str(verdict["level"])
    links = list(verdict.get("evidence_links") or [])
    lines = [f"Case `{case['case_id']}` (pool `{case['pool_id']}`) reached Verdict: "
             f"**{level}**, for {verdict.get('goes_to')}.", "",
             str(verdict.get("reason") or "").strip(), ""]
    if verdict.get("missing"):
        lines += ["What was missing: " + "; ".join(str(m) for m in verdict["missing"]), ""]
    wk = verdict.get("workaround")
    lines += ["Workaround in place: " + ("yes" if wk is True else "no" if wk is False
                                         else "not said"), ""]
    if links:
        lines += ["Evidence:", ""] + [f"- `{x}`" for x in links] + [""]
    note = None
    if not cond:
        base = (case.get("baseline") or {}).get("snapshot_id")
        note = ("None were named at Verdict, so this holds only for this pool on this "
                "cluster" + (f", as it was on {base}" if base else "") + ".")
    lines += ["## Source", "", f"- `cases/{case['case_id']}/verdict.json` (sha256 "
              f"`{verdict_sha256}`)"]
    pool_id = str(case["pool_id"])
    path, text, fcid = _draft_text(
        ws, folder="cluster", slug=decision_slug(case_id, len(case.get("rounds") or []) + 1),
        title=f"Verdict {level}: {case.get('title') or case_id}",
        type_="decision", body="\n".join(lines),
        source=f"case {case_id} verdict ({verdict_sha256[:12]})",
        author=by, tags=sorted(comps) + ["decision"], conditions=cond,
        conditions_note=note)
    rel = _rel(ws, path)
    done = _approved_under_rule(ws, path, rel, text, case_id)
    if done is not None:
        return done
    written = _put_draft(ws, path, text)
    data, digest, meta = _drafted(ws, path, by=by, cid=fcid, pool_id=pool_id,
                                  case_id=case_id)
    grant = standing_rule.check_decision_fact(ws, rel=rel, meta=meta, case_id=case_id)
    asked = _item_for(ws, rel, digest)
    if grant.ok and asked is not None and inbox.status(ws, {"item_id": asked}) != "open":
        # The owner answered this draft's item, and the answer waits to be
        # acted on: their say comes first, so the rule does not approve it.
        grant = None
    if grant is None or not grant.ok:
        # The standing rule's whole answer, when it is why this asks (issue
        # #36); not when the owner's own answer comes first (grant None).
        why = grant.explain() if grant is not None else None
        shown = standing_rule.why_lines(why)
        if grant is not None and not shown:
            # The rule does not cover the step (it is off, say): its
            # conditions, worked out all the same, say which one failed, if
            # one did (issue #148). Never an approval.
            shown = standing_rule.why_lines(standing_rule.read_decision_fact(
                ws, rel=rel, meta=meta, case_id=case_id).explain(rule_why=grant.why))
        return dict(_ask(ws, path, data, digest, meta, by=by, cid=fcid, pool_id=pool_id,
                         case_id=case_id, day=None, why=shown),
                    path=rel, written=written, why_asks=why)
    rec = grant.record()
    facts = rec["facts"]
    ev = _write_choice(
        ws, path, rel, data, meta, "approve", who=rec["who"], source=rec["source"],
        key=["approve", rel, digest, rec["source"]],
        detail={"step": rec["step"], "why": rec["why"], "rule_event": rec["rule_event"],
                "rule_by": rec["rule_by"], "rule_on_at": rec["rule_on_at"],
                "case_id": facts.get("case_id"),
                "verdict_sha256": facts.get("verdict_sha256")})
    if asked is not None:
        # Asked before the rule was on: approved now, so the item is closed.
        inbox.mark_handled(ws, asked, by=f"ascender knowledge ({by})",
                           result=f"approved by Ascender under the standing rule "
                                  f"({ev['event_id']})", answer_digest=None)
    return {"path": rel, "item": None, "sha256": digest, "written": written,
            "state": "approved", "approved_under_rule": ev["event_id"],
            "approved_sha256": ev["detail"]["sha256"], "why": grant.text()}


def _approved_under_rule(ws: Path, path: Path, rel: str, text: str,
                         case_id: str) -> Optional[dict[str, Any]]:
    """The verdict's decision fact, already approved under the standing rule
    from this very draft, and the approval still stands: what draft_decision
    returned then (so a second run changes nothing). None otherwise."""
    if path.is_symlink() or not path.is_file():
        return None
    data = path.read_bytes()
    meta, _b, _p = split(data.decode("utf-8", errors="replace"))
    if (meta or {}).get("state") != "approved":
        return None
    mine = [e for e in _events(ws) if (e.get("detail") or {}).get("fact") == rel]
    last = mine[-1] if mine else {}
    d = last.get("detail") or {}
    if last.get("kind") != "fact-approved" or last.get("source") != standing_rule.SOURCE \
            or d.get("case_id") != case_id \
            or d.get("draft_sha256") != sha(text.encode("utf-8")):
        return None
    appr = approval(ws, rel, data, mine)
    if not appr["approved"]:
        return None
    return {"path": rel, "item": None, "sha256": d["draft_sha256"], "written": False,
            "state": "already", "approved_under_rule": last["event_id"],
            "approved_sha256": d.get("sha256"), "why": appr["why"]}


# --------------------------------------------------------------------------- #
# The owner's approval
# --------------------------------------------------------------------------- #


def _human(source: str, who: Optional[str], what: str,
           environ: Optional[Mapping[str, str]]) -> str:
    if source not in ledger.HUMAN_SOURCES:
        raise KnowledgeError(f"{what}: only the owner does this, in chat, the inbox or the page")
    if source in ledger.LIVE_SOURCES:
        unattended.refuse_if_set(what, environ)
    who = str(who or "").strip()
    if not who:
        raise KnowledgeError(f"{what}: say who chose (--who)")
    if who.lower() in ("tick", "agent", "ascender"):
        raise KnowledgeError(f"{what}: `{who}` is not a person")
    return who


def _set_state(text: str, state: str) -> str:
    head, sep, rest = text[4:].partition("\n---\n")
    lines = head.split("\n")
    n = [i for i, l in enumerate(lines) if re.match(r"^state:", l)]
    if len(n) != 1:
        raise KnowledgeError("the front matter must hold exactly one state: line")
    lines[n[0]] = f"state: {state}"
    return "---\n" + "\n".join(lines) + sep + rest


def _rule_approved_last(mine: Sequence[Mapping[str, Any]], data: bytes
                        ) -> Optional[Mapping[str, Any]]:
    """The fact's newest choice when it is the standing rule's approval of
    these very bytes, else None."""
    last = mine[-1] if mine else None
    if not last or last.get("kind") != "fact-approved" \
            or last.get("source") != standing_rule.SOURCE \
            or (last.get("detail") or {}).get("sha256") != sha(data):
        return None
    return last


def rule_approval_to_undo(ws: Path, rel: str, *, event_id: Optional[str] = None
                          ) -> Optional[dict[str, Any]]:
    """{"path", "digest" (the draft's sha256), "event"} when the fact at
    `rel` is approved, and its newest choice is the standing rule's approval
    of these bytes (and, given `event_id`, that very event). Then the owner
    may reject it (decide, choice reject). None otherwise. Reads only."""
    ws = Path(ws)
    path = path_of(ws, rel)
    rel = _rel(ws, path)
    if path.is_symlink() or not path.is_file():
        return None
    data = path.read_bytes()
    meta, _b, bad = split(data.decode("utf-8", errors="replace"))
    if bad or (meta or {}).get("state") != "approved":
        return None
    mine = [e for e in _events(ws) if (e.get("detail") or {}).get("fact") == rel]
    last = _rule_approved_last(mine, data)
    if last is None or (event_id is not None and last.get("event_id") != event_id):
        return None
    return {"path": rel, "digest": str((last.get("detail") or {}).get("draft_sha256") or ""),
            "event": last.get("event_id")}


def decide(ws: Path, rel: str, choice: str, *, digest: str, who: str, source: str,
           note: Optional[str] = None, item: Optional[str] = None,
           environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """The owner approves or rejects one draft, named by its sha256 (at least
    12 characters). Safe to run twice. Only a human source: the standing
    rule never comes through here (it approves only a verdict's decision
    fact, in draft_decision).

    The owner may also reject a fact the standing rule approved, while that
    approval is still the fact's newest choice: the undo of the design's
    "No longer needs you" list ("You can undo any of them from the map";
    findings guide design, owner 2026-11-25). It is named by the draft's
    sha256 (as the rule approved it) or the approved file's, needs a note
    saying why, and sets the fact to deprecated, as a rejection does. Only
    the rule's approval is taken back this way: the owner's own approval is
    final, as before."""
    if choice not in ("approve", "reject"):
        raise KnowledgeError("the choice is approve or reject")
    who = _human(source, who, f"{choice} a fact", environ)
    ws = Path(ws)
    path = path_of(ws, rel)
    rel = _rel(ws, path)
    if not path.is_file():
        raise KnowledgeError(f"no fact {rel}")
    data = path.read_bytes()
    text = data.decode("utf-8")
    meta, _b, bad = split(text)
    if bad:
        raise KnowledgeError(f"{rel}: {bad}")
    state = meta.get("state")
    done = "approved" if choice == "approve" else "deprecated"
    events = _events(ws)
    mine = [e for e in events if (e.get("detail") or {}).get("fact") == rel]
    want = str(digest or "").strip().lower()
    if state == done and mine and (mine[-1].get("detail") or {}).get("sha256") == sha(data) \
            and any(str((mine[-1].get("detail") or {}).get(k) or "").startswith(want)
                    for k in ("draft_sha256", "rule_draft_sha256")
                    if k == "draft_sha256" or (mine[-1].get("detail") or {}).get(k)):
        return {"state": "already", "path": rel, "event": mine[-1]["event_id"]}
    undo = _rule_approved_last(mine, data) if choice == "reject" and state == "approved" \
        else None
    if undo is not None:
        if not str(note or "").strip():
            raise KnowledgeError(f"rejecting {rel}, which Ascender approved under the standing "
                                 "rule: say why (--note)")
        drafted = str((undo.get("detail") or {}).get("draft_sha256") or "")
        if len(want) < 12 or not (sha(data).startswith(want) or drafted.startswith(want)):
            raise KnowledgeError(f"{rel} is not the fact the answer names (its sha256 is "
                                 f"{sha(data)[:12]}..., drafted as {drafted[:12]}...; the "
                                 f"answer names {want or 'none'})")
        ev = _write_choice(ws, path, rel, data, meta, "reject", who=who, source=source,
                           key=["undo", rel, sha(data)],
                           detail={"item": item, "note": note, "undoes": undo["event_id"],
                                   "rule_draft_sha256": drafted})
        return {"state": "deprecated", "path": rel, "event": ev["event_id"],
                "undoes": undo["event_id"]}
    if state != "draft":
        raise KnowledgeError(f"{rel} is {state!r}, not a draft; only a draft is approved "
                             "or rejected")
    d = str(digest or "").strip().lower()
    if len(d) < 12 or not sha(data).startswith(d):
        raise KnowledgeError(f"{rel} changed since it was asked (its sha256 is "
                             f"{sha(data)[:12]}..., the approval names {d or 'none'}); "
                             "answer the newer item")
    probs = problems(text, folder=path.parent.name, slug=path.stem, names=watched_names(ws))
    if probs:
        raise KnowledgeError(f"{rel} fails the check: " + "; ".join(probs))
    ev = _write_choice(ws, path, rel, data, meta, choice, who=who, source=source,
                       key=[choice, rel, sha(data)], detail={"item": item, "note": note})
    return {"state": done, "path": rel, "event": ev["event_id"]}


def _write_choice(ws: Path, path: Path, rel: str, data: bytes, meta: Mapping[str, Any],
                  choice: str, *, who: str, source: str, key: Sequence[Any],
                  detail: Mapping[str, Any]) -> dict[str, Any]:
    """The one write of an approval or a rejection: the file's state turns
    to approved (or deprecated), and a fact-approved (or fact-rejected)
    event names the new file's sha256 and the draft's. The owner's choice
    (decide) and the standing rule's (draft_decision) both come here, so the
    two can't drift apart. The caller has checked who may choose."""
    done = "approved" if choice == "approve" else "deprecated"
    new = _set_state(data.decode("utf-8"), done)
    files.atomic_write_text(path, new)
    tags = meta.get("tags") or []
    cid = tags[0].split(":", 1)[1] if tags and str(tags[0]).startswith("cluster:") \
        else cluster_id(ws)
    if choice == "approve":
        kind = "fact-approved"
    else:
        kind = "fact-rejected"
    ev = ledger.make(
        kind, who=who, source=source,
        cluster_id=cid, pool_id=ledger.CLUSTER, key=list(key),
        detail={"fact": rel, "slug": path.stem, "title": meta.get("title"),
                "state": done, "sha256": sha(new.encode("utf-8")), "draft_sha256": sha(data),
                **dict(detail)})
    ledger.append(ledger.workspace_events(ws), [ev])
    return ev


def answer(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any],
           environ: Optional[Mapping[str, str]] = None) -> str:
    """Act on the owner's answer to a fact-approval item."""
    refs = list(item.get("refs") or [])
    if not refs:
        raise KnowledgeError("the item names no fact")
    key_digest = _item_digest(ws, item, refs[0])
    res = decide(ws, refs[0], ans["choice"], digest=key_digest, who=ans["who"],
                 source=ans.get("source") or "inbox", note=ans.get("note"), item=str(item["item_id"]),
                 environ=environ)
    return f"{res['path']}: {res['state']}"


def _item_digest(ws: Path, item: Mapping[str, Any], rel: str) -> str:
    """The draft sha256 the item was written for (from its body)."""
    text = Path(str(item.get("path") or inbox.inbox_dir(ws) / f"{item['item_id']}.md")) \
        .read_text(encoding="utf-8")
    m = re.search(r"^Draft sha256: `([0-9a-f]{64})`$", text, re.MULTILINE)
    if not m:
        raise KnowledgeError(f"item {item['item_id']} names no draft sha256")
    return m.group(1)


# --------------------------------------------------------------------------- #
# Selection
# --------------------------------------------------------------------------- #


def fact_components(tags: Iterable[str]) -> set[str]:
    return {COMPONENT_TAGS[t] for t in tags if t in COMPONENT_TAGS}


def case_components(case: Mapping[str, Any]) -> Optional[set[str]]:
    """The components a case's signals name; None when one names none (can't
    be told apart)."""
    out: set[str] = set()
    for s in case.get("signals") or []:
        comp = ((s.get("key") or {}).get("component") or "").strip()
        if comp not in CASE_COMPONENTS:
            return None
        out |= CASE_COMPONENTS[comp]
    return out or None


def _known(conditions: Mapping[str, Any]) -> dict[str, str]:
    """The case's conditions as cond tags read them: key -> value word."""
    out = {}
    for k, v in (conditions or {}).items():
        k = str(k)
        if k.startswith("cond:"):
            k = k[5:]
        m = _COND.match(cond_tag(k, v))
        if m:
            out[m.group(1)] = m.group(2)
    return out


def given(ws: Path, cid: str, *, repo: Optional[str] = None, tags: Iterable[str] = (),
          rows: Optional[list[dict[str, Any]]] = None) -> list[dict[str, Any]]:
    """Approved facts that hold on cluster `cid`: generic ones and its own."""
    want = set(tags)
    out = []
    for r in rows if rows is not None else read_all(ws):
        if not r["given"]:
            continue
        ftags = r["tags"]
        first = ftags[0] if ftags else ""
        if first != "generic" and first != f"cluster:{cid}":
            continue
        if repo and any(t.startswith("repo:") for t in ftags) \
                and f"repo:{repo}" not in ftags and not any(t.endswith("/" + repo)
                                                            for t in ftags):
            continue
        if want and not (want & set(ftags)):
            continue
        out.append(r)
    return out


def for_case(ws: Path, case: Mapping[str, Any]) -> dict[str, Any]:
    """The facts an agent working on this case is given, and why each other
    fact is not. A left-out fact is named by path only: no draft's words
    reach an agent."""
    rows = read_all(ws)
    cid = str(case["cluster_id"])
    comps = case_components(case)
    known = _known(case.get("conditions") or {})
    out, left = [], []
    on_cluster = {r["path"] for r in given(ws, cid, rows=rows)}
    for r in rows:
        if r["path"] not in on_cluster:
            left.append({"path": r["path"], "why": r["not_given_why"] or "it holds on "
                         "another cluster"})
            continue
        fc = fact_components(r["tags"])
        if comps is not None and fc and not (fc & comps):
            left.append({"path": r["path"], "why": "about " + ", ".join(sorted(fc))
                         + "; the finding is about " + ", ".join(sorted(comps))})
            continue
        unchecked, clash = [], []
        for t in r["tags"]:
            m = _COND.match(t)
            if not m:
                continue
            k, v = m.groups()
            if k not in known:
                unchecked.append(t)
            elif known[k].lower() != v.lower():
                clash.append(f"{t} (the finding says {known[k]})")
        if clash:
            left.append({"path": r["path"], "why": "its conditions do not hold: "
                         + ", ".join(clash)})
            continue
        out.append({"path": r["path"], "title": r["title"], "type": r["type"],
                    "tags": r["tags"], "source": r["source"], "unchecked": unchecked,
                    "body": r["body"]})
    return {"case_id": case.get("case_id"), "cluster_id": cid,
            "components": sorted(comps) if comps is not None else None,
            "conditions": known, "facts": out, "left_out": left}


# --------------------------------------------------------------------------- #
# CLI: ascender knowledge ...
# --------------------------------------------------------------------------- #


def _ws(a: argparse.Namespace) -> Optional[Path]:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(a):
        return None
    return Path(os.path.expanduser(a.workspace))


def _pairs(items: Optional[list[str]]) -> dict[str, str]:
    out = {}
    for x in items or []:
        k, sep, v = x.partition("=")
        if not sep or not k.strip():
            raise KnowledgeError(f"{x!r}: give KEY=VALUE")
        out[k.strip()] = v.strip()
    return out


def _cmd(a: argparse.Namespace) -> int:
    ws = _ws(a)
    if ws is None:
        return 2
    try:
        if a.knowledge_command == "check":
            doc = check(ws)
            if a.json:
                print(json.dumps(doc, indent=1, sort_keys=True))
            else:
                print(f"{doc['facts']} fact(s); {doc['given']} given to agents; "
                      f"{len(doc['drafts'])} draft(s); {len(doc['bad'])} fail the check.")
                for b in doc["bad"]:
                    print(f"  BAD {b['path']}: " + "; ".join(b["problems"]))
                for p in doc["approved_without_event"]:
                    print(f"  NOT GIVEN {p}: says approved, but no owner approval names "
                          "these bytes")
                if doc["legacy_approvals"]:
                    print(f"  {len(doc['legacy_approvals'])} approval(s) name no sha256 "
                          "(before Phase 8); taken by path")
            return 1 if doc["bad"] else 0
        if a.knowledge_command == "draft":
            body = Path(a.body_file).read_text(encoding="utf-8") if a.body_file \
                else sys.stdin.read()
            res = draft(ws, folder=a.folder, slug=a.slug, title=a.title, type_=a.type,
                        body=body, source=a.source, author=a.author, by=a.by,
                        tags=a.tag or (), conditions=_pairs(a.cond), case_id=a.case)
            print(f"{res['path']}: draft ({'written' if res['written'] else 'unchanged'}); "
                  f"the owner's item: {res['item']}")
            return 0
        if a.knowledge_command in ("approve", "reject"):
            res = decide(ws, a.path, a.knowledge_command, digest=a.digest, who=a.who,
                         source="chat", note=a.note)
            print(f"{res['path']}: {res['state']}")
            return 0
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (KnowledgeError, inbox.InboxError, ledger.EventError) as exc:
        print(f"STOPPED: {exc}")
        return 1
    return 2


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("knowledge", help="knowledge facts: check, draft, approve")
    sub = p.add_subparsers(dest="knowledge_command", required=True)
    c = sub.add_parser("check", help="check every fact; say which are given to agents")
    c.add_argument("--workspace", default=None)
    c.add_argument("--json", action="store_true")
    c.set_defaults(func=_cmd)
    d = sub.add_parser("draft", help="write a fact as a draft and ask the owner")
    d.add_argument("--workspace", default=None)
    d.add_argument("--folder", choices=FOLDERS, required=True)
    d.add_argument("--slug", required=True)
    d.add_argument("--title", required=True)
    d.add_argument("--type", required=True, help="gotcha, decision, pattern, reference, ...")
    d.add_argument("--tag", action="append", help="repo:<org>/<name>, or a topic word")
    d.add_argument("--cond", action="append", help="KEY=VALUE: a condition it holds under")
    d.add_argument("--source", required=True)
    d.add_argument("--author", required=True)
    d.add_argument("--body-file", default=None, help="the body (stdin when not given)")
    d.add_argument("--case", default=None, metavar="ID",
                   help="the finding the fact comes from, if any")
    d.add_argument("--by", default="agent session")
    d.set_defaults(func=_cmd)
    for name in ("approve", "reject"):
        x = sub.add_parser(name, help=f"the owner's {name} of a draft fact (chat)")
        x.add_argument("--workspace", default=None)
        x.add_argument("path", help="knowledge/<folder>/<slug>.md")
        x.add_argument("--digest", required=True, help="the draft's sha256 (12+ characters)")
        x.add_argument("--who", required=True)
        x.add_argument("--note", default=None)
        x.set_defaults(func=_cmd)

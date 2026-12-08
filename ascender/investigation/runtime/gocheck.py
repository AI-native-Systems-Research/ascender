"""One check for every approval that is not a launch (Ascender plan G3).

Four owner approvals are not launches: approving a plan, letting a draft
answer become final, filing an issue, and (G6) a rung 3 hand-off. Each uses the same card, short
code and answer format as a launch (ascender/inbox.py), and one small check:

    runtime.py go-card  --kind plan|draft|issue|rung3 --subject FILE [--inbox DIR]
    runtime.py go-check --kind plan|draft|issue|rung3 --subject FILE
                        (--item ITEM.md | --quote "<owner's reply>" --who NAME
                         [--source chat|ui])

`--source ui` is a go the owner gave on their local page (`ascender ui`)
instead of chat: one click, then Confirm, with no code to type; the page
puts the item's own short code in the quote (findings guide design, owner
2026-11-25). It has the same checks as chat (the text must hold the short
code, and a name is needed) and is refused wherever chat is.

The subject is the exact file being approved (plan.md, the draft
answer.json, the issue text, the rung 3 handoff.json). Its digest is on the card.

The kind is part of the short code: the code is the first 12 hex digits of
sha256("ains.approval/<kind>" + newline + <subject digest>). A launch's
code is its material digest's short code, so a plan's code never approves
a launch, and a draft's code never approves a plan.

In an unattended session (unattended.py) a chat or ui go is refused, and so is
any go to file an issue and any rung 3 go (rung 3 needs someone present);
an inbox go for a plan or a draft is checked as usual. The refusal comes
before the item or its answer is read, and the check never writes, so a
refused go stays in the inbox for an attended session. `recorded=True`
re-checks a go already recorded in an attended session (_review.py): a
rung 3 go then follows the plan and draft rules.

The check keeps no memory. It writes nothing and opens no database. The
same good answer passes every time it is checked, so the caller must keep
its own "used once" record (Ascender does, Phase 4). The check prints what
the caller needs for that record: the item ID and the answer's digest.

The card is rebuilt from the subject every time, so nothing needs to be
stored to check it byte for byte.

A rung 3 card also shows what the owner approves: the stated cost, the
evidence (problem, setting, goal, side effects) and the steps that need
more than this go, read from handoff.json. A rung 3 subject that is not a
hand-off with a stated cost is refused: the owner must see the cost.

The owner's standing rule (findings guide design, owner 2026-11-25) does
not change this check. With the rule on, a plan or a draft answer is
approved by Ascender itself, with no card and no go: runtime/goes.py
use_rule asks ascender/standing_rule.py and records the approval in its
own table. Every go checked here is still the owner's, with the same
rules, and an issue or rung 3 hand-off is never approved under the rule.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from ascender import inbox as IB
from . import unattended

KINDS = {
    "plan": ("plan", "approves this plan. It launches nothing: every launch "
                     "in it still needs its own go"),
    "draft": ("draft answer", "lets this exact draft answer become the final answer"),
    "issue": ("issue", "allows filing this exact issue text, once"),
    # G6: a rung 3 hand-off (sim2real_handoff.py). Approving the plan does
    # not approve rung 3; this go does, for this exact handoff.json.
    "rung3": ("rung 3 hand-off", "approves this rung 3 hand-off, at the cost it "
                                 "states. It launches nothing: a person runs it on a "
                                 "separate test cluster"),
}
CODE_PREFIX = "ains.approval/"


class GoCheckError(Exception):
    """The go is refused; the message says why."""


def kind_code(kind: str, subject_digest: str) -> str:
    if kind not in KINDS:
        raise GoCheckError(f"--kind must be one of {', '.join(KINDS)}")
    h = hashlib.sha256(f"{CODE_PREFIX}{kind}\n{subject_digest}".encode("utf-8"))
    return h.hexdigest()[:12]


def item_kind(kind: str) -> str:
    return f"{kind}-approval"


HANDOFF_SCHEMA = "investigation.rung3-handoff/v1"


@dataclass
class Subject:
    kind: str
    name: str
    digest: str
    size: int
    #: Lines the card shows about what is approved (rung 3: cost, evidence).
    facts: tuple[str, ...] = ()

    @property
    def code(self) -> str:
        return kind_code(self.kind, self.digest)


def subject(kind: str, path: Path, name: str | None = None) -> Subject:
    if kind not in KINDS:
        raise GoCheckError(f"--kind must be one of {', '.join(KINDS)}")
    try:
        data = Path(path).read_bytes()
    except OSError as e:
        raise GoCheckError(f"--subject {path}: {e.strerror or e}") from None
    facts = _rung3_facts(data) if kind == "rung3" else ()
    return Subject(kind, name or Path(path).name, IB.sha256_hex(data), len(data), facts)


def _one_line(v: Any) -> str:
    return " ".join(str(v).split())


def _rung3_facts(data: bytes) -> tuple[str, ...]:
    """What a rung 3 card shows: the cost and the evidence, from handoff.json."""
    try:
        h = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise GoCheckError("a rung 3 subject must be a handoff.json "
                           "(sim2real_handoff.py prepare)") from None
    ev = h.get("evidence") if isinstance(h, dict) else None
    cost = ev.get("cost") if isinstance(ev, dict) else None
    if (not isinstance(h, dict) or h.get("schema") != HANDOFF_SCHEMA
            or not isinstance(cost, dict)
            or not all(cost.get(k) not in (None, "") for k in ("estimate", "amount", "unit"))):
        raise GoCheckError("a rung 3 subject must be a handoff.json with its cost stated "
                           f"(schema {HANDOFF_SCHEMA}, evidence.cost estimate, amount and "
                           "unit): the owner must see the cost")

    def block(k: str) -> dict:
        b = ev.get(k)
        return b if isinstance(b, dict) else {}

    def files(b: dict) -> str:
        fs = [str(f) for f in b.get("evidence") or [] if isinstance(f, str)]
        return f" (evidence: {', '.join(fs)})" if fs else ""

    prob, st, goal = block("problem"), block("setting"), block("goal")
    out = [f"- cost: {_one_line(cost['estimate'])} ({_one_line(cost['amount'])} "
           f"{_one_line(cost['unit'])})",
           f"- problem, measured: {_one_line(prob.get('summary') or 'not stated')}"
           + files(prob),
           f"- setting: {_one_line(st.get('name') or 'not stated')}: "
           f"{_one_line(st.get('link') or 'not stated')}" + files(st),
           f"- goal: {_one_line(goal.get('id') or 'not stated')}"
           + (f" (pool {_one_line(goal['pool'])})" if goal.get("pool") else "")
           + f": {_one_line(goal.get('predicted_gain') or 'not stated')}",
           "- side effects to watch: "
           + ("; ".join(_one_line(x) for x in ev.get("side_effects") or []) or "not stated")]
    if h.get("name") or h.get("image"):
        out.append(f"- algorithm: {_one_line(h.get('name') or '?')}, image "
                   f"`{_one_line(h.get('image') or '?')}`")
    for step in h.get("steps") or []:
        if isinstance(step, dict) and step.get("step"):
            out.append(f"- step {_one_line(step['step'])}: needs "
                       f"{_one_line(step.get('needs') or 'not stated')}; run by "
                       f"{_one_line(step.get('run_by') or 'not stated')}")
    if h.get("cluster_rule"):
        out.append(f"- rule: {_one_line(h['cluster_rule'])}")
    out.append("- your go says: you approve the cost above, and you will set up the "
               "separate test cluster yourself and run this on it; nothing creates or "
               "deploys a cluster for you, and the register step needs its own go")
    return tuple(out)


def render_card(s: Subject) -> str:
    words, approves = KINDS[s.kind]
    code = s.code
    return "\n".join([
        f"## Approval card: {words}, {s.name}",
        "",
        f"- kind: {s.kind}",
        f"- what a go does: {approves}",
        f"- file: {s.name}",
        f"- file digest: `{s.digest}`",
        f"- size: {s.size} bytes",
        f"- short code: **{code}**",
        "",
        *((["### What this go approves", "", *s.facts, ""]) if s.facts else []),
        "### To approve",
        "",
        f"Reply in chat with your go and the short code **{code}**, or answer the "
        "inbox item if this card came in one. This code is for this "
        f"{words} of this exact file only. It approves no launch and nothing else.",
        "",
    ])


def title(s: Subject, header: Mapping[str, Any] | None = None) -> str:
    """The item's heading. With a `finding` (its title) and a `case_id` in
    the item's header, it names the finding first (inbox.finding_heading;
    findings guide design, owner 2026-11-25: "each names its finding in its
    first line"). An item written before that has no `finding` key and
    keeps its old heading, so its bytes still check."""
    if s.kind == "rung3":
        base = f"Run this on a test cluster? Approve the rung 3 hand-off: {s.name}"
    else:
        base = f"Approve the {KINDS[s.kind][0]}: {s.name}"
    h = header or {}
    if isinstance(h.get("finding"), str) and isinstance(h.get("case_id"), str):
        return IB.finding_heading(h["case_id"], h["finding"], base)
    return base


def write_item(s: Subject, inbox: Path, *, header: Mapping[str, Any] | None = None,
               refs: list[str] | None = None, day: str | None = None) -> tuple[Path, bool]:
    """Write the inbox item for this subject. Safe to run twice: an item with
    the same ID that is already there is left as it is."""
    day = day or IB.today()
    iid = IB.item_id(day, item_kind(s.kind), s.digest)
    path = Path(inbox) / f"{iid}.md"
    if path.is_file():
        return path, False
    text = IB.render_item(iid=iid, kind=item_kind(s.kind), day=day,
                          title=title(s, header), card=render_card(s), code=s.code,
                          inbox=Path(inbox), refs=list(refs or []), header=dict(header or {}),
                          approves=f"to approve this {KINDS[s.kind][0]}")
    IB.write_text_atomic(path, text.encode("utf-8"))
    return path, True


def _split_item(text: str) -> tuple[dict[str, Any], str]:
    if not text.startswith("---\n"):
        raise GoCheckError("the item has no header")
    end = text.find("\n---\n", 3)
    if end < 0:
        raise GoCheckError("the item's header is not closed")
    head: dict[str, Any] = {}
    for line in text[4:end].split("\n"):
        k, sep, v = line.partition(": ")
        if not sep:
            raise GoCheckError("the item's header was changed")
        try:
            head[k] = json.loads(v)
        except ValueError:
            raise GoCheckError("the item's header was changed") from None
    return head, text[end + len("\n---\n"):]


def _flag(s: Subject, source: str, env: Mapping[str, str] | None,
          recorded: bool = False) -> None:
    try:
        unattended.check(unattended.GO_CHECK, source=source, kind=s.kind, env=env,
                         recorded=recorded)
    except unattended.Refused as e:
        raise GoCheckError(str(e)) from None


def check_item(s: Subject, item: Path, *, env: Mapping[str, str] | None = None,
               recorded: bool = False) -> dict[str, Any]:
    """Check an inbox item and its answer for this subject. Returns the
    facts the caller records; raises GoCheckError otherwise. `recorded`:
    this go was already recorded and is checked again (unattended.py)."""
    _flag(s, "inbox", env, recorded)
    try:
        text = IB.read_regular(Path(item), "item").decode("utf-8")
    except IB.InboxError as e:
        raise GoCheckError(str(e)) from None
    except UnicodeDecodeError:
        raise GoCheckError("the item is not UTF-8 text") from None
    head, body = _split_item(text)
    iid = head.get("item_id")
    day = head.get("day")
    if (head.get("schema") != IB.ITEM_SCHEMA or head.get("kind") != item_kind(s.kind)
            or not isinstance(day, str)
            or iid != IB.item_id(day, item_kind(s.kind), s.digest)):
        raise GoCheckError("the item is not this file's approval item (kind, ID or "
                           "file digest differ)")
    if head.get("short_code") != s.code:
        raise GoCheckError("the item's short code is not this card's")
    inbox = Path(item).parent
    if head.get("answer_file") != IB.answer_rel(inbox, iid) or Path(item).name != f"{iid}.md":
        raise GoCheckError("the item names a different answer file, or was renamed")
    # The heading is rebuilt from the item's own header (`finding`,
    # `case_id`): it is words only. The card, the code and the answer
    # block below must still match this file, down to the last character.
    expected = IB.render_item(iid=iid, kind=item_kind(s.kind), day=day, title=title(s, head),
                              card=render_card(s), code=s.code, inbox=inbox,
                              refs=[], header={}, approves=f"to approve this "
                              f"{KINDS[s.kind][0]}", created_at="x")
    _, expected_body = _split_item(expected)
    if body != expected_body:
        raise GoCheckError("the card in the item is not the card for this file, down "
                           "to the last character")
    try:
        data = IB.read_regular(IB.answer_path_in(inbox, iid), "answer",
                               IB.MAX_ANSWER_BYTES)
        who = IB.check_answer(IB.parse_answer(data), iid=iid, code=s.code)
    except IB.InboxError as e:
        raise GoCheckError(str(e)) from None
    return {"ok": True, "kind": s.kind, "source": "inbox", "who": who,
            "short_code": s.code, "subject": s.name, "subject_digest": s.digest,
            "item_id": iid, "answer_digest": IB.sha256_hex(data),
            "used_once": "not checked: record it yourself"}


#: Where a go given by the owner can come from: chat (a reply in the
#: agent's chat), or ui (one click on the owner's local page, `ascender ui`).
#: Both have the same checks; only the recorded source differs.
QUOTE_SOURCES = ("chat", "ui")


def check_chat(s: Subject, *, quote: str | None, who: str | None,
               env: Mapping[str, str] | None = None,
               recorded: bool = False, source: str = "chat") -> dict[str, Any]:
    """A go the owner typed: in chat, or (source ui) in their local page."""
    if source not in QUOTE_SOURCES:
        raise GoCheckError(f"--source must be one of {', '.join(QUOTE_SOURCES)}")
    _flag(s, source, env, recorded)
    if not (quote and quote.strip()):
        raise GoCheckError("--quote is required: the owner's chat reply, verbatim")
    if s.code not in quote:
        raise GoCheckError("--quote must contain this card's short code")
    if not (who and who.strip()):
        raise GoCheckError("--who is required: the owner's name")
    return {"ok": True, "kind": s.kind, "source": source, "who": who.strip(),
            "short_code": s.code, "subject": s.name, "subject_digest": s.digest,
            "quote_digest": IB.sha256_hex(quote.encode("utf-8")),
            "used_once": "not checked: record it yourself"}

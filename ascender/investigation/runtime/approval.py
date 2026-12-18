"""Approval: a go from chat, the owner's local page (ui), or an inbox file
(spec §7, D1, G2).

Every approval is bound to one preparation's digest, used once, and records
who gave it and where.

  1. `prepare` renders an approval card (render_card): material summary,
     limits, inferred defaults, invocation counts (D8), the full material
     digest and its 12-hex short code. Plain Markdown, at most
     MAX_CARD_BYTES, no raw file contents. It is printed AND written to
     prepared/<prep-id>/card.md, byte-identical.

  Chat:
  2. The agent pastes the card verbatim into its own reply (tool output is
     not reliably shown to the owner, R0 §1.7 item 2).
  3. The owner gives the go in chat, naming the card's ID (the prep id) and
     its short code. A repeat of the same request has the same short code,
     so the code alone could let an old go match a new card; the ID can't.
  4. The agent runs `approve <prep-id> --code <short> --source chat
     --who <owner's name> --quote "<owner's reply>"`.

  UI (the owner's local page, `ascender ui`):
  2. The page shows the card. The owner types its short code into a form
     bound to this one preparation.
  3. The page runs `approve <prep-id> --code <short> --source ui
     --who <owner's name> --quote "<what the owner typed>"`. The checks are
     chat's, except the text need not name the card's ID: the form is for
     this preparation only, so an old go can't match a new card.

  Inbox (G2, owner decision A1):
  2. `inbox-item <prep-id> --inbox DIR` writes the card into an inbox item
     file (ascender/inbox.py) and keeps a read-only copy beside the DB.
  3. The owner writes `inbox/answers/<item-id>.yaml` from their own editor:
     the item ID, `choice: go`, the short code, and their name.
  4. `approve <prep-id> --source inbox` reads both files itself. It accepts
     only if the item is byte for byte what the runtime wrote, the answer is
     a go for that item with that code and a name, and the answer was not
     used before. It keeps a read-only copy of the answer.

approve() refuses, first, any approval while the unattended flag is set,
except one from an inbox answer (unattended.py); then: an unknown preparation;
a source other than "chat", "ui" or "inbox"; a missing or wrong code; a
chat quote that lacks the short code or the card's ID; a ui quote that
lacks the short code; a missing name; a
preparation superseded by a newer request revision; a preparation whose
stored record no longer matches its digest; and a second approval of the
same preparation. Consumption happens in Store.reserve_invocation (R3
launch), atomically with the reservation.

This records consent. It does not prove a human gave it: an agent runs as
the owner and could write a chat quote or an answer file. The checks make a
self-written go deliberate and visible (`approvals` lists every one).

Under the owner's standing rule (findings guide design, owner 2026-11-25):
approve_under_rule() is the one other way a launch is approved, and it is
not approve(): approve() still takes only chat, inbox and ui. It asks
ascender/standing_rule.py check_launch for this preparation's own
capability and its cost estimate (for a simulator run, the one Ascender
computed into the preparation, never the plan's text: standing_rule.py
launch_estimate); only a simulator run under the
owner's cost limit in cluster.yaml qualifies. Its approval has source
`standing-rule`, who `ascender`, and its quote is the rule's record (the
event that turned the rule on, who turned it on and when, why it qualified).
It is bound to the preparation's digest and used once at launch, like every
approval. Anything that does not qualify asks the owner, as before.
`approvals` lists it with the event it names.

A launch's inbox item may carry a note after its card (write_inbox_item
`note`: what the run costs, and why it asks). It is part of the item's
bytes, so the item and its read-only copy still match byte for byte.
"""
from __future__ import annotations

import os
import re
import secrets
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Mapping

from ascender import inbox as IB
from . import unattended
from .canonical import canonical_json, material_digest, short_code
from .store import Store, StoreError

SOURCES = ("chat", "inbox", "ui")
LAUNCH_ITEM_KIND = "launch-approval"
INBOX_COPY_DIR = "inbox"
MAX_CARD_BYTES = 6000
MAX_VALUE_CHARS = 240
MAX_ITEMS = 12
CODE_RE = re.compile(r"^[0-9a-f]{12}$")


class ApprovalError(Exception):
    """Approval refused. Message names the reason; never echoes secrets."""


@dataclass
class ApprovalResult:
    approval_id: str
    prep_id: str
    material_digest: str
    short_code: str


# --- card -------------------------------------------------------------------

def _clip(v: Any, n: int = MAX_VALUE_CHARS) -> str:
    s = v if isinstance(v, str) else canonical_json(v)
    s = " ".join(s.split())  # one line: no Markdown structure injected by values
    return s if len(s) <= n else s[: n - 1] + "…"


def _items(pairs: list[tuple[str, Any]]) -> list[str]:
    out = [f"- {k}: {_clip(v)}" for k, v in pairs[:MAX_ITEMS]]
    if len(pairs) > MAX_ITEMS:
        out.append(f"- … {len(pairs) - MAX_ITEMS} more (see `show <prep-id> --json`)")
    return out or ["- (none)"]


def render_card(record: dict, prepared, counts: Mapping[str, int], *,
                approve_hint: str = "python -m ascender.investigation.runtime") -> str:
    """The approval card for one preparation (bounded, deterministic)."""
    m = record["material"]
    req = m["request"]
    tgt = m["target"]
    mdig = record["material_digest"]
    code = short_code(mdig)
    pid = record["prep_id"]
    head = [
        f"## Approval card: {pid}",
        "",
        f"- capability: {record['capability']} (adapter {m['adapter']['version']}, "
        f"runtime {m['runtime_version']})",
        f"- material digest: `{mdig}`",
        f"- short code: **{code}**",
        "",
    ]
    body = ["### What runs", ""]
    body += _items([
        ("target", f"{tgt['repo_name']} @ {tgt['commit']} "
                   f"({'clean' if tgt['clean'] else 'DIRTY'})"),
        ("question", req["question"]), ("task type", req["task_type"]),
        ("objective", req["objective"]), ("baseline", req.get("baseline") or "-"),
        ("hypothesis", req.get("hypothesis") or "-"),
        ("argv", " ".join(record["argv"])), ("cwd", record["cwd"]),
    ])
    body += ["", "### Semantics and locks", ""]
    body += _items(sorted(req["semantics"].items()) +
                   [(f"lock {k}", v) for k, v in sorted(req["locks"].items())])
    body += ["", "### Limits", ""]
    lim = [(f"{x['name']} ({x.get('enforced_by', 'advisory')})", x.get("value"))
           for x in m.get("limits", [])]
    lim += [(f"request {k}", v) for k, v in sorted(req["limits"].items())
            if k not in {x["name"] for x in m.get("limits", [])}]
    body += _items(lim)
    body += ["", "### Inferred defaults", ""]
    body += _items([(d["field"], f"{_clip(d.get('value'), 80)} ({d.get('reason', '')})")
                    for d in m.get("defaults", [])])
    body += ["", "### Inputs and environment", ""]
    env_items = [(f"input {r['location']}", r["digest"]) for r in record["inputs"]]
    env_items += [(f"env ${k}", v if v is not None else "unset")
                  for k, v in sorted(m["env"]["vars"].items())]
    env_items += [(f"file {k}", v) for k, v in sorted(m["env"]["files"].items())]
    env_items += [(f"secret ${k}", v) for k, v in sorted(record["env_secrets"].items())]
    env_items.append(("recorded, not material (D9)",
                      f"{len(record['env_observed'])} ANTHROPIC_*/CLAUDE_* variables"))
    body += _items(env_items)
    extra = list(getattr(prepared, "summary", []) or [])
    if extra:
        body += ["", "### Adapter notes", ""] + [f"- {_clip(x)}" for x in extra[:MAX_ITEMS]]
    ns = record.get("next_step")
    if isinstance(ns, dict) and ns:
        # Spec §14: a next step needs fresh justification; the owner sees it
        # here, beside what they approve. Not material (plan §4.2).
        body += ["", "### Next step justification (from plan.md's step log)", ""]
        body += _items([(k, ns.get(k)) for k in ("interpretation_of_prior",
                        "remaining_uncertainty", "expected_information_gain",
                        "rationale")])
    body += ["", "### Counts (D8: no caps)", "",
             f"- invocations recorded in this study: {counts.get('study', 0)}",
             f"- of capability {record['capability']}: {counts.get('capability', 0)}"]
    tail = [
        "",
        "### To approve",
        "",
        f"In chat: reply with your go, this card's ID **{pid}** and its short "
        f"code **{code}**. The agent then runs:",
        "",
        f"    {approve_hint} approve {pid} --code {code} --source chat "
        "--who \"<your name>\" --quote \"<your reply>\"",
        "",
        "In the inbox, if this card came in an inbox item: answer that item.",
        "",
        "An approval is single-use, bound to this digest, and records who gave "
        "it. Any material change needs a new preparation and a new approval.",
        "",
    ]
    card = "\n".join(head + body + tail)
    if len(card.encode("utf-8")) > MAX_CARD_BYTES:
        note = ["", "- … card truncated to its size bound; full record: "
                f"`python -m ascender.investigation.runtime show {pid} --json`"]
        budget = MAX_CARD_BYTES - len("\n".join(head + note + tail).encode("utf-8")) - 1
        kept, used = [], 0
        for line in body:
            n = len(line.encode("utf-8")) + 1
            if used + n > budget:
                break
            kept.append(line)
            used += n
        card = "\n".join(head + kept + note + tail)
    return card


# --- approve ----------------------------------------------------------------

def approve(store: Store, prep_id: str, *, code: str | None, source: str | None,
            quote: str | None, who: str | None = None,
            env: Mapping[str, str] | None = None) -> ApprovalResult:
    """Check and record one approval (module docstring). For source "inbox"
    the code, quote and name come from the answer file, so they must not
    be given here."""
    try:
        unattended.check(unattended.APPROVE, source=source, env=env)
    except unattended.Refused as e:
        raise ApprovalError(str(e)) from None
    if source not in SOURCES:
        raise ApprovalError(f"--source must be one of {', '.join(SOURCES)}")
    if source == "inbox":
        if code is not None or quote is not None or who is not None:
            raise ApprovalError("--source inbox takes no --code, --quote or --who: "
                                "they come from the owner's answer file")
        return _approve_from_inbox(store, prep_id, env=env)
    p = _preparation(store, prep_id)
    mdig = p["material_digest"]
    expected = short_code(mdig)
    if not code or not code.strip():
        raise ApprovalError("--code is required: the short code from the approval card")
    code = code.strip()
    if not CODE_RE.match(code) or code != expected:
        raise ApprovalError("--code does not match this preparation's short code; "
                            "show the owner the current card and ask again")
    if not quote or not quote.strip():
        raise ApprovalError("--quote is required: the owner's chat reply, verbatim")
    if expected not in quote:
        raise ApprovalError("--quote must contain the short code: the owner quotes it "
                            "in the go (D1)")
    # A ui go comes from the owner's one click on a form bound to this one
    # preparation (the page puts the item's own short code in the quote;
    # findings guide design, owner 2026-11-25), so it is not an earlier
    # message that could match a repeat; it need not name the ID.
    if source == "chat" and prep_id not in quote:
        raise ApprovalError(f"--quote must name the card's ID {prep_id}: a repeat of "
                            "a request has the same short code, so the code alone "
                            "can't tell an old go from a new one")
    if not who or not who.strip():
        raise ApprovalError("--who is required: the owner's name")
    _still_approvable(store, p)
    return _record(store, p, source=source, quote=quote, who=who.strip(), env=env)


RULE_SOURCE = "standing-rule"
RULE_WHO = "ascender"


def approve_under_rule(store: Store, prep_id: str, *, workspace: str | Path,
                       estimate_text: Any, env: Mapping[str, str] | None = None
                       ) -> ApprovalResult:
    """Approve one launch under the owner's standing rule (module docstring),
    when ascender/standing_rule.py check_launch says it qualifies for this
    preparation's own capability and its cost estimate: for a simulator run
    the one Ascender computed into the preparation (standing_rule.py
    launch_estimate; `estimate_text` is then ignored), for any other launch
    `estimate_text`, the plan's. Refused otherwise, with the rule's reason: the owner's go is
    asked, as before. Bound to the digest and used once, like every approval.
    The rule starts one simulator run per finding (standing_rule.py, "One run
    per finding"): a study is one finding's, so every other approval under
    the rule in this study's DB counts as a run before this one."""
    from ascender import standing_rule
    p = _preparation(store, prep_id)
    _still_approvable(store, p)
    if workspace is None:
        raise ApprovalError("the workspace can't be told, so the standing rule can't be "
                            "read; this launch asks the owner")
    before = sum(1 for a in store.list_approvals()
                 if a["source"] == RULE_SOURCE and a["prep_id"] != prep_id)
    cap = p["record"].get("capability")
    grant = standing_rule.check_launch(
        Path(workspace), capability=cap, runs_before=before,
        estimate_text=standing_rule.launch_estimate(cap, p["record"], estimate_text))
    if not grant.ok:
        raise ApprovalError(f"the standing rule does not approve this launch: {grant.why}")
    return _record(store, p, source=RULE_SOURCE, quote=canonical_json(grant.record()),
                   who=RULE_WHO, env=env)


def _rule_record(a: Mapping[str, Any]) -> dict:
    """What an approval under the standing rule stored as its quote (the
    rule's record), or {} for any other approval."""
    if a.get("source") != RULE_SOURCE:
        return {}
    import json
    try:
        rec = json.loads(a.get("owner_quote") or "")
    except ValueError:
        return {}
    return rec if isinstance(rec, dict) else {}


def _preparation(store: Store, prep_id: str) -> dict:
    p = store.get_preparation(prep_id)
    if p is None:
        raise ApprovalError(f"no preparation {prep_id!r} in this runtime DB")
    return p


def _still_approvable(store: Store, p: dict) -> None:
    rec = p["record"]
    if material_digest(rec.get("material", {})) != p["material_digest"]:
        raise ApprovalError("stored preparation does not match its digest; prepare again")
    work = store.get_work(p["work_id"])
    if work is None or work["revision"] != p["revision"]:
        raise ApprovalError("the work has a newer request revision; prepare it again")
    if store.get_approval(p["prep_id"]) is not None:
        raise ApprovalError(f"preparation {p['prep_id']!r} is already approved (an "
                            "approval is single-use; a new run needs a new preparation)")


def _record(store: Store, p: dict, *, source: str, quote: str, who: str,
            inbox_item: str | None = None, answer_digest: str | None = None,
            env: Mapping[str, str] | None = None) -> ApprovalResult:
    mdig = p["material_digest"]
    aid = "appr-" + secrets.token_hex(6)
    try:
        store.insert_approval(aid, p["prep_id"], mdig, source, quote, who=who,
                              inbox_item=inbox_item, answer_digest=answer_digest,
                              env=env)
    except StoreError as e:
        raise ApprovalError(str(e)) from e
    return ApprovalResult(aid, p["prep_id"], mdig, short_code(mdig))


# --- inbox (G2) ---------------------------------------------------------------

@dataclass
class InboxItemResult:
    item_id: str
    item_path: Path
    answer_path: Path
    written: bool


def inbox_copy_dir(store: Store) -> Path:
    """Read-only copies of written items and accepted answers, beside the DB."""
    return store.path.parent / INBOX_COPY_DIR


def _card_bytes(store: Store, prep_id: str) -> str:
    from .preparation import CARD_NAME, prep_dir
    try:
        return (prep_dir(store, prep_id) / CARD_NAME).read_text(encoding="utf-8")
    except OSError as e:
        raise ApprovalError(f"the card for {prep_id} can't be read: {e}") from None


MAX_NOTE_BYTES = 2000


def write_inbox_item(store: Store, prep_id: str, inbox: str | Path, *,
                     header: Mapping[str, str] | None = None,
                     env: Mapping[str, str] | None = None,
                     note: str | None = None) -> InboxItemResult:
    """Write the approval card for one preparation as an inbox item.

    Safe to run twice: a preparation has at most one item. If it was
    written before, the same item is returned; a missing item file is
    written again from the read-only copy; a changed one is refused.
    `note` (plain Markdown, at most MAX_NOTE_BYTES) goes after the card:
    the cost of the run and why it asks (findings guide design, owner
    2026-11-25). It is part of the item's bytes like the card.
    """
    if note is not None and len(str(note).encode("utf-8")) > MAX_NOTE_BYTES:
        raise ApprovalError(f"the item's note is over {MAX_NOTE_BYTES} bytes")
    p = _preparation(store, prep_id)
    old = store.get_inbox_item(prep_id)
    if old is not None:
        return _existing_item(old)
    _still_approvable(store, p)
    inbox = Path(inbox).resolve()
    hdr = IB.parse_headers([f"{k}={v}" for k, v in (header or {}).items()])
    day = IB.today()
    iid = IB.item_id(day, LAUNCH_ITEM_KIND, prep_id)
    rec = p["record"]
    code = short_code(p["material_digest"])
    card = _card_bytes(store, prep_id)
    if note and str(note).strip():
        card = card.rstrip("\n") + "\n\n" + str(note).strip("\n") + "\n"
    heading = f"Approve a launch: {rec['capability']} ({prep_id})"
    if hdr.get("finding") and hdr.get("case_id"):
        # It names its finding first (findings guide design, owner
        # 2026-11-25). The item is checked against its read-only copy,
        # never rebuilt, so the heading can change for new items.
        heading = IB.finding_heading(hdr["case_id"], hdr["finding"], heading)
    text = IB.render_item(
        iid=iid, kind=LAUNCH_ITEM_KIND, day=day,
        title=heading,
        card=card, code=code, inbox=inbox,
        refs=[prep_id, p["work_id"]],
        header={"prep_id": prep_id, "work_id": p["work_id"],
                "capability": rec["capability"], **hdr},
        approves="to approve this one launch")
    from detectors.core.safety import text_contains_secret
    if text_contains_secret(text, dict(os.environ if env is None else env)):
        raise ApprovalError("the inbox item would contain a secret value; refused")
    data = text.encode("utf-8")
    path = inbox / f"{iid}.md"
    if path.exists() or path.is_symlink():
        raise ApprovalError(f"{path} already exists and the runtime did not record it")
    # A copy per attempt: two writers at once can't overwrite each other's
    # copy; the one whose row is stored wins, the other removes its copy.
    copy = inbox_copy_dir(store) / f"{iid}.{secrets.token_hex(4)}.md"
    IB.write_read_only(copy, data)
    try:
        store.insert_inbox_item(iid, prep_id, kind=LAUNCH_ITEM_KIND, item_path=str(path),
                                answer_path=str(IB.answer_path_in(inbox, iid)),
                                item_digest=IB.sha256_hex(data), copy_path=str(copy))
    except StoreError as e:
        os.chmod(copy, 0o600)
        copy.unlink()
        won = store.get_inbox_item(prep_id)
        if won is not None:
            return _existing_item(won)
        raise ApprovalError(str(e)) from e
    IB.write_text_atomic(path, data)
    return InboxItemResult(iid, path, IB.answer_path_in(inbox, iid), True)


def _existing_item(old: dict) -> InboxItemResult:
    """The item already recorded for a preparation: check it, and write the
    item file again from the read-only copy if it was lost."""
    path, copy = Path(old["item_path"]), Path(old["copy_path"])
    try:
        data = copy.read_bytes()
    except OSError as e:
        raise ApprovalError(f"the runtime's copy of item {old['item_id']} can't be "
                            f"read ({e.strerror or e}); prepare again") from None
    if IB.sha256_hex(data) != old["item_digest"]:
        raise ApprovalError(f"the runtime's copy of item {old['item_id']} was "
                            "changed; prepare again")
    if path.is_file() or path.is_symlink():
        try:
            same = IB.sha256_hex(IB.read_regular(path, "item")) == old["item_digest"]
        except IB.InboxError as e:
            raise ApprovalError(str(e)) from None
        if not same:
            raise ApprovalError(f"inbox item {path} was changed after it was "
                                "written; it can't be used. Prepare again.")
        return InboxItemResult(old["item_id"], path, Path(old["answer_path"]), False)
    IB.write_text_atomic(path, data)
    return InboxItemResult(old["item_id"], path, Path(old["answer_path"]), True)


def _approve_from_inbox(store: Store, prep_id: str, *,
                        env: Mapping[str, str] | None = None) -> ApprovalResult:
    p = _preparation(store, prep_id)
    item = store.get_inbox_item(prep_id)
    if item is None:
        raise ApprovalError(f"no inbox item was written for {prep_id}; run "
                            "`inbox-item` first, or approve in chat")
    _still_approvable(store, p)
    try:
        data = IB.read_regular(Path(item["item_path"]), "item")
        if IB.sha256_hex(data) != item["item_digest"]:
            raise IB.InboxError("the inbox item is not exactly what the runtime "
                                "wrote (the card or the text around it changed)")
        copy = Path(item["copy_path"]).read_bytes()
        if copy != data:
            raise IB.InboxError("the inbox item does not match the runtime's copy")
        answer = IB.read_regular(Path(item["answer_path"]), "answer",
                                 IB.MAX_ANSWER_BYTES)
        who = IB.check_answer(IB.parse_answer(answer), iid=item["item_id"],
                              code=short_code(p["material_digest"]))
    except IB.InboxError as e:
        raise ApprovalError(f"inbox answer refused: {e}") from None
    except OSError as e:
        raise ApprovalError(f"inbox answer refused: {e}") from None
    adig = IB.sha256_hex(answer)
    text = answer.decode("utf-8")
    result = _record(store, p, source="inbox", quote=text, who=who,
                     inbox_item=item["item_id"], answer_digest=adig, env=env)
    IB.write_read_only(inbox_copy_dir(store) / f"{item['item_id']}.answer.yaml", answer)
    return result


# --- the list of every approval (G2) -----------------------------------------

def list_approvals(store: Store) -> list[dict]:
    """Every approval in this study's DB, oldest first, with what it led to.
    Read-only. Shown at the start of each session so a go the owner did not
    give is visible."""
    out = []
    for a in store.list_approvals():
        p = store.get_preparation(a["prep_id"]) or {"record": {}, "work_id": None}
        inv = store.get_invocation_for_prep(a["prep_id"])
        unattended_launch = None
        if inv is not None:
            unattended_launch = next(
                (e["detail"].get("flag") for e in store.list_events(entity_id=inv["inv_id"])
                 if e["event"] == "launched_unattended"), None)
        rule = _rule_record(a)
        out.append({
            "approval_id": a["approval_id"], "prep_id": a["prep_id"],
            "work_id": p.get("work_id"), "capability": p["record"].get("capability"),
            "short_code": short_code(a["material_digest"]),
            "approved_at": a["approved_at"],
            "who": a["who"] or "not recorded (approved before the runtime recorded who)",
            "source": a["source"], "inbox_item": a["inbox_item"],
            "used_at": a["consumed_at"],
            "invocation": inv["inv_id"] if inv else None,
            "state": inv["state"] if inv else None,
            "launched_unattended": unattended_launch,
            # An approval under the standing rule names the event that
            # turned the rule on (None for the owner's go).
            "rule_event": rule.get("rule_event"), "rule_by": rule.get("rule_by"),
            "rule_on_at": rule.get("rule_on_at"), "rule_why": rule.get("why"),
        })
    return out

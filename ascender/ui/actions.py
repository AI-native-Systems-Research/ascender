"""The owner's choices from the page: close, reopen, merge, split, ask, and
answering an inbox item.

Each one calls the very same code the CLI calls (ascender.cases.edit, and
ascender.cases.apply.answer for an inbox answer), with `source: ui`, so it
has the same checks and writes the same events. An inbox answer may be a
go: one click, then Confirm, no code to type (the go button below).
Nothing is written in the answers folder.

Every action runs in two steps. `preview` checks the form and returns what
the action will do and the CLI command that does the same; `do` runs it.
Both steps refuse when the unattended flag is set, and when the case's
case.json (or the inbox item's file) is not the one the page was built from
(a tick changed it since).

The findings guide's buttons (findings guide design, owner 2026-11-25;
build step 4). Each finding's buttons come from the map
(ascender.guide, Finding "buttons"); these are what pressing them does:

    go            POST /inbox/<item>/answer, choice go. One click, then
                  Confirm: no code to type. The page takes the item's own
                  short code (only the owner can open the page: this
                  machine, its secret token), groundwork checks it as
                  before, the go is used once and recorded with source ui.
                  Rung 3 and filing still need what they need today.
    not-worth-it  POST /finding/<id>/not-worth-it: ends the finding as
                  "nothing to do" with the owner's reason
    change-plan   POST /finding/<id>/change-plan: the plan goes back with
                  the owner's note; Ascender redrafts it on the next run
    do-now        POST /finding/<id>/do-now: queues one step for the next
                  scheduled run in guide/requests/ (ascender.guide_requests:
                  a list of steps, nothing else; it grants nothing)

The undo buttons (design, "No longer needs you": "You can undo any of them
from the map"). Each takes back what Ascender did by itself, or how a
finding ended; each is the owner's choice, so it is refused unattended,
and only where the map offers it:

    reject-fact       POST /finding/<id>/reject-fact: the decision fact
                      Ascender approved under the standing rule is set to
                      deprecated (knowledge.decide, choice reject)
    reject-work-item  POST /finding/<id>/reject-work-item: the drafted work
                      item is rejected and the finding ends as rejected
                      (action.choose, choice rejected)
    reopen-finding    POST /finding/<id>/reopen-finding: a done finding goes
                      back in progress (edit.reopen)

The form fields each one reads (the page writes them; ascender.ui.pages):

    every form    token, step (preview | do)
    go            digest (the item file's sha256), choice=go, who,
                  back (optional: home | inbox | finding; default inbox)
    answer        digest, choice, who, note, value, back (as above)
    not-worth-it  digest (case.json's sha256), reason, who
    change-plan   digest (case.json's sha256), note, who
    do-now        digest (case.json's sha256), what (one of
                  guide_requests.REQUEST_STEPS)
    reject-fact, reject-work-item
                  digest (case.json's sha256), note, who
    reopen-finding
                  digest (case.json's sha256), reason, who
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ascender import inbox, ledger, unattended
from ascender.cases import edit, ended_cards, store
from ascender.ui import data, pages

SOURCE = ledger.UI
CASE_ACTIONS = ("close", "reopen", "merge", "split")
#: The findings guide's buttons on a finding (the module docstring).
FINDING_ACTIONS = ("not-worth-it", "change-plan", "do-now", "reject-fact",
                   "reject-work-item", "reopen-finding")
#: Where an answer may send the owner back to, by the form's `back` field.
#: Fixed values, so a form cannot send the browser anywhere else. No page
#: draws "home" (/) since the first page lost its buttons (owner
#: 2026-12-02); it stays for a form drawn before that.
BACK = ("home", "inbox", "finding")
#: The Standing rule tab's buttons (issue #33): turn the rule on (for every
#: step, or the ticked ones), turn it off, and draft new limits. On and off
#: call standing_rule.turn_on / turn_off with `source: ui`, after one click
#: and Confirm with the owner's name (owner, 2026-12-14: no code to type).
#: New limits are a cluster.yaml draft (ascender.cluster_change), and the
#: owner's go is its `cluster-change` card in the inbox.
RULE_ACTIONS = ("rule-on", "rule-off", "rule-limits")
RULE_PAGE = "/standing-rule"
#: Words shown after an action, by the `msg` key in the link. Fixed words,
#: so a link cannot make the page say something else.
DONE = {"closed": "Closed.", "reopened": "Reopened.", "merged": "Merged.",
        "split": "Split: this is the new finding.", "asked": "Started from your question.",
        "asked-same": "Your question was added to this finding in progress (same pool, same "
                      "cause label).",
        "answered": "Answered. What came of it is on the item, under Handled.",
        "gone": "Your go is recorded and used once. Ascender goes on from it.",
        "not-worth-it": "Ended as \"nothing to do\", with your reason.",
        "plan-back": "The plan goes back with your note. Ascender redrafts it on the next run.",
        "queued": "Queued for the next scheduled run. It grants nothing: a go still asks you.",
        "fact-rejected": "The decision fact is set to deprecated. It reaches no agent.",
        "work-rejected": "The work item is rejected, and the finding ended as rejected. You "
                         "can reopen it.",
        "rule-on": "The standing rule is on. Every approval under it names the event below.",
        "rule-off": "The standing rule is off. Every go asks you again.",
        "rule-same": "Nothing changed: the standing rule was already like that.",
        "limits-drafted": "Drafted. Nothing in cluster.yaml changed yet: your go on its card "
                          "in the inbox puts it in.",
        "finding-done": "That card's finding was done, so nothing was acted on and the card "
                        "is closed. This is the finding it went into."}


class ActionError(ValueError):
    """The form is not right, or the code refused: shown as is."""


class Stale(ActionError):
    pass


@dataclass
class Confirm:
    title: str
    summary: str
    argv: list[str]
    action: str
    fields: dict[str, Any]
    back: str
    #: A go's card (ascender.guide GoCard), shown above Confirm; None otherwise.
    card: Optional[dict[str, Any]] = None
    #: The words above the command, when it is not "the same thing from a
    #: terminal" (pages.SAME_FROM_A_TERMINAL). "Do this now" has no command
    #: that queues it; its command only lists the queue, so it says so.
    argv_words: Optional[str] = None


@dataclass
class Done:
    redirect: str
    msg: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


def _one(form: Mapping[str, Sequence[str]], name: str) -> str:
    v = form.get(name) or [""]
    return str(v[0]).strip()


def _need(form: Mapping[str, Sequence[str]], name: str, words: str) -> str:
    v = _one(form, name)
    if not v:
        raise ActionError(f"{words} is needed")
    return v


def _who(form: Mapping[str, Sequence[str]]) -> str:
    who = _need(form, "who", "who made the choice")
    if who.lower() in ledger.NOT_A_PERSON:
        raise ActionError(f"name the person who chose, not {who!r}")
    return who


def _fresh(ws: Path, case_id: str, digest: str) -> None:
    if not digest or digest != data.case_digest(ws, case_id):
        raise Stale(f"{case_id} changed since you opened it; reload and look again")


def run(ws: Path, name: str, case_id: Optional[str], form: Mapping[str, Sequence[str]],
        environ: Optional[Mapping[str, str]] = None, *, tools: Any = None) -> Confirm | Done:
    """One step of one action. Raises ActionError (including Stale),
    unattended.Refused, data.NotFound, or the code's own error. `tools`:
    the study tools an answer or a plan step uses (None: the default)."""
    what = {"close": "closing a finding", "reopen": "reopening a finding",
            "merge": "merging findings", "split": "splitting a finding",
            "ask": "asking a question",
            "answer": "answering an inbox item",
            "not-worth-it": "ending a finding as nothing to do",
            "change-plan": "sending a plan back", "do-now": "queueing a step",
            "reject-fact": "rejecting a decision fact",
            "reject-work-item": "rejecting a work item",
            "reopen-finding": "reopening a finding",
            "rule-on": "turning the standing rule on",
            "rule-off": "turning the standing rule off",
            "rule-limits": "changing the standing rule's limits"}.get(name)
    if what is None:
        raise data.NotFound(f"no action {name!r}")
    unattended.refuse_if_set(what, environ)
    step = _one(form, "step") or "preview"
    if step not in ("preview", "do"):
        raise ActionError("step must be preview or do")
    if name == "ask":
        return _ask(ws, form, step, environ)
    if name == "answer":
        return _answer(ws, case_id or "", form, step, environ, tools)
    if name in RULE_ACTIONS:
        return {"rule-on": _rule_on, "rule-off": _rule_off,
                "rule-limits": _rule_limits}[name](ws, form, step, environ)
    case_id = data.check_case_id(ws, case_id or "")
    _fresh(ws, case_id, _one(form, "digest"))
    if name in FINDING_ACTIONS:
        return {"not-worth-it": _not_worth_it, "change-plan": _change_plan,
                "do-now": _do_now, "reject-fact": _reject_fact,
                "reject-work-item": _reject_work_item,
                "reopen-finding": _reopen_finding}[name](ws, case_id, form, step, environ,
                                                         tools)
    return {"close": _close, "reopen": _reopen, "merge": _merge,
            "split": _split}[name](ws, case_id, form, step, environ)


def _ws_args(ws: Path) -> list[str]:
    return ["--workspace", str(ws)]


def _close(ws, cid, form, step, environ):
    as_ = _need(form, "as", "close as")
    if as_ not in edit.OWNER_CLOSE:
        raise ActionError(f"close as one of {edit.OWNER_CLOSE}")
    reason, who = _need(form, "reason", "a reason"), _who(form)
    if step == "do":
        edit.close(ws, cid, as_=as_, reason=reason, who=who, source=SOURCE, environ=environ)
        return Done(pages.case_link(cid), "closed")
    return Confirm(
        title=f"Close {cid}?",
        summary=f"Close finding {cid} as {pages.CLOSE_WORDS[as_]}, by {who}, because: {reason}",
        argv=["ascender", "case", "close", cid, "--as", as_, "--who", who, "--reason", reason]
        + _ws_args(ws),
        action=pages.case_link(cid) + "/close", back=pages.case_link(cid),
        fields={"digest": _one(form, "digest"), "as": as_, "reason": reason, "who": who})


def _reopen(ws, cid, form, step, environ):
    reason, who = _need(form, "reason", "a reason"), _who(form)
    if step == "do":
        edit.reopen(ws, cid, reason=reason, who=who, source=SOURCE, environ=environ)
        return Done(pages.case_link(cid), "reopened")
    return Confirm(
        title=f"Reopen {cid}?", summary=f"Reopen finding {cid}, by {who}, because: {reason}",
        argv=["ascender", "case", "reopen", cid, "--who", who, "--reason", reason]
        + _ws_args(ws),
        action=pages.case_link(cid) + "/reopen", back=pages.case_link(cid),
        fields={"digest": _one(form, "digest"), "reason": reason, "who": who})


def _merge(ws, cid, form, step, environ):
    other = data.check_case_id(ws, _need(form, "other", "the other finding"))
    keep_this = (_one(form, "keep") or "this") == "this"
    keep, gone = (cid, other) if keep_this else (other, cid)
    dup = _one(form, "duplicate") == "1"
    reason, who = _need(form, "reason", "a reason"), _who(form)
    other_digest = _one(form, "other_digest")
    if step == "do":
        _fresh(ws, other, other_digest)
        edit.merge(ws, keep, gone, who=who, source=SOURCE, reason=reason, duplicate=dup,
                   environ=environ)
        return Done(pages.case_link(keep), "merged")
    argv = ["ascender", "case", "merge", keep, gone, "--who", who, "--reason", reason]
    if dup:
        argv.append("--duplicate")
    return Confirm(
        title="Merge these findings?",
        summary=(f"Move the flags of {gone} into {keep} and close {gone} as "
                 f"{'a duplicate' if dup else 'merged'}, by {who}, because: {reason}"),
        argv=argv + _ws_args(ws), action=pages.case_link(cid) + "/merge",
        back=pages.case_link(cid),
        fields={"digest": _one(form, "digest"), "other": other,
                "other_digest": data.case_digest(ws, other),
                "keep": "this" if keep_this else "other", "duplicate": "1" if dup else "",
                "reason": reason, "who": who})


def _split(ws, cid, form, step, environ):
    fps = [str(x).strip() for x in form.get("signals") or [] if str(x).strip()]
    if not fps:
        raise ActionError("tick the flags to move")
    title = _need(form, "title", "a title for the new finding")
    label = _need(form, "cause_label", "a cause label")
    reason, who = _need(form, "reason", "a reason"), _who(form)
    if step == "do":
        new = edit.split(ws, cid, fps, cause_label=label, title=title, who=who, source=SOURCE,
                         reason=reason, environ=environ)
        return Done(pages.case_link(new["case_id"]), "split")
    return Confirm(
        title=f"Split {cid}?",
        summary=(f"Move {len(fps)} flag(s) out of {cid} into a new finding \"{title}\" "
                 f"(cause label {label}), by {who}, because: {reason}"),
        argv=["ascender", "case", "split", cid, "--signals", ",".join(fps), "--cause-label",
              label, "--title", title, "--who", who, "--reason", reason] + _ws_args(ws),
        action=pages.case_link(cid) + "/split", back=pages.case_link(cid),
        fields={"digest": _one(form, "digest"), "signals": fps, "title": title,
                "cause_label": label, "reason": reason, "who": who})


def _ask(ws, form, step, environ):
    question = _need(form, "question", "the question")
    pool = _one(form, "pool") or None
    goal = _one(form, "goal") or None
    label = _one(form, "cause_label") or None
    who = _who(form)
    if step == "do":
        case, opened = edit.ask(ws, question, pool_id=pool, who=who, source=SOURCE,
                                cause_label=label, goal=goal, environ=environ)
        return Done(pages.case_link(case["case_id"]), "asked" if opened else "asked-same")
    argv = ["ascender", "ask", question]
    for flag, v in (("--pool", pool), ("--goal", goal), ("--cause-label", label)):
        if v:
            argv += [flag, v]
    return Confirm(
        title="Ask this question?",
        summary=(f"Start a finding from the question \"{' '.join(question.split())}\""
                 f"{' for pool ' + pool if pool else ''}{', goal ' + goal if goal else ''}"
                 f"{', cause label ' + label if label else ''}, asked by {who}. A finding in "
                 "progress of the same pool with the same cause label takes the question "
                 "instead."),
        argv=argv + ["--who", who] + _ws_args(ws), action="/ask", back="/",
        fields={"question": question, "pool": pool, "goal": goal, "cause_label": label,
                "who": who})


def _back(form: Mapping[str, Sequence[str]]) -> str:
    """Where an answer sends the owner back to: one of BACK, never a link
    the form names (default inbox)."""
    back = _one(form, "back") or "inbox"
    if back not in BACK:
        raise ActionError(f"back must be one of {BACK}")
    return back


def _back_link(back: str, item: Mapping[str, Any]) -> str:
    cid = str(item.get("case_id") or "")
    if back == "home":
        return "/"
    if back == "finding" and cid:
        return pages.case_link(cid)
    return "/inbox"


def error_back(ws: Path, name: str, case_id: Optional[str],
               form: Mapping[str, Sequence[str]]) -> str:
    """Where a refusal's or an error's Back link goes: for an answer, the
    page it came from (its `back` field, one of BACK; findings guide design,
    owner 2026-11-25, build step 4), else the case, else /. Reads only."""
    if name in RULE_ACTIONS:
        return RULE_PAGE
    if name != "answer":
        return pages.case_link(case_id) if case_id else "/"
    back = _one(form, "back") or "inbox"
    if back not in BACK:
        return "/inbox"
    item: Mapping[str, Any] = {}
    if back == "finding":
        try:
            item = data.check_item(ws, case_id or "")
        except (data.NotFound, OSError, ValueError):
            item = {}
    return _back_link(back, item)


def _card(ws: Path, item: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """The go's card from the map (ascender.guide GoCard), or None when the
    item is not placed on a finding as an open go."""
    from ascender import guide
    cid, iid = str(item.get("case_id") or ""), str(item["item_id"])
    if not cid:
        return None
    try:
        doc = guide.build_map(ws, case_id=cid)
    except guide.GuideError:
        return None
    for f in list(doc["findings"]) + list(doc["done"]):
        for s in f["steps"]:
            for w in s["waits"]:
                if w["item_id"] == iid and w.get("card"):
                    return w["card"]
    return None


#: What a go from the page holds as "what the owner typed" (apply.answer's
#: quote). The owner types no code on the page (findings guide design, owner
#: 2026-11-25: "A go on the page: one click. No code to type"); only the
#: owner can open the page (this machine, its secret token), so the click
#: is the yes. The code is the item's own, read from the item file the page
#: was built from (its digest is checked first), so groundwork still checks
#: it against the preparation and uses the go once.
PAGE_GO_QUOTE = "go {code} (one click on the local page, then Confirm)"


def _answer(ws, iid, form, step, environ, tools=None):
    """An inbox answer. `case_id` here is the item ID from the link.

    A go is one click, then Confirm, with no code typed (PAGE_GO_QUOTE): a
    `code` in the form is never read. Rung 3 and filing still need what they
    need today; those checks are apply.answer's and groundwork's, unchanged."""
    from ascender.cases import apply as apply_mod
    item = data.check_item(ws, iid)
    iid = str(item["item_id"])
    if not _one(form, "digest") or _one(form, "digest") != data.item_digest(ws, iid):
        raise Stale(f"item {iid} changed since you opened it; reload and look again")
    choice = _need(form, "choice", "a choice")
    allowed = apply_mod.choices_for(item)
    if choice not in allowed:
        raise ActionError(f"choose one of {allowed}")
    who = _who(form)
    back = _back(form)
    note = _one(form, "note") or None
    value = _one(form, "value") or None
    is_go = item.get("kind") in inbox.GO_KINDS and choice == "go"
    code = str(item.get("short_code") or "") if is_go else ""
    if is_go and not code:     # apply.answer's own words, before the Confirm page
        raise ActionError(f"item {iid} has no short code, so no go can name it")
    # A card of a done finding (issue #37): nothing is acted on, the card is
    # closed, and the owner is sent to the finding it went into.
    dead = ended_cards.dead_card_words(ws, item)
    if step == "do":
        apply_mod.answer(ws, iid, choice=choice, who=who, source=SOURCE, note=note,
                         value=value, quote=PAGE_GO_QUOTE.format(code=code) if is_go else None,
                         tools=tools, environ=environ)
        if dead:
            q = store.LocalWorkQueue(ws)
            nxt = ended_cards.next_finding(q, q.get(str(item["case_id"])))
            return (Done(pages.case_link(nxt), "finding-done") if nxt
                    else Done(_back_link(back, item), "answered"))
        return Done(_back_link(back, item), "gone" if is_go else "answered")
    argv = ["ascender", "inbox", "answer", iid, "--choice", choice, "--who", who]
    for flag, v in (("--note", note), ("--value", value)):
        if v:
            argv += [flag, v]
    if is_go:     # in chat, a launch go must also name its prep ID (groundwork's rule)
        argv += ["--quote", f"go {item.get('prep_id')} {code}"
                 if item.get("kind") == "launch-approval" else f"go {code}"]
    what = (f"Give your go on {iid} ({item.get('kind')}). It is used once and recorded as "
            "yours, from the page; no code to type" if is_go else
            f"Answer {iid} ({item.get('kind')}) with {choice!r}")
    keeps_commit = bool(dead) and choice == "supply" \
        and apply_mod.late_commit_key(ws, item) is not None
    return Confirm(
        title="Give your go?" if is_go else "Answer this item?",
        summary=((f"This card can no longer work: {dead.removeprefix('not acted on: ')}. "
                  + ("Confirming closes it. The commit you give is still kept for the pool, "
                     "for its other findings. " if keeps_commit else
                     "Confirming closes it and acts on nothing. ") if dead else "")
                 + f"{what}, by {who}" + (f", value {value}" if value else "")
                 + (f", note: {note}" if note else "")
                 + ". Ascender then acts on it at once, the same way `ascender inbox apply` "
                 "acts on an answer file."
                 + (" In chat, a go needs your reply with the short code, as the command "
                    "below shows." if is_go else "")),
        argv=argv + _ws_args(ws), action=pages.item_link(iid) + "/answer",
        back=_back_link(back, item),
        fields={"digest": _one(form, "digest"), "choice": choice, "who": who, "note": note,
                "value": value, "back": back},
        card=_card(ws, item) if is_go else None)


# --------------------------------------------------------------------------- #
# The findings guide's buttons (build step 4; the module docstring)
# --------------------------------------------------------------------------- #


def _finding(ws: Path, cid: str) -> dict[str, Any]:
    """The finding as the map shows it now: its state, group and buttons."""
    from ascender import guide
    doc = guide.build_map(ws, case_id=cid)
    for f in list(doc["findings"]) + list(doc["done"]):
        if f["case_id"] == cid:
            return f
    raise data.NotFound(f"no finding {cid!r}")


def _button(f: Mapping[str, Any], do: str) -> Optional[Mapping[str, Any]]:
    return next((b for b in f.get("buttons") or [] if b.get("do") == do), None)


def _not_offered(f: Mapping[str, Any]) -> Optional[str]:
    """Why a finding's path can't be changed from the page now, or None."""
    if f["group"] == "done":
        return "this finding's path already ended"
    if f["state"] == "running":
        return "a test runs for this finding now: stop it, or wait for it to end"
    return None


def _not_worth_it(ws, cid, form, step, environ, tools=None):
    """Ends the finding as "nothing to do", with the owner's reason
    (findings guide design, owner 2026-11-25, "One finding": "Not worth it
    ends the finding as \"nothing to do\", with your reason"). Its inbox
    items that still wait on you are marked not needed (edit.close
    end_items), so the map shows nothing waiting for it. Refused while a
    test runs, and once the path ended."""
    reason, who = _need(form, "reason", "a reason"), _who(form)
    f = _finding(ws, cid)
    why = _not_offered(f)
    if why or not _button(f, "not-worth-it"):
        raise ActionError(f"\"Not worth it\" is not offered: {why or 'not for this finding now'}")
    if step == "do":
        edit.close(ws, cid, as_="nothing-to-do", reason=reason, who=who, source=SOURCE,
                   end_items=True, environ=environ)
        return Done(pages.case_link(cid), "not-worth-it")
    return Confirm(
        title=f"End {cid} as nothing to do?",
        summary=(f"End the finding {cid} as \"nothing to do\", by {who}, because: {reason}. "
                 "Its inbox items that still wait on you are marked not needed; an answer "
                 "you already gave is left as it is."),
        argv=["ascender", "case", "close", cid, "--as", "nothing-to-do", "--who", who,
              "--reason", reason, "--end-items"] + _ws_args(ws),
        action=f"/finding/{_q(cid)}/not-worth-it", back=pages.case_link(cid),
        fields={"digest": _one(form, "digest"), "reason": reason, "who": who})


def _change_plan(ws, cid, form, step, environ, tools=None):
    """The plan goes back with the owner's note; Ascender redrafts it from
    the note on the next run (findings guide design, owner 2026-11-25, "One
    finding"). At the plan's go it is that item's "rework" (apply.answer:
    the item is handled, an inbox-answered event is written); at the run's
    go, before any run was approved or started, it is the plan review's
    rework (stages.review_plan). Only where the map offers the button."""
    note, who = _need(form, "note", "a note on what to change"), _who(form)
    f = _finding(ws, cid)
    b = _button(f, "change-plan")
    if b is None:
        why = _not_offered(f) or ("there is no plan you can still change: none waits for "
                                  "your go, or a run was already approved or started "
                                  "under it")
        raise ActionError(f"\"Change the plan\" is not offered: {why}")
    iid = b.get("item_id")
    if iid:
        item = data.check_item(ws, str(iid))
        if (item.get("kind") != "plan-approval" or str(item.get("case_id") or "") != cid
                or inbox.status(ws, item) != "open"):
            raise ActionError(f"item {iid} is not this finding's open plan go; reload and "
                              "look again")
    if step == "do":
        from ascender.cases import apply as apply_mod, stages
        try:
            if iid:
                apply_mod.answer(ws, str(iid), choice="rework", note=note, who=who,
                                 source=SOURCE, tools=tools, environ=environ)
            else:
                stages.review_plan(ws, cid, "rework", source=SOURCE, who=who, note=note,
                                   tools=tools, environ=environ)
        except stages.StageError as exc:
            raise ActionError(str(exc)) from None
        return Done(pages.case_link(cid), "plan-back")
    argv = (["ascender", "inbox", "answer", str(iid), "--choice", "rework", "--who", who,
             "--note", note] if iid else
            ["ascender", "case", "review", cid, "--decision", "rework", "--who", who,
             "--note", note])
    return Confirm(
        title=f"Send the plan of {cid} back?",
        summary=(f"Send the plan of finding {cid} back, by {who}, with your note: {note}. "
                 "Ascender redrafts it from your note on the next run; the new plan comes "
                 "to you again where it needs your go."),
        argv=argv + _ws_args(ws), action=f"/finding/{_q(cid)}/change-plan",
        back=pages.case_link(cid),
        fields={"digest": _one(form, "digest"), "note": note, "who": who})


#: The words above "Do this now"'s command on its Confirm page. That command
#: is not the same thing from a terminal: it lists the queue and queues
#: nothing (step 4 review: the page must not call it the same thing).
LIST_THE_QUEUE = ("To see the queue from a terminal (this command only lists it; it "
                  "queues nothing, so press Confirm to queue the step):")


def _do_now(ws, cid, form, step, environ, tools=None):
    """Queues one step for the next scheduled run, in guide/requests/
    (findings guide design, owner 2026-11-25: "Do this now from the page:
    the page queues it for the next scheduled run"). The request is a list
    of steps, nothing else: no name, no note, no event, no inbox item. It
    grants nothing. Only the step the map's "Do this now" button names."""
    from ascender import guide, guide_requests
    what = _need(form, "what", "the step to do now")
    b = _button(_finding(ws, cid), "do-now")
    if what not in guide_requests.REQUEST_STEPS or b is None or b.get("step") != what:
        raise ActionError(f"{what!r} is not a step this finding can be asked for now; reload "
                          "and look again")
    if step == "do":
        guide_requests.write_request(ws, [{"case_id": cid, "step": what}])
        return Done(pages.case_link(cid), "queued")
    label = guide.STEP_LABELS.get(what, what)
    return Confirm(
        title=f"Queue \"{label}\" for {cid}?",
        summary=(f"Queue \"{label}\" of finding {cid} for the next scheduled run. It grants "
                 "nothing: a go still asks you. There is no command that queues it from a "
                 "terminal; the command below lists the queue."),
        argv=["ascender", "move-on", "requests"] + _ws_args(ws),
        argv_words=LIST_THE_QUEUE,
        action=f"/finding/{_q(cid)}/do-now", back=pages.case_link(cid),
        fields={"digest": _one(form, "digest"), "what": what})


def _offered(ws: Path, cid: str, do: str, words: str) -> Mapping[str, Any]:
    """The map's undo button `do` on this finding, or ActionError."""
    b = _button(_finding(ws, cid), do)
    if b is None:
        raise ActionError(f"\"{words}\" is not offered for {cid} now; reload and look again")
    return b


def _reject_fact(ws, cid, form, step, environ, tools=None):
    """The owner takes back the decision fact Ascender approved under the
    standing rule (findings guide design, owner 2026-11-25, "No longer needs
    you": "You can undo any of them from the map"). Set to deprecated, it
    reaches no agent. Only while the map offers it: the rule's approval is
    still the fact's newest choice."""
    from ascender import knowledge
    note, who = _need(form, "note", "why you reject it"), _who(form)
    b = _offered(ws, cid, "reject-fact", "Reject the decision fact")
    fact = b.get("fact") or {}
    if step == "do":
        try:
            knowledge.decide(ws, str(fact["path"]), "reject", digest=str(fact["digest"]),
                             who=who, source=SOURCE, note=note, environ=environ)
        except knowledge.KnowledgeError as exc:
            raise ActionError(str(exc)) from None
        return Done(pages.case_link(cid), "fact-rejected")
    return Confirm(
        title=f"Reject the decision fact of {cid}?",
        summary=(f"Reject {fact.get('path')}, which Ascender approved under the standing rule "
                 f"for finding {cid}, by {who}, because: {note}. It is set to deprecated and "
                 "reaches no agent. The finding itself is not changed."),
        argv=["ascender", "knowledge", "reject", str(fact.get("path")), "--digest",
              str(fact.get("digest"))[:12], "--who", who, "--note", note] + _ws_args(ws),
        action=f"/finding/{_q(cid)}/reject-fact", back=pages.case_link(cid),
        fields={"digest": _one(form, "digest"), "note": note, "who": who})


def _reject_work_item(ws, cid, form, step, environ, tools=None):
    """The owner rejects the work item Ascender drafted (design: "You can
    undo any of them from the map: ... reject a work item"). The finding
    ends as rejected (action.choose), and can be reopened."""
    from ascender.cases import action
    note, who = _need(form, "note", "why you reject it"), _who(form)
    _offered(ws, cid, "reject-work-item", "Reject the work item")
    if step == "do":
        try:
            action.choose(ws, cid, "rejected", who=who, source=SOURCE, note=note,
                          tools=tools, environ=environ)
        except action.ActionError as exc:
            raise ActionError(str(exc)) from None
        return Done(pages.case_link(cid), "work-rejected")
    return Confirm(
        title=f"Reject the work item of {cid}?",
        summary=(f"Reject the work item Ascender drafted for finding {cid}, by {who}, because: "
                 f"{note}. The finding ends as rejected; its items that still wait are marked "
                 "not needed. You can reopen it after."),
        argv=["ascender", "case", "act", cid, "--choice", "rejected", "--who", who, "--note",
              note] + _ws_args(ws),
        action=f"/finding/{_q(cid)}/reject-work-item", back=pages.case_link(cid),
        fields={"digest": _one(form, "digest"), "note": note, "who": who})


def _reopen_finding(ws, cid, form, step, environ, tools=None):
    """A done finding goes back in progress (design: "You can undo any of
    them from the map: ... reopen a finding"), the same as the case page's
    Reopen (edit.reopen), but only where the map offers it."""
    reason, who = _need(form, "reason", "a reason"), _who(form)
    _offered(ws, cid, "reopen-finding", "Reopen it")
    if step == "do":
        edit.reopen(ws, cid, reason=reason, who=who, source=SOURCE, environ=environ)
        return Done(pages.case_link(cid), "reopened")
    return Confirm(
        title=f"Reopen {cid}?",
        summary=(f"Reopen finding {cid}, by {who}, because: {reason}. It goes back in "
                 "progress, and Ascender takes it on from the start on the next run."),
        argv=["ascender", "case", "reopen", cid, "--who", who, "--reason", reason]
        + _ws_args(ws),
        action=f"/finding/{_q(cid)}/reopen-finding", back=pages.case_link(cid),
        fields={"digest": _one(form, "digest"), "reason": reason, "who": who})


def _q(cid: str) -> str:
    from urllib.parse import quote
    return quote(cid, safe="")


# --------------------------------------------------------------------------- #
# The Standing rule tab
# --------------------------------------------------------------------------- #


def _rule_fresh(ws: Path, form: Mapping[str, Sequence[str]]) -> str:
    """The form was drawn from the rule as it is now (its newest on or off
    event), else Stale."""
    from ascender import standing_rule
    try:
        now = data.rule_version(ws)
    except standing_rule.RuleError as exc:
        raise ActionError(str(exc)) from None
    if _one(form, "version") != now:
        raise Stale("the standing rule changed since you opened the page; reload and look "
                    "again")
    return now


def _rule_on(ws, form, step, environ):
    from ascender import standing_rule as sr
    who = _who(form)
    version = _rule_fresh(ws, form)
    ticked = [str(x).strip() for x in form.get("only") or [] if str(x).strip()]
    bad = [x for x in ticked if x not in sr.LIST]
    if bad:
        raise ActionError(f"not on the standing rule's list: {', '.join(bad)}")
    if not ticked:
        raise ActionError("tick at least one step for the standing rule to cover")
    only = [k for k in sr.STEPS if k in set(ticked)]
    partial = only != list(sr.STEPS)
    if step == "do":
        try:
            res = sr.turn_on(ws, who=who, environ=environ, only=only if partial else None,
                             source=SOURCE)
        except sr.RuleError as exc:
            raise ActionError(str(exc)) from None
        return Done(RULE_PAGE, "rule-same" if res["state"] == "already" else "rule-on")
    argv = ["ascender", "standing-rule", "on", "--who", who]
    for k in only if partial else []:
        argv += ["--only", k]
    covered = "; ".join(sr.LIST[k] for k in only)
    left = [sr.LIST[k] for k in sr.STEPS if k not in only]
    return Confirm(
        title="Turn the standing rule on?",
        summary=(f"Turn the standing rule on, by {who}. From then on, Ascender approves by "
                 f"itself: {covered}."
                 + (f" Still asks you: {'; '.join(left)}." if left else "")
                 + " Everything on the \"always asks you\" list still asks you. Each "
                 "approval under the rule names the event this writes, and you can turn the "
                 "rule off at any time."),
        argv=argv + _ws_args(ws), action=RULE_PAGE + "/on", back=RULE_PAGE,
        fields={"version": version, "only": only, "who": who})


def _rule_off(ws, form, step, environ):
    from ascender import standing_rule as sr
    who = _who(form)
    version = _rule_fresh(ws, form)
    if step == "do":
        try:
            res = sr.turn_off(ws, who=who, environ=environ, source=SOURCE)
        except sr.RuleError as exc:
            raise ActionError(str(exc)) from None
        return Done(RULE_PAGE, "rule-same" if res["state"] == "already" else "rule-off")
    return Confirm(
        title="Turn the standing rule off?",
        summary=(f"Turn the standing rule off, by {who}. From then on every step asks you, as "
                 "before the rule. Approvals it already gave stay recorded, and you can undo "
                 "each one from its finding."),
        argv=["ascender", "standing-rule", "off", "--who", who] + _ws_args(ws),
        action=RULE_PAGE + "/off", back=RULE_PAGE, fields={"version": version, "who": who})


#: The reason a limits draft gives when the owner leaves it empty.
LIMITS_WHY = "new standing rule limits, set on the local page"
#: The words above the command on the limits' Confirm page: the CLI draft
#: records `source: agent` (an agent drafts it from chat), the page `ui`.
LIMITS_ARGV_WORDS = ("The same draft from a terminal (the draft's record then says source: "
                     "agent instead of source: ui):")


def _limit_text(form: Mapping[str, Sequence[str]], parts: Sequence[tuple[str, str]]
                ) -> Optional[str]:
    given = [(k, _one(form, f)) for k, f in parts]
    text = ",".join(f"{k}={v}" for k, v in given if v)
    return text or None


def _rule_limits(ws, form, step, environ):
    import yaml
    from ascender import cluster_change as cc, standing_rule as sr
    who = _who(form)
    why = " ".join(_one(form, "why").split()) or LIMITS_WHY
    clear = _one(form, "clear_cost") == "1"
    cost = _limit_text(form, (("hours", "cost_hours"), ("dollars", "cost_dollars")))
    loop = _limit_text(form, (("steps", "loop_steps"), ("captures", "loop_captures")))
    if clear and cost:
        raise ActionError("give a new cost limit, or tick \"clear the cost limit\", not both")
    if not (clear or cost or loop):
        raise ActionError("give a new cost limit, new loop limits, or tick \"clear the cost "
                          "limit\"")
    ops = cc.parse_ops(set_cost_limit=cost, clear_cost_limit=clear, set_loop_limits=loop)
    base = _one(form, "base")
    if not base or base != data.cluster_sha(ws):
        raise Stale("cluster.yaml changed since you opened the page; reload and look again")
    try:
        doc = yaml.safe_load((Path(ws) / "cluster.yaml").read_text(encoding="utf-8")) or {}
        if cc.apply_to_doc(doc, ops) == cc._plain(doc):
            raise ActionError("no change: those are the limits cluster.yaml has now")
    except (OSError, yaml.YAMLError) as exc:
        raise ActionError(f"cluster.yaml can't be read: {exc}") from None
    if step == "do":
        res = cc.draft(ws, why=why, by=who, ops=ops, source=SOURCE)
        return Done(RULE_PAGE, "limits-drafted", {"item": res.get("item")})
    argv = ["ascender", "cluster", "change", "draft", "--why", why, "--by", who]
    words = []
    if clear:
        argv.append("--clear-cost-limit")
        words.append(f"clear the cost limit (now: {sr.limit_text(sr.cost_limit(ws))}), so every "
                     "simulator run asks you")
    elif cost:
        argv += ["--set-cost-limit", cost]
        words.append(f"set the cost limit to {cost.replace(',', ', ')} (now: "
                     f"{sr.limit_text(sr.cost_limit(ws))})")
    if loop:
        argv += ["--set-loop-limits", loop]
        words.append(f"set the cheap loop's limits to {loop.replace(',', ', ')} (now: "
                     f"{sr.loop_text(sr.loop_limits(ws))})")
    return Confirm(
        title="Draft new limits?",
        summary=(f"Draft a change to cluster.yaml, by {who}: {'; and '.join(words)}. Why: "
                 f"{why}. Nothing changes yet: the draft gets a card in the inbox, and your go "
                 "there puts it in cluster.yaml (a dated copy of the old file is kept)."),
        argv=argv + _ws_args(ws), action=RULE_PAGE + "/limits", back=RULE_PAGE,
        argv_words=LIMITS_ARGV_WORDS,
        fields={"base": base, "clear_cost": "1" if clear else "",
                "cost_hours": _one(form, "cost_hours"),
                "cost_dollars": _one(form, "cost_dollars"),
                "loop_steps": _one(form, "loop_steps"),
                "loop_captures": _one(form, "loop_captures"),
                "why": _one(form, "why"), "who": who})

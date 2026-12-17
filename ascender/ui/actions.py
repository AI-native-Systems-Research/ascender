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

The form fields each one reads (the page writes them):

    every form    token, step (preview | do)
    go            digest (the item file's sha256), choice=go, who,
                  back (optional: one of BACK; default inbox, which is To do)
    answer        digest, choice, who, note, value, back (as above)
    not-worth-it  digest (case.json's sha256), reason, who
    change-plan   digest (case.json's sha256), note, who
    do-now        digest (case.json's sha256), what (one of
                  guide_requests.REQUEST_STEPS)
    reject-fact, reject-work-item
                  digest (case.json's sha256), note, who
    reopen-finding
                  digest (case.json's sha256), reason, who

The ticked lists on To do, each checked in full before anything is
written, then one Confirm with your name (issue #110, issue #148):

    handoffs-shipped  item (one per tick: "<item ID>:<digest>"), day, who
    routine-approve   item (one per tick: "<item ID>:<digest>:<the choice
                      Ascender suggested, as the page showed it>"), who

The Config tab's forms (issue #34; CONFIG_ACTIONS):

    config-cluster    base (cluster.yaml's sha256), why, who, and the
                      boxes of one form: pool with server_label, epp_mode,
                      inference_pools or retire; new_pool_id,
                      new_pool_namespace, new_pool_ip; epp_name, epp_pool,
                      epp_role, epp_since; prometheus_url, ca_bundle,
                      kube_context, kube_server; notify_command (one part
                      per line) or clear_notify
    config-rule       base (rules/fitted.yaml's sha256), pool, rule,
                      how (on | off | levels), levels (K=V, ...), why, who
    config-baselines  pool, who; Confirm adds code (the short code the
                      check step showed)
"""
from __future__ import annotations

import shlex
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence
from urllib.parse import urlencode

from ascender import guide, inbox, ledger, plain, unattended
from ascender.cases import edit, ended_cards, numbers, store
from ascender.ui import data, links, lists

SOURCE = ledger.UI
CASE_ACTIONS = ("close", "reopen", "merge", "split")
#: The findings guide's buttons on a finding (the module docstring).
FINDING_ACTIONS = ("not-worth-it", "change-plan", "do-now", "reject-fact",
                   "reject-work-item", "reopen-finding")
#: Where an answer may send the owner back to, by the form's `back` field.
#: Fixed values, so a form cannot send the browser anywhere else (issue
#: #148): a To do list's key (after Confirm, the next open item in that
#: list opens, or the list when none is left); "finding" (the finding's
#: page), or "finding:<list>" (the finding's page, opened from that list).
#: "home" and "inbox" stay for a form drawn before: both now go to To do
#: (`/inbox` became To do; issue #148).
BACK = ("home", "inbox", "finding", *lists.TODO_KEYS,
        *(f"finding:{k}" for k in lists.KEYS))
#: The Config tab's forms (issue #34): each drafts through the command that
#: exists today, and the page writes no config file itself. cluster.yaml
#: and rules/fitted.yaml changes end on their go card in the inbox
#: (`cluster-change`, `rule-change`); a baselines draft is put in use on
#: one click and Confirm, as `ascender rules baselines-adopt` does on the
#: owner's yes with its code.
CONFIG_ACTIONS = ("config-cluster", "config-rule", "config-baselines")
CONFIG_PAGE = "/config"
#: The Standing rule tab's buttons (issue #33): turn the rule on (for every
#: step, or the ticked ones), turn it off, and draft new limits. On and off
#: call standing_rule.turn_on / turn_off with `source: ui`, after one click
#: and Confirm with the owner's name (owner, 2026-12-14: no code to type).
#: New limits are a cluster.yaml draft (ascender.cluster_change), and the
#: owner's go is its `cluster-change` card in the inbox.
RULE_ACTIONS = ("rule-on", "rule-off", "rule-limits")
#: Mark several hand-offs as shipped at once, from the Findings page's
#: checklist (issue #110): POST /handoffs/shipped.
HANDOFFS_SHIPPED = "handoffs-shipped"
HANDOFFS_PATH = links.SHIP_ACTION
#: Approve the ticked routine items at once, from To do's "Routine
#: approvals" list (issue #148, part 4): POST /routine/approve. Each is the
#: owner's own answer, under their name; this changes on purpose the owner's
#: "A finding's buttons are only on its own page" (2026-12-02): routine
#: approvals join hand-offs as an exception.
ROUTINE_APPROVE = "routine-approve"
ROUTINE_PATH = links.ROUTINE_ACTION
#: At most this many ticks a request (the page never shows near this many).
MAX_TICKS = 200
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
        "config-drafted": "Drafted. Nothing in cluster.yaml changed yet: your go on this card "
                          "puts it in.",
        "rule-drafted": "Drafted and tried on every stored day. Nothing in rules/fitted.yaml "
                        "changed yet: your approve on this card puts it in.",
        "baselines-adopted": "The drafted baselines are in use. Entries a person wrote were "
                             "kept, and the old file is kept as a dated copy.",
        "finding-done": "That card's finding was done, so nothing was acted on and the card "
                        "is closed. This is the finding it went into.",
        "shipped": "Marked as shipped. Ascender checks each one about a week after the day "
                   "it shipped.",
        "routine-approved": "Approved. Each is recorded on its own, as your own answer, under "
                            "your name."}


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
    #: terminal" (links.SAME_FROM_A_TERMINAL). "Do this now" has no command
    #: that queues it; its command only lists the queue, so it says so.
    argv_words: Optional[str] = None
    #: Lines shown under the summary: what a draft would say (the Config tab).
    details: Optional[list[str]] = None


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
            "rule-limits": "changing the standing rule's limits",
            "config-cluster": "drafting a change to cluster.yaml",
            "config-rule": "drafting a change to a rule",
            "config-baselines": "putting a pool's baselines in use",
            HANDOFFS_SHIPPED: "marking hand-offs as shipped",
            ROUTINE_APPROVE: "approving routine items"}.get(name)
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
    if name == HANDOFFS_SHIPPED:
        return _handoffs_shipped(ws, form, step, environ, tools)
    if name == ROUTINE_APPROVE:
        return _routine_approve(ws, form, step, environ, tools)
    if name in RULE_ACTIONS:
        return {"rule-on": _rule_on, "rule-off": _rule_off,
                "rule-limits": _rule_limits}[name](ws, form, step, environ)
    if name in CONFIG_ACTIONS:
        return {"config-cluster": _config_cluster, "config-rule": _config_rule,
                "config-baselines": _config_baselines}[name](ws, form, step, environ)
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
        return Done(links.case_link(cid), "closed")
    return Confirm(
        title=f"Close {cid}?",
        summary=f"Close finding {cid} as {links.CLOSE_WORDS[as_]}, by {who}, because: {reason}",
        argv=["ascender", "case", "close", cid, "--as", as_, "--who", who, "--reason", reason]
        + _ws_args(ws),
        action=links.case_link(cid) + "/close", back=links.case_link(cid),
        fields={"digest": _one(form, "digest"), "as": as_, "reason": reason, "who": who})


def _reopen(ws, cid, form, step, environ):
    reason, who = _need(form, "reason", "a reason"), _who(form)
    if step == "do":
        edit.reopen(ws, cid, reason=reason, who=who, source=SOURCE, environ=environ)
        return Done(links.case_link(cid), "reopened")
    return Confirm(
        title=f"Reopen {cid}?", summary=f"Reopen finding {cid}, by {who}, because: {reason}",
        argv=["ascender", "case", "reopen", cid, "--who", who, "--reason", reason]
        + _ws_args(ws),
        action=links.case_link(cid) + "/reopen", back=links.case_link(cid),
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
        return Done(links.case_link(keep), "merged")
    argv = ["ascender", "case", "merge", keep, gone, "--who", who, "--reason", reason]
    if dup:
        argv.append("--duplicate")
    return Confirm(
        title="Merge these findings?",
        summary=(f"Move the flags of {gone} into {keep} and close {gone} as "
                 f"{'a duplicate' if dup else 'merged'}, by {who}, because: {reason}"),
        argv=argv + _ws_args(ws), action=links.case_link(cid) + "/merge",
        back=links.case_link(cid),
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
        return Done(links.case_link(new["case_id"]), "split")
    return Confirm(
        title=f"Split {cid}?",
        summary=(f"Move {len(fps)} flag(s) out of {cid} into a new finding \"{title}\" "
                 f"(cause label {label}), by {who}, because: {reason}"),
        argv=["ascender", "case", "split", cid, "--signals", ",".join(fps), "--cause-label",
              label, "--title", title, "--who", who, "--reason", reason] + _ws_args(ws),
        action=links.case_link(cid) + "/split", back=links.case_link(cid),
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
        return Done(links.case_link(case["case_id"]), "asked" if opened else "asked-same")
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
        argv=argv + ["--who", who] + _ws_args(ws), action="/ask", back="/findings",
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
    if back.startswith("finding") and cid:
        return lists.finding_page(cid, back.partition(":")[2] or None)
    if back in lists.TODO_KEYS:
        return lists.item_page(str(item["item_id"]), back)
    return "/"


def _list_rows(ws: Path, key: str) -> list[dict[str, Any]]:
    """One list's rows now, in its order (reads only)."""
    try:
        doc = guide.build_map(ws)
        return lists.rows_for(key, doc, data.inbox_view(ws) if key == lists.HANDLED else ())
    except (guide.GuideError, OSError, ValueError):
        return []


def _list_order(ws: Path, key: str) -> list[str]:
    """The IDs in one list now, in its order (lists.order; reads only)."""
    return lists.order(_list_rows(ws, key))


def _after_answer(ws: Path, key: str, rid: str, before: Sequence[str], done: str) -> str:
    """Where Confirm goes when the page was opened from a list (issue #148):
    the next open row in that list, with a line saying what was recorded
    (`done`, the item answered); or the list itself when none is left.
    `rid` is the row answered on: the item, or the finding whose page it
    was. A finding still in the list (another question of it still waits)
    stays open."""
    rows = _list_rows(ws, key)
    after = lists.order(rows)
    nxt = rid if rid in after and rid != done else lists.next_after(before, after, rid)
    if nxt is None:
        return lists.list_link(key) + "&" + urlencode({"done": done})
    row = next((r for r in rows if r["id"] == nxt), None)
    if row is not None and row["type"] == "finding":
        return lists.finding_page(nxt, key) + "&" + urlencode({"done": done})
    return lists.item_page(nxt, key, done=done)


def error_back(ws: Path, name: str, case_id: Optional[str],
               form: Mapping[str, Sequence[str]]) -> str:
    """Where a refusal's or an error's Back link goes: for an answer, the
    page it came from (its `back` field, one of BACK; findings guide design,
    owner 2026-11-25, build step 4), else the case, else /. Reads only."""
    if name in RULE_ACTIONS:
        return RULE_PAGE
    if name in CONFIG_ACTIONS:
        return CONFIG_PAGE
    if name == HANDOFFS_SHIPPED:
        return lists.list_link("handoffs")
    if name == ROUTINE_APPROVE:
        return lists.list_link("routine")
    if name != "answer":
        return links.case_link(case_id) if case_id else "/"
    back = _one(form, "back") or "inbox"
    if back not in BACK:
        return "/"
    item: Mapping[str, Any] = {}
    try:
        item = data.check_item(ws, case_id or "")
    except (data.NotFound, OSError, ValueError):
        return "/"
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
    # The list the page was opened from, and the row answered on: after
    # Confirm the next open row of that list opens (issue #148).
    key = back if back in lists.TODO_KEYS else lists.known(back.partition(":")[2]) \
        if back.startswith("finding:") else None
    rid = iid if back in lists.TODO_KEYS else str(item.get("case_id") or "")
    if step == "do":
        before = _list_order(ws, key) if key and rid else []
        apply_mod.answer(ws, iid, choice=choice, who=who, source=SOURCE, note=note,
                         value=value, quote=PAGE_GO_QUOTE.format(code=code) if is_go else None,
                         tools=tools, environ=environ)
        if dead:
            q = store.LocalWorkQueue(ws)
            nxt = ended_cards.next_finding(q, q.get(str(item["case_id"])))
            if nxt:
                return Done(links.case_link(nxt), "finding-done")
        msg = "answered" if dead or not is_go else "gone"
        if key and rid:
            return Done(_after_answer(ws, key, rid, before, iid), msg)
        return Done(_back_link(back, item), msg)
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
        argv=argv + _ws_args(ws), action=links.item_link(iid) + "/answer",
        back=_back_link(back, item),
        fields={"digest": _one(form, "digest"), "choice": choice, "who": who, "note": note,
                "value": value, "back": back},
        card=_card(ws, item) if is_go else None)


# --------------------------------------------------------------------------- #
# Several hand-offs marked as shipped at once (issue #110)
# --------------------------------------------------------------------------- #


class _Wrong(Exception):
    """One ticked item can't be done, and why (said with its ID)."""


def _ticks(form: Mapping[str, Sequence[str]], *, what: str = "hand-off",
           parts: int = 2) -> list[tuple[str, ...]]:
    """Each tick's parts, in the page's order: (item ID, digest) for a
    hand-off; (item ID, digest, choice) for a routine item (parts=3). The
    parts are split from the right, at ":". `what` names a tick in the
    words a refusal says."""
    raw = [str(v).strip() for v in form.get("item") or [] if str(v).strip()]
    if not raw:
        raise ActionError(f"tick at least one {what}")
    if len(raw) > MAX_TICKS:
        raise ActionError(f"at most {MAX_TICKS} {what}s at once")
    out = []
    for v in raw:
        bits = tuple(v.rsplit(":", parts - 1))
        if len(bits) != parts or not all(bits):
            raise ActionError(f"{v!r} is not a {what} from the page")
        out.append(bits)
    seen = [t[0] for t in out]
    twice = sorted({i for i in seen if seen.count(i) > 1})
    if twice:
        raise ActionError(f"ticked twice: {', '.join(twice)}")
    return out


def _answer_who(form: Mapping[str, Sequence[str]]) -> str:
    """The person's name, with apply.answer's own checks on it, before
    anything is written."""
    from ascender.cases import apply as apply_mod
    who = _who(form)
    if who.startswith("<") or "\n" in who or len(who) > apply_mod.MAX_TEXT:
        raise ActionError("say who chose: the person's name")
    return who


def _check_each(ws: Path, ticks: Sequence[tuple[str, ...]],
                one: Callable[[dict[str, Any], tuple[str, ...]], Any], *,
                noun: str) -> list[Any]:
    """Check every tick before anything is written (issue #110; shared by
    the hand-offs and the routine approvals, issue #148). Each tick's item
    must exist and be unchanged since the page was drawn (its digest); then
    `one(item, tick)` gives the row to keep, or raises _Wrong with why not.
    Refuses the whole request: Stale when one changed, ActionError naming
    each that is wrong. Reads only."""
    changed, wrong, out = [], [], []
    for t in ticks:
        iid, digest = t[0], t[1]
        try:
            item = data.check_item(ws, iid)
            now = data.item_digest(ws, iid)
        except (data.NotFound, OSError):
            wrong.append(f"{iid}: no such inbox item")
            continue
        if digest != now:
            changed.append(iid)
            continue
        try:
            out.append(one(item, t))
        except _Wrong as exc:
            wrong.append(f"{iid}: {exc}")
    if changed:
        raise Stale(f"{_n_items(changed, noun)} changed since you opened the page "
                    f"({', '.join(changed)}); nothing was recorded. Reload and tick again.")
    if wrong:
        raise ActionError("Nothing was recorded. " + "; ".join(wrong) + ".")
    return out


def _one_by_one(ticked: Sequence[tuple[Mapping[str, Any], str]],
                record: Callable[[Mapping[str, Any]], Any], *, recorded: str,
                half: Callable[[Mapping[str, Any]], bool], half_words: str) -> None:
    """Record each checked item, in order (`record(item)`). If one fails
    part way, stop and say which were recorded and which were not: the
    error as it is when nothing was recorded yet; else "Stopped part way.
    <recorded>: ...". `half(item)` says whether the failed one was half
    done (read again, so it is reported as it is), in `half_words`."""
    done: list[str] = []
    for n, (item, title) in enumerate(ticked):
        iid = str(item["item_id"])
        try:
            record(item)
        except Exception as exc:      # noqa: BLE001 - said in full below, never hidden
            part = half(item)
            if not done and not part:      # nothing recorded: the error as it is
                raise
            exc_text = str(exc) or type(exc).__name__
        else:
            done.append(f"{title} ({iid})")
            continue
        left = [f"{t} ({i['item_id']})" for i, t in ticked[n + 1:]]
        this = (f"{title} ({iid}): {half_words}, because {exc_text}" if part else
                f"Not recorded: {title} ({iid}), because {exc_text}")
        raise ActionError(
            f"Stopped part way. {recorded}: " + ("; ".join(done) if done else "none") + ". "
            + this + (f". Not tried: {'; '.join(left)}" if left else "") + ".")


def _ship_checks(ws: Path, form: Mapping[str, Sequence[str]]
                 ) -> tuple[str, str, list[tuple[dict[str, Any], str]]]:
    """Check every tick before anything is written: (day, who, [(item, the
    finding's title)]). Refuses the whole request when one item changed
    since the page was drawn (Stale), is not an open hand-off that can take
    "shipped", or belongs to a finding that is done; or when the day is not
    a real day or no person is named. Reads only."""
    from ascender.cases import action as action_mod, apply as apply_mod, stages
    ticks = _ticks(form)
    who = _answer_who(form)
    try:
        day = action_mod.parse_day(_need(form, "day", "the day it shipped"))
    except action_mod.ActionError as exc:
        raise ActionError(str(exc)) from None
    q = store.LocalWorkQueue(ws)
    mine: set[str] = set()

    def one(item: dict[str, Any], _tick: tuple[str, ...]) -> tuple[dict[str, Any], str]:
        cid = str(item.get("case_id") or "")
        if item.get("kind") != links.HANDOFF_KIND:
            raise _Wrong("not a hand-off")
        if inbox.status(ws, item) != "open":
            raise _Wrong("already answered")
        if "shipped" not in apply_mod.choices_for(item):
            raise _Wrong("it can't take \"shipped\"")
        try:
            case = q.get(cid) if cid else None
        except store.CaseError:
            case = None
        if case is None:
            raise _Wrong("it belongs to no finding")
        a = case.get("action") or {}
        if case.get("status") != "open" or case.get("stage") != "action" \
                or a.get("route") != "handoff" or (a.get("shipped") or {}).get("day"):
            raise _Wrong(f"its finding {cid} is done")
        try:      # the holds action.choose checks too (stages._need)
            stages.not_paused(case)
            stages.not_waiting_rung3(case)
        except stages.StageError as exc:
            raise _Wrong(str(exc)) from None
        if cid in mine:
            raise _Wrong(f"its finding {cid} is ticked twice")
        mine.add(cid)
        return item, str(case.get("title") or cid)
    return day, who, _check_each(ws, ticks, one, noun="hand-off")


def _shipped_on(ws: Path, cid: str, iid: str, day: str) -> bool:
    """Did this answer reach the finding (its shipped day, from this item)
    before it failed? Read again, so a failure part way is reported as it
    is."""
    try:
        a = store.LocalWorkQueue(ws).get(cid).get("action") or {}
    except (store.CaseError, OSError, ValueError):
        return False
    s = a.get("shipped") or {}
    return s.get("day") == day and s.get("item_id") == iid


def _n_items(ids: Sequence[str], noun: str = "hand-off") -> str:
    return f"1 {noun}" if len(ids) == 1 else f"{len(ids)} {noun}s"


def _ship_argv(ws: Path, iid: str, day: str, who: str) -> list[str]:
    return ["ascender", "inbox", "answer", iid, "--choice", "shipped", "--value", day,
            "--who", who] + _ws_args(ws)


def _handoffs_shipped(ws, form, step, environ, tools=None):
    """Mark several hand-offs as shipped with one day, one name and one
    Confirm. Each is the same answer as one at a time (apply.answer, choice
    "shipped", value the day, source ui), so its events, its follow-up date
    and the unattended check stay the same. Everything is checked first,
    again at Confirm; if one still fails part way, it stops and says which
    were recorded and which were not."""
    from ascender.cases import apply as apply_mod
    day, who, ticked = _ship_checks(ws, form)
    if step == "do":
        _one_by_one(
            ticked,
            lambda item: apply_mod.answer(ws, str(item["item_id"]), choice="shipped", who=who,
                                          source=SOURCE, value=day, tools=tools,
                                          environ=environ),
            recorded=f"Recorded as shipped on {day}",
            half=lambda item: _shipped_on(ws, str(item.get("case_id") or ""),
                                          str(item["item_id"]), day),
            half_words="its finding is marked shipped, but its inbox item was not closed")
        return Done(lists.list_link("handoffs"), "shipped")
    n = len(ticked)
    lines = [f"{t} ({i['item_id']})" for i, t in ticked]
    cmds = [" ".join(shlex.quote(a) for a in _ship_argv(ws, str(i["item_id"]), day, who))
            for i, _ in ticked]
    return Confirm(
        title=f"Mark {_n_items([str(i['item_id']) for i, _ in ticked])} as shipped?",
        summary=(f"Each of these {n} hand-offs shipped on {day}, by {who}. "
                 if n > 1 else f"This hand-off shipped on {day}, by {who}. ")
                 + "Ascender records each answer at once, the same way as one at a time, and "
                 "checks each change about a week after it shipped. There is no undo.",
        argv=_ship_argv(ws, str(ticked[0][0]["item_id"]), day, who),
        argv_words=("The same from a terminal, one command a hand-off (the record then says "
                    "source: chat instead of source: ui). The first is below; every one is "
                    "listed above it."),
        action=HANDOFFS_PATH, back=lists.list_link("handoffs"),
        fields={"day": day, "who": who,
                "item": [links.ship_value(str(i["item_id"]), data.item_digest(ws, str(i["item_id"])))
                         for i, _ in ticked]},
        details=lines + [""] + cmds)


# --------------------------------------------------------------------------- #
# Routine items approved together (issue #148, part 4)
# --------------------------------------------------------------------------- #


def _routine_title(item: Mapping[str, Any], case: Optional[Mapping[str, Any]]) -> str:
    """What a routine item is about, in a line: its finding's short ID and
    title, else the item's own title."""
    if case:
        sid = numbers.short_id(case)
        return (f"{sid} " if sid else "") + str(case.get("title") or case["case_id"])
    return str(item.get("title") or item["item_id"])


def _routine_checks(ws: Path, form: Mapping[str, Sequence[str]]
                    ) -> tuple[str, list[tuple[dict[str, Any], str, str, str]]]:
    """Check every tick before anything is written: (who, [(item, title,
    choice, the digest the owner's page was drawn with)]). Each item must be
    open, unchanged since the page was drawn (its digest: Stale), ticked
    once (by its own ID, so a tick in other letter case is the same item),
    still suggested with the very choice the owner saw, and still routine,
    worked out fresh (guide.routine: reads only, and approves nothing). A
    kind that is never routine (a draft answer, a new rule, new baselines,
    a launch, the card of facts with no finding) is refused the same way.
    If one is not, the whole request is refused, saying which and why.
    Reads only."""
    from ascender.cases import apply as apply_mod
    ticks = _ticks(form, what="routine item", parts=3)
    who = _answer_who(form)
    q = store.LocalWorkQueue(ws)
    mine: set[str] = set()

    def one(item: dict[str, Any], tick: tuple[str, ...]
            ) -> tuple[dict[str, Any], str, str, str]:
        choice = tick[2]
        iid = str(item["item_id"])
        if iid in mine:
            raise _Wrong(f"ticked twice (it is {iid})")
        mine.add(iid)
        if inbox.status(ws, item) != "open":
            raise _Wrong("already answered")
        cid = str(item.get("case_id") or "")
        try:
            case = q.get(cid) if cid else None
        except store.CaseError:
            case = None
        r = guide.routine(ws, item, case)
        now = r.get("suggests")
        if now is not None and now != choice:
            raise _Wrong(f"Ascender's suggestion changed: it suggests {now}, not {choice}")
        if not r.get("routine"):
            why = str(r.get("why") or "not routine").rstrip(".")
            raise _Wrong(why[:1].lower() + why[1:])
        if now != choice or choice not in apply_mod.choices_for(item):
            raise _Wrong(f"it can't take {choice}")
        if ended_cards.dead_card_words(ws, item):
            raise _Wrong("its finding is done")
        if _is_go(item, choice) and not item.get("short_code"):
            raise _Wrong("it has no short code, so no go can name it")
        return item, _routine_title(item, case), choice, tick[1]
    return who, _check_each(ws, ticks, one, noun="routine item")


def _is_go(item: Mapping[str, Any], choice: str) -> bool:
    return item.get("kind") in inbox.GO_KINDS and choice == inbox.GO


def _routine_argv(ws: Path, item: Mapping[str, Any], choice: str, who: str) -> list[str]:
    """The same answer from a terminal (as one answer at a time shows it)."""
    argv = ["ascender", "inbox", "answer", str(item["item_id"]), "--choice", choice,
            "--who", who]
    if _is_go(item, choice):     # in chat, a go needs the owner's reply with the code
        argv += ["--quote", f"go {item.get('short_code')}"]
    return argv + _ws_args(ws)


def _routine_approve(ws, form, step, environ, tools=None):
    """Approve the ticked routine items with one name and one Confirm (issue
    #148, "Routine approvals"). Each is the owner's own answer, the same as
    one at a time: apply.answer once per item, with Ascender's suggested
    choice, `source: ui`, under the owner's name. A plan's go uses that
    item's own short code (PAGE_GO_QUOTE), as a single go does. Nothing is
    approved under the standing rule here, and with the rule off nothing is
    approved by itself. Everything is checked first, again at Confirm; if
    one still fails part way, it stops and says which were recorded and
    which were not."""
    from ascender.cases import apply as apply_mod
    who, ticked = _routine_checks(ws, form)
    if step == "do":
        choices = {str(i["item_id"]): c for i, _t, c, _d in ticked}

        def record(item: Mapping[str, Any]) -> None:
            choice = choices[str(item["item_id"])]
            code = str(item.get("short_code") or "")
            apply_mod.answer(ws, str(item["item_id"]), choice=choice, who=who, source=SOURCE,
                             quote=PAGE_GO_QUOTE.format(code=code) if _is_go(item, choice)
                             else None, tools=tools, environ=environ)

        def half(item: Mapping[str, Any]) -> bool:
            try:
                return inbox.status(ws, inbox.find_item(ws, str(item["item_id"]))) != "open"
            except (inbox.InboxError, OSError, ValueError):
                return False
        _one_by_one([(i, t) for i, t, _c, _d in ticked], record,
                    recorded=f"Recorded as your answer, by {who}", half=half,
                    half_words="Ascender acted on it, but its answer was not fully recorded")
        return Done(lists.list_link("routine"), "routine-approved")
    n = len(ticked)
    ids = [str(i["item_id"]) for i, _t, _c, _d in ticked]
    lines = [f"{t} ({i['item_id']}): {plain.choice_words(i.get('kind'), c) or c}"
             for i, t, c, _d in ticked]
    cmds = [" ".join(shlex.quote(a) for a in _routine_argv(ws, i, c, who))
            for i, _t, c, _d in ticked]
    return Confirm(
        title=f"Approve {_n_items(ids, 'routine item')}?",
        summary=((f"Each of these {n} items gets the answer Ascender suggests, by {who}. "
                  if n > 1 else f"This item gets the answer Ascender suggests, by {who}. ")
                 + "Each is recorded on its own, as your own answer from the page (source: "
                 "ui), the same way as one at a time. None is approved under the standing "
                 "rule. A plan's go uses that plan's own short code: no code to type."),
        argv=_routine_argv(ws, ticked[0][0], ticked[0][2], who),
        argv_words=("The same from a terminal, one command an item (the record then says "
                    "source: chat instead of source: ui). The first is below; every one is "
                    "listed above it."),
        action=ROUTINE_PATH, back=lists.list_link("routine"),
        # The digest the owner's page was drawn with, never read again
        # here: a change between the check and this form is then refused
        # at Confirm, as a single answer's is.
        fields={"who": who,
                "item": [links.routine_value(str(i["item_id"]), d, c)
                         for i, _t, c, d in ticked]},
        details=lines + [""] + cmds)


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
        return Done(links.case_link(cid), "not-worth-it")
    return Confirm(
        title=f"End {cid} as nothing to do?",
        summary=(f"End the finding {cid} as \"nothing to do\", by {who}, because: {reason}. "
                 "Its inbox items that still wait on you are marked not needed; an answer "
                 "you already gave is left as it is."),
        argv=["ascender", "case", "close", cid, "--as", "nothing-to-do", "--who", who,
              "--reason", reason, "--end-items"] + _ws_args(ws),
        action=f"/finding/{_q(cid)}/not-worth-it", back=links.case_link(cid),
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
        return Done(links.case_link(cid), "plan-back")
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
        back=links.case_link(cid),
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
        return Done(links.case_link(cid), "queued")
    label = guide.STEP_LABELS.get(what, what)
    return Confirm(
        title=f"Queue \"{label}\" for {cid}?",
        summary=(f"Queue \"{label}\" of finding {cid} for the next scheduled run. It grants "
                 "nothing: a go still asks you. There is no command that queues it from a "
                 "terminal; the command below lists the queue."),
        argv=["ascender", "move-on", "requests"] + _ws_args(ws),
        argv_words=LIST_THE_QUEUE,
        action=f"/finding/{_q(cid)}/do-now", back=links.case_link(cid),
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
        return Done(links.case_link(cid), "fact-rejected")
    return Confirm(
        title=f"Reject the decision fact of {cid}?",
        summary=(f"Reject {fact.get('path')}, which Ascender approved under the standing rule "
                 f"for finding {cid}, by {who}, because: {note}. It is set to deprecated and "
                 "reaches no agent. The finding itself is not changed."),
        argv=["ascender", "knowledge", "reject", str(fact.get("path")), "--digest",
              str(fact.get("digest"))[:12], "--who", who, "--note", note] + _ws_args(ws),
        action=f"/finding/{_q(cid)}/reject-fact", back=links.case_link(cid),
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
        return Done(links.case_link(cid), "work-rejected")
    return Confirm(
        title=f"Reject the work item of {cid}?",
        summary=(f"Reject the work item Ascender drafted for finding {cid}, by {who}, because: "
                 f"{note}. The finding ends as rejected; its items that still wait are marked "
                 "not needed. You can reopen it after."),
        argv=["ascender", "case", "act", cid, "--choice", "rejected", "--who", who, "--note",
              note] + _ws_args(ws),
        action=f"/finding/{_q(cid)}/reject-work-item", back=links.case_link(cid),
        fields={"digest": _one(form, "digest"), "note": note, "who": who})


def _reopen_finding(ws, cid, form, step, environ, tools=None):
    """A done finding goes back in progress (design: "You can undo any of
    them from the map: ... reopen a finding"), the same as the case page's
    Reopen (edit.reopen), but only where the map offers it."""
    reason, who = _need(form, "reason", "a reason"), _who(form)
    _offered(ws, cid, "reopen-finding", "Reopen it")
    if step == "do":
        edit.reopen(ws, cid, reason=reason, who=who, source=SOURCE, environ=environ)
        return Done(links.case_link(cid), "reopened")
    return Confirm(
        title=f"Reopen {cid}?",
        summary=(f"Reopen finding {cid}, by {who}, because: {reason}. It goes back in "
                 "progress, and Ascender takes it on from the start on the next run."),
        argv=["ascender", "case", "reopen", cid, "--who", who, "--reason", reason]
        + _ws_args(ws),
        action=f"/finding/{_q(cid)}/reopen-finding", back=links.case_link(cid),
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


# --------------------------------------------------------------------------- #
# The Config tab's forms (issue #34)
# --------------------------------------------------------------------------- #

#: The reason a cluster.yaml draft gives when the owner leaves it empty.
CONFIG_WHY = "changed on the local page's Config tab"
#: The words above the command on a draft's Confirm page.
DRAFT_ARGV_WORDS = ("The same draft from a terminal (the draft's record then says source: "
                    "agent instead of source: ui):")
#: What the owner's yes to a baselines draft holds as "what the owner typed"
#: (baselines_update.adopt's quote), like a go from the page (PAGE_GO_QUOTE):
#: the code is the one the check step showed, and adopt checks it again.
PAGE_YES_QUOTE = "yes {code} (one click on the local page, then Confirm)"
BASELINES_ARGV_WORDS = ("The same from a terminal (in chat, the yes is your reply with the "
                        "short code, as below):")


def _config_fresh(form: Mapping[str, Sequence[str]], field_name: str, now: str,
                  what: str) -> str:
    if not _one(form, field_name) or _one(form, field_name) != now:
        raise Stale(f"{what} changed since you opened the page; reload and look again")
    return now


def _cluster_edits(form: Mapping[str, Sequence[str]]) -> tuple[dict[str, Any], list[str],
                                                               dict[str, Any]]:
    """The form's edits as parse_ops arguments, the same edits as command
    flags, and the fields the Confirm page sends again. A form sends only
    its own fields; an empty box keeps what is there."""
    kw: dict[str, Any] = {}
    flags: list[str] = []
    keep: dict[str, Any] = {}

    def take(name: str) -> str:
        v = _one(form, name)
        if v:
            keep[name] = v
        return v

    pool = take("pool")
    retire = take("retire") == "1"
    label, mode, ips = take("server_label"), take("epp_mode"), take("inference_pools")
    if (label or mode or ips or retire) and not pool:
        raise ActionError("name the pool to change")
    if retire and (label or mode or ips):
        raise ActionError("retiring a pool is a change of its own: leave the other boxes empty")
    if label:
        kw["set_server_label"] = [f"{pool}={label}"]
        flags += ["--set-server-label", f"{pool}={label}"]
    if mode:
        kw["set_epp_mode"] = [f"{pool}={mode}"]
        flags += ["--set-epp-mode", f"{pool}={mode}"]
    if ips:
        names = ",".join(x.strip() for x in ips.replace("\n", ",").split(",") if x.strip())
        kw["set_inference_pool"] = [f"{pool}={names}"]
        flags += ["--set-inference-pool", f"{pool}={names}"]
    if retire:
        kw["retire_pool"] = [pool]
        flags += ["--retire-pool", pool]

    nid, nns, nip = take("new_pool_id"), take("new_pool_namespace"), take("new_pool_ip")
    if nid or nns or nip:
        if not (nid and nns):
            raise ActionError("a new pool needs its ID and its namespace")
        text = f"{nid}={nns}" + (f":{nip}" if nip else "")
        kw["add_pool"] = [text]
        flags += ["--add-pool", text]

    en, ep, er, es = (take("epp_name"), take("epp_pool"), take("epp_role"),
                      take("epp_since"))
    if en or ep or er or es:
        if not (en and ep and er):
            raise ActionError("an EPP needs its name, its pool and its role")
        text = f"{en}={ep}:{er}" + (f":{es}" if es else "")
        kw["set_epp"] = [text]
        flags += ["--set-epp", text]

    for name, arg, flag in (("prometheus_url", "set_prometheus_url", "--set-prometheus-url"),
                            ("ca_bundle", "set_ca_bundle", "--set-ca-bundle"),
                            ("kube_context", "set_kube_context", "--set-kube-context"),
                            ("kube_server", "set_kube_server", "--set-kube-server")):
        v = take(name)
        if v:
            kw[arg] = v
            flags += [flag, v]

    import json
    # One part per line in the box; the Confirm page sends each part as its
    # own field, so every value of the field is read.
    parts = [x.strip() for v in form.get("notify_command") or [] for x in str(v).splitlines()
             if x.strip()]
    clear_notify = take("clear_notify") == "1"
    if parts and clear_notify:
        raise ActionError("give a new notify command, or tick \"take it out\", not both")
    if parts:
        keep["notify_command"] = parts
        kw["set_notify_command"] = parts
        flags += ["--set-notify-command", json.dumps(parts)]
    if clear_notify:
        kw["clear_notify_command"] = True
        flags.append("--clear-notify-command")
    # The helper bot's command, the same way (one part per line).
    hparts = [x.strip() for v in form.get("helper_command") or [] for x in str(v).splitlines()
              if x.strip()]
    hfolder = take("helper_folder")
    clear_helper = take("clear_helper") == "1"
    if (hparts or hfolder) and clear_helper:
        raise ActionError("give a new helper command or folder, or tick \"take it out\", "
                          "not both")
    if hparts:
        keep["helper_command"] = hparts
        kw["set_helper_command"] = hparts
        flags += ["--set-helper-command", json.dumps(hparts)]
    if hfolder:
        kw["set_helper_folder"] = hfolder
        flags += ["--set-helper-folder", hfolder]
    if clear_helper:
        kw["clear_helper_command"] = True
        flags.append("--clear-helper-command")
    if not kw:
        raise ActionError("fill in at least one box: an empty box keeps what is there")
    return kw, flags, keep


def _config_cluster(ws, form, step, environ):
    """A change to cluster.yaml from the Config tab: a draft through
    ascender.cluster_change, the same edits as `ascender cluster change
    draft`, with `source: ui`. Nothing in cluster.yaml changes: the owner's
    go is the draft's `cluster-change` card in the inbox, which says what it
    widens (a new namespace, another server, a program to run)."""
    from ascender import cluster_change as cc
    who = _who(form)
    why = " ".join(_one(form, "why").split()) or CONFIG_WHY
    base = _config_fresh(form, "base", data.cluster_sha(ws), "cluster.yaml")
    kw, flags, keep = _cluster_edits(form)
    ops = cc.parse_ops(**kw)
    if step == "do":
        res = cc.draft(ws, why=why, by=who, ops=ops, source=SOURCE)
        return Done(lists.item_page(res["item"], guide.KIND_LIST["cluster-change"])
                    if res.get("item") else CONFIG_PAGE, "config-drafted")
    pv = cc.preview(ws, ops)
    return Confirm(
        title="Draft this change to cluster.yaml?",
        summary=(f"Draft a change to cluster.yaml, by {who}. Why: {why}. Nothing changes yet: "
                 "the draft gets a card in the inbox, and your go there puts it in "
                 "cluster.yaml (a dated copy of the old file is kept). What the draft says:"),
        details=pv["words"],
        argv=["ascender", "cluster", "change", "draft", "--why", why, "--by", who] + flags
        + _ws_args(ws), argv_words=DRAFT_ARGV_WORDS,
        action=CONFIG_PAGE + "/cluster", back=CONFIG_PAGE,
        fields=dict(keep, base=base, why=_one(form, "why"), who=who))


def _config_rule(ws, form, step, environ):
    """A change to one rule's fit for one pool from the Config tab: a draft
    through ascender.rules.change, the same as `ascender rules change draft`,
    with `source: ui`. The draft is tried on every stored day; the owner's
    approve is its `rule-change` card in the inbox, which shows that."""
    from ascender.rules import change
    who = _who(form)
    pool, rule = _need(form, "pool", "the pool"), _need(form, "rule", "the rule")
    how = _need(form, "how", "what changes (on, off, or new levels)")
    if how not in ("on", "off", "levels"):
        raise ActionError("what changes is on, off or levels")
    why = " ".join(_need(form, "why", "why (it goes in the file and the history)").split())
    base = _config_fresh(form, "base", data.fitted_sha(ws), "rules/fitted.yaml")
    text = _one(form, "levels")
    levels = [x.strip() for x in text.replace("\n", ",").split(",") if x.strip()]
    if how == "off" and levels:
        raise ActionError("turning a rule off takes no levels: leave the levels box empty")
    if how == "levels" and not levels:
        raise ActionError("give the new levels, such as warn_above=5, crit_above=10")
    turn = None if how == "levels" else how
    args = dict(pool=pool, rule=rule, why=why, by=who, turn=turn, levels=levels)
    if step == "do":
        res = change.draft(ws, source=SOURCE, **args)
        return Done(lists.item_page(res["item"], guide.KIND_LIST["rule-change"])
                    if res.get("item") else CONFIG_PAGE, "rule-drafted")
    pv = change.preview(ws, **args)
    argv = ["ascender", "rules", "change", "draft", "--pool", pool, "--rule", rule]
    if turn:
        argv.append(f"--{turn}")
    if levels:
        argv += ["--level"] + levels
    return Confirm(
        title=f"Draft a change to {rule} for pool {pool}?",
        summary=(f"Draft a change to the rule {rule} for pool {pool}, by {who}. Now: "
                 f"{pv['from_words']}. After: {pv['to_words']}. Why: {why}. Nothing changes "
                 "yet: Ascender tries the change on every stored day, and its card in the "
                 "inbox shows what it would have done on them. Your approve there puts it in "
                 "rules/fitted.yaml. The standing rule never approves a rule change."),
        argv=argv + ["--why", why, "--by", who] + _ws_args(ws), argv_words=DRAFT_ARGV_WORDS,
        action=CONFIG_PAGE + "/rule", back=CONFIG_PAGE,
        fields={"base": base, "pool": pool, "rule": rule, "how": how, "levels": text,
                "why": why, "who": who})


def _config_baselines(ws, form, step, environ):
    """Put a pool's drafted baselines in use from the Config tab, the same
    as `ascender rules baselines-adopt`: the check step shows what would
    change and its short code; Confirm is the owner's yes with that code
    (one click, no code to type, PAGE_YES_QUOTE), `source: ui`. Entries a
    person wrote are kept."""
    from ascender.rules import baselines_update as bu
    who = _who(form)
    pool = _need(form, "pool", "the pool")
    pv = bu.preview(ws, pool=pool)
    if not pv["changed"]:
        raise ActionError(f"nothing to change in pool {pool}'s baselines"
                          + (": " + "; ".join(pv["lines"]) if pv["lines"] else ""))
    if step == "do":
        code = _one(form, "code")
        if not code or code != pv["code"]:
            raise Stale(f"pool {pool}'s baselines or their draft changed since you looked; "
                        "reload and look again")
        bu.adopt(ws, pool=pool, who=who, source=SOURCE, digest=code,
                 quote=PAGE_YES_QUOTE.format(code=code), environ=environ)
        return Done(CONFIG_PAGE, "baselines-adopted")
    code = pv["code"]
    return Confirm(
        title=f"Put pool {pool}'s drafted baselines in use?",
        summary=(f"Put the baselines drafted in {pv['draft']} in use for pool {pool}, by "
                 f"{who} (short code {code}). Entries a person wrote are kept. The old file "
                 "is kept as a dated copy. What changes:"),
        details=pv["lines"],
        argv=["ascender", "rules", "baselines-adopt", "--pool", pool, "--digest", code,
              "--who", who, "--quote", f"yes {code}"] + _ws_args(ws),
        argv_words=BASELINES_ARGV_WORDS,
        action=CONFIG_PAGE + "/baselines", back=CONFIG_PAGE,
        fields={"pool": pool, "code": code, "who": who})

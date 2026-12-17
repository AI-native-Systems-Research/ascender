"""The pages as HTML (the words a person reads say "finding", not "case":
findings guide design, owner 2026-11-25, "Words"; URLs and form fields keep
their names). Every value from the workspace is escaped here.

No file reads: ascender.ui.data reads, this module only writes HTML. No
inline script or style (the server's Content-Security-Policy forbids both);
ui.js does the folding helpers, copying, filters and the reload check. The
bars (`_bar`) and the evidence lines (`_evidence_line`: what the SLO, shape
and tier checks judged, window by window, on the Goals and rules page and
a finding's Flags) are server-drawn SVG styled by ui.css classes only.
"""
from __future__ import annotations

import json
import shlex
from dataclasses import dataclass
from html import escape
from typing import Any, Iterable, Mapping, Optional, Sequence
from urllib.parse import quote, urlencode

from ascender import guide, plain, worst_first
from ascender.cases import edit, leads as leads_mod
from ascender.ui import lists, md

BRAND_SVG = ('<svg viewBox="0 0 32 32" aria-hidden="true"><rect x="14.5" y="1" width="3" '
             'height="30" rx="1.5" fill="#f59e0b"/><rect x="8" y="11" width="16" height="10" '
             'rx="3" fill="#0d9488"/><path d="M11 16h10" stroke="#fff" stroke-width="2" '
             'stroke-linecap="round"/></svg>')
CLOSE_WORDS = {"nothing-to-do": "nothing to do", "cant-tell": "can't tell from here"}
#: A finding's status in words (the value in case.json keeps its name).
STATUS_WORDS = {"open": "in progress", "closed": "done"}
#: Where a finding came from, in words (case.json's opened_from keeps its value).
OPENED_FROM_WORDS = {"signals": "flags", "question": "a typed question", "split": "a split",
                     "follow-up": "a follow-up",
                     "stale": "an older finding a change made out of date"}
#: A letter per level, so the grid reads without colour too.
LEVEL_LETTER = {"crit": "C", "critical": "C", "warn": "w", "warning": "w", "open": "o",
                "headroom": "h", "watch": "v", "missed": "M", "changed": "~", "seen": "•"}


@dataclass(frozen=True)
class Ctx:
    workspace: str
    cluster_id: str
    token: str
    fingerprint: str
    loaded_at: str


def e(v: Any) -> str:
    return escape("" if v is None else str(v), quote=True)


def case_link(cid: str) -> str:
    return "/case/" + quote(cid, safe="")


def _js(v: Any) -> str:
    return json.dumps(v, indent=1, sort_keys=True, ensure_ascii=False, default=str)


# --------------------------------------------------------------------------- #
# Frame
# --------------------------------------------------------------------------- #


#: The search box on every page (issue #148): a finding by its name, short
#: ID or full ID. A GET to /find, which reads only.
FIND_FORM = ('<form class="find" method="get" action="/find" role="search">'
             '<label><span class="sr">Find a finding</span><input type="search" name="q" '
             'placeholder="Find: F-33, an ID or words" aria-label="Find a finding by name, '
             'short ID or full ID"></label> <button type="submit">Find</button></form>')


def page(ctx: Ctx, title: str, body: str, *, active: str = "") -> str:
    def nav(href: str, name: str, key: str) -> str:
        cls = ' class="active"' if key == active else ""
        return f'<a{cls} href="{href}">{name}</a>'
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="same-origin">
<title>{e(title)} · Ascender</title>
<link rel="stylesheet" href="/static/style.css">
<link rel="stylesheet" href="/static/ui.css">
<script src="/static/ui.js" defer></script>
</head>
<body data-fp="{e(ctx.fingerprint)}">
<header class="topbar"><div class="wrap">
  <a class="brand" href="/">{BRAND_SVG} Ascender</a>
  <nav class="nav">{nav("/", "To do", "todo")}{nav("/findings", "Findings", "findings")}{nav("/rules", "Goals and rules", "rules")}{nav("/standing-rule", "Standing rule", "standing-rule")}{nav("/config", "Config", "config")}</nav>
  {FIND_FORM}
  <div class="ws">cluster: <b>{e(ctx.cluster_id)}</b><br><span title="workspace">{e(ctx.workspace)}</span>
   · loaded {e(ctx.loaded_at)}</div>
</div>
<div id="changed-bar" class="changed-bar" hidden>Something changed since you opened this page.
 <a href="" class="reload">Reload to see it</a>.</div>
</header>
<main class="ui">
{body}
</main>
</body></html>
"""


def message_page(ctx: Ctx, title: str, text: str, *, back: Optional[str] = None,
                 kind: str = "stop") -> str:
    link = f'<p><a href="{e(back)}">Back</a></p>' if back else ""
    return page(ctx, title, f'<div class="note {e(kind)}"><h2>{e(title)}</h2>'
                            f'<p class="pre">{e(text)}</p>{link}</div>')


def _tag(text: str, cls: str = "") -> str:
    return f'<span class="tag {e(cls)}">{e(text)}</span>'


def _who_field() -> str:
    return ('<label>Who <input name="who" class="who" required autocomplete="off" '
            'placeholder="your name"></label>')


def _hidden(token: str, **fields: Any) -> str:
    out = [f'<input type="hidden" name="token" value="{e(token)}">']
    for k, v in fields.items():
        if v is not None:
            out.append(f'<input type="hidden" name="{e(k)}" value="{e(v)}">')
    return "".join(out)


def id_text(r: Mapping[str, Any]) -> str:
    """A finding's IDs as text: "F-33 · <long ID>", or the long ID alone
    until the tick numbers it (issue #148)."""
    return f'{r["short_id"]} · {r["case_id"]}' if r.get("short_id") else str(r["case_id"])


def id_html(r: Mapping[str, Any]) -> str:
    """The same, for the page: the short ID in its own span, then the long
    ID in `cid` as before."""
    sid = f'<span class="sid">{e(r["short_id"])}</span> · ' if r.get("short_id") else ""
    return f'{sid}<span class="cid">{e(r["case_id"])}</span>'


def with_measured(name: Any, r: Mapping[str, Any]) -> str:
    """A title: the plain name, then the measured part from saved data
    ("...: 72.00 s at first"), when there is one (issue #148)."""
    return f"{name}: {r['measured']}" if r.get("measured") else str(name)


def _ask_form(ctx: Ctx, pools: Sequence[Mapping[str, Any]],
              pool_goals: Mapping[str, Mapping[str, int]]) -> str:
    pool_opts = "".join(f'<option value="{e(p["id"])}">{e(p["id"])}</option>' for p in pools)
    if len(pools) != 1:
        pool_opts = '<option value="">(pick a pool)</option>' + pool_opts
    goal_opts = '<option value="">(none)</option>' + "".join(
        f'<option value="{e(g)}">{e(pid)}: {e(g)} (p{e(pr)})</option>'
        for pid, gs in sorted(pool_goals.items())
        for g, pr in sorted(gs.items(), key=lambda kv: kv[1]))
    return f"""
<details class="action ask"><summary>+ Ask a new question</summary>
<form method="post" action="/ask">{_hidden(ctx.token, step="preview")}
  <label class="wide">Question <textarea name="question" required rows="3"></textarea></label>
  <label>Pool <select name="pool">{pool_opts}</select></label>
  <label>Goal <select name="goal">{goal_opts}</select></label>
  <label>Cause label <input name="cause_label" placeholder="optional, e.g. kv-cache-misses"></label>
  {_who_field()}
  <button type="submit">Next: check it</button>
</form></details>"""


# --------------------------------------------------------------------------- #
# 2. Case page
# --------------------------------------------------------------------------- #


def _section(title: str, body: str, *, open_: bool = False, sid: str = "") -> str:
    o = " open" if open_ else ""
    i = f' id="{e(sid)}"' if sid else ""
    return f'<details class="section"{i}{o}><summary>{title}</summary><div class="inner">{body}</div></details>'


def case_page(ctx: Ctx, v: Mapping[str, Any], *, msg: Optional[str] = None,
              side: Optional[Mapping[str, Any]] = None,
              done: Optional[Mapping[str, Any]] = None) -> str:
    """A finding's page. With `side` (data.side_view), the list it was
    opened from stays on the left, its place marked, with Previous and
    Next above (issue #148); its answers come back to this page and list."""
    c = v["case"]
    cid = c["case_id"]
    status = c["status"]
    goal = c.get("goal") or {}
    if v["goal_id"]:
        p = f" (priority {v['priority']})" if v["priority"] is not None else ""
        goal_text = f"<b>{e(v['goal_id'])}</b>{p}"
        if goal.get("why"):
            goal_text += f' <span class="muted">{e(goal["why"])}</span>'
    else:
        goal_text = "none" + (f': "{e(goal["why"])}"' if goal.get("why") else "")
    open_items = [i for i in v["items"] if i["state"] != "handled"]
    wait = e(c.get("waiting") or "nothing")
    if open_items:
        wait += f' <span class="flag">⚑ {len(open_items)} inbox item(s) for you</span>'
    also = f' · also {e(", ".join(c["also_pools"]))}' if c.get("also_pools") else ""
    base = (c.get("baseline") or {}).get("snapshot_id") or "none"
    parts = [_top_notes(msg, done)]
    if status == "closed":
        cl = c.get("closed") or {}
        into = (f' into <a href="{case_link(cl["into"])}">{e(cl["into"])}</a>'
                if cl.get("into") else "")
        parts.append(
            f'<div class="banner closed">Done: ended as <b>{e(CLOSE_WORDS.get(cl.get("as"), cl.get("as")))}</b>'
            f'{into} by {e(cl.get("who"))} ({e(cl.get("source"))}) on '
            f'{e((cl.get("at") or "")[:16].replace("T", " "))}: {e(cl.get("reason"))}</div>')
    # One h1 per page: with the map above, the map's title is the page's,
    # and this card's title is a smaller heading (findings guide, (bq)).
    h = "h2" if v.get("finding") else "h1"
    if v.get("finding"):
        # The finding's full map first, above today's sections (findings
        # guide design, owner 2026-11-25, "Finding page").
        parts.append(finding_map_section(ctx, v["finding"],
                                         items={i["item_id"]: i for i in v["items"]
                                                if i["state"] == "open"},
                                         digest=v["digest"],
                                         back=f'finding:{side["key"]}' if side else "finding"))
    parts.append(f"""
<div class="card head">
  <div class="title-row"><{h}>{e(c.get("title"))}</{h}><span class="state {e(status)}">{e(STATUS_WORDS.get(status, status).upper())}</span></div>
  <div class="cid">{e(cid)}</div>
  <p>{e(c["pool_id"])}{also} · namespace {e(c.get("namespace") or "-")} · baseline day {e(base)}</p>
  <p>Stage: <b>{e(c.get("stage"))}</b> · waiting: {wait}</p>
  <p>Goal: {goal_text}</p>
  <p>Opened {e((c.get("opened_at") or "")[:10])} by {e(c.get("opened_by"))}, from {e(OPENED_FROM_WORDS.get(c.get("opened_from"), c.get("opened_from")))}
   · cause label <code>{e(c.get("cause_label"))}</code></p>
  {_questions(c)}
  {_actions(ctx, v)}
</div>""")
    parts.append(_section(f"Waiting on you ({len(open_items)})", _items(v["items"], ctx.token),
                          open_=bool(open_items), sid="waiting"))
    parts.append(_section(f"Flags ({len(c.get('signals') or [])})",
                          _grid(v["grid"]) + _flag_lines(v.get("evidence") or []),
                          open_=True, sid="signals"))
    if v.get("busy_lines"):
        parts.append(_section("Busy periods (the goal on each busy window)",
                              _busy_lines(v["busy_lines"]), open_=True, sid="busy"))
    lv = v.get("leads")
    parts.append(_section(f"Leads ({len(lv['lines'])})" if lv else "Leads", leads_section(lv),
                          open_=bool(lv), sid="leads"))
    parts.append(_section(f"Timeline ({len(v['events'])} events)", _timeline(v["events"]),
                          sid="timeline"))
    parts.append(_section("Why these flags are one finding (grouping.md)",
                          f'<pre class="text">{e(v["grouping"])}</pre>' if v["grouping"]
                          else '<p class="muted">No grouping.md.</p>', sid="grouping"))
    parts.append(_section("Study files", _studies(cid, v["studies"]), sid="studies"))
    parts.append(_section("Ledger (plan, rung, gains, verdict, cost)", _ledger(v["ledger"]),
                          sid="ledger"))
    parts.append(_section("Links (merged, split, related findings)", _links(c), sid="links"))
    body = "\n".join(x for x in parts if x)
    return page(ctx, cid, _with_side(side, cid, body) if side else body, active="findings")


def _flag_lines(rows: Sequence[Mapping[str, Any]]) -> str:
    """For each flag from the SLO, shape or tier check: its line on the
    flag's newest day (ascender/evidence.py), or why there is none."""
    if not rows:
        return ""
    out = []
    for r in rows:
        head = (f'<div class="small"><span class="src">{e(r["source"])}</span> '
                f'<b>{e(r["label"])}</b> <span class="muted">· {e(r["day"])}</span></div>')
        body = (_evidence_line(r["record"], width=300 if r["source"] == "tiers" else 220,
                               height=56 if r["source"] == "tiers" else 40)
                if r.get("record") else f'<p class="muted small">{e(r.get("why") or "")}</p>')
        out.append(f'<div class="evitem">{head}{body}</div>')
    return ('<h4 class="evhead">What the checks saw</h4><div class="evlist">'
            + "".join(out) + "</div>")


def _busy_lines(records: Sequence[Any]) -> str:
    """The evidence line of each busy goal flag (data.busy_lines): one point
    per busy window, the target dashed, the windows shaded."""
    out = []
    for r in records:
        if not isinstance(r, Mapping):
            continue
        out.append(f'<div class="evitem"><div class="small"><b>{e(r.get("title") or "")}</b>'
                   f'</div>{_evidence_line(r, width=220, height=40)}</div>')
    return ('<div class="evlist">' + "".join(out) + "</div>" if out else
            '<p class="muted">No busy period evidence.</p>')


def _questions(c: Mapping[str, Any]) -> str:
    qs = c.get("questions") or []
    if not qs:
        return ""
    li = "".join(f'<li>“{e(q.get("text"))}” <span class="muted">{e(q.get("who"))}, '
                 f'{e((q.get("at") or "")[:10])}</span></li>' for q in qs)
    return f'<p>Questions:</p><ul class="questions">{li}</ul>'


def _items(items: Sequence[Mapping[str, Any]], token: Optional[str] = None) -> str:
    if not items:
        return '<p class="muted">No inbox item names this finding.</p>'
    return "".join(item_card(i, with_case=False, token=token) for i in items)


def item_link(iid: str) -> str:
    return f"/inbox/{quote(iid, safe='')}"


def plain_item(p: Optional[Mapping[str, Any]], *, finding: Optional[str] = None) -> str:
    """A question in plain words, first: what is asked and what it affects
    (ascender.plain.item_plain). The item's own text folds below it. With
    `finding` (a case ID), what it affects links to that finding (owner,
    2026-12-02)."""
    if not p or not p.get("ask"):
        return ""
    rows = [f'<p><b>What we are asking:</b> {e(p["ask"])}</p>']
    if p.get("affects"):
        said = e(p["affects"])
        if finding:
            said = f'<a href="{e(case_link(finding))}">{said}</a>'
        rows.append(f'<p><b>What it affects:</b> {said}</p>')
    leads = p.get("leads") or {}
    if leads.get("checked"):
        rows.append('<p><b>What Ascender already checked:</b></p><ul>'
                    + "".join(f"<li>{e(x)}</li>" for x in leads["checked"]) + "</ul>")
    if leads.get("leads"):
        rows.append(f'<p><b>Ascender\'s leads</b> ({e(leads.get("summary"))}; you can pin a '
                    'lead to the top or veto one: write <code>pin lead N</code> or '
                    '<code>veto lead N</code> in your note):</p><ol class="leads">'
                    + "".join(f"<li>{e(x)}</li>" for x in leads["leads"]) + "</ol>")
    return f'<div class="plain">{"".join(rows)}</div>'


def leads_section(v: Optional[Mapping[str, Any]]) -> str:
    """The finding's leads list and its history (ascender.cases.leads.page_view):
    each lead in plain words, best first, then why each one moved, update by
    update."""
    if not v:
        return ('<p class="muted">No leads list yet. Ascender writes one with the first '
                'plan.</p>')
    out = [f'<p>{e(v["summary"])} <span class="muted small">(version {e(v.get("version"))}, '
           f'<code>{e(v["file"])}</code>)</span></p>',
           '<ol class="leads">' + "".join(f"<li>{e(x)}</li>" for x in v["lines"]) + "</ol>"]
    if v.get("kinds_ruled_out"):
        out.append("<p>Kinds of cause ruled out:</p><ul>"
                   + "".join(f"<li>{e(x)}</li>" for x in v["kinds_ruled_out"]) + "</ul>")
    if v.get("checked"):
        out.append("<p>Already checked:</p><ul>"
                   + "".join(f"<li>{e(x)}</li>" for x in v["checked"]) + "</ul>")
    rows = []
    for h in v.get("history") or []:
        lines = "".join(f"<li>{e(x)}</li>" for x in h["lines"])
        rows.append(f'<li><span class="muted small">{e(_day(h.get("at")))}, {e(h.get("who"))}'
                    f'</span> {e(h["what"])}' + (f"<ul>{lines}</ul>" if lines else "")
                    + "</li>")
    if rows:
        out.append('<h4>How the list changed</h4><ol class="leads-history">' + "".join(rows)
                   + "</ol>")
    return "".join(out)


def full_text_html(words: Any) -> str:
    """An item's own text, laid out from its Markdown (ascender.ui.md, which
    escapes it all first)."""
    return f'<div class="md">{md.to_html(str(words or ""), top=3)}</div>'


def file_page(ctx: Ctx, cid: str, shown: str, text: str) -> str:
    """One file from a finding's folder. A Markdown file is laid out (with
    its raw text a click away); any other file shows as it is."""
    top = (f'<p><a href="{case_link(cid)}">Back to the finding</a></p>'
           f'<h2>{e(shown)}</h2>')
    if not shown.lower().endswith((".md", ".markdown")):
        return page(ctx, shown, top + f'<pre class="text">{e(text)}</pre>')
    return page(ctx, shown, top + full_text_html(text)
                + '<details class="raw"><summary>Show the raw text</summary>'
                f'<pre class="text">{e(text)}</pre></details>')


def _full_text(i: Mapping[str, Any], label: str = "The full text") -> str:
    return (f'<details class="question"><summary>{e(label)} ({e(i["item_id"])})</summary>'
            f'{full_text_html(i["words"])}</details>')


def _choice_label(c: Mapping[str, Any]) -> str:
    """A choice: its plain words first, then the item's own words, small."""
    head = f' <b>{e(c["plain"])}</b>' if c.get("plain") else ""
    own = f'<code>{e(c["choice"])}</code>' + (f': {e(c["means"])}' if c.get("means") else "")
    return (f'{head} <span class="muted small">({own})</span>' if head
            else f' {own}')


def answer_form(i: Mapping[str, Any], token: str, *, back: Optional[str] = None,
                summary: str = "Answer here", open_: bool = True) -> str:
    """Answer an open item here: pick a choice, say who, maybe a note or a
    value. Next shows what it will do before anything is written. A go needs
    no code typed in: on the page the click, then Confirm, is enough (findings
    guide design, owner 2026-11-25, "A go on the page: one click"). `back`
    (actions.BACK) says which page to go back to after."""
    radios = "".join(
        f'<label class="wide"><input type="radio" name="choice" value="{e(c["choice"])}" required>'
        f'{_choice_label(c)}</label>'
        for c in i["choice_words"])
    extra = []
    if i["wants_value"]:
        extra.append('<label class="wide">Value, if your choice needs one (a value, a pool, a '
                     'day YYYY-MM-DD, or a results folder) <input name="value" autocomplete="off">'
                     '</label>')
    o = " open" if open_ else ""
    return f"""<details class="action answer-form"{o}><summary>{e(summary)}</summary>
<form method="post" action="{e(item_link(i["item_id"]))}/answer">{_hidden(token, step="preview", digest=i["digest"], back=back)}
  <div class="radios">{radios}</div>{"".join(extra)}
  <label class="wide">Note (optional) <textarea name="note" rows="2"></textarea></label>
  {_who_field()}
  <button type="submit">Next: check it</button></form></details>"""


def item_card(i: Mapping[str, Any], *, with_case: bool = True,
              token: Optional[str] = None) -> str:
    fid = (f'{i["finding_short_id"]} · {i["case_id"]}' if i.get("finding_short_id")
           else i.get("case_id"))
    case = (f' · finding <a href="{case_link(i["case_id"])}">{e(fid)}</a>'
            if with_case and i.get("case_id") else "")
    head = (f'<div class="item-head">{_tag(i["state"], i["state"])} {_tag(i["kind"])} '
            f'<b>{e(i["title"])}</b> <span class="muted">{e(i["day"])} · {e(i["item_id"])}'
            f'{case}</span></div>')
    return (f'<div class="item {e(i["state"])}">{head}'
            f'{_item_body(i, token=token, link_finding=with_case)}</div>')


def _item_body(i: Mapping[str, Any], *, token: Optional[str] = None,
               link_finding: bool = False) -> str:
    """An item's card without its head line: the plain question, the
    suggestion, the full text, and the answer form (or the answer)."""
    sug = (i.get("plain") or {}).get("suggest")
    body = [plain_item(i.get("plain"), finding=i.get("case_id") if link_finding else None)
            + (f'<p class="guess small"><span class="rec">{e(sug)}</span></p>' if sug
               and i["state"] == "open" else ""),
            f'<details><summary>The full text</summary>{full_text_html(i["words"])}</details>']
    if i["state"] == "open":
        if token and i.get("answerable"):
            body.append(answer_form(i, token))
        elif not i.get("answerable"):
            body.append('<p class="muted">This kind is answered with the command the question '
                        'names, in chat.</p>')
        body.append(_other_ways(i))
    else:
        body.append(_answer_done(i))
    return "".join(body)


def _other_ways(i: Mapping[str, Any]) -> str:
    """An open item's other ways to answer: in chat, or in the answer file."""
    if i["is_go"]:
        return ('<details><summary>Or answer in chat or the answer file</summary>'
                f'<p>In chat, reply with the short code. Or write <code>'
                f'{e(i["answer_file"])}</code> from your own editor.</p></details>')
    if i["ready_answer"]:
        return ('<details><summary>Or answer in the answer file</summary>'
                f'<p>Write <code>{e(i["answer_file"])}</code> from your own editor, then run '
                '<code>ascender inbox apply</code>. A ready-made answer:</p>'
                f'<div class="copy-wrap"><pre class="text answer">{e(i["ready_answer"])}</pre>'
                '<button type="button" class="copy">Copy</button></div></details>')
    return ""


def _answer_done(i: Mapping[str, Any]) -> str:
    """An answered or handled item: the answer, and what came of it."""
    body = []
    if i.get("answer") is not None:
        body.append(f'<p>The answer (<code>{e(i["answer_file"])}</code>):</p>'
                    f'<pre class="text">{e(i["answer"])}</pre>')
    if i.get("answer_error"):
        body.append(f'<p class="stop">The answer file cannot be read: {e(i["answer_error"])}</p>')
    h = i.get("handled")
    if h:
        body.append(f'<p>Handled {e((h.get("at") or "")[:16].replace("T", " "))} by '
                    f'{e(h.get("by"))}: {e(h.get("result"))}</p>')
    return "".join(body)


def _cell(level: Optional[str], day: str) -> str:
    if level is None:
        return f'<td class="lvl none" title="{e(day)}: not seen">·</td>'
    low = str(level).lower()
    letter = LEVEL_LETTER.get(low, low[:1] or "•")
    return (f'<td class="lvl lvl-{e(low.replace(" ", "-"))}" title="{e(day)}: {e(level)}">'
            f'{e(letter)}</td>')


def _grid(g: Mapping[str, Any]) -> str:
    if not g["rows"]:
        return '<p class="muted">No flag (a finding from a typed question has none).</p>'
    days = g["days"]
    head = "".join(f'<th title="{e(d)}">{e(d[-2:])}</th>' for d in days)
    rows = []
    for r in g["rows"]:
        key = _js(r["key"]) if r.get("key") else r["fingerprint"]
        label = f'<span class="src">{e(r["source"])}</span> {e(r["label"])}'
        rows.append(f'<tr><th class="sig" title="{e(key)}&#10;{e(r["fingerprint"])}">{label}'
                    + (f'<br><span class="muted small">{e(r["title"])}</span>' if r.get("title")
                       else "")
                    + "</th>" + "".join(_cell(c, d) for c, d in zip(r["cells"], days)) + "</tr>")
    month = f'{e(days[0][:7])} … {e(days[-1][:7])}' if days else ""
    out = (f'<div class="grid-wrap"><table class="grid"><thead><tr><th>flag '
           f'<span class="muted small">{month}</span></th>{head}</tr></thead>'
           f'<tbody>{"".join(rows)}</tbody></table></div>'
           '<p class="muted small">C crit · w warn · o open · h headroom · v watch · M missed · '
           '• seen · · not seen. Hover a cell for the day and level, a flag for its key.</p>')
    if g["repeats"]:
        li = "".join(f'<li>{e(r.get("snapshot_id"))}: {e(", ".join(r.get("fingerprints") or []))}'
                     f' <span class="muted">({e(r.get("how"))})</span></li>' for r in g["repeats"])
        out += f'<p>Repeats after a close:</p><ul>{li}</ul>'
    return out


def _timeline(events: Sequence[Mapping[str, Any]]) -> str:
    if not events:
        return '<p class="muted">No event.</p>'
    n_att = sum(1 for x in events if x.get("kind") == "attached")
    rows = "".join(
        f'<tr data-kind="{e(x.get("kind"))}"><td>{e((x.get("at") or "").replace("T", " "))}</td>'
        f'<td><b>{e(x.get("kind"))}</b></td><td>{e(x.get("who"))}</td><td>{e(x.get("source"))}</td>'
        f'<td><details><summary>details</summary><pre class="text">{e(_js(x.get("detail")))}</pre>'
        '</details></td></tr>' for x in events)
    return (f'<label class="small"><input type="checkbox" class="hide-attached"> Hide the '
            f'{n_att} "attached" event(s)</label>'
            '<table class="timeline"><thead><tr><th>When</th><th>What</th><th>Who</th>'
            f'<th>From</th><th></th></tr></thead><tbody>{rows}</tbody></table>')


def _studies(cid: str, studies: Sequence[Mapping[str, Any]]) -> str:
    if not studies:
        return '<p class="muted">No study yet.</p>'
    out = []
    for s in studies:
        note = f' <span class="muted">({e(s["note"])})</span>' if s.get("note") else ""
        rows = "".join(
            f'<tr><td><a href="{case_link(cid)}/file?{urlencode({"p": f["path"]})}">'
            f'{e(f["path"])}</a></td><td class="num">{f["size"]}</td><td>{e(f["mtime"])}</td></tr>'
            for f in s["files"])
        out.append(f'<h4>{e(s["study"])}{note}</h4>'
                   + (f'<table class="files"><tbody>{rows}</tbody></table>' if rows else ""))
    return "".join(out)


def _empty(v: Any) -> bool:
    if v is None or v == [] or v == {}:
        return True
    if isinstance(v, Mapping) and all(x is None for k, x in v.items() if k != "note"):
        return True
    return False


def _ledger(fields: Sequence[tuple[str, Any]]) -> str:
    rows = []
    for k, v in fields:
        if _empty(v):
            note = v.get("note") if isinstance(v, Mapping) and v.get("note") else "not yet"
            rows.append(f'<tr><th>{e(k)}</th><td class="muted">{e(note)}</td></tr>')
        elif isinstance(v, (str, int, float)):
            rows.append(f'<tr><th>{e(k)}</th><td>{e(v)}</td></tr>')
        else:
            rows.append(f'<tr><th>{e(k)}</th><td><pre class="text">{e(_js(v))}</pre></td></tr>')
    return f'<table class="ledger"><tbody>{"".join(rows)}</tbody></table>'


def _links(c: Mapping[str, Any]) -> str:
    links = c.get("links") or {}

    def one(x: Any) -> str:
        if isinstance(x, Mapping):
            x = x.get("case_id") or _js(x)
        return f'<a href="{case_link(str(x))}">{e(x)}</a>'
    rows = []
    for k, words in (("merged_into", "Merged into"), ("merged_from", "Merged from"),
                     ("split_from", "Split from"), ("split_into", "Split into"),
                     ("related", "Related")):
        v = links.get(k)
        vals = v if isinstance(v, list) else ([v] if v else [])
        rows.append(f'<tr><th>{words}</th><td>'
                    + (", ".join(one(x) for x in vals) or '<span class="muted">none</span>')
                    + "</td></tr>")
    return f'<table class="ledger"><tbody>{"".join(rows)}</tbody></table>'


# --------------------------------------------------------------------------- #
# Action forms (on the case page)
# --------------------------------------------------------------------------- #


def _actions(ctx: Ctx, v: Mapping[str, Any]) -> str:
    c = v["case"]
    cid = c["case_id"]
    act = case_link(cid)
    hid = _hidden(ctx.token, step="preview", digest=v["digest"])
    reason = '<label class="wide">Why <textarea name="reason" required rows="2"></textarea></label>'
    forms = []
    if c["status"] == "open":
        close_opts = "".join(f'<label><input type="radio" name="as" value="{a}" required'
                             f'{" checked" if a == "nothing-to-do" else ""}> {CLOSE_WORDS[a]}</label>'
                             for a in edit.OWNER_CLOSE)
        forms.append(f"""<details class="action"><summary>Close</summary>
<form method="post" action="{act}/close">{hid}
  <span class="radios">Close as: {close_opts}</span>{reason}{_who_field()}
  <button type="submit">Next: check it</button></form></details>""")
        others = "".join(f'<option value="{e(o["case_id"])}">{e(id_text(o))} ({e(o["pool_id"])}): '
                         f'{e(o["title"])}</option>' for o in v["open_others"])
        if others:
            forms.append(f"""<details class="action"><summary>Merge</summary>
<form method="post" action="{act}/merge">{hid}
  <label class="wide">The other finding <select name="other" required>{others}</select></label>
  <span class="radios">Which one stays in progress:
   <label><input type="radio" name="keep" value="this" checked> this finding</label>
   <label><input type="radio" name="keep" value="other"> the other finding</label></span>
  <label><input type="checkbox" name="duplicate" value="1"> The one that ends is a duplicate</label>
  {reason}{_who_field()}
  <button type="submit">Next: check it</button></form></details>""")
        sigs = c.get("signals") or []
        if len(sigs) > 1:
            ticks = "".join(
                f'<label class="wide"><input type="checkbox" name="signals" value="{e(s["fingerprint"])}">'
                f' <span class="src">{e(s.get("source"))}</span> '
                f'{e(s.get("key_text") or s.get("what") or s["fingerprint"])}</label>' for s in sigs)
            forms.append(f"""<details class="action"><summary>Split</summary>
<form method="post" action="{act}/split">{hid}
  <p class="small">Tick the flags to move into a new finding (some, not all).</p>{ticks}
  <label class="wide">New finding title <input name="title" required></label>
  <label>Cause label <input name="cause_label" required placeholder="e.g. prefill-queue"></label>
  {reason}{_who_field()}
  <button type="submit">Next: check it</button></form></details>""")
    else:
        if (c.get("closed") or {}).get("as") not in ("merged", "duplicate"):
            forms.append(f"""<details class="action"><summary>Reopen</summary>
<form method="post" action="{act}/reopen">{hid}{reason}{_who_field()}
  <button type="submit">Next: check it</button></form></details>""")
    if not forms:
        return ""
    return '<div class="actions">' + "".join(forms) + "</div>"


#: The words above the command on a Confirm page, when the command does the
#: same thing as Confirm. An action whose command does something else (only
#: "Do this now": it lists the queue) gives its own words instead.
SAME_FROM_A_TERMINAL = ("The same thing from a terminal (the record then says "
                        "<code>source: chat</code> instead of <code>source: ui</code>):")


def _details(lines: Optional[Sequence[str]]) -> str:
    return f'<pre class="text details">{e(chr(10).join(lines))}</pre>' if lines else ""


def confirm_page(ctx: Ctx, *, title: str, summary: str, argv: Sequence[str],
                 action: str, fields: Mapping[str, Any], back: str,
                 card: Optional[Mapping[str, Any]] = None,
                 argv_words: Optional[str] = None,
                 details: Optional[Sequence[str]] = None) -> str:
    """The check before an action runs: what it does, the CLI command that
    does the same (or, with `argv_words`, what the command does instead),
    and a Confirm button that sends the same fields again. A go shows its
    card (ascender.guide GoCard) above Confirm. `details`: lines shown
    under the summary as they are (what a draft would say)."""
    hidden = [f'<input type="hidden" name="token" value="{e(ctx.token)}">',
              '<input type="hidden" name="step" value="do">']
    for k, v in fields.items():
        for x in (v if isinstance(v, (list, tuple)) else [v]):
            if x is not None and x != "":
                hidden.append(f'<input type="hidden" name="{e(k)}" value="{e(x)}">')
    cmd = " ".join(shlex.quote(str(a)) for a in argv)
    body = f"""<div class="card confirm">
<h2>{e(title)}</h2>{go_card(card) if card else ""}
<p class="summary">{e(summary)}</p>{_details(details)}
<p class="small">{SAME_FROM_A_TERMINAL if argv_words is None else e(argv_words)}</p>
<div class="copy-wrap"><pre class="text">{e(cmd)}</pre><button type="button" class="copy">Copy</button></div>
<form method="post" action="{e(action)}">{"".join(hidden)}
  <button type="submit" class="confirm-btn">Confirm</button> <a href="{e(back)}">Cancel</a>
</form></div>"""
    return page(ctx, title, body)


# --------------------------------------------------------------------------- #
# 3. Dates
# --------------------------------------------------------------------------- #


#: Who marks an item handled when Ascender picked its cluster change up by
#: itself (ascender.cluster_pickup.BY; a test holds them equal).
PICKUP_BY = "ascender cluster pick-up"
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


def _short_day(at: Any) -> str:
    """"Nov 30" from "2026-11-30..." (the text itself when it is not a day)."""
    d = _day(at)
    try:
        return f"{_MONTHS[int(d[5:7]) - 1]} {int(d[8:10])}"
    except (ValueError, IndexError):
        return d


def _days_since(at: Any, today: str) -> Optional[int]:
    import datetime as dt
    try:
        return (dt.date.fromisoformat(today) - dt.date.fromisoformat(_day(at))).days
    except ValueError:
        return None


# --------------------------------------------------------------------------- #
# 4. The findings guide (build step 4; findings guide design, owner 2026-11-25)
# --------------------------------------------------------------------------- #
#
# Everything here is drawn from the map (ascender.guide.build_map, through
# ascender.ui.data.findings_view / finding_map): the path, the state, the
# buttons and the go cards. Nothing is derived again here: which buttons a
# finding gets is the map's choice (Finding "buttons"), so the page and the
# chat guide offer the same ones. The forms send exactly the fields the
# FORM CONTRACT in ascender/ui/actions.py names.

#: The page's mark for each step state (design, "In the browser": a row of
#: marks, ✓ ✓ ✓ → · · ·). Each mark also shows its step's label and says
#: its state in words, so it reads without colour.
PAGE_MARKS = {"done": "✓", "now": "→", "todo": "·", "maybe": "?", "skipped": "–"}
STEP_STATE_WORDS = {"done": "done", "now": "now", "todo": "to do", "maybe": "maybe",
                    "skipped": "skipped"}
#: A finding's state (guide.STATES) as a short tag on its card.
STATE_TAG = {"waits-go": "your go", "waits-input": "your input", "running": "running",
             "test-cluster": "your test cluster", "paused": "paused", "parked": "parked",
             "moving-on": "moving on", "needs-session": "needs you in chat",
             "stuck": "stuck", "waiting-data": "waiting for data", "done": "done"}


def finding_link(cid: str) -> str:
    """Where a finding's buttons post (server.py, POST /finding/<id>/<name>)."""
    return "/finding/" + quote(cid, safe="")


def _day(at: Any) -> str:
    return str(at or "")[:10]


def _number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool)


def go_card(card: Mapping[str, Any]) -> str:
    """One go's card (ascender.guide GoCard): the ask, the finding, what was
    found, what it's worth, the plan in a few lines, the cost and the limit,
    the past runs, why it needs you, and Ascender's recommendation and why
    (design, "A go (costly)": one card per go)."""
    f = card["finding"]
    rows = [("Finding", f'<a href="{case_link(f["case_id"])}">'
                        f'{e(with_measured(f["title"], f))}</a> '
                        f'{id_html(f)}'
                        + (f' <span class="muted">pool {e(f["pool_id"])}</span>'
                           if f.get("pool_id") else "")),
            ("What was found", e(card["found"])), ("Worth", e(card["worth"]))]
    if card.get("plan_plain"):
        rows.append(("The plan, in plain words",
                     '<ul class="plan">' + "".join(f"<li>{e(x)}</li>" for x in card["plan_plain"])
                     + "</ul>"))
    if card.get("plan") or card.get("plan_file"):
        plan = "".join(f"<li>{e(x)}</li>" for x in card.get("plan") or [])
        plan = f'<ul class="plan">{plan}</ul>' if plan else ""
        if card.get("plan_file"):
            plan += f'<span class="muted small">All of it: <code>{e(card["plan_file"])}</code></span>'
        rows.append(("The plan", plan))
    cost = card.get("cost") or {}
    nums = [f"{cost['hours']:g} h" if _number(cost.get("hours")) else "",
            f"${cost['dollars']:g}" if _number(cost.get("dollars")) else ""]
    nums = [x for x in nums if x]
    rows.append(("Cost", e(cost.get("text") or "not known")
                 + (f' <span class="muted">(read as {e(", ".join(nums))})</span>' if nums
                    else "")))
    if card.get("limit"):
        rows.append(("Cost limit", e(card["limit"])))
    if card.get("cost_history"):
        rows.append(("Past runs", e(card["cost_history"])))
    rows.append(("Why it needs you", e(card["needs_you"]) + why_asks(card.get("why_asks"))))
    rec = card.get("recommendation") or {}
    rows.append(("Ascender recommends",
                 f'<span class="{"rec" if rec.get("text") else "muted"}">{e(rec.get("said"))}'
                 "</span>"))
    body = "".join(f"<tr><th>{k}</th><td>{v}</td></tr>" for k, v in rows)
    return (f'<div class="go-card"><h3>Your go: {e(card["ask"])}</h3>'
            f'<table class="ledger"><tbody>{body}</tbody></table></div>')


def _go_form(ctx: Ctx, b: Mapping[str, Any], item: Mapping[str, Any], back: str) -> str:
    """A go: one click, then Confirm. No code to type (findings guide design,
    owner 2026-11-25): the form carries the item file's digest, choice=go
    and who; the Confirm page shows the go card again."""
    return (f'<form method="post" action="{e(item_link(b["item_id"]))}/answer" class="go-form">'
            + _hidden(ctx.token, step="preview", digest=item["digest"], choice="go", back=back)
            + _who_field()
            + f' <button type="submit" class="go-btn">{e(b["label"])}</button>'
            + f' <span class="why muted small">{e(b["why"])}</span></form>')


def _answer_button(ctx: Ctx, b: Mapping[str, Any], item: Optional[Mapping[str, Any]],
                   back: str, ref: Optional[Mapping[str, Any]] = None) -> str:
    """An input item: its question, folded, and the short answer form (or,
    for a kind answered by its own command, where to answer it)."""
    if item is None:
        return (f'<p class="muted small">{e(b["label"])}: the item is not open any more; '
                'reload the page.</p>')
    q = plain_item((ref or {}).get("plain") or item.get("plain")) + _full_text(item)
    if not item.get("answerable"):
        return (f'<div class="button-answer">{q}{_guess(ref)}<p class="muted small">'
                f'{e(b["label"])}: this '
                'kind is answered with the command the question names, in chat '
                f'(see <a href="{e(lists.item_page(item["item_id"]))}">its own page</a>).'
                '</p></div>')
    return (f'<div class="button-answer">{q}' + _guess(ref)
            + answer_form(item, ctx.token, back=back, summary=b["label"], open_=False)
            + f'<p class="why muted small">{e(b["why"])}</p></div>')


def _guess(ref: Optional[Mapping[str, Any]]) -> str:
    """Ascender's best guess on a question, as the map gives it (ItemRef
    "best_guess"; findings guide design, owner 2026-11-25, "Your input")."""
    g = (ref or {}).get("best_guess")
    if not g:
        return ""
    return (f'<p class="guess small"><span class="{"rec" if g.get("text") else "muted"}">'
            f'{e(g.get("said"))}</span></p>' + why_asks(g.get("why_asks")))


def why_asks(doc: Any) -> str:
    """The "Why this asks you" block (issue #36): the step, each condition
    with yes / no / not known, and what the failed one means here. "" when
    none was stored (an older card shows its one line, as before)."""
    from ascender import standing_rule
    parts = standing_rule.why_parts(doc)
    if parts is None:
        return ""
    head = (f'<p class="why-asks small"><strong>{e(standing_rule.WHY_HEAD)}</strong> '
            f'{e(parts["head"])}</p>')
    if not parts["rows"]:
        return f'<div class="why-asks">{head}</div>'
    rows = "".join(
        f'<li>{e(r["label"])}: <strong class="res-{e(r["result"].replace(" ", "-"))}">'
        f'{e(r["result"])}</strong>' + (f': {e(r["detail"])}' if r["detail"] else "")
        + "</li>" for r in parts["rows"])
    tail = f'<p class="small">{e(parts["tail"])}</p>' if parts["tail"] else ""
    return f'<div class="why-asks">{head}<ol class="small">{rows}</ol>{tail}</div>'


def _finding_form(ctx: Ctx, b: Mapping[str, Any], cid: str, digest: Optional[str]) -> str:
    """Not worth it, change the plan, do this now: each posts to
    /finding/<id>/<name> with the finding's case.json digest, so a finding
    that changed since the page loaded is not acted on."""
    act = f'{finding_link(cid)}/{b["do"]}'
    why = f'<p class="why small">{e(b["why"])}</p>'
    if b["do"] == "do-now":
        # The request is a list of steps, nothing else: no name is asked.
        return (f'<form method="post" action="{e(act)}" class="do-now-form">'
                + _hidden(ctx.token, step="preview", digest=digest, what=b.get("step"))
                + f'<button type="submit">{e(b["label"])}</button>'
                + f' <span class="why muted small">{e(b["why"])}</span></form>')
    if b["do"] == "not-worth-it":
        field_ = ('<label class="wide">Why it is not worth it <textarea name="reason" required '
                  'rows="2"></textarea></label>')
    elif b["do"] == "reopen-finding":
        field_ = ('<label class="wide">Why reopen it <textarea name="reason" required '
                  'rows="2"></textarea></label>')
    elif b["do"] in ("reject-fact", "reject-work-item"):
        field_ = ('<label class="wide">Why you reject it <textarea name="note" required '
                  'rows="2"></textarea></label>')
        if b.get("command"):
            why += (f'<p class="muted small">In chat: <code>{e(b["command"])}</code></p>')
    else:
        field_ = ('<label class="wide">What to change in the plan <textarea name="note" '
                  'required rows="3"></textarea></label>')
    return (f'<details class="action"><summary>{e(b["label"])}</summary>'
            f'<form method="post" action="{e(act)}">'
            + _hidden(ctx.token, step="preview", digest=digest)
            + f'{why}{field_}{_who_field()}'
            + '<button type="submit">Next: check it</button></form></details>')


def _waits_by_id(f: Mapping[str, Any]) -> dict[str, Mapping[str, Any]]:
    return {w["item_id"]: w for s in f["steps"] for w in s["waits"]}


def _go_block(ctx: Ctx, b: Mapping[str, Any], ref: Optional[Mapping[str, Any]],
              item: Optional[Mapping[str, Any]], back: str) -> str:
    """A go's card and its one-click form."""
    card = plain_item((ref or {}).get("plain")) \
        + (go_card(ref["card"]) if ref and ref.get("card") else "")
    if item is None:
        return (f'<div class="go-block">{card}<p class="muted small">{e(b["label"])}: the '
                'item is not open any more; reload the page.</p></div>')
    return f'<div class="go-block">{card}{_go_form(ctx, b, item, back)}</div>'


def _buttons_html(ctx: Ctx, f: Mapping[str, Any], *, items: Mapping[str, Mapping[str, Any]],
                  digest: Optional[str], back: str, which: Sequence[str]) -> str:
    """The finding's buttons of the kinds in `which`, in the map's order.
    Never decides which buttons a finding gets: that is the map's."""
    refs = _waits_by_id(f)
    gos, answers, others = [], [], []
    for b in f.get("buttons") or []:
        if b["do"] not in which:
            continue
        if b["do"] == "go":
            gos.append(_go_block(ctx, b, refs.get(b["item_id"]), items.get(b["item_id"]), back))
        elif b["do"] == "answer":
            answers.append(_answer_button(ctx, b, items.get(b["item_id"]), back,
                                          refs.get(b["item_id"])))
        else:
            others.append(_finding_form(ctx, b, f["case_id"], digest))
    out = "".join(gos) + "".join(answers)
    if others:
        out += '<div class="actions">' + "".join(others) + "</div>"
    return out


def _pools_text(f: Mapping[str, Any]) -> str:
    also = f.get("also_pools") or []
    return "pool " + e(f.get("pool_id")) + (f' (also {e(", ".join(also))})' if also else "")


def _requested(f: Mapping[str, Any]) -> str:
    return "".join(
        f'<p class="requested">Asked for the next run: '
        f'“{e(guide.STEP_LABELS.get(r.get("step"), r.get("step")))}” '
        f'<span class="muted small">(asked {e(str(r.get("asked_at") or "")[:16].replace("T", " "))})'
        '</span></p>' for r in f.get("requested") or [])


def _answered(f: Mapping[str, Any]) -> str:
    return "".join(f'<p class="answered small">Your answer is in on {e(w["what"])} '
                   f'<span class="cid">{e(w["item_id"])}</span>: {e(guide.ANSWERED_TEXT)}.</p>'
                   for w in f.get("answered") or [])


def where_it_is(f: Mapping[str, Any]) -> str:
    """Where a finding is on its path: a small box per step (done, now, to
    do, maybe, skipped; hover names the step), then the same in words, then
    its state as a tag. The words say it all, so it reads without colour."""
    steps = f["steps"]
    boxes = "".join(
        f'<i class="{e(s["state"])}" title="{e(s["label"])}: '
        f'{e(STEP_STATE_WORDS.get(s["state"], s["state"]))}"></i>' for s in steps)
    now = next((s for s in steps if s["state"] == "now"), None)
    if f.get("group") == "done":
        words = "Ended: " + str((f.get("ended") or {}).get("text") or "done")
    elif now is not None:
        words = f'{now["label"]}, step {steps.index(now) + 1} of {len(steps)}'
    else:
        last = next((s for s in reversed(steps) if s["state"] == "done"), None)
        words = last["label"] if last else "not started"
    tag = (f' <span class="fstate {e(f["state"])}"{_hold_title(f)}>'
           f'{e(STATE_TAG.get(f["state"], f["state"]))}</span>'
           ) if f.get("state") and f.get("group") != "done" else ""
    return (f'<span class="where"><span class="steps" aria-hidden="true">{boxes}</span>'
            f'{e(words)}{tag}</span>')


def _hold_title(f: Mapping[str, Any]) -> str:
    """A stuck or waiting finding's tag says why when hovered (the finding's
    page says it in full, with what ends it)."""
    short = (f.get("hold") or {}).get("short")
    return f' title="{e(_cap(str(short)))}"' if short else ""


def wait_anchor(iid: str) -> str:
    return "w-" + quote(str(iid), safe="")


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def is_handoff(w: Mapping[str, Any]) -> bool:
    """A hand-off's "say when it shipped": bookkeeping, not a decision."""
    return w.get("kind") == HANDOFF_KIND


#: The inbox kind of a hand-off's "say when it shipped" (guide.INPUT_WHAT).
HANDOFF_KIND = "handoff"
#: Rows shown in each pool of the hand-offs list; the rest are in a fold that
#: says how many it holds. Always counted, always in the page (issue #110:
#: this changes the owner's "nothing that waits on you is hidden" for
#: hand-offs only; they are bookkeeping, not decisions).
POOL_ROWS = 3


def handoff_waits(doc: Mapping[str, Any]) -> list[tuple[Mapping[str, Any], Mapping[str, Any]]]:
    """(finding, ask) for each hand-off that waits on you, in the map's order."""
    return [(f, w) for f in list(doc["findings"]) + list(doc["done"])
            for s in f["steps"] for w in s["waits"] if is_handoff(w)]


#: What the hand-offs line asks of you.
HANDOFF_ASK = "Tick any that have shipped."
#: Where the ticks go (ascender.ui.actions.HANDOFFS_PATH; a test holds them
#: equal): one day, one name and one Confirm for every tick.
SHIP_ACTION = "/handoffs/shipped"


def ship_value(iid: str, digest: str) -> str:
    """A tick's value: the item ID and the digest of its file, so an item
    that changed since the page was drawn is refused."""
    return f"{iid}:{digest}"


def _seen(f: Mapping[str, Any]) -> str:
    """"Seen 4 days, last on 2026-11-25", from the days the map saved."""
    days = sorted({str(d) for d in (f.get("found") or {}).get("days") or [] if d})
    if not days:
        return "No day recorded"
    n = len(days)
    if n == 1:
        return f"Seen 1 day, on {days[0]}"
    return f"Seen {n} days, last on {days[-1]}"


def _handoff_row(f: Mapping[str, Any], w: Mapping[str, Any],
                 digests: Mapping[str, str]) -> str:
    words, red = worst_first.label(f)
    passed = (' <span class="tag passed" title="you passed it to the operators; it has not '
              'shipped yet">Passed on</span>') if f.get("passed_on") else ""
    d = digests.get(w["item_id"])
    tick = (f'<input type="checkbox" class="ship-tick" name="item" '
            f'value="{e(ship_value(w["item_id"], d))}" aria-label="Shipped: {e(f["title"])}">'
            if d else '<span class="muted small" title="the item could not be read; reload '
                      'the page">-</span>')
    return (f'<li class="ho"><div class="ho-left">{tick}<div class="ho-main">'
            f'<a href="{e(lists.item_page(w["item_id"], "handoffs"))}" '
            f'title="{e(f["title"])} ({e(w["item_id"])})">{e(finding_title(f))}</a> '
            f'{id_html(f)}'
            f'<br><span class="muted small">{e(_seen(f))}</span></div></div>'
            f'<div class="ho-side"><span class="miss{" red" if red else ""}">{e(words)}</span>'
            f'{passed}</div></li>')


def _handoffs(ctx: Ctx, doc: Mapping[str, Any], digests: Mapping[str, str]) -> str:
    """The hand-offs, one checklist grouped by pool: the pool with the worst
    finding first, worst first inside a pool (ascender.worst_first, from
    saved data only), POOL_ROWS a pool and the rest in a fold that says how
    many it holds. A plain <details>: it works with no script. Tick the ones
    that shipped, give the day and your name: a check step, then one
    Confirm (issue #110; this puts one form back on the first page, which
    the owner's "a finding's buttons are on its own page" of 2026-12-02 had
    kept off it)."""
    ho = handoff_waits(doc)
    if not ho:
        return ""
    asks: dict[str, list] = {}
    for f, w in ho:
        asks.setdefault(f["case_id"], []).append(w)
    found = {f["case_id"]: f for f, _ in ho}
    groups = []
    for pool, fs in worst_first.by_pool(found.values()):
        rows = [_handoff_row(f, w, digests) for f in fs for w in asks[f["case_id"]]]
        more = rows[POOL_ROWS:]
        fold = (f'<details class="more"><summary>Show {len(more)} more</summary>'
                f'<ul class="checklist">{"".join(more)}</ul></details>') if more else ""
        n = len(fs)
        groups.append(
            f'<div class="pool-group"><div class="pool-head"><b>{e(pool)}</b>'
            f'<span class="muted">{n} finding{"" if n == 1 else "s"}</span></div>'
            f'<ul class="checklist">{"".join(rows[:POOL_ROWS])}</ul>{fold}</div>')
    return (f'<form method="post" action="{SHIP_ACTION}" class="ship-form" id="handoffs">'
            f'{_hidden(ctx.token, step="preview")}'
            f'<div class="handoffs">{"".join(groups)}</div>'
            '<div class="ship-bar"><span class="ticked muted" aria-live="polite"></span>'
            '<label>Shipped on <input type="date" name="day" required></label>'
            f'{_who_field()}<button type="submit">Mark as shipped</button></div></form>'
            '<p class="muted small">Worst first: goals missed by the most, then goal '
            'priority, then days seen. Red: '
            f'{worst_first.times(worst_first.RED_AT)} over goal or more.</p>')


def _handoff_line(doc: Mapping[str, Any]) -> str:
    """How many hand-offs are ready, and how many you passed on already."""
    ho = handoff_waits(doc)
    if not ho:
        return ""
    n = len(ho)
    passed = sum(1 for f, _ in ho if f.get("passed_on"))
    return (f'<p class="handoff-line">{n} hand-off{" is" if n == 1 else "s are"} ready '
            'for the operators' + (f' ({passed} passed on)' if passed else '')
            + f'. {HANDOFF_ASK}</p>')


#: Where the routine ticks go (ascender.ui.actions.ROUTINE_PATH; a test
#: holds them equal): one name and one Confirm for every tick (issue #148,
#: part 4).
ROUTINE_ACTION = "/routine/approve"
#: The routine approvals' one button (issue #148: "One list, one button").
APPROVE_ALL = "Approve all"
#: What the routine approvals list says above its rows.
ROUTINE_ASK = ("Every item is ticked. Untick any you want to answer on its own page, then "
               "Approve all and Confirm. Each is recorded on its own, as your own answer, "
               "under your name.")


def routine_value(iid: str, digest: str, choice: str) -> str:
    """A routine tick's value: the item ID, the digest of its file and the
    choice Ascender suggests, as the page shows it. An item that changed, or
    whose suggestion changed, since the page was drawn is refused."""
    return f"{iid}:{digest}:{choice}"


def _routine_form(ctx: Ctx, rows: Sequence[Mapping[str, Any]],
                  digests: Mapping[str, str]) -> str:
    """The routine approvals (issue #148, part 4; this changes on purpose
    the owner's "A finding's buttons are only on its own page" of
    2026-12-02: routine approvals join hand-offs as an exception). Every
    item is ticked by default, with what Ascender suggests; one button,
    "Approve all", then a Confirm page as everywhere. A plain form: it
    works with no script. An item that can't be read now gets no tick."""
    out = []
    for r in rows:
        ref = r.get("ref") or {}
        choice = (ref.get("routine") or {}).get("suggests")
        d = digests.get(r["id"])
        if choice and d:
            words = plain.choice_words(ref.get("kind"), choice) or choice
            tick = (f'<input type="checkbox" class="routine-tick" name="item" '
                    f'value="{e(routine_value(r["id"], d, choice))}" checked '
                    f'aria-label="Approve: {e(_question(ref))}">')
            more = (f'<span class="r-sug small">Ascender suggests: '
                    f'{e(_cap(str(words)))}</span>')
        else:
            tick = ('<span class="tick-off muted small" title="the item could not be read; '
                    'reload the page">-</span>')
            more = ""
        out.append(_row(r, "routine", tick=tick, more=more))
    return (f'<form method="post" action="{ROUTINE_ACTION}" class="ship-form routine-form" '
            f'id="routine">{_hidden(ctx.token, step="preview")}'
            f'<p class="muted small">{e(ROUTINE_ASK)}</p>'
            f'<ol class="rows">{"".join(out)}</ol>'
            '<div class="ship-bar"><span class="ticked muted" aria-live="polite"></span>'
            f'{_who_field()}<button type="submit">{e(APPROVE_ALL)}</button></div></form>')


def _step_text(s: Mapping[str, Any]) -> str:
    return (e(s["text"])
            + (e(guide.RUN_UNDER_RULE) if s["step"] == "run" and s.get("under_standing_rule")
               else "")
            + (' <span class="muted">(maybe)</span>' if s["state"] == "maybe" else ""))


def _answer_row(cid: str, a: Mapping[str, Any]) -> tuple[str, str]:
    """The study's answer, near the top of the finding page: the final one,
    the draft (not approved yet), or, for a reopened finding, the answer of
    the round that was set aside, with when and why (guide.answer_head)."""
    label, head = guide.answer_head(a)
    prefix = f"cases/{cid}/"
    rel = str(a.get("file") or "")
    link = (f' <a href="{case_link(cid)}/file?{urlencode({"p": rel[len(prefix):]})}">'
            'the answer file</a>' if rel.startswith(prefix) else "")
    body = f'<p class="muted small">{e(head)}{link}</p>' if head or link else ""
    if a.get("text"):
        body += f'<p class="answer">{e(a["text"])}</p>'
    if a.get("problem"):
        body += f'<p class="stop small">{e(a["problem"])}</p>'
    return label, body


def finding_title(f: Mapping[str, Any]) -> str:
    """A finding's title on the pages: its "Short title:" when Ascender's
    notes give one, else the full title (issue #110); then the measured
    part, frozen at what was first measured (issue #148)."""
    return with_measured((f.get("plain") or {}).get("title") or f["title"], f)


def _lead_rows(p: Mapping[str, Any]) -> list[tuple[str, str]]:
    """The four short lines at the top of a finding's page (issue #110):
    what happened, why, what to do, how sure; then what it affects. An
    older finding, with none of the new lines, shows "In short" and "What
    it affects" as before, and says the rest is not written yet. A line
    that is not written says so; nothing is guessed."""
    def text(v: Any) -> str:
        return e(v) if v else f'<span class="muted">{e(plain.NOT_WRITTEN)}</span>'
    if any(p.get(k) for k in ("why", "todo", "sure")):
        rows = [("What happened", text(p.get("short"))), ("Why", text(p.get("why"))),
                ("What to do", text(p.get("todo"))), ("How sure", text(p.get("sure")))]
    else:
        rows = [("In short", e(p["short"]) if p.get("short")
                 else f'<span class="muted">{e(plain.NO_SHORT)}</span>')]
    if p.get("affects"):
        rows.append(("What it affects", e(p["affects"])))
    if not any(p.get(k) for k in ("why", "todo", "sure")):
        rows.append(("Why, what to do", f'<span class="muted">{e(plain.NO_LEAD_LINES)}</span>'))
    return rows


def _fold(title: str, body: str, sid: str, *, n: Optional[int] = None) -> str:
    """One fold of a finding's page: a plain <details>, closed, so it works
    with no script. Nothing that waits on you is in one: the asks are at
    the top, under "Your next step"."""
    count = f' <span class="muted">({n})</span>' if n is not None else ""
    return (f'<details class="fold" id="{e(sid)}"><summary>{e(title)}{count}</summary>'
            f'<div class="inner">{body}</div></details>')


def _next_step(ctx: Ctx, f: Mapping[str, Any], items: Mapping[str, Mapping[str, Any]],
               digest: Optional[str], *, back: str = "finding") -> str:
    """First on a finding's page (issue #148: the question first): what
    waits on you here (a go's card and its one-click form, a question's
    short form; for a hand-off, its write-up too), each where links to
    #w-<item> land; then how it ended, what comes next and the finding's
    other buttons. `back`: where an answer sends you after (actions.BACK)."""
    cid = f["case_id"]
    refs = _waits_by_id(f)
    by_item = {b["item_id"]: b for b in f.get("buttons") or [] if b.get("item_id")
               and b["do"] in ("go", "answer")}
    waits = sorted((w for s in f["steps"] for w in s["waits"]), key=lambda w: w["need"] != "go")
    asks = []
    for w in waits:
        b = by_item.get(w["item_id"])
        if b is None:
            body = (f'<p class="muted small">{e(w["what"])} <span class="cid">'
                    f'{e(w["item_id"])}</span>: answer it on <a href="'
                    f'{e(lists.item_page(w["item_id"]))}">its own page</a>.</p>')
        elif b["do"] == "go":
            body = _go_block(ctx, b, refs.get(w["item_id"]), items.get(w["item_id"]), back)
        else:
            body = _answer_button(ctx, b, items.get(w["item_id"]), back, w)
        rel = str(f.get("write_up") or "")
        if is_handoff(w) and rel.startswith(f"cases/{cid}/"):
            body = (f'<p><a href="{case_link(cid)}/file?'
                    f'{urlencode({"p": rel[len(f"cases/{cid}/"):]})}">Open the write-up</a>'
                    ' <span class="muted small">(what to hand to the operators)</span></p>'
                    + body)
        need = "YOUR GO" if w.get("need") == "go" else "YOUR INPUT"
        asks.append(f'<div class="waits" id="{e(wait_anchor(w["item_id"]))}">'
                    f'<p class="you"><b>{need}:</b> {e(w["what"])} '
                    f'<span class="muted small">(step: {e(guide.STEP_LABELS.get(w.get("step"), w.get("step") or "-"))})</span>'
                    f'</p>{body}</div>')
    en = f.get("ended")
    ended = ""
    if en:
        ended = (f'<p><b>Ended:</b> {e(en.get("text"))}'
                 + (f', {e(_day(en.get("at")))}' if en.get("at") else "") + "."
                 + (f' <span class="you">Left for you: {e(en["left_for_you"])}.</span>'
                    if en.get("left_for_you") else "") + "</p>")
    return ('<div class="next-step" id="next"><h3>Your next step</h3>'
            + "".join(asks) + _answered(f) + ended + _requested(f)
            + f'<p class="next"><b>Next:</b> {e(f["next"])}</p>'
            + f'<p class="muted small"><b>Now:</b> {e(f["state_text"])}</p>'
            + _buttons_html(ctx, f, items=items, digest=digest, back=back,
                            which=("change-plan", "not-worth-it", "do-now", *guide.UNDO))
            + "</div>")


def _finding_folds(f: Mapping[str, Any]) -> str:
    """Everything else about a finding, in folds (issue #110): what was
    ruled out, what is not known, the full answer, what was found, the
    notes, worth, leads, the goal and the path, with the finding ID."""
    cid = f["case_id"]
    p = f.get("plain") or {}
    folds = []
    ruled, unknown = list(p.get("ruled_out") or []), list(p.get("not_known") or [])
    if ruled:
        folds.append(_fold("What was ruled out", "<ul>" + "".join(
            f"<li>{e(x)}</li>" for x in ruled) + "</ul>", "ruled-out", n=len(ruled)))
    if unknown:
        folds.append(_fold("What is not known", "<ul>" + "".join(
            f"<li>{e(x)}</li>" for x in unknown) + "</ul>", "not-known", n=len(unknown)))
    a = f.get("answer")
    if a:
        label, body = _answer_row(cid, a)
        folds.append(_fold("The full answer" if label == "Answer" else f"The {label.lower()}",
                           body, "answer"))
    folds.append(_fold("What was found", f'<p>{e(f["found"].get("text") or "nothing recorded")}'
                       '</p>', "found"))
    n = f.get("notes")
    if n:
        cut = (f'<p class="muted small">[cut: the notes are over {guide.MAX_NOTES_BYTES} bytes]'
               '</p>' if n.get("cut") else "")
        notes = (f'<p class="muted small">notes by Ascender, {e(n.get("date"))}</p>'
                 f'<pre class="text notes">{e(plain.notes_details(n.get("text")))}</pre>{cut}')
    else:
        notes = f'<p class="muted">{e(guide.NO_NOTES)}</p>'
    folds.append(_fold("What it means (Ascender's notes)", notes, "notes"))
    folds.append(_fold("Worth", f'<p>{e(f.get("worth") or "not known yet")}</p>', "worth"))
    if f.get("leads"):
        folds.append(_fold("Leads", f'<p>{e(leads_mod.summary_words(f["leads"]))} '
                                    f'<a href="{case_link(cid)}#leads">(the list)</a></p>',
                           "lead-summary"))
    g = f.get("goal")
    if g:
        pr = f' (priority {e(g["priority"])})' if g.get("priority") is not None else ""
        tgt = f', target {e(g["target"])}' if g.get("target") else ""
        folds.append(_fold("Goal", f'<p><b>{e(g["goal_id"])}</b>{pr}{tgt}</p>', "goal"))
    steps = []
    for s in f["steps"]:
        st = s["state"]
        waits = "".join(
            f'<br><a class="you small" href="#{e(wait_anchor(w["item_id"]))}">waits on you: '
            f'{e(w["what"])} (above)</a>' for w in s["waits"])
        steps.append(
            f'<tr class="step {e(st)}"><td class="mark" title="{e(STEP_STATE_WORDS.get(st, st))}">'
            f'{e(PAGE_MARKS.get(st, "·"))}<span class="sr"> ({e(STEP_STATE_WORDS.get(st, st))})'
            f'</span></td><td class="lbl">{e(s["label"])}</td><td>{_step_text(s)}{waits}</td>'
            f'<td class="muted">{e(s.get("by") or "")}</td></tr>')
    rounds = guide.rounds_line(f)
    folds.append(_fold(
        "Path to an answer",
        f'<p class="muted small">{_pools_text(f)} · finding {id_html(f)}'
        ' · the map, as <code>ascender map --case</code> shows it</p>'
        + (f'<p class="muted small">{e(rounds)}</p>' if rounds else '')
        + '<table class="path"><thead><tr><th></th><th>Step</th><th>What</th><th>By</th></tr>'
        f'</thead><tbody>{"".join(steps)}</tbody></table>', "path"))
    return '<div class="folds">' + "".join(folds) + "</div>"


def lead_table(f: Mapping[str, Any]) -> str:
    """The four short lines (issue #110): what happened, why, what to do,
    how sure; then what it affects."""
    facts = "".join(f"<tr><th>{k}</th><td>{v}</td></tr>"
                    for k, v in _lead_rows(f.get("plain") or {}))
    return f'<table class="ledger facts lead"><tbody>{facts}</tbody></table>'


def full_id(f: Mapping[str, Any]) -> str:
    """The finding's full ID, as text you can select, with a Copy button
    (the button needs the page's script; the ID does not; issue #148)."""
    sid = f'<span class="sid">{e(f["short_id"])}</span> ' if f.get("short_id") else ""
    return (f'<div class="full-id small"><span class="muted">Full ID</span> {sid}'
            f'<div class="copy-wrap"><pre class="text cid">{e(f["case_id"])}</pre>'
            '<button type="button" class="copy">Copy</button></div></div>')


def finding_map_section(ctx: Ctx, f: Mapping[str, Any], *,
                        items: Mapping[str, Mapping[str, Any]], digest: Optional[str],
                        back: str = "finding") -> str:
    """A finding's map, for the top of its page (findings guide design,
    owner 2026-11-25, "Finding page" and "One finding"; issues #110 and
    #148). The question first: what waits on you (a go's card and its
    one-click form, or the short answer form, each with Ascender's
    suggestion and why it asks you; a hand-off's write-up), what comes next
    and the finding's other buttons. Then the four short lines: what
    happened, why, what to do, how sure (from Ascender's notes, shown as
    written), and the full ID with a Copy button. Then everything else in
    folds: what was ruled out, what is not known, the full answer, what was
    found, the notes, worth, leads, the goal and the path. Nothing is
    removed."""
    title = finding_title(f)
    short = (f.get("plain") or {}).get("title")
    full = (f'<p class="muted full-title">{e(f["title"])}</p>'
            if short and short != f["title"] else "")
    return (f'<div class="card finding-map" id="map">'
            f'<div class="title-row"><h1>{e(title)}</h1>'
            f'<span class="fstate {e(f["state"])}">{e(STATE_TAG.get(f["state"], f["state"]))}'
            f'</span></div>{full}{_id_line(f)}'
            + _next_step(ctx, f, items, digest, back=back)
            + lead_table(f) + full_id(f) + _finding_folds(f) + "</div>")


def _id_line(f: Mapping[str, Any]) -> str:
    """The line under a finding's title (issue #148, "IDs and titles"):
    "F-33 · oak · first seen Dec 10 · Paused by a change"."""
    parts = [_sid(f)]
    if f.get("pool_id"):
        parts.append(e(f["pool_id"]))
    days = sorted(str(d) for d in ((f.get("found") or {}).get("days") or []))
    if days:
        parts.append("first seen " + e(_short_day(days[0])))
    if f.get("state"):
        parts.append(e(lists.NAMES.get(f["state"], f["state"])))
    return f'<p class="muted id-line">{" · ".join(parts)}</p>'


# --------------------------------------------------------------------------- #
# 5. To do and Findings: one list at a time (issue #148, part 3)
# --------------------------------------------------------------------------- #
#
# Owner rules this changes on purpose (issue #148): "Your findings and All
# findings are one page" (2026-12-02) and "The inbox has its own page"
# (2026-12-02). Now "To do" (`/`) holds only what needs you, and "Findings"
# (`/findings`) every finding by state, with the handled items; `/inbox`
# sends you to To do. Both pages show the list names and counts on the left
# and only the chosen list on the right. Lists, the side list, Previous and
# Next are plain links: they work with no script. A list is named in the
# link by its key (ascender.ui.lists.KEYS), nothing else.

#: What To do says when nothing needs you.
NOTHING_TO_DO = "Nothing needs you now."
#: What a list says when it has emptied since you opened it.
LIST_EMPTY = "Nothing is left in “{name}”."


def _sid(f: Mapping[str, Any]) -> str:
    """The short ID, or the long ID until the tick numbers the finding."""
    if f.get("short_id"):
        return f'<span class="sid">{e(f["short_id"])}</span>'
    return f'<span class="cid">{e(f["case_id"])}</span>'


def _finding_words(f: Mapping[str, Any]) -> str:
    """The short ID, the title (the short one; the full one on hover) and
    the pool."""
    pool = f' <span class="muted">· {e(f.get("pool_id"))}</span>' if f.get("pool_id") else ""
    title = finding_title(f)
    hover = f' title="{e(f["title"])}"' if f.get("title") and f["title"] not in title else ""
    return f'{_sid(f)} <span class="r-title"{hover}>{e(title)}</span>{pool}'


def _no_finding(pool: Any) -> str:
    where = ("the whole cluster" if not pool or pool == "_cluster" else f"pool {pool}")
    return f'<span class="muted">Not tied to a finding · {e(where)}</span>'


def _question(ref: Mapping[str, Any]) -> str:
    """An open item's question, in a few words (the map's "what")."""
    what = _cap(str(ref.get("what") or ref.get("title") or ref["item_id"]))
    if ref.get("batch") == guide.FACT_BATCH and ref.get("fact"):
        what += f" ({ref['fact']})"
    return what


def _row(row: Mapping[str, Any], key: Optional[str], *, here: bool = False,
         steps: bool = False, rid: str = "", tick: str = "", more: str = "") -> str:
    """One row of a list: the question and the finding (To do), the finding
    (Findings), or the item and what came of it (Handled); a short note on
    the right. `here` marks your place; `steps` adds where the finding is
    on its path. `tick` (HTML) goes before the row's link, `more` (HTML)
    under the finding (the routine approvals' ticks and suggestions)."""
    f = row.get("finding")
    if row["type"] == "finding":
        top = _finding_words(f)
        sub = (where_it_is(f) if steps else
               f'<span class="muted">{e(STATE_TAG.get(f["state"], f["state"]))}</span>')
    elif row.get("item") is not None:
        i = row["item"]
        top = e((i.get("plain") or {}).get("few") or i["title"])
        sub = _finding_words(f) if f else _no_finding(i.get("pool_id"))
    elif row.get("batch"):
        top = e(_cap(guide.batch_what(len(row["batch"]))))
        sub = (_no_finding(None) + '<br><span class="muted">'
               + e(", ".join(str(w.get("fact") or w["item_id"]) for w in row["batch"]))
               + "</span>")
    else:
        ref = row["ref"]
        go = '<span class="go-tag">GO</span> ' if ref.get("need") == "go" else ""
        top = go + e(_question(ref))
        sub = _finding_words(f) if f else _no_finding(ref.get("pool_id"))
    note = row.get("note")
    if note is None and row.get("item") is not None:
        h = row["item"].get("handled") or {}
        note = (f"Handled {_short_day(h.get('at'))}" + (f" by {h['by']}" if h.get("by") else "")
                if h else None)
    side = f'<span class="r-note small">{e(note)}</span>' if note else ""
    here = here or (bool(rid) and any(w["item_id"] == rid for w in row.get("batch") or ()))
    cur = ' aria-current="true"' if here else ""
    cls = "row" + (" here" if here else "") + (" tick-row" if tick else "")
    return (f'<li class="{cls}">{tick}<a href="{e(lists.row_link(row, key))}"'
            f'{cur}><span class="r-main"><span class="r-q">{top}</span>'
            f'<span class="r-f small">{sub}</span>{more}</span>{side}</a></li>')


def _rows(rows: Sequence[Mapping[str, Any]], key: Optional[str], *, here: str = "",
          steps: bool = False, cls: str = "rows") -> str:
    return (f'<ol class="{cls}">'
            + "".join(_row(r, key, here=r["id"] == here, steps=steps, rid=here)
                      for r in rows)
            + "</ol>")


def _side_lists(groups: Sequence[tuple[str, Sequence[str]]],
                ls: Mapping[str, Sequence[Any]], current: Optional[str]) -> str:
    """The list names and their counts, by group. An empty list is not
    shown (the chosen one is, so you see it emptied); a group with none
    shown is left out. The groups are never merged."""
    out = []
    for name, keys in groups:
        shown = [k for k in keys if ls.get(k) or k == current]
        if not shown:
            continue
        li = "".join(
            f'<li><a href="{e(lists.list_link(k))}"'
            + (' class="on" aria-current="page"' if k == current else "")
            + f'>{e(lists.NAMES[k])}<span class="sr">, </span>'
            f'<span class="count">{len(ls.get(k) or [])}</span></a></li>'
            for k in shown)
        out.append(f'<div class="side-group"><h2 class="side-head">{e(name)}</h2>'
                   f'<ul class="side-lists">{li}</ul></div>')
    return f'<nav class="side" aria-label="Lists">{"".join(out)}</nav>'


def recorded_line(i: Optional[Mapping[str, Any]]) -> str:
    """The line after Confirm (issue #148): what was recorded, on which
    item and finding, and what came of it."""
    if not i:
        return ""
    choice = next((ln.split(":", 1)[1].strip() for ln in str(i.get("answer") or "").splitlines()
                   if ln.startswith("choice:")), None)
    what = (i.get("plain") or {}).get("few") or i.get("title") or i["item_id"]
    fid = i.get("finding_short_id") or i.get("case_id")
    result = (i.get("handled") or {}).get("result")
    text = ("Recorded: " + (f"“{choice}” on " if choice else "your answer on ") + f"“{what}”"
            + (f" ({fid})" if fid else "") + "."
            + (f" {_cap(str(result).rstrip('.'))}." if result else ""))
    return f'<div class="note safe recorded">{e(text)}</div>'


def _top_notes(msg: Optional[str], done: Optional[Mapping[str, Any]]) -> str:
    return (f'<div class="note safe">{e(msg)}</div>' if msg else "") + recorded_line(done)


def todo_page(ctx: Ctx, view: Mapping[str, Any], key: Optional[str] = None, *,
              msg: Optional[str] = None, done: Optional[Mapping[str, Any]] = None,
              today: Optional[str] = None) -> str:
    """To do (`/`; issue #148): only what needs you. On the left, the list
    names with their counts, grouped under "Questions" and "Quick ones";
    on the right, only the chosen list (else the first that has a row).
    A row is the question and the finding; its note is only a cost, or
    that something is held up. No grand total. The hand-offs keep their
    checklist (issue #110); the routine approvals are ticked, with one
    button, "Approve all" (issue #148, part 4)."""
    import datetime as dt
    today = today or dt.date.today().isoformat()
    doc, ls = view["map"], view["lists"]
    parts = [_top_notes(msg, done), '<h1>To do</h1>',
             f'<p class="muted small">Latest data: {e(doc.get("latest_data") or "no tick yet")}.'
             ' Every finding, also those that need nothing from you, is under '
             '<a href="/findings">Findings</a>.</p>',
             _pickup_line((view.get("handled") or {}).values(), today, link=True)]
    for p in doc.get("problems") or []:
        parts.append(f'<div class="note warn">Problem: {e(p)}</div>')
    chosen = key if key in lists.TODO_KEYS else None
    if chosen and not ls[chosen]:
        parts.append(f'<div class="note safe">{e(LIST_EMPTY.format(name=lists.NAMES[chosen]))}'
                     '</div>')
    chosen = chosen if chosen and ls[chosen] else lists.first_shown(ls, lists.TODO_KEYS)
    if chosen is None:
        parts.append(f'<p class="nothing">{e(NOTHING_TO_DO)}</p>')
        return page(ctx, "To do", "\n".join(x for x in parts if x), active="todo")
    rows = ls[chosen]
    if chosen == "handoffs":
        off = [r for r in rows if r["finding"] is None]
        pane = (_handoff_line(doc) + _handoffs(ctx, doc, view.get("handoff_digests") or {})
                + (_rows(off, chosen) if off else ""))
    elif chosen == "routine":
        pane = _routine_form(ctx, rows, view.get("routine_digests") or {})
    else:
        pane = _rows(rows, chosen)
    parts.append(
        '<div class="lists">' + _side_lists(lists.TODO_GROUPS, ls, chosen)
        + f'<section class="list-pane" aria-labelledby="list-head"><h2 id="list-head">'
        f'{e(lists.NAMES[chosen])} <span class="count">{len(rows)}</span></h2>{pane}'
        '</section></div>')
    return page(ctx, "To do", "\n".join(x for x in parts if x), active="todo")


def _pickup_line(handled: Iterable[Optional[Mapping[str, Any]]], today: str, *,
                 link: bool = False) -> str:
    """How many cluster changes Ascender picked up by itself this week
    (from each item's handled record), with a link to the Handled list."""
    n = sum(1 for h in handled if h and h.get("by") == PICKUP_BY
            and (_days_since(h.get("at"), today) or 0) <= 7)
    if not n:
        return ""
    text = (f"Ascender handled {n} cluster change{'s' if n != 1 else ''} by itself this "
            "week, without asking you")
    if link:
        return (f'<p class="muted small"><a href="{e(lists.list_link(lists.HANDLED))}">'
                f'{e(text)} (see Handled)</a></p>')
    return f'<p class="muted small">{e(text)}.</p>'


def findings_page(ctx: Ctx, view: Mapping[str, Any], key: Optional[str] = None, *,
                  msg: Optional[str] = None, done: Optional[Mapping[str, Any]] = None,
                  today: Optional[str] = None) -> str:
    """Findings (`/findings`; issue #148): every finding, by state (the 11
    of guide.STATES), grouped "Needs you" and "Nothing for you to do"; and
    the handled items, the history /inbox showed. Only the chosen list on
    the right. Then the form to ask a question."""
    import datetime as dt
    today = today or dt.date.today().isoformat()
    doc, ls = view["map"], view["lists"]
    parts = [_top_notes(msg, done), '<h1>Findings</h1>']
    for p in doc.get("problems") or []:
        parts.append(f'<div class="note warn">Problem: {e(p)}</div>')
    chosen = key if key in lists.FINDING_KEYS else None
    if chosen and not ls[chosen]:
        parts.append(f'<div class="note safe">{e(LIST_EMPTY.format(name=lists.NAMES[chosen]))}'
                     '</div>')
    chosen = chosen if chosen and ls[chosen] else lists.first_shown(ls, lists.FINDING_KEYS)
    if chosen is None:
        parts.append('<p class="nothing">No findings yet. The daily tick turns flags into '
                     'findings; they show here.</p>')
    else:
        rows = ls[chosen]
        extra = (_pickup_line((i.get("handled") for i in view.get("items") or []), today)
                 if chosen == lists.HANDLED else "")
        parts.append(
            '<div class="lists">' + _side_lists(lists.FINDING_GROUPS, ls, chosen)
            + f'<section class="list-pane" aria-labelledby="list-head"><h2 id="list-head">'
            f'{e(lists.NAMES[chosen])} <span class="count">{len(rows)}</span></h2>{extra}'
            + _rows(rows, chosen, steps=chosen != lists.HANDLED) + '</section></div>')
        if chosen != lists.HANDLED:
            parts.append('<p class="muted small">Where it is: a box per step, '
                         '<span class="steps"><i class="done"></i></span>done '
                         '<span class="steps"><i class="now"></i></span>now '
                         '<span class="steps"><i class="todo"></i></span>to do '
                         '<span class="steps"><i class="maybe"></i></span>maybe '
                         '<span class="steps"><i class="skipped"></i></span>skipped.</p>')
    parts.append(_ask_form(ctx, view["pools"], view["pool_goals"]))
    return page(ctx, "Findings", "\n".join(x for x in parts if x), active="findings")


def _move_bar(side: Mapping[str, Any], rid: str) -> str:
    """Back to the list, Previous, "3 of 8", Next: plain links."""
    key, rows = side["key"], side["rows"]
    i, prev, nxt = lists.place(rows, rid)
    if i is None:
        where = '<span class="muted">Not in this list any more</span>'
        nxt = rows[0] if rows else None
    else:
        where = f'<span class="pos">{i + 1} of {len(rows)}</span>'
    off = '<span class="pg off">{}</span>'
    p = (f'<a class="pg" rel="prev" href="{e(lists.row_link(prev, key))}">‹ Previous</a>'
         if prev else off.format("‹ Previous"))
    n = (f'<a class="pg" rel="next" href="{e(lists.row_link(nxt, key))}">Next ›</a>'
         if nxt else off.format("Next ›"))
    return (f'<nav class="move" aria-label="Move through the list"><a class="to-list" '
            f'href="{e(lists.list_link(key))}">{e(lists.NAMES[key])}</a>{p}{where}{n}</nav>')


def _with_side(side: Optional[Mapping[str, Any]], rid: str, body: str) -> str:
    """A finding's or an item's page with the list it came from on the left,
    your place marked. The page comes first in the HTML, so the keyboard
    and a phone reach the question before the list (the CSS puts the list
    on the left at desktop width)."""
    if not side:
        return body
    key = side["key"]
    left = (f'<nav class="side side-rows" aria-label="{e(lists.NAMES[key])}">'
            f'<h2 class="side-head"><a href="{e(lists.list_link(key))}">'
            f'{e(lists.NAMES[key])}</a> <span class="count">{len(side["rows"])}</span></h2>'
            + _rows(side["rows"], key, here=rid, cls="rows compact") + "</nav>")
    return (_move_bar(side, rid) + '<div class="lists with-page">'
            f'<section class="list-pane">{body}</section>{left}</div>')


def _back_for(side: Optional[Mapping[str, Any]], ref: Optional[Mapping[str, Any]]) -> str:
    """An item page's answer goes back to the To do list it came from, else
    to the item's own list (actions.BACK)."""
    key = (side or {}).get("key")
    if key in lists.TODO_KEYS:
        return str(key)
    own = (ref or {}).get("list")
    return str(own) if own in lists.TODO_KEYS else "inbox"


def item_page(ctx: Ctx, v: Mapping[str, Any], *, side: Optional[Mapping[str, Any]] = None,
              msg: Optional[str] = None, done: Optional[Mapping[str, Any]] = None) -> str:
    """One item's page (issue #148): the question first, with Ascender's
    suggestion and the choices; then the finding's parts: what happened,
    why, why it asks you, the full ID with a Copy button, and the folds. An
    item with no finding gets the same page without the finding's parts.
    The list it came from stays on the left, with Previous and Next."""
    i, ref, f = v["item"], v.get("ref"), v.get("finding")
    iid = i["item_id"]
    p = i.get("plain") or (ref or {}).get("plain") or {}
    cid = i.get("case_id") if f else None
    back = _back_for(side, ref)
    if f:
        crumb = (f'For <a href="{e(lists.finding_page(f["case_id"]))}">'
                 f'{e(finding_title(f))}</a> {id_html(f)} · {_pools_text(f)}')
    else:
        crumb = _no_finding(i.get("pool_id"))
    out = [_top_notes(msg, done),
           f'<div class="card item-page {e(i["state"])}"><p class="crumb small">{crumb}</p>'
           f'<h1>{e(p.get("few") or (_question(ref) if ref else i["title"]))}</h1>'
           f'<p class="muted small">{_tag(i["state"], i["state"])} {_tag(i["kind"])} '
           f'opened {e(_short_day(i.get("opened_at")))} · {e(iid)}</p>',
           plain_item(p, finding=cid)]
    if i["state"] == "open":
        card = (ref or {}).get("card")
        b = next((x for x in (f or {}).get("buttons") or [] if x.get("item_id") == iid), None)
        if card:
            out.append(go_card(card))
        elif (ref or {}).get("best_guess"):
            out.append(_guess(ref))
        elif p.get("suggest"):
            out.append(f'<p class="guess small"><span class="rec">{e(p["suggest"])}</span></p>')
        r = (ref or {}).get("routine")
        if r and r.get("why"):
            out.append(f'<p class="routine muted small">{e(r["why"])}</p>')
        if i.get("is_go"):
            out.append('<p class="muted small">A go is one click, then Confirm: no code to '
                       'type here.</p>')
        if card and b is not None and b["do"] == "go":
            out.append(_go_form(ctx, b, i, back))
            if i.get("answerable") and len(i.get("choice_words") or []) > 1:
                out.append(answer_form(i, ctx.token, back=back, summary="Or another answer",
                                       open_=False))
        elif i.get("answerable"):
            out.append(answer_form(i, ctx.token, back=back, summary="Your answer"))
        else:
            out.append('<p class="muted">This kind is answered with the command the question '
                       'names, in chat.</p>')
    else:
        out.append(_answer_done(i))
    out.append("</div>")
    if f:
        out.append(f'<div class="card finding-parts"><h2>The finding: '
                   f'<a href="{e(lists.finding_page(f["case_id"]))}">{e(finding_title(f))}'
                   f'</a></h2>' + lead_table(f) + full_id(f) + _finding_folds(f) + "</div>")
    out.append(_batch_note(side, iid))
    out.append(_full_text(i) + (_other_ways(i) if i["state"] == "open" else ""))
    body = "".join(x for x in out if x)
    return page(ctx, p.get("few") or i["title"], _with_side(side, iid, body),
                active="todo" if (side or {}).get("key") != lists.HANDLED else "findings")


def _batch_note(side: Optional[Mapping[str, Any]], iid: str) -> str:
    """For a fact that waits with others as one card: each of them, each
    answered on its own page."""
    if not side:
        return ""
    row = next((r for r in side["rows"] if any(w["item_id"] == iid
                                               for w in r.get("batch") or ())), None)
    if row is None:
        return ""
    li = "".join(
        f'<li>{e(w.get("fact") or w["item_id"])}' + (" (this one)" if w["item_id"] == iid else
        f' <a href="{e(lists.item_page(w["item_id"], side["key"]))}">open it</a>') + "</li>"
        for w in row["batch"])
    return (f'<div class="card"><p>{e(_cap(guide.batch_what(len(row["batch"]))))}: they wait '
            f'together; answer each on its own page.</p><ul>{li}</ul></div>')


def find_page(ctx: Ctx, q: str, res: Mapping[str, Any]) -> str:
    """The search box's answer when no one finding is named: the findings
    whose name, short ID, full ID or pool hold every word."""
    head = (f'<h1>Find</h1><form class="find big" method="get" action="/find" role="search">'
            f'<label>Find a finding <input type="search" name="q" value="{e(q)}"></label> '
            '<button type="submit">Find</button></form>')
    if res.get("none"):
        body = f'<p class="muted">{e(_cap(str(res["none"])))}.</p>'
    elif not res.get("rows"):
        body = (f'<p class="muted">No finding matches “{e(q)}”.</p>' if q else
                '<p class="muted">Type a name, a short ID such as F-33, or a full ID.</p>')
    else:
        rows = [{"type": "finding", "id": f["case_id"], "ref": None, "item": None,
                 "finding": f, "note": None} for f in res["rows"]]
        body = (_rows(rows, None, steps=True)
                + (f'<p class="muted small">And {res["more"]} more: add a word.</p>'
                   if res.get("more") else ""))
    return page(ctx, "Find", head + body, active="findings")


# --------------------------------------------------------------------------- #
# The goals and rules page
# --------------------------------------------------------------------------- #

#: Each state in words, for the key and the tags.
STATE_WORDS = {"on": "runs, and is judged with these alert levels",
               "off": "a metric it needs is missing, so it is not run",
               "blind": "the metric is there but cannot be trusted, so it is not judged",
               "not set up": "this pool has no entry for it, so it checks nothing"}
_STATE_CLASS = {"on": "st-on", "off": "st-off", "blind": "st-blind", "not set up": "st-none"}
#: A rule's result on the day shown (data.OUTCOMES), in words, worst first.
OUTCOME_WORDS = {"crit": "critical", "warn": "warn", "error": "could not work it out",
                 "info": "info", "ok": "OK", "no data": "no data",
                 "no result": "no result that day", "not judged": "not judged"}
_OUTCOME_ORDER = {o: i for i, o in enumerate(OUTCOME_WORDS)}
#: The colour class of each result: the dot, the number and the tag.
_OUTCOME_CLASS = {"crit": "o-crit", "warn": "o-warn", "error": "o-error", "info": "o-ok",
                  "ok": "o-ok", "no data": "o-none", "no result": "o-none",
                  "not judged": "o-none"}
_GOAL_CLASS = {"met": "o-ok", "missed": "o-crit"}
#: verdicts.json's value_fmt when the rule has no single number, in words.
_NO_NUMBER = {"see sub_verdicts": "several numbers (open the rule)",
              "could not compute": "could not work it out",
              "not collected": "not collected", "reply not recorded": "not recorded that day",
              "not evaluated": "not run"}
BAR_W, BAR_H, BAR_PAD = 180, 16, 6


def _short(x: float, unit: Optional[str] = None) -> str:
    a = abs(x)
    if a >= 1000:
        s = f"{x:,.0f}"
    elif a >= 100:
        s = f"{x:.0f}"
    elif a >= 10:
        s = f"{x:.1f}"
    elif a >= 1:
        s = f"{x:.2f}".rstrip("0").rstrip(".")
    else:
        s = f"{x:.3g}"
    return s + {"percent": "%", "factor": "x"}.get(unit or "", "")


def _zone(x: float, th: Mapping[str, float]) -> str:
    if x > th.get("crit_above", float("inf")) or x < th.get("crit_below", float("-inf")):
        return "crit"
    if x > th.get("warn_above", float("inf")) or x < th.get("warn_below", float("-inf")):
        return "warn"
    return "ok"


def _bar(value: Optional[float], th: Mapping[str, float], *, dot: str, label: str,
         normal: Optional[float] = None, unit: Optional[str] = None,
         width: int = BAR_W) -> str:
    """A bar with its OK, warn and critical zones, a dot at the value and a
    tick at normal. An SVG, so no inline style (the page's CSP forbids it).
    No bar when there are no levels, or when OK is a single point (warn
    above 0, say): the words say it better."""
    if value is None or not th:
        return ""
    cuts = sorted(set(th.values()))
    pts = [value, *cuts] + ([normal] if normal is not None else [])
    lo, hi = min(0.0, *pts), max(pts)
    if unit == "ratio" and lo >= 0 and hi <= 1:
        hi = 1.0
    else:
        hi = hi + (hi - lo) * 0.15
    if hi <= lo:
        hi = lo + 1.0
    edges = [lo, *(c for c in cuts if lo < c < hi), hi]
    segs = [(a, b, _zone((a + b) / 2, th)) for a, b in zip(edges, edges[1:]) if b > a]
    if not any(z == "ok" for _a, _b, z in segs):
        return ""

    def x(v: float) -> float:
        return BAR_PAD + (v - lo) / (hi - lo) * (width - 2 * BAR_PAD)
    out = [f'<rect class="z-{z}" x="{x(a):.1f}" y="5" width="{x(b) - x(a):.1f}" height="6"/>'
           for a, b, z in segs]
    if normal is not None:
        out.append(f'<line class="normal" x1="{x(normal):.1f}" x2="{x(normal):.1f}" '
                   f'y1="1" y2="15"/>')
    out.append(f'<circle class="dot {e(dot)}" cx="{x(value):.1f}" cy="8" r="5"/>')
    return (f'<svg class="bar" viewBox="0 0 {width} {BAR_H}" width="{width}" height="{BAR_H}" '
            f'role="img" aria-label="{e(label)}"><title>{e(label)}</title>{"".join(out)}</svg>')


def _state_tag(cell: Mapping[str, Any]) -> str:
    st = cell["state"]
    tag = _tag(st, _STATE_CLASS.get(st, ""))
    if cell.get("problem"):
        tag += ' <span class="flag" title="' + e(cell["problem"]) + '">⚠</span>'
    return tag


def _value_text(d: Mapping[str, Any]) -> str:
    fmt = str(d.get("value_fmt") or "")
    if d.get("value") is None:
        return _NO_NUMBER.get(fmt, fmt or "no number")
    return fmt or _short(d["value"], d.get("unit"))


def _result_cell(cell: Mapping[str, Any], *, watch: Optional[str] = None) -> str:
    """The day's number, its result and the bar, for one pool."""
    o, d = cell["outcome"], cell.get("day")
    cls = _OUTCOME_CLASS[o]
    if o == "not judged":
        head = _state_tag(cell)
        if d is not None and d.get("value") is not None:
            head += (f' <span class="muted small" title="an older setup ran it">'
                     f'(it read {e(_value_text(d))})</span>')
        return head
    if d is None:
        return f'<span class="muted">{e(OUTCOME_WORDS[o])}</span>'
    word = "" if o == "ok" or _value_text(d) == OUTCOME_WORDS[o] else \
        f' <span class="tag {cls}">{e(OUTCOME_WORDS[o])}</span>'
    if watch:
        word += " " + _tag("watch only", "st-watch")
    tip = d.get("error") or d.get("explain") or ""
    label = f"{_value_text(d)}: {OUTCOME_WORDS[o]}"
    if d.get("judged_with"):
        label += " (" + ", ".join(d["judged_with"]) + ")"
    if d.get("baseline") is not None:
        label += f"; normal {_short(d['baseline'], d.get('unit'))}"
    bar = _bar(d.get("value"), d.get("thresholds") or {}, dot=cls, label=label,
               normal=d.get("baseline"), unit=d.get("unit"))
    return (f'<div class="result"><span class="res {cls}" title="{e(tip)}">'
            f'{e(_value_text(d))}</span>{word}</div>{bar}')


def _levels_cell(cell: Mapping[str, Any]) -> str:
    if cell.get("problem"):
        return f'<span class="warn-text">{e(cell["problem"])}</span>'
    if cell["state"] != "on":
        return '<span class="muted">-</span>'
    if not cell["levels"]:
        out = '<span class="muted">no alert levels: it only reports a number</span>'
    else:
        out = "<br>".join(e(x) for x in cell["levels"])
    d = cell.get("day") or {}
    if d and d.get("thresholds", {}) != cell.get("edges", {}):
        out += ('<br><span class="muted small">that day it was judged with: '
                + e(", ".join(d["judged_with"])) + "</span>")
    return out


def _normal_cell(cell: Mapping[str, Any]) -> str:
    d = cell.get("day") or {}
    if cell["outcome"] == "not judged" or d.get("baseline") is None:
        return '<span class="muted">-</span>'
    out = e(_short(d["baseline"], d.get("unit")))
    if d.get("drift_pct") is not None and d.get("value") is not None:
        cls = "warn-text" if d.get("drift_exceeded") else "muted"
        out += f' <span class="{cls} small">({d["drift_pct"]:+.0f}%)</span>'
    if d.get("baseline_early"):
        out += ' <span class="muted small">early</span>'
    since = f' title="normal as learned on {e(d["baseline_date"])}"' if d.get("baseline_date") \
        else ""
    if d.get("baseline_early"):
        since = (since[:-1] + f', {e(d["baseline_early"])}"' if since
                 else f' title="early: {e(d["baseline_early"])}"')
    return f"<span{since}>{out}</span>"


def _rule_more(r: Mapping[str, Any], cell: Optional[Mapping[str, Any]]) -> str:
    rows = []
    if r.get("measures"):
        rows.append(("What it checks", e(r["measures"])))
    rows += [("Rule ID", f'<code>{e(r["id"])}</code>'),
             ("Rule file", e(r["file"]) + (" (an approved cluster rule)" if r["cluster_rule"]
                                           else " (the rule pack)"))]
    if r.get("serves"):
        rows.append(("Serves", e(", ".join(r["serves"]))))
    if cell is not None:
        d = cell.get("day") or {}
        if d.get("explain") or d.get("error"):
            rows.append(("What it said", e(d.get("error") or d.get("explain"))))
        if cell.get("why"):
            rows.append(("Why this state", e(cell["why"])))
        if cell.get("source"):
            rows.append(("Levels came from", e(cell["source"])))
        if cell.get("note"):
            rows.append(("Note on the levels", e(cell["note"])))
    body = "".join(f"<tr><th>{k}</th><td>{v}</td></tr>" for k, v in rows)
    return f'<table class="ledger rule-more">{body}</table>'


def _rule_name(r: Mapping[str, Any], cell: Optional[Mapping[str, Any]] = None,
               *, watch: Optional[str] = None) -> str:
    marks = ""
    if r.get("cluster_rule"):
        marks += " " + _tag("your cluster's rule", "st-on")
    if r.get("also"):
        marks += "".join(" " + _tag(f"also {k}", "") for k in r["also"])
    more = _rule_more(r, cell)
    if watch:
        more += f'<p class="muted">Watch only here: its flags open no finding. {e(watch)}</p>'
    return (f'<details class="rule"><summary><b>{e(r["title"])}</b>{marks}<br>'
            f'<span class="cid">{e(r["id"])}</span></summary>{more}</details>')


def _pool_tabs(pools: Sequence[str], shown: str) -> str:
    tabs = [("all", "All pools")] + [(p, p) for p in pools]
    active = ' class="active"'
    return '<nav class="tabs">' + "".join(
        f'<a{active if key == shown else ""} '
        f'href="/rules?{e(urlencode({"pool": key}))}">{e(name)}</a>' for key, name in tabs) + "</nav>"


def _count_words(c: Mapping[str, int], total: int) -> str:
    if c.get("not set up", 0) == total:
        return "not set up: no rule runs for it"
    return " · ".join(f"{c[k]} {k}" for k in ("on", "off", "blind", "not set up") if c.get(k))


def _outcome_words(c: Mapping[str, int]) -> str:
    """"1 critical · 2 warn · 9 OK", worst first, as coloured tags."""
    return " ".join(f'<span class="tag {_OUTCOME_CLASS[o]}">{c[o]} {e(OUTCOME_WORDS[o])}</span>'
                    for o in OUTCOME_WORDS if c.get(o))


# ---- the evidence line ---------------------------------------------------- #

EV_PAD_TOP, EV_PAD_BOTTOM, EV_PAD_LEFT, EV_PAD_RIGHT = 5, 3, 2, 4
#: Room for each line's name at its end, when a chart has several lines.
EV_NAME_W = 40
#: The y scale runs up to at most this many times the target.
EV_CAP = 5.0


def _ev_top(ev: Mapping[str, Any]) -> float:
    """The y scale's top: the greater of 2 x target and the highest value,
    capped at 5 x target; with no target, the highest of what is drawn."""
    vals = [p["value"] for ln in ev.get("lines") or [] for p in ln["points"]
            if p.get("value") is not None]
    for k in ("baseline",):
        if ev.get(k):
            vals.append(ev[k]["value"])
    if ev.get("band"):
        vals.append(ev["band"]["high"])
    hi = max(vals, default=0.0)
    t = (ev.get("target") or {}).get("value")
    if t is not None and t > 0:
        return min(max(2 * t, hi), EV_CAP * t)
    return hi * 1.1 if hi > 0 else 1.0


def _evidence_line(ev: Optional[Mapping[str, Any]], width: int = 180, height: int = 36) -> str:
    """A small, faint line of what a check judged (ascender/evidence.py):
    busy spans shaded behind, the band pale, the target dashed, the baseline
    dotted, each line broken at every gap (never joined across one, never a
    zero), missed or outside points marked by shape, a point above the
    scale on the top edge with an up-mark. Each window has an invisible
    rectangle whose <title> is its words, so hover shows them with no
    script. CSS classes only, no style attribute (the page's CSP)."""
    if not ev:
        return ""
    cap = f'<div class="ev-cap">{e(ev.get("caption") or "")}</div>' if ev.get("caption") else ""
    lines = [ln for ln in ev.get("lines") or [] if ln.get("points")]
    if not lines and not ev.get("busy"):
        return f'<div class="evline">{cap}</div>' if cap else ""
    t0, t1 = ev["span"]
    if t1 <= t0:
        t1 = t0 + 1.0
    names = len(lines) > 1
    pr = EV_PAD_RIGHT + (EV_NAME_W if names else 0)
    plot_w = max(10.0, width - EV_PAD_LEFT - pr)
    plot_h = max(6.0, height - EV_PAD_TOP - EV_PAD_BOTTOM)
    top = _ev_top(ev)

    def x(t: float) -> float:
        return EV_PAD_LEFT + (min(max(t, t0), t1) - t0) / (t1 - t0) * plot_w

    def y(v: float) -> float:
        return EV_PAD_TOP + (1 - min(max(v, 0.0), top) / top) * plot_h
    bottom = EV_PAD_TOP + plot_h
    out = [f'<line class="ev-axis" x1="{EV_PAD_LEFT}" x2="{EV_PAD_LEFT + plot_w:.1f}" '
           f'y1="{bottom:.1f}" y2="{bottom:.1f}"/>']
    for b in ev.get("busy") or []:
        a, z = x(b["start"]), x(b["end"])
        out.append(f'<rect class="ev-busy" x="{a:.1f}" y="{EV_PAD_TOP}" '
                   f'width="{max(z - a, 0.5):.1f}" height="{plot_h:.1f}"/>')
    band = ev.get("band")
    if band:
        hi, lo = y(band["high"]), y(band["low"])
        out.append(f'<rect class="ev-band" x="{EV_PAD_LEFT}" y="{hi:.1f}" width="{plot_w:.1f}" '
                   f'height="{max(lo - hi, 0.5):.1f}"/>')
    base = ev.get("baseline")
    if base and base["value"] <= top:
        yb = y(base["value"])
        out.append(f'<line class="ev-base" x1="{EV_PAD_LEFT}" x2="{EV_PAD_LEFT + plot_w:.1f}" '
                   f'y1="{yb:.1f}" y2="{yb:.1f}"/>')
    tg = ev.get("target")
    if tg and tg["value"] <= top:
        yt = y(tg["value"])
        out.append(f'<line class="ev-target" x1="{EV_PAD_LEFT}" x2="{EV_PAD_LEFT + plot_w:.1f}" '
                   f'y1="{yt:.1f}" y2="{yt:.1f}"/>')
    hover: dict[tuple[float, float], list[str]] = {}
    for ln in lines:
        segs: list[list[tuple[float, float]]] = []
        last_end: Optional[float] = None
        end_at: Optional[tuple[float, float]] = None
        for p in ln["points"]:
            words = f'{ln["name"]}: {p["words"]}' if names else p["words"]
            hover.setdefault((p["start"], p["end"]), []).append(words)
            v = p.get("value")
            if v is None:
                last_end = None                  # a gap: the line breaks here
                continue
            cx, cy = x((p["start"] + p["end"]) / 2), y(v)
            if last_end is None or p["start"] > last_end + 1e-6 or not segs:
                segs.append([])                  # after a gap, or a space between windows
            segs[-1].append((cx, cy))
            last_end = p["end"]
            end_at = (cx, cy)
            if v > top:
                out.append(f'<polygon class="ev-up" points="{cx - 3:.1f},{EV_PAD_TOP + 3:.1f} '
                           f'{cx + 3:.1f},{EV_PAD_TOP + 3:.1f} {cx:.1f},{EV_PAD_TOP - 2:.1f}"/>')
            if p.get("state") in ("missed", "outside"):
                out.append(f'<polygon class="ev-miss" points="{cx:.1f},{cy - 3:.1f} '
                           f'{cx + 3:.1f},{cy:.1f} {cx:.1f},{cy + 3:.1f} {cx - 3:.1f},{cy:.1f}"/>')
        for s in segs:
            if len(s) == 1:
                out.append(f'<circle class="ev-dot" cx="{s[0][0]:.1f}" cy="{s[0][1]:.1f}" r="1.6"/>')
            else:
                pts = " ".join(f"{a:.1f},{b:.1f}" for a, b in s)
                out.append(f'<polyline class="ev-line" points="{pts}"/>')
        if names and end_at:
            out.append(f'<text class="ev-name" x="{EV_PAD_LEFT + plot_w + 3:.1f}" '
                       f'y="{end_at[1] + 3:.1f}">{e(ln["name"])}</text>')
    for m in ev.get("marks") or []:
        xm = x(m["at"])
        out.append(f'<g class="ev-mark"><line x1="{xm:.1f}" x2="{xm:.1f}" y1="{bottom - 4:.1f}" '
                   f'y2="{bottom + 2:.1f}"/><title>{e(m.get("words"))}</title></g>')
    for (a, z), words in sorted(hover.items()):
        xa, xz = x(a), x(z)
        out.append(f'<rect class="ev-hit" x="{xa:.1f}" y="0" width="{max(xz - xa, 1.0):.1f}" '
                   f'height="{height}"><title>{e(chr(10).join(words))}</title></rect>')
    label = ev.get("caption") or ev.get("title") or ""
    return (f'<div class="evline"><svg class="ev" viewBox="0 0 {width} {height}" width="{width}" '
            f'height="{height}" role="img" aria-label="{e(label)}"><title>{e(ev.get("title"))}'
            f'</title>{"".join(out)}</svg>{cap}</div>')


# ---- the goals panel ------------------------------------------------------ #

def _budget_cell(b: Optional[Mapping[str, Any]],
                 evidence: Optional[Mapping[str, Any]] = None) -> str:
    """Each tier's budget bar and, under it, that tier's SLO line for the
    day (`evidence`: tier -> record, from ascender/evidence.py)."""
    if b is None:
        return '<span class="muted">not checked that day</span>'
    if b.get("why"):
        return f'<span class="muted small">not known: {e(b["why"])}</span>'
    hours = "hours" if b.get("window") == "1h" else f'{e(b.get("window"))} windows'
    lines = []
    evidence = evidence or {}
    for t in b["tiers"]:
        name = "pool" if t["tier"] == "all" else f'tier {t["tier"]}'
        ev = _evidence_line(evidence.get(t["tier"]))
        if t["used"] is None:
            lines.append(f'<div class="small"><b>{e(name)}</b> '
                         f'<span class="muted">not known: {e(t["why"])}</span></div>{ev}')
            continue
        cls = "o-crit" if t["over"] else "o-ok"
        missed = (f' · <span class="warn-text">{t["missed"]} of {t["windows"]} {hours} '
                  'missed</span>') if t.get("missed") else ""
        bar = _bar(t["used"], {"crit_above": 1.0}, dot=cls, width=90,
                   label=f"{name}: {t['used']:.0%} of the budget used")
        lines.append(f'<div class="budget"><span class="small"><b>{e(name)}</b> '
                     f'<span class="res {cls}">{t["used"]:.0%}</span> used'
                     + (' <span class="tag o-crit">over</span>' if t["over"] else "")
                     + f'{missed}</span>{bar}</div>{ev}')
    return "".join(lines) or '<span class="muted">no tier</span>'


def _goal_value(g: Mapping[str, Any]) -> str:
    cls = _GOAL_CLASS.get(g["result"], "o-none")
    if g["value"] is None:
        why = f': {g["why"]}' if g.get("why") else ""
        return f'<span class="tag o-none">{e(g["result"])}</span> <span class="muted small">' \
               f'{e(why.lstrip(": "))}</span>'
    th = ({"crit_above": g["target_num"]} if g["op"] in ("<", "<=") else
          {"crit_below": g["target_num"]} if g["op"] in (">", ">=") else {})
    bar = _bar(g["value"], th, dot=cls,
               label=f'{g["value_text"]} against {g["target"]}: {g["result"]}')
    word = "" if g["result"] == "met" else f' <span class="tag {cls}">{e(g["result"])}</span>'
    return (f'<div class="result"><span class="res {cls}">{e(g["value_text"])}</span>'
            f'{word}</div>{bar}')


#: A busy window set's name on the page (ascender/busy.py).
_BUSY_SET_WORDS = {"pressure": "Busy", "peak": "Busiest hour"}


def _busy_cell(sets: Optional[Sequence[Mapping[str, Any]]]) -> str:
    """The goal on the day's busy periods: "Busy: missed 6.8 s · 42 min",
    "Busy: none today", "Busy: not known (why)"."""
    if not sets:
        return '<span class="muted small">not checked on busy periods</span>'
    lines = []
    for b in sets:
        name = _BUSY_SET_WORDS.get(str(b.get("set")), str(b.get("set")))
        res = str(b.get("result"))
        if res == "none":
            body = '<span class="muted">none today</span>'
        elif res == "not known":
            why = f' <span class="muted small">({e(b["why"])})</span>' if b.get("why") else ""
            body = f'<span class="tag o-none">not known</span>{why}'
        else:
            cls = _GOAL_CLASS.get(res, "o-none")
            fig = e(b.get("value_text") or "")
            mins = (f' · {b["minutes"]:g} min' if isinstance(b.get("minutes"), (int, float))
                    and b.get("set") != "peak" else "")
            worst = (f' <span class="muted small">worst {e(b["worst"])}</span>'
                     if res == "missed" and b.get("worst") else "")
            most = (' <span class="muted small">busy most of the day</span>'
                    if b.get("most_of_day") else "")
            body = f'<span class="tag {cls}">{e(res)}</span> {fig}{mins}{worst}{most}'
        lines.append(f'<div class="small"><b>{e(name)}:</b> {body}</div>')
    return "".join(lines)


def _goal_cells(g: Mapping[str, Any]) -> str:
    pr = e(g["priority"]) if g.get("priority") is not None else ""
    return (f'<td class="num">{pr}</td>'
            f'<td><b>{e(g["id"])}</b><br><span class="muted small">{e(g["what"] or "")}</span></td>'
            f'<td>{_goal_value(g)}</td><td>{e(g["target"])}</td>'
            f'<td>{_busy_cell(g.get("busy"))}</td>'
            f'<td>{_budget_cell(g["budget"], g.get("evidence"))}</td>')


#: The busy strip's size: one day, left to right.
STRIP_W, STRIP_H = 360, 14


def _busy_strip(pool: str, s: Optional[Mapping[str, Any]]) -> str:
    """A thin 24-hour strip of the pool's busy windows on the day shown:
    busy (pressure) and the busiest hour (peak), each named in words too."""
    if not s:
        return ""
    res = s.get("result")
    if res in ("not known", None) and not s.get("pressure"):
        why = f": {s['why']}" if s.get("why") else ""
        return (f'<p class="small busy-line"><b>{e(pool)}</b> busy periods on {e(s["day"])} '
                f'not known{e(why)}</p>')
    rects, words = [], []
    for name, cls in (("pressure", "busy-p"), ("peak", "busy-k")):
        for w in s.get(name) or []:
            x = w["from"] * STRIP_W
            width = max(1.0, (w["to"] - w["from"]) * STRIP_W)
            y, h = (0, STRIP_H) if name == "pressure" else (STRIP_H - 4, 4)
            rects.append(f'<rect class="{cls}" x="{x:.1f}" y="{y}" width="{width:.1f}" '
                         f'height="{h}"><title>{e(_BUSY_SET_WORDS[name])} '
                         f'{e(w["text"])}</title></rect>')
        if s.get(name):
            words.append(f'{_BUSY_SET_WORDS[name].lower()}: '
                         + ", ".join(w["text"].replace(" UTC", "") for w in s[name]))
    ticks = "".join(f'<line class="busy-t" x1="{STRIP_W * h / 24:.1f}" y1="0" '
                    f'x2="{STRIP_W * h / 24:.1f}" y2="{STRIP_H}"/>' for h in (6, 12, 18))
    label = (f"{pool} busy periods on {s['day']}: " + ("; ".join(words) if words
                                                         else "none"))
    svg = (f'<svg class="busy-strip" viewBox="0 0 {STRIP_W} {STRIP_H}" width="{STRIP_W}" '
           f'height="{STRIP_H}" role="img" aria-label="{e(label)}">'
           f'<rect class="busy-day" x="0" y="0" width="{STRIP_W}" height="{STRIP_H}"/>'
           f'{ticks}{"".join(rects)}</svg>')
    text = ("; ".join(words) + " UTC") if words else "no busy period"
    return (f'<div class="busy-line small"><b>{e(pool)}</b> {e(s["day"])} {svg} '
            f'<span class="muted">{e(text)}</span></div>')


def _goals_panel(v: Mapping[str, Any], shown: str) -> str:
    pools = list(v["pools"]) if shown == "all" else [shown]
    goals = v.get("goals") or {}
    days = sorted({goals[p]["day"] for p in pools if goals.get(p, {}).get("day")})
    when = f' <span class="muted">· {e(", ".join(days))}</span>' if days else ""
    status = v.get("goals_status")
    head = [f'<h2>Goals{when}</h2>',
            '<p class="muted small">What you want from each pool, in <code>objective.yaml</code>'
            + (f' (still a {e(status)})' if status and status != "confirmed" else "")
            + '. A goal is checked on the whole day, and per hour against an error budget '
            'over the last days. '
            + ('A goal over its budget opens a finding.' if v.get("slo_on") else
               'The budget check is watch only: being over opens no finding until you turn it '
               'on (<code>turned_on: [slo]</code> in <code>rules/watch-only.yaml</code>).')
            + '</p>']
    rows = []
    pool_col = shown == "all"
    for p in pools:
        g = goals.get(p) or {"rows": []}
        first = f'<td>{e(p)}</td>' if pool_col else ""
        if not g["rows"]:
            rows.append(f'<tr>{first}<td colspan="6" class="muted">No goals in objective.yaml '
                        'for this pool.</td></tr>')
            continue
        for i, row in enumerate(g["rows"]):
            cell = (f'<td>{e(p) if i == 0 else ""}</td>' if pool_col else "")
            rows.append(f"<tr>{cell}{_goal_cells(row)}</tr>")
    th = ("<th>Pool</th>" if pool_col else "") + \
        ("<th>#</th><th>Goal</th><th>That day</th><th>Target</th><th>Busy periods</th>"
         "<th>Error budget</th>")
    strips = "".join(_busy_strip(p, (goals.get(p) or {}).get("busy")) for p in pools)
    if strips:
        strips = ('<p class="muted small">Busy periods: when the pool was under pressure '
                  '(saturated, or requests waited for capacity), and its busiest hour of '
                  'requests. A goal is also checked on those minutes alone.</p>' + strips)
    return "".join(head) + (f'<table class="cases goals"><thead><tr>{th}</tr></thead>'
                            f'<tbody>{"".join(rows)}</tbody></table>') + strips


# ---- the SLO check and the traffic shape: a card each, per pool ---------- #

#: The shape alert's chips: what it tracks, in words, and the numbers behind each.
SHAPE_CHIPS = (
    ("request rate", ("request_rate_mean",)),
    ("busiest hour", ("request_rate_peak", "peak_to_mean")),
    ("prompt size", ("prompt_tokens_p50", "prompt_tokens_p95")),
    ("answer size", ("answer_tokens_p50", "answer_tokens_p95")),
    ("tier mix", ("tier_mix",)),
    ("model mix", ("model_mix",)),
    ("API-type mix", ("api_mix",)),
    ("cached share", ("cached_share",)),
    ("new tier or model", ("new_tier", "new_model")),
)
#: A status pill: (class, icon, words). The icon and the words carry it, never colour alone.
_PILL = {"ok": ("o-ok", "✓"), "warn": ("o-warn", "!"), "crit": ("o-crit", "✕"),
         "none": ("o-none", "–")}


def _pill(kind: str, words: str) -> str:
    cls, icon = _PILL[kind]
    return (f'<span class="pill {cls}"><span class="pill-icon" aria-hidden="true">{icon}</span>'
            f'{e(words)}</span>')


def _figure(value: Any, label: str, kind: str = "") -> str:
    cls = f" {_PILL[kind][0]}" if kind else ""
    return (f'<div class="fig"><div class="fig-v{cls}">{e(value)}</div>'
            f'<div class="fig-l">{e(label)}</div></div>')


def _finding_links(fs: Sequence[Mapping[str, Any]]) -> str:
    if not fs:
        return ""
    items = "".join(f'<li><a href="{e(case_link(f["id"]))}">{e(with_measured(f["title"], f))}</a>'
                    + (f' <span class="muted small">{id_html(f)}</span>'
                       if f.get("case_id") else "")
                    + ("" if f["open"] else ' <span class="tag o-none">done</span>') + "</li>"
                    for f in fs)
    return f'<ul class="wfind"><li class="muted small">Finding{"s" if len(fs) > 1 else ""}</li>{items}</ul>'


def _tier_words(goal: str, tier: str) -> str:
    return goal if tier == "all" else f"{goal}, tier {tier}"


def _mode(on: bool, source: str) -> str:
    if on:
        return _tag("opens findings", "o-ok")
    return (_tag("watch only", "st-watch") + f' <span class="muted">turn on with '
            f'<code>turned_on: [{e(source)}]</code> in <code>rules/watch-only.yaml</code></span>')


def _card(kind: str, icon: str, title: str, pill: str, body: str, foot: str) -> str:
    return (f'<section class="wcard {_PILL[kind][0]}"><div class="wcard-head">'
            f'<h3><span class="wcard-icon" aria-hidden="true">{icon}</span>{e(title)}</h3>{pill}'
            f'</div><div class="wcard-body">{body}</div><div class="wfoot">{foot}</div></section>')


def _slo_card(s: Mapping[str, Any]) -> str:
    title = "SLO check"
    if not s.get("listed") or not s.get("goals"):
        why = ("No goals in objective.yaml, so nothing to check by the hour." if not s.get("listed")
               else "No stored day has an hourly result for this pool yet; the next tick "
                    "checks it.")
        return _card("none", "⏱", title, _pill("none", "not checked"),
                     f'<p class="muted small">{e(why)}</p>',
                     _mode(bool(s.get("on")), "slo") if s.get("listed") else "")
    missed = sum(m["hours"] for m in s["missed"])
    over = len(s["over"])
    kind = "crit" if over else "warn" if missed else "ok"
    words = (f"{over} over budget" if over else
             f"{missed} hour{'s' if missed != 1 else ''} missed" if missed else "On track")
    figs = ('<div class="figs">'
            + _figure(missed, "hours missed", "warn" if missed else "")
            + _figure(over, "budgets spent", "crit" if over else "")
            + _figure(s["goals"], "goals tracked") + "</div>")
    rows = []
    for o in s["over"]:
        bar = _bar(o["used"], {"crit_above": 1.0}, dot="o-crit", width=110,
                   label=f"{_tier_words(o['goal'], o['tier'])}: {o['used']:.0%} of the budget used")
        rows.append(f'<li class="budget"><span><b>{e(_tier_words(o["goal"], o["tier"]))}</b> '
                    f'<span class="res o-crit">{o["used"]:.0%}</span> of the budget used</span>'
                    f'{bar}</li>')
    for m in s["missed"]:
        rows.append(f'<li><b>{e(_tier_words(m["goal"], m["tier"]))}</b> '
                    f'<span class="warn-text">{m["hours"]} hour{"s" if m["hours"] != 1 else ""} '
                    'missed</span></li>')
    if s.get("not_known"):
        k = s["not_known"]
        rows.append(f'<li class="muted">{k} budget{"s are" if k > 1 else " is"} not known yet</li>')
    body = figs + (f'<ul class="wlist">{"".join(rows)}</ul>' if rows else "")         + _finding_links(s["findings"])
    win = s.get("window") or "1h"
    how = ("hour by hour" if win == "1h" else f"in {e(win)} windows")         + f" · {e(s.get('budget_days'))}-day budget"         + (f" · per tier: {', '.join(e(x) for x in s['per_tier'])}" if s.get("per_tier") else "")
    daily = (f" · once a day only: {', '.join(e(x) for x in s['daily_only'])}"
             if s.get("daily_only") else "")
    foot = (f'<span>Checked {e(s["day"])} · {how}{daily}</span>'
            + _mode(bool(s.get("on")), "slo"))
    return _card(kind, "⏱", title, _pill(kind, words), body, foot)


def _ev_item(x: Mapping[str, Any], **size: int) -> str:
    return (f'<div class="evitem"><div class="small"><b>{e(x["label"])}</b></div>'
            f'{_evidence_line(x["record"], **size)}</div>')


def _shape_lines(s: Mapping[str, Any]) -> str:
    """The request rate, and every number with a band or a change, each as a
    line; the rest in a closed "All numbers" list."""
    ev = s.get("evidence") or []
    shown = [x for x in ev if x.get("show")]
    rest = [x for x in ev if not x.get("show")]
    out = "".join(_ev_item(x) for x in shown)
    if rest:
        out += (f'<details class="evmore"><summary class="small">All numbers ({len(rest)})'
                f'</summary>{"".join(_ev_item(x) for x in rest)}</details>')
    return f'<div class="evlist">{out}</div>' if out else ""


def _shape_card(s: Mapping[str, Any]) -> str:
    title = "Traffic shape"
    if not s.get("day"):
        return _card("none", "≋", title, _pill("none", "not checked"),
                     '<p class="muted small">Not checked on any stored day yet; the next tick '
                     'checks it.</p>', _mode(bool(s.get("on")), "shape"))
    if s.get("why"):
        return _card("none", "≋", title, _pill("none", "cannot be read"),
                     f'<p class="muted small">{e(s["day"])}: {e(s["why"])}</p>',
                     f'<span>Checked {e(s["day"])}</span>' + _mode(bool(s.get("on")), "shape"))
    n = len(s["changes"])
    kind = "warn" if n else "ok"
    compared = 7 - int(s.get("missing_days") or 0)
    figs = ('<div class="figs">'
            + _figure(n, "numbers changed", "warn" if n else "")
            + _figure(f"{compared} of 7", "days compared", "" if compared == 7 else "warn")
            + _figure(s.get("bands") or 0, "bands set", "" if s.get("bands") else "none")
            + "</div>")
    changed = {c["dimension"]: c for c in s["changes"]}
    chips = []
    for words, dims in SHAPE_CHIPS:
        hit = [changed[d] for d in dims if d in changed]
        parts = sorted({c["part"] for c in hit if c["part"] != "all"})
        label = words + (f" ({', '.join(parts)})" if parts else "")
        chips.append(f'<span class="chip{" changed" if hit else ""}"'
                     f' title="{e("changed" if hit else "tracked, no change")}">'
                     + ("! " if hit else "") + f"{e(label)}</span>")
    body = (figs + f'<div class="chips">{"".join(chips)}</div>' + _shape_lines(s)
            + _finding_links(s["findings"]))
    note = ("" if s.get("bands") else
            '<span class="muted">No bands set yet (<code>shape.yaml</code>): only a new tier '
            'or model can raise a flag.</span>')
    foot = f'<span>Checked {e(s["day"])} · against the 7 days before</span>' + note         + _mode(bool(s.get("on")), "shape")
    return _card(kind, "≋", title, _pill(kind, f"{n} changed" if n else "No change"), body, foot)


TIER_STATES = {"squeezed": ("changed", "squeezed"), "unprotected": ("changed", "over its target"),
               "ok": ("", "held up"), "not judged": ("muted", "not judged")}
TIER_TITLES = {"not judged": "not judged: the lowest tier is only compared with, or too few "
                             "requests at a busy level"}


def _tier_card(s: Mapping[str, Any]) -> str:
    title = "Priority tiers"
    mode = _mode(bool(s.get("on")), "tiers")
    if not s.get("day"):
        return _card("none", "⇅", title, _pill("none", "not checked"),
                     '<p class="muted small">Not checked on any stored day yet; the next tick '
                     'checks it.</p>', mode)
    fc = f' · {e(s["flow_control"])}' if s.get("flow_control") else ""
    if s.get("why"):
        return _card("none", "⇅", title, _pill("none", "not known"),
                     f'<p class="muted small">{e(s["day"])}: {e(s["why"])}</p>',
                     f'<span>Checked {e(s["day"])}{fc}</span>' + mode)
    n = len(s["flags"])
    kind = "warn" if n else "ok"
    figs = ('<div class="figs">'
            + _figure(n, "tier flags", "warn" if n else "")
            + _figure(s.get("moments") or 0, "busy moments")
            + _figure(f'{s.get("busy_minutes") or 0:g} min', "busy time") + "</div>")
    chips = []
    for t in s.get("tiers") or []:
        cls, words = TIER_STATES.get(t["state"], ("", t["state"]))
        mark = "! " if cls == "changed" else ""
        tip = TIER_TITLES.get(t["state"], words)
        chips.append(f'<span class="chip{" " + cls if cls else ""}" title="{e(tip)}">'
                     f'{mark}tier {e(t["tier"])}: {e(words)}</span>')
    rows = "".join(f"<li>{e(f['text'])}</li>" for f in s["flags"])
    chart = "".join(_evidence_line(r, width=300, height=56) for r in s.get("evidence") or [])
    body = (figs + (f'<div class="chips">{"".join(chips)}</div>' if chips else "")
            + (f'<div class="evlist">{chart}</div>' if chart else "")
            + (f'<ul class="wlist">{rows}</ul>' if rows else "") + _finding_links(s["findings"]))
    edges = ", ".join(f"{x:g}" for x in s.get("edges") or [])
    foot = (f'<span>Checked {e(s["day"])}' + (f" · levels at {e(edges)}" if edges else "")
            + f"{fc}</span>" + mode)
    return _card(kind, "⇅", title, _pill(kind, f"{n} flagged" if n else "Tiers held up"),
                 body, foot)


STRIP_W, STRIP_H = 220, 30


def _stall_strip(strip: Optional[Mapping[str, Any]], label: str) -> str:
    """One faint strip per event: requests running as a line, tokens as bars,
    steps with no metrics shaded. A receipt, not a dashboard. An SVG with
    classes only (the page's CSP forbids inline style). Its own drawing, not
    _evidence_line: it is a line and bars on two scales, per 30 s step."""
    if not strip or not strip.get("running"):
        return ""
    run = list(strip["running"])
    tok = list(strip.get("tokens") or [None] * len(run))
    n = len(run)
    w = STRIP_W / n
    top_r = max([v for v in run if v is not None] or [0]) or 1.0
    top_t = max([v for v in tok if v is not None] or [0]) or 1.0
    out = []
    for i in range(n):
        x = i * w
        if run[i] is None:
            out.append(f'<rect class="gap" x="{x:.1f}" y="0" width="{w:.1f}" height="{STRIP_H}"/>')
        if tok[i]:
            h = (STRIP_H - 4) * tok[i] / top_t
            out.append(f'<rect class="tok" x="{x:.1f}" y="{STRIP_H - h:.1f}" '
                       f'width="{max(w - 0.4, 0.4):.1f}" height="{h:.1f}"/>')
    pts: list[str] = []
    line: list[str] = []
    for i, v in enumerate(run):
        if v is None:
            if len(pts) > 1:
                line.append(" ".join(pts))
            pts = []
            continue
        pts.append(f"{i * w + w / 2:.1f},{STRIP_H - 2 - (STRIP_H - 6) * v / top_r:.1f}")
    if len(pts) > 1:
        line.append(" ".join(pts))
    out += [f'<polyline class="run" points="{p}"/>' for p in line]
    return (f'<svg class="strip" viewBox="0 0 {STRIP_W} {STRIP_H}" width="{STRIP_W}" '
            f'height="{STRIP_H}" role="img" aria-label="{e(label)}"><title>{e(label)}</title>'
            + "".join(out) + "</svg>")


def _stall_card(s: Mapping[str, Any]) -> str:
    title = "Stalls"
    mode = _mode(bool(s.get("on")), "stalls")
    if not s.get("day"):
        return _card("none", "⏸", title, _pill("none", "not checked"),
                     '<p class="muted small">Not checked on any stored day yet; the next tick '
                     'checks it.</p>', mode)
    if s.get("why"):
        return _card("none", "⏸", title, _pill("none", "not known"),
                     f'<p class="muted small">{e(s["day"])}: {e(s["why"])}</p>',
                     f'<span>Checked {e(s["day"])}</span>' + mode)
    c = s.get("counts") or {}
    stalled, restarted = c.get("stall", 0), c.get("restart", 0)
    flagged = sum(1 for x in s.get("events") or [] if x.get("flag"))
    kind = "crit" if stalled else "warn" if restarted else "ok"
    figs = ('<div class="figs">'
            + _figure(stalled, "stalls", "crit" if stalled else "")
            + _figure(restarted, "restarts", "warn" if restarted else "")
            + _figure(c.get("single sign", 0), "single signs") + "</div>")
    rows = []
    for x in s.get("events") or []:
        label = (f"{x.get('pod') or 'the router'}: requests running (line), tokens (bars), "
                 "no metrics (shaded)")
        tag = ("" if x.get("flag") or x["kind"] == "single sign" else
               ' <span class="muted">(no flag)</span>')
        cls = ' class="muted"' if x["kind"] == "single sign" else ""
        rows.append(f"<li{cls}>{e(x['text'])}{tag}{_stall_strip(x.get('strip'), label)}</li>")
    body = (figs + f'<p class="muted small">{e(s.get("words") or "")}</p>'
            + (f'<ul class="wlist">{"".join(rows)}</ul>' if rows else "")
            + _finding_links(s.get("findings") or []))
    words = (f"{flagged} flagged" if flagged else "No stall" if not rows else "Single signs only")
    foot = f'<span>Checked {e(s["day"])} · 30 s steps</span>' + mode
    return _card(kind, "⏸", title, _pill(kind, words), body, foot)


ROUTER_VERDICTS = {"clean": ("", "clean"), "rough": ("changed", "rough"),
                   "not known": ("muted", "not known")}


def _router_lanes(ev: Optional[Mapping[str, Any]]) -> str:
    """The router lanes across the day (ascender/ui/data.py `_router_lanes`),
    a lane per router, with a tick at each takeover."""
    return _evidence_line(ev, width=300, height=16 + 10 * len((ev or {}).get("lines") or []))


def _router_card(s: Mapping[str, Any]) -> str:
    title = "Routers"
    mode = _mode(bool(s.get("on")), "routers")
    if not s.get("day"):
        return _card("none", "⇄", title, _pill("none", "not checked"),
                     '<p class="muted small">Not checked on any stored day yet; the next tick '
                     'checks it.</p>', mode)
    if s.get("why"):
        return _card("none", "⇄", title, _pill("none", "not known"),
                     f'<p class="muted small">{e(s["day"])}: {e(s["why"])}</p>',
                     f'<span>Checked {e(s["day"])}</span>' + mode)
    sm = s.get("summary") or {}
    rough = int(sm.get("rough") or 0)
    flags = len(s.get("day_flags") or [])
    nk = int(sm.get("not_known") or 0)
    kind = "warn" if rough or flags else "none" if nk else "ok"
    figs = ('<div class="figs">'
            + _figure(sm.get("takeovers") or 0, "takeovers")
            + _figure(rough, "rough", "warn" if rough else "")
            + _figure(sm.get("not_known") or 0, "not known")
            + _figure(len(s.get("standby") or []), "waiting") + "</div>")
    rows = []
    for t in s.get("takeovers") or []:
        cls, words = ROUTER_VERDICTS.get(t.get("verdict"), ("", str(t.get("verdict"))))
        mark = "! " if cls == "changed" else ""
        rows.append(f'<li><span class="chip{" " + cls if cls else ""}">{mark}{e(words)}</span> '
                    f'{e(t.get("text"))}</li>')
    for f in s.get("day_flags") or []:
        rows.append(f'<li><span class="chip changed">! {e(f["kind"])}</span> {e(f.get("why"))}'
                    + (f' <span class="muted">{e(f["suggest"])}</span>' if f.get("suggest")
                       else "") + "</li>")
    waiting = s.get("standby") or []
    stand = (f'<p class="muted small">Waiting to take over: {e(", ".join(waiting))}</p>'
             if waiting else '<p class="muted small">No router waits to take over.</p>')
    note = f'<p class="muted small">{e(s["note"])}</p>' if s.get("note") else ""
    body = (figs + _router_lanes(s.get("lanes"))
            + (f'<ul class="wlist">{"".join(rows)}</ul>' if rows else
               '<p class="muted small">No takeover that day.</p>')
            + stand + note + _finding_links(s.get("findings") or []))
    foot = (f'<span>Checked {e(s["day"])} · mode {e(s.get("mode") or "not known")}</span>'
            + mode)
    words = (f"{rough} rough" if rough else f"{flags} flagged" if flags else
             f"{nk} not known" if nk else
             "Takeovers clean" if sm.get("takeovers") else "No takeover")
    return _card(kind, "⇄", title, _pill(kind, words), body, foot)


def _watching_panel(v: Mapping[str, Any], shown: str) -> str:
    w = v.get("watching") or {}
    pools = list(v["pools"]) if shown == "all" else [shown]
    blocks = []
    for p in pools:
        st = w.get(p)
        if not st:
            continue
        name = f'<h3 class="wpool">{e(p)}</h3>' if shown == "all" else ""
        blocks.append(f'{name}<div class="wgrid">{_slo_card(st["slo"])}'
                      f'{_shape_card(st["shape"])}'
                      + (_tier_card(st["tiers"]) if "tiers" in st else "")
                      + (_stall_card(st["stalls"]) if "stalls" in st else "")
                      + (_router_card(st["routers"]) if "routers" in st else "") + "</div>")
    if not blocks:
        return ""
    return ('<h2>Also watched every day</h2><p class="muted small">Beside the goals: each hour '
            'against its target and an error budget, the traffic against its normal, '
            'each priority tier at busy moments, each vLLM server that hung, and each router '
            'takeover. Details with '
            '<code>ascender goals --day D</code>, <code>ascender shape check --day D</code>, '
            '<code>ascender tiers check --day D</code>, '
            '<code>ascender stalls show --day D</code> and '
            '<code>ascender routers show</code>; the lines with '
            '<code>ascender evidence --day D --pool P</code>.</p>' + "".join(blocks))


# ---- the rules ------------------------------------------------------------ #

def _rank(r: Mapping[str, Any], pools: Sequence[str]) -> tuple[int, str]:
    return (min((_OUTCOME_ORDER[r["fits"][p]["outcome"]] for p in pools), default=0),
            r["title"].lower())


def _days_note(v: Mapping[str, Any], pools: Sequence[str]) -> str:
    info = v.get("pool_info") or {}
    days = {p: info.get(p, {}).get("day") for p in pools}
    shown = sorted({d for d in days.values() if d})
    if not shown:
        return '<p class="muted">No stored day has rule results for this yet.</p>'
    out = f'Numbers from {e(", ".join(shown))}, the newest day with results'
    newest = v.get("newest_day")
    if newest and newest > shown[-1]:
        out += f'. {e(newest)} is stored, but its rules have not run yet'
    return f'<p class="muted small">{out}. Hover a number to see what the rule said.</p>'


def _rules_all(v: Mapping[str, Any]) -> list[str]:
    pools = list(v["pools"])
    head = "".join(f"<th>{e(p)}</th>" for p in pools)
    parts = []
    for g in v["groups"]:
        body = []
        for r in sorted(g["rules"], key=lambda r: _rank(r, pools)):
            cells = []
            for p in pools:
                c = r["fits"][p]
                o, d = c["outcome"], c.get("day")
                if o == "not judged":
                    txt = _state_tag(c)
                elif d is None:
                    txt = f'<span class="muted small">{e(OUTCOME_WORDS[o])}</span>'
                else:
                    cls = _OUTCOME_CLASS[o]
                    txt = (f'<span class="res {cls}" title="{e(d.get("error") or d.get("explain") or "")}">'
                           f'{e(_value_text(d))}</span>'
                           + ("" if o == "ok" or _value_text(d) == OUTCOME_WORDS[o] else
                              f' <span class="tag {cls}">{e(OUTCOME_WORDS[o])}</span>'))
                if p in r["watch_only"]:
                    txt += " " + _tag("watch only", "st-watch")
                cells.append(f"<td>{txt}</td>")
            body.append(f'<tr><td>{_rule_name(r)}</td>{"".join(cells)}</tr>')
        parts.append(f'<h3 class="group">{e(g["words"])} <span class="muted small">{e(g["hint"])} · '
                     f'{len(g["rules"])}</span></h3>'
                     f'<table class="cases rules"><thead><tr><th>Rule</th>{head}</tr></thead>'
                     f'<tbody>{"".join(body)}</tbody></table>')
    return parts


def _rules_pool(v: Mapping[str, Any], pool: str) -> list[str]:
    info = (v.get("pool_info") or {}).get(pool) or {}
    order = {k: i for i, k in enumerate(info.get("kinds") or [])}
    parts = []
    for g in sorted(v["groups"], key=lambda g: order.get(g["kind"], len(order))):
        counts: dict[str, int] = {}
        for r in g["rules"]:
            o = r["fits"][pool]["outcome"]
            counts[o] = counts.get(o, 0) + 1
        body = "".join(
            f'<tr><td>{_rule_name(r, r["fits"][pool], watch=r["watch_only"].get(pool))}</td>'
            f'<td>{_result_cell(r["fits"][pool], watch=r["watch_only"].get(pool))}</td>'
            f'<td>{_levels_cell(r["fits"][pool])}</td>'
            f'<td>{_normal_cell(r["fits"][pool])}</td></tr>'
            for r in sorted(g["rules"], key=lambda r: _rank(r, [pool])))
        parts.append(f'<h3 class="group">{e(g["words"])} <span class="muted small">{e(g["hint"])}</span> '
                     f'{_outcome_words(counts)}</h3>'
                     '<table class="cases rules"><thead><tr><th>Rule</th><th>That day</th>'
                     '<th>Alert levels</th><th>Normal</th></tr></thead>'
                     f'<tbody>{body}</tbody></table>')
    return parts


def rules_page(ctx: Ctx, v: Mapping[str, Any], pool: str = "") -> str:
    pools = list(v["pools"])
    shown = pool if pool in pools else "all"
    parts = ['<h1>Goals and rules</h1>',
             '<p class="muted"><b>Goals</b> are what you want from a pool, the way a user '
             'feels it: few, set by you, ranked. <b>Rules</b> are health checks that catch '
             'problems early, often before a goal is missed: many, each one serving a kind of '
             'goal, with alert levels per pool. A missed goal is the problem itself; a rule that '
             'fires is a clue, and opens a finding. This page only shows them. Click a rule to '
             f'see why it is set up that way. The rules\' setup lives in '
             f'<code>{e(v["fitted_file"])}</code>.</p>']
    for p in v["problems"]:
        parts.append(f'<div class="note warn"><p class="pre">{e(p)}</p></div>')
    own = (f', {v["cluster_rules"]} of them your cluster\'s own' if v["cluster_rules"] else "")
    counts = "".join(
        f'<span><a href="/rules?{e(urlencode({"pool": p}))}"><b>{e(p)}</b></a>: '
        f'{e(_count_words(v["counts"].get(p, {}), v["total"]))}</span>' for p in pools)
    parts.append(f'<div class="counts"><span><b>{v["total"]}</b> rules{e(own)}</span>'
                 f'{counts}</div>')
    parts.append(_pool_tabs(pools, shown))
    key = "".join(f"<li>{_tag(k, _STATE_CLASS[k])} {e(w)}</li>" for k, w in STATE_WORDS.items())
    parts.append('<details class="section"><summary>How to read the bars, and what on, off, '
                 'blind and not set up mean</summary><div class="inner">'
                 '<p>Each bar runs from green (OK) through amber (warn) to red (critical), with '
                 'the alert levels as the edges. The dot is the day\'s number; the thin line is '
                 'what is normal for the pool. A goal\'s bar has only green and red, split at '
                 'its target. A rule with no levels, or one that should simply be 0, has no bar. '
                 'Inside each group the worst results come first.</p>'
                 '<p>The small grey lines show what a check judged, window by window: the '
                 'dashed line is the target, the dotted line is normal or the calm level, a '
                 'pale band is the allowed range, grey shading marks busy times and a diamond '
                 'marks a miss. A break in a line is a window that could not be judged (too '
                 'few requests or no data), never a zero; hover a window for its numbers, or '
                 'print them with <code>ascender evidence --day D --pool P</code>.</p>'
                 f'<ul class="key">{key}</ul></div></details>')

    if shown != "all":
        info = (v["pool_info"] or {}).get(shown) or {}
        if info.get("problem"):
            parts.append(f'<div class="note warn"><p><b>{e(shown)} is not set up</b>, so no '
                         'rule runs for it.</p>'
                         f'<p class="pre muted">{e(info["problem"])}</p></div>')
        elif info.get("fitted_on"):
            parts.append(f'<p class="muted">Set up on {e(info["fitted_on"])}'
                         + (f' by {e(info["fitted_by"])}' if info.get("fitted_by") else "")
                         + '.</p>')
        if info.get("routers"):
            parts.append(f'<p class="muted small routers">{e(info["routers"])}</p>')
    parts.append(_goals_panel(v, shown))
    parts.append(_watching_panel(v, shown))
    show_pools = pools if shown == "all" else [shown]
    parts.append('<h2>Rules</h2>' + _days_note(v, show_pools))
    parts += _rules_all(v) if shown == "all" else _rules_pool(v, shown)
    return page(ctx, "Goals and rules", "\n".join(parts), active="rules")


# --------------------------------------------------------------------------- #
# The Standing rule tab and the Config tab (issue #33)
# --------------------------------------------------------------------------- #

#: Each step's mark on the Standing rule tab (standing_rule.step_marks),
#: with its tag class.
MARK_CLASS = {"covered": "st-on", "not covered": "st-off", "needs turning on again": "o-warn",
              "off": "st-off", "not known": "o-warn"}
SOURCE_PLACE = {"chat": "in chat", "ui": "on this page"}


def _problems(rows: Sequence[str]) -> str:
    return "".join(f'<div class="note warn"><p class="pre">{e(x)}</p></div>' for x in rows)


def _done_msg(msg: Optional[str]) -> str:
    return f'<div class="note safe">{e(msg)}</div>' if msg else ""


def _rule_forms(ctx: Ctx, v: Mapping[str, Any]) -> str:
    if v.get("version") is None:
        return ('<p class="muted">Turning the rule on or off waits until events.jsonl can be '
                'read (above).</p>')
    covered = {r["step"] for r in v["list"] if r["mark"] == "covered"}
    ticked = covered if v["on"] and covered else set(v["steps_all"])
    boxes = "".join(
        f'<label class="wide"><input type="checkbox" name="only" value="{e(r["step"])}"'
        f'{" checked" if r["step"] in ticked else ""}> {e(r["words"])}</label>'
        for r in v["list"])
    label = "Turn it on again with the ticked steps" if v["on"] else "Turn it on"
    out = [f'<details class="action"><summary>{e(label)}</summary>'
           f'<form method="post" action="/standing-rule/on">'
           + _hidden(ctx.token, step="preview", version=v["version"])
           + '<p class="small">Tick the steps Ascender may approve by itself. Leave one '
             'unticked and it keeps asking you.</p>'
           + boxes + _who_field()
           + '<button type="submit">Next: check it</button></form></details>']
    if v["on"]:
        out.append('<details class="action"><summary>Turn it off</summary>'
                   '<form method="post" action="/standing-rule/off">'
                   + _hidden(ctx.token, step="preview", version=v["version"])
                   + '<p class="small">Every step asks you again, as before the rule.</p>'
                   + _who_field() + '<button type="submit">Next: check it</button></form>'
                   '</details>')
    return '<div class="actions">' + "".join(out) + "</div>"


def _num_field(name: str, label: str, now: Any, *, whole: bool) -> str:
    """An empty number box (empty keeps what is there), with the value now
    as its hint, so a limit left alone is not written again."""
    step = "1" if whole else "any"
    hint = "not set" if now is None else "now " + (f"{now:g}" if isinstance(now, float)
                                                    else str(now))
    return (f'<label>{e(label)} <input type="number" name="{e(name)}" min="0" step="{step}" '
            f'placeholder="{e(hint)}"></label>')


def _limits_form(ctx: Ctx, v: Mapping[str, Any]) -> str:
    lim, loop = v["cost_limit"], v["loop_limits"]
    return ('<details class="action"><summary>Change the limits</summary>'
            '<form method="post" action="/standing-rule/limits">'
            + _hidden(ctx.token, step="preview", base=v["cluster_sha"])
            + '<p class="small">This drafts a change to cluster.yaml. Nothing changes until '
              'you give your go on its card in the inbox. Leave a box empty to keep what is '
              'there; a cost limit you give replaces the whole limit.</p>'
            + _num_field("cost_hours", "Cost limit: hours", lim.get("hours"), whole=False)
            + _num_field("cost_dollars", "dollars", lim.get("dollars"), whole=False)
            + '<label><input type="checkbox" name="clear_cost" value="1"> clear the cost limit '
              '(every simulator run asks you)</label>'
            + _num_field("loop_steps", "Loop: steps in a study", loop.get("steps"), whole=True)
            + _num_field("loop_captures", "captures for a finding", loop.get("captures"),
                         whole=True)
            + '<label class="wide">Why <input name="why" autocomplete="off" '
              'placeholder="optional"></label>'
            + _who_field() + '<button type="submit">Next: check it</button></form></details>')


def standing_rule_page(ctx: Ctx, v: Mapping[str, Any], *, msg: Optional[str] = None) -> str:
    """The Standing rule tab: is it on, each step of the list and whether
    the rule covers it, what always asks, the limits, and the buttons to
    turn it on or off and to draft new limits."""
    parts = ['<h1>Standing rule</h1>',
             '<p class="muted">The standing rule is your choice of which steps Ascender may '
             'approve by itself, also when nobody is there. It is off until you turn it on. '
             'Every approval it gives names the event that turned it on. The same from a '
             'terminal: <code>ascender standing-rule show</code>.</p>',
             _done_msg(msg), _problems(v["problems"])]
    if v["on"] is None:
        state = _tag("not known", "o-warn")
    else:
        state = _tag("on", "st-on") if v["on"] else _tag("off", "st-off")
    who = ""
    where = SOURCE_PLACE.get(str(v.get("turned_on_source"))) if v["on"] else None
    if where:
        if v.get("route") == "agent":
            where += (f", through the agent ({v.get('route_by')}), on your yes with its short "
                      "code")
        who = f'<p class="muted small">Turned on {e(where)}.</p>'
    parts.append(f'<div class="card"><h2>The rule is {state}</h2>'
                 f'<p>{e(_cap(v["why"]))}.</p>{who}</div>')

    rows = "".join(
        f'<tr><td>{_tag(r["mark"], MARK_CLASS.get(r["mark"], ""))}</td>'
        f'<td><code>{e(r["step"])}</code></td><td>{e(r["words"])}'
        f'<br><span class="muted small">{e(r["why"])}</span></td></tr>' for r in v["list"])
    parts.append('<h2>What Ascender may approve by itself</h2>'
                 '<table class="sr-steps"><thead><tr><th>Mark</th><th>Step</th>'
                 f'<th>What it is</th></tr></thead><tbody>{rows}</tbody></table>')
    parts.append(_rule_forms(ctx, v))

    asks = "".join(f"<li>{e(x)}</li>" for x in v["still_asks"])
    parts.append(f'<h2>Always asks you</h2><p class="muted small">Whatever the rule says.</p>'
                 f'<ul>{asks}</ul>')

    lim = v["cost_limit"]
    parts.append('<h2>Limits</h2><table class="ledger"><tbody>'
                 f'<tr><th>Cost limit for a simulator run</th><td>{e(v["cost_limit_text"])}'
                 + ("" if lim.get("set") else '<br><span class="muted small">With no limit, '
                    'every simulator run asks you.</span>')
                 + '</td></tr>'
                 f'<tr><th>Cheap loop limits</th><td>{e(v["loop_limits_text"])}</td></tr>'
                 '</tbody></table>'
                 '<p class="muted small">Both live in cluster.yaml under <code>guide:</code>. '
                 'The same from a terminal: <code>ascender cluster change draft --set-cost-limit '
                 'hours=H,dollars=D</code> (or <code>--clear-cost-limit</code>) and '
                 '<code>--set-loop-limits steps=N,captures=N</code>.</p>')
    for d in v["drafts"]:
        link = (f' <a href="{e(lists.item_page(d["item"]))}">Open its card</a>.'
                if d.get("item") else "")
        lines = "".join(f"<li>{e(x)}</li>" for x in d["lines"])
        parts.append(f'<div class="note"><p><b>Waits on your go:</b> cluster change '
                     f'<code>{e(d["name"])}</code> (short code <code>{e(d["code"])}</code>).'
                     f'{link}</p><ul>{lines}</ul></div>')
    parts.append(_limits_form(ctx, v))
    return page(ctx, "Standing rule", "\n".join(x for x in parts if x), active="standing-rule")


def _cfg(v: Any) -> str:
    if v is None or v == "" or v == [] or v == {}:
        return '<span class="muted">not set</span>'
    if isinstance(v, (list, tuple)):
        return e(", ".join(str(x) for x in v))
    if isinstance(v, Mapping):
        return e(", ".join(f"{k}: {x}" for k, x in v.items()))
    return e(v)


def _changed_by(cmd: str) -> str:
    return f'<p class="muted small">Changed by <code>{e(cmd)}</code>.</p>'


def _text_field(name: str, label: str, *, hint: str = "", wide: bool = False) -> str:
    cls = ' class="wide"' if wide else ""
    return (f'<label{cls}>{e(label)} <input name="{e(name)}" autocomplete="off" '
            f'placeholder="{e(hint)}"></label>')


def _choice(name: str, label: str, options: Sequence[tuple[str, str]], *,
            required: bool = False) -> str:
    opts = "".join(f'<option value="{e(v)}">{e(w)}</option>' for v, w in options)
    return (f'<label>{e(label)} <select name="{e(name)}"{" required" if required else ""}>'
            f'{opts}</select></label>')


def _why_field(*, required: bool = False) -> str:
    return ('<label class="wide">Why <input name="why" autocomplete="off" '
            + ('required placeholder="it goes in the file and the history"' if required
               else 'placeholder="optional"') + '></label>')


def _cluster_form(ctx: Ctx, v: Mapping[str, Any], summary: str, words: str, body: str) -> str:
    """One Config tab form that drafts a cluster.yaml change (POST
    /config/cluster). Each form sends only its own boxes."""
    return (f'<details class="action"><summary>{e(summary)}</summary>'
            '<form method="post" action="/config/cluster">'
            + _hidden(ctx.token, step="preview", base=v["cluster_sha"])
            + f'<p class="small">{e(words)} This drafts a change to cluster.yaml. Nothing '
              'changes until you give your go on its card in the inbox. Leave a box empty to '
              'keep what is there.</p>'
            + body + _why_field() + _who_field()
            + '<button type="submit">Next: check it</button></form></details>')


def _cluster_forms(ctx: Ctx, v: Mapping[str, Any]) -> str:
    c = v["cluster"]
    if c is None or not v.get("cluster_sha"):
        return ""
    pools = [(p["id"], p["id"]) for p in c["pools"]]
    modes = [("", "keep as it is")] + [(m, m) for m in v.get("epp_modes") or []]
    out = [
        _cluster_form(ctx, v, "Change a pool", "Set a pool's server label, router mode or "
                      "InferencePools, or retire it (its lines are kept as comments).",
                      _choice("pool", "Pool", pools, required=True)
                      + _text_field("server_label", "Server label", hint="NAME=VALUE")
                      + _choice("epp_mode", "Router mode (epp_mode)", modes)
                      + _text_field("inference_pools", "InferencePools", hint="IP[,IP...]")
                      + '<label><input type="checkbox" name="retire" value="1"> retire this '
                        'pool and its EPPs</label>'),
        _cluster_form(ctx, v, "Add a pool", "Declare a new pool. A new namespace widens what "
                      "Ascender reads every day; the card says so.",
                      _text_field("new_pool_id", "ID")
                      + _text_field("new_pool_namespace", "Namespace")
                      + _text_field("new_pool_ip", "InferencePool", hint="optional")),
        _cluster_form(ctx, v, "Add or change an EPP", "An EPP (router) of a declared pool: "
                      "its pool, its role, and the day it took that role.",
                      _text_field("epp_name", "Name")
                      + _choice("epp_pool", "Pool", pools)
                      + _text_field("epp_role", "Role", hint="active")
                      + _text_field("epp_since", "Since", hint="YYYY-MM-DD, optional")),
        _cluster_form(ctx, v, "Change where Ascender reads from", "Another Prometheus or "
                      "Kubernetes server widens what Ascender reads; the card says so. The "
                      "kubernetes block needs both its context and its server.",
                      _text_field("prometheus_url", "Prometheus URL",
                                  hint=c.get("prometheus_url") or "https://...", wide=True)
                      + _text_field("ca_bundle", "Prometheus CA bundle",
                                    hint=c.get("ca_bundle") or "path to a PEM file", wide=True)
                      + _text_field("kube_context", "Kubernetes context",
                                    hint=c.get("kube_context") or "not set")
                      + _text_field("kube_server", "Kubernetes server",
                                    hint=c.get("kube_server") or "https://...")),
        _cluster_form(ctx, v, "Change the notify command", "The program Ascender runs on "
                      "this machine once per decision that waits on you. It always needs your "
                      "go on its card, never a plain save. No shell: one part per line.",
                      '<label class="wide">Command <textarea name="notify_command" rows="3" '
                      'placeholder="notify-send&#10;Ascender"></textarea></label>'
                      '<label><input type="checkbox" name="clear_notify" value="1"> take the '
                      'notify command out (nothing is run)</label>'),
    ]
    return '<div class="actions">' + "".join(out) + "</div>"


def _waiting(v: Mapping[str, Any], kind: str) -> str:
    out = []
    for d in v.get("drafts") or []:
        if d["kind"] != kind:
            continue
        link = (f' <a href="{e(lists.item_page(d["item"]))}">Open its card</a>.'
                if d.get("item") else "")
        lines = "".join(f"<li>{e(x)}</li>" for x in d["lines"])
        out.append(f'<div class="note"><p><b>Waits on your go:</b> <code>{e(d["name"])}</code> '
                   f'(short code <code>{e(d["code"])}</code>).{link}</p><ul>{lines}</ul></div>')
    return "".join(out)


def _fit_forms(ctx: Ctx, v: Mapping[str, Any]) -> str:
    if not v.get("fitted_sha"):
        return ""
    keys = ", ".join(v.get("level_keys") or [])
    out = []
    for pid, f in v["fitted"].items():
        if f.get("problem") or not f.get("rules"):
            continue
        out.append(
            f'<details class="action"><summary>Change a rule for pool {e(pid)}</summary>'
            '<form method="post" action="/config/rule">'
            + _hidden(ctx.token, step="preview", base=v["fitted_sha"], pool=pid)
            + '<p class="small">This drafts the change and tries it on every stored day. '
              'Nothing changes until you approve it on its card in the inbox, which shows '
              'what it would have done on those days. The standing rule never approves a '
              'rule change.</p>'
            + _choice("rule", "Rule", [(r, r) for r in f["rules"]], required=True)
            + _choice("how", "Change", [("off", "turn it off"), ("on", "turn it on"),
                                        ("levels", "new alert levels")], required=True)
            + _text_field("levels", "Levels", hint="warn_above=5, crit_above=10", wide=True)
            + f'<p class="muted small">Alert levels: {e(keys)}. <code>none</code> takes a '
              'level away. With "turn it on", levels are optional.</p>'
            + _why_field(required=True) + _who_field()
            + '<button type="submit">Next: check it</button></form></details>')
    return '<div class="actions">' + "".join(out) + "</div>" if out else ""


def _baselines_forms(ctx: Ctx, v: Mapping[str, Any]) -> str:
    out = []
    for pid, b in v["baselines"].items():
        if b.get("problem") or not b.get("draft_waits"):
            continue
        out.append(
            f'<details class="action"><summary>Put pool {e(pid)}\'s drafted baselines in use'
            '</summary><form method="post" action="/config/baselines">'
            + _hidden(ctx.token, step="preview", pool=pid)
            + '<p class="small">The next page shows what would change and its short code. '
              'Entries a person wrote are kept.</p>'
            + _who_field() + '<button type="submit">Next: check it</button></form></details>')
    return '<div class="actions">' + "".join(out) + "</div>" if out else ""


def config_page(ctx: Ctx, v: Mapping[str, Any], *, msg: Optional[str] = None) -> str:
    """The Config tab: cluster.yaml, each pool's rules, the cluster rules,
    the baselines and the environment, each with the command that changes
    it, and a form for each change (issue #34). Each form calls that same
    command; the page writes no config file itself."""
    parts = ['<h1>Config</h1>',
             '<p class="muted">What Ascender reads, as it is now, and the command that changes '
             'each part. The forms call the same commands: a change to cluster.yaml or to a '
             'rule is drafted first, and your go on its card in the inbox puts it in. Files '
             'that are only edited by hand are not shown here.</p>',
             _done_msg(msg), _problems(v["problems"])]

    c = v["cluster"]
    parts.append("<h2>cluster.yaml</h2>")
    if c is None:
        parts.append('<p class="muted">Not shown: it can\'t be read (above).</p>')
    else:
        parts.append('<table class="ledger"><tbody>'
                     f'<tr><th>Cluster</th><td>{_cfg(c["cluster_id"])}</td></tr>'
                     f'<tr><th>Prometheus URL</th><td>{_cfg(c["prometheus_url"])}</td></tr>'
                     f'<tr><th>Prometheus CA bundle</th><td>{_cfg(c["ca_bundle"])}</td></tr>'
                     f'<tr><th>Kubernetes context</th><td>{_cfg(c["kube_context"])}</td></tr>'
                     f'<tr><th>Kubernetes server</th><td>{_cfg(c["kube_server"])}</td></tr>'
                     f'<tr><th>Cost limit (guide)</th><td>{_cfg(c["cost_limit_text"])}</td></tr>'
                     f'<tr><th>Loop limits (guide)</th><td>{_cfg(c["loop_limits_text"])}</td></tr>'
                     f'<tr><th>Notify command (guide)</th><td>{_cfg(c["notify_command"])}'
                     '</td></tr></tbody></table>')
        heads = ("Pool", "Namespace", "Server label", "Model", "GPU", "Servers", "Pods",
                 "InferencePools", "Role label", "EPP mode")
        rows = "".join(
            "<tr>" + "".join(f"<td>{_cfg(x)}</td>" for x in (
                p["id"], p["namespace"], p["server_label"], p["model"], p["gpu_type"],
                p["expected_servers"], p["expected_pods"], p["inference_pools"],
                p["role_label"], p["epp_mode"])) + "</tr>" for p in c["pools"])
        parts.append('<h3>Pools</h3><table class="config-pools"><thead><tr>'
                     + "".join(f"<th>{h}</th>" for h in heads)
                     + f"</tr></thead><tbody>{rows}</tbody></table>")
        erows = "".join(f"<tr><td>{_cfg(x['name'])}</td><td>{_cfg(x['pool'])}</td>"
                        f"<td>{_cfg(x['role'])}</td><td>{_cfg(x['since'])}</td></tr>"
                        for x in c["epps"])
        parts.append('<h3>EPPs (routers)</h3>'
                     + (f'<table><thead><tr><th>Name</th><th>Pool</th><th>Role</th>'
                        f'<th>Since</th></tr></thead><tbody>{erows}</tbody></table>'
                        if erows else '<p class="muted">None declared.</p>'))
    parts.append(_changed_by("ascender cluster change draft ...")
                 + '<p class="muted small">The cost and loop limits are changed on the '
                   '<a href="/standing-rule">Standing rule</a> tab.</p>'
                 + _waiting(v, "cluster.yaml") + _cluster_forms(ctx, v))

    parts.append("<h2>Each pool's rules (rules/fitted.yaml)</h2>")
    frows = []
    for pid, f in v["fitted"].items():
        link = f'<a href="/rules?{e(urlencode({"pool": pid}))}">{e(pid)}</a>'
        if f.get("problem"):
            frows.append(f'<tr><td>{link}</td><td colspan="3" class="warn-text">'
                         f'{e(f["problem"])}</td></tr>')
            continue
        n = f["counts"]
        frows.append(f'<tr><td>{link}</td><td>{n.get("on", 0)} on, {n.get("off", 0)} off, '
                     f'{n.get("blind", 0)} blind</td><td>{_cfg(f["fitted_on"])}</td>'
                     f'<td>{_cfg(f["fitted_by"])}</td></tr>')
    parts.append('<table><thead><tr><th>Pool</th><th>Rules</th><th>Fitted on</th>'
                 f'<th>Fitted by</th></tr></thead><tbody>{"".join(frows)}</tbody></table>'
                 '<p class="muted small">Every rule with its alert levels is on the '
                 '<a href="/rules">Goals and rules</a> tab.</p>'
                 + _changed_by("ascender rules change ...")
                 + _waiting(v, "rules/fitted.yaml") + _fit_forms(ctx, v))

    parts.append("<h2>Cluster rules (rules/approved/)</h2>")
    if v["approved"]:
        arows = "".join(
            f'<tr><td><code>{e(a["file"])}</code></td><td>'
            + (f'<span class="warn-text">{e(a["problem"])}</span>' if a.get("problem")
               else _cfg(a["ids"])) + "</td></tr>" for a in v["approved"])
        parts.append(f'<table><thead><tr><th>File</th><th>Rules</th></tr></thead>'
                     f'<tbody>{arows}</tbody></table>')
    else:
        parts.append('<p class="muted">None yet: only the rule pack\'s rules run.</p>')
    parts.append(_changed_by("ascender rules propose ... / ascender rules approve ..."))

    parts.append("<h2>Baselines (baselines/&lt;pool&gt;/)</h2>")
    brows = []
    for pid, b in v["baselines"].items():
        if b.get("problem"):
            brows.append(f'<tr><td>{e(pid)}</td><td colspan="4" class="warn-text">'
                         f'{e(b["problem"])}</td></tr>')
            continue
        age = (f'{b["newest"]} ({b["age_days"]} day(s) ago)' if b.get("age_days") is not None
               else b.get("newest"))
        early = (f'{b["early"]} of {b["rules"]} early' if b["early"]
                 else ("none early" if b["rules"] else "no baselines yet"))
        ad = b.get("adopted")
        put = (f'{e(ad["who"])}, {e(_day(ad["at"]))}' if ad else '<span class="muted">by hand '
               'or at setup</span>')
        brows.append(f'<tr><td>{e(pid)}</td><td>{b["rules"]} rule(s): {b["learned"]} learned '
                     f'by Ascender, {b["by_hand"]} set by a person</td><td>{_cfg(age)}</td>'
                     f'<td>{e(early)}' + (' <span class="muted small">(a newer draft '
                                          'waits)</span>' if b.get("draft_waits") else "")
                     + f'</td><td>{put}</td></tr>')
    parts.append('<table><thead><tr><th>Pool</th><th>In use</th><th>Newest baseline</th>'
                 '<th>Early</th><th>Last put in use</th></tr></thead>'
                 f'<tbody>{"".join(brows)}</tbody></table>'
                 '<p class="muted small">A baseline from under 7 days, or from part of a day, '
                 'is early: it is used at once and redrafted as days come in.</p>'
                 + _changed_by("ascender rules baselines-adopt --pool P")
                 + _baselines_forms(ctx, v))

    erows = "".join(
        f'<tr><td><code>{e(x["name"])}</code></td><td>'
        + (_tag("set", "st-on") + (f' <code>{e(x["value"])}</code>' if x.get("value") else "")
           if x["set"] else _tag("not set", "st-off"))
        + f'</td><td class="muted small">{e(x["means"])}</td></tr>' for x in v["env"])
    parts.append('<h2>Environment</h2><p class="muted small">Shown only; never changed here. '
                 'These are the values the page\'s own server was started with.</p>'
                 f'<table><tbody>{erows}</tbody></table>')
    return page(ctx, "Config", "\n".join(x for x in parts if x), active="config")

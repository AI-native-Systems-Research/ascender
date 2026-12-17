"""The page's JSON: each view, and each action's two steps.

The window (ascender/ui/web/) asks for these and draws them. Nothing here
writes: every view is read fresh from the workspace through
ascender.ui.data and the map (guide.build_map), and every action goes
through ascender.ui.actions, the same code the old pages used, with the
same checks (the unattended flag, the digests, `source: ui`).

The folders (the inbox on the left):

    needs      what waits on you: the To do lists (ascender.ui.lists),
               grouped as To do groups them, without the hand-offs
    progress   findings Ascender moves on by itself, by state
    handoffs   the hand-offs ready to ship (tick several, one Confirm)
    done       findings that ended, then the handled items
    all        every finding by state, and the items on no finding

A card is one row of a list, in words (`card`). Every value is data: the
window escapes it (it sets text, never HTML), except the chart SVGs, which
ascender.ui.charts drew with every value escaped.
"""
from __future__ import annotations

import datetime as dt
import re
import shlex
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import parse_qs, unquote, urlsplit

from ascender import guide, worst_first
from ascender.cases import leads as leads_mod
from ascender.ui import actions, charts, data, links, lists

#: The folders, in the order the window shows them.
FOLDERS = ("needs", "progress", "handoffs", "done", "all")
FOLDER_NAMES = {"needs": "Needs you", "progress": "In progress", "handoffs": "Hand-offs",
                "done": "Done", "all": "All"}
#: The state lists under In progress (lists.FINDING_GROUPS, "Nothing for you
#: to do", without done).
PROGRESS_KEYS = ("running", "moving-on", "waiting-data", "stuck", "parked")
#: Cards a page shows; the rest are on the next page.
PAGE_SIZE = 100
#: The item kinds a card calls a config change.
CONFIG_KINDS = ("cluster-change", "rule-change", "objective-change", "pool-change",
                "metric-change", "refit", "baselines")
#: A card's kind: the tag the window shows (its colour is the window's).
KIND_WORDS = {"go": "Go", "question": "Question", "setup": "Setup", "handoff": "Hand-off",
              "config": "Config change", "routine": "Routine", "chat": "Needs a chat",
              "progress": "In progress", "done": "Done", "handled": "Handled"}

#: The one environment value the Configuration view shows: the token file's
#: path (the rest by name only).
SHOWN_ENV = ("PROM_TOKEN_FILE",)

# The window sends an action as JSON; these are the only shapes taken.
_KEY = re.compile(r"^[a-z_][a-z0-9_]{0,40}$")
MAX_VALUES = actions.MAX_TICKS


class BadRequest(ValueError):
    pass


# --------------------------------------------------------------------------- #
# Words
# --------------------------------------------------------------------------- #


def _cap(text: str) -> str:
    return text[:1].upper() + text[1:]


def finding_title(f: Mapping[str, Any]) -> str:
    """The short title when the notes give one, else the title; then the
    measured part, frozen (as the old pages: pages.finding_title)."""
    name = (f.get("plain") or {}).get("title") or f.get("title") or f.get("case_id")
    return f"{name}: {f['measured']}" if f.get("measured") else str(name)


def question(ref: Mapping[str, Any]) -> str:
    """An open item's question, in a few words (the map's "what")."""
    what = _cap(str(ref.get("what") or ref.get("title") or ref["item_id"]))
    if ref.get("batch") == guide.FACT_BATCH and ref.get("fact"):
        what += f" ({ref['fact']})"
    return what


def severity(f: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """How far over its goal a finding is (ascender.worst_first): the words,
    and red for a miss of RED_AT times or more. None with no finding."""
    if not f:
        return None
    words, red = worst_first.label(f)
    return {"words": words, "red": red, "missed": (f.get("goal") or {}).get("result")
            == "missed"}


def _age(day: Any, today: dt.date) -> Optional[int]:
    try:
        return (today - dt.date.fromisoformat(str(day or "")[:10])).days
    except ValueError:
        return None


def _first_day(f: Optional[Mapping[str, Any]]) -> Optional[str]:
    days = sorted(str(d) for d in ((f or {}).get("found") or {}).get("days") or [])
    return days[0] if days else None


def _item_kind(ref: Mapping[str, Any], key: Optional[str]) -> str:
    k = str(ref.get("kind") or "")
    if k == links.HANDOFF_KIND:
        return "handoff"
    if k == "setup":
        return "setup"
    if key == "routine":
        return "routine"
    if ref.get("need") == "go":
        return "go"
    if k in CONFIG_KINDS:
        return "config"
    return "question"


def card(row: Mapping[str, Any], key: Optional[str], today: dt.date,
         digests: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """One row of a list as the window's card."""
    f = row.get("finding")
    ref = row.get("ref")
    item = row.get("item")
    out: dict[str, Any] = {"id": row["id"], "type": row["type"], "list": key,
                           "list_name": lists.NAMES.get(key or "", key),
                           "note": row.get("note"), "case_id": (f or {}).get("case_id"),
                           "short_id": (f or {}).get("short_id"),
                           "pool": (f or {}).get("pool_id"), "severity": severity(f),
                           "state": (f or {}).get("state"),
                           "state_words": lists.NAMES.get(str((f or {}).get("state")), "")}
    if row["type"] == "finding":
        done = f.get("group") == "done"
        kind = "chat" if key == "needs-chat" else "done" if done else "progress"
        out.update(kind=kind, title=finding_title(f),
                   ask=str((f.get("ended") or {}).get("text") or "") if done
                   else str(f.get("next") or f.get("state_text") or ""),
                   day=_first_day(f))
    elif item is not None:
        out.update(kind="handled", item_id=item["item_id"],
                   title=(item.get("plain") or {}).get("few") or item["title"],
                   ask=str(item.get("finding_title") or ""), pool=item.get("pool_id"),
                   day=str((item.get("handled") or {}).get("at") or item.get("changed_at")
                           or "")[:10] or None)
        h = item.get("handled") or {}
        if out["note"] is None and h:
            out["note"] = f"Handled {str(h.get('at') or '')[:10]}" + (
                f" by {h['by']}" if h.get("by") else "")
    else:
        kind = _item_kind(ref, key)
        if row.get("batch"):
            title = _cap(guide.batch_what(len(row["batch"])))
            out["batch"] = [w["item_id"] for w in row["batch"]]
        else:
            title = question(ref)
        out.update(kind=kind, item_id=ref["item_id"],
                   title=finding_title(f) if f else title,
                   ask=title if f else str(ref.get("affects") or ""),
                   pool=(f or {}).get("pool_id") or ref.get("pool_id"),
                   day=ref.get("day"), need=ref.get("need"))
        routine = ref.get("routine") or {}
        if key == "routine" and routine.get("choice"):
            out["choice"] = routine["choice"]
        if digests and ref["item_id"] in digests:
            out["digest"] = digests[ref["item_id"]]
    out["kind_words"] = KIND_WORDS[out["kind"]]
    out["age"] = _age(out.get("day"), today)
    return out


def _hay(c: Mapping[str, Any]) -> str:
    return " ".join(str(c.get(k) or "") for k in
                    ("title", "ask", "short_id", "case_id", "item_id", "pool", "id")).lower()


def _today() -> dt.date:
    return dt.datetime.now(dt.timezone.utc).date()


# --------------------------------------------------------------------------- #
# The inbox
# --------------------------------------------------------------------------- #


def _groups(ws: Path, doc: Mapping[str, Any], folder: str, today: dt.date
            ) -> list[dict[str, Any]]:
    """The folder's cards, in groups: [{"key", "name", "cards"}], in order."""
    def group(key: str, rows: Sequence[Mapping[str, Any]],
              digests: Optional[Mapping[str, str]] = None, name: Optional[str] = None
              ) -> dict[str, Any]:
        return {"key": key, "name": name or lists.NAMES.get(key, key),
                "cards": [card(r, key, today, digests) for r in rows]}
    if folder in ("needs", "handoffs"):
        todo = lists.todo_lists(doc)
        if folder == "handoffs":
            return [group("handoffs", todo["handoffs"], data._handoff_digests(ws, doc))]
        routine = data._digests(ws, [r["id"] for r in todo["routine"]])
        return [group(k, todo[k], routine if k == "routine" else None)
                for _, keys in lists.TODO_GROUPS for k in keys if k != "handoffs"]
    items = data.inbox_view(ws) if folder == "done" else ()
    fl = lists.finding_lists(doc, items)
    if folder == "progress":
        return [group(k, fl[k]) for k in PROGRESS_KEYS]
    if folder == "done":
        return [group("done", fl["done"]), group(lists.HANDLED, fl[lists.HANDLED])]
    other = [{"type": "item", "id": w["item_id"], "ref": w, "item": None, "finding": None,
              "note": None} for w in doc.get("other") or []]
    return [group(k, fl[k]) for k in lists.STATE_KEYS] + [
        group("other", other, name="Not tied to a finding")]


def inbox_view(ws: Path, folder: str = "needs", *, pool: str = "", q: str = "",
               page: int = 1) -> dict[str, Any]:
    """{"folder", "folders": [{"key", "name", "count"}], "groups": [{"key",
    "name", "cards"}] (empty groups kept: the window hides them), "pools",
    "latest_data", "page", "pages", "shown", "total"}."""
    if folder not in FOLDERS:
        raise BadRequest(f"no folder {folder!r}")
    today = _today()
    doc = guide.build_map(ws)
    counts = {}
    todo = lists.todo_lists(doc)
    counts["needs"] = sum(len(todo[k]) for k in lists.TODO_KEYS if k != "handoffs")
    counts["handoffs"] = len(todo["handoffs"])
    fl = lists.finding_lists(doc)
    counts["progress"] = sum(len(fl[k]) for k in PROGRESS_KEYS)
    counts["done"] = len(fl["done"])
    counts["all"] = sum(len(fl[k]) for k in lists.STATE_KEYS) + len(doc.get("other") or [])
    groups = _groups(ws, doc, folder, today)
    words = [w for w in str(q or "").lower().split() if w][:20]
    total = 0
    for g in groups:
        g["cards"] = [c for c in g["cards"] if (not pool or c.get("pool") == pool)
                      and all(w in _hay(c) for w in words)]
        total += len(g["cards"])
    pages = max(1, -(-total // PAGE_SIZE))
    page = min(max(1, int(page or 1)), pages)
    lo, hi, at = (page - 1) * PAGE_SIZE, page * PAGE_SIZE, 0
    for g in groups:
        n = len(g["cards"])
        g["cards"] = g["cards"][max(0, lo - at):max(0, hi - at)]
        at += n
    return {"folder": folder,
            "folders": [{"key": k, "name": FOLDER_NAMES[k], "count": counts[k]}
                        for k in FOLDERS],
            "groups": groups, "pools": data.cluster_info(ws)["pools"],
            "latest_data": doc.get("latest_data"), "page": page, "pages": pages,
            "total": total, "problems": list(doc.get("problems") or [])}


# --------------------------------------------------------------------------- #
# One finding, one item
# --------------------------------------------------------------------------- #


def _case_rel(cid: str, path: Any) -> Optional[str]:
    """A path inside the finding's own folder, relative to it; None
    otherwise (only those open in the pane)."""
    prefix = f"cases/{cid}/"
    p = str(path or "")
    return p[len(prefix):] if p.startswith(prefix) and len(p) > len(prefix) else None


def receipts(ws: Path, cid: str, f: Optional[Mapping[str, Any]],
             studies: Sequence[Mapping[str, Any]], leads: Optional[Mapping[str, Any]]
             ) -> list[dict[str, Any]]:
    """The files an answer cites, each opened read-only in the pane: the
    answer, the write-up, the plan, the notes, the leads list, what each
    lead cites, and every study file. [{"label", "path" (in the finding's
    folder), "kind"}], each once."""
    out: list[dict[str, Any]] = []
    seen: set[str] = set()

    def add(label: str, path: Any, kind: str) -> None:
        rel = _case_rel(cid, path) if str(path or "").startswith("cases/") else (
            str(path) if path and not str(path).startswith("/") else None)
        if rel and rel not in seen:
            seen.add(rel)
            out.append({"label": label, "path": rel, "kind": kind})
    f = f or {}
    add("Answer", (f.get("answer") or {}).get("file"), "answer")
    add("Write-up", f.get("write_up"), "write-up")
    for s in f.get("steps") or []:
        for w in s.get("waits") or []:
            add("Plan", ((w.get("card") or {}).get("plan_file")), "plan")
    add("Notes", (f.get("notes") or {}).get("file"), "notes")
    if leads:
        add("Leads", leads.get("file"), "leads")
    doc = leads_mod.read(ws, cid) or {}
    for x in doc.get("leads") or []:
        for ev in x.get("evidence") or []:
            if ev.get("file"):
                add(Path(str(ev["file"])).name, ev["file"], "evidence")
    for s in studies:
        for fl in s.get("files") or []:
            add(Path(str(fl["path"])).name, fl["path"], "study")
    return out


def checklist(ws: Path, cid: str) -> list[dict[str, Any]]:
    """The leads as a checklist: [{"id", "look", "state" (open | ruled-in |
    ruled-out | blocked | ...), "words", "why", "mark" (pin | veto | None),
    "line"}], in the list's order."""
    doc = leads_mod.read(ws, cid) or {}
    out = []
    for n, x in enumerate(doc.get("leads") or [], 1):
        out.append({"id": x.get("id"), "look": x.get("look"), "state": x.get("state"),
                    "words": leads_mod.state_words(x), "why": x.get("why"),
                    "mark": leads_mod.mark_of(x), "line": leads_mod.lead_line(n, x)})
    return out


def _svg_records(v: Any) -> Any:
    """Each evidence record in a view gets its chart, drawn here (an "svg"
    beside it); each stall strip too; each "why_asks" its parts. Everything
    else is left as it is."""
    if isinstance(v, list):
        return [_svg_records(x) for x in v]
    if not isinstance(v, dict):
        return v
    out = {k: _svg_records(x) for k, x in v.items()}
    if v.get("why_asks"):
        # The "Why this asks you" block in parts (issue #36), as the old
        # pages drew it (pages.why_asks).
        from ascender import standing_rule
        out["why_parts"] = standing_rule.why_parts(v["why_asks"])
    if "span" in v and ("lines" in v or "busy" in v):
        out["svg"] = charts.evidence_line(v, width=300, height=56)
    strip = v.get("strip")
    if isinstance(strip, dict) and strip.get("running"):
        out["strip_svg"] = charts.stall_strip(strip, str(v.get("text") or "stall"))
    return out


def finding_view(ws: Path, cid: str) -> dict[str, Any]:
    """One finding for the reading pane: the map's finding, the case view
    (ascender.ui.data.case_view), the open items by ID with their digests,
    the receipts, the checklist and the charts."""
    v = data.case_view(ws, cid)
    cid = v["case"]["case_id"]
    f = v["finding"]
    items = {i["item_id"]: i for i in v["items"]}
    return _svg_records({
        "case_id": cid, "finding": f, "digest": v["digest"],
        "title": finding_title(f) if f else v["case"].get("title"),
        "severity": severity(f), "items": items,
        "receipts": receipts(ws, cid, f, v["studies"], v["leads"]),
        "checklist": checklist(ws, cid), "leads": v["leads"],
        "evidence": v["evidence"], "grid": v["grid"], "events": v["events"],
        "busy_lines": v["busy_lines"], "ledger": [{"name": k, "value": x}
                                                  for k, x in v["ledger"]],
        "goal_id": v["goal_id"], "priority": v["priority"],
        "open_others": v["open_others"], "pool_goals": v["pool_goals"],
        "status": v["case"].get("status")})


def item_view(ws: Path, iid: str) -> dict[str, Any]:
    """An inbox item for the reading pane (data.item_view): the item, its
    map entry (ItemRef), and its finding when it has one."""
    v = data.item_view(ws, iid)
    f = v.get("finding")
    return _svg_records({
        "item": v["item"], "ref": v.get("ref"), "finding": f, "digest": v.get("digest"),
        "title": question(v["ref"]) if v.get("ref") else v["item"]["title"],
        "finding_title": finding_title(f) if f else None, "severity": severity(f)})


def file_view(ws: Path, cid: str, rel: str) -> dict[str, Any]:
    shown, text = data.case_file(ws, cid, rel)
    return {"path": shown, "text": text}


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #


def config_view(ws: Path, environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """Everything the Configuration view shows: what Ascender reads
    (data.config_view), each pool's goals and rules (data.rules_view), the
    standing rule (data.standing_rule_view), and the helper bot's command."""
    cfg = data.config_view(ws, environ)
    # The environment by name only; of the values, only the token file's
    # path (never what is in it).
    cfg["env"] = [dict(r, value=r.get("value") if r["name"] in SHOWN_ENV else None)
                  for r in cfg.get("env") or []]
    out = {"config": cfg, "rules": data.rules_view(ws),
           "standing_rule": data.standing_rule_view(ws),
           "cluster": data.cluster_info(ws)}
    return _svg_records(out)


# --------------------------------------------------------------------------- #
# Actions
# --------------------------------------------------------------------------- #


def to_form(body: Any) -> dict[str, list[str]]:
    """The window's JSON body as the actions' form: {name: [value, ...]}.
    Names are short lowercase words; values strings, numbers, booleans or
    lists of them."""
    if not isinstance(body, dict):
        raise BadRequest("the body must be a JSON object")
    form: dict[str, list[str]] = {}
    for k, v in body.items():
        if not isinstance(k, str) or not _KEY.match(k):
            raise BadRequest(f"no field {str(k)[:40]!r}")
        vals = v if isinstance(v, list) else [v]
        if len(vals) > MAX_VALUES:
            raise BadRequest(f"too many values for {k}")
        out = []
        for x in vals:
            if x is None:
                continue
            if isinstance(x, bool):
                x = "on" if x else ""
            if not isinstance(x, (str, int, float)):
                raise BadRequest(f"{k}: a value must be text or a number")
            out.append(str(x))
        form[k] = out
    return form


_ITEM_ANSWER = re.compile(r"^/inbox/([^/]+)/answer$")
_FINDING = re.compile(r"^/finding/([^/]+)/([a-z-]+)$")
_CASE = re.compile(r"^/case/([^/]+)/(close|reopen|merge|split)$")
_RULE = re.compile(r"^/standing-rule/(on|off|limits)$")
_CONFIG = re.compile(r"^/config/(cluster|rule|baselines)$")


def route(path: str) -> tuple[str, Optional[str]]:
    """(action name, the case or item ID) for an action's path, as the old
    pages posted it. A Confirm names its action by path; the window sends it
    back by name. BadRequest for a path that names no action."""
    p = urlsplit(path).path
    if p == "/ask":
        return "ask", None
    if p == links.SHIP_ACTION:
        return actions.HANDOFFS_SHIPPED, None
    if p == links.ROUTINE_ACTION:
        return actions.ROUTINE_APPROVE, None
    for rx, fn in ((_RULE, lambda m: ("rule-" + m.group(1), None)),
                   (_CONFIG, lambda m: ("config-" + m.group(1), None)),
                   (_ITEM_ANSWER, lambda m: ("answer", unquote(m.group(1)))),
                   (_CASE, lambda m: (m.group(2), unquote(m.group(1)))),
                   (_FINDING, lambda m: (m.group(2), unquote(m.group(1))))):
        m = rx.match(p)
        if m:
            name, cid = fn(m)
            if rx is _FINDING and name not in actions.FINDING_ACTIONS:
                break
            return name, cid
    raise BadRequest("no such action")


def where(redirect: str) -> dict[str, Any]:
    """Where an action's Done sends you, as the window opens it: {"type":
    "finding" | "item" | "list" | "view", "id" | "list" | "view"}."""
    u = urlsplit(redirect or "/")
    q = {k: v[0] for k, v in parse_qs(u.query).items()}
    m = re.match(r"^/case/([^/]+)$", u.path)
    if m:
        return {"type": "finding", "id": unquote(m.group(1))}
    m = re.match(r"^/item/([^/]+)$", u.path)
    if m:
        return {"type": "item", "id": unquote(m.group(1)), "list": q.get("list")}
    if u.path in (actions.RULE_PAGE, actions.CONFIG_PAGE):
        return {"type": "view", "view": "config"}
    return {"type": "list", "list": lists.known(q.get("list"))}


def run_action(ws: Path, name: str, case_id: Optional[str], body: Any,
               environ: Optional[Mapping[str, str]] = None, *, tools: Any = None
               ) -> dict[str, Any]:
    """One step of one action (actions.run) as JSON: {"confirm": {...}} for
    the preview, {"done": {...}} once it is done. Raises what actions.run
    raises; the server turns each into its answer."""
    form = to_form(body)
    form.pop("token", None)
    res = actions.run(ws, name, case_id, form, environ, tools=tools)
    if isinstance(res, actions.Done):
        return {"done": {"key": res.msg, "msg": actions.DONE.get(res.msg, ""),
                         "open": where(res.redirect), "extra": res.extra}}
    to, tid = route(res.action)
    fields = {k: v for k, v in res.fields.items() if k != "token"}
    return {"confirm": {
        "title": res.title, "summary": res.summary, "argv": [str(a) for a in res.argv],
        "command": " ".join(shlex.quote(str(a)) for a in res.argv),
        "argv_words": res.argv_words or links.SAME_FROM_A_TERMINAL_TEXT,
        "card": res.card, "details": list(res.details or []),
        "action": {"name": to, "id": tid},
        "fields": dict(fields, step="do")}}


def changed(ws: Path) -> dict[str, str]:
    """What the window polls: the findings' and the inbox's fingerprint, and
    the configuration's."""
    return {"fingerprint": data.fingerprint(ws), "config": data.config_fingerprint(ws)}

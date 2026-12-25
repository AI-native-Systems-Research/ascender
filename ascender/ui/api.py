"""The page's JSON: each view, and each action's two steps.

The window (ascender/ui/web/) asks for these and draws them. Nothing here
writes: every view is read fresh from the workspace through
ascender.ui.data and the map (guide.build_map), and every action goes
through ascender.ui.actions, the same code the CLI uses, with the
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
#: The most pinned cards one inbox request takes (the page keeps its pins).
MAX_PINS = 100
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
    measured part, frozen."""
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
        if key == "routine" and routine.get("suggests"):
            out["choice"] = routine["suggests"]
        if digests and ref["item_id"] in digests:
            out["digest"] = digests[ref["item_id"]]
    if f:
        days = sorted(str(d) for d in (f.get("found") or {}).get("days") or [])
        out["seen"] = {"days": len(days), "last": days[-1]} if days else None
        out["passed_on"] = bool(f.get("passed_on"))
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
               page: int = 1, pinned: Sequence[str] = ()) -> dict[str, Any]:
    """{"folder", "folders": [{"key", "name", "count"}], "groups": [{"key",
    "name", "cards"}] (empty groups kept: the window hides them), "pools"
    (the pool IDs, for the pool filter and the New question form),
    "latest_data", "page", "pages", "shown", "total"}.

    `pinned` names the cards the owner pinned in the page ("type:id", kept
    in the browser only): they come first, in a "Pinned" group, before the
    paging, each with "pinned" and the "group" it came from."""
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
    want = {str(p) for p in list(pinned)[:MAX_PINS]}
    if want:
        top = []
        for g in groups:
            keep = []
            for c in g["cards"]:
                if f"{c['type']}:{c['id']}" in want:
                    top.append(dict(c, pinned=True, group=g["key"]))
                else:
                    keep.append(c)
            g["cards"] = keep
        groups.insert(0, {"key": "pinned", "name": "Pinned", "cards": top})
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
            "groups": groups, "pools": [p["id"] for p in data.cluster_info(ws)["pools"]],
            "latest_data": doc.get("latest_data"), "page": page, "pages": pages,
            "total": total, "problems": list(doc.get("problems") or []),
            "pickup": pickup(ws, today)}


def pickup(ws: Path, today: dt.date) -> Optional[dict[str, Any]]:
    """How many cluster changes Ascender picked up by itself this week (from
    each item's handled record): {"count", "words"}, or None for none."""
    from ascender import cluster_pickup, inbox
    try:
        handled = inbox.handled(ws) if (inbox.inbox_dir(ws) / inbox.HANDLED).is_file() else {}
    except (OSError, ValueError):
        return None
    n = 0
    for h in handled.values():
        if not h or h.get("by") != cluster_pickup.BY:
            continue
        try:
            age = (today - dt.date.fromisoformat(str(h.get("at") or "")[:10])).days
        except ValueError:
            continue
        if age <= 7:
            n += 1
    if not n:
        return None
    return {"count": n, "words": f"Ascender handled {n} cluster change{'s' if n != 1 else ''} "
                                 "by itself this week, without asking you"}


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
        # The "Why this asks you" block in parts (issue #36).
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
        "status": v["case"].get("status"),
        "notes": _notes(f), "answer": _answer(cid, f), "words": _pane_words()})


def _pane_words() -> dict[str, str]:
    """The pane's fixed words when a part is missing (ascender.plain)."""
    from ascender import plain
    return {"no_short": plain.NO_SHORT, "no_lead_lines": plain.NO_LEAD_LINES}


def _answer(cid: str, f: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """The study's answer, near the top of the pane: the final one, the
    draft, or the set-aside round's (guide.answer_head), with its file in
    the finding's folder (for the file view) when it is there."""
    a = (f or {}).get("answer")
    if not a:
        return None
    label, head = guide.answer_head(a)
    prefix = f"cases/{cid}/"
    rel = str(a.get("file") or "")
    return {"label": label, "head": head, "text": a.get("text"), "problem": a.get("problem"),
            "file": rel[len(prefix):] if rel.startswith(prefix) else None}


def _notes(f: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """Ascender's notes as the pane shows them: the lines not already shown
    on their own (plain.notes_details), their date, and the cut line when
    they were over guide.MAX_NOTES_BYTES. None when there are none."""
    from ascender import plain
    n = (f or {}).get("notes")
    if not n:
        return None
    return {"details": plain.notes_details(n.get("text")), "date": n.get("date"),
            "cut": (f"[cut: the notes are over {guide.MAX_NOTES_BYTES} bytes]"
                    if n.get("cut") else None)}


def _md(text: Any) -> Optional[str]:
    """Markdown as escaped HTML (ascender.ui.md: every bit of text is
    escaped first, links only to http(s)), or None for no text."""
    from ascender.ui import md
    return md.to_html(str(text), top=3) if text else None


def item_view(ws: Path, iid: str) -> dict[str, Any]:
    """An inbox item for the reading pane (data.item_view): the item, its
    map entry (ItemRef), and its finding when it has one."""
    v = data.item_view(ws, iid)
    f = v.get("finding")
    return _svg_records({
        "item": dict(v["item"], words_html=_md(v["item"].get("words"))), "ref": v.get("ref"), "finding": f, "digest": v.get("digest"),
        "title": question(v["ref"]) if v.get("ref") else v["item"]["title"],
        "finding_title": finding_title(f) if f else None, "severity": severity(f),
        **_batch(ws, v.get("ref"))})


def _batch(ws: Path, ref: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """For a fact that waits with others as one card: {"batch": [each
    fact's item ID], "batch_facts": [{"item_id", "fact"}], "batch_what"}.
    Each is answered on its own. Empty for any other item."""
    if not ref or ref.get("batch") != guide.FACT_BATCH:
        return {}
    doc = guide.build_map(ws)
    rows = [w for w in doc["other"] if w.get("batch") == guide.FACT_BATCH]
    if len(rows) < 2:
        return {}
    return {"batch": [w["item_id"] for w in rows],
            "batch_facts": [{"item_id": w["item_id"], "fact": w.get("fact")} for w in rows],
            "batch_what": _cap(guide.batch_what(len(rows)))}


def file_view(ws: Path, cid: str, rel: str) -> dict[str, Any]:
    shown, text = data.case_file(ws, cid, rel)
    return {"path": shown, "text": text,
            "html": _md(text) if str(shown).lower().endswith(".md") else None}


# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #


# -- "Also watched every day": the checks beside the goals, as cards ------- #

#: The traffic shape's numbers, grouped as the card's chips.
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
TIER_STATES = {"squeezed": (True, "squeezed"), "unprotected": (True, "over its target"),
               "ok": (False, "held up"), "not judged": (False, "not judged")}
ROUTER_VERDICTS = {"clean": (False, "clean"), "rough": (True, "rough"),
                   "not known": (False, "not known")}
WATCH_HELP = ("Beside the goals: each hour against its target and an error budget, the "
              "traffic against its normal, each priority tier at busy moments, each vLLM "
              "server that hung, and each router takeover. Details with `ascender goals --day "
              "D`, `ascender shape check --day D`, `ascender tiers check --day D`, `ascender "
              "stalls show --day D` and `ascender routers show`; the lines with `ascender "
              "evidence --day D --pool P`.")
NOT_CHECKED = "Not checked on any stored day yet; the next tick checks it."


def _plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _wcard(key: str, title: str, s: Mapping[str, Any], kind: str, status: str,
           **parts: Any) -> dict[str, Any]:
    """One card: kind ok | warn | crit | none (an icon and the words carry
    it, never colour alone), its figures, chips, lines, charts (SVG drawn
    here), findings and foot; `on` says whether it opens findings or only
    watches (rules/watch-only.yaml `turned_on: [key]`)."""
    return {"key": key, "title": title, "kind": kind, "status": status,
            "figures": parts.get("figures") or [], "chips": parts.get("chips") or [],
            "lines": parts.get("lines") or [], "charts": parts.get("charts") or [],
            "words": parts.get("words"),
            "findings": [{"id": f["id"], "title": finding_title_of(f), "open": bool(f.get("open")),
                          "short_id": f.get("short_id"), "case_id": f.get("case_id")}
                         for f in parts.get("findings") or []],
            "foot": parts.get("foot"), "on": bool(s.get("on"))}


def finding_title_of(f: Mapping[str, Any]) -> str:
    return f"{f['title']}: {f['measured']}" if f.get("measured") else str(f.get("title"))


def _not_yet(key: str, title: str, s: Mapping[str, Any], unread: str = "not known"
             ) -> Optional[dict[str, Any]]:
    """The card for a check with no stored day, or one that could not be read."""
    if not s.get("day"):
        return _wcard(key, title, s, "none", "not checked", words=NOT_CHECKED)
    if s.get("why"):
        return _wcard(key, title, s, "none", unread, words=f"{s['day']}: {s['why']}",
                      foot=f"Checked {s['day']}")
    return None


def _slo_wcard(s: Mapping[str, Any]) -> dict[str, Any]:
    title = "SLO check"
    if not s.get("listed") or not s.get("goals"):
        why = ("No goals in objective.yaml, so nothing to check by the hour."
               if not s.get("listed") else
               "No stored day has an hourly result for this pool yet; the next tick checks it.")
        return _wcard("slo", title, s, "none", "not checked", words=why)
    missed = sum(m["hours"] for m in s["missed"])
    over = len(s["over"])
    kind = "crit" if over else "warn" if missed else "ok"
    status = (f"{over} over budget" if over else
              f"{_plural(missed, 'hour')} missed" if missed else "On track")

    def tw(goal: str, tier: str) -> str:
        return goal if tier == "all" else f"{goal}, tier {tier}"
    lines = [{"text": f"{tw(o['goal'], o['tier'])}: {o['used']:.0%} of the budget used",
              "kind": "crit"} for o in s["over"]]
    lines += [{"text": f"{tw(m['goal'], m['tier'])}: {_plural(m['hours'], 'hour')} missed",
               "kind": "warn"} for m in s["missed"]]
    if s.get("not_known"):
        k = s["not_known"]
        lines.append({"text": f"{_plural(k, 'budget')} {'are' if k > 1 else 'is'} not known yet",
                      "kind": "none"})
    win = s.get("window") or "1h"
    how = ("hour by hour" if win == "1h" else f"in {win} windows") + \
        f" · {s.get('budget_days')}-day budget" + \
        (f" · per tier: {', '.join(s['per_tier'])}" if s.get("per_tier") else "") + \
        (f" · once a day only: {', '.join(s['daily_only'])}" if s.get("daily_only") else "")
    return _wcard("slo", title, s, kind, status,
                  figures=[{"n": missed, "words": "hours missed", "kind": "warn" if missed else ""},
                           {"n": over, "words": "budgets spent", "kind": "crit" if over else ""},
                           {"n": s["goals"], "words": "goals tracked", "kind": ""}],
                  lines=lines, findings=s.get("findings"), foot=f"Checked {s['day']} · {how}")


def _shape_wcard(s: Mapping[str, Any]) -> dict[str, Any]:
    title = "Traffic shape"
    early = _not_yet("shape", title, s, "cannot be read")
    if early:
        return early
    n = len(s["changes"])
    compared = 7 - int(s.get("missing_days") or 0)
    changed = {c["dimension"]: c for c in s["changes"]}
    chips = []
    for words, dims in SHAPE_CHIPS:
        hit = [changed[d] for d in dims if d in changed]
        parts = sorted({c["part"] for c in hit if c["part"] != "all"})
        chips.append({"words": words + (f" ({', '.join(parts)})" if parts else ""),
                      "hit": bool(hit)})
    ev = s.get("evidence") or []
    charts_ = [{"label": x["label"], "svg": charts.evidence_line(x["record"]),
                "more": not x.get("show")} for x in ev]
    foot = f"Checked {s['day']} · against the 7 days before" + (
        "" if s.get("bands") else
        " · no bands set yet (shape.yaml): only a new tier or model can raise a flag")
    return _wcard("shape", title, s, "warn" if n else "ok", f"{n} changed" if n else "No change",
                  figures=[{"n": n, "words": "numbers changed", "kind": "warn" if n else ""},
                           {"n": f"{compared} of 7", "words": "days compared",
                            "kind": "" if compared == 7 else "warn"},
                           {"n": s.get("bands") or 0, "words": "bands set",
                            "kind": "" if s.get("bands") else "none"}],
                  chips=chips, charts=charts_, findings=s.get("findings"), foot=foot)


def _tier_wcard(s: Mapping[str, Any]) -> dict[str, Any]:
    title = "Priority tiers"
    early = _not_yet("tiers", title, s)
    if early:
        return early
    n = len(s["flags"])
    chips = []
    for t in s.get("tiers") or []:
        hit, words = TIER_STATES.get(t["state"], (False, t["state"]))
        chips.append({"words": f"tier {t['tier']}: {words}", "hit": hit})
    edges = ", ".join(f"{x:g}" for x in s.get("edges") or [])
    fc = f" · {s['flow_control']}" if s.get("flow_control") else ""
    return _wcard("tiers", title, s, "warn" if n else "ok",
                  f"{n} flagged" if n else "Tiers held up",
                  figures=[{"n": n, "words": "tier flags", "kind": "warn" if n else ""},
                           {"n": s.get("moments") or 0, "words": "busy moments", "kind": ""},
                           {"n": f"{s.get('busy_minutes') or 0:g} min", "words": "busy time",
                            "kind": ""}],
                  chips=chips, lines=[{"text": f["text"], "kind": "warn"} for f in s["flags"]],
                  charts=[{"label": "", "svg": charts.evidence_line(r, width=300, height=56),
                           "more": False} for r in s.get("evidence") or []],
                  findings=s.get("findings"),
                  foot=f"Checked {s['day']}" + (f" · levels at {edges}" if edges else "") + fc)


def _stall_wcard(s: Mapping[str, Any]) -> dict[str, Any]:
    title = "Stalls"
    early = _not_yet("stalls", title, s)
    if early:
        return early
    c = s.get("counts") or {}
    stalled, restarted = c.get("stall", 0), c.get("restart", 0)
    events = s.get("events") or []
    flagged = sum(1 for x in events if x.get("flag"))
    lines = []
    for x in events:
        label = (f"{x.get('pod') or 'the router'}: requests running (line), tokens (bars), "
                 "no metrics (shaded)")
        quiet = not x.get("flag") and x["kind"] != "single sign"
        lines.append({"text": x["text"] + (" (no flag)" if quiet else ""),
                      "kind": "none" if x["kind"] == "single sign" else "",
                      "svg": charts.stall_strip(x.get("strip"), label) if x.get("strip") else None})
    return _wcard("stalls", title, s, "crit" if stalled else "warn" if restarted else "ok",
                  f"{flagged} flagged" if flagged else "No stall" if not events
                  else "Single signs only",
                  figures=[{"n": stalled, "words": "stalls", "kind": "crit" if stalled else ""},
                           {"n": restarted, "words": "restarts",
                            "kind": "warn" if restarted else ""},
                           {"n": c.get("single sign", 0), "words": "single signs", "kind": ""}],
                  words=s.get("words"), lines=lines, findings=s.get("findings"),
                  foot=f"Checked {s['day']} · 30 s steps")


def _router_wcard(s: Mapping[str, Any]) -> dict[str, Any]:
    title = "Routers"
    early = _not_yet("routers", title, s)
    if early:
        return early
    sm = s.get("summary") or {}
    rough = int(sm.get("rough") or 0)
    flags = len(s.get("day_flags") or [])
    nk = int(sm.get("not_known") or 0)
    lines = []
    for t in s.get("takeovers") or []:
        hit, words = ROUTER_VERDICTS.get(t.get("verdict"), (False, str(t.get("verdict"))))
        lines.append({"text": f"{words}: {t.get('text')}", "kind": "warn" if hit else ""})
    for f in s.get("day_flags") or []:
        lines.append({"text": f"{f['kind']}: {f.get('why')}" +
                      (f" ({f['suggest']})" if f.get("suggest") else ""), "kind": "warn"})
    if not s.get("takeovers"):
        lines.append({"text": "No takeover that day.", "kind": "none"})
    waiting = s.get("standby") or []
    lines.append({"text": f"Waiting to take over: {', '.join(waiting)}" if waiting
                  else "No router waits to take over.", "kind": "none"})
    if s.get("note"):
        lines.append({"text": s["note"], "kind": "none"})
    lanes = s.get("lanes")
    charts_ = ([{"label": "", "more": False, "svg": charts.evidence_line(
        lanes, width=300, height=16 + 10 * len(lanes.get("lines") or []))}] if lanes else [])
    return _wcard("routers", title, s, "warn" if rough or flags else "none" if nk else "ok",
                  f"{rough} rough" if rough else f"{flags} flagged" if flags else
                  f"{nk} not known" if nk else
                  "Takeovers clean" if sm.get("takeovers") else "No takeover",
                  figures=[{"n": sm.get("takeovers") or 0, "words": "takeovers", "kind": ""},
                           {"n": rough, "words": "rough", "kind": "warn" if rough else ""},
                           {"n": nk, "words": "not known", "kind": ""},
                           {"n": len(waiting), "words": "waiting", "kind": ""}],
                  lines=lines, charts=charts_, findings=s.get("findings"),
                  foot=f"Checked {s['day']} · mode {s.get('mode') or 'not known'}")


def watch_cards(st: Mapping[str, Any]) -> list[dict[str, Any]]:
    """One pool's "Also watched every day" cards (data.rules_view's
    `watching`): the SLO check and the traffic shape, then the priority
    tiers, stalls and routers when they are watched."""
    out = [_slo_wcard(st.get("slo") or {}), _shape_wcard(st.get("shape") or {})]
    for key, fn in (("tiers", _tier_wcard), ("stalls", _stall_wcard),
                    ("routers", _router_wcard)):
        if key in st:
            out.append(fn(st[key] or {}))
    return out


# -- the goals and the rules, drawn ------------------------------------------ #

OUTCOME_CLASS = {"crit": "o-crit", "warn": "o-warn", "error": "o-error", "info": "o-ok",
                 "ok": "o-ok", "no data": "o-none", "no result": "o-none",
                 "not judged": "o-none"}
GOAL_CLASS = {"met": "o-ok", "missed": "o-crit"}
#: verdicts.json's value_fmt when the rule has no single number, in words.
NO_NUMBER = {"see sub_verdicts": "several numbers (open the rule)",
             "could not compute": "could not work it out",
             "not collected": "not collected", "reply not recorded": "not recorded that day",
             "not evaluated": "not run"}


def value_text(d: Mapping[str, Any]) -> str:
    """A rule's number on its day, in words."""
    fmt = str(d.get("value_fmt") or "")
    if d.get("value") is None:
        return NO_NUMBER.get(fmt, fmt or "no number")
    return fmt or charts.short(d["value"], d.get("unit"))


def _rule_cell(cell: dict[str, Any]) -> None:
    """A rule's result for one pool: its number in words and its bar."""
    d = cell.get("day")
    if not d or cell.get("outcome") == "not judged":
        return
    o = cell.get("outcome")
    label = f"{value_text(d)}: {o}"
    if d.get("judged_with"):
        label += " (" + ", ".join(d["judged_with"]) + ")"
    if d.get("baseline") is not None:
        label += f"; normal {charts.short(d['baseline'], d.get('unit'))}"
    cell["value_text"] = value_text(d)
    cell["bar_svg"] = charts.bar(d.get("value"), d.get("thresholds") or {},
                                 dot=OUTCOME_CLASS.get(str(o), "o-none"), label=label,
                                 normal=d.get("baseline"), unit=d.get("unit"))


def busy_words(sets: Optional[Sequence[Mapping[str, Any]]]) -> list[str]:
    """The goal on the day's busy periods, a line per set: "Busy: missed
    6.8 s · 42 min", "Busy: none today", "Busy: not known (why)"."""
    out = []
    for b in sets or []:
        name = charts.BUSY_SET_WORDS.get(str(b.get("set")), str(b.get("set")))
        res = str(b.get("result"))
        if res == "none":
            body = "none today"
        elif res == "not known":
            body = "not known" + (f" ({b['why']})" if b.get("why") else "")
        else:
            body = f"{res} {b.get('value_text') or ''}".rstrip()
            if isinstance(b.get("minutes"), (int, float)) and b.get("set") != "peak":
                body += f" · {b['minutes']:g} min"
            if res == "missed" and b.get("worst"):
                body += f", worst {b['worst']}"
            if b.get("most_of_day"):
                body += ", busy most of the day"
        out.append(f"{name}: {body}")
    return out


def _goal_row(g: dict[str, Any]) -> None:
    """A goal's value against its target, as a bar, and its busy lines."""
    g["busy_words"] = busy_words(g.get("busy"))
    if g.get("value") is None or g.get("target_num") is None:
        return
    th = ({"crit_above": g["target_num"]} if g.get("op") in ("<", "<=") else
          {"crit_below": g["target_num"]} if g.get("op") in (">", ">=") else {})
    g["bar_svg"] = charts.bar(g["value"], th, dot=GOAL_CLASS.get(str(g.get("result")), "o-none"),
                              label=f"{g.get('value_text')} against {g.get('target')}: "
                                    f"{g.get('result')}")


def _draw_rules(rules: dict[str, Any]) -> None:
    for pool, g in (rules.get("goals") or {}).items():
        for row in g.get("rows") or []:
            _goal_row(row)
        if g.get("busy"):
            strip = charts.busy_strip(pool, g["busy"]) or {}
            g["busy"] = dict(g["busy"], strip_svg=strip.get("svg"), strip_text=strip.get("text"))
    for grp in rules.get("groups") or []:
        for rule in grp.get("rules") or []:
            for cell in (rule.get("fits") or {}).values():
                if isinstance(cell, dict):
                    _rule_cell(cell)


def config_view(ws: Path, environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """Everything the Configuration view shows: what Ascender reads
    (data.config_view), each pool's goals and rules (data.rules_view), the
    standing rule (data.standing_rule_view), and the helper bot's command."""
    cfg = data.config_view(ws, environ)
    # The environment by name only; of the values, only the token file's
    # path (never what is in it).
    cfg["env"] = [dict(r, value=r.get("value") if r["name"] in SHOWN_ENV else None)
                  for r in cfg.get("env") or []]
    from detectors.core import scope
    try:
        rules = data.rules_view(ws)
        cluster = data.cluster_info(ws)
    except scope.ClusterConfigError as exc:
        # cluster.yaml can't be read: data.config_view names it in its
        # problems; the rest of the view still shows.
        problem = f"cluster.yaml can't be read: {exc}"
        if not any(str(p).startswith("cluster.yaml can't be read") for p in cfg["problems"]):
            cfg["problems"].append(problem)
        rules, cluster = {"problem": problem}, None
    _draw_rules(rules)
    rules["watch_cards"] = {p: watch_cards(st) for p, st in (rules.get("watching") or {}).items()
                            if st}
    rules["watch_help"] = WATCH_HELP
    out = {"config": cfg, "rules": rules,
           "standing_rule": data.standing_rule_view(ws),
           "cluster": cluster}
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

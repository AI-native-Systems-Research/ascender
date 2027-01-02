"""`ascender bootstrap report` and `ascender bootstrap note`: what setup did,
from the workspace's own records (issue #426).

    ascender bootstrap report [--workspace W] [--json] [--write]
    ascender bootstrap note add --text "..." [--by WHO] [--workspace W]
    ascender bootstrap note close NOTE_ID [--why "..."] [--by WHO] [--workspace W]

Setup can take hours and several agent sessions. Things happen on the way
that are not the normal path: a file edited by hand, a folder moved aside, a
day dropped, a workaround. `bootstrap status` says only whether each step
is done. The report says what happened, so the owner, a teammate or a new
session can see it.

The report is built again from the records each time it runs, so it is
right at the end of setup, at a hand-over between sessions, and after a
pool is added later. It reads local files only. It sends nothing and starts
no kubectl; the one program it starts is git, through `bootstrap status`,
to tell whether a clone is a git folder. Without `--write` it writes
nothing; with it, it saves `bootstrap/setup-report.md`.

Its parts, in this order:

    needs you       steps waiting on the owner, and each inbox card not
                    handled yet, by its ID and state (never its text)
    not the normal path
                    the agent's closed notes, days that were missed and
                    recorded later, and each owner's file edited by hand
                    (ascender/owner_files.py)
    still in force  the agent's open notes, and each rule that is off or
                    blind, with its reason
    set up          each step that is done
    to watch        days still incomplete, days recorded but never judged,
                    verdicts with no day folder, cost values left empty,
                    a CA bundle set in the environment that cluster.yaml
                    does not name, and owner's files no event says Ascender
                    wrote
    can't know      what the records cannot show, and each owner's file
                    whose last write logged no hash

A note is the agent's own word, never checked: the report shows each as
"the agent said". `note add` writes one `bootstrap-note-added` event in the
workspace's events.jsonl; `note close` writes one `bootstrap-note-closed`.
The same text added again while its note is open writes nothing. Text
that looks like a secret is refused, and never shown. Both are refused in
an unattended session, as setup's other writing commands are.

A file that can't be read, or a line of events.jsonl that is not JSON, is
named under "could not read"; the rest of the report still prints.

This is not `ascender report`: that one counts the loop's metrics from the
event logs. This one is about setup.
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from ascender import ledger

SCHEMA = "bootstrap-report/1"
NOTE_ADDED = "bootstrap-note-added"
NOTE_CLOSED = "bootstrap-note-closed"
REPORT_FILE = Path("bootstrap") / "setup-report.md"
NOTE_PREFIX = "note-"
NOTHING = "nothing found in the records"
#: The parts, in the order they are printed: (key, heading).
PARTS = (("needs_you", "Needs you"),
         ("not_normal", "Not the normal path"),
         ("in_force", "Still in force"),
         ("set_up", "Set up"),
         ("watch", "To watch"),
         ("cant_know", "What this report can't know"))
#: Card kinds that speak for a pool's rules: a card of one of these kinds
#: for the same pool covers its rules that are off or blind.
RULE_CARD_KINDS = ("early-refit", "rule-change", "blind-spot")
CA_VARS = ("REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE")
CANT_KNOW = (
    "anything done outside Ascender's commands that the agent did not write down "
    "as a note",
    "what was said in chat, and what changed in the cluster since it was last read",
)


class NoteError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# Reading the records
# --------------------------------------------------------------------------- #


def read_events(ws: Path, unread: list[str]) -> list[dict[str, Any]]:
    """The workspace's events. A line that is not JSON is named in `unread`
    and skipped; the rest are kept (ledger.read would stop at it)."""
    path = ledger.workspace_events(ws)
    if not path.is_file():
        return []
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        unread.append(f"{ledger.WORKSPACE_EVENTS}: {type(exc).__name__}")
        return []
    out: list[dict[str, Any]] = []
    seen: set[Any] = set()
    rows = text.split("\n")
    for i, line in enumerate(rows, 1):
        if not line.strip():
            continue
        try:
            ev = json.loads(line)
        except ValueError:
            if i == len(rows):
                continue                 # an unfinished last line: still being written
            unread.append(f"{ledger.WORKSPACE_EVENTS} line {i}: not JSON")
            continue
        if not isinstance(ev, dict):
            unread.append(f"{ledger.WORKSPACE_EVENTS} line {i}: not an event")
            continue
        eid = ev.get("event_id")
        if eid is not None and eid in seen:
            continue
        seen.add(eid)
        out.append(ev)
    return out


def note_id(text: str) -> str:
    return NOTE_PREFIX + hashlib.sha256(text.strip().encode("utf-8")).hexdigest()[:8]


def notes(events: list[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Each note by its ID, oldest first: its text, who wrote it and when,
    and whether it is open. A note added again after it was closed is open
    again."""
    out: dict[str, dict[str, Any]] = {}
    for ev in events:
        d = ev.get("detail") if isinstance(ev.get("detail"), Mapping) else {}
        nid = d.get("note_id")
        if not isinstance(nid, str):
            continue
        if ev.get("kind") == NOTE_ADDED:
            n = out.setdefault(nid, {"id": nid, "added": 0})
            n.update(text=str(d.get("text") or ""), by=ev.get("who"), at=ev.get("at"),
                     open=True, closed_at=None, why=None)
            n["added"] += 1
        elif ev.get("kind") == NOTE_CLOSED and nid in out:
            out[nid].update(open=False, closed_at=ev.get("at"), why=d.get("why"),
                            closed_by=ev.get("who"))
    return out


def _guarded(name: str, unread: list[str], fn: Callable[[], Any], default: Any) -> Any:
    """`fn()`, or `default` with `name` in `unread` when it fails: one part
    that can't be read never stops the rest. SystemExit counts too: the day
    check ends in one when cluster.yaml is missing."""
    try:
        return fn()
    except (Exception, SystemExit) as exc:  # noqa: BLE001 - every part is read on its own
        from ascender import unattended
        if isinstance(exc, unattended.OldFlagName):
            raise
        unread.append(f"{name}: {type(exc).__name__}")
        return default


def _yaml(path: Path) -> Any:
    import yaml
    return yaml.safe_load(path.read_text(encoding="utf-8"))


def _card(c: Mapping[str, Any]) -> str:
    return f"inbox card {c['item_id']} ({c['state']})"


def _cards(ws: Path) -> list[dict[str, Any]]:
    from ascender import inbox
    return [c for c in inbox.walk(ws) if c.get("state") != "handled"]


def _covering(cards: list[Mapping[str, Any]], pool: str, kinds: tuple[str, ...]
              ) -> list[Mapping[str, Any]]:
    return [c for c in cards if c.get("kind") in kinds and str(c.get("pool_id")) == pool]


def _rules(ws: Path) -> list[tuple[str, str, str, str]]:
    """(pool, rule, state, why) for each rule rules/fitted.yaml has off or blind."""
    path = ws / "rules" / "fitted.yaml"
    if not path.is_file():
        return []
    doc = _yaml(path)
    pools = doc.get("pools") if isinstance(doc, Mapping) else None
    if not isinstance(pools, Mapping):
        raise ValueError("no pools mapping")
    out = []
    for pid, body in sorted(pools.items(), key=lambda kv: str(kv[0])):
        rules = body.get("rules") if isinstance(body, Mapping) else None
        for rid, fit in sorted((rules or {}).items(), key=lambda kv: str(kv[0])):
            state = fit.get("state") if isinstance(fit, Mapping) else None
            if state in ("off", "blind"):
                out.append((str(pid), str(rid), str(state),
                            str(fit.get("why") or "no reason given")))
    return out


def _empty_costs(ws: Path, unread: list[str]) -> list[tuple[str, list[str]]]:
    from ascender.bootstrap import cost
    folder = ws / "cost-models"
    out = []
    for path in sorted(folder.glob("*.yaml")) if folder.is_dir() else []:
        doc = _guarded(f"cost-models/{path.name}", unread, lambda p=path: _yaml(p), None)
        if doc is None:
            continue
        left = cost.empty_values(doc)
        if left:
            out.append((path.stem, left))
    return out


def _day_folders(ws: Path) -> list[str]:
    root = ws / "snapshots"
    out = []
    for p in sorted(root.iterdir()) if root.is_dir() else []:
        try:
            if p.is_dir() and date.fromisoformat(p.name).isoformat() == p.name:
                out.append(p.name)
        except ValueError:
            continue
    return out


def _missed(ws: Path, unread: list[str]) -> dict[str, str]:
    """Each day snapshots/missed.jsonl lists, with its newest reason."""
    path = ws / "snapshots" / "missed.jsonl"
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        unread.append(f"snapshots/missed.jsonl: {type(exc).__name__}")
        return {}
    out: dict[str, str] = {}
    for i, line in enumerate(text.splitlines(), 1):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
            if not isinstance(row, dict):
                raise TypeError("not an object")
            out[str(row["day"])] = str(row.get("why") or "no reason given")
        except (ValueError, KeyError, TypeError):
            unread.append(f"snapshots/missed.jsonl line {i}: not a missed day")
    return out


def _days(ws: Path, today: date, unread: list[str]) -> dict[str, Any]:
    """The days: incomplete ones, missed and recorded later, recorded but
    never judged, and verdicts with no day folder."""
    from ascender.recorder import daily
    from ascender.snapshot import verdict as vd
    folders = _day_folders(ws)
    missed = _missed(ws, unread)
    yesterday = today - timedelta(days=1)
    start = _guarded("recording.yaml", unread, lambda: daily.recording_start(ws), None) \
        if (ws / "recording.yaml").is_file() else None

    def complete(day: str) -> bool:
        return bool(_guarded(f"snapshots/{day}", unread,
                             lambda: daily.day_complete(ws, date.fromisoformat(day)), False))

    seen = sorted(set(folders) | set(missed))
    if start is not None:
        seen = [d for d in seen if d >= start.isoformat()]
    last = min(date.fromisoformat(seen[-1]), yesterday) if seen else None
    first = start or (date.fromisoformat(seen[0]) if seen else None)
    span = []
    if first is not None and last is not None:
        d = first
        while d <= last:
            span.append(d.isoformat())
            d += timedelta(days=1)
    done = {d for d in span if complete(d)}
    lines = _guarded("tool-state/_cluster verdict ledger", unread, lambda: vd.ledger(ws), [])
    judged = {str(line.get("day")) for line in lines if isinstance(line, Mapping)}
    return {
        "incomplete": [{"day": d, "why": missed.get(d)} for d in span if d not in done],
        "missed_then_done": [{"day": d, "why": missed[d]} for d in sorted(missed)
                             if d in done],
        "not_judged": [d for d in sorted(done) if d not in judged],
        "verdict_no_folder": sorted(d for d in judged if d not in set(folders)),
    }


def _ca(ws: Path, environ: Mapping[str, str], unread: list[str]) -> list[str]:
    """Each CA variable that is set while cluster.yaml names no ca_bundle.
    Its value is never shown."""
    set_vars = [v for v in CA_VARS if environ.get(v)]
    path = ws / "cluster.yaml"
    if not set_vars or not path.is_file():
        return []
    doc = _guarded("cluster.yaml", unread, lambda: _yaml(path), None)
    if not isinstance(doc, Mapping):
        return []
    prom = doc.get("prometheus") if isinstance(doc.get("prometheus"), Mapping) else {}
    return [] if prom.get("ca_bundle") else set_vars


def _status(ws: Path, environ: Mapping[str, str], today: Optional[date],
            repo: Optional[Path], unread: list[str]) -> Optional[dict[str, Any]]:
    from ascender.bootstrap import status
    return _guarded("bootstrap status", unread,
                    lambda: status.status(ws, environ=environ, today=today, repo=repo), None)


def _hand_edits(ws: Path, events: list[dict[str, Any]],
                unread: list[str]) -> list[dict[str, Any]]:
    from ascender import owner_files
    return _guarded("the hand-edit check", unread,
                    lambda: owner_files.check(ws, events), [])


def _when(w: Optional[Mapping[str, Any]]) -> str:
    return f"{w.get('kind')} at {w.get('at')}" if w else "?"


def _edit_text(name: str, e: Mapping[str, Any]) -> str:
    tail = f" and before {_when(e['before'])}" if e["before"] else " (it is still so now)"
    return f"{name} was edited by hand after {_when(e['after'])}{tail}"


def off_path(ws: Path, *, today: Optional[date] = None) -> int:
    """How many things the records show off the normal path: the agent's
    notes, open or closed, days missed and recorded later, and hand edits
    of the owner's files. These are the report's "not the normal path" part
    and its open notes. It is the count `bootstrap status` gives in one
    line; it does not call status, and it reads local files only."""
    unread: list[str] = []
    day = today or datetime.now(timezone.utc).date()
    events = read_events(ws, unread)
    return (len(notes(events)) + len(_days(ws, day, unread)["missed_then_done"])
            + sum(len(f["edits"]) for f in _hand_edits(ws, events, unread)))


def again(ws: Path) -> str:
    """The command that makes the report again."""
    return f"ascender bootstrap report --workspace {shlex.quote(str(ws))}"


def _item(text: str, *, said: bool = False) -> dict[str, Any]:
    return {"text": text, "from": "the agent said" if said else "checked"}


def build(ws: Path, *, environ: Optional[Mapping[str, str]] = None,
          today: Optional[date] = None, repo: Optional[Path] = None,
          now: Optional[datetime] = None) -> dict[str, Any]:
    """The report, as a dict. Reads local files only; writes nothing."""
    env = dict(os.environ if environ is None else environ)
    moment = now or datetime.now(timezone.utc)
    day = today or moment.date()
    unread: list[str] = []
    parts: dict[str, list[dict[str, Any]]] = {k: [] for k, _h in PARTS}

    st = _status(ws, env, today, repo, unread)
    from ascender.bootstrap import status as smod
    for r in (st or {}).get("steps") or []:
        if r["state"] == smod.WAITING:
            parts["needs_you"].append(_item(f"{r['label']}: {r['why']}"))
        elif r["state"] == smod.DONE:
            parts["set_up"].append(_item(f"{r['label']}: {r['why']}"))
    cards = _guarded("inbox", unread, lambda: _cards(ws), [])
    for c in cards:
        parts["needs_you"].append(_item(f"{_card(c)}: {c.get('kind')}"))

    events = read_events(ws, unread)
    for n in notes(events).values():
        who = f" ({n['by']}, {n['at']})"
        if n["open"]:
            parts["in_force"].append(_item(f"{n['id']}: {n['text']}{who}", said=True))
        else:
            why = f"; closed {n['closed_at']}" + (f": {n['why']}" if n.get("why") else "")
            parts["not_normal"].append(_item(f"{n['id']}: {n['text']}{who}{why}", said=True))

    days = _days(ws, day, unread)
    for d in days["missed_then_done"]:
        parts["not_normal"].append(_item(f"day {d['day']} was missed ({d['why']}) and "
                                         "recorded later"))
    for d in days["incomplete"]:
        parts["watch"].append(_item(f"day {d['day']} is not complete"
                                    + (f" ({d['why']})" if d["why"] else "")))
    for d in days["not_judged"]:
        parts["watch"].append(_item(f"day {d} is recorded but has no verdict yet"))
    for d in days["verdict_no_folder"]:
        parts["watch"].append(_item(f"the verdict for {d} has no day folder in snapshots/"))

    for pid, rid, state, why in _guarded("rules/fitted.yaml", unread, lambda: _rules(ws), []):
        cover = _covering(cards, pid, RULE_CARD_KINDS)
        tail = f" (see {', '.join(_card(c) for c in cover)})" if cover else f": {why}"
        parts["in_force"].append(_item(f"pool {pid}: rule {rid} is {state}{tail}"))
    for pid, left in _empty_costs(ws, unread):
        parts["watch"].append(_item(f"cost-models/{pid}.yaml leaves {len(left)} value(s) "
                                    f"empty: {', '.join(left)}"))
    for var in _ca(ws, env, unread):
        parts["watch"].append(_item(f"{var} is set in this environment, but cluster.yaml "
                                    "names no prometheus.ca_bundle: the scheduled run, "
                                    "which may not have it set, may fail to reach Prometheus"))
    from ascender import owner_files
    checked = _hand_edits(ws, events, unread)
    for f in checked:
        for e in f["edits"]:
            parts["not_normal"].append(_item(_edit_text(f["file"], e)))
    loose = [f["file"] for f in checked if f["state"] == owner_files.NOT_ASCENDER]
    if loose:
        parts["watch"].append(_item("not written by Ascender's commands (no event names them): "
                                    + ", ".join(loose)))
    parts["cant_know"] = [_item(t) for t in CANT_KNOW] + [
        _item(f"whether {f['file']} was edited by hand: its last write "
              f"({_when(f['last'])}) was logged before writes logged hashes")
        for f in checked if f["state"] == owner_files.CANT_TELL]
    return {"schema": SCHEMA, "workspace": str(ws), "made_at": ledger.now_text()
            if now is None else moment.strftime("%Y-%m-%dT%H:%M:%SZ"),
            "again": again(ws),
            "parts": parts, "unread": unread}


def words(doc: Mapping[str, Any]) -> list[str]:
    out = [f"Setup report for {doc['workspace']}, made {doc['made_at']}.",
           f"Made again with: {doc['again']}"]
    for key, heading in PARTS:
        items = doc["parts"][key]
        out += ["", f"{heading}:"]
        if not items:
            out.append(f"  {NOTHING}")
        for it in items:
            said = "the agent said: " if it["from"] == "the agent said" else ""
            out.append(f"  - {said}{it['text']}")
    if doc["unread"]:
        out += ["", "Could not read (the rest is shown):"]
        out += [f"  - {u}" for u in doc["unread"]]
    return out


def write(ws: Path, doc: Mapping[str, Any]) -> Path:
    from detectors.core import files
    lines = ["# Setup report", ""] + words(doc)
    return files.atomic_write_text(ws / REPORT_FILE, "\n".join(lines) + "\n")


# --------------------------------------------------------------------------- #
# Notes
# --------------------------------------------------------------------------- #


def _secret_why(text: str, environ: Mapping[str, str]) -> Optional[str]:
    from ascender.collect import redact
    from detectors.core import safety
    if redact.scrub_text(text) != text:
        return "it looks like it holds a secret (a token, a key or a password)"
    names = safety.text_contains_secret(text, environ)
    if names:
        return f"it holds the value of ${names[0]}"
    return None


def _check_text(what: str, text: str, environ: Mapping[str, str]) -> str:
    text = (text or "").strip()
    if not text:
        raise NoteError(f"{what} is empty")
    why = _secret_why(text, environ)
    if why:
        raise NoteError(f"{what} is refused and not shown: {why}. Say what was done "
                        "without the value")
    return text


def _have(ws: Path) -> dict[str, dict[str, Any]]:
    """The notes, read the strict way a write needs: a broken events.jsonl
    stops the write."""
    try:
        return notes(ledger.read(ledger.workspace_events(ws)))
    except (OSError, ValueError):
        raise NoteError(f"the workspace's {ledger.WORKSPACE_EVENTS} can't be read; "
                        "`ascender bootstrap report` names the line") from None


def add_note(ws: Path, text: str, *, by: str = "agent",
             environ: Optional[Mapping[str, str]] = None) -> tuple[dict[str, Any], bool]:
    """(the note, written). The same text while its note is open writes nothing.
    Refused unattended."""
    from ascender import unattended
    from ascender.bootstrap import guard
    env = dict(os.environ if environ is None else environ)
    unattended.refuse_if_set("writing a setup note", env)
    text = _check_text("the note", text, env)
    nid = note_id(text)
    have = _have(ws)
    old = have.get(nid)
    if old and old["open"]:
        return old, False
    n = (old or {}).get("added", 0)
    ev = ledger.make(NOTE_ADDED, who=by, source="agent", cluster_id=guard._cluster_id(ws),
                     pool_id=ledger.CLUSTER, key=[nid, n],
                     detail={"note_id": nid, "text": text})
    ledger.append(ledger.workspace_events(ws), [ev])
    return _have(ws)[nid], True


def close_note(ws: Path, nid: str, *, why: Optional[str] = None, by: str = "agent",
               environ: Optional[Mapping[str, str]] = None) -> tuple[dict[str, Any], bool]:
    """(the note, written). A note closed already writes nothing. Refused
    unattended."""
    from ascender import unattended
    from ascender.bootstrap import guard
    env = dict(os.environ if environ is None else environ)
    unattended.refuse_if_set("closing a setup note", env)
    have = _have(ws)
    if nid not in have:
        raise NoteError(f"no note {nid}; `ascender bootstrap report` lists them")
    if not have[nid]["open"]:
        return have[nid], False
    detail: dict[str, Any] = {"note_id": nid}
    if why is not None:
        detail["why"] = _check_text("the reason", why, env)
    ev = ledger.make(NOTE_CLOSED, who=by, source="agent", cluster_id=guard._cluster_id(ws),
                     pool_id=ledger.CLUSTER, key=[nid, have[nid]["added"]], detail=detail)
    ledger.append(ledger.workspace_events(ws), [ev])
    return _have(ws)[nid], True


# --------------------------------------------------------------------------- #
# The command line
# --------------------------------------------------------------------------- #


def run_report(args: Any) -> int:
    from ascender.bootstrap import files as bfiles
    ws = bfiles._workspace(args)
    if ws is None:
        return 2
    doc = build(ws)
    if args.write:
        doc = dict(doc, written=str(REPORT_FILE))
        write(ws, doc)
    if args.json:
        print(json.dumps(doc, indent=1))
    else:
        for line in words(doc):
            print(line)
        if args.write:
            print(f"\nSaved to {REPORT_FILE}.")
    return 0


def run_note(args: Any) -> int:
    from ascender import unattended
    from ascender.bootstrap import files as bfiles
    ws = bfiles._workspace(args)
    if ws is None:
        return 2
    try:
        if args.note_command == "add":
            n, new = add_note(ws, args.text, by=args.by)
            print(f"noted: {n['id']}" if new else f"already noted, and open: {n['id']}; "
                  "nothing was written")
        else:
            n, new = close_note(ws, args.note_id, why=args.why, by=args.by)
            print(f"closed: {n['id']}" if new else f"closed already: {n['id']}; "
                  "nothing was written")
        return 0
    except (NoteError, ledger.EventError, unattended.Refused, OSError) as exc:
        print(f"STOPPED: {exc}")
        return 1


def add_parser(sub: Any) -> None:
    r = sub.add_parser("report", help="what setup did, from the workspace's records: what "
                                      "needs you, what was not the normal path, what is still "
                                      "in force, what is set up and what to watch (reads local "
                                      "files only; not `ascender report`, which counts the "
                                      "loop's metrics)")
    r.add_argument("--workspace", default=None,
                   help="the workspace folder (default: $ASCENDER_WORKSPACE)")
    r.add_argument("--json", action="store_true", help="the same, as JSON")
    r.add_argument("--write", action="store_true",
                   help=f"also save it to {REPORT_FILE} in the workspace")
    r.set_defaults(func=run_report)
    n = sub.add_parser("note", help="the agent writes down a setup step it did outside "
                                    "Ascender's commands, or closes one; the report shows "
                                    "notes as \"the agent said\"")
    nsub = n.add_subparsers(dest="note_command", required=True)
    a = nsub.add_parser("add", help="add a note (one event; the same open note twice "
                                    "writes nothing)")
    a.add_argument("--text", required=True, help="what was done, in plain words, with no "
                                                 "secret in it")
    c = nsub.add_parser("close", help="close a note: what it says is no longer in force")
    c.add_argument("note_id", help="the note's ID, as the report shows it")
    c.add_argument("--why", default=None, help="why it is closed (optional)")
    for p in (a, c):
        p.add_argument("--workspace", default=None,
                       help="the workspace folder (default: $ASCENDER_WORKSPACE)")
        p.add_argument("--by", default="agent", help="who writes it (default: agent)")
        p.set_defaults(func=run_note)

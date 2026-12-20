"""Where a finding is held although its next step is allowed: stuck, or
waiting for data (owner, 2026-12-04).

Before this, the map said a finding was "moving on by itself" whenever the
scheduled run was allowed to do its next step. Nothing checked whether the
step worked. So a finding whose step refused the same way on every run
still looked healthy. Two holds fix that, both modelled on `parked`
(versions.park_check): held while the evidence is the same, let go once it
changes. Neither writes an inbox item or tells the owner (`ascender move-on
notify`): the map and the page are enough (owner's decision).

**Stuck.** When a step command of `ascender case` refuses (open, floor,
plan, draft, verdict, action, ask-launch, sync, rung3, finish-reopen, and
a step of the cheap loop at the study (a leads update that names "ran";
no other leads update), or `ascender sim twin|traffic|check` can't do its
box of a rung 2 run (exit 2): the ones
`ascender move-on` names), run_cli records a `step-stopped` event in the
finding's events.jsonl: the step, the refusal text, the time, the stage,
the newest snapshot day and the sha256 of repos.yaml and of cluster.yaml
(`record_refusal`).
Only a real "can't do this step" is recorded: the step must be the one
`ascender move-on` offers this session now. So a permission refusal writes
nothing: an owner-only command refused unattended (unattended.Refused, never
caught here), and a step the standing rule doesn't cover (move-on already
stops it as "session"). Then `ascender move-on` stops the finding as
`stuck` (`stuck`) until any of these:

    a later event on the finding (not another step-stopped, and not a note)
    repos.yaml changed (or was added or removed)
    cluster.yaml changed (a step that waits on a pool setting, such as the
        pool twin's server_label, issue #252; a refusal recorded before
        cluster.yaml was recorded is not cleared by it)
    a newer snapshot day was saved
    the finding is at another step or stage

After that, the step is offered again; if it refuses again, it is stuck again.

A step that runs without error but changes nothing is stuck too
(`record_no_change`): it wrote no event, left case.json as it was, and
`ascender move-on` still offers the same step. Sync is left out: while a
test runs, a sync that copies nothing new is normal.

**Waiting for data.** `ascender case wait-for ID --day D [--day D2] --why W`
records that the finding waits until each day's snapshot is saved
(snapshots/D/snapshot.json): its `wait_data` field, and a `waits-for-data`
event (`wait_for`). It records a wait, not an owner's choice, so it may run
unattended; only the main session runs it (the two-writer rule, as for
every command that records a step). While a day is missing, `ascender
move-on` stops the finding as `waiting-data` (`waiting`); once all are
saved, the wait ends by itself and the step is offered again. `--clear`
ends it sooner. The case's `due` list was not used: when a `due` day comes,
the tick writes an inbox item, and a wait must not ask anyone.

**Waiting for a setup fix** (cheap-step rules, phase 1). `ascender case
ask-setup ID --need N --why W` (ascender.cases.stages.ask_setup) records
that a step can't be done until something on the host or in its access is
fixed (the finding's `wait_setup` field), and writes one `setup` item for
the owner (ascender.preflight). `setup_hold` holds the finding in the stuck
state (stop `stuck`, its hold marked `setup`), saying "it waits for a setup
fix", until the newest preflight (`preflight.json`) says the ability is
ready (for capture: with the env var the wait names). Then the hold is
gone, and the step is offered again: the scheduled run's `ascender
preflight` (move-on names it in "first" while a finding waits) ends the
wait itself, and so does the owner's `fixed` answer. A metrics key that
ran out or has no access shows in the preflight as not ready, so its wait
needs no `--seen`. A wait whose step saw the problem itself (`--seen`: say,
a log-read login that was refused, or a permission the preflight does not
test) needs the owner's `fixed` too, since the preflight can't see it. So
does a wait asked with `--seen` on a `--no-probe` run (that run did not try
the key). A wait holds only at the stage it was asked at.

Reads only, except `record_refusal` and `wait_for`. Imports nothing heavy
at the top: ascender.moving_on asks `stuck` and `waiting` for every finding.
"""
from __future__ import annotations

import hashlib
import re
from datetime import date
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ascender import ledger
from ascender.cases import store

STEP_STOPPED = "step-stopped"
WAITS_FOR_DATA = "waits-for-data"
WAIT_ENDED = "wait-for-data-ended"
#: Event kinds after a step-stopped that do not count as a change: another
#: refusal (the newest one is the one read), and notes (Ascender's notes are
#: a file today and write no event; the kinds are here so a later note event
#: can't clear a stuck finding by itself).
NOT_A_CHANGE = (STEP_STOPPED, "note", "notes", "guide-notes")
#: Each step command of `ascender case`, and the steps of `ascender move-on`
#: it records (moving_on.COMMANDS).
COMMAND_STEPS: dict[str, tuple[str, ...]] = {
    "open": ("open",), "plan": ("plan",), "draft": ("study", "collect", "draft"),
    "verdict": ("verdict",), "action": ("action",), "ask-launch": ("launch",),
    "sync": ("sync",), "rung3": ("rung3",), "finish-reopen": ("finish-reopen",),
    "floor": ("floor",),
    # A loop step of the cheap loop (ascender.cases.loop): a leads update
    # whose file names "ran". Only such an update is run as this step
    # command (leads.add_case_commands), so a refused loop step holds the
    # finding; any other leads update holds nothing, as before the loop.
    "leads": ("study",),
    # The boxes before a rung 2 round's `blis` run (issue #209): `ascender sim
    # twin|traffic|check` records its "can't do it" (exit 2) the same way. The
    # keys have a space, as no `ascender case` command does: `ascender case
    # sim-check` (BLIS's proof that a lead's setting has no effect) is another
    # command, asked during the study, and its refusal is an answer ("not no
    # effect"), not a stuck step, so it records nothing.
    "sim twin": ("twin",), "sim traffic": ("traffic",), "sim check": ("check",),
}
#: Steps whose quiet run is normal, so it is never recorded as "nothing changed".
QUIET_OK = ("sync",)
NO_CHANGE = ("it ran without an error, but nothing changed: it wrote no event, the "
             "finding's record is the same, and the same step is next again")
#: The longest refusal text kept in the event (the rest is cut, and says so).
MAX_REFUSAL = 2000
_MONTHS = ("Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec")


class HoldError(store.CaseError):
    pass


# --------------------------------------------------------------------------- #
# Small readers
# --------------------------------------------------------------------------- #


def day_text(day: Any) -> str:
    """"Dec 4" from "2026-12-04" (the text itself when it is not a day)."""
    d = str(day or "")
    try:
        date.fromisoformat(d[:10])
        return f"{_MONTHS[int(d[5:7]) - 1]} {int(d[8:10])}"
    except (ValueError, IndexError):
        return d


def _and(words: Sequence[str]) -> str:
    words = list(words)
    if len(words) <= 1:
        return "".join(words)
    return ", ".join(words[:-1]) + " and " + words[-1]


def snapshot_saved(ws: Path, day: str) -> bool:
    """The day's snapshot is saved: snapshots/DAY/snapshot.json is a file
    (the recorder writes it last)."""
    return (Path(ws) / "snapshots" / str(day) / "snapshot.json").is_file()


def newest_day(ws: Path) -> Optional[str]:
    """The newest snapshot day saved (a dated folder with a snapshot.json)."""
    root = Path(ws) / "snapshots"
    if not root.is_dir():
        return None
    days = sorted(p.parent.name for p in root.glob("*/snapshot.json")
                  if p.parent.name[:1].isdigit())
    return days[-1] if days else None


def repos_sha256(ws: Path) -> Optional[str]:
    """The sha256 of repos.yaml's bytes, or None when there is none."""
    from ascender.cases import versions
    p = Path(ws) / versions.REPOS_FILE
    try:
        return hashlib.sha256(p.read_bytes()).hexdigest()
    except OSError:
        return None


def cluster_sha256(ws: Path) -> Optional[str]:
    """The sha256 of cluster.yaml's bytes, or None when there is none."""
    try:
        return hashlib.sha256((Path(ws) / "cluster.yaml").read_bytes()).hexdigest()
    except OSError:
        return None


def evidence(ws: Path) -> dict[str, Any]:
    """What a stuck finding waits to change: the newest snapshot day,
    repos.yaml and cluster.yaml."""
    return {"newest_day": newest_day(ws), "repos_sha256": repos_sha256(ws),
            "cluster_sha256": cluster_sha256(ws)}


def _changed(d: Mapping[str, Any], now: Mapping[str, Any]) -> bool:
    """Whether the evidence of a step-stopped event `d` differs from `now`.
    An event saved before cluster.yaml was recorded has no cluster_sha256;
    cluster.yaml is not compared for it."""
    if d.get("newest_day") != now["newest_day"] or d.get("repos_sha256") != now["repos_sha256"]:
        return True
    return "cluster_sha256" in d and d.get("cluster_sha256") != now["cluster_sha256"]


#: Refusals said in fewer words, for the top part's short reason. The full
#: text is on the finding's card.
_SHORT = ((re.compile(r"no repo in repos\.yaml holds component '([^']+)'"),
           lambda m: f'no code repo for "{m.group(1)}"'),)


def short_reason(refusal: str) -> str:
    """A refusal in a few words: a known one in plain words, else its first
    part, cut at a word near 60 characters."""
    text = " ".join(str(refusal or "").split())
    for rx, said in _SHORT:
        m = rx.search(text)
        if m:
            return said(m)
    text = re.sub(r"^[\w.-]+: ", "", text)          # "oak-1: ..." -> "..."
    text = re.split(r"(?<=[.;])\s", text, maxsplit=1)[0].rstrip(".;")
    if len(text) > 60:
        text = text[:60].rsplit(" ", 1)[0] + "..."
    return text or "its step refused"


# --------------------------------------------------------------------------- #
# Stuck
# --------------------------------------------------------------------------- #


def _newest_stop(events: Sequence[Mapping[str, Any]]) -> tuple[Optional[Mapping[str, Any]],
                                                              list[Mapping[str, Any]]]:
    """The newest step-stopped event, and the events after it."""
    for i in range(len(events) - 1, -1, -1):
        if events[i].get("kind") == STEP_STOPPED:
            return events[i], list(events[i + 1:])
    return None, []


def stuck(ws: Path, case: Mapping[str, Any], step: Optional[str],
          events: Optional[Sequence[Mapping[str, Any]]] = None) -> Optional[dict[str, Any]]:
    """Whether the finding is stuck at `step`: its newest step-stopped event
    is for this step and stage, and nothing changed since (no later event
    other than NOT_A_CHANGE, the same repos.yaml and cluster.yaml, no newer
    snapshot day).
    Then {kind: "stuck", step, refusal, short, since, why, clears}; else
    None. Reads only."""
    if not step:
        return None
    if events is None:
        try:
            events = store.LocalWorkQueue(ws).events(case["case_id"])
        except (OSError, ValueError, KeyError):
            return None
    ev, later = _newest_stop(events)
    if ev is None:
        return None
    d = ev.get("detail") or {}
    if d.get("step") != step or d.get("stage") != case.get("stage"):
        return None
    if any(e.get("kind") not in NOT_A_CHANGE for e in later):
        return None
    if _changed(d, evidence(ws)):
        return None
    refusal = str(d.get("refusal") or "it refused, and said nothing more")
    since = str(ev.get("at") or "")
    return {"kind": "stuck", "step": step, "command": d.get("command"), "refusal": refusal,
            "short": short_reason(refusal), "since": since,
            "why": f"its last try refused ({day_text(since)}): {refusal}",
            "clears": stuck_clears(d.get("newest_day"))}


def refused_since(ws: Path, case: Mapping[str, Any], step: str,
                  events: Optional[Sequence[Mapping[str, Any]]] = None
                  ) -> Optional[dict[str, Any]]:
    """Whether `step` was refused at the finding's stage since the newest
    snapshot day, repos.yaml and cluster.yaml: its newest step-stopped event
    for this step and stage has the same evidence as now, whatever came
    after it. stuck()
    clears with any later change to the finding; a step tried between the
    study's own steps (a rung 1 study's pool twin, issue #209) asks this
    instead, so it is tried at most once per new day, repos.yaml or cluster.yaml.
    {refusal, short, since}, or None. Reads only."""
    if events is None:
        try:
            events = store.LocalWorkQueue(ws).events(case["case_id"])
        except (OSError, ValueError, KeyError):
            return None
    for ev in reversed(list(events)):
        d = ev.get("detail") or {}
        if ev.get("kind") != STEP_STOPPED or d.get("step") != step \
                or d.get("stage") != case.get("stage"):
            continue
        if _changed(d, evidence(ws)):
            return None
        refusal = str(d.get("refusal") or "it refused, and said nothing more")
        return {"refusal": refusal, "short": short_reason(refusal),
                "since": str(ev.get("at") or "")}
    return None


def stuck_clears(day: Optional[str]) -> str:
    """What lets a stuck finding go on, in plain words."""
    newer = f"one newer than {day_text(day)}" if day else "the first one"
    return ("Ascender tries the step again by itself once something changes: a change to "
            "the finding, a change to repos.yaml (the file that names the code repos) or to "
            "cluster.yaml (the pools and their settings), or "
            f"a new day's snapshot (the daily recording of the cluster's data; {newer}). "
            "Fix what the refusal says, and the next run tries again.")


def _offers(ws: Path, case_id: str, command: str,
            environ: Optional[Mapping[str, str]]) -> Optional[dict[str, Any]]:
    """moving_on's entry for this finding when it offers this command's step
    to this session now (or holds it as stuck at that step, or, for sync,
    runs a test); else None."""
    from ascender import moving_on
    steps = COMMAND_STEPS[command]
    doc = moving_on.next_steps(ws, case_id=case_id, environ=environ)
    for e in doc["findings"]:
        if e["case_id"] != case_id:
            continue
        hold = e.get("hold") or {}
        if e.get("may_go_on") and e.get("step") in steps:
            return e
        if e.get("stop") == "stuck" and hold.get("step") in steps:
            return e
        if command == "sync" and e.get("stop") == "running":
            return dict(e, step="sync")
    return None


def record_refusal(ws: Path, case_id: str, command: str, refusal: str, *, by: str,
                   environ: Optional[Mapping[str, str]] = None) -> Optional[dict[str, Any]]:
    """Record a step command's refusal as a step-stopped event, when it is a
    real "can't do this step": `ascender move-on` offers this step to this
    session now. Returns the event, or None when nothing was recorded (not a
    step command, no such finding, or move-on does not offer the step: a
    permission refusal, a step the session ran out of turn, or a finding
    already done)."""
    from ascender import moving_on
    if command not in COMMAND_STEPS:
        return None
    ws = Path(ws)
    q = store.LocalWorkQueue(ws)
    try:
        case = q.get(case_id)
    except (store.CaseError, OSError, ValueError):
        return None
    try:
        e = _offers(ws, case_id, command, environ)
    except moving_on.MoveOnError:
        return None
    if e is None:
        return None
    text = " ".join(str(refusal or "").split())
    if len(text) > MAX_REFUSAL:
        text = text[:MAX_REFUSAL] + " [cut]"
    step = (e.get("hold") or {}).get("step") if e.get("stop") == "stuck" else e["step"]
    from ascender import unattended
    detail = {"step": step, "command": command, "refusal": text, "stage": case.get("stage"),
              "unattended": unattended.is_set(environ), **evidence(ws)}
    ev = ledger.make(STEP_STOPPED, who=str(by or "agent session"), source="agent",
                     cluster_id=case["cluster_id"], pool_id=case["pool_id"], case_id=case_id,
                     detail=detail)
    q.add_events(case_id, [ev])
    return ev


def before_step(ws: Path, case_id: str) -> Optional[tuple[int, Optional[str]]]:
    """What a step may change, read before it runs: how many events the
    finding has, and the sha256 of its case.json. None when unreadable."""
    try:
        n = len(store.LocalWorkQueue(ws).events(case_id))
        p = store.case_dir(ws, case_id) / store.CASE_FILE
        return n, hashlib.sha256(p.read_bytes()).hexdigest()
    except (OSError, ValueError):
        return None


def record_no_change(ws: Path, case_id: str, command: str,
                     before: Optional[tuple[int, Optional[str]]], *, by: str,
                     environ: Optional[Mapping[str, str]] = None) -> Optional[dict[str, Any]]:
    """After a step ran without error: when it changed nothing (the same
    events and case.json as `before`) and move-on offers the same step
    again, record it as stuck (NO_CHANGE), as for a refusal. Else None."""
    if command in QUIET_OK or before is None or before_step(ws, case_id) != before:
        return None
    return record_refusal(ws, case_id, command, NO_CHANGE, by=by, environ=environ)


# --------------------------------------------------------------------------- #
# Waiting for a setup fix
# --------------------------------------------------------------------------- #

#: The few words a finding held for a setup fix shows (the map's top part).
SETUP_SHORT = "waits for a setup fix"


def setup_hold(ws: Path, case: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """Whether the finding waits for a setup fix: it has a `wait_setup`
    asked at the stage it is at now (preflight.wait_of), and no preflight
    since lets it go (preflight.lets_go: ready for the env var the wait
    names; a wait whose step saw the problem itself also needs the owner's
    `fixed`). Then {kind: "stuck", setup: the ability, item_id, why, short,
    reason, since, clears}; else None. Reads only (preflight.json and the
    case)."""
    from ascender import preflight
    w = preflight.wait_of(case)
    if w is None:
        return None
    need = str(w["need"])
    ab = preflight.ability(ws, need, w.get("token_env"))
    if preflight.lets_go(ab, w):
        return None
    words = preflight.ABILITY_WORDS.get(need, need)
    reason = " ".join(str(w.get("why") or "").split()) or "no reason given"
    iid = w.get("item_id")
    item = f"setup item {iid}" if iid else "the setup item"
    if w.get("seen") and w.get("owner_fixed"):
        found = f"the step saw: {str(w['seen']).rstrip('.')}"
        clears = (f"The owner said it is fixed, but Ascender's check (`ascender preflight`) "
                  f"still says {need} is not ready here. It ends by itself once the check "
                  f"says {need} is ready: each scheduled run checks again. To end the wait "
                  f"sooner: `ascender case ask-setup {case['case_id']} --clear --why W`.")
    elif w.get("seen"):
        found = f"the step saw: {str(w['seen']).rstrip('.')}"
        clears = (f"The step saw this itself, and Ascender's check (`ascender preflight`) "
                  f"can't see it. It ends once the owner fixes it and answers {item} `fixed`, "
                  f"and the check says {need} is ready. To end the wait sooner: `ascender "
                  f"case ask-setup {case['case_id']} --clear --why W`.")
    else:
        found = str((ab or {}).get("why") or "no preflight has checked it yet").rstrip(".")
        clears = (f"Ends by itself once Ascender's check (`ascender preflight`) says "
                  f"{need} is ready: fix what {item} says. Each scheduled run checks "
                  f"again; answering the item `fixed` checks at once. To end the wait "
                  f"sooner: `ascender case ask-setup {case['case_id']} --clear --why W`.")
    return {"kind": "stuck", "setup": need, "item_id": iid, "short": SETUP_SHORT,
            "reason": reason, "since": w.get("at"), "token_env": w.get("token_env"),
            "why": f"it waits for a setup fix: {words} is not ready ({found}). {reason}",
            "clears": clears}


# --------------------------------------------------------------------------- #
# Waiting for data
# --------------------------------------------------------------------------- #


def _days(wait: Mapping[str, Any]) -> list[str]:
    return [str(d) for d in wait.get("days") or [] if d]


def waiting(ws: Path, case: Mapping[str, Any]) -> Optional[dict[str, Any]]:
    """Whether the finding waits for data: it has a wait (`wait_data`) and a
    day it names has no snapshot saved yet. Then {kind: "waiting-data",
    days, missing, why, reason, since, clears}; else None. Reads only."""
    w = case.get("wait_data")
    if not isinstance(w, Mapping):
        return None
    days = _days(w)
    missing = [d for d in days if not snapshot_saved(ws, d)]
    if not missing:
        return None
    until = _and([day_text(d) for d in missing])
    reason = " ".join(str(w.get("why") or "").split()) or "no reason given"
    return {"kind": "waiting-data", "days": days, "missing": missing,
            "short": f"until {until} {'is' if len(missing) == 1 else 'are'} saved",
            "reason": reason, "since": w.get("at"),
            "why": (f"it waits for the snapshot of {until} (the daily recording of the "
                    f"cluster's data) before its next step: {reason}"),
            "clears": (f"Ends by itself once the snapshot of {until} is saved; then Ascender "
                       f"does the next step. To end it sooner: `ascender case wait-for "
                       f"{case['case_id']} --clear --why W`.")}


def wait_for(ws: Path, case_id: str, *, days: Sequence[str], why: str, by: str
             ) -> dict[str, Any]:
    """Record that the finding waits until each day's snapshot is saved.
    Refused: a finding that is done, a day that is not YYYY-MM-DD, no
    reason, or every day already saved (then there is nothing to wait for:
    go on with the step). A new wait replaces the old one. May run
    unattended: it records a wait, not an owner's choice."""
    ws = Path(ws)
    why = " ".join(str(why or "").split())
    if not why:
        raise HoldError("say why it waits (--why)")
    days = list(dict.fromkeys(str(d).strip() for d in days or []))
    if not days:
        raise HoldError("say which day's snapshot it waits for (--day YYYY-MM-DD)")
    for d in days:
        try:
            if date.fromisoformat(d).isoformat() != d:
                raise ValueError(d)
        except ValueError:
            raise HoldError(f"{d!r} is not a day: give YYYY-MM-DD") from None
    q = store.LocalWorkQueue(ws)
    case = q.get(case_id)
    if case.get("status") != "open":
        raise HoldError(f"finding {case_id} is done ({store.ended_words(case)}); nothing waits")
    missing = [d for d in days if not snapshot_saved(ws, d)]
    if not missing:
        raise HoldError("the snapshot of " + _and([day_text(d) for d in days])
                        + (" is" if len(days) == 1 else " are") + " already saved, so there "
                        "is nothing to wait for: go on with the step. Nothing was recorded.")
    at = ledger.now_text()
    case["wait_data"] = {"days": sorted(days), "why": why, "by": str(by), "at": at}
    q.save(case)
    q.add_events(case_id, [ledger.make(
        WAITS_FOR_DATA, who=str(by), source="agent", cluster_id=case["cluster_id"],
        pool_id=case["pool_id"], case_id=case_id, at=at,
        detail={"days": sorted(days), "why": why})])
    return {"case": case, "missing": missing, "wait": waiting(ws, case)}


def clear_wait(ws: Path, case_id: str, *, why: str, by: str) -> dict[str, Any]:
    """End a finding's wait for data before its day is saved (say, the day
    will never be recorded). Refused when it waits for nothing."""
    ws = Path(ws)
    why = " ".join(str(why or "").split())
    if not why:
        raise HoldError("say why the wait ends (--why)")
    q = store.LocalWorkQueue(ws)
    case = q.get(case_id)
    old = case.get("wait_data")
    if not old:
        raise HoldError(f"finding {case_id} waits for no data; nothing to end")
    case["wait_data"] = None
    q.save(case)
    q.add_events(case_id, [ledger.make(
        WAIT_ENDED, who=str(by), source="agent", cluster_id=case["cluster_id"],
        pool_id=case["pool_id"], case_id=case_id,
        detail={"days": list(old.get("days") or []), "why": why})])
    return {"case": case}

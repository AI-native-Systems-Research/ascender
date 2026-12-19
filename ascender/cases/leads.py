"""The finding's leads list (the cheap-loop plan, phase 3).

Each finding keeps one list of possible causes, and the list changes as
the evidence comes in. The agent writes it at the first plan, from the
floor's facts (floor.json) and its own reading, and it carries over from
round to round: it lives with the finding, not with a study.

    cases/ID/leads.json   the list now
    cases/ID/events.jsonl one `leads-updated` event per update (the
                          agent's) and one `leads-owner` event per pin or
                          veto (the owner's): the list's history

**A lead** is a place to look:

    id      a number; a lead keeps it for good
    look    where to look
    shows   what it would show, either way
    uses    the data or code it reads
    cost    saved-data | code | capture | simulator | spotlights | person
    likely  high | medium | low
    saw     what the study saw that points there
    kind    the kind of cause: traffic | hardware | router |
            software-settings | measurement
    state   open | ruled-in | ruled-out | set-aside | blocked
    why     why it is in that state (needed for every state but open)
    evidence  [{file, value}]: the file that holds the evidence, and the
            value in it (a path inside the study, or a snapshot file by
            its absolute path, as an answer's claim cites it)
    blocked one of BLOCKED, when the state is blocked; `days` with
            day-not-saved (YYYY-MM-DD), `need` with needs-setup (one of
            preflight.ABILITIES; `token_env` and `seen` as for ask-setup)
    setting, module, look_for   optional, for the study's exits
            (ascender.cases.exits): the one setting a software-settings
            lead would change; the folder or file in the checkout a code
            lead points at, and what to look for there

The list is in the order Ascender would do it, best first. The owner may
pin a lead to the top or veto one, with `ascender case leads ID --pin N
--who W` (or `--veto N`, `--clear N`), or by writing `pin lead N` or
`veto lead N` in the note of an answer (a try-again, a plan sent back).
The agent's updates keep pins and vetoes as they are: a pinned lead
stays on top, a vetoed one stays last, and its state does not change
until the owner clears it.

**Each update** (`ascender case leads ID --file F`) is checked against the
last version before anything is written:

- a lead moved to ruled-in or ruled-out cites a file that holds the
  evidence, by the same check as the answer's claims
  (ascender.investigation.validate_answer: the file is there, a snapshot
  file matches its snapshot.json, the file holds the value, and a code
  citation under citations/ matches its source). Every item it cites is
  checked, also one it cited before (the file may have changed since);
  on other leads, evidence that is new is checked;
- once a list exists, an old lead carries its id: a lead with no id is a
  new lead, and one whose `look` is an old lead's (spelled another way, or
  not) is refused with the id to give it. The first list needs no ids. An
  old row with no id (a hand-edited file) is kept by its look, as before;
- a ruled-out lead comes back only with evidence it has not cited yet.
  One citation is one file and value however they are spelled
  ("./checks/1.json" or the full path; 1.02 or "1.02"), and a new lead
  (with an id of its own) whose `look` is a ruled-out lead's is that lead;
- an update or a mark is refused when leads.json is there but can't be
  read, or is gone while the finding's events say it had a list
  (last_version): starting over would lose the old leads;
- a lead is never dropped from the list: it changes state instead;
- the first list covers at least two kinds of cause, unless the floor or
  the agent's own checks already ruled the others out
  (`kinds_ruled_out`: each other kind, why, and the file that shows it);
- `blocked: day-not-saved` holds the finding until the day is saved
  (ascender.cases.holds.wait_for, as `ascender case wait-for`), with
  every other day the finding already waits for;
  `blocked: needs-setup` writes the setup item and holds the finding
  (ascender.cases.stages.ask_setup, as `ascender case ask-setup`), one
  fix at a time: a lead blocked on another fix is asked for at the next
  update after the finding's setup wait ends (move-on names that update:
  setup_not_asked);
- a vetoed lead holds nothing (Ascender does not run it), and a new lead
  that is a ruled-out lead again is refused (that lead comes back by its
  id); kinds ruled out stay ruled out, and each of their cited files
  records the study it was cited from (`root`), so the Spotlights exit
  checks it again from there (kind_ruled_out_problem).

**A loop step** (ascender.cases.loop). In a rung 1 study, an update that
names the lead it ran (`"ran": N`) is one step of the cheap loop. Before
anything is written, it checks that the plan's scope is as approved
(stages.check_scope) and that the loop may run that lead now. Then it is
counted in case.json's `loop`, added to the plan's step log, and written as
one `loop-step` event. A step that changes nothing on the list (no lead
changed state, no new citation, no new lead, no new `kinds_ruled_out`
entry) is refused, and no step is counted. The step record keeps what it
settled (loop.step_did), and the loop stops after a step that cited no new
fact and settled nothing (loop.useful). While the loop runs, an update
without "ran" may only add open leads, mark leads blocked, and add a
`kinds_ruled_out` entry that cites only files the list already cites; a
lead new in any update is not ruled in or out yet (loop.check_update).
Only a loop step is a step command for the stuck state: any other update
that refuses, or sends the same list, holds nothing.

An update may run unattended: it records the agent's own list, not the
owner's choice. A pin or a veto is the owner's: chat refuses it when the
session is unattended.

Imports nothing heavy at the top: ascender.guide reads the list for the
map.
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
from datetime import date
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from ascender import ledger
from ascender.cases import store

SCHEMA = "leads/1"
LEADS_FILE = "leads.json"
#: The events (ascender/report.py lists them).
LEADS_EVENT = "leads-updated"
OWNER_EVENT = "leads-owner"
#: What each lead costs, in plain words. The first two are free reads: the
#: loop does them, and never offers them to the owner.
COSTS = {
    "saved-data": "free: reads data Ascender already saved",
    "code": "free: reads code Ascender can check out",
    "capture": "a read-only capture from the cluster (needs your go, or the standing rule)",
    "simulator": "a simulator run (needs its own go, and costs what its card says)",
    "spotlights": "a Spotlights search of the code (needs your go)",
    "person": "a person who knows (a question for you)",
}
LIKELY = {"high": "seems likely", "medium": "maybe", "low": "less likely"}
KINDS = {
    "traffic": "the traffic (load, prompt length, the senders' mix)",
    "hardware": "the servers' hardware (GPUs, nodes)",
    "router": "the router",
    "software-settings": "the software and its settings",
    "measurement": "what is counted (how it is measured)",
}
STATES = {"open": "open", "ruled-in": "ruled in", "ruled-out": "ruled out",
          "set-aside": "set aside", "blocked": "blocked"}
#: States that need a cited file.
CITED_STATES = ("ruled-in", "ruled-out")
BLOCKED = {
    "day-not-saved": "a day it needs is not saved yet",
    "not-collected-and-not-capturable": "no saved data has it, and no tool here can collect it",
    "needs-person": "only a person knows it",
    "needs-go": "it needs your go",
    "needs-setup": "it needs a setup fix first",
}
#: Every lead names these, each in plain words.
FIELDS = ("look", "shows", "uses", "cost", "likely", "saw", "kind")
#: What a lead may name for the study's exits (ascender.cases.exits):
#: `setting`, the one setting a software-settings lead would change (the
#: simulator and rung 3 exits, and an idea named as untested), and `value`,
#: the value the change would set (sim_check warns when BLIS was not tested
#: on it, and a router setting needs it); `module`, the folder or file in the
#: checkout a code lead points at (slash-form, from the checkout's top), and
#: `look_for`, what to look for there (the Spotlights exit). Optional, one
#: line each.
EXIT_FIELDS = ("setting", "value", "module", "look_for")
MIN_KINDS = 2
#: The owner's marks on a lead.
MARKS = ("pin", "veto")
#: "pin lead 2", "veto lead 3", "unpin lead 2", "unveto lead 3" in an owner's note.
_NOTE_MARK = re.compile(r"\b(un)?(pin|veto)\s+lead\s+#?(\d+)\b[.,;]?", re.I)
#: A "not" just before a mark: "don't pin lead 2" is not a pin.
_NOT_BEFORE = re.compile(r"\b(?:don['\u2019]?t|do not|never|not|no)\s*$", re.I)


class LeadsError(store.CaseError):
    pass


#: A loop step ("ran") that changes nothing on the list is refused.
EMPTY_STEP = ("leads: this loop step changes nothing on the list: no lead changed state, "
              "none cites a new fact, no lead is new, and no kind of cause is newly ruled "
              "out. Check each lead's id: an old lead keeps its id (\"id\": N). A step that "
              "found nothing either way sets its lead aside (or marks it blocked) and says "
              "why in \"after\". Nothing was written, and no loop step was counted")


def one_line(v: Any) -> str:
    """The text on one line, its spaces collapsed ("" for None)."""
    return " ".join(str(v if v is not None else "").split())


def leads_path(ws: Path, case_id: str) -> Path:
    return store.case_dir(ws, case_id) / LEADS_FILE


def read(ws: Path, case_id: str) -> Optional[dict[str, Any]]:
    """The finding's leads list now, or None when it has none (or the file
    can't be read: the map must not fail on it)."""
    try:
        p = leads_path(ws, case_id)
    except (store.CaseError, OSError, ValueError):
        return None
    try:
        doc = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, Mapping) or not isinstance(doc.get("leads"), list):
        return None
    # A lead that is not an object is left out: the map and the page read
    # each lead's fields.
    return dict(doc, leads=[x for x in doc["leads"] if isinstance(x, Mapping)])


def last_version(ws: Path, case_id: str, q: Optional[store.LocalWorkQueue] = None
                 ) -> Optional[dict[str, Any]]:
    """The list an update or a mark is checked against. None only when the
    finding never had one. A file that is there but can't be read, or one
    that is gone while the finding's events say it had a list, is refused:
    starting over would lose the old leads (the ruled-out ones too) and
    skip the checks."""
    p = leads_path(ws, case_id)
    where = f"cases/{case_id}/{LEADS_FILE}"
    restore = ("The list's history is in the finding's events.jsonl. Put the file back "
               "(say, from a backup), then try again. Nothing was written.")
    if p.exists():
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise LeadsError(f"leads: {where} can't be read ({exc}). {restore}") from None
        if not isinstance(doc, Mapping) or not isinstance(doc.get("leads"), list) \
                or not all(isinstance(x, Mapping) for x in doc["leads"]):
            raise LeadsError(f"leads: {where} is not a leads list (an object with \"leads\", "
                             f"a list of leads). {restore}")
        return dict(doc)
    q = q or store.LocalWorkQueue(Path(ws))
    if any(e.get("kind") in (LEADS_EVENT, OWNER_EVENT) for e in q.events(case_id)):
        raise LeadsError(f"leads: {where} is gone, but finding {case_id} had a leads list. "
                         f"{restore}")
    return None


def list_problem(ws: Path, case_id: str) -> Optional[str]:
    """Why the finding's leads list can't be read though it had one (the
    file is broken, or gone while the events say it had a list), or None
    (it can be read, or it never had one). A list not read is not "no
    list": a gate that asks "are the leads closed?" must refuse on it."""
    try:
        last_version(ws, case_id)
    except LeadsError as exc:
        return str(exc).removeprefix("leads: ")
    return None


def load_file(path: Any) -> dict[str, Any]:
    """`--file F` (JSON)."""
    try:
        doc = json.loads(Path(str(path)).read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise LeadsError(f"leads: can't read {path}: {exc}") from None
    if not isinstance(doc, Mapping):
        raise LeadsError("leads: give a JSON object with \"leads\" (a list)")
    return dict(doc)


# --------------------------------------------------------------------------- #
# The order, the top lead
# --------------------------------------------------------------------------- #


def mark_of(lead: Mapping[str, Any]) -> Optional[str]:
    """"pin", "veto" or None: the owner's mark on the lead."""
    m = lead.get("owner")
    return str(m.get("mark")) if isinstance(m, Mapping) and m.get("mark") in MARKS else None


def ranked(leads: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Pinned leads first (the oldest pin first), then the rest in the
    agent's order, vetoed leads last."""
    leads = [dict(x) for x in leads]
    pins = sorted((x for x in leads if mark_of(x) == "pin"),
                  key=lambda x: str((x.get("owner") or {}).get("at") or ""))
    rest = [x for x in leads if mark_of(x) is None]
    vetoed = [x for x in leads if mark_of(x) == "veto"]
    return pins + rest + vetoed


def top(doc: Optional[Mapping[str, Any]]) -> Optional[dict[str, Any]]:
    """The lead Ascender would do next: the first open lead the owner did
    not veto. None when there is none."""
    for x in (doc or {}).get("leads") or []:
        if x.get("state") == "open" and mark_of(x) != "veto":
            return dict(x)
    return None


def counts(doc: Optional[Mapping[str, Any]]) -> dict[str, int]:
    out = {s: 0 for s in STATES}
    for x in (doc or {}).get("leads") or []:
        if x.get("state") in out:
            out[str(x["state"])] += 1
    return out


# --------------------------------------------------------------------------- #
# Evidence: the same check as the answer's
# --------------------------------------------------------------------------- #


def evidence_problem(item: Any, root: Path) -> Optional[str]:
    """Why one evidence item ({file, value}) fails the answer's check, or
    None when it passes: the file is there, a snapshot file matches its
    snapshot.json (validate_answer.snapshot_problem), it holds the value
    (validate_answer.file_contains), and a code citation under citations/
    matches its source (validate_answer.check_citation)."""
    from ascender.investigation import validate_answer as va
    if not isinstance(item, Mapping):
        return "evidence is {\"file\": ..., \"value\": ...}"
    f, v = item.get("file"), item.get("value")
    if not isinstance(f, str) or not f.strip():
        return "evidence needs \"file\": the file that holds it"
    if not (va.is_number(v) or (isinstance(v, str) and v.strip())):
        return f"{f}: \"value\" is a number or a text found in the file"
    ep = va.resolve_path(f, root)
    if not ep.exists():
        return f"{f}: the file is not there ({ep})"
    if not ep.is_file():
        return f"{f}: not a file ({ep})"
    bad = va.snapshot_problem(ep, root)
    if bad is not None:
        return f"{f}: a snapshot file that does not match its snapshot: {bad}"
    found, err = va.file_contains(ep, v)
    if err:
        return f"{f}: the file could not be read: {err}"
    if not found:
        return f"{f} does not hold the value {va.fmt_value(v)}"
    if va.is_citation_path(f, root):
        err = va.check_citation(f, ep, va.RepoResolver({}, root / "final" / "answer.json"))
        if err:
            return err
    return None


def _evidence(raw: Any) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if isinstance(raw, Mapping):
        raw = [raw]
    if not isinstance(raw, list):
        raise LeadsError("leads: \"evidence\" is a list of {\"file\": ..., \"value\": ...}")
    out = []
    for x in raw:
        if isinstance(x, Mapping):
            e = {"file": x.get("file"), "value": x.get("value")}
            if one_line(x.get("what")):
                e["what"] = one_line(x.get("what"))
            out.append(e)
        else:
            out.append({"file": None, "value": None, "bad": True})
    return out


def _value_key(v: Any) -> Any:
    """A value as one spelling: a number (or a text that is one, "1.02") as
    a float, a text with its spaces trimmed."""
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        t = " ".join(v.split())
        try:
            f = float(t)
        except ValueError:
            return t
        return f if math.isfinite(f) else t
    return v


def _base(e: Mapping[str, Any], top: Optional[Path], default: Optional[Path]
          ) -> Optional[Path]:
    """The folder an evidence item's file is read from: its recorded `root`
    (a path in the workspace, or an absolute one), else `default`."""
    r = e.get("root")
    if not isinstance(r, str) or not r.strip():
        return default
    p = Path(r)
    return p if p.is_absolute() or top is None else Path(top) / p


def _cite_key(e: Mapping[str, Any], top: Optional[Path] = None,
              base: Optional[Path] = None) -> str:
    """The evidence as one key, however it is spelled: the file it names
    (_file_key), and the value (_value_key). "./checks/1.json" and the same
    file by its full path are one citation."""
    return json.dumps([_file_key(e, top, base), _value_key(e.get("value"))])


def _file_key(e: Mapping[str, Any], top: Optional[Path] = None,
              base: Optional[Path] = None) -> str:
    """The file an evidence item names, as one spelling: read from `base`,
    else its own recorded root; inside the workspace `top`, as a path from
    there."""
    f = e.get("file")
    if not isinstance(f, str) or not f.strip():
        return str(f)
    p = Path(f.strip())
    if base is None:
        base = _base(e, top, None)
    if not p.is_absolute() and base is not None:
        p = base / p
    if p.is_absolute():
        try:
            p = p.resolve()
        except (OSError, RuntimeError):
            pass
        if top is not None:
            try:
                p = p.relative_to(Path(top).resolve())
            except (OSError, ValueError):
                pass
    return os.path.normpath(str(p))


def files_cited(doc: Optional[Mapping[str, Any]], top: Optional[Path] = None) -> set[str]:
    """Every file the list cites (_file_key, each item read from its own
    recorded root, inside the workspace `top`): each lead's citations
    (`cited`) and evidence, and each `kinds_ruled_out` entry's evidence.
    A `kinds_ruled_out` entry that cites only these files cites no new fact
    (ascender.cases.loop.check_update)."""
    out: set[str] = set()
    for x in (doc or {}).get("leads") or []:
        if isinstance(x, Mapping):
            for e in list(x.get("cited") or []) + list(x.get("evidence") or []):
                if isinstance(e, Mapping) and isinstance(e.get("file"), str):
                    out.add(_file_key(e, top))
    for k in (doc or {}).get("kinds_ruled_out") or []:
        if isinstance(k, Mapping):
            for e in k.get("evidence") or []:
                if isinstance(e, Mapping) and isinstance(e.get("file"), str):
                    out.add(_file_key(e, top))
    return out


def _raw_key(e: Mapping[str, Any]) -> str:
    """The evidence as it is spelled (the file tidied: "./a" is "a"), to
    find the root an old item was cited from."""
    f = e.get("file")
    f = os.path.normpath(f.strip()) if isinstance(f, str) and f.strip() else str(f)
    return json.dumps([f, _value_key(e.get("value"))])


def _look_key(look: Any) -> str:
    """A lead's `look` as one spelling: the words only, in lower case, with
    no "the", "a" or "an" ("The router's  spread." is "router s spread")."""
    return " ".join(w for w in re.findall(r"[a-z0-9]+", one_line(look).lower())
                    if w not in ("the", "a", "an"))


# --------------------------------------------------------------------------- #
# The checks
# --------------------------------------------------------------------------- #


def _days(raw: Any) -> list[str]:
    if isinstance(raw, str):
        raw = [raw]
    return list(dict.fromkeys(one_line(d) for d in raw or [] if one_line(d)))


def _is_day(d: str) -> bool:
    try:
        return date.fromisoformat(d).isoformat() == d
    except ValueError:
        return False


def lead_number(v: Any) -> Optional[int]:
    """A lead's number (1, 2, ...) from an int or a digit string, else None."""
    if isinstance(v, bool):
        return None
    if isinstance(v, int):
        return v if v > 0 else None
    if isinstance(v, str) and v.strip().isdigit() and int(v) > 0:
        return int(v)
    return None


def _one(x: Mapping[str, Any], n: int, problems: list[str]) -> dict[str, Any]:
    """One lead as given, tidied; its shape problems added to `problems`."""
    lead: dict[str, Any] = {k: one_line(x.get(k)) for k in FIELDS}
    name = f"lead {x.get('id', n)}" + (f" ({lead['look']})" if lead["look"] else "")
    missing = [k for k in FIELDS if not lead[k]]
    if missing:
        problems.append(f"{name} has no {', '.join(missing)}")
    if lead["cost"] and lead["cost"] not in COSTS:
        problems.append(f"{name}: cost is one of {', '.join(COSTS)}")
    if lead["likely"] and lead["likely"] not in LIKELY:
        problems.append(f"{name}: likely is one of {', '.join(LIKELY)}")
    if lead["kind"] and lead["kind"] not in KINDS:
        problems.append(f"{name}: kind is one of {', '.join(KINDS)}")
    lead["state"] = one_line(x.get("state")) or "open"
    if lead["state"] not in STATES:
        problems.append(f"{name}: state is one of {', '.join(STATES)}")
    if one_line(x.get("why")):
        lead["why"] = one_line(x.get("why"))
    elif lead["state"] != "open":
        problems.append(f"{name} is {STATES.get(lead['state'], lead['state'])}: say why "
                        "(\"why\")")
    try:
        lead["evidence"] = _evidence(x.get("evidence"))
    except LeadsError as exc:
        problems.append(f"{name}: {str(exc).removeprefix('leads: ')}")
        lead["evidence"] = []
    if lead["state"] == "blocked":
        reason = one_line(x.get("blocked"))
        lead["blocked"] = reason
        if reason not in BLOCKED:
            problems.append(f"{name} is blocked: say why with \"blocked\", one of "
                            f"{', '.join(BLOCKED)}")
        if reason == "day-not-saved":
            lead["days"] = _days(x.get("days"))
            bad = [d for d in lead["days"] if not _is_day(d)]
            if not lead["days"] or bad:
                problems.append(f"{name} waits for a day: give \"days\" as YYYY-MM-DD"
                                + (f" (not {', '.join(bad)})" if bad else ""))
        if reason == "needs-setup":
            from ascender import preflight
            lead["need"] = one_line(x.get("need"))
            if lead["need"] not in preflight.ABILITIES:
                problems.append(f"{name} needs a setup fix: say which with \"need\", one of "
                                f"{', '.join(preflight.ABILITIES)}")
            if one_line(x.get("token_env")):
                if lead["need"] != "capture":
                    problems.append(f"{name}: \"token_env\" is for a lead that needs capture "
                                    "only")
                lead["token_env"] = one_line(x.get("token_env"))
            seen = preflight.seen_text(x.get("seen"))
            if seen:
                lead["seen"] = seen
    for k in EXIT_FIELDS:
        if one_line(x.get(k)):
            lead[k] = one_line(x.get(k))
    mod = lead.get("module")
    if mod and (mod.startswith(("/", "~")) or "\\" in mod
                or any(part in (".", "..") for part in mod.split("/"))
                or any(c in mod for c in "*?[]")):
        problems.append(f"{name}: \"module\" is one folder or file in the checkout, "
                        "slash-form from its top (say, pkg/router), never an absolute path, "
                        "a pattern (*, ?, [ ]), or one with \".\" or \"..\"")
    if "owner" in x:
        lead["owner_given"] = x.get("owner")
    return lead


def _kinds_ruled_out(raw: Any, problems: list[str]) -> list[dict[str, Any]]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        problems.append("\"kinds_ruled_out\" is a list of {kind, why, evidence}")
        return []
    out = []
    for n, x in enumerate(raw, 1):
        if not isinstance(x, Mapping):
            problems.append(f"kinds_ruled_out {n} is not an object")
            continue
        k = {"kind": one_line(x.get("kind")), "why": one_line(x.get("why"))}
        if k["kind"] not in KINDS:
            problems.append(f"kinds_ruled_out {n}: kind is one of {', '.join(KINDS)}")
        if not k["why"]:
            problems.append(f"kinds_ruled_out {n} ({k['kind'] or 'no kind'}): say which fact "
                            "ruled it out (\"why\")")
        try:
            k["evidence"] = _evidence(x.get("evidence"))
        except LeadsError as exc:
            problems.append(f"kinds_ruled_out {n}: {str(exc).removeprefix('leads: ')}")
            k["evidence"] = []
        if not k["evidence"]:
            problems.append(f"kinds_ruled_out {n} ({k['kind'] or 'no kind'}): cite the file "
                            "that rules it out (\"evidence\": the floor's or a check's file, "
                            "with the value)")
        out.append(k)
    return out


def _kind_key(k: Mapping[str, Any]) -> str:
    """A kind ruled out as one key: its kind, why and evidence as given
    (each item's file, value and what; not the root it was cited from)."""
    ev = [{x: e.get(x) for x in ("file", "value", "what") if x in e}
          for e in k.get("evidence") or [] if isinstance(e, Mapping)]
    return json.dumps(dict(k, evidence=ev), sort_keys=True)


def kind_ruled_out_problem(k: Any, ws: Path, default: Path) -> Optional[str]:
    """Why a `kinds_ruled_out` entry does not rule its kind out now, or None
    when it does: it says why, and cites one file or more, each of which
    passes the evidence check (evidence_problem) now. Each item is read
    from the study it was cited from (its `root`, from the workspace `ws`),
    else from `default`."""
    if not isinstance(k, Mapping):
        return "the entry is not an object"
    if not one_line(k.get("why")):
        return "it does not say which fact ruled it out (\"why\")"
    ev = k.get("evidence")
    if not isinstance(ev, list) or not ev:
        return "it cites no file (\"evidence\")"
    for e in ev:
        if not isinstance(e, Mapping):
            return "evidence is {\"file\": ..., \"value\": ...}"
        why = evidence_problem(e, _base(e, Path(ws), None) or Path(default))
        if why:
            return why
    return None


def _checked(raw: Any, problems: list[str]) -> list[dict[str, str]]:
    if raw is not None and not isinstance(raw, list):
        problems.append("\"checked\" is a list of {look, found}")
        return []
    out = []
    for n, x in enumerate(raw or [], 1):
        c = {"look": one_line((x or {}).get("look")), "found": one_line((x or {}).get("found"))} \
            if isinstance(x, Mapping) else {"look": "", "found": ""}
        if not (c["look"] and c["found"]):
            problems.append(f"checked {n} needs \"look\" and \"found\"")
        out.append(c)
    return out


def check_leads(doc: Any, last: Optional[Mapping[str, Any]], root: Path, *,
                saved: Callable[[str], bool], root_name: Optional[str] = None,
                top: Optional[Path] = None) -> dict[str, Any]:
    """An update, checked against the last version (`last`, None for the
    first list) and tidied. `root` is the study evidence is cited from;
    `saved(day)` says whether a day's snapshot is saved; `root_name` is
    how evidence records the study (default: its path), from the workspace
    `top`; an item is one citation however its file is spelled
    (_cite_key). Returns {"leads"
    (ranked), "kinds_ruled_out", "checked", "after", "new_blocks" (the
    leads newly blocked on a day or a setup fix), "missing" (lead id: its
    days not saved)}. Refuses (LeadsError) with every problem at once."""
    if not isinstance(doc, Mapping):
        raise LeadsError("leads: give a JSON object with \"leads\" (a list)")
    raw = doc.get("leads")
    if not isinstance(raw, list) or not raw:
        raise LeadsError("leads: \"leads\" is a list of one lead or more")
    problems: list[str] = []
    old_rows = [x for x in (last or {}).get("leads") or [] if isinstance(x, Mapping)]
    old = {int(x["id"]): x for x in old_rows if lead_number(x.get("id"))}
    given = []
    seen: set[int] = set()
    for n, x in enumerate(raw, 1):
        if not isinstance(x, Mapping):
            problems.append(f"lead {n} is not an object")
            continue
        lid = lead_number(x.get("id")) if x.get("id") is not None else None
        if x.get("id") is not None and lid is None:
            problems.append(f"lead {n}: \"id\" is a whole number from 1 (or leave it out for "
                            "a new lead)")
        if lid is not None and lid in seen:
            problems.append(f"lead {lid} is on the list twice")
        if lid is not None:
            seen.add(lid)
        given.append((lid, _one(x, n, problems)))
    next_id = max(list(old) + list(seen) + [0]) + 1
    # Once a list exists, an old lead carries its id: a lead given with no
    # id is always a new lead, and one whose `look` is an old lead's is
    # refused (no guessing: a typo must not turn old leads into new ones).
    # The first list needs no ids. An old row with no id (a hand-edited
    # file) is not in `old`: it is kept by its look, as before (below).
    by_look = {_look_key(x.get("look")): i for i, x in old.items()}
    leads = []
    unnamed: set[int] = set()       # old leads a lead with no id stands for
    no_id: set[int] = set()         # the new ids those leads were given
    for lid, lead in given:
        if lid is None:
            was = by_look.get(_look_key(lead["look"])) if lead["look"] else None
            if was is not None and was in seen and old[was].get("state") == "ruled-out":
                was = None          # a ruled-out lead again: refused below
            if was is not None:
                unnamed.add(was)
                problems.append(
                    f"the lead '{lead['look']}' has no id: it is lead {was}, give it "
                    f"\"id\": {was}" if was not in seen else
                    f"the lead '{lead['look']}' has no id, and lead {was} has that look "
                    "already: a new lead needs a look of its own")
            lid, next_id = next_id, next_id + 1
            seen.add(lid)
            if was is not None:
                no_id.add(lid)
        leads.append(dict(lead, id=lid))
    dropped = "a lead stays on the list and changes state instead (set-aside, or " \
              "ruled-out with the file that shows it)"
    for lid, prev in sorted(old.items()):
        if lid not in seen and lid not in unnamed:
            problems.append(f"lead {lid} ({prev.get('look')}) was dropped: {dropped}")
    # An old lead with no id (a hand-edited file) is kept by its `look`.
    looks = {_look_key(x["look"]) for _, x in given}
    for prev in old_rows:
        if not lead_number(prev.get("id")) and _look_key(prev.get("look")) not in looks:
            problems.append(f"the lead \"{one_line(prev.get('look')) or 'with no name'}\" was "
                            f"dropped: {dropped}")
    # A new lead that is a ruled-out lead again: that lead comes back, by
    # its id, only with evidence it has not cited yet.
    out_looks = {_look_key(x.get("look")): i for i, x in old.items()
                 if x.get("state") == "ruled-out"}
    for x in leads:
        was = out_looks.get(_look_key(x["look"]))
        if x["id"] not in old and x["id"] not in no_id and was is not None and x["look"]:
            problems.append(f"lead {x['id']} ({x['look']}) is lead {was}, which was ruled "
                            f"out: bring lead {was} back by its id instead (\"id\": {was}); "
                            "it comes back only with evidence it has not cited yet")
    new_blocks: list[dict[str, Any]] = []
    missing_days: dict[int, list[str]] = {}
    rel = root_name or str(root)

    def root_of(e: Mapping[str, Any]) -> Path:
        r = e.get("root")
        if not isinstance(r, str) or not r or r == rel:
            return root
        p = Path(r)
        return p if p.is_absolute() else (Path(top) / p if top is not None else root)

    def key(e: Mapping[str, Any]) -> str:
        return _cite_key(e, top, root_of(e))

    for lead in leads:
        prev = old.get(lead["id"])
        name = f"lead {lead['id']} ({lead['look'] or 'no name'})"
        # The owner's marks are kept as they are.
        mark = dict(prev["owner"]) if prev and isinstance(prev.get("owner"), Mapping) else None
        if "owner_given" in lead:
            given_mark = lead.pop("owner_given")
            if (given_mark or None) != mark:
                problems.append(f"{name}: only the owner pins or vetoes a lead (`ascender case "
                                "leads ID --pin N --who W`); leave \"owner\" as it is")
        if mark:
            lead["owner"] = mark
        vetoed = bool(mark) and mark.get("mark") == "veto"
        if vetoed and prev and lead["state"] != prev.get("state"):
            problems.append(f"{name}: the owner vetoed it, so its state stays "
                            f"{STATES.get(prev.get('state'), prev.get('state'))} until they "
                            "clear the veto")
        # Each item is read from the root it was cited from: an old item,
        # spelled as before, keeps its root; any other is read from this study.
        prev_rows = [p for p in (prev or {}).get("evidence") or [] if isinstance(p, Mapping)]
        raw_prev = {_raw_key(p): p.get("root") for p in prev_rows}
        for e in lead["evidence"]:
            if not e.get("bad"):
                e["root"] = raw_prev.get(_raw_key(e)) or rel
        cited = [dict(c) for c in (prev or {}).get("cited") or [] if isinstance(c, Mapping)]
        cited_keys = {key(c) for c in cited}
        prev_ev = {key(p) for p in prev_rows}
        good = [e for e in lead["evidence"] if not e.get("bad")]
        fresh = [e for e in lead["evidence"] if e.get("bad") or key(e) not in prev_ev]
        if lead["state"] in CITED_STATES and not lead["evidence"]:
            problems.append(f"{name} is {STATES[lead['state']]}: cite the file that shows it "
                            "(\"evidence\": [{\"file\": ..., \"value\": ...}])")
        if prev and prev.get("state") == "ruled-out" and lead["state"] != "ruled-out" \
                and not any(key(e) not in cited_keys for e in good):
            problems.append(f"{name} was ruled out: it comes back only with evidence it has "
                            "not cited yet")
        # A lead that moves to ruled-in or ruled-out, or whose evidence there
        # changes, has every item checked again: a file may have changed
        # since it was first cited. Else only the new items are checked.
        recheck = lead["state"] in CITED_STATES and (
            not prev or prev.get("state") != lead["state"]
            or {key(e) for e in good} != prev_ev)
        for e in (lead["evidence"] if recheck else fresh):
            if e.get("bad"):
                problems.append(f"{name}: evidence is {{\"file\": ..., \"value\": ...}}")
                continue
            why = evidence_problem(e, root_of(e))
            if why:
                problems.append(f"{name}: {why}")
        for e in fresh:
            if not e.get("bad") and key(e) not in cited_keys:
                cited.append({"file": e.get("file"), "value": e.get("value"),
                              "root": e["root"]})
                cited_keys.add(key(e))
        lead["cited"] = cited
        if lead["state"] == "blocked" and lead.get("blocked") in ("day-not-saved",
                                                                   "needs-setup"):
            same = bool(prev) and prev.get("state") == "blocked" and all(
                prev.get(k) == lead.get(k) for k in ("blocked", "days", "need", "token_env",
                                                     "seen"))
            # The setup fix this lead was asked for (update() records it),
            # kept while the lead still waits for the same fix.
            if same and isinstance(prev.get("asked"), Mapping):
                lead["asked"] = dict(prev["asked"])
            # A vetoed lead is not run, so it holds nothing; its state stays
            # as the owner left it, even once its day is saved.
            if vetoed:
                continue
            if lead["blocked"] == "day-not-saved" and lead.get("days"):
                missing = [d for d in lead["days"] if _is_day(d) and not saved(d)]
                if not missing and all(_is_day(d) for d in lead["days"]):
                    problems.append(f"{name} waits for {', '.join(lead['days'])}, but "
                                    f"{'that day is' if len(lead['days']) == 1 else 'those days are'}"
                                    " saved: it is not blocked, so run it")
                missing_days[lead["id"]] = missing
            if not same:
                new_blocks.append(lead)
    kinds_out = _kinds_ruled_out(doc.get("kinds_ruled_out"), problems)
    # Kinds ruled out before stay ruled out: left out of the update, they
    # carry over; given, each old one is kept, unless a lead of that kind
    # is on the list now.
    old_kinds_out = [dict(k) for k in (last or {}).get("kinds_ruled_out") or []
                     if isinstance(k, Mapping)]
    if doc.get("kinds_ruled_out") is None:
        kinds_out = old_kinds_out
    else:
        now = {k["kind"] for k in kinds_out} | {x["kind"] for x in leads}
        for k in old_kinds_out:
            if k.get("kind") not in now:
                problems.append(f"kinds_ruled_out: {k.get('kind')} was ruled out before; keep "
                                "it (or leave \"kinds_ruled_out\" out to keep the old ones), "
                                "or add a lead of that kind")
    # Each item records the study it was cited from (`root`, as a lead's
    # evidence does), so the Spotlights exit can check it again in a later
    # round (kind_ruled_out_problem): an old item, spelled as before, keeps
    # its root (or none, as it was written); any other is from this study.
    if doc.get("kinds_ruled_out") is not None:
        old_roots = {(k.get("kind"), _raw_key(e)): e.get("root") for k in old_kinds_out
                     for e in k.get("evidence") or [] if isinstance(e, Mapping)}
        for k in kinds_out:
            for e in k["evidence"]:
                r = None if e.get("bad") else old_roots.get((k["kind"], _raw_key(e)), rel)
                if r:
                    e["root"] = r
    old_kinds = {_kind_key(k) for k in old_kinds_out}
    for k in kinds_out:
        if _kind_key(k) in old_kinds:
            continue
        for e in k["evidence"]:
            if e.get("bad"):
                problems.append(f"kinds_ruled_out ({k['kind']}): evidence is "
                                "{\"file\": ..., \"value\": ...}")
                continue
            why = evidence_problem(e, root_of(e))
            if why:
                problems.append(f"kinds_ruled_out ({k['kind']}): {why}")
    if last is None:
        kinds = {x["kind"] for x in leads if x["kind"] in KINDS}
        if len(kinds) < MIN_KINDS:
            out_kinds = {k["kind"] for k in kinds_out}
            others = [k for k in KINDS if k not in kinds and k not in out_kinds]
            if others:
                problems.append(
                    f"the first list covers {len(kinds)} kind of cause "
                    f"({', '.join(sorted(kinds)) or 'none'}): cover at least {MIN_KINDS} "
                    f"(traffic, hardware, router, software-settings, measurement), or say in "
                    f"\"kinds_ruled_out\" which fact already ruled out each of the others "
                    f"({', '.join(others)})")
    after = one_line(doc.get("after")) or None
    checked = _checked(doc.get("checked"), problems)
    if problems:
        raise LeadsError("leads: " + "; ".join(problems))
    return {"leads": ranked(leads), "kinds_ruled_out": kinds_out,
            "checked": checked, "after": after,
            "new_blocks": new_blocks, "missing": missing_days}


# --------------------------------------------------------------------------- #
# What changed
# --------------------------------------------------------------------------- #


def changes(last: Optional[Mapping[str, Any]], leads: Sequence[Mapping[str, Any]],
            top: Optional[Path] = None) -> list[dict[str, Any]]:
    """What each lead did since the last version: added, moved (rank),
    changed state, cited new evidence, or was edited."""
    old = {x.get("id"): (i + 1, x) for i, x in enumerate((last or {}).get("leads") or [])}
    out = []
    for i, x in enumerate(leads, 1):
        c: dict[str, Any] = {"lead": x["id"], "look": x.get("look")}
        if x["id"] not in old:
            c.update(added=True, to=x["state"], rank_to=i)
            if x.get("why"):
                c["why"] = x["why"]
        else:
            rank, p = old[x["id"]]
            if p.get("state") != x["state"]:
                c.update({"from": p.get("state"), "to": x["state"], "why": x.get("why")})
                if x.get("blocked"):
                    c["blocked"] = x["blocked"]
            if rank != i:
                c.update(rank_from=rank, rank_to=i)
            pk = {_cite_key(e, top) for e in p.get("evidence") or [] if isinstance(e, Mapping)}
            new_ev = [e.get("file") for e in x.get("evidence") or []
                      if isinstance(e, Mapping) and _cite_key(e, top) not in pk]
            if new_ev:
                c["evidence"] = new_ev
            if any(p.get(k) != x.get(k) for k in FIELDS + EXIT_FIELDS) and len(c) == 2:
                c["edited"] = True
            if mark_of(p) != mark_of(x):
                c.update(mark_from=mark_of(p), mark_to=mark_of(x))
        if len(c) > 2:
            out.append(c)
    return out


def _digest(doc: Mapping[str, Any]) -> str:
    body = {k: doc.get(k) for k in ("leads", "kinds_ruled_out", "checked")}
    return hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()


def _write(ws: Path, case_id: str, doc: Mapping[str, Any]) -> None:
    from detectors.core import files
    p = leads_path(ws, case_id)
    p.parent.mkdir(parents=True, exist_ok=True)
    files.atomic_write_json(p, doc, indent=1, sort_keys=True)


def _ev(kind: str, case: Mapping[str, Any], *, who: str, source: str, key: Any,
        detail: Mapping[str, Any], at: Optional[str] = None) -> dict[str, Any]:
    return ledger.make(kind, who=who, source=source, cluster_id=case["cluster_id"],
                       pool_id=case["pool_id"], case_id=case["case_id"], key=key,
                       detail=detail, at=at)


# --------------------------------------------------------------------------- #
# An update (the agent's)
# --------------------------------------------------------------------------- #


def update(ws: Path, case_id: str, doc: Mapping[str, Any], *, by: str,
           study: Optional[str] = None, environ: Optional[Mapping[str, str]] = None,
           probe: bool = True, connect_: Any = None) -> dict[str, Any]:
    """Check an update against the last version (check_leads), then hold
    the finding, then write leads.json and one `leads-updated` event.

    A finding waits for one setup fix at a time (stages.ask_setup). While
    it waits for one, a lead newly blocked on that same fix brings it up to
    date, and a lead blocked on another fix waits its turn ("not_asked").
    With no setup wait, the top lead blocked on a fix it was not asked for
    yet is asked now (the lead keeps `asked`). A lead newly blocked on a
    day not saved holds the finding until every day a blocked lead (or the
    finding's wait so far) waits for is saved (holds.wait_for). A vetoed
    lead holds nothing. The same list again, with nothing to ask, writes
    nothing. With `"ran"`, the update is a step of the cheap loop
    (module docstring). Returns {"state": "updated" | "same", "doc",
    "changes", "setup", "not_asked" (lead ids), "wait", "loop" (the loop
    step recorded, or None)}."""
    from ascender.cases import holds, stages
    ws = Path(ws)
    q = store.LocalWorkQueue(ws)
    case = q.get(case_id)
    if case.get("status") != "open":
        raise LeadsError(f"finding {case_id} is done ({store.ended_words(case)}); its leads "
                         "list no longer changes")
    root = stages.study_path(ws, case, study).resolve()
    top_dir = ws.resolve()
    root_name = str(root.relative_to(top_dir)) if top_dir in root.parents else str(root)
    last = last_version(ws, case_id, q)
    res = check_leads(doc, last, root, saved=lambda d: holds.snapshot_saved(ws, d),
                      root_name=root_name, top=top_dir)
    changed = not last or _digest(res) != _digest(last)
    if last and not res["after"] and changed:
        raise LeadsError("leads: say what step this update follows, and what it found "
                         "(\"after\"), so the page can say why each lead moved")
    # A loop step (ascender.cases.loop): the update names the lead it ran.
    # Checked before anything is written: the loop runs, the plan's scope
    # still holds, and the lead is one the loop may run now.
    # While the loop runs, only a loop step moves a lead, and a new lead is
    # sent as open before its check runs (loop.check_update).
    from ascender.cases import loop
    step_lead = None
    if doc.get("ran") is not None:
        if last is None:
            raise LeadsError("leads: a loop step (\"ran\") follows the first list; send the "
                             "first list without it")
        if not res["after"]:
            raise LeadsError("leads: a loop step says what it found (\"after\")")
        step_lead = loop.check_step(ws, case, doc["ran"], environ=environ)
        did = loop.step_did(last, res["leads"], res["kinds_ruled_out"], top_dir)
        if not did["changed"]:
            # Nothing on the list changed (a lead sent with the wrong id, say):
            # counting it would end the loop on a step that recorded nothing.
            raise LeadsError(EMPTY_STEP)
    loop.check_update(ws, case, last, res, ran=step_lead is not None, top=top_dir)
    blocks = {x["id"] for x in res["new_blocks"]}
    # The setup fix to ask for now, if any.
    setups = [x for x in res["leads"] if x.get("state") == "blocked"
              and x.get("blocked") == "needs-setup" and mark_of(x) != "veto"]
    held = holds.setup_hold(ws, case)
    if held:
        need = held["setup"]
        ask = next((x for x in setups if x["need"] == need and x["id"] in blocks), None)
    else:
        ask = next((x for x in setups if x["id"] in blocks or not x.get("asked")), None)
        need = ask["need"] if ask else None
    not_asked = [x["id"] for x in setups if x["need"] != need and not x.get("asked")]
    if last and not changed and ask is None:
        # (Never a loop step: one that changes nothing was refused above.)
        return {"state": "same", "doc": last, "changes": [], "setup": None,
                "not_asked": not_asked, "wait": None, "loop": None}
    # The holds, before anything is written: a setup ask that refuses
    # (the ability is ready) refuses the whole update.
    setup = wait = None
    if ask:
        try:
            setup = stages.ask_setup(ws, case_id, need=need,
                                     why=f"lead {ask['id']} ({ask['look']}): {ask['why']}",
                                     by=by, token_env=ask.get("token_env"),
                                     seen=ask.get("seen"), environ=environ, probe=probe,
                                     connect_=connect_)
        except stages.StageError as exc:
            raise LeadsError(f"leads: lead {ask['id']} is blocked on a setup fix, but {exc}") \
                from None
        setup = dict(setup, lead=ask["id"])
        setup.pop("case", None)
        for x in setups:
            if x["need"] == need and (x["id"] in blocks or not x.get("asked")):
                x["asked"] = {"need": need, "item_id": setup.get("item_id")}
    day_leads = [x for x in res["leads"] if x.get("state") == "blocked"
                 and x.get("blocked") == "day-not-saved" and res["missing"].get(x["id"])]
    if any(x["id"] in blocks for x in day_leads):
        # wait_for replaces the finding's wait: keep every day still waited for.
        so_far = holds.waiting(ws, q.get(case_id))
        days = {d for x in day_leads for d in res["missing"][x["id"]]}
        whys = [f"lead {x['id']} ({x['look']}): {x['why']}" for x in day_leads]
        if so_far and set(so_far["missing"]) - days:
            whys.insert(0, so_far["reason"])
        missing = sorted(days | set((so_far or {}).get("missing") or []))
        got = holds.wait_for(ws, case_id, days=missing, why="; ".join(whys), by=by)
        wait = {"days": missing, "clears": (got.get("wait") or {}).get("clears")}
    new = {"schema": SCHEMA, "case_id": case_id,
           "version": int((last or {}).get("version") or 0) + 1,
           "updated_at": ledger.now_text(), "by": str(by),
           "after": res["after"] if changed else (res["after"] or "no setup wait held the "
                                                  "finding, so Ascender asked for the next "
                                                  "setup fix"),
           "study": root_name, "leads": res["leads"],
           "kinds_ruled_out": res["kinds_ruled_out"], "checked": res["checked"]}
    ch = changes(last, new["leads"], top_dir)
    if step_lead is not None:
        n = loop.counts(q.get(case_id))["steps"] + 1
        if changed:
            new["after"] = f"loop step {n} (lead {step_lead['id']}): {res['after']}"
    _write(ws, case_id, new)
    digest = _digest(new)
    q.add_events(case_id, [_ev(LEADS_EVENT, case, who=str(by), source="agent",
                               key=["leads", new["version"], digest], at=new["updated_at"],
                               detail={"version": new["version"], "after": new["after"],
                                       "changes": ch, "leads": len(new["leads"]),
                                       "counts": counts(new), "sha256": digest,
                                       "study": new["study"],
                                       **({"setup": {"lead": setup["lead"],
                                                     "item_id": setup.get("item_id")}}
                                          if setup else {}),
                                       **({"not_asked": not_asked} if not_asked else {}),
                                       **({"wait_days": wait["days"]} if wait else {}),
                                       **({"loop_step": {"lead": step_lead["id"],
                                                         "new_facts": did["facts"],
                                                         "settled": did["settled"],
                                                         "kinds_ruled_out": did["kinds"]}}
                                          if step_lead is not None else {})})])
    looped = None
    if step_lead is not None:
        looped = loop.record_step(ws, q, case_id, step_lead, after=res["after"],
                                  lines=[change_line(c) for c in ch], facts=did["facts"],
                                  settled=did["settled"], kinds=did["kinds"],
                                  leads_version=new["version"], by=str(by))
    return {"state": "updated", "doc": new, "changes": ch, "setup": setup,
            "not_asked": not_asked, "wait": wait, "loop": looped}


# --------------------------------------------------------------------------- #
# The owner's pins and vetoes
# --------------------------------------------------------------------------- #


def mark(ws: Path, case_id: str, lead_id: int, what: Optional[str], *, who: str, source: str,
         note: Optional[str] = None, environ: Optional[Mapping[str, str]] = None,
         at: Optional[str] = None) -> dict[str, Any]:
    """The owner pins a lead to the top (`what` "pin"), vetoes one ("veto"),
    or clears their mark (None). Writes leads.json and one `leads-owner`
    event. Returns {"state": "marked" | "same", "doc", "lead"}."""
    from ascender.cases import stages
    stages._human(source, who, "pinning or vetoing a lead", environ)
    if what not in (*MARKS, None):
        raise LeadsError(f"a lead's mark is one of {', '.join(MARKS)}, or none")
    ws = Path(ws)
    q = store.LocalWorkQueue(ws)
    case = q.get(case_id)
    if case.get("status") != "open":
        raise LeadsError(f"finding {case_id} is done ({store.ended_words(case)}); its leads "
                         "list no longer changes")
    last = last_version(ws, case_id, q)
    if not last:
        raise LeadsError(f"finding {case_id} has no leads list yet; nothing to pin or veto")
    lid = lead_number(lead_id)
    lead = next((x for x in last["leads"] if x.get("id") == lid), None)
    if lead is None:
        raise LeadsError(f"finding {case_id} has no lead {lead_id}; its leads are "
                         + ", ".join(str(x.get("id")) for x in last["leads"]))
    if mark_of(lead) == what:
        return {"state": "same", "doc": last, "lead": lead}
    at = at or ledger.now_text()
    leads = []
    for x in last["leads"]:
        x = dict(x)
        if x.get("id") == lid:
            if what is None:
                x.pop("owner", None)
            else:
                x["owner"] = {"mark": what, "who": str(who), "source": source, "at": at,
                              **({"note": one_line(note)} if one_line(note) else {})}
        leads.append(x)
    new = dict(last, leads=ranked(leads), version=int(last.get("version") or 0) + 1,
               updated_at=at)
    ch = changes(last, new["leads"], ws.resolve())
    _write(ws, case_id, new)
    q.add_events(case_id, [_ev(OWNER_EVENT, case, who=str(who), source=source, at=at,
                               key=["leads-owner", new["version"], lid, what],
                               detail={"version": new["version"], "lead": lid,
                                       "look": lead.get("look"), "mark": what,
                                       "mark_from": mark_of(lead), "note": one_line(note) or None,
                                       "changes": ch})])
    return {"state": "marked", "doc": new, "lead": next(x for x in new["leads"]
                                                         if x.get("id") == lid)}


def from_note(ws: Path, case_id: str, note: Optional[str], *, who: str, source: str,
              environ: Optional[Mapping[str, str]] = None,
              at: Optional[str] = None) -> tuple[list[dict[str, Any]], Optional[str]]:
    """The pins and vetoes an owner's note names ("pin lead 2", "veto lead
    3", "unpin lead 2", "unveto lead 3"), applied. A mark that is not
    applied stays in the note's words: one for a lead the list does not
    have, one with a "not" just before it ("don't pin lead 2"), or any on
    a finding that is done. Returns (what was applied, the note without
    the applied marks)."""
    text = one_line(note)
    if not text:
        return [], None
    found = list(_NOTE_MARK.finditer(text))
    doc = read(ws, case_id) if found else None
    if not doc or store.LocalWorkQueue(Path(ws)).get(case_id).get("status") != "open":
        return [], text
    ids = {x.get("id") for x in doc["leads"]}
    done, used = [], []
    for m in found:
        lid = int(m.group(3))
        if lid not in ids or _NOT_BEFORE.search(text[:m.start()]):
            continue
        what = None if m.group(1) else m.group(2).lower()
        res = mark(ws, case_id, lid, what, who=who, source=source, note=text, environ=environ,
                   at=at)
        used.append(m)
        if res["state"] == "marked":
            done.append({"lead": lid, "mark": what})
    rest, pos = [], 0
    for m in used:
        rest.append(text[pos:m.start()])
        pos = m.end()
    rest.append(text[pos:])
    return done, one_line(" ".join(rest)).strip(" ,;.") or None


# --------------------------------------------------------------------------- #
# In plain words: the item, the page, the map, the new round
# --------------------------------------------------------------------------- #


def state_words(lead: Mapping[str, Any]) -> str:
    s = STATES.get(str(lead.get("state")), str(lead.get("state")))
    if lead.get("state") == "blocked" and lead.get("blocked"):
        s += f" ({BLOCKED.get(lead['blocked'], lead['blocked'])}"
        if lead.get("days"):
            s += f": {', '.join(lead['days'])}"
        if lead.get("need"):
            s += f": {lead['need']}"
        s += ")"
    return s


def lead_line(n: int, lead: Mapping[str, Any]) -> str:
    """One lead in plain words, for the item, the page and the new round."""
    out = (f"{n}. Lead {lead.get('id')}: {lead.get('look')}. It would show: {lead.get('shows')}. "
           f"It uses: {lead.get('uses')}. Cost: {COSTS.get(lead.get('cost'), lead.get('cost'))}. "
           f"How likely: {LIKELY.get(lead.get('likely'), lead.get('likely'))}. "
           f"Why look here: {lead.get('saw')}. "
           f"Kind of cause: {KINDS.get(lead.get('kind'), lead.get('kind'))}. "
           f"Now: {state_words(lead)}")
    out += f", because {lead['why']}." if lead.get("why") else "."
    if lead.get("setting"):
        out += f" The setting it would change: {lead['setting']}" + (
            f", to {lead['value']}." if lead.get("value") else ".")
    if lead.get("module"):
        out += f" Where in the code: {lead['module']}" + (
            f", looking for {lead['look_for']}." if lead.get("look_for") else ".")
    files = [str(e.get("file")) for e in lead.get("evidence") or [] if e.get("file")]
    if files:
        out += f" It cites: {', '.join(files)}."
    m = lead.get("owner") or {}
    if mark_of(lead) == "pin":
        out += f" Pinned to the top by {m.get('who')}."
    elif mark_of(lead) == "veto":
        out += f" Vetoed by {m.get('who')}: Ascender does not run it."
    return out


def render_leads(doc: Optional[Mapping[str, Any]]) -> str:
    """The leads section of an item, in Markdown. Empty with no list."""
    if not doc or not doc.get("leads"):
        return ""
    out = []
    if doc.get("checked"):
        out += ["## What Ascender already checked", ""]
        out += [f"- {c['look']}: {c['found']}" for c in doc["checked"]] + [""]
    c = counts(doc)
    out += [f"## Ascender's leads ({len(doc['leads'])}, {c['open']} open)", ""]
    t = top(doc)
    out.append(f"Ascender would start with lead {t['id']}: {t['look']}." if t else
               "No lead is open now.")
    out += ["You can pin a lead to the top or veto one: write `pin lead N` or `veto lead N` "
            "in your `note:`.", ""]
    out += [lead_line(n, x) for n, x in enumerate(doc["leads"], 1)] + [""]
    for k in doc.get("kinds_ruled_out") or []:
        out.append(f"Ruled out as a kind of cause: {KINDS.get(k['kind'], k['kind'])}, because "
                   f"{k['why']}.")
    return "\n".join(out).rstrip()


def summary(ws: Path, case_id: str) -> Optional[dict[str, Any]]:
    """The list in a few numbers, for the map: {"count", "open", "counts",
    "top": {id, look} | None, "version"}; None when it has none."""
    doc = read(ws, case_id)
    if not doc or not doc.get("leads"):
        return None
    t = top(doc)
    return {"count": len(doc["leads"]), "open": counts(doc)["open"], "counts": counts(doc),
            "top": {"id": t["id"], "look": t.get("look"), "pinned": mark_of(t) == "pin"}
            if t else None, "version": doc.get("version")}


def summary_words(s: Optional[Mapping[str, Any]]) -> str:
    """"4 leads (2 open, 1 ruled out, 1 blocked); next: lead 3, the node ..."."""
    if not s:
        return ""
    parts = [f"{v} {STATES[k]}" for k, v in (s.get("counts") or {}).items() if v]
    n = s["count"]
    out = f"{n} lead{'s' if n != 1 else ''} ({', '.join(parts)})"
    t = s.get("top")
    if t:
        out += f"; next: lead {t['id']}, {t['look']}" + (" (pinned by you)" if t.get("pinned")
                                                          else "")
    else:
        out += "; none is open"
    return out


def change_line(c: Mapping[str, Any]) -> str:
    """What one lead did in one update, in plain words."""
    name = f"lead {c['lead']} ({c.get('look')})"
    bits = []
    if c.get("added"):
        bits.append(f"{name} was added as {STATES.get(c.get('to'), c.get('to'))}"
                    + (f" at {c['rank_to']}" if c.get("rank_to") else ""))
        name = "it"
    if c.get("rank_from") and not c.get("added"):
        way = "up" if c["rank_to"] < c["rank_from"] else "down"
        bits.append(f"{name} moved {way} from {c['rank_from']} to {c['rank_to']}")
        name = "it"
    if c.get("to") and not c.get("added"):
        bits.append(f"{name} went from {STATES.get(c.get('from'), c.get('from'))} to "
                    f"{STATES.get(c['to'], c['to'])}"
                    + (f" ({BLOCKED.get(c['blocked'], c['blocked'])})" if c.get("blocked")
                       else ""))
        name = "it"
    if c.get("mark_to") or c.get("mark_from"):
        bits.append(f"{name} was {'pinned' if c.get('mark_to') == 'pin' else 'vetoed' if c.get('mark_to') == 'veto' else 'unmarked'}")
        name = "it"
    if c.get("evidence"):
        bits.append(f"{name} cites {', '.join(str(f) for f in c['evidence'])}")
        name = "it"
    if c.get("edited") and not bits:
        bits.append(f"{name} was reworded")
    text = "; ".join(bits)
    if c.get("why"):
        text += f", because {c['why']}"
    return text[:1].upper() + text[1:] + "."


def history(events: Iterable[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """The list's history, oldest first, from the finding's events: one row
    per update, {"at", "who", "version", "kind", "what", "lines"}; "kind" is
    "first" (the first list), "step" (an update after it), "loop" (a loop
    step that changed nothing, recorded before such a step was refused) or
    "owner" (the owner's pin or veto)."""
    from ascender.cases.loop import LOOP_EVENT
    out = []
    for ev in events:
        d = ev.get("detail") or {}
        if ev.get("kind") == LOOP_EVENT and d.get("list_same"):
            # A loop step that left the list as it was (an old record: such
            # a step is refused now).
            out.append({"at": ev.get("at"), "who": ev.get("who"),
                        "version": d.get("leads_version"), "kind": "loop",
                        "what": f"Loop step {d.get('step')} (lead {d.get('lead')}) changed "
                                f"nothing: {d.get('after')}", "lines": []})
            continue
        if ev.get("kind") not in (LEADS_EVENT, OWNER_EVENT):
            continue
        if ev["kind"] == OWNER_EVENT:
            w = {"pin": "pinned", "veto": "vetoed"}.get(str(d.get("mark")), "cleared the mark on")
            what = f"{ev.get('who')} {w} lead {d.get('lead')} ({d.get('look')})" + (
                f": {d['note']}" if d.get("note") else "")
            kind = "owner"
        elif int(d.get("version") or 0) == 1:
            what = "The first list" + (f", after {d['after']}" if d.get("after") else "")
            kind = "first"
        else:
            what = f"After {d.get('after') or 'a step'}"
            kind = "step"
        out.append({"at": ev.get("at"), "who": ev.get("who"), "version": d.get("version"),
                    "kind": kind, "what": what, "lines": [change_line(c) for c in d.get("changes") or []]})
    return out


def steps_found(events: Iterable[Mapping[str, Any]]) -> str:
    """What each step found, in Markdown, for an item that asks the owner
    (ascender.cases.exits: a fact is asked only once every lead is closed):
    each update of the list after the first, with what it found and how the
    leads moved (history). The first list and the owner's own pins and
    vetoes are not steps. Empty when no step was recorded."""
    rows = [r for r in history(events) if r.get("kind") in ("step", "loop")]
    if not rows:
        return ""
    out = ["## What each step found", ""]
    for r in rows:
        out.append(f"- {r['what']}")
        out += [f"  - {line}" for line in r.get("lines") or []]
    return "\n".join(out)


def page_view(ws: Path, case_id: str,
              events: Optional[Sequence[Mapping[str, Any]]] = None) -> Optional[dict[str, Any]]:
    """For the finding's page: the list in plain lines and its history.
    None when it has none."""
    doc = read(ws, case_id)
    if not doc:
        return None
    if events is None:
        events = store.LocalWorkQueue(ws).events(case_id)
    return {"lines": [lead_line(n, x) for n, x in enumerate(doc["leads"], 1)],
            "summary": summary_words(summary(ws, case_id)),
            "kinds_ruled_out": [f"{KINDS.get(k['kind'], k['kind'])}: {k['why']}"
                                for k in doc.get("kinds_ruled_out") or []],
            "checked": [f"{c['look']}: {c['found']}" for c in doc.get("checked") or []],
            "history": history(events), "file": f"cases/{case_id}/{LEADS_FILE}",
            "version": doc.get("version")}


def setup_not_asked(ws: Path, case: Mapping[str, Any]) -> list[int]:
    """The leads blocked on a setup fix Ascender has not asked for yet,
    while the finding waits for no setup fix (holds.setup_hold): the next
    update asks for the top one (update). Empty while a setup wait holds
    the finding, or with no list."""
    from ascender.cases import holds
    doc = read(ws, str(case.get("case_id")))
    ids = [int(x["id"]) for x in (doc or {}).get("leads") or []
           if x.get("state") == "blocked" and x.get("blocked") == "needs-setup"
           and mark_of(x) != "veto" and not x.get("asked") and lead_number(x.get("id"))]
    if not ids or holds.setup_hold(ws, case):
        return []
    return ids


def try_again_text(ws: Path, case_id: str, note: Optional[str],
                   question: Optional[str], about: Optional[Sequence[int]] = None
                   ) -> tuple[str, Optional[int]]:
    """The new round's question on try-again, kept short: the owner's note;
    else the top open lead; else the lead the answered question was about
    (`about`: the try-again item's about_leads, ascender.cases.exits); else
    the old question. (The leads list carries over by itself: it lives with
    the finding.) Returns (text, the top lead's id or None).

    The owner is asked only once no lead is open (ascender.cases.exits), so
    with no note there is most often no open lead: the new round then starts
    from the lead only a person knew, which the owner's answer bears on."""
    note = one_line(note) or None
    doc = read(ws, case_id)
    t = top(doc)
    if note:
        return f"Try again: {note}", (t or {}).get("id")
    if t is None and about:
        rows = {x.get("id"): x for x in (doc or {}).get("leads") or []
                if mark_of(x) != "veto"}
        t = next((dict(rows[i]) for i in about if i in rows), None)
    if t:
        return f"Try again, starting with lead {t['id']}: {t['look']}", t["id"]
    return f"Try again: {question}", None


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def _cli(ws: Path, a: Any) -> int:
    marks = [(w, v) for w, v in (("pin", a.pin), ("veto", a.veto), ("clear", a.clear))
             if v is not None]
    if a.file and marks or len(marks) > 1:
        raise LeadsError("give --file, or one of --pin, --veto and --clear")
    if marks:
        (what, raw), = marks
        lid = lead_number(raw)
        if lid is None:
            raise LeadsError(f"--{what} {raw}: give the lead's number (1, 2, ...)")
        if not a.who:
            raise LeadsError("a pin or a veto is the owner's: say who (--who)")
        res = mark(ws, a.case_id, lid, None if what == "clear" else what, who=a.who,
                   source="chat", note=a.note)
        words = {"pin": "pinned to the top", "veto": "vetoed", "clear": "unmarked"}[what]
        print(f"{a.case_id}: lead {lid} " + (f"is {words} now" if res["state"] == "marked"
                                              else f"was already {words}"))
        print(summary_words(summary(ws, a.case_id)))
        return 0
    if not a.file:
        doc = read(ws, a.case_id)
        if not doc:
            print(f"{a.case_id}: no leads list yet. Write one with `ascender case leads "
                  f"{a.case_id} --file F`.")
            return 0
        print(f"{a.case_id}: {summary_words(summary(ws, a.case_id))}")
        for n, x in enumerate(doc["leads"], 1):
            print(lead_line(n, x))
        return 0
    if a.who:
        raise LeadsError("--who is for the owner's pin or veto; the agent's update says "
                         "--by")
    res = update(ws, a.case_id, load_file(a.file), by=a.by, study=a.study,
                 probe=not a.no_probe)
    doc = res["doc"]
    if res["state"] == "same":
        # (Never a loop step: one that changes nothing is refused.)
        print(f"{a.case_id}: the leads list is the same as version {doc.get('version')}; "
              "nothing written")
        _print_not_asked(doc, res)
        return 0
    print(f"{a.case_id}: leads list version {doc['version']}: "
          f"{summary_words(summary(ws, a.case_id))}")
    for c in res["changes"]:
        print(f"- {change_line(c)}")
    if res["setup"]:
        print(f"lead {res['setup']['lead']} waits for a setup fix: inbox "
              f"{res['setup']['item_id']} (setup: not a question)")
    _print_not_asked(doc, res)
    if res["wait"]:
        print(f"the finding waits for data: {res['wait']['clears']}")
    _print_loop(ws, a.case_id, res)
    return 0


def _names_ran(path: Optional[str]) -> bool:
    """Whether an update's file names the lead a loop step ran ("ran")."""
    if not path:
        return False
    try:
        doc = load_file(path)
    except (OSError, ValueError, store.CaseError):
        return False
    return isinstance(doc, Mapping) and doc.get("ran") is not None


def _print_loop(ws: Path, case_id: str, res: Mapping[str, Any]) -> None:
    """After a loop step: its number, the step log, and where the loop goes
    next (ascender.cases.loop)."""
    looped = res.get("loop")
    if not looped:
        return
    from ascender.cases import loop
    d = looped["event"]["detail"]
    settled = len(d.get("settled") or [])
    print(f"loop step {looped['step']} recorded (lead {d.get('lead')}, "
          f"{d.get('new_facts')} new fact{'s' if d.get('new_facts') != 1 else ''} cited, "
          f"{settled} lead{'s' if settled != 1 else ''} settled); "
          f"step log: {d.get('step_log')}")
    st = loop.state(ws, store.LocalWorkQueue(ws).get(case_id))
    print(st["why"][:1].upper() + st["why"][1:] + ".")


def _print_not_asked(doc: Mapping[str, Any], res: Mapping[str, Any]) -> None:
    by_id = {x.get("id"): x for x in doc.get("leads") or []}
    for lid in res.get("not_asked") or []:
        print(f"lead {lid} also waits for a setup fix ({(by_id.get(lid) or {}).get('need')}): "
              "a finding waits for one fix at a time. Ascender asks for it at the next "
              "leads update after this setup wait ends: then send the list again "
              "(`ascender move-on` says so)")


def add_case_commands(cmd: Callable[..., Any]) -> None:
    """`ascender case leads`, made with the case commands' own maker
    (ascender/cases/run_cli.py)."""
    p = cmd("leads", _cli, "the finding's leads list: write a new version (--file), show it, "
            "or the owner pins or vetoes a lead (--pin/--veto/--clear N --who W)", study=True)
    p.add_argument("--file", default=None, metavar="F",
                   help="JSON: {after, ran, leads: [{id, look, shows, uses, cost, likely, "
                        "saw, kind, state, why, evidence, blocked, days, need, token_env, setting, "
                        "module, look_for}], "
                        "kinds_ruled_out, checked}; \"ran\": N makes it a step of the cheap "
                        "loop (the lead it ran)")
    p.add_argument("--pin", default=None, metavar="N",
                   help="the owner pins lead N to the top")
    p.add_argument("--veto", default=None, metavar="N",
                   help="the owner vetoes lead N: Ascender does not run it")
    p.add_argument("--clear", default=None, metavar="N",
                   help="the owner clears their pin or veto on lead N")
    p.add_argument("--who", default=None, help="the owner's name (a pin or a veto)")
    p.add_argument("--note", default=None, help="why (a pin or a veto)")
    p.add_argument("--no-probe", action="store_true",
                   help="for a lead blocked on capture: don't check that Prometheus answers "
                        "on its port")

    def as_step(a: Any) -> int:
        # Only a loop step (an update whose file names "ran") is a step
        # command: its refusal holds the finding as stuck (holds.COMMAND_STEPS).
        # Any other update, showing the list, or the owner's pin or veto is
        # no step: the same list again, or a refusal, holds nothing (as
        # before the loop).
        from ascender.cases import run_cli
        return run_cli._run(_cli, a, "leads" if _names_ran(a.file) else None)

    p.set_defaults(func=as_step)

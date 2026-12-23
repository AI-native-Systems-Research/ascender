"""The owner changes one rule's fit for one pool: on, off, or its alert levels.

    ascender rules change draft  --pool P --rule R (--off | --on | --level K=V ...)
                                 --why TEXT --by WHO [--name N] [--local]
    ascender rules change approve NAME --digest D --who W [--note N]   (chat; the owner)
    ascender rules change reject  NAME --digest D --who W [--note N]
    ascender rules change list
    ascender rules change record  --pool P --rule R --why TEXT --who W --before-file F
                                  [--at YYYY-MM-DD]

A new rule goes through `ascender rules propose` (drafts.py). This is the
path for a rule that already has a fit in rules/fitted.yaml. A changed
query is out of scope here: for a rule pack rule it is a code change to the
pack, and for an approved cluster rule it is a new draft under a new name.

**The draft** is one folder, `rules/drafts/change-<name>/` (default name
`<rule>-<pool>-<day>`):

    change.json          rule-change/1: pool, rule, `from` (the rule's fit for
                         the pool now, copied from rules/fitted.yaml), `to`
                         (the new fit), why, by, when
    replay/<pool>.json   what the change does on the stored days

Its sha256 is over {pool, rule, from, to}, so any change to what would be
approved makes a new draft. The `change-` prefix keeps it apart from the
`rule-` drafts.

Checks before anything is written: the pool is in cluster.yaml; the rule has
a fit for it (a rule with no fit is a new rule: propose it); level keys are
alert levels the fit format knows (facts.LEVEL_KEYS) and the values are
numbers (true or false for expect_zero and expect_nonzero; `none` takes a
level away); the new fit passes facts.fitting_from_dict; it differs from
the old one; a reason is given. The new fit's `why` is the owner's reason,
who and the day, then what it was before and the old reason, so the file
tells the story too. A level change sets `threshold_source: hand_picked`
when an alert level is left after it (levels the owner picks are
hand-picked, not targets, decision Q13); with no alert level left, the
source is dropped, since the rule pack refuses an entry that has a
`threshold_source` but no alert levels to describe. The note goes with the
source; a note on an entry with no source (one that says why the rule has
no alert levels) stays.

**On stored days.** Off: nothing runs. Each stored day's verdict of record
for the rule is read, and the days it fired (warn or crit) are listed;
after the change it asks nothing. On, or a level change: the rule is
replayed with the new fit on every stored day (replay.py, `only` the one
rule, from the saved replies; with `--local`, a question never saved goes
through the local Prometheus, promlocal.py), and the days whose result
differs from the record are listed both ways: fired then and quiet now,
quiet then and firing now.

Then a `rule-change-drafted` event and a `rule-change` inbox item naming the
draft's sha256.

**Who approves.** The owner only, in chat (refused unattended), on the page,
or by answering the item. The standing rule never approves a change: turning
a rule off removes coverage, and levels wait on the "optimal" step (Q13).

**Approve** runs every check before the first write: a person from a human
source; the digest names the draft as it is now; its replay covers every day
stored now; rules/fitted.yaml's entry still equals the draft's `from` (else
draft again); the text edit of that one entry reads back as exactly the old
fit with that entry replaced, and every pool still reads. Then
rules/fitted.yaml is written (atomic) and a `rule-fit-changed` event, with
the file's sha256 before and after. Reject writes `rule-change-rejected` and
changes no file. The next daily run uses the new fit with no other step.

**Superseded.** Drafting or approving a change for a pool and rule replaces
every older card for that pool and rule that could no longer be approved
(its replay gone or belonging to another sha256, a day stored after it was
tried, or rules/fitted.yaml's entry changed since the draft): the old draft
is marked `superseded` (a `rule-change-superseded` event naming the new
draft) and its card closed with `replaced by change-<name>`, so no card
waits on an approve that would always be refused. A card whose draft is
still current stays: two drafts may ask alternatives (a higher and a lower
level), and either may be approved. `ascender rules change list` shows a
superseded draft as such.

**Record** is for a change the owner already made by hand: `to` is the
entry in rules/fitted.yaml now, `from` the entry in a backup made before the
edit. One `rule-fit-changed` event with `recorded_late: true`, the day of
the change and both files' sha256. It changes no file.

Every step is safe to run twice.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import re
import threading
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Optional, Sequence

import yaml

from ascender import inbox, ledger
from ascender.rules import discover, drafts, replay as rp
from detectors.core import facts, files, scope

PREFIX = "change-"
SCHEMA = "rule-change/1"
REPLAY_SCHEMA = "rule-change-replay/1"
ITEM_KIND = "rule-change"
DRAFTED = "rule-change-drafted"
CHANGED = "rule-fit-changed"
REJECTED = "rule-change-rejected"
SUPERSEDED = "rule-change-superseded"
#: What closes an item in inbox/handled.json (the command, not a person).
CLOSED_BY = "ascender rules change"
REPLAY_ROOT = Path("runs", "rule-change")
HAND_PICKED = "hand_picked"
LEVELS_NOTE = ("The new levels are hand-picked, not targets. Choosing optimal levels is a "
               "later step that is not built yet (decision Q13).")
_DAY = re.compile(r"^\d{4}-\d{2}-\d{2}$")
#: What a change must alter: its state or its levels (its `why` always
#: changes, and a threshold source alone is not a change).
_JUDGED = ("state", "levels")
_LEVEL_WORDS = {"warn_above": "warns above {}", "crit_above": "is critical above {}",
                "warn_below": "warns below {}", "crit_below": "is critical below {}",
                "saturation_threshold": "counts as full at {}",
                "baseline_drift_warn_pct": "warns at {}% away from its baseline"}


class ChangeError(drafts.DraftError):
    pass


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def _plain(x: Any) -> Any:
    """JSON-ready, the way the file reads back (dates as text)."""
    return json.loads(json.dumps(x, default=str))


def _sha_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


#: How deep this thread is in `fitted_locked`, per rules/ folder.
_held = threading.local()


@contextlib.contextmanager
def fitted_locked(ws: Path) -> Iterator[None]:
    """An exclusive lock on rules/fitted.yaml (issue #422): held while an
    approved change, an adopted fit or an approved rule (rules/drafts.py,
    issue #475) reads the file, checks it and writes it back, so two writes
    at once never lose one. It is a flock on the
    rules/ folder (as cases/store.locked), because each write swaps the file
    itself. The same thread may take it again inside; other threads and
    processes wait."""
    import fcntl  # stdlib, POSIX only
    d = facts.fitted_path(ws).parent
    d.mkdir(parents=True, exist_ok=True)
    key = str(d.resolve())
    depth = getattr(_held, "depth", None)
    if depth is None:
        depth = _held.depth = {}
    if depth.get(key):
        depth[key] += 1
        try:
            yield
        finally:
            depth[key] -= 1
        return
    fd = os.open(d, os.O_RDONLY)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        depth[key] = 1
        try:
            yield
        finally:
            depth[key] = 0
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


def _rel(ws: Path, p: Path) -> str:
    return drafts._rel(ws, p)


def folder(ws: Path, name: str) -> Path:
    if not drafts._NAME.match(str(name or "")):
        raise ChangeError(f"{name!r} is not a draft name (lowercase letters, digits, dashes, "
                          "at most 63)")
    return Path(ws) / drafts.DRAFTS / f"{PREFIX}{name}"


def default_name(rule: str, pool: str, day: str) -> str:
    name = re.sub(r"[^a-z0-9-]+", "-", f"{rule}-{pool}-{day}".lower()).strip("-")
    if not drafts._NAME.match(name):
        raise ChangeError(f"the default name {name!r} is too long or not a draft name; "
                          "give --name")
    return name


def sha_of(doc: Mapping[str, Any]) -> str:
    """What is approved: {pool, rule, from, to}, as canonical JSON."""
    core = {"pool": doc["pool"], "rule": doc["rule"], "from": doc["from"], "to": doc["to"]}
    return _sha_bytes(json.dumps(_plain(core), sort_keys=True,
                                 separators=(",", ":")).encode("utf-8"))


def _state_word(state: Any) -> str:
    # YAML 1.1 reads a bare on / off as true / false.
    return "on" if state is True else "off" if state is False else str(state)


def fit_words(fit: Optional[Mapping[str, Any]]) -> str:
    """One rule's fit, in plain words: 'on: warns above 5, is critical above 10'."""
    if not fit:
        return "not fitted (it asks nothing)"
    state = _state_word(fit.get("state"))
    if state == "off":
        return "off (it asks nothing and never fires)"
    if state == "blind":
        return "blind (it runs, but is not judged)"
    lv = fit.get("levels")
    if lv is None:
        return "on, with no alert levels given (it asks nothing)"
    parts = []
    for k, v in (lv or {}).items():
        if k == "expect_zero":
            parts.append("expects zero" if v else "does not expect zero")
        elif k == "expect_nonzero":
            parts.append("expects more than zero" if v else "does not expect more than zero")
        else:
            parts.append(_LEVEL_WORDS.get(k, k + " {}").format(v))
    return "on: " + (", ".join(parts) if parts else "only reports (no alert levels)")


def _entry(doc: Any, pool: str, rule: str) -> Optional[dict[str, Any]]:
    try:
        got = doc["pools"][pool]["rules"].get(rule)
    except (KeyError, TypeError, AttributeError):
        return None
    return _plain(got) if got is not None else None


def _judged(fit: Mapping[str, Any]) -> dict[str, Any]:
    out = {k: fit.get(k) for k in _JUDGED}
    out["state"] = _state_word(out["state"])
    return out


def _events(ws: Path) -> list[dict[str, Any]]:
    return ledger.read(ledger.workspace_events(ws))


def _stored(ws: Path) -> list[str]:
    return discover.stored_days(ws, need="replies/replies.jsonl")


def parse_levels(pairs: Sequence[str]) -> dict[str, Any]:
    """`K=V` pairs: an alert level and a number (true or false for a flag
    level; `none` takes the level away). ChangeError when wrong."""
    out: dict[str, Any] = {}
    for p in pairs:
        k, sep, v = str(p).partition("=")
        k, v = k.strip(), v.strip()
        if not sep or not k or not v:
            raise ChangeError(f"--level {p!r}: write KEY=VALUE, such as warn_above=5")
        if k not in facts.LEVEL_KEYS:
            raise ChangeError(f"--level {k}: not an alert level; known: "
                              f"{', '.join(facts.LEVEL_KEYS)}")
        if k in out:
            raise ChangeError(f"--level {k} is given twice")
        if v.lower() == "none":
            out[k] = None
        elif k in facts.FLAG_LEVELS:
            if v.lower() not in ("true", "false"):
                raise ChangeError(f"--level {k}: write true or false, not {v!r}")
            out[k] = v.lower() == "true"
        else:
            try:
                num = float(v)
            except ValueError:
                raise ChangeError(f"--level {k}: {v!r} is not a number") from None
            if num != num or num in (float("inf"), float("-inf")):
                raise ChangeError(f"--level {k}: {v!r} is not a finite number")
            out[k] = int(num) if re.fullmatch(r"[+-]?\d+", v) else num
    return out


# --------------------------------------------------------------------------- #
# The text edit of one entry
# --------------------------------------------------------------------------- #


def replace_fit_text(text: str, pool: str, rule: str, fit: Mapping[str, Any]) -> str:
    """rules/fitted.yaml's text with one rule entry of one pool replaced.
    Every other line stays as it is (comments too; a comment inside the
    replaced entry goes with it). ChangeError unless the result reads back
    as exactly the old fit with that one entry replaced."""
    old = yaml.safe_load(text)
    want = _plain(old)
    try:
        if rule not in want["pools"][pool]["rules"]:
            raise KeyError(rule)
        want["pools"][pool]["rules"][rule] = _plain(fit)
    except (KeyError, TypeError):
        raise ChangeError(f"rules/fitted.yaml has no entry for {rule} under pool "
                          f"{pool!r}") from None
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"

    def indent(s: str) -> int:
        return len(s) - len(s.lstrip(" "))

    def content(s: str) -> bool:
        return bool(s.strip()) and not s.lstrip().startswith("#")

    def key(name: str) -> str:
        return rf"^\s+['\"]?{re.escape(name)}['\"]?:(\s|$)"

    try:
        top = next(i for i, s in enumerate(lines) if re.match(r"^pools:\s*(#.*)?$", s))
        pl = next(i for i in range(top + 1, len(lines))
                  if content(lines[i]) and indent(lines[i]) > 0
                  and re.match(rf"^\s+['\"]?{re.escape(pool)}['\"]?:\s*(#.*)?$", lines[i]))
        pin = indent(lines[pl])
        rl = next(i for i in range(pl + 1, len(lines))
                  if content(lines[i]) and (indent(lines[i]) <= pin or
                                            re.match(r"^\s+rules:\s*(#.*)?$", lines[i])))
        if indent(lines[rl]) <= pin:
            raise StopIteration
        rin = indent(lines[rl])
        rend = next((i for i in range(rl + 1, len(lines))
                     if content(lines[i]) and indent(lines[i]) <= rin), len(lines))
        child = next(indent(lines[i]) for i in range(rl + 1, rend) if content(lines[i]))
        start = next(i for i in range(rl + 1, rend)
                     if content(lines[i]) and indent(lines[i]) == child
                     and re.match(key(rule), lines[i]))
    except StopIteration:
        raise ChangeError(f"rules/fitted.yaml: the entry for {rule} under pool {pool!r} was "
                          "not found as a block to edit; change it by hand, then record it "
                          "(`ascender rules change record`)") from None
    end = next((i for i in range(start + 1, rend)
                if content(lines[i]) and indent(lines[i]) <= child), rend)
    while end > start + 1 and not content(lines[end - 1]):
        end -= 1                                  # keep a comment or blank line after it
    block = yaml.safe_dump({str(rule): dict(fit)}, sort_keys=False, default_flow_style=False,
                           allow_unicode=True)
    lines[start:end] = ["".join(" " * child + s + "\n" for s in block.splitlines())]
    new = "".join(lines)
    try:
        back = _plain(yaml.safe_load(new))
    except yaml.YAMLError:
        back = None
    if back != want:
        raise ChangeError("rules/fitted.yaml: editing the entry as text would not give the old "
                          "fit with that one entry replaced; change it by hand, then record "
                          "it (`ascender rules change record`)")
    return new


# --------------------------------------------------------------------------- #
# Draft
# --------------------------------------------------------------------------- #


def _new_fit(old: Mapping[str, Any], *, turn: Optional[str], levels: Mapping[str, Any],
             why: str, by: str, day: str) -> dict[str, Any]:
    to = dict(old)
    if turn:
        to["state"] = turn
    else:
        to["state"] = _state_word(to.get("state"))
    if levels:
        lv = dict(old.get("levels") or {})
        for k, v in levels.items():
            if v is None:
                lv.pop(k, None)
            else:
                lv[k] = v
        to["levels"] = lv
        if facts.has_alert_levels(lv):
            to["threshold_source"] = HAND_PICKED
            to["threshold_note"] = (f"Levels hand-picked by {by} on {day}, not targets "
                                    "(decision Q13).")
        elif to.pop("threshold_source", None) is not None:
            # No alert level is left (a drift band or a saturation threshold
            # alone is not one), so the old source and its note would describe
            # nothing: the rule pack refuses such an entry. With no source, a
            # note says why the rule has no alert levels, and stays.
            to.pop("threshold_note", None)
    to["why"] = (f"{why.strip()} (changed by {by} on {day}). Before that it was "
                 f"{fit_words(old)}: {str(old.get('why') or '').strip()}")
    return _plain(to)


def load(ws: Path, name: str) -> dict[str, Any]:
    d = folder(ws, name)
    p = d / "change.json"
    if not d.is_dir() or d.is_symlink() or not p.is_file():
        raise ChangeError(f"no change draft {_rel(ws, d)}/change.json")
    doc = json.loads(p.read_text(encoding="utf-8"))
    if doc.get("schema") != SCHEMA:
        raise ChangeError(f"{_rel(ws, p)}: schema must be {SCHEMA}")
    return dict(doc, folder=d, name=name, sha256=sha_of(doc))


def _decided(ws: Path, name: str) -> Optional[dict[str, Any]]:
    """The owner's last approval or rejection of this draft (any sha256)."""
    for e in reversed(_events(ws)):
        if e.get("kind") in (CHANGED, REJECTED) and \
                (e.get("detail") or {}).get("name") == name and \
                e.get("source") in ledger.HUMAN_SOURCES:
            return e
    return None


def _superseded_by(ws: Path, name: str, sha256: str) -> Optional[str]:
    """The name of the draft that superseded this one at this sha256, or
    None."""
    for e in reversed(_events(ws)):
        det = e.get("detail") or {}
        if e.get("kind") == SUPERSEDED and det.get("name") == name and \
                det.get("sha256") == sha256:
            return str(det.get("superseded_by"))
    return None


def _out_of_date(ws: Path, dr: Mapping[str, Any]) -> Optional[str]:
    """Why `ascender rules change approve` would refuse this draft as out of
    date (None when it would not): its replay is missing or belongs to
    another sha256, it is not tried on every stored day, a day was stored
    after it was tried, or rules/fitted.yaml's entry changed since the
    draft."""
    rp_path = dr["folder"] / "replay" / f"{dr['pool']}.json"
    try:
        r = json.loads(rp_path.read_text(encoding="utf-8")) if rp_path.is_file() else None
    except (OSError, ValueError):
        r = None
    if r is None or r.get("sha256") != dr["sha256"]:
        return "it was not tried on the stored days"
    if not r.get("complete"):
        return "it is not tried on every stored day"
    if list(r.get("days") or []) != _stored(ws):
        return "a day was stored after it was tried"
    try:
        cur = yaml.safe_load(facts.fitted_path(ws).read_text(encoding="utf-8"))
    except (OSError, yaml.YAMLError):
        return "rules/fitted.yaml cannot be read"
    if _entry(cur, dr["pool"], dr["rule"]) != _plain(dr["from"]):
        return "rules/fitted.yaml's entry changed since the draft"
    return None


def card_draft(ws: Path, it: Mapping[str, Any]) -> Optional[tuple[str, str, str, str]]:
    """(name, sha256, pool, rule) of the change draft a rule-change inbox
    card asks about, or None when it is not such a card. The name comes
    from the card's one ref and the sha256 from its `Draft sha256:` line;
    the pool and rule from the draft itself when its folder still reads at
    that sha256, else from the card's words."""
    if it.get("kind") != ITEM_KIND:
        return None
    refs = list(it.get("refs") or [])
    if len(refs) != 1 or not Path(refs[0]).name.startswith(PREFIX):
        return None
    try:
        text = Path(it["path"]).read_text(encoding="utf-8")
    except (KeyError, OSError):
        return None
    m = re.search(r"^Draft sha256: `([0-9a-f]{64})`$", text, re.MULTILINE)
    if not m:
        return None
    name, digest = Path(refs[0]).name[len(PREFIX):], m.group(1)
    try:
        dr = load(ws, name)
    except (ChangeError, ValueError):
        dr = None
    if dr is not None and dr["sha256"] == digest:
        return name, digest, str(dr["pool"]), str(dr["rule"])
    asked = re.search(r"asks to change the rule `([^`]+)` for pool `([^`]+)`", text)
    if not asked:
        return None
    return name, digest, asked.group(2), asked.group(1)


def replaced_why(ws: Path, name: str, digest: str) -> Optional[str]:
    """Why the draft `name` at `digest` may be replaced by a newer one, or
    None when it is still current (approve would take it as it is now, so
    it may be an alternative and its card stays)."""
    try:
        dr = load(ws, name)
    except (ChangeError, ValueError):
        dr = None
    if dr is None or dr["sha256"] != digest:
        return "the draft it names is gone, or its folder cannot be read"
    return _out_of_date(ws, dr)


def _supersede_older(ws: Path, dr: Mapping[str, Any], *, cluster_id: str,
                     by: str) -> list[str]:
    """A draft made or approved for one pool and rule (dr) replaces every
    older card for that pool and rule that could no longer be approved: the
    draft it names is marked superseded (an event naming this one) and the
    card closed with `replaced by change-<name>`. A card whose draft is
    still current stays open: two drafts may ask alternatives. Returns the
    names of the superseded drafts. Safe to run twice."""
    ws = Path(ws)
    out = []
    for it in inbox.items(ws):
        if it.get("pool_id") != dr["pool"] or inbox.status(ws, it) == "handled":
            continue
        asks = card_draft(ws, it)
        if asks is None:
            continue
        name, digest, pool, rule = asks
        if pool != dr["pool"] or rule != dr["rule"]:
            continue
        if name == dr["name"] and digest == dr["sha256"]:
            continue                                  # this draft's own card
        why = replaced_why(ws, name, digest)
        if why is None:
            continue                     # still current: an alternative
        ledger.append(ledger.workspace_events(ws), [ledger.make(
            SUPERSEDED, who=by, source="agent", cluster_id=cluster_id, pool_id=dr["pool"],
            key=["superseded", name, digest, dr["name"]],
            detail={"name": name, "sha256": digest, "pool": dr["pool"], "rule": dr["rule"],
                    "draft": str(it["refs"][0]), "item": str(it["item_id"]), "why": why,
                    "superseded_by": dr["name"],
                    "superseded_by_sha256": dr["sha256"]})])
        inbox.mark_handled(ws, str(it["item_id"]), by=CLOSED_BY,
                           result=f"replaced by change-{dr['name']}", answer_digest=None)
        out.append(name)
    return out


def _checked(ws: Path, *, pool: str, rule: str, why: str, by: str, turn: Optional[str],
             levels: Sequence[str]) -> tuple[Any, dict[str, Any], dict[str, Any], str]:
    """Every check `draft` makes before it writes: (cluster, the fit now,
    the new fit, the day). ChangeError when one fails."""
    if turn not in (None, "on", "off"):
        raise ChangeError("turn the rule on or off")
    lv = parse_levels(levels)
    if not turn and not lv:
        raise ChangeError("say what changes: --off, --on, or --level KEY=VALUE")
    if turn == "off" and lv:
        raise ChangeError("--off takes no levels: a rule that is off is not judged")
    why = str(why or "").strip()
    if not why:
        raise ChangeError("say why (--why): the reason goes in the file and the history")
    by = str(by or "").strip()
    if not by:
        raise ChangeError("say who drafts it (--by)")
    cluster = scope.load_cluster(ws / "cluster.yaml")
    if pool not in cluster.pool_ids():
        raise ChangeError(f"pool {pool!r} is not in cluster.yaml")
    fpath = facts.fitted_path(ws)
    if not fpath.is_file():
        raise ChangeError(f"{_rel(ws, fpath)} is missing")
    cur = yaml.safe_load(fpath.read_text(encoding="utf-8"))
    old = _entry(cur, pool, rule)
    if old is None:
        raise ChangeError(f"{rule} has no fit for pool {pool} in rules/fitted.yaml. A rule "
                          "with no fit is a new rule: draft it and run `ascender rules "
                          "propose`")
    day = ledger.now_text()[:10]
    to = _new_fit(old, turn=turn, levels=lv, why=why, by=by, day=day)
    trial = _plain(cur)
    trial["pools"][pool]["rules"][rule] = to
    try:
        got = facts.fitting_from_dict(trial, pool, "the new fit").rule(rule)
    except facts.FactsError as exc:
        raise ChangeError(f"the new fit does not read: {exc}") from None
    if got.state == "on" and not got.levels_given:
        raise ChangeError(f"{rule} has no alert levels for pool {pool}, so turned on it would "
                          "ask nothing. Give its levels with --level")
    if _judged(to) == _judged(old):
        raise ChangeError(f"no change: {rule} for pool {pool} is already {fit_words(old)}")
    return cluster, old, to, day


def preview(ws: Path, *, pool: str, rule: str, why: str, by: str, turn: Optional[str] = None,
            levels: Sequence[str] = ()) -> dict[str, Any]:
    """What `draft` would ask, with nothing written: the fit now and after,
    in plain words (the local page's check step). The draft itself then
    tries it on every stored day."""
    _cluster, old, to, _day = _checked(Path(ws), pool=pool, rule=rule, why=why, by=by,
                                       turn=turn, levels=levels)
    return {"from": old, "to": to, "from_words": fit_words(old), "to_words": fit_words(to)}


def draft(ws: Path, *, pool: str, rule: str, why: str, by: str, turn: Optional[str] = None,
          levels: Sequence[str] = (), name: Optional[str] = None, local: bool = False,
          say: Callable[[str], None] = lambda s: None, source: str = "agent"
          ) -> dict[str, Any]:
    """Check, write the draft, try it on every stored day, write the event
    and the owner's item. Safe to run twice. `source`: the drafted event's
    source ("ui" when the owner drafts it on the local page's Config tab)."""
    if source not in ("agent",) + ledger.HUMAN_SOURCES:
        raise ChangeError(f"a change is drafted by an agent or the owner, not {source!r}")
    ws = Path(ws)
    cluster, old, to, day = _checked(ws, pool=pool, rule=rule, why=why, by=by, turn=turn,
                                     levels=levels)
    why, by = str(why).strip(), str(by).strip()
    if not name:
        from ascender import cluster_change
        name = cluster_change.free_name(ws, default_name(rule, pool, day), folder, _decided)
    d = folder(ws, name)
    doc = {"schema": SCHEMA, "pool": pool, "rule": rule, "from": old, "to": to, "why": why,
           "by": by, "kind": "off" if turn == "off" else "replay"}
    digest = sha_of(doc)
    had = d / "change.json"
    if had.is_file():
        prev = load(ws, name)
        last = _decided(ws, name)
        if prev["sha256"] != digest and last is not None and last.get("kind") == CHANGED:
            raise ChangeError(f"change-{name} was approved ({last['event_id']}); draft the "
                              "next change under a new name (--name)")
        if prev["sha256"] == digest:
            doc["when"] = prev.get("when")
    doc["when"] = doc.get("when") or ledger.now_text()
    # In file order (not sorted), so the new entry reads like the old one.
    text = json.dumps(doc, indent=1) + "\n"
    if not had.is_file() or had.read_text(encoding="utf-8") != text:
        d.mkdir(parents=True, exist_ok=True)
        files.atomic_write_text(had, text)
    dr = load(ws, name)
    result = (_record_check(ws, dr) if doc["kind"] == "off"
              else _replay(ws, dr, local=local, say=say))
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        "rule-change-drafted", who=by, source=source, cluster_id=cluster.cluster_id,
        pool_id=pool,
        key=["rule-change", name, digest],
        detail={"name": name, "draft": _rel(ws, d), "sha256": digest, "pool": pool,
                "rule": rule, "from": old, "to": to, "why": why,
                "complete": result["complete"],
                "replay": _rel(ws, d / "replay" / f"{pool}.json")})])
    item = _ask(ws, dr, result, cluster_id=cluster.cluster_id, by=by)
    superseded = _supersede_older(ws, dr, cluster_id=cluster.cluster_id, by=by)
    return {"name": name, "folder": _rel(ws, d), "sha256": digest, "pool": pool,
            "rule": rule, "from": old, "to": to, "result": result, "item": item,
            "superseded": superseded, "words": result_words(dr, result)}


# --------------------------------------------------------------------------- #
# On stored days
# --------------------------------------------------------------------------- #


def _verdict(row: Optional[Mapping[str, Any]]) -> Optional[str]:
    return (row or {}).get("verdict")


def _write_result(ws: Path, dr: Mapping[str, Any], out: dict[str, Any]) -> dict[str, Any]:
    files.atomic_write_text(dr["folder"] / "replay" / f"{dr['pool']}.json",
                            json.dumps(out, indent=1, sort_keys=True) + "\n")
    return out


def _record_check(ws: Path, dr: Mapping[str, Any]) -> dict[str, Any]:
    """Off: no run. The verdict of record on every stored day."""
    days = _stored(ws)
    by_day, fired, unjudged = [], [], []
    for day in days:
        rec = rp.record_of(ws, day, dr["pool"])
        row = None
        if rec is not None:
            row = rp._row({v["id"]: v for v in rec.get("verdicts") or []}.get(dr["rule"]))
        else:
            unjudged.append(day)
        if _verdict(row) in rp.FIRES:
            fired.append(day)
        by_day.append({"day": day, "record": row, "after": None})
    return _write_result(ws, dr, {
        "schema": REPLAY_SCHEMA, "kind": "off", "pool_id": dr["pool"], "rule": dr["rule"],
        "sha256": dr["sha256"], "days": days, "by_day": by_day,
        "fired_on_record": fired, "fires_after": [], "fired_now_quiet": fired,
        "quiet_now_fires": [], "not_judged_on": unjudged, "local": None,
        "complete": True, "gaps": []})


def _replay(ws: Path, dr: Mapping[str, Any], *, local: bool,
            say: Callable[[str], None]) -> dict[str, Any]:
    """On, or a level change: the one rule replayed with the new fit on
    every stored day. A replay of this sha256 is reused while it covers the
    days stored now."""
    import shutil
    pool, rule, digest = dr["pool"], dr["rule"], dr["sha256"]
    root = Path(ws) / REPLAY_ROOT / f"{dr['name']}-{digest[:12]}"
    stored = _stored(ws)
    saved = root / "saved"
    if (saved / "replay.json").is_file():
        old = json.loads((saved / "replay.json").read_text(encoding="utf-8"))
        if list(old.get("days") or []) != stored:
            shutil.rmtree(root)                   # a day was stored since: replay again (ours)
    over = root / "fitted.yaml"
    if not (saved / "replay.json").is_file():
        if saved.exists():
            shutil.rmtree(saved)                  # a run that stopped half way (ours)
        root.mkdir(parents=True, exist_ok=True)
        files.atomic_write_text(over, yaml.safe_dump(
            {"schema": facts.FITTED_SCHEMA, "pools": {pool: {"rules": {rule: dr["to"]}}}},
            sort_keys=False))
        if stored:
            rp.replay(ws, pool, scratch=saved, fitted=over, only=[rule], say=say)
        else:
            saved.mkdir(parents=True)
            files.atomic_write_text(saved / "replay.json", json.dumps(
                {"days": [], "by_day": [], "summary": {}}) + "\n")
    res = json.loads((saved / "replay.json").read_text(encoding="utf-8"))
    by_day = []
    for x in res["by_day"]:
        r = x["rules"].get(rule) or {}
        by_day.append({"day": x["day"], "ran": x["ran"], "record": r.get("record"),
                       "after": r.get("replay"), "verdict_of_record": x["verdict_of_record"]})
    not_rec = [x["day"] for x in by_day if _verdict(x["after"]) == rp.NOT_RECORDED]
    loc = None
    if not_rec and local:
        from ascender.rules import promlocal
        lroot = root / "local"
        if not (lroot / "replay-local.json").is_file():
            if lroot.exists():
                shutil.rmtree(lroot)
            promlocal.replay_local(ws, pool, scratch=lroot, rules=None, fitted=over,
                                   only=[rule], days=not_rec, say=say)
        ldoc = json.loads((lroot / "replay-local.json").read_text(encoding="utf-8"))
        lrows = {x["day"]: x for x in ldoc["by_day"]}
        for x in by_day:
            lx = lrows.get(x["day"])
            if lx is not None and lx["ran"]:
                x["after"] = (lx["rules"].get(rule) or {}).get("replay")
                x["local"] = True
        loc = {"scratch": _rel(ws, lroot), "days": ldoc["days"],
               "check_summary": ldoc["check_summary"],
               "metrics_with_no_raw_data": ldoc["metrics_with_no_raw_data"]}
    gaps = []
    if not stored:
        gaps.append("no stored day has saved replies")
    not_ran = [x["day"] for x in by_day if not x["ran"]]
    if not_ran:
        gaps.append(f"the rule pack wrote no output on {', '.join(not_ran)}")
    left = [x["day"] for x in by_day if _verdict(x["after"]) == rp.NOT_RECORDED]
    if left:
        gaps.append(f"a question was never saved on {', '.join(left)}: draft again with "
                    "--local (the local Prometheus loaded with the stored raw data)")
    judged = [x for x in by_day if x["verdict_of_record"]]
    out = {
        "schema": REPLAY_SCHEMA, "kind": "replay", "pool_id": pool, "rule": rule,
        "sha256": digest, "days": list(res["days"]),
        "by_day": [{k: v for k, v in x.items() if k != "verdict_of_record"} for x in by_day],
        "scratch": _rel(ws, saved),
        "fired_on_record": [x["day"] for x in judged if _verdict(x["record"]) in rp.FIRES],
        "fires_after": [x["day"] for x in by_day if _verdict(x["after"]) in rp.FIRES],
        "fired_now_quiet": [x["day"] for x in judged if _verdict(x["record"]) in rp.FIRES
                            and _verdict(x["after"]) not in rp.FIRES + (rp.NOT_RECORDED,)],
        "quiet_now_fires": [x["day"] for x in judged if _verdict(x["record"]) not in rp.FIRES
                            and _verdict(x["after"]) in rp.FIRES],
        "not_judged_on": [x["day"] for x in by_day if not x["verdict_of_record"]],
        "local": loc, "complete": not gaps, "gaps": gaps}
    return _write_result(ws, dr, out)


def _days(xs: Sequence[str]) -> str:
    return f": {', '.join(xs)}" if xs else ""


def result_words(dr: Mapping[str, Any], r: Mapping[str, Any]) -> list[str]:
    """What the change does on the stored days, in plain words."""
    n = len(r["days"])
    out = []
    if not n:
        out.append("No stored day has saved replies, so the past days say nothing yet.")
    elif r["kind"] == "off":
        f = r["fired_on_record"]
        out.append(f"It fired on {len(f)} of {n} stored day(s){_days(f)}. After the change it "
                   "asks nothing, so on none.")
    else:
        f, a = r["fired_on_record"], r["fires_after"]
        out.append(f"It fired on {len(f)} of {n} stored day(s){_days(f)}. With the change it "
                   f"would have fired on {len(a)}{_days(a)}.")
        out.append(f"Fired then, quiet now: {len(r['fired_now_quiet'])}"
                   f"{_days(r['fired_now_quiet'])}.")
        out.append(f"Quiet then, fires now: {len(r['quiet_now_fires'])}"
                   f"{_days(r['quiet_now_fires'])}.")
    if r["not_judged_on"]:
        out.append(f"No verdict of record on {len(r['not_judged_on'])} day(s)"
                   f"{_days(r['not_judged_on'])}.")
    if r.get("local"):
        cs = r["local"]["check_summary"]
        out.append(f"The local Prometheus answered {cs['exact']['same']} of "
                   f"{cs['exact']['asked']} saved counter questions the same.")
    for g in r["gaps"]:
        out.append(f"NOT COMPLETE: {g}")
    return out


# --------------------------------------------------------------------------- #
# The owner's item
# --------------------------------------------------------------------------- #


def _ask(ws: Path, dr: Mapping[str, Any], r: Mapping[str, Any], *, cluster_id: str,
         by: str) -> str:
    d, digest, name = dr["folder"], dr["sha256"], dr["name"]
    ref = _rel(ws, d)
    old = drafts._existing_item(ws, ITEM_KIND, ref, digest)
    if old:
        return old
    lines = [f"{by} asks to change the rule `{dr['rule']}` for pool `{dr['pool']}`.", "",
             f"- Now: {fit_words(dr['from'])}.",
             f"- After: {fit_words(dr['to'])}.",
             f"- Why: {dr['why']}", "",
             f"Draft sha256: `{digest}`", "", "## On the stored days", ""]
    lines += [f"- {x}" for x in result_words(dr, r)]
    lines += [f"- details: `{_rel(ws, d / 'replay' / (dr['pool'] + '.json'))}`", ""]
    if (dr["to"].get("levels") or {}) != (dr["from"].get("levels") or {}):
        lines += [LEVELS_NOTE, ""]
    if _state_word(dr["to"].get("state")) == "off":
        lines += ["Turned off, the rule no longer checks this pool: nothing it would catch is "
                  "seen until it is turned on again.", ""]
    lines += ["The new entry in `rules/fitted.yaml`:", "", "```yaml",
              yaml.safe_dump({dr["rule"]: dr["to"]}, sort_keys=False,
                             allow_unicode=True).rstrip(), "```", "",
              "Approved, only that entry of `rules/fitted.yaml` changes; the next daily run "
              "uses it.", "",
              f"In chat instead: `ascender rules change approve {name} --digest {digest[:12]} "
              "--who <you>` (or `reject`). If the draft changes, this item no longer "
              "approves it."]
    ipath, _new = inbox.write_item(
        ws, day=ledger.now_text()[:10], kind=ITEM_KIND, key=[name, digest[:12]],
        title=f"Change the rule {dr['rule']} for pool {dr['pool']}?", body="\n".join(lines),
        choices=[{"choice": "approve", "means": "the new fit goes into use"},
                 {"choice": "reject", "means": "nothing changes; the draft stays as a record"}],
        cluster_id=cluster_id, pool_id=dr["pool"], refs=[ref], created_by=by)
    return ipath.stem


# --------------------------------------------------------------------------- #
# The owner's choice
# --------------------------------------------------------------------------- #


def decide(ws: Path, name: str, choice: str, *, digest: str, who: str, source: str,
           note: Optional[str] = None, item: Optional[str] = None,
           environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """The owner approves or rejects a change draft, named by its sha256
    (12+ characters). Every check runs before the first write. Safe twice."""
    if choice not in ("approve", "reject"):
        raise ChangeError("the choice is approve or reject")
    who = drafts._human(source, who, f"{choice} a rule change", environ)
    ws = Path(ws)
    dr = load(ws, name)
    now = dr["sha256"]
    want = str(digest or "").strip().lower()
    last = _decided(ws, name)
    if last is not None:
        det = last.get("detail") or {}
        if len(want) >= 12 and str(det.get("sha256", "")).startswith(want):
            return {"state": "already", "name": name, "event": last["event_id"],
                    "was": last["kind"]}
        if last["kind"] == CHANGED:
            raise ChangeError(f"change-{name} is already approved (sha256 "
                              f"{str(det.get('sha256'))[:12]}...); draft a new change")
    if len(want) < 12 or not now.startswith(want):
        raise ChangeError(f"change-{name} changed since it was asked (its sha256 is "
                          f"{now[:12]}..., the answer names {want or 'none'}); answer the "
                          "newer item")
    cid = scope.load_cluster(ws / "cluster.yaml").cluster_id
    ref = _rel(ws, dr["folder"])
    base = {"name": name, "draft": ref, "sha256": now, "pool": dr["pool"],
            "rule": dr["rule"], "from": dr["from"], "to": dr["to"], "why": dr["why"],
            "item": item, "note": note}
    if choice == "reject":
        ev = ledger.make("rule-change-rejected", who=who, source=source, cluster_id=cid,
                         pool_id=dr["pool"], key=["reject", name, now], detail=base)
        ledger.append(ledger.workspace_events(ws), [ev])
        _close_item(ws, ref, now, item, f"rejected ({ev['event_id']})")
        return {"state": "rejected", "name": name, "event": ev["event_id"]}
    # Every check, then the writes.
    rp_path = dr["folder"] / "replay" / f"{dr['pool']}.json"
    r = json.loads(rp_path.read_text(encoding="utf-8")) if rp_path.is_file() else None
    if r is None or r.get("sha256") != now:
        raise ChangeError(f"change-{name} was not tried on the stored days (run `ascender "
                          "rules change draft` again)")
    if not r.get("complete"):
        raise ChangeError(f"change-{name} is not tried on every stored day: "
                          + "; ".join(r.get("gaps") or ["not complete"]))
    if list(r.get("days") or []) != _stored(ws):
        raise ChangeError(f"change-{name}: a day was stored after it was tried; draft again "
                          "(a new draft for the same pool and rule closes this item's card)")
    with fitted_locked(ws):            # read, check and write as one (issue #422)
        fpath = facts.fitted_path(ws)
        data = fpath.read_bytes()
        text = data.decode("utf-8")
        cur = yaml.safe_load(text)
        if _entry(cur, dr["pool"], dr["rule"]) != _plain(dr["from"]):
            raise ChangeError(f"rules/fitted.yaml's entry for {dr['rule']} under pool "
                              f"{dr['pool']} changed since the draft; draft again")
        new = replace_fit_text(text, dr["pool"], dr["rule"], dr["to"])
        doc = yaml.safe_load(new)
        for pid in sorted((doc.get("pools") or {})):
            facts.fitting_from_dict(doc, str(pid), "rules/fitted.yaml")
        before = _sha_bytes(data)
        files.atomic_write_text(fpath, new)
        ev = ledger.make("rule-fit-changed", who=who, source=source, cluster_id=cid,
                         pool_id=dr["pool"], key=["approve", name, now],
                         detail=dict(base, fitted_before_sha256=before,
                                     fitted_sha256=_sha_bytes(fpath.read_bytes()),
                                     recorded_late=False))
        ledger.append(ledger.workspace_events(ws), [ev])
    _close_item(ws, ref, now, item, f"approved ({ev['event_id']})")
    _supersede_older(ws, dr, cluster_id=cid, by=who)
    return {"state": "approved", "name": name, "event": ev["event_id"]}


def _close_item(ws: Path, ref: str, digest: str, item: Optional[str], result: str) -> None:
    """A choice made in chat closes the open item that asks the same: an
    answer to it (item given) is marked handled by its caller."""
    if item is not None:
        return
    iid = drafts._existing_item(ws, ITEM_KIND, ref, digest)
    if iid and inbox.status(ws, {"item_id": iid}) == "open":
        inbox.mark_handled(ws, iid, by=CLOSED_BY, result=result,
                           answer_digest=None)


def answer(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any],
           environ: Optional[Mapping[str, str]] = None) -> str:
    """Act on the owner's answer to a rule-change item."""
    refs = list(item.get("refs") or [])
    if len(refs) != 1 or not Path(refs[0]).name.startswith(PREFIX):
        raise ChangeError("the item names no change draft")
    name = Path(refs[0]).name[len(PREFIX):]
    text = Path(str(item.get("path") or inbox.inbox_dir(ws) / f"{item['item_id']}.md")) \
        .read_text(encoding="utf-8")
    m = re.search(r"^Draft sha256: `([0-9a-f]{64})`$", text, re.MULTILINE)
    if not m:
        raise ChangeError(f"item {item['item_id']} names no draft sha256")
    res = decide(ws, name, ans["choice"], digest=m.group(1), who=ans["who"],
                 source=ans.get("source") or "inbox", note=ans.get("note"),
                 item=str(item["item_id"]), environ=environ)
    return f"change-{name}: {res['state']}"


def status(ws: Path) -> list[dict[str, Any]]:
    """Every change draft and where it stands."""
    out = []
    root = Path(ws) / drafts.DRAFTS
    for d in sorted(root.glob(f"{PREFIX}*")) if root.is_dir() else []:
        if not (d / "change.json").is_file():
            continue
        name = d.name[len(PREFIX):]
        try:
            dr = load(ws, name)
        except (ChangeError, ValueError) as exc:
            out.append({"name": name, "folder": _rel(ws, d), "state": f"unreadable: {exc}"})
            continue
        last = _decided(ws, name)
        state = "draft"
        if last is not None:
            state = ("approved" if last["kind"] == CHANGED else "rejected") + \
                ("" if last["detail"].get("sha256") == dr["sha256"]
                 else " (the draft changed after)")
        else:
            newer = _superseded_by(ws, name, dr["sha256"])
            if newer is not None:
                state = f"superseded (by change-{newer})"
        out.append({"name": name, "folder": _rel(ws, d), "sha256": dr["sha256"],
                    "pool": dr["pool"], "rule": dr["rule"],
                    "from": fit_words(dr["from"]), "to": fit_words(dr["to"]),
                    "state": state})
    return out


# --------------------------------------------------------------------------- #
# Record a change made by hand
# --------------------------------------------------------------------------- #


def _shown(ws: Path, p: Path) -> str:
    try:
        return p.resolve().relative_to(Path(ws).resolve()).as_posix()
    except ValueError:
        return str(p)


def record(ws: Path, *, pool: str, rule: str, why: str, who: str, before_file: Path,
           at: Optional[str] = None, source: str = "chat",
           environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """One `rule-fit-changed` event for a change the owner already made by
    hand. `to`: the entry in rules/fitted.yaml now; `from`: the entry in
    `before_file`, a copy of the file from before the edit. Changes no file.
    Safe twice (the event is keyed on pool, rule, from and to)."""
    who = drafts._human(source, who, "record a rule change", environ)
    ws = Path(ws)
    why = str(why or "").strip()
    if not why:
        raise ChangeError("say why (--why)")
    at = str(at or ledger.now_text()[:10])
    if not _DAY.match(at):
        raise ChangeError(f"--at {at!r}: write the day as YYYY-MM-DD")
    cluster = scope.load_cluster(ws / "cluster.yaml")
    if pool not in cluster.pool_ids():
        raise ChangeError(f"pool {pool!r} is not in cluster.yaml")
    bpath = Path(before_file).expanduser()
    if not bpath.is_absolute():
        bpath = ws / bpath
    if not bpath.is_file():
        raise ChangeError(f"no file {bpath}")
    fpath = facts.fitted_path(ws)
    bdata, fdata = bpath.read_bytes(), fpath.read_bytes()
    try:
        bdoc = yaml.safe_load(bdata.decode("utf-8"))
    except yaml.YAMLError as exc:
        raise ChangeError(f"{bpath} is not valid YAML: {exc}") from None
    old = _entry(bdoc, pool, rule)
    new = _entry(yaml.safe_load(fdata.decode("utf-8")), pool, rule)
    if old is None:
        raise ChangeError(f"{bpath.name} has no entry for {rule} under pool {pool}")
    if new is None:
        raise ChangeError(f"rules/fitted.yaml has no entry for {rule} under pool {pool}")
    if old == new:
        raise ChangeError(f"no change: {rule} for pool {pool} is the same in both files")
    facts.fitting_from_dict(bdoc, pool, str(bpath))
    facts.load_fitting(ws, pool)
    ev = ledger.make(
        "rule-fit-changed", who=who, source=source, cluster_id=cluster.cluster_id,
        pool_id=pool,
        key=["recorded", pool, rule, old, new],
        detail={"pool": pool, "rule": rule, "from": old, "to": new, "why": why,
                "recorded_late": True, "changed_on": at, "name": None, "draft": None,
                "sha256": None, "item": None,
                "before_file": _shown(ws, bpath),
                "before_file_sha256": _sha_bytes(bdata),
                "fitted_now_sha256": _sha_bytes(fdata)})
    old_ids = {e["event_id"] for e in _events(ws)}
    state = "already" if ev["event_id"] in old_ids else "recorded"
    ledger.append(ledger.workspace_events(ws), [ev])
    return {"state": state, "event": ev["event_id"], "from": old, "to": new}

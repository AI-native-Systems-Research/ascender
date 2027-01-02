"""Put an onboarding or refit draft's pool entry into rules/fitted.yaml,
from the owner's `approve` on a refit item (owner, 2026-12-03:
"fitted.yaml, cluster.yaml -- we should be able to update that from inbox
items in the UI"), or from their yes to a pool's first fit (below).

Until then a `metric-change` (or `objective-change`) item's `approve` only
said "copy the pool's entry from the draft into rules/fitted.yaml
yourself". Now the answer does it, from the page, the inbox or chat:

    ascender inbox answer ITEM --choice approve --who W     (or one click on the page)

**What is copied.** The owner chose the whole pool entry (2026-12-03). But
a refit is onboarding run again, and onboarding does not know what the
owner chose since the last fit: a level they set (decision Q12), a drift
check they dropped (R16), a rule they turned off (`ascender rules change`),
a cluster rule they approved, or the prefix producers they confirmed
(R14). Copying those over would quietly undo the owner's own choices. So
every rule of the draft is taken, except where the current fit holds a
person's choice, which is kept (`kept`, each with why):

- a `rule-fit-changed` event names the pool and the rule (an approved
  `ascender rules change`, or one recorded after a hand edit);
- the rule is in the current fit only (an approved cluster rule, or one
  added by hand): nothing is removed;
- its fit (state, levels, threshold source) is not what the onboarding
  draft it came from gave (rules/drafts/onboard-<pool>-<its fitted_on>/):
  someone changed it by hand since (decision Q12's level, R16's dropped
  drift checks). When that draft is not there, a `why` that does not start
  with "Onboarding:", or a `threshold_note` that is not the draft's, says
  the same: someone wrote it.

A rule whose fit (state, levels, threshold source) is the same in the
draft is left as it is. Pool keys other than `rules` that the draft does
not hold (`prefix_producers`, say) stay. `fitted_on` and `fitted_by` say
the draft and who approved it.

**How it is written.** Like `ascender rules change`: each replaced rule is
a text edit of that one entry (comments elsewhere stay), a new rule is
added at the end of the pool's rules, and the result must read back as
exactly the old file with those entries changed (with no key written
twice), and every pool must still load (facts.fitting_from_dict). A pool that is not in rules/fitted.yaml yet
is added whole (nothing to keep). Then a dated copy of the old file
(`rules/fitted.yaml.bak-<day>-<draft>`), the new file (atomic) and a
`fitted-adopted` event: who, the source, the draft, what changed, what was
kept, and both files' sha256. Nothing changes when nothing would (the
answer says so).

Refused in an unattended session (the owner's choice: an answer file is
left answered for an attended `ascender inbox apply`). Safe to run twice:
the second time, nothing differs.

**A first fit, from chat.** Onboarding a pool for the first time (setup
step E) has no inbox item. `ascender rules adopt` does it:

    ascender rules adopt --pool P --draft rules/drafts/onboard-P-DAY
    ascender rules adopt approve --pool P --draft FOLDER --digest CODE --who NAME --quote "..."

The first form (`preview`) changes nothing: it says what would change and
gives a short code. The code is the first 12 characters of a sha256 of
what will be written: the pool, the draft folder, the draft's entry, the
pool's own block in rules/fitted.yaml as text, comments too (or that it is
not there), and the plan (what is taken, added and kept). So a changed
draft, a change to the pool's own block, or a new choice of the owner's
needs a new yes. A change to another pool does not (issue #422): an owner
can say yes to several pools' fits in one reply, and each is written in
turn. The read, the checks and the write happen under one lock on rules/
(`rules.change.fitted_locked`, which `ascender rules change approve` takes
too), so two writes at once never lose one. The second form
(`approve`) writes it, source `chat`, with the owner's name and their
words word for word (they need not hold the code, issue #418). Refused
unattended.
"""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from ascender import ledger, unattended
from ascender.rules import change as rc
from ascender.rules import onboard
from detectors.core import facts, files

ADOPTED = "fitted-adopted"
ONBOARDING = "Onboarding:"
CODE_LEN = 12
#: What rules/fitted.yaml is taken to hold when it is not there yet.
EMPTY = b"schema: fitted/1\npools:\n"
#: Pool keys that say where the fit came from; set from the draft.
STAMP = ("fitted_on", "fitted_by")


class AdoptError(ValueError):
    pass


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _plain(x: Any) -> Any:
    return json.loads(json.dumps(x, default=str))


def _owner_changed(ws: Path, pool: str) -> dict[str, str]:
    """rule -> the newest rule-fit-changed event naming it for this pool."""
    out: dict[str, str] = {}
    for e in ledger.read(ledger.workspace_events(ws)):
        if e.get("kind") == rc.CHANGED and e.get("pool_id") == pool:
            r = (e.get("detail") or {}).get("rule")
            if r:
                out[str(r)] = f"{e.get('who')} changed it on {str(e.get('at'))[:10]}"
    return out


def _person_wrote(cur: Mapping[str, Any], new: Mapping[str, Any]) -> Optional[str]:
    why = str(cur.get("why") or "")
    if not why.startswith(ONBOARDING):
        return "its reason was written by a person, not by onboarding"
    if (cur.get("threshold_note") or None) != (new.get("threshold_note") or None) \
            and not _sourced_without_levels(cur):
        return "its note was written by a person, not by onboarding"
    return None


def _sourced_without_levels(fit: Mapping[str, Any]) -> bool:
    """An entry that names a threshold source but has no alert level for it to
    describe. Onboarding wrote this shape for a level it could not size
    before it learned not to; the rule pack refuses it and stops that rule
    (`bad_fit_entry`). Its note is not a person's choice to keep, so a refit
    replaces it."""
    return bool(fit.get("threshold_source")) and \
        not facts.has_alert_levels(fit.get("levels") or {})


def base_fit(ws: Path, pool: str, current_entry: Mapping[str, Any]
             ) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """(the onboarding draft the current entry came from, its folder): the
    draft for this pool made on the entry's `fitted_on` day, when it is
    there. A rule whose fit differs from it was changed since by a person."""
    day = str(current_entry.get("fitted_on") or "")
    if not re.match(r"^\d{4}-\d{2}-\d{2}(" + onboard.SO_FAR_TAG + r")?$", day):
        return None, None
    folder = onboard.draft_folder(ws, pool, day)
    try:
        entry = _draft_entry(ws, str(folder.relative_to(ws)), pool)
    except (AdoptError, ValueError, OSError, yaml.YAMLError):
        return None, None
    return entry, str(folder.relative_to(ws))


def _judged(fit: Optional[Mapping[str, Any]]) -> Any:
    if not fit:
        return None
    return rc._judged(fit)


def plan(ws: Path, pool: str, draft_entry: Mapping[str, Any],
         current_entry: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    """What adopting the draft does: {"take": {rule: fit}, "add": {rule: fit},
    "kept": {rule: why}, "same": [rules], "keys": {key: value}, "base"}."""
    new_rules = dict(draft_entry.get("rules") or {})
    if current_entry is None:
        return {"take": {}, "add": new_rules, "kept": {}, "same": [],
                "keys": {k: v for k, v in draft_entry.items() if k != "rules"},
                "new_pool": True, "base": None}
    cur_rules = dict(current_entry.get("rules") or {})
    owner = _owner_changed(ws, pool)
    base, base_folder = base_fit(ws, pool, current_entry)
    base_rules = dict((base or {}).get("rules") or {})
    diff = onboard.diff_fit(cur_rules, new_rules)
    take, add, kept, same = {}, {}, {}, []
    for rid in sorted(set(cur_rules) | set(new_rules)):
        if rid not in diff:
            same.append(rid)
            continue
        if rid not in new_rules:
            kept[rid] = "it is in your fit only (an approved or hand-added rule); nothing is removed"
            continue
        if rid not in cur_rules:
            add[rid] = new_rules[rid]
            continue
        if rid in owner:
            kept[rid] = f"your choice: {owner[rid]} (`ascender rules change`)"
            continue
        if base is not None:
            if _judged(cur_rules[rid]) != _judged(base_rules.get(rid)):
                kept[rid] = (f"changed by hand since the fit it came from ({base_folder})")
                continue
        else:
            why = _person_wrote(cur_rules[rid], new_rules[rid])
            if why:
                kept[rid] = why
                continue
        take[rid] = new_rules[rid]
    keys = {k: v for k, v in draft_entry.items() if k != "rules" and k in STAMP}
    return {"take": take, "add": add, "kept": kept, "same": same, "keys": keys,
            "new_pool": False, "base": base_folder}


def _indent(s: str) -> int:
    return len(s) - len(s.lstrip(" "))


def _content(s: str) -> bool:
    return bool(s.strip()) and not s.lstrip().startswith("#")


def _dump(doc: Any, ind: int, step: int = 2) -> str:
    block = yaml.safe_dump(_plain(doc), sort_keys=False, default_flow_style=False,
                           indent=step if 2 <= step <= 9 else 2,
                           allow_unicode=True, width=4096 if not isinstance(doc, Mapping) or
                           any(not isinstance(v, (Mapping, list)) for v in doc.values()) else 88)
    return "".join(" " * ind + s + "\n" for s in block.splitlines())


def _pool_lines(lines: list[str], pool: str) -> tuple[int, int]:
    """(the pool key's line, the end of its block)."""
    top = next((i for i, s in enumerate(lines) if re.match(r"^pools:\s*(#.*)?$", s)), None)
    if top is None:
        raise AdoptError("rules/fitted.yaml has no top-level `pools:`")
    pl = next((i for i in range(top + 1, len(lines)) if _content(lines[i]) and _indent(lines[i]) > 0
               and re.match(rf"^\s+['\"]?{re.escape(pool)}['\"]?:\s*(#.*)?$", lines[i])), None)
    if pl is None:
        raise AdoptError(f"pool {pool} was not found in rules/fitted.yaml as a block")
    pin = _indent(lines[pl])
    end = next((i for i in range(pl + 1, len(lines))
                if _content(lines[i]) and _indent(lines[i]) <= pin), len(lines))
    return pl, end


def _set_key(text: str, pool: str, key: str, value: Any) -> str:
    lines = text.splitlines(keepends=True)
    pl, end = _pool_lines(lines, pool)
    child = next((_indent(lines[i]) for i in range(pl + 1, end) if _content(lines[i])),
                 _indent(lines[pl]) + 2)
    at = next((i for i in range(pl + 1, end) if _indent(lines[i]) == child
               and re.match(rf"^\s+{re.escape(key)}:", lines[i])), None)
    new = _dump({key: value}, child)
    if at is None:
        lines.insert(pl + 1, new)
    else:
        stop = next((i for i in range(at + 1, end)
                     if _content(lines[i]) and _indent(lines[i]) <= child), end)
        while stop > at + 1 and not _content(lines[stop - 1]):
            stop -= 1                             # keep a comment or blank line after it
        lines[at:stop] = [new]
    return "".join(lines)


def _add_rule(text: str, pool: str, rule: str, fit: Mapping[str, Any]) -> str:
    lines = text.splitlines(keepends=True)
    pl, end = _pool_lines(lines, pool)
    rl = next((i for i in range(pl + 1, end) if re.match(r"^\s+rules:\s*(#.*)?$", lines[i])),
              None)
    if rl is None:
        raise AdoptError(f"pool {pool} in rules/fitted.yaml has no `rules:` block")
    rin = _indent(lines[rl])
    rend = next((i for i in range(rl + 1, end)
                 if _content(lines[i]) and _indent(lines[i]) <= rin), end)
    child = next((_indent(lines[i]) for i in range(rl + 1, rend) if _content(lines[i])),
                 rin + 2)
    last = max([i for i in range(rl + 1, rend) if _content(lines[i])], default=rl)
    lines.insert(last + 1, _dump({rule: fit}, child))
    return "".join(lines)


#: A top-level `pools:` with nothing in it: bare, `{}`, `null` or `~`.
_POOLS_EMPTY = re.compile(r"^pools:\s*(\{\s*\}|null|Null|NULL|~)?\s*(#.*)?$")


def _add_pool(text: str, pool: str, entry: Mapping[str, Any]) -> str:
    """The pool's entry added at the end of the top-level `pools:` block, at
    the indent the pools already there use (2 spaces when there are none). A
    `pools: {}` (or `null`, `~`) line becomes `pools:`, so the file never
    holds two `pools:` keys."""
    lines = text.splitlines(keepends=True)
    if lines and not lines[-1].endswith("\n"):
        lines[-1] += "\n"
    top = next((i for i, s in enumerate(lines) if _POOLS_EMPTY.match(s)), None)
    if top is None:
        lines.append("pools:\n")
        top = len(lines) - 1
    else:
        m = _POOLS_EMPTY.match(lines[top])
        lines[top] = "pools:" + (f"  {m.group(2)}" if m.group(2) else "") + "\n"
    end = next((i for i in range(top + 1, len(lines))
                if _content(lines[i]) and _indent(lines[i]) == 0), len(lines))
    while end > top + 1 and not _content(lines[end - 1]):
        end -= 1                                  # keep a comment or blank line after it
    ind = next((_indent(lines[i]) for i in range(top + 1, end) if _content(lines[i])), 2)
    lines.insert(end, _dump({pool: entry}, ind, ind))
    return "".join(lines)


class _NoRepeatLoader(yaml.SafeLoader):
    """Safe YAML that refuses a key written twice in one mapping (PyYAML
    would keep the last one without a word)."""


def _no_repeat(loader: yaml.SafeLoader, node: yaml.MappingNode, deep: bool = False) -> Any:
    seen = set()
    for k, _v in node.value:
        key = loader.construct_object(k, deep=True)
        try:
            hash(key)
        except TypeError:
            continue
        if key in seen:
            raise yaml.constructor.ConstructorError(
                None, None, f"the key {key!r} is written twice", k.start_mark)
        seen.add(key)
    return loader.construct_mapping(node, deep=deep)


_NoRepeatLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _no_repeat)


def new_text(text: str, pool: str, p: Mapping[str, Any]) -> str:
    """rules/fitted.yaml's text with the plan made. AdoptError unless it
    reads back as the old fit with exactly those entries changed."""
    old = yaml.safe_load(text) or {}
    want = _plain(old)
    if not want.get("pools"):
        want["pools"] = {}                    # `pools:` with nothing under it reads as None
    if p["new_pool"]:
        entry = dict(p["keys"], rules=dict(p["add"]))
        want["pools"][pool] = _plain(entry)
        out = _add_pool(text, pool, entry)
    else:
        out = text
        for rid, fit in p["take"].items():
            try:
                out = rc.replace_fit_text(out, pool, rid, fit)
            except rc.ChangeError as exc:
                raise AdoptError(str(exc)) from None
            want["pools"][pool]["rules"][rid] = _plain(fit)
        for rid, fit in p["add"].items():
            out = _add_rule(out, pool, rid, fit)
            want["pools"][pool]["rules"][rid] = _plain(fit)
        if p["take"] or p["add"]:
            for k, v in p["keys"].items():
                out = _set_key(out, pool, k, v)
                want["pools"][pool][k] = _plain(v)
    try:
        back = _plain(yaml.load(out, Loader=_NoRepeatLoader))
    except yaml.YAMLError:
        back = None
    if back != want:
        raise AdoptError("rules/fitted.yaml: editing the entries as text would not give the "
                         "old fit with just those entries changed; nothing was written")
    for pid in (back.get("pools") or {}):
        try:
            facts.fitting_from_dict(back, pid, "rules/fitted.yaml (adopted)")
        except facts.FactsError as exc:
            raise AdoptError(f"after the change, pool {pid} would not load: {exc}; nothing "
                             "was written") from None
    return out


def _load(data: bytes, name: str) -> Any:
    """The YAML in `data`, or AdoptError on one line that names the file.
    The YAML error's own text is left out: it quotes the broken line."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise AdoptError(f"{name} is not UTF-8 text; nothing was written") from None
    try:
        return yaml.safe_load(text)
    except yaml.YAMLError as exc:
        mark = getattr(exc, "problem_mark", None)
        line = f" (line {mark.line + 1})" if getattr(mark, "line", None) is not None else ""
        raise AdoptError(f"{name} is not valid YAML{line}; nothing was written") from None


def _draft_entry(ws: Path, folder: str, pool: str) -> dict[str, Any]:
    p = Path(ws) / folder / "fitted.yaml"
    if not p.is_file():
        raise AdoptError(f"no draft {folder}/fitted.yaml")
    doc = _load(p.read_bytes(), f"{folder}/fitted.yaml") or {}
    if not isinstance(doc, Mapping):
        raise AdoptError(f"{folder}/fitted.yaml does not hold a mapping")
    pools = doc.get("pools") or {}
    if not isinstance(pools, Mapping):
        raise AdoptError(f"{folder}/fitted.yaml: `pools` is not a mapping")
    entry = pools.get(pool)
    if not isinstance(entry, Mapping):
        raise AdoptError(f"{folder}/fitted.yaml holds no entry for pool {pool}")
    return dict(entry)


def words(p: Mapping[str, Any]) -> list[str]:
    out = []
    for rid, fit in p["take"].items():
        out.append(f"{rid}: now {rc.fit_words(fit)}")
    for rid, fit in p["add"].items():
        out.append(f"{rid}: added, {rc.fit_words(fit)}")
    for rid, why in p["kept"].items():
        out.append(f"{rid}: kept as it is ({why})")
    if p.get("new_pool"):                     # the rest of the entry is written too
        for k, v in p["keys"].items():
            if k not in STAMP:
                flow = yaml.safe_dump(_plain(v), default_flow_style=True, width=4096,
                                      allow_unicode=True).strip()
                out.append(f"{k}: added too, {flow}")
    return out


def _read(ws: Path, pool: str, folder: str, who: str, day: str
          ) -> tuple[Path, bool, bytes, str, dict[str, Any], dict[str, Any]]:
    """(rules/fitted.yaml's path, whether it is there, its bytes, its text,
    the draft's entry as drafted, the plan)."""
    fp = facts.fitted_path(ws)
    had = fp.is_file()
    data = fp.read_bytes() if had else EMPTY
    cur_doc = _load(data, "rules/fitted.yaml")
    text = data.decode("utf-8")
    if cur_doc is None:                       # empty, or comments only: as if not there
        text = (text if not text or text.endswith("\n") else text + "\n") + EMPTY.decode()
        cur_doc = {}
    if not isinstance(cur_doc, Mapping):
        raise AdoptError("rules/fitted.yaml does not hold a mapping")
    pools = cur_doc.get("pools") or {}
    if not isinstance(pools, Mapping):
        raise AdoptError("rules/fitted.yaml: `pools` is not a mapping")
    cur = pools.get(pool)
    drafted = _draft_entry(ws, folder, pool)
    entry = dict(drafted)
    entry["fitted_by"] = f"ascender rules onboard ({folder}), approved by {who} on {day}"
    p = plan(ws, pool, entry, cur if isinstance(cur, Mapping) else None)
    if p["new_pool"] and not p["add"]:
        raise AdoptError(f"the draft {folder} holds no rules for pool {pool}, and pool {pool} "
                         "is not in rules/fitted.yaml yet; nothing was written. Run "
                         f"`ascender rules onboard --pool {pool}` again")
    return fp, had, data, text, drafted, p


def own_block(data: bytes, pool: str) -> Optional[str]:
    """The pool's own lines in rules/fitted.yaml (its key and its block,
    comments in it too), or None when the pool is not there. When the pool
    is there but not as a block, the whole file stands in for it."""
    text = data.decode("utf-8")
    doc = yaml.safe_load(text)
    pools = doc.get("pools") if isinstance(doc, Mapping) else None
    if not isinstance(pools, Mapping) or pool not in pools:
        return None
    lines = text.splitlines(keepends=True)
    try:
        start, end = _pool_lines(lines, pool)
    except AdoptError:
        return text
    pin = _indent(lines[start])
    while end > start + 1 and (not lines[end - 1].strip() or _indent(lines[end - 1]) <= pin):
        end -= 1                              # a comment after it is the next pool's
    return "".join(lines[start:end])


def code_sha(pool: str, folder: str, had: bool, data: bytes,
             drafted: Mapping[str, Any], p: Mapping[str, Any]) -> str:
    """The sha256 that the short code is the start of. It binds to what will
    be written for this pool only (issue #422): the pool's own block in
    rules/fitted.yaml, not the whole file, so a yes to one pool never makes
    another pool's yes stale. `fitted_by` (who and the day) is left out: the
    yes says who."""
    doc = {"pool": pool, "draft": folder,
           "fitted_block": own_block(data, pool) if had else None,
           "draft_entry": {k: v for k, v in drafted.items() if k != "fitted_by"},
           "take": p["take"], "add": p["add"], "kept": p["kept"],
           "keys": {k: v for k, v in p["keys"].items() if k != "fitted_by"}}
    return _sha(json.dumps(_plain(doc), sort_keys=True).encode("utf-8"))


def folder_in(ws: Path, folder: str) -> str:
    """The draft folder as a path in the workspace (AdoptError when it is
    outside it)."""
    ws = Path(ws)
    given = Path(str(folder or "").strip())
    if not str(given) or str(given) == ".":
        raise AdoptError("say which draft (--draft rules/drafts/onboard-<pool>-<day>)")
    full = (given if given.is_absolute() else ws / given).resolve()
    try:
        return full.relative_to(ws.resolve()).as_posix()
    except ValueError:
        raise AdoptError(f"the draft {folder} is not in the workspace") from None


def _declared(ws: Path, pool: str) -> None:
    from detectors.core import scope
    cp = Path(ws) / "cluster.yaml"
    if not cp.is_file():
        raise AdoptError("there is no cluster.yaml yet; a pool is fitted after it is declared")
    cluster = scope.load_cluster(cp)
    if pool not in cluster.pool_ids():
        raise AdoptError(f"pool {pool} is not in cluster.yaml (its pools: "
                         f"{', '.join(cluster.pool_ids()) or 'none'})")


def preview(ws: Path, *, pool: str, folder: str, at: Optional[str] = None) -> dict[str, Any]:
    """What `approve` would write, and its short code. Changes nothing."""
    ws = Path(ws)
    folder = folder_in(ws, folder)
    _declared(ws, pool)
    day = (at or ledger.now_text())[:10]
    _fp, had, data, text, drafted, p = _read(ws, pool, folder, "the owner", day)
    lines = words(p)
    changed = bool(p["take"] or p["add"])
    if changed:
        new_text(text, pool, p)               # it must be writable; AdoptError if not
    sha = code_sha(pool, folder, had, data, drafted, p)
    report = Path(ws) / folder / "report.md"
    return {"changed": changed, "plan": p, "lines": lines, "sha256": sha,
            "code": sha[:CODE_LEN], "folder": folder, "fitted_exists": had,
            "report": f"{folder}/report.md" if report.is_file() else None}


def approve(ws: Path, *, pool: str, folder: str, digest: str, who: str, quote: str,
            environ: Optional[Mapping[str, str]] = None,
            at: Optional[str] = None) -> dict[str, Any]:
    """The owner's yes in chat: write the draft into rules/fitted.yaml for
    `pool`, when `digest` is the short code `preview` gave and the owner's
    words hold it."""
    from ascender import cluster_change
    unattended.refuse_if_set("changing rules/fitted.yaml", environ)
    try:
        who = cluster_change._person(who, "changing rules/fitted.yaml")
    except cluster_change.ClusterChangeError as exc:
        raise AdoptError(str(exc)) from None
    digest = str(digest or "").strip()
    if not digest:
        raise AdoptError("a yes names the short code (--digest CODE); nothing was written. "
                         "Show the owner what would change first (`ascender rules adopt`, "
                         "without approve)")
    if not str(quote or "").strip():
        raise AdoptError("a yes needs the owner's words (--quote); nothing was written")
    ws = Path(ws)
    folder = folder_in(ws, folder)
    _declared(ws, pool)
    return adopt(ws, pool=pool, folder=folder, who=who, source="chat", at=at,
                 environ=environ, digest=digest, quote=quote)


def adopt(ws: Path, *, pool: str, folder: str, who: str, source: str,
          item: Optional[str] = None, at: Optional[str] = None,
          environ: Optional[Mapping[str, str]] = None,
          digest: Optional[str] = None, quote: Optional[str] = None,
          bundle: Optional[Mapping[str, Any]] = None) -> dict[str, Any]:
    """Put the draft in `folder` (rules/drafts/onboard-<pool>-<day>) into
    rules/fitted.yaml for `pool`, keeping the owner's own choices. With
    `digest`, it writes only when that is the short code of what it would
    write (`preview`), and `quote` holds it. The fast path passes `bundle`
    (its own yes covers the write, and the draft's sha256 is checked against
    it)."""
    unattended.refuse_if_set("changing rules/fitted.yaml", environ)
    if source not in ledger.HUMAN_SOURCES:
        raise AdoptError(f"only the owner approves a refit (source {source!r} is not one of "
                         f"{ledger.HUMAN_SOURCES})")
    who = str(who or "").strip()
    if not who or who.lower() in ledger.NOT_A_PERSON or who.startswith("<"):
        raise AdoptError("say who approves it (the person's name)")
    ws = Path(ws)
    day = (at or ledger.now_text())[:10]
    with rc.fitted_locked(ws):         # read, check and write as one (issue #422)
        fp, had, data, text, drafted, p = _read(ws, pool, folder, who, day)
        lines = words(p)
        if not (p["take"] or p["add"]):
            return {"changed": False, "plan": p, "lines": lines, "backup": None, "event": None,
                    "folder": folder}
        sha = code_sha(pool, folder, had, data, drafted, p)
        has_code = None
        if bundle is not None:
            from ascender.bootstrap import fastscope
            draft_file = (ws / folder_in(ws, folder) / "fitted.yaml")
            fastscope.check_part(bundle, f"fit:{pool}", _sha(draft_file.read_bytes()))
        elif digest is not None:
            want = str(digest or "").strip().lower()
            if len(want) < CODE_LEN or not sha.startswith(want):
                raise AdoptError(f"the short code of what would be written is {sha[:CODE_LEN]}, "
                                 f"the answer names {want or 'none'}; nothing was written. Show "
                                 "the owner what would change now (`ascender rules adopt`, "
                                 "without approve)")
            from ascender import owner_words
            has_code = owner_words.check(sha[:CODE_LEN], quote, AdoptError)
        out = new_text(text, pool, p)
        name = Path(folder).name
        backup = fp.with_name(f"fitted.yaml.bak-{day}-{name}")
        if backup.exists() and backup.read_bytes() != data:
            backup = fp.with_name(f"fitted.yaml.bak-{day}-{name}-{_sha(data)[:8]}")
        if had and not backup.exists():
            files.atomic_write_text(backup, data.decode("utf-8"))
        from ascender import owner_files
        before = owner_files.read(fp)
        files.atomic_write_text(fp, out)
        cid = str((yaml.safe_load((ws / "cluster.yaml").read_text(encoding="utf-8")) or {})
                  .get("cluster_id") or "") if (ws / "cluster.yaml").is_file() else ""
        detail = {"draft": folder, "item": item, "changed": sorted(p["take"]),
                  "added": sorted(p["add"]), "kept": dict(p["kept"]),
                  "fitted_before_sha256": _sha(data),
                  "fitted_sha256": _sha(out.encode("utf-8")),
                  owner_files.KEY: [owner_files.stamp(ws, fp, before)],
                  "backup": str(backup.relative_to(ws)) if had else None}
        if digest is not None:
            detail.update(short_code=sha[:CODE_LEN], sha256=sha, quote=str(quote),
                          reply_has_code=has_code)
        if bundle is not None:
            detail.update(source=f"fast path {str(bundle.get('code'))[:CODE_LEN]}")
        ev = ledger.make(ADOPTED, who=who, source=source, cluster_id=cid, pool_id=pool, at=at,
                         detail=detail)
        ledger.append(ledger.workspace_events(ws), [ev])
        return {"changed": True, "plan": p, "lines": lines,
                "backup": str(backup.relative_to(ws)) if had else None, "event": ev["event_id"],
                "folder": folder}

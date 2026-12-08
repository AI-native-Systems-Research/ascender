"""The one record of every go that is not a launch (merge step 4, fold 8).

A plan, a draft answer becoming final, filing an issue and a rung 3
hand-off each need the owner's go (G3, gocheck.py). The go is checked by
G3's stateless check; this module makes it used once, and is the proof
later steps read:

    check()    G3's check of the owner's go (inbox item, or a quote typed in
               chat or on the case page). Writes nothing.
    use()      record the go as used, for one case and one action: one row
               in the study's runtime DB (store.py `goes`). One INSERT
               decides: a second use of the same go is refused, atomically.
    require()  the proof a go was given for this exact file: its row, with
               G3's check passing for it again now. finalize_answer.py and
               import_sim2real.py call it.

The key of a go is its inbox item (["inbox", item_id]), or what the owner
typed ([source, kind, subject digest, quote digest]). It is unique in each
study's DB, and an inbox answer file (its digest) is one go.

One go never counts for two cases:
- an inbox item must name the case it is used for (its `case_id` header);
  an item that names no case, or another one, is refused;
- before the INSERT, every other study DB in the workspace's runs/ is read:
  a go already used there (for any case) is refused. That matters for a
  typed go, whose short code is the file's bytes alone.

Old studies (decision 5): a study made before this record existed may
hold a review record (`<study>/reviews/<kind>-<sha16>.json`, _review.py) for
its draft or rung 3 hand-off. require() still accepts one, checked as
before (G3's check passes for it again), but only when it was written
before its DB got the `goes` table (meta.goes_since), or the study has no
DB. Nothing here rewrites a stored study, and no review record is written
any more.

Unattended: G3's check refuses a chat or ui go, any issue go and any rung 3
go (unattended.py); re-checking a go already used (require) follows the
plan and draft rules (inbox yes, chat or ui no), as review records did.

**Under the owner's standing rule** (findings guide design, owner
2026-11-25; ascender/standing_rule.py). With the rule on, Ascender approves
its own plan and its draft answer, with no go from the owner:

    use_rule() ask standing_rule.check_plan / check_draft for this workspace;
               when it approves, record the approval as used, for one case
               and one action: one row in the study's runtime DB (store.py
               `rule_goes`, its own table: the `goes` table holds only the
               owner's goes). Its key is ["standing-rule", kind, subject
               digest, case ID]; one INSERT decides, and the same file is
               never approved under the rule twice, for any case (every
               study DB in runs/ is read first).

Only a plan and a draft: an issue and a rung 3 hand-off always need the
owner's go. Nothing here decides what qualifies: standing_rule.py does.
require() accepts such a row for this exact file when the rule still stood
for it (standing_rule.stood: the event it names turned the rule on for this
step, and the rule was not turned off before the row's time); its proof
says source `standing-rule` and names that event. With the rule off (the
default) no row is written, and every go is the owner's, as before.
"""
from __future__ import annotations

import datetime as dt
import json
import secrets
import sqlite3
from pathlib import Path
from typing import Any, Mapping, Sequence

from ascender import inbox as IB
from . import gocheck as G
from .canonical import canonical_json
from .store import GoUsed, StoreError, now, open_store

KINDS = tuple(G.KINDS)
SOURCES = ("inbox", "chat", "ui")
#: The approval source of a plan or draft approved under the owner's
#: standing rule (ascender/standing_rule.py SOURCE), and the kinds it may be.
RULE_SOURCE = "standing-rule"
RULE_WHO = "ascender"
RULE_KINDS = ("plan", "draft")
#: Where each study's runtime DB sits under the workspace's runs/:
#: runs/<repo>/<slug>/.runtime/runtime.sqlite3 (_study.py, new_study.py).
DB_GLOB = "*/*/.runtime/runtime.sqlite3"


class GoError(Exception):
    """The go is refused, or no go is recorded; the message says why."""


def use_key(facts: Mapping[str, Any]) -> list[Any]:
    """What makes a go one go: its inbox item, or what the owner typed (in
    chat, or on the case page, with the short code)."""
    if facts.get("source") == "inbox":
        return ["inbox", facts.get("item_id")]
    return [facts.get("source") or "chat", facts.get("kind"), facts.get("subject_digest"),
            facts.get("quote_digest")]


def _key_text(key: Any) -> str:
    return canonical_json(list(key))


def db_path(study: Path) -> Path:
    from ascender.investigation import _study
    try:
        info = _study.resolve(Path(study))
    except _study.StudyFileError as e:
        raise GoError(str(e)) from None
    if info.db_path is None:
        raise GoError(f"{study}: where this study's runtime DB is can't be told (no "
                      "study.json, and the workspace can't be told)")
    return info.db_path


# --- check ------------------------------------------------------------------- #

def check(kind: str, subject: Path, *, item: Path | None = None, quote: str | None = None,
          who: str | None = None, source: str = "chat", name: str | None = None,
          env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """G3's check of the owner's go for `subject`. Returns its facts plus
    what use() records (the item's path, or the quote); writes nothing."""
    if (item is None) == (quote is None):
        raise GoError("a go comes from an inbox item, or a quote with who")
    try:
        s = G.subject(kind, Path(subject), name)
        if item is not None:
            facts = G.check_item(s, Path(item), env=env)
        else:
            facts = G.check_chat(s, quote=quote, who=who, env=env, source=source)
    except G.GoCheckError as e:
        raise GoError(str(e)) from None
    out = dict(facts, use_key=use_key(facts))
    if item is not None:
        out["item_path"] = str(Path(item).expanduser().resolve())
    else:
        out["quote"] = quote
    return out


def _item_case(item_path: str) -> Any:
    try:
        text = IB.read_regular(Path(item_path), "item").decode("utf-8")
        head, _ = G._split_item(text)
    except (IB.InboxError, UnicodeDecodeError, G.GoCheckError) as e:
        raise GoError(f"the go's inbox item can't be read: {e}") from None
    return head.get("case_id")


# --- used once ------------------------------------------------------------- #

def _read_only(db: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return conn


def used_elsewhere(key: list[Any], *, runs_root: Path | None,
                   skip: Path | None = None, also: Sequence[Path] = ()) -> dict | None:
    """The row of this go in any study DB under `runs_root`, or in `also`
    (the DBs of the workspace's cases' studies, wherever they are), but
    `skip`; else None. A DB that can't be read refuses (it could hold the
    go); a DB from before the `goes` table holds none."""
    if runs_root is None:
        raise GoError("whether this go was used for another finding can't be told: the "
                      "workspace's runs/ folder is not known")
    text = _key_text(key)
    skip_r = Path(skip).resolve() if skip is not None else None
    dbs, seen = [], set()
    for db in [*sorted(Path(runs_root).glob(DB_GLOB)), *[Path(a) for a in also]]:
        r = db.resolve()
        if r in seen or (skip_r is not None and r == skip_r) or not db.is_file():
            continue
        seen.add(r)
        dbs.append(db)
    for db in dbs:
        try:
            conn = _read_only(db)
            try:
                r = None
                for table in ("goes", "rule_goes"):
                    if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' "
                                        "AND name=?", (table,)).fetchone():
                        continue
                    r = conn.execute(f"SELECT * FROM {table} WHERE use_key = ?",
                                     (text,)).fetchone()
                    if r is not None:
                        break
            finally:
                conn.close()
        except sqlite3.Error as e:
            raise GoError(f"whether this go was used for another finding can't be told: "
                          f"{db}: {e}") from None
        if r is not None:
            return dict(r, db=str(db))
    return None


def _dbs(runs_root: Path | None, also: Sequence[Path]) -> list[Path]:
    if runs_root is None:
        raise GoError("whether this file was approved under the standing rule before "
                      "can't be told: the workspace's runs/ folder is not known")
    out, seen = [], set()
    for db in [*sorted(Path(runs_root).glob(DB_GLOB)), *[Path(a) for a in also]]:
        r = db.resolve()
        if r in seen or not db.is_file():
            continue
        seen.add(r)
        out.append(db)
    return out


def rule_used_for_file(kind: str, subject_digest: str, *, runs_root: Path | None,
                       also: Sequence[Path] = (), here: Path | None = None) -> dict | None:
    """A row approving this very file (kind and digest) under the standing
    rule, for any case, in any study DB of the workspace (and `here`); else
    None. A file is approved under the rule once: a second case with the
    same bytes asks the owner. A DB that can't be read refuses."""
    dbs = _dbs(runs_root, [*also, *([here] if here is not None else [])])
    for db in dbs:
        try:
            conn = _read_only(db)
            try:
                if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND "
                                    "name='rule_goes'").fetchone():
                    continue
                r = conn.execute("SELECT * FROM rule_goes WHERE kind = ? AND "
                                 "subject_digest = ? ORDER BY used_at LIMIT 1",
                                 (kind, subject_digest)).fetchone()
            finally:
                conn.close()
        except sqlite3.Error as e:
            raise GoError(f"whether this file was approved under the standing rule before "
                          f"can't be told: {db}: {e}") from None
        if r is not None:
            return dict(r, db=str(db))
    return None


def _old_record_use(study: Path, facts: Mapping[str, Any]) -> dict | None:
    """An older study's review record that used this same go (decision 5):
    the record names the same inbox item, or the same typed quote. Such a go
    was used before the go record began, so it is never used again."""
    from ascender.investigation import _review as R
    digest = str(facts.get("subject_digest") or "")
    bare = digest.split(":", 1)[1] if digest.startswith("sha256:") else digest
    if not bare or facts.get("kind") not in KINDS:
        return None
    rp = R.record_path(Path(study), str(facts["kind"]), bare)
    if not rp.is_file():
        return None
    try:
        rec = json.loads(rp.read_text(encoding="utf-8"))
        check_ = rec.get("check") if isinstance(rec, dict) else None
    except (OSError, ValueError):
        check_ = None
    if not isinstance(check_, dict):
        raise GoError(f"{rp}: an old review record for this file can't be read, so "
                      "whether this go was used before can't be told")
    if use_key(check_) == use_key(facts):
        return {"go_id": None, "kind": facts.get("kind"), "used_at": rec.get("at"),
                "case_id": "(an older study's review record)", "action": str(rp)}
    return None


def used(study: Path, key: list[Any], *, runs_root: Path | None,
         also: Sequence[Path] = (), facts: Mapping[str, Any] | None = None) -> dict | None:
    """This go's row, in this study's DB or any other in the workspace (or an
    older study's review record that used it), or None."""
    if facts is not None:
        old = _old_record_use(study, facts)
        if old is not None:
            return old
    db = db_path(study)
    if db.is_file():
        try:
            st = open_store(db, create=False)
        except StoreError as e:
            raise GoError(f"the study's runtime DB can't be read: {e}") from None
        try:
            row = st.find_go(_key_text(key)) or st.find_rule_go(_key_text(key))
        finally:
            st.close()
        if row is not None:
            return dict(row, db=str(db))
    return used_elsewhere(key, runs_root=runs_root, skip=db, also=also)


def _refused_used(row: Mapping[str, Any]) -> GoError:
    return GoError(f"this {row.get('kind')} go was already used (go {row.get('go_id')} at "
                   f"{row.get('used_at')}, for finding {row.get('case_id')}: "
                   f"{row.get('action')}); a go is used once")


def use(study: Path, facts: Mapping[str, Any], *, case_id: str, action: str,
        runs_root: Path | None, env: Mapping[str, str] | None = None,
        also: Sequence[Path] = ()) -> dict[str, Any]:
    """Record the go in `facts` (check()'s output) as used for `case_id`, to
    do `action`. Call it before acting on the go. Refuses a go used before
    (here or for another case) and an inbox item that names no case or
    another one. Returns the row."""
    if not (isinstance(facts, Mapping) and facts.get("ok") is True):
        raise GoError("the go check did not pass")
    kind, source = facts.get("kind"), facts.get("source")
    if kind not in KINDS:
        raise GoError(f"kind must be one of {', '.join(KINDS)}")
    if source not in SOURCES:
        raise GoError(f"source must be one of {', '.join(SOURCES)}")
    if not (isinstance(case_id, str) and case_id.strip()):
        raise GoError("a go is used for one finding: give its ID")
    if not (isinstance(action, str) and action.strip()):
        raise GoError("say what the go is used for")
    key = use_key(facts)
    if key != list(facts.get("use_key") or key):
        raise GoError("the go's key does not match its check")
    if source == "inbox":
        if not facts.get("item_path") or not facts.get("answer_digest"):
            raise GoError("an inbox go needs its item's path and its answer's digest")
        named = _item_case(str(facts["item_path"]))
        if named != case_id:
            raise GoError(f"item {facts.get('item_id')} is for finding {named!r}, not "
                          f"{case_id!r}: an inbox go names the one finding it is for")
    elif not facts.get("quote") or not facts.get("quote_digest"):
        raise GoError(f"a {source} go needs what the owner typed")
    other = (_old_record_use(study, facts)
             or used_elsewhere(key, runs_root=runs_root, skip=db_path(study), also=also))
    if other is not None:
        raise _refused_used(other)
    check_out = {k: v for k, v in facts.items()
                 if k not in ("use_key", "item_path", "quote", "study")}
    row = {"go_id": "go-" + secrets.token_hex(8), "use_key": _key_text(key), "kind": kind,
           "case_id": case_id, "action": action.strip(), "who": str(facts.get("who") or ""),
           "source": source, "short_code": facts.get("short_code"),
           "subject": facts.get("subject"), "subject_digest": facts.get("subject_digest"),
           "item_id": facts.get("item_id") if source == "inbox" else None,
           "item_path": facts.get("item_path") if source == "inbox" else None,
           "answer_digest": facts.get("answer_digest") if source == "inbox" else None,
           "quote": facts.get("quote") if source != "inbox" else None,
           "quote_digest": facts.get("quote_digest") if source != "inbox" else None,
           "check_json": json.dumps(check_out, sort_keys=True), "used_at": now()}
    try:
        st = open_store(db_path(study), create=True)
    except StoreError as e:
        raise GoError(f"the study's runtime DB can't be opened: {e}") from None
    try:
        got = st.insert_go(row, env=env)
    except GoUsed as e:
        raise _refused_used(e.row) from None
    except (StoreError, sqlite3.Error) as e:
        raise GoError(f"the go is not recorded: {e}") from None
    finally:
        st.close()
    return public(got)


# --- under the standing rule ------------------------------------------------ #

def rule_key(kind: str, subject_digest: str, case_id: str) -> list[Any]:
    """What makes an approval under the standing rule one approval."""
    return [RULE_SOURCE, kind, subject_digest, case_id]


def use_rule(study: Path, *, kind: str, subject: Path, case_id: str, action: str,
             workspace: Path, runs_root: Path | None, env: Mapping[str, str] | None = None,
             also: Sequence[Path] = (), name: str | None = None) -> dict[str, Any]:
    """Approve a plan or a draft answer under the owner's standing rule, and
    record it as used for `case_id`, to do `action`. standing_rule.py decides
    whether it qualifies (check_plan, check_draft); when it does not, this
    refuses with its reason and writes nothing (the owner's go is asked, as
    before). Refuses a file already approved under the rule, here or for any
    other case. Returns the row (source standing-rule, who ascender, and the
    event that turned the rule on)."""
    from ascender import standing_rule
    if kind not in RULE_KINDS:
        raise GoError(f"only a {' or a '.join(RULE_KINDS)} is approved under the standing "
                      f"rule; a {kind} needs the owner's go")
    if not (isinstance(case_id, str) and case_id.strip()):
        raise GoError("an approval is used for one finding: give its ID")
    if not (isinstance(action, str) and action.strip()):
        raise GoError("say what the approval is used for")
    try:
        s = G.subject(kind, Path(subject), name)
    except G.GoCheckError as e:
        raise GoError(str(e)) from None
    check = standing_rule.check_plan if kind == "plan" else standing_rule.check_draft
    grant = check(Path(workspace))
    if not grant.ok:
        raise GoError(f"the standing rule does not approve this {kind}: {grant.why}")
    rec = grant.record()
    key = rule_key(kind, s.digest, case_id)
    here = db_path(study)
    other = (used_elsewhere(key, runs_root=runs_root, skip=here, also=also)
             or rule_used_for_file(kind, s.digest, runs_root=runs_root, also=also,
                                   here=here))
    if other is not None:
        raise _refused_used(other)
    row = {"go_id": "rgo-" + secrets.token_hex(8), "use_key": _key_text(key), "kind": kind,
           "case_id": case_id, "action": action.strip(), "rule_event": rec["rule_event"],
           "rule_by": rec["rule_by"], "rule_on_at": rec["rule_on_at"], "why": rec["why"],
           "subject": s.name, "subject_digest": s.digest,
           "grant_json": json.dumps(rec, sort_keys=True), "used_at": now()}
    try:
        st = open_store(here, create=True)
    except StoreError as e:
        raise GoError(f"the study's runtime DB can't be opened: {e}") from None
    try:
        got = st.insert_rule_go(row, env=env)
    except GoUsed as e:
        raise _refused_used(e.row) from None
    except (StoreError, sqlite3.Error) as e:
        raise GoError(f"the approval under the standing rule is not recorded: {e}") from None
    finally:
        st.close()
    return public_rule(got)


def list_used(study: Path) -> list[dict[str, Any]]:
    """Every go used in this study, oldest first (read only; [] without a DB):
    the owner's goes and the approvals under the standing rule."""
    db = db_path(study)
    if not db.is_file():
        return []
    try:
        st = open_store(db, create=False)
    except StoreError as e:
        raise GoError(f"the study's runtime DB can't be read: {e}") from None
    try:
        rows = [public(r) for r in st.list_goes()]
        rows += [public_rule(r) for r in st.list_rule_goes()]
    finally:
        st.close()
    return sorted(rows, key=lambda r: (str(r.get("used_at") or ""), str(r.get("go_id"))))


PUBLIC_KEYS = ("go_id", "kind", "case_id", "action", "who", "source", "short_code", "subject",
               "subject_digest", "item_id", "answer_digest", "quote_digest", "used_at")


def public(row: Mapping[str, Any]) -> dict[str, Any]:
    """A go's row as callers keep it (no quote text, no check blob)."""
    return {k: row.get(k) for k in PUBLIC_KEYS}


def public_rule(row: Mapping[str, Any]) -> dict[str, Any]:
    """An approval under the standing rule, with the same keys as an owner's
    go (no short code, item or quote: nobody gave a go), plus the event that
    turned the rule on and why the rule approved it."""
    out = {k: row.get(k) for k in PUBLIC_KEYS}
    out.update(who=RULE_WHO, source=RULE_SOURCE,
               **{k: row.get(k) for k in ("rule_event", "rule_by", "rule_on_at", "why")})
    return out


# --- proof ----------------------------------------------------------------- #

def _recheck(row: Mapping[str, Any], subject: Path, env: Mapping[str, str] | None
             ) -> tuple[list[str], str]:
    """G3's check again for a used go: (problems, note)."""
    try:
        check = json.loads(row.get("check_json") or "{}")
    except ValueError:
        return ["the go's recorded check can't be read"], ""
    s_name = check.get("subject")
    try:
        s = G.subject(row["kind"], subject, s_name)
        if row["source"] == "inbox":
            now_ = G.check_item(s, Path(str(row["item_path"])), env=env, recorded=True)
            keys = ("item_id", "answer_digest")
        else:
            now_ = G.check_chat(s, quote=row.get("quote"), who=row.get("who"), env=env,
                                recorded=True, source=row["source"])
            keys = ("quote_digest",)
    except (G.GoCheckError, OSError) as e:
        return [f"G3's go check refuses it now: {e}"], ""
    out = [f"{k} is {row.get(k)!r} but G3's check now gives {now_.get(k)!r}"
           for k in ("kind", "source", "who", "short_code", "subject_digest") + keys
           if now_.get(k) != row.get(k)]
    if out:
        return out, ""
    where = (f"inbox item {now_['item_id']}" if row["source"] == "inbox"
             else f"{row['source']} quote")
    return [], f"G3 go check passed again ({row['kind']}, {where}, by {now_['who']})"


def _recheck_rule(row: Mapping[str, Any], kind: str) -> tuple[list[str], str]:
    """An approval under the standing rule, checked again: the event it names
    turned the rule on for this step, in this workspace, and the rule was not
    turned off before the row's time (standing_rule.stood). (problems, note)"""
    from ascender import standing_rule
    from ascender.investigation import _config
    try:
        ws = _config.runs_root().parent
    except _config.ConfigError as e:
        return [f"the workspace can't be told, so the standing rule can't be read: {e}"], ""
    ok, why = standing_rule.stood(ws, row.get("rule_event"), at=row.get("used_at"), step=kind)
    if not ok:
        return [why], ""
    return [], f"approved under the standing rule ({kind}): {why}"


def _when(text: Any) -> dt.datetime | None:
    if not isinstance(text, str):
        return None
    t = text.strip()
    if t.endswith("Z"):
        t = t[:-1] + "+00:00"
    try:
        d = dt.datetime.fromisoformat(t)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=dt.timezone.utc)


def require(study: Path, *, kind: str, file: Path, env: Mapping[str, str] | None = None,
            go_id: str | None = None) -> dict[str, Any]:
    """The proof that the owner gave a `kind` go for `file` (a path relative to
    the study) as it is now, or that the standing rule approved it (a plan or
    a draft; module docstring). Returns {go_id | review, who, source,
    short_code, sha256, note, legacy} (and rule_event, rule_by, rule_on_at
    for an approval under the rule). With `go_id`, only that go counts (the
    one just used). Raises GoError naming what is missing."""
    from ascender.investigation import _review as R
    from ascender.investigation import _study
    study = Path(study)
    path = study / file
    try:
        data = path.read_bytes()
    except OSError as e:
        raise GoError(f"{path}: {e.strerror or e}") from None
    sha = IB.sha256_hex(data)
    bare = sha.split(":", 1)[1] if sha.startswith("sha256:") else sha
    try:
        db = db_path(study)
    except GoError:
        db = None           # no DB can be told for it: only an old record can hold
    since = None
    problems: list[str] = []
    if db is not None and db.is_file():
        try:
            st = open_store(db, create=False)
        except StoreError as e:
            raise GoError(f"the study's runtime DB can't be read: {e}") from None
        try:
            rows = st.list_goes(kind=kind, subject_digest=sha)
            rule_rows = (st.list_rule_goes(kind=kind, subject_digest=sha)
                         if kind in RULE_KINDS else [])
            since = st.goes_since()
        finally:
            st.close()
        if go_id is not None:
            rows = [r for r in rows if r["go_id"] == go_id]
            rule_rows = [r for r in rule_rows if r["go_id"] == go_id]
            if not rows and not rule_rows:
                raise GoError(f"go {go_id} is not a {kind} go for "
                              f"{Path(file).as_posix()} as it is now")
        for row in rows:
            bad, note = _recheck(row, path, env)
            if not bad:
                return {"go_id": row["go_id"], "case_id": row["case_id"], "who": row["who"],
                        "source": row["source"], "short_code": row["short_code"],
                        "sha256": bare, "note": note, "legacy": False}
            problems += [f"go {row['go_id']}: {p}" for p in bad]
        for row in rule_rows:
            bad, note = _recheck_rule(row, kind)
            if not bad:
                return {"go_id": row["go_id"], "case_id": row["case_id"], "who": RULE_WHO,
                        "source": RULE_SOURCE, "short_code": None,
                        "rule_event": row["rule_event"], "rule_by": row["rule_by"],
                        "rule_on_at": row["rule_on_at"], "sha256": bare, "note": note,
                        "legacy": False}
            problems += [f"approval {row['go_id']} under the standing rule: {p}" for p in bad]
        if problems:
            raise GoError(f"the {kind} go for {Path(file).as_posix()} is refused: "
                          + "; ".join(problems))
    if go_id is not None:
        raise GoError(f"go {go_id} is not recorded in this study")
    # An older study: its review record, if it was written before this DB
    # had the goes table (or the study has no DB at all: every new go is a
    # row, and using one makes the DB, so such a record is from before).
    rp = R.record_path(study, kind, bare)
    if not rp.is_file():
        raise GoError(f"no {kind} go is recorded for {Path(file).as_posix()} (sha256 "
                      f"{bare[:16]}...): the owner's go must be given and used first")
    try:
        name = _study.resolve(study).name
        rec, rp, _, note = R.require(study, kind=kind, name=name, file=Path(file), env=env)
    except (R.ReviewError, _study.StudyFileError) as e:
        raise GoError(str(e)) from None
    if since is not None:
        at, cut = _when(rec.get("at")), _when(since)
        if at is None or cut is None or not at < cut:
            raise GoError(f"{rp}: a review record is proof only for a go given before "
                          f"this study's go record began ({since}); this go must be used "
                          "through the go record")
    return {"review": str(rp), "who": rec.get("who"), "source": rec.get("source"),
            "short_code": rec.get("short_code"), "sha256": bare, "note": note,
            "legacy": True}

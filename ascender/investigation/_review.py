"""Review records: a person's go for one exact file in a study.

A review record lives at `<study>/reviews/<kind>-<first 16 hex of sha256>.json`:

    {"schema": "investigation.review/v1",
     "kind": "<kind>",                 a kind G3's go check knows
                                       (runtime/gocheck.py KINDS), e.g. "draft"
     "study": "<study name>",
     "file": "<path of the reviewed file, relative to the study>",
     "sha256": "<sha256 of that file's bytes, 64 hex>",
     "decision": "go",
     "who": "<the owner's name>",
     "at": "<UTC time, ISO 8601>",
     "source": "chat" | "ui" | "inbox",
     "short_code": "<the card's 12-hex code>",
     "item": "<path of the inbox item file>",       source inbox only
     "quote": "<what the owner typed, verbatim>",    source chat or ui
     "check": {<what G3's go check returned>}}

The record ties the go to the file's content hash: a file changed after its
review has no record. `kind`, `sha256`, `who`, `source` and `short_code`
use the names G3's go check prints, and `check` holds its whole output.
record_go() runs the check and writes the record (from_check() builds
one from a check's output, write() saves it).

A record is accepted only if G3's check passes for it again now
(approval_check()): the check is re-run for the same kind and file, on the
record's inbox item (or its chat quote), and what it returns must match the
record. So a hand-written record, or one whose item, answer or quote
changed, is refused. The check keeps no memory, so "used once" is the
caller's job (Ascender's). In an unattended session G3's check refuses a
chat go, so a chat-reviewed record is accepted only in an attended session.
An unattended session never records a rung 3 go (rung 3 needs someone
present): record_go() refuses it. Re-checking a rung 3 record made in an
attended session follows the plan and draft rules (inbox yes, chat no).
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Mapping

from ascender.investigation.runtime import gocheck as G

SCHEMA = "investigation.review/v1"
DIR = "reviews"
SOURCES = ("chat", "inbox", "ui")
HEX64 = re.compile(r"[0-9a-f]{64}")
CODE = re.compile(r"[0-9a-f]{12}")
# The record fields that must equal what G3's check returns. G3 writes the
# file's digest as "sha256:<hex>"; the record keeps the bare hex.
CHECKED = (("kind", "kind"), ("source", "source"), ("who", "who"),
           ("short_code", "short_code"))
DIGEST_PREFIX = "sha256:"


class ReviewError(Exception):
    pass


def sha256_file(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def record_path(study: Path, kind: str, sha: str) -> Path:
    return Path(study) / DIR / f"{kind}-{sha[:16]}.json"


def check_record(rec, *, kind: str, study: str, file: str, sha: str) -> list[str]:
    """Shape and binding problems ([] = fine)."""
    if not isinstance(rec, dict):
        return ["the review record is not a JSON object"]
    out = []
    want = {"schema": SCHEMA, "kind": kind, "study": study, "file": file, "decision": "go"}
    for k, v in want.items():
        if rec.get(k) != v:
            out.append(f"{k} is {rec.get(k)!r}, expected {v!r}")
    got = rec.get("sha256")
    if not (isinstance(got, str) and HEX64.fullmatch(got)):
        out.append("sha256 must be 64 lowercase hex")
    elif got != sha:
        out.append(f"sha256 {got[:16]}... is not the file's {sha[:16]}... (the file "
                   "changed after the review)")
    if not (isinstance(rec.get("who"), str) and rec["who"].strip()):
        out.append("who: required (the owner's name)")
    if not (isinstance(rec.get("at"), str) and rec["at"].strip()):
        out.append("at: required")
    if rec.get("source") not in SOURCES:
        out.append(f"source must be one of {', '.join(SOURCES)}")
    code = rec.get("short_code")
    if not (isinstance(code, str) and CODE.fullmatch(code)):
        out.append("short_code must be 12 lowercase hex")
    return out


def _rerun(rec: dict, study: Path, env: Mapping[str, str] | None) -> dict:
    """Run G3's check again for this record. Raises G.GoCheckError."""
    check = rec.get("check")
    s = G.subject(rec["kind"], study / rec["file"], name=check.get("subject"))
    if rec["source"] == "inbox":
        item = rec.get("item")
        if not (isinstance(item, str) and item.strip()):
            raise G.GoCheckError("item: required for an inbox go (the inbox item's path)")
        return G.check_item(s, Path(item).expanduser(), env=env, recorded=True)
    return G.check_chat(s, quote=rec.get("quote"), who=rec.get("who"), env=env,
                        recorded=True, source=rec["source"])


def approval_check(rec: dict, record_file: Path, *,
                   env: Mapping[str, str] | None = None) -> tuple[list[str], str]:
    """G3's go check, re-run for this record: (problems, note). The record's
    shape is check_record()'s; this is called after it passes."""
    check = rec.get("check")
    if not (isinstance(check, dict) and check.get("ok") is True):
        return ["check: must hold the output of a passing G3 go-check"], ""
    if rec.get("kind") not in G.KINDS:
        return [f"kind {rec.get('kind')!r} is not one G3's go check knows "
                f"({', '.join(G.KINDS)})"], ""
    out = [f"{k} is {rec.get(k)!r} but the check says {check.get(c)!r}"
           for k, c in CHECKED if rec.get(k) != check.get(c)]
    if check.get("subject_digest") != DIGEST_PREFIX + str(rec.get("sha256")):
        out.append(f"sha256 is not the digest the check names "
                   f"({check.get('subject_digest')!r})")
    if out:
        return out, ""
    study = Path(record_file).parent.parent
    try:
        now = _rerun(rec, study, env)
    except (G.GoCheckError, OSError) as e:
        return [f"G3's go check refuses it now: {e}"], ""
    keys = ("item_id", "answer_digest") if rec["source"] == "inbox" else ("quote_digest",)
    for k in ("kind", "source", "who", "short_code", "subject", "subject_digest") + keys:
        if now.get(k) != check.get(k):
            out.append(f"check.{k} is {check.get(k)!r} but G3's check now gives "
                       f"{now.get(k)!r}")
    if out:
        return out, ""
    where = f"inbox item {now['item_id']}" if rec["source"] == "inbox" else f"{rec['source']} quote"
    return [], f"G3 go check passed again ({rec['kind']}, {where}, by {now['who']})"


def from_check(study: Path, *, name: str, file: Path, check: dict,
               item: Path | None = None, quote: str | None = None,
               at: str | None = None) -> dict:
    """A review record for `file` (relative to the study) from a passing G3
    check. Give `item` for an inbox go, `quote` for a chat go."""
    if not (isinstance(check, dict) and check.get("ok") is True):
        raise ReviewError("the G3 check did not pass")
    sha = sha256_file(Path(study) / file)
    if check.get("subject_digest") != DIGEST_PREFIX + sha:
        raise ReviewError(f"the check is for another file (digest "
                          f"{str(check.get('subject_digest'))[:16]}..., the file is "
                          f"{sha[:16]}...)")
    rec = {"schema": SCHEMA, "kind": check["kind"], "study": name,
           "file": Path(file).as_posix(), "sha256": sha, "decision": "go",
           "who": check["who"],
           "at": at or datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "source": check["source"], "short_code": check["short_code"]}
    if check["source"] == "inbox":
        if item is None:
            raise ReviewError("an inbox go needs the inbox item's path")
        rec["item"] = str(Path(item).expanduser().resolve())
    else:
        if not quote:
            raise ReviewError(f"a {check['source']} go needs the owner's quote")
        rec["quote"] = quote
    rec["check"] = check
    return rec


def record_go(study: Path, *, kind: str, name: str, file: Path,
              item: Path | None = None, quote: str | None = None,
              who: str | None = None, subject_name: str | None = None,
              source: str = "chat") -> tuple[dict, Path]:
    """Run G3's check on the owner's go for `file` (inbox `item`, or the
    `quote` and `who` the owner typed in chat or, source ui, their local
    page), then write its review record. `subject_name` is the
    --name given to go-card, if any. Raises ReviewError."""
    try:
        s = G.subject(kind, Path(study) / file, subject_name)
        check = (G.check_item(s, Path(item)) if item is not None
                 else G.check_chat(s, quote=quote, who=who, source=source))
    except G.GoCheckError as e:
        raise ReviewError(str(e)) from None
    rec = from_check(study, name=name, file=file, check=check, item=item, quote=quote)
    return rec, write(study, rec)


def write(study: Path, rec: dict) -> Path:
    """Save a review record where require() looks for it. A record that is
    already there with other content is never overwritten."""
    rp = record_path(Path(study), rec["kind"], rec["sha256"])
    data = (json.dumps(rec, indent=2, sort_keys=True) + "\n").encode("utf-8")
    if rp.is_file():
        if rp.read_bytes() == data:
            return rp
        raise ReviewError(f"{rp} already exists with other content; it is never "
                          "overwritten")
    rp.parent.mkdir(parents=True, exist_ok=True)
    tmp = rp.with_name(f".{rp.name}.tmp-{os.getpid()}")
    tmp.write_bytes(data)
    os.replace(tmp, rp)
    return rp


def require(study: Path, *, kind: str, name: str, file: Path,
            env: Mapping[str, str] | None = None) -> tuple[dict, Path, str, str]:
    """The go for `file` (relative to the study), from an older study's review
    record. Returns (record, record path, file sha256, note). Raises
    ReviewError naming what is missing. Only runtime/goes.py calls it, for a
    go given before the study's go record began."""
    study = Path(study)
    path = study / file
    sha = sha256_file(path)
    rp = record_path(study, kind, sha)
    if not rp.is_file():
        raise ReviewError(f"no {kind} review record for {file.as_posix()} (sha256 "
                          f"{sha[:16]}...): expected {rp}. Show it to the owner and record "
                          "their go first.")
    try:
        rec = json.loads(rp.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ReviewError(f"{rp}: {e}") from e
    problems = check_record(rec, kind=kind, study=name, file=file.as_posix(), sha=sha)
    note = ""
    if not problems:
        problems, note = approval_check(rec, rp, env=env)
    if problems:
        raise ReviewError(f"{rp}: " + "; ".join(problems))
    return rec, rp, sha, note

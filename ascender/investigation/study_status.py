#!/usr/bin/env python3
"""Record and read a study's state: `<study>/status.json`.

    study_status.py --study DIR show [--json]
    study_status.py --study DIR set STATE [--reason TEXT] [--by NAME]

States:

  planning       the question and plan are being written (the start)
  running        methods are running or being collected
  draft_review   a draft answer is in draft/answer.json, waiting for the
                 owner's review (set records the draft's sha256)
  answered       final/answer.json was copied from a reviewed draft; only
                 finalize_answer.py sets it
  pushback       the study declined the question and said why (ended)
  no_answer      the study ended without an answer, and says why (ended)
  denied         the owner denied the plan or the study (ended)

The last four end the study; nothing moves out of them. A follow-up is a
new study that names this one as its parent (new_study.py --parent).
`pushback`, `no_answer` and `denied` need --reason.

A study with no status.json (made before this file existed) reads as state
`unknown`, never as planning or running: missing is never zero.

Writes are atomic (temp file, then rename). Setting the state the study is
already in, with the same reason, writes nothing: safe to run twice.

Exit codes: 0 ok, 1 refused (a move that is not allowed), 2 usage error.
"""
from __future__ import annotations

import argparse
import datetime as dt
import hashlib
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True
from ascender.investigation import _study  # noqa: E402

STATUS_FILE = "status.json"
SCHEMA = "investigation.study-status/v1"
DRAFT = Path("draft") / "answer.json"
FINAL = Path("final") / "answer.json"
STATES = ("planning", "running", "draft_review", "answered", "pushback", "no_answer",
          "denied")
ENDED = ("answered", "pushback", "no_answer", "denied")
NEEDS_REASON = ("pushback", "no_answer", "denied")
# Where each state may go next with `set`. `answered` is reached only
# through finalize_answer.py, from any state that has not ended.
MOVES = {
    "planning": ("running", "draft_review", "pushback", "no_answer", "denied"),
    "running": ("planning", "draft_review", "pushback", "no_answer", "denied"),
    "draft_review": ("running", "planning", "draft_review", "no_answer", "denied"),
}


class StatusError(Exception):
    def __init__(self, msg: str, code: int = 1):
        super().__init__(msg)
        self.code = code


def now() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def status_path(study: Path) -> Path:
    return Path(study) / STATUS_FILE


def read(study: Path) -> dict:
    """The status record; state `unknown` when the study has none."""
    p = status_path(study)
    if not p.is_file():
        return {"schema": SCHEMA, "state": "unknown", "reason": "no status.json (a study "
                "made before study states existed)", "history": []}
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise StatusError(f"{p}: {e}", 2) from e
    if not isinstance(data, dict) or data.get("state") not in STATES:
        raise StatusError(f"{p}: not a study status record", 2)
    return data


def _entry(state: str, reason: str | None, by: str | None, extra: dict | None) -> dict:
    e = {"state": state, "at": now(), "reason": reason, "by": by}
    if extra:
        e.update(extra)
    return e


def write_initial(study: Path, by: str | None = None) -> dict:
    """The first record (planning). Does nothing if one exists."""
    p = status_path(study)
    if p.is_file():
        return read(study)
    e = _entry("planning", None, by, None)
    rec = {"schema": SCHEMA, "state": "planning", "reason": None, "since": e["at"],
           "history": [e]}
    _study.write_json_atomic(p, rec)
    return rec


def move(study: Path, state: str, *, reason: str | None = None, by: str | None = None,
         extra: dict | None = None, _finalize: bool = False) -> tuple[dict, bool]:
    """Move the study to `state`. Returns (record, changed)."""
    study = Path(study)
    if state not in STATES:
        raise StatusError(f"unknown state {state!r}; one of {', '.join(STATES)}", 2)
    if state == "answered" and not _finalize:
        raise StatusError("only finalize_answer.py sets answered (it needs the review "
                          "record for the exact draft)")
    if state in NEEDS_REASON and not (reason and reason.strip()):
        raise StatusError(f"{state} needs --reason (say why, in plain words)", 2)
    if state == "draft_review":
        draft = study / DRAFT
        if not draft.is_file():
            raise StatusError(f"draft_review needs {draft}")
        extra = {**(extra or {}), "draft_sha256": sha256_file(draft)}
    cur = read(study) if status_path(study).is_file() else None
    if cur is None:
        cur = write_initial(study, by)
    have = cur["state"]
    last = cur["history"][-1] if cur.get("history") else {}
    same = (have == state and cur.get("reason") == reason
            and all(last.get(k) == v for k, v in (extra or {}).items()))
    if same:
        return cur, False
    if have in ENDED:
        raise StatusError(f"the study ended ({have}); start a follow-up study that names "
                          "this one with --parent")
    allowed = MOVES.get(have, ())
    if _finalize and state == "answered":
        allowed = ("answered",)          # from any state that has not ended
    if state != have and state not in allowed:
        raise StatusError(f"can't go from {have} to {state}")
    if state == have and state != "draft_review":
        raise StatusError(f"already {have}; give the same --reason, or none")
    e = _entry(state, reason, by, extra)
    rec = {**cur, "state": state, "reason": reason, "since": e["at"],
           "history": [*cur.get("history", []), e]}
    _study.write_json_atomic(status_path(study), rec)
    return rec, True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--study", required=True, type=Path)
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("show")
    s.add_argument("--json", action="store_true")
    t = sub.add_parser("set")
    t.add_argument("state", choices=STATES)
    t.add_argument("--reason")
    t.add_argument("--by", help="who decided (the owner's name), when it was a person")
    a = ap.parse_args(argv)
    if not a.study.is_dir():
        print(f"study_status: {a.study} is not a directory", file=sys.stderr)
        return 2
    try:
        if a.cmd == "show":
            rec = read(a.study)
            if a.json:
                sys.stdout.write(json.dumps(rec, indent=2) + "\n")
            else:
                print(f"{a.study}: {rec['state']}"
                      + (f" ({rec['reason']})" if rec.get("reason") else ""))
            return 0
        rec, changed = move(a.study, a.state, reason=a.reason, by=a.by)
    except StatusError as e:
        print(f"study_status: {e}", file=sys.stderr)
        return e.code
    print(f"{a.study}: {rec['state']}" + ("" if changed else " (unchanged)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())

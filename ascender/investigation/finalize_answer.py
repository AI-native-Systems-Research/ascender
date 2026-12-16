#!/usr/bin/env python3
"""Copy an approved draft answer to final/ (decision A13). Nothing else.

    finalize_answer.py --study DIR --show-draft     what the go must name
    finalize_answer.py --study DIR --record-go --case CASE (--item ITEM | --quote Q --who W [--source chat|ui]) [--name N]
                                                    check the owner's go and use it
    finalize_answer.py --study DIR                  copy draft -> final

The draft is `<study>/draft/answer.json`. Its go is a G3 go of kind `draft`:
`runtime go-card --kind draft --subject <study>/draft/answer.json` gives
the card (or writes it as an inbox item, with `--header case_id=CASE`), and
`--record-go` runs G3's check on the owner's answer and records the go as
used, for that case, in the study's runtime DB (runtime/goes.py: one row,
used once). Give `--name` if go-card had one. The draft is copied, byte
for byte, to `<study>/final/answer.json` only when such a go is recorded
for the draft's exact bytes and G3's check passes for it again. A draft
edited after its go has none and is refused. A study made before the go
record keeps its review record in reviews/ (_review.py), which still counts
for a go given before then.

Under the owner's standing rule (findings guide design, owner 2026-11-25;
ascender/standing_rule.py), Ascender approves the draft itself: its
approval is a row in the study's runtime DB too (goes.py use_rule, used
once), and it counts only while the rule stood for it (the event that
turned the rule on, and no turning off before the row's time). The
study's status then names source `standing-rule` and that event.

Safe to run twice: when final/answer.json already has the draft's bytes,
nothing is copied and the study's state is set to answered if it is not yet.
A different final/answer.json is never overwritten.

Exit codes: 0 copied (or already final), 1 refused, 2 usage error.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from pathlib import Path

sys.dont_write_bytecode = True
from ascender.investigation import _config  # noqa: E402
from ascender.investigation import _study  # noqa: E402
from ascender.investigation import study_status as SS  # noqa: E402
from ascender.investigation.runtime import goes  # noqa: E402

REVIEW_KIND = "draft"


class Refused(Exception):
    pass


def study_name(study: Path) -> str:
    try:
        info = _study.resolve(study)
    except _study.StudyFileError as e:
        raise Refused(str(e)) from e
    return info.name


def runs_root(given: Path | None = None) -> Path:
    """The workspace's runs/ (every study DB a go may be in)."""
    if given is not None:
        return Path(given)
    try:
        return _config.runs_root()
    except _config.ConfigError as e:
        raise Refused(f"whether this go was used for another finding can't be told: {e}") from e


def show_draft(study: Path) -> dict:
    draft = study / SS.DRAFT
    if not draft.is_file():
        raise Refused(f"no draft at {draft}")
    sha = SS.sha256_file(draft)
    from ascender.investigation.runtime import gocheck as G
    try:
        s = G.subject(REVIEW_KIND, draft)
    except G.GoCheckError as e:
        raise Refused(str(e)) from e
    return {"study": study_name(study), "file": SS.DRAFT.as_posix(), "sha256": sha,
            "go_kind": REVIEW_KIND, "subject_digest": s.digest, "short_code": s.code}


def record_go(study: Path, *, item: Path | None, quote: str | None, who: str | None,
              case: str, name: str | None = None, source: str = "chat",
              env=None, runs: Path | None = None) -> dict:
    """Check the owner's go for the draft with G3's check, and record it as
    used for `case` (runtime/goes.py). Refused when it was used before."""
    draft = study / SS.DRAFT
    if not draft.is_file():
        raise Refused(f"no draft at {draft}")
    from ascender.cases import numbers, store
    if numbers.is_short(case):                 # F-33: the go is for its long ID (#148)
        try:
            case = numbers.resolve_for_runs(runs_root(runs), case)
        except store.CaseError as e:
            raise Refused(f"--case: {e}") from e
    try:
        facts = goes.check(REVIEW_KIND, draft, item=item, quote=quote, who=who,
                           source=source, name=name, env=env)
        row = goes.use(study, facts, case_id=case,
                       action=f"the draft answer of {case} becomes final",
                       runs_root=runs_root(runs), env=env)
    except goes.GoError as e:
        raise Refused(str(e)) from e
    return {"go_id": row["go_id"], "sha256": SS.sha256_file(draft), "who": row["who"],
            "source": row["source"], "short_code": row["short_code"],
            "case_id": row["case_id"], "go": row}


def finalize(study: Path, *, env=None, go_id: str | None = None) -> dict:
    """Copy the draft to final/ when its go is recorded (with `go_id`, that
    go: the one just used), checked before anything is copied."""
    study = Path(study)
    draft, final = study / SS.DRAFT, study / SS.FINAL
    if not draft.is_file():
        raise Refused(f"no draft at {draft}")
    st = SS.read(study)
    if st["state"] in SS.ENDED and st["state"] != "answered":
        raise Refused(f"the study ended ({st['state']}); nothing to finalize")
    data = draft.read_bytes()
    try:
        proof = goes.require(study, kind=REVIEW_KIND, file=SS.DRAFT, env=env, go_id=go_id)
    except goes.GoError as e:
        raise Refused(str(e)) from e
    sha, note = proof["sha256"], proof["note"]
    if hashlib.sha256(data).hexdigest() != sha:
        raise Refused("the draft changed while it was being checked; run again")
    copied = False
    if final.is_file():
        if final.read_bytes() != data:
            raise Refused(f"{final} already exists and differs from the draft; it is never "
                          "overwritten")
    else:
        final.parent.mkdir(parents=True, exist_ok=True)
        tmp = final.with_name(f".{final.name}.tmp-{os.getpid()}")
        tmp.write_bytes(data)
        os.replace(tmp, final)
        copied = True
    extra = {"draft_sha256": sha, "approval_check": note}
    if proof.get("source") == goes.RULE_SOURCE:
        extra.update(source=goes.RULE_SOURCE, rule_event=proof.get("rule_event"))
    if proof["legacy"]:
        rp = Path(proof["review"])
        extra.update(review=str(rp.relative_to(study)), review_sha256=SS.sha256_file(rp))
    else:
        extra["go"] = proof["go_id"]
    _, changed = SS.move(study, "answered", by=proof["who"], extra=extra, _finalize=True)
    return {"final": str(final), "sha256": sha, "copied": copied, "status_changed": changed,
            "go": proof, "note": note}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--study", required=True, type=Path)
    ap.add_argument("--show-draft", action="store_true",
                    help="print the draft's sha256 and its go card's short code")
    ap.add_argument("--record-go", action="store_true",
                    help="check the owner's go for the draft (G3) and record it as used "
                         "for --case; give --item, or --quote and --who")
    ap.add_argument("--case", help="with --record-go: the finding the go is used for "
                                    "(its ID, or its short ID: F-33)")
    ap.add_argument("--go", help="finalize on this recorded go only (its go_id)")
    ap.add_argument("--item", type=Path, help="with --record-go: the inbox item go-card wrote")
    ap.add_argument("--quote", help="with --record-go: the owner's chat reply, verbatim")
    ap.add_argument("--who", help="with --quote: the owner's name")
    ap.add_argument("--source", choices=("chat", "ui"), default="chat",
                    help="with --quote: where the owner typed the go: chat (default), "
                         "or ui (their local page)")
    ap.add_argument("--name", help="with --record-go: the --name given to go-card, if any")
    a = ap.parse_args(argv)
    if not a.study.is_dir():
        print(f"finalize_answer: {a.study} is not a directory", file=sys.stderr)
        return 2
    if a.record_go and (a.item is None) == (a.quote is None):
        print("finalize_answer: --record-go needs --item ITEM, or --quote TEXT --who NAME",
              file=sys.stderr)
        return 2
    if a.record_go and not (a.case or "").strip():
        print("finalize_answer: --record-go needs --case ID (a go is used for one finding)",
              file=sys.stderr)
        return 2
    if a.item is not None and a.source != "chat":
        print("finalize_answer: --source is for --quote only", file=sys.stderr)
        return 2
    try:
        if a.record_go:
            out = record_go(a.study, item=a.item, quote=a.quote, who=a.who, name=a.name,
                            source=a.source, case=a.case)
        else:
            out = show_draft(a.study) if a.show_draft else finalize(a.study, go_id=a.go)
    except Refused as e:
        print(f"finalize_answer: {e}", file=sys.stderr)
        return 1
    except SS.StatusError as e:
        print(f"finalize_answer: {e}", file=sys.stderr)
        return e.code
    sys.stdout.write(json.dumps(out, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""Write the owner's hand-score as `<study>/hand-score.json` (machine-readable).

    hand_score.py --study DIR --from-md [--by NAME]
    hand_score.py --study DIR --scores FILE [--by NAME]

The eleven items are the ones in references/hand-scoring.md, in that order:
question, grounding, baseline, apparatus, guards, claims, evidence, repro,
negatives, caveats, method_plan. Each is scored 0, 1 or 2, or N/A with a
reason, and every row has a one-line note.

--from-md reads the table the owner filled in `<study>/hand-score.md`
(rows are matched by their label, e.g. "Method plan (right in hindsight?)").
--scores reads JSON: {"<item id>": {"score": 0|1|2|"N/A", "note": "..."}, ...}
(FILE may be - for stdin).

Every item must be there and scored. A blank or missing row is refused and
named, never counted as 0. The total adds the numeric scores; `max` is 2 per
scored item (N/A items are left out of both), as the checklist says.

Output:
  {"schema": "investigation.hand-score/v1", "study": "<name>",
   "items": [{"id", "label", "score", "note"}, ... eleven],
   "total": N, "max": M, "n_na": K, "scored_by": NAME|null, "at": "<UTC>",
   "source": "hand-score.md" | "<FILE>"}

Writes are atomic. When the file already holds the same items and scorer,
nothing is written: safe to run twice.

Exit codes: 0 written (or unchanged), 1 refused (missing or bad rows), 2 usage.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import re
import sys
from pathlib import Path

sys.dont_write_bytecode = True
from ascender.investigation import _study  # noqa: E402

SCHEMA = "investigation.hand-score/v1"
OUT = "hand-score.json"
ITEMS = (("question", "Question"), ("grounding", "Grounding"), ("baseline", "Baseline"),
         ("apparatus", "Apparatus"), ("guards", "Guards"), ("claims", "Claims"),
         ("evidence", "Evidence"), ("repro", "Repro"), ("negatives", "Negatives"),
         ("caveats", "Caveats"), ("method_plan", "Method plan"))
NA = "N/A"


class Refused(Exception):
    pass


def _id_for_label(label: str) -> str | None:
    low = re.sub(r"[*`_]", "", label).strip().lower()
    for iid, lab in ITEMS:
        if low == lab.lower() or low.startswith(lab.lower() + " "):
            return iid
    return None


def _score(raw) -> int | str | None:
    if isinstance(raw, bool):
        return None
    if isinstance(raw, int) and raw in (0, 1, 2):
        return raw
    if isinstance(raw, str):
        t = raw.strip()
        if t in ("0", "1", "2"):
            return int(t)
        if t.upper() in ("N/A", "NA"):
            return NA
    return None


def parse_md(text: str) -> dict:
    rows = {}
    for line in text.splitlines():
        if not line.strip().startswith("|"):
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if len(cells) < 3:
            continue
        iid = _id_for_label(cells[0])
        if iid is None:
            continue
        rows[iid] = {"score": cells[1], "note": " | ".join(cells[2:]).strip()}
    return rows


def build(raw: dict, *, study: str, by: str | None, source: str) -> dict:
    if not isinstance(raw, dict):
        raise Refused("scores must be an object keyed by item id")
    unknown = sorted(set(raw) - {i for i, _ in ITEMS})
    problems = [f"unknown item {u!r}" for u in unknown]
    items = []
    for iid, label in ITEMS:
        row = raw.get(iid)
        if not isinstance(row, dict):
            problems.append(f"{iid}: missing")
            continue
        score = _score(row.get("score"))
        note = row.get("note")
        note = note.strip() if isinstance(note, str) else ""
        if score is None:
            problems.append(f"{iid}: score must be 0, 1, 2 or N/A, got {row.get('score')!r}")
        if not note:
            problems.append(f"{iid}: needs a one-line note"
                            + (" (the reason it doesn't apply)" if score == NA else ""))
        items.append({"id": iid, "label": label, "score": score, "note": note})
    if problems:
        raise Refused("; ".join(problems))
    nums = [i["score"] for i in items if i["score"] != NA]
    return {"schema": SCHEMA, "study": study, "items": items, "total": sum(nums),
            "max": 2 * len(nums), "n_na": len(items) - len(nums), "scored_by": by,
            "at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "source": source}


def write(study: Path, rec: dict) -> bool:
    p = study / OUT
    if p.is_file():
        try:
            old = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            old = None
        if isinstance(old, dict) and all(old.get(k) == rec[k] for k in
                                         ("schema", "study", "items", "scored_by")):
            return False
    _study.write_json_atomic(p, rec)
    return True


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--study", required=True, type=Path)
    src = ap.add_mutually_exclusive_group(required=True)
    src.add_argument("--from-md", action="store_true",
                     help="read the table in <study>/hand-score.md")
    src.add_argument("--scores", help="JSON file of scores, or - for stdin")
    ap.add_argument("--by", help="who scored it (the owner's name)")
    a = ap.parse_args(argv)
    if not a.study.is_dir():
        print(f"hand_score: {a.study} is not a directory", file=sys.stderr)
        return 2
    try:
        name = _study.resolve(a.study).name
        if a.from_md:
            md = a.study / "hand-score.md"
            if not md.is_file():
                raise Refused(f"no {md}")
            raw, source = parse_md(md.read_text(encoding="utf-8")), "hand-score.md"
        else:
            text = sys.stdin.read() if a.scores == "-" else Path(a.scores).read_text(
                encoding="utf-8")
            try:
                raw = json.loads(text)
            except ValueError as e:
                raise Refused(f"--scores: not JSON: {e}") from e
            source = "stdin" if a.scores == "-" else str(a.scores)
        rec = build(raw, study=name, by=a.by, source=source)
        changed = write(a.study, rec)
    except (Refused, _study.StudyFileError, OSError) as e:
        print(f"hand_score: {e}", file=sys.stderr)
        return 1
    print(f"{a.study / OUT}: {rec['total']}/{rec['max']}"
          + (f", {rec['n_na']} N/A" if rec["n_na"] else "")
          + ("" if changed else " (unchanged)"))
    return 0


if __name__ == "__main__":
    sys.exit(main())

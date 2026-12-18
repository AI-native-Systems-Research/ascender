"""Moving to a new BLIS release: recheck every kept twin (#209, phase 9).

    ascender sim recheck [--binary PATH] [--timeout S] [--workspace W] [--json]
    ascender sim recheck --show [--workspace W] [--json]
    ascender sim recheck --approve CODE --who W --quote "the owner's words"
                         [--workspace W]

**Moving the pin is the owner's step.** The owner moves lock.json's
`upstreams.blis` to a new release (references/upstreams/lock.json, and
`ascender sim facts` for its field list). No code here edits the lock.

**The recheck.** `ascender sim recheck` finds every past study whose twin
files are kept (the `twin/` folder of each study the workspace's findings
name, set-aside rounds too, and any under `cases/*/studies/`) and whose
check.json was made with another BLIS binary. For each, one at a time, it
runs the twin again on the binary the lock pins now, with the old check's
seeds, and scores it against what the old check measured on the day (what
was measured does not change with the binary: check.measured_of). It
writes the result beside the old one, never over it:

    twin/rechecks/<new sha256, 12>/old-check.json   a copy of the old check.json
    twin/rechecks/<new sha256, 12>/check.json       the new binary's check
    twin/rechecks/<new sha256, 12>/check-runs/      BLIS's logs

and adds the new check's line to `sim/checks.jsonl` (`recheck_of` names
the old check). Then it writes `sim/rechecks/<new sha256, 12>.json`: each
twin's level and shape scores with the old binary and the new, and the
change per pool. A twin is "worse" when its level rose by more than
LEVEL_MARGIN (1 point), its shape fell by more than SHAPE_MARGIN (0.02),
its check no longer passes by the same tolerance, or the new binary could
not run it: that is a drop in accuracy, and the summary says so first. A
smaller move is shown, but not called worse: a new binary nearly always
moves the scores a little. "By the same tolerance": the old check's scores
are judged again by the tolerance the new check used (guide.sim_tolerance
now), so an owner's hand-given pass, or a tolerance changed since, is
never read as a drop. With no tolerance set, both checks wait for the
owner, and only the level and shape say whether the twin fits worse.

It holds the workspace's BLIS lock (ascender/sim/lock.py) while it runs,
and runs one twin at a time, each with its own BLIS processes (blisrun:
one seed after another). It runs only the pinned binary, on this
computer's CPU: no GPU, no money. Each twin takes about as long as its
first check did (check.json's `speed`), so many twins can take hours. It
can be stopped at any time (SIGINT or SIGTERM: it stops the BLIS process
it started, through its own handle), and run again to go on: a twin
already rechecked on this binary is not run again. The summary of a run
that was stopped says it is not complete.

A twin is skipped, with why, when its check.json can't be read, was
already made with the pinned binary, or was made from other twin files
than the ones kept now (the old scores are not of these files).

**The owner's yes.** After a pin move, no new question run uses the new
binary until the owner has seen the recheck's summary and said yes:

- `gate(ws)` says where the move stands: `ok` (no move, or the owner said
  yes), `recheck` (the recheck is not done, or stopped part way) or
  `approve` (done; it waits for the owner's yes).
- While it is not `ok`, `ascender sim check` refuses (the twin's
  check.json may be the old binary's record), `ascender sim twin` refuses
  (building a twin runs the binary: `catalog resolve` and `blis run
  --check`), sim_check gives no answer for a router setting (its answer is
  `blis run --check` on the twin), `ascender move-on` stops a rung 2 round
  before its pool twin, its check and its run (a question for the owner),
  and the `blis` runtime adapter's validate refuses the run. Each says why,
  naming `ascender sim recheck`.
- The owner answers with the summary's short code (the first 12 characters
  of its sha256): `ascender sim recheck --approve CODE --who W --quote
  "..."` records it as a `blis-move-approved` event in the workspace's
  events, with the owner's words. It is refused in an unattended session,
  for anyone but a person, and for any summary but the newest complete one.
  Nothing ever approves it by itself.
- With no kept twin to recheck (say they were all removed), the recheck
  says so, and only the owner's yes on the move is needed.

A "move" is seen when a kept check.json, or a line of sim/checks.jsonl,
names another binary than the pinned one (its sha256; or, for a line
written before lines named it, another release). A workspace that never
ran a check has nothing to compare, so nothing waits.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import statistics
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

from ascender import ledger
from ascender.sim import facts as F

SCHEMA = "blis-recheck/1"
SUMMARY_DIR = ("sim", "rechecks")
TWIN_SUB = "rechecks"
OLD_COPY = "old-check.json"
#: The workspace event of the owner's yes on a move.
APPROVED = "blis-move-approved"
CODE_LEN = 12
#: How far a twin's scores may move on the new binary before it counts as
#: worse: its level (the median error, 0.01 = 1 point) may rise, and its
#: shape (the rank correlation) may fall, by up to this much.
LEVEL_MARGIN = 0.01
SHAPE_MARGIN = 0.02
BY = "ascender sim recheck"
#: A finding's study folders, cases/<case>/studies/ (stages.STUDIES; copied,
#: so reading the gate does not load the case stages).
STUDIES = "studies"


class RecheckError(Exception):
    """The recheck can't be run or approved; the message says why."""


class Stopped(RecheckError):
    """The recheck was stopped part way (SIGINT or SIGTERM)."""


# --------------------------------------------------------------------------- #
# What the workspace holds
# --------------------------------------------------------------------------- #


def _pin() -> tuple[str, Optional[str]]:
    """(the pinned binary's sha256, its release), or ("", None) when the lock
    can't be read (other checks name that)."""
    try:
        ent = F.pin()
        return str((ent.get("binary") or {}).get("sha256") or ""), ent.get("ref")
    except Exception:          # noqa: BLE001 - an unreadable lock: nothing to compare
        return "", None


def _read(p: Path) -> Optional[dict[str, Any]]:
    try:
        doc = json.loads(Path(p).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return doc if isinstance(doc, dict) else None


def _rel(ws: Path, p: Path) -> str:
    try:
        return Path(p).relative_to(Path(ws)).as_posix()
    except ValueError:
        return str(p)


def kept_twins(ws: Path) -> list[Path]:
    """Every kept twin folder with a check.json: the studies each finding
    names (its rounds' too), then any under cases/*/studies/. In order,
    once each."""
    from ascender.cases import store
    from ascender.sim import check as CK, twin as T
    ws = Path(ws)
    paths: list[Path] = []
    try:
        cases = store.LocalWorkQueue(ws).all()
    except Exception:          # noqa: BLE001 - unreadable findings: the folders still count
        cases = []
    for c in cases:
        rows = list(c.get("studies") or [])
        for r in c.get("rounds") or []:
            if isinstance(r, Mapping):
                rows += list(r.get("studies") or [])
        for s in rows:
            if isinstance(s, Mapping) and s.get("path"):
                paths.append(ws / str(s["path"]) / T.TWIN_DIR)
    paths += sorted((ws / store.CASES).glob(f"*/{STUDIES}/*/{T.TWIN_DIR}"))
    out, seen = [], set()
    for t in paths:
        if not ((t / T.SCENARIO).is_file() and (t / CK.CHECK).is_file()):
            continue
        key = t.resolve()
        if key not in seen:
            seen.add(key)
            out.append(t)
    return out


def _differs(sha: Optional[str], ref: Optional[str], pin_sha: str,
             pin_ref: Optional[str]) -> bool:
    if sha:
        return sha != pin_sha
    return bool(ref and pin_ref and ref != pin_ref)


def moved_from(ws: Path) -> list[dict[str, Any]]:
    """The other BLIS binaries this workspace's checks were made with:
    [{"sha256" (None for an old line that names only its release), "ref"}]."""
    from ascender.sim import check as CK
    pin_sha, pin_ref = _pin()
    if not pin_sha:
        return []
    found: dict[tuple, dict[str, Any]] = {}
    for twin in kept_twins(ws):
        doc = _read(twin / CK.CHECK) or {}
        b = doc.get("blis") if isinstance(doc.get("blis"), Mapping) else {}
        sha, ref = b.get("binary_sha256") or None, b.get("ref")
        if _differs(sha, ref, pin_sha, pin_ref):
            found.setdefault((sha, None if sha else ref), {"sha256": sha, "ref": ref})
    for line in CK.read_log(ws):
        if line.get("recheck_of"):
            continue
        sha, ref = line.get("binary_sha256") or None, line.get("blis")
        if _differs(sha, ref, pin_sha, pin_ref):
            found.setdefault((sha, None if sha else ref), {"sha256": sha, "ref": ref})
    return list(found.values())


def _words(bins: Sequence[Mapping[str, Any]]) -> str:
    parts = [f"BLIS {b.get('ref') or '(release not named)'}"
             + (f" ({str(b['sha256'])[:CODE_LEN]})" if b.get("sha256") else "") for b in bins]
    return ", ".join(parts) or "another BLIS binary"


def summary_path(ws: Path, sha: str) -> Path:
    return Path(ws).joinpath(*SUMMARY_DIR) / f"{sha[:CODE_LEN]}.json"


def load_summary(ws: Path, sha: Optional[str] = None) -> Optional[dict[str, Any]]:
    """The recheck's summary for the pinned binary (or `sha`), or None."""
    sha = sha or _pin()[0]
    if not sha:
        return None
    doc = _read(summary_path(ws, sha))
    if not doc or doc.get("schema") != SCHEMA or doc.get("binary_sha256") != sha:
        return None
    return doc


def approval(ws: Path, sha: str) -> Optional[dict[str, Any]]:
    """The owner's newest yes on the move to binary `sha`, or None."""
    for ev in reversed(ledger.read(ledger.workspace_events(ws))):
        if ev.get("kind") == APPROVED and (ev.get("detail") or {}).get("binary_sha256") == sha:
            return ev
    return None


def gate(ws: Path) -> dict[str, Any]:
    """Where a move to the pinned binary stands (see the module doc):
    {"state": ok | recheck | approve, "why", "binary_sha256", "ref",
    "moved_from", "summary", "short_code"}. Reads files only."""
    ws = Path(ws)
    sha, ref = _pin()
    out: dict[str, Any] = {"state": "ok", "why": None, "binary_sha256": sha or None,
                           "ref": ref, "moved_from": [], "summary": None, "short_code": None}
    if not sha:
        out["why"] = "no BLIS pin can be read, so there is no move to look at"
        return out
    moved = moved_from(ws)
    if not moved:
        out["why"] = "no check in this workspace was made with another BLIS binary"
        return out
    out["moved_from"] = moved
    ev = approval(ws, sha)
    if ev is not None:
        out["why"] = (f"{ev.get('who')} said yes to BLIS {ref} on {str(ev.get('at'))[:10]} "
                      f"(event {ev.get('event_id')})")
        out["approved"] = ev.get("event_id")
        return out
    head = (f"the lock now pins BLIS {ref} ({sha[:CODE_LEN]}), and this workspace's checks "
            f"were made with {_words(moved)}")
    summ = load_summary(ws, sha)
    if summ is None or not summ.get("complete"):
        out["state"] = "recheck"
        out["why"] = (f"{head}. No question run uses the new binary until the owner runs "
                      "`ascender sim recheck` (it reruns every kept check on the new binary, "
                      "and shows how the level and shape scores changed per pool) and says "
                      "yes to what it shows"
                      + ("; the last recheck stopped part way: run it again to finish it"
                         if summ is not None else ""))
        if summ is not None:
            out["summary"] = _rel(ws, summary_path(ws, sha))
        return out
    code = str(summ.get("short_code"))
    out.update(state="approve", summary=_rel(ws, summary_path(ws, sha)), short_code=code)
    out["why"] = (f"{head}. `ascender sim recheck` is done ({out['summary']}) and waits for the "
                  "owner's yes before a question run uses the new binary: the owner reads it "
                  f"(`ascender sim recheck --show`) and answers with its short code {code} "
                  f"(`ascender sim recheck --approve {code} --who <name> --quote "
                  "\"<their words>\"`)")
    return out


# --------------------------------------------------------------------------- #
# One twin
# --------------------------------------------------------------------------- #


def _scores(doc: Mapping[str, Any], case: Optional[Mapping[str, Any]]) -> dict[str, Any]:
    from ascender.sim import check as CK
    sc = doc.get("scores") if isinstance(doc.get("scores"), Mapping) else {}
    now = CK.outcome(case or {}, doc)
    b = doc.get("blis") if isinstance(doc.get("blis"), Mapping) else {}
    return {"check_id": doc.get("check_id"), "ref": b.get("ref"),
            "binary_sha256": b.get("binary_sha256"),
            "level": sc.get("level"), "level_measure": sc.get("level_measure"),
            "shape": sc.get("shape"), "shape_measure": sc.get("shape_measure"),
            "outcome": now["outcome"], "decided_by": now["by"]}


def _diff(new: Optional[float], old: Optional[float]) -> Optional[float]:
    return None if new is None or old is None else round(new - old, 4)


def _judged(doc: Mapping[str, Any], tol: Any) -> Optional[str]:
    """The outcome the tolerance `tol` gives a check.json's scores (CK.judge),
    or None when they can't be judged. No owner's answer is read."""
    from ascender.sim import check as CK
    sc = doc.get("scores")
    if not isinstance(sc, Mapping) or not isinstance(tol, Mapping):
        return None
    try:
        return CK.judge(dict(sc), tol)[0]
    except (KeyError, TypeError, ValueError):
        return None


def _worse(old: Mapping[str, Any], new: Mapping[str, Any],
           old_judged: Optional[str] = None) -> list[str]:
    """Why the new binary fits this twin worse ([] = not worse). A level
    rise up to LEVEL_MARGIN, or a shape fall up to SHAPE_MARGIN, is not.
    `old_judged`: the old scores' outcome by the tolerance the new check
    used (_judged), so the two outcomes are judged alike."""
    out = []
    ol, nl, os_, ns = old.get("level"), new.get("level"), old.get("shape"), new.get("shape")
    if ol is not None and nl is None:
        out.append("its level is no longer scored")
    elif ol is not None and _diff(nl, ol) > LEVEL_MARGIN:
        out.append(f"level rose from {ol:.0%} to {nl:.0%}")
    if os_ is not None and ns is None:
        out.append("its shape is no longer scored")
    elif os_ is not None and _diff(os_, ns) > SHAPE_MARGIN:
        out.append(f"shape fell from {os_:.2f} to {ns:.2f}")
    if old_judged == "passed" and new.get("outcome") != "passed":
        out.append(f"by the same tolerance, its check passed and now says "
                   f"{new.get('outcome')}")
    return out


def _case(ws: Path, case_id: Any) -> Optional[dict[str, Any]]:
    from ascender.cases import store
    try:
        return store.LocalWorkQueue(ws).get(str(case_id))
    except Exception:          # noqa: BLE001 - a removed finding: its files still count
        return None


def _done(out: Path, inputs: Mapping[str, str], sha: str, old_id: Any
          ) -> Optional[dict[str, Any]]:
    """The recheck already made on this binary, when it is of these files."""
    from ascender.sim import check as CK
    doc = _read(out / CK.CHECK)
    if not doc or doc.get("schema") != CK.SCHEMA or doc.get("inputs") != dict(inputs):
        return None
    if (doc.get("blis") or {}).get("binary_sha256") != sha:
        return None
    if (doc.get("recheck") or {}).get("of") != old_id:
        return None
    return doc


def _run_twin(ws: Path, twin: Path, old: Mapping[str, Any], out: Path, *, sha: str,
              binary: Path, timeout: float, popen: Any, state: dict, by: str
              ) -> dict[str, Any]:
    """Run one twin on the pinned binary and score it against the old check's
    measured values. Writes out/check.json and its sim/checks.jsonl line.
    Raises CK.CheckError when it can't (the reason is the twin's row), or
    Stopped."""
    from ascender import standing_rule as SR, windows as wr
    from ascender.sim import blisrun as BR, check as CK, traffic as TR, twin as T
    from detectors.core import files
    rec = CK._load(twin / T.RECORD, "twin.json")
    traffic = CK._load(twin / TR.RECORD, "traffic.json")
    day = str(old.get("day"))
    try:
        flags = json.loads((twin / T.FLAGS).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise CK.CheckError(f"{T.FLAGS} can't be read: {e}") from None
    wins = CK.windows_of(traffic, day)
    scored = [w for w in wins if not w["warm_up"]]
    first = next((m for m in (old.get("metrics") or {}).values()
                  if isinstance(m, Mapping) and m.get("windows")), None)
    old_starts = [w.get("start") for w in (first or {}).get("windows") or []]
    if [w["hhmm"] for w in scored] != old_starts:
        raise CK.CheckError("the traffic's scored windows are not the old check's, so the new "
                            "runs can't be scored against what it measured")
    meas = CK.measured_of(old)
    seeds = [int(s) for s in old.get("seeds") or BR.SEEDS]
    horizon = BR.horizon_us(CK.traffic_end_us(traffic))
    inputs = CK.input_files(twin)
    pin = F.pin()
    cid = CK.check_id(inputs, sha, seeds, horizon)
    out.mkdir(parents=True, exist_ok=True)
    keep = out / OLD_COPY
    if not keep.is_file():
        shutil.copyfile(twin / CK.CHECK, keep)
    kw = {} if popen is None else {"popen": popen}
    runner = BR.Runner(Path(binary), twin, out / CK.RUNS_DIR, horizon=horizon, flags=flags,
                       seeds=seeds, timeout=timeout, **kw)
    state["runner"] = runner
    try:
        if state.get("stopped"):
            raise Stopped("the recheck was stopped")
        runs = runner.run()
    except BR.RunError as e:
        if state.get("stopped"):
            raise Stopped(f"the recheck was stopped: {e}") from None
        raise CK.CheckError(str(e)) from None
    finally:
        state["runner"] = None
    refused = CK.refusals_text(runs)
    if refused:
        raise CK.CheckError(refused)
    t0 = TR._at(day, str((traffic.get("span") or {}).get("start")))
    sim = CK.simulated(runs, t0=t0, day0=wr.day_start(day), wins=scored, horizon_us=horizon)
    metrics = CK.build_metrics(meas, sim, scored)
    sc = CK.scores(metrics)
    tol = SR.sim_tolerance(ws)
    result, why = CK.judge(sc, tol)
    if result == "waits":
        why += ("; a recheck asks no question of its own: the owner sees it in the recheck's "
                "summary")
    reqs = sum(len(r.rows) for r in runs)
    secs = sum(r.seconds for r in runs)
    pd = "prefill" in (rec.get("servers") or {})
    doc: dict[str, Any] = {
        "schema": CK.SCHEMA, "check_id": cid, "case_id": old.get("case_id"),
        "pool_id": old.get("pool_id"), "namespace": old.get("namespace"), "day": day,
        "checked_at": ledger.now_text(), "checked_by": by,
        "blis": {"ref": pin.get("ref"), "commit": pin.get("commit"), "binary_sha256": sha},
        "inputs": inputs, "seeds": seeds, "horizon_us": horizon, "drain_seconds": BR.DRAIN_S,
        "runs": [r.summary() for r in runs],
        "speed": {"requests": reqs, "seconds": round(secs, 3),
                  "requests_per_second": round(reqs / secs, 3) if secs > 0 else None,
                  "how": "the request rows of every seed over the wall time of every run, on "
                         "this computer"},
        "traffic_requests": traffic.get("requests"),
        "windows": {"scored": len(scored), "warm_up": len(wins) - len(scored),
                    "window_seconds": TR.WINDOW_S,
                    "how": "the old check's scored windows; warm-up windows are run, not "
                           "scored"},
        "metrics": metrics, "scores": dict(sc, min_shape_windows=CK.MIN_SHAPE),
        "tolerance": tol, "outcome": result,
        "decided_by": "tolerance" if result in ("passed", "failed") else None, "why": why,
        "known_gaps": CK.known_gaps(traffic, meas, pd, runs), "asked": None,
        "recheck": {"of": old.get("check_id"),
                    "old_ref": (old.get("blis") or {}).get("ref"),
                    "old_binary_sha256": (old.get("blis") or {}).get("binary_sha256"),
                    "old_check": OLD_COPY,
                    "measured": "copied from the old check: what was measured on the day "
                                "does not change with the BLIS binary"}}
    files.atomic_write_text(out / CK.CHECK, json.dumps(doc, indent=1, default=str) + "\n")
    CK.append_log(ws, CK.log_line(doc))
    return doc


def recheck_twin(ws: Path, twin: Path, *, sha: str, binary: Path, timeout: float,
                 popen: Any = None, state: Optional[dict] = None, by: str = BY
                 ) -> dict[str, Any]:
    """One twin's row in the summary: {"twin", "case_id", "pool_id", "day",
    "state" (rechecked | failed | skipped), "why", "old", "new", "change",
    "worse"}. Raises Stopped."""
    from ascender.sim import check as CK
    ws, twin = Path(ws), Path(twin)
    state = state if state is not None else {}
    row: dict[str, Any] = {"twin": _rel(ws, twin), "case_id": None, "pool_id": None,
                           "day": None, "state": "skipped", "why": None, "old": None,
                           "new": None, "change": None, "worse": []}
    old = _read(twin / CK.CHECK)
    if not old or old.get("schema") != CK.SCHEMA:
        row["why"] = f"its {CK.CHECK} can't be read as a {CK.SCHEMA} file"
        return row
    row.update(case_id=old.get("case_id"), pool_id=old.get("pool_id"), day=old.get("day"))
    case = _case(ws, old.get("case_id"))
    row["old"] = _scores(old, case)
    if row["old"]["binary_sha256"] == sha:
        row["why"] = "its check was already made with the pinned binary: nothing old to compare"
        return row
    inputs = CK.input_files(twin)
    if old.get("inputs") != inputs:
        row["why"] = (f"the twin or its traffic changed since its {CK.CHECK} was written, so the "
                      "old scores are not of these files")
        return row
    out = twin / TWIN_SUB / sha[:CODE_LEN]
    doc = _done(out, inputs, sha, old.get("check_id"))
    if doc is not None:
        row["resumed"] = True
    else:
        try:
            doc = _run_twin(ws, twin, old, out, sha=sha, binary=binary, timeout=timeout,
                            popen=popen, state=state, by=by)
        except CK.CheckError as e:
            row.update(state="failed", why=f"the new binary could not check it: {e}",
                       worse=["the new binary could not check it"])
            return row
    row["state"] = "rechecked"
    row["check"] = _rel(ws, out / CK.CHECK)
    row["new"] = _scores(doc, None)
    row["change"] = {"level": _diff(row["new"]["level"], row["old"]["level"]),
                     "shape": _diff(row["new"]["shape"], row["old"]["shape"])}
    row["worse"] = _worse(row["old"], row["new"], _judged(old, doc.get("tolerance")))
    return row


# --------------------------------------------------------------------------- #
# The summary
# --------------------------------------------------------------------------- #


def _median(xs: Sequence[Optional[float]]) -> Optional[float]:
    ys = [x for x in xs if x is not None]
    return round(statistics.median(ys), 4) if ys else None


def per_pool(rows: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """Each pool's change: the median level and shape over its rechecked
    twins, with the old binary and the new, and how many got worse."""
    pools: dict[str, dict[str, Any]] = {}
    for r in rows:
        p = pools.setdefault(str(r.get("pool_id") or "(pool not named)"), {
            "twins": 0, "rechecked": 0, "failed": 0, "skipped": 0, "pending": 0, "worse": 0,
            "_old": {"level": [], "shape": []}, "_new": {"level": [], "shape": []}})
        p["twins"] += 1
        p[r["state"]] = p.get(r["state"], 0) + 1
        if r.get("worse"):
            p["worse"] += 1
        if r["state"] == "rechecked":
            for side, key in (("_old", "old"), ("_new", "new")):
                for k in ("level", "shape"):
                    p[side][k].append((r.get(key) or {}).get(k))
    for p in pools.values():
        o, n = p.pop("_old"), p.pop("_new")
        p["old"] = {"level": _median(o["level"]), "shape": _median(o["shape"])}
        p["new"] = {"level": _median(n["level"]), "shape": _median(n["shape"])}
        p["change"] = {k: _diff(p["new"][k], p["old"][k]) for k in ("level", "shape")}
        p["drop"] = bool(p["worse"])
    return pools


def lines(doc: Mapping[str, Any]) -> list[str]:
    """The summary in plain words, for the owner."""
    def pct(x: Any) -> str:
        return "not scored" if x is None else f"{x:.0%}"

    def num(x: Any) -> str:
        return "not scored" if x is None else f"{x:.2f}"

    rows = doc.get("twins") or []
    out = [f"BLIS {doc.get('ref')} ({str(doc.get('binary_sha256'))[:CODE_LEN]}), against "
           f"{_words(doc.get('moved_from') or [])}."]
    if not rows:
        out.append("There are no kept twins to recheck, so there is nothing to compare. "
                   "Only your yes on the move is needed.")
    else:
        n = {s: sum(1 for r in rows if r["state"] == s)
             for s in ("rechecked", "failed", "skipped", "pending")}
        out.append(f"{len(rows)} kept twins: {n['rechecked']} rechecked, {n['failed']} could "
                   f"not run on the new binary, {n['skipped']} skipped"
                   + (f", {n['pending']} not run yet" if n["pending"] else "") + ".")
        if doc.get("drop"):
            out.append("Accuracy dropped: the new binary fits some twins worse (below).")
        elif n["rechecked"]:
            out.append("No drop in accuracy: no rechecked twin fits worse.")
        if n["rechecked"]:
            out.append(f"A twin fits worse when its level rose by more than "
                       f"{LEVEL_MARGIN * 100:.0f} point, its shape fell by more than "
                       f"{SHAPE_MARGIN:.2f}, or its check no longer passes by the same "
                       "tolerance; a smaller move is shown, but not counted.")
        out.append("Per pool (the median over its rechecked twins; level is the median error, "
                   "lower is better; shape is the rank correlation, higher is better):")
        for pid, p in sorted((doc.get("pools") or {}).items()):
            ch = p.get("change") or {}
            lvl = (f"level {pct(p['old']['level'])} -> {pct(p['new']['level'])}"
                   + (f" ({ch['level'] * 100:+.0f} points)" if ch.get("level") is not None
                      else ""))
            shp = (f"shape {num(p['old']['shape'])} -> {num(p['new']['shape'])}"
                   + (f" ({ch['shape']:+.2f})" if ch.get("shape") is not None else ""))
            out.append(f"  {pid}: {p['twins']} twins, {p['rechecked']} rechecked; {lvl}; {shp}"
                       + (f"; {p['worse']} worse" if p["worse"] else ""))
        out.append("Each twin:")
        for r in rows:
            head = f"  {r.get('case_id') or r['twin']} ({r.get('pool_id')}, {r.get('day')})"
            if r["state"] == "rechecked":
                o, nw = r["old"], r["new"]
                out.append(f"{head}: level {pct(o['level'])} -> {pct(nw['level'])}, shape "
                           f"{num(o['shape'])} -> {num(nw['shape'])}, outcome "
                           f"{o['outcome']} -> {nw['outcome']}"
                           + (f"; worse: {'; '.join(r['worse'])}" if r["worse"] else ""))
            elif r["state"] == "pending":
                out.append(f"{head}: not run yet (the recheck was stopped)")
            else:
                out.append(f"{head}: {r['state']}: {r['why']}")
    if not doc.get("complete"):
        out.append("The recheck stopped part way. Run `ascender sim recheck` again to finish "
                   "it; twins already rechecked on this binary are not run again.")
    else:
        code = doc.get("short_code")
        out.append(f"Until you say yes, no question run uses the new binary. To say yes, "
                   f"answer with the short code {code}: `ascender sim recheck --approve {code} "
                   "--who <your name> --quote \"<your words, with the code>\"`.")
    return out


def summarize(ws: Path, rows: Sequence[Mapping[str, Any]], *, sha: str, ref: Optional[str],
              moved: Sequence[Mapping[str, Any]], complete: bool) -> dict[str, Any]:
    """The summary document (sim/rechecks/<sha12>.json), with its sha256
    and short code."""
    pools = per_pool(rows)
    body = {"binary_sha256": sha, "ref": ref, "moved_from": list(moved),
            "complete": bool(complete), "twins": [dict(r) for r in rows], "pools": pools,
            "drop": any(p["drop"] for p in pools.values())}
    digest = hashlib.sha256(json.dumps(body, sort_keys=True, default=str).encode("utf-8")
                            ).hexdigest()
    doc = {"schema": SCHEMA, "made_at": ledger.now_text(), **body, "sha256": digest,
           "short_code": digest[:CODE_LEN]}
    doc["lines"] = lines(doc)
    return doc


def run(ws: Path, *, binary: Path, timeout: Optional[float] = None, popen: Any = None,
        state: Optional[dict] = None, by: str = BY) -> dict[str, Any]:
    """Recheck every kept twin on the pinned binary. {"state": nothing |
    done | stopped, "why", "summary" (its path), "doc"}. Raises RecheckError
    when it can't run (no pin, not the pinned binary, the lock is held)."""
    from ascender.sim import blisrun as BR, lock as LK
    from detectors.core import files
    ws = Path(ws)
    state = state if state is not None else {}
    timeout = BR.TIMEOUT_S if timeout is None else float(timeout)
    sha, ref = _pin()
    if not sha:
        raise RecheckError("the lock's BLIS pin can't be read")
    bad = F.binary_problems(Path(binary))
    if bad:
        raise RecheckError("; ".join(bad))
    moved = moved_from(ws)
    if not moved:
        return {"state": "nothing", "summary": None, "doc": None,
                "why": ("nothing to recheck: no check in this workspace was made with another "
                        f"BLIS binary than the pinned one (BLIS {ref}, {sha[:CODE_LEN]})")}
    twins = kept_twins(ws)
    rows: list[dict[str, Any]] = []
    stopped = False
    try:
        with LK.hold(ws, f"the recheck of the kept twins on BLIS {ref}"):
            for i, twin in enumerate(twins):
                try:
                    if state.get("stopped"):
                        raise Stopped("the recheck was stopped")
                    rows.append(recheck_twin(ws, twin, sha=sha, binary=Path(binary),
                                             timeout=timeout, popen=popen, state=state, by=by))
                except Stopped:
                    stopped = True
                    for t in twins[i:]:
                        rows.append(_pending(ws, t))
                    break
    except LK.Busy as e:
        raise RecheckError(str(e)) from None
    doc = summarize(ws, rows, sha=sha, ref=ref, moved=moved, complete=not stopped)
    path = summary_path(ws, sha)
    path.parent.mkdir(parents=True, exist_ok=True)
    files.atomic_write_text(path, json.dumps(doc, indent=1, default=str) + "\n")
    return {"state": "stopped" if stopped else "done", "summary": str(path), "doc": doc,
            "why": None}


def _pending(ws: Path, twin: Path) -> dict[str, Any]:
    from ascender.sim import check as CK
    old = _read(twin / CK.CHECK) or {}
    return {"twin": _rel(ws, twin), "case_id": old.get("case_id"),
            "pool_id": old.get("pool_id"), "day": old.get("day"), "state": "pending",
            "why": "not run yet: the recheck was stopped", "old": None, "new": None,
            "change": None, "worse": []}


# --------------------------------------------------------------------------- #
# The owner's yes
# --------------------------------------------------------------------------- #


def _person(who: Optional[str]) -> str:
    who = str(who or "").strip()
    if not who or who.startswith("<") or "\n" in who:
        raise RecheckError("say who said yes (--who), the person's name")
    if who.lower() in ledger.NOT_A_PERSON or who.lower() == "standing-rule":
        raise RecheckError(f"`{who}` is not a person; only the owner says yes to a new BLIS "
                           "release")
    return who


def approve(ws: Path, code: str, *, who: str, quote: str, source: str = "chat",
            environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """The owner's yes on the move to the pinned binary, after the recheck's
    summary was shown to them. Every check runs before the one write (a
    `blis-move-approved` event). Refused unattended, for any source but
    chat, inbox and ui, for anyone but a person, and for any summary but the
    newest complete one. Safe to run twice."""
    from ascender import unattended
    from detectors.core import scope
    unattended.refuse_if_set("saying yes to a new BLIS release", environ)
    if source not in ledger.HUMAN_SOURCES:
        raise RecheckError(f"only the owner says yes to a new BLIS release, in chat, the inbox "
                           f"or the page (source {source!r} is not one)")
    who = _person(who)
    ws = Path(ws)
    g = gate(ws)
    sha = str(g.get("binary_sha256") or "")
    if g["state"] == "ok":
        ev = approval(ws, sha) if sha else None
        if ev is not None:
            return {"state": "already", "event": ev.get("event_id"), "why": g["why"]}
        raise RecheckError(f"nothing waits for a yes: {g['why']}")
    if g["state"] == "recheck":
        raise RecheckError(g["why"])
    summ = load_summary(ws, sha)
    if summ is None:                    # removed since the gate read it
        raise RecheckError("the recheck's summary can't be read; run `ascender sim recheck`")
    want = str(code or "").strip().lower()
    if len(want) < CODE_LEN or not str(summ["sha256"]).startswith(want):
        raise RecheckError(f"{want or 'no code'} is not the short code of the newest recheck "
                           f"({summ['short_code']}); show it again (`ascender sim recheck "
                           "--show`) and answer with its code")
    quote = str(quote or "")
    if not quote.strip():
        raise RecheckError("a yes needs the owner's own words (--quote), with the short code")
    if summ["short_code"] not in quote:
        raise RecheckError(f"the owner's words do not hold the recheck's short code "
                           f"({summ['short_code']}); a yes names it")
    try:
        cid = scope.load_cluster(ws / "cluster.yaml").cluster_id
    except Exception:          # noqa: BLE001 - the yes does not depend on cluster.yaml
        cid = ledger.CLUSTER
    rel = _rel(ws, summary_path(ws, sha))
    ev = ledger.make(APPROVED, who=who, source=source, cluster_id=cid, pool_id=ledger.CLUSTER,
                     key=["approve", sha, summ["sha256"]],
                     detail={"binary_sha256": sha, "ref": summ.get("ref"),
                             "moved_from": summ.get("moved_from"), "summary": rel,
                             "sha256": summ["sha256"], "short_code": summ["short_code"],
                             "quote": quote, "drop": summ.get("drop"),
                             "pools": {pid: {"change": p.get("change"), "worse": p.get("worse")}
                                       for pid, p in (summ.get("pools") or {}).items()}})
    added = ledger.append(ledger.workspace_events(ws), [ev])
    return {"state": "approved" if added else "already", "event": ev["event_id"],
            "summary": rel}

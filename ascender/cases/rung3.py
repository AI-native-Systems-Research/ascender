"""The rung 3 hand-off (plan Phase 7).

A config-only case whose plan the owner approved at rung 3 is handed off to
a person who runs sim2real on a separate test cluster. Ascender never
creates, sets up or deploys a cluster (A14), never runs sim2real, never
builds an image and never contacts a registry. It writes files, puts the
owner's own go in the inbox, waits, and imports what comes back.

    1. `ascender case rung3 ID`: the plan's `rung3_case` is written as
       groundwork's `sim2real/rung3-case.json`, and groundwork's "enough
       evidence" check (G6) must pass. Then groundwork writes the hand-off
       (`sim2real/handoff.json` and `HANDOFF.md`) from the bundle the agent
       wrote (`sim2real/baseline.yaml`, `sim2real/overlays/<name>.yaml`),
       and a `rung3` go card goes to the inbox: "run this on a test
       cluster", with the cost and the evidence. The case now waits as
       `waiting-rung3`.
    2. The owner's go (the inbox item, or chat with the code). It is
       checked by groundwork (G3: a plan's go is a different code, so it
       never approves rung 3), used once, and recorded with who, when, the
       cost approved, and that the owner sets up the test cluster. groundwork
       writes its review record. An inbox item then asks for the results.
       Rung 3 needs someone present: an unattended session never accepts
       this go, not even from the inbox (owner decision, 2026-11-24). It
       leaves the go item answered and unused for an attended session.
       The register step contacts the image registry: it needs its own go,
       which the owner gives to sim2real, not here.
    3. `ascender case rung3-import ID --results DIR`: the results folder is
       imported into a follow-up study of the case's study (groundwork
       refuses results that name the watched cluster, its namespaces or
       its pools, from cluster.yaml). The study is linked to the case, the
       sim2real gain is measured from it into `measured_gain.sim2real`,
       and the case moves on to its draft answer.

Code-change cases stay at rung 1 (A16): a `rung3_case` whose kind is not
`config` is refused at Plan and here, and so is a case whose checkout was
changed. The owner may say no at any point (`rung3-abandon`); nothing times
out, and the tick only shows the waiting case.

The plan's ledger block holds (stages.py shows it in full):

    rung3_case:
      kind: config
      problem: {measured: true, summary: ..., evidence: [<file in the study>]}
      setting: {name: ..., link: ..., evidence: [<file in the study>]}
      goal: {pool: <pool id>, id: <goal id>, predicted_gain: ...}
      side_effects: [...]
      cost: {estimate: ..., amount: <number above 0>, unit: GPU-hours}
      measure: {metric: ttft | tpot | e2e, stat: p50 | p90 | p95 | p99 | mean}
      algorithm: {name: <sim2real algorithm name>, image: <the shipped EPP image>}

`measure` says how the sim2real gain is read from the results: the
baseline arm against the algorithm's arm, over every request with status
`ok`, in milliseconds.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import re
from pathlib import Path
from typing import Any, Mapping, Optional

from ascender import checkouts, study_tools as tools_mod, inbox, ledger, unattended
from ascender.cases import stages, store
from ascender.seams import approvals as approvals_mod
from detectors.core import files, scope

WAITING = store.WAITING[0]
CASE_FILE = Path("sim2real") / "rung3-case.json"
HANDOFF_FILE = Path("sim2real") / "handoff.json"
HANDOFF_MD = Path("sim2real") / "HANDOFF.md"
CASE_SCHEMA = "investigation.rung3-case/v1"
OBJECTIVE = "objective.yaml"
ROLE = "sim2real"
METRICS = ("ttft", "tpot", "e2e")
STATS = ("p50", "p90", "p95", "p99", "mean")
BASELINE_ARM = "baseline"
_NAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}")


class Rung3Error(stages.StageError):
    pass


# --------------------------------------------------------------------------- #
# The plan's rung3_case
# --------------------------------------------------------------------------- #


def _text(x: Any) -> bool:
    return isinstance(x, str) and bool(x.strip())


def check_case_fields(r3: Any, *, as_saved: bool = False) -> list[str]:
    """Errors in a plan's `rung3_case` (rung 3 only). groundwork's own check
    (G6) runs again at the hand-off, against the study and objective.yaml.
    `as_saved`: r3 is the study's CASE_FILE (case_json), which keeps no
    measure or algorithm, so those two are not asked for."""
    if not isinstance(r3, Mapping):
        return ["rung 3: the plan needs rung3_case, the reasons for rung 3 (G6): kind, "
                "problem, setting, goal, side_effects, cost, measure, algorithm"]
    errs = []
    if r3.get("kind") != "config":
        errs.append("rung 3: rung3_case.kind must be config; a finding that changes code "
                    "stays at rung 1 (A16)")
    prob = r3.get("problem")
    if not (isinstance(prob, Mapping) and prob.get("measured") is True):
        errs.append("rung 3: rung3_case.problem.measured must be true (measured on the real "
                    "cluster, not estimated)")
    for block, keys in (("problem", ("summary",)), ("setting", ("name", "link"))):
        b = r3.get(block)
        for k in keys:
            if not (isinstance(b, Mapping) and _text(b.get(k))):
                errs.append(f"rung 3: rung3_case.{block}.{k} is needed")
        if not (isinstance(b, Mapping) and isinstance(b.get("evidence"), list)
                and b["evidence"]):
            errs.append(f"rung 3: rung3_case.{block}.evidence must list files in the study")
    goal = r3.get("goal")
    for k in ("id", "predicted_gain"):
        if not (isinstance(goal, Mapping) and _text(goal.get(k))):
            errs.append(f"rung 3: rung3_case.goal.{k} is needed")
    se = r3.get("side_effects")
    if not (isinstance(se, list) and se and all(_text(x) for x in se)):
        errs.append("rung 3: rung3_case.side_effects must name at least one")
    cost = r3.get("cost")
    amount = cost.get("amount") if isinstance(cost, Mapping) else None
    if not (isinstance(cost, Mapping) and _text(cost.get("estimate")) and _text(cost.get("unit"))
            and isinstance(amount, (int, float)) and not isinstance(amount, bool)
            and amount > 0):
        errs.append("rung 3: rung3_case.cost needs estimate, amount (a number above 0) and "
                    "unit: the owner must see the cost")
    if as_saved:
        return errs
    m = r3.get("measure")
    if not (isinstance(m, Mapping) and m.get("metric") in METRICS and m.get("stat") in STATS):
        errs.append(f"rung 3: rung3_case.measure needs metric ({', '.join(METRICS)}) and stat "
                    f"({', '.join(STATS)}): how the sim2real gain is read")
    alg = r3.get("algorithm")
    if not (isinstance(alg, Mapping) and isinstance(alg.get("name"), str)
            and _NAME.fullmatch(alg["name"]) and alg["name"].lower() != BASELINE_ARM
            and _text(alg.get("image")) and not any(c.isspace() for c in alg["image"])):
        errs.append("rung 3: rung3_case.algorithm needs name (letters, digits, '.', '_', '-'; "
                    "not baseline) and image (the EPP image the pool ships)")
    return errs


def case_json(r3: Mapping[str, Any]) -> dict[str, Any]:
    """groundwork's rung3-case.json, from the plan's frozen fields."""
    return {"schema": CASE_SCHEMA, "kind": r3["kind"],
            **{k: r3[k] for k in ("problem", "setting", "goal", "side_effects", "cost")}}


def _cost_text(cost: Mapping[str, Any]) -> str:
    return f"{cost.get('estimate')} ({cost.get('amount')} {cost.get('unit')})"


# --------------------------------------------------------------------------- #
# Helpers
# --------------------------------------------------------------------------- #


def _open(ws: Path, case_id: str) -> tuple[store.LocalWorkQueue, dict[str, Any]]:
    q = store.LocalWorkQueue(ws)
    case = q.get(case_id)
    if case["status"] != "open":
        raise Rung3Error(f"{case_id} is done ({(case.get('closed') or {}).get('as')})")
    stages.not_paused(case)
    return q, case


def _waiting(case: Mapping[str, Any]) -> dict[str, Any]:
    r3 = case.get("rung3") or {}
    if case.get("waiting") != WAITING or not r3:
        raise Rung3Error(f"{case['case_id']} is not waiting at rung 3 (run `ascender case "
                         f"rung3 {case['case_id']}` first)")
    return r3


def _study_row(case: Mapping[str, Any], rel: str) -> dict[str, Any]:
    for r in case.get("studies") or []:
        if r["path"] == rel:
            return r
    raise Rung3Error(f"{case['case_id']} has no study {rel}")


def _code_unchanged(ws: Path, case: Mapping[str, Any], row: Mapping[str, Any]) -> None:
    """A16: a checkout that differs from the commit the pool runs means the
    case changes code. That stays at rung 1."""
    co = next((c for c in case.get("checkouts") or [] if c.get("path") == row.get("checkout")),
              None)
    wt = Path(ws) / str(row.get("checkout") or "")
    if co is None or co.get("removed") or not wt.is_dir():
        raise Rung3Error(f"{case['case_id']}: the study's checkout {row.get('checkout')} is not "
                         "there, so it can't be told the finding changes no code (A16)")
    head = checkouts.git("-C", str(wt), "rev-parse", "HEAD")
    st = checkouts.git("-C", str(wt), "status", "--porcelain")
    if head.returncode != 0 or st.returncode != 0:
        raise Rung3Error(f"{wt}: git can't tell whether the code changed "
                         f"({(head.stderr or st.stderr).strip()})")
    if head.stdout.strip() != co.get("commit") or st.stdout.strip():
        raise Rung3Error(f"{wt} differs from the commit the pool runs ({co.get('commit')}): "
                         "this finding changes code, and a finding that changes code stays "
                         "at rung 1 (A16)")


def _write_if_changed(path: Path, text: str) -> bool:
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return False
    files.atomic_write_text(path, text)
    return True


def case_problems(case: Mapping[str, Any], r3: Any, *, as_saved: bool = False) -> list[str]:
    """What is wrong with the rung 3 case `r3` (the plan's rung3_case) for
    this finding: its fields (check_case_fields), then its goal's pool.
    Empty: none. Used by prepare and by the rung 3 exit
    (ascender.cases.exits)."""
    errs = check_case_fields(r3, as_saved=as_saved)
    if errs:
        return errs
    if r3["goal"].get("pool") not in (None, case["pool_id"]):
        return [f"rung3_case.goal.pool is {r3['goal']['pool']!r}, not this finding's pool "
                f"{case['pool_id']}"]
    return []


def evidence_problems(ws: Path, sp: Path, r3: Mapping[str, Any], tools: Any
                      ) -> tuple[list[str], dict[str, Any]]:
    """The hand-off's evidence check (the investigation's G6): the rung 3
    case is written to the study's CASE_FILE (the check reads it there),
    then tools.rung3_check runs on it against OBJECTIVE. Returns (problems,
    the check's result); no problems: it passes. A study tool error is the
    caller's. Used by prepare and by the rung 3 exit (ascender.cases.exits),
    which puts the case file back when it does not pass."""
    objective = Path(ws) / OBJECTIVE
    if not objective.is_file():
        return [f"no {objective}: the evidence check needs the goals the predicted gain "
                "must matter for"], {}
    _write_if_changed(Path(sp) / CASE_FILE,
                      json.dumps(case_json(r3), indent=2, sort_keys=True) + "\n")
    chk = dict(tools.rung3_check(Path(sp), objective))
    if not chk.get("enough"):
        failed = {k: v for k, v in (chk.get("checks") or {}).items() if v}
        return ["not enough evidence for rung 3 (the investigation's G6 check): " + "; ".join(
            f"{k}: {', '.join(map(str, v))}" for k, v in failed.items())], chk
    return [], chk


# --------------------------------------------------------------------------- #
# 1. The hand-off
# --------------------------------------------------------------------------- #


def prepare(ws: Path, case_id: str, *, by: str, study: Optional[str] = None,
            tools: Optional[tools_mod.StudyTools] = None,
            appr: Optional[approvals_mod.LocalApprovals] = None) -> dict[str, Any]:
    """Check the evidence, write the hand-off, put the rung 3 go in the inbox.
    Writes files only. May run unattended. Safe to run twice."""
    ws = Path(ws)
    q, case = _open(ws, case_id)
    old = case.get("rung3") or {}
    if old.get("approved") and case.get("waiting") == WAITING:
        raise Rung3Error(f"{case_id}'s rung 3 hand-off was approved by "
                         f"{old['approved']['who']} at {old['approved']['at']}; it is frozen. "
                         "It waits for its results")
    if old.get("imported"):
        raise Rung3Error(f"{case_id}'s rung 3 results were imported at "
                         f"{old['imported']['at']}; the finding moves on to its draft answer")
    if case.get("waiting") not in (None, WAITING):
        raise Rung3Error(f"{case_id} waits on {case['waiting']}")
    if case["stage"] != "run":
        raise Rung3Error(f"{case_id} is at {case['stage']}, not run: rung 3 is handed off "
                         "after the plan's go")
    plan = case.get("plan") or {}
    if not plan.get("approved"):
        raise Rung3Error(f"{case_id}'s plan is not approved")
    if case.get("rung") != 3:
        raise Rung3Error(f"{case_id}'s approved plan is at rung {case.get('rung')}, not 3")
    r3 = (plan.get("fields") or {}).get("rung3_case")
    errs = case_problems(case, r3)
    if errs:
        raise Rung3Error("; ".join(errs))
    plan_md = ws / plan["file"]
    if not plan_md.is_file() or stages._sha(plan_md) != plan["approved"].get("sha256"):
        raise Rung3Error(f"{plan_md} changed since the owner approved it; the hand-off is made "
                         "from the approved plan only")
    sp = stages.study_path(ws, case, study) if study else ws / plan["study"]
    rel_sp = str(sp.relative_to(ws))
    _code_unchanged(ws, case, _study_row(case, rel_sp))
    objective = ws / OBJECTIVE
    tools = tools or tools_mod.StudyTools(workspace=ws)
    appr = appr or approvals_mod.local(ws, tools)
    errs, chk = evidence_problems(ws, sp, r3, tools)
    if errs:
        raise Rung3Error("; ".join(errs))
    alg = r3["algorithm"]
    try:
        out = tools.rung3_prepare(sp, objective, name=alg["name"], image=alg["image"])
    except tools_mod.Refused as exc:
        raise Rung3Error(f"the hand-off is refused: {exc.text.strip()}") from None
    handoff = sp / HANDOFF_FILE
    sha = out["sha256"]
    if old.get("sha256") == sha and old.get("item_id") and case.get("waiting") == WAITING:
        return {"state": "already", "item_id": old["item_id"], "case": case}
    if old.get("sha256") == sha and old.get("ended"):
        e = old["ended"]
        raise Rung3Error(f"{e['who']} ended this same hand-off at {e['at']} ({e['as']}); it "
                         "is not asked again. Change the plan's rung3_case, or move on")
    card = appr.ask_go(case, sp, "rung3", handoff)
    iid = Path(card["item_path"]).stem
    stages._own_item(ws, case, iid, "rung 3 hand-off")
    if old.get("item_id") and old["item_id"] != iid:
        stages._supersede(ws, old["item_id"], by=f"ascender case rung3 ({by})",
                          result=f"superseded: the hand-off changed (now {iid})")
    at = ledger.now_text()
    cost = dict(r3["cost"])
    case["rung3"] = {
        "study": rel_sp, "handoff": str(handoff.relative_to(ws)),
        "handoff_md": str((sp / HANDOFF_MD).relative_to(ws)), "sha256": sha,
        "subject_digest": out.get("subject_digest"), "short_code": out.get("short_code"),
        "item_id": iid, "name": alg["name"], "image": alg["image"], "cost": cost,
        "cost_text": _cost_text(cost), "goal": dict(r3["goal"]), "measure": dict(r3["measure"]),
        "checks": sorted((chk.get("checks") or {}).keys()), "prepared_at": at,
        "prepared_by": by, "approved": None, "results_item": None, "imported": None,
        "ended": None}
    if old and old.get("sha256") != sha:
        case.setdefault("rung3_history", []).append(old)
    case["waiting"] = WAITING
    q.save(case)
    q.add_events(case_id, [stages._ev(
        "rung3-handoff", case, who=by, source="agent", at=at, key=["rung3-handoff", sha],
        detail={"sha256": sha, "item_id": iid, "short_code": out.get("short_code"),
                "cost": cost, "name": alg["name"], "image": alg["image"],
                "handoff": case["rung3"]["handoff"],
                "note": "a plan's go does not approve rung 3; this needs its own go"})])
    return {"state": "handed-off", "item_id": iid, "case": case}


# --------------------------------------------------------------------------- #
# 2. The owner's rung 3 go
# --------------------------------------------------------------------------- #

NEVER_UNATTENDED = ("Rung 3 needs someone present, so this unattended session does not "
                    "accept the rung 3 go, not even from the inbox. The go item is left as "
                    "it is, unused; an attended `ascender inbox apply` (or `ascender case "
                    "rung3-go` in chat) accepts it")


def refuse_unattended(environ: Optional[Mapping[str, str]] = None) -> None:
    """Raise unattended.Refused when the flag is set (owner decision,
    2026-11-24: a rung 3 go is never accepted unattended, from any source)."""
    name = unattended.which(environ)
    if name:
        raise unattended.Refused(f"{NEVER_UNATTENDED} ({name} is set).")


def approve(ws: Path, case_id: str, *, source: str, item: Optional[str] = None,
            quote: Optional[str] = None, who: Optional[str] = None,
            tools: Optional[tools_mod.StudyTools] = None,
            appr: Optional[approvals_mod.LocalApprovals] = None,
            environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """The owner's rung 3 go: checked by groundwork, used once, recorded with
    who, when, the cost and that the owner sets up the test cluster. Refused
    when unattended, from chat, the case page and the inbox alike: rung 3
    needs someone present. The refusal comes first, so nothing is read,
    checked, used or written."""
    refuse_unattended(environ)
    stages._human(source, who if source in ledger.LIVE_SOURCES else "inbox", "a rung 3 go",
                  environ)
    ws = Path(ws)
    q, case = _open(ws, case_id)
    r3 = _waiting(case)
    if r3.get("approved"):
        a = r3["approved"]
        raise Rung3Error(f"{case_id}'s rung 3 hand-off was already approved by {a['who']} "
                         f"at {a['at']}")
    if item is not None and item != r3.get("item_id"):
        raise Rung3Error(f"item {item} is not this hand-off's go item ({r3.get('item_id')})")
    sp, handoff = ws / r3["study"], ws / r3["handoff"]
    if not handoff.is_file() or stages._sha(handoff) != r3["sha256"]:
        raise Rung3Error(f"{handoff} changed since its go card was made; make it again with "
                         f"`ascender case rung3 {case_id}`")
    tools = tools or tools_mod.StudyTools(workspace=ws, environ=environ)
    appr = appr or approvals_mod.local(ws, tools, environ)
    facts = appr.check_go(case, sp, "rung3", handoff, item=item, quote=quote, who=who,
                          source=source)
    used = appr.use_go(case, facts, for_what=f"rung 3 hand-off of {case_id}")
    case = q.get(case_id)
    r3 = case["rung3"]
    at = ledger.now_text()
    rec = {"kind": "rung3", "who": facts["who"], "at": at, "source": facts["source"],
           "short_code": facts["short_code"], "item_id": facts.get("item_id"),
           "subject_digest": facts.get("subject_digest"), "sha256": r3["sha256"],
           "cost_approved": dict(r3["cost"]), "test_cluster_by_owner": True,
           "go_id": used["detail"]["go_id"],
           "register_needs_its_own_go": True}
    r3["approved"] = rec
    case["approvals"].append(rec)
    path, _ = inbox.write_item(
        ws, day=at[:10], kind="rung3-results", key=[case_id, r3["sha256"]],
        title="The rung 3 results, when your test run is done",
        body=(f"You approved the rung 3 hand-off of this finding ({case['title']}): "
              f"cost {r3['cost_text']}. You set up the separate test cluster and run the "
              f"steps in `{r3['handoff_md']}` yourself; never on the watched cluster "
              f"`{case['cluster_id']}`. The register step contacts the image registry and "
              "needs its own go, given to sim2real, not here. Nothing here times out.\n\n"
              "When the run is collected, answer `choice: ready` with a line `value: <the "
              "run folder, `.../workspace/runs/<run>`>`. Results that name the watched "
              "cluster, its namespaces or its pools are refused at import. If no results "
              "will come, answer `choice: abandon`.\n\n"
              f"In chat: `ascender case rung3-import {case_id} --results <dir> --who <name>`, "
              f"or `ascender case rung3-abandon {case_id} --who <name> --note <why>`."),
        choices=[{"choice": "ready", "means": "the results are ready (add `value:` with the "
                  "run folder)"},
                 {"choice": "abandon", "means": "no results will come; the finding goes on "
                  "without a sim2real gain"}],
        cluster_id=case["cluster_id"], pool_id=case["pool_id"], case_id=case_id,
        refs=[r3["handoff"], r3["handoff_md"]], created_by="ascender case rung3-go")
    r3["results_item"] = path.stem
    q.save(case)
    if source in ledger.LIVE_SOURCES:
        stages._supersede(ws, r3["item_id"],
                          by=f"ascender case rung3-go ({facts['who']}, {source})",
                          result=f"rung 3 go given in {source}")
    q.add_events(case_id, [stages._ev(
        "rung3-approved", case, who=facts["who"], source=facts["source"], at=at,
        key=["rung3-approved", r3["sha256"]],
        detail={"sha256": r3["sha256"], "short_code": facts["short_code"],
                "item_id": facts.get("item_id"), "cost_approved": rec["cost_approved"],
                "test_cluster_by_owner": True, "go_id": rec["go_id"],
                "results_item": path.stem,
                "note": "the owner sets up the test cluster and runs the hand-off; the "
                        "register step needs its own go"})])
    return {"state": "approved", "results_item": path.stem, "case": case}


def abandon(ws: Path, case_id: str, *, who: str, source: str, note: Optional[str] = None,
            item: Optional[str] = None, environ: Optional[Mapping[str, str]] = None
            ) -> dict[str, Any]:
    """The owner says no: before the go (declined) or after it (no results
    will come). The case stops waiting; its sim2real gain stays empty, with
    the reason."""
    stages._human(source, who, "ending the rung 3 hand-off", environ)
    who = str(who or "").strip()
    if not who:
        raise Rung3Error("say who chose (--who)")
    ws = Path(ws)
    q, case = _open(ws, case_id)
    r3 = _waiting(case)
    after_go = bool(r3.get("approved"))
    kind = "rung3-abandoned" if after_go else "rung3-declined"
    at = ledger.now_text()
    why = note or ("the owner declined the rung 3 hand-off" if kind == "rung3-declined" else
                   "the owner said no rung 3 results will come")
    r3["ended"] = {"as": kind, "who": who, "source": source, "at": at, "note": note,
                   "item_id": item}
    r3["sim2real_not_measured"] = why
    case["waiting"] = None
    q.save(case)
    q.add_events(case_id, [stages._ev(kind, case, who=who, source=source, at=at,
                                      key=[kind, r3["sha256"]],
                                      detail={"sha256": r3["sha256"], "note": note,
                                              "item_id": item})])
    if source in ledger.LIVE_SOURCES:
        for iid in (r3.get("item_id"), r3.get("results_item")):
            if iid and iid not in inbox.handled(ws):
                inbox.mark_handled(ws, iid, by=f"ascender case rung3-abandon ({who}, {source})",
                                   result=f"{kind} in {source}", answer_digest=None)
    return {"state": kind, "case": case}


# --------------------------------------------------------------------------- #
# 3. The results
# --------------------------------------------------------------------------- #


def watched_names(ws: Path) -> dict[str, list[str]]:
    """What the results must not name: from cluster.yaml, never built in."""
    cluster = scope.load_cluster(Path(ws) / "cluster.yaml")
    return {"clusters": [cluster.cluster_id],
            "namespaces": sorted({p.namespace for p in cluster.pools if p.namespace}),
            "pools": sorted({p.id for p in cluster.pools})}


def import_results(ws: Path, case_id: str, results: Path, *, who: str, source: str,
                   item: Optional[str] = None, cap_id: Optional[str] = None,
                   tools: Optional[tools_mod.StudyTools] = None,
                   environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """Import the test run's results as a follow-up study linked to the case,
    and measure the sim2real gain from it. Safe to run twice."""
    stages._human(source, who, "importing rung 3 results", environ)
    who = str(who or "").strip()
    if not who:
        raise Rung3Error("say who said the results are ready (--who)")
    ws = Path(ws)
    q, case = _open(ws, case_id)
    r3 = case.get("rung3") or {}
    if r3.get("imported") and case.get("waiting") != WAITING:
        return {"state": "already", "case": case}
    r3 = _waiting(case)
    if not r3.get("approved"):
        raise Rung3Error(f"{case_id}'s rung 3 hand-off has no go yet (item {r3.get('item_id')})")
    results = Path(results).expanduser()
    if not results.is_dir():
        raise Rung3Error(f"--results {results} is not a folder")
    tools = tools or tools_mod.StudyTools(workspace=ws, environ=environ)
    parent = ws / r3["study"]
    row = _study_row(case, r3["study"])
    wt = ws / str(row.get("checkout") or "")
    if not wt.is_dir():
        raise Rung3Error(f"the study's checkout {row.get('checkout')} is not there; the "
                         "follow-up study is made about it")
    slug = re.sub(r"[^a-z0-9._-]", "-", f"{row['slug']}-rung3".lower())
    loc = store.case_dir(ws, case_id) / stages.STUDIES
    follow = tools.new_study(slug=slug, location=loc, target=wt, parent=parent,
                          question=f"What did the rung 3 test run of finding {case_id} measure? "
                                   f"(sim2real results of {r3['name']}, hand-off "
                                   f"{r3['sha256'][:12]})")
    names = watched_names(ws)
    try:
        out = tools.import_sim2real(follow, results, clusters=names["clusters"],
                                 namespaces=names["namespaces"], pools=names["pools"],
                                 cap_id=cap_id)
    except tools_mod.Refused as exc:
        raise Rung3Error(f"the results are refused: {exc.text.strip()}") from None
    tel = Path(out["telemetry"])
    gain = measure(tel, metric=r3["measure"]["metric"], stat=r3["measure"]["stat"],
                   treatment=r3["name"])
    gain.update(goal=r3["goal"].get("id"), pool_id=case["pool_id"],
                study=str(follow.relative_to(ws)), telemetry=str(tel.relative_to(ws)),
                import_record=str((follow / "sim2real-import.json").relative_to(ws)),
                handoff_sha256=r3["sha256"])
    _held(case, gain)
    at = ledger.now_text()
    rel = str(follow.relative_to(ws))
    if not any(s["path"] == rel for s in case.get("studies") or []):
        case["studies"].append({"slug": slug, "path": rel, "repo": row.get("repo"),
                                "checkout": row.get("checkout"), "role": ROLE,
                                "parent": r3["study"], "created_at": at})
    link = {"kind": "sim2real-study", "study": rel, "parent": r3["study"]}
    if link not in case["links"]["related"]:
        case["links"]["related"].append(link)
    measured = gain["change"] is not None
    case["measured_gain"]["sim2real"] = gain if measured else None
    imp = {"at": at, "who": who, "source": source, "item_id": item, "results": str(results),
           "study": rel, "telemetry": gain["telemetry"], "ran_on": out.get("ran_on"),
           "measured": measured, "why_not": None if measured else gain.get("why")}
    r3["imported"] = imp
    if not measured:
        r3["sim2real_not_measured"] = gain.get("why")
    case["waiting"] = None
    digest = hashlib.sha256(json.dumps(gain, sort_keys=True).encode("utf-8")).hexdigest()
    q.save(case)
    q.add_events(case_id, [stages._ev(
        "rung3-imported", case, who=who, source=source, at=at,
        key=["rung3-imported", r3["sha256"], rel, gain["telemetry"], digest],
        detail={"study": rel, "telemetry": gain["telemetry"], "item_id": item,
                "metric": gain["metric"], "stat": gain["stat"], "before": gain["before"],
                "after": gain["after"], "change": gain["change"],
                "rel_change": gain["rel_change"], "held": gain.get("held"),
                "why_not": imp["why_not"], "ran_on": out.get("ran_on")})])
    return {"state": "imported", "gain": gain, "case": case,
            "next": f"the finding moves on: `ascender case draft {case_id}` when the study's "
                    "draft answer is written"}


def _held(case: Mapping[str, Any], gain: dict[str, Any]) -> None:
    """Did the sim2real gain reach what the plan's gain_check predicted? Only
    a relative (%) prediction for the same goal can be compared: sim2real
    measures milliseconds, not the goal's own unit."""
    from ascender.cases import followup
    gc = followup.gain_check_of(case)
    if gain["change"] is None:
        gain.update(held=None, held_why=gain.get("why"))
    elif gc is None or gc["goal"] != gain.get("goal"):
        gain.update(held=None, held_why="the plan has no gain_check for this goal")
    elif followup.parse_change(gc["change"])[0] != "rel":
        gain.update(held=None, held_why="the predicted change is not relative (%), and "
                                        "sim2real measures milliseconds, not the goal's unit")
    else:
        ok, why = followup.gain_result(gain, gc)
        gain.update(held=ok, held_why=why, predicted=gc["change"], holds_if=gc["holds_if"])


# --------------------------------------------------------------------------- #
# Measuring the gain from sim2real's results
# --------------------------------------------------------------------------- #


def _values(rows: list[dict[str, str]], metric: str) -> list[float]:
    """Milliseconds, as sim2real's own analysis computes them."""
    out = []
    for r in rows:
        try:
            send, first = int(r["send_time_us"]), int(r["first_chunk_time_us"])
            last = int(r["last_chunk_time_us"])
            tokens = int(r.get("output_tokens") or 0)
        except (KeyError, TypeError, ValueError):
            continue
        if metric == "ttft":
            out.append((first - send) / 1000)
        elif metric == "e2e":
            out.append((last - send) / 1000)
        elif tokens > 1:
            out.append((last - first) / (tokens - 1) / 1000)
    return out


def stat_of(values: list[float], stat: str) -> Optional[float]:
    if not values:
        return None
    if stat == "mean":
        return sum(values) / len(values)
    v = sorted(values)
    pos = (len(v) - 1) * int(stat[1:]) / 100
    lo, hi = math.floor(pos), math.ceil(pos)
    return v[lo] + (v[hi] - v[lo]) * (pos - lo)


def read_arms(folder: Path) -> dict[str, dict[str, list[dict[str, str]]]]:
    """arm -> workload -> rows, from `results/<arm>/<workload>/[i<N>/]trace_data.csv`."""
    root = Path(folder) / "results"
    out: dict[str, dict[str, list[dict[str, str]]]] = {}
    if not root.is_dir():
        return out
    for p in sorted(root.rglob("trace_data.csv")):
        parts = p.relative_to(root).parts
        if len(parts) < 3:
            continue
        with p.open(newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        out.setdefault(parts[0], {}).setdefault(parts[1], []).extend(rows)
    return out


def _treatment_arm(arms: Mapping[str, Any], name: str) -> Optional[str]:
    if name in arms:
        return name
    others = [a for a in arms if a != BASELINE_ARM]
    return others[0] if len(others) == 1 else None


def measure(folder: Path, *, metric: str, stat: str, treatment: str) -> dict[str, Any]:
    """The sim2real gain: the baseline arm against the algorithm's arm. A side
    with no ok request is "not measured", never 0."""
    arms = read_arms(folder)
    out: dict[str, Any] = {"metric": metric, "stat": stat, "unit": "ms",
                           "arms": {"baseline": BASELINE_ARM, "treatment": None},
                           "before": None, "after": None, "change": None, "rel_change": None,
                           "requests": {}, "not_ok": {}, "per_workload": {}, "why": None}
    t_arm = _treatment_arm(arms, treatment)
    out["arms"]["treatment"] = t_arm
    if BASELINE_ARM not in arms or t_arm is None:
        out["why"] = (f"the results hold no `{BASELINE_ARM}` arm and one algorithm arm "
                      f"(found: {', '.join(sorted(arms)) or 'none'})")
        return out
    sides = {}
    for side, arm in (("before", BASELINE_ARM), ("after", t_arm)):
        rows = [r for wl in arms[arm].values() for r in wl]
        ok = [r for r in rows if str(r.get("status") or "").strip() == "ok"]
        out["requests"][side] = len(ok)
        out["not_ok"][side] = len(rows) - len(ok)
        sides[side] = stat_of(_values(ok, metric), stat)
    for wl in sorted(set(arms[BASELINE_ARM]) & set(arms[t_arm])):
        b = stat_of(_values([r for r in arms[BASELINE_ARM][wl]
                             if str(r.get("status") or "").strip() == "ok"], metric), stat)
        a = stat_of(_values([r for r in arms[t_arm][wl]
                             if str(r.get("status") or "").strip() == "ok"], metric), stat)
        out["per_workload"][wl] = {"before": b, "after": a}
    out["before"], out["after"] = sides["before"], sides["after"]
    if out["before"] is None or out["after"] is None:
        side = "baseline" if out["before"] is None else t_arm
        out["why"] = f"the {side} arm has no ok request with a {metric} value"
        return out
    out["change"] = out["after"] - out["before"]
    out["rel_change"] = (out["change"] / abs(out["before"])) if out["before"] else None
    return out

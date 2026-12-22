"""Promote a cluster rule that proved useful to the generic library (plan
Phase 8: "proposed for rules/generic/, with your approval").

    ascender rules promote RULE_ID --by WHO --measures TEXT --serves GOAL[,GOAL]
    ascender rules promotion approve|decline RULE_ID --digest D --who W   (the owner)

Only a rule in the workspace's rules/approved/ can be promoted. `promote`
writes a draft, in the workspace:

    rules/drafts/promote-<id>/promotion.yaml   what would go to the repo: the
        rule, its draft library entry (needs and context worked out from its
        questions, its default levels from this cluster's fit, marked
        hand-picked or typical, never targets), and the metrics the library
        has no entry for yet
    rules/drafts/promote-<id>/evidence.json    why: each pool's stored days and
        the days it fired, and the cases its signals led to, with their
        verdicts and closes. It names this cluster, so it stays here.

promotion.yaml must name nothing of the watched cluster (its id,
namespaces, pools, EPPs, InferencePools, server labels, models); that is
checked when it is drafted and again when it is approved. A server label
value that is a role word (decode, prefill) is refused only where a question
writes it against a label other than $ROLE_LABEL (named_in_promotion). It writes a
`rule-promotion-drafted` event and a `rule-promotion` inbox item naming the
draft's sha256.

Approved by the owner (in chat, refused unattended, or in the inbox), the
file is written to the repo as rules/generic/promoted/<id>.yaml and a
`rule-promoted` event is written. Nothing runs it on another cluster yet:
moving it into the rule pack and the library (with its metrics checked
against source, not docs) is a code change, for the owner to make and
commit. `libcheck.check_promoted()` keeps every promoted file in step with
its own questions. Declined: `rule-promotion-declined`, nothing written.
Safe to run twice.
"""
from __future__ import annotations

import hashlib
import json
import re
import tempfile
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence

import yaml

from ascender import inbox, ledger, unattended
from ascender.rules import discover, health, library as lib_mod
from detectors.core import facts, files, scope

SCHEMA = "rule-promotion/1"
DRAFT_PREFIX = "promote-"
ITEM_KIND = "rule-promotion"
GENERIC = lib_mod.REPO_ROOT / "rules" / "generic"
PROMOTED = "promoted"
USEFUL = ("deployment-config", "infrastructure", "workload-policy", "docs-usability",
          "project-bug", "project-feature", "project-architecture", "project-direction")


class PromoteError(ValueError):
    pass


def _rel(ws: Path, p: Path) -> str:
    return str(Path(p).relative_to(Path(ws))).replace("\\", "/")


def _slug(rule_id: str) -> str:
    if not re.match(r"^[a-z0-9][a-z0-9._-]{0,80}$", str(rule_id or "")):
        raise PromoteError(f"{rule_id!r} is not a rule ID")
    return str(rule_id)


def draft_dir(ws: Path, rule_id: str) -> Path:
    return Path(ws) / "rules" / "drafts" / f"{DRAFT_PREFIX}{_slug(rule_id)}"


def promoted_path(rule_id: str, generic_dir: Optional[Path] = None) -> Path:
    return Path(generic_dir or GENERIC) / PROMOTED / f"{_slug(rule_id)}.yaml"


def watched_names(ws: Path) -> list[str]:
    """Every name of the watched cluster a generic file must not carry."""
    from ascender import knowledge
    from detectors.rule_pack import run_rules
    cluster = scope.load_cluster(Path(ws) / "cluster.yaml")
    names = set(knowledge.watched_names(ws)) | set(run_rules.cluster_values(cluster))
    names |= {str(p.model) for p in cluster.pools if getattr(p, "model", None)}
    return sorted((n for n in names if n and len(n) >= 3), key=lambda n: (-len(n), n))


def named(text: str, names: Sequence[str]) -> list[str]:
    out = []
    for n in names:
        if re.search(rf"(?<![A-Za-z0-9_-]){re.escape(n)}(?![A-Za-z0-9_-])", text,
                     re.IGNORECASE):
            out.append(n)
    return out


def named_in_promotion(text: str, names: Sequence[str]) -> list[str]:
    """The watched cluster's names a promotion draft carries (named).

    A role word (run_rules.ROLE_WORDS, such as decode) that is also a server
    label value is a name only where one of the rule's questions writes it
    as a quoted value of a label other than $ROLE_LABEL. As the value of a
    $ROLE_LABEL matcher it picks a role, and in words (title, notes,
    measures) it is an ordinary word (issue #437). Every other name is
    looked for in the whole text."""
    from detectors.rule_pack import run_rules
    roles = [n for n in names if n in run_rules.ROLE_WORDS]
    out = named(text, [n for n in names if n not in run_rules.ROLE_WORDS])
    if not roles:
        return out
    try:
        rule = run_rules.build_rule_template((yaml.safe_load(text) or {})["rule"], "promotion")
        questions = rule.all_queries_including_guards_and_corroborate()
    except Exception:
        # A draft the rule pack cannot read is checked whole, as before.
        return named(text, names)
    for q in questions:
        out += [n for n in run_rules.cluster_names_in_question(q, roles) if n not in out]
    return out


def _approved_rule(ws: Path, rule_id: str) -> tuple[dict[str, Any], Path]:
    for p in facts.approved_rule_files(ws):
        for r in yaml.safe_load(p.read_text(encoding="utf-8")) or []:
            if isinstance(r, Mapping) and str(r.get("id")) == rule_id:
                return dict(r), p
    raise PromoteError(f"{rule_id} is not in rules/approved/: only an approved cluster rule "
                       "can be promoted")


def questions_of(rule: Mapping[str, Any]) -> dict[str, Any]:
    """The metrics a rule's value questions read, and every metric its
    questions read, through the rule pack's own parser."""
    from ascender.rules import libcheck
    with tempfile.TemporaryDirectory(prefix="ascender-promote-") as tmp:
        (Path(tmp) / "rule.yaml").write_text(yaml.safe_dump([dict(rule)], sort_keys=False),
                                             encoding="utf-8")
        got = libcheck.rule_pack_metrics(Path(tmp))
    return got[str(rule["id"])]


def entry_for(rule: Mapping[str, Any], fits: Mapping[str, Any], *, measures: str,
              serves: Sequence[str], lib: lib_mod.Library) -> tuple[dict, dict]:
    """(library entry, metrics the library lacks)."""
    q = questions_of(rule)
    needs, context = sorted(q["value"]), sorted(q["all"] - q["value"])
    on = [f for f in fits.values() if f.get("state") == "on"]
    first = on[0] if on else {}
    same = all(json.dumps(f.get("levels"), sort_keys=True) ==
               json.dumps(first.get("levels"), sort_keys=True) for f in on)
    note = ("Levels from the one cluster it was approved on, picked by hand or typical "
            "there; not targets, and not derived for other fleets (decision Q13).")
    if not same:
        note += " Its pools there use different levels; this is the first pool's."
    entry = {"measures": " ".join(str(measures).split()), "serves": list(serves),
             "needs": needs, "context": context,
             "when_absent": "report" if q["explain_absent"] else "off",
             "when_zero": ("report" if "standing-known" in q["tags"] else
                           "normal" if (first.get("levels") or {}).get("expect_zero")
                           else "blind"),
             "default": {"threshold_source": first.get("threshold_source") or "hand_picked",
                         "levels": dict(first.get("levels") or {}), "note": note}}
    lacks = {m: {"note": "not in the library yet: find where it is defined in source (not "
                         "docs), its type and its first release before the rule moves into "
                         "the rule pack"}
             for m in needs + context if m not in lib.metrics}
    return entry, lacks


def check_entry(rule: Mapping[str, Any], entry: Mapping[str, Any],
                lacks: Mapping[str, Any], lib: lib_mod.Library) -> list[str]:
    """What is wrong with a promotion's library entry: it must read as a
    library entry, and say exactly the metrics its rule's questions read."""
    out = []
    metrics = {m: {"type": v.type, "component": v.component, "source": v.source,
                   "since": v.since, "note": v.note or "-"} for m, v in lib.metrics.items()}
    for m in lacks:
        metrics.setdefault(m, {"type": "gauge", "component": "unknown", "source": None,
                               "since": "unknown", "note": "to be checked"})
    rid = str(rule.get("id"))
    try:
        got = lib_mod.from_dict({"schema": lib_mod.SCHEMA, "metrics": metrics,
                                 "rules": {rid: dict(entry)}}, f"promotion of {rid}")
    except lib_mod.LibraryError as exc:
        return [str(exc)]
    lr, q = got.rules[rid], questions_of(rule)
    if set(lr.needs) != q["value"]:
        out.append(f"needs {sorted(lr.needs)}, but its value questions read {sorted(q['value'])}")
    if set(lr.needs) | set(lr.context) != q["all"]:
        out.append(f"needs + context, but its questions read {sorted(q['all'])}")
    if (lr.when_absent == "report") != q["explain_absent"]:
        out.append("when_absent does not match the rule's explain_absent")
    if (lr.when_zero == "report") != ("standing-known" in q["tags"]):
        out.append("when_zero does not match the rule's standing-known tag")
    if lr.default.levels.get("expect_zero") and lr.when_zero != "normal":
        out.append("it expects zero, so zero must be normal")
    return out


def check_promoted(lib: Optional[lib_mod.Library] = None,
                   generic_dir: Optional[Path] = None) -> list[str]:
    """Every way a file in rules/generic/promoted/ is wrong. Empty: each is a
    promotion of a rule the pack does not hold yet, whose library entry
    matches its own questions."""
    lib = lib or lib_mod.load()
    folder = Path(generic_dir or GENERIC) / PROMOTED
    pack = set(lib_mod.pack_rule_ids()) | set(lib.rules)
    out = []
    for f in sorted(folder.glob("*")) if folder.is_dir() else []:
        where = f"{PROMOTED}/{f.name}"
        if f.suffix != ".yaml":
            out.append(f"{where}: not a .yaml file")
            continue
        try:
            doc = yaml.safe_load(f.read_text(encoding="utf-8"))
        except yaml.YAMLError as exc:
            out.append(f"{where}: not YAML ({str(exc).splitlines()[0]})")
            continue
        if not isinstance(doc, Mapping) or doc.get("schema") != SCHEMA:
            out.append(f"{where}: schema must be {SCHEMA!r}")
            continue
        rule = doc.get("rule") or {}
        if doc.get("rule_id") != f.stem or rule.get("id") != f.stem:
            out.append(f"{where}: rule_id and rule.id must be {f.stem}")
            continue
        if f.stem in pack:
            out.append(f"{where}: {f.stem} is in the rule pack now; remove the promoted file")
            continue
        try:
            probs = check_entry(rule, doc.get("library_entry") or {},
                                doc.get("metrics_to_add") or {}, lib)
        except Exception as exc:  # noqa: BLE001  (a rule the pack's parser refuses)
            probs = [f"the rule does not load: {exc}"]
        out += [f"{where}: {p}" for p in probs]
    return out


# --------------------------------------------------------------------------- #
# Evidence
# --------------------------------------------------------------------------- #


def evidence(ws: Path, rule_id: str) -> dict[str, Any]:
    """Each pool's stored days of the rule's verdicts, and the cases its
    signals led to."""
    from ascender.cases import stages, store
    ws = Path(ws)
    cluster = scope.load_cluster(ws / "cluster.yaml")
    days = discover.stored_days(ws, need="verdict")
    pools = {}
    for pid in cluster.pool_ids():
        seen = health.verdict_history(ws, pid, days).get(rule_id, {})
        pools[pid] = {"days_judged": len(seen),
                      "fired_on": sorted(d for d, v in seen.items() if v in health.FIRES),
                      "first_day": min(seen) if seen else None}
    cases = []
    for c in store.LocalWorkQueue(ws).all():
        if not any((s.get("key") or {}).get("rule") == rule_id for s in c.get("signals") or []):
            continue
        vp = store.case_dir(ws, c["case_id"]) / stages.VERDICT_FILE
        v = json.loads(vp.read_text(encoding="utf-8")) if vp.is_file() else None
        cases.append({"case_id": c["case_id"], "pool_id": c["pool_id"], "status": c["status"],
                      "verdict": (v or {}).get("level"),
                      "closed_as": (c.get("closed") or {}).get("as")})
    useful = [c["case_id"] for c in cases if c["verdict"] in USEFUL]
    nothing = [c["case_id"] for c in cases if c["closed_as"] == health.NOTHING]
    approvals = [e for e in ledger.read(ledger.workspace_events(ws))
                 if e.get("kind") == "rule-approved" and rule_id in
                 ((e.get("detail") or {}).get("rules") or [])]
    return {"rule_id": rule_id, "pools": pools, "cases": cases,
            "cases_with_a_verdict_to_act_on": useful, "cases_nothing_to_do": nothing,
            "approved_by_event": approvals[-1]["event_id"] if approvals else None}


# --------------------------------------------------------------------------- #
# Propose
# --------------------------------------------------------------------------- #


def sha(p: Path) -> str:
    return hashlib.sha256(Path(p).read_bytes()).hexdigest()


def propose(ws: Path, rule_id: str, *, by: str, measures: str, serves: Sequence[str],
            lib: Optional[lib_mod.Library] = None) -> dict[str, Any]:
    ws = Path(ws)
    lib = lib or lib_mod.load()
    if rule_id in lib.rules or rule_id in lib_mod.pack_rule_ids():
        raise PromoteError(f"{rule_id} is a rule pack rule already")
    rule, src = _approved_rule(ws, rule_id)
    fit = yaml.safe_load(facts.fitted_path(ws).read_text(encoding="utf-8"))
    fits = {pid: (p.get("rules") or {})[rule_id] for pid, p in (fit.get("pools") or {}).items()
            if rule_id in (p.get("rules") or {})}
    entry, lacks = entry_for(rule, fits, measures=measures, serves=serves, lib=lib)
    probs = check_entry(rule, entry, lacks, lib)
    if probs:
        raise PromoteError(f"{rule_id}: " + "; ".join(probs))
    doc = {"schema": SCHEMA, "rule_id": rule_id, "rule": rule, "library_entry": entry,
           "metrics_to_add": lacks,
           "not_yet": "Nothing runs this rule on another cluster until it moves into the "
                      "rule pack and the library: a code change."}
    text = ("# A cluster rule proposed for the generic library. It names no cluster.\n"
            + yaml.safe_dump(doc, sort_keys=False, allow_unicode=True))
    names = named_in_promotion(text, watched_names(ws))
    if names:
        raise PromoteError(f"{rule_id}: the rule or its entry names the watched cluster "
                           f"({', '.join(names)}); a generic rule names none")
    d = draft_dir(ws, rule_id)
    if _decided(ws, rule_id, "rule-promoted"):
        raise PromoteError(f"{rule_id} is promoted already")
    p = d / "promotion.yaml"
    if not p.is_file() or p.read_text(encoding="utf-8") != text:
        d.mkdir(parents=True, exist_ok=True)
        files.atomic_write_text(p, text)
    ev_doc = evidence(ws, rule_id)
    ev_doc["from"] = _rel(ws, src)
    ep = d / "evidence.json"
    etext = json.dumps(ev_doc, indent=1, sort_keys=True) + "\n"
    if not ep.is_file() or ep.read_text(encoding="utf-8") != etext:
        files.atomic_write_text(ep, etext)
    digest = sha(p)
    cid = scope.load_cluster(ws / "cluster.yaml").cluster_id
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        "rule-promotion-drafted", who=by, source="agent", cluster_id=cid,
        pool_id=ledger.CLUSTER, key=["promote", rule_id, digest],
        detail={"rule_id": rule_id, "draft": _rel(ws, p), "sha256": digest,
                "useful_cases": ev_doc["cases_with_a_verdict_to_act_on"],
                "nothing_to_do_cases": ev_doc["cases_nothing_to_do"]})])
    item = _ask(ws, rule_id, p, ev_doc, digest, cid=cid, by=by)
    return {"rule_id": rule_id, "draft": _rel(ws, p), "sha256": digest, "item": item,
            "evidence": ev_doc}


def _ask(ws: Path, rule_id: str, p: Path, ev: Mapping[str, Any], digest: str, *, cid: str,
         by: str) -> str:
    ref = _rel(ws, p.parent)
    for it in inbox.items(ws):
        if it.get("kind") == ITEM_KIND and list(it.get("refs") or []) == [ref] and \
                f"Draft sha256: `{digest}`" in Path(it["path"]).read_text(encoding="utf-8"):
            return str(it["item_id"])
    lines = [f"Promote the cluster rule `{rule_id}` to the generic library?", "",
             f"Draft sha256: `{digest}`", "", "## Evidence (this cluster; it stays here)", ""]
    for pid, row in ev["pools"].items():
        lines.append(f"- pool `{pid}`: judged on {row['days_judged']} stored day(s), fired on "
                     f"{len(row['fired_on'])}")
    lines.append(f"- findings with a verdict to act on: "
                 f"{', '.join(ev['cases_with_a_verdict_to_act_on']) or 'none'}")
    lines.append(f"- findings closed as nothing to do: "
                 f"{', '.join(ev['cases_nothing_to_do']) or 'none'}")
    if not ev["approved_by_event"]:
        lines.append("- no rule-approved event names it: it was placed in rules/approved/ by "
                     "hand")
    lines += ["", "## What would go to the repo", "", "```yaml",
              p.read_text(encoding="utf-8").rstrip(), "```", "",
              f"Approved, this file is written to `rules/generic/{PROMOTED}/{rule_id}.yaml` in "
              "the Ascender repo for you to commit. It runs nowhere else until it moves into "
              "the rule pack and the library, with its metrics checked against source: a "
              "code change. Its levels are this cluster's, not targets.", "",
              f"In chat instead: `ascender rules promotion approve {rule_id} --digest "
              f"{digest[:12]} --who <you>` (or `decline`)."]
    ipath, _new = inbox.write_item(
        ws, day=ledger.now_text()[:10], kind=ITEM_KIND, key=[rule_id, digest[:12]],
        title=f"Promote {rule_id} to the generic library?", body="\n".join(lines),
        choices=[{"choice": "approve", "means": "write it to rules/generic/promoted/ in the repo"},
                 {"choice": "decline", "means": "it stays a cluster rule"}],
        cluster_id=cid, pool_id=ledger.CLUSTER, refs=[ref], created_by=by)
    return ipath.stem


# --------------------------------------------------------------------------- #
# The owner's choice
# --------------------------------------------------------------------------- #


def _decided(ws: Path, rule_id: str, kind: str) -> Optional[dict[str, Any]]:
    for e in reversed(ledger.read(ledger.workspace_events(ws))):
        if e.get("kind") == kind and (e.get("detail") or {}).get("rule_id") == rule_id \
                and e.get("source") in ledger.HUMAN_SOURCES:
            return e
    return None


def decide(ws: Path, rule_id: str, choice: str, *, digest: str, who: str, source: str,
           note: Optional[str] = None, item: Optional[str] = None,
           generic_dir: Optional[Path] = None,
           environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    if choice not in ("approve", "decline"):
        raise PromoteError("the choice is approve or decline")
    if source not in ledger.HUMAN_SOURCES:
        raise PromoteError(f"{choice} a promotion: only the owner does this, in chat, the "
                           "inbox or the page")
    if source in ledger.LIVE_SOURCES:
        unattended.refuse_if_set(f"{choice} a rule promotion", environ)
    who = str(who or "").strip()
    if not who or who.lower() in ("tick", "agent", "ascender"):
        raise PromoteError("say who chose (a person)")
    ws = Path(ws)
    p = draft_dir(ws, rule_id) / "promotion.yaml"
    if not p.is_file():
        raise PromoteError(f"no promotion draft {_rel(ws, p)}")
    now, want = sha(p), str(digest or "").strip().lower()
    kind = "rule-promoted" if choice == "approve" else "rule-promotion-declined"
    done = _decided(ws, rule_id, kind)
    if done and str(done["detail"].get("sha256", "")).startswith(want) and len(want) >= 12:
        return {"state": "already", "rule_id": rule_id, "event": done["event_id"]}
    if len(want) < 12 or not now.startswith(want):
        raise PromoteError(f"{rule_id}'s promotion changed since it was asked (sha256 "
                           f"{now[:12]}..., the answer names {want or 'none'})")
    text = p.read_text(encoding="utf-8")
    names = named_in_promotion(text, watched_names(ws))
    if names:
        raise PromoteError(f"the promotion names the watched cluster ({', '.join(names)})")
    detail: dict[str, Any] = {"rule_id": rule_id, "draft": _rel(ws, p), "sha256": now,
                              "item": item, "note": note}
    if choice == "approve":
        doc = yaml.safe_load(text)
        probs = check_entry(doc["rule"], doc["library_entry"], doc.get("metrics_to_add") or {},
                            lib_mod.load())
        if probs:
            raise PromoteError(f"{rule_id}: " + "; ".join(probs))
        target = promoted_path(rule_id, generic_dir)
        if target.exists() and target.read_text(encoding="utf-8") != text:
            raise PromoteError(f"{target} is there and differs from the draft")
        if not target.exists():
            target.parent.mkdir(parents=True, exist_ok=True)
            files.atomic_write_text(target, text)
        detail["written"] = str(target)
    cid = scope.load_cluster(ws / "cluster.yaml").cluster_id
    args = dict(who=who, source=source, cluster_id=cid, pool_id=ledger.CLUSTER,
                key=[choice, rule_id, now], detail=detail)
    ev = (ledger.make("rule-promoted", **args) if choice == "approve"
          else ledger.make("rule-promotion-declined", **args))
    ledger.append(ledger.workspace_events(ws), [ev])
    return {"state": "promoted" if choice == "approve" else "declined", "rule_id": rule_id,
            "event": ev["event_id"], "written": detail.get("written")}


def answer(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any],
           environ: Optional[Mapping[str, str]] = None,
           generic_dir: Optional[Path] = None) -> str:
    refs = list(item.get("refs") or [])
    if len(refs) != 1 or not Path(refs[0]).name.startswith(DRAFT_PREFIX):
        raise PromoteError("the item names no promotion draft")
    rule_id = Path(refs[0]).name[len(DRAFT_PREFIX):]
    text = Path(str(item.get("path") or inbox.inbox_dir(ws) / f"{item['item_id']}.md")) \
        .read_text(encoding="utf-8")
    m = re.search(r"^Draft sha256: `([0-9a-f]{64})`$", text, re.MULTILINE)
    if not m:
        raise PromoteError(f"item {item['item_id']} names no draft sha256")
    res = decide(ws, rule_id, ans["choice"], digest=m.group(1), who=ans["who"],
                 source=ans.get("source") or "inbox", note=ans.get("note"), item=str(item["item_id"]),
                 generic_dir=generic_dir, environ=environ)
    return f"{rule_id}: {res['state']}"

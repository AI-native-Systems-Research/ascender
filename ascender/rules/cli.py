"""`ascender rules ...`: the Phase 8 rule commands. Every one is offline
except `tools install`, which downloads the pinned Prometheus once.

    ascender rules library                    check the library against the rule pack
    ascender rules pools [--day D]            namespaces, the pools EPPs report, server labels
    ascender rules onboard --pool P [--day D] [--window N]
    ascender rules adopt --pool P --draft FOLDER        what the draft would change, and its code
    ascender rules adopt approve --pool P --draft FOLDER --digest CODE --who W --quote "..."
    ascender rules baselines --pool P [--upto D] [--days N] [--from-replay FILE]
    ascender rules baselines-adopt --pool P [--draft FILE]
    ascender rules baselines-adopt approve --pool P [--draft FILE] --digest CODE --who W --quote Q
    ascender rules baselines-refresh [--pool P] [--dry-run] [--json]
    ascender rules early-refit [--pool P] [--dry-run] [--json]
    ascender rules replay --pool P --scratch DIR [--rules DIR] [--fitted FILE]
                          [--only IDS] [--days D1,D2] [--local]
    ascender rules health --pool P [--upto D] [--days N]
    ascender rules tools install|show
    ascender rules drafts                     each rule draft and where it stands
    ascender rules propose NAME --by WHO [--why TEXT] [--local]
    ascender rules approve|reject NAME --digest D --who W [--note N]   (the owner)
    ascender rules promote RULE_ID --by WHO --measures TEXT --serves GOAL[,GOAL]
    ascender rules promotion approve|decline RULE_ID --digest D --who W   (the owner)
    ascender rules sweep prepare --pool P --by WHO [--days N]
    ascender rules sweep finish RUN --by WHO
    ascender rules change draft --pool P --rule R (--off | --on | --level K=V ...)
                                --why TEXT --by WHO [--name N] [--local]
    ascender rules change approve|reject NAME --digest D --who W [--note N]   (the owner)
    ascender rules change list
    ascender rules note add --pool P --rule R --why TEXT --by WHO [--evidence PATH ...]
    ascender rules note list [--open]
    ascender rules note close ID --why TEXT --by WHO [--draft NAME]
    ascender rules change record --pool P --rule R --why TEXT --who W --before-file F
                                 [--at YYYY-MM-DD]                            (the owner)

Each writes drafts only (rules/drafts/, baselines/<pool>/drafts/) or into
the scratch folder it is given, except `approve`: the owner's choice, which
puts a replayed draft into rules/approved/ and rules/fitted.yaml (drafts.py),
`change approve`, the owner's change to one rule's fit for one pool, which
edits that one entry of rules/fitted.yaml (change.py), `adopt` with
`--digest`, the owner's yes to an onboarding draft, which puts the pool's
fit into rules/fitted.yaml (adopt.py), and `promotion
approve`, which writes the rule to the repo's rules/generic/promoted/ for
the owner to commit (promote.py).
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from detectors.core import cli_args


def _ws(args: argparse.Namespace) -> Path:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        raise SystemExit(2)
    return Path(os.path.expanduser(args.workspace))


def _library(args: argparse.Namespace) -> int:
    from ascender.rules import libcheck, library, promote
    lib = library.load()
    problems = libcheck.check(lib) + promote.check_promoted(lib)
    print(f"{len(lib.rules)} rules, {len(lib.metrics)} metrics in {lib.path}")
    for p in problems:
        print(f"  DISAGREES: {p}")
    nosrc = sorted(n for n, m in lib.metrics.items() if not m.source)
    print(f"  not found in the source checked: {', '.join(nosrc) or 'none'}")
    return 1 if problems else 0


def _pools(args: argparse.Namespace) -> int:
    from ascender.rules import discover
    from detectors.core import scope
    ws = _ws(args)
    day = args.day or (discover.stored_days(ws, need="replies/replies.jsonl") or [None])[-1]
    if day is None:
        print("no stored snapshot with saved replies")
        return 1
    from ascender import pool_state
    cluster = scope.load_cluster(ws / "cluster.yaml")
    doc = discover.pool_census(ws, cluster, day)
    declared = []
    for pid, st in pool_state.pool_states(ws, cluster).items():
        pool = cluster.pool(pid)
        days = discover.pool_days(ws, pool.namespace)
        declared.append(dict(st.as_dict(), namespace=pool.namespace,
                             stored_days=len(days), first_day=days[0] if days else None,
                             last_day=days[-1] if days else None))
    doc["declared"] = declared
    if args.json:
        print(json.dumps(doc, indent=1, sort_keys=True))
        return 0
    print("Declared pools (cluster.yaml) and their state:")
    for d in declared:
        stored = (f"{d['stored_days']} stored day(s) of raw data, {d['first_day']}.."
                  f"{d['last_day']}" if d["stored_days"] else "no stored day of raw data yet")
        print(f"  {d['pool_id']} ({d['namespace']}): {d['why']}; {stored}")
    print(f"Pools the EPPs report on {day} (from the saved replies):")
    for p in doc["pools"]:
        print(f"  {p['namespace']} / {p['inference_pool']}: {p['advice']}; active EPP "
              f"{p['active_epp'] or 'not named'}; servers {p['servers']}; label "
              f"{p['server_label']} ({p['server_label_how']})")
    for e in doc["epps_with_no_pool"]:
        print(f"  {e['namespace']} / {e['epp'] or '(no name)'}: {e['why']}")
    for pr in doc["problems"]:
        print(f"  could not read: {pr}")
    return 0


def _onboard(args: argparse.Namespace) -> int:
    from ascender.rules import onboard
    try:
        res = onboard.onboard(_ws(args), args.pool, day=args.day, window=args.window,
                              so_far=args.so_far)
    except onboard.OnboardError as exc:
        print(f"STOPPED: {exc}")
        return 1
    print(f"Draft written{'' if res.changed else ' (unchanged)'}: {res.folder}")
    print(f"  report: {res.report}")
    if res.diff:
        print(f"  differs from rules/fitted.yaml on {len(res.diff)} rule(s):")
        for rid, d in res.diff.items():
            print(f"    {rid}: {d}")
    else:
        print("  same state, levels and threshold source as rules/fitted.yaml for every rule")
    for x in res.needs_a_look:
        print(f"  needs a look: {x}")
    ws = _ws(args)
    draft = (res.folder.relative_to(ws).as_posix() if res.folder.is_relative_to(ws)
             else str(res.folder))
    print(f"  to put it in use: `ascender rules adopt --pool {args.pool} --draft {draft}` "
          "shows what would change and a short code; the owner's yes with that code writes it")
    return 0


def _nothing(pool: str, res: dict) -> str:
    if res["plan"]["kept"]:
        return (f"nothing to change for pool {pool}: each way the draft differs from "
                "rules/fitted.yaml is kept as it is (below)")
    return f"nothing to change: rules/fitted.yaml already has this fit for pool {pool}"


def _adopt(args: argparse.Namespace) -> int:
    import yaml

    from ascender import ledger, unattended
    from ascender.rules import adopt
    from detectors.core import facts, scope
    from ascender import owner_words
    ws = _ws(args)
    try:
        if not owner_words.is_yes(args):
            if args.digest is not None:
                print(owner_words.old_form("ascender rules adopt"))
                return 2
            if args.who or args.quote:
                print("STOPPED: --who and --quote go with `ascender rules adopt approve` (the "
                      "owner's yes)")
                return 2
            res = adopt.preview(ws, pool=args.pool, folder=args.draft)
            if not res["changed"]:
                print(_nothing(args.pool, res))
                for line in res["lines"]:
                    print(f"  {line}")
                return 0
            where = ("rules/fitted.yaml (it is not there yet; it will be made)"
                     if not res["fitted_exists"] else "rules/fitted.yaml")
            print(f"would put pool {args.pool}'s fit from {res['folder']} into {where}:")
            for line in res["lines"]:
                print(f"  {line}")
            if res["report"]:
                print(f"why each rule is on, off or blind: {res['report']}")
            print(f"short code: {res['code']}")
            print(f"nothing changes until the owner says yes (the agent "
                  f"passes {res['code']} with --digest; their reply need not hold it). Then:")
            print(f"  ascender rules adopt approve --pool {args.pool} --draft {res['folder']} "
                  "--digest "
                  f"{res['code']} --who <name> --quote \"<their words>\"")
            return 0
        if args.digest is None or args.who is None or args.quote is None:
            print("STOPPED: the owner's yes needs --digest (the short code), --who (their name) "
                  "and --quote (their words; they need not hold the code)")
            return 2
        res = adopt.approve(ws, pool=args.pool, folder=args.draft, digest=args.digest,
                            who=args.who, quote=args.quote)
        if not res["changed"]:
            print(_nothing(args.pool, res))
            for line in res["lines"]:
                print(f"  {line}")
            return 0
        print(f"rules/fitted.yaml written for pool {args.pool} from {res['folder']} "
              f"(event {res['event']})")
        for line in res["lines"]:
            print(f"  {line}")
        if res["backup"]:
            print(f"the old file is kept as {res['backup']}")
        print(owner_words.WARNING)
        return 0
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (adopt.AdoptError, ledger.EventError, facts.FactsError, scope.ScopeError,
            yaml.YAMLError, OSError) as exc:
        print(f"STOPPED: {exc}")
        return 1


def _baselines_adopt(args: argparse.Namespace) -> int:
    from ascender.rules import baselines_update
    args.workspace = str(_ws(args))
    return baselines_update.adopt_cmd(args)


def _early_refit(args: argparse.Namespace) -> int:
    from ascender.rules import early_refit
    args.workspace = str(_ws(args))
    return early_refit.run_cmd(args)


def _baselines_refresh(args: argparse.Namespace) -> int:
    from ascender.rules import baselines_update
    args.workspace = str(_ws(args))
    return baselines_update.refresh_cmd(args)


def _baselines(args: argparse.Namespace) -> int:
    from ascender.rules import baselines
    try:
        doc = baselines.learn(_ws(args), args.pool, upto=args.upto, window=args.days,
                              replay_file=Path(args.from_replay) if args.from_replay else None,
                              so_far=args.so_far)
    except baselines.BaselineError as exc:
        print(f"STOPPED: {exc}")
        return 1
    print("\n".join(baselines.lines(doc)))
    for k, v in doc["paths"].items():
        print(f"  draft {k}: {v}")
    return 0


def _cost_draft(args: argparse.Namespace) -> int:
    from ascender.rules import costdraft
    try:
        doc = costdraft.draft(_ws(args), args.pool, day=args.day, so_far=args.so_far)
    except costdraft.CostDraftError as exc:
        print(f"STOPPED: {exc}")
        return 1
    print(f"Draft cost model (not in use): {doc['path']}")
    for x in doc["inferred"]:
        print(f"  worked out: {x}")
    for x in doc["owner"]:
        print(f"  you supply: {x}")
    return 0


def _replay(args: argparse.Namespace) -> int:
    from ascender.rules import promlocal, replay
    ws = _ws(args)
    only = [x for x in (args.only or "").split(",") if x]
    days = [x for x in (args.days or "").split(",") if x] or None
    try:
        if args.local:
            res = promlocal.replay_local(ws, args.pool, scratch=Path(args.scratch),
                                         rules=Path(args.rules) if args.rules else None,
                                         fitted=Path(args.fitted) if args.fitted else None,
                                         only=only, days=days, say=print)
            print("\n".join(promlocal.lines(res)))
        else:
            res = replay.replay(ws, args.pool, scratch=Path(args.scratch),
                                rules=Path(args.rules) if args.rules else None,
                                fitted=Path(args.fitted) if args.fitted else None,
                                only=only, days=days, say=print)
            print("\n".join(replay.lines(res)))
    except (replay.ReplayError, promlocal.ToolError) as exc:
        print(f"STOPPED: {exc}")
        return 1
    return 0


def _health(args: argparse.Namespace) -> int:
    from ascender.rules import health
    doc = health.check(_ws(args), args.pool, upto=args.upto, window=args.days)
    print("\n".join(health.lines(doc)))
    print(f"  written: {doc['path']}")
    return 0


def _tools(args: argparse.Namespace) -> int:
    from ascender import unattended
    from ascender.rules import promlocal
    if args.action == "show":
        have = promlocal.installed()
        print(f"prometheus {promlocal.VERSION} in {promlocal.tools_dir()}: "
              + (", ".join(str(p) for p in have.values()) if have else "not installed"))
        return 0
    try:
        unattended.refuse_if_set("downloading prometheus and promtool")
        have = promlocal.install(say=print)
    except (unattended.Refused, promlocal.ToolError) as exc:
        print(f"STOPPED: {exc}")
        return 1
    print("installed: " + ", ".join(str(p) for p in have.values()))
    return 0


def _drafts(args: argparse.Namespace) -> int:
    from ascender import inbox, ledger, unattended
    from ascender.rules import drafts, promlocal, replay
    from detectors.core import facts
    ws = _ws(args)
    try:
        if args.rules_command == "drafts":
            rows = drafts.status(ws)
            for r in rows:
                print(f"{r['name']}: {r['state']} ({r['folder']}, sha256 {r['sha256'][:12]})")
            if not rows:
                print("no rule draft (rules/drafts/rule-<name>/)")
            return 0
        if args.rules_command == "propose":
            res = drafts.propose(ws, args.name, by=args.by, why=args.why, local=args.local,
                                 say=print)
            for pid, r in res["replays"].items():
                print(f"{pid}: replayed on {len(r['days'])} stored day(s)"
                      + ("" if r["complete"] else "; NOT COMPLETE: " + "; ".join(r["gaps"])))
                for rid in res["rules"]:
                    fired, _d = drafts._fired(r, rid)
                    print(f"  {rid}: fired on {len(fired)} day(s)")
            if res.get("approval"):
                # Approved by Ascender under the standing rule (findings guide
                # design, owner 2026-11-25): no item was written.
                a = res["approval"]
                print(f"approved by Ascender under the standing rule (event {a['event']}, "
                      f"the rule's event {a['rule_event']}; sha256 {res['sha256'][:12]}): "
                      f"{res.get('standing_rule')}")
            else:
                print(f"the owner's item: {res['item']} (sha256 {res['sha256'][:12]})")
            return 0
        res = drafts.decide(ws, args.name, args.rules_command, digest=args.digest,
                            who=args.who, source="chat", note=args.note)
        print(f"rule-{res['name']}: {res['state']}")
        return 0
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (drafts.DraftError, inbox.InboxError, ledger.EventError, replay.ReplayError,
            promlocal.ToolError, facts.FactsError) as exc:
        print(f"STOPPED: {exc}")
        return 1


def _promote(args: argparse.Namespace) -> int:
    from ascender import inbox, ledger, unattended
    from ascender.rules import library, promote
    from detectors.core import facts
    ws = _ws(args)
    try:
        if args.rules_command == "promote":
            serves = [s.strip() for s in args.serves.split(",") if s.strip()]
            res = promote.propose(ws, args.rule_id, by=args.by, measures=args.measures,
                                  serves=serves)
            ev = res["evidence"]
            for pid, row in ev["pools"].items():
                print(f"{pid}: judged on {row['days_judged']} stored day(s), fired on "
                      f"{len(row['fired_on'])}")
            print(f"findings with a verdict to act on: "
                  f"{', '.join(ev['cases_with_a_verdict_to_act_on']) or 'none'}")
            print(f"draft: {res['draft']}; the owner's item: {res['item']} "
                  f"(sha256 {res['sha256'][:12]})")
            return 0
        res = promote.decide(ws, args.rule_id, args.choice, digest=args.digest, who=args.who,
                             source="chat", note=args.note)
        print(f"{res['rule_id']}: {res['state']}"
              + (f"; written to {res['written']} for you to commit" if res.get("written")
                 else ""))
        return 0
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (promote.PromoteError, library.LibraryError, inbox.InboxError, ledger.EventError,
            facts.FactsError) as exc:
        print(f"STOPPED: {exc}")
        return 1


def _sweep(args: argparse.Namespace) -> int:
    from ascender import ledger
    from ascender.rules import sweep
    from detectors.core import facts, scope
    ws = _ws(args)
    if (args.action == "prepare") != bool(args.pool) or (args.action == "finish") != bool(args.run):
        print("prepare takes --pool; finish takes the run folder")
        return 2
    try:
        if args.action == "prepare":
            res = sweep.prepare(ws, args.pool, by=args.by, days=args.days)
            m = res["material"]
            print(f"quiet days (no rule fired): {', '.join(m['quiet_days']) or 'none'}")
            if m["days_not_judged"]:
                print(f"not judged (no verdicts): {', '.join(m['days_not_judged'])}")
            print(f"metrics no rule reads: {len(m['metrics_no_rule_reads'])}")
            print(f"open rule notes for this pool: {len(m['rule_notes'])}")
            print(f"material: {res['run']}/material.md")
            print(f"when done: ascender rules sweep finish {res['run']} --by {args.by}")
            return 0
        doc = sweep.finish(ws, args.run, by=args.by)
        print(f"rule drafts: {', '.join(doc['rule_drafts']) or 'none'}; draft facts: "
              f"{', '.join(doc['draft_facts']) or 'none'}")
        print(f"change drafts: {', '.join(doc.get('change_drafts') or []) or 'none'}; notes "
              f"closed: {len(doc.get('notes_closed') or [])}; notes added: "
              f"{len(doc.get('notes_added') or [])}")
        for p in doc["problems"]:
            print(f"  TO FIX: {p}")
        for p in doc["not_allowed"]:
            print(f"  NOT ALLOWED: {p}")
        print("ok: drafts only" if doc["ok"] else "NOT OK: the owner must look")
        return 0 if doc["ok"] else 1
    except (sweep.SweepError, ledger.EventError, facts.FactsError, scope.ScopeError) as exc:
        print(f"STOPPED: {exc}")
        return 1


def _change(args: argparse.Namespace) -> int:
    from ascender import inbox, ledger, unattended
    from ascender.rules import change, drafts, promlocal, replay
    from detectors.core import facts, scope
    ws = _ws(args)
    try:
        if args.action == "list":
            rows = change.status(ws)
            for r in rows:
                if "sha256" not in r:
                    print(f"{r['name']}: {r['state']} ({r['folder']})")
                    continue
                print(f"{r['name']}: {r['state']}; {r['rule']} for {r['pool']}: {r['from']} "
                      f"-> {r['to']} ({r['folder']}, sha256 {r['sha256'][:12]})")
            if not rows:
                print("no change draft (rules/drafts/change-<name>/)")
            return 0
        if args.action == "draft":
            turn = "off" if args.off else "on" if args.on else None
            res = change.draft(ws, pool=args.pool, rule=args.rule, why=args.why, by=args.by,
                               turn=turn, levels=args.level or [], name=args.name,
                               local=args.local, say=print)
            print(f"change-{res['name']} ({res['folder']}, sha256 {res['sha256'][:12]})")
            print(f"  {res['rule']} for {res['pool']}")
            print(f"  now:   {change.fit_words(res['from'])}")
            print(f"  after: {change.fit_words(res['to'])}")
            for line in res["words"]:
                print(f"  {line}")
            print(f"the owner's item: {res['item']}")
            print(f"to approve: ascender rules change approve {res['name']} --digest "
                  f"{res['sha256'][:12]} --who <you>")
            return 0
        if args.action == "record":
            res = change.record(ws, pool=args.pool, rule=args.rule, why=args.why, who=args.who,
                                before_file=Path(args.before_file), at=args.at,
                                source="chat")
            print(f"{res['state']}: event {res['event']}; {args.rule} for {args.pool}: "
                  f"{change.fit_words(res['from'])} -> {change.fit_words(res['to'])}")
            return 0
        res = change.decide(ws, args.name, args.action, digest=args.digest, who=args.who,
                            source="chat", note=args.note)
        print(f"change-{res['name']}: {res['state']} (event {res['event']})")
        return 0
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (drafts.DraftError, inbox.InboxError, ledger.EventError, replay.ReplayError,
            promlocal.ToolError, facts.FactsError, scope.ScopeError) as exc:
        print(f"STOPPED: {exc}")
        return 1


def _note(args: argparse.Namespace) -> int:
    from ascender import ledger
    from ascender.rules import notes
    from detectors.core import facts, scope
    ws = _ws(args)
    try:
        if args.action == "add":
            res = notes.add(ws, pool=args.pool, rule=args.rule, why=args.why, by=args.by,
                            evidence=args.evidence or [])
            print(f"{'note added' if res['state'] == 'added' else 'already noted'}: "
                  f"{res['id']} ({res['path']})")
            return 0
        if args.action == "close":
            if not args.id:
                print("close takes the note's ID")
                return 2
            res = notes.close(ws, args.id, why=args.why, by=args.by, draft=args.draft)
            print(f"{'closed' if res['state'] == 'closed' else 'already closed'}: {res['id']}"
                  + (f" (draft {res['draft']})" if res.get("draft") else ""))
            return 0
        rows = notes.all_notes(ws, state="open" if args.open else None)
        for n in rows:
            print(f"{n['id']}: {n['state']}; {n['rule']} for {n['pool']} (by {n['by']}, "
                  f"{str(n['when'])[:10]})")
        for p in notes.problems(ws):
            print(f"  does not read: {p}")
        if not rows:
            print("no open rule note" if args.open else "no rule note (rules/notes/)")
        return 0
    except (notes.NoteError, ledger.EventError, facts.FactsError, scope.ScopeError) as exc:
        print(f"STOPPED: {exc}")
        return 1


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("rules", help="Phase 8: the rule library, onboarding, baselines, "
                                     "replay and rule health (offline; drafts only)")
    sub = p.add_subparsers(dest="rules_command", required=True)
    from ascender import owner_words

    def ws(q: argparse.ArgumentParser) -> argparse.ArgumentParser:
        q.add_argument("--workspace", default=None)
        return q

    q = sub.add_parser("library", help="check the generic library against the rule pack")
    q.set_defaults(func=_library)
    q = ws(sub.add_parser("pools", help="the pools the EPPs report, from one day's replies"))
    q.add_argument("--day", default=None)
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=_pools)
    q = ws(sub.add_parser("onboard", help="fit every rule for one pool; writes a draft"))
    q.add_argument("--pool", required=True)
    q.add_argument("--day", default=None, help="the newest stored day to read (default: newest)")
    q.add_argument("--window", type=cli_args.at_least(1), default=7, help="how many stored days to read")
    q.add_argument("--so-far", action="store_true",
                   help="fit from today's data so far (`ascender record so-far`), not a "
                        "stored day")
    q.set_defaults(func=_onboard)
    q = ws(sub.add_parser("adopt", help="put a pool's onboarding draft into rules/fitted.yaml "
                                        "on the owner's yes (`adopt approve`; without "
                                        "approve: what would change, and its short code)"))
    owner_words.add_approve(q)
    q.add_argument("--pool", required=True)
    q.add_argument("--draft", required=True, metavar="FOLDER",
                   help="the draft folder, such as rules/drafts/onboard-<pool>-<day>")
    q.add_argument("--digest", default=None, help="the short code (12 characters)")
    q.add_argument("--who", default=None, help="the owner's name")
    q.add_argument("--quote", default=None, help="the owner's reply, word for word (it need "
                                                 "not hold the short code)")
    q.set_defaults(func=_adopt)
    q = ws(sub.add_parser("baselines", help="learn baselines from stored days; writes a draft"))
    q.add_argument("--pool", required=True)
    q.add_argument("--upto", default=None)
    q.add_argument("--days", type=cli_args.at_least(1), default=None, help="only the newest N stored days")
    q.add_argument("--from-replay", default=None, help="also read a replay.json's values")
    q.add_argument("--so-far", action="store_true",
                   help="from the rules' verdict on today's data so far (`ascender record "
                        "so-far`)")
    q.set_defaults(func=_baselines)
    q = ws(sub.add_parser("baselines-adopt", help="put a pool's drafted baselines in use on "
                                                  "the owner's yes (`baselines-adopt "
                                                  "approve`; without approve: what would "
                                                  "change, and its short code)"))
    owner_words.add_approve(q)
    q.add_argument("--pool", required=True)
    q.add_argument("--draft", default=None, metavar="FILE",
                   help="default baselines/<pool>/drafts/rule-pack.yaml")
    q.add_argument("--digest", default=None, help="the short code (12 characters)")
    q.add_argument("--who", default=None, help="the owner's name")
    q.add_argument("--quote", default=None, help="the owner's reply, word for word (it need "
                                                 "not hold the short code)")
    q.set_defaults(func=_baselines_adopt)
    q = ws(sub.add_parser("early-refit", help="offer a refit in the inbox for a pool fitted "
                                              "from little data, once full days are stored"))
    q.add_argument("--pool", default=None)
    q.add_argument("--dry-run", action="store_true")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=_early_refit)
    q = ws(sub.add_parser("baselines-refresh", help="redraft each pool's early baselines; "
                                                    "put them in use under the standing rule "
                                                    "or ask in the inbox"))
    q.add_argument("--pool", default=None)
    q.add_argument("--dry-run", action="store_true")
    q.add_argument("--json", action="store_true")
    q.set_defaults(func=_baselines_refresh)
    q = ws(sub.add_parser("cost-draft", help="draft one pool's cost model: what stored data "
                                             "gives, and what you supply"))
    q.add_argument("--pool", required=True)
    q.add_argument("--day", default=None, help="the stored day to read (default: newest)")
    q.add_argument("--so-far", action="store_true",
                   help="from today's data so far (`ascender record so-far`)")
    q.set_defaults(func=_cost_draft)
    q = ws(sub.add_parser("replay", help="replay a changed or new rule on the stored days"))
    q.add_argument("--pool", required=True)
    q.add_argument("--scratch", required=True, help="an empty folder for the replay's state")
    q.add_argument("--rules", default=None, help="a folder of draft rule files")
    q.add_argument("--fitted", default=None, help="a draft fitted.yaml for the pool")
    q.add_argument("--only", default=None, help="comma-separated rule IDs to report")
    q.add_argument("--days", default=None, help="comma-separated days (default: every stored day)")
    q.add_argument("--local", action="store_true",
                   help="through a local Prometheus loaded with the stored raw data")
    q.set_defaults(func=_replay)
    q = ws(sub.add_parser("health", help="rules that always fire, never fire, or lead to "
                                         "nothing to do"))
    q.add_argument("--pool", required=True)
    q.add_argument("--upto", default=None)
    q.add_argument("--days", type=cli_args.at_least(1), default=None)
    q.set_defaults(func=_health)
    q = sub.add_parser("tools", help="the pinned prometheus and promtool")
    q.add_argument("action", choices=["install", "show"])
    q.set_defaults(func=_tools)
    q = ws(sub.add_parser("drafts", help="each rule draft and where it stands"))
    q.set_defaults(func=_drafts)
    q = ws(sub.add_parser("propose", help="check a rule draft, replay it on every stored day, "
                                          "and ask the owner (under the standing rule, a "
                                          "clean replay is approved by Ascender)"))
    q.add_argument("name", help="the draft in rules/drafts/rule-<name>/")
    q.add_argument("--by", required=True, help="who drafted it")
    q.add_argument("--why", default=None)
    q.add_argument("--local", action="store_true",
                   help="replay unsaved questions through the local Prometheus")
    q.set_defaults(func=_drafts)
    for name in ("approve", "reject"):
        q = ws(sub.add_parser(name, help=f"the owner's {name} of a rule draft (chat)"))
        q.add_argument("name")
        q.add_argument("--digest", required=True, help="the draft's sha256 (12+ characters)")
        q.add_argument("--who", required=True)
        q.add_argument("--note", default=None)
        q.set_defaults(func=_drafts)
    q = ws(sub.add_parser("promote", help="propose an approved cluster rule for the generic "
                                          "library; asks the owner"))
    q.add_argument("rule_id")
    q.add_argument("--by", required=True, help="who proposes it")
    q.add_argument("--measures", required=True, help="what it measures, in plain words")
    q.add_argument("--serves", required=True,
                   help="comma-separated: reliability, latency, cost, throughput, telemetry")
    q.set_defaults(func=_promote)
    q = ws(sub.add_parser("promotion", help="the owner's approve or decline of a promotion "
                                            "(chat)"))
    q.add_argument("choice", choices=["approve", "decline"])
    q.add_argument("rule_id")
    q.add_argument("--digest", required=True, help="the draft's sha256 (12+ characters)")
    q.add_argument("--who", required=True)
    q.add_argument("--note", default=None)
    q.set_defaults(func=_promote)
    q = ws(sub.add_parser("sweep", help="the open-ended sweep: material for an agent, then a "
                                        "check that it wrote drafts only"))
    q.add_argument("action", choices=["prepare", "finish"])
    q.add_argument("run", nargs="?", default=None, help="finish: the prepared run folder")
    q.add_argument("--pool", default=None)
    q.add_argument("--by", required=True, help="who runs the sweep (the agent)")
    q.add_argument("--days", type=cli_args.at_least(1), default=7, help="prepare: the newest N stored days")
    q.set_defaults(func=_sweep)
    q = sub.add_parser("change", help="the owner changes one rule's fit for one pool: on, "
                                      "off, or its alert levels")
    csub = q.add_subparsers(dest="action", required=True)
    c = ws(csub.add_parser("draft", help="draft the change, try it on every stored day, and "
                                         "ask the owner"))
    c.add_argument("--pool", required=True)
    c.add_argument("--rule", required=True, help="the rule ID")
    how = c.add_mutually_exclusive_group()
    how.add_argument("--off", action="store_true", help="turn the rule off for the pool")
    how.add_argument("--on", action="store_true", help="turn the rule on for the pool")
    c.add_argument("--level", action="extend", nargs="+", metavar="KEY=VALUE",
                   help="set an alert level, such as warn_above=5 (none takes it away)")
    c.add_argument("--why", required=True, help="the owner's reason")
    c.add_argument("--by", required=True, help="who drafts it")
    c.add_argument("--name", default=None, help="the draft's name (default: rule-pool-day)")
    c.add_argument("--local", action="store_true",
                   help="replay unsaved questions through the local Prometheus")
    c.set_defaults(func=_change)
    for name in ("approve", "reject"):
        c = ws(csub.add_parser(name, help=f"the owner's {name} of a change draft (chat)"))
        c.add_argument("name", help="the draft in rules/drafts/change-<name>/")
        c.add_argument("--digest", required=True, help="the draft's sha256 (12+ characters)")
        c.add_argument("--who", required=True)
        c.add_argument("--note", default=None)
        c.set_defaults(func=_change)
    c = ws(csub.add_parser("list", help="each change draft and where it stands"))
    c.set_defaults(func=_change)
    c = ws(csub.add_parser("record", help="record a change the owner already made by hand "
                                          "(changes no file)"))
    c.add_argument("--pool", required=True)
    c.add_argument("--rule", required=True)
    c.add_argument("--why", required=True)
    c.add_argument("--who", required=True, help="the owner")
    c.add_argument("--before-file", required=True,
                   help="a copy of rules/fitted.yaml from before the edit (a path in the "
                        "workspace, or any path)")
    c.add_argument("--at", default=None, help="the day the change was made (YYYY-MM-DD)")
    c.set_defaults(func=_change)
    q = sub.add_parser("note", help="leave a note that a rule looks wrong (any session); the "
                                    "sweep reads the open ones")
    nsub = q.add_subparsers(dest="action", required=True)
    c = ws(nsub.add_parser("add", help="note that a rule looks wrong for a pool (changes "
                                       "nothing else)"))
    c.add_argument("--pool", required=True)
    c.add_argument("--rule", required=True, help="the rule ID")
    c.add_argument("--why", required=True, help="what looks wrong, in plain words")
    c.add_argument("--by", required=True, help="who writes the note")
    c.add_argument("--evidence", action="extend", nargs="+", metavar="PATH",
                   help="files or folders that show it")
    c.set_defaults(func=_note)
    c = ws(nsub.add_parser("list", help="the rule notes"))
    c.add_argument("--open", action="store_true", help="only the open ones")
    c.set_defaults(func=_note)
    c = ws(nsub.add_parser("close", help="close a note with a reason"))
    c.add_argument("id", nargs="?", default=None)
    c.add_argument("--why", required=True)
    c.add_argument("--by", required=True)
    c.add_argument("--draft", default=None,
                   help="the draft it became (change-<name> or rule-<name>, without the prefix)")
    c.set_defaults(func=_note)

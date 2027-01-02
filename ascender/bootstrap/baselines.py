"""`ascender bootstrap baselines`: each pool's first baselines file, "none
yet", written on the owner's yes (setup step E).

    ascender bootstrap baselines --workspace W
    ascender bootstrap baselines approve --workspace W --digest CODE --who NAME --quote "..."

A pool is watched (ascender/pool_state.py) only when its fit, its
baselines file and its cost model are all there. Until then no detector
runs for it. A new pool has no baselines yet: they are learned from its
verdicts (`ascender rules baselines`; early under 7 days), and there are no
verdicts while no detector runs. So setup writes the file that says "none
yet": `schema: baselines/1`, the pool, and `rules: {}`
(detectors/core/facts.py `load_baselines`). A rule with no baseline is
shown as none, never 0.

The first form changes nothing: it shows each pool's file and one short
code, the first 12 characters of a sha256 over the files to write. The
second form, the owner's yes, writes them, each only when it is not there yet. A file that
is there is never replaced: one that loads is left as it is, and one that
does not load is named, for the owner to fix by hand. The old yes,
`--write` on the first form, writes nothing: it names the second form.

Refused unattended and for anyone but a person. Writes one
`bootstrap-baselines-written` event with who and their words.

Nothing here reads the cluster or Prometheus.
"""
from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Optional

import yaml

from ascender import ledger, owner_files, unattended
from ascender.bootstrap import files as bfiles
from detectors.core import facts, scope

WRITTEN = "bootstrap-baselines-written"
CODE_LEN = 12


class BaselinesError(ValueError):
    pass


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def text_for(pool_id: str) -> str:
    """The file that says the pool has no baselines yet."""
    body = yaml.safe_dump({"schema": facts.BASELINES_SCHEMA, "pool": pool_id, "rules": {}},
                          sort_keys=False)
    return (f"# Pool {pool_id} has no baselines yet. `ascender rules baselines --pool {pool_id}`\n"
            "# drafts them from the first stored day (or `--so-far`, from today's data so\n"
            f"# far), and `ascender rules baselines-adopt --pool {pool_id}` puts them in use.\n"
            "# Under 7 days they are early, and are redrafted as days come in.\n" + body)


def plan(ws: Path) -> dict[str, Any]:
    """What `write` would do. `todo`: {pool: text} for each pool with no
    file yet. `there`: pools whose file loads. `broken`: {pool: why} for a
    file that is there and does not load."""
    ws = Path(ws)
    try:
        cluster = scope.load_cluster(ws / "cluster.yaml")
    except scope.ScopeError as exc:
        raise BaselinesError(f"cluster.yaml first ({exc}); nothing was written") from None
    except ValueError:                         # not UTF-8
        raise BaselinesError("cluster.yaml first (it is not UTF-8 text); nothing was "
                             "written") from None
    todo: dict[str, str] = {}
    there: list[str] = []
    broken: dict[str, str] = {}
    for pid in cluster.pool_ids():
        path = facts.baselines_path(ws, pid)
        if path.is_file():
            try:
                facts.load_baselines(ws, pid)
                there.append(pid)
            except facts.FactsError as exc:
                broken[pid] = " ".join(str(exc).split())
        elif path.exists() or path.is_symlink():
            broken[pid] = f"{path} is there, but it is not a file"
        else:
            text = text_for(pid)
            facts.baselines_from_dict(yaml.safe_load(text), pid)   # it must load as written
            todo[pid] = text
    sha = _sha(json.dumps({pid: _sha(t.encode("utf-8")) for pid, t in todo.items()},
                          sort_keys=True).encode("utf-8"))
    return {"cluster_id": cluster.cluster_id, "todo": todo, "there": there, "broken": broken,
            "sha256": sha, "code": sha[:CODE_LEN]}


def write(ws: Path, *, digest: Optional[str] = None, who: str = "", quote: str = "",
          environ: Optional[Mapping[str, str]] = None,
          at: Optional[str] = None, bundle: Optional[Mapping[str, Any]] = None
          ) -> dict[str, Any]:
    """The owner's yes: write each pool's "none yet" file not there yet.
    The fast path passes `bundle` (its own yes covers the write, and this
    part's sha256 is checked against it)."""
    from ascender import cluster_change
    unattended.refuse_if_set("writing the baselines files", environ)
    try:
        who = cluster_change._person(who, "writing the baselines files")
    except cluster_change.ClusterChangeError as exc:
        raise BaselinesError(str(exc)) from None
    ws = Path(ws)
    p = plan(ws)
    if not p["todo"]:
        return {"state": "already", "written": [], "plan": p}
    has_code = None
    if bundle is not None:
        from ascender.bootstrap import fastscope
        part = fastscope.part_of(bundle, "baselines")
        files = dict(part.get("files") or {})
        for pid, text in p["todo"].items():
            # A run that stopped part way leaves the rest still to write:
            # progress, not a change, when each remaining file is the
            # approved one.
            if files.get(pid) != _sha(text.encode("utf-8")):
                raise BaselinesError("the baselines part changed since the owner's yes; "
                                     "nothing was written. Draft again, and show the owner "
                                     "the new code")
    else:
        want = str(digest or "").strip().lower()
        if len(want) < CODE_LEN or not p["sha256"].startswith(want):
            raise BaselinesError(f"the short code of what would be written is {p['code']}, the "
                                 f"answer names {want or 'none'}; nothing was written. Show the "
                                 "owner the files now (`ascender bootstrap baselines`)")
        from ascender import owner_words
        has_code = owner_words.check(p["code"], quote, BaselinesError)
    written, left = [], []
    for pid, text in p["todo"].items():
        (written if bfiles._create(facts.baselines_path(ws, pid), text.encode("utf-8"))
         else left).append(pid)
    if not written:
        return {"state": "already", "written": [], "plan": p}
    at = at or ledger.now_text()
    detail = {"sha256": p["sha256"], "short_code": p["code"],
              "quote": str(quote), "written": written, "left_alone": left,
              "files": {pid: str(facts.baselines_path(ws, pid).relative_to(ws))
                        for pid in written},
              owner_files.KEY: [owner_files.stamp(ws, facts.baselines_path(ws, pid), None,
                                                  p["todo"][pid].encode("utf-8"))
                                for pid in written]}
    if bundle is not None:
        detail["source"] = f"fast path {str(bundle.get('code'))[:CODE_LEN]}"
        detail["bundle_sha256"] = next(
            (x.get("sha256") for x in bundle.get("parts") or []
             if x.get("name") == "baselines"), None)
    else:
        detail["reply_has_code"] = has_code
    ev = ledger.make(WRITTEN, who=who, source="chat", cluster_id=p["cluster_id"],
                     pool_id=ledger.CLUSTER, at=at, detail=detail)
    ledger.append(ledger.workspace_events(ws), [ev])
    return {"state": "written", "written": written, "left": left, "plan": p,
            "event": ev["event_id"]}


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def _broken_lines(broken: Mapping[str, str]) -> list[str]:
    return [f"  {pid}: {why}. Fix it by hand; this command never replaces a file that is "
            "there" for pid, why in broken.items()]


def run(args: Any) -> int:
    ws = bfiles._workspace(args)
    if ws is None:
        return 2
    from ascender import owner_words
    approve = owner_words.is_yes(args)
    if args.write and not approve:
        print(owner_words.old_form("ascender bootstrap baselines"))
        return 2
    yes = (args.digest, args.who, args.quote)
    if not approve and any(x is not None for x in yes):
        print("STOPPED: --digest, --who and --quote go with `ascender bootstrap baselines "
              "approve` (the owner's yes)")
        return 2
    if approve and any(x is None for x in yes):
        print("STOPPED: the owner's yes needs --digest (the short code), --who (their name) "
              "and --quote (their words; they need not hold the code)")
        return 2
    try:
        if approve:
            res = write(ws, digest=args.digest, who=args.who, quote=args.quote)
            if res["state"] == "already":
                print("nothing was written" if res["plan"]["broken"] else
                      "each pool has its baselines file already; nothing was written")
            else:
                print(f"written: the baselines file (none yet) for {', '.join(res['written'])} "
                      f"(event {res['event']})")
                print(owner_words.WARNING)
            if res["plan"]["broken"]:
                print("not written, since a file is there that does not load:")
                for line in _broken_lines(res["plan"]["broken"]):
                    print(line)
                return 1
            return 0
        p = plan(ws)
        if p["there"]:
            print(f"has its baselines file already: {', '.join(p['there'])}")
        if p["broken"]:
            print("a file is there that does not load:")
            for line in _broken_lines(p["broken"]):
                print(line)
        if not p["todo"]:
            print("nothing to write")
            return 1 if p["broken"] else 0
        print("A pool is watched only when its fit, its baselines file and its cost model are "
              "there. A new pool has no baselines yet, so this file says so. Rules with no "
              "baseline show none, never 0.")
        for pid, text in p["todo"].items():
            print()
            print(f"--- {facts.baselines_path(ws, pid).relative_to(ws)}")
            print(text, end="")
        print()
        print(f"short code: {p['code']}")
        print(f"nothing is written until the owner says yes (the agent "
              f"passes {p['code']} with --digest; their reply need not hold it). Then:")
        print(f"  ascender bootstrap baselines approve {bfiles.ws_arg(ws)} --digest {p['code']} "
              "--who <name> "
              "--quote \"<their words>\"")
        return 0
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (BaselinesError, facts.FactsError, ledger.EventError, OSError) as exc:
        print(f"STOPPED: {exc}")
        return 1


def add_parser(sub: Any) -> None:
    from ascender import owner_words
    c = sub.add_parser("baselines", help="setup step E: each pool's first baselines file "
                                         "(none yet), written on the owner's yes")
    c.add_argument("--workspace", default=None,
                   help="the workspace folder (default: $ASCENDER_WORKSPACE)")
    owner_words.add_approve(c)
    c.add_argument("--write", action="store_true",
                   help="the old form of the yes: it writes nothing and names `ascender "
                        "bootstrap baselines approve`")
    c.add_argument("--digest", default=None, help="the short code (12+ characters)")
    c.add_argument("--who", default=None, help="the owner's name")
    c.add_argument("--quote", default=None, help="the owner's reply, word for word (it need "
                                                 "not hold the short code)")
    c.set_defaults(func=run)

"""`ascender bootstrap fast start | draft | approve`: setup's fast path,
draft-and-approve (owner, 2026-12-15).

    ascender bootstrap fast start --workspace W --host claude-code|codex|other
                                   [--context C] [--cluster-id ID]
                                   [--token-file PATH]
                                   [--namespace NS ...] [--from-deployments]
                                   [--digest CODE --who NAME --quote "..."]
    ascender bootstrap fast draft --workspace W --by WHO [--pick NS/NAME ...]
                                  [--all] [--drop P ...] [--split P ...]
                                  [--overlap SET=merge|keep|drop:NAME ...
                                   [--who NAME --quote "..."]]
                                  [--rule-off P:X ...] [--set KEY=VALUE --pool P]
                                  [--clone NAME=PATH ...] [--leave goals|cost]
                                  [--recapture]
    ascender bootstrap fast approve --workspace W --digest CODE --who NAME --quote "..."
    ascender bootstrap fast capture --workspace W [--pause S]

The interview path (skills/ascender-bootstrap/SKILL.md) asks about ten
yeses and six goal questions per pool. The fast path sits beside it: the
owner who does not know those answers yet starts watching now and fixes
things later. Two yeses only:

- **Yes 1 (`start`)** covers every read-only read, listed in full. Without
  `--digest` it is the preview: it reads the local kubeconfig file only
  (never its `users` part) and sends nothing. With the owner's words it
  records a `fast-reads` event, makes the workspace folder and lists the
  InferencePools. If that read answers Forbidden, the yes covers a
  fallback, listed in the preview: with `--namespace`, the pools come from
  the EPP deployments in those namespaces; with none, the find lists the
  namespaces the account can reach and stops, so the owner can name them
  and see the reads again. It lasts until yes 2 is done, or 24 hours; every later
  read in the fast path (`cluster discover`, `record probe`, `record
  so-far`) checks it and stays inside its scope (gate_read, in
  ascender/bootstrap/fastscope.py, split out so the recorder can call it
  without importing this command module).
- **Yes 2 (`approve`)** covers every file. Until then nothing is in use:
  every draft lives in the stage folder, `bootstrap/fast/stage/`, a small
  workspace of its own (its own cluster.yaml, so the probe and the so-far
  capture run against it). The owner's token script needs no cluster.yaml:
  `start` and `draft` print it with `--token-file` and `--server` filled in
  (issue #137). `bundle.json` holds each
  part's own sha256 and the bundle code: the first 12 characters of one
  sha256 over it all, so any change to any part changes the code.
  It returns once the files and the `fast-approved` event are written.
- **The second capture (`capture`)** captures today's data again on the
  real workspace, so the rules run on it, and says what they found. It is
  a command of its own (issue #424), so a long capture that is cut off
  never hides that yes 2 went through. It runs only after yes 2, under the
  read yes (its scope, and its 24 hours), and is refused unattended.
  Running it again after a stop is safe.

What gets drafted, and the defaults: every picked pool (prefill/decode
pairs in one namespace that serve the same model as one pool behind two
routers), the guard and the skill links, recording.yaml (14 finished days
back, or the first finished day on a new cluster), repos.yaml with no
clones yet, collect.yaml with no env values, shape.yaml with the default
bands and rules/watch-only.yaml turning four of the six new checks on
(issue #192; tiers and busy only watch), each pool's fit on today's
data so far, "none yet" baselines, the starter goals with their targets
unchanged (live data only picks the TTFT metric and flags a goal the pool
already misses today), waste on as each pool's lowest goal (#491; a pool
whose goals drop `waste` gets no waste key), and each pool's cost model
with every owner value empty (headroom in tokens only).

**Pools that select the same servers** (issue #421). When two or more
InferencePools in one read namespace match the same workloads, picked or
not, the draft names the set once (not once per workload): how many
servers they share, all or part of each, and which was not picked. It
shows no bundle code until the owner answers each set, with
`--overlap SET=ANSWER`:

- `merge`: one pool with every InferencePool of the set and their routers
  (an unpicked one is added). Never the default.
- `drop:NAME`: that InferencePool is left out, as `--drop` leaves a pool
  out (a `--drop` of a pool holding one of the set answers it too). It
  may be asked about later if it carries traffic.
- `keep`: both stay separate pools. It needs the owner's own name and
  words (`--who`, `--quote`), kept for that exact set; yes 2 records them
  as a `pool-overlap-kept` event, and the daily check then writes no card
  for that set (its one line stays in the daily view). A different set
  still asks.

The answers are kept in the answers file, and a changed answer that
changes a drafted file changes the bundle code; a kept set is in the code
too. It makes no new kubectl or Prometheus read.

`--leave goals` or `--leave cost` leaves a part out of the bundle: the
interview path then asks about it after yes 2. The fast path refuses a
workspace that already has a cluster.yaml, and every `bootstrap fast`
command refuses to run unattended.
"""
from __future__ import annotations

import hashlib
import json
import os
import shlex
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Optional, Sequence
from urllib.parse import urlsplit

import yaml

from ascender import ledger, unattended
from detectors.core import files as fileio
from detectors.core import scope
from ascender.recorder import pace

from ascender.bootstrap.fastscope import (ANSWERS, APPROVED, BUNDLE, CODE_LEN, \
        FastError, HOURS, READS, ROOT, SCHEMA_ANSWERS, SCHEMA_BUNDLE, STAGE, \
        _load_bundle, _parse_at, _ran_out, _sha, _sha_text, approved_event, \
        bundle_path, check_part, gate_read, kept_for_code, part_names, reads_event, \
        real_workspace, stage, state, status_words)  # noqa: F401  (re-exported: the command's pieces)
LEAVEABLE = ("goals", "cost")
#: The headroom tool's observation windows, filled with the standard values
#: on the fast path (a tool setting, not a cost: without them the headroom
#: tool cannot even scope its queries, and the design has the rules run on
#: today's data). The owner's own --set for the same key wins.
WINDOW_SETS = ("windows.window_hours=24", "windows.lookback_hours=24",
               "windows.guard_window_days=7", "windows.absent_window_hours=24")


def _cost_sets(answers: Mapping[str, Any], pid: str) -> list[str]:
    """The --set values a pool's cost model is written with: the owner's own
    (from --set, kept in the answers file) over the window defaults."""
    mine = dict(dict(answers.get("cost_sets") or {}).get(pid) or {})
    return [f"{k}={v}" for k, v in mine.items()] + \
        [x for x in WINDOW_SETS if x.split("=")[0] not in mine]





# --------------------------------------------------------------------------- #
# Yes 1: the reads
# --------------------------------------------------------------------------- #


def _cluster_id_of(server: str) -> str:
    """The cluster ID taken from the server's host name (a host name is
    already safe as a name and as part of a file name)."""
    return (urlsplit(str(server)).hostname or "").lower() or "cluster"


def token_lines(token_file: str, server: str) -> list[str]:
    """What is wrong with the Prometheus token file and how the owner makes
    it, with the real paths filled in so it can be copied as it is; empty
    when the file is ready. Like the logins check, it looks at the file's
    size, owner and mode only: it never opens it (issue #137)."""
    from ascender.bootstrap.status import token_file_problem
    from ascender.recorder.daily import TOKEN_SCRIPT
    why = token_file_problem(token_file)
    if why is None:
        return []
    tf = Path(str(token_file)).expanduser()
    q = shlex.quote
    lines = [f"The token file is not ready: {why}.",
             "How to make it (only you do this, from your own terminal, never in an agent "
             "chat):"]
    if not tf.parent.is_dir():
        lines.append(f"  mkdir -p {q(str(tf.parent))} && chmod 700 {q(str(tf.parent))}")
    lines += [f"  oc login {q(str(server))}",
              f"  {q(str(TOKEN_SCRIPT))} --token-file {q(str(tf))} --server {q(str(server))}",
              "That saves your own oc login token. It works, but it can do anything your "
              "account can do. A read-only service-account token (for example with "
              "cluster-monitoring-view) is safer: put that one in the file by hand instead, "
              f"then run `chmod 600 {q(str(tf))}`."]
    return lines


def scope_of(ws: Optional[Path], *, host: str, context: Optional[str] = None,
             cluster_id: Optional[str] = None, token_file: Optional[str] = None,
             namespaces: Sequence[str] = (), from_deployments: bool = False,
             environ: Optional[Mapping[str, str]] = None) -> dict[str, Any]:
    """What yes 1 covers, and its short code. Reads the local kubeconfig
    file only (its `contexts` and `clusters`; the `users` part, which holds
    tokens, is never looked at); sends nothing. With `namespaces` the
    InferencePools are listed only there; with `from_deployments` (which
    needs `namespaces`) the pools come from the EPP deployments there, and
    no InferencePool is read. Without `from_deployments` the yes also
    covers the fallback for a Forbidden InferencePool read (`fallback`):
    the find from the EPP deployments in the named namespaces, or, with
    none named, the list of the namespaces the account can reach."""
    from ascender.bootstrap import guard
    from ascender.collect import kube
    from ascender.cluster_discover import current_context
    if host not in guard.HOSTS:
        raise FastError(f"host must be one of {', '.join(guard.HOSTS)}")
    ctx = (context or "").strip() or current_context(environ)
    if not ctx:
        raise FastError("the kubeconfig names no current context; give --context")
    server = kube.context_server(ctx, environ)
    if not server:
        raise FastError(f"the kubeconfig has no server for context {ctx!r}; give --context "
                        "for a context that names a cluster")
    cid = (cluster_id or "").strip() or _cluster_id_of(server)
    home = Path("~").expanduser()
    default_ws = home / "ascender-workspaces" / cid
    real = Path(ws).expanduser() if ws else default_ws
    tf = (token_file or "").strip() or str(home / ".ascender" / f"{cid}-prom-token")
    nss = list(dict.fromkeys(str(n).strip() for n in namespaces if str(n).strip()))
    if from_deployments and not nss:
        raise FastError("--from-deployments needs --namespace NS (repeat): the pools come "
                        "from the EPP deployments there")
    where = ", ".join(nss)
    if from_deployments:
        reads = [
            f"the deployments, statefulsets, leaderworkersets and services in {where} only "
            "(the pools come from the EPP deployments' --pool-name arguments; no "
            "InferencePool is read)",
            "on OpenShift: the routes in openshift-monitoring (for the Prometheus URL), and "
            "the ingress CA ConfigMap (one named get)",
            "one Prometheus probe (how far back it keeps data)",
            "today's data so far for the picked pools (the last 24 hours), twice: once to "
            "draft, and once right after yes 2 so the rules run",
            f"every Prometheus request {pace.words()}",
        ]
    else:
        reads = [
            (f"the InferencePools in {where} only (one kubectl get each)" if nss
             else "every InferencePool, in every namespace (one kubectl get)"),
            ("only if the InferencePool read answers Forbidden: the deployments, statefulsets, "
             "leaderworkersets and services in those namespaces, to find the pools from the "
             "EPP deployments' --pool-name arguments" if nss
             else "only if the InferencePool read answers Forbidden: the list of the "
             "namespaces your account can reach (OpenShift projects, else namespaces; names "
             "only), and nothing else. Then you name the namespaces that hold the pools, and "
             "see the reads again"),
            "on OpenShift: the routes in openshift-monitoring (for the Prometheus URL), and "
            "the ingress CA ConfigMap (one named get)",
            "in the namespaces of the pools you pick only: kubectl get of deployments, "
            "statefulsets, leaderworkersets and services",
            "one Prometheus probe (how far back it keeps data)",
            "today's data so far for the picked pools (the last 24 hours), twice: once to "
            "draft, and once right after yes 2 so the rules run",
            f"every Prometheus request {pace.words()}",
        ]
    pools_from = "deployments" if from_deployments else "inferencepools"
    fallback = None if from_deployments else ("deployments" if nss else "list-namespaces")
    hashed: dict[str, Any] = {"what": READS, "workspace": str(real), "host": host,
                              "context": ctx, "server": str(server), "cluster_id": cid,
                              "token_file": tf, "reads": reads}
    if from_deployments or nss:
        hashed.update({"pools_from": pools_from, "namespaces": nss})
    if fallback:
        # The yes covers more than before, so its short code changes.
        hashed["fallback"] = fallback
    sha = _sha_text(json.dumps(hashed, sort_keys=True))
    return {"workspace": str(real), "host": host, "context": ctx, "server": str(server),
            "cluster_id": cid, "token_file": tf, "reads": reads,
            "namespaces": nss, "pools_from": pools_from, "fallback": fallback,
            "default_workspace": str(default_ws), "sha256": sha, "code": sha[:CODE_LEN]}


def start(ws: Optional[Path], *, host: str, context: Optional[str] = None,
          cluster_id: Optional[str] = None, token_file: Optional[str] = None,
          namespaces: Sequence[str] = (), from_deployments: bool = False,
          digest: Optional[str] = None, who: str = "", quote: str = "",
          environ: Optional[Mapping[str, str]] = None, at: Optional[str] = None,
          runner: Any = None) -> dict[str, Any]:
    """The fast path's yes 1. The preview (no `--digest`) reads the
    kubeconfig file only and sends nothing. With the owner's words it
    records the `fast-reads` event, makes the workspace folder and lists
    the InferencePools (only in `namespaces`, when named; or, with
    `from_deployments`, the pools the EPP deployments' --pool-name
    arguments there name, for an account with no InferencePool read)."""
    from ascender import cluster_change
    from ascender.cluster_discover import found_words
    unattended.refuse_if_set("the fast path's read yes", environ)
    # Absolute from here on: the drafts come back resolved, and a relative
    # workspace would not hold them (issue #163).
    ws = Path(ws).expanduser().resolve() if ws else None
    p = scope_of(ws, host=host, context=context, cluster_id=cluster_id,
                 token_file=token_file, namespaces=namespaces,
                 from_deployments=from_deployments, environ=environ)
    real = Path(p["workspace"])
    if digest is None:
        if who or quote:
            raise FastError("--who and --quote go with --digest (the owner's yes)")
        return {"state": "preview", **p, "token": token_lines(p["token_file"], p["server"])}
    try:
        who = cluster_change._person(who, "the fast path's read yes")
    except cluster_change.ClusterChangeError as exc:
        raise FastError(str(exc)) from None
    want = str(digest or "").strip().lower()
    if len(want) < CODE_LEN or not p["sha256"].startswith(want):
        raise FastError(f"the short code for these reads is {p['code']}, the answer names "
                        f"{want or 'none'}; nothing was read")
    from ascender import owner_words
    has_code = owner_words.check(p["code"], quote, FastError)
    if (real / "cluster.yaml").exists():
        raise FastError(f"{real} already has a cluster.yaml, so the fast path refuses: use "
                        "today's flow (skills/ascender-bootstrap/SKILL.md), or `ascender "
                        "cluster change`")
    real.mkdir(parents=True, exist_ok=True)
    prior = reads_event(real)
    if prior is not None and (prior.get("detail") or {}).get("sha256") == p["sha256"] \
            and not _ran_out(prior, _parse_at(at) if at else None):
        # The same yes, still in force (a find that failed, run again): no
        # second event, so the yes keeps its first time limit.
        ev = prior
    else:
        # The kind is a literal so the report's event-name scan can tell it
        # (fastscope.READS is the same string, for readers).
        ev = ledger.make("fast-reads", who=who, source="chat", cluster_id=p["cluster_id"],
                         pool_id=ledger.CLUSTER, at=at or ledger.now_text(),
                         detail={"workspace": str(real), "host": host, "context": p["context"],
                                 "server": p["server"], "cluster_id": p["cluster_id"],
                                 "token_file": p["token_file"], "reads": p["reads"],
                                 "namespaces": p["namespaces"],
                                 "pools_from": p["pools_from"],
                                 "fallback": p["fallback"],
                                 "short_code": p["code"], "sha256": p["sha256"],
                                 "quote": str(quote),
                                 "reply_has_code": has_code,
                                 "expires_at": (_parse_at(at or ledger.now_text())
                                                + timedelta(hours=HOURS)).strftime(
                                     "%Y-%m-%dT%H:%M:%SZ")})
        ledger.append(ledger.workspace_events(real), [ev])
    # The find: the one read yes 1 always makes, into the stage.
    from ascender.cluster_discover import NeedNamespaces, find, find_from_deployments
    kwargs: dict[str, Any] = {}
    if runner is not None:
        kwargs["runner"] = runner
    try:
        if from_deployments:
            found = find_from_deployments(stage(real), context=p["context"],
                                          namespaces=p["namespaces"], environ=environ,
                                          **kwargs)
        else:
            found = find(stage(real), context=p["context"], namespaces=p["namespaces"],
                         environ=environ, **kwargs)
    except NeedNamespaces as exc:
        raise FastError(_need_namespaces_words(exc, ev, p)) from None
    except (ValueError, OSError, RuntimeError) as exc:
        raise FastError(f"{exc}. The read yes is recorded (event {ev['event_id']}); fix "
                        "that, then run the same `ascender bootstrap fast start` command "
                        "again: it runs the find under the same yes") from None
    return {"state": "started", "found": found, "words": found_words(found), **p,
            "event": ev["event_id"], "token": token_lines(p["token_file"], p["server"])}


def _need_namespaces_words(exc: Any, ev: Mapping[str, Any], p: Mapping[str, Any]) -> str:
    """Yes 1 with no namespace named, and the InferencePool read across
    every namespace answered Forbidden: what the owner is told. Running the
    same command again would only fail the same way, so it does not say
    that."""
    if exc.namespaces is None:
        got = f"Ascender could not list the namespaces it can reach ({exc.why})."
    elif not exc.namespaces:
        got = "The list of namespaces it can reach is empty."
    else:
        got = f"The namespaces it can reach: {', '.join(exc.namespaces)}."
    return (f"the read yes is recorded (event {ev['event_id']}), but your account may not "
            f"list InferencePools across every namespace (Forbidden). {got} Ask the owner "
            "which namespaces hold the pools, then show the reads again with --namespace NS "
            "(repeat it for each): `ascender bootstrap fast start --workspace "
            f"{shlex.quote(str(p['workspace']))} --host {p['host']} --namespace NS`. That is a "
            "new yes, with its own short code, and it also covers the find from the EPP "
            "deployments there")


# --------------------------------------------------------------------------- #
# The stage's answers file (the one file the agent edits by hand)
# --------------------------------------------------------------------------- #


def _answers(ws: Path) -> dict[str, Any]:
    p = stage(ws) / ANSWERS
    if not p.is_file():
        return {}
    try:
        doc = yaml.safe_load(p.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        raise FastError(f"{ROOT}/{STAGE}/{ANSWERS} does not load ({exc}); fix it by hand") \
            from None
    if not isinstance(doc, dict):
        raise FastError(f"{ROOT}/{STAGE}/{ANSWERS} must be a mapping; fix it by hand")
    bad = _shape_problem(doc)
    if bad:
        raise FastError(f"{ROOT}/{STAGE}/{ANSWERS}: {bad}; fix it by hand")
    return doc


#: The answers file's keys that hold a list of words.
_WORD_LISTS = ("picks", "clones", "leave", "drop", "splits", "rule_offs")
#: The answers to "these InferencePools select the same servers" (issue #421).
OVERLAP_ANSWERS = ("merge", "keep", "drop")


def _words(v: Any) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def _pool_rule(x: str) -> bool:
    """Is x a `POOL:RULE` word, with both parts there?"""
    p, sep, r = x.partition(":")
    return bool(sep and p.strip() and r.strip())


def _shape_problem(doc: Mapping[str, Any]) -> str:
    """What is the wrong shape in the answers file, or "". An empty value
    is fine everywhere: the readers take it as none."""
    for k in _WORD_LISTS:
        if doc.get(k) and not _words(doc[k]):
            return f"{k} must be a list of words"
    bad = [x for x in doc.get("rule_offs") or [] if not _pool_rule(x)]
    if bad:
        return f"rule_offs entry {bad[0]!r} must be POOL:RULE"
    ov = doc.get("overlaps")
    if ov:
        if not (isinstance(ov, Mapping) and all(isinstance(v, Mapping) for v in ov.values())):
            return "overlaps must be a mapping of set to its answer (a mapping)"
        for k, v in ov.items():
            if v.get("answer") not in OVERLAP_ANSWERS:
                return f"overlaps.{k}.answer must be one of {', '.join(OVERLAP_ANSWERS)}"
            if v["answer"] == "drop" and not str(v.get("inference_pool") or "").strip():
                return f"overlaps.{k}: a drop names its inference_pool"
            if v["answer"] == "keep" and not (str(v.get("who") or "").strip()
                                              and str(v.get("quote") or "").strip()):
                return f"overlaps.{k}: a keep holds the owner's who and quote"
    cs = doc.get("cost_sets")
    if cs and not (isinstance(cs, Mapping)
                   and all(not v or isinstance(v, Mapping) for v in cs.values())):
        return "cost_sets must be a mapping of pool to a mapping of KEY: VALUE"
    goals = doc.get("goals")
    if not goals:
        return ""
    if not isinstance(goals, Mapping) or not all(
            not v or isinstance(v, Mapping) for v in goals.values()):
        return "goals must be a mapping of pool to a mapping (targets/drop/add/priorities)"
    for pid, over in goals.items():
        over = over or {}
        if over.get("targets") and not isinstance(over["targets"], Mapping):
            return f"goals.{pid}.targets must be a mapping of goal ID to its target"
        for k in ("drop", "priorities"):
            if over.get(k) and not _words(over[k]):
                return f"goals.{pid}.{k} must be a list of words"
        add = over.get("add")
        if add and not (isinstance(add, list) and all(isinstance(g, Mapping) for g in add)):
            return f"goals.{pid}.add must be a list of goals, each a mapping"
    return ""


def _save_answers(ws: Path, doc: Mapping[str, Any]) -> None:
    stage(ws).mkdir(parents=True, exist_ok=True)
    fileio.atomic_write_text(stage(ws) / ANSWERS,
                             yaml.safe_dump(dict(doc), sort_keys=False, allow_unicode=True))


def _overlap_answers(have: dict[str, Any], given: Sequence[str], who: Optional[str],
                     quote: Optional[str], at: Optional[str]) -> dict[str, Any]:
    """The answers file's `overlaps` with each `--overlap SET=ANSWER` put in
    (a new answer for a set replaces the old one). A keep needs the
    owner's name and words, and an agent's name is refused."""
    from ascender import cluster_change
    for item in given:
        key, eq, ans = str(item).partition("=")
        key, ans = key.strip(), ans.strip()
        kind, _, name = ans.partition(":")
        if not eq or not key or kind not in OVERLAP_ANSWERS or (kind == "drop") != bool(name):
            raise FastError(f"--overlap {item!r}: give SET=merge, SET=keep or "
                            "SET=drop:INFERENCEPOOL")
        if kind == "keep":
            if not str(quote or "").strip():
                raise FastError("a keep-both answer needs the owner's words: --who NAME "
                                "--quote \"...\"")
            try:
                person = cluster_change._person(str(who or ""), "keeping both pools")
            except cluster_change.ClusterChangeError as exc:
                raise FastError(str(exc)) from None
            have[key] = {"answer": "keep", "who": person, "quote": str(quote),
                         "at": at or ledger.now_text()}
        elif kind == "drop":
            have[key] = {"answer": "drop", "inference_pool": name.strip()}
        else:
            have[key] = {"answer": "merge"}
    return have


def _add(values: list, extra: Sequence) -> list:
    return list(values) + [x for x in extra if x not in values]


# --------------------------------------------------------------------------- #
# The draft
# --------------------------------------------------------------------------- #


def _require_active(ws: Path, now: Optional[datetime] = None) -> dict[str, Any]:
    ev = reads_event(ws)
    if ev is None:
        raise FastError("no fast-path read yes yet; run `ascender bootstrap fast start` (it "
                        "shows the reads and a short code)")
    if approved_event(ws) is not None:
        raise FastError("the fast path is approved already; use today's commands to change "
                        "things (`ascender cluster change`, `ascender objective change`, "
                        "the ascender-rule-change skill)")
    if _ran_out(ev, now):
        raise FastError("the fast path's read yes ran out; nothing was drafted. Show the "
                        "owner the reads again (`ascender bootstrap fast start`) for a new "
                        "yes, then draft")
    return ev


def _pick_refs(found: Mapping[str, Any]) -> list[str]:
    return [f"{p['namespace']}/{p['name']}" for p in found.get("pools") or []]


def _pd_pair(a: Mapping[str, Any], b: Mapping[str, Any],
             replies: Mapping[str, Mapping[str, Any]]) -> bool:
    """Are entries `a` and `b` (same namespace) a prefill/decode pair: two
    InferencePools whose workloads carry complementary roles and serve the
    same model? One pool behind two routers, as the owner may split."""
    from ascender.cluster_discover import _labels, _matches, _role_key, _templates, \
        model_of, _workloads
    ns = a["namespace"]
    reps: dict[str, Any] = {"a": [], "b": []}
    roles: dict[str, set] = {"a": set(), "b": set()}
    for kind, w in _workloads(replies.get(ns) or {}):
        for tpl, _n in _templates(w, kind):
            for side, entry in (("a", a), ("b", b)):
                if any(_matches(_labels(tpl), ip["selector"]) for ip in entry["inference_pools"]):
                    reps[side].append(tpl)
    if not reps["a"] or not reps["b"]:
        return False
    for side in ("a", "b"):
        key = _role_key(reps[side])
        if not key:
            return False
        roles[side] = {_labels(t).get(key) for t in reps[side]} - {None}
    if not (roles["a"] and roles["b"]) or roles["a"] & roles["b"]:
        return False
    if not (roles["a"] <= {"prefill", "decode"} and roles["b"] <= {"prefill", "decode"}):
        return False
    ma = {m for m in (model_of(t) for t in reps["a"]) if m}
    mb = {m for m in (model_of(t) for t in reps["b"]) if m}
    return bool(ma) and ma == mb


def _pair_id(names: Sequence[str]) -> str:
    """One pool ID for a prefill/decode pair: the shared dash prefix of the
    two InferencePool names, else the first name's own ID."""
    from ascender.cluster_discover import safe_id
    a, b = sorted(names)
    prefix = ""
    for x, y in zip(a, b):
        if x != y:
            break
        prefix += x
    prefix = prefix.rstrip("-")
    if prefix and scope.SAFE_POOL_ID.match(prefix):
        return prefix
    return safe_id(a)


#: What keeping both costs, said with every overlap question.
KEEP_COST = ("Keeping both costs this: the same servers are checked twice, once for each "
             "pool, and one problem may show up as two findings.")


def _merge_id(ns: str, names: Sequence[str], taken: Sequence[str]) -> str:
    """One pool ID for a merged set. When another drafted pool has it
    already, the namespace goes in front, as cluster_discover.plan does."""
    from ascender.cluster_discover import safe_id
    pid = _pair_id(names) if len(names) == 2 else safe_id(sorted(names)[0])
    return safe_id(f"{ns}-{pid}") if pid in taken else pid


def _apply_overlaps(found: Mapping[str, Any], chosen: Sequence[Mapping[str, Any]],
                    sets: Sequence[Mapping[str, Any]], given: Mapping[str, Any]
                    ) -> tuple[list[dict[str, Any]], dict[str, str], list[dict[str, Any]]]:
    """(the picked entries with each answered set applied, set -> its note,
    the kept sets). `merge` puts every InferencePool of the set in one
    entry (an unpicked one added); `drop` takes its InferencePool out;
    `keep` changes nothing and is recorded at yes 2."""
    from ascender.cluster_discover import overlap_words
    by_ref = {f"{p['namespace']}/{p['name']}": p for p in found.get("pools") or []}
    work = [dict(e, inference_pools=list(e["inference_pools"])) for e in chosen]
    notes: dict[str, str] = {}
    kept: list[dict[str, Any]] = []
    for x in sets:
        a = given.get(x["set"])
        if not isinstance(a, Mapping):
            continue
        ns = x["namespace"]
        refs = [f"{ns}/{n}" for n in x["inference_pools"]]
        words = overlap_words(x)
        if a.get("answer") == "merge":
            held = [e for e in work if any(f"{ip['namespace']}/{ip['name']}" in refs
                                           for ip in e["inference_pools"])]
            ips = [ip for e in held for ip in e["inference_pools"]]
            ips += [by_ref[r] for r in refs if by_ref[r] not in ips]
            taken = [e["id"] for e in work if e not in held]
            entry = {"id": _merge_id(ns, [ip["name"] for ip in ips], taken), "namespace": ns,
                     "inference_pools": ips, "overlap": x["set"]}
            at = work.index(held[0]) if held else len(work)
            work = [e for e in work if e not in held]
            work.insert(min(at, len(work)), entry)
            notes[x["set"]] = (f"{words} Merged on the owner's word: one pool, {entry['id']}, "
                               "with both InferencePools and their routers.")
        elif a.get("answer") == "drop":
            name = str(a.get("inference_pool")).strip().rpartition("/")[2]
            if name not in x["inference_pools"]:
                raise FastError(f"the answer for {x['set']} drops {name}, which is not one of "
                                f"its InferencePools ({', '.join(x['inference_pools'])})")
            for e in work:
                e["inference_pools"] = [ip for ip in e["inference_pools"]
                                        if (ip["namespace"], ip["name"]) != (ns, name)]
            work = [e for e in work if e["inference_pools"]]
            notes[x["set"]] = (f"{words} {name} is not watched (dropped on the owner's word); "
                               "it may be asked about later if it carries traffic.")
        elif a.get("answer") == "keep":
            kept.append({"set": x["set"], "namespace": ns,
                         "inference_pools": list(x["inference_pools"]),
                         "servers": x["servers"], "who": str(a.get("who")),
                         "quote": str(a.get("quote")), "at": str(a.get("at") or "")})
            notes[x["set"]] = (f"{words} Kept as separate pools on {a.get('who')}'s word: "
                               f"\"{a.get('quote')}\". {KEEP_COST}")
    return work, notes, kept


def overlap_question(x: Mapping[str, Any]) -> list[str]:
    """The one question for a set of InferencePools that select the same
    servers, with its three answers (none is the default)."""
    from ascender.cluster_discover import overlap_words
    first = x["inference_pools"][0]
    return [f"{overlap_words(x)} Which one?",
            f"  - merge: one pool with both InferencePools and their routers: "
            f"--overlap {x['set']}=merge",
            f"  - drop one: --overlap {x['set']}=drop:{first} (or another of them; "
            "`--drop POOL` works too). The dropped InferencePool may be asked about later if "
            "it carries traffic.",
            f"  - keep both: --overlap {x['set']}=keep --who <owner> --quote \"<their words>\". "
            "Recorded with their name and words for this exact set of pools; the daily check "
            "then writes no card for it.",
            f"  {KEEP_COST}"]


def _discover_draft(ws: Path, answers: Mapping[str, Any], ev: Mapping[str, Any],
                    by: str, runner: Any, environ: Optional[Mapping[str, str]],
                    at: Optional[str]) -> dict[str, Any]:
    """Draft the stage's cluster.yaml: the picked pools, prefill/decode
    pairs joined, dropped pools left out, `--split` pairs kept apart, and
    each set of InferencePools that select the same servers as the owner
    answered (merged, one dropped, or kept). With a set not answered yet,
    nothing is written: the result's `asks` lists the sets."""
    from ascender import cluster_discover as cd
    from ascender.collect import kube
    if runner is None:
        runner = kube.subprocess_runner
    found = cd.load_found(stage(ws))
    if str(found.get("server") or "").rstrip("/") != \
            str(ev["detail"].get("server") or "").rstrip("/"):
        raise FastError(f"the stage's found.json names Kubernetes at {found.get('server')}, "
                        "not the cluster the owner's read yes covers "
                        f"({ev['detail'].get('server')}); nothing was drafted. Show the owner "
                        "the reads again (`ascender bootstrap fast start`) with the right "
                        "context")
    picks = list(answers.get("picks") or [])
    chosen = cd.plan(found, picks)
    gate_read(stage(ws), "the draft's namespace reads", server=found.get("server"),
              namespaces=[e["namespace"] for e in chosen], now=None, environ=environ)
    replies, gaps = cd.read_namespaces(found, chosen, runner=runner, environ=environ)
    # InferencePools that select the same servers: as the owner answered.
    sets = cd.overlaps(found, replies, picks)
    chosen, over_notes, kept = _apply_overlaps(found, chosen, sets,
                                               dict(answers.get("overlaps") or {}))
    # Which pairs to join: same namespace, complementary roles, same model.
    splits = set(answers.get("splits") or [])
    merged: list[dict[str, Any]] = []
    joined: list[dict[str, Any]] = []
    left = list(chosen)
    while left:
        e = left.pop(0)
        pair = None
        for other in left:
            if e.get("overlap") or other.get("overlap"):
                continue          # a merged set is its own pool
            pid = _pair_id([p["name"] for p in e["inference_pools"]] +
                           [p["name"] for p in other["inference_pools"]])
            if other["namespace"] == e["namespace"] and pid not in splits \
                    and _pd_pair(e, other, replies):
                pair = other
                break
        if pair is not None:
            left.remove(pair)
            ips = e["inference_pools"] + pair["inference_pools"]
            entry = {"id": _pair_id([p["name"] for p in ips]), "namespace": e["namespace"],
                     "inference_pools": ips}
            merged.append(entry)
            joined.append({"id": entry["id"], "namespace": entry["namespace"],
                           "inference_pools": [p["name"] for p in ips]})
            continue
        merged.append(e)
    dropped = {f"{ip['namespace']}/{ip['name']}" for e in merged
               if e["id"] in set(answers.get("drop") or []) for ip in e["inference_pools"]}
    merged = [e for e in merged if e["id"] not in set(answers.get("drop") or [])]
    answered = set(over_notes)
    asks = [x for x in sets if x["set"] not in answered
            and not {f"{x['namespace']}/{n}" for n in x["inference_pools"]} & dropped]
    for x in sets:
        if x["set"] not in answered and x not in asks:
            over_notes[x["set"]] = (f"{cd.overlap_words(x)} Answered by the drop of its pool: "
                                    "the dropped InferencePool may be asked about later if it "
                                    "carries traffic.")
    if asks:
        return {"asks": asks, "overlaps": sets}
    if not merged:
        raise FastError("no pool is left to watch; nothing was drafted")
    pools, epps, notes = [], [], []
    for entry in merged:
        p, e, n = cd.build_pool(entry, replies[entry["namespace"]],
                                cd.neighbours(found, merged, entry))
        pools.append(p)
        epps.extend(e)
        notes.extend(n)
    for d in answers.get("drop") or []:
        notes.append(f"pool {d} is not watched (dropped on the owner's word)")
    for s in answers.get("splits") or []:
        notes.append(f"pool {s} is drafted as two pools (split on the owner's word)")
    notes.extend(over_notes[x["set"]] for x in sets)
    notes.extend(f"overlap answer for {k} not used: the draft sees no such set now"
                 for k in sorted(dict(answers.get("overlaps") or {}))
                 if k not in {x["set"] for x in sets})
    notes.extend(f"not read: {g}" for g in gaps)
    # The CA, on OpenShift: the route's signer, so the probe and the capture
    # can reach Prometheus.
    ca: Optional[str] = None
    if str(found.get("prometheus_from") or "").startswith("route "):
        certs = cd.pem_certificates(cd.fetch_ca(context=found["context"], runner=runner,
                                                environ=environ))
        target = cd.ca_target(ws, cluster_id=ev["detail"]["cluster_id"])
        cd.write_ca(target, certs, replace=False)
        ca = str(target)
    day = (at or ledger.now_text())[:10]
    prom = {"url": found.get("prometheus_url"), "token_file": ev["detail"]["token_file"]}
    if ca:
        prom["ca_bundle"] = ca
    text = cd.render(cluster_id=ev["detail"]["cluster_id"], prometheus=prom,
                     context=found["context"], server=found["server"], pools=pools,
                     epps=epps, day=day)
    try:
        scope.cluster_from_dict(yaml.safe_load(text) or {}, source="draft")
    except (yaml.YAMLError, scope.ScopeError) as exc:
        raise FastError(f"the drafted cluster.yaml does not load ({exc}); nothing was "
                        "written") from None
    d = stage(ws) / "cluster-discover" / "draft"
    fileio.atomic_write_text(d / "cluster.yaml", text)
    # The stage's own working copy, at its root, so the probe and the so-far
    # capture run against it.
    fileio.atomic_write_text(stage(ws) / "cluster.yaml", text)
    meta = {"schema": cd.SCHEMA_DRAFT, "at": at or ledger.now_text(), "by": str(by).strip(),
            "sha256": _sha_text(text), "cluster_id": ev["detail"]["cluster_id"],
            "picks": list(answers.get("picks") or []), "lines": cd.explain(
                found, pools, epps, dict(prom, **{"from": found.get("prometheus_from")})),
            "notes": notes, "found_at": found.get("at")}
    fileio.atomic_write_text(d / "draft.json", json.dumps(meta, indent=2, sort_keys=True) + "\n")
    return {"text": text, "sha256": _sha_text(text), "pools": pools, "epps": epps,
            "notes": notes, "draft_notes": list(notes), "lines": meta["lines"],
            "joined": joined, "asks": [],
            "overlaps": sets, "kept": kept,
            "cluster": scope.cluster_from_dict(yaml.safe_load(text) or {}, source="draft")}


def _epp_ttft_asked(st: Path, cluster: Any, moment: str) -> dict[str, Optional[bool]]:
    """namespace -> True/False/None: does the router send the EPP's own TTFT
    histogram? One range question per namespace over the capture's window,
    inside yes 1. False only when the EPP served requests (the capture's
    request count shows them) and the histogram has no series."""
    from ascender.recorder import record
    from ascender.recorder.model import Question
    from ascender.windows import Series
    gate_read(st, "the EPP TTFT check", host=record._prom_host(st))
    served: dict[str, bool] = {}
    try:
        snap = st / "so-far" / "ws" / "snapshots" / moment[:10]
        series = Series(snap)
        for ns in cluster.namespaces():
            served[ns] = any(lab.get("namespace") in (None, ns) for lab, _ in
                             (series.get("llm_d_epp_request_total") or []) or [])
    except (OSError, ValueError):
        pass
    start = (_parse_at(moment) - timedelta(hours=24)).strftime("%Y-%m-%dT%H:%M:%SZ")
    seen: dict[str, Optional[bool]] = {}
    client = record.client_from_workspace(st)
    try:
        for ns in cluster.namespaces():
            q = Question(tool="extra", label=f"fast.epp_ttft.{ns}", kind="range",
                         query=f'llm_d_epp_request_ttft_seconds_bucket{{namespace="{ns}"}}',
                         start=start, end=moment, step="3600s")
            try:
                r = client.ask(q)
                rows = ((r.body or {}).get("data") or {}).get("result") if r.ok else None
            except (OSError, ValueError):
                rows = None
            if rows is not None:
                seen[ns] = bool(rows)         # asked and answered
            else:
                seen[ns] = False if served.get(ns) else None
    finally:
        client.close()
    return seen


def _capture_view(pool: Any, cluster: Any, series: Any) -> Any:
    """What the goal check needs to know about one pool, from the so-far
    capture itself (the EPPs that reported in its namespace)."""
    from ascender import goals
    epps = sorted({lab.get(goals.EPP_LABEL) for lab, _ in
                   (series.get("llm_d_epp_request_total") or []) or []
                   if lab.get("namespace") in (None, pool.namespace)
                   and lab.get(goals.EPP_LABEL)})
    label = None
    # Used whenever declared: the namespace may hold an InferencePool the
    # owner did not pick, even with no other pool in cluster.yaml (#400).
    if pool.server_label is not None:
        label = {"name": pool.server_label.name, "value": pool.server_label.value}
    return goals.PoolView(pool=pool, shared_namespace=cluster.shares_namespace(pool.id),
                          server_label=label,
                          epps=epps or None,
                          epp_why=None if epps else "no EPP traffic for this pool in the "
                          "capture", headroom=None, headroom_file=None)


def _goal_rows(pool: Any, cluster: Any, series: Any, day: str,
               goals_: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Each goal judged on the so-far capture: met, missed, or not known."""
    from ascender import goals
    view = _capture_view(pool, cluster, series)
    return [goals._day_row(g, view, series, day) for g in goals_]


def draft(ws: Path, *, by: str, picks: Sequence[str] = (), pick_all: bool = False,
          sets: Sequence[str] = (), pool: Optional[str] = None, rule_offs: Sequence[str] = (),
          drop: Sequence[str] = (), split: Sequence[str] = (), clone: Sequence[str] = (),
          leave: Sequence[str] = (), recapture: bool = False,
          overlap: Sequence[str] = (), who: Optional[str] = None,
          quote: Optional[str] = None,
          now: Optional[datetime] = None, at: Optional[str] = None,
          pause_s: float = 0.5, environ: Optional[Mapping[str, str]] = None,
          runner: Any = None, build: Any = None, out: Any = print) -> dict[str, Any]:
    """Draft every part into the stage folder, and write bundle.json with
    the code the owner's yes 2 names. Any option updates the stage's
    answers file first, so a tweak is a redraft."""
    from ascender import cluster_change
    from ascender.cluster_discover import load_found
    from ascender.recorder import record, so_far
    unattended.refuse_if_set("drafting the fast-path bundle", environ)
    # Absolute, as the fit folder onboard() gives back is; a relative
    # workspace would not hold it (issue #163).
    ws = Path(ws).expanduser().resolve()
    ev = _require_active(ws, now)
    if not str(by or "").strip():
        raise FastError("say who drafts it (--by)")
    try:
        by = cluster_change._person(by, "drafting the fast-path bundle")
    except cluster_change.ClusterChangeError as exc:
        raise FastError(str(exc)) from None
    if (ws / "cluster.yaml").exists():
        raise FastError(f"{ws} already has a cluster.yaml, so the fast path refuses: use "
                        "today's flow (skills/ascender-bootstrap/SKILL.md), or `ascender "
                        "cluster change`")
    st = stage(ws)
    st.mkdir(parents=True, exist_ok=True)
    answers = _answers(ws)        # stops on a wrong shape in any key
    bad = [x for x in leave if x not in LEAVEABLE]
    if bad:
        raise FastError(f"--leave names {', '.join(bad)}; the parts that can be left out are "
                        f"{', '.join(LEAVEABLE)}")
    if picks or pick_all or "picks" not in answers:
        found = load_found(st)
        refs = _pick_refs(found)
        if pick_all:
            picks = refs
        elif not picks:
            if len(refs) == 1:
                picks = refs          # one pool: no pick to ask for
            else:
                raise FastError("name which pools to watch (--pick namespace/name, repeat, or "
                                "--all for every pool the find saw)")
        unknown = [p for p in picks if p not in refs]
        if unknown:
            raise FastError(f"the find saw no {', '.join(unknown)}; pick from: "
                            + ", ".join(refs))
        answers["picks"] = list(picks)
    if clone:
        answers["clones"] = list(clone)
    if leave:
        answers["leave"] = _add(list(answers.get("leave") or []), leave)
    if drop:
        answers["drop"] = _add(list(answers.get("drop") or []), drop)
    if split:
        answers["splits"] = _add(list(answers.get("splits") or []), split)
    if overlap:
        answers["overlaps"] = _overlap_answers(dict(answers.get("overlaps") or {}), overlap,
                                               who, quote, at)
    elif who or quote:
        raise FastError("--who and --quote are for a keep-both answer (--overlap SET=keep)")
    if rule_offs:
        bad = [x for x in rule_offs if not _pool_rule(x)]
        if bad:
            raise FastError(f"--rule-off {bad[0]}: must be POOL:RULE")
        answers["rule_offs"] = _add(list(answers.get("rule_offs") or []), rule_offs)
    if sets:
        if not pool:
            raise FastError("--set needs --pool P (which pool's cost model)")
        given = dict(answers.get("cost_sets") or {})
        mine = dict(given.get(pool) or {})
        for item in sets:
            k, eq, v = str(item).partition("=")
            if not eq or not k.strip():
                raise FastError(f"--set {item!r}: give KEY=VALUE")
            mine[k.strip()] = v.strip()
        given[pool] = mine
        answers["cost_sets"] = given
    # The answers are saved only when the whole draft succeeds: a run that
    # stops part way changes nothing.

    # 1. cluster.yaml: the picked pools, P/D pairs joined.
    kwargs: dict[str, Any] = {}
    if runner is not None:
        kwargs["runner"] = runner
    disc = _discover_draft(ws, answers, ev, by, runner, environ, at)
    given = set(dict(answers.get("overlaps") or {}))
    stray_sets = [x.partition("=")[0].strip() for x in overlap
                  if x.partition("=")[0].strip() not in {s["set"] for s in disc["overlaps"]}]
    if stray_sets:
        raise FastError(f"--overlap {stray_sets[0]}: the draft sees no such set of "
                        "InferencePools; sets: "
                        + (", ".join(s["set"] for s in disc["overlaps"]) or "none"))
    if disc["asks"]:
        # No bundle code until each set is answered: an older bundle goes,
        # so no code for it can be approved either.
        _save_answers(ws, answers)
        bundle_path(ws).unlink(missing_ok=True)
        questions = [line for x in disc["asks"] for line in overlap_question(x)]
        return {"state": "asks", "code": None, "asks": disc["asks"], "questions": questions,
                "answered": sorted(given)}
    cluster = disc["cluster"]
    # A rule-off for a pool the draft does not have would be saved and never
    # applied: stop on it here, before the probe and the capture.
    stray = [x for x in answers.get("rule_offs") or []
             if x.partition(":")[0].strip() not in cluster.pool_ids()]
    if stray:
        x = stray[0]
        has = f"the draft has no pool {x.partition(':')[0].strip()}; pools: " \
            + ", ".join(cluster.pool_ids())
        if x in rule_offs:
            raise FastError(f"--rule-off {x}: {has}")
        raise FastError(f"{ROOT}/{STAGE}/{ANSWERS}: rule_offs entry {x!r}: {has}. Fix it "
                        "by hand (a split or a drop renames or removes pools)")
    today = (now or datetime.now(timezone.utc)).date()
    day = today.isoformat()

    # 2. The token: the owner's own step, outside the chat.
    #    The same stat-only check as the preview and the logins check, so an
    #    empty file or one others can read stops here too, not just a missing one.
    tf = Path(str(ev["detail"]["token_file"])).expanduser()
    lines = token_lines(str(tf), str(ev["detail"]["server"]))
    if lines:
        raise FastError("\n".join(
            [f"the Prometheus token file is not ready: "
             f"{lines[0].removeprefix('The token file is not ready: ')} The read yes holds "
             "until it runs out, so nothing is lost by waiting."] + lines[1:]))

    # 3. The probe: how far back Prometheus keeps data (reused within the day).
    probed = None
    try:
        probed = record.latest_probe(st)
    except (OSError, ValueError):
        probed = None
    if probed is None or str(probed.get("captured_at") or "")[:10] != day:
        record.probe_retention(st, pause_s=pause_s, server_labels=True,
                               capture_date=today, out=out)
        probed = record.latest_probe(st)

    # 4. Today's data so far, into the stage: what the fit and the cost
    #    draft read, and what the goals are judged on. The stage's rules/
    #    folder is made first, so the capture's scratch workspace links it
    #    and the drafts land in the stage, not in the scratch.
    (st / "rules").mkdir(exist_ok=True)
    got = so_far.latest(st)
    if got is None or got.get("day") != day or recapture:
        kw: dict[str, Any] = {}
        if build is not None:
            kw["build"] = build
        so_far.capture(st, who=str(ev.get("who") or by), covered_by=ev, now=now,
                       pause_s=pause_s, out=out, **kw)
        got = so_far.latest(st)
    capture_day = str(got.get("day"))
    snap = st / "so-far" / "ws" / "snapshots" / capture_day
    if set(got.get("pools") or []) != set(cluster.pool_ids()):
        # A split, or an added pick: the saved hours are keyed by the pool
        # ids of capture time, so they are recomputed from the snapshot
        # itself (per namespace; no new read is sent).
        info = json.loads((snap / "so-far.json").read_text(encoding="utf-8"))
        info["hours"] = {pid: so_far.data_hours(snap, str(got.get("moment")),
                                                [cluster.pool(pid).namespace])
                         for pid in cluster.pool_ids()}
        info["pools"] = cluster.pool_ids()
        fileio.atomic_write_text(snap / "so-far.json",
                                 json.dumps(info, indent=1, sort_keys=True) + "\n")
        got = dict(so_far.latest(st) or {})
    from ascender.windows import Series
    series = Series(snap)

    # 5. The three files: 14 finished days back, or the first finished day.
    oldest = str(probed.get("oldest_day_fully_held") or "")
    last = (today - timedelta(days=1)).isoformat()
    start = "first" if not oldest or oldest > last else None
    from ascender.bootstrap import files as bfiles
    fdraft = bfiles.draft(st, by=by, clones=list(answers.get("clones") or []),
                          allow_empty=not answers.get("clones"), start=start, today=today)
    frecording = dict(bfiles.load_draft(st).get("recording") or {})

    # 6. The fit per pool, on today's data so far; a pool with no data in
    #    the last 24 hours cannot be fitted and leaves the bundle.
    from ascender.rules import costdraft, onboard
    hours = dict(got.get("hours") or {})
    fitted: dict[str, dict[str, Any]] = {}
    no_data: list[str] = []
    for pid in cluster.pool_ids():
        if hours.get(pid) is None:
            no_data.append(pid)
            continue
        res = onboard.onboard(st, pid, so_far=True)
        folder = Path(res.folder)
        _apply_rule_offs(folder, pid, answers)
        fitted[pid] = {"folder": folder, "text": (folder / "fitted.yaml").read_text(
            encoding="utf-8")}

    # 7. The goals: the starter goals, with the metric pick and the
    #    missed-today flags from the capture. The EPP's own TTFT histogram is
    #    asked here (one range question per namespace, inside yes 1): the
    #    capture's export list comes from the rule library, which reads
    #    vLLM's own TTFT, so it cannot answer this.
    from ascender import objective
    ttft_seen = _epp_ttft_asked(st, cluster, str(got.get("moment")))
    goal_notes: list[str] = []
    goal_docs: dict[str, Any] = {}
    missed: dict[str, list[dict[str, Any]]] = {}
    # Waste is on by default, at the lowest priority (#491); a pool whose
    # goals drop `waste` gets no key, so nobody has decided for it yet.
    waste_left: list[str] = []
    overrides = dict(answers.get("goals") or {})
    for p in cluster.pools:
        goals_, notes = _starter_goals_for(p, ttft_seen.get(p.namespace))
        over = overrides.get(p.id) or {}
        goals_ = _apply_goal_overrides(p.id, goals_, over)
        if over.get("priorities"):
            goal_docs[p.id] = {"priorities": list(over["priorities"]), "goals": goals_}
        else:
            goal_docs[p.id] = {"goals": goals_}
        if objective.WASTE in (over.get("drop") or []):
            waste_left.append(p.id)
        else:
            goal_docs[p.id]["waste"] = objective.waste_key(objective.WASTE_ON)
        goal_notes += [f"pool {p.id}: {n}" for n in notes]
        rows = _goal_rows(p, cluster, series, capture_day, goals_)
        missed[p.id] = [r for r in rows if r.get("result") == "missed"]
    said: list[str] = []
    # drafted_at is the capture's moment, so a redraft of the same capture
    # drafts the same bytes and the bundle code stays put until something
    # the owner changed changes.
    objective.draft(st, {"pools": goal_docs}, now=str(got.get("moment")), said=said,
                    source="fast path")

    # 8. The cost models: every owner value empty unless --set filled it.
    cost_plans: dict[str, dict[str, Any]] = {}
    from ascender.bootstrap import cost as bcost
    for pid in fitted:
        costdraft.draft(st, pid, so_far=True)
        cost_plans[pid] = bcost.plan(st, pid, _cost_sets(answers, pid))

    # 9. The guard and the skill links: what the host can hold.
    from ascender.bootstrap import baselines as bbaselines, guard
    left = list(answers.get("leave") or [])
    host = str(ev["detail"]["host"])
    parts: list[dict[str, Any]] = []
    if host == "other":
        disc["notes"].append("the guard stays a step for the owner: Ascender cannot write "
                             "another host's rules; say so after yes 2 with `ascender "
                             "bootstrap guard --host other --owner-set-up`")
    else:
        gplan = guard.plan(ws, host)
        if gplan["after"] is not None:
            parts.append({"name": "guard", "kind": "guard", "host": host,
                          "sha256": str(gplan["sha256"]), "add": list(gplan["add"])})
    from ascender import skill_links
    splan = skill_links.preview(workspace=ws, environ=environ)
    if splan["todo"]:
        # The pending link paths are frozen in the part, so a write that
        # stops part way (some links made) resumes with the same code: the
        # remainder is checked as a subset of them, not as the same plan.
        parts.append({"name": "skills", "kind": "skills", "sha256": str(splan["sha256"]),
                      "todo": skill_links_todo(splan)})
    parts.append({"name": "cluster.yaml", "kind": "discover", "sha256": disc["sha256"],
                  "draft": f"{ROOT}/{STAGE}/cluster-discover/draft/cluster.yaml"})
    parts.append({"name": "files", "kind": "files", "sha256": fdraft["sha256"],
                  "files": list(fdraft["files"])})
    for pid, f in fitted.items():
        parts.append({"name": f"fit:{pid}", "kind": "adopt", "pool": pid,
                      "draft": str(f["folder"].relative_to(ws)),
                      "sha256": _sha_text(f["text"])})
    baselines_texts = {pid: bbaselines.text_for(pid) for pid in cluster.pool_ids()}
    bsha = _sha_text(json.dumps({pid: _sha_text(t) for pid, t in baselines_texts.items()},
                                sort_keys=True))
    # Per-pool shas, so a write that stops part way (some files made)
    # resumes with the same code: the remainder is checked per pool.
    parts.append({"name": "baselines", "kind": "baselines", "sha256": bsha,
                  "pools": list(baselines_texts),
                  "files": {pid: _sha_text(t) for pid, t in baselines_texts.items()}})
    if "goals" not in left:
        otext = (st / "objective.yaml").read_text(encoding="utf-8")
        parts.append({"name": "goals", "kind": "objective", "sha256": _sha_text(otext)})
    for pid, cp in cost_plans.items():
        if "cost" in left or pid not in fitted:
            continue
        parts.append({"name": f"cost:{pid}", "kind": "cost", "pool": pid,
                      "sha256": str(cp["sha256"]), "set": list(cp.get("set") or [])})
    code_doc = {"parts": [{"name": p["name"], "sha256": p["sha256"]} for p in parts],
                "left": left, "cluster_id": ev["detail"]["cluster_id"],
                "workspace": str(ws)}
    if disc["kept"]:
        code_doc["kept"] = kept_for_code(disc["kept"])
    code = _sha_text(json.dumps(code_doc, sort_keys=True))[:CODE_LEN]
    _save_answers(ws, answers)
    bundle = {"schema": SCHEMA_BUNDLE, "at": at or ledger.now_text(), "by": str(by).strip(),
              "code": code, "host": host, "cluster_id": ev["detail"]["cluster_id"],
              "workspace": str(ws), "parts": parts, "left": left,
              "no_data": no_data, "joined": disc["joined"]}
    if disc["kept"]:
        bundle["overlaps_kept"] = disc["kept"]
    fileio.atomic_write_text(bundle_path(ws), json.dumps(bundle, indent=2, sort_keys=True)
                             + "\n")
    summary = _summary(ws, bundle, disc, fdraft, frecording, fitted, cost_plans, missed,
                       goal_notes, no_data, hours, start, answers, said,
                       waste_left=waste_left)
    return {"state": "drafted", "code": code, "bundle": bundle, "summary": summary,
            "parts": part_names(bundle), "joined": disc["joined"], "no_data": no_data}


def _starter_goals_for(pool: Any, seen: Optional[bool]) -> tuple[list[dict[str, Any]],
                                                                 list[str]]:
    """The starter goals for one pool, with the TTFT metric picked from what
    the draft asked (the stored days say nothing yet on a fresh cluster)."""
    from ascender import objective
    goals_ = [dict(g) for g in objective.STARTER_GOALS]
    if seen is False:
        goals_[0] = dict(objective.VLLM_TTFT_GOAL)
        return goals_, [f"the capture shows the router serves requests but sends no "
                        f"{objective.EPP_TTFT}, so the TTFT goal reads vLLM's own histogram, "
                        "for the whole pool. It can't be split by priority band"]
    if seen is None:
        return goals_, ["no request went through the EPP in the capture, so it is not known "
                        f"whether the router sends {objective.EPP_TTFT}; if it does not, "
                        "change the metric later (`ascender objective change`)"]
    return goals_, []


def _apply_goal_overrides(pid: str, goals_: list[dict[str, Any]],
                          over: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The owner's plain-words tweaks, from the stage's answers file."""
    targets = dict(over.get("targets") or {})
    drop = set(over.get("drop") or [])
    out = []
    for g in goals_:
        if g["id"] in drop:
            continue
        if targets.get(g["id"]):
            g = dict(g, target=str(targets[g["id"]]))
        out.append(g)
    out += [dict(g) for g in over.get("add") or []]
    if not out:
        raise FastError(f"pool {pid} would have no goal left; keep at least one, or leave the "
                        "goals part to the interview (--leave goals)")
    return out


def _apply_rule_offs(folder: Path, pid: str, answers: Mapping[str, Any]) -> None:
    """The owner's `--rule-off P:X`, written into the pool's draft fit."""
    offs = [x.split(":", 1) for x in answers.get("rule_offs") or []]
    mine = {r.strip() for p, r in offs if p.strip() == pid and r.strip()}
    if not mine or not folder.is_dir():
        return
    p = folder / "fitted.yaml"
    doc = yaml.safe_load(p.read_text(encoding="utf-8"))
    rules = ((doc.get("pools") or {}).get(pid) or {}).get("rules") or {}
    for r in mine:
        if r not in rules:
            raise FastError(f"--rule-off {pid}:{r}: the fit has no rule {r}")
        rules[r]["state"] = "off"
        rules[r]["why"] = "Turned off by the owner at setup (the fast path's tweak)."
    text = yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)
    yaml.safe_load(text)
    fileio.atomic_write_text(p, text)


def _fit_words(fitted_text: str) -> list[str]:
    """The fit in plain words: which rules are on, off (metric missing) or
    blind, and the metrics stuck at zero."""
    doc = yaml.safe_load(fitted_text) or {}
    out: list[str] = []
    for pid, entry in (doc.get("pools") or {}).items():
        counts: dict[str, int] = {}
        per: list[str] = []
        for rid, r in (entry.get("rules") or {}).items():
            state = str(r.get("state") or "?")
            counts[state] = counts.get(state, 0) + 1
            why = " ".join(str(r.get("why") or "").split())
            if state == "off":
                per.append(f"off: {rid} ({why})")
            elif state == "blind":
                per.append(f"blind: {rid} ({why})")
            elif "stuck at zero" in why or "flat at zero" in why:
                per.append(f"on, but its metric is stuck at zero in a few hours of data: "
                           f"{rid}")
        out.append(f"{pid}: {counts.get('on', 0)} on, {counts.get('off', 0)} off, "
                   f"{counts.get('blind', 0)} blind")
        out.extend(f"  {line}" for line in per)
    return out


def _summary(ws: Path, bundle: Mapping[str, Any], disc: Mapping[str, Any],
             fdraft: Mapping[str, Any], frecording: Mapping[str, Any],
             fitted: Mapping[str, Mapping[str, Any]],
             cost_plans: Mapping[str, Mapping[str, Any]],
             missed: Mapping[str, list[Mapping[str, Any]]], goal_notes: Sequence[str],
             no_data: Sequence[str], hours: Mapping[str, Any], start: Optional[str],
             answers: Mapping[str, Any], said: Sequence[str],
             waste_left: Sequence[str] = ()) -> list[str]:
    """The plain-words summary the owner says yes 2 to."""
    cluster = disc["cluster"]
    out: list[str] = []
    joined = {j["id"]: j for j in disc["joined"]}
    for p in cluster.pools:
        bits = [f"Pool {p.id} (namespace {p.namespace}"]
        if p.model:
            bits.append(f"model {p.model}")
        if p.expected_servers is not None:
            bits.append(f"{p.expected_servers} servers")
        if p.expected_pods:
            bits.append("pods " + ", ".join(f"{v} {k}" for k, v in p.expected_pods.items()))
        mine = [e for e in disc["epps"] if e["pool"] == p.id]
        if mine:
            bits.append("EPPs " + ", ".join(f"{e['name']} ({e['role']})" for e in mine))
        out.append(", ".join(bits) + ").")
        if p.id in joined:
            out.append(f"  InferencePools {' and '.join(joined[p.id]['inference_pools'])} are "
                       "drafted as this one pool: a prefill/decode pair behind two routers. "
                       "Say the word and it is split into two.")
    if disc.get("draft_notes"):
        out.append("")
        out.append("Notes from the cluster draft (also in its draft.json):")
        out.extend(f"  - {n}" for n in disc["draft_notes"])
    out.append("")
    out.append("The fit, on today's data so far (a few hours; the refit offers at the first "
               "full day and day 7 suggest a better one):")
    for pid, f in fitted.items():
        for line in _fit_words(f["text"]):
            if line.startswith(f"{pid}:"):
                out.append(f"  {line}")
    for pid in no_data:
        out.append(f"  pool {pid} has no data in the last 24 hours (scaled to zero?), so it "
                   "cannot be fitted: it leaves the bundle and stays onboarding; its fit and "
                   "cost steps stay as today's")
        offs = [x for x in answers.get("rule_offs") or [] if x.partition(":")[0].strip() == pid]
        if offs:
            out.append(f"    its rule-offs ({', '.join(offs)}) are not applied: there is no fit "
                       "to turn them off in. They stay in the answers file, and a later draft "
                       "that can fit the pool applies them")
    out.append("")
    out.append("The goals: the starter goals, with their targets unchanged. They are "
               "starting points, not targets from your data; change any of them now, or "
               "later with `ascender objective change` (a draft, the old and new side by "
               "side, then your yes).")
    for n in goal_notes:
        out.append(f"  - {n}")
    for pid, rows in missed.items():
        for r in rows:
            out.append(f"  pool {pid}: on today's data so far, {r.get('id')} is "
                       f"{r.get('value_text') or r.get('value')}, so this goal would be "
                       f"missed (target {r.get('target')}); the target does not move")
    left = list(bundle.get("left") or [])
    if "goals" in left:
        out.append("  The goals are left to the interview: after yes 2, the skill asks about "
                   "them as today.")
    else:
        waste_on = [p.id for p in cluster.pools if p.id not in waste_left]
        if waste_on:
            out.append("  Waste is a goal for " + ", ".join(waste_on) + ": the lowest "
                       "priority, with no number. Ascender lists the waste it finds; the number "
                       "of servers may change and no spare is kept. Say so to drop it.")
        for pid in waste_left:
            out.append(f"  pool {pid}: waste is left out, as you said; turn it on later with "
                       "`ascender objective change`")
    out.append("")
    out.append("Left at a default:")
    if not answers.get("clones"):
        out.append("  - no clones in repos.yaml yet; add one by hand later")
    empty = [pid for pid, cp in cost_plans.items() if cp.get("empty")]
    if empty:
        out.append("  - cost values empty for " + ", ".join(empty) + ", so headroom gives "
                   "tokens only, no dollars or GPU-hours")
    rec = frecording
    out.append(f"  - recording starts {rec.get('start')} "
               + ("(the first finished day)" if start == "first" else
                  f"({rec.get('days')} finished day(s) back, never before what Prometheus "
                  "holds)"))
    out.append(f"  - the workspace folder {bundle.get('workspace')}")
    from ascender.bootstrap import files as bfiles
    drafted = [n for p in bundle["parts"] if p["name"] == "files" for n in p.get("files") or []]
    if bfiles.WATCH_ONLY in drafted:
        out.append("  - four new checks (SLO, traffic shape, stalls, routers) open findings "
                   "from day one (rules/watch-only.yaml); take one out of turned_on there "
                   "to turn it off. The tier and busy-period checks only watch for now. "
                   "After a week, one inbox item shows what each found and asks which to "
                   "keep on")
    if bfiles.SHAPE in drafted:
        out.append("  - shape.yaml with the cautious default bands for every pool (2x for "
                   "the peak rate and the p95 sizes, 15 points for the tier and model mix)")
    if "cost" in left:
        out.append("  - the cost models are left to the interview (--leave cost)")
    out.append("")
    guard_part = [p for p in bundle["parts"] if p["name"] == "guard"]
    if guard_part:
        out.append(f"The guard: {len(guard_part[0]['add'])} rule(s) added to the host's own "
                   "guard file. `ascender bootstrap guard --host "
                   f"{bundle.get('host')}` shows them in full.")
    skills_part = [p for p in bundle["parts"] if p["name"] == "skills"]
    if skills_part:
        out.append("The skill links: the usual folders (~/.agents/skills always, "
                   "~/.claude/skills when it is there). `ascender skills link` shows them "
                   "in full.")
    if bundle.get("host") == "other":
        out.append("The guard stays a step for you: Ascender cannot write another host's "
                   "rules. Set them up, then say so with `ascender bootstrap guard --host "
                   "other --owner-set-up`.")
    for n in said:
        out.append(f"  (note: {n})")
    return out


# --------------------------------------------------------------------------- #
# Yes 2: the one approval
# --------------------------------------------------------------------------- #



def skill_links_todo(plan: Mapping[str, Any]) -> list[str]:
    """The paths of the links a skill-links plan would still make or fix
    (frozen in the bundle's skills part, so a part-written run resumes)."""
    from ascender import skill_links
    return [str(e.get("path")) for fp in plan.get("folders") or []
            for e in fp.get("entries") or []
            if e.get("kind") in skill_links.TODO and not e.get("by_hand")]


def _part_state(ws: Path, bundle: Mapping[str, Any], part: Mapping[str, Any],
                answers: Mapping[str, Any]) -> str:
    """`done` (already written with the same sha256), `todo` (its sha256
    still matches), or raises FastError naming the part that changed."""
    name, sha, kind = part["name"], part["sha256"], part["kind"]
    st = stage(ws)
    if kind in ("adopt", "baselines", "cost") and not (ws / "cluster.yaml").is_file():
        return "todo"            # the discover part writes it just before
    if kind == "guard":
        from ascender.bootstrap import guard
        # "owner": Ascender's own rules are all written; only the rules
        # the host can't hold are left, and those are the owner's (Codex).
        if guard.check(ws, str(part["host"]))["state"] in ("done", "owner"):
            return "done"
        if str(guard.plan(ws, str(part["host"]))["sha256"]) != sha:
            raise FastError(f"the guard part changed since the owner's yes")
    elif kind == "skills":
        from ascender import skill_links
        p = skill_links.preview(workspace=ws)
        if not p["todo"]:
            return "done"
        if str(p["sha256"]) != sha and not set(skill_links_todo(p)) <= set(part.get("todo")
                                                                           or ()):
            # Some links may already be made by a run that stopped part way:
            # what is left must still be a subset of what was approved.
            raise FastError("the skill links part changed since the owner's yes")
    elif kind == "discover":
        if (ws / "cluster.yaml").is_file():
            if _sha((ws / "cluster.yaml").read_bytes()) == sha:
                return "done"
            raise FastError("cluster.yaml already exists and is not the draft; nothing was "
                            "written")
        got = _sha((st / "cluster-discover" / "draft" / "cluster.yaml").read_bytes())
        if got != sha:
            raise FastError("the cluster.yaml part changed since the owner's yes")
    elif kind == "files":
        from ascender.bootstrap import files as bfiles
        try:
            meta = bfiles.load_draft(st)
        except (bfiles.FilesError, OSError, ValueError):
            raise FastError("the files draft is not the one the owner approved") from None
        if str(meta["sha256"]) != sha:
            raise FastError("the files part changed since the owner's yes")
        have = [n for n in bfiles.FILES if (ws / n).exists()]
        if set(meta["files"]) <= set(have):
            return "done"
    elif kind == "adopt":
        got = _sha((ws / str(part["draft"]) / "fitted.yaml").read_bytes())
        if got != sha:
            raise FastError(f"the fit draft for pool {part['pool']} changed since the "
                            "owner's yes")
        from detectors.core import facts
        try:
            entry = facts.load_fitting(ws, str(part["pool"]))
            drafted = yaml.safe_load((ws / str(part["draft"]) / "fitted.yaml")
                                     .read_text(encoding="utf-8"))
            mine = (drafted.get("pools") or {}).get(str(part["pool"])) or {}
            if (entry.rules or {}) and set((entry.rules or {})) >= set(mine.get("rules") or {}):
                return "done"            # every drafted rule is in the fit already
        except Exception:  # noqa: BLE001 - not fitted yet is the normal case
            pass
    elif kind == "baselines":
        from ascender.bootstrap import baselines as bbaselines
        p = bbaselines.plan(ws)
        if not p["todo"]:
            return "done"
        files = dict(part.get("files") or {})
        for pid, text in p["todo"].items():
            # A run that stopped part way leaves the rest still to write: it
            # is progress, not a change, when each remaining file is the one
            # the owner approved.
            if files.get(pid) != _sha_text(text):
                raise FastError("the baselines part changed since the owner's yes")
        if not files:
            raise FastError("the baselines part changed since the owner's yes")
    elif kind == "objective":
        from ascender import objective
        old = objective.load(ws)
        if old is not None and old.get("status") == "confirmed":
            return "done"
        got = _sha((st / "objective.yaml").read_bytes())
        if got != sha:
            raise FastError("the goals part changed since the owner's yes")
    elif kind == "cost":
        from ascender.bootstrap import cost as bcost
        p = bcost.plan(ws, str(part["pool"]), _cost_sets(answers, str(part["pool"])),
                       drafts_ws=st)
        if p["state"] == "there":
            return "done"
        if str(p["sha256"]) != sha:
            raise FastError(f"the cost model for pool {part['pool']} changed since the "
                            "owner's yes")
    return "todo"


def approve(ws: Path, *, digest: str, who: str, quote: str,
            environ: Optional[Mapping[str, str]] = None, at: Optional[str] = None,
            now: Optional[datetime] = None, pause_s: float = 0.5,
            build: Any = None, out: Any = print) -> dict[str, Any]:
    """Yes 2: write every part through today's writers, record the
    `fast-approved` event, and name the command for the second capture
    (`capture`). A part that fails stops the write; what was written stays,
    and the same code resumes. `pause_s`, `build` and `out` are kept for old
    callers; the capture takes its own."""
    from ascender import cluster_change
    unattended.refuse_if_set("the fast path's write yes", environ)
    try:
        who = cluster_change._person(who, "the fast path's write yes")
    except cluster_change.ClusterChangeError as exc:
        raise FastError(str(exc)) from None
    ws = Path(ws).expanduser().resolve()
    bundle = _load_bundle(ws)
    code = str(bundle["code"])
    want = str(digest or "").strip().lower()
    if len(want) < CODE_LEN or not code.startswith(want):
        raise FastError(f"the bundle's short code is {code}, the answer names {want or 'none'}; "
                        "show the owner the draft again (`ascender bootstrap fast draft`)")
    from ascender import owner_words
    has_code = owner_words.check(code, quote, FastError)
    if (ws / "cluster.yaml").exists() and "cluster.yaml" not in part_names(bundle):
        raise FastError("the bundle has no cluster.yaml part, but the workspace has one; "
                        "nothing was written")
    answers = _answers(ws)
    st = stage(ws)
    states: dict[str, str] = {}
    for p in bundle["parts"]:
        try:
            states[p["name"]] = _part_state(ws, bundle, p, answers)
        except FastError:
            raise
        except Exception as exc:  # noqa: BLE001 - a part that cannot be checked is a stop
            raise FastError(f"the {p['name']} part could not be checked: "
                            f"{' '.join(str(exc).split())}; nothing was written. Draft again, "
                            "and show the owner the new code") from exc
    written: list[str] = []
    host = str(bundle.get("host"))

    def _write(name: str, kind: str, run) -> None:
        if states[name] == "done":
            written.append(name)
            return
        try:
            run()
        except FastError:
            raise
        except unattended.Refused:
            raise
        except Exception as exc:  # noqa: BLE001 - one part failing stops the write
            raise FastError(f"the {name} part failed: {' '.join(str(exc).split())}. What was "
                            "written stays; run approve again with the same code to go on") \
                from exc
        written.append(name)

    from ascender import skill_links
    from ascender.bootstrap import baselines as bbaselines, cost as bcost, \
        files as bfiles, guard
    from ascender.cluster_discover import approve as cd_approve
    from ascender.rules import adopt as radopt
    order = [p for p in bundle["parts"]]
    for part in order:
        name, kind = part["name"], part["kind"]
        if kind == "guard":
            _write(name, kind, lambda: guard.write(ws, str(part["host"]), bundle=bundle,
                                                   who=who, quote=f"fast path {code}",
                                                   environ=environ, at=at))
        elif kind == "skills":
            _write(name, kind, lambda: skill_links.write(
                workspace=ws, event_workspace=ws, bundle=bundle, who=who,
                quote=f"fast path {code}", environ=environ, at=at))
        elif kind == "discover":
            _write(name, kind, lambda: cd_approve(ws, bundle=bundle, draft_ws=st, who=who,
                                                  quote=f"fast path {code}", environ=environ,
                                                  at=at))
        elif kind == "files":
            _write(name, kind, lambda: bfiles.approve(ws, bundle=bundle, draft_ws=st, who=who,
                                                      quote=f"fast path {code}",
                                                      environ=environ, at=at))
        elif kind == "adopt":
            _write(name, kind, lambda: radopt.adopt(
                ws, pool=str(part["pool"]), folder=str(part["draft"]), who=who,
                source="chat", bundle=bundle, at=at, environ=environ))
        elif kind == "baselines":
            _write(name, kind, lambda: bbaselines.write(ws, bundle=bundle, who=who,
                                                        quote=f"fast path {code}",
                                                        environ=environ, at=at))
        elif kind == "objective":
            def _goals() -> None:
                from ascender import objective
                text = (st / "objective.yaml").read_text(encoding="utf-8")
                objective.confirm(ws, bundle=bundle, who=who, quote=f"fast path {code}",
                                  draft_text=text if not (ws / "objective.yaml").exists()
                                  else None, environ=environ, at=at)
            _write(name, kind, _goals)
        elif kind == "cost":
            def _cost() -> None:
                bcost.write(ws, str(part["pool"]), _cost_sets(answers, str(part["pool"])),
                            bundle=bundle, drafts_ws=st, who=who,
                            quote=f"fast path {code}", environ=environ, at=at)
            _write(name, kind, _cost)
    # Each set the owner said to keep as separate pools, with their name and
    # words (issue #421): the daily check reads it and writes no card for it.
    # (a literal for the report's event-name scan: changes.pools.KEPT)
    kept_evs = [ledger.make("pool-overlap-kept", who=str(k["who"]), source="chat",
                            cluster_id=bundle.get("cluster_id"), pool_id=ledger.CLUSTER,
                            at=at or ledger.now_text(), key=[k["set"], k["who"], k["quote"]],
                            detail={"set": k["set"], "namespace": k["namespace"],
                                    "inference_pools": list(k["inference_pools"]),
                                    "servers": k.get("servers"), "who": k["who"],
                                    "quote": k["quote"], "said_at": k.get("at"),
                                    "bundle": code, "approved_by": who})
                for k in bundle.get("overlaps_kept") or []]
    if kept_evs:
        ledger.append(ledger.workspace_events(ws), kept_evs)
    # A literal for the report's event-name scan (fastscope.APPROVED).
    ev = ledger.make("fast-approved", who=who, source="chat",
                     cluster_id=bundle.get("cluster_id"),
                     pool_id=ledger.CLUSTER, at=at or ledger.now_text(),
                     detail={"code": code, "quote": str(quote), "who": who,
                             "reply_has_code": has_code,
                             "parts": [{"name": p["name"], "sha256": p["sha256"]}
                                       for p in bundle["parts"]],
                             "left": list(bundle.get("left") or []),
                             "files": {p["name"]: p["sha256"] for p in bundle["parts"]}})
    ledger.append(ledger.workspace_events(ws), [ev])

    # The second capture is a command of its own (`fast capture`, issue
    # #424): this one returns once the files and the event are written, so
    # an agent cut off during a long capture still sees the yes went through.
    return {"state": "written", "code": code, "parts": written, "event": ev["event_id"],
            "capture": None, "capture_words": _capture_next(ws, now),
            "left": list(bundle.get("left") or []),
            "waits": _after_words(ws, now)}


def _capture_cmd(ws: Path) -> str:
    return f"ascender bootstrap fast capture --workspace {shlex.quote(str(ws))}"


def _capture_next(ws: Path, now: Optional[datetime]) -> list[str]:
    """What yes 2 says about the second capture: the command to run, or,
    once the read yes ran out, the new yes it needs."""
    reads = reads_event(ws)
    if reads is None or _ran_out(reads, now):
        return ["the second capture needs a new read yes: run `ascender record so-far` (it "
                "shows what it reads and a short code), and the owner says yes to it"]
    until = _parse_at(reads.get("at")) + timedelta(hours=HOURS)
    return [f"next, the second capture (today's data again, so the rules run on it): "
            f"`{_capture_cmd(ws)}`. The read yes covers it until "
            f"{until.strftime('%Y-%m-%dT%H:%M UTC')}; it can take a while, and running it "
            "again after a stop is safe"]


def capture(ws: Path, *, now: Optional[datetime] = None,
            environ: Optional[Mapping[str, str]] = None, pause_s: float = 0.5,
            build: Any = None, out: Any = print) -> dict[str, Any]:
    """The second capture, after yes 2: today's data again on the real
    workspace, now that the pools are watched, so the rules run on it. It
    runs under the owner's read yes (yes 1), with its scope and its expiry,
    and only once yes 2 is recorded. A stop part way leaves the last
    capture in place (`so_far.capture`), so running it again is safe."""
    from ascender.recorder import so_far
    unattended.refuse_if_set("the fast path's second capture", environ)
    ws = Path(ws).expanduser().resolve()
    if approved_event(ws) is None:
        raise FastError("the bundle is not approved yet (yes 2): the second capture comes "
                        "after `ascender bootstrap fast approve`; nothing was read")
    reads = reads_event(ws)
    if reads is None or _ran_out(reads, now):
        raise FastError("the fast path's read yes ran out, so it does not cover the second "
                        "capture; nothing was read. Run `ascender record so-far` (it shows "
                        "what it reads and a short code), and the owner says yes to it")
    kw: dict[str, Any] = {}
    if build is not None:
        kw["build"] = build
    try:
        got = so_far.capture(ws, who=str(reads.get("who") or ""), covered_by=reads, now=now,
                             environ=environ, pause_s=pause_s, out=out, **kw)
    except unattended.Refused:
        raise
    except Exception as exc:  # noqa: BLE001 - a failed capture is a stop, said in words
        raise FastError(f"the second capture failed: {' '.join(str(exc).split())}. "
                        "Everything the owner approved is written; run "
                        f"`{_capture_cmd(ws)}` again once Prometheus answers") from exc
    words = [f"today's data so far was captured again ({got['moment']}), and the rules ran "
             "on it:"]
    pool_ids = [p["id"] for p in (yaml.safe_load(
        (ws / "cluster.yaml").read_text(encoding="utf-8")) or {}).get("pools") or []]
    for pid in pool_ids:
        verdicts = so_far.verdicts(ws, pid)
        flags = [v for v in verdicts if v.get("verdict") in ("warn", "crit")]
        if not verdicts:
            words.append(f"  pool {pid}: the rule pack gave no verdict on it")
        elif not flags:
            words.append(f"  pool {pid}: every rule is ok ({len(verdicts)} rule(s) judged)")
        else:
            words.append(f"  pool {pid}: " + "; ".join(
                f"{v.get('verdict')}: {v.get('title') or v.get('id')} "
                f"({v.get('value_fmt') or v.get('value')})"
                + (f" {_why_short(v)}" if _why_short(v) else "") for v in flags))
    return {"state": "captured", "capture": got, "words": words}


def _why_short(v: Mapping[str, Any]) -> str:
    why = " ".join(str(v.get("why") or "").split())
    return (why[:160] + "...") if len(why) > 160 else why


def _after_words(ws: Path, now: Optional[datetime]) -> list[str]:
    """What waits after yes 2, and until when, in plain words."""
    from ascender import utc_days
    from ascender.recorder import record
    out: list[str] = []
    today = (now or datetime.now(timezone.utc)).date()
    try:
        probe = record.latest_probe(stage(ws))
    except (OSError, ValueError):
        probe = None
    oldest = str((probe or {}).get("oldest_day_fully_held") or "")
    if not oldest or oldest > (today - timedelta(days=1)).isoformat():
        out.append(f"the first finished day is {today}, which ends "
                   f"{utc_days.clock_words(utc_days.day_end(today))}; until then there is "
                   "no day of record")
    out.append("the first daily run (yours to schedule, phase F of docs/starter/setup.html) "
               "records the days of record and drafts the first baselines from them")
    out.append("the refit offers come at the first full day and day 7, in the inbox")
    return out


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def _workspace(args: Any) -> Optional[Path]:
    from detectors.core import facts
    w = (getattr(args, "workspace", None) or os.environ.get("ASCENDER_WORKSPACE")
         or facts.workspace_here())
    if not w:
        print("STOPPED: give --workspace (or set ASCENDER_WORKSPACE), or run it from "
              "inside the workspace folder")
        return None
    return Path(os.path.expanduser(w)).resolve()


def _run_start(args: Any) -> int:
    w = args.workspace or os.environ.get("ASCENDER_WORKSPACE") or None
    ws = Path(os.path.expanduser(w)).resolve() if w else None
    try:
        res = start(ws, host=args.host, context=args.context, cluster_id=args.cluster_id,
                    token_file=args.token_file, namespaces=args.namespace or (),
                    from_deployments=bool(getattr(args, "from_deployments", False)),
                    digest=args.digest, who=args.who or "",
                    quote=args.quote or "")
        if res["state"] == "preview":
            print(f"the fast path, yes 1 of 2: the reads. Cluster: context {res['context']}, "
                  f"server {res['server']}.")
            print(f"Cluster ID: {res['cluster_id']} (from the server's host name; name "
                  f"another with --cluster-id).")
            print(f"Workspace folder it will make: {res['workspace']}"
                  + (" (the default; name another with --workspace)" if res["workspace"] ==
                     res["default_workspace"] else ""))
            print(f"Prometheus token file it will name: {res['token_file']}"
                  + ("" if res["token"] else " (there, and only you can read it)"))
            for line in res["token"]:
                print(f"  {line}")
            if res.get("namespaces"):
                how = ("the pools come from the EPP deployments' --pool-name arguments; no "
                       "InferencePool is read" if res.get("pools_from") == "deployments"
                       else "InferencePools are listed only there")
                print(f"Namespaces it will look in: {', '.join(res['namespaces'])} ({how})")
            print("It may read, and nothing else:")
            for r in res["reads"]:
                print(f"  - {r}")
            print(f"The yes lasts until yes 2 is done, or {HOURS} hours, whichever comes "
                  "first. Every later read in the fast path checks it.")
            print(f"short code: {res['code']}")
            print("nothing is read until the owner says yes; then the agent passes the code "
                  "itself:")
            # The same find flags, or the code would not match.
            find = ("--from-deployments " if res.get("pools_from") == "deployments" else "") \
                + "".join(f"--namespace {shlex.quote(n)} " for n in res.get("namespaces") or [])
            print(f"  ascender bootstrap fast start --workspace {shlex.quote(res['workspace'])} "
                  f"--host {res['host']} {find}--digest {res['code']} --who <name> "
                  "--quote \"<their words>\"")
            return 0
        print(f"the read yes is recorded (event {res['event']}); the workspace folder is "
              f"{res['workspace']}")
        from ascender import owner_words
        print(owner_words.WARNING)
        for line in res["words"]:
            print(line)
        if res["token"]:
            print("The draft reads Prometheus, so it needs the token file first.")
            for line in res["token"]:
                print(f"  {line}")
        print("next: the pools are listed above; say which to watch (or all of them), then "
              "`ascender bootstrap fast draft --pick namespace/name ...`")
        return 0
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (ValueError, OSError, RuntimeError) as exc:
        # FastError is a ValueError; so is the kubeconfig read's own error
        print(f"STOPPED: {exc}")
        return 1


def _run_draft(args: Any) -> int:
    ws = _workspace(args)
    if ws is None:
        return 2
    try:
        res = draft(ws, by=args.by, picks=args.pick or [], pick_all=args.all,
                    sets=args.set or [], pool=args.pool, rule_offs=args.rule_off or [],
                    drop=args.drop or [], split=args.split or [], clone=args.clone or [],
                    leave=args.leave or [], recapture=args.recapture,
                    overlap=args.overlap or [], who=args.who, quote=args.quote,
                    pause_s=args.pause)
        if res["state"] == "asks":
            n = len(res["asks"])
            print(f"fast draft {ROOT}/{STAGE}/: no bundle code yet. {n} question"
                  f"{'s' if n != 1 else ''} for the owner first, once for each set of "
                  "InferencePools that select the same servers (none has a default):")
            for line in res["questions"]:
                print(line if line.startswith("  ") else f"- {line}")
            print("Ask the owner, then draft again with their answer. Nothing else was "
                  "drafted, and no Prometheus question was sent.")
            return 0
        print(f"fast draft {ROOT}/{STAGE}/ (bundle code {res['code']}): "
              f"{', '.join(res['parts'])}")
        for line in res["summary"]:
            print(line if line.startswith(("Pool ", "The ", "Left ", "InferencePools",
                                           "Notes "))
                  else f"  {line}")
        print()
        print(f"nothing is written until the owner says yes (the agent "
              f"passes {res['code']} with --digest; their reply need not hold it). Then:")
        print(f"  ascender bootstrap fast approve --workspace {shlex.quote(str(ws))} "
              f"--digest {res['code']} --who <name> --quote \"<their words>\"")
        print("to change anything, say it in plain words; the agent redrafts with the "
              "options above and shows a new code")
        return 0
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (ValueError, OSError, RuntimeError) as exc:
        # the fit and cost drafts raise RuntimeError subclasses; the capture
        # raises its own; every one of them is a stop, not a traceback
        print(f"STOPPED: {exc}")
        return 1


def _rule_words(ws: Path) -> list[str]:
    """Where the standing rule stands after yes 2, and how to turn it on: a
    separate yes of its own (owner, 2026-12-17), never part of the bundle."""
    from ascender import standing_rule
    try:
        st = standing_rule.state(ws)
    except standing_rule.RuleError as exc:
        st = {"on": False, "why": f"whether the standing rule is on can't be told ({exc})"}
    if st["on"]:
        return [f"the standing rule: {st['why']}.",
                f"To change it: `ascender standing-rule show --workspace "
                f"{shlex.quote(str(ws))}`, then `set off` or `set on --without STEP`, or the "
                "page's Standing rule tab."]
    return [f"the standing rule: {st['why']}.",
            "To turn it on: `ascender standing-rule set on --workspace "
            f"{shlex.quote(str(ws))}` (shows what turns on and a short code; add "
            "`--without cluster-change` if a pool is often scaled to 0), or the page's "
            "Standing rule tab."]


def _run_approve(args: Any) -> int:
    ws = _workspace(args)
    if ws is None:
        return 2
    try:
        res = approve(ws, digest=args.digest, who=args.who, quote=args.quote,
                      pause_s=args.pause)
        print(f"written, through today's writers: {', '.join(res['parts'])} (event "
              f"{res['event']})")
        from ascender import owner_words
        print(owner_words.WARNING)
        for line in res["capture_words"]:
            print(line)
        for line in res["waits"]:
            print(f"  what waits: {line}")
        if res["left"]:
            print(f"left to the interview: {', '.join(res['left'])} (the skill asks about "
                  "them as today)")
        for line in _rule_words(ws):
            print(line)
        print("next: phase F of docs/starter/setup.html (the schedule) is yours. Until the "
              "daily run is scheduled, Ascender records nothing more by itself.")
        return 0
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"STOPPED: {exc}")
        return 1


def _run_capture(args: Any) -> int:
    ws = _workspace(args)
    if ws is None:
        return 2
    try:
        res = capture(ws, pause_s=args.pause)
    except unattended.Refused as exc:
        print(f"REFUSED: {exc}")
        return 2
    except (ValueError, OSError, RuntimeError) as exc:
        print(f"STOPPED: {exc}")
        return 1
    for line in res["words"]:
        print(line)
    return 0


def run(args: Any) -> int:
    if args.fast_command == "start":
        return _run_start(args)
    if args.fast_command == "draft":
        return _run_draft(args)
    if args.fast_command == "capture":
        return _run_capture(args)
    return _run_approve(args)


def add_parser(sub: Any) -> None:
    p = sub.add_parser("fast", help="the fast path: two yeses (the reads, then every file), "
                                    "drafted into a stage folder")
    fsub = p.add_subparsers(dest="fast_command", required=True)
    c = fsub.add_parser("start", help="yes 1: the reads, listed in full. The preview reads "
                                      "the kubeconfig file only and sends nothing")
    c.add_argument("--workspace", default=None,
                   help="the workspace folder (default: ~/ascender-workspaces/<cluster-id>)")
    c.add_argument("--host", required=True,
                   help="the agent host, for the guard (claude-code, codex or other)")
    c.add_argument("--context", default=None, help="the kubeconfig context to read")
    c.add_argument("--cluster-id", default=None,
                   help="the cluster's name (default: the server's host name)")
    c.add_argument("--namespace", action="append", metavar="NS",
                   help="look in this namespace only (default: InferencePools in every "
                        "namespace); repeat. --from-deployments needs it")
    c.add_argument("--from-deployments", action="store_true",
                   help="find the pools from the EPP deployments' --pool-name arguments, "
                        "not from InferencePools (for an account with no InferencePool "
                        "read); needs --namespace")
    c.add_argument("--token-file", default=None,
                   help="the Prometheus token file's path (default: "
                        "~/.ascender/<cluster-id>-prom-token)")
    c.add_argument("--digest", default=None, help="the reads' short code (12+ characters)")
    c.add_argument("--who", default=None, help="the owner's name")
    c.add_argument("--quote", default=None, help="the owner's reply, word for word, with the "
                                                 "short code")
    c.set_defaults(func=run)
    c = fsub.add_parser("draft", help=f"draft every part into {ROOT}/{STAGE}/ and write "
                                      f"{ROOT}/{BUNDLE} with one short code (writes nothing "
                                      "else)")
    c.add_argument("--workspace", default=None,
                   help="the workspace folder (default: $ASCENDER_WORKSPACE)")
    c.add_argument("--by", required=True, help="who drafts it")
    c.add_argument("--pick", action="append", metavar="NS/NAME",
                   help="an InferencePool to watch, such as shared-serving/alpha-pool; "
                        "repeat (or --all)")
    c.add_argument("--all", action="store_true", help="watch every pool the find saw")
    c.add_argument("--drop", action="append", metavar="POOL",
                   help="stop watching a drafted pool; repeat")
    c.add_argument("--split", action="append", metavar="POOL",
                   help="draft a joined prefill/decode pair as two pools; repeat")
    c.add_argument("--overlap", action="append", metavar="SET=ANSWER",
                   help="the owner's answer for InferencePools that select the same servers, "
                        "as the draft names the set: merge, keep or drop:INFERENCEPOOL; "
                        "repeat. None is the default")
    c.add_argument("--who", default=None,
                   help="the owner's name, for a keep-both answer (--overlap SET=keep)")
    c.add_argument("--quote", default=None,
                   help="the owner's words, word for word, for a keep-both answer")
    c.add_argument("--rule-off", action="append", metavar="POOL:RULE",
                   help="turn one rule off for a pool in the draft fit; repeat (level "
                        "changes wait for the ascender-rule-change skill)")
    c.add_argument("--set", action="append", metavar="KEY=VALUE",
                   help="a cost value for --pool, such as cost.usd_per_gpu_hour=2.5; repeat")
    c.add_argument("--pool", default=None, help="the pool --set is for")
    c.add_argument("--clone", action="append", metavar="NAME=PATH",
                   help="a code repo's local clone for repos.yaml; repeat (default: none)")
    c.add_argument("--leave", action="append", metavar="PART",
                   help=f"leave a part to the interview after yes 2: {', '.join(LEAVEABLE)}")
    c.add_argument("--recapture", action="store_true",
                   help="capture today's data so far again, in place of reusing the day's "
                        "capture")
    c.add_argument("--pause", type=float, default=0.5,
                   help="seconds between Prometheus questions (default 0.5; shorter only "
                        "when cluster.yaml's prometheus.min_pause_s allows it)")
    c.set_defaults(func=run)
    c = fsub.add_parser("approve", help="yes 2: write every part through today's writers "
                                        "and name the command for the second capture")
    c.add_argument("--workspace", default=None,
                   help="the workspace folder (default: $ASCENDER_WORKSPACE)")
    c.add_argument("--digest", required=True, help="the bundle's short code (12+ characters)")
    c.add_argument("--who", required=True, help="the owner's name")
    c.add_argument("--quote", required=True, help="the owner's reply, word for word, with the "
                                                  "short code")
    c.add_argument("--pause", type=float, default=0.5,
                   help="kept for old commands; approve sends no Prometheus question now "
                        "(the second capture takes its own --pause)")
    c.set_defaults(func=run)
    c = fsub.add_parser("capture", help="after yes 2: capture today's data again on the "
                                        "workspace so the rules run, under the read yes, and "
                                        "say what they found")
    c.add_argument("--workspace", default=None,
                   help="the workspace folder (default: $ASCENDER_WORKSPACE)")
    c.add_argument("--pause", type=float, default=0.5,
                   help="seconds between Prometheus questions (default 0.5; shorter only "
                        "when cluster.yaml's prometheus.min_pause_s allows it)")
    c.set_defaults(func=run)

"""Which repo a case's code lives in, and which commit the pool runs
(plan Phase 4, Open).

The workspace's `repos.yaml` names each code repo, its local clone or its
URL (or both), and the components it holds:

    clones_dir: <folder>             # optional; default <workspace>/clones
    repos:
      - name: <repo>                 # the repo's name, as its origin remote ends
        clone: <path to a local clone>   # optional when url is given
        url: <the repo's URL>            # optional when clone is given
        components: [<component>, ...]
        pools: [<pool>, ...]         # optional: the entry is used for these pools only

Each name is used once. Several entries may hold the same component (a
team's fork, and the upstream project it was forked from, say): they are
the component's sources, tried in file order (`repos_for`). An entry with
`pools:` is a source for those pools only; an entry without is a source
for every pool. So a pool listed first in its own entry tries that entry
first, then the shared ones. A release tag or a commit is looked for in
each source in turn, in its own clone and on its own `origin`; the first
that has it wins, and the sources after it are not asked. The finding's
checkout is made from that source's clone, and the result names it. The
owner is asked only when no source has it, and the question says what
each source said. The question's key names the first source
(`commit:<first>`); a commit the owner gave under any source's name
counts.

When the named clone is a git clone, it is used, and a commit it lacks is
fetched from its `origin` by sha (objects only: no branch, tag or setting
of the owner's clone changes; ascender.checkouts). When it is not there,
or no clone is named, Ascender uses its own bare clone of `url`, at
`<clones_dir>/<name>.git`, and makes it the first time it is needed. It
never makes a clone anywhere else, so it never writes in the owner's
folders. `clones_dir` is relative to the workspace unless absolute; the
folder holds a `.gitignore` of `*`, so the workspace's git never takes in
a clone. Neither a usable clone nor a URL: the owner is asked.

A case's components come from its signals (each rule-pack signal names
one), or from the agent when it opens the case.

The commit a pool runs, for one repo, in this order:

1. a value the owner supplied for this case (an answered blind-spot item),
   or for another finding of the same pool with the same baseline day (the
   pool ran the same code for both, so one answer serves every such
   finding);
2. the workspace's `supplied-versions.yaml` ({component, value, date, note});
3. for the router (`epp`): the build-info metric the daily run records
   (`versions.epp_info`), for the pool's active EPP, on the case's
   baseline day. That is measured.
4. for vLLM: the version the servers' own logs named (`vllm_info` in the
   day's versions.json, ascender.collect.vllm_info), on the baseline day.
   A day recorded before that was read counts too when its server images
   have the same digests as images read later (`image-versions.json`):
   the same digest is the same build. An upstream vLLM image whose tag is
   a release (`vllm/vllm-openai:v0.27.1`) names its version by the tag,
   when no log did. The version gives the commit
   (`+g<sha>`) or the release tag (`v0.11.0`, looked up in the clone or
   on its origin). That is measured.

Read on another day, it is **inferred**: the pool may have run something
else on the baseline day. Only days whose snapshot is complete (it has a
`snapshot.json`) are read at all. An inferred or missing commit is a blind
spot: Open asks the owner and waits. It is never guessed.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

import yaml

from ascender import checkouts
from ascender.collect import vllm_info
from detectors.core import scope

REPOS_FILE = "repos.yaml"
CLONES_DIR = "clones"
REPO_NAME = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,99}$")
SUPPLIED_FILE = "supplied-versions.yaml"
EPP_INFO_LABEL = "versions.epp_info"
COMMIT = re.compile(r"^[0-9a-f]{7,40}$")


class VersionError(ValueError):
    pass


def _repos_doc(ws: Path) -> dict[str, Any]:
    p = Path(ws) / REPOS_FILE
    if not p.is_file():
        return {}
    doc = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    if not isinstance(doc, Mapping):
        raise VersionError(f"{p}: not a mapping")
    return dict(doc)


def load_repos(ws: Path) -> list[dict[str, Any]]:
    """[{name, clone, url, components, pools}], in file order; `clone` or
    `url` may be None, not both. `pools` is None when the entry serves every
    pool."""
    p = Path(ws) / REPOS_FILE
    out = []
    for r in _repos_doc(ws).get("repos") or []:
        if not isinstance(r, Mapping) or not r.get("name") \
                or not (r.get("clone") or r.get("url")):
            raise VersionError(f"{p}: each repo needs a name, and a clone or a url")
        if not REPO_NAME.match(str(r["name"])):
            raise VersionError(f"{p}: repo name {r['name']!r}: letters, digits, `.`, `_` "
                               "and `-` only")
        if any(o["name"] == str(r["name"]) for o in out):
            raise VersionError(f"{p}: repo name {r['name']!r} is used twice; give each entry "
                               "its own name (two sources of one component are two entries "
                               "with the same component)")
        url = str(r["url"]).strip() if r.get("url") else None
        if url and not checkouts.url_ok(url):
            raise VersionError(f"{p}: {r['name']}: url {url!r} is not an https, ssh, git or "
                               "file URL")
        pools = r.get("pools")
        if pools is not None and (not isinstance(pools, list) or not pools
                                  or not all(isinstance(x, str) and x for x in pools)):
            raise VersionError(f"{p}: {r['name']}: pools must be a list of pool names; leave "
                               "it out for an entry every pool uses")
        out.append({"name": str(r["name"]),
                    "clone": str(Path(str(r["clone"])).expanduser()) if r.get("clone") else None,
                    "url": url, "components": [str(c) for c in r.get("components") or []],
                    "pools": [str(x) for x in pools] if pools is not None else None})
    return out


def clones_dir(ws: Path) -> Path:
    """Where Ascender keeps the clones it makes (`clones_dir` in repos.yaml)."""
    v = _repos_doc(ws).get("clones_dir")
    p = Path(str(v)).expanduser() if v else Path(CLONES_DIR)
    return (p if p.is_absolute() else Path(ws) / p).resolve()


def own_clone(ws: Path, name: str) -> Path:
    return clones_dir(ws) / f"{name}.git"


def ensure_clone(ws: Path, repo: Mapping[str, Any]) -> dict[str, Any]:
    """The clone to use for `repo`: {clone, made, note, why}. `clone` is None
    when there is none and none could be made; `why` says why, in fixed
    plain words. `note` says when Ascender's own clone stands in for the one
    repos.yaml names."""
    named = repo.get("clone")
    if named and checkouts.is_clone(named):
        return {"clone": named, "made": False, "note": None, "why": None}
    url = repo.get("url")
    if not url:
        return {"clone": None, "made": False, "note": None,
                "why": (f"{named} (named in {REPOS_FILE} for {repo['name']}) is not a git clone "
                        f"here, and {REPOS_FILE} gives no url for {repo['name']} to clone")}
    own = own_clone(ws, repo["name"])
    note = (f"{named} (named in {REPOS_FILE}) is not a git clone here, so Ascender's own "
            f"clone {own} is used" if named else None)
    if checkouts.is_clone(str(own)):
        have = checkouts.origin_url(str(own))
        if have != url:
            return {"clone": None, "made": False, "note": note,
                    "why": (f"Ascender's own clone {own} fetches from {have}, but "
                            f"{REPOS_FILE} now gives {url} for {repo['name']}; remove {own} "
                            "and it is cloned again")}
        return {"clone": str(own), "made": False, "note": note, "why": None}
    if own.exists():
        return {"clone": None, "made": False, "note": note,
                "why": f"{own} exists and is not a git clone; Ascender leaves it alone"}
    _own_folder(clones_dir(ws))
    got = checkouts.make_clone(url, own)
    if not got["ok"]:
        return {"clone": None, "made": False, "note": note,
                "why": f"Ascender could not clone {url}: {got['why']}"}
    return {"clone": str(own), "made": True, "note": note, "why": None}


def _own_folder(d: Path) -> None:
    """Make Ascender's clones folder, with a `.gitignore` of `*` so the
    workspace's git never takes a clone in."""
    d.mkdir(parents=True, exist_ok=True)
    gi = d / ".gitignore"
    if not gi.exists():
        gi.write_text("# Ascender's own clones (repos.yaml). Never in git.\n*\n",
                      encoding="utf-8")


def case_components(case: Mapping[str, Any]) -> list[str]:
    return sorted({str((s.get("key") or {}).get("component")) for s in case.get("signals") or []
                   if (s.get("key") or {}).get("component")})


def _serves(r: Mapping[str, Any], pool: Optional[str]) -> bool:
    """Whether entry `r` is a source for `pool`. With no pool named, only
    the entries every pool uses."""
    return r.get("pools") is None or (pool is not None and str(pool) in r["pools"])


def repos_for(ws: Path, component: str, pool: Optional[str] = None) -> list[dict[str, Any]]:
    """The sources of `component` for `pool`, in the order they are tried
    (file order)."""
    return [r for r in load_repos(ws) if component in r["components"] and _serves(r, pool)]


def repo_for(ws: Path, component: str, pool: Optional[str] = None) -> Optional[dict[str, Any]]:
    """The first source of `component` for `pool`: its name keys the
    owner's question."""
    got = repos_for(ws, component, pool)
    return got[0] if got else None


def sources_from(ws: Path, repo: Mapping[str, Any], pool: Optional[str],
                 component: Optional[str] = None) -> list[dict[str, Any]]:
    """`repo` and the sources tried after it, for `pool`: the component's
    sources (`component`, else the first of `repo`'s components that has
    `repo` among its sources), from `repo` on. Just `repo` when it is not
    a source of any (repos.yaml changed, say)."""
    try:
        rows = load_repos(ws)
    except VersionError:
        rows = []
    comps = [component] if component else list(repo.get("components") or [])
    for c in comps:
        chain = [r for r in rows if c in r["components"] and _serves(r, pool)]
        names = [r["name"] for r in chain]
        if repo["name"] in names:
            return [dict(repo)] + chain[names.index(repo["name"]) + 1:]
    return [dict(repo)]


def sources_text(sources: Iterable[Mapping[str, Any]]) -> str:
    return ", then ".join(str(s["name"]) for s in sources)


def _supplied_for_case(case: Mapping[str, Any], repo: str) -> Optional[dict[str, Any]]:
    # A commit supplied before a re-baseline (Phase 5) was for the old baseline.
    for f in reversed(case.get("supplied_facts") or []):
        if f.get("key") == f"commit:{repo}" and f.get("value") \
                and not f.get("for_baseline_before"):
            return f
    return None


def same_pool_and_day(case: Mapping[str, Any], other: Mapping[str, Any]) -> bool:
    """Another finding of the same pool, with the same baseline day: the pool
    ran the same code for both, so one commit answers both."""
    base = str((case.get("baseline") or {}).get("snapshot_id") or "")
    return bool(base) and other.get("case_id") != case.get("case_id") \
        and other.get("pool_id") == case.get("pool_id") \
        and str((other.get("baseline") or {}).get("snapshot_id") or "") == base


def supplied_for_pool(ws: Path, case: Mapping[str, Any], repo: str
                      ) -> Optional[tuple[dict[str, Any], str]]:
    """A commit the owner gave for another finding of the same pool and
    baseline day (open or done), newest first: (fact, that finding's ID)."""
    from ascender.cases import store
    best: Optional[tuple[dict[str, Any], str]] = None
    for other in store.LocalWorkQueue(ws).all():
        if not same_pool_and_day(case, other):
            continue
        f = _supplied_for_case(other, repo)
        if f and (best is None or str(f.get("at")) > str(best[0].get("at"))):
            best = (f, other["case_id"])
    return best


# --------------------------------------------------------------------------- #
# "Nobody can tell", held until the evidence changes (owner, 2026-12-04)
# --------------------------------------------------------------------------- #
#
# "If I close it with unknown it should stop asking until something
# changes." Each question Ascender asks at Open records the evidence it had
# (`evidence`, a plain mapping). The owner's "unknown" keeps that evidence.
# The next time the same question would be asked, an "unknown" with the same
# evidence holds: the finding is parked, and nobody is asked. When the
# evidence changes (a new server image, say), the "unknown" no longer holds:
# Ascender looks again, and asks only if it still can't tell.
#
# For `commit:<repo>` the evidence is the pool and the image digests of the
# repo's containers on the baseline day: the same build is the same code, so
# one "unknown" serves every finding of the pool that ran those images,
# whatever its baseline day. With no image recorded, the baseline day itself.


def _images_for(ws: Path, day: str, pool_id: str, repo: Mapping[str, Any]) -> list[str]:
    """The image digests of the pool's containers that hold `repo`'s code
    on `day`: the vLLM servers for vLLM, else the containers named as the
    repo's components."""
    doc = _load_json(Path(ws) / "snapshots" / day / "versions.json") if day else None
    pools = (doc.get("pools") or {}) if isinstance(doc, Mapping) else {}
    comps = [str(c) for c in repo.get("components") or []]
    vllm = any(is_vllm(c, repo) for c in comps) or is_vllm("", repo)
    out: set[str] = set()
    for comp, items in (pools.get(pool_id) or {}).items():
        for x in items or []:
            if not isinstance(x, Mapping):
                continue
            ours = (comp not in vllm_info.NOT_SERVERS) if vllm else \
                (comp in comps or str(x.get("container")) in comps)
            d = vllm_info.digest(x.get("image_id")) or vllm_info.digest(x.get("image"))
            if ours and d:
                out.add(d)
    return sorted(out)


def commit_evidence(ws: Path, case: Mapping[str, Any], repo: Mapping[str, Any]
                    ) -> dict[str, Any]:
    """What a `commit:<repo>` question rests on: {key, pool, images} or,
    with no image recorded, {key, pool, day}."""
    base = str((case.get("baseline") or {}).get("snapshot_id") or "")
    pool = str(case.get("pool_id"))
    images = _images_for(ws, base, pool, repo)
    out: dict[str, Any] = {"key": f"commit:{repo['name']}", "pool": case.get("pool_id")}
    if images:
        out["images"] = images
    else:
        out["day"] = base
    # What Ascender can read for it now: a version a log named for these
    # images later (a pod restarted on the same image, say), or the EPP's
    # build info, is a change too.
    comps = [str(c) for c in repo.get("components") or []]
    if base and (is_vllm("", repo) or any(is_vllm(c, repo) for c in comps)):
        seen = vllm_seen(ws, base, pool).get("version")
        if seen:
            out["version"] = seen
    elif base and "epp" in comps:
        got = epp_build_of_day(ws, base, pool)["info"]     # the day's routers (#102)
        if got and got.get("commits"):
            out["build"] = list(got["commits"])
    return out


def evidence_text(ev: Optional[Mapping[str, Any]]) -> str:
    """The evidence in plain words (a noun phrase), for items and the map."""
    if not ev:
        return "what Ascender saw then"
    if ev.get("images"):
        n = len(ev["images"])
        return (f"pool {ev.get('pool')}'s image{'s' if n > 1 else ''} "
                + ", ".join(str(d)[7:19] for d in ev["images"]))
    if ev.get("day"):
        return f"pool {ev.get('pool')}'s baseline day {ev['day']}"
    if ev.get("repo"):
        names = [str(ev["repo"])] + [str(a.get("repo")) for a in ev.get("also") or []
                                     if isinstance(a, Mapping)]
        return f"the clone and url {REPOS_FILE} gives for {' and '.join(names)}"
    return ", ".join(f"{k} {v}" for k, v in sorted(ev.items()) if k != "key")


def held_unknown(ws: Path, key: str, evidence: Mapping[str, Any],
                 *, fallback: Optional[Any] = None) -> Optional[tuple[dict[str, Any], str]]:
    """The owner's newest "unknown" for `key`, in any finding (open or done),
    whose evidence is `evidence`: (fact, that finding's ID), or None. A newer
    value the owner supplied for the same key and evidence ends it. A fact
    from before evidence was kept (none recorded) gets it from
    `fallback(finding)`, when given. A re-baseline does not end it: the
    evidence says whether the code can be told now."""
    from ascender.cases import store
    best: Optional[tuple[dict[str, Any], str]] = None
    for other in store.LocalWorkQueue(ws).all():
        for f in other.get("supplied_facts") or []:
            if not isinstance(f, Mapping) or f.get("key") != key:
                continue
            ev = f.get("evidence")
            if ev is None and fallback is not None:
                try:
                    ev = fallback(other)
                except (OSError, ValueError, KeyError, TypeError):
                    ev = None
            if ev is None or dict(ev) != dict(evidence):
                continue
            if best is None or str(f.get("at")) > str(best[0].get("at")):
                best = (dict(f, evidence=ev), other["case_id"])
    if best is None or best[0].get("choice") != "unknown":
        return None
    return best


#: The keys Open asks, by their prefix.
OPEN_KEYS = ("commit", "clone", "fetch")


def question_evidence(ws: Path, case: Mapping[str, Any], key: str
                      ) -> Optional[dict[str, Any]]:
    """What an Open question rests on now; None for any other question."""
    kind, _, rest = str(key).partition(":")
    if kind not in OPEN_KEYS or not rest:
        return None
    name = rest.split(":", 1)[0]
    try:
        repo = next((r for r in load_repos(ws) if r["name"] == name), None)
    except VersionError:
        return None
    if repo is None:
        return None
    if kind == "commit":
        return commit_evidence(ws, case, repo)
    # A clone or a fetch: the clone and url repos.yaml names, and whether a
    # usable clone is there (and holds the commit). Editing repos.yaml, or a
    # clone made or fetched by hand, is a change.
    sha = rest.split(":", 1)[1] if ":" in rest else ""

    def state(r: Mapping[str, Any]) -> dict[str, Any]:
        one: dict[str, Any] = {"clone": r.get("clone"), "url": r.get("url")}
        clone = next((str(c) for c in (r.get("clone"), own_clone(ws, r["name"]))
                      if c and checkouts.is_clone(str(c))), None)
        one["has_clone"] = clone is not None
        if kind == "fetch" and clone is not None and COMMIT.match(sha.lower()):
            one["has_commit"] = checkouts.full_commit(clone, sha) is not None
        return one

    out: dict[str, Any] = {"key": str(key), "repo": name, **state(repo)}
    # The sources tried after it count too: one that now has a clone or the
    # commit is a change. (Only when there are some, so the evidence of a
    # repo with one source reads as it always did.)
    more = sources_from(ws, repo, case.get("pool_id"))[1:]
    if more:
        out["also"] = [dict(repo=r["name"], **state(r)) for r in more]
    return out


def answer_evidence(ws: Path, case: Mapping[str, Any], key: str, item_id: Optional[str]
                    ) -> Optional[dict[str, Any]]:
    """The evidence an answer to `key` keeps: what its question recorded
    when asked, else what it rests on now."""
    for b in reversed(case.get("blind_spots") or []):
        if isinstance(b, Mapping) and b.get("key") == key and b.get("evidence") \
                and (item_id is None or b.get("item_id") == item_id):
            return dict(b["evidence"])
    if any(isinstance(b, Mapping) and b.get("key") == key and b.get("stage") == "verdict"
           for b in case.get("blind_spots") or []):
        return None            # a fact asked at the verdict is about this finding only
    return question_evidence(ws, case, key)


def held_now(ws: Path, case: Mapping[str, Any], key: str) -> Optional[dict[str, Any]]:
    """The owner said nobody can tell `key`, and it rests on the same
    evidence now: {key, evidence, who, at, case_id, note}; else None."""
    ev = question_evidence(ws, case, key)
    if ev is None:
        return None
    fallback = None
    if str(key).startswith("commit:"):
        repo = next((r for r in load_repos(ws) if r["name"] == ev["key"][7:]), None)
        if repo is not None:
            def fallback(other: Mapping[str, Any]) -> dict[str, Any]:
                return commit_evidence(ws, other, repo)
    got = held_unknown(ws, str(key), ev, fallback=fallback)
    if got is None:
        return None
    f, cid = got
    return {"key": str(key), "evidence": ev, "who": f.get("who"), "at": f.get("at"),
            "case_id": cid, "note": f.get("note")}


def held_text(h: Mapping[str, Any]) -> str:
    """One held "unknown", in plain words."""
    said = f"{h.get('who') or 'the owner'} said nobody can tell {h['key']}"
    said += f" on {str(h.get('at') or '')[:10]}" if h.get("at") else ""
    if h.get("case_id"):
        said += f" (finding {h['case_id']})"
    return said + f"; it rests on {evidence_text(h.get('evidence'))}"


def park_check(ws: Path, case: Mapping[str, Any]) -> dict[str, Any]:
    """Whether a parked finding is still held: {held: bool, why}. Each held
    key is checked again: still "unknown" on the same evidence, it holds.
    Any key whose evidence changed (or that Ascender can now find) lets Open
    run again. Reads only; writes nothing."""
    from ascender.cases import store
    held = (case.get("parked") or {}).get("held") or []
    if case.get("waiting") != store.PARKED or not held:
        return {"held": False, "why": "it is not parked"}
    changed: list[str] = []
    for h in held:
        now = held_now(ws, case, str(h.get("key")))
        if now is None:
            changed.append(str(h.get("key")))
    if changed:
        return {"held": False, "why": ("the evidence changed since you said nobody can tell "
                                       + ", ".join(changed) + ": Ascender looks again")}
    return {"held": True, "why": "parked: " + "; ".join(held_text(h) for h in held)
            + ". Ascender looks again by itself once that changes."}


def _supplied_file(ws: Path, components: list[str]) -> Optional[dict[str, Any]]:
    p = Path(ws) / SUPPLIED_FILE
    if not p.is_file():
        return None
    doc = yaml.safe_load(p.read_text(encoding="utf-8")) or []
    for x in reversed(doc if isinstance(doc, list) else []):
        if isinstance(x, Mapping) and str(x.get("component")) in components \
                and COMMIT.match(str(x.get("value") or "")):
            return dict(x)
    return None


def _pool_namespace(ws: Path, day: str, pool_id: str) -> Optional[str]:
    """The pool's namespace on `day`: from the day's snapshot.json, else the
    cluster.yaml the day ran with; None when neither says."""
    doc = _load_json(Path(ws) / "snapshots" / day / "snapshot.json")
    for p in (doc.get("pools") or []) if isinstance(doc, Mapping) else []:
        if isinstance(p, Mapping) and p.get("pool_id") == pool_id and p.get("namespace"):
            return str(p["namespace"])
    day_cluster, _ = cluster_of_day(ws, day)
    if day_cluster is not None:
        try:
            return day_cluster.pool(pool_id).namespace
        except ValueError:
            return None
    return None


def _known_epps(ws: Path, day: str) -> set[str]:
    """Every router name `day` or today's cluster.yaml knows, for any pool:
    the EPPs the day's saved traffic names (snapshot.json), and the EPPs of
    the cluster.yaml the day ran with and of today's."""
    names: set[str] = set()
    doc = _load_json(Path(ws) / "snapshots" / day / "snapshot.json")
    for p in (doc.get("pools") or []) if isinstance(doc, Mapping) else []:
        v = p.get("variables") if isinstance(p, Mapping) else None
        epps = v.get("epps") if isinstance(v, Mapping) else None
        names.update(str(e) for e in epps or [])
    day_cluster, _ = cluster_of_day(ws, day)
    try:
        today: Optional[scope.Cluster] = scope.load_cluster(Path(ws) / "cluster.yaml")
    except (OSError, ValueError, KeyError):
        today = None
    for c in (day_cluster, today):
        if c is not None:
            names.update(e.name for e in c.epps)
    return names


def _router_of(pod: str, names: Iterable[str]) -> Optional[str]:
    """The router a pod belongs to: the longest name it starts with, then
    "-". So a pod of `epp-canary` is never taken for `epp`'s."""
    mine = [n for n in names if pod.startswith(n + "-")]
    return max(mine, key=len) if mine else None


def _epp_info(ws: Path, day: str, pool_id: str, epp_names: list[str]) -> Optional[dict]:
    """The commits the pool's active EPP pods reported on `day`, from the
    recorded reply; None when the day did not record it. The question is
    asked once per namespace and owned by the namespace's first pool
    (recorder.record.epp_info_questions), so a pool that shares its
    namespace reads the reply asked for its namespace."""
    folder = Path(ws) / "snapshots" / day
    p = folder / "replies" / "replies.jsonl"
    if not (folder / "snapshot.json").is_file() or not p.is_file():
        return None
    ns: Optional[str] = None
    for line in p.read_text(encoding="utf-8").splitlines():
        if EPP_INFO_LABEL not in line:
            continue
        rec = json.loads(line)
        q = rec.get("question") or {}
        if q.get("label") != EPP_INFO_LABEL:
            continue
        if q.get("pool") not in (pool_id, None):
            ns = ns if ns is not None else (_pool_namespace(ws, day, pool_id) or "")
            if not ns or f'namespace="{ns}"' not in str(q.get("query") or ""):
                continue
        if not rec.get("ok"):
            return {"error": rec.get("error") or f"HTTP {rec.get('http_status')}"}
        rows = (((rec.get("body") or {}).get("data") or {}).get("result")) or []
        known = _known_epps(ws, day) | set(epp_names)
        commits = sorted({str((r.get("metric") or {}).get("commit")) for r in rows
                          if _router_of(str((r.get("metric") or {}).get("pod", "")), known)
                          in epp_names and (r.get("metric") or {}).get("commit")})
        others = sorted({str((r.get("metric") or {}).get("pod")) for r in rows
                         if (r.get("metric") or {}).get("commit") and (r.get("metric") or {})
                         .get("pod") and _router_of(str(r["metric"]["pod"]), known)
                         not in epp_names})
        return {"commits": commits, "asked": q.get("time"), "other_pods": others}
    return None


def _pod_digests(snap: Path, containers: set[str]) -> dict[tuple[str, str], set[str]]:
    """(namespace, pod) -> the image digests its router containers ran, from
    the day's saved pod lists (`cluster-config/<ns>/pods.json`)."""
    out: dict[tuple[str, str], set[str]] = {}
    root = snap / "cluster-config"
    for p in sorted(root.glob("*/pods.json")) if root.is_dir() else ():
        doc = _load_json(p)
        for pod in (doc.get("items") or []) if isinstance(doc, Mapping) else []:
            if not isinstance(pod, Mapping):
                continue
            meta = pod.get("metadata") or {}
            ns, name = str(meta.get("namespace") or p.parent.name), str(meta.get("name"))
            for s in (pod.get("status") or {}).get("containerStatuses") or []:
                d = vllm_info.digest(s.get("imageID")) if isinstance(s, Mapping) else None
                if d and str(s.get("name")) in containers:
                    out.setdefault((ns, name), set()).add(d)
    return out


def epp_commits_by_digest(ws: Path, containers: Iterable[str] = ("epp",)
                          ) -> dict[str, list[dict[str, str]]]:
    """Image digest -> [{commit, day, pod, namespace}]: every commit a router
    pod reported (versions.json `epp_info`) on a day whose saved pod list
    shows that pod running that digest. Built from stored snapshots only.

    The build info covers the finished day and the pod list is read the next
    morning, so a day may show a pod in one and not the other; the map joins
    every stored day, so a digest one day can't place is placed by another.
    Rows count whatever their `pool`: the join is by pod, not by router name.
    One entry per (commit, day); the pod is the first seen."""
    out: dict[str, dict[tuple[str, str], dict[str, str]]] = {}
    snaps = Path(ws) / "snapshots"
    names = {str(c) for c in containers}
    for snap in sorted(p for p in (snaps.iterdir() if snaps.is_dir() else ())
                       if p.is_dir() and p.name[:1].isdigit()):
        if not (snap / "snapshot.json").is_file():
            continue
        doc = _load_json(snap / "versions.json")
        rows = doc.get("epp_info") if isinstance(doc, Mapping) else None
        if not isinstance(rows, list) or not rows:
            continue                       # a string here says why it was not collected
        pods = _pod_digests(snap, names)
        for r in sorted((r for r in rows if isinstance(r, Mapping)),
                        key=lambda r: (str(r.get("namespace")), str(r.get("pod")))):
            if not COMMIT.match(str(r.get("commit") or "")):
                continue
            ns, pod = str(r.get("namespace")), str(r.get("pod"))
            for d in pods.get((ns, pod)) or ():
                out.setdefault(d, {}).setdefault(
                    (str(r["commit"]), snap.name),
                    {"commit": str(r["commit"]), "day": snap.name, "pod": pod, "namespace": ns})
    return {d: [v[k] for k in sorted(v)] for d, v in out.items()}


def cluster_of_day(ws: Path, day: str) -> tuple[Optional[scope.Cluster], Optional[str]]:
    """The cluster.yaml day `day` ran with (`snapshots/<day>/config-used`),
    and where it was read; (None, None) when the day kept none that loads."""
    p = Path(ws) / "snapshots" / day / "config-used" / "cluster" / "cluster.yaml"
    if not p.is_file():
        return None, None
    try:
        return scope.load_cluster(p), f"snapshots/{day}/config-used/cluster/cluster.yaml"
    except (ValueError, OSError):
        return None, None


def _traffic_epps(ws: Path, day: str, pool_id: str) -> list[str]:
    """The EPPs the day's saved traffic names for the pool (snapshot.json)."""
    doc = _load_json(Path(ws) / "snapshots" / day / "snapshot.json") if day else None
    for p in (doc.get("pools") or []) if isinstance(doc, Mapping) else []:
        if isinstance(p, Mapping) and p.get("pool_id") == pool_id:
            v = p.get("variables")
            epps = v.get("epps") if isinstance(v, Mapping) else None
            return sorted(str(e) for e in epps or [])
    return []


def epp_build_of_day(ws: Path, day: str, pool_id: str,
                     cluster: Optional[scope.Cluster] = None) -> dict[str, Any]:
    """The routers pool `pool_id` ran on `day` and their build info:
    {names, where, info (_epp_info, or None), served}.

    The routers are the day's own, first found wins: the EPPs its saved
    traffic names (snapshot.json), the active EPPs of the cluster.yaml it ran
    with (config-used), and only then today's cluster.yaml (`cluster`, else
    read from the workspace). Today's roles say who serves now, not then
    (issue #102). With today's active EPPs naming no commit that day, a
    router of the pool today's cluster.yaml keeps as spare or retired that
    did report that day is the one taken. `served` is false when the names
    are today's active EPPs and the day did not show them serving."""
    names = _traffic_epps(ws, day, pool_id)
    if names:
        return {"names": names, "where": f"the traffic saved on {day} "
                f"(snapshots/{day}/snapshot.json)",
                "info": _epp_info(ws, day, pool_id, names), "served": True}
    day_cluster, where = cluster_of_day(ws, day) if day else (None, None)
    if day_cluster is not None:
        names = [e.name for e in day_cluster.active_epps(pool_id)]
        return {"names": names, "where": where, "served": True,
                "info": _epp_info(ws, day, pool_id, names) if names else None}
    if cluster is None:
        try:
            cluster = scope.load_cluster(Path(ws) / "cluster.yaml")
        except (OSError, ValueError, KeyError):
            cluster = None
    names = [e.name for e in cluster.active_epps(pool_id)] if cluster else []
    where = f"today's cluster.yaml ({day} kept neither its traffic's EPPs nor a cluster.yaml)"
    got = _epp_info(ws, day, pool_id, names) if names and day else None
    out = {"names": names, "where": where, "info": got,
           "served": bool(got and got.get("commits"))}
    if out["served"] or not (got and got.get("other_pods")) or cluster is None:
        return out
    # Today's active EPP named no commit that day, and other pods did: a
    # router the pool has since put aside may be the one the day ran.
    ran = [e for e in cluster.epps_for(pool_id, ("spare", "retired"))
           if e.name not in names and (_epp_info(ws, day, pool_id, [e.name]) or {})
           .get("commits")]
    if not ran:
        return out
    names = [e.name for e in ran]
    return {"names": names, "info": _epp_info(ws, day, pool_id, names), "served": True,
            "where": f"the build info saved on {day}, where "
                     + ", ".join(f"{e.name} ({e.role} in today's cluster.yaml)" for e in ran)
                     + " reported and today's active EPP did not"}


def commit_for(ws: Path, case: Mapping[str, Any], repo: Mapping[str, Any],
               component: str) -> dict[str, Any]:
    """{commit, how: supplied|measured|inferred|missing, source, note}, and
    `cloned` ([{repo, have}]) when looking up a vLLM release tag made
    Ascender's own clone of a source (Open records that), and `repo` when
    one source gave the commit (a release tag found in it).

    `repo` is the component's first source for the case's pool; the
    sources after it (`sources_from`) count too: a commit the owner gave
    under any source's name is the pool's commit, and a release tag is
    looked for in each source in turn."""
    sources = sources_from(ws, repo, case.get("pool_id"), component)
    names = [s["name"] for s in sources]
    for name in names:
        found = _supplied_for_case(case, name)
        if found:
            return {"commit": found["value"], "how": "supplied", "source":
                    f"the owner ({found.get('who')}, {found.get('source')}, {found.get('at')})",
                    "note": found.get("note")}
    for name in names:
        shared = supplied_for_pool(ws, case, name)
        if shared:
            f, other = shared
            return {"commit": f["value"], "how": "supplied", "source":
                    f"the owner ({f.get('who')}, {f.get('source')}, {f.get('at')}), for finding "
                    f"{other} (same pool and baseline day)", "note": f.get("note")}
    found = _supplied_file(ws, [component, *names])
    if found:
        return {"commit": str(found["value"]), "how": "supplied",
                "source": f"{SUPPLIED_FILE} ({found.get('date')})", "note": found.get("note")}
    if is_vllm(component, repo):
        return _vllm_commit(ws, case, sources)
    if component != "epp":
        return {"commit": None, "how": "missing", "source": None,
                "note": f"no recorded data names the commit of {component}; the owner "
                        "supplies it"}
    cluster = scope.load_cluster(Path(ws) / "cluster.yaml")
    base = str((case.get("baseline") or {}).get("snapshot_id") or "")
    # The routers the baseline day ran, not today's active ones (issue #102)
    day = epp_build_of_day(ws, base, case["pool_id"], cluster)
    names, got = day["names"], day["info"]
    if got and len(got.get("commits") or []) == 1:
        return {"commit": got["commits"][0], "how": "measured",
                "source": f"snapshots/{base} {EPP_INFO_LABEL} (EPP {', '.join(names)}, from "
                          f"{day['where']})", "note": None}
    why = (f"the baseline day {base} " + ("did not record the EPP build info"
                                          if not got else
                                          f"gave {got.get('commits') or got.get('error')}"))
    if not day["served"] and got and got.get("other_pods"):
        # The day ran routers that today's cluster.yaml does not tie to the
        # pool: a commit of today's active EPP read on another day would
        # name a router that may not have served then.
        return {"commit": None, "how": "missing", "source": None,
                "note": f"{why} for {', '.join(names) or 'no EPP'} (from {day['where']}), and "
                        f"commits for pods {', '.join(got['other_pods'])}; which router served "
                        "the pool that day is not known"}
    snaps = Path(ws) / "snapshots"
    days = sorted(p.name for p in (snaps.iterdir() if snaps.is_dir() else ())
                  if p.is_dir() and p.name[:1].isdigit() and p.name != base)
    for d in sorted(days, key=lambda d: (abs(_n(d) - _n(base)), d)):
        other = _epp_info(ws, d, case["pool_id"], names) if names else None
        if other and len(other.get("commits") or []) == 1:
            return {"commit": other["commits"][0], "how": "inferred",
                    "source": f"snapshots/{d} {EPP_INFO_LABEL} (EPP {', '.join(names)}, the "
                              f"baseline day's router from {day['where']})",
                    "note": f"{why}; read on {d} instead, so the pool may have run something "
                            "else on the baseline day"}
    return {"commit": None, "how": "missing", "source": None,
            "note": why + "; no complete snapshot names one commit for EPP "
                    + (", ".join(names) or f"of pool {case['pool_id']} (from {day['where']})")}


def _n(day: str) -> int:
    try:
        return dt.date.fromisoformat(day).toordinal()
    except ValueError:
        return 0


# --------------------------------------------------------------------------- #
# vLLM: the version its logs named
# --------------------------------------------------------------------------- #

#: Components and repo names that mean the vLLM servers.
VLLM_NAMES = ("vllm", "decode", "prefill")


def is_vllm(component: str, repo: Optional[Mapping[str, Any]] = None) -> bool:
    return component in VLLM_NAMES or str((repo or {}).get("name") or "") == "vllm"


def _load_json(p: Path) -> Optional[Any]:
    try:
        return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None
    except ValueError:
        return None


def vllm_seen(ws: Path, day: str, pool_id: str) -> dict[str, Any]:
    """The one vLLM version pool `pool_id` ran on `day`: {version, source,
    line, from} or {why}. Read from the day's `vllm_info`, or else from the
    day's server image digests and what `image-versions.json` holds for them.
    `from` is how it was first read (vllm_info.HOW_TAG: the image's tag, not
    a server's log)."""
    folder = Path(ws) / "snapshots" / day
    if not (folder / "snapshot.json").is_file():
        return {"why": f"{day} has no complete snapshot"}
    doc = _load_json(folder / "versions.json")
    if not isinstance(doc, Mapping):
        return {"why": f"snapshots/{day} has no versions.json"}
    rows = [r for r in doc.get("vllm_info") or [] if isinstance(r, Mapping)
            and r.get("pool") == pool_id and r.get("version")]
    if rows:
        found = sorted({str(r["version"]) for r in rows})
        if len(found) > 1:
            return {"why": f"the servers of pool {pool_id} named {len(found)} vLLM versions on "
                           f"{day}: {', '.join(found)}"}
        r = rows[0]
        how = r.get("how")
        if how == vllm_info.HOW_REMEMBERED:          # the earlier day's read says how
            how = (vllm_info.known(vllm_info.load(ws), r.get("image_id")) or {}).get("from")
        return {"version": found[0], "line": r.get("line"), "from": how,
                "source": f"snapshots/{day}/versions.json vllm_info ({r.get('how')}, pod "
                          f"{r.get('pod')}, container {r.get('container')})"}
    cache = vllm_info.load(ws)
    images: dict[str, set[str]] = {}          # container name -> image IDs
    names: dict[str, str] = {}                # image ID -> image name (with its tag)
    for comp, items in ((doc.get("pools") or {}).get(pool_id) or {}).items():
        if comp in vllm_info.NOT_SERVERS:
            continue
        for x in items or []:
            if isinstance(x, Mapping) and vllm_info.digest(x.get("image_id")):
                images.setdefault(str(x.get("container")), set()).add(str(x["image_id"]))
                if x.get("image"):
                    names.setdefault(str(x["image_id"]), str(x["image"]))

    def known(img: str) -> Optional[dict[str, Any]]:
        # What a log named for this digest; else the image's release tag (an
        # upstream vLLM image, vllm_info.from_tag), as the collector now does.
        e = vllm_info.known(cache, img)
        if e:
            return e
        tag = vllm_info.from_tag(names.get(img))
        return dict(tag, **{"from": vllm_info.HOW_TAG}) if tag else None

    if not images:
        return {"why": f"snapshots/{day}/versions.json names no server image of pool {pool_id}"}
    found_by: dict[str, dict[str, Any]] = {}
    unread: list[str] = []
    for cname, ids in images.items():
        for img in ids:
            e = known(img)
            if e:
                found_by[img] = dict(e, container_on_day=cname)
            elif vllm_info.digest(img) not in (cache.get("not_found") or {}):
                unread.append(img)
    if not found_by:
        return {"why": f"no server image of pool {pool_id} on {day} has been read for its "
                       f"vLLM version ({vllm_info.CACHE_FILE})"}
    if unread:
        return {"why": f"{len(unread)} server image(s) of pool {pool_id} on {day} were never "
                       "read for their vLLM version"}
    named = {e["container_on_day"] for e in found_by.values()}
    for cname in named:
        if any(known(img) is None for img in images[cname]):
            return {"why": f"on {day} some {cname} containers ran an image whose log start "
                           "named no version"}
    found = sorted({str(e["version"]) for e in found_by.values()})
    if len(found) > 1:
        return {"why": f"the server images of pool {pool_id} on {day} run {len(found)} vLLM "
                       f"versions: {', '.join(found)}"}
    img, e = sorted(found_by.items())[0]
    if e.get("from") == vllm_info.HOW_TAG:
        said = f"whose tag names vLLM {found[0]} ({e.get('line')}"
        said += f", read {e['read_on']}, {vllm_info.CACHE_FILE})" if e.get("read_on") else ")"
    else:
        said = (f"the same image whose log said vLLM {found[0]} (read {e.get('read_on')} "
                f"from pod {e.get('pod')}, {vllm_info.CACHE_FILE})")
    return {"version": found[0], "line": e.get("line"), "from": e.get("from"),
            "source": f"snapshots/{day}/versions.json: image {vllm_info.digest(img)[:19]}..., "
                      + said}


def find_tag(ws: Path, sources: list[Mapping[str, Any]], tag: str) -> dict[str, Any]:
    """Look tag `tag` up in each source in turn (its clone, then its
    origin; checkouts.fetch_tag), stopping at the first that has it:
    {full, repo, clone, where, fetched, cloned: [{repo, have}], tried:
    [(name, why)], why}. `repo` names the source that had it; `why` says
    what each source said when none did."""
    out: dict[str, Any] = {"full": None, "repo": None, "clone": None, "where": None,
                           "fetched": False, "cloned": [], "tried": [], "why": None}
    for src in sources:
        have = ensure_clone(ws, src)
        if have["clone"] is None:
            out["tried"].append((src["name"], f"there is no clone to look the tag up in: "
                                              f"{have['why']}"))
            out.setdefault("no_clone", {})[src["name"]] = have["why"]
            continue
        if have["made"]:
            out["cloned"].append({"repo": dict(src), "have": have})
        got = checkouts.fetch_tag(have["clone"], tag)
        if got["full"]:
            return dict(out, full=got["full"], repo=src["name"], clone=have["clone"],
                        where=got["where"], fetched=got["fetched"])
        out["tried"].append((src["name"], got["why"]))
    if len(out["tried"]) == 1:
        out["why"] = out["tried"][0][1]
    else:
        out["why"] = "; ".join(f"in {n}: {w}" for n, w in out["tried"])
    return out


def _vllm_commit(ws: Path, case: Mapping[str, Any], sources: list[Mapping[str, Any]]
                 ) -> dict[str, Any]:
    pool = case["pool_id"]
    base = str((case.get("baseline") or {}).get("snapshot_id") or "")
    seen = vllm_seen(ws, base, pool) if base else {"why": "the finding has no baseline day"}
    how = "measured"
    if not seen.get("version"):
        why = f"the baseline day {base}: {seen['why']}"
        snaps = Path(ws) / "snapshots"
        days = sorted(p.name for p in (snaps.iterdir() if snaps.is_dir() else ())
                      if p.is_dir() and p.name[:1].isdigit() and p.name != base)
        for d in sorted(days, key=lambda d: (abs(_n(d) - _n(base)), d)):
            other = vllm_seen(ws, d, pool)
            if other.get("version"):
                seen, how = other, "inferred"
                break
        else:
            return {"commit": None, "how": "missing", "source": None,
                    "note": why + "; no recorded day names one vLLM version for the pool"}
        seen = dict(seen, note=f"{why}; read on another day instead, so the pool may have "
                               "run something else on the baseline day")
    version = seen["version"]
    code = vllm_info.ref(version)
    src = f"vLLM {version}: {seen['source']}"
    if code["commit"]:
        return {"commit": code["commit"], "how": how, "source": src, "note": seen.get("note")}
    if not code["tag"]:
        return {"commit": None, "how": "missing", "source": src,
                "note": f"vLLM said version {version}, which names no commit or release tag"}
    many = len(sources) > 1
    got = find_tag(ws, list(sources), code["tag"])
    made = {"cloned": got["cloned"]} if got["cloned"] else {}
    if not got["full"] and not many and got.get("no_clone"):
        # One source: said as it always was.
        return {"commit": None, "how": "missing", "source": src,
                "note": f"vLLM said version {version} (tag {code['tag']}), and there is no "
                        f"clone to look the tag up in: {got['no_clone'][sources[0]['name']]}"}
    if not got["full"]:
        tried = f" (tried {sources_text(sources)})" if many else ""
        return {"commit": None, "how": "missing", "source": src, **made,
                "note": f"vLLM said version {version}, and tag {code['tag']} could not be "
                        f"found{tried}: {got['why']}"}
    where = f" in {got['repo']}" if many else ""
    return {"commit": got["full"], "how": how, "source": f"{src}; tag {code['tag']}{where}",
            "note": seen.get("note"), "repo": got["repo"], **made}

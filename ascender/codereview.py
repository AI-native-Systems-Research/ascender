"""The code-diff review of a new llm-d (EPP) or vLLM version (plan Phase 5).

When `changes/<day>.json` names a new image for a pool's `epp` or `vllm`
container, the agent reads the code between the old and the new version
against the pool's open and past cases: does the new code fix, worsen, or
newly enable anything in them? The results are drafts in the inbox.

Two steps, each safe to run twice:

1. **prepare** (`ascender changes code-review [--day D] [--pool P]`). For
   each pool and component (epp or vllm) whose image changed, find the old
   and the new commit in the local clone `repos.yaml` names, and say how
   each was known:

       supplied   the owner's answer to this review's inbox item, or a dated
                  entry in supplied-versions.yaml
       measured   for the EPP, the commit its pods reported (build info,
                  versions.epp_info; recorded only since 2026-11-22): first
                  by the side's image digest, on any stored day a pod ran
                  that digest (versions.epp_commits_by_digest; the same
                  digest is the same build), else that day's build info for
                  the active EPP names in the cluster.yaml the day ran with.
                  For vLLM, the version the servers' logs named
                  (versions.vllm_seen: that day's vllm_info, or the same
                  image digest read on another day)
       from-tag   the image's tag, found as a tag in the local clone (also a
                  vLLM version that versions.vllm_seen read from the tag),
                  or a `sha-<hex>` tag, which names the commit built
       missing    none of the above; never guessed

   Then write `changes/code-review/<day>-<pool>-<component>/material.json`
   and `material.md`: the two commits and how they were known, the commits
   between them, the files changed, and the pool's open and closed cases
   (ID, title, stage or how it closed, conditions, signal components and
   rule IDs). A commit or an image tag the clone lacks is fetched from
   the clone's `origin` (by sha, objects only; a tag is looked up with
   ls-remote and its commit fetched, and no tag is written in the clone),
   and a repo with no clone but a `url:` in repos.yaml is cloned into
   Ascender's own folder (ascender.cases.versions). Both are reads from the
   code host and may run unattended.

   A component may have several sources in repos.yaml (a team's fork and
   the upstream project, say; versions.repos_for), tried in file order:
   a tag is looked for in each in turn (its clone, then its own origin),
   stopping at the first that has it. git log and diff need both commits
   in one clone, so then (Sources.place): first, with no network, the
   first source whose clone already holds both; else, in order, each
   source with the missing commit fetched by sha from its own origin (a
   GitHub fork's origin serves its upstream's commits), the first that then
   holds both. A source is cloned or asked only when a step reaches it.
   When no clone can hold both, the material says where each was found.

   When a fetch or a clone fails, or there is no clone and no url, or no
   clone can hold both commits, or a commit is not known at all, the
   material says what is missing and an inbox item (kind `code-review`)
   asks the owner:
   `fetched`, `supplied` (with `value:`), or `skip`. This step reads the
   owner's answers to its own items (it never writes one) and records each
   as an event, naming who, with its source: `inbox` for an answer file,
   `chat` or `ui` for one given with `ascender inbox answer` or on the page.
   A live answer is acted on at once (`answer_ask`: this review is prepared
   again with it), and later runs read it back from its event, as they
   read an answer file. A `fetched` answer counts only once the commit is
   found; until then a live one is refused and the item still waits.

2. **post** (`ascender changes code-review --post FOLDER`). The agent has
   written `review.md` in the folder. Its text goes to the inbox as a draft
   (kind `code-review`, choices `noted`, `open-case`, `ignore`), and a
   `code-review-drafted` event (source `agent`) and `posted.json` record it.
   No review.md, or an empty one: refused. Posted once: the second post does
   nothing.

git runs only through `ascender.checkouts.git` (read-only commands, and a
fetch or clone that only reads from the code host). The tick never imports
this module.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import stat
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

import yaml

from ascender import checkouts, inbox, ledger
from ascender.cases import store, versions
from ascender.collect import vllm_info
from detectors.core import files, scope

SCHEMA = "code-review/1"
CHANGES = "changes"
DIR = "code-review"
MATERIAL_JSON = "material.json"
MATERIAL_MD = "material.md"
REVIEW = "review.md"
POSTED = "posted.json"
KIND = "code-review"
#: The containers whose image is llm-d or vLLM code, as the review names them.
COMPONENTS = ("epp", "vllm")
#: Owner-supplied component names that mean the vLLM servers.
VLLM_NAMES = ("vllm", "decode", "prefill")
MAX_COMMITS = 300
MAX_FILES = 300
MAX_REVIEW_BYTES = 200_000
TAG = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9._-]{0,127}$")
#: An image tag that names the commit it was built from (`sha-1a2b3c4`).
SHA_TAG = re.compile(r"^sha-([0-9a-f]{7,40})$")
SIDES = ("old", "new")
ASK_CHOICES = [
    {"choice": "fetched", "means": "I fetched it into the clone myself (or named the clone, "
                                   "or its url, in repos.yaml); look again"},
    {"choice": "supplied", "means": "here is the commit: add `value: <commit>` (or `value: "
                                    "old=<commit> new=<commit>` when both are asked)"},
    {"choice": "skip", "means": "don't review this version change"}]
#: How each answer's source reads in the material.
ANSWER_WORDS = {"inbox": "inbox answer", "chat": "chat answer", "ui": "page answer"}
#: The workspace events this step writes when it acts on an answer to one of
#: its questions; a live answer (chat or page) is read back from them.
ANSWER_EVENTS = ("fact-supplied", "code-review-skipped")
DRAFT_CHOICES = [
    {"choice": "noted", "means": "keep the review as a note on the findings it names"},
    {"choice": "open-case", "means": "it shows something to work on; I will open a finding "
                                     "in chat"},
    {"choice": "ignore", "means": "nothing in it matters"}]


class ReviewError(ValueError):
    pass


# --------------------------------------------------------------------------- #
# Small helpers
# --------------------------------------------------------------------------- #


def review_root(ws: Path) -> Path:
    return Path(ws) / CHANGES / DIR


def folder_name(day: str, pool: str, component: str) -> str:
    return f"{day}-{pool}-{component}"


def _rel(ws: Path, p: Path) -> str:
    return Path(p).relative_to(Path(ws)).as_posix()


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _write(path: Path, text: str) -> bool:
    """Write when the text differs. True when written."""
    if path.is_file() and path.read_text(encoding="utf-8") == text:
        return False
    files.atomic_write_text(path, text)
    return True


def _load(path: Path) -> Optional[Any]:
    return json.loads(path.read_text(encoding="utf-8")) if path.is_file() else None


def change_days(ws: Path) -> list[str]:
    d = Path(ws) / CHANGES
    return sorted(p.stem for p in d.glob("*.json") if p.stem[:1].isdigit()) if d.is_dir() else []


def _short(commit: Optional[str]) -> str:
    return commit[:12] if commit else "?"


# --------------------------------------------------------------------------- #
# Which version changes to review
# --------------------------------------------------------------------------- #


def _unit_of(component: str) -> str:
    return "vllm" if component in VLLM_NAMES else component


def code_changes(doc: Mapping[str, Any], cluster: scope.Cluster) -> list[dict[str, Any]]:
    """One entry per (pool, epp|vllm) whose code changed on the day: the
    image changes from the day's `versions` part, and versions the owner
    supplied that changed."""
    units: dict[tuple[str, str], dict[str, Any]] = {}
    for ch in (doc.get("versions") or {}).get("changes") or []:
        if not ch.get("code"):
            continue
        if str(ch.get("object", "")).startswith("supplied/"):
            comp = _unit_of(str(ch.get("component")))
            pools = [ch["pool"]] if ch.get("pool") else cluster.pool_ids()
        elif ch.get("container") in COMPONENTS:
            comp, pools = str(ch["container"]), [ch.get("pool")]
        elif ch.get("vllm_server"):
            comp, pools = "vllm", [ch.get("pool")]     # a vLLM server by another name
        else:
            continue
        for pid in pools:
            if not pid:
                continue
            u = units.setdefault((pid, comp), {"pool_id": pid, "component": comp,
                                               "roles": [], "containers": [], "changes": []})
            if ch.get("component") not in u["roles"]:
                u["roles"].append(str(ch.get("component")))
            if ch.get("container") and ch["container"] not in u["containers"]:
                u["containers"].append(str(ch["container"]))
            u["changes"].append({k: ch.get(k) for k in ("object", "kind", "component",
                                                        "container", "was", "now")})
            if ch.get("was_day"):
                # its server was not recorded on the day compared with
                u["changes"][-1]["was_day"] = ch["was_day"]
    out = []
    for k in sorted(units):
        u = units[k]
        u["roles"].sort()
        u["containers"].sort()
        u["changes"].sort(key=lambda c: str(c["object"]))
        out.append(u)
    return out


# --------------------------------------------------------------------------- #
# The old and the new commit
# --------------------------------------------------------------------------- #


def _git(*args: str):
    return checkouts.git(*args)


def _repos(ws: Path, unit: Mapping[str, Any]) -> list[dict[str, Any]]:
    """The sources of the unit's code for its pool, in the order repos.yaml
    lists them (versions.repos_for): for the first of the component and its
    roles that has any. Each is tagged with the name it `matched`."""
    for name in [unit["component"], *unit["roles"]]:
        rows = versions.repos_for(ws, name, unit.get("pool_id"))
        if rows:
            return [dict(r, matched=name) for r in rows]
    return []


def _in(name: str, why: str) -> str:
    return f"in {name}: {why}"


class Sources:
    """The sources of one review's code, in the order repos.yaml lists them.

    A source's clone is found, or made from its `url:`, only when a step
    reaches it (versions.ensure_clone), so a later source is neither cloned
    nor asked when an earlier one had what was needed. What was cloned or
    fetched, and in which source, goes in `log`."""

    def __init__(self, ws: Path, rows: Sequence[Mapping[str, Any]]):
        self.ws = Path(ws)
        self.rows = [dict(r) for r in rows]
        self.have: dict[str, dict[str, Any]] = {}     # name -> ensure_clone's answer
        self.tags: dict[str, dict[str, Any]] = {}     # tag -> find_tag's answer
        self.log: list[dict[str, Any]] = []

    def __bool__(self) -> bool:
        return bool(self.rows)

    @property
    def many(self) -> bool:
        return len(self.rows) > 1

    def names(self) -> list[str]:
        return [r["name"] for r in self.rows]

    def text(self) -> str:
        return versions.sources_text(self.rows)

    def ensure(self, src: Mapping[str, Any]) -> Optional[str]:
        """The source's clone, made from its url when there is none."""
        if src["name"] not in self.have:
            self.have[src["name"]] = versions.ensure_clone(self.ws, src)
        return self.have[src["name"]]["clone"]

    def here(self, src: Mapping[str, Any]) -> Optional[str]:
        """The source's clone when one is already here; none is made."""
        if src["name"] not in self.have:
            named = src.get("clone")
            if not ((named and checkouts.is_clone(str(named)))
                    or checkouts.is_clone(str(versions.own_clone(self.ws, src["name"])))):
                return None
        return self.ensure(src)

    def why_no_clone(self) -> str:
        """Why no source has a clone, for the sources asked."""
        rows = [(n, h["why"]) for n, h in self.have.items() if h["clone"] is None]
        if len(rows) == 1:
            return str(rows[0][1])
        return "; ".join(_in(n, str(w)) for n, w in rows)

    def find_tag(self, tag: str) -> dict[str, Any]:
        """Tag `tag` looked up in each source in turn (its clone, then its
        origin: checkouts.fetch_tag), stopping at the first that has it:
        {full, where, src, clone, why, no_clone}. `no_clone`: no source had
        a clone to look it up in."""
        if tag in self.tags:
            return self.tags[tag]
        out: dict[str, Any] = {"full": None, "where": None, "src": None, "clone": None,
                               "why": None, "no_clone": False}
        tried: list[tuple[str, str]] = []
        clones = 0
        for src in self.rows:
            clone = self.ensure(src)
            if clone is None:
                tried.append((src["name"], "there is no clone to look the tag up in: "
                                           f"{self.have[src['name']]['why']}"))
                continue
            clones += 1
            got = checkouts.fetch_tag(clone, tag)
            if got["full"]:
                if got["fetched"]:
                    self.log.append({"what": "tag", "tag": tag, "commit": got["full"],
                                     "repo": src["name"], "clone": clone})
                out.update(full=got["full"], where=got["where"], src=src, clone=clone)
                break
            tried.append((src["name"], got["why"]))
        if out["full"] is None:
            out["no_clone"] = clones == 0
            out["why"] = (tried[0][1] if len(tried) == 1
                          else "; ".join(_in(n, w) for n, w in tried))
        self.tags[tag] = out
        return out

    def place(self, commits: Mapping[str, str]) -> dict[str, Any]:
        """One clone that holds every commit in `commits` ({side: commit}),
        for git log and diff: {src, clone, placed, full: {side: full},
        found: {side: [source names]}, why: {side: [(name, why)]}}.

        First, with no network: the first source, in order, whose clone is
        already here and holds them all. Else, in order, each source (made
        from its url when need be) with the missing commits fetched by sha
        from its own origin; the first that then holds them all. When none
        does, `src` and `clone` name the first source with a clone, and
        `placed` is False. With no commit to place, the first source with
        a clone."""
        def holds(clone: str) -> dict[str, Optional[str]]:
            return {s: checkouts.full_commit(clone, c) for s, c in commits.items()}

        for src in self.rows:
            clone = self.here(src)
            if clone is not None:
                got = holds(clone)
                if all(got.values()):
                    return {"src": src, "clone": clone, "placed": True, "full": got,
                            "found": {}, "why": {}}
        first: Optional[tuple[dict[str, Any], str]] = None
        full: dict[str, Optional[str]] = {s: None for s in commits}
        found: dict[str, list[str]] = {s: [] for s in commits}
        why: dict[str, list[tuple[str, str]]] = {s: [] for s in commits}
        for src in self.rows:
            clone = self.ensure(src)
            if clone is None:
                continue
            first = first or (src, clone)
            got = holds(clone)
            for s, c in commits.items():
                if got[s] is None:
                    f = checkouts.fetch_commit(clone, c)
                    got[s] = f["full"]
                    if f["fetched"]:
                        self.log.append({"what": "commit", "commit": f["full"],
                                         "asked_for": c, "repo": src["name"], "clone": clone})
                    if f["full"] is None:
                        why[s].append((src["name"], str(f["why"])))
            for s, v in got.items():
                if v:
                    found[s].append(src["name"])
                    full[s] = full[s] or v
            if all(got.values()):
                return {"src": src, "clone": clone, "placed": True, "full": got,
                        "found": {}, "why": {}}
        src, clone = first if first else (None, None)
        return {"src": src, "clone": clone, "placed": False, "full": full, "found": found,
                "why": why}


def _containers(unit: Mapping[str, Any]) -> set[str]:
    return set(unit.get("containers") or []) | {unit["component"]}


def _rows(ws: Path, day: str, pool: str, unit: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """The side's image rows in the day's versions.json."""
    doc = _load(Path(ws) / "snapshots" / day / "versions.json") or {}
    names = _containers(unit)
    return [r for comp, rs in ((doc.get("pools") or {}).get(pool) or {}).items()
            for r in rs or [] if r.get("container") in names
            and (unit["component"] != "vllm" or comp not in vllm_info.NOT_SERVERS
                 or r.get("container") == "vllm")]


def _images(ws: Path, day: str, pool: str, unit: Mapping[str, Any]) -> list[str]:
    return sorted({str(r.get("image")) for r in _rows(ws, day, pool, unit) if r.get("image")})


def _digests(ws: Path, day: str, pool: str, unit: Mapping[str, Any]) -> list[str]:
    """The side's image digests: from `image_id` (where a tagged image keeps
    its digest), or from an image named by its digest."""
    return sorted({d for r in _rows(ws, day, pool, unit)
                   for d in (vllm_info.digest(r.get("image_id")),
                             vllm_info.digest(r.get("image"))) if d})


def _short(digest: str) -> str:
    return digest[:len("sha256:") + 12]


def _near(entries: Sequence[Mapping[str, str]], day: str) -> Mapping[str, str]:
    """The entry read nearest to `day` (the earlier one on a tie)."""
    return min(entries, key=lambda e: (abs(versions._n(e["day"]) - versions._n(day)), e["day"]))


def _from_digests(ws: Path, unit: Mapping[str, Any], pool: str, day: str, other_day: str
                  ) -> dict[str, Any]:
    """The EPP commit the side's image digests name on any stored day
    (versions.epp_commits_by_digest): {commit, source} or {note}, or {} when
    the side has no digest. Never a guess: a digest reported with two
    commits gives none, and so do digests that name different commits.

    On a changeover day the old router's pods can still run next to the new
    ones. When the side's digests name more than one commit, the digests
    that also ran on the other side's day are left out, and the rest must
    name one commit."""
    mine = _digests(ws, day, pool, unit)
    if not mine:
        return {}
    known = versions.epp_commits_by_digest(ws, _containers(unit))

    def one(ds: Sequence[str]) -> Optional[str]:
        # A digest reported with two commits makes the set bigger than one,
        # so it names none here too
        commits = {e["commit"] for d in ds for e in known.get(d) or []}
        return commits.pop() if len(commits) == 1 and all(known.get(d) for d in ds) else None

    use, left_out = list(mine), []
    commit = one(use)
    if commit is None and len(mine) > 1:
        other = set(_digests(ws, other_day, pool, unit))
        rest = [d for d in mine if d not in other]
        if rest and len(rest) < len(mine) and one(rest):
            use, left_out, commit = rest, [d for d in mine if d in other], one(rest)
    if commit is None:
        # The clash is checked only now: a clashing digest the changeover
        # step left out does not stop the rest from naming a commit
        clash = {d: known[d] for d in mine
                 if len({e["commit"] for e in known.get(d) or []}) > 1}
        if clash:
            return {"note": "; ".join(
                f"image {_short(d)} was reported with more than one commit ("
                + ", ".join(f"{e['commit']} on {e['day']} by pod {e['pod']}" for e in es)
                + "), so it names none" for d, es in sorted(clash.items()))}
        unread = [d for d in mine if not known.get(d)]
        named = sorted({e["commit"] for d in mine for e in known.get(d) or []})
        why = (f"no stored day's build info ties image {', '.join(map(_short, unread))} to a "
               "commit" if unread else "")
        if len(named) > 1:
            why += ("; " if why else "") + (f"its images name {len(named)} commits: "
                                            f"{', '.join(named)}")
        return {"note": f"the EPP image digests on {day}: {why}"}
    e = _near([x for d in use for x in known[d]], day)
    d = next(d for d in use if e in known[d])
    src = f"snapshots/{e['day']} {versions.EPP_INFO_LABEL}: pod {e['pod']} ran {_short(d)}"
    if left_out:
        src += (f" (also running on {day}: {', '.join(map(_short, left_out))}, which ran on "
                f"{other_day} too)")
    return {"commit": commit, "source": src}


def image_tag(image: str) -> Optional[str]:
    """The tag in `registry/name:tag` (or `...:tag@sha256:...`); None when the
    image is named by its digest only."""
    last = image.split("@", 1)[0].rsplit("/", 1)[-1]
    if ":" not in last:
        return None
    tag = last.rsplit(":", 1)[1]
    return tag if TAG.match(tag) else None


def _supplied_rows(ws: Path, days: Sequence[str]) -> list[dict[str, Any]]:
    """Dated versions the owner supplied: supplied-versions.yaml, and the
    copy each day's versions.json kept."""
    rows: list[dict[str, Any]] = []
    p = Path(ws) / versions.SUPPLIED_FILE
    if p.is_file():
        doc = yaml.safe_load(p.read_text(encoding="utf-8")) or []
        rows += [dict(x, where=versions.SUPPLIED_FILE) for x in doc if isinstance(x, Mapping)]
    for d in days:
        doc = _load(Path(ws) / "snapshots" / d / "versions.json") or {}
        rows += [dict(x, where=f"snapshots/{d}/versions.json") for x in doc.get("supplied") or []
                 if isinstance(x, Mapping)]
    return rows


def _from_supplied(rows: Sequence[Mapping[str, Any]], names: Sequence[str], pool: str,
                   side: str, old_day: str, new_day: str) -> Optional[dict[str, Any]]:
    """The latest dated entry for these names that holds on the side's day:
    old, dated on or before the old day; new, dated after the old day and on
    or before the new one. An undated entry can't be placed in time: unused."""
    best = None
    for x in rows:
        if str(x.get("component")) not in names or x.get("pool") not in (None, pool):
            continue
        value, date = str(x.get("value") or "").strip().lower(), str(x.get("date") or "")
        if not versions.COMMIT.match(value) or not re.match(r"^\d{4}-\d{2}-\d{2}", date):
            continue
        date = date[:10]
        ok = date <= old_day if side == "old" else old_day < date <= new_day
        if ok and (best is None or date > best["date"]):
            best = {"commit": value, "date": date, "where": x["where"], "note": x.get("note")}
    return best


def _tag_where(got: Mapping[str, Any], many: bool) -> str:
    """Where Sources.find_tag found a tag, in words (naming the source when
    there are several)."""
    of = f"{got['src']['name']}'s " if many else "the "
    if got["where"] == "clone":
        return f"a tag in {of}clone {got['clone']}"
    return f"a tag on {of}clone's origin (its commit fetched into {got['clone']})"


def resolve_side(ws: Path, *, unit: Mapping[str, Any], side: str, day: str, old_day: str,
                 new_day: str, sources: Optional[Sources],
                 cluster: scope.Cluster, owner: Optional[Mapping[str, Any]],
                 supplied: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """{side, day, images, tag, commit, how, source, note, in_clone, full,
    fetch_failed}, and `found_in` (the source a tag was found in) when
    there are several sources. A release or image tag is looked up in each
    source in turn (Sources.find_tag). `in_clone`, `full` and
    `fetch_failed` are left for prepare_one, which puts both sides in one
    clone (Sources.place). What was fetched goes in the sources' log (not
    in the result, so the material reads the same before and after a
    fetch)."""
    srcs = sources if sources is not None else Sources(ws, [])
    pool = unit["pool_id"]
    images = _images(ws, day, pool, unit)
    tags = sorted({t for t in (image_tag(i) for i in images) if t})
    out: dict[str, Any] = {"side": side, "day": day, "images": images,
                           "tag": tags[0] if len(tags) == 1 else None, "commit": None,
                           "how": "missing", "source": None, "note": None, "in_clone": None,
                           "full": None, "fetch_failed": None}
    if srcs.many:
        out["found_in"] = None
    notes = []
    if owner and owner.get(side):
        how = ANSWER_WORDS.get(str(owner.get("source") or "inbox"), "inbox answer")
        out.update(commit=owner[side], how="supplied",
                   source=f"the owner ({owner['who']}, {how} {owner['item_id']})")
    if out["commit"] is None:
        names = sorted({unit["component"], *unit["roles"], *srcs.names()})
        got = _from_supplied(supplied, names, pool, side, old_day, new_day)
        if got:
            out.update(commit=got["commit"], how="supplied",
                       source=f"{got['where']} (dated {got['date']})", note=got.get("note"))
    if out["commit"] is None and unit["component"] == "vllm":
        seen = versions.vllm_seen(ws, day, pool)
        if seen.get("version"):
            code = vllm_info.ref(seen["version"])
            src = f"vLLM {seen['version']}: {seen['source']}"
            # A version the image's tag named is a tag, not what a server said
            from_tag = seen.get("from") == vllm_info.HOW_TAG
            if code["commit"]:
                out.update(commit=code["commit"], how="measured", source=src)
            elif code["tag"] and srcs:
                got = srcs.find_tag(code["tag"])
                if got["full"]:
                    where = (f", {_tag_where(got, srcs.many)}" if from_tag
                             else f" in {got['src']['name']}" if srcs.many else "")
                    out.update(commit=got["full"], how="from-tag" if from_tag else "measured",
                               source=f"{src}; tag {code['tag']}{where}")
                    if srcs.many:
                        out["found_in"] = got["src"]["name"]
                elif got["no_clone"]:
                    notes.append(f"vLLM said version {seen['version']} on {day}; the tag "
                                 f"{code['tag']} can't be looked up: no local clone")
                else:
                    tried = f" (tried {srcs.text()})" if srcs.many else ""
                    notes.append(f"vLLM said version {seen['version']} on {day}, and tag "
                                 f"{code['tag']} could not be found{tried}: {got['why']}")
            elif code["tag"]:
                notes.append(f"vLLM said version {seen['version']} on {day}; the tag "
                             f"{code['tag']} can't be looked up: no local clone")
            else:
                notes.append(f"vLLM said version {seen['version']} on {day}, which names no "
                             "commit or release tag")
        else:
            notes.append(f"the vLLM version on {day} is not known: {seen['why']}")
    digest_note = None
    if out["commit"] is None and unit["component"] == "epp":
        got = _from_digests(ws, unit, pool, day, new_day if side == "old" else old_day)
        if got.get("commit"):
            out.update(commit=got["commit"], how="measured", source=got["source"])
        digest_note = got.get("note")
    if out["commit"] is None and unit["component"] == "epp":
        # By router name: the routers the day itself ran (its saved traffic,
        # else its own cluster.yaml), as roles in today's cluster.yaml have
        # no dates (issue #102)
        ran = versions.epp_build_of_day(ws, day, pool, cluster)
        names, where, got = ran["names"], ran["where"], ran["info"]
        if got and len(got.get("commits") or []) == 1:
            out.update(commit=got["commits"][0], how="measured",
                       source=f"snapshots/{day} {versions.EPP_INFO_LABEL} (EPP "
                              f"{', '.join(names)}, from {where})")
        elif not names:
            notes.append(f"{where} lists no active EPP for pool {pool}")
        elif got is None:
            notes.append(f"{day} did not record the EPP build info "
                         f"({versions.EPP_INFO_LABEL})")
        elif got.get("error") or len(got.get("commits") or []) > 1:
            notes.append(f"the EPP build info on {day} gave "
                         f"{got.get('commits') or got.get('error')}")
        elif got.get("other_pods"):
            notes.append(f"the EPP build info on {day} named commits for pods "
                         f"{', '.join(got['other_pods'])}, which {where} does not list as "
                         f"pool {pool}'s active EPP ({', '.join(names)})")
        else:
            notes.append(f"the EPP build info on {day} named no commit for any pod")
    if out["commit"] is None and digest_note:
        notes.append(digest_note)
    if out["commit"] is None:
        if not images:
            notes.append(f"snapshots/{day}/versions.json names no {unit['component']} image "
                         f"for pool {pool}")
        elif len(tags) > 1:
            notes.append(f"the pods ran {len(tags)} different tags on {day}: {', '.join(tags)}")
        elif not tags:
            notes.append(f"the image on {day} is named by its digest only, and no recorded "
                         "data ties that digest to a commit")
        elif SHA_TAG.match(tags[0]):
            # A CI convention: the image tag names the commit built, not a git tag
            out.update(commit=SHA_TAG.match(tags[0]).group(1), how="from-tag",
                       source=f"image tag {tags[0]} (a commit, not a git tag)")
        else:
            got = srcs.find_tag(tags[0]) if srcs else {"no_clone": True}
            if got.get("full"):
                out.update(commit=got["full"], how="from-tag",
                           source=f"image tag {tags[0]}, {_tag_where(got, srcs.many)}")
                if srcs.many:
                    out["found_in"] = got["src"]["name"]
            elif got["no_clone"]:
                notes.append(f"the image tag {tags[0]} can't be looked up: no local clone")
            elif srcs.many:
                notes.append(f"the image tag {tags[0]} is not a tag in any source's clone "
                             f"(tried {srcs.text()}), and Ascender could not get it from "
                             f"their origins: {got['why']}")
            else:
                clone = srcs.have[srcs.names()[0]]["clone"]
                notes.append(f"the image tag {tags[0]} is not a tag in the clone {clone}, and "
                             f"Ascender could not get it from the clone's origin: {got['why']}")
    if notes and out["note"] is None:
        out["note"] = "; ".join(notes)
    return out


# --------------------------------------------------------------------------- #
# The owner's answers to this review's own items (read, never written)
# --------------------------------------------------------------------------- #

_SIDE_VALUE = re.compile(r"\b(old|new)\s*[=:]\s*([0-9a-fA-F]{7,40})\b")


def _asks(ws: Path, rel: str) -> list[dict[str, Any]]:
    """This review's "missing" items, oldest first."""
    ref = f"{rel}/{MATERIAL_JSON}"
    return sorted((it for it in inbox.items(ws) if it.get("kind") == KIND
                   and ref in (it.get("refs") or [])),
                  key=lambda it: (str(it.get("created_at")), str(it["item_id"])))


def _parse_value(value: Optional[str], need: Sequence[str]) -> dict[str, str]:
    v = str(value or "").strip()
    found = {s: c.lower() for s, c in _SIDE_VALUE.findall(v)}
    if not found and versions.COMMIT.match(v.lower()) and len(need) == 1:
        found = {need[0]: v.lower()}
    return found


def supplied_commits(iid: str, value: Optional[str], need: Sequence[str]) -> dict[str, str]:
    """{side: commit} from a `supplied` answer's value; ReviewError when it
    names no commit."""
    got = _parse_value(value, need)
    if not got:
        raise ReviewError(f"the answer to {iid} says supplied, but `value: {value}` names no "
                          "commit (7 to 40 hex digits; `old=<commit> new=<commit>` for both)")
    return got


def _recorded_live(ws: Path, folder: str) -> dict[str, dict[str, Any]]:
    """The answers given in chat or on the page to this review's questions,
    as this step recorded them when it acted on them (the first one for
    each item). They hold what an answer file holds, so later runs use a
    supplied commit or a skip again, as they would a file's."""
    p = ledger.workspace_events(ws)
    out: dict[str, dict[str, Any]] = {}
    if not p.is_file():
        return out
    for e in ledger.read(p):
        d = e.get("detail") or {}
        if (e.get("kind") not in ANSWER_EVENTS or e.get("source") not in ledger.LIVE_SOURCES
                or d.get("review") != folder or not d.get("answer_digest")
                or not d.get("item_id")):
            continue
        out.setdefault(str(d["item_id"]), {
            "item_id": str(d["item_id"]), "choice": d.get("choice"), "who": e.get("who"),
            "value": d.get("value"), "note": d.get("note"), "source": e["source"],
            "answer_digest": d["answer_digest"]})
    return out


def read_answers(ws: Path, rel: str, need: Sequence[str],
                 live: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]:
    """{supplied: {side: commit, who, item_id, source}, fetched: [...],
    skip: {...}, problems: [...], rows: [...]} from the owner's answers to
    this review's items: one given just now in chat or on the page (`live`),
    one given that way before (its event), or the answer file. A bare
    `value: <commit>` stands for the one side in `need` (the sides with no
    commit in the clone); with both, it must say which."""
    out: dict[str, Any] = {"supplied": {}, "fetched": [], "skip": None, "problems": [],
                           "rows": []}
    given = {str(a["item_id"]): a for a in live}
    recorded = _recorded_live(ws, Path(rel).name)
    for it in _asks(ws, rel):
        iid = str(it["item_id"])
        ans = given.get(iid) or recorded.get(iid)
        if ans is None:
            try:
                ans = inbox.read_answer(ws, iid)
            except inbox.InboxError as exc:
                out["problems"].append(f"the answer to {iid} can't be read: {exc}")
                continue
            if ans is None:
                continue
            ans = dict(ans, source="inbox")
        if ans["choice"] not in [c["choice"] for c in ASK_CHOICES]:
            out["problems"].append(f"the answer to {iid} chose {ans['choice']!r}, not one of "
                                   f"{[c['choice'] for c in ASK_CHOICES]}")
            continue
        row = {"item_id": iid, "choice": ans["choice"], "who": ans["who"],
               "value": ans["value"], "note": ans["note"], "digest": ans["answer_digest"],
               "source": str(ans.get("source") or "inbox")}
        if ans["choice"] == "supplied":
            try:
                got = supplied_commits(iid, ans["value"], need)
            except ReviewError as exc:
                out["problems"].append(str(exc))
                continue
            row["commits"] = got
            out["supplied"].update(got)
            out["supplied"].update(who=ans["who"], item_id=iid, source=row["source"])
        elif ans["choice"] == "fetched":
            out["fetched"].append(row)
        elif ans["choice"] == "skip":
            out["skip"] = row
        out["rows"].append(row)
    return out


def _record_answers(ws: Path, unit: Mapping[str, Any], cid: str, day: str, folder: str,
                    answers: Mapping[str, Any], resolved: bool, *, by: str,
                    at: Optional[str]) -> list[str]:
    """Each answer that was acted on: an event (the answer's source, the
    owner's name, its digest) and the item marked handled. A `fetched`
    answer is acted on only once the commit is found. The events go first:
    a live answer's event is what later runs read it back from, so no item
    is marked handled without it."""
    lines = []
    evs, done = [], []
    for row in answers["rows"]:
        if row["choice"] == "fetched" and not resolved:
            lines.append(f"{row['who']} answered fetched ({row['item_id']}), but something is "
                         "still missing (see material.md)")
            continue
        if row["choice"] == "skip":
            kind, result = "code-review-skipped", "the review is skipped"
        elif row["choice"] == "supplied":
            kind = "fact-supplied"
            result = "used " + ", ".join(f"{s} {c}" for s, c in sorted(row["commits"].items()))
        else:
            kind, result = "fact-supplied", "looked again: found"
        evs.append(ledger.make(
            kind, who=row["who"], source=row["source"], cluster_id=cid,
            pool_id=unit["pool_id"], key=["code-review", folder, row["item_id"], row["digest"]],
            at=at, snapshot_id=day,
            detail={"review": folder, "item_id": row["item_id"], "choice": row["choice"],
                    "value": row["value"], "note": row["note"], "result": result,
                    "answer_digest": row["digest"]}))
        done.append((row, result))
    ledger.append(ledger.workspace_events(ws), evs)
    for row, result in done:
        try:
            inbox.mark_handled(ws, row["item_id"], by=by, result=result,
                               answer_digest=row["digest"], at=at)
        except inbox.InboxError as exc:
            lines.append(f"{row['item_id']}: {exc}")
    return lines


def _record_fetches(ws: Path, unit: Mapping[str, Any], cid: str, day: str, folder: str,
                    srcs: Sources, *, by: str, at: Optional[str]) -> list[str]:
    """What Ascender cloned or fetched for this review, in each source: an
    event each (source agent, naming the source), and a line for the
    output. A second run fetches nothing, so it adds nothing."""
    if not srcs:
        return []
    evs, lines = [], []
    for src in srcs.rows:
        have = srcs.have.get(src["name"])
        if not have:
            continue
        if have.get("note"):
            lines.append(have["note"])
        if have.get("made"):
            lines.append(f"cloned {src.get('url')} into {have['clone']}")
            evs.append(ledger.make(
                "cloned", who=by, source="agent", cluster_id=cid, pool_id=unit["pool_id"],
                key=["code-review", "cloned", src["name"], have["clone"]], at=at,
                snapshot_id=day,
                detail={"review": folder, "repo": src["name"], "url": src.get("url"),
                        "clone": have["clone"]}))
    seen = set()
    for x in srcs.log:
        if (x["repo"], x["commit"]) in seen:
            continue
        seen.add((x["repo"], x["commit"]))
        what = f"tag {x['tag']}" if x["what"] == "tag" else f"commit {x['asked_for']}"
        lines.append(f"fetched {what} ({x['commit']}) from the origin of {x['clone']}")
        evs.append(ledger.make(
            "fetched", who=by, source="agent", cluster_id=cid, pool_id=unit["pool_id"],
            key=["code-review", "fetched", x["repo"], x["commit"]], at=at, snapshot_id=day,
            detail={"review": folder, "repo": x["repo"], "clone": x["clone"],
                    "commit": x["commit"], "asked_for": x.get("asked_for") or x.get("tag")}))
    ledger.append(ledger.workspace_events(ws), evs)
    return lines


# --------------------------------------------------------------------------- #
# The material
# --------------------------------------------------------------------------- #


def _commits(clone: str, old: str, new: str) -> dict[str, Any]:
    r = _git("-C", clone, "log", "--no-show-signature", "--format=%H%x09%cs%x09%s",
             f"{old}..{new}")
    if r.returncode != 0:
        raise ReviewError(f"git log {old[:12]}..{new[:12]} failed: {r.stderr.strip()}")
    rows = [dict(zip(("commit", "date", "subject"), (line.split("\t", 2) + ["", ""])[:3]))
            for line in r.stdout.splitlines() if line.strip()]
    back = _git("-C", clone, "log", "--no-show-signature", "--format=%H", f"{new}..{old}")
    if back.returncode != 0:
        raise ReviewError(f"git log {new[:12]}..{old[:12]} failed: {back.stderr.strip()}")
    return {"count": len(rows), "shown": min(len(rows), MAX_COMMITS),
            "list": rows[:MAX_COMMITS],
            "only_in_old": len([x for x in back.stdout.splitlines() if x.strip()])}


def _files(clone: str, old: str, new: str) -> dict[str, Any]:
    r = _git("-C", clone, "diff", "--name-status", "--no-ext-diff", old, new)
    if r.returncode != 0:
        raise ReviewError(f"git diff {old[:12]} {new[:12]} failed: {r.stderr.strip()}")
    rows = []
    for line in r.stdout.splitlines():
        parts = line.split("\t")
        if len(parts) >= 2:
            rows.append({"status": parts[0], "path": parts[-1],
                         "old_path": parts[1] if len(parts) > 2 else None})
    return {"count": len(rows), "shown": min(len(rows), MAX_FILES), "list": rows[:MAX_FILES]}


def _case_row(c: Mapping[str, Any]) -> dict[str, Any]:
    closed = c.get("closed") or None
    return {"case_id": c["case_id"], "title": c.get("title"), "status": c.get("status"),
            "stage": c.get("stage"), "waiting": c.get("waiting"),
            "closed": ({k: closed.get(k) for k in ("as", "reason", "at")} if closed else None),
            "cause_label": c.get("cause_label"), "conditions": c.get("conditions") or {},
            "components": versions.case_components(c),
            "rules": sorted({str((s.get("key") or {}).get("rule")) for s in c.get("signals") or []
                             if (s.get("key") or {}).get("rule")}),
            "signals": sorted({str(s.get("key_text") or s.get("fingerprint"))
                               for s in c.get("signals") or []})}


def _cases(ws: Path, pool: str) -> dict[str, list[dict[str, Any]]]:
    q = store.LocalWorkQueue(ws)
    return {"open": [_case_row(c) for c in sorted(q.open_cases(pool), key=lambda c: c["case_id"])],
            "closed": [_case_row(c) for c in sorted(q.closed_cases(pool),
                                                    key=lambda c: c["case_id"])]}


def _side_text(s: Mapping[str, Any]) -> str:
    if not s["commit"]:
        return f"missing ({s['note'] or 'nothing recorded names it'})"
    where = ("" if s["in_clone"] is None else " (in the clone)" if s["in_clone"]
             else " (NOT in the clone)")
    return f"`{s['full'] or s['commit']}`{where}: {s['how']}, from {s['source']}"


def material_md(m: Mapping[str, Any]) -> str:
    repo = m.get("repo") or {}
    lines = [f"# Code review material: {m['component']} on pool {m['pool_id']} ({m['day']})", "",
             f"The {m['component']} image of pool `{m['pool_id']}` changed between "
             f"{m['old']['day']} and {m['day']}.", "",
             f"- Repo: {repo.get('name') or 'none named in repos.yaml'}"
             + (f", local clone `{repo['clone']}`" if repo.get("clone") else "")
             + (f" (sources tried in order: {', then '.join(m['sources'])})"
                if m.get("sources") else ""),
             f"- Old ({m['old']['day']}): {_side_text(m['old'])}",
             f"- New ({m['new']['day']}): {_side_text(m['new'])}"]
    for side in SIDES:
        if m[side]["images"]:
            lines.append(f"- {side.title()} image(s): " + ", ".join(f"`{i}`"
                                                                   for i in m[side]["images"]))
    lines += ["", f"Status: **{m['status']}**."]
    if m["status"] == "skipped":
        sk = m.get("skipped") or {}
        lines += ["", f"{sk.get('who')} chose to skip this review ({sk.get('item_id')})."]
        return "\n".join(lines) + "\n"
    if m["status"] == "same-commit":
        lines += ["", "The old and the new image hold the same commit: no code to review."]
        return "\n".join(lines) + "\n"
    if m["status"] != "ready":
        lines += ["", "Not ready to review. What is missing:", ""]
        lines += [f"- {x}" for x in m["missing"]]
        lines += ["", "The owner is asked in the inbox"
                  + (f" ({', '.join(m['asked'])})" if m["asked"] else "")
                  + ". What Ascender could fetch or clone itself, it did. Run the prepare "
                    "step again after the owner answers."]
        return "\n".join(lines) + "\n"
    cm, fl = m["commits"], m["files"]
    old, new = m["old"]["full"], m["new"]["full"]
    lines += ["", f"## Commits ({cm['count']}, {old[:12]}..{new[:12]})", ""]
    if cm["only_in_old"]:
        lines += [f"Note: the old version has {cm['only_in_old']} commit(s) the new one does "
                  "not (a downgrade, or another branch).", ""]
    lines += [f"- `{c['commit'][:12]}` {c['date']} {c['subject']}" for c in cm["list"]]
    if cm["shown"] < cm["count"]:
        lines.append(f"- ... {cm['count'] - cm['shown']} more: `git -C {repo['clone']} log "
                     f"{old}..{new}`")
    lines += ["", f"## Files changed ({fl['count']})", ""]
    lines += [f"- {f['status']} `{f['path']}`" + (f" (was `{f['old_path']}`)" if f["old_path"]
                                                  else "") for f in fl["list"]]
    if fl["shown"] < fl["count"]:
        lines.append(f"- ... {fl['count'] - fl['shown']} more")
    lines += ["", "## Cases to read it against", ""]
    for title, rows in (("Open", m["cases"]["open"]), ("Closed", m["cases"]["closed"])):
        lines += [f"### {title} ({len(rows)})", ""]
        if not rows:
            lines += ["None.", ""]
        for c in rows:
            state = (f"stage {c['stage']}" + (f", waiting: {c['waiting']}" if c["waiting"] else "")
                     if c["status"] == "open" else
                     f"closed as {(c['closed'] or {}).get('as')}: "
                     f"{(c['closed'] or {}).get('reason')}")
            cond = (json.dumps(c["conditions"], sort_keys=True) if c["conditions"]
                    else "none recorded")
            lines += [f"- `{c['case_id']}`: {c['title']} ({state})",
                      f"  - components: {', '.join(c['components']) or 'none named'}; rules: "
                      f"{', '.join(c['rules']) or 'none'}",
                      f"  - conditions: {cond}"]
        lines.append("")
    lines += ["## What to write", "",
              f"Read the diff in the local clone, read only (never fetch or check out by "
              f"hand; the prepare step fetches what is missing): `git -C "
              f"{repo['clone']} log {old}..{new}` and `git -C {repo['clone']} diff {old} {new} "
              "-- <path>`.", "",
              f"Write `{REVIEW}` in this folder. For each case above: does the new code fix, "
              "worsen, or newly enable anything in it? Say \"nothing found\" when nothing. "
              "Name the file and commit for each claim. Then post it: `ascender changes "
              f"code-review --post {m['folder']}`.", ""]
    return "\n".join(lines)


def _ask(ws: Path, *, unit: Mapping[str, Any], day: str, cid: str, folder: Path,
         missing: list[str], repo: Optional[Mapping[str, Any]], srcs: Optional[Sources] = None,
         at: Optional[str], by: str, both: bool) -> str:
    rel = _rel(ws, folder)
    comp, pool = unit["component"], unit["pool_id"]
    body = [f"The {comp} image of pool `{pool}` changed on {day}. To review the new code "
            "against the pool's findings (in progress and done), Ascender needs the old and "
            "the new commit in a local clone. What is missing:", ""]
    body += [f"- {x}" for x in missing]
    many = bool(srcs and srcs.many)
    body += ["", ("Ascender looks for a tag in each of the sources repos.yaml lists for "
                  f"{comp} ({srcs.text()}), in that order, and needs both commits in one "
                  "of their clones. It fetches a missing commit or tag from each source's "
                  "own origin by itself" if many else
                  "Ascender fetches a missing commit or tag from the clone's origin by itself")
             + ", and clones a repo whose `url:` repos.yaml gives; here that failed, could not "
             "be tried, or the commit is not known at all. Then answer:", "",
             "- `fetched`: you fetched the commit or the tag into the clone yourself (for "
             f"example `git -C {repo['clone'] if repo and repo.get('clone') else '<clone>'} "
             "fetch --tags origin`), or named the clone, or its `url:`, in repos.yaml "
             f"(`components: [{comp}]`).",
             "- `supplied`: you know the commit; add `value: <commit>`"
             + (" (here: `value: old=<commit> new=<commit>`)" if both else "") + ".",
             "- `skip`: don't review this one.", "",
             "An answer on the page or in chat (`ascender inbox answer "
             "<item> --choice ...`) is acted on at once: Ascender prepares this review again "
             "with it. A `fetched` answer counts only once the commit is found. An answer "
             "file is acted on by `ascender inbox apply` or the next `ascender changes "
             f"code-review --day {day} --pool {pool}`. Instead of answering, you can also add "
             "a dated entry to supplied-versions.yaml and run that command.", "",
             f"See `{rel}/{MATERIAL_MD}`."]
    key = [folder.name, "missing", sorted(missing)]
    path, _ = inbox.write_item(
        ws, day=day, kind=KIND, key=key,
        title=f"Code review of {comp} on pool {pool} ({day}): " + missing[0].split(":")[0],
        body="\n".join(body), choices=ASK_CHOICES, cluster_id=cid, pool_id=pool,
        refs=[f"{rel}/{MATERIAL_JSON}", f"{CHANGES}/{day}.json"],
        created_by=f"ascender changes code-review ({by})", at=at)
    return path.stem


def old_side_day(doc: Mapping[str, Any], unit: Mapping[str, Any]) -> Optional[str]:
    """The day the old side is read from. Each change was compared with the
    day the versions were compared with, or with its own older `was_day`
    (the newest day that recorded its server, when the day between missed
    it). This is the newest of those days. When the unit's changes name
    different days, no one day recorded them all, so a change last
    recorded on an older day has no old image on the day chosen."""
    base = (doc.get("compared_with") or {}).get("versions")
    days = {str(c.get("was_day") or base) for c in unit.get("changes") or []
            if c.get("was_day") or base}
    return max(days) if days else base


def prepare_one(ws: Path, *, doc: Mapping[str, Any], unit: Mapping[str, Any],
                cluster: scope.Cluster, by: str, at: Optional[str],
                live: Sequence[Mapping[str, Any]] = ()) -> dict[str, Any]:
    """Prepare one review. `live`: an answer just given in chat or on the
    page to one of its questions (answer_ask), used as an answer file is."""
    day = doc["snapshot_id"]
    old_day = old_side_day(doc, unit)
    if not old_day:
        raise ReviewError(f"changes/{day}.json compared the versions with no earlier day")
    cid = doc.get("cluster_id") or cluster.cluster_id
    folder = review_root(ws) / folder_name(day, unit["pool_id"], unit["component"])
    rel = _rel(ws, folder)
    srcs = Sources(ws, _repos(ws, unit))
    m: dict[str, Any] = {"schema": SCHEMA, "folder": folder.name, "day": day,
                         "compared_with": old_day, "cluster_id": cid, "pool_id": unit["pool_id"],
                         "component": unit["component"], "roles": unit["roles"],
                         "changes": unit["changes"], "repo": None,
                         "missing": [], "asked": [],
                         "review_file": REVIEW}
    if srcs.many:
        m["sources"] = srcs.names()
    supplied = _supplied_rows(ws, [old_day, day])

    def sides(owner: Optional[Mapping[str, Any]]) -> tuple[dict[str, dict[str, Any]],
                                                          dict[str, Any]]:
        got = {side: resolve_side(ws, unit=unit, side=side, day=d, old_day=old_day,
                                  new_day=day, sources=srcs, cluster=cluster,
                                  owner=owner, supplied=supplied)
               for side, d in (("old", old_day), ("new", day))}
        if not srcs:
            return got, {"src": None, "clone": None, "placed": False}
        # Both commits in one clone: git log and diff need them together
        where = srcs.place({k: s["commit"] for k, s in got.items() if s["commit"]})
        for k, s in got.items():
            if not s["commit"] or where["clone"] is None:
                continue
            s["full"] = where["full"][k]
            s["in_clone"] = bool(where["placed"] or where["src"]["name"] in where["found"][k])
            ws_ = where["why"].get(k) or []
            if ws_ and not s["in_clone"]:
                s["fetch_failed"] = (ws_[0][1] if len(ws_) == 1 and not srcs.many
                                     else "; ".join(_in(n, w) for n, w in ws_))
        return got, where

    first, where = sides(None)
    answers = read_answers(ws, rel, [k for k, s in first.items() if not s["full"]], live)
    if answers["supplied"]:
        first, where = sides(answers["supplied"])
    m.update(first)
    repo = None
    if srcs:
        src = where["src"] or srcs.rows[0]
        repo = dict(src, clone=where["clone"] or src.get("clone"))
        m["repo"] = {"name": repo["name"], "clone": repo["clone"], "matched": repo["matched"]}
    m["owner_answers"] = [{k: r[k] for k in ("item_id", "choice", "who", "value", "source")}
                          for r in answers["rows"]]
    m["problems"] = answers["problems"]
    clone_ok = bool(where["clone"])
    if not srcs:
        m["missing"].append(f"no clone: repos.yaml names no repo that holds "
                            f"{' or '.join([unit['component'], *unit['roles']])}")
    elif not clone_ok:
        m["missing"].append(f"no clone: {srcs.why_no_clone()}")
    for side in SIDES:
        s = m[side]
        other = "new" if side == "old" else "old"
        if not s["commit"]:
            m["missing"].append(f"the {side} commit ({s['day']}): {s['note'] or 'not known'}")
        elif not clone_ok or where["placed"] or (s["in_clone"] and not srcs.many):
            continue
        elif not srcs.many:
            m["missing"].append(f"the {side} commit {s['commit']} ({s['how']}, {s['source']}) "
                                f"is not in the clone {repo['clone']}, and Ascender could not "
                                f"fetch it from the clone's origin: {s['fetch_failed']}")
        elif not where["found"][side]:
            m["missing"].append(f"the {side} commit {s['commit']} ({s['how']}, {s['source']}) "
                                f"is in none of the clones of {srcs.text()}, and Ascender "
                                f"could not fetch it from their origins: "
                                f"{'; '.join(_in(n, w) for n, w in where['why'][side])}")
        elif m[other]["commit"] and where["why"][side]:
            m["missing"].append(f"the {side} commit {s['commit']} ({s['how']}, {s['source']}) "
                                f"is only in {' and '.join(where['found'][side])}, not in a "
                                f"clone that also holds the {other} commit, and Ascender could "
                                f"not fetch it from the other sources' origins: "
                                f"{'; '.join(_in(n, w) for n, w in where['why'][side])}")
    if answers["skip"]:
        sk = answers["skip"]
        m["status"] = "skipped"
        m["skipped"] = {"who": sk["who"], "item_id": sk["item_id"], "note": sk["note"]}
    elif m["missing"]:
        m["status"] = "missing"
    elif m["old"]["full"] == m["new"]["full"]:
        m["status"] = "same-commit"
        m["missing"].append("the old and the new image hold the same commit: no code to review")
    else:
        m["status"] = "ready"
        m["commits"] = _commits(repo["clone"], m["old"]["full"], m["new"]["full"])
        m["files"] = _files(repo["clone"], m["old"]["full"], m["new"]["full"])
        m["cases"] = _cases(ws, unit["pool_id"])
    notes = _record_answers(ws, unit, cid, day, folder.name, answers,
                            m["status"] in ("ready", "same-commit"), by=by, at=at)
    notes += _record_fetches(ws, unit, cid, day, folder.name, srcs, by=by, at=at)
    if m["status"] == "missing":
        m["asked"] = [_ask(ws, unit=unit, day=day, cid=cid, folder=folder,
                           missing=m["missing"], repo=repo, srcs=srcs, at=at, by=by,
                           both=not m["old"]["full"] and not m["new"]["full"])]
    _write(folder / MATERIAL_JSON, json.dumps(m, indent=1, sort_keys=True) + "\n")
    _write(folder / MATERIAL_MD, material_md(m))
    posted = _load(folder / POSTED)
    return {"folder": rel, "status": m["status"], "material": m, "notes": notes + [
        *answers["problems"],
        *(["material.md changed since the review was posted"] if posted and posted.get(
            "material_sha256") != _sha((folder / MATERIAL_MD).read_text(encoding="utf-8"))
          else [])], "posted": posted}


def prepare(ws: Path, *, days: Optional[Sequence[str]] = None, pool: Optional[str] = None,
            by: str = "agent session", at: Optional[str] = None,
            out: Callable[[str], None] = print) -> int:
    ws = Path(ws).expanduser().resolve()
    cluster = scope.load_cluster(ws / "cluster.yaml")
    have = change_days(ws)
    todo = list(days) if days else have
    for d in todo:
        if d not in have:
            out(f"STOPPED: no {CHANGES}/{d}.json; run `ascender changes --day {d}` first")
            return 2
    code = 0
    found = False
    for d in todo:
        doc = _load(Path(ws) / CHANGES / f"{d}.json")
        for unit in code_changes(doc, cluster):
            if pool and unit["pool_id"] != pool:
                continue
            found = True
            try:
                res = prepare_one(ws, doc=doc, unit=unit, cluster=cluster, by=by, at=at)
            except ReviewError as exc:
                out(f"{d} {unit['pool_id']} {unit['component']}: problem: {exc}")
                code = 1
                continue
            for line in result_lines(res):
                out(line)
            if res["status"] == "missing":
                code = max(code, 1)
    if not found:
        out("No new llm-d or vLLM version in the days looked at; nothing to review.")
    return code


def answer_ask(ws: Path, item: Mapping[str, Any], ans: Mapping[str, Any], *, by: str,
               at: Optional[str] = None) -> str:
    """Act on the owner's answer to one of this step's questions (`fetched`,
    `supplied` or `skip`): in chat or on the page (ascender.cases.apply
    answer), or an answer file (`ascender inbox apply`). The review is
    prepared again at once, for its day, pool and component, with the
    answer; that records it (an event with its source, then the item
    handled), and later runs read it back. Refused, the answer not recorded
    and the item still waiting: a supplied value that names no commit
    (checked before anything runs), and a `fetched` answer while the commit
    is still missing (the review was prepared again, as a run would)."""
    ws = Path(ws).expanduser().resolve()
    iid, choice = str(item["item_id"]), str(ans["choice"])
    if choice not in [c["choice"] for c in ASK_CHOICES]:
        raise ReviewError(f"choice {choice!r} is not one of "
                          f"{[c['choice'] for c in ASK_CHOICES]}")
    refs = [str(r) for r in item.get("refs") or [] if str(r).endswith("/" + MATERIAL_JSON)]
    if not refs:
        raise ReviewError(f"item {iid} names no review material")
    folder = _folder(ws, str(Path(refs[0]).parent))
    m = _load(folder / MATERIAL_JSON)
    if not isinstance(m, dict):
        raise ReviewError(f"the review's {MATERIAL_JSON} is missing")
    if choice == "supplied":
        need = [s for s in SIDES if not (m.get(s) or {}).get("full")]
        supplied_commits(iid, ans.get("value"), need)
    cluster = scope.load_cluster(ws / "cluster.yaml")
    doc = _load(ws / CHANGES / f"{m['day']}.json")
    if not isinstance(doc, dict):
        raise ReviewError(f"no {CHANGES}/{m['day']}.json; run `ascender changes --day "
                          f"{m['day']}` first")
    unit = next((u for u in code_changes(doc, cluster) if u["pool_id"] == m["pool_id"]
                 and u["component"] == m["component"]), None)
    if unit is None:
        raise ReviewError(f"{CHANGES}/{m['day']}.json no longer names a new {m['component']} "
                          f"image for pool {m['pool_id']}")
    live = ([dict(ans, item_id=iid)] if ans.get("source") in ledger.LIVE_SOURCES else [])
    res = prepare_one(ws, doc=doc, unit=unit, cluster=cluster, by=by, at=at, live=live)
    new = res["material"]
    h = inbox.handled(ws).get(iid)
    asked = [a for a in new.get("asked") or [] if a != iid]
    if not h or h.get("answer_digest") != ans.get("answer_digest"):
        why = "; ".join(new.get("problems") or []) or "; ".join(new.get("missing") or [])
        raise ReviewError(f"not acted on, the item still waits: {why or 'see material.md'}"
                          + (". Fetch it into the clone, or name the clone or its url in "
                             "repos.yaml, then answer again" if choice == "fetched" else "")
                          + (f" (also asked now: {', '.join(asked)})" if asked else ""))
    return (f"{h['result']}; the review is {new['status']}"
            + (f"; still missing, asked in {', '.join(asked)}" if asked else ""))


def result_lines(res: Mapping[str, Any]) -> list[str]:
    m, f = res["material"], res["folder"]
    head = f"{f}: {m['status']}"
    if m["status"] == "ready":
        lines = [f"{head}: {m['commits']['count']} commit(s), {m['files']['count']} file(s), "
                 f"{len(m['cases']['open'])} finding(s) in progress and "
                 f"{len(m['cases']['closed'])} done"]
        if res.get("posted"):
            lines.append(f"  already posted as {res['posted']['item_id']}")
        else:
            lines.append(f"  next: read {f}/{MATERIAL_MD} and the diff in the clone (read only), "
                         f"write {f}/{REVIEW}, then `ascender changes code-review --post {f}`")
    elif m["status"] == "missing":
        lines = [head] + [f"  missing: {x}" for x in m["missing"]]
        lines += [f"  Question for the owner: inbox/{i}.md (what Ascender could fetch, it "
                  "did)" for i in m["asked"]]
    else:
        lines = [head] + [f"  {x}" for x in m["missing"]]
    return lines + [f"  note: {x}" for x in res["notes"]]


# --------------------------------------------------------------------------- #
# Post the agent's review as an inbox draft
# --------------------------------------------------------------------------- #


def _folder(ws: Path, folder: str) -> Path:
    root = review_root(ws).resolve()
    p = Path(folder).expanduser()
    for cand in ([p] if p.is_absolute() else [Path(ws) / p, root / p]):
        c = cand.resolve()
        if c.parent == root and c.is_dir():
            return c
    raise ReviewError(f"{folder}: not a review folder under {CHANGES}/{DIR}/")


def _review_text(path: Path) -> str:
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        raise ReviewError(f"no {REVIEW} in {path.parent.name}: write the review first") from None
    if stat.S_ISLNK(st.st_mode) or not stat.S_ISREG(st.st_mode):
        raise ReviewError(f"{path} is not a regular file; refused")
    if st.st_size > MAX_REVIEW_BYTES:
        raise ReviewError(f"{path} is over {MAX_REVIEW_BYTES} bytes")
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise ReviewError(f"{path} is empty: write the review first")
    return text


def post_review(ws: Path, folder: str, *, by: str = "agent session",
         at: Optional[str] = None) -> dict[str, Any]:
    """{state: posted|already, item_id, path}. The agent's step: it writes
    an inbox draft, never an answer, and gives no go."""
    ws = Path(ws).expanduser().resolve()
    d = _folder(ws, folder)
    m = _load(d / MATERIAL_JSON)
    if not m:
        raise ReviewError(f"{d.name} has no {MATERIAL_JSON}: run the prepare step first")
    if m.get("status") != "ready":
        raise ReviewError(f"{d.name} is {m.get('status')}, not ready: there is no material to "
                          "review yet")
    text = _review_text(d / REVIEW)
    review_sha = _sha(text)
    posted = _load(d / POSTED)
    if posted:
        if posted.get("review_sha256") == review_sha:
            return dict(posted, state="already")
        raise ReviewError(f"{d.name} was already posted as {posted.get('item_id')} "
                          f"({posted.get('at')}); {REVIEW} changed since, and a changed review "
                          "is not posted again")
    rel = _rel(ws, d)
    material_sha = _sha((d / MATERIAL_MD).read_text(encoding="utf-8"))
    old, new = m["old"], m["new"]
    body = [f"The agent's review of the new {m['component']} code on pool `{m['pool_id']}` "
            f"({m['compared_with']} to {m['day']}), read against the pool's "
            f"{len(m['cases']['open'])} finding(s) in progress and "
            f"{len(m['cases']['closed'])} done. It is a draft: nothing was changed and nothing "
            "was launched.", "",
            f"- Old: `{old['full']}` ({old['how']}, {old['source']})",
            f"- New: `{new['full']}` ({new['how']}, {new['source']})",
            f"- {m['commits']['count']} commit(s), {m['files']['count']} file(s) changed; "
            f"material in `{rel}/{MATERIAL_MD}`", "", "---", "", text.strip(), "", "---", "",
            "`ascender inbox apply` reads your answer: `noted` puts a note on each finding in "
            "progress the review names; `open-case` and `ignore` are recorded, and you open "
            "the finding in chat."]
    path, _ = inbox.write_item(
        ws, day=m["day"], kind=KIND, key=[d.name, "review"],
        title=f"Code review draft: {m['component']} {_short(old['full'])}..{_short(new['full'])} "
              f"on pool {m['pool_id']} ({m['day']})",
        body="\n".join(body), choices=DRAFT_CHOICES, cluster_id=m["cluster_id"],
        pool_id=m["pool_id"], refs=[f"{rel}/{REVIEW}", f"{rel}/{MATERIAL_MD}",
                                    f"{CHANGES}/{m['day']}.json"],
        created_by=f"ascender changes code-review ({by})", at=at)
    at = at or ledger.now_text()
    ledger.append(ledger.workspace_events(ws), [ledger.make(
        "code-review-drafted", who=by, source="agent", cluster_id=m["cluster_id"],
        pool_id=m["pool_id"], key=["drafted", d.name, review_sha], at=at, snapshot_id=m["day"],
        detail={"review": d.name, "item_id": path.stem, "review_sha256": review_sha,
                "material_sha256": material_sha, "old": old["full"], "new": new["full"],
                "cases": [c["case_id"] for c in m["cases"]["open"] + m["cases"]["closed"]]})])
    rec = {"item_id": path.stem, "path": _rel(ws, path), "review_sha256": review_sha,
           "material_sha256": material_sha, "by": by, "at": at}
    files.atomic_write_text(d / POSTED, json.dumps(rec, indent=1, sort_keys=True) + "\n")
    return dict(rec, state="posted")

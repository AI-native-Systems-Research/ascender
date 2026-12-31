"""Seeds: one pool's detector memory as of the end of a chosen day, frozen and named.

A seed is where a pool's chain of
verdicts starts, not a target. It lives in

    tool-state/_seeds/<pool>/<seed-id>/
        rule_pack/  peer_group/  headroom/      the memory (absent for empty)
        seed.json                               the record

The leading `_` marks the folder as no pool. Once written, a seed is read
only (folders 0500, files 0400) and never changed; using it copies it. Its
ID is `<through-day>-<kind>`, with `-2`, `-3`, ... when that ID exists.

Four kinds:

- `chain`: a copy of `snapshots/<D>/state-after/<pool>/`, the memory the
  verdict of record left after day D. Refused when D has no verdict.
- `rebuild`: every saved day from `--start` to D replayed through today's
  detectors, offline, in a scratch folder (like `reproduce`), from empty or
  from a `--parent` seed. Only the pool's state goes into the seed. A day
  with replies not recorded is listed and warned about, never refused.
- `import`: a copy of a folder in Ascender's own layout (`<tool>/`).
- `empty`: the record only, so a chain can say it began with no memory.

The five checks (same pool, ends at the through day, same definitions,
good data, unchanged) run at capture and again with `verify`. A failure
stops a capture, and nothing is written. A warning is kept in "checks".

Using a seed: `use` copies it (writable) into `tool-state/<pool>/` of a
pool with no state yet, and seed.json (`tool-state/_cluster/seed.json`,
`pools`) holds it as the pool's start until its first verdict. Replacing
a pool's state that is already there is not built.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import tempfile
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Mapping, Optional

from ascender.snapshot import code, manifest, verdict as vd
from detectors.core import files, scope, timing

SEEDS = "_seeds"
RECORD = "seed.json"
KINDS = ("chain", "rebuild", "import", "empty")
CHECKS = ("same_pool", "ends_at_through_day", "same_definitions", "good_data", "unchanged")
#: good_data looks at each tool's last LAST windows; fewer than ENOUGH with
#: data is a warning (headroom's own rule: at least 3 of the last 7).
LAST = 7
ENOUGH = 3
_EPOCH = date(1970, 1, 1)


class SeedError(vd.VerdictError):
    pass


# --------------------------------------------------------------------------- #
# Where seeds are
# --------------------------------------------------------------------------- #


def seeds_root(workspace: Path) -> Path:
    return vd.state_root(workspace) / SEEDS


def seed_folder(workspace: Path, pool_id: str, seed_id: str) -> Path:
    return seeds_root(workspace) / pool_id / seed_id


def check_name(text: Optional[str], what: str) -> str:
    """A pool or seed name, held to the pool ID rule (letters, digits, - and
    _), so a name can never lead outside tool-state/_seeds/."""
    if not scope.SAFE_POOL_ID.match(text or ""):
        raise SeedError(f"{text!r} is not a {what} name (letters, digits, - and _ only)")
    return str(text)


def read_record(workspace: Path, pool_id: str, seed_id: str) -> Optional[dict[str, Any]]:
    """The seed's record, or None when there is no such seed. SeedError when
    the file is there but is not a seed record of this pool."""
    p = seed_folder(workspace, check_name(pool_id, "pool"), check_name(seed_id, "seed")) / RECORD
    if not p.is_file():
        return None
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise SeedError(f"{p} could not be read: {exc}") from None
    if not isinstance(rec, dict) or any(not rec.get(k) for k in ("pool", "kind", "through_day")):
        raise SeedError(f"{p} is not a seed record (it needs pool, kind and through_day)")
    if rec["pool"] != pool_id:
        raise SeedError(f"seed {pool_id}/{seed_id} is pool {rec['pool']}'s")
    return rec


def seed_ids(workspace: Path, pool_id: str) -> list[str]:
    root = seeds_root(workspace) / check_name(pool_id, "pool")
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir()
                  if p.is_dir() and not p.name.startswith(".") and (p / RECORD).is_file())


def seed_pools(workspace: Path) -> list[str]:
    root = seeds_root(workspace)
    if not root.is_dir():
        return []
    return sorted(p.name for p in root.iterdir() if p.is_dir() and not p.name.startswith("."))


def find(workspace: Path, name: str, pool_id: Optional[str] = None) -> tuple[str, str]:
    """(pool, seed ID) for `name`: "<pool>/<seed-id>", or a seed ID alone
    (with `pool_id`, or when only one pool has a seed of that ID)."""
    if "/" in name:
        pool_id, name = name.split("/", 1)
    check_name(name, "seed")
    if pool_id:
        check_name(pool_id, "pool")
    pools = [pool_id] if pool_id else seed_pools(workspace)
    hits = [p for p in pools if name in seed_ids(workspace, p)]
    if not hits:
        where = f" for pool {pool_id}" if pool_id else ""
        raise SeedError(f"there is no seed {name}{where} (ascender snapshot seed list)")
    if len(hits) > 1:
        raise SeedError(f"seed {name} is there for pools {', '.join(hits)}; name one "
                        f"(--pool, or <pool>/{name})")
    return hits[0], name


# --------------------------------------------------------------------------- #
# Days and windows
# --------------------------------------------------------------------------- #


def _day_index(day: str) -> int:
    return (date.fromisoformat(day) - _EPOCH).days


def _through_window(day: str, window_seconds: int) -> int:
    """The last window that ends at or before 23:59:59Z of `day`."""
    return (_day_index(day) + 1) * 86400 // window_seconds - 1


def _window_day(index: int, window_seconds: int, *, end: bool) -> str:
    secs = (index + 1) * window_seconds - 1 if end else index * window_seconds
    return (_EPOCH + timedelta(seconds=secs)).isoformat()


def _check_day(text: Optional[str], what: str) -> str:
    try:
        return date.fromisoformat(str(text)).isoformat()
    except ValueError:
        raise SeedError(f"{what} {text!r} is not a day (YYYY-MM-DD)") from None


def _pool_has_questions(folder: Path, pool_id: str) -> bool:
    """A saved day holds replies for this pool: it has replies, and its
    question list (when it names pools at all) names this pool."""
    if not (folder / "replies" / "replies.jsonl").is_file():
        return False
    qs = folder / "questions.jsonl"
    if not qs.is_file():
        return True
    from detectors.core.replies import CLUSTER
    named = set()
    for line in qs.read_text(encoding="utf-8").splitlines():
        try:
            pool = json.loads(line).get("pool")
        except (ValueError, AttributeError):
            continue
        if pool and pool != CLUSTER:          # cluster-wide questions name no pool
            named.add(pool)
    return not named or pool_id in named


def pool_days(workspace: Path, pool_id: str) -> list[str]:
    """The saved days with replies for this pool, oldest first."""
    snaps = Path(workspace) / "snapshots"
    if not snaps.is_dir():
        return []
    out = []
    for p in sorted(snaps.iterdir()):
        if p.is_dir() and _is_day(p.name) and _pool_has_questions(p, pool_id):
            out.append(p.name)
    return out


# --------------------------------------------------------------------------- #
# What a seed's folders hold
# --------------------------------------------------------------------------- #


def _reader(tool: str) -> Callable[[Path], dict[str, Any]]:
    if tool == "headroom":
        from detectors.headroom import state
        return state.state_span
    if tool == "peer_group":
        from detectors.peer_group import peer_group
        return peer_group.state_span
    from detectors.rule_pack import run_rules
    return run_rules.state_span


def span_of(tool: str, folder: Path) -> dict[str, Any]:
    """The tool's own reader (state_span), plus the days and counts."""
    sp = _reader(tool)(folder)
    windows = sp.pop("windows", {}) or {}
    secs = sp.get("window_seconds")
    out = dict(sp)
    out.update(first_day=None, last_day=None, data=0, gap=0, contaminated=0,
               last_7_data=0)
    if secs and sp.get("last_window") is not None:
        first, last = sp["first_window"], sp["last_window"]
        out["first_day"] = _window_day(first, secs, end=False)
        out["last_day"] = _window_day(last, secs, end=True)
        for kind in ("data", "gap", "contaminated"):
            out[kind] = sum(1 for s in windows.values() if s == kind)
        out["last_7_data"] = sum(1 for i, s in windows.items()
                                 if s == "data" and i > last - LAST)
    return out


def tools_in(folder: Path) -> list[str]:
    return [t for t in code.TOOLS if (folder / t).is_dir()]


def digests_of(folder: Path) -> dict[str, str]:
    return {t: manifest.tree_digest(folder / t) for t in tools_in(folder)}


# --------------------------------------------------------------------------- #
# The five checks
# --------------------------------------------------------------------------- #


def _verdict(fails: list[str], warns: list[str]) -> str:
    if fails:
        return "fail: " + "; ".join(fails + warns)
    if warns:
        return "warn: " + "; ".join(warns)
    return "pass"


def today_cost_model(workspace: Path, pool_id: str) -> Optional[str]:
    """The cost_model_hash headroom would give the pool's runs today, or None
    when the pool has no cost model now."""
    from detectors.core import facts
    from detectors.headroom.config import CostModel
    try:
        return CostModel.load(facts.cost_model_path(workspace, pool_id)).sha256
    except Exception:  # noqa: BLE001 - no cost model (or not readable): nothing to compare
        return None


def run_checks(workspace: Path, rec: Mapping[str, Any], folder: Path, *,
               expected: Optional[Mapping[str, Optional[str]]] = None,
               cluster_id: Optional[str] = None) -> tuple[dict[str, str], dict[str, Any]]:
    """(checks, span) for the seed whose record is `rec` and whose tool
    folders are in `folder`. `expected`: the digests the folders must have
    (default: the record's). SeedError when a tool's state cannot be read."""
    try:
        return _run_checks(workspace, rec, folder, expected=expected, cluster_id=cluster_id)
    except _reader_errors() as exc:
        raise SeedError(f"the seed's state could not be read: {exc}") from None


def _reader_errors() -> tuple[type[BaseException], ...]:
    """What the tools' state readers raise on a state they cannot read."""
    import sqlite3
    from detectors.headroom.errors import StateError as HeadroomStateError
    from detectors.peer_group.peer_group import StateError as PeerStateError
    from detectors.rule_pack.run_rules import HistoryError
    return (HeadroomStateError, PeerStateError, HistoryError, sqlite3.DatabaseError, OSError)


def _run_checks(workspace: Path, rec: Mapping[str, Any], folder: Path, *,
                expected: Optional[Mapping[str, Optional[str]]],
                cluster_id: Optional[str]) -> tuple[dict[str, str], dict[str, Any]]:
    pool, kind, through = rec["pool"], rec["kind"], rec["through_day"]
    spans = {t: span_of(t, folder / t) for t in tools_in(folder)}
    checks: dict[str, str] = {}

    fails: list[str] = []
    for tool, sp in spans.items():
        for p in sp["pools"]:
            if p != pool:
                fails.append(f"{tool} holds pool {p}'s state")
        for c in sp["clusters"]:
            if cluster_id and c != cluster_id:
                fails.append(f"{tool} holds cluster {c}'s state")
    checks["same_pool"] = _verdict(fails, [])

    fails, warns = [], []
    if kind != "empty":
        if not spans:
            warns.append("it holds no tool's state")
        for tool, sp in spans.items():
            if sp.get("last_window") is None:
                warns.append(f"{tool} holds no windows")
                continue
            want = _through_window(through, sp["window_seconds"])
            if sp["last_window"] > want:
                fails.append(f"{tool}'s last window ({sp['last_day']}) is after {through}")
            elif sp["last_window"] < want:
                warns.append(f"{tool}'s last window is {sp['last_day']}, "
                             f"{want - sp['last_window']} window(s) before {through} (a hole)")
    checks["ends_at_through_day"] = _verdict(fails, warns)

    warns = []
    if kind != "empty":
        now = code.code_versions()["tree_digest"]
        if not rec.get("code"):
            warns.append("the code that made it is not known")
        elif rec["code"] != now:
            warns.append(f"it was made by other code than today's (tree digest "
                         f"{rec['code'][:12]}, today {now[:12]})")
        if "headroom" in spans:
            from detectors.headroom import state
            hashes = state.baseline_cost_models(folder / "headroom")
            today = today_cost_model(workspace, pool)
            if hashes and today is None:
                warns.append(f"pool {pool} has no cost model now, so headroom's baselines "
                             "cannot be compared with today's")
            elif today is not None:
                other = [h["entry_id"] for h in hashes if h["cost_model_hash"] != today]
                if other:
                    warns.append("headroom entries whose baseline was measured with another "
                                 f"cost model than today's: {', '.join(other)}")
    checks["same_definitions"] = _verdict([], warns)

    warns = []
    for tool, sp in spans.items():
        if sp.get("last_window") is None:
            continue
        if sp["gap"]:
            warns.append(f"{tool}: {sp['gap']} gap window(s)")
        if sp["contaminated"]:
            warns.append(f"{tool}: {sp['contaminated']} contaminated window(s)")
        if sp["last_7_data"] < ENOUGH:
            warns.append(f"{tool}: {sp['last_7_data']} of its last {LAST} windows have data "
                         f"(fewer than {ENOUGH})")
    missing = rec.get("replies_not_recorded") or {}
    if missing:
        warns.append("replies not recorded on " + ", ".join(
            f"{d} ({n})" for d, n in sorted(missing.items())))
    no_output = (rec.get("made_from") or {}).get("no_output") or {}
    if no_output:
        warns.append("no output on " + ", ".join(
            f"{d} ({', '.join(t)})" for d, t in sorted(no_output.items())))
    checks["good_data"] = _verdict([], warns)

    checks["unchanged"] = unchanged(rec, folder, expected)

    span = {t: {k: sp[k] for k in ("window_seconds", "first_window", "last_window",
                                    "first_day", "last_day", "data", "gap", "contaminated",
                                    "last_7_data", "pools")}
            for t, sp in spans.items()}
    return checks, span


def unchanged(rec: Mapping[str, Any], folder: Path,
              expected: Optional[Mapping[str, Optional[str]]] = None) -> str:
    """The fifth check: the tool folders against their digests (the record's,
    or `expected`). A digest of None is not compared."""
    want = dict(rec.get("digests") or {}) if expected is None else dict(expected)
    have = digests_of(folder)
    fails = []
    for tool in sorted(set(want) | set(have)):
        if tool not in have:
            fails.append(f"{tool} is missing")
        elif tool not in want:
            fails.append(f"{tool} is there but not in the record")
        elif want[tool] is not None and have[tool] != want[tool]:
            fails.append(f"{tool} differs from its digest")
    return _verdict(fails, [])


def failed(checks: Mapping[str, str]) -> list[str]:
    return [f"{k}: {v[len('fail: '):]}" for k, v in checks.items() if v.startswith("fail")]


# --------------------------------------------------------------------------- #
# Making a seed
# --------------------------------------------------------------------------- #


def copy_tool(src: Path, dst: Path) -> None:
    shutil.copytree(src, dst, ignore=shutil.ignore_patterns("*-shm", ".*"))
    _writable(dst)


def _writable(folder: Path) -> None:
    for p in [folder, *folder.rglob("*")]:
        p.chmod(0o700 if p.is_dir() else 0o600)


def _read_only(folder: Path) -> None:
    for p in sorted(folder.rglob("*"), key=lambda q: len(q.parts), reverse=True):
        p.chmod(0o500 if p.is_dir() else 0o400)
    folder.chmod(0o500)


def _config_digest_now(workspace: Path) -> Optional[str]:
    """A digest of the cluster.yaml (without its connection blocks) and the
    facts, as a verdict would save them today."""
    try:
        with tempfile.TemporaryDirectory(prefix="ascender-seed-config-") as tmp:
            vd.save_config(Path(tmp), workspace)
            return manifest.tree_digest(Path(tmp) / vd.VERDICT_DIR / vd.CONFIG_DIR)
    except Exception:  # noqa: BLE001 - the record then says the config is not known
        return None


def _saved_config(workspace: Path, day: str) -> Path:
    return Path(workspace) / "snapshots" / day / vd.VERDICT_DIR / vd.CONFIG_DIR


def _declares(cluster_yaml: Path, pool_id: str) -> bool:
    try:
        return pool_id in scope.load_cluster(cluster_yaml).pool_ids()
    except (OSError, scope.ScopeError):
        return False


def _default_empty_through(workspace: Path, pool_id: str) -> str:
    """An empty seed ends where the pool's next verdict begins: the newest
    verdict day; with none yet, the day before the pool's oldest saved day."""
    lines = vd.ledger(workspace)
    if lines:
        return lines[-1]["day"]
    days = pool_days(workspace, pool_id)
    if days:
        return vd._day_before(days[0])
    return vd._day_before(timing.utc_now().date().isoformat())


def plan_seed(workspace: Path, pool_id: str, kind: str, *, through: Optional[str] = None,
              start: Optional[str] = None, parent: Optional[str] = None,
              folder: Optional[Path] = None) -> dict[str, Any]:
    """What a capture would do, checked as far as it can be without doing it.
    Writes nothing. SeedError when it cannot be done."""
    workspace = Path(workspace).resolve()
    if kind not in KINDS:
        raise SeedError(f"kind {kind!r} is not one of {', '.join(KINDS)}")
    cluster = scope.load_cluster(workspace / "cluster.yaml")
    if pool_id not in cluster.pool_ids():
        raise SeedError(f"pool {pool_id!r} is not declared in cluster.yaml")
    if kind == "empty" and through is None:
        through = _default_empty_through(workspace, pool_id)
    if through is None:
        raise SeedError(f"a {kind} seed needs --through D, the last day it holds")
    through = _check_day(through, "--through")
    plan: dict[str, Any] = {"pool": pool_id, "kind": kind, "through_day": through,
                            "cluster_id": cluster.cluster_id, "lines": []}
    lines = plan["lines"]
    if kind == "chain":
        line = vd.verdict_for(workspace, through)
        if line is None:
            raise SeedError(f"{through} has no verdict of record, so there is no chain to "
                            "copy at that day")
        src = workspace / "snapshots" / through / manifest.STATE_AFTER / pool_id
        tools = tools_in(src)
        if not tools:
            raise SeedError(f"{src} holds no state for pool {pool_id}")
        plan.update(source=src, tools=tools, line=line)
        lines.append(f"Copies {', '.join(tools)} from snapshots/{through}/state-after/"
                     f"{pool_id}/, the state the verdict of record left after {through}.")
    elif kind == "rebuild":
        par = None
        if parent:
            ppool, pid = find(workspace, parent, pool_id)
            par = read_record(workspace, ppool, pid)
            if ppool != pool_id:
                raise SeedError(f"the parent seed {parent} is pool {ppool}'s, not {pool_id}'s")
            parent = pid
        days_all = pool_days(workspace, pool_id)
        if start is None:
            after = par["through_day"] if par else None
            first = [d for d in days_all if after is None or d > after]
            if not first:
                raise SeedError(f"there is no saved day with replies for pool {pool_id} to "
                                "start from")
            start = first[0]
        start = _check_day(start, "--start")
        if par and par["through_day"] >= start:
            raise SeedError(f"the parent seed {parent} holds days up to {par['through_day']}, "
                            f"so a rebuild from {start} would measure a day twice")
        if start > through:
            raise SeedError(f"--start {start} is after --through {through}")
        days = [d for d in days_all if start <= d <= through]
        if not days:
            raise SeedError(f"no saved day with replies for pool {pool_id} from {start} to "
                            f"{through}")
        plan.update(start=start, parent=parent, days=days)
        lines.append(f"Replays {len(days)} saved day(s), {days[0]} to {days[-1]}, through "
                     "today's detectors, offline, in a scratch folder, from "
                     + (f"the seed {parent}." if parent else "an empty state.")
                     + " The real state and the snapshots are not touched.")
        lines.append(f"Days: {', '.join(days)}.")
    elif kind == "import":
        if folder is None:
            raise SeedError("an import needs --folder DIR, a folder with <tool>/ folders")
        src = Path(folder).expanduser().resolve()
        tools = tools_in(src)
        if not tools:
            raise SeedError(f"{src} holds none of {', '.join(code.TOOLS)}/ (Ascender's layout; "
                            "convert another layout by hand first)")
        plan.update(source=src, tools=tools)
        lines.append(f"Copies {', '.join(tools)} from {src}.")
    else:
        lines.append("Writes only the record: the pool's chain says it began with no memory.")
    plan["seed_id"] = next_id(workspace, pool_id, f"{through}-{kind}")
    return plan


def next_id(workspace: Path, pool_id: str, base: str) -> str:
    """`base`, or `base-2`, `base-3`, ...: the first name not taken (by a
    seed, or by anything else in the pool's seed folder)."""
    root = seeds_root(workspace) / pool_id
    have = {p.name for p in root.iterdir()} if root.is_dir() else set()
    if base not in have:
        return base
    n = 2
    while f"{base}-{n}" in have:
        n += 1
    return f"{base}-{n}"


def _rebuild(workspace: Path, plan: Mapping[str, Any], staging: Path,
             run_detect: Callable[..., Any], say: Callable[[str], None]
             ) -> tuple[dict[str, int], dict[str, list[str]], list[str]]:
    """Replay the plan's days in a scratch folder; copy the pool's state into
    `staging`. Returns (replies not recorded per day, tools without output
    per day, config digest per day)."""
    pool = plan["pool"]
    missing: dict[str, int] = {}
    no_output: dict[str, list[str]] = {}
    configs: list[str] = []
    now_config: Optional[str] = None
    with tempfile.TemporaryDirectory(prefix="ascender-seed-rebuild-") as tmp:
        st = Path(tmp) / "tool-state"
        st.mkdir()
        if plan.get("parent"):
            copy_into(workspace, pool, plan["parent"], st / pool)
        out_root = Path(tmp) / "runs" / "detect" / vd.RUN_KIND
        for day in plan["days"]:
            saved = _saved_config(workspace, day) / "cluster.yaml"
            kw: dict[str, Any] = {}
            if saved.is_file() and _declares(saved, pool):
                kw["cluster_path"] = saved
                configs.append(f"{day} {manifest.tree_digest(saved.parent)}")
            else:
                if now_config is None:
                    now_config = _config_digest_now(workspace) or "unknown"
                configs.append(f"{day} {now_config}")
            say(f"{day}: replaying pool {pool} in the scratch folder")
            summary, _ = run_detect(workspace=workspace, snapshot=workspace / "snapshots" / day,
                                    run_kind=vd.RUN_KIND, state_root=st, out_root=out_root,
                                    pools=[pool], **kw)
            for tool, o in (vd._outcomes(summary).get(pool) or {}).items():
                if o["outcome"] not in ("output", "output_kept"):
                    no_output.setdefault(day, []).append(tool)
                elif o["replies_not_recorded"]:
                    missing[day] = max(missing.get(day, 0), int(o["replies_not_recorded"]))
        tools = tools_in(st / pool)
        if not tools:
            raise SeedError(f"the replay left no state for pool {pool} (did any detector run "
                            "for it?)")
        for tool in tools:
            copy_tool(st / pool / tool, staging / tool)
    return missing, no_output, configs


def make_seed(workspace: Path, pool_id: str, kind: str, *, through: Optional[str] = None,
              start: Optional[str] = None, parent: Optional[str] = None,
              folder: Optional[Path] = None, note: Optional[str] = None,
              run_detect: Optional[Callable[..., Any]] = None,
              say: Callable[[str], None] = lambda s: None) -> dict[str, Any]:
    """Capture a seed. Returns its record. SeedError (and nothing written)
    when it cannot be made or a check fails."""
    workspace = Path(workspace).resolve()
    plan = plan_seed(workspace, pool_id, kind, through=through, start=start, parent=parent,
                     folder=folder)
    root = seeds_root(workspace) / pool_id
    root.mkdir(parents=True, exist_ok=True)
    clear_stale(root, ".capture-")
    staging = Path(tempfile.mkdtemp(dir=str(root), prefix=".capture-"))
    try:
        made_from: dict[str, Any] = {}
        expected: dict[str, Optional[str]] = {}
        missing: dict[str, int] = {}
        if kind == "chain":
            line = plan["line"]
            for tool in plan["tools"]:
                copy_tool(plan["source"] / tool, staging / tool)
                expected[tool] = ((line.get("state_after") or {}).get(pool_id) or {}).get(tool)
            made_from = {"day": plan["through_day"]}
            made_code = line.get("code")
            cfg = _saved_config(workspace, plan["through_day"])
            config = manifest.tree_digest(cfg) if cfg.is_dir() else None
        elif kind == "rebuild":
            from ascender import detect
            missing, no_output, configs = _rebuild(workspace, plan, staging,
                                                   run_detect or detect.run_detect, say)
            made_from = {"start": plan["start"], "parent": plan["parent"],
                         "days": plan["days"]}
            if no_output:
                made_from["no_output"] = no_output
            made_code = code.code_versions()["tree_digest"]
            config = hashlib.sha256("\n".join(configs).encode()).hexdigest()
        elif kind == "import":
            for tool in plan["tools"]:
                expected[tool] = manifest.tree_digest(plan["source"] / tool)
                copy_tool(plan["source"] / tool, staging / tool)
            made_from = {"folder": str(plan["source"])}
            made_code, config = None, None
        else:
            made_code, config = code.code_versions()["tree_digest"], None
        rec: dict[str, Any] = {
            "seed_id": plan["seed_id"], "pool": pool_id, "kind": kind,
            "through_day": plan["through_day"],
            "made_at": timing.format_rfc3339(timing.utc_now()),
            "made_from": made_from, "code": made_code, "config": config,
            "digests": digests_of(staging), "replies_not_recorded": missing,
            "note": note or ""}
        checks, span = run_checks(workspace, rec, staging,
                                  expected={**rec["digests"], **expected},
                                  cluster_id=plan["cluster_id"])
        bad = failed(checks)
        if bad:
            raise SeedError("the seed was not written: " + "; ".join(bad))
        rec["checks"], rec["span"] = checks, span
        files.atomic_write_json(staging / RECORD, rec, sort_keys=True)
        for tool in tools_in(staging):
            _read_only(staging / tool)
        while True:
            dst = root / rec["seed_id"]
            try:
                if not dst.exists():
                    staging.rename(dst)
                    break
            except OSError:
                if not dst.exists():
                    raise
            # The ID was taken meanwhile: never overwrite, take the next one.
            rec["seed_id"] = next_id(workspace, pool_id, f"{plan['through_day']}-{kind}")
            files.atomic_write_json(staging / RECORD, rec, sort_keys=True)
        (dst / RECORD).chmod(0o400)
        dst.chmod(0o500)
        return rec
    finally:
        if staging.exists():
            _writable(staging)
            shutil.rmtree(staging)


# --------------------------------------------------------------------------- #
# Using and checking a seed
# --------------------------------------------------------------------------- #


def verify(workspace: Path, pool_id: str, seed_id: str) -> tuple[dict[str, Any], dict[str, str]]:
    """(record, the five checks run again now, with today's code)."""
    workspace = Path(workspace).resolve()
    rec = read_record(workspace, pool_id, seed_id)
    if rec is None:
        raise SeedError(f"there is no seed {pool_id}/{seed_id}")
    cid = scope.load_cluster(workspace / "cluster.yaml").cluster_id
    checks, _ = run_checks(workspace, rec, seed_folder(workspace, pool_id, seed_id),
                           cluster_id=cid)
    return rec, checks


def copy_into(workspace: Path, pool_id: str, seed_id: str, dest: Path) -> dict[str, Any]:
    """Copy a seed's tool folders into `dest` (a pool's state folder, real or
    scratch), writable. An empty seed copies nothing. Refused when the seed
    is not there, has changed since it was made, or `dest` is not empty."""
    rec = read_record(workspace, pool_id, seed_id)
    if rec is None:
        raise SeedError(f"there is no seed {pool_id}/{seed_id} (tool-state/{SEEDS}/"
                        f"{pool_id}/{seed_id}/)")
    src = seed_folder(workspace, pool_id, seed_id)
    same = unchanged(rec, src)
    if same != "pass":
        raise SeedError(f"seed {pool_id}/{seed_id} changed since it was made: {same}")
    dest = Path(dest)
    if dest.exists() and any(dest.iterdir()):
        raise SeedError(f"{dest} is not empty")
    for tool in tools_in(src):
        copy_tool(src / tool, dest / tool)
    return rec


def plan_use(workspace: Path, pool_id: str, seed_id: str) -> dict[str, Any]:
    """Why the seed cannot start the pool's chain (SeedError), or its record."""
    workspace = Path(workspace).resolve()
    cluster = scope.load_cluster(workspace / "cluster.yaml")
    if pool_id not in cluster.pool_ids():
        raise SeedError(f"pool {pool_id!r} is not declared in cluster.yaml")
    rec, checks = verify(workspace, pool_id, seed_id)
    bad = failed(checks)
    if bad:
        raise SeedError(f"seed {pool_id}/{seed_id} fails its checks now: " + "; ".join(bad))
    if vd._has_state(workspace, pool_id):
        raise SeedError(f"tool-state/{pool_id}/ already holds state. A seed only starts a "
                        "pool that has no state yet; replacing a pool's state is not built.")
    ran = vd.last_ran(workspace, pool_id)
    if ran is not None:
        raise SeedError(f"pool {pool_id}'s chain already ran (its newest verdict is {ran}). "
                        "A seed only starts a pool whose chain has not run yet; replacing a "
                        "pool's state is not built.")
    started = vd.pool_starts(vd.seed_info(workspace)).get(pool_id) or {}
    if started.get("first_day"):
        raise SeedError(f"pool {pool_id}'s chain already started on {started['first_day']} "
                        f"(seed {started['seed_id']})")
    if (vd.state_root(workspace) / vd.CLUSTER / vd.RUNNING).is_file():
        raise SeedError("a verdict run did not finish; sort that out first")
    nxt = next_verdict_day(workspace)
    if nxt is not None and rec["through_day"] >= nxt:
        raise SeedError(f"seed {seed_id} holds days up to {rec['through_day']}, and the pool's "
                        f"next verdict is {nxt}, so a day would be measured twice")
    return rec


def next_verdict_day(workspace: Path) -> Optional[str]:
    """The day the next verdict of record is for: the day after the newest
    verdict; with none yet, the oldest recorded day at or after the recording
    start, as the verdict chain picks it. None: nothing recorded."""
    lines = vd.ledger(workspace)
    if lines:
        return (date.fromisoformat(lines[-1]["day"]) + timedelta(days=1)).isoformat()
    from ascender.snapshot import daily      # daily imports this module
    rstart = daily._recording_start(Path(workspace))
    snaps = Path(workspace) / "snapshots"
    days = sorted(p.name for p in snaps.iterdir() if p.is_dir()) if snaps.is_dir() else []
    days = [d for d in days if _is_day(d) and (rstart is None or d >= rstart)]
    return days[0] if days else None


def _is_day(text: str) -> bool:
    try:
        date.fromisoformat(text)
        return True
    except ValueError:
        return False


def use(workspace: Path, pool_id: str, seed_id: str) -> dict[str, Any]:
    """Start a pool with no state from a seed: copy it into tool-state/<pool>/
    and hold it in seed.json as the pool's start until its first verdict.

    The record is written first. If the copy is cut off (the process is
    killed), the record waits with no state in place, and the next verdict
    stops and says to run this again. If the copy fails with an error, the
    record is put back as it was."""
    workspace = Path(workspace).resolve()
    rec = plan_use(workspace, pool_id, seed_id)
    root = vd.state_root(workspace)
    clear_stale(root, f".{pool_id}.")
    dest = root / pool_id
    old = vd.seed_info(workspace)
    info = dict(old or {})
    recs = vd.pool_starts(info)
    recs[pool_id] = {"seed_id": seed_id, "first_day": None}
    info["pools"] = recs
    vd.write_seed_info(workspace, info)
    staging = Path(tempfile.mkdtemp(dir=str(root), prefix=f".{pool_id}."))
    try:
        copy_into(workspace, pool_id, seed_id, staging / "state")
        if (staging / "state").is_dir():       # an empty seed copies nothing
            if dest.exists():
                dest.rmdir()                   # empty: plan_use said so
            (staging / "state").rename(dest)
    except BaseException:
        if old is None:
            (root / vd.CLUSTER / vd.SEED).unlink(missing_ok=True)
        else:
            vd.write_seed_info(workspace, old)
        raise
    finally:
        if staging.exists():
            _writable(staging)
            shutil.rmtree(staging)
    return rec


def clear_stale(root: Path, prefix: str) -> None:
    """Remove the staging folders a capture or a seed use left behind when
    it was cut off (`<root>/<prefix>*`). They may be read only, so they are
    made writable first."""
    if not root.is_dir():
        return
    for p in root.iterdir():
        if p.name.startswith(prefix) and p.is_dir() and not p.is_symlink():
            _writable(p)
            shutil.rmtree(p)


# --------------------------------------------------------------------------- #
# Words
# --------------------------------------------------------------------------- #


def checks_line(checks: Mapping[str, str]) -> str:
    return ", ".join(f"{k} {checks[k].split(':', 1)[0]}" for k in CHECKS if k in checks)


def starts_text(workspace: Path, cluster: scope.Cluster) -> list[str]:
    """One line per declared pool: how its chain began."""
    info = vd.seed_info(workspace) or {}
    recs = vd.pool_starts(info)
    out = []
    for pid in cluster.pool_ids():
        rec = recs.get(pid)
        if rec and rec.get("first_day"):
            out.append(f"{pid}: chain started {rec['first_day']} from seed {rec['seed_id']}.")
        elif rec:
            out.append(f"{pid}: seed {rec['seed_id']} waits for the pool's first verdict.")
        elif info.get("pool") == pid and info.get("first_day"):
            out.append(f"{pid}: chain started {info['first_day']} from a copy made before "
                       "seeds were named (not kept).")
        elif vd._has_state(workspace, pid):
            out.append(f"{pid}: has state, and no recorded start.")
        else:
            out.append(f"{pid}: no state yet; its first verdict starts it empty.")
    return out


# --------------------------------------------------------------------------- #
# CLI: ascender snapshot seed ...
# --------------------------------------------------------------------------- #


def _ws(args: argparse.Namespace) -> Optional[Path]:
    from ascender.recorder import cli as rcli
    if not rcli.resolve_workspace(args):
        return None
    return Path(os.path.expanduser(args.workspace)).resolve()


def _cmd_capture(args: argparse.Namespace, out: Callable[[str], None] = print,
                 run_detect: Optional[Callable[..., Any]] = None) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    folder = Path(args.folder) if args.folder else None
    try:
        plan = plan_seed(ws, args.pool, args.kind, through=args.through, start=args.start,
                         parent=args.parent, folder=folder)
        if not args.confirm:
            out("Seed capture plan. Nothing is written by this preview.")
            out(f"Pool {plan['pool']}, kind {plan['kind']}, through {plan['through_day']}: "
                f"seed {plan['pool']}/{plan['seed_id']} in tool-state/{SEEDS}/{plan['pool']}/"
                f"{plan['seed_id']}/, read only once written.")
            for line in plan["lines"]:
                out(line)
            out("Then the five checks. A failure writes nothing.")
            out("Re-run with --confirm to do it.")
            return 2
        rec = make_seed(ws, args.pool, args.kind, through=args.through, start=args.start,
                        parent=args.parent, folder=folder, note=args.note,
                        run_detect=run_detect, say=out)
    except vd.VerdictError as exc:
        out(f"STOPPED: {exc}")
        return 1
    out(f"Seed {rec['pool']}/{rec['seed_id']} written.")
    for k, v in rec["checks"].items():
        out(f"  {k}: {v}")
    return 0


def _cmd_list(args: argparse.Namespace, out: Callable[[str], None] = print) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    cluster = scope.load_cluster(ws / "cluster.yaml")
    recs = vd.pool_starts(vd.seed_info(ws))
    pools = [args.pool] if args.pool else sorted(set(seed_pools(ws)) | set(cluster.pool_ids()))
    try:
        for pid in pools:
            for sid in seed_ids(ws, pid):
                rec = read_record(ws, pid, sid) or {}
                used = recs.get(pid) or {}
                where = ""
                if used.get("seed_id") == sid:
                    where = (f", started the chain on {used['first_day']}"
                             if used.get("first_day") else ", waits for the pool's first verdict")
                out(f"{pid}/{sid}: {rec.get('kind')}, through {rec.get('through_day')}, made "
                    f"{rec.get('made_at')}{where}. "
                    f"Checks: {checks_line(rec.get('checks') or {})}.")
    except vd.VerdictError as exc:
        out(f"STOPPED: {exc}")
        return 1
    for line in starts_text(ws, cluster):
        if not args.pool or line.startswith(f"{args.pool}:"):
            out(line)
    return 0


def _cmd_show(args: argparse.Namespace, out: Callable[[str], None] = print) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    try:
        pid, sid = find(ws, args.seed, args.pool)
        rec = read_record(ws, pid, sid)
    except vd.VerdictError as exc:
        out(f"STOPPED: {exc}")
        return 1
    out(json.dumps(rec, indent=1, sort_keys=True))
    return 0


def _cmd_verify(args: argparse.Namespace, out: Callable[[str], None] = print) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    try:
        pid, sid = find(ws, args.seed, args.pool)
        _, checks = verify(ws, pid, sid)
    except vd.VerdictError as exc:
        out(f"STOPPED: {exc}")
        return 1
    out(f"Seed {pid}/{sid}, checked now:")
    for k, v in checks.items():
        out(f"  {k}: {v}")
    return 1 if failed(checks) else 0


def _cmd_use(args: argparse.Namespace, out: Callable[[str], None] = print) -> int:
    ws = _ws(args)
    if ws is None:
        return 2
    try:
        pid, sid = find(ws, args.seed, args.pool)
        rec = plan_use(ws, pid, sid)
        if not args.confirm:
            out("Seed use plan. Nothing is written by this preview.")
            what = ("Copies nothing (an empty seed)" if rec["kind"] == "empty" else
                    f"Copies seed {pid}/{sid} into tool-state/{pid}/, writable,")
            out(f"{what} and records seed {sid} ({rec['kind']}, through {rec['through_day']}) "
                f"as pool {pid}'s start. The pool's next verdict is the first of its chain.")
            nxt = next_verdict_day(ws)
            if nxt is not None and vd._day_before(nxt) > rec["through_day"]:
                out(f"The next verdict is {nxt}: the days after {rec['through_day']} and "
                    "before it become gap windows (honest, but they count against coverage).")
            out("Re-run with --confirm to do it.")
            return 2
        use(ws, pid, sid)
    except vd.VerdictError as exc:
        out(f"STOPPED: {exc}")
        return 1
    out(f"Pool {pid} starts from seed {sid} at its next verdict.")
    return 0


def add_parser(sub: "argparse._SubParsersAction") -> None:
    s = sub.add_parser("seed", help="capture, list, check and use seeds: where a pool's "
                                    "detector memory starts (offline)")
    s.add_argument("--workspace", default=argparse.SUPPRESS)
    ss = s.add_subparsers(dest="seed_command", required=True)

    c = ss.add_parser("capture", help="capture a seed of one pool's memory through a day "
                                      "(prints the plan; writes only with --confirm)")
    c.add_argument("--workspace", default=argparse.SUPPRESS)
    c.add_argument("--pool", required=True)
    c.add_argument("--kind", required=True, choices=KINDS)
    c.add_argument("--through", default=None, help="the last day it holds, YYYY-MM-DD")
    c.add_argument("--start", default=None,
                   help="rebuild: the first day replayed (default: the pool's oldest saved "
                        "day with replies)")
    c.add_argument("--parent", default=None, help="rebuild: start from this seed, not empty")
    c.add_argument("--folder", default=None, help="import: a folder with <tool>/ folders")
    c.add_argument("--note", default=None, help="why this seed is made")
    c.add_argument("--confirm", action="store_true",
                   help="actually do it (without it, only print the plan)")
    c.set_defaults(func=_cmd_capture)

    ls = ss.add_parser("list", help="every seed, and how each pool's chain began")
    ls.add_argument("--workspace", default=argparse.SUPPRESS)
    ls.add_argument("--pool", default=None)
    ls.set_defaults(func=_cmd_list)

    for name, func, text in (("show", _cmd_show, "a seed's record"),
                             ("verify", _cmd_verify, "run a seed's five checks again now")):
        x = ss.add_parser(name, help=text)
        x.add_argument("--workspace", default=argparse.SUPPRESS)
        x.add_argument("seed", help="<seed-id>, or <pool>/<seed-id>")
        x.add_argument("--pool", default=None)
        x.set_defaults(func=func)

    u = ss.add_parser("use", help="start a pool that has no state yet from a seed "
                                  "(prints the plan; writes only with --confirm)")
    u.add_argument("--workspace", default=argparse.SUPPRESS)
    u.add_argument("seed", help="<seed-id>, or <pool>/<seed-id>")
    u.add_argument("--pool", required=True)
    u.add_argument("--confirm", action="store_true",
                   help="actually do it (without it, only print the plan)")
    u.set_defaults(func=_cmd_use)

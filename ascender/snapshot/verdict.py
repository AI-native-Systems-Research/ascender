"""The verdict of record: every detector run from a snapshot into the real state.

- Where a pool's state starts: a named seed (ascender/snapshot/seeds.py).
  `tool-state/_cluster/seed.json` keeps, per pool, the seed its chain
  started from and the first verdict day (`pools`). A pool with no state
  and no seed waiting starts from an automatic empty seed at its first
  verdict. A file from before seeds were named also keeps its old keys
  (`from`, `pool`, `first_day`, `seeded_at`, `digests`); they still read.
- `run_verdict`: runs `ascender detect --from-snapshot` for one day into the
  real state, then copies the state into the snapshot's `state-after/`.
  Days run oldest first, each once. A day older than the newest verdict is
  refused: running it would put the state's history out of order. Use
  `reproduce` on a scratch copy for that.
- `reproduce`: reruns a day on a scratch copy of the state before it (the
  previous verdict's `state-after/`, plus the seed of each pool whose chain
  started that day), with the cluster.yaml and facts the verdict ran with
  (`verdict/config/`), and compares the outputs with the verdict of record.
  No network. The real state is not touched.
- Provisional pools (issue 177 step 2): a day's run may also watch an
  InferencePool that no pool holds (ascender.provisional). Its outputs go to
  verdict/<pool>/<tool>/ and its state to state-after/<pool>/ like a pool's;
  the ledger line keeps their outcomes apart (`provisional_outcomes`). On a
  day it is quiet (the day's carry still names it, but it did not run), its
  state is still copied to state-after/<pool>/, so the next day it runs, and
  a rerun of that day, start from it.

The ledger of verdicts is `tool-state/_cluster/verdicts.jsonl`, one line per
day, rewritten with temp + rename.
"""
from __future__ import annotations

import json
import re
import shutil
from datetime import date, timedelta
from pathlib import Path, PurePosixPath
from typing import Any, Callable, Iterable, Mapping, Optional

from ascender.snapshot import code, manifest
from detectors.core import files, scope, timing
from detectors.headroom import state_names

CLUSTER = "_cluster"
LEDGER = "verdicts.jsonl"
RUNNING = "verdict-running.json"
SEED = "seed.json"
RUN_KIND = "snapshot"


class VerdictError(RuntimeError):
    pass


def state_root(workspace: Path) -> Path:
    return Path(workspace) / "tool-state"


def ledger(workspace: Path) -> list[dict[str, Any]]:
    p = state_root(workspace) / CLUSTER / LEDGER
    if not p.is_file():
        return []
    return [json.loads(l) for l in p.read_text(encoding="utf-8").splitlines() if l.strip()]


def _write_ledger(workspace: Path, lines: list[dict[str, Any]]) -> None:
    files.atomic_write_text(state_root(workspace) / CLUSTER / LEDGER,
                            "".join(json.dumps(l, sort_keys=True) + "\n" for l in lines))


def seed_info(workspace: Path) -> Optional[dict[str, Any]]:
    p = state_root(workspace) / CLUSTER / SEED
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def verdict_for(workspace: Path, day: str) -> Optional[dict[str, Any]]:
    for line in ledger(workspace):
        if line["day"] == day:
            return line
    return None


# --------------------------------------------------------------------------- #
# Where each pool's chain starts
# --------------------------------------------------------------------------- #

OLD_FORM = ("{day} was the first verdict day, and its state before was a copy made "
            "before seeds were named. That copy is not kept, so {day} cannot be rerun. "
            "Every later day still reruns from the day before.")


def write_seed_info(workspace: Path, info: Mapping[str, Any]) -> None:
    files.atomic_write_json(state_root(workspace) / CLUSTER / SEED, dict(info), sort_keys=True)


def pool_starts(info: Optional[Mapping[str, Any]]) -> dict[str, dict[str, Any]]:
    """pool -> {"seed_id", "first_day"} from seed.json. first_day is None
    while the seed waits for the pool's first verdict."""
    return {p: dict(v) for p, v in ((info or {}).get("pools") or {}).items()}


def _day_before(day: str) -> str:
    return (date.fromisoformat(day) - timedelta(days=1)).isoformat()


def _has_state(workspace: Path, pool_id: str) -> bool:
    p = state_root(workspace) / pool_id
    return p.is_dir() and any(p.iterdir())


def last_ran(workspace: Path, pool_id: str) -> Optional[str]:
    """The newest verdict of record that ran this pool (its outcomes for the
    pool are not empty), or None: the pool's chain has not run yet."""
    days = [l["day"] for l in ledger(workspace) if (l.get("outcomes") or {}).get(pool_id)]
    return days[-1] if days else None


def starts_on(workspace: Path, day: str, cluster: scope.Cluster,
              say: Callable[[str], None] = lambda s: None) -> dict[str, str]:
    """pool -> seed ID, for each pool whose chain starts with `day`'s verdict:
    a seed waiting for it (`ascender snapshot seed use`, or an empty one
    written before), or one already marked with this day. A pool with no
    state and no seed gets an automatic empty seed now, through the day
    before (the owner's answer, 2026-12-07): nothing stops. A pool that has
    state and no record (started before seeds were named) is left alone.

    VerdictError, before anything is written, when a pool's state is not in
    place: its chain already ran and tool-state/<pool>/ is empty, or a seed
    waits for it and was not copied in full."""
    from ascender.snapshot import seeds
    info = dict(seed_info(workspace) or {})
    recs = pool_starts(info)
    for pid in cluster.pool_ids():
        if _has_state(workspace, pid):
            continue
        ran = last_ran(workspace, pid)
        if ran is not None:
            raise VerdictError(
                f"tool-state/{pid}/ is empty or missing, but pool {pid}'s chain already ran "
                f"(its newest verdict is {ran}). Put its state back: copy "
                f"snapshots/{ran}/state-after/{pid}/ to tool-state/{pid}/, then run again.")
        rec = recs.get(pid)
        if (rec is not None and rec.get("first_day") is None
                and seeds.tools_in(seeds.seed_folder(workspace, pid, rec["seed_id"]))):
            raise VerdictError(
                f"seed {rec['seed_id']} waits to start pool {pid}, but it was not copied in "
                f"full: tool-state/{pid}/ is empty. Run `ascender snapshot seed use --pool "
                f"{pid} {rec['seed_id']} --confirm` again, then run this again.")
    out: dict[str, str] = {}
    for pid in cluster.pool_ids():
        rec = recs.get(pid)
        if rec is not None:
            if rec.get("first_day") in (None, day):
                out[pid] = rec["seed_id"]
            continue
        if _has_state(workspace, pid):
            continue
        made = seeds.make_seed(workspace, pid, "empty", through=_day_before(day),
                               note="automatic: the pool had no state at its first verdict")
        recs[pid] = {"seed_id": made["seed_id"], "first_day": None}
        info["pools"] = recs
        write_seed_info(workspace, info)
        say(f"{pid}: no state yet, so its chain starts empty (seed {made['seed_id']})")
        out[pid] = made["seed_id"]
    return out


def _mark_started(workspace: Path, day: str, started: Mapping[str, str]) -> None:
    """seed.json: each started pool's first verdict day, and the state's own
    first day when the file had none."""
    info = dict(seed_info(workspace) or {})
    recs = pool_starts(info)
    for pid, sid in started.items():
        recs[pid] = {"seed_id": sid, "first_day": day}
    if recs:
        info["pools"] = recs
    info.setdefault("first_day", day)
    write_seed_info(workspace, info)


def state_before_path(workspace: Path, day: str, pool_id: str, tool: str) -> Optional[Path]:
    """Where one tool's state for `pool_id` stood before `day`'s verdict of
    record: the previous day's state-after copy, or the seed the pool's chain
    started from on `day`. None when it started empty, or from a copy that
    is not kept (the old form), or when `day` has no verdict of record."""
    from ascender.snapshot import seeds
    line = verdict_for(workspace, day)
    if line is None:
        return None
    before = line.get("state_before") or {}
    sid = (before.get("seeds") or {}).get(pool_id)
    if sid is not None:
        p = seeds.seed_folder(workspace, pool_id, sid) / tool
    elif "snapshot" in before:
        p = (Path(workspace) / "snapshots" / before["snapshot"] / manifest.STATE_AFTER
             / pool_id / tool)
    else:
        return None
    return p if p.is_dir() else None


# --------------------------------------------------------------------------- #
# One verdict
# --------------------------------------------------------------------------- #


def count_not_recorded(doc: Any) -> int:
    """How many replies a detector output says were not recorded."""
    n = 0
    if isinstance(doc, dict):
        for k, v in doc.items():
            if k == "replies_not_recorded":
                n = max(n, len(v) if isinstance(v, list) else int(v or 0))
            else:
                n = max(n, count_not_recorded(v))
    elif isinstance(doc, list):
        for v in doc:
            n = max(n, count_not_recorded(v))
    return n


def _outcomes(summary: Mapping[str, Any], key: str = "pools") -> dict[str, Any]:
    out: dict[str, Any] = {}
    for pid, p in (summary.get(key) or {}).items():
        out[pid] = {}
        for tool, rec in p["detectors"].items():
            missing = None
            if rec.get("output"):
                try:
                    missing = count_not_recorded(json.loads(Path(rec["output"]).read_text(
                        encoding="utf-8")))
                except (OSError, ValueError):
                    missing = None
            out[pid][tool] = {"outcome": rec["outcome"], "exit_code": rec["exit_code"],
                              "traffic_status": rec.get("traffic_status"),
                              "replies_not_recorded": missing}
    return out


def copy_cluster_state(folder: Path, root: Path) -> None:
    src = root / CLUSTER
    dst = folder / manifest.STATE_AFTER / CLUSTER
    if dst.exists():
        shutil.rmtree(dst)
    if src.is_dir():
        shutil.copytree(src, dst, ignore=shutil.ignore_patterns(LEDGER, RUNNING, "asked-versions.json", ".*"))


def run_verdict(workspace: Path, day: str, *,
                run_detect: Optional[Callable[..., tuple[dict[str, Any], Path]]] = None,
                say: Callable[[str], None] = lambda s: None) -> dict[str, Any]:
    """The verdict of record for one day. Returns its ledger line. A day
    that already has one returns it and runs nothing."""
    from ascender import detect
    workspace = Path(workspace).resolve()
    run_detect = run_detect or detect.run_detect
    done = verdict_for(workspace, day)
    if done is not None:
        return done
    marker = state_root(workspace) / CLUSTER / RUNNING
    if marker.is_file():
        was = json.loads(marker.read_text(encoding="utf-8"))
        raise VerdictError(
            f"a verdict run for {was.get('day')} started at {was.get('started_at')} and did not "
            "finish, so the real state may be half-moved. Put back tool-state/<pool>/ from the "
            f"previous day's snapshots/<day>/state-after/, delete {marker}, and run again.")
    seed = seed_info(workspace) or {}
    if seed.get("first_day") and day < seed["first_day"]:
        raise VerdictError(f"{day} is before the state's first day {seed['first_day']}")
    lines = ledger(workspace)
    if lines and day <= lines[-1]["day"]:
        raise VerdictError(f"{day} is older than the newest verdict ({lines[-1]['day']}); "
                           "running it would put the state out of order. Use reproduce.")
    folder = workspace / "snapshots" / day
    if not (folder / "replies" / "replies.jsonl").is_file():
        raise VerdictError(f"{folder} has no saved replies")
    from ascender.recorder import lists as rlists
    try:
        asked_nothing = rlists.pools_asked_nothing(folder)
    except (OSError, ValueError) as exc:
        raise VerdictError(f"which tool asked nothing for which pool could not be read: {exc}"
                           ) from None
    cluster = scope.load_cluster(workspace / "cluster.yaml")
    started = starts_on(workspace, day, cluster, say)
    if lines:
        before: dict[str, Any] = {"snapshot": lines[-1]["day"]}
    elif "from" in seed:
        before = {"seed": seed["from"]}      # a copy from before seeds were named
    else:
        before = {}
    if started:
        before["seeds"] = dict(sorted(started.items()))
    say(f"{day}: running every detector from the snapshot into the real state")
    files.atomic_write_json(marker, {"day": day, "started_at": timing.format_rfc3339(
        timing.utc_now())})
    summary, spath = run_detect(workspace=workspace, snapshot=folder, run_kind=RUN_KIND)
    after = {pid: manifest.copy_state_after(folder, state_root(workspace), pid)
             for pid in cluster.pool_ids()}
    # Provisional pools (issue 177 step 2): their state is kept the same way,
    # so the next day's run, and a rerun, start from it.
    prov = summary.get("provisional_pools") or {}
    after.update({pid: manifest.copy_state_after(folder, state_root(workspace), pid,
                                                 tools=list(p["detectors"]))
                  for pid, p in sorted(prov.items())})
    # A provisional pool the day's carry still knows but that did not run
    # (a quiet day) keeps its name and its state: copy that too, so the
    # chain of state-after copies stays whole across quiet days.
    for pid in quiet_provisional(folder, cluster, prov):
        tools = [t for t in code.TOOLS if (state_root(workspace) / pid / t).is_dir()]
        if tools:
            after[pid] = manifest.copy_state_after(folder, state_root(workspace), pid,
                                                   tools=tools)
    copy_cluster_state(folder, state_root(workspace))
    copy_outputs(folder, summary, spath, day)
    save_config(folder, workspace)
    line = {"day": day, "snapshot": str(folder.relative_to(workspace)),
            "summary": str(Path(spath).relative_to(workspace)),
            "state_before": before, "outcomes": _outcomes(summary),
            **({"provisional_outcomes": _outcomes(summary, "provisional_pools")}
               if prov else {}),
            # A pool a tool asked nothing for: not a quiet day for that tool.
            **({"asked_nothing": asked_nothing} if asked_nothing else {}),
            "state_after": {pid: {t: v.get("digest") for t, v in a.items()}
                            for pid, a in after.items()},
            "code": code.code_versions()["tree_digest"],
            "ran_at": timing.format_rfc3339(timing.utc_now())}
    # seed.json first: a pool marked with this day still counts as starting
    # on it, so a rerun after a stop here records the same start.
    _mark_started(workspace, day, started)
    _write_ledger(workspace, lines + [line])
    marker.unlink()
    return line


def quiet_provisional(folder: Path, cluster: scope.Cluster,
                      ran: Mapping[str, Any]) -> list[str]:
    """The provisional pools the day's traffic carry still knows (they keep
    their name while quiet) that did not run that day. A carry that cannot
    be read: none."""
    from detectors.core import traffic
    try:
        carry = traffic.day_carry(folder) or {}
    except ValueError:
        return []
    known = {str(v["pool"]) for v in (carry.get("provisional_pools") or {}).values()
             if isinstance(v, Mapping) and v.get("pool")}
    return sorted(known - set(ran) - set(cluster.pool_ids()))


VERDICT_DIR = "verdict"


def copy_outputs(folder: Path, summary: Mapping[str, Any], spath: Path, day: str) -> None:
    """The verdict's outputs into the snapshot: verdict/<pool>/<tool>/ (each
    tool's folder for the day) and verdict/summary.json. Built beside, then
    swapped in."""
    staging = folder / f".{VERDICT_DIR}.staging"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir()
    every = {**summary["pools"], **(summary.get("provisional_pools") or {})}
    for pid, p in every.items():
        for tool, rec in p["detectors"].items():
            src = Path(rec["out"]) / day
            if src.is_dir():
                shutil.copytree(src, staging / pid / tool)
    shutil.copyfile(spath, staging / "summary.json")
    dst = folder / VERDICT_DIR
    if dst.exists():
        shutil.rmtree(dst)
    staging.rename(dst)


CONFIG_DIR = "config"


def save_config(folder: Path, workspace: Path) -> Path:
    """The cluster.yaml (without its prometheus and kubernetes blocks) and
    the pool facts the verdict ran with: verdict/config/. A rerun uses
    these, so a later edit to cluster.yaml never makes an old verdict look
    different."""
    from ascender.recorder import lists
    from detectors.core import facts
    dst = folder / VERDICT_DIR / CONFIG_DIR
    files.atomic_write_text(dst / "cluster.yaml", lists.cluster_names_text(
        workspace / "cluster.yaml"))
    facts.copy_facts(workspace, dst)
    return dst / "cluster.yaml"


def bad_outcomes(line: Mapping[str, Any]) -> list[str]:
    """Tools that wrote no output, or whose output says a reply was not recorded."""
    out = []
    for pid, tools in line["outcomes"].items():
        for tool, o in tools.items():
            if o["outcome"] not in ("output", "output_kept"):
                out.append(f"{pid}/{tool}: {o['outcome']}")
            elif o["replies_not_recorded"]:
                out.append(f"{pid}/{tool}: {o['replies_not_recorded']} replies not recorded")
    return out


def asked_nothing_lines(line: Mapping[str, Any]) -> list[str]:
    """One line for each pool a tool asked nothing for that day, with the
    tool's reason: its verdict says nothing of that tool, so the day is not
    a quiet one for it."""
    return [f"{pid}/{tool}: asked nothing ({why}), so this is not a quiet day for it"
            for pid, tools in sorted((line.get("asked_nothing") or {}).items())
            for tool, why in sorted(tools.items())]


# --------------------------------------------------------------------------- #
# Reproducing a verdict
# --------------------------------------------------------------------------- #

_CLOCK_KEYS = {"started_at", "finished_at", "duration_s", "duration_seconds", "generated_at",
               "ran_at", "elapsed_s"}
_CLOCK_TEXT = re.compile(r"20\d\d-\d\d-\d\dT\d\d:\d\d:\d\d(?:\.\d+)?(?:Z|[+-]\d\d:\d\d)")


def _masked(value: Any, roots: Iterable[str]) -> Any:
    if isinstance(value, dict):
        return {k: "<clock>" if k in _CLOCK_KEYS or (k == "id" and "started_at" in value)
                else _masked(v, roots) for k, v in value.items()}
    if isinstance(value, list):
        return [_masked(v, roots) for v in value]
    if isinstance(value, str):
        for r in roots:
            value = value.replace(r, "<ws>")
        return value
    return value


def outputs(out: Path, roots: Iterable[str]) -> dict[str, Any]:
    """Every output file under `out`, with clock times and roots masked."""
    roots = list(roots)
    got: dict[str, Any] = {}
    for p in sorted(out.rglob("*")):
        if not p.is_file():
            continue
        rel = p.relative_to(out).as_posix()
        text = p.read_text(encoding="utf-8", errors="replace")
        if p.suffix == ".json":
            got[rel] = _masked(json.loads(text), roots)
        elif p.suffix == ".jsonl":
            got[rel] = [_masked(json.loads(l), roots) for l in text.splitlines() if l]
        else:
            for r in roots:
                text = text.replace(r, "<ws>")
            got[rel] = [l for l in text.splitlines()
                        if not (_CLOCK_TEXT.search(l) and "23:59:59" not in l)]
    return got


def _diff(a: Any, b: Any, path: str = "") -> list[str]:
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for k in sorted(set(a) | set(b)):
            if k not in a or k not in b:
                out.append(f"{path}/{k}: only in {'reproduced' if k in b else 'verdict'}")
            else:
                out += _diff(a[k], b[k], f"{path}/{k}")
        return out
    if a != b:
        return [f"{path}: verdict {str(a)[:80]!r} vs reproduced {str(b)[:80]!r}"]
    return []


def as_new_names(tool: str, got: Mapping[str, Any]) -> dict[str, Any]:
    """A verdict of record written before headroom's files were renamed
    holds its output as ledger.json and its report titled "Headroom Ledger
    — <window>". Read those under the new names (state_names), so an old
    verdict is compared with a rerun by what is in it. Nothing else moves."""
    if tool != "headroom":
        return dict(got)
    old_title = f"# {state_names.OLD_TITLE} — "
    out: dict[str, Any] = {}
    for rel, value in got.items():
        p = PurePosixPath(rel)
        if p.name == state_names.OLD_OUTPUT:
            new = p.with_name(state_names.OUTPUT).as_posix()
            if new in got:
                raise VerdictError(f"the verdict of record holds both {rel} and {new}")
            rel = new
        if (p.name == "report.md" and isinstance(value, list) and value
                and value[0].startswith(old_title)):
            value = [f"# {state_names.TITLE} — {value[0][len(old_title):]}", *value[1:]]
        out[rel] = value
    return out


def reproduce(workspace: Path, day: str, scratch: Path, *,
              run_detect: Optional[Callable[..., tuple[dict[str, Any], Path]]] = None
              ) -> list[str]:
    """Differences between the verdict of record for `day` and a rerun from
    its snapshot on a scratch copy of the state before it. Empty: the same."""
    from ascender import detect
    workspace = Path(workspace).resolve()
    scratch = Path(scratch).resolve()
    run_detect = run_detect or detect.run_detect
    line = verdict_for(workspace, day)
    if line is None:
        raise VerdictError(f"{day} has no verdict of record")
    if scratch.exists() and any(scratch.iterdir()):
        raise VerdictError(f"{scratch} is not empty")
    from ascender.snapshot import seeds
    before = line["state_before"]
    if "seed" in before:
        raise VerdictError(OLD_FORM.format(day=day))
    cluster = scope.load_cluster(workspace / "cluster.yaml")
    st = scratch / "tool-state"
    if "snapshot" in before:
        prev = workspace / "snapshots" / before["snapshot"] / manifest.STATE_AFTER
        shutil.copytree(prev, st)
    st.mkdir(parents=True, exist_ok=True)
    for pid, sid in sorted((before.get("seeds") or {}).items()):
        seeds.copy_into(workspace, pid, sid, st / pid)
    out_root = scratch / "runs" / "detect" / RUN_KIND
    saved = workspace / "snapshots" / day / VERDICT_DIR / CONFIG_DIR / "cluster.yaml"
    run_detect(workspace=workspace, snapshot=workspace / "snapshots" / day, run_kind=RUN_KIND,
               state_root=st, out_root=out_root,
               **({"cluster_path": saved} if saved.is_file() else {}))
    kept = workspace / "snapshots" / day / VERDICT_DIR
    diffs: list[str] = []
    roots = [str(scratch), str(workspace)]
    # The pools the verdict ran. A pool declared later, or one still
    # onboarding that day (no detector ran, so its outcomes are empty), has
    # no output that day. A ledger line with no outcomes at all is older:
    # then every declared pool is compared.
    outcomes = line.get("outcomes")
    pools = [p for p, tools in outcomes.items() if tools] if outcomes else cluster.pool_ids()
    # A provisional pool that day: only the tools that ran on it.
    runs = [(pid, code.TOOLS) for pid in pools] + [
        (pid, tuple(t for t in code.TOOLS if t in tools))
        for pid, tools in sorted((line.get("provisional_outcomes") or {}).items())]
    for pid, tools in runs:
        for tool in tools:
            a = as_new_names(tool, outputs(kept / pid / tool, roots))
            b = outputs(out_root / pid / tool / day, roots)
            if not a:
                diffs.append(f"{pid}/{tool}: the verdict of record has no output for {day}")
            diffs += [f"{pid}/{tool}{d}" for d in _diff(a, b)]
    return diffs

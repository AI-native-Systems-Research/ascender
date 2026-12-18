"""The frozen traffic carry of a pods-form day (router facts, Step 0).

A day that recorded the traffic question per router pod (record.py
`traffic_form`, "pods") is checked with history: which InferencePool was
placed in which pool, which ones served, each pool's served names and ready
servers on the last stored day (detectors/core/traffic/placement.py, `carry_of`).
That history is one file per day, `snapshots/<day>/traffic-carry.json`,
written once, before the day's manifest, from the earlier days' stored
replies only. The first pods day's carry is seeded from the last legacy
day's verdict of record; when that verdict is not there yet, the file
waits for the verdict run, which writes it. Every copy of the check reads it (the runner, the three
detectors, the dry-run lists), so they agree, and a day recorded late gives
the same answer as one recorded on time. The file is never rewritten: a day
recorded later, before this one, does not change it.

Reads stored files only. Asks nothing, and never reads a Secret.
"""
from __future__ import annotations

import json
from datetime import date
from pathlib import Path
from typing import Any, Optional

from detectors.core import files
from detectors.core import scope as core_scope
from detectors.core import timing
from detectors.core import traffic as core_traffic
from detectors.core.replies import SnapshotClient

CARRY_FILE = core_traffic.CARRY_FILE


def _moment(day: str) -> str:
    from ascender.recorder import record
    return record.moment_for(day)


def day_client(workspace: Path, day: str) -> Optional[SnapshotClient]:
    """The day's saved replies, or None when it has none."""
    folder = Path(workspace) / "snapshots" / day
    try:
        return SnapshotClient.from_snapshot(folder, default_at=_moment(day))
    except (OSError, ValueError):
        return None


def day_form(workspace: Path, day: str, client: Optional[SnapshotClient] = None
             ) -> Optional[str]:
    """"legacy" or "pods" from the traffic question the day recorded
    (core.traffic.recorded_form), or None when it recorded neither."""
    client = client or day_client(workspace, day)
    if client is None:
        return None
    moment = _moment(day)
    if not any(core_traffic.recorded_text(client, t, moment)
               for t in (core_traffic.TRAFFIC_QUERY, core_traffic.POD_TRAFFIC_QUERY)):
        return None
    return core_traffic.recorded_form(client, moment)


def day_cluster(workspace: Path, day: str) -> core_scope.Cluster:
    """The cluster.yaml a stored day was listed with
    (config-used/cluster/cluster.yaml), else the workspace's."""
    used = Path(workspace) / "snapshots" / day / "config-used" / "cluster" / "cluster.yaml"
    if used.is_file():
        try:
            return core_scope.load_cluster(used)
        except (OSError, core_scope.ScopeError):
            pass
    return core_scope.load_cluster(Path(workspace) / "cluster.yaml")


def last_stored_day(workspace: Path, day: str) -> Optional[tuple[str, str]]:
    """(day, form) of the newest stored day before `day` that recorded a
    traffic question, or None."""
    root = Path(workspace) / "snapshots"
    days = []
    for p in root.iterdir() if root.is_dir() else []:
        try:
            if p.is_dir() and date.fromisoformat(p.name).isoformat() == p.name and p.name < day:
                days.append(p.name)
        except ValueError:
            continue
    for d in sorted(days, reverse=True):
        form = day_form(workspace, d)
        if form is not None:
            return d, form
    return None


#: The words a day's carry file that cannot be used is said with, as the
#: runner and the three detectors say it (ascender.detect.day_carry,
#: run_rules.snapshot_carry, peer_group, headroom).
NOT_USED = "the day's traffic carry is not used: {}"


def stored_carry(workspace: Path, day: str) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """(the day's frozen carry, a note). (carry, None): the file is good.
    (None, None): the day has no file. (None, note): the file is there but
    is not a traffic-carry/1 document. It is not used: the day is checked
    with no carry, as the runner and the tools check it with the same file
    (they fall back on the saved discovery they are given, if any)."""
    try:
        return core_traffic.day_carry(Path(workspace) / "snapshots" / day), None
    except ValueError as exc:
        return None, NOT_USED.format(exc)


def day_result(workspace: Path, day: str, cluster: core_scope.Cluster, *,
               carry: Optional[dict[str, Any]] = None,
               previous: Optional[dict[str, Any]] = None) -> Optional[dict[str, Any]]:
    """core.traffic.check_traffic for a stored day, from its own replies in
    the form it recorded; a pods day with its frozen carry (`carry`, else
    its file, else one built in memory), a legacy day with `previous` (the
    saved discovery its verdict run is given). A pods day whose carry file
    cannot be used (`stored_carry`): no carry, only the saved discovery its
    verdict run is given, as the runner and the tools check it. None when
    it recorded no traffic question."""
    client = day_client(workspace, day)
    form = day_form(workspace, day, client)
    if form is None or client is None:
        return None
    form, sources = core_traffic.recorded_sources(client, _moment(day))
    pods_previous = None
    if form == "pods" and carry is None:
        carry, bad = stored_carry(workspace, day)
        if bad is not None:
            pods_previous = verdict_previous(workspace, day)
        elif carry is None:
            carry = build_carry(workspace, day)
    return core_traffic.check_traffic(
        cluster, sources["traffic"], [sources["epp_pools"], sources["epp_pools_fallback"]],
        previous=previous if form == "legacy" else pods_previous,
        form=form, carry=carry if form == "pods" else None,
        endpoints=sources.get("endpoints"))


def _verdict_result(workspace: Path, day: str) -> Optional[dict[str, Any]]:
    """The traffic check of a day's verdict of record, when it has one with
    a discovery; else None."""
    summary = Path(workspace) / "snapshots" / day / "verdict" / "summary.json"
    if not summary.is_file():
        return None
    try:
        doc = json.loads(summary.read_text(encoding="utf-8"))
    except ValueError:
        return None
    result = ((doc if isinstance(doc, dict) else {}).get("cluster_checks") or {}).get("traffic")
    if isinstance(result, dict) and isinstance(result.get("discovery"), dict):
        return result
    return None


def verdict_previous(workspace: Path, day: str) -> Optional[dict[str, Any]]:
    """The saved discovery a day's verdict run is given as its previous run
    (ascender.detect.choose_previous at the day's moment), or None."""
    from ascender import detect
    moment, _sid, _cid = detect._snapshot_facts(Path(workspace) / "snapshots" / day)
    try:
        rm = timing.fixed_moment(at=moment)
    except (ValueError, TypeError):
        return None
    _path, doc, _notes = detect.choose_previous(Path(workspace) / "tool-state", rm)
    return doc


def _legacy_result(workspace: Path, day: str) -> Optional[dict[str, Any]]:
    """A legacy day's check as its verdict of record has it (the discovery
    the runner then saved). A day with no verdict yet: the check as its
    verdict run will make it, from its replies, the workspace's cluster.yaml
    and the saved discovery that run is given, so a day recorded in a
    catch-up gets the same seed as one recorded a tick later."""
    result = _verdict_result(workspace, day)
    if result is not None:
        return result
    return day_result(workspace, day, core_scope.load_cluster(Path(workspace) / "cluster.yaml"),
                      previous=verdict_previous(workspace, day))


def seed_waits(workspace: Path, day: str) -> Optional[str]:
    """Why a pods day's frozen carry is not written yet, or None: the last
    stored day before it is a legacy day with no verdict of record (the
    first pods day's carry is seeded from that verdict's discovery), or a
    pods day whose own carry waits so."""
    last = last_stored_day(workspace, day)
    if last is None:
        return None
    prev, form = last
    if form == "pods":
        if (Path(workspace) / "snapshots" / prev / CARRY_FILE).exists():
            return None
        return seed_waits(workspace, prev)
    if _verdict_result(workspace, prev) is not None:
        return None
    return (f"the last legacy day ({prev}) has no verdict yet, and the first pods day's "
            "carry is seeded from it; the verdict run writes it")


def build_carry(workspace: Path, day: str) -> dict[str, Any]:
    """The carry for `day`, from the last stored day before it: a pods day's
    check with its own carry (core.traffic.carry_of), or the seed from a
    legacy day's discovery. No earlier day: an empty carry. A pods day
    whose own carry file cannot be used (`stored_carry`) is checked as its
    verdict run checked it (`day_result`), and nothing older is kept from
    it. Pure in what it reads: stored files only, nothing is written."""
    last = last_stored_day(workspace, day)
    if last is None:
        return core_traffic.empty_carry(day)
    prev, form = last
    if form == "legacy":
        result = _legacy_result(workspace, prev)
        return core_traffic.carry_of(result or {}, None, day, from_day=prev)
    prev_carry, bad = stored_carry(workspace, prev)
    if prev_carry is None and bad is None:
        prev_carry = build_carry(workspace, prev)
    result = day_result(workspace, prev, day_cluster(workspace, prev), carry=prev_carry)
    return core_traffic.carry_of(result or {}, prev_carry, day, from_day=prev)


def replay_inputs(workspace: Path, day: str, folder: Path
                  ) -> tuple[str, Optional[Path], Optional[str]]:
    """(form, --traffic-previous file or None, a note or None) for a stored
    day replayed live against a local Prometheus (rules replay --local,
    busy rules). The form is the one the day recorded, else the one it
    would be asked in (record.traffic_form). A legacy day gets no file, as
    before. A pods day gets its frozen carry (else one built from the
    earlier days), written into `folder` (scratch), so the replay checks
    it as its verdict did. A pods day whose carry file cannot be used
    (`stored_carry`) keeps its form but gets no file, so the replay runs
    with no history (its verdict also had the saved earlier result, so
    the two may differ); the note says so."""
    from ascender.recorder import record
    workspace = Path(workspace)
    form = day_form(workspace, day) or record.traffic_form(day, workspace)
    if form != "pods":
        return form, None, None
    carry, bad = stored_carry(workspace, day)
    if bad is not None:
        return form, None, f"{bad}; the replay runs with no history"
    if carry is None:
        carry = build_carry(workspace, day)
    path = Path(folder) / f"traffic-previous-{day}.json"
    files.atomic_write_json(path, {"discovery": carry})
    return form, path, None


def write_carry(workspace: Path, day: str, *, wait_for_verdict: bool = False,
                scope_by_endpoints: bool = False) -> Optional[Path]:
    """Write `snapshots/<day>/traffic-carry.json` for a pods-form day, once.
    Returns its path, or None when nothing was written: the file is there
    already (it is never rewritten), the day is not a pods day, or
    (`wait_for_verdict`, the recorder) its seed waits for the last legacy
    day's verdict (seed_waits); the verdict run then writes it.

    `scope_by_endpoints` (the recorder, before the day's list, on a day that
    asks the endpoint-list question and has its answer saved): the carry says so
    (core.traffic.SCOPE_BY_ENDPOINTS), and every copy of the check scopes
    the day's pools by the endpoint lists. A carry written later (the
    verdict run) never says so: that day's list was built without them."""
    workspace = Path(workspace)
    path = workspace / "snapshots" / day / CARRY_FILE
    if path.exists():
        return None
    if day_form(workspace, day) != "pods":
        return None
    if wait_for_verdict and seed_waits(workspace, day) is not None:
        return None
    carry = build_carry(workspace, day)
    if scope_by_endpoints:
        carry[core_traffic.SCOPE_BY_ENDPOINTS] = True
    return files.atomic_write_json(path, carry)

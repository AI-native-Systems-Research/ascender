"""`ascender detect`: run each detector once per pool (plan Phase 1 step 6, gap 13).

One run does this, in order:

1. Load cluster.yaml (detectors.core.scope).
2. Cluster-wide checks, once per run, never per pool:
   - Is Prometheus reachable? From a snapshot: are the replies there?
   - The traffic check over every EPP (core.traffic.check_traffic): which
     EPPs carry each pool's traffic, and EPPs that report a pool nobody
     declared. Those are possible new pools. On a day scoped by the
     endpoint lists, one in a namespace that holds a declared pool is
     watched as a provisional pool (step 3 below); any other is reported,
     never watched: watching a new namespace widens the daily reads, so it
     needs your go (A6, A7).
   - Which servers belong to which pool (core.traffic.infer_servers, C2). A
     server in no pool or in two is reported. An inferred label is marked
     "inferred, not confirmed".
   - Each EPP's endpoint list (core.traffic.endpoint_report), from a
     recorded day only: a live run sends no such question. On a day whose
     carry says so (scope_by_endpoints), the traffic check takes each
     pool's servers from them (issue 177 step 2), and the servers check
     uses those in place of the server label.
3. For each declared pool, one at a time (to pace load on a shared
   Prometheus): start each detector in its OWN process, as
   `python -I ascender/detector_boot.py <entry point> run ...` with an
   explicit argv and no shell. The entry point is the tool package's
   `__main__.py`. The boot file puts this checkout's root on the import
   path (which `-I` leaves off), so the child sees what a direct
   `python -m detectors.<tool> run ...` would, and loads the same
   detectors.core as the runner. Each gets that pool's
   --cluster/--pool, its own --state and --out folders, and the same --at
   moment. In a live run each also gets PROM_URL (and PROM_TOKEN_FILE) from
   the same Prometheus settings the runner's own checks used (cluster.yaml's
   prometheus block; PROM_URL only when that has no url), so every answer
   comes from one server. The headroom tool keeps settings in memory, so two
   pools never share a process. One pool's failure never stops another's.
   On a run of every pool, each provisional pool of the day (issue 177 step
   2: an InferencePool with traffic that no pool holds) then gets the rule
   pack and the peer group, from a temporary cluster.yaml that names it
   (ascender.provisional), into `provisional_pools` of the summary. It is
   never in `pools`, so nothing it finds opens a case yet. Headroom does
   not run on it (no cost model). `--pool` cannot name one.
4. Work out the share of requests not fully judged (ascender.blindness,
   watch only). Write the run summary (temp file, then rename; running
   twice gives the same file) and update tool-state/_cluster/traffic-discovery.json for the
   next run.

Before anything starts, the run is refused when cluster.yaml cannot be
loaded, a pool ID is not a safe folder name, or the snapshot's manifest
names another cluster.

The runner reads each detector's traffic block from its output header, not
its exit code (the rule pack exits "partial" on a normal day). It never adds
numbers up across pools. Every record in the summary carries cluster_id and
pool_id ("_cluster" for cluster-wide ones).

Workspace layout used here:

    tool-state/<pool>/<tool>/                    each detector's own state
    tool-state/_cluster/traffic-discovery.json   newest discovery: the next run's --traffic-previous
    tool-state/_cluster/traffic-discovery/<tag>.json   one per moment, so a rerun sees the same previous
    runs/detect/<run kind>/<pool>/<tool>/        each detector's --out folder
    runs/detect/<run kind>/<pool>/_logs/<tag>.<tool>.stdout.txt (and .stderr.txt)
    runs/detect/<run kind>/summary-<tag>.json    the run summary (every pool, every tool)
    runs/detect/<run kind>/summary-<tag>.pools-a+b.tools-x.json   a run of only some
                                                 pools or tools; it never replaces the full one

`<tag>` is the data day (`YYYY-MM-DD`) for the usual end-of-day moment, else
the moment itself without colons.

The only programs this module can start are the three detector entry points
in ENTRY_POINTS, through BOOT and `start_tool`. That is tested.
"""
from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional, Sequence

from ascender import blindness, provisional, unrouted
from detectors.core import files, scope, timing, traffic
from detectors.core.replies import CLUSTER, ReplyNotRecorded, SnapshotClient
from detectors.core.safety import ConfigError, SafetyError

REPO_ROOT = Path(__file__).resolve().parents[1]
DETECTORS_DIR = REPO_ROOT / "detectors"
#: The small file every detector is started through (see its docstring).
BOOT = Path(__file__).resolve().parent / "detector_boot.py"

TOOLS = ("rule_pack", "peer_group", "headroom")
#: Each detector's entry point, under detectors/: its package's __main__.py.
#: The ONLY programs the runner can start.
ENTRY_POINTS: Mapping[str, tuple[str, ...]] = {
    "rule_pack": ("rule_pack", "__main__.py"),
    "peer_group": ("peer_group", "__main__.py"),
    "headroom": ("headroom", "__main__.py"),
}
RUN_COMMAND = "run"

HEADER_SCHEMA = "detector-header/1"
SUMMARY_SCHEMA = "detect-run/1"
DISCOVERY_FILE_SCHEMA = "traffic-discovery-file/1"
DEFAULT_TOOL_TIMEOUT_S = 3600.0

#: How a detector run ended, as read from its output (never from the exit code).
OUTCOME_OUTPUT = "output"            # wrote a matching output this run
OUTCOME_KEPT = "output_kept"         # exit 0, no new file, an output for this moment is there
OUTCOME_NO_OUTPUT = "no_output"      # ran, but no output with a matching header
OUTCOME_NOT_STARTED = "could_not_start"
OUTCOME_TIMED_OUT = "timed_out"
GOOD_OUTCOMES = frozenset({OUTCOME_OUTPUT, OUTCOME_KEPT})

#: A pool ID is used as a folder name (detectors.core.scope refuses any
#: other when it loads cluster.yaml; the runner checks again before it makes
#: a folder). Letters, digits, "-" and "_", starting with a letter or digit,
#: at most 80 long: no "/", "..", "." and no leading "_" ("_cluster", "_logs").
SAFE_POOL_ID = scope.SAFE_POOL_ID


class DetectError(RuntimeError):
    """The run cannot start (bad cluster.yaml, unknown pool, a pool ID that is
    not a safe folder name, a snapshot for another cluster)."""


class ProgramNotAllowed(RuntimeError):
    """Refused to start a program that is not one of the detector entry points."""


# --------------------------------------------------------------------------- #
# Starting a detector (the only place a program is started)
# --------------------------------------------------------------------------- #


def default_programs() -> dict[str, Path]:
    """tool -> its entry point under detectors/ in this checkout."""
    return {t: DETECTORS_DIR.joinpath(*ENTRY_POINTS[t]) for t in TOOLS}


def tool_args(*, cluster_path: Path, pool_id: str, state: Path, out: Path, moment: str,
              run_kind: str, snapshot: Optional[Path] = None,
              traffic_previous: Optional[Path] = None) -> list[str]:
    """The flags of the shared CLI contract, in a fixed order."""
    args = ["--cluster", str(cluster_path), "--pool", pool_id, "--state", str(state),
            "--out", str(out), "--at", moment, "--run-kind", run_kind]
    if snapshot is not None:
        args += ["--from-snapshot", str(snapshot)]
    if traffic_previous is not None:
        args += ["--traffic-previous", str(traffic_previous)]
    return args


def extra_rule_args(tool: str, cluster_path: Path) -> list[str]:
    """`--extra-rules-dir <rules/approved>` for the rule pack, when the
    folder beside cluster.yaml holds an approved cluster rule (decision Q9).
    Absent or empty: nothing, so the run is the same as without it."""
    from detectors.core import facts
    approved = facts.approved_rules_dir(Path(cluster_path).parent)
    return ["--extra-rules-dir", str(approved)] if tool == "rule_pack" and approved else []


def tool_argv(tool: str, args: Sequence[str], *,
              programs: Optional[Mapping[str, Path]] = None) -> list[str]:
    """`[python, "-I", BOOT, <entry point>, "run", *args]` for one detector.

    Refuses a tool that is not one of TOOLS, and any argument that is not text.
    """
    table = dict(programs) if programs is not None else default_programs()
    if tool not in TOOLS or tool not in table:
        raise ProgramNotAllowed(f"not a detector: {tool!r}")
    if not all(isinstance(a, str) for a in args):
        raise ProgramNotAllowed("every argument must be text")
    return [sys.executable, "-I", str(BOOT), str(Path(table[tool]).resolve()), RUN_COMMAND,
            *args]


@dataclass(frozen=True)
class Launch:
    exit_code: Optional[int]
    stdout: str
    stderr: str
    failed_to: Optional[str] = None      # None, OUTCOME_NOT_STARTED or OUTCOME_TIMED_OUT
    reason: Optional[str] = None


def check_argv(argv: Sequence[str], programs: Mapping[str, Path]) -> None:
    """Raise ProgramNotAllowed unless argv is exactly
    `[sys.executable, "-I", BOOT, <one of the entry points>, "run", ...text]`."""
    allowed = {str(Path(p).resolve()) for p in programs.values()}
    if len(argv) < 5 or argv[0] != sys.executable or argv[1] != "-I" \
            or argv[2] != str(BOOT) or argv[3] not in allowed or argv[4] != RUN_COMMAND:
        raise ProgramNotAllowed(f"refusing to start {list(argv[:5])!r}: only "
                                "`python -I detector_boot.py <detector entry point> run` "
                                "is allowed")
    if not all(isinstance(a, str) for a in argv):
        raise ProgramNotAllowed("every argument must be text")


def start_tool(argv: Sequence[str], *, programs: Mapping[str, Path], cwd: Path,
               timeout: Optional[float], env: Optional[Mapping[str, str]] = None) -> Launch:
    """Start one detector process and wait for it. No shell, no stdin.
    `env` None: the runner's own environment."""
    check_argv(argv, programs)
    try:
        done = subprocess.run(list(argv), shell=False, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, encoding="utf-8",
                              errors="replace", cwd=str(cwd), timeout=timeout, check=False,
                              env=None if env is None else dict(env))
    except subprocess.TimeoutExpired as exc:
        return Launch(None, _text(exc.stdout), _text(exc.stderr), OUTCOME_TIMED_OUT,
                      f"stopped after {timeout:g} seconds")
    except OSError as exc:
        return Launch(None, "", "", OUTCOME_NOT_STARTED, f"{type(exc).__name__}: {exc}")
    return Launch(done.returncode, done.stdout or "", done.stderr or "")


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return str(value)


# --------------------------------------------------------------------------- #
# Reading a detector's outputs
# --------------------------------------------------------------------------- #


def find_header(doc: Any) -> Optional[Mapping[str, Any]]:
    """The core.timing output header of an output JSON. All three detectors
    write it in one place: the top-level "header" key, schema
    detector-header/1. Anything else is not a detector output."""
    if not isinstance(doc, Mapping):
        return None
    head = doc.get("header")
    if isinstance(head, Mapping) and head.get("schema") == HEADER_SCHEMA:
        return head
    return None


def _json_files(folder: Path) -> list[Path]:
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.rglob("*.json")
                  if p.is_file() and not any(part.startswith(".")
                                             for part in p.relative_to(folder).parts))


def file_marks(folder: Path) -> dict[str, tuple[int, int, int]]:
    """path -> (inode, mtime_ns, size) for every JSON file under folder."""
    marks: dict[str, tuple[int, int, int]] = {}
    for p in _json_files(folder):
        try:
            st = p.stat()
        except OSError:
            continue
        marks[str(p)] = (st.st_ino, st.st_mtime_ns, st.st_size)
    return marks


def _same_moment(a: Any, b: str) -> bool:
    try:
        return timing.RunMoment.of(a).epoch == timing.RunMoment.of(b).epoch
    except (TypeError, ValueError):
        return False


def scan_outputs(out: Path, *, cluster_id: str, pool_id: str, moment: str, run_kind: str,
                 before: Mapping[str, tuple[int, int, int]]) -> dict[str, Any]:
    """Outputs in `out` whose header is for this moment and run kind.

    Returns {"fresh": [(path, header)], "kept": [(path, header)],
             "foreign": [message]}: written this run, already there, and
    outputs in this pool's folder that name another pool or cluster.
    """
    fresh: list[tuple[str, Mapping[str, Any]]] = []
    kept: list[tuple[str, Mapping[str, Any]]] = []
    foreign: list[str] = []
    after = file_marks(out)
    for path in sorted(after):
        try:
            doc = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        head = find_header(doc)
        if head is None or not _same_moment(head.get("moment"), moment) \
                or head.get("run_kind") != run_kind:
            continue
        if head.get("pool_id") != pool_id or head.get("cluster_id") != cluster_id:
            foreign.append(f"{path} says cluster {head.get('cluster_id')}, pool "
                           f"{head.get('pool_id')}; it was run for cluster {cluster_id}, "
                           f"pool {pool_id}")
            continue
        (fresh if before.get(path) != after[path] else kept).append((path, head))
    return {"fresh": fresh, "kept": kept, "foreign": foreign}


# --------------------------------------------------------------------------- #
# Moments, tags and the traffic discovery file
# --------------------------------------------------------------------------- #


def moment_tag(rm: timing.RunMoment) -> str:  # the summary's and discovery file's tag
    """The data day for the usual end-of-day moment, else the moment without colons."""
    if rm.iso == timing.moment_for_day(rm.day):
        return rm.day
    return rm.iso.replace(":", "")


def discovery_paths(state_root: Path) -> tuple[Path, Path]:
    """(the newest discovery file, the folder of one file per moment)."""
    base = state_root / CLUSTER
    return base / "traffic-discovery.json", base / "traffic-discovery"


def _read_discovery(path: Path) -> Optional[dict[str, Any]]:
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if not isinstance(doc, dict) or not isinstance(doc.get("discovery"), Mapping):
        return None
    try:
        doc["_epoch"] = timing.RunMoment.of(doc.get("moment")).epoch
    except (TypeError, ValueError):
        return None
    return doc


def choose_previous(state_root: Path, rm: timing.RunMoment
                    ) -> tuple[Optional[Path], Optional[dict[str, Any]], list[str]]:
    """The newest saved discovery from BEFORE this moment: (path, doc, notes).

    Each run saves its discovery twice: as traffic-discovery.json (the
    newest) and as one file per moment. The per-moment copy is passed when
    there is one. In the daily case it holds the same bytes as
    traffic-discovery.json; on a rerun of the same day (when the newest file
    is already from this moment) it is still the same file, so a rerun passes
    the same path and gives the same summary. traffic-discovery.json alone is
    used only when no per-moment copy exists.
    """
    latest, folder = discovery_paths(state_root)
    notes: list[str] = []
    candidates: list[tuple[int, int, Path, dict[str, Any]]] = []
    if latest.is_file():
        doc = _read_discovery(latest)
        if doc is None:
            notes.append(f"{latest} could not be read; it was not used")
        else:
            candidates.append((doc["_epoch"], 0, latest, doc))
    for p in sorted(folder.glob("*.json")) if folder.is_dir() else []:
        doc = _read_discovery(p)
        if doc is not None:
            candidates.append((doc["_epoch"], 1, p, doc))
    usable = [c for c in candidates if c[0] < rm.epoch]
    if not usable:
        return None, None, notes
    _epoch, _rank, path, doc = max(usable, key=lambda c: (c[0], c[1]))
    doc = {k: v for k, v in doc.items() if k != "_epoch"}
    return path, doc, notes


def save_discovery(state_root: Path, *, cluster_id: str, rm: timing.RunMoment, run_kind: str,
                   snapshot_id: Optional[str], result: Mapping[str, Any]) -> list[Path]:
    """Write this moment's discovery file, and the newest file when this
    moment is not older than it. Atomic; same bytes when run twice."""
    latest, folder = discovery_paths(state_root)
    doc = {
        "schema": DISCOVERY_FILE_SCHEMA,
        "cluster_id": cluster_id,
        "pool_id": CLUSTER,
        "moment": rm.iso,
        "data_day": rm.day,
        "run_kind": run_kind,
        "snapshot_id": snapshot_id,
        "discovery": result["discovery"],
    }
    written = [files.atomic_write_json(folder / f"{moment_tag(rm)}.json", doc)]
    current = _read_discovery(latest) if latest.is_file() else None
    if current is None or current["_epoch"] <= rm.epoch:
        written.append(files.atomic_write_json(latest, doc))
    return written


# --------------------------------------------------------------------------- #
# Cluster-wide checks (once per run)
# --------------------------------------------------------------------------- #


def _key_for_label() -> dict[str, str]:
    return {label: key for key, label in traffic.QUESTION_LABELS.items()}


def prometheus_settings(cluster: scope.Cluster, environ: Optional[Mapping[str, str]] = None
                        ) -> tuple[dict[str, Any], list[str]]:
    """The ONE Prometheus a live run asks, for the runner's own checks and
    for every detector: cluster.yaml's prometheus block; with no url there,
    PROM_URL from the environment. Returns (settings, notes). A PROM_URL
    that names another server than cluster.yaml's is a note, and is not used."""
    from detectors.core import prom
    env = os.environ if environ is None else environ
    settings = dict(cluster.prometheus or {})
    notes: list[str] = []
    env_url = (env.get("PROM_URL") or "").strip()
    if settings.get("url"):
        if env_url and prom.normalize_base_url(env_url) != prom.normalize_base_url(
                str(settings["url"])):
            notes.append("PROM_URL in the environment names another server than cluster.yaml's "
                         "prometheus.url; this run uses cluster.yaml's, for the runner and "
                         "every detector")
    elif env_url:
        settings["url"] = env_url
    return settings, notes


def child_env(settings: Mapping[str, Any], environ: Optional[Mapping[str, str]] = None
              ) -> dict[str, str]:
    """A detector's environment for a live run: the runner's own, with
    PROM_URL (and PROM_TOKEN_FILE, and REQUESTS_CA_BUNDLE for a ca_bundle)
    set from `settings`, so each detector asks the same server, with the same
    token, as the runner's cluster checks. A token file replaces PROM_TOKEN.
    When PROM_URL named another server, its PROM_TOKEN and PROM_TOKEN_FILE
    are for that server, so no detector gets them."""
    from detectors.core import prom
    env = dict(os.environ if environ is None else environ)
    env_url = (env.get("PROM_URL") or "").strip()
    if env_url and settings.get("url") and prom.normalize_base_url(env_url) != \
            prom.normalize_base_url(str(settings["url"])):
        env.pop("PROM_TOKEN", None)
        env.pop("PROM_TOKEN_FILE", None)
    if settings.get("url"):
        env["PROM_URL"] = str(settings["url"])
    if settings.get("token_file"):
        env["PROM_TOKEN_FILE"] = str(Path(str(settings["token_file"])).expanduser())
        env.pop("PROM_TOKEN", None)
    if settings.get("ca_bundle"):
        env["REQUESTS_CA_BUNDLE"] = str(Path(str(settings["ca_bundle"])).expanduser())
    return env


def _live_client(cluster: scope.Cluster, rm: timing.RunMoment) -> Any:
    from detectors.core import prom
    settings, _notes = prometheus_settings(cluster)
    if not settings.get("url"):
        raise ConfigError("no Prometheus url: neither cluster.yaml's prometheus.url nor PROM_URL")
    return prom.client_from_settings(settings, tool="ascender", pool=CLUSTER, default_at=rm.iso)


def cluster_checks(cluster: scope.Cluster, *, rm: timing.RunMoment,
                   snapshot: Optional[Path] = None,
                   previous: Optional[Mapping[str, Any]] = None,
                   client_factory: Optional[Callable[[scope.Cluster, timing.RunMoment], Any]] = None
                   ) -> dict[str, Any]:
    """Prometheus (or the saved replies), the traffic check over every EPP,
    and server-to-pool membership. Asked once for the whole cluster."""
    prometheus: dict[str, Any] = {"mode": "snapshot" if snapshot is not None else "live",
                                  "ok": False, "detail": "", "version": None, "replies": None}
    client: Any = None
    info: Any = None
    if snapshot is not None:
        try:
            client = SnapshotClient.from_snapshot(snapshot, default_at=rm.iso)
        except (OSError, ValueError) as exc:
            prometheus["detail"] = f"the snapshot's replies are not there: {exc}"
        else:
            prometheus["replies"] = client.count
            prometheus["ok"] = client.count > 0
            prometheus["detail"] = (f"{client.count} saved replies in {snapshot / 'replies'}"
                                    if client.count else f"no saved replies in {snapshot / 'replies'}")
            try:
                info = client.buildinfo()
            except ReplyNotRecorded:
                info = None
    else:
        factory = client_factory or _live_client
        try:
            client = factory(cluster, rm)
        except SafetyError as exc:
            prometheus["detail"] = f"no client: {exc}"
        if client is not None:
            # core reads the token file at every request, so a token that went
            # away after the client was made shows up here, as a ConfigError.
            try:
                info = client.buildinfo()
            except SafetyError as exc:
                info = None
                prometheus["detail"] = f"not asked: {type(exc).__name__}: {exc}"
            else:
                prometheus["ok"] = bool(info.ok)
                prometheus["detail"] = "reachable" if info.ok else f"not reachable: {info.error}"
    if info is not None and info.ok and isinstance(info.body, Mapping):
        prometheus["version"] = (info.body.get("data") or {}).get("version")

    # The day's form (core.traffic.recorded_form): a snapshot day is checked
    # in the form it recorded, so a legacy day reads exactly as before; a
    # live run asks the pods form.
    if snapshot is not None:
        form = traffic.recorded_form(client, rm.iso) if client is not None else "legacy"
    else:
        form = "pods"
    keys = {**_key_for_label(), traffic.POD_TRAFFIC_LABEL: "traffic"}
    sources: dict[str, Any] = {}
    questions: dict[str, str] = {}
    for q in traffic.traffic_questions(rm.iso, form):
        key = keys[q.label]
        if client is None or not prometheus["ok"]:
            src: Any = traffic.Unavailable(f"not asked: {prometheus['detail']}")
        else:
            try:
                src = client.ask(q)
            except ReplyNotRecorded as exc:
                src = exc
            except SafetyError as exc:
                src = traffic.Unavailable(f"not asked: {type(exc).__name__}: {exc}")
        sources[key] = src
        questions[q.label] = traffic.read_rows(src)[1]
    # Each EPP's endpoint list (issue 177): read from a recorded day only,
    # so a live run sends no new question (and is scoped by label). It is not in
    # `questions`: a day recorded before the question was asked gets no
    # new problem from it.
    endpoints_src: Any
    if snapshot is None:
        endpoints_src = traffic.Unavailable(traffic.ENDPOINTS_LIVE)
    elif client is None or not prometheus["ok"]:
        endpoints_src = traffic.Unavailable(f"not asked: {prometheus['detail']}")
    else:
        try:
            endpoints_src = client.ask(traffic.endpoints_question(rm.iso))
        except ReplyNotRecorded as exc:
            endpoints_src = exc
    if client is not None and snapshot is None:
        client.close()

    carry, carry_note = day_carry(snapshot) if form == "pods" else (None, None)
    # The endpoint lists scope the pools only on a day whose carry says so
    # (core.traffic.SCOPE_BY_ENDPOINTS): its questions were asked that way.
    result = traffic.check_traffic(cluster, sources["traffic"],
                                   [sources["epp_pools"], sources["epp_pools_fallback"]],
                                   previous=previous, form=form, carry=carry,
                                   endpoints=endpoints_src)
    endpoints = traffic.endpoint_report(endpoints_src, result["cluster"])
    # Servers in no endpoint list (issue 177 step 3): named from the day's
    # stored vLLM series, and their GPU-hours from its stored GPU series.
    # Nothing new is asked; a live run reads no endpoint list, so it has none.
    seen = (unrouted.seen_pods(snapshot, cluster.namespaces())
            if snapshot is not None else None)
    servers = traffic.infer_servers(cluster, by_label=sources["servers_by_label"],
                                    traffic_result=result, endpoints=endpoints,
                                    seen_pods=seen)
    if isinstance(servers.get("unrouted"), dict):
        unrouted.add_gpu(servers["unrouted"], snapshot)
    out = {"cluster_id": cluster.cluster_id, "pool_id": CLUSTER, "prometheus": prometheus,
           "questions": questions, "traffic": result, "servers": servers,
           "endpoints": endpoints}
    if carry_note:
        out["traffic_carry"] = carry_note
    return out


def day_carry(snapshot: Optional[Path]) -> tuple[Optional[dict[str, Any]], Optional[str]]:
    """(the snapshot day's frozen traffic carry, a note when it is not used).
    A live run has none: its carry comes from the previous discovery."""
    if snapshot is None:
        return None, None
    try:
        carry = traffic.day_carry(snapshot)
    except ValueError as exc:
        return None, f"the day's traffic carry is not used: {exc}"
    if carry is None:
        return None, (f"no {traffic.CARRY_FILE} in {snapshot}: the check had no earlier "
                      "day to compare with")
    return carry, None


# --------------------------------------------------------------------------- #
# The plain-words lists
# --------------------------------------------------------------------------- #


def _record(cluster_id: str, pool_id: str, kind: str, message: str) -> dict[str, str]:
    return {"cluster_id": cluster_id, "pool_id": pool_id, "kind": kind, "message": message}


def _dedupe(records: Iterable[dict[str, str]]) -> list[dict[str, str]]:
    seen: set[tuple[str, ...]] = set()
    out = []
    for r in records:
        key = tuple(sorted(r.items()))
        if key not in seen:
            seen.add(key)
            out.append(r)
    return out


def changes_from_checks(cluster: scope.Cluster, checks: Mapping[str, Any]) -> list[dict[str, str]]:
    """What changed, or needs your confirmation, in plain words."""
    cid = cluster.cluster_id
    out: list[dict[str, str]] = []
    result = checks["traffic"]
    for pool in cluster.pools:
        block = result["pools"][pool.id]
        for line in block.get("report") or []:
            # The pods form: how the pool's InferencePools were placed today.
            out.append(_record(cid, pool.id, "router_placement", f"{pool.id}: {line}"))
        for c in block["changes"]:
            out.append(_record(cid, pool.id, "epp_change",
                               f"{pool.id}: {c}. Please confirm in cluster.yaml."))
        for t in block["to_confirm"]:
            out.append(_record(cid, pool.id, "to_confirm", f"{pool.id}: {t}"))
        if block["epp_rules_stopped"]:
            why = "; ".join(block["reasons"]) or "no reason given"
            out.append(_record(cid, pool.id, "epp_rules_stopped",
                               f"{pool.id}: EPP rules stopped, because the loop cannot tell which "
                               f"EPP serves this pool (traffic {block['status']}): {why}"))
    for f in result["cluster"]["findings"]:
        if f["kind"] == "possible_new_pool" and result.get("form") != "pods":
            epps = " + ".join(f["epps"]) or "an EPP"
            out.append(_record(cid, CLUSTER, "possible_new_pool",
                               f"possible new pool {f['inference_pool']} in namespace "
                               f"{f['namespace']}: {epps} carries {f['traffic']:.0f} requests. "
                               "It is not watched. Watching it widens the daily reads, so it "
                               "needs your go: add it to cluster.yaml to watch it."))
        else:
            out.append(_record(cid, CLUSTER, f["kind"], f["message"]))
    servers = checks["servers"]
    for u in servers["unassigned"]:
        out.append(_record(cid, CLUSTER, "server_in_no_pool", u["message"]))
    # Servers in the endpoint lists of the same pools are one line per set of
    # pools, the pods as evidence (issue #420); other rows one each.
    from ascender.changes import pools as poolmod
    for t in servers["in_two_pools"]:
        if t.get("from") == "endpoint_lists" and t.get("pod"):
            continue
        out.append(_record(cid, CLUSTER, "server_in_two_pools", t["message"]))
    for g in poolmod.overlap_groups(servers["in_two_pools"]):
        out.append(_record(cid, CLUSTER, "server_in_two_pools",
                           poolmod.overlap_message(g["namespace"], g["pools"], g["pods"])))
    for pool in cluster.pools:
        for note in servers["pools"][pool.id]["notes"]:
            kind = "server_label_inferred" if "inferred, not confirmed" in note else "servers"
            out.append(_record(cid, pool.id, kind, f"{pool.id}: {note}"))
    return _dedupe(out)


def problems_from_checks(cluster: scope.Cluster, checks: Mapping[str, Any]) -> list[dict[str, str]]:
    """Things that went wrong in the cluster-wide checks."""
    cid = cluster.cluster_id
    out: list[dict[str, str]] = []
    prom_info = checks["prometheus"]
    if not prom_info["ok"]:
        what = "saved replies" if prom_info["mode"] == "snapshot" else "Prometheus"
        out.append(_record(cid, CLUSTER, "prometheus", f"{what}: {prom_info['detail']}"))
    q = checks["questions"]
    labels = traffic.QUESTION_LABELS
    if traffic.POD_TRAFFIC_LABEL in q:          # a pods-form day
        if q[traffic.POD_TRAFFIC_LABEL] != "ok":
            out.append(_record(cid, CLUSTER, "question",
                               f"traffic per router pod: {q[traffic.POD_TRAFFIC_LABEL]}"))
    elif q[labels["traffic"]] != "ok":
        out.append(_record(cid, CLUSTER, "question",
                           f"traffic per EPP: {q[labels['traffic']]}"))
    if q[labels["epp_pools"]] != "ok" and q[labels["epp_pools_fallback"]] != "ok":
        out.append(_record(cid, CLUSTER, "question",
                           f"which pool each EPP reports: {q[labels['epp_pools']]}; fallback: "
                           f"{q[labels['epp_pools_fallback']]}"))
    if q[labels["servers_by_label"]] != "ok":
        out.append(_record(cid, CLUSTER, "question",
                           f"servers by pool label: {q[labels['servers_by_label']]}"))
    return out


# --------------------------------------------------------------------------- #
# The run
# --------------------------------------------------------------------------- #


def _snapshot_facts(snapshot: Path) -> tuple[Optional[str], str, Optional[str]]:
    """(moment from manifest.json or the folder name, snapshot ID, cluster ID)."""
    manifest = snapshot / "manifest.json"
    doc: Mapping[str, Any] = {}
    if manifest.is_file():
        try:
            loaded = json.loads(manifest.read_text(encoding="utf-8"))
            doc = loaded if isinstance(loaded, Mapping) else {}
        except ValueError:
            doc = {}
    moment = doc.get("moment")
    if not moment:
        try:
            moment = timing.moment_for_day(snapshot.name)
        except ValueError:
            moment = None
    return moment, str(doc.get("snap_id") or snapshot.name), doc.get("cluster_id")


def run_detect(*, workspace: Path, cluster_path: Optional[Path] = None,
               pools: Optional[Sequence[str]] = None, snapshot: Optional[Path] = None,
               at: Optional[str] = None, run_kind: Optional[str] = None,
               tools: Optional[Sequence[str]] = None, state_root: Optional[Path] = None,
               out_root: Optional[Path] = None,
               tool_timeout: Optional[float] = DEFAULT_TOOL_TIMEOUT_S,
               programs: Optional[Mapping[str, Path]] = None,
               client_factory: Optional[Callable[[scope.Cluster, timing.RunMoment], Any]] = None,
               skip_onboarding: bool = True,
               say: Callable[[str], None] = lambda s: None) -> tuple[dict[str, Any], Path]:
    """Run the cluster-wide checks once, then every detector once per pool.
    Returns (summary, summary path).

    A pool still onboarding (ascender.pool_state: its rule fitting,
    baselines or cost model is not there yet) runs no detector: its entry
    says "onboarding" and why, and nothing it could find opens a case. The
    cluster-wide checks still cover it. `skip_onboarding=False` runs every
    pool's detectors anyway (each then stops on its own missing facts)."""
    workspace = Path(workspace).expanduser().resolve()
    cluster_path = Path(cluster_path or workspace / "cluster.yaml").expanduser().resolve()
    try:
        cluster = scope.load_cluster(cluster_path)
    except (OSError, scope.ScopeError) as exc:
        raise DetectError(f"cannot load {cluster_path}: {exc}") from exc
    cid = cluster.cluster_id
    unsafe = [p for p in cluster.pool_ids() if not SAFE_POOL_ID.match(p)]
    if unsafe:
        raise DetectError(
            f"{cluster_path}: pool id(s) {', '.join(repr(p) for p in unsafe)} cannot be used as "
            "folder names. Use letters, digits, '-' and '_', starting with a letter or digit, "
            "at most 80 long.")

    chosen = list(pools) if pools else list(cluster.pool_ids())
    unknown = [p for p in chosen if p not in cluster.pool_ids()]
    if unknown:
        raise DetectError(f"pool(s) not declared in cluster.yaml: {', '.join(unknown)}")
    chosen = [p for p in cluster.pool_ids() if p in chosen]       # cluster.yaml order
    tool_list = list(tools) if tools else list(TOOLS)
    bad = [t for t in tool_list if t not in TOOLS]
    if bad:
        raise DetectError(f"unknown detector(s): {', '.join(bad)}; known: {', '.join(TOOLS)}")
    tool_list = [t for t in TOOLS if t in tool_list]
    table = dict(programs) if programs is not None else default_programs()

    snapshot_id: Optional[str] = None
    snap_moment: Optional[str] = None
    problems: list[dict[str, str]] = []
    if snapshot is not None:
        snapshot = Path(snapshot).expanduser().resolve()
        if not snapshot.is_dir():
            raise DetectError(f"snapshot folder not found: {snapshot}")
        snap_moment, snapshot_id, snap_cluster = _snapshot_facts(snapshot)
        if snap_cluster and snap_cluster != cid:
            # Its replies would go into this cluster's state and history.
            raise DetectError(f"the snapshot {snapshot} is for cluster {snap_cluster}, "
                              f"not {cid}; nothing was run")
    try:
        rm = timing.fixed_moment(at=at if at else snap_moment)
        kind = timing.check_run_kind(run_kind or ("snapshot" if snapshot is not None else "live"))
    except ValueError as exc:
        raise DetectError(str(exc)) from exc

    if kind == "whatif" and snapshot is None:
        raise DetectError("a what-if run needs --from-snapshot: it runs only from a snapshot")
    real_state = workspace / "tool-state"
    state_root = Path(state_root).expanduser().resolve() if state_root else real_state
    if kind == "whatif" and state_root == real_state:
        raise DetectError("a what-if run never uses the real state: pass --state-root with a "
                          "scratch copy")
    run_root = Path(out_root).expanduser().resolve() if out_root else \
        workspace / "runs" / "detect" / kind
    tag = moment_tag(rm)

    prev_path, prev_doc, notes = choose_previous(state_root, rm)
    problems += [_record(cid, CLUSTER, "traffic_previous", n) for n in notes]
    tool_env: Optional[dict[str, str]] = None
    if kind == "live":
        prom_settings, prom_notes = prometheus_settings(cluster)
        problems += [_record(cid, CLUSTER, "prometheus", n) for n in prom_notes]
        tool_env = child_env(prom_settings)

    say(f"cluster {cid}: moment {rm.iso}, run kind {kind}, pools {', '.join(chosen)}")
    if snapshot is not None and kind != "whatif" \
            and snapshot.parent == (workspace / "snapshots").resolve():
        # A pods day recorded without its frozen carry (the recorder writes
        # it): written once, from the earlier days' stored replies.
        from ascender.recorder import traffic_carry
        try:
            wrote = traffic_carry.write_carry(workspace, snapshot.name)
        except (OSError, ValueError) as exc:
            problems.append(_record(cid, CLUSTER, "traffic_carry",
                                    f"the day's traffic carry could not be written: {exc}"))
        else:
            if wrote is not None:
                say(f"wrote the day's traffic carry: {wrote}")
    checks = cluster_checks(cluster, rm=rm, snapshot=snapshot, previous=prev_doc,
                            client_factory=client_factory)
    if checks.get("traffic_carry"):
        problems.append(_record(cid, CLUSTER, "traffic_carry", checks["traffic_carry"]))
    changes = changes_from_checks(cluster, checks)
    problems += problems_from_checks(cluster, checks)

    from ascender import pool_state
    states = pool_state.pool_states(workspace, cluster, chosen) if skip_onboarding else {}
    pools_out: dict[str, Any] = {}
    for pid in chosen:
        pool = cluster.pool(pid)
        block = checks["traffic"]["pools"][pid]
        entry: dict[str, Any] = {
            "cluster_id": cid, "pool_id": pid, "namespace": pool.namespace,
            "shared_namespace": (cluster.shares_namespace(pid)
                                 or bool(block.get("other_inference_pools"))),
            "traffic_status": block["status"], "epps_in_use": block["epps"],
            "epp_rules_stopped": block["epp_rules_stopped"], "detectors": {},
        }
        if block.get("epp_match"):        # only a pool whose EPP has no app label
            entry["epp_match"] = block["epp_match"]
        if block.get("form") == "pods":   # a legacy day's entry is exactly as before
            entry["traffic_form"] = "pods"
            if block.get("provisional"):
                # Runs on routers whose InferencePool is not placed (rule d):
                # every signal of the pool-day is watch-only (signals.py).
                entry["traffic_provisional"] = True
        st = states.get(pid)
        if st is not None and not st.watched:
            # Only an onboarding pool gets this key: a watched pool's entry
            # is exactly as before.
            entry["onboarding"] = st.as_dict()
            say(f"{pid}: onboarding, no detector runs ({', '.join(st.missing)} not there yet)")
            pools_out[pid] = entry
            continue
        for tool in tool_list:
            say(f"{pid}: {tool} ...")
            rec, recs = _run_one(cluster=cluster, cluster_path=cluster_path, pool_id=pid,
                                 tool=tool, table=table, rm=rm, kind=kind, snapshot=snapshot,
                                 prev_path=prev_path, state_root=state_root, run_root=run_root,
                                 tag=tag, timeout=tool_timeout, cluster_block=block,
                                 env=tool_env)
            entry["detectors"][tool] = rec
            problems += recs
            say(f"{pid}: {tool} {rec['outcome']} (exit {rec['exit_code']}, traffic "
                f"{rec['traffic_status']})")
        pools_out[pid] = entry

    # Provisional pools (issue 177 step 2): an InferencePool with traffic
    # that no pool holds, watched from its first day with generic rules and
    # early baselines. Only on a run of every pool; never in `pools`, so
    # nothing it finds opens a case or a card yet.
    prov_out: dict[str, Any] = {}
    prov_blocks = provisional.pools_of(checks["traffic"])
    if prov_blocks and chosen == list(cluster.pool_ids()):
        prov_out, recs = _run_provisional(
            cid=cid, workspace=workspace, cluster_path=cluster_path, result=checks["traffic"],
            tools=[t for t in tool_list if t in provisional.TOOLS], table=table, rm=rm,
            kind=kind, snapshot=snapshot, prev_path=prev_path, state_root=state_root,
            run_root=run_root, tag=tag, timeout=tool_timeout, env=tool_env, say=say)
        problems += recs

    # The share of the day's requests whose pool was not fully judged
    # (issue 177 step 1, watch only): no case, no problem, no exit code.
    left_out: Any = {}
    if snapshot is not None:
        from ascender.recorder import lists as rlists
        try:
            left_out = rlists.pools_left_out(snapshot)
        except (OSError, ValueError) as exc:
            left_out = f"the day's list of left-out pools could not be read: {exc}"
    blind = blindness.compute(cluster, checks, pools_out,
                              full_run=(chosen == list(cluster.pool_ids())
                                        and tool_list == list(TOOLS)),
                              left_out=left_out, provisional_out=prov_out)

    written_discovery: list[str] = []
    traffic_ok = checks["traffic"]["cluster"]["inputs"]["traffic"] == "ok" and \
        checks["traffic"]["cluster"]["inputs"]["epp_pools"] == "ok"
    if kind == "whatif":
        discovery_note = "not updated: a what-if run never changes the real state"
    elif not traffic_ok:
        discovery_note = "not updated: the traffic questions could not be read"
    else:
        saved = checks["traffic"]
        if saved.get("form") == "pods":
            # The next live run's --traffic-previous: this day's facts in the
            # carry's shape (core.traffic.carry_of), as the next day's file.
            used = day_carry(snapshot)[0] if snapshot is not None else \
                traffic.carry_from_previous(prev_doc)
            saved = {"discovery": traffic.carry_of(saved, used, None, from_day=rm.day)}
        written_discovery = [str(p) for p in save_discovery(
            state_root, cluster_id=cid, rm=rm, run_kind=kind, snapshot_id=snapshot_id,
            result=saved)]
        discovery_note = "updated"

    summary = {
        "schema": SUMMARY_SCHEMA,
        "cluster_id": cid,
        "pool_id": CLUSTER,
        "moment": rm.iso,
        "data_day": rm.day,
        "run_kind": kind,
        "counts_for_history": timing.counts_for_history(kind),
        "snapshot_id": snapshot_id,
        "snapshot": str(snapshot) if snapshot is not None else None,
        "cluster_yaml": str(cluster_path),
        "pools_run": chosen,
        "tools": tool_list,
        "traffic_previous": ({"path": str(prev_path), "moment": prev_doc.get("moment")}
                             if prev_path is not None and prev_doc is not None else None),
        "traffic_discovery": {"status": discovery_note, "written": written_discovery},
        "cluster_checks": checks,
        "pools": pools_out,
        **({"provisional_pools": prov_out} if prov_out else {}),
        "blindness": blind,
        "changes": changes,
        "problems": _dedupe(problems),
    }
    name = summary_name(tag, pools=chosen, all_pools=cluster.pool_ids(), tools=tool_list)
    path = files.atomic_write_json(run_root / name, summary)
    return summary, path


def summary_name(tag: str, *, pools: Sequence[str], all_pools: Sequence[str],
                 tools: Sequence[str]) -> str:
    """`summary-<tag>.json` for a run of every pool and every tool. A run of
    only some gets its own name, so a retry of one pool never replaces the
    day's full record: `summary-<tag>.pools-a+b.tools-x.json`. Pool IDs have
    no "." or "+" (SAFE_POOL_ID), so two different choices never share a
    name."""
    parts = []
    if list(pools) != list(all_pools):
        parts.append("pools-" + "+".join(pools))
    if list(tools) != list(TOOLS):
        parts.append("tools-" + "+".join(tools))
    return "summary-" + tag + "".join("." + x for x in parts) + ".json"


def _run_provisional(*, cid: str, workspace: Path, cluster_path: Path, result: Mapping[str, Any],
                     tools: Sequence[str], table: Mapping[str, Path], rm: timing.RunMoment,
                     kind: str, snapshot: Optional[Path], prev_path: Optional[Path],
                     state_root: Path, run_root: Path, tag: str, timeout: Optional[float],
                     env: Optional[Mapping[str, str]], say: Callable[[str], None]
                     ) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """Run the rule pack and the peer group on each provisional pool, from a
    temporary workspace (ascender.provisional.effective_dir) under
    runs/detect/<kind>/_provisional/<tag>/: cluster.yaml plus the pools,
    generic fits, and early baselines from the pool's stored verdicts.
    The workspace's own cluster.yaml, fits and baselines are not changed."""
    blocks = provisional.pools_of(result)
    try:
        base = {pid: provisional.early_baselines(workspace, pid, rm.day) for pid in blocks}
        eff_path = provisional.effective_dir(cluster_path, result,
                                             run_root / "_provisional" / tag, baselines=base)
        eff = scope.load_cluster(eff_path)
    except (OSError, ValueError, scope.ScopeError) as exc:
        return {}, [_record(cid, CLUSTER, "provisional_pools",
                            f"the provisional pools could not be run: {exc}")]
    out: dict[str, Any] = {}
    problems: list[dict[str, str]] = []
    for pid, block in sorted(blocks.items()):
        entry: dict[str, Any] = {
            "cluster_id": cid, "pool_id": pid, "namespace": block.get("namespace"),
            "provisional_pool": True, "inference_pool": block.get("inference_pool"),
            "since": block.get("since"), "traffic_status": block.get("status"),
            "epps_in_use": block.get("epps"),
            "epp_rules_stopped": block.get("epp_rules_stopped"),
            "early_baselines": sorted(base.get(pid) or {}), "detectors": {},
        }
        for tool in tools:
            say(f"{pid} (provisional): {tool} ...")
            rec, recs = _run_one(cluster=eff, cluster_path=eff_path, pool_id=pid, tool=tool,
                                 table=table, rm=rm, kind=kind, snapshot=snapshot,
                                 prev_path=prev_path, state_root=state_root,
                                 run_root=run_root, tag=tag, timeout=timeout,
                                 cluster_block=block, env=env)
            entry["detectors"][tool] = rec
            problems += recs
        out[pid] = entry
    return out, problems


def _run_one(*, cluster: scope.Cluster, cluster_path: Path, pool_id: str, tool: str,
             table: Mapping[str, Path], rm: timing.RunMoment, kind: str,
             snapshot: Optional[Path], prev_path: Optional[Path], state_root: Path,
             run_root: Path, tag: str, timeout: Optional[float],
             cluster_block: Mapping[str, Any], env: Optional[Mapping[str, str]] = None
             ) -> tuple[dict[str, Any], list[dict[str, str]]]:
    """One detector for one pool, in its own process. Never raises for a
    detector failure: the failure is in the returned record."""
    cid = cluster.cluster_id
    state = state_root / pool_id / tool
    out = run_root / pool_id / tool
    logs = run_root / pool_id / "_logs"
    state.mkdir(parents=True, exist_ok=True)
    out.mkdir(parents=True, exist_ok=True)
    args = tool_args(cluster_path=cluster_path, pool_id=pool_id, state=state, out=out,
                     moment=rm.iso, run_kind=kind, snapshot=snapshot, traffic_previous=prev_path)
    args += extra_rule_args(tool, cluster_path)
    argv = tool_argv(tool, args, programs=table)
    stdout_path = logs / f"{tag}.{tool}.stdout.txt"
    stderr_path = logs / f"{tag}.{tool}.stderr.txt"
    rec: dict[str, Any] = {
        "cluster_id": cid, "pool_id": pool_id, "tool": tool, "argv": argv,
        "state": str(state), "out": str(out), "exit_code": None, "outcome": None,
        "output": None, "outputs": [], "traffic": None, "traffic_status": None,
        "epp_rules_stopped": None, "matches_cluster_check": None, "note": None,
        "stdout": str(stdout_path), "stderr": str(stderr_path),
    }
    problems: list[dict[str, str]] = []

    before = file_marks(out)
    launch = start_tool(argv, programs=table, cwd=out, timeout=timeout, env=env)
    files.atomic_write_text(stdout_path, launch.stdout)
    files.atomic_write_text(stderr_path, launch.stderr)
    rec["exit_code"] = launch.exit_code
    found = scan_outputs(out, cluster_id=cid, pool_id=pool_id, moment=rm.iso, run_kind=kind,
                         before=before)
    for msg in found["foreign"]:
        problems.append(_record(cid, pool_id, "mixed_output", f"{pool_id}: {tool}: {msg}"))

    if launch.failed_to is not None:
        rec["outcome"], rec["note"] = launch.failed_to, launch.reason
    elif found["fresh"]:
        rec["outcome"] = OUTCOME_OUTPUT
    elif found["kept"] and launch.exit_code == 0:
        rec["outcome"] = OUTCOME_KEPT
        rec["note"] = "no new file; the output already there for this moment was kept"
    else:
        rec["outcome"] = OUTCOME_NO_OUTPUT
        rec["note"] = f"exit {launch.exit_code}; no output with a header for this moment"
    used = found["fresh"] if rec["outcome"] == OUTCOME_OUTPUT else \
        found["kept"] if rec["outcome"] == OUTCOME_KEPT else []
    rec["outputs"] = [p for p, _h in used]
    if rec["outcome"] not in GOOD_OUTCOMES:
        problems.append(_record(cid, pool_id, "detector",
                                f"{pool_id}: {tool} gave no output ({rec['outcome']}: "
                                f"{rec['note']}); see {stderr_path}"))
        return rec, problems

    rec["output"] = rec["outputs"][0]
    try:
        problems += _read_traffic(rec, [h for _p, h in used], cid=cid, pool_id=pool_id,
                                  tool=tool, cluster_block=cluster_block)
    except Exception as exc:  # noqa: BLE001 - one bad output never stops the other pools
        rec["matches_cluster_check"] = False
        rec["note"] = f"the runner could not read the traffic block: {type(exc).__name__}: {exc}"
        problems.append(_record(cid, pool_id, "traffic_block",
                                f"{pool_id}: {tool}: {rec['note']}"))
    return rec, problems


def _epp_names(value: Any) -> Optional[list[str]]:
    """A traffic block's EPP list, or None when it is not a list of names."""
    if value is None:
        return []
    if isinstance(value, (list, tuple)) and all(isinstance(v, str) for v in value):
        return list(value)
    return None


def _read_traffic(rec: dict[str, Any], heads: Sequence[Mapping[str, Any]], *, cid: str,
                  pool_id: str, tool: str,
                  cluster_block: Mapping[str, Any]) -> list[dict[str, str]]:
    """Fill rec from the detector's traffic block and compare it with the
    cluster-wide check. The block comes from another program, so its shape
    is checked, never trusted."""
    problems: list[dict[str, str]] = []
    blocks = [h.get("traffic") for h in heads]
    block = blocks[0]
    if any(b != block for b in blocks[1:]):
        problems.append(_record(cid, pool_id, "traffic_block",
                                f"{pool_id}: {tool}'s outputs carry different traffic blocks"))
    if not isinstance(block, Mapping):
        rec["note"] = "the output header has no traffic block"
        problems.append(_record(cid, pool_id, "traffic_block",
                                f"{pool_id}: {tool}'s output has no traffic block"))
        return problems
    rec["traffic"] = dict(block)
    status = block.get("status")
    epps = _epp_names(block.get("epps"))
    stopped = block.get("epp_rules_stopped")
    if not isinstance(status, str) or epps is None or not isinstance(stopped, (bool, type(None))):
        rec["matches_cluster_check"] = False
        rec["note"] = "the traffic block is not in the expected shape"
        problems.append(_record(
            cid, pool_id, "traffic_block",
            f"{pool_id}: {tool}'s traffic block is not in the expected shape (status, a list "
            f"of EPP names, epp_rules_stopped); it was not compared with the cluster-wide check"))
        return problems
    rec["traffic_status"] = status
    rec["epp_rules_stopped"] = stopped
    if block.get("pool_id") not in (None, pool_id):
        problems.append(_record(cid, pool_id, "mixed_output",
                                f"{pool_id}: {tool}'s traffic block is for pool "
                                f"{block.get('pool_id')}"))
    provisional = bool(block.get("provisional"))
    same = status == cluster_block["status"] and epps == list(cluster_block["epps"]) \
        and provisional == bool(cluster_block.get("provisional"))
    rec["matches_cluster_check"] = same
    if not same:
        def prov(p: bool) -> str:
            return ", provisional" if p else ""
        problems.append(_record(
            cid, pool_id, "traffic_disagrees",
            f"{pool_id}: {tool}'s traffic check says {status} "
            f"({' + '.join(epps) or 'no EPP'}{prov(provisional)}); the cluster-wide check says "
            f"{cluster_block['status']} ({' + '.join(cluster_block['epps']) or 'no EPP'}"
            f"{prov(bool(cluster_block.get('provisional')))})"))
    return problems


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #


def add_parser(top: "argparse._SubParsersAction") -> None:
    p = top.add_parser("detect", help="run each detector once per pool, plus the "
                                      "cluster-wide checks")
    p.add_argument("--workspace", type=Path, default=None,
                   help="the cluster workspace (default: the folder of --cluster)")
    p.add_argument("--cluster", type=Path, default=None,
                   help="cluster.yaml (default: <workspace>/cluster.yaml)")
    p.add_argument("--pool", action="append", default=None, dest="pools",
                   help="run only this declared pool (repeat for more); default: every pool")
    p.add_argument("--from-snapshot", type=Path, default=None, dest="snapshot",
                   help="run from this snapshot folder: no network, no token")
    p.add_argument("--at", default=None,
                   help="the one fixed moment (default: the snapshot's, else the end of yesterday, UTC)")
    p.add_argument("--run-kind", choices=timing.RUN_KINDS, default=None,
                   help="default: snapshot with --from-snapshot, else live")
    p.add_argument("--tools", default=None,
                   help=f"comma-separated subset of {','.join(TOOLS)} (default: all)")
    p.add_argument("--state-root", type=Path, default=None,
                   help="folder holding <pool>/<tool>/ state (default: <workspace>/tool-state)")
    p.add_argument("--out-root", type=Path, default=None,
                   help="output folder (default: <workspace>/runs/detect/<run kind>)")
    p.add_argument("--tool-timeout", type=float, default=DEFAULT_TOOL_TIMEOUT_S,
                   help="seconds before a detector run is stopped")
    p.set_defaults(func=_cli)


def _cli(args: argparse.Namespace) -> int:
    if args.workspace is None and args.cluster is None:
        print("ascender detect: give --workspace or --cluster", file=sys.stderr)
        return 2
    workspace = args.workspace or Path(args.cluster).expanduser().resolve().parent
    tools = [t.strip() for t in args.tools.split(",") if t.strip()] if args.tools else None
    try:
        summary, path = run_detect(workspace=workspace, cluster_path=args.cluster,
                                   pools=args.pools, snapshot=args.snapshot, at=args.at,
                                   run_kind=args.run_kind, tools=tools,
                                   state_root=args.state_root, out_root=args.out_root,
                                   tool_timeout=args.tool_timeout, say=print)
    except DetectError as exc:
        print(f"ascender detect: {exc}", file=sys.stderr)
        return 2
    print(f"summary: {path}")
    for c in summary["changes"]:
        print(f"to confirm: {c['message']}")
    for p in summary["problems"]:
        print(f"problem: {p['message']}")
    for line in blindness.lines(summary):
        print(f"watch only: {line.lstrip(' -')}")
    ran_ok = all(d["outcome"] in GOOD_OUTCOMES
                 for entry in summary["pools"].values() for d in entry["detectors"].values())
    return 0 if ran_ok else 1

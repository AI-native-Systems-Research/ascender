"""Phase 0a recorder, first half: the question lists.

    ascender record list --day D [--workspace W] [--detectors P]

`list` runs each detector's own `--dry-run` (offline, as a subprocess), turns
what it prints into `Question`s for the day's one fixed moment, and writes
`<workspace>/snapshots/<day>/questions.jsonl` plus copies of the files the
lists came from under `config-used/<tool>/`.

The list comes from the dry runs and the repo's own rule files only. No
stored history of any tool is read.

Safety. Every dry run gets PROM_URL=http://127.0.0.1:9 (nothing listens
there) and PROM_TOKEN_FILE=/nonexistent, so even a broken dry run cannot
reach a server or read a token. Tool state and report folders point at a
temp folder that is deleted afterwards. No bytecode is written next to the
tools (`-B`).

Where the dry run alone is not enough:

- rule pack: the dry run does not print the saturation question that the
  headroom-vs-incident downgrade sends. It is added here from the rule files
  (it is the same text as `pool-saturation-present`'s value today, so it
  dedupes away).
- peer group: the dry run prints labels-free lines; labels come from a side
  channel that wraps the tool's own query function (stdout is still the
  source of truth, and the two must agree exactly).
- headroom: nothing is added here. With every reply empty, each model would
  stop at its first value question, so headroom's dry run also runs each
  model on made-up replies held in memory
  (detectors/headroom/dry_explore.py). Its printed list then holds the later
  model steps and the HL-003 fallback too.

Since Phase 1 every detector takes its names from cluster.yaml
(`cluster_file`): each dry run gets --cluster and --pool, once per
declared pool. The cluster-wide traffic questions (detectors/core/traffic/questions.py)
are recorded once, as the recorder's own extras, never under a tool.

The tools' real runs scope EPP questions to the EPPs the day's traffic
names (adapted, mixed), not to cluster.yaml's active ones. So the daily run
asks the shared traffic questions first, and each day's dry runs get a
cluster.yaml whose active EPPs are the ones that day's saved traffic
replies name (`cluster_for_day`). A back-filled day uses its own traffic.
On a pods day whose carry says `scope_by_endpoints` (issue 177 step 2),
each pool is scoped by the servers in its EPPs' endpoint lists, and the
day's provisional pools get dry runs too (rule pack and peer group, from a
temporary cluster.yaml that names them; ascender/provisional.py). The
saved config stays the workspace's own cluster.yaml.

Questions are de-duplicated per tool by query text (whitespace ignored), the
same way the tools' own query caches do; the first label wins. A text two
pools both ask is one question.
"""
from __future__ import annotations

import argparse
import ast
import dataclasses
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Iterator, Mapping, Optional

import yaml

from ascender.recorder.model import CLUSTER, Question, to_json
from detectors.core import files
from detectors.headroom import state_names

#: No default path; see ascender.recorder.cli.resolve_workspace.
DEFAULT_WORKSPACE = None
DEFAULT_DETECTORS = Path(__file__).resolve().parents[2] / "detectors"

TOOLS = ("rule_pack", "peer_group", "headroom")
#: Each tool's package folder under detectors/.
TOOL_DIRS = {
    "rule_pack": "rule_pack",
    "peer_group": "peer_group",
    "headroom": "headroom",
}
DRY_RUN_TIMEOUT_S = 180
#: headroom's database name in its state folder.
HEADROOM_DB = state_names.DB

# --------------------------------------------------------------------------- #
# Moment
# --------------------------------------------------------------------------- #

#: Days asked at another moment than the end of the day, while a "so far"
#: capture records today (ascender/recorder/so_far.py): {day: moment}.
_MOMENTS: dict[str, str] = {}


@contextmanager
def moment_override(day: str, moment: str) -> Iterator[None]:
    """While inside, `moment_for(day)` is `moment` (a "so far" capture of
    today, asked at now). Only the so-far capture uses it, into its own
    scratch workspace; a day of record is always asked at its end."""
    if day in _MOMENTS:
        raise RuntimeError(f"{day} is already asked at {_MOMENTS[day]}")
    _MOMENTS[day] = moment
    try:
        yield
    finally:
        _MOMENTS.pop(day, None)


def overridden(day: "date | str") -> Optional[str]:
    """The moment `day` is asked at while a so-far capture records it, else None."""
    return _MOMENTS.get(day.isoformat() if isinstance(day, date) else str(day))


def moment_for(day: "date | str") -> str:
    """The fixed instant every question for `day` asks about.

    Decision B3's default, 23:59:59Z of the data day. The earlier tools'
    pinned stored runs of all three tools used exactly this (rule pack `evaluated_at`, peer
    group `at`, headroom `query_end`), so replies line up with them. Older
    runs were unpinned (each tool used its own clock time), so no single
    moment matches them; B3's default is used for those days too.
    Accepts a date or a `YYYY-MM-DD` string (record.py passes strings).
    """
    if isinstance(day, str):
        day = date.fromisoformat(day)
    if day.isoformat() in _MOMENTS:
        return _MOMENTS[day.isoformat()]
    return f"{day.isoformat()}T23:59:59Z"


def _epoch(moment: str) -> int:
    return int(datetime.strptime(moment, "%Y-%m-%dT%H:%M:%SZ")
               .replace(tzinfo=timezone.utc).timestamp())


def normalize(query: str) -> str:
    """Whitespace never counts."""
    return " ".join(query.split())


# --------------------------------------------------------------------------- #
# Parsing dry-run output (pure functions; tests feed canned text)
# --------------------------------------------------------------------------- #

_RP_HEADER = re.compile(r"^# (\S+) \((\S+), lookback (\S+)\)\s*$")
_RP_LINE = re.compile(r"^\s+(guard\[\d+\])\s+\S+:\s(.*)$|^\s+(value|corroborate)\[([^\]]+)\]:\s(.*)$")
#: The pool's server-name question (a namespace with several pools), printed
#: once before any rule. Its label is the rule pack's own (`servers.pods`).
_RP_SERVERS = re.compile(r"^\s+servers\[([^\]]+)\]:\s(.*)$")
_NUMBERED = re.compile(r"^\[\s*(\d+)\] ?(.*)$")
#: The line a dry run prints when it has nothing to ask, and why (issue 415).
#: A parser takes an empty list only with it: without a reason, an empty
#: list may be a tool that broke or changed its print format.
_NOTHING = re.compile(r"^# nothing to ask: (.+?)\s*$")


@dataclass
class RawQ:
    label: str
    query: str
    rule: Optional[str] = None       # rule pack only
    part: Optional[str] = None       # rule pack only: guard | value | corroborate
    pool: Optional[str] = None       # the pool whose dry run asked it


def nothing_to_ask(text: str) -> Optional[str]:
    """The reason a dry run gave for asking nothing (`# nothing to ask:
    <reason>`), or None when it gave none."""
    for line in text.splitlines():
        m = _NOTHING.match(line)
        if m:
            return m.group(1)
    return None


def parse_rule_pack(text: str) -> list[RawQ]:
    """Parse `run_rules.py run --dry-run`. Labels are `<rule>/<part>`, and
    `servers.pods` for the pool's server-name question (shared namespace).
    No question is an error unless the dry run said why (`nothing_to_ask`)."""
    out: list[RawQ] = []
    rule = None
    for line in text.splitlines():
        m = _RP_HEADER.match(line)
        if m:
            rule = m.group(1)
            continue
        m = _RP_SERVERS.match(line)
        if m:
            # Not a rule's question: the GPU rules need its reply first.
            out.append(RawQ(m.group(1), m.group(2).strip(), part="servers"))
            continue
        m = _RP_LINE.match(line)
        if not m:
            continue
        if rule is None:
            raise ValueError(f"rule-pack dry run: query line before any rule: {line!r}")
        if m.group(1):
            part, name, query = "guard", m.group(1), m.group(2)
        else:
            part, name, query = m.group(3), f"{m.group(3)}[{m.group(4)}]", m.group(5)
        out.append(RawQ(f"{rule}/{name}", query.strip(), rule=rule, part=part))
    if not out and nothing_to_ask(text) is None:
        raise ValueError("rule-pack dry run printed no queries, and no reason")
    return out


def parse_rule_lookbacks(text: str) -> dict[str, str]:
    return {m.group(1): m.group(3) for m in map(_RP_HEADER.match, text.splitlines()) if m}


def parse_numbered(text: str) -> list[str]:
    """Parse `[  1] <query>` lines (peer group and headroom). A line that does
    not start a new entry continues the previous one (multi-line queries).
    No question is an error unless the dry run said why (`nothing_to_ask`)."""
    out: list[str] = []
    for line in text.splitlines():
        m = _NUMBERED.match(line)
        if m:
            if int(m.group(1)) != len(out) + 1:
                raise ValueError(f"dry run numbering jumps at {line!r}")
            out.append(m.group(2))
        elif out and line.strip() and not line.startswith("#"):
            out[-1] += "\n" + line
    if not out and nothing_to_ask(text) is None:
        raise ValueError("dry run printed no queries, and no reason")
    return out


def label_from_sidecar(printed: list[str], sidecar: list[dict[str, str]]) -> list[RawQ]:
    """Pair each printed query with the label the tool itself used for it.

    The side channel must list exactly the printed queries, in order; anything
    else means the wrapper no longer sees what the tool sends, so fail."""
    if len(printed) != len(sidecar) or any(
            normalize(p) != normalize(s["query"]) for p, s in zip(printed, sidecar)):
        raise ValueError(
            f"dry-run side channel disagrees with printed list "
            f"({len(sidecar)} vs {len(printed)} queries)")
    return [RawQ(s["label"] or f"q{i:03d}", s["query"]) for i, s in enumerate(sidecar, 1)]


def _outer_function(query: str) -> str:
    m = re.match(r"\s*\(?\s*([A-Za-z_:][A-Za-z0-9_:]*)", query)
    return m.group(1) if m else "expr"


def dedupe(raws: Iterable[RawQ]) -> list[RawQ]:
    """Drop repeated query texts (first label wins) and make labels unique
    within each pool."""
    kept: list[RawQ] = []
    seen_texts: set[str] = set()
    for r in raws:
        key = normalize(r.query)
        if key in seen_texts:
            continue
        seen_texts.add(key)
        kept.append(r)
    # A tool may reuse one name for several queries (headroom's guard sweep
    # names absent/count/increase all `G_<metric>`). Suffix the outer function,
    # then a counter, so labels stay unique and stable. Unique per POOL: two
    # pools ask the same questions with their own names, under the same
    # labels, and a question's key holds its text too. So a pool's labels are
    # what they would be with that pool alone, and declaring a second pool
    # never relabels the first one's questions.
    seen: dict[tuple[Optional[str], str], int] = {}
    for r in kept:
        seen[(r.pool, r.label)] = seen.get((r.pool, r.label), 0) + 1
    dup = {k for k, n in seen.items() if n > 1}
    used: set[tuple[Optional[str], str]] = set()
    for r in kept:
        if (r.pool, r.label) in dup:
            base = f"{r.label}.{_outer_function(r.query)}"
            lab, n = base, 1
            while (r.pool, lab) in used:
                n += 1
                lab = f"{base}#{n}"
            r.label = lab
        used.add((r.pool, r.label))
    return kept


# --------------------------------------------------------------------------- #
# Pools
# --------------------------------------------------------------------------- #

def load_pools(workspace: Optional[Path], detectors_dir: Path = DEFAULT_DETECTORS,
               cluster_path: Optional[Path] = None) -> list[dict[str, Any]]:
    """Each declared pool's id, namespace and EPP names, from `cluster_file`,
    then each provisional pool's (a day's temporary cluster.yaml only)."""
    path = Path(cluster_path) if cluster_path else cluster_file(workspace)
    doc = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    pools = []
    for p in doc.get("pools") or []:
        epps = [e["name"] for e in doc.get("epps") or [] if e.get("pool") == p["id"]]
        pools.append({"id": p["id"], "namespace": p.get("namespace"), "epps": epps})
    for p in doc.get("provisional_pools") or []:
        pools.append({"id": p["id"], "namespace": p.get("namespace"), "epps": []})
    if not pools:
        raise ValueError(f"{path} declares no pool")
    return pools


def pool_of(query: str, pools: list[dict[str, Any]]) -> str:
    """A question belongs to a pool if it is scoped to the pool's namespace or
    names one of its EPPs. Anything unscoped (today only the rule pack's
    `vector(1)` reachability check) is `_cluster`."""
    for p in pools:
        ns = p.get("namespace")
        if ns and re.search(r'namespace="' + re.escape(ns) + '"', query):
            return p["id"]
        if any(e and f'"{e}"' in query for e in p.get("epps", [])):
            return p["id"]
    return CLUSTER


# --------------------------------------------------------------------------- #
# Running the dry runs
# --------------------------------------------------------------------------- #

def dry_run_env(tmp: Path, base: Optional[dict[str, str]] = None) -> dict[str, str]:
    env = dict(os.environ if base is None else base)
    # Decision A4 is in: the tools no longer refuse vendor env vars, so the
    # dry runs get the caller's environment as is (minus the items below).
    for k in ("PROM_TOKEN", "PYTHONPATH", "PYTHONSTARTUP"):
        env.pop(k, None)
    env.update({
        "PROM_URL": "http://127.0.0.1:9",      # nothing listens on port 9
        "PROM_TOKEN_FILE": "/nonexistent",
        "PYTHONDONTWRITEBYTECODE": "1",
        "HOME": str(tmp / "home"),
        "XDG_STATE_HOME": str(tmp / "xdg-state"),
        "PEER_GROUP_STATE_DIR": str(tmp / "peer-state"),
        "HEADROOM_STATE": str(tmp / "headroom-state"),
    })
    return env


#: Runs the rule pack's own command line, `python -m detectors.rule_pack`,
#: with the checkout that holds the detectors folder first on the path.
_RULE_PACK_BOOT = r"""
import runpy, sys
root = sys.argv[1]
sys.argv = ["-m", *sys.argv[2:]]
sys.path.insert(0, root)
runpy.run_module("detectors.rule_pack", run_name="__main__", alter_sys=True)
"""


#: Wraps a tool's own entry point to note the label of each query it sends,
#: then runs the tool's real `run --dry-run` unchanged. Only observes.
_SIDECAR_BOOT = r"""
import json, sys
side, root, kind = sys.argv[1], sys.argv[2], sys.argv[3]
argv = sys.argv[4:]
sys.path.insert(0, root)
out = open(side, "w", encoding="utf-8")
def note(label, query):
    out.write(json.dumps({"label": label, "query": query}) + "\n")
    out.flush()
if kind == "peer_group":
    from detectors.peer_group import peer_group as tool
    _orig = tool.Analyzer.q
    def q(self, query, label=""):
        note(label, query)
        return _orig(self, query, label)
    tool.Analyzer.q = q
else:
    from detectors.headroom import promql
    _orig = promql.instant_query
    def instant_query(name, pql, window, at):
        note(name, pql)
        return _orig(name, pql, window, at)
    promql.instant_query = instant_query
    from detectors.headroom import headroom as tool
code = tool.main(argv)
out.close()
sys.exit(code or 0)
"""


def _run(cmd: list[str], cwd: Path, env: dict[str, str]) -> str:
    proc = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True,
                          text=True, timeout=DRY_RUN_TIMEOUT_S, check=False)
    if proc.returncode != 0:
        raise RuntimeError(
            f"dry run failed (exit {proc.returncode}): {' '.join(cmd[:4])} ...\n"
            f"{proc.stderr.strip()[-2000:]}")
    return proc.stdout


def _assert_no_state(tmp: Path) -> None:
    """A dry run must write nothing. Anything in the temp state dirs means it
    did; refuse to trust its list. (The empty database placeholder that
    headroom insists on before it reaches its dry-run branch is ours.)"""
    written = [p for p in tmp.rglob("*") if p.is_file()
               and p.name not in {HEADROOM_DB, "sidecar.jsonl"}
               and p.parent != tmp / "cluster"]
    db = tmp / "headroom-state" / HEADROOM_DB
    if db.exists() and db.stat().st_size:
        written.append(db)
    if written:
        raise RuntimeError(f"dry run wrote state: {[str(p) for p in written]}")


def cluster_file(workspace: Optional[Path]) -> Path:
    """The one cluster.yaml every dry run and every rendered value comes from:
    the workspace's own. There is no fallback, not even the tests' cluster:
    no workspace, or no cluster.yaml in it, is an error (pass the cluster
    file instead)."""
    if workspace is not None and (Path(workspace) / "cluster.yaml").is_file():
        return Path(workspace) / "cluster.yaml"
    raise FileNotFoundError(
        f"no cluster.yaml in the workspace ({workspace}): pass the workspace that holds "
        "it, or the cluster file")


def pool_scopes(cluster_path: Path, *, lookback: str = "1d",
                pool_ids: Optional[Iterable[str]] = None,
                traffic: Optional[Mapping[str, Any]] = None) -> list[Any]:
    """Each watched pool's variables (detectors.core.scope), in cluster.yaml
    order, then the day's provisional pools (only `pool_ids`, when given).
    The tools fill their templates from exactly these. `traffic`: {pool:
    block} of a pods-form day's check, so a pool's router variables, and
    (on a day scoped by the endpoint lists) its servers, are the ones its
    tools use that day."""
    from detectors.core import scope as core_scope
    cluster = core_scope.load_cluster(cluster_path)
    wanted = None if pool_ids is None else set(pool_ids)
    blocks = traffic or {}
    return [core_scope.pool_scope(cluster, pid, lookback=lookback, traffic=blocks.get(pid))
            for pid in cluster.watched_pool_ids() if wanted is None or pid in wanted]


# --------------------------------------------------------------------------- #
# The EPPs the tools really use that day (decisions C2, C4)
# --------------------------------------------------------------------------- #

#: Each pool's EPP questions follow the shared traffic check, as the tools'
#: real runs do (core.scope.pool_scope(traffic=block)). A dry run cannot ask
#: it, so it fills $EPP_SELECTOR from cluster.yaml's active EPPs. When the
#: day's own saved replies to the shared traffic questions say otherwise
#: (adapted: another EPP took the traffic; mixed: a split), the dry runs get
#: a cluster.yaml whose active EPPs are the ones in use, so the list asks
#: exactly the texts the tools will ask. On a legacy-form day, a namespace
#: that also holds an undeclared pool gets a stand-in pool there, so the
#: list scopes the pool's vLLM and GPU questions by its server label, as the
#: tools then do. On a pods-form day the dry runs get the day's check
#: itself; there, on a day scoped by the endpoint lists, an undeclared
#: InferencePool with traffic is watched as a provisional pool instead
#: (issue 177 step 2: its own questions, scoped by its endpoint list).
STAND_IN_POOL = "undeclared-pool-{n}"


def day_traffic(day: date, workspace: Optional[Path], cluster: Any, *,
                notes: Optional[list[str]] = None) -> Optional[dict[str, Any]]:
    """core.traffic.check_traffic from the day's own saved replies to the
    shared traffic questions (asked first by the daily run), or None when
    the day has no saved traffic reply.

    The day is checked in the form it recorded, as the tools check it
    (core.traffic.recorded_form): legacy when it holds the old traffic
    question's reply, else pods when it holds the per-pod one, with the
    day's frozen carry (ascender.recorder.traffic_carry). A carry file
    that cannot be used is not used, as the runner and the tools do with
    the same file: the day is checked with no carry, only with the saved
    discovery its verdict run is given (none: no history at all), and
    `notes` (when given) gets the tools' words for it. A pods day whose
    carry says so (`scope_by_endpoints`) is checked with its endpoint
    lists too (issue 177 step 2), as the tools check it."""
    if workspace is None:
        return None
    path = Path(workspace) / "snapshots" / day.isoformat() / "replies" / "replies.jsonl"
    if not path.is_file():
        return None
    from detectors.core import replies as core_replies
    from detectors.core import traffic as core_traffic
    moment = moment_for(day)
    texts = {normalize(core_traffic.TRAFFIC_QUERY): "traffic",
             normalize(core_traffic.POD_TRAFFIC_QUERY): "traffic_by_pod",
             normalize(core_traffic.EPP_POOL_QUERY): "epp_pools",
             normalize(core_traffic.EPP_POOL_FALLBACK_QUERY): "epp_pools_fallback",
             normalize(core_traffic.ENDPOINTS_QUERY): "endpoints"}
    found: dict[str, Any] = {}
    for r in core_replies.read_replies(path):
        key = texts.get(normalize(r.question.query))
        if key is None or r.question.kind != "instant" or r.question.time != moment:
            continue
        if key not in found or r.ok or not found[key].ok:
            found[key] = r
    if "traffic" in found:
        return core_traffic.check_traffic(
            cluster, found["traffic"], [found.get("epp_pools"), found.get("epp_pools_fallback")])
    if "traffic_by_pod" not in found:
        return None
    from ascender.recorder import traffic_carry
    carry, bad = traffic_carry.stored_carry(Path(workspace), day.isoformat())
    previous = None
    if bad is not None:
        # The runner and the tools then fall back on the --traffic-previous
        # they are given (core.traffic._check_pods): the same here.
        previous = traffic_carry.verdict_previous(Path(workspace), day.isoformat())
        if notes is not None:
            notes.append(bad)
    elif carry is None:
        carry = traffic_carry.build_carry(Path(workspace), day.isoformat())
    return core_traffic.check_traffic(
        cluster, found["traffic_by_pod"], [found.get("epp_pools"), found.get("epp_pools_fallback")],
        previous=previous, form="pods", carry=carry, endpoints=found.get("endpoints"))


def _pods_notes(cluster: Any, result: dict[str, Any]
                ) -> tuple[dict[str, Any], dict[str, str]]:
    """(the result the pods day's dry runs get, a note per pool). A pool
    whose EPP rules stopped is left out of it: its dry runs ask
    cluster.yaml's active routers, so its router metrics stay in the list."""
    notes: dict[str, str] = {}
    pools: dict[str, Any] = {}
    for pid in cluster.pool_ids():
        block = result["pools"][pid]
        declared_active = sorted(e.name for e in cluster.active_epps(pid))
        if block["epp_rules_stopped"]:
            notes[pid] = (f"{block['status']}: EPP rules stopped; cluster.yaml's active EPPs "
                          f"{', '.join(declared_active) or 'none'} are asked")
            continue
        pools[pid] = block
        notes[pid] = f"{block['status']}: {', '.join(block['epps'])}"
        if block.get("provisional"):
            notes[pid] += " (provisional)"
        for ip in block.get("other_inference_pools") or []:
            notes[pid] += f"; namespace also holds undeclared InferencePool {ip}"
        notes[pid] += _servers_note(block)
    return dict(result, pools=pools), notes


def _servers_note(block: Mapping[str, Any]) -> str:
    """How a pods day's list scopes a pool's servers, when the day has
    endpoint lists (issue 177 step 2); "" on any other day."""
    if block.get("servers_from") == "endpoint_lists":
        n = len(block.get("endpoint_servers") or [])
        return f"; servers from the endpoint lists ({n})"
    if block.get("servers_from") == "label":
        return f"; servers by label ({block.get('servers_why') or 'no usable endpoint list'})"
    return ""


def _cluster_doc_for_traffic(doc: dict[str, Any], cluster: Any, result: dict[str, Any]
                             ) -> tuple[dict[str, Any], dict[str, str]]:
    """(cluster.yaml doc for the dry runs, a note per pool)."""
    import copy
    out = copy.deepcopy(doc)
    out.pop("prometheus", None)
    out.setdefault("epps", [])
    notes: dict[str, str] = {}
    taken = {p["id"] for p in out.get("pools") or []}
    for pid in cluster.pool_ids():
        block = result["pools"][pid]
        declared_active = sorted(e.name for e in cluster.active_epps(pid))
        if block["epp_rules_stopped"]:
            notes[pid] = (f"{block['status']}: EPP rules stopped; cluster.yaml's active EPPs "
                          f"{', '.join(declared_active) or 'none'} are asked")
            continue
        notes[pid] = f"{block['status']}: {', '.join(block['epps'])}"
        if sorted(block["epps"]) != declared_active:
            use = set(block["epps"])
            ns = cluster.pool(pid).namespace
            same_ns = {e["name"] for e in out["epps"]
                       if cluster.pool(e["pool"]).namespace == ns}
            for e in out["epps"]:
                if e.get("pool") == pid:
                    if e["name"] in use:
                        e["role"] = "active"
                    elif e.get("role") == "active":
                        e["role"] = "spare"
            for name in sorted(use - {e["name"] for e in out["epps"] if e.get("pool") == pid}):
                if name not in same_ns:
                    out["epps"].append({"name": name, "pool": pid, "role": "active", "since": None})
        match = block.get("epp_match")
        if match and len(match.get("values") or []) == 1:
            # An EPP with no app label, told apart by its job: the dry runs
            # scope its questions the way the tools' real runs will.
            for e in out["epps"]:
                if e.get("pool") == pid and e["name"] in set(block["epps"]):
                    e["match"] = {"label": match["label"], "value": match["values"][0]}
        for ip in block.get("other_inference_pools") or []:
            n = 1
            while STAND_IN_POOL.format(n=n) in taken:
                n += 1
            sid = STAND_IN_POOL.format(n=n)
            taken.add(sid)
            out["pools"].append({"id": sid, "namespace": cluster.pool(pid).namespace})
            notes[pid] += f"; namespace also holds undeclared InferencePool {ip}"
    return out, notes


def unfitted_pools(cluster_path: Path, pool_ids: Iterable[str]) -> dict[str, str]:
    """{pool: why} for each declared pool whose facts beside cluster.yaml
    are not all there (Phase 1 step 8): its rule fitting, its baselines or
    its cost model. Its dry runs would stop with that config error, so the
    list leaves the pool out and says why; the other pools are listed as
    usual. Nothing is borrowed from another pool.

    A cost model headroom cannot use (it does not load, is not a mapping,
    or a headroom setting is missing, empty or not a whole number above 0:
    `_unusable_settings`) is left out the same way, since headroom's dry
    run would stop on it. Unlike a fact not there yet, that file is broken
    (`broken_facts`): the day stays due for the pool until it is fixed."""
    from detectors.core import facts as core_facts
    ws = Path(cluster_path).parent
    out: dict[str, str] = {}
    for pid in pool_ids:
        try:
            core_facts.load_fitting(ws, pid)
            core_facts.load_baselines(ws, pid)
            path = core_facts.cost_model_path(ws, pid)
        except core_facts.FactsError as exc:
            out[pid] = str(exc)
            continue
        wrong = _unusable_settings(path)
        if wrong:
            out[pid] = wrong
    return out


def _unusable_settings(path: Path) -> Optional[str]:
    """Why headroom cannot run on the cost model at `path`, or None: it does
    not load, is not a mapping, or one of headroom's own settings is
    missing, empty or not a whole number above 0. The same check headroom
    makes (load_pool_cost_model, CostModel.setting)."""
    from detectors.headroom.config import (
        load_yaml_text, setting_problems, setting_problems_text,
    )
    try:
        doc = load_yaml_text(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, yaml.YAMLError) as exc:
        return f"{path} does not load ({type(exc).__name__}); fix it by hand"
    if not isinstance(doc, Mapping):
        return f"{path} is not a mapping; fix it by hand"
    wrong = setting_problems(doc)
    if not wrong:
        return None
    return (f"{path} has {len(wrong)} headroom setting(s) headroom cannot use: "
            f"{setting_problems_text(wrong)}; give each, a whole number above 0, in "
            "that file")


def broken_facts(workspace: Path, pool_ids: Iterable[str]) -> dict[str, str]:
    """{pool: why} for each pool with a facts file that is there but does
    not load: rules/fitted.yaml (as a whole, or the pool's own entry), its
    baselines file, or its cost model, when headroom cannot use it
    (`_unusable_settings`). A fact that is simply not there yet (no file,
    or no entry for the pool) is not broken: that is a pool still
    onboarding."""
    from detectors.core import facts as core_facts
    ws = Path(workspace)
    out: dict[str, str] = {}
    fitted = core_facts.fitted_path(ws)
    whole: Optional[str] = None
    doc: Any = None
    if fitted.is_file():
        try:
            doc = yaml.safe_load(fitted.read_text(encoding="utf-8"))
        except (OSError, ValueError, yaml.YAMLError) as exc:
            whole = f"{fitted} does not load ({type(exc).__name__})"
        else:   # an empty file, or `pools:` with none under it: no pool fitted yet
            pools = doc.get("pools") if isinstance(doc, Mapping) else None
            if doc is not None and (not isinstance(doc, Mapping)
                                    or doc.get("schema") != core_facts.FITTED_SCHEMA
                                    or not isinstance(pools, (Mapping, type(None)))):
                whole = f"{fitted} is not a fitted.yaml of schema {core_facts.FITTED_SCHEMA!r}"
    for pid in pool_ids:
        if whole:
            out[pid] = whole
            continue
        try:
            if isinstance(doc, Mapping) and pid in (doc.get("pools") or {}):
                core_facts.fitting_from_dict(doc, pid, source=str(fitted))
            if core_facts.baselines_path(ws, pid).is_file():
                core_facts.load_baselines(ws, pid)
        except core_facts.FactsError as exc:
            out[pid] = str(exc)
            continue
        cost = Path(ws) / core_facts.COST_MODELS_DIR / f"{pid}.yaml"
        wrong = _unusable_settings(cost) if cost.is_file() else None
        if wrong:
            out[pid] = wrong
    return out


@contextmanager
def cluster_for_day(day: date, workspace: Optional[Path],
                    detectors_dir: Path = DEFAULT_DETECTORS, *,
                    base_cluster: Optional[Path] = None
                    ) -> Iterator[tuple[Path, dict[str, Any]]]:
    """(cluster.yaml the day's dry runs use, info). info: "cluster" (the
    real one), "pool_ids" (its declared pools that can be listed),
    "unlisted" ({pool: why} for a declared pool whose facts are missing,
    or there but broken, see `unfitted_pools`), "traffic" ({pool: note} or {"_cluster": why
    not}; on a pods day whose carry file cannot be used, "_cluster" says so). The real cluster.yaml unless the day's saved
    traffic replies say the tools will use other EPPs (see above); then a
    temporary copy with those EPPs active, alive inside the `with`.
    `base_cluster`: another cluster.yaml instead of the workspace's (with
    the pools' facts beside it), such as the one a day was listed with
    (ascender.recorder.leftout); the day's traffic is still the workspace's."""
    from detectors.core import scope as core_scope
    base = Path(base_cluster) if base_cluster else cluster_file(workspace)
    cluster = core_scope.load_cluster(base)
    unlisted = unfitted_pools(base, cluster.pool_ids())
    info: dict[str, Any] = {"cluster": str(base), "unlisted": unlisted,
                            "pool_ids": [p for p in cluster.pool_ids() if p not in unlisted]}
    carry_notes: list[str] = []
    result = day_traffic(day, workspace, cluster, notes=carry_notes)
    if result is None:
        info["traffic"] = {CLUSTER: "no saved traffic reply for this day; cluster.yaml's "
                                    "active EPPs"}
        yield base, info
        return
    if result.get("form") == "pods":
        # A pods-form day: the dry runs get the day's check itself
        # (--traffic-result) and fill each pool's router variables from its
        # block, as the snapshot runs do. cluster.yaml is the real one.
        given, notes = _pods_notes(cluster, result)
        if carry_notes:
            notes[CLUSTER] = "; ".join(carry_notes)
        info["traffic"] = notes
        info["traffic_blocks"] = dict(given["pools"])
        prov = dict(result.get("provisional_pools") or {})
        info["unwatched"] = {f"{r['namespace']}/{r['name']}": r["unwatched_why"]
                             for r in (result.get("cluster") or {}).get("inference_pools") or []
                             if r.get("unwatched_why")}
        with tempfile.TemporaryDirectory(prefix="ascender-traffic-") as t:
            path = Path(t) / "traffic-result.json"
            path.write_text(json.dumps(given, indent=2, sort_keys=True) + "\n",
                            encoding="utf-8")
            info["traffic_result"] = str(path)
            if not prov:
                yield base, info
                return
            # Provisional pools (issue 177 step 2): the dry runs get a
            # temporary cluster.yaml that lists them, with generic rules and
            # empty baselines beside it (ascender.provisional). The day's
            # config-used keeps the real cluster.yaml.
            from ascender import provisional
            eff = provisional.effective_dir(base, result, Path(t) / "provisional")
            info["traffic_blocks"].update(prov)
            info["pool_ids"] = list(info["pool_ids"]) + sorted(prov)
            info["provisional"] = {
                pid: (f"provisional pool: InferencePool {b.get('inference_pool')} in "
                      f"{b.get('namespace')}, watched since {b.get('since')}; "
                      f"{', '.join(b.get('epps') or []) or 'no router'}; servers from its "
                      f"endpoint list ({len(b.get('endpoint_servers') or [])}); generic "
                      "rules, no headroom (no cost model)")
                for pid, b in sorted(prov.items())}
            yield eff, info
        return
    doc = yaml.safe_load(Path(base).read_text(encoding="utf-8")) or {}
    eff, notes = _cluster_doc_for_traffic(doc, cluster, result)
    info["traffic"] = notes
    plain = {k: v for k, v in doc.items() if k != "prometheus"}
    if eff == plain:
        yield base, info
        return
    try:
        core_scope.cluster_from_dict(eff, source="traffic")
    except core_scope.ScopeError as exc:
        info["traffic"] = {**notes, CLUSTER: f"could not follow the traffic ({exc}); "
                                             "cluster.yaml's active EPPs"}
        yield base, info
        return
    with tempfile.TemporaryDirectory(prefix="ascender-cluster-") as t:
        path = Path(t) / "cluster.yaml"
        path.write_text(yaml.safe_dump(eff, sort_keys=False), encoding="utf-8")
        # The tools read each pool's facts beside cluster.yaml (Phase 1
        # step 8): the copy gets the same ones.
        from detectors.core import facts as core_facts
        core_facts.copy_facts(Path(base).parent, Path(t))
        yield path, info


def _renumber(stdouts: list[str]) -> str:
    """One `[  i] <query>` list from several dry runs (one per pool). A run
    that does not parse adds nothing here: `_build_from` parses each run
    again and leaves its pool out with the error."""
    def parsed(text: str) -> list[str]:
        try:
            return parse_numbered(text)
        except ValueError:
            return []
    queries = [q for text in stdouts for q in parsed(text)]
    return "".join(f"[{i:3d}] {q}\n" for i, q in enumerate(queries, 1))


def run_dry_runs(detectors_dir: Path, moment: str,
                 workspace: Optional[Path] = None, *, cluster_path: Optional[Path] = None,
                 pool_ids: Optional[Iterable[str]] = None,
                 traffic_result: Optional[str] = None) -> dict[str, dict[str, Any]]:
    """Run every detector's dry run once per declared pool, each with
    --cluster (`cluster_file`) and --pool. `traffic_result`: a pods-form
    day's check (`cluster_for_day`), passed to each as --traffic-result.

    Returns per tool: "runs" (one {"pool", "stdout", "sidecar"} per pool, in
    cluster.yaml order), the joined "stdout" (and "sidecar"), and "cluster",
    the cluster.yaml used. dedupe() later drops a text two pools both ask.
    A provisional pool (issue 177 step 2, ascender.provisional) has no
    headroom run: it has no cost model.

    Each dry run imports the tools as `detectors.<tool>` from the checkout
    that holds `detectors_dir` (its parent goes first on the import path),
    so that folder must be named `detectors`."""
    py = sys.executable
    detectors_dir = Path(detectors_dir).resolve()
    if detectors_dir.name != "detectors":
        raise ValueError(f"{detectors_dir}: the detectors folder must be named detectors/, "
                         "since the tools are imported as detectors.<tool>")
    cluster = Path(cluster_path) if cluster_path else cluster_file(workspace)
    pool_ids = [sc.pool_id for sc in pool_scopes(cluster, pool_ids=pool_ids)]
    from detectors.core import scope as core_scope
    loaded = core_scope.load_cluster(cluster)
    skip = {pid: {"headroom"} for pid in pool_ids if loaded.is_provisional(pid)}
    out: dict[str, dict[str, Any]] = {t: {"runs": [], "cluster": str(cluster)} for t in TOOLS}
    with tempfile.TemporaryDirectory(prefix="ascender-dry-") as t:
        tmp = Path(t)
        for d in ("home", "xdg-state", "peer-state", "headroom-state", "rp-state", "rp-reports"):
            (tmp / d).mkdir()
        # headroom checks that its database file exists before it reaches
        # the dry-run branch; it never opens it there. An empty placeholder.
        (tmp / "headroom-state" / HEADROOM_DB).touch()
        env = dry_run_env(tmp)
        where = ["--cluster", str(cluster)]
        if traffic_result is not None:
            where += ["--traffic-result", str(traffic_result)]
        rp = detectors_dir / TOOL_DIRS["rule_pack"]
        # the workspace's approved cluster rules ask their questions too (Q9)
        from detectors.core import facts as core_facts
        approved = core_facts.approved_rules_dir(Path(cluster).parent)
        extra = ["--extra-rules-dir", str(approved)] if approved else []
        # One pool's dry runs failing never stops another pool's list: that
        # pool is left out of the day's list and says why (`failed`). Only
        # when every pool fails does the list fail, as with one pool.
        failed: dict[str, str] = {}
        first_error: Optional[BaseException] = None
        runs: dict[str, dict[str, Any]] = {}
        for pool_id in pool_ids:
            try:
                stdout = _run(
                    [py, "-I", "-B", "-c", _RULE_PACK_BOOT, str(detectors_dir.parent),
                     "run", "--dry-run",
                     "--at", moment, "--no-state", *where, "--pool", pool_id,
                     "--state", str(tmp / "rp-state"), "--reports-dir", str(tmp / "rp-reports"),
                     *extra],
                    rp, env)
            except RuntimeError as exc:
                failed[pool_id] = f"rule_pack: {exc}"
                first_error = first_error or exc
                continue
            runs[pool_id] = {"rule_pack": {"pool": pool_id, "stdout": stdout}}
        for pool_id in pool_ids:
            if pool_id in failed:
                continue
            for tool, tooldir, argv in (
                    ("peer_group", detectors_dir / TOOL_DIRS["peer_group"],
                     ["run", "--dry-run", "--at", str(_epoch(moment)),
                      "--state", str(tmp / "peer-state"), *where, "--pool", pool_id]),
                    ("headroom", detectors_dir / TOOL_DIRS["headroom"],
                     ["--state", str(tmp / "headroom-state"), "run", "--dry-run",
                      "--at", moment, *where, "--pool", pool_id])):
                if tool in skip.get(pool_id, ()):
                    continue
                side = tmp / "sidecar.jsonl"
                try:
                    stdout = _run([py, "-I", "-B", "-c", _SIDECAR_BOOT, str(side),
                                   str(detectors_dir.parent), tool, *argv], tooldir, env)
                except RuntimeError as exc:
                    failed[pool_id] = f"{tool}: {exc}"
                    first_error = first_error or exc
                    if side.exists():
                        side.unlink()
                    break
                sidecar = [json.loads(l) for l in side.read_text(encoding="utf-8").splitlines()
                           if l]
                side.unlink()
                runs[pool_id][tool] = {"pool": pool_id, "stdout": stdout, "sidecar": sidecar}
        if first_error is not None and len(failed) == len(pool_ids):
            raise first_error
        for pool_id in pool_ids:
            if pool_id in failed:
                continue
            for tool in TOOLS:
                if tool in runs[pool_id]:
                    out[tool]["runs"].append(runs[pool_id][tool])
        _assert_no_state(tmp)
    out["rule_pack"]["stdout"] = "".join(r["stdout"] for r in out["rule_pack"]["runs"])
    for tool in ("peer_group", "headroom"):
        runs = out[tool]["runs"]
        out[tool]["stdout"] = (runs[0]["stdout"] if len(runs) == 1
                               else _renumber([r["stdout"] for r in runs]))
        out[tool]["sidecar"] = [s for r in runs for s in r["sidecar"]]
    out["failed"] = failed
    return out


# --------------------------------------------------------------------------- #
# Things the dry runs do not print
# --------------------------------------------------------------------------- #

def _module_constant(path: Path, name: str) -> Any:
    """Read one literal constant from a source file without running it."""
    tree = ast.parse(path.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
                isinstance(t, ast.Name) and t.id == name for t in node.targets):
            return ast.literal_eval(node.value)
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) \
                and node.target.id == name and node.value is not None:
            return ast.literal_eval(node.value)
    raise KeyError(f"{name} not found in {path}")


def _rule_pack_downgrade(detectors_dir: Path, lookbacks: dict[str, str],
                         cluster_path: Path,
                         pools: Optional[Iterable[str]] = None,
                         traffic: Optional[Mapping[str, Any]] = None) -> list[RawQ]:
    """The saturation question `apply_downgrade` sends for a warn/crit
    imbalance rule. The dry run does not print it.

    Since Phase 1 step 5 the text is a template. It is filled for each pool
    (`pools`, default every declared pool) through detectors.core.scope,
    with $LOOKBACK set to the rule's lookback, exactly as the rule pack
    fills it. A pool that cannot fill it (an EPP variable with no value)
    does not ask it, as the rule pack does not. Nothing is ever recorded
    with a `$VARIABLE` left in it.

    `traffic`: {pool: block} of a pods-form day (cluster_for_day's
    "traffic_blocks"). Each pool's router variables then come from its
    block, as the rule pack's snapshot run fills them, never from
    cluster.yaml."""
    from detectors.core import scope as core_scope
    rp = Path(detectors_dir) / TOOL_DIRS["rule_pack"]
    default = _module_constant(rp / "run_rules.py", "DEFAULT_SATURATION_QUERY")
    scopes = pool_scopes(cluster_path, traffic=traffic)
    if pools is not None:
        wanted = set(pools)
        scopes = [sc for sc in scopes if sc.pool_id in wanted]
    out = []
    for f in sorted((rp / "rules").glob("*.y*ml")):
        for raw in yaml.safe_load(f.read_text(encoding="utf-8")) or []:
            if not isinstance(raw, dict) or raw.get("severity_if_saturated_below") != "downgrade":
                continue
            rid = raw["id"]
            template = raw.get("saturation_query") or default
            lookback = lookbacks.get(rid) or raw.get("lookback") or "1d"
            for sc in scopes:
                try:
                    text = core_scope.substitute(template, {**sc.mapping(), "LOOKBACK": lookback})
                except core_scope.VariableUnavailable:
                    continue
                left = core_scope.variables_in(text)
                if left:  # cannot happen (substitute fills every name); never record one
                    raise ValueError(f"{rid}: saturation question still has ${left[0]}")
                out.append(RawQ(f"{rid}/downgrade_saturation", normalize(text),
                                rule=rid, part="downgrade", pool=sc.pool_id))
    return out


# --------------------------------------------------------------------------- #
# build_questions
# --------------------------------------------------------------------------- #

@dataclass
class Built:
    questions: list[Question]
    traffic: Optional[dict[str, str]] = None   # pool -> which EPPs the list asked, and why
    unlisted: dict[str, str] = field(default_factory=dict)  # pool -> why it is not listed
    #: The unlisted pools whose questions were never asked although they
    #: should be: a facts file there but broken (`broken_facts`), or a dry
    #: run that failed. The day stays due for each until it is fixed
    #: (`pools_left_out`). A pool still onboarding is never one of them.
    broken: dict[str, str] = field(default_factory=dict)
    #: pool -> {tool: why}: a listed pool for which a tool asked nothing,
    #: and the reason it printed (`nothing_to_ask`). Not a quiet day.
    asked_nothing: dict[str, dict[str, str]] = field(default_factory=dict)


def _runs(dry_tool: dict[str, Any]) -> list[dict[str, Any]]:
    """A tool's per-pool dry runs; canned output with only "stdout" is one
    run for no particular pool. An empty "runs" is no run at all (headroom
    on a day whose only listed pool is provisional), not canned output."""
    if "runs" in dry_tool:
        return dry_tool["runs"]
    return [{"pool": None, "stdout": dry_tool["stdout"], "sidecar": dry_tool.get("sidecar")}]


def shared_questions(moment: str) -> list[Question]:
    """The cluster-wide traffic questions every detector shares
    (detectors/core/traffic/questions.py). The recorder asks each once a day as one of
    its own extras (record.py `extra_questions`); a detector asking the same
    text is answered by that one reply."""
    from detectors.core.traffic import traffic_questions
    return traffic_questions(moment)


def _build(day: date, detectors_dir: Path, workspace: Optional[Path],
           dry: Optional[dict[str, dict[str, Any]]] = None, *,
           base_cluster: Optional[Path] = None,
           pool_ids: Optional[Iterable[str]] = None) -> Built:
    """The day's list. `base_cluster`: see `cluster_for_day`. `pool_ids`:
    only these declared pools' dry runs (the others are not listed, and
    not counted as unlisted)."""
    detectors_dir = Path(detectors_dir)
    if dry is not None:            # canned dry-run output (tests)
        cluster = Path(dry["rule_pack"].get("cluster") or base_cluster
                       or cluster_file(workspace))
        return _build_from(day, detectors_dir, workspace, dry, cluster, None)
    with cluster_for_day(day, workspace, detectors_dir,
                         base_cluster=base_cluster) as (cluster, info):
        if pool_ids is not None:
            wanted = set(pool_ids)
            info = dict(info, pool_ids=[p for p in info["pool_ids"] if p in wanted],
                        unlisted={p: w for p, w in info["unlisted"].items() if p in wanted})
        # A facts file that is there but does not load (a hand edit gone
        # wrong) is not a new pool: the day stays due until the file is
        # fixed, and the pool's detector questions are asked then. With no
        # other pool to list, stop, so the day takes the fallback; else the
        # others are listed and the pool is noted (write_snapshot).
        broken = broken_facts(Path(info["cluster"]).parent, info["unlisted"])
        if not info["pool_ids"]:
            if broken or not info["unlisted"]:
                raise RuntimeError("no declared pool can be listed: " + "; ".join(
                    f"{pid}: {broken.get(pid, why)}" for pid, why in info["unlisted"].items()))
            # Every pool is onboarding (ascender.pool_state), as on a new
            # workspace before any fit: a fact is not there yet, none is
            # broken. No detector asks anything, so the list is empty and
            # each pool says why. The day is still recorded: the shared
            # questions, the EPP build info and the raw data the recorder
            # asks itself, which `ascender rules onboard` fits a pool from.
            return Built(questions=[], traffic=info["traffic"],
                         unlisted=dict(info["unlisted"]))
        dry = run_dry_runs(detectors_dir, moment_for(day), workspace, cluster_path=cluster,
                           pool_ids=info["pool_ids"], traffic_result=info.get("traffic_result"))
        failed = dict(dry.pop("failed", None) or {})
        ids = [p for p in info["pool_ids"] if p not in failed]
        built = _build_from(day, detectors_dir, workspace, dry, cluster, ids,
                            traffic=info.get("traffic_blocks"))
        built.traffic = info["traffic"]
        failed = {p: f"its dry run failed ({why})" for p, why in failed.items()}
        # `built.broken` here: a pool whose dry-run output did not parse.
        built.unlisted = {**info["unlisted"], **built.broken, **failed}
        # A failed dry run asked nothing for the pool, though it should have:
        # the day stays due for it, as for a broken facts file.
        built.broken = {**broken, **built.broken, **failed}
        return built


def _build_from(day: date, detectors_dir: Path, workspace: Optional[Path],
                dry: dict[str, dict[str, Any]], cluster: Path,
                pool_ids: Optional[list[str]], *,
                traffic: Optional[Mapping[str, Any]] = None) -> Built:
    moment = moment_for(day)
    pools = load_pools(workspace, detectors_dir, cluster)
    if pool_ids is not None:                     # no stand-in pool ever owns a question
        pools = [p for p in pools if p["id"] in pool_ids]

    # Each pool's output is parsed on its own, as its dry runs ran: output
    # that does not parse leaves only that pool out (`broken`, so the day
    # stays due for it), with the tool's name. Only when every pool's fails
    # does the list fail. Canned output for no pool fails as it is.
    per_pool: dict[Optional[str], dict[str, list[RawQ]]] = {}
    unparsed: dict[str, str] = {}
    first_error: Optional[ValueError] = None
    asked_nothing: dict[str, dict[str, str]] = {}

    def parse(tool: str, run: dict[str, Any]) -> list[RawQ]:
        if tool == "rule_pack":
            raws = parse_rule_pack(run["stdout"])
            raws += _rule_pack_downgrade(
                detectors_dir, parse_rule_lookbacks(run["stdout"]), cluster,
                pools=None if run["pool"] is None else [run["pool"]], traffic=traffic)
        else:
            raws = label_from_sidecar(parse_numbered(run["stdout"]), run["sidecar"])
        for r in raws:
            r.pool = r.pool or run["pool"]
        return raws

    for tool in TOOLS:
        for run in _runs(dry[tool]):
            pid = run["pool"]
            if pid in unparsed:
                continue
            try:
                raws = parse(tool, run)
            except ValueError as exc:
                if pid is None:
                    raise
                unparsed[pid] = f"its {tool} question list did not parse ({exc})"
                first_error = first_error or exc
                per_pool.pop(pid, None)
                asked_nothing.pop(pid, None)
                continue
            # The tool prints the line only when it printed no question.
            why = nothing_to_ask(run["stdout"])
            if why is not None and pid is not None:
                asked_nothing.setdefault(pid, {})[tool] = why
            per_pool.setdefault(pid, {t: [] for t in TOOLS})[tool] += raws
    if first_error is not None and not per_pool:
        raise first_error
    per_tool: dict[str, list[RawQ]] = {t: [] for t in TOOLS}
    for raws_by_tool in per_pool.values():
        for tool in TOOLS:
            per_tool[tool] += raws_by_tool[tool]
    # The shared traffic questions are recorded once, under the recorder's
    # extras, never again under a tool (deduped by text across all tools).
    shared = {normalize(q.query) for q in shared_questions(moment)}
    from detectors.core import traffic as core_traffic
    shared |= {normalize(q) for q in core_traffic.all_traffic_texts()}
    built = Built(questions=[], broken=unparsed, unlisted=dict(unparsed),
                  asked_nothing=asked_nothing)
    for tool in TOOLS:
        raws = [r for r in per_tool[tool] if normalize(r.query) not in shared]
        for r in dedupe(raws):
            # Text that names no pool's namespace or EPP (`vector(1)`) is
            # cluster-wide. Otherwise the pool whose dry run asked it (the
            # first, when two pools in one namespace ask the same text).
            named = pool_of(r.query, pools)
            pool = CLUSTER if named == CLUSTER else (r.pool or named)
            built.questions.append(Question(
                tool=tool, label=r.label, query=r.query, kind="instant",
                time=moment, pool=pool))
    return built


def build_questions(day: date, detectors_dir: Path, workspace: Path) -> list[Question]:
    """Every question the three detectors would send for `day`'s moment.

    All three tools only send instant queries (GET /api/v1/query with
    time=<moment>), so every Question is `kind="instant"`. Rule-pack query
    text is as its dry run prints it, which collapses whitespace; PromQL
    ignores whitespace, so the reply is the same."""
    return _build(day, Path(detectors_dir), Path(workspace) if workspace else None).questions


# --------------------------------------------------------------------------- #
# Files and variables
# --------------------------------------------------------------------------- #

def config_files(detectors_dir: Path, workspace: Optional[Path] = None) -> list[Path]:
    """Every file the question text comes from. For headroom the PromQL lives
    in Python, so its query-building modules are included. Since Phase 1
    step 5 the names come from cluster.yaml (`cluster_file`) rendered by
    detectors/core/scope.py, and the shared traffic questions from
    the package detectors/core/traffic/ (every module of it); all three
    are included."""
    d = Path(detectors_dir)
    rp, pg, hl = (d / TOOL_DIRS[t] for t in TOOLS)
    traffic = d / "core" / "traffic"
    from detectors.core import facts as core_facts
    cluster = cluster_file(workspace)
    files = [
        *sorted((rp / "rules").glob("*.y*ml")),
        rp / "config" / "prometheus.yaml",
        rp / "run_rules.py",
        pg / "config" / "metrics.yaml",
        pg / "config" / "peer_group.toml",
        pg / "peer_group.py",
        hl / "metrics_manifest.yaml",
        hl / "promql.py",
        hl / "guards.py",
        hl / "headroom.py",
        *sorted((hl / "opportunities").glob("*.py")),
        d / "core" / "scope.py",
        *(sorted(traffic.glob("*.py")) or [traffic / "__init__.py"]),
        cluster,
        # Each pool's facts beside cluster.yaml (Phase 1 step 8): the rule
        # fitting, the baselines and the cost models.
        *core_facts.fact_files(cluster.parent),
    ]
    missing = [str(p) for p in files if not p.is_file()]
    if missing:
        raise FileNotFoundError(f"config files missing: {missing}")
    return files


def cluster_names_text(path: Path) -> str:
    """cluster.yaml as saved in a snapshot: everything the question texts
    come from (cluster_id, pools, EPPs), without the `prometheus` and
    `kubernetes` blocks. The URLs, token-file path and kubeconfig context
    say nothing about the questions and stay out of the snapshot."""
    doc = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
    doc = {k: v for k, v in doc.items() if k not in ("prometheus", "kubernetes")}
    return yaml.safe_dump(doc, sort_keys=False, allow_unicode=True)


def _tool_of(path: Path, detectors_dir: Path) -> tuple[str, Path]:
    """(folder under config-used/, path inside it) for one config file.
    cluster.yaml goes to `config-used/cluster/cluster.yaml` wherever it came
    from, and the pools' facts beside it (rules/fitted.yaml, baselines/,
    cost-models/) to `config-used/cluster/<same path>`; detectors/core files
    to `config-used/core/`."""
    from detectors.core import facts as core_facts
    path = Path(path).resolve()
    try:
        rel = path.relative_to(Path(detectors_dir).resolve())
    except ValueError:
        rel = None
    if rel is None:
        if path.name == "cluster.yaml":      # the workspace's cluster.yaml
            return "cluster", Path("cluster.yaml")
        for parent in path.parents:          # the workspace: the folder of cluster.yaml
            if (parent / "cluster.yaml").is_file() and path in core_facts.fact_files(parent):
                return "cluster", path.relative_to(parent)
        raise ValueError(f"{path} is not inside a detector folder")
    if rel.parts[0] == "core":
        return "core", Path(*rel.parts[1:])
    for tool, dirname in TOOL_DIRS.items():
        if rel.parts[0] == dirname:
            return tool, Path(*rel.parts[1:])
    raise ValueError(f"{path} is not inside a detector folder")


def _scope_values(tool: str, cluster_path: Path, lookback: str,
                  pool_ids: Optional[Iterable[str]] = None,
                  traffic: Optional[Mapping[str, Any]] = None) -> dict[str, str]:
    """`<tool>.$NAME` (one pool) or `<tool>.<pool>.$NAME` (several) for every
    variable of every declared pool, rendered by detectors.core.scope with the
    tool's own $LOOKBACK. A variable a pool cannot fill says why."""
    scopes = pool_scopes(cluster_path, lookback=lookback, pool_ids=pool_ids, traffic=traffic)
    out: dict[str, str] = {}
    for sc in scopes:
        prefix = f"{tool}." if len(scopes) == 1 else f"{tool}.{sc.pool_id}."
        for name, value in sorted(sc.values.items()):
            out[f"{prefix}${name}"] = value
        for name, why in sorted(sc.unavailable.items()):
            out[f"{prefix}${name}"] = f"(not available: {why})"
    return out


def variables(day: date, detectors_dir: Path,
              workspace: Optional[Path] = None, *,
              left_out: Optional[Mapping[str, str]] = None) -> dict[str, str]:
    """The values filled into the query templates, for the manifest.

    Since Phase 1 step 5 every cluster name comes from cluster.yaml
    (`cluster_file`): each tool's variables are rendered through
    detectors.core.scope, per declared pool, with that tool's own $LOOKBACK
    (rule pack: the rules' lookbacks; peer group: its window; headroom: its
    cost model's lookback_hours). Tool settings are read from the tools'
    files (source constants are parsed, never run).

    With one pool, the keys the Phase 0 recorder wrote (`rule_pack.namespace`,
    `peer_group.{NS}`, `headroom.epp_scope`, ...) are kept, with the same
    rendered values, so manifests stay comparable day to day.

    `left_out`: {pool: why} the day's build also left out (a dry run that
    failed, `Built.unlisted`). Those pools are noted as unlisted, as the
    ones whose facts are missing are, and nothing of theirs is read."""
    d = Path(detectors_dir)
    with cluster_for_day(day, workspace, d) as (cluster, info):
        if left_out:
            out = {**info["unlisted"], **{p: w for p, w in left_out.items()
                                          if p not in info["unlisted"]}}
            info = dict(info, unlisted=out,
                        pool_ids=[p for p in info["pool_ids"] if p not in out])
        return _variables(day, d, Path(info["cluster"]), cluster, info)


def _variables(day: date, d: Path, real_cluster: Path, cluster: Path,
               info: dict[str, Any]) -> dict[str, str]:
    rp, pg, hl = (d / TOOL_DIRS[t] for t in TOOLS)
    ids = info["pool_ids"]
    moment = moment_for(day)
    v: dict[str, str] = {
        "moment": moment,
        "moment_epoch": str(_epoch(moment)),
        "window_id": f"W24-{day.strftime('%Y%m%d')}",
        "cluster_yaml": str(real_cluster),
    }
    # Which EPPs each pool's questions name, and why (the day's traffic).
    for pid, note in sorted((info.get("traffic") or {}).items()):
        v[f"traffic.{pid}"] = note
    # A declared pool left out of the list, and why (its facts are missing
    # or broken, or its dry run failed).
    for pid, why in sorted((info.get("unlisted") or {}).items()):
        v[f"unlisted.{pid}"] = why
    # Provisional pools (issue 177 step 2) and InferencePools with traffic
    # that are not watched, and why.
    prov = dict(info.get("provisional") or {})
    for pid, note in sorted(prov.items()):
        v[f"provisional.{pid}"] = note
    for name, why in sorted((info.get("unwatched") or {}).items()):
        v[f"unwatched.{name}"] = why

    # rule pack
    cfg = yaml.safe_load((rp / "config" / "prometheus.yaml").read_text(encoding="utf-8")) or {}
    default_lb = str(cfg.get("default_lookback", "1d"))
    v["rule_pack.default_lookback"] = default_lb
    lbs = set()
    for f in sorted((rp / "rules").glob("*.y*ml")):
        for raw in yaml.safe_load(f.read_text(encoding="utf-8")) or []:
            if isinstance(raw, dict):
                lbs.add(str(raw.get("lookback") or default_lb))
    # The served model of each pool, from cluster.yaml (Phase 1 step 8).
    from detectors.core import scope as core_scope
    real = core_scope.load_cluster(cluster)
    for pid in ids:
        key = "rule_pack.model" if len(ids) == 1 else f"rule_pack.{pid}.model"
        v[key] = ("(provisional pool)" if pid in prov else
                  real.pool(pid).model or "(not declared in cluster.yaml)")
    blocks = info.get("traffic_blocks")
    rpv = _scope_values("rule_pack", cluster, default_lb, ids, blocks)
    rpv = {k: val for k, val in rpv.items() if not k.endswith(".$LOOKBACK")}
    v.update(rpv)
    v["rule_pack.$LOOKBACK"] = ",".join(sorted(lbs))

    # peer group
    toml = tomllib.loads((pg / "config" / "peer_group.toml").read_text(encoding="utf-8"))
    win = int(toml.get("window", {}).get("window_seconds", 86400))
    from detectors.core import timing as core_timing
    pg_lb = core_timing.lookback_text(win)        # the peer group's own rule
    v.update(_scope_values("peer_group", cluster, pg_lb, ids, blocks))
    v["peer_group.{SHORT_WIN}"] = str(toml.get("window", {}).get("short_rate_window", "30m"))
    v["peer_group.window_seconds"] = str(win)
    v["peer_group.coverage_windows"] = str(toml.get("gate", {}).get("coverage_windows", 7))

    # headroom: each pool's own cost model, beside cluster.yaml (Phase 1 step 8)
    from detectors.core import facts as core_facts
    from detectors.headroom.config import CostModel
    from detectors.headroom.errors import ConfigError
    for pid in ids:
        if pid in prov:      # no cost model: headroom does not run on it
            continue
        cm = yaml.safe_load(core_facts.cost_model_path(Path(cluster).parent, pid)
                            .read_text(encoding="utf-8")) or {}
        try:
            # As headroom reads it: never a default (CostModel.setting).
            lookback = f"{CostModel(cm).setting('windows.lookback_hours')}h"
        except ConfigError as exc:   # left out of the list already; say so, never stop
            v[f"unlisted.{pid}"] = v.get(f"unlisted.{pid}") or f"cost model: {exc}"
            continue
        windows = cm.get("windows") or {}
        prefix = "headroom." if len(ids) == 1 else f"headroom.{pid}."
        for k in ("window_hours", "lookback_hours", "guard_window_days",
                  "absent_window_hours", "default_mode"):
            if k in windows:
                v[f"{prefix}windows.{k}"] = str(windows[k])
        for k, val in _scope_values("headroom", cluster, lookback, [pid], blocks).items():
            v[prefix + k[len("headroom."):]] = val

    # The Phase 0 keys, same values, when there is one pool.
    if "rule_pack.$NAMESPACE" in v:
        old = {
            "rule_pack.namespace": "rule_pack.$NAMESPACE",
            "rule_pack.epp_scope": "rule_pack.$EPP_ACTIVE",
            "peer_group.{NS}": "peer_group.$NAMESPACE_SELECTOR",
            "peer_group.{EPP}": "peer_group.$EPP_SELECTOR",
            "peer_group.{WIN}": "peer_group.$LOOKBACK",
            "headroom.epp_scope": "headroom.$EPP_SELECTOR",
            "headroom.namespace_scope": "headroom.$NAMESPACE_SELECTOR",
            "headroom.dcgm_scope": "headroom.$DCGM_SELECTOR",
        }
        for key, new in old.items():
            if new in v:
                v[key] = v[new]
    return v


# --------------------------------------------------------------------------- #
# `record list`
# --------------------------------------------------------------------------- #

def _atomic_write(path: Path, text: str) -> None:
    files.atomic_write_text(path, text)


#: The not_collected.json entry a reused (fallback) question list leaves.
LIST_NOT_BUILT = "question list"


#: The not_collected.json entry for a pool left out of the day's list
#: because a facts file of its is there but broken (Built.broken): this
#: prefix and the pool id. The pool is in `what` because the snapshot's
#: record keeps only `what` and `why` of the recorder's entries.
POOL_LEFT_OUT = "questions of pool "


def is_recorder_note(what: str) -> bool:
    """The recorder's own not_collected.json entries, which keep a day due
    (daily.day_complete): a reused list, a pool left out."""
    return what == LIST_NOT_BUILT or what.startswith(POOL_LEFT_OUT)


def _not_collected_path(snap: Path) -> Path:
    return snap / "not_collected.json"


def _entries(snap: Path) -> list[dict[str, Any]]:
    """not_collected.json's entries. A file that is not a list is an error
    naming it, never read as "nothing missing" (that would let the day
    count as complete) and never overwritten."""
    p = _not_collected_path(Path(snap))
    if not p.is_file():
        return []
    doc = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(doc, list):
        raise ValueError(f"{p} is not a list of entries; fix it by hand")
    return [e for e in doc if isinstance(e, Mapping)]


def pools_left_out(snap: Path) -> dict[str, str]:
    """{pool: why} for each pool the day's list left out because a facts
    file of its is broken or its dry run failed (`Built.broken`). The day
    stays due for each until it is fixed; then the next run builds the list
    with the pool and asks its questions."""
    out: dict[str, str] = {}
    for e in _entries(snap):
        what = str(e.get("what") or "")
        if what.startswith(POOL_LEFT_OUT):
            out[what[len(POOL_LEFT_OUT):]] = str(e.get("why") or "")
    return out


def _set_pool_notes(snap: Path, broken: Mapping[str, str]) -> None:
    """Put the left-out entry for each pool in `broken` in not_collected.json,
    and take away any other pool's, keeping every other entry."""
    entries = [e for e in _entries(snap)
               if not str(e.get("what") or "").startswith(POOL_LEFT_OUT)]
    for pid, why in sorted(broken.items()):
        entries.append({"what": f"{POOL_LEFT_OUT}{pid}",
                        "why": f"left out of the day's list: {why}. The day stays due "
                               "until it is fixed; then its questions are asked"})
    p = _not_collected_path(snap)
    if entries:
        _atomic_write(p, json.dumps(entries, indent=1, sort_keys=True) + "\n")
    elif p.is_file():
        p.unlink()


#: The day's {pool: {tool: why}} for each listed pool a tool asked nothing
#: for (`Built.asked_nothing`), kept beside the list so the verdict and the
#: map can say so: that pool's day is not a quiet one for that tool.
ASKED_NOTHING = "asked_nothing.json"


def pools_asked_nothing(snap: Path) -> dict[str, dict[str, str]]:
    """{pool: {tool: why}} the day's list saved (`write_snapshot`); {} when
    no tool asked nothing. A file that is not that shape is an error naming
    it, never read as "every tool asked something"."""
    p = Path(snap) / ASKED_NOTHING
    if not p.is_file():
        return {}
    doc = json.loads(p.read_text(encoding="utf-8"))
    if not (isinstance(doc, Mapping) and all(
            isinstance(t, Mapping) and all(isinstance(w, str) for w in t.values())
            for t in doc.values())):
        raise ValueError(f"{p} is not a {{pool: {{tool: why}}}} map; fix it by hand")
    return {str(pid): {str(t): w for t, w in tools.items()} for pid, tools in doc.items()}


def _set_asked_nothing(snap: Path, asked: Mapping[str, Mapping[str, str]]) -> None:
    p = Path(snap) / ASKED_NOTHING
    if asked:
        _atomic_write(p, json.dumps({pid: dict(t) for pid, t in asked.items()},
                                    indent=1, sort_keys=True) + "\n")
    elif p.is_file():
        p.unlink()


def list_was_reused(snap: Path) -> bool:
    """True when the day's questions.jsonl is another day's list, reused
    because this day's could not be built (see write_fallback_snapshot)."""
    return any(e.get("what") == LIST_NOT_BUILT for e in _entries(snap))


def list_not_built(snap: Path) -> Optional[str]:
    """Why the day's own list was last not built (the error the newest run
    saw), or None when the day's list is its own. A second failure writes
    its error over the first (write_fallback_snapshot)."""
    for e in _entries(snap):
        if e.get("what") == LIST_NOT_BUILT:
            try:
                v = json.loads((Path(snap) / "variables.json").read_text(encoding="utf-8"))
            except (OSError, ValueError):
                v = {}
            why = v.get("list_not_built") if isinstance(v, dict) else None
            return str(why or e.get("why") or "no reason saved")
    return None


def _set_list_note(snap: Path, note: Optional[dict[str, str]]) -> None:
    """Put (or, with None, take away) the reused-list entry in
    not_collected.json, keeping any other entries."""
    p = _not_collected_path(snap)
    entries = json.loads(p.read_text(encoding="utf-8")) if p.is_file() else []
    entries = [e for e in entries if e.get("what") != LIST_NOT_BUILT]
    if note is not None:
        entries.append(note)
    if entries:
        _atomic_write(p, json.dumps(entries, indent=1, sort_keys=True) + "\n")
    elif p.is_file():
        p.unlink()


def _write_questions(qpath: Path, qs: list[Question]) -> None:
    # Keep any `extra` lines another writer put here, after ours, in order.
    extras = []
    if qpath.is_file():
        for line in qpath.read_text(encoding="utf-8").splitlines():
            if line.strip() and json.loads(line).get("tool") == "extra":
                extras.append(line)
    _atomic_write(qpath, "".join(to_json(q) + "\n" for q in qs)
                  + "".join(e + "\n" for e in extras))


def write_fallback_snapshot(day: date, workspace: Path, why: str) -> Optional[str]:
    """When `day`'s list cannot be built (a cluster.yaml the strict loader
    refuses, a dry run that fails), reuse the nearest other day's built list,
    every question re-timed to `day`'s moment, so the day is still recorded
    before Prometheus drops it. Returns that day, or None when no day has a
    built list.

    The day stays visibly incomplete: not_collected.json says the list was
    not built and why, so the manifest lists it, daily.day_complete says no,
    and the next run builds the real list (once cluster.yaml is fixed) and
    asks only what is still missing."""
    snaps = Path(workspace) / "snapshots"
    snap = snaps / day.isoformat()
    candidates = []
    for d in sorted(snaps.iterdir()) if snaps.is_dir() else []:
        try:
            other = date.fromisoformat(d.name)
        except ValueError:
            continue
        if other != day and (d / "questions.jsonl").is_file() and not list_was_reused(d):
            candidates.append((other > day, abs((other - day).days), other, d))
    if not candidates:
        return None
    _later, _dist, src_day, src = min(candidates)
    moment = moment_for(day)
    qs = []
    for line in (src / "questions.jsonl").read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        d = json.loads(line)
        if d.get("tool") == "extra":
            continue
        q = Question(**d)
        if q.kind != "instant":
            raise ValueError(f"{src}: cannot re-time a {q.kind} question")
        qs.append(dataclasses.replace(q, time=moment))
    snap.mkdir(parents=True, exist_ok=True)
    _write_questions(snap / "questions.jsonl", qs)
    v: dict[str, str] = {}
    if (src / "variables.json").is_file():
        v = json.loads((src / "variables.json").read_text(encoding="utf-8"))
    v.update({"moment": moment, "moment_epoch": str(_epoch(moment)),
              "window_id": f"W24-{day.strftime('%Y%m%d')}",
              "list_reused_from": src_day.isoformat(), "list_not_built": why})
    _atomic_write(snap / "variables.json", json.dumps(v, indent=1, sort_keys=True) + "\n")
    if (src / "config-used").is_dir() and not (snap / "config-used").exists():
        shutil.copytree(src / "config-used", snap / "config-used")
    _set_asked_nothing(snap, {})        # another day's list: nothing known of this day's
    _set_list_note(snap, {"what": LIST_NOT_BUILT,
                          "why": f"not built ({why}); {src_day.isoformat()}'s list was "
                                 f"reused, re-timed to {moment}"})
    return src_day.isoformat()


def write_snapshot(day: date, workspace: Path, detectors_dir: Path,
                   questions: Optional[list[Question]] = None, *,
                   built: Optional[Built] = None) -> Path:
    """Write the day's list, its variables and config-used. Built here
    unless `built` (or only `questions`) is given. With a build, each pool
    it left out because a facts file of its is broken is noted in
    not_collected.json (`pools_left_out`), so the day stays due for it."""
    snap = Path(workspace) / "snapshots" / day.isoformat()
    snap.mkdir(parents=True, exist_ok=True)
    if questions is None and built is None:
        built = _build(day, Path(detectors_dir), Path(workspace) if workspace else None)
    qs = questions if questions is not None else built.questions

    _write_questions(snap / "questions.jsonl", qs)

    # The variable values the questions were built with. record.py puts
    # them in manifest.json; without this file the day is "not collected".
    _atomic_write(snap / "variables.json",
                  json.dumps(variables(day, detectors_dir, workspace,
                                       left_out=built.unlisted if built else None),
                             indent=1, sort_keys=True) + "\n")

    # config-used: build beside, then swap in.
    final = snap / "config-used"
    staging = Path(tempfile.mkdtemp(dir=str(snap), prefix=".config-used."))
    try:
        for f in config_files(detectors_dir, workspace):
            tool, rel = _tool_of(f, detectors_dir)
            dest = staging / tool / rel
            dest.parent.mkdir(parents=True, exist_ok=True)
            if tool == "cluster" and rel == Path("cluster.yaml"):
                # Only cluster.yaml loses a part (its prometheus block).
                dest.write_text(cluster_names_text(f), encoding="utf-8")
            else:
                # Everything else, the pools' facts too, is a byte copy, so
                # its sha256 matches the hash a tool records (cost_model_hash)
                # and its comments stay.
                shutil.copyfile(f, dest)
        old = None
        if final.exists():
            old = snap / f".config-used.old.{os.getpid()}"
            os.replace(final, old)
        os.replace(staging, final)
        if old:
            shutil.rmtree(old)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    _set_list_note(snap, None)          # the day's own list is built now
    if built is not None:
        _set_pool_notes(snap, built.broken)
        _set_asked_nothing(snap, built.asked_nothing)
    return snap


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #

def _day(text: str) -> date:
    return date.fromisoformat(text)


def _paths(args: argparse.Namespace) -> tuple[Path, Path]:
    return (Path(args.workspace).expanduser(), Path(args.detectors).expanduser())


def _cmd_list(args: argparse.Namespace) -> int:
    ws, det = _paths(args)
    built = _build(args.day, det, ws)
    qs = built.questions
    snap = write_snapshot(args.day, ws, det, built=built)
    counts = {t: sum(1 for q in qs if q.tool == t) for t in TOOLS}
    print(f"wrote {snap / 'questions.jsonl'}: {len(qs)} questions {counts}")
    for pool, tools in built.asked_nothing.items():
        for tool, why in tools.items():
            print(f"  {pool}: {tool} asks nothing: {why}")
    for pool, why in built.unlisted.items():
        print(f"  {pool}: not listed: {why}")
    return 0


def register(sub: "argparse._SubParsersAction") -> None:
    def common(p: argparse.ArgumentParser) -> None:
        p.add_argument("--day", type=_day, required=True, help="data day, YYYY-MM-DD")
        p.add_argument("--workspace", default=DEFAULT_WORKSPACE,
                       help="workspace folder (default: $ASCENDER_WORKSPACE, else the current "
                            "folder when it holds a cluster.yaml)")
        p.add_argument("--detectors", default=str(DEFAULT_DETECTORS))

    p = sub.add_parser("list", help="build a day's question list from the dry runs (offline)")
    common(p)
    p.set_defaults(func=_cmd_list)

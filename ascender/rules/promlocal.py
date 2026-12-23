"""Replay a new rule through a local Prometheus loaded with stored raw data (B11).

    ascender rules tools install           fetch the pinned prometheus and promtool
    ascender rules replay --local ...      load raw data, check it, replay the rule

A new rule asks questions nobody asked before, so the saved replies cannot
answer them. The stored raw data (`series/`) can. This module, in the
Ascender wrapper and never in a detector:

1. Installs `prometheus` and `promtool` at one pinned version, each archive
   checked against a pinned SHA-256, downloaded only from the official
   Prometheus GitHub releases, into a tools folder outside the repo
   ($ASCENDER_TOOLS, else ~/ascender-tools). No sudo, nothing system-wide.
2. Writes the stored raw data of the metrics the rule needs (plus the ones
   the traffic check reads) as OpenMetrics text, one file per day, and
   turns each into TSDB blocks with `promtool tsdb create-blocks-from
   openmetrics`, in a scratch folder.
3. Starts `prometheus` on 127.0.0.1 only, on a free port, with no scrape
   targets, reading those blocks. It is stopped when the replay ends.
4. Checks the local Prometheus against the saved replies: every saved
   question whose metrics are all loaded is asked again and the numbers
   compared. That is the check that the local copy answers like the real
   one. It is never assumed.
5. Runs the unchanged rule pack against it (what-if, one day at a time,
   oldest first, on a scratch state), with the draft rules and fit.

The only programs this module starts are the two pinned binaries in the
tools folder, by full path, with an argument list (no shell). That is tested.
The only network it uses is the one download in `install`, from the hosts in
DOWNLOAD_HOSTS.
"""
from __future__ import annotations

import gzip
import hashlib
import json
import math
import os
import platform
import re
import shutil
import socket
import subprocess
import tarfile
import tempfile
import time
from contextlib import contextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Callable, Iterable, Iterator, Mapping, Optional, Sequence
from urllib.parse import urlsplit

import yaml

from ascender.recorder import traffic_carry
from ascender.rules import discover, replay as rp
from detectors.core import files, scope

VERSION = "3.16.0"
#: sha256 of each release archive, from the release's sha256sums.txt.
SHA256 = {
    "darwin-amd64": "998fb3301c1d77452bdfc481f61353e2e4a3b16c97a6b725c2b7beee5464c8c2",
    "darwin-arm64": "f7c71b553316f822bdd860a3ea527ebefb2f8e944e5b7dfd419ae2653cf3ba01",
    "linux-amd64": "68727009472a2c02e1ff7f062fd5b3e637285bffc8fc2d340c76fb449d6e0f34",
    "linux-arm64": "fd8571b8162f4020232d886f17340bcf92e1722985ae3b4c1d096157826c0fbe",
}
RELEASE_URL = ("https://github.com/prometheus/prometheus/releases/download/"
               "v{version}/prometheus-{version}.{plat}.tar.gz")
#: github.com sends release downloads on to one of these.
DOWNLOAD_HOSTS = frozenset({"github.com", "objects.githubusercontent.com",
                            "release-assets.githubusercontent.com"})
PROGRAMS = ("prometheus", "promtool")
TOOLS_ENV = "ASCENDER_TOOLS"
REPO_ROOT = Path(__file__).resolve().parents[2]
LOCAL_HOST = "127.0.0.1"
#: What the traffic check and the server list ask (detectors.core.traffic).
TRAFFIC_METRICS = ("llm_d_epp_request_total", "llm_d_epp_std_dev_kv_cache_utilization",
                   "llm_d_epp_ready_endpoints", "vllm:kv_cache_usage_perc")
#: Local answers within this share of the saved ones count as the same.
REL_TOL = 0.01
SCHEMA = "rule-replay-local/1"


class ToolError(RuntimeError):
    pass


# --------------------------------------------------------------------------- #
# Installing the pinned tools
# --------------------------------------------------------------------------- #


def platform_key() -> str:
    system = platform.system().lower()
    machine = platform.machine().lower()
    arch = {"x86_64": "amd64", "amd64": "amd64", "arm64": "arm64", "aarch64": "arm64"}.get(machine)
    key = f"{system}-{arch}"
    if key not in SHA256:
        raise ToolError(f"no pinned Prometheus build for {system} {machine}")
    return key


def tools_dir(environ: Optional[Mapping[str, str]] = None) -> Path:
    env = os.environ if environ is None else environ
    root = Path(env.get(TOOLS_ENV) or Path.home() / "ascender-tools").expanduser().resolve()
    if root == REPO_ROOT or REPO_ROOT in root.parents:
        raise ToolError(f"the tools folder {root} is inside the repo; pick one outside it")
    return root


def install_dir(tools: Path, plat: str) -> Path:
    return Path(tools) / f"prometheus-{VERSION}.{plat}"


def _sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with Path(path).open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _check_host(url: str) -> None:
    parts = urlsplit(url)
    if parts.scheme != "https" or (parts.hostname or "") not in DOWNLOAD_HOSTS:
        raise ToolError(f"refusing to download from {parts.scheme}://{parts.hostname}: only "
                        f"https from {sorted(DOWNLOAD_HOSTS)}")


def _download(url: str, dest: Path) -> None:
    import requests
    _check_host(url)
    with requests.get(url, stream=True, timeout=120, allow_redirects=True) as resp:
        for hop in list(resp.history) + [resp]:
            _check_host(hop.url)
        resp.raise_for_status()
        with dest.open("wb") as f:
            for chunk in resp.iter_content(1 << 20):
                f.write(chunk)


def installed(tools: Optional[Path] = None) -> Optional[dict[str, Path]]:
    """{program: path} when the pinned tools are installed and unchanged."""
    tools = Path(tools) if tools else tools_dir()
    folder = install_dir(tools, platform_key())
    record = folder / "installed.json"
    if not record.is_file():
        return None
    doc = json.loads(record.read_text(encoding="utf-8"))
    out = {}
    for prog in PROGRAMS:
        p = folder / prog
        if not p.is_file() or _sha256_file(p) != (doc.get("sha256") or {}).get(prog):
            return None
        out[prog] = p
    return out if doc.get("version") == VERSION else None


def install(tools: Optional[Path] = None, *,
            download: Callable[[str, Path], None] = _download,
            say: Callable[[str], None] = lambda s: None) -> dict[str, Path]:
    """Install the pinned tools. Safe to run twice: a good install is kept."""
    tools = Path(tools) if tools else tools_dir()
    have = installed(tools)
    if have:
        return have
    plat = platform_key()
    url = RELEASE_URL.format(version=VERSION, plat=plat)
    (tools / "downloads").mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="prometheus-", dir=tools / "downloads"))
    try:
        archive = work / Path(urlsplit(url).path).name
        say(f"downloading {url}")
        download(url, archive)
        got = _sha256_file(archive)
        if got != SHA256[plat]:
            raise ToolError(f"{archive.name}: sha256 {got} is not the pinned {SHA256[plat]}")
        folder = install_dir(tools, plat)
        folder.mkdir(parents=True, exist_ok=True)
        top = f"prometheus-{VERSION}.{plat}"
        hashes = {}
        with tarfile.open(archive, "r:gz") as tar:
            for prog in PROGRAMS:
                m = tar.getmember(f"{top}/{prog}")
                if not m.isfile():
                    raise ToolError(f"{m.name} in the archive is not a plain file")
                data = tar.extractfile(m).read()
                tmp = folder / f".{prog}.tmp"
                tmp.write_bytes(data)
                tmp.chmod(0o755)
                os.replace(tmp, folder / prog)
                hashes[prog] = hashlib.sha256(data).hexdigest()
        files.atomic_write_json(folder / "installed.json", {
            "version": VERSION, "platform": plat, "url": url, "archive_sha256": got,
            "sha256": hashes})
    finally:
        shutil.rmtree(work, ignore_errors=True)
    have = installed(tools)
    if not have:
        raise ToolError("the install did not leave both programs in place")
    return have


# --------------------------------------------------------------------------- #
# Starting the two programs (the only place this module starts anything)
# --------------------------------------------------------------------------- #


def _program(tools: Mapping[str, Path], name: str) -> str:
    if name not in PROGRAMS or name not in tools:
        raise ToolError(f"not a pinned program: {name!r}")
    path = Path(tools[name]).resolve()
    if path.parent != install_dir(path.parent.parent, platform_key()).resolve() \
            or path.name != name:
        raise ToolError(f"{path} is not the pinned {name}")
    return str(path)


def run_promtool(tools: Mapping[str, Path], args: Sequence[str], *, timeout: float = 1800.0
                 ) -> subprocess.CompletedProcess:
    if not all(isinstance(a, str) for a in args):
        raise ToolError("every argument must be text")
    return subprocess.run([_program(tools, "promtool"), *args], shell=False,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True,
                          timeout=timeout, check=False)


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((LOCAL_HOST, 0))
        return int(s.getsockname()[1])


@contextmanager
def serve(tools: Mapping[str, Path], tsdb: Path, work: Path, *, port: Optional[int] = None,
          ready_s: float = 180.0) -> Iterator[str]:
    """A local Prometheus on 127.0.0.1 reading `tsdb`, with no scrape
    targets. Yields its base URL; stops it on the way out."""
    import requests
    port = port or free_port()
    cfg = Path(work) / "prometheus.yml"
    files.atomic_write_text(cfg, "# No scrape targets: it only answers from stored blocks.\n"
                                 "global: {}\nscrape_configs: []\n")
    argv = [_program(tools, "prometheus"), f"--config.file={cfg}",
            f"--storage.tsdb.path={tsdb}", "--storage.tsdb.retention.time=36500d",
            f"--web.listen-address={LOCAL_HOST}:{port}", "--log.level=warn"]
    log = (Path(work) / "prometheus.log").open("w", encoding="utf-8")
    proc = subprocess.Popen(argv, shell=False, stdin=subprocess.DEVNULL, stdout=log,
                            stderr=subprocess.STDOUT)
    url = f"http://{LOCAL_HOST}:{port}"
    try:
        deadline = time.monotonic() + ready_s
        while True:
            if proc.poll() is not None:
                raise ToolError(f"prometheus stopped at start (see {work}/prometheus.log)")
            try:
                if requests.get(f"{url}/-/ready", timeout=2).status_code == 200:
                    break
            except requests.RequestException:
                pass
            if time.monotonic() > deadline:
                raise ToolError("prometheus did not get ready in time")
            time.sleep(0.5)
        yield url
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=30)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()
        log.close()


# --------------------------------------------------------------------------- #
# Stored raw data -> OpenMetrics -> TSDB blocks
# --------------------------------------------------------------------------- #

_LABEL_ESC = str.maketrans({"\\": "\\\\", "\"": "\\\"", "\n": "\\n"})


def _fmt(v: float) -> str:
    if math.isnan(v):
        return "NaN"
    if math.isinf(v):
        return "+Inf" if v > 0 else "-Inf"
    return repr(float(v))


def day_lines(snapshot: Path, metric: str, keep: Callable[[Mapping[str, str]], bool]
              ) -> Iterator[str]:
    """One metric's stored samples for one day, as OpenMetrics sample lines,
    each series together and in time order."""
    folder = Path(snapshot) / "series" / discover.metric_dir(metric)
    joined: dict[tuple, dict[float, float]] = {}
    for f in sorted(folder.glob("*.json.gz")) if folder.is_dir() else []:
        doc = json.loads(gzip.decompress(f.read_bytes()))
        body = doc.get("body", doc)
        for r in ((body or {}).get("data") or {}).get("result") or []:
            lab = dict(r.get("metric") or {})
            if lab.get("__name__", metric) != metric or not keep(lab):
                continue
            k = tuple(sorted((a, b) for a, b in lab.items() if a != "__name__"))
            pts = joined.setdefault(k, {})
            for t, v in r.get("values") or []:
                pts[float(t)] = float(v)
    for k in sorted(joined):
        labels = ",".join(f'{a}="{str(b).translate(_LABEL_ESC)}"' for a, b in k)
        head = f"{metric}{{{labels}}}" if labels else metric
        for t in sorted(joined[k]):
            yield f"{head} {_fmt(joined[k][t])} {t:.3f}\n"


def write_day(snapshot: Path, metrics: Sequence[str], dest: Path,
              keep: Callable[[Mapping[str, str]], bool]) -> dict[str, int]:
    """One day's OpenMetrics file. Returns samples per metric."""
    counts: dict[str, int] = {}
    with files.atomic_open(dest) as f:
        for m in sorted(metrics):
            n = 0
            for line in day_lines(snapshot, m, keep):
                f.write(line)
                n += 1
            counts[m] = n
        f.write("# EOF\n")
    return counts


def build_tsdb(tools: Mapping[str, Path], workspace: Path, cluster: scope.Cluster,
               pool_id: str, days: Sequence[str], metrics: Sequence[str], work: Path,
               say: Callable[[str], None] = lambda s: None) -> dict[str, Any]:
    """TSDB blocks for `days` in <work>/tsdb. Returns what was loaded."""
    pool = cluster.pool(pool_id)
    tsdb = Path(work) / "tsdb"
    tsdb.mkdir(parents=True, exist_ok=True)

    def keep(lab: Mapping[str, str]) -> bool:
        ns = lab.get("namespace", lab.get("exported_namespace"))
        return ns is None or ns == pool.namespace or lab.get("exported_namespace") == pool.namespace

    loaded: dict[str, Any] = {}
    for day in days:
        snap = Path(workspace) / "snapshots" / day
        om = Path(work) / "openmetrics" / f"{day}.om"
        om.parent.mkdir(parents=True, exist_ok=True)
        say(f"{day}: writing stored raw data for {len(metrics)} metric(s)")
        counts = write_day(snap, metrics, om, keep)
        done = run_promtool(tools, ["tsdb", "create-blocks-from", "openmetrics", str(om),
                                    str(tsdb)])
        if done.returncode != 0:
            raise ToolError(f"promtool failed on {om.name}: {(done.stderr or done.stdout)[-800:]}")
        om.unlink()
        loaded[day] = counts
    return {"tsdb": str(tsdb), "samples": loaded}


# --------------------------------------------------------------------------- #
# The saved replies are the check
# --------------------------------------------------------------------------- #


def _vector(body: Any) -> Optional[dict[tuple, float]]:
    data = (body or {}).get("data") or {}
    kind = data.get("resultType")
    if kind == "scalar":
        return {(): float(data["result"][1])}
    if kind != "vector":
        return None
    out = {}
    for r in data.get("result") or []:
        out[tuple(sorted((r.get("metric") or {}).items()))] = float(r["value"][1])
    return out


def _only_namespace(body: Any, ns: str) -> Any:
    data = (body or {}).get("data") or {}
    if data.get("resultType") != "vector":
        return body
    keep = [r for r in data.get("result") or [] if (r.get("metric") or {}).get(
        "namespace", (r.get("metric") or {}).get("exported_namespace")) in (ns, None)]
    return {**body, "data": {**data, "result": keep}}


def compare(saved: Any, local: Any, rel_tol: float = REL_TOL) -> dict[str, Any]:
    a, b = _vector(saved), _vector(local)
    if a is None or b is None:
        return {"same": None, "why": "not an instant vector or scalar"}
    only_saved = [dict(k) for k in a if k not in b]
    only_local = [dict(k) for k in b if k not in a]
    worst = 0.0
    for k in set(a) & set(b):
        x, y = a[k], b[k]
        if math.isnan(x) and math.isnan(y) or x == y:
            continue
        if not (math.isfinite(x) and math.isfinite(y)):
            # NaN or an infinity against anything else: the answers differ
            # (the share below would be NaN, and max() would drop it).
            worst = max(worst, 1.0)
            continue
        scale = max(abs(x), abs(y))
        d = 0.0 if scale < 1e-12 else abs(x - y) / scale
        worst = max(worst, d)
    same = not only_saved and not only_local and worst <= rel_tol
    return {"same": same, "series": len(a), "worst_rel_diff": round(worst, 6),
            "only_saved": only_saved[:3], "only_local": only_local[:3]}


#: Functions whose answer depends on every raw reading, not only on the
#: readings the export kept (one per 30 s): they cannot match exactly.
_PER_READING = ("count_over_time", "sum_over_time", "max_over_time", "min_over_time",
                "avg_over_time",
                "quantile_over_time", "stddev_over_time", "stdvar_over_time", "changes(",
                "resets(", "irate(", "last_over_time")
_INSTANT_SELECTOR = re.compile(r"\b[a-zA-Z_:][a-zA-Z0-9_:]*\s*\{[^{}]*\}(?!\s*\[)")


_NAME = re.compile(r"\b([a-zA-Z_:][a-zA-Z0-9_:]*)\s*[{\[]")


def metric_names(query: str) -> set[str]:
    """Metric names in a question: a name before a selector or a range."""
    return {m for m in _NAME.findall(query) if m not in ("by", "without", "on", "ignoring")}


def question_class(query: str) -> str:
    """exact: a counter's rate or increase over a window, which the 30 s
    readings answer; approximate: an instant reading, or a function of every
    reading (a gauge's average, maximum or count over a window)."""
    if any(f in query for f in _PER_READING) or _INSTANT_SELECTOR.search(query):
        return "approximate"
    return "exact"


def window_s(query: str) -> int:
    return max(_reaches(query) or [0])


def check_day(url: str, workspace: Path, day: str, pool_id: str, loaded: set[str],
              loaded_from: str) -> dict[str, Any]:
    """Ask the local Prometheus every saved question of the day whose
    metrics are all loaded and whose window lies inside the loaded days;
    compare with the saved reply."""
    import requests
    from detectors.core import timing
    from detectors.core.replies import read_replies
    snap = Path(workspace) / "snapshots" / day
    start = timing.parse_moment(f"{loaded_from}T00:00:00Z").timestamp()
    from detectors.core import scope as scope_mod
    ns = scope_mod.load_cluster(Path(workspace) / "cluster.yaml").pool(pool_id).namespace
    whole = "a share of every namespace; the raw data holds only this pool's"
    rows, skipped = [], {"window reaches before the loaded days": 0, whole: 0}
    for r in read_replies(snap / "replies" / "replies.jsonl"):
        q = r.question
        names = metric_names(q.query)
        if q.kind != "instant" or not r.ok or not names or not names <= loaded:
            continue
        if q.pool not in (pool_id, "_cluster"):
            continue
        if q.pool == "_cluster" and "scalar(" in q.query:
            skipped[whole] += 1
            continue
        at = timing.parse_moment(q.time).timestamp()
        if at - window_s(q.query) < start:
            skipped["window reaches before the loaded days"] += 1
            continue
        resp = requests.get(f"{url}/api/v1/query", params={"query": q.query, "time": q.time},
                            timeout=120)
        body = resp.json() if resp.headers.get("content-type", "").startswith(
            "application/json") else None
        saved = r.body
        if q.pool == "_cluster":   # cluster-wide: only this pool's namespace was loaded
            saved = _only_namespace(saved, ns)
            body = _only_namespace(body, ns)
        rows.append({"label": q.label, "pool": q.pool, "class": question_class(q.query),
                     **compare(saved, body)})
    out: dict[str, Any] = {"day": day, "skipped": skipped}
    for cls in ("exact", "approximate"):
        mine = [x for x in rows if x["class"] == cls]
        out[cls] = {"asked": len(mine), "same": sum(1 for x in mine if x["same"]),
                    "worst_rel_diff": max([x.get("worst_rel_diff") or 0 for x in mine] or [0]),
                    "differ": [x for x in mine if x["same"] is False][:20]}
    return out


# --------------------------------------------------------------------------- #
# The new rule's replay
# --------------------------------------------------------------------------- #

#: A range, `[7d]` or `[1h30m]`, or a subquery's, `[7d:1m]`: the part before
#: the colon is how far back it reaches.
_RANGE = re.compile(r"\[((?:\d+[smhdw])+)(?::[^\]]*)?\]")
_PART = re.compile(r"(\d+)([smhdw])")
_UNIT_S = {"s": 1, "m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}


def _reaches(query: str) -> list[int]:
    """How far back each range in the question reaches, in seconds."""
    return [sum(int(n) * _UNIT_S[u] for n, u in _PART.findall(r)) for r in _RANGE.findall(query)]


def days_back(queries: Iterable[str], lookback: str = "1d") -> int:
    """How many whole days before the moment the questions reach."""
    most = 0
    for q in queries:
        most = max([most, *_reaches(q.replace("$LOOKBACK", lookback))])
    return max(1, math.ceil(most / 86400))


def replay_local(workspace: Path, pool_id: str, *, scratch: Path, rules: Optional[Path],
                 fitted: Optional[Path], only: Sequence[str] = (),
                 days: Optional[Sequence[str]] = None, tools: Optional[Mapping[str, Path]] = None,
                 say: Callable[[str], None] = lambda s: None) -> dict[str, Any]:
    """Load the raw data the rules need, check the local Prometheus against
    the saved replies, then replay the rules day by day, oldest first."""
    from detectors.rule_pack import run_rules
    ws = Path(workspace).resolve()
    scratch = Path(scratch).resolve()
    rp.check_scratch(ws, scratch)
    tools = tools or installed()
    if not tools:
        raise ToolError("prometheus and promtool are not installed: run "
                        "`ascender rules tools install` first")
    cluster = scope.load_cluster(ws / "cluster.yaml")
    rules_dir, replaced, added = rp.build_rules_dir(scratch / "rules", rules)
    watch = list(only) or (replaced + added)
    if not watch:
        raise rp.ReplayError("nothing to replay: give --rules with a new or changed rule, "
                             "or --only")
    templates = {r.id: r for r in run_rules.load_rules(rules_dir)}
    run = list(watch)                     # and the rules they require, or they are skipped
    for rid in run:
        run += [r for r in templates[rid].requires if r not in run]
    queries = [q for rid in run
               for q in templates[rid].all_queries_including_guards_and_corroborate()]
    need = sorted(set().union(*[metric_names(q) for q in queries]) | set(TRAFFIC_METRICS))
    # Each rule's questions with its own lookback, as the rule pack fills it.
    back = max(days_back(templates[rid].all_queries_including_guards_and_corroborate(),
                         templates[rid].lookback) for rid in run)
    # the days whose raw data covers the pool's namespace (a pool declared
    # later has none before; decision Q25)
    stored = discover.pool_days(ws, cluster.pool(pool_id).namespace)
    days = sorted(days or stored)
    want = sorted({(date.fromisoformat(d) - timedelta(days=i)).isoformat()
                   for d in days for i in range(back + 1)})
    load = [d for d in want if d in stored]
    missing = [d for d in want if d not in stored]
    raw = {m: any((ws / "snapshots" / d / "series" / discover.metric_dir(m)).is_dir()
                  for d in load) for m in need}
    no_raw = [m for m, ok in raw.items() if not ok]
    loaded = build_tsdb(tools, ws, cluster, pool_id, load, [m for m in need if raw[m]],
                        scratch / "local", say=say)
    over = yaml.safe_load(Path(fitted).read_text(encoding="utf-8")) if fitted else None
    token = scratch / "local" / "token"
    files.atomic_write_text(token, "local-replay\n")
    state = scratch / "state" / pool_id / "rule_pack"
    state.mkdir(parents=True)
    by_day = []
    checks = []
    with serve(tools, Path(loaded["tsdb"]), scratch / "local") as url:
        say(f"local Prometheus at {url}")
        for day in days:
            snap = ws / "snapshots" / day
            if (snap / "replies" / "replies.jsonl").is_file():
                checks.append(check_day(url, ws, day, pool_id, {m for m in need if raw[m]},
                                        load[0]))
            cy = rp.stage_workspace(scratch / "ws" / day, rp.day_config(ws, day), pool_id, over)
            env = rp._env()
            env.update({"PROM_URL": url, "PROM_TOKEN_FILE": str(token)})
            # The day keeps its traffic form: a legacy day asks the old text
            # with no history, as before; a pods day gets its carry (none
            # when its carry file cannot be used: the note says so).
            form, prev, carry_note = traffic_carry.replay_inputs(ws, day, scratch / "ws" / day)
            if carry_note:
                say(f"{day}: {carry_note}")
            # A what-if run must come from a snapshot, so this is a "live" run in
            # the rule pack's words, against the local Prometheus, into scratch
            # state and output only.
            doc, log = rp.run_day(cluster_yaml=cy, pool_id=pool_id, snapshot=None,
                                  moment=rp._moment(snap), state=state,
                                  out=scratch / "out" / day, rules_dir=rules_dir, only=run,
                                  cwd=scratch, env=env, run_kind="live",
                                  traffic_form=form, traffic_previous=prev)
            files.atomic_write_text(scratch / "logs" / f"{day}.txt", log)
            got = {v["id"]: v for v in (doc or {}).get("verdicts") or []}
            gap = [d for d in missing
                   if date.fromisoformat(day) - timedelta(days=back) <= date.fromisoformat(d)
                   <= date.fromisoformat(day)]
            by_day.append({"day": day, "ran": doc is not None,
                           "partial_7d": rp.partial_7d(day, stored),
                           "raw_data_missing_for": gap,
                           "rules": {rid: {"replay": rp._row(got.get(rid))} for rid in watch},
                           **({"traffic_carry": carry_note} if carry_note else {})})
    res = {"schema": SCHEMA, "pool_id": pool_id, "cluster_id": cluster.cluster_id,
           "prometheus": VERSION, "days": days, "loaded_days": load, "metrics": need,
           "metrics_with_no_raw_data": no_raw, "replaced": replaced, "added": added,
           "watched": watch, "checks": checks, "check_summary": {
               cls: {"asked": sum(c[cls]["asked"] for c in checks),
                     "same": sum(c[cls]["same"] for c in checks),
                     "worst_rel_diff": max([c[cls]["worst_rel_diff"] for c in checks] or [0])}
               for cls in ("exact", "approximate")} | {"rel_tol": REL_TOL},
           "summary": rp.summarize([{**d, "verdict_of_record": False} for d in by_day], watch),
           "by_day": by_day}
    files.atomic_write_text(scratch / "replay-local.json",
                            json.dumps(res, indent=1, sort_keys=True, default=str) + "\n")
    return res


def lines(res: Mapping[str, Any]) -> list[str]:
    cs = res["check_summary"]
    out = [f"Local Prometheus {res['prometheus']}, loaded {len(res['loaded_days'])} day(s) of "
           f"raw data for {len(res['metrics'])} metric(s).",
           f"Check against the saved replies (same within {cs['rel_tol'] * 100:g}%):",
           f"  a counter's rate or increase over a window: {cs['exact']['same']} of "
           f"{cs['exact']['asked']} the same (worst difference {cs['exact']['worst_rel_diff']:.2%}).",
           f"  instant readings, and a gauge's average, maximum or count over a window (the "
           f"export keeps one reading per 30 s, so these are close, not exact): "
           f"{cs['approximate']['same']} of "
           f"{cs['approximate']['asked']} the same (worst {cs['approximate']['worst_rel_diff']:.2%})."]
    if res["metrics_with_no_raw_data"]:
        out.append(f"No raw data stored for: {', '.join(res['metrics_with_no_raw_data'])}.")
    for c in res["checks"]:
        for d in c["exact"]["differ"]:
            out.append(f"  {c['day']} {d['label']}: differs (worst {d['worst_rel_diff']:.2%})")
    for d in res["by_day"]:
        flags = [x for x in (d["partial_7d"],) if x]
        if d["raw_data_missing_for"]:
            flags.append(f"raw data missing for {', '.join(d['raw_data_missing_for'])}")
        if not d["ran"]:
            flags.append("the rule pack wrote no output (see logs/)")
        if d.get("traffic_carry"):
            flags.append(d["traffic_carry"])
        cells = [f"{rid}={(r['replay'] or {}).get('verdict', 'no verdict')}"
                 f" ({(r['replay'] or {}).get('value_fmt')})" for rid, r in d["rules"].items()]
        out.append(f"  {d['day']}: {'; '.join(cells)}" + (f"  [{'; '.join(flags)}]" if flags else ""))
    return out

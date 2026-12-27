#!/usr/bin/env python3
"""Import sim2real results from a test cluster into a linked follow-up study.

    import_sim2real.py --study DIR --results DIR
                       --watched-cluster NAME [--watched-cluster NAME ...]
                       --watched-namespace NS [--watched-namespace NS ...]
                       [--watched-pool NAME ...] [--id ID]

--study is the follow-up study: made with new_study.py --location --target
--parent, so its study.json names the parent study. The parent holds the
rung 3 hand-off (`sim2real/handoff.json`, sim2real_handoff.py) and the
owner's `rung3` go for it, recorded in its runtime DB (runtime/goes.py; a
study from before that record may hold a review record instead).

--results is what sim2real collected, usually one run folder
(`<experiment root>/workspace/runs/<run>/`) with its run_metadata.json.

The watched names are inputs, never built in. The import is refused when:

  - the results name a watched cluster, namespace or pool: in JSON or YAML
    under a key like cluster, cluster_id, context, namespace, namespaces,
    pool or inference_pool (or as the name of an InferencePool object), or
    in a Prometheus label such as namespace="..." or pool="..." in any
    file;
  - a watched cluster's or pool's name appears anywhere in any file,
    whatever its suffix or size (a file whose name ends in `.gz` is read
    unpacked, as `<name>.json.gz` is read as JSON);
  - a `.gz` file can't be unpacked (it could hold either);
  - the results name no cluster or namespace at all (it can't be told where
    they ran: missing is never "somewhere else");
  - the folder holds a symlink, or the study has no parent with an approved
    hand-off.

Otherwise it copies the folder as-is to `<study>/telemetry/<ID>/` (default
ID: sim2real-<results folder name>), writes the telemetry `import`
capture.json beside it, and writes `<study>/sim2real-import.json` linking
the parent study, the hand-off's sha256 and its review record. Running it
again on the same results does nothing. It never reads a cluster.

Exit codes: 0 imported (or already), 1 refused, 2 usage error.
"""
from __future__ import annotations

import argparse
import datetime as dt
import gzip
import json
import os
import re
import shutil
import sys
import zlib
from pathlib import Path

sys.dont_write_bytecode = True
from ascender.investigation import _review as R  # noqa: E402
from ascender.investigation.runtime import goes  # noqa: E402
from ascender.investigation import _study  # noqa: E402
from ascender.investigation import sim2real_handoff as H  # noqa: E402
from ascender.investigation._telemetry import CAPTURE_VERSION  # noqa: E402

RECORD = "sim2real-import.json"
RECORD_SCHEMA = "investigation.sim2real-import/v1"
CLUSTER_KEYS = {"cluster", "cluster_id", "cluster_name", "clusterid", "context",
                "kube_context", "kubecontext", "current_context"}
NS_KEYS = {"namespace", "namespaces", "ns", "target_namespace"}
POOL_KEYS = {"pool", "pools", "pool_id", "pool_name", "poolname", "inferencepool",
             "inference_pool", "inferencepool_name", "inference_pool_name"}
LABEL = re.compile(r"\b([A-Za-z_]*(?:namespace|cluster|pool)[A-Za-z_]*)=\"([^\"]*)\"")
TEXT_SUFFIXES = {".json", ".yaml", ".yml", ".log", ".txt", ".csv", ".md", ".jsonl", ""}
MAX_TEXT = 200 * 1024 * 1024
ID_RE = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]*")


class Refused(Exception):
    pass


def _open_text(p: Path):
    """The file's text, unpacked when its name ends in `.gz`."""
    if p.name.lower().endswith(".gz"):
        return gzip.open(p, "rt", encoding="utf-8", errors="replace", newline="")
    return open(p, encoding="utf-8", errors="replace", newline="")


def _token(name: str) -> re.Pattern:
    return re.compile(r"(?<![A-Za-z0-9_.-])" + re.escape(name) + r"(?![A-Za-z0-9_-])")


def _walk_values(obj, where: str, named: dict):
    if isinstance(obj, dict):
        for k, v in obj.items():
            key = str(k).lower()
            vals = v if isinstance(v, list) else [v]
            strs = [x for x in vals if isinstance(x, str) and x]
            if key in CLUSTER_KEYS:
                named["clusters"] += [(x, where) for x in strs]
            elif key in NS_KEYS:
                named["namespaces"] += [(x, where) for x in strs]
            elif key in POOL_KEYS:
                named["pools"] += [(x, where) for x in strs]
            _walk_values(v, where, named)
        meta = obj.get("metadata")
        if str(obj.get("kind") or "").lower() == "inferencepool" and isinstance(meta, dict) \
                and isinstance(meta.get("name"), str):
            named["pools"].append((meta["name"], f"{where} (InferencePool)"))
    elif isinstance(obj, list):
        for x in obj:
            _walk_values(x, where, named)


def scan(results: Path, watched_clusters: list[str],
         watched_pools: list[str] | None = None) -> dict:
    """{'clusters': [(name, where)], 'namespaces': [...], 'pools': [...],
    'mentions': [(name, where)], 'pool_mentions': [...], 'files': {rel: sha256}}.
    Raises Refused on a symlink."""
    named = {"clusters": [], "namespaces": [], "pools": [], "mentions": [],
             "pool_mentions": []}
    files = {}
    tokens = [("mentions", c, _token(c)) for c in watched_clusters]
    tokens += [("pool_mentions", c, _token(c)) for c in watched_pools or []]
    for dirpath, dirnames, filenames in os.walk(results, followlinks=False):
        for d in list(dirnames):
            if (Path(dirpath) / d).is_symlink():
                raise Refused(f"{Path(dirpath) / d}: symlinks are not imported")
        for f in sorted(filenames):
            p = Path(dirpath) / f
            if p.is_symlink():
                raise Refused(f"{p}: symlinks are not imported")
            rel = p.relative_to(results).as_posix()
            files[rel] = R.sha256_file(p)
            packed = p.name.lower().endswith(".gz")
            suffix = (Path(p.stem) if packed else p).suffix.lower()
            try:
                if suffix in TEXT_SUFFIXES and p.stat().st_size <= MAX_TEXT:
                    _parse(p, suffix, rel, named)
                _scan_lines(p, rel, tokens, named)
            except (EOFError, gzip.BadGzipFile, zlib.error) as e:
                if not packed:
                    raise
                raise Refused(f"{rel}: can't be unpacked ({e}), so it can't be checked for "
                              "the watched names; it is not imported") from None
    return {**named, "files": files}


def _parse(p: Path, suffix: str, rel: str, named: dict) -> None:
    """Names under known keys in a JSON, YAML or JSONL file."""
    with _open_text(p) as fh:
        text = fh.read(MAX_TEXT + 1)
    if len(text) > MAX_TEXT:      # a .gz file unpacked to more than the cap
        return
    if suffix == ".json":
        try:
            _walk_values(json.loads(text), rel, named)
        except ValueError:
            pass
    elif suffix in (".yaml", ".yml"):
        try:
            import yaml
            for doc in yaml.safe_load_all(text):
                _walk_values(doc, rel, named)
        except Exception:  # unparseable YAML: the line scan still runs
            pass
    elif suffix == ".jsonl":
        for line in text.splitlines():
            try:
                _walk_values(json.loads(line), rel, named)
            except ValueError:
                pass


def _scan_lines(p: Path, rel: str, tokens: list, named: dict) -> None:
    """Metric labels and watched-name mentions, line by line. Every file is
    read this way, whatever its suffix or size: a file left unread could hold
    the watched cluster's data and still be copied into the study."""
    left = list(tokens)
    with _open_text(p) as fh:
        for i, line in enumerate(fh, 1):
            for m in LABEL.finditer(line):
                lab = m.group(1).lower()
                kind = ("namespaces" if "namespace" in lab else
                        "clusters" if "cluster" in lab else "pools")
                named[kind].append((m.group(2), f"{rel} ({m.group(1)} label)"))
            for t in list(left):
                kind, name, rx = t
                if rx.search(line):
                    named[kind].append((name, f"{rel}:{i}"))
                    left.remove(t)


def _parent(study: Path) -> tuple[Path, dict]:
    data = _study.load(study)
    if data is None:
        raise Refused(f"{study}: no study.json; make the follow-up with new_study.py "
                      "--location --target --parent")
    par = data.get("parent")
    if not isinstance(par, dict) or not par.get("path"):
        raise Refused(f"{study}: study.json names no parent study (--parent)")
    return Path(par["path"]), data


def import_results(study: Path, results: Path, watched_clusters: list[str],
                   watched_namespaces: list[str], cap_id: str | None = None,
                   watched_pools: list[str] | None = None, env=None) -> dict:
    study, results = Path(study).resolve(), Path(results).resolve()
    watched_pools = list(watched_pools or [])
    if not watched_clusters or not watched_namespaces:
        raise Refused("give the watched cluster and namespace names (at least one each)")
    if any(not w.strip() for w in watched_clusters + watched_namespaces + watched_pools):
        raise Refused("watched names must not be empty")
    if not results.is_dir():
        raise Refused(f"--results {results} is not a directory")
    parent, data = _parent(study)
    try:
        pname = _study.resolve(parent).name
        proof = goes.require(parent, kind=H.REVIEW_KIND, file=H.HANDOFF_JSON, env=env)
    except (goes.GoError, _study.StudyFileError, OSError) as e:
        raise Refused(f"the parent's rung 3 hand-off has no recorded go: {e}") from e
    hsha, note = proof["sha256"], proof["note"]
    cap_id = cap_id or f"sim2real-{results.name}"
    if not ID_RE.fullmatch(cap_id):
        raise Refused(f"--id {cap_id!r}: letters, digits, '_', '.', '-' only")
    found = scan(results, watched_clusters, watched_pools)
    bad = []
    wc, wn, wp = set(watched_clusters), set(watched_namespaces), set(watched_pools)
    bad += [f"names the watched cluster {n!r} in {w}" for n, w in found["clusters"] if n in wc]
    bad += [f"names the watched namespace {n!r} in {w}" for n, w in found["namespaces"]
            if n in wn]
    bad += [f"names the watched pool {n!r} in {w}" for n, w in found["pools"] if n in wp]
    bad += [f"mentions the watched cluster {n!r} at {w}" for n, w in found["mentions"]]
    bad += [f"mentions the watched pool {n!r} at {w}" for n, w in found["pool_mentions"]]
    if bad:
        raise Refused("these results came from (or name) the watched cluster: "
                      + "; ".join(sorted(set(bad))[:20]))
    clusters = sorted({n for n, _ in found["clusters"]})
    namespaces = sorted({n for n, _ in found["namespaces"]})
    if not clusters and not namespaces:
        raise Refused("the results name no cluster or namespace, so it can't be told that "
                      "they ran somewhere else; import the run folder with its "
                      "run_metadata.json")
    dest = study / "telemetry" / cap_id
    record = {"schema": RECORD_SCHEMA, "study": data["name"],
              "parent": {"name": pname, "path": str(parent)},
              "handoff": {"file": H.HANDOFF_JSON.as_posix(), "sha256": hsha,
                          **({"review": proof["review"]} if proof["legacy"]
                             else {"go": proof["go_id"]}),
                          "approved_by": proof["who"], "approval_check": note},
              "results": str(results), "telemetry": f"telemetry/{cap_id}",
              "ran_on": {"clusters": clusters, "namespaces": namespaces},
              "checked_against": {"clusters": sorted(wc), "namespaces": sorted(wn),
                                  "pools": sorted(wp)},
              "files": found["files"]}
    rec_path = study / RECORD
    if dest.exists():
        old = None
        if rec_path.is_file():
            try:
                old = json.loads(rec_path.read_text(encoding="utf-8"))
            except ValueError:
                old = None
        if isinstance(old, dict) and old.get("files") == record["files"] and \
                old.get("telemetry") == record["telemetry"]:
            return {"imported": False, "telemetry": str(dest), "note": "already imported"}
        raise Refused(f"{dest} already exists; pick another --id")
    tmp = dest.with_name(f".{dest.name}.tmp-{os.getpid()}")
    shutil.rmtree(tmp, ignore_errors=True)
    shutil.copytree(results, tmp, symlinks=True)
    cap = {"capture_version": CAPTURE_VERSION,
           "source": {"kind": "import", "origin": str(results), "from": "sim2real"},
           "cluster": ", ".join(clusters) or "unnamed (namespaces: "
                      + ", ".join(namespaces) + ")",
           "window": None, "queries": {}, "query_sources": [], "empty_queries": [],
           "failed_queries": {},
           "captured_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
           "files": found["files"], "moved": {}}
    if (tmp / "capture.json").exists():
        shutil.rmtree(tmp, ignore_errors=True)
        raise Refused("the results already hold a capture.json; import the run folder")
    (tmp / "capture.json").write_text(json.dumps(cap, indent=2) + "\n", encoding="utf-8")
    dest.parent.mkdir(parents=True, exist_ok=True)
    os.replace(tmp, dest)
    _study.write_json_atomic(rec_path, record)
    return {"imported": True, "telemetry": str(dest), "record": str(rec_path),
            "ran_on": record["ran_on"]}


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--study", required=True, type=Path)
    ap.add_argument("--results", required=True, type=Path)
    ap.add_argument("--watched-cluster", action="append", default=[], required=True)
    ap.add_argument("--watched-namespace", action="append", default=[], required=True)
    ap.add_argument("--watched-pool", action="append", default=[],
                    help="a watched pool's name (repeat); results naming it are refused")
    ap.add_argument("--id")
    a = ap.parse_args(argv)
    if not a.study.is_dir():
        print(f"import_sim2real: {a.study} is not a directory", file=sys.stderr)
        return 2
    try:
        out = import_results(a.study, a.results, a.watched_cluster, a.watched_namespace,
                             a.id, a.watched_pool)
    except (Refused, _study.StudyFileError) as e:
        print(f"import_sim2real: {e}", file=sys.stderr)
        return 1
    sys.stdout.write(json.dumps(out, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())

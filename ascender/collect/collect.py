"""One collection of cluster config, logs and versions into a snapshot.

For each declared pool's namespace, in order:

1. `get` each type on kube.RESOURCE_TYPES. Each reply is redacted and
   written to `cluster-config/<namespace>/<type>.json`. An empty list is
   "not collected: empty reply", never "nothing there". Forbidden is
   recorded as Forbidden.
2. Logs: one sample pod per component of each pool (owner's pick, Nov 21):
   the active EPP, and one pod per role (prefill, decode, ...). Every
   container of that pod, a capped tail each. Lines are scrubbed of token
   patterns, then written to `logs/<pool>/<component>/<pod>.<container>.log`.
3. Versions: each component's images, tags and digests (from the pods),
   `llm_d_epp_info` if a saved reply has it, any version the owner
   supplied (workspace `supplied-versions.yaml`), and `vllm_info`: the
   vLLM version each server container's log names (ascender.collect.
   vllm_info). That is found in the tail, or remembered per image digest
   in the workspace's `image-versions.json`, or read once from the start
   of the log (the third kubectl shape), or else named by the image's tag
   (an upstream vLLM image with a release tag, `vllm/vllm-openai:v0.27.1`).

When kubectl says the login expired, nothing more is asked: every part
left is "not collected: login expired". `collect.json` lists every call
made (argv, how it ended, how long it took), never what it returned.

Everything is built in a staging folder and swapped in at the end, so a
stopped run leaves no half-written part.
"""
from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Mapping, Optional, Sequence

from ascender.collect import infer, kube, redact, vllm_info
from detectors.core import files, scope, timing

LOG_SAMPLE = "one sample pod per component"
EPP_INFO_METRIC = "llm_d_epp_info"
COLLECT_LOG = "collect.json"
PARTS = ("cluster-config", "logs", "versions.json", COLLECT_LOG)


@dataclass
class Outcome:
    captured_at: str
    calls: list[dict[str, Any]] = field(default_factory=list)
    not_collected: list[dict[str, str]] = field(default_factory=list)
    forbidden: dict[str, str] = field(default_factory=dict)
    inferred: list[dict[str, Any]] = field(default_factory=list)
    changes: list[dict[str, str]] = field(default_factory=list)
    login_expired: bool = False
    setup_error: Optional[str] = None

    @property
    def complete(self) -> bool:
        """Every call could be made (it may still have found a part empty)."""
        return not self.login_expired and self.setup_error is None


def _nc(what: str, why: str, pool: str = "_cluster") -> dict[str, str]:
    return {"what": what, "why": why, "pool": pool}


def _type_file(rtype: str) -> str:
    return rtype.split(".", 1)[0] + ".json"


def plan_calls(cluster: scope.Cluster) -> dict[str, int]:
    """How many kubectl calls a collection makes, before it starts: the gets
    exactly; the logs as an upper guess (one pod per component, two
    containers each, components from cluster.yaml's expected_pods). Of
    those, `log_starts_at_most` read the start of a server's log, which
    happens only for an image not read before."""
    gets = len(cluster.namespaces()) * len(kube.RESOURCE_TYPES)
    logs = starts = 0
    for p in cluster.pools:
        roles = [r for r in (p.expected_pods or {}) if r != "epp"]
        n = len(roles) if roles else 2
        logs += 2 * (1 + n) + 2 * n
        starts += 2 * n
    return {"get": gets, "logs_at_most": logs, "log_starts_at_most": starts}


def collect(folder: Path, cluster: scope.Cluster, settings: kube.KubeSettings, *,
            active_epps: Mapping[str, Sequence[str]],
            reviewed: frozenset[str] = frozenset(),
            workspace: Optional[Path] = None,
            runner: kube.Runner = kube.subprocess_runner,
            environ: Optional[Mapping[str, str]] = None,
            now: Callable[[], str] = lambda: timing.format_rfc3339(timing.utc_now()),
            say: Callable[[str], None] = lambda s: None) -> Outcome:
    """Collect into `folder`. `active_epps`: pool id -> the EPPs the day's
    traffic names (their pods give the EPP log sample)."""
    folder = Path(folder)
    staging = folder / ".collect.staging"
    if staging.exists():
        shutil.rmtree(staging)
    staging.mkdir(parents=True)
    out = Outcome(captured_at=now())
    replies: dict[tuple[str, str], Any] = {}

    def call(argv: list[str], what: str) -> Optional[kube.Result]:
        if out.login_expired:
            return None
        r = kube.run_kubectl(argv, settings, runner=runner, environ=environ)
        why = kube.why_failed(r)
        out.calls.append({"argv": list(argv), "ok": why is None, "why": why,
                          "exit_code": r.exit_code, "elapsed_s": round(r.elapsed_s, 3),
                          "what": what})
        if why == kube.LOGIN_EXPIRED:
            out.login_expired = True
        return r

    try:
        kube.check_context(settings, environ)
    except kube.KubeSetupError as exc:
        shutil.rmtree(staging)
        out.setup_error = str(exc)
        for p in ("cluster-config", "logs", "versions"):
            out.not_collected.append(_nc(p, str(exc)))
        files.atomic_write_json(folder / COLLECT_LOG, outcome_doc(out, settings), sort_keys=True)
        return out

    # 1. gets
    for ns in settings.namespaces:
        for rtype in kube.RESOURCE_TYPES:
            short = rtype.split(".", 1)[0]
            r = call(kube.get_argv(settings, ns, rtype), f"get {rtype} in {ns}")
            if r is None:
                out.not_collected.append(_nc(f"cluster-config:{ns}/{short}", kube.LOGIN_EXPIRED))
                continue
            why = kube.why_failed(r)
            if why is None:
                try:
                    doc = json.loads(r.stdout)
                except ValueError:
                    why = "reply was not JSON"
                else:
                    if not infer.items(doc):
                        why = "empty reply"
            if why is not None:
                if short in ("inferencepools", "inferenceobjectives"):
                    out.forbidden[short] = why
                else:
                    out.not_collected.append(_nc(f"cluster-config:{ns}/{short}", why))
                continue
            clean = redact.redact_object(doc, reviewed)
            replies[(ns, short)] = clean
            files.atomic_write_json(staging / "cluster-config" / ns / _type_file(rtype), clean,
                                    sort_keys=True)

    # inferred values, and the owner's changes to confirm
    members_of: dict[str, list[str]] = {}
    for ns in settings.namespaces:
        found = _membership(replies, cluster, ns)
        members_of.update({m["pool"]: m["value"] for m in found})
        found += infer.epp_pool_names(replies.get((ns, "deployments")), cluster, ns)
        out.inferred += found
        out.changes += infer.changes(cluster, found, ns)

    # 2. logs and 3. versions
    versions: dict[str, Any] = {"captured_at": out.captured_at, "pools": {}}
    cache = vllm_info.load(workspace)
    cache_before = json.dumps(cache, sort_keys=True)
    vrows: list[dict[str, Any]] = []
    epp_pods: dict[tuple[str, str], tuple[str, str]] = {}   # (ns, pod) -> (pool, component)
    log_index: list[dict[str, Any]] = []
    for pool in cluster.pools:
        ns = pool.namespace
        pods_doc = replies.get((ns, "pods"))
        if pods_doc is None:
            out.not_collected.append(_nc("logs", "no pod list to choose from", pool.id))
            out.not_collected.append(_nc("versions", "no pod list to read images from", pool.id))
            continue
        members = set(members_of.get(pool.id) or [])
        epps = list(active_epps.get(pool.id) or [e.name for e in cluster.active_epps(pool.id)])
        by_comp: dict[str, list[Mapping[str, Any]]] = {}
        pool_epps = [e.name for e in cluster.epps_for(pool.id)] + epps
        for pod in infer.items(pods_doc):
            name = (pod.get("metadata") or {}).get("name")
            epp = infer.epp_name_of(pod, pool_epps)
            if epp is not None:
                comp = "epp" if epp in epps else "epp-spare"
            elif name in members:
                comp = infer.component_of(pod, pool, ())
            else:
                continue
            by_comp.setdefault(comp, []).append(pod)
        for comp in ("epp", "epp-spare"):
            for pod in by_comp.get(comp) or []:
                epp_pods[(ns, str((pod.get("metadata") or {}).get("name")))] = (pool.id, comp)
        versions["pools"][pool.id] = _versions(by_comp)
        for comp in sorted(by_comp):
            if comp == "epp-spare":
                continue           # the sample is of the EPP that carries traffic
            pod = _sample(by_comp[comp])
            pname = str((pod.get("metadata") or {}).get("name"))
            for c in (pod.get("spec") or {}).get("containers") or []:
                cname = str(c.get("name"))
                argv = kube.logs_argv(settings, ns, pname, cname)
                r = call(argv, f"logs {pname}/{cname}")
                entry = {"pool": pool.id, "component": comp, "pod": pname, "container": cname,
                         "sample": LOG_SAMPLE, "tail_lines": kube.LOG_TAIL_LINES,
                         "limit_bytes": kube.LOG_LIMIT_BYTES}
                why = kube.LOGIN_EXPIRED if r is None else kube.why_failed(r)
                if why is None and not r.stdout.strip():
                    why = "empty reply"
                if comp not in vllm_info.NOT_SERVERS:
                    vrows.append(_vllm_row(
                        call, settings, cache, pool=pool.id, comp=comp, pod=pod, ns=ns,
                        container=cname, tail=None if why else r.stdout, now=out.captured_at,
                        may_read_start=workspace is not None))
                if why is not None:
                    out.not_collected.append(_nc(f"logs:{comp}/{pname}/{cname}", why, pool.id))
                    log_index.append(dict(entry, collected=False, why=why))
                    continue
                text = redact.scrub_text(r.stdout)
                data = text.encode("utf-8")[: kube.LOG_LIMIT_BYTES]
                rel = Path("logs") / pool.id / comp / f"{pname}.{cname}.log"
                files.atomic_write_bytes(staging / rel, data)
                log_index.append(dict(entry, collected=True, path=rel.as_posix(),
                                      bytes=len(data), lines=text.count("\n")))

    versions["epp_info"] = _epp_info(folder, epp_pods)
    versions["build_labels"] = ("not collected: kubectl shows an image's tag and digest, "
                                "not the labels inside it; only the registry has those")
    versions["supplied"] = _supplied(workspace)
    versions["vllm_info"] = sorted(vrows, key=lambda x: (x["pool"], x["component"], x["pod"],
                                                         x["container"]))
    if any(v for v in versions["pools"].values()):
        files.atomic_write_json(staging / "versions.json", versions, sort_keys=True)
    if log_index:
        files.atomic_write_json(staging / "logs" / "index.json", log_index, sort_keys=True)
    files.atomic_write_json(staging / COLLECT_LOG, outcome_doc(out, settings), sort_keys=True)
    _swap_in(staging, folder)
    if workspace is not None and json.dumps(cache, sort_keys=True) != cache_before:
        vllm_info.save(workspace, cache)
    return out


def _membership(replies: Mapping[tuple[str, str], Any], cluster: scope.Cluster,
                ns: str) -> list[dict[str, Any]]:
    """infer.membership for one namespace. A pool that shares it and
    declares no server_label gets the pods its own InferencePool selects
    (infer.selected_pods), as the pool twin does: with no label to tell
    them by, the saved InferencePool says which pods are the pool's."""
    pods = replies.get((ns, "pods"))
    found = infer.membership(pods, cluster, ns)
    for m in found:
        if m["value"]:
            continue
        names, words = infer.selected_pods(pods, cluster, cluster.pool(m["pool"]),
                                           replies.get((ns, "inferencepools")))
        if names:
            m["value"], m["from"] = names, f"its own InferencePool's selector ({words})"
    return found


def _vllm_row(call: Callable[[list[str], str], Optional[kube.Result]],
              settings: kube.KubeSettings, cache: dict[str, Any], *, pool: str, comp: str,
              pod: Mapping[str, Any], ns: str, container: str, tail: Optional[str],
              now: str, may_read_start: bool = True) -> dict[str, Any]:
    """The vLLM version of one server container: from its tail, from what
    an earlier day found for the same image, or from the start of its log
    (read once per new image, and per new pod or restart when an earlier
    read found nothing)."""
    pname = str((pod.get("metadata") or {}).get("name"))
    image = vllm_info.image_id(pod, container)
    row: dict[str, Any] = {"pool": pool, "component": comp, "pod": pname,
                           "container": container, "image_id": image, "version": None,
                           "commit": None, "tag": None, "line": None, "line_at": None,
                           "how": None, "read_on": None, "why": None}
    if not vllm_info.digest(image):
        return dict(row, why="the pod list gives no image digest for this container")
    hit = vllm_info.find(redact.scrub_text(tail)) if tail else None
    if hit:
        e = vllm_info.remember(cache, image, found=hit, how=vllm_info.HOW_TAIL, pod=pname,
                               container=container, read_on=now)
        return _vrow(row, e, vllm_info.HOW_TAIL)
    e = vllm_info.known(cache, image)
    if e:
        return _vrow(row, e, vllm_info.HOW_REMEMBERED)
    why = _read_start(call, settings, cache, pod=pod, ns=ns, container=container, image=image,
                      now=now, may_read_start=may_read_start)
    if isinstance(why, dict):
        return _vrow(row, why, vllm_info.HOW_START)
    # The log start is gone or says nothing: the image's own tag, for an
    # upstream vLLM image with a release tag.
    tag = vllm_info.from_tag(vllm_info.spec_image(pod, container))
    if tag:
        e = vllm_info.remember(cache, image, found=tag, how=vllm_info.HOW_TAG, pod=pname,
                               container=container, read_on=now)
        return _vrow(row, e, vllm_info.HOW_TAG)
    return dict(row, why=why)


def _read_start(call: Callable[[list[str], str], Optional[kube.Result]],
                settings: kube.KubeSettings, cache: dict[str, Any], *, pod: Mapping[str, Any],
                ns: str, container: str, image: str, now: str,
                may_read_start: bool) -> Any:
    """The version found at the start of the log (the cache entry, a dict),
    or why none was (text). Read once per new image, and per new pod or
    restart when an earlier read found nothing."""
    pname = str((pod.get("metadata") or {}).get("name"))
    if not may_read_start:
        return "no workspace to remember image versions in, so the log start is not read"
    run = vllm_info.pod_run(pod, container)
    if vllm_info.tried(cache, image, run):
        nf = cache["not_found"][vllm_info.digest(image)]
        return (f"no version line in this run's log start (read {nf.get('last')}); "
                "read again when a new pod or restart runs this image")
    r = call(kube.head_argv(settings, ns, pname, container), f"log start {pname}/{container}")
    why = kube.LOGIN_EXPIRED if r is None else kube.why_failed(r)
    if why is not None:
        return f"could not read the log start: {why}"
    hit = vllm_info.find(redact.scrub_text(r.stdout))
    if hit is None:
        why = (f"the first {kube.HEAD_LIMIT_BYTES} bytes of the log hold no vLLM version line "
               "(not a vLLM server, or the node rotated the log's start away)")
        vllm_info.remember_none(cache, image, run=run, why=why, read_on=now)
        return why
    return vllm_info.remember(cache, image, found=hit, how=vllm_info.HOW_START, pod=pname,
                              container=container, read_on=now)


def _vrow(row: dict[str, Any], e: Mapping[str, Any], how: str) -> dict[str, Any]:
    return dict(row, version=e["version"], commit=e.get("commit"), tag=e.get("tag"),
                line=e.get("line"), line_at=e.get("line_at"), how=how,
                read_on=e.get("read_on"))


def outcome_doc(out: Outcome, settings: kube.KubeSettings) -> dict[str, Any]:
    """collect.json: every call made (argv and how it ended, never what it
    returned), and what the snapshot record needs: not collected, forbidden,
    inferred values, changes to confirm."""
    return {"captured_at": out.captured_at, "context": settings.context,
            "namespaces": list(settings.namespaces), "calls": out.calls,
            "login_expired": out.login_expired, "setup_error": out.setup_error,
            "complete": out.complete, "not_collected": out.not_collected,
            "forbidden": out.forbidden, "inferred": out.inferred, "changes": out.changes}


def read_outcome(folder: Path) -> Optional[dict[str, Any]]:
    p = Path(folder) / COLLECT_LOG
    return json.loads(p.read_text(encoding="utf-8")) if p.is_file() else None


def _sample(pods: list[Mapping[str, Any]]) -> Mapping[str, Any]:
    """Ready and running first, then by name: the same pod each day if it lives."""
    def key(p: Mapping[str, Any]) -> tuple[int, str]:
        st = p.get("status") or {}
        ready = any(c.get("type") == "Ready" and c.get("status") == "True"
                    for c in st.get("conditions") or [])
        return (0 if ready and st.get("phase") == "Running" else 1,
                str((p.get("metadata") or {}).get("name")))
    return sorted(pods, key=key)[0]


def _versions(by_comp: Mapping[str, list[Mapping[str, Any]]]) -> dict[str, Any]:
    """component -> sorted unique (container, image, image digest)."""
    out: dict[str, Any] = {}
    for comp, pods in sorted(by_comp.items()):
        seen = set()
        for pod in pods:
            ids = {s.get("name"): s.get("imageID") for s in
                   (pod.get("status") or {}).get("containerStatuses") or []}
            for c in (pod.get("spec") or {}).get("containers") or []:
                seen.add((str(c.get("name")), str(c.get("image")), ids.get(c.get("name"))))
        out[comp] = [{"container": c, "image": i, "image_id": d} for c, i, d in sorted(
            seen, key=lambda t: (t[0], t[1], t[2] or ""))]
    return out


def _epp_info(folder: Path, epp_pods: Optional[Mapping[tuple[str, str], tuple[str, str]]] = None
              ) -> Any:
    """Each EPP pod's build info (llm_d_epp_info: commit and build_ref), from
    every saved reply that asked for it (one question a day per watched
    namespace, decision R7): a list of {namespace, pod, commit, build_ref,
    pool, component}, sorted. `pool` and `component` (epp or epp-spare) come
    from the day's pod list; a pod it does not place has them as None. No
    reply asked, or none came back ok: "not collected", with why."""
    p = folder / "replies" / "replies.jsonl"
    if not p.is_file():
        return "not collected: no saved replies"
    places = dict(epp_pods or {})
    rows: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    asked = failed = 0
    for line in p.read_text(encoding="utf-8").splitlines():
        if EPP_INFO_METRIC not in line:
            continue
        d = json.loads(line)
        if EPP_INFO_METRIC not in d.get("question", {}).get("query", ""):
            continue
        asked += 1
        if not d.get("ok"):
            failed += 1
            continue
        for r in ((d.get("body") or {}).get("data") or {}).get("result") or []:
            m = r.get("metric") or {}
            key = (str(m.get("namespace")), str(m.get("pod")), str(m.get("commit")),
                   str(m.get("build_ref")))
            pool, comp = places.get(key[:2], (None, None))
            rows[key] = {"namespace": m.get("namespace"), "pod": m.get("pod"),
                         "commit": m.get("commit"), "build_ref": m.get("build_ref"),
                         "pool": pool, "component": comp}
    if rows:
        return [rows[k] for k in sorted(rows)]
    if not asked:
        return (f"not collected: no saved reply asked for {EPP_INFO_METRIC} (the question "
                "is in the daily list from Nov 23 on, decision R7)")
    if failed == asked:
        return f"not collected: the {EPP_INFO_METRIC} question failed"
    return f"not collected: {EPP_INFO_METRIC} came back empty (no EPP reports it)"


def _supplied(workspace: Optional[Path]) -> Any:
    """Versions the owner supplied: workspace supplied-versions.yaml, a list
    of {component, value, date, note}. Each is a dated human-supplied fact."""
    if workspace is None:
        return []
    p = Path(workspace) / "supplied-versions.yaml"
    if not p.is_file():
        return []
    import yaml
    doc = yaml.safe_load(p.read_text(encoding="utf-8")) or []
    return [dict(x, supplied_by_owner=True) for x in doc if isinstance(x, Mapping)]


def _swap_in(staging: Path, folder: Path) -> None:
    for name in PARTS:
        src, dst = staging / name, folder / name
        if not src.exists():
            continue
        old = folder / f".{name}.old"
        if old.exists():
            shutil.rmtree(old) if old.is_dir() else old.unlink()
        if dst.exists():
            dst.rename(old)
        src.rename(dst)
        if old.exists():
            shutil.rmtree(old) if old.is_dir() else old.unlink()
    shutil.rmtree(staging)

"""Servers in no endpoint list (issue 177 step 3, Rule 2): their names and
the GPU-hours they held, from the day's stored raw series only.

A vLLM pod that is in no EPP's endpoint list gets no requests through any
router Ascender sees. The servers check names it in a footnote, not a card
(detectors/core/traffic/servers.py, `infer_servers`'s `unrouted`). Its GPU-hours
count as waste attributed to "unrouted", never to a pool.

The names and GPU-hours come from the raw series the recorder already
stores for every declared namespace (ascender/recorder/rawdata.py exports
each of stalls.RAW_INPUTS for the whole namespace), so nothing new is
asked of Prometheus:

    seen_pods(snapshot, namespaces)   {namespace: {pod}} from
                                      vllm:num_requests_running
    gpu_hours(snapshot, pods_by_ns)   ({namespace: {"gpus", "gpu_hours"}},
                                      why) from DCGM_FI_DEV_GPU_UTIL, by its
                                      exported_namespace and exported_pod
                                      labels (as rules/costdraft.py reads it)
    add_gpu(unrouted, snapshot)       the figures put into the servers
                                      check's `unrouted` block

GPU-hours of one GPU: its distinct 30 s steps with a point, times 30 s.
A day without the data says "not known", never 0. Reads stored files only.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Iterable, Mapping, Optional

from ascender import steps, windows as wr

VLLM_METRIC = "vllm:num_requests_running"
GPU_METRIC = "DCGM_FI_DEV_GPU_UTIL"
NO_GPU_DATA = "no stored GPU (DCGM) series for this day"


def seen_pods(snapshot: Path, namespaces: Iterable[str]) -> dict[str, set[str]]:
    """{namespace: {pod}}: the vLLM pods with a stored series that day, in
    the given namespaces. {} when the day stores no such series."""
    want = {str(n) for n in namespaces}
    out: dict[str, set[str]] = {}
    for rows in wr.Series(snapshot).chunks(steps.folder(VLLM_METRIC)):
        for lab, _pts in rows:
            ns, pod = lab.get("namespace") or "", lab.get("pod") or ""
            if ns in want and pod:
                out.setdefault(ns, set()).add(pod)
    return out


def gpu_hours(snapshot: Path, pods_by_ns: Mapping[str, Iterable[str]]
              ) -> tuple[Optional[dict[str, dict[str, Any]]], Optional[str]]:
    """({namespace: {"gpus", "gpu_hours"} or {"gpus": None, "gpu_hours":
    None, "gpu_why"}}, None), or (None, why) when the day stores no GPU
    series at all. A namespace where any of the pods has no GPU series is
    not known, never a sum that counts that pod as 0. Filtered by label, not by file name (a day that exports
    several namespaces qualifies its file names)."""
    want = {str(ns): {str(p) for p in pods} for ns, pods in pods_by_ns.items()}
    series = wr.Series(snapshot)
    if not series.files(steps.folder(GPU_METRIC)):
        return None, NO_GPU_DATA
    seen: dict[tuple[str, str, str], set[int]] = {}
    for rows in series.chunks(steps.folder(GPU_METRIC)):
        for lab, pts in rows:
            ns, pod = lab.get("exported_namespace") or "", lab.get("exported_pod") or ""
            if pod not in want.get(ns, ()):
                continue
            gpu = str(lab.get("gpu") or lab.get("UUID") or "")
            seen.setdefault((ns, pod, gpu), set()).update(
                int(float(t) // wr.STEP_S) for t, _v in pts)
    out: dict[str, dict[str, Any]] = {}
    for ns in sorted(want):
        mine = {k: v for k, v in seen.items() if k[0] == ns}
        if not mine:
            out[ns] = {"gpus": None, "gpu_hours": None,
                       "gpu_why": "none of these pods has a stored GPU (DCGM) series"}
            continue
        bare = sorted(want[ns] - {k[1] for k in mine})
        if bare:
            out[ns] = {"gpus": None, "gpu_hours": None,
                       "gpu_why": "no stored GPU (DCGM) series for pod " + ", ".join(bare)}
            continue
        out[ns] = {"gpus": len(mine),
                   "gpu_hours": round(sum(len(v) for v in mine.values()) * wr.STEP_S / 3600, 3)}
    return out, None


def add_gpu(unrouted: dict[str, Any], snapshot: Optional[Path]) -> dict[str, Any]:
    """Put the GPU figures into the servers check's `unrouted` block: each
    unrouted namespace's `gpus` and `gpu_hours` (or `gpu_why`), and the
    cluster-wide `gpu_hours` (the "unrouted" waste bucket; null with
    `gpu_why` when any part is not known). Never added to a pool's numbers."""
    nss = unrouted.get("namespaces") or {}
    pods = {ns: e.get("pods") or [] for ns, e in nss.items()
            if e.get("state") == "unrouted" and e.get("pods")}
    unknown = sorted(ns for ns, e in nss.items() if e.get("state") == "names_not_known")
    figures: Optional[dict[str, dict[str, Any]]] = {}
    why: Optional[str] = None
    if pods:
        if snapshot is None:
            figures, why = None, "no stored day to read GPU series from"
        else:
            figures, why = gpu_hours(snapshot, pods)
    for ns in pods:
        if figures is None:
            nss[ns].update(gpus=None, gpu_hours=None, gpu_why=why)
        else:
            nss[ns].update(figures[ns])
    missing = [ns for ns in pods if nss[ns].get("gpu_hours") is None]
    if unknown:
        unrouted.update(gpu_hours=None, gpu_why="the pods in no endpoint list are not known in "
                                                "namespace " + ", ".join(unknown))
    elif missing:
        unrouted.update(gpu_hours=None, gpu_why="GPU-hours not known in namespace "
                                                + ", ".join(sorted(missing)))
    else:
        unrouted.update(gpu_hours=round(sum(float(nss[ns]["gpu_hours"]) for ns in pods), 3),
                        gpu_why=None)
    return unrouted

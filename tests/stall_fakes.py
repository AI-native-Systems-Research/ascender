"""A made-up workspace for the step reader and stall check tests. No real
names: pool `oak` in namespace `oak-serving`, served by EPP `oak-epp`, with
vLLM servers `oak-decode-1`, `oak-prefill-1` and so on. Built on
tier_fakes.py's helpers."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Iterable, Mapping, Optional

import tier_fakes as tf
from ascender import steps as st
from ascender import windows as wr

POOL, NS, EPP, DAY = tf.POOL, tf.NS, tf.EPP, tf.DAY
H = 3600


def hms(text: str) -> int:
    """'03:10:30' as seconds after midnight."""
    h, m, *s = (int(x) for x in text.split(":"))
    return h * 3600 + m * 60 + (s[0] if s else 0)


def write_workspace(ws: Path, day: str = DAY, epps: Iterable[str] = (EPP,)) -> None:
    tf.write_cluster(ws)
    tf.write_verdict(ws, day, list(epps))


class Server:
    """One made-up vLLM server: its series as functions of the seconds after
    midnight. `gone(t)` True: no point at t (a gap, or not there yet)."""

    def __init__(self, pod: str, role: str = "decode", *, start: float = 0,
                 end: float = 86400, running: Callable[[float], float] = lambda t: 4.0,
                 gen: Callable[[float], float] = lambda t: 100.0,
                 prompt: Callable[[float], float] = lambda t: 0.0,
                 waiting: Callable[[float], float] = lambda t: 0.0,
                 kv: Callable[[float], float] = lambda t: 0.3,
                 gone: Callable[[float], bool] = lambda t: False,
                 resets: Iterable[float] = (), up: Optional[Callable[[float], float]] = None,
                 engine: Optional[str] = None, instance: Optional[str] = None,
                 role_label: bool = True) -> None:
        self.pod, self.role, self.start, self.end = pod, role, start, end
        self.running, self.gen, self.prompt, self.waiting, self.kv = running, gen, prompt, \
            waiting, kv
        self.gone, self.resets, self.up, self.engine = gone, sorted(resets), up, engine
        self.instance = instance or f"10.0.0.{sum(map(ord, pod)) % 200 + 1}:8000"
        self.role_label = role_label

    def labels(self, **more: str) -> dict[str, str]:
        lab = {"namespace": NS, "pod": self.pod, "instance": self.instance, "model_name": "m"}
        if self.role_label:
            lab["llm_d_ai_role"] = self.role
        if self.engine is not None:
            lab["engine"] = self.engine
        return dict(lab, **more)

    def times(self) -> list[float]:
        out, t = [], self.start
        while t < self.end:
            if not self.gone(t):
                out.append(t)
            t += wr.STEP_S
        return out

    def gauge(self, f: Callable[[float], float], day: str) -> list[tuple[float, float]]:
        t0 = wr.day_start(day)
        return [(t0 + t, float(f(t))) for t in self.times()]

    def counter(self, rate: Callable[[float], float], day: str) -> list[tuple[float, float]]:
        """A point at each time the server is there; it rises by rate(t) each
        step it is there, and starts from 0 again at each reset."""
        t0 = wr.day_start(day)
        out, total, resets = [], 0.0, list(self.resets)
        for t in self.times():
            while resets and t >= resets[0]:
                total = 0.0
                resets.pop(0)
            out.append((t0 + t, total))
            total += rate(t)
        return out


def write_day(ws: Path, servers: Iterable[Server], *, day: str = DAY,
              errors: Optional[Callable[[float], float]] = None,
              ready: Optional[Callable[[float], float]] = None,
              stale: Optional[Callable[[float], float]] = None,
              with_up: bool = True, epps: Iterable[str] = (EPP,)) -> None:
    write_workspace(ws, day, epps)
    servers = list(servers)
    rows: dict[str, list] = {}
    for s in servers:
        rows.setdefault("vllm_num_requests_running", []).append(
            (s.labels(), s.gauge(s.running, day)))
        rows.setdefault("vllm_num_requests_waiting_by_reason", []).append(
            (s.labels(reason="capacity"), s.gauge(s.waiting, day)))
        rows.setdefault("vllm_kv_cache_usage_perc", []).append((s.labels(), s.gauge(s.kv, day)))
        rows.setdefault("vllm_generation_tokens_total", []).append(
            (s.labels(), s.counter(s.gen, day)))
        rows.setdefault("vllm_prompt_tokens_total", []).append(
            (s.labels(), s.counter(s.prompt, day)))
        if with_up:
            up = s.up or (lambda t: 1.0)
            t0 = wr.day_start(day)
            pts, t = [], s.start
            while t < s.end:
                pts.append((t0 + t, float(0.0 if s.gone(t) and s.up is None else up(t))))
                t += wr.STEP_S
            rows.setdefault("up", []).append(
                ({"namespace": NS, "pod": s.pod, "instance": s.instance, "job": "vllm"}, pts))
    for metric, r in rows.items():
        tf.write_series(ws, day, metric, r)
    lab = tf.epp_labels()
    if errors is not None:
        tf.write_series(ws, day, "llm_d_epp_request_error_total",
                        [tf.counter(day, lab, errors)])
        tf.write_series(ws, day, "llm_d_epp_request_total",
                        [tf.counter(day, lab, lambda t: 50.0)])
    if ready is not None:
        tf.write_series(ws, day, "llm_d_epp_ready_endpoints", [tf.gauge(day, lab, ready)])
    if stale is not None:
        tf.write_series(ws, day, "llm_d_epp_flow_control_stale_endpoints",
                        [tf.gauge(day, lab, stale)])


def between(a: str, b: str) -> Callable[[float], bool]:
    lo, hi = hms(a), hms(b)
    return lambda t: lo <= t < hi


def pods_json(ws: Path, pods: Mapping[str, Mapping[str, Any]], day: str = DAY) -> Path:
    """cluster-config/<ns>/pods.json: pod -> {finished, reason, exit, node, ip}."""
    items = []
    for name, p in sorted(pods.items()):
        cs = {"name": "vllm", "restartCount": p.get("restarts", 1), "lastState": {}}
        if p.get("finished"):
            cs["lastState"] = {"terminated": {"reason": p.get("reason", "Error"),
                                              "exitCode": p.get("exit", 1),
                                              "startedAt": p.get("started", f"{day}T00:00:00Z"),
                                              "finishedAt": p["finished"]}}
        items.append({"metadata": {"name": name, "namespace": NS},
                      "spec": {"nodeName": p.get("node", "node-7"),
                               "containers": [{"name": "vllm", "livenessProbe": {
                                   "periodSeconds": 10, "failureThreshold": 3}}]},
                      "status": {"phase": "Running", "podIP": p.get("ip", "10.1.2.3"),
                                 "containerStatuses": [cs]}})
    path = ws / "snapshots" / day / "cluster-config" / NS / "pods.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"items": items}), encoding="utf-8")
    return path


def events_json(ws: Path, events: list[Mapping[str, Any]], day: str = DAY) -> None:
    path = ws / "snapshots" / day / "cluster-config" / NS / "events.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"items": list(events)}), encoding="utf-8")


def log_tail(ws: Path, component: str, pod: str, lines: list[str], day: str = DAY,
             container: str = "vllm") -> None:
    rel = f"logs/{POOL}/{component}/{pod}.{container}.log"
    snap = ws / "snapshots" / day
    (snap / rel).parent.mkdir(parents=True, exist_ok=True)
    (snap / rel).write_text("\n".join(lines) + "\n", encoding="utf-8")
    idx = snap / "logs" / "index.json"
    doc = json.loads(idx.read_text(encoding="utf-8")) if idx.is_file() else []
    doc.append({"pool": POOL, "component": component, "pod": pod, "container": container,
                "collected": True, "path": rel})
    idx.write_text(json.dumps(doc), encoding="utf-8")


def not_collected(ws: Path, entries: list[Mapping[str, str]], day: str = DAY) -> None:
    p = ws / "snapshots" / day / "not_collected.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps(list(entries)), encoding="utf-8")


def stamp(day: str, hhmmss: str) -> str:
    return f"{day}T{hhmmss}Z"


__all__ = ["Server", "write_day", "between", "hms", "pods_json", "events_json", "log_tail",
           "not_collected", "stamp", "st"]

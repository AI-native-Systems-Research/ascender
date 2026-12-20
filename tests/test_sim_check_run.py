"""The pool twin's check (ascender/sim/check.py, ascender/sim/blisrun.py,
`ascender sim check`; issue #209, phase 5).

Everything is made up and lives under tmp_path: a workspace with pool
`pool-a`, a finding with a study folder, a made-up twin and traffic in its
twin/ folder, one saved day of made-up series, and a fake `blis`
(tests/blis_fakes.py) that writes made-up Result rows. No workspace is
read. The real binary runs only in the opt-in test at the end, which
skips unless $ASCENDER_BLIS_BINARY names it.
"""
from __future__ import annotations

import gzip
import io
import json
import math
import os
import subprocess
import threading
import time
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest
import yaml

from ascender import cli, inbox, standing_rule as SR, windows as wr
from ascender.cases import stages, store
from ascender.sim import blisrun as BR, check as CK, traffic as TR, twin as T
from blis_fakes import make_fake_blis, make_twin, pin_fake

DAY, CASE, NS = "2026-01-10", "pool-a-20260110-x", "ns-a"
T0 = wr.day_start(DAY)
H = 3600
INF = math.inf
SERVERS = [{"namespace": NS, "pod": f"pool-a-vllm-{x}"} for x in ("0", "1")]
CLUSTER = {"cluster_id": "c1",
           "pools": [{"id": "pool-a", "namespace": NS, "gpu_type": "chip-y"}],
           "epps": [{"name": "pool-a-epp", "pool": "pool-a", "role": "active", "since": None}]}


def at(hhmm):
    h, m = hhmm.split(":")
    return T0 + int(h) * H + int(m) * 60


def rate_at(t):
    """The made-up request rate (per second) of the window that holds t:
    0.1, 0.2, 0.3, 0.4, then again."""
    k = int((t - T0) // 300)
    return 0.1 * (1 + k % 4)


def counter(per_step, start=0, end=24 * H, base=0.0):
    pts, v, t = [], base, start
    while t < end:
        pts.append((T0 + t, v))
        v += per_step(T0 + t)
        t += 30
    return pts


def hist(lab, per_step_cum):
    edges = sorted(per_step_cum(T0))
    return [(dict(lab, le="+Inf" if math.isinf(le) else f"{le:g}"),
             counter(lambda t, le=le: per_step_cum(t)[le])) for le in edges]


class Ws:
    """A made-up workspace with a finding, its twin and traffic, and a day."""

    def __init__(self, tmp, monkeypatch, *, parts=(("09:00", 12, 12),), servers=None):
        self.tmp = tmp
        self.ws = tmp / "ws"
        self.ws.mkdir()
        self.cluster = json.loads(json.dumps(CLUSTER))
        self.write_cluster()
        q = store.LocalWorkQueue(self.ws)
        c = store.new_case(case_id=CASE, cluster_id="c1", pool_id="pool-a", namespace=NS,
                           title="Made-up finding", cause_label="x-cause",
                           baseline={"snapshot_id": DAY, "note": "made up"},
                           goal={"goal_id": None, "priority": 1, "why": None},
                           opened_by="test", opened_from="signals")
        c["studies"] = [{"slug": "s1", "path": "studies/s1"}]
        q.save(c)
        self.study = self.ws / "studies" / "s1"
        self.study.mkdir(parents=True)
        self.twin = self.study / "twin"
        self.snap = self.ws / "snapshots" / DAY
        (self.snap / "verdict").mkdir(parents=True)
        (self.snap / "verdict" / "summary.json").write_text(json.dumps(
            {"pools": {"pool-a": {"epps_in_use": ["pool-a-epp"]}}}))
        self.binary = make_fake_blis(tmp)
        pin_fake(monkeypatch, self.binary)
        self.log = tmp / "blis.log"
        monkeypatch.setenv("FAKE_BLIS_LOG", str(self.log))
        monkeypatch.delenv("FAKE_BLIS_RUN", raising=False)
        self.make_twin(servers or {"colocated": {"count": 2}})
        self.parts = parts
        self.make_traffic(parts)
        self.config()

    def write_cluster(self):
        (self.ws / "cluster.yaml").write_text(yaml.safe_dump(self.cluster))

    def tolerance(self, tol):
        self.cluster.setdefault("guide", {})["sim_tolerance"] = tol
        self.write_cluster()

    def case(self):
        return store.LocalWorkQueue(self.ws).get(CASE)

    def make_twin(self, servers):
        make_twin(self.twin, flags={"--num-instances": 2})
        (self.twin / T.RECORD).write_text(json.dumps({
            "schema": T.SCHEMA, "case_id": CASE, "pool_id": "pool-a", "day": DAY,
            "config_day": DAY, "servers": servers, "check": {"valid": True}}))

    def make_traffic(self, parts):
        """parts: (start HH:MM, warm-up windows, scored windows), in order."""
        t0 = at(parts[0][0])
        lw, rows, recparts = [], [], []
        for start, warm, scored in parts:
            s0 = at(start)
            recparts.append({"start": start, "start_us": int((s0 - t0) * 1e6),
                             "windows": warm + scored})
            for i in range(warm + scored):
                s = s0 + i * 300
                r = round(rate_at(s), 6)
                lw.append({"start_us": int((s - t0) * 1e6), "end_us": int((s + 300 - t0) * 1e6),
                           "trace_rate": r})
                rows.append({"start": TR._hhmm(s), "end": TR._hhmm(s + 300),
                             "warm_up": i < warm, "requests": math.ceil(r * 300 - 1e-9)})
        doc = {"version": "2", "aggregate_rate": 0.0, "clients": [{
            "id": "replay", "rate_fraction": 1.0, "arrival": {"process": "poisson"},
            "input_distribution": {"type": "empirical", "params": {"100": 1.0}},
            "output_distribution": {"type": "empirical", "params": {"50": 1.0}},
            "lifecycle": {"windows": lw}}]}
        assert TR.problems(doc) == []
        (self.twin / TR.TRAFFIC).write_text(yaml.safe_dump(doc, sort_keys=False))
        (self.twin / TR.RECORD).write_text(json.dumps({
            "schema": TR.SCHEMA, "case_id": CASE, "pool_id": "pool-a", "day": DAY,
            "span": {"start": parts[0][0], "parts": recparts},
            "requests": sum(r["requests"] for r in rows),
            "prefix": {"group": "shared-prefix", "length": 30, "hit_rate": 0.3},
            "windows": rows}))

    def config(self):
        def pod(name, app=None):
            labels = {"app": "pool-a"}
            if app:
                labels["app.kubernetes.io/name"] = app
            return {"metadata": {"name": name, "labels": labels}, "status": {"phase": "Running"}}
        f = self.snap / "cluster-config" / NS
        f.mkdir(parents=True)
        (f / "pods.json").write_text(json.dumps({"items": [
            pod(f"pool-a-vllm-{i}") for i in range(2)] + [pod("pool-a-epp-0", "pool-a-epp")]}))
        (f / "deployments.json").write_text(json.dumps({"items": []}))
        (f / "configmaps.json").write_text(json.dumps({"items": []}))

    def series(self, folder, rows):
        p = self.snap / "series" / folder / f"0000.{NS}.json.gz"
        p.parent.mkdir(parents=True, exist_ok=True)
        body = {"status": "success", "data": {"resultType": "matrix", "result": [
            {"metric": lab, "values": [[t, str(v)] for t, v in pts]} for lab, pts in rows]}}
        p.write_bytes(gzip.compress(json.dumps({"body": body}).encode()))

    def measured(self, ttft=True, tpot="vllm_request_time_per_output_token_seconds_bucket"):
        """Made-up series of the pool's two servers. Each 30 s step has 10
        requests; the share under 100 ms falls as the rate rises, so TTFT
        rises and falls with the rate, as the fake's does."""
        def ttft_cum(t):
            under = 10.0 - 20 * rate_at(t)          # 8, 6, 4, 2 of 10
            return {0.1: under, 0.25: 10.0, INF: 10.0}

        def tpot_cum(t):
            return {0.01: 0.0, 0.025: 10.0 - 20 * rate_at(t), 0.1: 10.0, INF: 10.0}
        if ttft:
            self.series("vllm_time_to_first_token_seconds_bucket",
                        [r for s in SERVERS for r in hist(s, ttft_cum)])
        if tpot:
            self.series(tpot, [r for s in SERVERS for r in hist(s, tpot_cum)])
        # 50 tokens a request, the rate split over two servers: 50 x rate tok/s in all.
        self.series("vllm_generation_tokens_total",
                    [(s, counter(lambda t: 30 * rate_at(t) * 50 / 2)) for s in SERVERS])
        self.series("vllm_num_requests_waiting",
                    [(s, [(T0 + t, 2 * rate_at(T0 + t)) for t in range(0, 24 * H, 30)])
                     for s in SERVERS])
        return self

    def run(self, **kw):
        return CK.run(self.ws, CASE, binary=self.binary, by="test", **kw)

    def calls(self):
        if not self.log.is_file():
            return []
        return [json.loads(x) for x in self.log.read_text().splitlines()]


@pytest.fixture
def w(tmp_path, monkeypatch):
    return Ws(tmp_path, monkeypatch)


def _cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


# --------------------------------------------------------------------------- #
# Small numbers
# --------------------------------------------------------------------------- #


def test_percentile_reads_between_the_sorted_values():
    assert CK.percentile([], 0.5) is None
    assert CK.percentile([3.0], 0.9) == 3.0
    assert CK.percentile([4.0, 1.0, 3.0, 2.0], 0.5) == 2.5
    assert CK.percentile([0.0, 10.0], 0.9) == pytest.approx(9.0)


def test_spearman_ranks_ties_by_their_mean():
    assert CK.spearman([1, 2, 3, 4], [10, 20, 30, 40]) == pytest.approx(1.0)
    assert CK.spearman([1, 2, 3, 4], [4, 3, 2, 1]) == pytest.approx(-1.0)
    assert CK.spearman([1, 1, 2, 2], [5, 5, 6, 6]) == pytest.approx(1.0)
    assert CK.spearman([1, 2, 3], [7, 7, 7]) is None
    assert CK._ranks([5, 1, 5, 2]) == [3.5, 1.0, 3.5, 2.0]


def test_a_score_needs_enough_windows_for_a_shape():
    sc = CK.score([100.0, 200.0, 300.0], [110.0, 180.0, 330.0])
    assert sc["level"] == pytest.approx(0.1) and sc["bias"] == pytest.approx(0.1)
    assert sc["shape"] is None and "needs at least 6" in sc["shape_why"]
    flat = CK.score([5.0] * 8, [float(x) for x in range(8)])
    assert flat["shape"] is None and "same in every window" in flat["shape_why"]
    zero = CK.score([0.0, None, 0.0], [1.0, 2.0, None])
    assert zero["level"] is None and "measured value above 0" in zero["level_why"]
    none = CK.score([None, None], [1.0, 2.0])
    assert none["level"] is None and "no window has both" in none["level_why"]


def test_the_check_is_as_good_as_its_worst_measure():
    sc = CK.scores({"a": {"level": 0.1, "shape": 0.9}, "b": {"level": 0.4, "shape": 0.95},
                    "c": {"level": None, "shape": None, "why": "not saved"}})
    assert (sc["level"], sc["level_measure"]) == (0.4, "b")
    assert (sc["shape"], sc["shape_measure"]) == (0.9, "a")
    assert sc["not_scored"] == {"c": "not saved"}
    assert sc["latency_not_compared"] == ["TTFT", "time per output token"]
    sc = CK.scores({"ttft_p90": {"level": 0.1, "shape": 0.9},
                    "tpot_p50": {"level": None, "shape": None, "why": "not saved"},
                    "tpot_p90": {"level": 0.2, "shape": None}})
    assert sc["latency_not_compared"] == []


def test_the_judge_uses_the_owner_s_tolerance_and_never_a_default():
    sc = {"level": 0.2, "level_measure": "ttft_p90", "shape": 0.8, "shape_measure": "waiting",
          "latency_not_compared": []}
    no = {"set": False, "level": None, "shape": None, "problem": None}
    assert CK.judge(sc, no)[0] == "waits"
    tol = {"set": True, "level": 0.25, "shape": 0.7}
    assert CK.judge(sc, tol)[0] == "passed"
    out, why = CK.judge(dict(sc, level=0.3), tol)
    assert out == "failed" and "level 30% (ttft_p90) is over 25%" in why
    out, why = CK.judge(dict(sc, shape=0.5), tol)
    assert out == "failed" and "shape 0.50 (waiting) is under 0.7" in why
    out, why = CK.judge(dict(sc, shape=None), tol)
    assert out == "waits" and "shape could not be scored" in why
    assert CK.judge(dict(sc, level=None), tol)[0] == "not-scored"
    # Throughput and waiting alone never pass a twin: with no TTFT or no time
    # per output token compared, the owner judges it.
    out, why = CK.judge(dict(sc, latency_not_compared=["TTFT", "time per output token"]), tol)
    assert out == "waits" and "no TTFT and no time per output token measure" in why
    out, why = CK.judge(dict(sc, latency_not_compared=["TTFT"]), tol)
    assert out == "waits" and "no TTFT measure could be compared" in why
    # Scores that do not say which were compared are not passed either.
    sc.pop("latency_not_compared")
    assert CK.judge(sc, tol)[0] == "waits"


# --------------------------------------------------------------------------- #
# The tolerance in cluster.yaml
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("tol, problem", [
    (None, None),
    ({"level": 0.25, "shape": 0.7}, None),
    ("tight", "must be a mapping"),
    ({"level": 0.25}, "has no shape"),
    ({"level": 0.25, "shape": 0.7, "levels": 1}, "only level and shape"),
    ({"level": -0.1, "shape": 0.7}, "a share of 0 or more"),
    ({"level": 0.25, "shape": 1.5}, "from -1 to 1"),
    ({"level": "a lot", "shape": 0.7}, "give a number"),
    ({"level": True, "shape": 0.7}, "give a number"),
])
def test_the_tolerance_is_read_and_checked(w, tol, problem):
    if tol is not None:
        w.tolerance(tol)
    got = SR.sim_tolerance(w.ws)
    if tol is None:
        assert got == {"set": False, "level": None, "shape": None, "problem": None}
        assert SR.tolerance_text(got) == "no tolerance set"
    elif problem is None:
        assert got == {"set": True, "level": 0.25, "shape": 0.7, "problem": None}
        assert SR.tolerance_text(got) == ("level error up to 25%, shape (rank correlation) at "
                                          "least 0.7")
    else:
        assert got["set"] is False and problem in got["problem"]
        assert got["problem"] in SR.tolerance_text(got)


# --------------------------------------------------------------------------- #
# The run
# --------------------------------------------------------------------------- #


def test_the_check_runs_five_seeds_one_at_a_time_and_asks_the_owner(w):
    res = w.measured().run()
    doc = res["doc"]
    # Five runs, one per seed, each with the run flags, the traffic, the
    # seed and a horizon: the traffic's 2 hours plus 10 minutes to drain.
    runs = [c for c in w.calls() if c[:1] == ["run"]]
    assert [c[c.index("--seed") + 1] for c in runs] == ["1", "2", "3", "4", "5"]
    horizon = str((2 * H + BR.DRAIN_S) * 1_000_000)
    for c in runs:
        assert c[c.index("--scenarios") + 1] == str(w.twin.resolve())
        assert c[c.index("--scenario") + 1] == "scenario.yaml"
        assert c[c.index("--num-instances") + 1] == "2"
        assert c[c.index("--workload-spec") + 1] == str((w.twin / TR.TRAFFIC).resolve())
        assert c[c.index("--horizon") + 1] == horizon
        assert "--check" not in c and "--replications" not in c
    assert doc["seeds"] == [1, 2, 3, 4, 5] and doc["horizon_us"] == int(horizon)
    assert [r["seed"] for r in doc["runs"]] == [1, 2, 3, 4, 5]
    # The Results are read, then removed; BLIS's logs stay.
    left = sorted(p.name for p in (w.twin / CK.RUNS_DIR).iterdir())
    assert left == [f"blis-seed-{s}.log" for s in range(1, 6)]
    # Only the 12 problem windows are scored; the 12 warm-up windows are not.
    assert doc["windows"]["scored"] == 12 and doc["windows"]["warm_up"] == 12
    ttft = doc["metrics"]["ttft_p50"]
    assert [x["start"] for x in ttft["windows"]][:2] == ["10:00", "10:05"]
    # 10:00 has rate 0.1 (window 120 of the day): the fake's TTFT is 100 + 2 +
    # seed ms; the median seed is 3, the range seeds 1 to 5.
    first = ttft["windows"][0]
    assert (first["simulated"], first["low"], first["high"], first["seeds"]) == (
        105.0, 103.0, 107.0, 5)
    # Measured: 8 of 10 under 100 ms, the rest up to 250: p50 = 0.1 x 5/8 s.
    assert first["measured"] == pytest.approx(62.5)
    # Both rise and fall with the rate in the same windows.
    assert ttft["shape"] == pytest.approx(1.0)
    assert ttft["measured_from"]["metric"] == "vllm:time_to_first_token_seconds"
    thr = doc["metrics"]["throughput"]
    assert thr["windows"][0]["measured"] == pytest.approx(5.0)
    assert thr["windows"][0]["simulated"] == pytest.approx(5.0, rel=0.05)
    assert thr["level"] < 0.05
    wait = doc["metrics"]["waiting"]
    assert wait["windows"][0]["measured"] == pytest.approx(0.4)
    # 30 requests x 5 ms of scheduling delay over 300 s.
    assert wait["windows"][0]["simulated"] == pytest.approx(30 * 0.005 / 300, rel=0.01)
    assert doc["scores"]["level"] == max(m["level"] for m in doc["metrics"].values())
    # No tolerance: the check waits, and the owner is asked once.
    assert doc["outcome"] == "waits" and doc["decided_by"] is None
    assert "no tolerance set" in doc["why"]
    assert doc["known_gaps"][0].startswith("BLIS v0.26.0 ignores a client's prefix_group")
    assert "simulated TTFT being high" in doc["known_gaps"][0]
    assert "hit rate over the span was 30%" in doc["known_gaps"][0]
    asked = res["asked"]
    assert asked["state"] == "asked" and asked["key"] == f"twin:check:{doc['check_id']}"
    item = inbox.read_item(inbox.inbox_dir(w.ws) / f"{asked['item']}.md")
    assert item["kind"] == "blind-spot" and item["case_id"] == CASE
    text = (inbox.inbox_dir(w.ws) / f"{asked['item']}.md").read_text()
    assert "Answer the value `pass` or `fail`" in text and "prefix_group" in text
    assert "studies/s1/twin/check.json" in text
    case = w.case()
    assert case["blind_spots"][-1]["key"] == asked["key"]
    # check.json and one line in sim/checks.jsonl.
    on_disk = json.loads((w.twin / CK.CHECK).read_text())
    assert on_disk["check_id"] == doc["check_id"] and on_disk["asked"] == asked
    (line,) = CK.read_log(w.ws)
    assert line["check_id"] == doc["check_id"] and line["outcome"] == "waits"
    assert line["pool_id"] == "pool-a" and line["windows"] == 12
    assert line["measures"]["ttft_p50"]["shape"] == pytest.approx(1.0)
    assert CK.current(w.twin)[0]["check_id"] == doc["check_id"]


def test_a_second_run_waits_on_the_same_question_and_logs_the_check_once(w):
    w.measured()
    first = w.run()
    again = w.run()
    assert again["doc"]["check_id"] == first["doc"]["check_id"]
    assert again["asked"] == dict(first["asked"], state="waits")
    assert len(CK.read_log(w.ws)) == 1
    assert len(w.case()["blind_spots"]) == 1


def test_the_owner_s_answer_decides_a_check_that_waits(w):
    w.measured()
    doc = w.run()["doc"]
    key = CK.fact_key(doc["check_id"])
    stages.supply_value(w.ws, CASE, key=key, choice="supply", value="pass", who="Avery",
                        source="chat")
    assert CK.outcome(w.case(), doc) == {"outcome": "passed", "by": "owner",
                                         "why": "Avery judged that the twin matches"}
    again = w.run()
    assert again["doc"]["outcome"] == "passed" and again["doc"]["decided_by"] == "owner"
    assert again["asked"] is None
    stages.supply_value(w.ws, CASE, key=key, choice="supply", value="maybe", who="Avery",
                        source="chat")
    now = CK.outcome(w.case(), doc)
    assert now["outcome"] == "waits" and "('maybe') is not pass or fail" in now["why"]
    stages.supply_value(w.ws, CASE, key=key, choice="unknown", who="Avery", source="chat")
    assert CK.outcome(w.case(), doc)["outcome"] == "failed"


def test_the_tolerance_passes_or_fails_the_check_without_asking(w):
    w.measured()
    w.tolerance({"level": 100.0, "shape": -1.0})
    res = w.run()
    assert res["doc"]["outcome"] == "passed" and res["doc"]["decided_by"] == "tolerance"
    assert res["asked"] is None and not w.case()["blind_spots"]
    w.tolerance({"level": 0.0, "shape": 1.0})
    res = w.run()
    assert res["doc"]["outcome"] == "failed" and "is over 0%" in res["doc"]["why"]
    # The check's inputs did not change, so it is the same check: logged once.
    assert len(CK.read_log(w.ws)) == 1


def test_a_changed_traffic_file_makes_check_json_stale(w):
    w.measured().run()
    (w.twin / TR.TRAFFIC).write_text((w.twin / TR.TRAFFIC).read_text() + "# changed\n")
    doc, why = CK.current(w.twin)
    assert doc is None and "changed since check.json was written" in why
    doc2 = w.run()["doc"]
    assert CK.current(w.twin)[0]["check_id"] == doc2["check_id"]
    assert len(CK.read_log(w.ws)) == 2


def test_a_measure_not_saved_is_not_scored_and_says_why(w):
    w.measured(ttft=False, tpot="vllm_time_per_output_token_seconds_bucket")
    w.tolerance({"level": 100.0, "shape": -1.0})
    res = w.run()
    doc = res["doc"]
    t = doc["metrics"]["ttft_p50"]
    assert t["level"] is None and "vllm:time_to_first_token_seconds: none saved" in t["why"]
    assert "ttft_p50" in doc["scores"]["not_scored"]
    tp = doc["metrics"]["tpot_p50"]
    assert tp["measured_from"]["metric"] == "vllm:time_per_output_token_seconds"
    assert "not each request's mean" in tp["measured_from"]["note"]
    assert any("not each request's mean" in g for g in doc["known_gaps"])
    assert doc["scores"]["level"] is not None
    # No TTFT was compared, so the tolerance does not pass the twin: the
    # owner is asked, and the question says TTFT was not compared.
    assert doc["scores"]["latency_not_compared"] == ["TTFT"]
    assert doc["outcome"] == "waits" and doc["decided_by"] is None
    assert "no TTFT measure could be compared" in doc["why"]
    text = (inbox.inbox_dir(w.ws) / f"{res['asked']['item']}.md").read_text()
    assert "TTFT p50: not compared" in text and "no TTFT measure could be compared" in text


def test_no_latency_measure_means_the_tolerance_never_passes_the_twin(w):
    """Throughput nearly matches by construction (the traffic is rebuilt
    from the same day), so throughput and waiting alone never pass a twin."""
    w.measured(ttft=False, tpot=None)
    w.tolerance({"level": 100.0, "shape": -1.0})
    doc = w.run()["doc"]
    assert doc["metrics"]["throughput"]["level"] is not None
    assert doc["metrics"]["waiting"]["level"] is not None
    assert doc["scores"]["latency_not_compared"] == ["TTFT", "time per output token"]
    assert doc["outcome"] == "waits" and doc["decided_by"] is None
    assert "no TTFT and no time per output token measure" in doc["why"]
    assert w.case()["blind_spots"][-1]["key"] == CK.fact_key(doc["check_id"])


def test_a_prefill_decode_twin_does_not_compare_the_waiting_queue(tmp_path, monkeypatch):
    w = Ws(tmp_path, monkeypatch, servers={"prefill": {"count": 1}, "decode": {"count": 1}})
    doc = w.measured().run()["doc"]
    assert doc["metrics"]["waiting"]["level"] is None
    assert "prefill and decode servers" in doc["metrics"]["waiting"]["why"]
    assert any("decode servers' own" in g for g in doc["known_gaps"])


def test_a_span_of_two_parts_maps_each_part_to_its_own_time(tmp_path, monkeypatch):
    w = Ws(tmp_path, monkeypatch, parts=(("08:00", 2, 3), ("14:00", 2, 4)))
    doc = w.measured().run()["doc"]
    ttft = doc["metrics"]["ttft_p50"]["windows"]
    assert [x["start"] for x in ttft] == ["08:10", "08:15", "08:20",
                                          "14:10", "14:15", "14:20", "14:25"]
    # Each window's simulated TTFT is its own rate's: the fake's rows of
    # the second part arrive 6 hours after BLIS time 0.
    for x in ttft:
        r = rate_at(at(x["start"]))
        assert x["simulated"] == pytest.approx(100 + 20 * r + 3), x
    assert doc["horizon_us"] == int((6 * H + 30 * 60 + BR.DRAIN_S) * 1e6)


def test_seed_values_put_each_row_in_its_window():
    wins = [{"start": at("10:00"), "end": at("10:05")}, {"start": at("10:05"),
                                                          "end": at("10:10")}]
    t0 = at("09:00")
    rows = [
        # arrives 10:00:10, first token 1 s later, ends 9 s after that
        {"arrival_us": int(3610e6), "ttft_us": 1_000_000, "tpot_us": 100_000.0,
         "ended_us": int(3620e6), "output_tokens": 90, "scheduling_delay_us": 2_000_000,
         "gateway_queue_delay_us": 1_000_000, "fate": "completed"},
        # arrives 10:04:57, 2 s in the router's queue, first scheduled 4 s
        # after it arrived: it waited at the server 10:04:59-10:05:01
        {"arrival_us": int(3897e6), "scheduling_delay_us": 4_000_000,
         "gateway_queue_delay_us": 2_000_000, "fate": "dropped", "output_tokens": 0},
        # arrives 10:04:58: its tokens fall in both windows
        {"arrival_us": int(3898e6), "ttft_us": 1_000_000, "ended_us": int(3909e6),
         "output_tokens": 100, "fate": "completed"},
        # in the warm-up: counted nowhere
        {"arrival_us": int(10e6), "ttft_us": 5, "output_tokens": 1, "fate": "completed"},
        # still queued at the horizon, from 10:06:40
        {"arrival_us": int(4000e6), "fate": "queued_at_horizon", "ended_us": int(4100e6),
         "output_tokens": 0},
    ]
    v = CK.seed_values(rows, t0=t0, day0=T0, wins=wins, horizon_us=int(5000e6))
    assert v["ttft_p50"] == [1000.0, None]
    assert v["tpot_p50"] == [100.0, None]
    # 90 tokens, then 100 spread over 10:04:59-10:05:09: 1 s of 10 in the first.
    assert v["throughput"] == [pytest.approx((90 + 10) / 300), pytest.approx(90 / 300)]
    # BLIS's scheduling delay runs from the client's arrival, so it holds the
    # router's queue: the first row waited 1 s at the server (2 s - 1 s), not
    # 2 s. The 10:04:57 row waited 1 s in each window, not 1 s and then 3 s.
    # The queued row waited 100 s in the second.
    assert v["waiting"] == [pytest.approx((1 + 1) / 300), pytest.approx((1 + 100) / 300)]


# --------------------------------------------------------------------------- #
# When it can't run
# --------------------------------------------------------------------------- #


def _nothing_written(w):
    assert not (w.twin / CK.CHECK).exists()
    assert not CK.log_path(w.ws).exists()


@pytest.mark.parametrize("mode, words", [
    ("fail", "made-up failure: the run broke"),
    ("no-result", "wrote no Result"),
    ("old-result", "schema version 3; Ascender reads version 4"),
])
def test_a_failed_run_stops_the_check_and_writes_nothing(w, monkeypatch, mode, words):
    w.measured()
    monkeypatch.setenv("FAKE_BLIS_RUN", mode)
    with pytest.raises(CK.CheckError) as e:
        w.run()
    assert words in str(e.value)
    if mode == "fail":
        assert "the BLIS run with seed 1 failed (exit 1): " in str(e.value)
    _nothing_written(w)


def test_a_run_the_system_killed_says_it_was_likely_memory(w, monkeypatch):
    """A seed the system kills (SIGKILL, as when memory runs out) writes no
    message; the check names the signal and the likely cause instead (#252)."""
    w.measured()
    monkeypatch.setenv("FAKE_BLIS_RUN", "killed")
    with pytest.raises(CK.CheckError) as e:
        w.run()
    assert ("the BLIS run with seed 1 failed (exit -9, killed by SIGKILL: most likely "
            "the system stopped it for lack of memory): no message") in str(e.value)
    _nothing_written(w)


def test_traffic_requests_counts_what_blis_makes(tmp_path):
    """Each window makes ceil(trace_rate x seconds) requests, as BLIS does."""
    (tmp_path / "traffic.yaml").write_text(yaml.safe_dump({"clients": [{"lifecycle": {
        "windows": [{"start_us": 0, "end_us": 300_000_000, "trace_rate": 1.999},
                    {"start_us": 300_000_000, "end_us": 600_000_000, "trace_rate": 0.0}]}}]}))
    assert BR.traffic_requests(tmp_path) == 600
    # capacity.window_count is the one copy of the rule: a window that is
    # not 5 minutes long is not a traffic file Ascender wrote.
    (tmp_path / "traffic.yaml").write_text(yaml.safe_dump({"clients": [{"lifecycle": {
        "windows": [{"start_us": 0, "end_us": 60_000_000, "trace_rate": 1.0}]}}]}))
    assert BR.traffic_requests(tmp_path) is None
    (tmp_path / "traffic.yaml").write_text("clients: []\n")
    assert BR.traffic_requests(tmp_path) is None
    assert BR.traffic_requests(tmp_path / "missing") is None


def test_the_memory_check_stops_only_a_run_that_would_not_fit():
    gb = BR.GB
    assert BR.memory_check(1000, 64 * gb) is None
    assert BR.memory_check(None, 64 * gb) is None and BR.memory_check(10**9, None) is None
    big = BR.memory_check(200_000, 64 * gb)
    assert isinstance(big, BR.TooBig) and big.requests == 200_000
    assert big.fits == int(64 * gb * BR.MEMORY_SHARE) // BR.BYTES_PER_REQUEST
    assert BR.memory_check(big.fits, 64 * gb) is None
    assert BR.memory_check(big.fits + 1, 64 * gb) is not None
    assert "would likely run out of memory, so it does not start" in str(big)
    assert f"--max-requests {big.fits}" in str(big) and "--busiest N" in str(big)


def test_a_traffic_too_big_for_memory_stops_before_any_seed(w, monkeypatch):
    """The check estimates the run's memory from its traffic first. When it
    would not fit, no seed starts, nothing is written, and it says how to
    build the traffic smaller for this finding (#252)."""
    w.measured()
    monkeypatch.setattr(BR, "machine_memory", lambda: 4 * BR.BYTES_PER_REQUEST)
    with pytest.raises(CK.CheckError) as e:
        w.run()
    msg = str(e.value)
    assert "the BLIS run would likely run out of memory" in msg
    assert (f"`ascender sim traffic --case {CASE} --day {DAY} --max-requests 3`, then the "
            "check again") in msg
    assert not [c for c in w.calls() if c[:1] == ["run"]]
    _nothing_written(w)


def test_the_check_says_when_it_took_over_a_stale_lock(w, monkeypatch):
    from ascender.sim import lock as LK
    w.measured()
    p = LK.lock_path(w.ws)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"pid": 4242, "start": "earlier", "what": "the check of old",
                             "at": "2026-01-10T09:00:00Z"}))
    monkeypatch.setattr(LK, "alive", lambda doc: doc.get("what") != "the check of old")
    code, out, err = _cli("sim", "check", "--case", CASE, "--workspace", str(w.ws),
                          "--binary", str(w.binary))
    assert code in (0, 1), err      # it ran (1: it waits on the owner)
    assert ("cleared a stale BLIS lock left by the check of old (process 4242, since "
            "2026-01-10T09:00:00Z)") in out
    assert not p.exists()


def test_an_engine_refusal_stops_the_check_with_blis_s_cause(w, monkeypatch):
    """BLIS ends a run where an engine refused mid-run with exit 0; the
    check reads engine_refusals and stops, naming the cause."""
    w.measured()
    w.tolerance({"level": 100.0, "shape": -1.0})
    monkeypatch.setenv("FAKE_BLIS_RUN", "engine-refusal")
    with pytest.raises(CK.CheckError) as e:
        w.run()
    msg = str(e.value)
    assert "BLIS refused to model part of the twin" in msg
    assert ("instance_1 stopped with seeds 1, 2, 3, 4, 5: made-up: a behaviour this engine "
            "does not model") in msg
    assert "requests dropped" in msg and "studies/s1/twin/check-runs" in msg
    _nothing_written(w)


def test_an_engine_refusal_is_the_round_s_answer_not_a_stuck_step(w, monkeypatch):
    """The same twin, traffic and binary refuse the same way each time, so
    the refusal is recorded in the study (the check's unfit record) and is
    the round's answer (exits.twin_failed); `ascender sim check` exits 1,
    not 2, and holds nothing as stuck. A rebuilt twin is checked again
    (#209)."""
    from ascender.cases import exits, holds
    w.measured()
    w.tolerance({"level": 100.0, "shape": -1.0})
    monkeypatch.setenv("FAKE_BLIS_RUN", "engine-refusal")
    with pytest.raises(CK.Unfit):
        w.run()
    bad = T.read_unfit(w.study)
    assert (bad["box"], bad["day"]) == ("check", DAY)
    assert "BLIS refused to model part of the twin" in bad["why"]
    assert CK.unfit_current(w.twin, bad)
    q = store.LocalWorkQueue(w.ws)
    c = q.get(CASE)
    c["rung"] = 2
    q.save(c)
    why = exits.twin_failed(w.ws, q.get(CASE))
    assert why and why.startswith(exits.UNFIT_WORDS["check"]) and "refused to model" in why
    code, _out, err = _cli("sim", "check", "--case", CASE, "--workspace", str(w.ws),
                           "--binary", str(w.binary))
    assert code == 1 and "the round's answer" in err
    assert not [e for e in q.events(CASE) if e["kind"] == holds.STEP_STOPPED]
    # The twin changed (built again): the record is not of it, so it is checked again.
    (w.twin / T.FLAGS).write_text(json.dumps({"--num-instances": 3}))
    assert not CK.unfit_current(w.twin, bad) and exits.twin_failed(w.ws, q.get(CASE)) is None


def test_a_failure_that_may_pass_is_not_the_round_s_answer(w, monkeypatch):
    """A failed BLIS run (it may pass next time) records nothing in the
    study: the step is held as stuck and tried again."""
    w.measured()
    monkeypatch.setenv("FAKE_BLIS_RUN", "fail")
    with pytest.raises(CK.CheckError) as e:
        w.run()
    assert not isinstance(e.value, CK.Unfit) and T.read_unfit(w.study) is None


def test_read_result_keeps_the_engine_refusals(w, monkeypatch):
    monkeypatch.setenv("FAKE_BLIS_RUN", "engine-refusal")
    r = BR.Runner(w.binary, w.twin, w.tmp / "out", horizon=int(3 * H * 1e6), seeds=(2,))
    (run,) = r.run()
    (ref,) = run.refusals
    assert ref["member"] == "instance_1" and ref["dropped_requests"] > 0
    assert run.requests["dropped"] == {"unservable": ref["dropped_requests"]}
    assert run.summary()["engine_refusals"] == [ref]
    p = w.tmp / "r.json"
    p.write_text(json.dumps({"kind": "Result", "schema_version": 4, "request_rows": [],
                             "engine_refusals": "some"}))
    with pytest.raises(BR.RunError, match="engine_refusals is not a list"):
        BR.read_result(p)


def test_requests_unfinished_at_the_horizon_are_a_known_gap():
    runs = [BR.SeedRun(seed=s, argv=[], requests={"queued_at_horizon": q,
                                                   "in_flight_at_horizon": f, "timed_out": 0})
            for s, q, f in ((1, 0, 2), (2, 3, 0))]
    gaps = CK.known_gaps({}, {}, False, runs)
    assert ("some simulated requests were still queued at the horizon (0, 3 over the seeds)"
            in " ".join(gaps))
    assert any("still running at the horizon (2, 0 over the seeds)" in g
               and "may run low" in g for g in gaps)
    assert not any("timed out" in g for g in gaps)


def test_the_check_needs_a_twin_and_its_traffic(w):
    w.measured()
    (w.twin / TR.TRAFFIC).unlink()
    with pytest.raises(CK.CheckError, match="the twin has no traffic"):
        w.run()
    w.make_traffic(w.parts)
    rec = json.loads((w.twin / TR.RECORD).read_text())
    (w.twin / TR.RECORD).write_text(json.dumps(dict(rec, day="2026-01-09")))
    with pytest.raises(CK.CheckError, match="build both for one day"):
        w.run()
    w.make_traffic(w.parts)
    trec = json.loads((w.twin / T.RECORD).read_text())
    (w.twin / T.RECORD).write_text(json.dumps(dict(trec, check={"valid": False})))
    with pytest.raises(CK.CheckError, match="BLIS did not accept the twin"):
        w.run()
    (w.twin / T.SCENARIO).unlink()
    with pytest.raises(CK.CheckError, match="has no pool twin"):
        w.run()
    _nothing_written(w)


def test_a_binary_that_is_not_the_pinned_one_is_refused(w, tmp_path):
    other = make_fake_blis(tmp_path / "other")
    other.write_text(other.read_text() + "\n# not the pinned one\n")
    w.measured()
    with pytest.raises(CK.CheckError, match="the lock pins"):
        CK.run(w.ws, CASE, binary=other)
    assert not [c for c in w.calls() if c[:1] == ["run"]]


# --------------------------------------------------------------------------- #
# The runner stops only what it started
# --------------------------------------------------------------------------- #


class Popens:
    """Keeps the handles the runner gets, to check them after."""

    def __init__(self):
        self.procs = []

    def __call__(self, *a, **kw):
        p = subprocess.Popen(*a, **kw)
        self.procs.append(p)
        return p


def test_a_run_over_its_time_is_stopped_by_its_own_handle(w, monkeypatch):
    monkeypatch.setenv("FAKE_BLIS_RUN", "hang")
    popens = Popens()
    r = BR.Runner(w.binary, w.twin, w.tmp / "out", horizon=10, seeds=(1, 2), timeout=0.5,
                  popen=popens)
    with pytest.raises(BR.RunError, match="took over 0.5 s and was stopped"):
        r.run()
    assert len(popens.procs) == 1 and popens.procs[0].poll() is not None


def test_stop_kills_the_running_process_and_starts_no_other(w, monkeypatch):
    monkeypatch.setenv("FAKE_BLIS_RUN", "hang")
    popens = Popens()
    r = BR.Runner(w.binary, w.twin, w.tmp / "out", horizon=10, seeds=(1, 2, 3),
                  timeout=60, popen=popens)
    got = {}

    def go():
        try:
            r.run()
        except BR.RunError as e:
            got["error"] = str(e)
    th = threading.Thread(target=go)
    th.start()
    deadline = time.monotonic() + 20
    while not popens.procs and time.monotonic() < deadline:
        time.sleep(0.05)
    r.stop()
    th.join(30)
    assert not th.is_alive()
    assert got["error"] == "the run was stopped"
    assert len(popens.procs) == 1 and popens.procs[0].poll() is not None


def test_read_result_refuses_what_is_not_a_result(tmp_path):
    p = tmp_path / "r.json"
    p.write_text(json.dumps({"kind": "Scenario"}))
    with pytest.raises(BR.RunError, match="not a BLIS Result"):
        BR.read_result(p)
    p.write_text(json.dumps({"kind": "Result", "schema_version": 4,
                             "request_rows": [{"arrival_us": "soon"}]}))
    with pytest.raises(BR.RunError, match="no whole arrival_us"):
        BR.read_result(p)
    p.write_text("{")
    with pytest.raises(BR.RunError, match="can't be read"):
        BR.read_result(p)


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def test_the_command_says_what_it_found_and_exits_1_while_it_waits(w):
    w.measured()
    code, out, err = _cli("sim", "check", "--case", CASE, "--workspace", str(w.ws),
                          "--binary", str(w.binary))
    assert code == 1, err
    assert "ran BLIS 5 times (seeds 1, 2, 3, 4, 5)" in out
    assert "compared 12 windows of 5 minutes (12 warm-up windows not scored)" in out
    assert "TTFT p50: level" in out and "outcome: waits" in out
    assert "Ascender asked you: inbox item" in out and "--value pass" in out
    assert "known gap: BLIS v0.26.0 ignores" in out
    w.tolerance({"level": 100.0, "shape": -1.0})
    code, out, _err = _cli("sim", "check", "--case", CASE, "--workspace", str(w.ws),
                           "--binary", str(w.binary), "--json")
    assert code == 0 and json.loads(out)["doc"]["outcome"] == "passed"


def test_the_command_exits_2_when_the_check_can_t_run(w, monkeypatch):
    w.measured()
    monkeypatch.setenv("FAKE_BLIS_RUN", "fail")
    code, _out, err = _cli("sim", "check", "--case", CASE, "--workspace", str(w.ws),
                           "--binary", str(w.binary))
    assert code == 2 and "ascender sim check: the BLIS run with seed 1 failed" in err


def test_the_command_is_in_the_parser():
    a = cli.build_parser().parse_args(["sim", "check", "--case", "F-3"])
    assert a.sim_command == "check" and a.case == "F-3" and a.timeout == BR.TIMEOUT_S
    text = io.StringIO()
    with redirect_stdout(text), pytest.raises(SystemExit):
        cli.build_parser().parse_args(["sim", "--help"])
    assert "no money" in text.getvalue() and "many minutes" in text.getvalue()


# --------------------------------------------------------------------------- #
# The fake's Result against the real binary's schema (opt-in)
# --------------------------------------------------------------------------- #


def _check_schema(value, schema, defs, where, problems):
    """A small JSON Schema reader: $ref, type, const, enum, required,
    properties, additionalProperties false and items; enough for a Result."""
    if "$ref" in schema:
        schema = defs[schema["$ref"].rsplit("/", 1)[-1]]
    kinds = {"object": dict, "array": list, "string": str, "boolean": bool,
             "integer": int, "number": (int, float)}
    t = schema.get("type")
    if t and not (isinstance(value, kinds[t]) and not (t in ("integer", "number")
                                                       and isinstance(value, bool))):
        problems.append(f"{where}: {value!r} is not {t}")
        return
    if "const" in schema and value != schema["const"]:
        problems.append(f"{where}: {value!r} is not {schema['const']!r}")
    if "enum" in schema and value not in schema["enum"]:
        problems.append(f"{where}: {value!r} is not one of {schema['enum']}")
    if isinstance(value, dict) and "properties" in schema:
        for k in schema.get("required") or []:
            if k not in value:
                problems.append(f"{where}: {k} is required")
        for k, v in value.items():
            if k in schema["properties"]:
                _check_schema(v, schema["properties"][k], defs, f"{where}.{k}", problems)
            elif schema.get("additionalProperties") is False:
                problems.append(f"{where}: {k} is not in the schema")
    if isinstance(value, list) and "items" in schema:
        for i, v in enumerate(value[:50]):
            _check_schema(v, schema["items"], defs, f"{where}[{i}]", problems)


@pytest.mark.skipif(not os.environ.get("ASCENDER_BLIS_BINARY"),
                    reason="set ASCENDER_BLIS_BINARY to the pinned BLIS binary to run")
def test_the_fake_result_matches_the_pinned_binary_s_schema(w):
    """`blis schema result` (the real binary) holds the fake's Result: every
    key the fake writes, and every key check.py reads, is in BLIS's Result
    schema with the same type, and the rows have what BLIS requires. The
    run has `--detectors settle`, so the fake's settle block (#209, phase
    7) is checked too."""
    real = Path(os.environ["ASCENDER_BLIS_BINARY"]).expanduser()
    out = subprocess.run([str(real), "schema", "result"], capture_output=True, text=True,
                         timeout=60, stdin=subprocess.DEVNULL, check=True).stdout
    schema = json.loads(out)
    defs = schema["$defs"]
    result = defs[schema["$ref"].rsplit("/", 1)[-1]]
    w.measured()
    r = BR.Runner(w.binary, w.twin, w.tmp / "out", horizon=BR.horizon_us(2 * H * 10**6),
                  seeds=(1,), keep=True, flags={"--detectors": "settle"})
    (run,) = r.run()
    doc = json.loads(run.result.read_text())
    assert "saturation" in doc["reports"] and run.saturation["state"] == "SETTLED"
    assert "saturation" in defs[result["properties"]["reports"]["$ref"].rsplit("/", 1)[-1]][
        "properties"]
    assert doc["kind"] == result["properties"]["kind"]["const"]
    assert doc["schema_version"] == result["properties"]["schema_version"]["const"]
    problems: list[str] = []
    for k, v in doc.items():
        assert k in result["properties"], k
        if k != "requests":      # the fake's counts leave out what a real run adds
            _check_schema(v, result["properties"][k], defs, k, problems)
    _check_schema(doc["requests"], result["properties"]["requests"], defs, "requests", problems)
    assert problems == []
    row = defs["result.RequestRow"]["properties"]
    for k in ("arrival_us", "fate", "ttft_us", "tpot_us", "e2e_us", "ended_us",
              "scheduling_delay_us", "gateway_queue_delay_us", "output_tokens"):
        assert k in row, k
    assert "queued_at_horizon" in row["fate"]["enum"]

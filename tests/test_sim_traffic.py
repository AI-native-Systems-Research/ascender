"""The day's traffic for the pool twin (ascender/sim/traffic.py, `ascender sim
traffic`; issue #209, phase 4).

Everything is made up and lives under tmp_path: a workspace with pool
`pool-a` (router `pool-a-epp`), a finding with a study folder and a goal,
and one saved day of made-up series. No workspace is read and nothing runs.
"""
from __future__ import annotations

import gzip
import io
import json
import math
from contextlib import redirect_stderr, redirect_stdout

import pytest
import yaml

from ascender import cli, windows as wr
from ascender.cases import store
from ascender.sim import traffic as TR, twin as T

DAY, CASE, NS = "2026-01-10", "pool-a-20260110-x", "ns-a"
T0 = wr.day_start(DAY)
H = 3600
INF = math.inf
EPP = {"namespace": NS, "app_kubernetes_io_name": "pool-a-epp", "model_name": "model-x"}
SERVERS = [{"namespace": NS, "pod": f"pool-a-vllm-{x}"} for x in ("aaaaa", "bbbbb")]
CLUSTER = {"cluster_id": "c1",
           "pools": [{"id": "pool-a", "namespace": NS, "gpu_type": "chip-y"}],
           "epps": [{"name": "pool-a-epp", "pool": "pool-a", "role": "active",
                     "since": None}]}
#: Router prompt sizes per 30 s step: 10 requests, cumulative by edge.
PROMPT = {128.0: 2.0, 512.0: 7.0, 2048.0: 10.0, INF: 10.0}
OUTPUT = {64.0: 4.0, 256.0: 10.0, INF: 10.0}


def at(hhmm):
    h, m = hhmm.split(":")
    return T0 + int(h) * H + int(m) * 60


def counter(per_step, start=0, end=24 * H, base=0.0, skip=()):
    """Points every 30 s from start to end (seconds after midnight);
    per_step(t) is the increase of the step that starts at t. Times in
    `skip` (seconds after midnight) have no point."""
    pts, v, t = [], base, start
    while t < end:
        if t not in skip:
            pts.append((T0 + t, v))
        v += per_step(T0 + t)
        t += 30
    return pts


def hist(lab, per_step_cum, **kw):
    """One series per edge; per_step_cum(t) -> {le: cumulative increase}."""
    edges = sorted(per_step_cum(T0))
    return [(dict(lab, le="+Inf" if math.isinf(le) else f"{le:g}"),
             counter(lambda t, le=le: per_step_cum(t)[le], **kw)) for le in edges]


class Ws:
    def __init__(self, tmp, *, goal=True):
        self.ws = tmp / "ws"
        self.ws.mkdir()
        (self.ws / "cluster.yaml").write_text(yaml.safe_dump(CLUSTER))
        q = store.LocalWorkQueue(self.ws)
        c = store.new_case(case_id=CASE, cluster_id="c1", pool_id="pool-a", namespace=NS,
                           title="Made-up finding", cause_label="x-cause",
                           baseline={"snapshot_id": DAY, "note": "made up"},
                           goal={"goal_id": "ttft-p95" if goal else None,
                                 "priority": 1, "why": None},
                           opened_by="test", opened_from="signals")
        c["studies"] = [{"slug": "s1", "path": "studies/s1"}]
        q.save(c)
        self.study = self.ws / "studies" / "s1"
        self.study.mkdir(parents=True)
        self.snap = self.ws / "snapshots" / DAY
        (self.snap / "verdict").mkdir(parents=True)
        (self.snap / "verdict" / "summary.json").write_text(json.dumps(
            {"pools": {"pool-a": {"epps_in_use": ["pool-a-epp"]}}}))

    def series(self, folder, rows, ns=NS):
        p = self.snap / "series" / folder / f"0000.{ns}.json.gz"
        p.parent.mkdir(parents=True, exist_ok=True)
        body = {"status": "success", "data": {"resultType": "matrix", "result": [
            {"metric": lab, "values": [[t, str(v)] for t, v in pts]} for lab, pts in rows]}}
        p.write_bytes(gzip.compress(json.dumps({"body": body}).encode()))

    def missed(self, *starts, window="1h"):
        doc = {"pools": {"pool-a": {"goals": [{"id": "ttft-p95", "slo": {
            "window": window, "tiers": {"all": {"windows": [
                {"start": s, "result": "missed"} for s in starts] + [
                {"start": "23:00", "result": "met"}]}}}}]}}}
        (self.snap / "verdict" / "goals.json").write_text(json.dumps(doc))

    def floor(self, hours, day=DAY):
        p = self.ws / "cases" / CASE / "floor.json"
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(json.dumps({"onset": {"data": {"hours_off": {day: hours}}}}))

    def config(self, *roles):
        """The saved config the twin is built from: one running server pod
        per role (None: no role label), and the EPP pod."""
        def pod(name, role=None, app=None):
            labels = {"app": "pool-a"}
            if role:
                labels["llm-d.ai/role"] = role
            if app:
                labels["app.kubernetes.io/name"] = app
            return {"metadata": {"name": name, "labels": labels}, "status": {"phase": "Running"}}
        f = self.snap / "cluster-config" / NS
        f.mkdir(parents=True)
        (f / "pods.json").write_text(json.dumps({"items": [
            pod(f"pool-a-vllm-{i}", r) for i, r in enumerate(roles)]
            + [pod("pool-a-epp-0", app="pool-a-epp")]}))
        (f / "deployments.json").write_text(json.dumps({"items": []}))
        (f / "configmaps.json").write_text(json.dumps({"items": []}))

    def vllm_requests(self, pods, per_step=lambda t: 15.0):
        self.series("vllm_request_success_total", [
            ({"namespace": NS, "pod": p}, counter(per_step)) for p in pods])

    def router(self, per_step=lambda t: 60.0 if t < at("10:00") else 120.0, **kw):
        self.series("llm_d_epp_request_total", [(EPP, counter(per_step, **kw))])

    def router_sizes(self):
        self.series("llm_d_epp_request_input_tokens_bucket", hist(EPP, lambda t: PROMPT))
        self.series("llm_d_epp_request_output_tokens_bucket", hist(EPP, lambda t: OUTPUT))

    def cache(self, hits=3.0, queries=10.0):
        self.series("vllm_prefix_cache_hits_total",
                    [(s, counter(lambda t: hits)) for s in SERVERS])
        self.series("vllm_prefix_cache_queries_total",
                    [(s, counter(lambda t: queries)) for s in SERVERS])

    def usual(self):
        self.missed("10:00")
        self.router()
        self.router_sizes()
        self.cache()
        return self

    def build(self, day=DAY):
        return TR.build(self.ws, CASE, day, by="test")

    def files(self):
        t = self.study / "twin"
        return (yaml.safe_load((t / TR.TRAFFIC).read_text()),
                json.loads((t / TR.RECORD).read_text()))


@pytest.fixture
def w(tmp_path):
    return Ws(tmp_path)


def _client(doc):
    assert doc["version"] == "2" and doc["aggregate_rate"] == 0
    (c,) = doc["clients"]
    return c


# --------------------------------------------------------------------------- #
# The file
# --------------------------------------------------------------------------- #


def test_the_traffic_of_the_goals_missed_window_from_the_router(w):
    res = w.usual().build()
    doc, rec = w.files()
    assert TR.problems(doc) == []
    c = _client(doc)
    wins = c["lifecycle"]["windows"]
    # 10:00-11:00 missed, plus one warm-up hour: 09:00-11:00 in 5-minute windows.
    assert len(wins) == 24
    assert wins[0]["start_us"] == 0 and wins[0]["end_us"] == 300_000_000
    assert wins[-1]["end_us"] == 2 * H * 1_000_000
    assert [x["trace_rate"] for x in wins[:12]] == [2.0] * 12
    assert [x["trace_rate"] for x in wins[12:]] == [4.0] * 12
    # Each window has its own sizes; each bucket stands at its middle.
    assert wins[0]["input_distribution"] == {
        "type": "empirical", "params": {"64": 0.2, "320": 0.5, "1280": 0.3}}
    assert wins[0]["output_distribution"]["params"] == {"32": 0.4, "160": 0.6}
    assert c["input_distribution"]["params"] == {"64": 0.2, "320": 0.5, "1280": 0.3}
    assert c["arrival"] == {"process": "poisson"} and c["rate_fraction"] == 1.0
    # Shared prefix: hit rate 0.3 x the mean prompt (12.8 + 160 + 384 = 556.8).
    assert c["prefix_group"] == TR.PREFIX_GROUP and c["prefix_length"] == 167
    # Token counts are integers written as string keys, as BLIS reads them.
    text = (w.study / "twin" / TR.TRAFFIC).read_text()
    assert "'64': 0.2" in text and text.startswith("# The traffic of pool-a")
    assert rec["span"] == {
        "start": "09:00", "end": "11:00", "problem_start": "10:00", "problem_end": "11:00",
        "warm_up_minutes": 60, "window_seconds": 300, "windows": 24,
        "from": {"what": f"the windows goal ttft-p95 missed on {DAY} (the finding's own)",
                 "file": f"snapshots/{DAY}/verdict/goals.json",
                 "field": "pools.pool-a.goals[id=ttft-p95].slo.tiers"},
        "problem_windows": [["10:00", "11:00"]],
        "parts": [{"start": "09:00", "end": "11:00", "warm_up_minutes": 60, "windows": 24,
                   "start_us": 0}],
        "notes": []}
    assert rec["rate"]["source"] == "router"
    assert rec["rate"]["file"] == f"snapshots/{DAY}/series/llm_d_epp_request_total/"
    assert rec["rate"]["spread"] == 0
    assert rec["sizes"]["prompt"]["metric"] == "llm_d_epp_request_input_tokens_bucket"
    assert rec["sizes"]["prompt"]["own_windows"] == 24
    assert rec["requests"] == 12 * 600 + 12 * 1200
    assert rec["windows"][0] == {"start": "09:00", "end": "09:05", "warm_up": True,
                                 "requests": 600, "rate_per_s": 2.0, "rate_from": "read",
                                 "prompt_sizes": "this window's",
                                 "output_sizes": "this window's"}
    assert not rec["windows"][12]["warm_up"]
    p = rec["prefix"]
    assert p["hit_rate"] == 0.3 and p["length"] == 167 and "rough" in p["rough"]
    assert "generateRequestsForWindow" in p["blis"]
    assert p["files"] == [f"snapshots/{DAY}/series/vllm_prefix_cache_hits_total/",
                          f"snapshots/{DAY}/series/vllm_prefix_cache_queries_total/"]
    assert rec["format"]["run_with"] == "blis run --workload-spec traffic.yaml"
    assert rec["blis_pin"]["ref"] == TR.FORMAT_REF and "warning" not in rec
    assert res["traffic"] == str(w.study / "twin" / TR.TRAFFIC)
    # written whole: no file left half-made
    assert sorted(x.name for x in (w.study / "twin").iterdir()) == sorted([TR.TRAFFIC, TR.RECORD])


def test_a_counter_restart_counts_its_new_value(w):
    w.usual()
    # The counter restarts at 09:30: its first point after is 40, not 30000+.
    cut = int(at("09:30") - T0)
    before = counter(lambda t: 60.0, end=cut)
    after = counter(lambda t: 60.0, start=cut, base=40.0)
    w.series("llm_d_epp_request_total", [(EPP, before + after)])
    w.build()
    doc, rec = w.files()
    wins = _client(doc)["lifecycle"]["windows"]
    # 09:25 window: 9 steps of 60 and the restart step (+40 counts as 40).
    assert rec["windows"][5]["requests"] == 9 * 60 + 40
    assert wins[6]["trace_rate"] == 2.0 and rec["rate"]["spread"] == 0


def test_a_missed_scrape_is_counted_and_a_short_gap_takes_its_real_increase(w):
    w.usual()
    # One missed point at 09:10:30 (a 60 s step); no point 10:20 to 10:31 (an
    # 11-minute gap), when traffic was twice the windows' around it.
    gap = set(range(int(at("10:20") - T0) + 30, int(at("10:31") - T0), 30))
    w.router(lambda t: 240.0 if at("10:20") <= t < at("10:35") else 120.0 if t >= at("10:00")
             else 60.0, skip={int(at("09:10") - T0) + 30} | gap)
    w.build()
    doc, rec = w.files()
    rows = rec["windows"]
    assert rows[2]["requests"] == 600 and rows[2]["rate_from"] == "read"
    # The gap touches 10:20, 10:25 and 10:30: not read. The counter rose by
    # 30 x 240 across them, spread evenly, not the neighbours' 1200 each.
    spread = [r for r in rows if r["rate_from"] == "spread"]
    assert [r["start"] for r in spread] == ["10:20", "10:25", "10:30"]
    assert spread[0]["why"].startswith("not read (")
    assert "rose by 7200 from 10:20 to 10:35 UTC" in spread[0]["why"]
    assert [r["requests"] for r in spread] == [2400] * 3
    assert spread[0]["rate_per_s"] == 8.0 and rec["rate"]["spread"] == 3
    assert rec["requests"] == 12 * 600 + 9 * 1200 + 3 * 2400


def test_a_long_gap_in_the_problem_hour_is_never_filled(w):
    w.missed("10:00")
    w.router_sizes()
    # No router point from 09:58 to 11:02: the whole problem hour.
    w.router(skip=set(range(int(at("09:58") - T0) + 30, int(at("11:02") - T0), 30)))
    with pytest.raises(TR.TrafficError) as e:
        w.build()
    msg = str(e.value)
    assert "no window from 09:55 to 11:05 UTC can be read" in msg
    assert "over 15 minutes is not filled" in msg
    assert not (w.study / "twin").exists()
    # vLLM's counter, read in every window, is used instead.
    w.config(None, None)
    w.vllm_requests(["pool-a-vllm-0", "pool-a-vllm-1"])
    w.build()
    _doc, rec = w.files()
    assert rec["rate"]["source"] == "vllm" and rec["rate"]["spread"] == 0
    assert "not filled" in rec["rate"]["router_not_used"]


def test_a_gap_at_the_spans_edge_is_read_whole(w):
    w.missed("10:00")
    w.router_sizes()
    # No point 08:52 to 09:04: the stretch 08:50-09:05 is read whole, before the span too.
    w.router(lambda t: 60.0, skip=set(range(int(at("08:52") - T0) + 30,
                                            int(at("09:04") - T0), 30)))
    w.build()
    _doc, rec = w.files()
    first = rec["windows"][0]
    assert first["rate_from"] == "spread" and first["requests"] == 600
    assert "from 08:50 to 09:05 UTC" in first["why"]
    # A gap from 08:40: the stretch not read is 20 minutes, too long.
    w.router(lambda t: 60.0, skip=set(range(int(at("08:40") - T0) + 30,
                                            int(at("09:04") - T0), 30)))
    with pytest.raises(TR.TrafficError) as e:
        w.build()
    assert "no window from 08:45 to 09:05 UTC can be read" in str(e.value)


def test_windows_with_no_requests_have_rate_zero_and_the_whole_spans_sizes(w):
    w.missed("10:00")
    quiet = (at("09:20"), at("09:40"))
    w.router(lambda t: 0.0 if quiet[0] <= t < quiet[1] else 60.0)
    zero = {k: 0.0 for k in PROMPT}
    w.series("llm_d_epp_request_input_tokens_bucket", hist(
        EPP, lambda t: zero if quiet[0] <= t < quiet[1] else PROMPT))
    w.series("llm_d_epp_request_output_tokens_bucket", hist(EPP, lambda t: OUTPUT))
    w.cache()
    w.build()
    doc, rec = w.files()
    wins = _client(doc)["lifecycle"]["windows"]
    assert [x["trace_rate"] for x in wins[4:8]] == [0.0] * 4
    assert "input_distribution" not in wins[4] and "output_distribution" in wins[4]
    assert rec["windows"][4]["prompt_sizes"] == "the whole span's (no request in this window)"
    assert rec["sizes"]["prompt"]["own_windows"] == 20
    assert TR.problems(doc) == []


def test_without_a_router_the_vllm_counters_and_histograms_are_used(w):
    w.missed("10:00")
    w.config(None, None)
    w.cache()
    w.series("vllm_request_success_total", [
        (dict(s, finished_reason=r), counter(lambda t: 15.0)) for s in SERVERS
        for r in ("stop", "length")])
    lab = SERVERS[0]
    w.series("vllm_request_prompt_tokens_bucket", hist(
        lab, lambda t: {100.0: 5.0, 1000.0: 10.0, INF: 10.0}))
    w.series("vllm_request_generation_tokens_bucket", hist(
        lab, lambda t: {50.0: 10.0, INF: 10.0}))
    w.build()
    doc, rec = w.files()
    wins = _client(doc)["lifecycle"]["windows"]
    assert {x["trace_rate"] for x in wins} == {2.0}
    assert rec["rate"]["source"] == "vllm"
    assert rec["rate"]["over"] == (f"the pool's servers (snapshots/{DAY}/cluster-config/{NS}/"
                                   "pods.json has no prefill server)")
    assert "no llm_d_epp_request_total saved" in rec["rate"]["router_not_used"]
    assert rec["sizes"]["prompt"]["metric"] == "vllm_request_prompt_tokens_bucket"
    assert wins[0]["input_distribution"]["params"] == {"50": 0.5, "550": 0.5}
    assert wins[0]["output_distribution"]["params"] == {"25": 1.0}


NS_B = "ns-b"
EPP_B = {"namespace": NS_B, "app_kubernetes_io_name": "pool-b-epp", "model_name": "model-x"}
SERVERS_B = [{"namespace": NS_B, "pod": "pool-b-vllm-ccccc"}]


def _with_pool_b(w):
    """A second made-up pool, pool-b, on the same cluster."""
    doc = dict(CLUSTER, pools=CLUSTER["pools"] + [
        {"id": "pool-b", "namespace": NS_B, "gpu_type": "chip-y"}],
        epps=CLUSTER["epps"] + [{"name": "pool-b-epp", "pool": "pool-b", "role": "active",
                                 "since": None}])
    (w.ws / "cluster.yaml").write_text(yaml.safe_dump(doc))
    (w.snap / "verdict" / "summary.json").write_text(json.dumps(
        {"pools": {"pool-a": {"epps_in_use": ["pool-a-epp"]},
                   "pool-b": {"epps_in_use": ["pool-b-epp"]}}}))


def test_another_pools_router_series_do_not_stop_this_pools_vllm_fallback(w):
    """pool-b has the router's counter and size histograms; pool-a's EPP has
    none. pool-a's traffic is read from vLLM's series."""
    _with_pool_b(w)
    w.missed("10:00")
    w.config(None, None)
    w.cache()
    w.series("llm_d_epp_request_total", [(EPP_B, counter(lambda t: 600.0))], ns=NS_B)
    w.series("llm_d_epp_request_input_tokens_bucket", hist(EPP_B, lambda t: PROMPT), ns=NS_B)
    w.series("llm_d_epp_request_output_tokens_bucket", hist(EPP_B, lambda t: OUTPUT), ns=NS_B)
    w.vllm_requests([s["pod"] for s in SERVERS])
    w.series("vllm_request_prompt_tokens_bucket", hist(
        SERVERS[0], lambda t: {100.0: 5.0, 1000.0: 10.0, INF: 10.0}))
    w.series("vllm_request_generation_tokens_bucket", hist(
        SERVERS[0], lambda t: {50.0: 10.0, INF: 10.0}))
    w.build()
    doc, rec = w.files()
    wins = _client(doc)["lifecycle"]["windows"]
    assert {x["trace_rate"] for x in wins} == {1.0}       # pool-a's 2 x 15 per 30 s
    assert rec["rate"]["source"] == "vllm"
    assert rec["rate"]["router_not_used"] == (
        "router (llm_d_epp_request_total): none of the saved llm_d_epp_request_total series "
        "is the pool's")
    for which, folder in (("prompt", "vllm_request_prompt_tokens_bucket"),
                          ("output", "vllm_request_generation_tokens_bucket")):
        assert rec["sizes"][which]["source"] == "vllm"
        assert rec["sizes"][which]["metric"] == folder
    assert wins[0]["input_distribution"]["params"] == {"50": 0.5, "550": 0.5}


def test_each_name_is_tried_for_this_pools_series(w):
    """pool-b's servers and router use the new names, pool-a's the older
    ones: pool-a's own series are found under the older names."""
    _with_pool_b(w)
    w.missed("10:00")
    w.series("llm_d_epp_request_total", [(EPP_B, counter(lambda t: 600.0))], ns=NS_B)
    w.series("llm_d_epp_request_input_tokens_bucket", hist(EPP_B, lambda t: PROMPT), ns=NS_B)
    w.series("llm_d_epp_request_output_tokens_bucket", hist(EPP_B, lambda t: OUTPUT), ns=NS_B)
    w.series("inference_objective_request_total", [(EPP, counter(lambda t: 60.0))])
    w.series("inference_objective_input_tokens_bucket", hist(EPP, lambda t: PROMPT))
    w.series("inference_objective_output_tokens_bucket", hist(EPP, lambda t: OUTPUT))
    for new in ("hits", "queries"):
        w.series(f"vllm_prefix_cache_{new}_total",
                 [(s, counter(lambda t: 9.0)) for s in SERVERS_B], ns=NS_B)
    w.series("vllm_gpu_prefix_cache_hits_total", [(s, counter(lambda t: 3.0)) for s in SERVERS])
    w.series("vllm_gpu_prefix_cache_queries_total",
             [(s, counter(lambda t: 10.0)) for s in SERVERS])
    w.build()
    doc, rec = w.files()
    assert {x["trace_rate"] for x in _client(doc)["lifecycle"]["windows"]} == {2.0}
    assert rec["rate"]["source"] == "router"
    assert rec["rate"]["metric"] == "inference_objective_request_total"
    assert rec["sizes"]["prompt"]["metric"] == "inference_objective_input_tokens_bucket"
    assert rec["sizes"]["output"]["metric"] == "inference_objective_output_tokens_bucket"
    assert rec["prefix"]["hit_rate"] == 0.3
    assert rec["prefix"]["files"] == [
        f"snapshots/{DAY}/series/vllm_gpu_prefix_cache_hits_total/",
        f"snapshots/{DAY}/series/vllm_gpu_prefix_cache_queries_total/"]


def test_a_prefill_decode_pool_counts_vllm_requests_on_its_decode_servers(w):
    w.missed("10:00")
    w.router_sizes()
    w.series("vllm_request_success_total", [
        ({"namespace": NS, "pod": "pool-a-prefill-aaaaa"}, counter(lambda t: 30.0)),
        ({"namespace": NS, "pod": "pool-a-decode-bbbbb"}, counter(lambda t: 30.0))])
    w.build()
    doc, rec = w.files()
    assert {x["trace_rate"] for x in _client(doc)["lifecycle"]["windows"]} == {1.0}
    assert rec["rate"]["over"].startswith("the pool's decode servers only")
    assert rec["prefix"]["group"] is None and "can't be read" in rec["prefix"]["why_none"]
    assert "prefix_group" not in _client(doc)


def test_a_prefill_decode_pool_whose_series_show_no_role_stops(w):
    # The saved config has prefill and decode servers; the series show no role.
    w.missed("10:00")
    w.router_sizes()
    w.config("prefill", "decode")
    w.vllm_requests(["pool-a-vllm-0", "pool-a-vllm-1"])
    with pytest.raises(TR.TrafficError) as e:
        w.build()
    msg = str(e.value)
    assert "pods.json shows prefill and decode servers" in msg
    assert "counted twice" in msg
    assert not (w.study / "twin").exists()


def test_with_no_config_and_no_role_on_the_series_it_stops(w):
    w.missed("10:00")
    w.router_sizes()
    w.vllm_requests(["pool-a-vllm-0", "pool-a-vllm-1"])
    with pytest.raises(TR.TrafficError) as e:
        w.build()
    assert "whether the pool has prefill servers can't be told" in str(e.value)
    # Series that show their role, and no prefill server, are enough.
    w.series("vllm_request_success_total", [
        ({"namespace": NS, "pod": p, "llm_d_ai_role": "decode"}, counter(lambda t: 15.0))
        for p in ("pool-a-vllm-0", "pool-a-vllm-1")])
    w.build()
    _doc, rec = w.files()
    assert rec["rate"]["over"] == "the pool's servers (their series show no prefill server)"


def test_the_floors_onset_hours_are_the_default_span(tmp_path):
    w = Ws(tmp_path, goal=False)
    w.router()
    w.router_sizes()
    w.floor(["00:00", "02:00"])
    w.build()
    _doc, rec = w.files()
    sp = rec["span"]
    # 00:00 to 03:00, the hole between the hours included; no hour before 00:00.
    assert (sp["start"], sp["end"], sp["windows"]) == ("00:00", "03:00", 36)
    assert sp["from"]["file"] == f"cases/{CASE}/floor.json"
    assert sp["from"]["field"] == f"onset.data.hours_off.{DAY}"
    assert sp["warm_up_minutes"] == 0
    assert sp["notes"] == ["the warm-up is 0 minutes, not 60: the saved day starts at 00:00 UTC"]
    assert len(sp["parts"]) == 1


def test_problem_windows_far_apart_are_parts_each_with_its_own_warm_up(w):
    w.missed("03:00", "22:00")
    w.router()
    w.router_sizes()
    w.cache()
    w.build()
    doc, rec = w.files()
    sp = rec["span"]
    # Two problem hours, each with one warm-up hour: 4 hours, not 02:00-23:00.
    assert sp["windows"] == 48
    assert sp["parts"] == [
        {"start": "02:00", "end": "04:00", "warm_up_minutes": 60, "windows": 24, "start_us": 0},
        {"start": "21:00", "end": "23:00", "warm_up_minutes": 60, "windows": 24,
         "start_us": 19 * H * 1_000_000}]
    assert "2 parts" in sp["notes"][0]
    wins = _client(doc)["lifecycle"]["windows"]
    assert len(wins) == 48 and TR.problems(doc) == []
    # Each part keeps its own time; nothing is replayed between them.
    assert wins[23]["end_us"] == 2 * H * 1_000_000 and wins[24]["start_us"] == 19 * H * 1_000_000
    rows = rec["windows"]
    assert [r["warm_up"] for r in rows] == ([True] * 12 + [False] * 12) * 2
    assert rec["prefix"]["hit_rate"] == 0.3
    code, out, _err = _cli("sim", "traffic", "--case", CASE, "--day", DAY,
                           "--workspace", str(w.ws))
    assert code == 0 and "parts: 02:00 to 04:00, 21:00 to 23:00" in out


def test_a_goal_window_off_the_5_minute_lines_is_widened(w):
    w.missed("10:30", window="90s")
    w.router()
    w.router_sizes()
    w.build()
    _doc, rec = w.files()
    assert (rec["span"]["start"], rec["span"]["end"]) == ("09:30", "10:35")
    assert "not on 5-minute lines" in rec["span"]["notes"][0]


def test_the_days_busiest_window_has_its_own_traffic(w):
    """One server fewer or more runs on the day's busiest window (#209,
    phase 7), which can be far from the problem's hours."""
    w.missed("03:00")
    # 60 a step, 90 from 18:00 to 18:30; the busiest is 18:00 (first on a tie).
    w.router(lambda t: 90.0 if at("18:00") <= t < at("18:30") else 60.0)
    w.router_sizes()
    got = TR.day_peak(w.ws, CASE, DAY)
    assert got["peak"]["start"] == "18:00" and got["peak"]["requests"] == 900
    assert got["peak"]["rate"]["source"] == "router"
    doc = yaml.safe_load(got["traffic"])
    assert TR.problems(doc) == [] and got["traffic"].startswith("# The traffic of pool-a")
    rec = got["record"]
    assert rec["day_peak"] is True
    assert (rec["span"]["start"], rec["span"]["end"]) == ("17:00", "18:05")
    assert [r["warm_up"] for r in rec["windows"]] == [True] * 12 + [False]
    assert rec["windows"][-1]["requests"] == 900
    assert "the day's busiest 5-minute window" in rec["span"]["from"]["what"]
    # Nothing is written in the study.
    assert not (w.study / "twin").exists()


def test_the_days_busiest_window_needs_the_whole_day_read(w):
    w.missed("03:00")
    w.router_sizes()
    # No router point from 12:00 to 13:00, and no vLLM counter.
    w.router(skip=set(range(int(at("12:00") - T0), int(at("13:00") - T0), 30)))
    with pytest.raises(TR.TrafficError, match="the whole day's request count can't be read"):
        TR.day_peak(w.ws, CASE, DAY)


# --------------------------------------------------------------------------- #
# When it stops
# --------------------------------------------------------------------------- #


# --------------------------------------------------------------------------- #
# A smaller replay (#252, item 9)
# --------------------------------------------------------------------------- #


def _three_problem_hours(w):
    """Goal missed 03:00, 10:00 and 22:00. Per 5-minute window the router
    counts 600 requests, 1200 from 10:00 to 11:00, and 3000 from 22:00 to
    23:00. With warm-ups: 02:00-04:00 has 14400, 09:00-11:00 has 21600 and
    21:00-23:00 has 43200, 79200 in all."""
    w.missed("03:00", "10:00", "22:00")
    w.router(per_step=lambda t: (300.0 if at("22:00") <= t < at("23:00") else
                                 120.0 if at("10:00") <= t < at("11:00") else 60.0))
    w.router_sizes()
    w.cache()
    return w


def test_busiest_keeps_only_the_busiest_problem_windows(w):
    _three_problem_hours(w)
    TR.build(w.ws, CASE, DAY, by="test", busiest=1)
    doc, rec = w.files()
    assert TR.problems(doc) == []
    assert (rec["span"]["start"], rec["span"]["end"], rec["span"]["windows"]) == (
        "21:00", "23:00", 24)
    assert rec["requests"] == 43200
    tm = rec["trimmed"]
    assert (tm["busiest"], tm["max_requests"], tm["problem_windows"], tm["kept"]) == (
        1, None, 3, 1)
    assert (tm["requests_before"], tm["requests_after"]) == (79200, 43200)
    assert tm["kept_windows"] == [["22:00", "23:00", 36000]]
    assert tm["left_out"] == [["03:00", "04:00", 7200, "not among the busiest"],
                              ["10:00", "11:00", 14400, "not among the busiest"]]
    assert "made smaller: 1 of the 3 problem windows kept" in rec["span"]["notes"][-1]
    # Every problem window is still listed; only the kept one is replayed.
    assert rec["span"]["problem_windows"] == [["03:00", "04:00"], ["10:00", "11:00"],
                                              ["22:00", "23:00"]]
    assert [r["warm_up"] for r in rec["windows"]] == [True] * 12 + [False] * 12


def test_max_requests_adds_the_busiest_windows_that_fit(w):
    """22:00 (43200) fits under 60000; adding 10:00 would make 64800, so it
    is skipped; 03:00 still fits (57600)."""
    _three_problem_hours(w)
    TR.build(w.ws, CASE, DAY, by="test", max_requests=60000)
    _doc, rec = w.files()
    tm = rec["trimmed"]
    assert rec["requests"] == tm["requests_after"] == 57600
    assert [k[0] for k in tm["kept_windows"]] == ["03:00", "22:00"]
    assert tm["left_out"] == [["10:00", "11:00", 14400, "over --max-requests"]]
    assert [p["start"] for p in rec["span"]["parts"]] == ["02:00", "21:00"]


def test_busiest_then_max_requests(w):
    _three_problem_hours(w)
    TR.build(w.ws, CASE, DAY, by="test", busiest=2, max_requests=60000)
    _doc, rec = w.files()
    tm = rec["trimmed"]
    assert [k[0] for k in tm["kept_windows"]] == ["22:00"]
    assert sorted(x[3] for x in tm["left_out"]) == ["not among the busiest",
                                                    "over --max-requests"]


def test_a_cap_under_the_busiest_window_stops_and_writes_nothing(w):
    _three_problem_hours(w)
    with pytest.raises(TR.TrafficError) as e:
        TR.build(w.ws, CASE, DAY, by="test", max_requests=1000)
    assert ("the busiest problem window (22:00 UTC), with its warm-up hour, has 43200 "
            "requests, over --max-requests 1000") in str(e.value)
    assert not (w.study / "twin" / TR.TRAFFIC).exists()


def test_a_problem_window_left_out_inside_a_kept_warm_up_is_warm_up(w):
    """10:00 is left out, but it is the warm-up hour of 11:00, which is
    kept: its windows are replayed as 11:00's warm-up. The replay starts
    at 10:00 with an empty simulator, so they are not scored."""
    w.missed("10:00", "11:00")
    w.router(per_step=lambda t: 120.0 if t >= at("11:00") else 60.0)
    w.router_sizes()
    TR.build(w.ws, CASE, DAY, by="test", busiest=1)
    _doc, rec = w.files()
    assert (rec["span"]["start"], rec["span"]["end"]) == ("10:00", "12:00")
    assert [k[0] for k in rec["trimmed"]["kept_windows"]] == ["11:00"]
    assert rec["span"]["warm_up_minutes"] == 60
    assert [r["warm_up"] for r in rec["windows"]] == [True] * 12 + [False] * 12


def test_a_problem_window_left_out_after_a_kept_one_is_still_scored(w):
    """03:00 and 05:00 are kept, 04:00 is left out. The three make one part
    (02:00 to 06:00); 04:00 comes after 03:00 in it, so it is warm and
    still scored."""
    w.missed("03:00", "04:00", "05:00")
    w.router(per_step=lambda t: 30.0 if at("04:00") <= t < at("05:00") else 60.0)
    w.router_sizes()
    TR.build(w.ws, CASE, DAY, by="test", busiest=2)
    _doc, rec = w.files()
    assert [k[0] for k in rec["trimmed"]["kept_windows"]] == ["03:00", "05:00"]
    assert (rec["span"]["start"], rec["span"]["end"]) == ("02:00", "06:00")
    assert [r["warm_up"] for r in rec["windows"]] == [True] * 12 + [False] * 36


def test_without_the_options_nothing_is_trimmed(w):
    w.usual().build()
    _doc, rec = w.files()
    assert rec["trimmed"] is None


@pytest.mark.parametrize("kw", [{"busiest": 0}, {"max_requests": -5}, {"busiest": True}])
def test_the_options_need_a_whole_number_of_one_or_more(w, kw):
    w.usual()
    with pytest.raises(TR.TrafficError, match="must be a whole number, 1 or more"):
        TR.build(w.ws, CASE, DAY, by="test", **kw)


def test_the_cli_takes_the_options_and_says_what_it_kept(w):
    _three_problem_hours(w)
    code, out, err = _cli("sim", "traffic", "--case", CASE, "--day", DAY,
                          "--workspace", str(w.ws), "--max-requests", "60000")
    assert code == 0, err
    assert ("made smaller: kept 2 of 3 problem windows, 57600 of 79200 requests "
            "(traffic.json `trimmed` says which)") in out
    with pytest.raises(SystemExit) as exc:
        _cli("sim", "traffic", "--case", CASE, "--day", DAY,
             "--workspace", str(w.ws), "--busiest", "0")
    assert exc.value.code == 2


def _cli(*argv):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(list(argv))
    return code, out.getvalue(), err.getvalue()


def test_no_usable_rate_stops_with_why_and_writes_nothing(w):
    w.missed("10:00")
    w.router_sizes()
    with pytest.raises(TR.TrafficError) as e:
        w.build()
    assert "no usable request rate" in str(e.value)
    assert "vllm:request_success_total): none saved" in str(e.value)
    assert isinstance(e.value, TR.Unfit)
    code, out, err = _cli("sim", "traffic", "--case", CASE, "--day", DAY,
                          "--workspace", str(w.ws))
    # The saved day can't give it, and never will: the round's answer, not
    # a stuck step (exit 1, recorded in the study).
    assert code == 1 and "no usable request rate" in err and out == ""
    assert "round's answer" in err and "stuck" not in err
    rec = T.read_unfit(w.study)
    assert (rec["box"], rec["day"]) == ("traffic", DAY)
    assert not (w.study / "twin").exists()


def test_a_router_series_that_is_never_read_in_the_span_falls_back_or_stops(w):
    w.missed("10:00")
    w.router_sizes()
    w.router(end=8 * H)        # it stops before the span
    with pytest.raises(TR.TrafficError) as e:
        w.build()
    assert "no window of the span can be read" in str(e.value)


def test_no_sizes_are_never_invented(w):
    w.missed("10:00")
    w.router()
    w.series("llm_d_epp_request_output_tokens_bucket", hist(EPP, lambda t: OUTPUT))
    with pytest.raises(TR.TrafficError) as e:
        w.build()
    assert "no prompt sizes" in str(e.value) and "never invented" in str(e.value)


def test_no_problem_window_stops(w):
    w.router()
    w.router_sizes()
    with pytest.raises(TR.TrafficError) as e:
        w.build()
    assert "no problem window" in str(e.value) and f"ascender case floor {CASE}" in str(e.value)
    w.floor(["10:00"], day="2026-01-09")      # another day's hours do not count
    with pytest.raises(TR.TrafficError) as e:
        w.build()
    assert not isinstance(e.value, TR.Unfit)  # the day's goal verdict is not there yet
    assert T.read_unfit(w.study) is None


def _capacity_round(w, setting, goal=False):
    """The finding's simulator round is for `setting` (the exit's
    escalation), and it names no goal unless `goal`."""
    q = store.LocalWorkQueue(w.ws)
    c = q.get(CASE)
    c["escalation"] = {"to": "simulator", "rung": 2, "lead": 1, "setting": setting}
    if not goal:
        c["goal"] = {"goal_id": None, "priority": 1, "why": None}
    q.save(c)


@pytest.mark.parametrize("setting", ["load xk", "one server fewer"])
def test_a_capacity_question_with_no_problem_window_takes_the_days_busiest(w, setting):
    """A capacity question checks every goal of the pool, so it needs no
    missed window and no hour that looked off: its traffic is the day's
    busiest window with its warm-up hour (#487)."""
    _capacity_round(w, setting)
    w.router(lambda t: 90.0 if at("18:00") <= t < at("18:30") else 60.0)
    w.router_sizes()
    w.build()
    doc, rec = w.files()
    assert TR.problems(doc) == [] and rec["day_peak"] is True
    assert (rec["span"]["start"], rec["span"]["end"]) == ("17:00", "18:05")
    assert [r["warm_up"] for r in rec["windows"]] == [True] * 12 + [False]
    assert "the day's busiest 5-minute window" in rec["span"]["from"]["what"]
    assert "busiest 5-minute window only" in (w.study / "twin" / TR.TRAFFIC).read_text()
    peak = TR.day_peak(w.ws, CASE, DAY)
    assert yaml.safe_load(peak["traffic"]) == doc


def test_a_capacity_question_on_a_missed_goal_keeps_the_missed_windows(w):
    """A finding on a missed goal builds its traffic from the missed
    windows, as before, also when its round is a capacity question."""
    _capacity_round(w, "one server fewer", goal=True)
    w.usual()
    w.build()
    _doc, rec = w.files()
    assert (rec["span"]["start"], rec["span"]["end"]) == ("09:00", "11:00")
    assert "the windows goal ttft-p95 missed" in rec["span"]["from"]["what"]
    assert "day_peak" not in rec


def test_a_setting_that_is_no_capacity_question_still_needs_a_problem_window(w):
    _capacity_round(w, "max_num_seqs")
    w.router()
    w.router_sizes()
    with pytest.raises(TR.TrafficError, match="no problem window"):
        w.build()
    assert TR.capacity_question({"escalation": {"to": "rung3", "setting": "load"}}) is None
    assert TR.capacity_question({}) is None


def test_no_problem_window_once_the_day_is_settled_is_the_round_s_answer(w):
    """The floor ran and the day's goal verdict says the goal missed no
    window: building again finds no window again, every day. So it is
    Unfit, recorded in the study for that day (exits.twin_failed reads it
    as the round's answer), not a step held as stuck and run again (#209)."""
    w.router()
    w.router_sizes()
    w.missed()                                 # the goal met every window that day
    w.floor(["10:00"], day="2026-01-09")
    with pytest.raises(TR.Unfit, match="no problem window"):
        w.build()
    bad = T.read_unfit(w.study)
    assert (bad["box"], bad["day"]) == ("traffic", DAY) and "no problem window" in bad["why"]


def test_a_day_with_no_series_or_a_bad_day_stops(w):
    with pytest.raises(TR.TrafficError) as e:
        w.build()
    assert "no series are saved" in str(e.value)
    with pytest.raises(TR.TrafficError) as e:
        w.build("10-01-2026")
    assert "not a day" in str(e.value)


def test_a_twin_of_another_day_in_the_folder_stops_it(w):
    w.usual()
    t = w.study / "twin"
    t.mkdir()
    (t / T.RECORD).write_text(json.dumps({"day": "2026-01-09"}))
    with pytest.raises(TR.TrafficError) as e:
        w.build()
    assert "the twin built for 2026-01-09" in str(e.value)
    (t / T.RECORD).write_text(json.dumps({"day": DAY}))
    w.build()
    assert (t / TR.TRAFFIC).is_file() and (t / T.RECORD).is_file()


def test_the_cli_says_what_it_wrote(w):
    w.usual()
    code, out, _err = _cli("sim", "traffic", "--case", CASE, "--day", DAY,
                           "--workspace", str(w.ws))
    assert code == 0
    assert "09:00 to 11:00 UTC" in out and "24 windows of 5 minutes" in out
    assert "shared prefix (opening tokens prompts have in common): 167 tokens" in out
    assert "run it with: blis run --workload-spec traffic.yaml" in out
    code, out, _err = _cli("sim", "traffic", "--case", CASE, "--day", DAY,
                           "--workspace", str(w.ws), "--json")
    assert code == 0 and json.loads(out)["record"]["span"]["windows"] == 24


# --------------------------------------------------------------------------- #
# The pieces
# --------------------------------------------------------------------------- #


def test_empirical_tables():
    assert TR.empirical({10.0: 4.0, 30.0: 8.0, INF: 10.0}) == {"5": 0.4, "20": 0.4,
                                                              "30": 0.2}
    assert TR.empirical({1.0: 1.0, INF: 1.0}) == {"1": 1.0}
    assert TR.empirical({10.0: 0.0, INF: 0.0}) is None
    assert TR.empirical({INF: 5.0}) is None     # no finite edge: sizes can't be told
    assert TR.empirical(None) is None


def test_spread_keeps_the_total_in_whole_requests():
    assert TR.spread(7, 3) == [3, 2, 2]
    assert TR.spread(6, 3) == [2, 2, 2]
    assert TR.spread(0, 2) == [0, 0]


def test_the_trace_rate_gives_blis_exactly_the_count():
    # BLIS v0.26.0 makes ceil(trace_rate x window seconds) requests in a window.
    assert TR.trace_rate(2) == 0.006666 and TR.trace_rate(600) == 2.0
    assert TR.trace_rate(0) == 0.0
    for n in range(3001):
        r = yaml.safe_load(yaml.safe_dump(TR.trace_rate(n)))
        assert math.ceil(r * TR.WINDOW_S) == n, n


def _good():
    return {"version": "2", "aggregate_rate": 0.0, "clients": [{
        "id": "c", "rate_fraction": 1.0, "arrival": {"process": "poisson"},
        "input_distribution": {"type": "empirical", "params": {"10": 1.0}},
        "output_distribution": {"type": "empirical", "params": {"5": 1.0}},
        "lifecycle": {"windows": [{"start_us": 0, "end_us": 10, "trace_rate": 1.5}]}}]}


@pytest.mark.parametrize("change, words", [
    (lambda d: d.update(made_up=1), "does not know the key 'made_up'"),
    (lambda d: d["clients"][0].update(prefix_tokens=5), "does not know the key"),
    (lambda d: d["clients"][0]["lifecycle"]["windows"][0].pop("trace_rate"),
     "absolute rate mode"),
    (lambda d: d["clients"][0]["lifecycle"]["windows"][0].update(rate=1), "does not know"),
    (lambda d: d["clients"][0].update(rate_fraction=0), "rate_fraction must be a positive"),
    (lambda d: d["clients"][0]["arrival"].update(process="bursty"), "unknown arrival"),
    (lambda d: d["clients"][0]["input_distribution"].update(params={"ten": 1.0}),
     "not an integer"),
    (lambda d: d["clients"][0]["input_distribution"].update(params={}), "needs a file"),
    (lambda d: d["clients"][0]["input_distribution"].update(type="zipf"),
     "unknown distribution type"),
    (lambda d: d["clients"][0]["output_distribution"].update(params={"5": 0.0}),
     "no token count"),
    (lambda d: d["clients"][0]["lifecycle"]["windows"][0].update(end_us=0), "<= start_us"),
    (lambda d: d["clients"][0]["lifecycle"]["windows"][0].update(start_us=1.5),
     "whole microseconds"),
    (lambda d: d["clients"][0]["lifecycle"].update(windows=[]), "no windows"),
    (lambda d: d["clients"][0].update(prefix_length=-1), "prefix_length"),
    (lambda d: d["clients"][0].update(slo_class="gold"), "unknown slo_class"),
    (lambda d: d.update(clients=[]), "no client"),
    (lambda d: d.update(version="3"), "version"),
    (lambda d: d.update(aggregate_rate=-1), "aggregate_rate"),
])
def test_the_format_rules_refuse_what_blis_refuses(change, words):
    assert TR.problems(_good()) == []
    d = _good()
    change(d)
    got = TR.problems(d)
    assert got and any(words in g for g in got), got


def test_the_vllm_size_histograms_are_recorded_for_every_pool():
    from ascender.recorder import rawdata
    got = rawdata.check_metrics()
    assert got["vllm:request_prompt_tokens_bucket"] == "namespace"
    assert got["vllm:request_generation_tokens_bucket"] == "namespace"


# --------------------------------------------------------------------------- #
# The goals the pool missed that day (#492)
# --------------------------------------------------------------------------- #

def _goals_json(tmp_path, day, pools):
    p = tmp_path / "snapshots" / day / "verdict" / "goals.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"snapshot_id": day, "pools": pools}))
    return p


def test_missed_that_day_lists_the_pool_s_missed_service_goals_only(tmp_path):
    _goals_json(tmp_path, "2026-11-14", {
        "pool-a": {"goals": [
            {"id": "ttft-p90", "what": "TTFT p90", "result": "missed", "measure": "histogram"},
            {"id": "errors", "what": "error share", "result": "met", "measure": "epp_ratio"},
            {"id": "spare", "what": "room kept", "result": "missed", "measure": "headroom"},
            {"id": "hits", "result": "not known"}]},
        "pool-b": {"goals": [{"id": "other", "result": "missed", "measure": "histogram"}]}})
    m = TR.missed_that_day(tmp_path, "2026-11-14", "pool-a")
    assert m == {"day": "2026-11-14", "file": "snapshots/2026-11-14/verdict/goals.json",
                 "goals": [{"id": "ttft-p90", "what": "TTFT p90"}]}
    assert TR.missed_words(m) == ("the pool missed 1 service goal(s) on 2026-11-14 "
                                  "(snapshots/2026-11-14/verdict/goals.json): "
                                  "goal ttft-p90 (TTFT p90)")


def test_missed_that_day_says_none_when_every_goal_is_met(tmp_path):
    _goals_json(tmp_path, "2026-11-14", {"pool-a": {"goals": [
        {"id": "ttft-p90", "result": "met", "measure": "histogram"}]}})
    m = TR.missed_that_day(tmp_path, "2026-11-14", "pool-a")
    assert m["goals"] == []
    assert TR.missed_words(m).startswith("the pool missed no service goal on 2026-11-14")


@pytest.mark.parametrize("body, why", [
    (None, "the day has no goal check"),
    ("{not json", "the day's goal check can't be read"),
    (json.dumps({"pools": {"pool-b": {}}}), "has no result for pool pool-a")])
def test_missed_that_day_says_why_it_is_not_known(tmp_path, body, why):
    if body is not None:
        p = _goals_json(tmp_path, "2026-11-14", {})
        p.write_text(body)
    m = TR.missed_that_day(tmp_path, "2026-11-14", "pool-a")
    assert "goals" not in m and why in m["why"]
    assert TR.missed_words(m).startswith(
        "whether the pool missed a service goal on 2026-11-14 is not known: ")


def test_a_run_prepared_before_it_was_carried_adds_no_line():
    assert TR.missed_words(None) is None

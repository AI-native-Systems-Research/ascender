"""Phase 8: the local replay's start, load, check and stop, on fake pinned tools.

test_phase8_promlocal.py replays through the real prometheus and promtool,
and skips where they are not installed (CI). These tests put two small
Python programs where the pinned ones live, so `build_tsdb`, `serve`,
`check_day`, `replay_local` and `lines` run everywhere:

    promtool     records its arguments; fails when FAKE_PROMTOOL_FAIL is set
    prometheus   records its arguments, answers /-/ready and /api/v1/query
                 on the address it is given, with the reply FAKE_PROM_REPLY
                 holds for the question (or its default); records that it
                 was stopped when it gets SIGTERM; exits at once when
                 FAKE_PROM_EXIT is set

Nothing here downloads or reaches beyond 127.0.0.1.
"""
from __future__ import annotations

import gzip
import json
import sys
from pathlib import Path

import pytest

from ascender.rules import promlocal
from ascender.rules import replay as rp
from detectors.core import scope, traffic

import phase8_fakes as f8

PLAT = promlocal.platform_key()

PROMTOOL = """\
import json, os, sys
log = os.environ["FAKE_TOOLS_LOG"]
with open(log, "a", encoding="utf-8") as f:
    f.write(json.dumps({"prog": "promtool", "argv": sys.argv[1:],
                        "om_exists": os.path.isfile(sys.argv[-2])}) + "\\n")
if os.environ.get("FAKE_PROMTOOL_FAIL"):
    sys.stderr.write("fake promtool: bad sample line\\n")
    sys.exit(1)
"""

PROMETHEUS = """\
import json, os, signal, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlsplit
log = os.environ["FAKE_TOOLS_LOG"]

def note(**kw):
    with open(log, "a", encoding="utf-8") as f:
        f.write(json.dumps({"prog": "prometheus", **kw}) + "\\n")

def stopped(signum, frame):
    note(stopped=signal.Signals(signum).name)
    sys.exit(0)

signal.signal(signal.SIGTERM, stopped)
note(argv=sys.argv[1:])
if os.environ.get("FAKE_PROM_EXIT"):
    sys.exit(3)
listen = [a for a in sys.argv if a.startswith("--web.listen-address=")][0]
host, port = listen.split("=", 1)[1].rsplit(":", 1)
replies = json.loads(open(os.environ["FAKE_PROM_REPLY"], "rb").read())

class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        if self.path == "/-/ready":
            body, kind = b"ready", "text/plain"
        else:
            note(asked=self.path)
            query = parse_qs(urlsplit(self.path).query).get("query", [""])[0]
            body = json.dumps(replies["by_query"].get(query, replies["default"])).encode()
            kind = "application/json"
        self.send_response(200)
        self.send_header("content-type", kind)
        self.send_header("content-length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

HTTPServer((host, int(port)), H).serve_forever()
"""


@pytest.fixture
def fake_tools(tmp_path, monkeypatch):
    """{program: path} for the two fakes, laid out as the pinned install."""
    folder = promlocal.install_dir(tmp_path / "tools", PLAT)
    folder.mkdir(parents=True)
    tools = {}
    for name, src in (("promtool", PROMTOOL), ("prometheus", PROMETHEUS)):
        p = folder / name
        p.write_text(f"#!{sys.executable}\n{src}", encoding="utf-8")
        p.chmod(0o755)
        tools[name] = p
    log = tmp_path / "fake-tools.jsonl"
    reply = tmp_path / "reply.json"
    reply.write_text(json.dumps({
        "default": _vector([({"namespace": f8.NS["maple"], traffic.EPP_LABEL: f8.EPP["maple"],
                              "name": "maple-pool"}, "10.5")]),
        # The which-pool question answers what the saved day holds for the
        # pool's namespace, plus rows of other namespaces (both spellings),
        # which the check must leave out on both sides.
        "by_query": {traffic.EPP_POOL_QUERY: _vector(
            [({**lab, "name": "maple-pool"}, "1") for lab in (
                {"namespace": f8.NS["maple"], traffic.EPP_LABEL: f8.EPP["maple"]},
                {"namespace": f8.NS["maple"], traffic.EPP_LABEL: "maple-epp-v1"})]
            + [({"namespace": f8.NS["oak"], traffic.EPP_LABEL: f8.EPP["oak"],
                 "name": "oak-pool"}, "1"),
               ({"exported_namespace": "new-serving", "name": "new-pool"}, "1")])}}),
        encoding="utf-8")
    monkeypatch.setenv("FAKE_TOOLS_LOG", str(log))
    monkeypatch.setenv("FAKE_PROM_REPLY", str(reply))
    for name in ("FAKE_PROMTOOL_FAIL", "FAKE_PROM_EXIT", "PROM_URL", "PROM_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    return tools


def _vector(rows):
    return {"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": lab, "value": [0, v]} for lab, v in rows]}}


def _log(tmp_path):
    p = tmp_path / "fake-tools.jsonl"
    if not p.is_file():
        return []
    return [json.loads(x) for x in p.read_text(encoding="utf-8").splitlines()]


def _stops(tmp_path):
    return [x["stopped"] for x in _log(tmp_path) if "stopped" in x]


def _workspace(tmp_path):
    from detectors.core.tests import helpers
    ws = tmp_path / "ws"
    f8.write_workspace(ws)
    helpers.write_test_facts(ws)
    std = f8.labels_for("llm_d_epp_std_dev_kv_cache_utilization", "maple", 0)
    for d in f8.days(2):
        f8.write_day(ws, d, {
            "llm_d_epp_request_total": {"maple": "live"},
            "llm_d_epp_std_dev_kv_cache_utilization": {"maple": [("gauge", {"name": "maple-pool",
                                                                            "pod": std["pod"]})]},
            "vllm:kv_cache_usage_perc": {"maple": "gauge"},
            "vllm:num_requests_running": {"maple": "gauge"}})
    rules = tmp_path / "rules"
    rules.mkdir()
    (rules / "new.yaml").write_text(
        "- id: made-up-running\n  title: Busiest server's running requests\n"
        "  family: imbalance\n  query: 'max(avg_over_time(vllm:num_requests_running"
        "{$VLLM_SELECTOR}[$LOOKBACK]))'\n  unit: count\n  confidence: high\n"
        "  explain: 'Value {value}.'\n  tags: [headroom]\n", encoding="utf-8")
    fit = tmp_path / "fit.yaml"
    fit.write_text("schema: fitted/1\npools:\n  maple:\n    rules:\n      made-up-running:\n"
                   "        state: 'on'\n        why: test\n        levels: {}\n", encoding="utf-8")
    return ws, rules, fit


# --------------------------------------------------------------------------- #
# The whole local replay
# --------------------------------------------------------------------------- #


def test_a_local_replay_loads_each_day_checks_replays_and_stops_prometheus(tmp_path, fake_tools):
    ws, rules, fit = _workspace(tmp_path)
    before = f8.tree(ws)
    said = []
    res = promlocal.replay_local(ws, "maple", scratch=tmp_path / "s", rules=rules, fitted=fit,
                                 days=[f8.days(2)[1]], tools=fake_tools, say=said.append)
    log = _log(tmp_path)

    # promtool turned each loaded day's OpenMetrics file into blocks, and the
    # file was there when it ran and gone after.
    tool_runs = [x for x in log if x["prog"] == "promtool"]
    assert [x["argv"][:3] for x in tool_runs] == [["tsdb", "create-blocks-from", "openmetrics"]] * 2
    assert all(x["om_exists"] for x in tool_runs)
    assert [Path(x["argv"][3]).name for x in tool_runs] == [f"{d}.om" for d in f8.days(2)]
    assert list((tmp_path / "s" / "local" / "openmetrics").iterdir()) == []
    assert res["loaded_days"] == f8.days(2) and res["days"] == [f8.days(2)[1]]
    assert "made-up-running" in res["added"] and res["watched"] == ["made-up-running"]
    assert set(promlocal.TRAFFIC_METRICS) <= set(res["metrics"])
    assert "llm_d_epp_ready_endpoints" in res["metrics_with_no_raw_data"]

    # prometheus listened on 127.0.0.1 only, with no scrape targets, and was
    # stopped when the replay ended.
    [start] = [x for x in log if x["prog"] == "prometheus" and "argv" in x]
    listen = [a for a in start["argv"] if a.startswith("--web.listen-address=")]
    assert len(listen) == 1
    assert listen[0].startswith(f"--web.listen-address={promlocal.LOCAL_HOST}:")
    cfg = Path([a for a in start["argv"] if a.startswith("--config.file=")][0].split("=", 1)[1])
    assert "scrape_configs: []" in cfg.read_text(encoding="utf-8")
    assert f"--storage.tsdb.path={tmp_path / 's' / 'local' / 'tsdb'}" in start["argv"]
    [url] = [s.split(" at ", 1)[1] for s in said if s.startswith("local Prometheus at ")]
    assert url == f"http://{listen[0].split('=', 1)[1]}"
    assert _stops(tmp_path) == ["SIGTERM"]                  # stopped by its handle, once

    # The saved replies of the replayed day were asked again and compared.
    [check] = res["checks"]
    assert check["day"] == f8.days(2)[1]
    assert any(x.get("asked", "").startswith("/api/v1/query?") for x in log)
    # A cluster-wide question compares the pool's namespace only: the other
    # namespaces' rows, saved or local, are left out, so the which-pool
    # question is the same; the made-up answer to the others is not.
    rows = {x["label"]: x for cls in ("exact", "approximate") for x in check[cls]["differ"]}
    assert traffic.question_label("epp_pools") not in rows
    assert check["approximate"]["same"] == 1
    assert rows[traffic.question_label("traffic")]["series"] == 2  # 5 saved, 2 maple's
    assert all(lab.get("namespace") == f8.NS["maple"] for x in rows.values()
               for lab in x["only_saved"] + x["only_local"])
    total = res["check_summary"]["exact"]["asked"] + res["check_summary"]["approximate"]["asked"]
    assert total == check["exact"]["asked"] + check["approximate"]["asked"] >= 1
    assert res["check_summary"]["rel_tol"] == promlocal.REL_TOL

    # The rule pack ran against the local copy and its answer is the fake's.
    [day] = res["by_day"]
    row = day["rules"]["made-up-running"]["replay"]
    assert day["ran"] and row["value"] == pytest.approx(10.5)
    saved = json.loads((tmp_path / "s" / "replay-local.json").read_text(encoding="utf-8"))
    assert saved["schema"] == promlocal.SCHEMA and saved["prometheus"] == promlocal.VERSION
    assert (tmp_path / "s" / "logs" / f"{f8.days(2)[1]}.txt").is_file()
    text = promlocal.lines(res)
    assert text[0] == (f"Local Prometheus {promlocal.VERSION}, loaded 2 day(s) of raw data "
                       f"for {len(res['metrics'])} metric(s).")
    assert any(x.startswith(f"  {f8.days(2)[1]}: made-up-running=") for x in text)
    assert f8.tree(ws) == before                            # the workspace is only read


def test_a_local_replay_loads_every_day_a_rule_reads_through_a_subquery(tmp_path, fake_tools):
    # A rule with a 3-day lookback, read through a subquery (the rule pack's
    # own `[$LOOKBACK:1m]` form), needs the 3 days before the replayed day.
    # The other rule's 48h lookback (later than "3d" as text) must not
    # shorten that.
    ws, rules, fit = _workspace(tmp_path)
    for d in f8.days(4)[2:]:
        f8.write_day(ws, d, {"vllm:num_requests_running": {"maple": "gauge"}})
    (rules / "new.yaml").write_text(
        "- id: made-up-busy\n  title: Share of the window with a request running\n"
        "  family: imbalance\n  lookback: 3d\n"
        "  query: 'max(avg_over_time((sum(vllm:num_requests_running{$VLLM_SELECTOR}) > bool 0)"
        "[$LOOKBACK:1m]))'\n  unit: ratio\n  confidence: high\n"
        "  explain: 'Value {value}.'\n  tags: [headroom]\n"
        "- id: made-up-running\n  title: Busiest server's running requests\n"
        "  family: imbalance\n  lookback: 48h\n  query: 'max(avg_over_time("
        "vllm:num_requests_running{$VLLM_SELECTOR}[$LOOKBACK]))'\n  unit: count\n"
        "  confidence: high\n  explain: 'Value {value}.'\n  tags: [headroom]\n",
        encoding="utf-8")
    res = promlocal.replay_local(ws, "maple", scratch=tmp_path / "s", rules=rules, fitted=fit,
                                 days=[f8.days(4)[3]], tools=fake_tools,
                                 only=["made-up-busy", "made-up-running"])
    assert res["loaded_days"] == f8.days(4)
    assert res["by_day"][0]["raw_data_missing_for"] == []


def test_a_local_replay_refuses_without_the_pinned_tools(tmp_path, monkeypatch):
    ws, rules, _ = _workspace(tmp_path)
    monkeypatch.setattr(promlocal, "installed", lambda tools=None: None)
    with pytest.raises(promlocal.ToolError, match="rules tools install"):
        promlocal.replay_local(ws, "maple", scratch=tmp_path / "s", rules=rules, fitted=None)


def test_a_local_replay_with_no_new_rule_has_nothing_to_replay(tmp_path, fake_tools):
    ws, _, _ = _workspace(tmp_path)
    with pytest.raises(rp.ReplayError, match="nothing to replay"):
        promlocal.replay_local(ws, "maple", scratch=tmp_path / "s", rules=None, fitted=None,
                               tools=fake_tools)
    assert _log(tmp_path) == []                             # nothing was started


# --------------------------------------------------------------------------- #
# Each step's failure
# --------------------------------------------------------------------------- #


def test_a_failed_promtool_stops_the_load_with_its_message(tmp_path, fake_tools, monkeypatch):
    ws, _, _ = _workspace(tmp_path)
    monkeypatch.setenv("FAKE_PROMTOOL_FAIL", "1")
    cluster = scope.load_cluster(ws / "cluster.yaml")
    with pytest.raises(promlocal.ToolError, match="promtool failed on .*bad sample line"):
        promlocal.build_tsdb(fake_tools, ws, cluster, "maple", f8.days(1),
                             ["vllm:num_requests_running"], tmp_path / "work")
    assert len([x for x in _log(tmp_path) if x["prog"] == "promtool"]) == 1


def test_a_prometheus_that_stops_at_start_is_reported(tmp_path, fake_tools, monkeypatch):
    monkeypatch.setenv("FAKE_PROM_EXIT", "1")
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(promlocal.ToolError, match="prometheus stopped at start"):
        with promlocal.serve(fake_tools, tmp_path / "tsdb", work, ready_s=30):
            pytest.fail("served although prometheus stopped")
    assert (work / "prometheus.log").is_file()


def test_prometheus_is_stopped_when_the_work_inside_fails(tmp_path, fake_tools):
    work = tmp_path / "work"
    work.mkdir()
    with pytest.raises(RuntimeError, match="made-up failure"):
        with promlocal.serve(fake_tools, tmp_path / "tsdb", work, ready_s=30) as url:
            assert url.startswith(f"http://{promlocal.LOCAL_HOST}:")
            raise RuntimeError("made-up failure")
    assert _stops(tmp_path) == ["SIGTERM"]


def test_promtool_arguments_must_be_text(fake_tools):
    with pytest.raises(promlocal.ToolError, match="must be text"):
        promlocal.run_promtool(fake_tools, ["tsdb", 3])


# --------------------------------------------------------------------------- #
# The pure parts the replay leans on
# --------------------------------------------------------------------------- #


def test_load_keeps_only_the_pools_namespace(tmp_path, fake_tools):
    ws, _, _ = _workspace(tmp_path)
    f8.write_day(ws, f8.days(1)[0], {"vllm:num_requests_running": {"maple": "gauge",
                                                                    "oak": "gauge"}})
    cluster = scope.load_cluster(ws / "cluster.yaml")
    got = promlocal.build_tsdb(fake_tools, ws, cluster, "maple", f8.days(1),
                               ["vllm:num_requests_running"], tmp_path / "work")
    # two maple servers, four readings each; oak's two servers are left out
    assert got["samples"] == {f8.days(1)[0]: {"vllm:num_requests_running": 8}}


def test_openmetrics_lines_escape_labels_and_spell_special_values(tmp_path):
    snap = tmp_path / "snap"
    folder = snap / "series" / "m_x"
    folder.mkdir(parents=True)
    body = {"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": {"__name__": "m:x", "a": 'say "hi"\\\n'}, "values": [[2, "NaN"], [1, "+Inf"]]},
        {"metric": {"__name__": "other"}, "values": [[1, "1"]]},
        {"metric": {"__name__": "m:x", "drop": "yes"}, "values": [[1, "1"]]},
        {"metric": {}, "values": [[1, "-Inf"]]}]}}
    (folder / "0000.json.gz").write_bytes(gzip.compress(json.dumps(body).encode()))
    got = list(promlocal.day_lines(snap, "m:x", lambda lab: "drop" not in lab))
    assert got == ["m:x -Inf 1.000\n",
                   'm:x{a="say \\"hi\\"\\\\\\n"} +Inf 1.000\n',
                   'm:x{a="say \\"hi\\"\\\\\\n"} NaN 2.000\n']
    assert list(promlocal.day_lines(tmp_path / "none", "m:x", lambda lab: True)) == []


def test_compare_handles_scalars_nan_and_other_reply_kinds():
    def scalar(v):
        return {"data": {"resultType": "scalar", "result": [0, str(v)]}}
    assert promlocal.compare(scalar(2.0), scalar(2.01))["same"] is True
    nan = {"data": {"resultType": "vector", "result": [{"metric": {}, "value": [0, "NaN"]}]}}
    assert promlocal.compare(nan, nan)["same"] is True
    zero = {"data": {"resultType": "vector", "result": [{"metric": {}, "value": [0, "0"]}]}}
    assert promlocal.compare(zero, zero)["worst_rel_diff"] == 0
    matrix = {"data": {"resultType": "matrix", "result": []}}
    assert promlocal.compare(matrix, zero) == {"same": None,
                                               "why": "not an instant vector or scalar"}
    assert promlocal.compare(zero, None)["same"] is None


def test_compare_says_nan_or_infinity_against_a_number_differs():
    def vec(v):
        return {"data": {"resultType": "vector", "result": [{"metric": {}, "value": [0, v]}]}}
    for saved, local in (("5", "NaN"), ("NaN", "5"), ("+Inf", "5"), ("5", "-Inf"),
                         ("+Inf", "-Inf"), ("NaN", "+Inf")):
        got = promlocal.compare(vec(saved), vec(local))
        assert got["same"] is False, (saved, local)
        assert got["worst_rel_diff"] == 1.0, (saved, local)
    assert promlocal.compare(vec("+Inf"), vec("+Inf"))["same"] is True


def test_metric_names_skip_grouping_words():
    q = 'sum by (pod) (rate(a_total{x="1"}[5m])) / on (pod) b{y="2"}'
    assert promlocal.metric_names(q) == {"a_total", "b"}
    assert promlocal.window_s("up") == 0


def test_lines_name_every_flag_a_day_can_carry():
    res = {"prometheus": promlocal.VERSION, "loaded_days": ["d1"], "metrics": ["m"],
           "metrics_with_no_raw_data": ["m2", "m3"],
           "check_summary": {"rel_tol": 0.01,
                             "exact": {"asked": 2, "same": 1, "worst_rel_diff": 0.5},
                             "approximate": {"asked": 0, "same": 0, "worst_rel_diff": 0}},
           "checks": [{"day": "d1", "exact": {"differ": [{"label": "traffic",
                                                          "worst_rel_diff": 0.5}]}}],
           "by_day": [{"day": "d1", "partial_7d": "only 1 of 7 days stored",
                       "raw_data_missing_for": ["d0"], "ran": False,
                       "rules": {"r1": {"replay": None},
                                 "r2": {"replay": {"verdict": "warn", "value_fmt": "3"}}}}]}
    out = promlocal.lines(res)
    assert out[1] == "Check against the saved replies (same within 1%):"
    assert "1 of 2 the same (worst difference 50.00%)" in out[2]
    assert "No raw data stored for: m2, m3." in out
    assert "  d1 traffic: differs (worst 50.00%)" in out
    assert out[-1] == ("  d1: r1=no verdict (None); r2=warn (3)  [only 1 of 7 days stored; "
                       "raw data missing for d0; the rule pack wrote no output (see logs/)]")

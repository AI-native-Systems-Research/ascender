"""The recorder with several pools (gap 13, decision Q25). No network: a fake client.

A problem with one pool never stops another pool's recording, and a
one-pool workspace records exactly what it did before.
"""
from __future__ import annotations

import gzip
import json
from datetime import date

import pytest

from ascender.recorder import daily, lists, rawdata, record
from ascender.recorder.model import Question, Reply, to_json
from detectors.core.tests import helpers

DAY = date(2026, 11, 19)
MOMENT = "2026-11-19T23:59:59Z"
ONE = ("cluster_id: c\nprometheus:\n  url: https://p.example.test\n  token_file: /nonexistent\n"
       "pools:\n  - id: alpha\n    namespace: ns-a\n")
TWO = ONE + "  - id: beta\n    namespace: ns-b\n"


def tq(query, pool):
    return Question(tool="rule_pack", label="x", query=query, kind="instant", time=MOMENT,
                    pool=pool)


def matrix(n_series, n_points, ns):
    return {"status": "success", "data": {"resultType": "matrix", "result": [
        {"metric": {"namespace": ns, "pod": f"p{i}"},
         "values": [[1000 + 30 * k, "1"] for k in range(n_points)]} for i in range(n_series)]}}


class Client:
    """Series counts say 2 series per metric; chunks return a small matrix.
    `fail`: namespaces whose every request fails; `status`: its HTTP status."""

    def __init__(self, fail=(), status=503, slow=0.1):
        self.asked, self.fail, self.status, self.slow = [], set(fail), status, slow

    def ask(self, question):
        self.asked.append(question)
        ns = next((n for n in ("ns-a", "ns-b") if f'"{n}"' in question.query), None)
        if ns in self.fail:
            return Reply(question=question, captured_at=MOMENT, ok=False,
                         http_status=self.status, error=f"HTTP {self.status}", elapsed_s=0.1)
        if question.label == "series_count":
            body = {"status": "success", "data": {"resultType": "vector", "result": [
                {"metric": {"metric": "vllm:num_requests_running"}, "value": [0, "2"]}]}}
        else:
            body = matrix(2, 10, ns)
        return Reply(question=question, captured_at=MOMENT, ok=True, http_status=200,
                     body=body, elapsed_s=self.slow)

    def close(self):
        pass


def _ws(tmp_path, cluster, pools=("alpha",), watched=None):
    """A workspace; `watched`: the pools given facts (default: every pool),
    the others are onboarding (ascender.pool_state)."""
    w = tmp_path / "ws"
    snap = w / "snapshots" / "2026-11-17"
    snap.mkdir(parents=True)
    (w / "cluster.yaml").write_text(cluster)
    helpers.write_test_facts(w, watched)
    (w / "recording.yaml").write_text("start: 2026-11-19\n")
    lines = [to_json(tq(f'max(vllm:num_requests_running{{namespace="ns-{p[0]}"}})', p)) + "\n"
             for p in pools]
    (snap / "questions.jsonl").write_text("".join(lines))
    return w


def quiet(_s):
    pass


# --------------------------------------------------------------------------- #
# One pool: exactly as before
# --------------------------------------------------------------------------- #


def test_one_pool_keeps_the_plain_file_names_and_labels(tmp_path):
    w = _ws(tmp_path, ONE)
    c = Client()
    rawdata.export_day(w, DAY, client=c, pause_s=0, out=quiet)
    folder = w / "snapshots" / "2026-11-19"
    assert [q.label for q in c.asked] == ["series_count", "export.vllm:num_requests_running.0000"]
    assert c.asked[0].pool == "_cluster"                     # the count question as before
    assert (folder / "series-count.json").is_file()
    assert (folder / "series" / "vllm_num_requests_running" / "0000.json.gz").is_file()
    assert not list(folder.glob("series-count.*.json"))
    line = json.loads((folder / "export.jsonl").read_text().splitlines()[0])
    assert line["label"] == "export.vllm:num_requests_running.0000" and line["pool"] == "alpha"


def test_one_pool_spent_budget_still_stops_the_run(tmp_path):
    w = _ws(tmp_path, ONE)
    with pytest.raises(rawdata.StopExport):
        rawdata.export_day(w, DAY, client=Client(fail={"ns-a"}), pause_s=0, out=quiet)


# --------------------------------------------------------------------------- #
# Several pools
# --------------------------------------------------------------------------- #


def test_two_namespaces_each_get_their_own_files_and_the_same_queries(tmp_path):
    w = _ws(tmp_path, TWO, pools=("alpha", "beta"))
    c = Client()
    stats = rawdata.export_day(w, DAY, client=c, pause_s=0, out=quiet)
    folder = w / "snapshots" / "2026-11-19"
    assert stats["ok"] == 2 and "stopped" not in stats
    assert (folder / "series-count.ns-a.json").is_file()
    assert (folder / "series-count.ns-b.json").is_file()
    assert not (folder / "series-count.json").exists()
    assert {q.pool for q in c.asked if q.label == "series_count"} == {"alpha", "beta"}
    for ns in ("ns-a", "ns-b"):
        chunk = folder / "series" / "vllm_num_requests_running" / f"0000.{ns}.json.gz"
        body = json.loads(gzip.decompress(chunk.read_bytes()))
        assert {r["metric"]["namespace"] for r in body["data"]["result"]} == {ns}
    # alpha's export questions are the same text and window as with one pool
    alone = Client()
    rawdata.export_day(_ws(tmp_path / "one", ONE), DAY, client=alone, pause_s=0, out=quiet)
    a_two = [(q.query, q.start, q.end, q.step) for q in c.asked if '"ns-a"' in q.query]
    a_one = [(q.query, q.start, q.end, q.step) for q in alone.asked]
    assert a_two == a_one
    # a rerun sends nothing
    again = Client()
    assert rawdata.export_day(w, DAY, client=again, pause_s=0, out=quiet)["skipped"] == 2
    assert again.asked == []
    assert rawdata.preview_export(w, DAY) == 0


def test_a_failing_namespace_never_stops_the_other(tmp_path):
    w = _ws(tmp_path, TWO, pools=("alpha", "beta"))
    said = []
    stats = rawdata.export_day(w, DAY, client=Client(fail={"ns-b"}), pause_s=0,
                               out=said.append)
    folder = w / "snapshots" / "2026-11-19"
    assert (folder / "series" / "vllm_num_requests_running" / "0000.ns-a.json.gz").is_file()
    assert set(stats["stopped"]) == {"ns-b"}
    assert any("ns-b" in s and "other pools go on" in s for s in said)
    # alpha is done; beta's day stays due
    left = {r["namespace"]: r["left"] for r in rawdata.export_preview(w, DAY)}
    assert left == {"ns-a": 0, "ns-b": None}


def test_a_failing_first_namespace_never_stops_the_second(tmp_path):
    w = _ws(tmp_path, TWO, pools=("alpha", "beta"))
    stats = rawdata.export_day(w, DAY, client=Client(fail={"ns-a"}), pause_s=0, out=quiet)
    assert set(stats["stopped"]) == {"ns-a"} and stats["ok"] == 1


def test_errors_spend_each_namespace_its_own_budget(tmp_path):
    w = _ws(tmp_path, TWO, pools=("alpha", "beta"))

    class ChunksFail(Client):
        def ask(self, question):
            r = super().ask(question)
            if question.label.startswith("export.") and question.label.endswith("ns-b"):
                return Reply(question=question, captured_at=MOMENT, ok=False, http_status=503,
                             error="HTTP 503", elapsed_s=0.1)
            return r

    stats = rawdata.export_day(w, DAY, client=ChunksFail(), pause_s=0, out=quiet,
                               budget={"ns-b": [1]})
    assert set(stats["stopped"]) == {"ns-b"} and stats["ok"] == 1


def test_a_slow_server_or_a_refused_token_stops_every_pool(tmp_path):
    w = _ws(tmp_path, TWO, pools=("alpha", "beta"))
    with pytest.raises(rawdata.StopExport, match="took"):
        rawdata.export_day(w, DAY, client=Client(slow=99), pause_s=0, out=quiet)
    w2 = _ws(tmp_path / "b", TWO, pools=("alpha", "beta"))

    class Refused(Client):
        def ask(self, question):
            if question.label.startswith("export."):
                return Reply(question=question, captured_at=MOMENT, ok=False, http_status=401,
                             error="HTTP 401", elapsed_s=0.1)
            return super().ask(question)

    with pytest.raises(rawdata.StopExport, match="token"):
        rawdata.export_day(w2, DAY, client=Refused(), pause_s=0, out=quiet)


# --------------------------------------------------------------------------- #
# Which pools a day is recorded for
# --------------------------------------------------------------------------- #


def _listed(w, day, cluster_text):
    snap = w / "snapshots" / day
    (snap / "config-used" / "cluster").mkdir(parents=True, exist_ok=True)
    (snap / "config-used" / "cluster" / "cluster.yaml").write_text(cluster_text)
    if not (snap / "questions.jsonl").is_file():
        (snap / "questions.jsonl").write_text(
            to_json(tq('max(vllm:num_requests_running{namespace="ns-a"})', "alpha")) + "\n")


def test_a_pool_added_later_never_makes_a_recorded_day_due(tmp_path):
    w = _ws(tmp_path, ONE)
    (w / "recording.yaml").write_text("start: 2026-11-19\nepp_info_from: 2026-11-19\n")
    _listed(w, "2026-11-19", ONE)
    rawdata.export_day(w, DAY, client=Client(), pause_s=0, out=quiet)
    qs = record.day_questions("2026-11-19", w)
    folder = w / "snapshots" / "2026-11-19"
    (folder / "replies").mkdir(exist_ok=True)
    (folder / "replies" / "replies.jsonl").write_text("".join(
        to_json(Reply(question=q, captured_at=MOMENT, ok=True, http_status=200, body={})) + "\n"
        for q in qs))
    (folder / "manifest.json").write_text("{}")
    assert daily.day_complete(w, DAY)
    (w / "cluster.yaml").write_text(TWO)            # the owner adds a pool
    assert daily.day_complete(w, DAY)                # the old day is not asked again
    assert record.listed_pools(w, "2026-11-19") == ["alpha"]
    assert [q.pool for q in record.epp_info_questions("2026-11-19", w)] == ["alpha"]
    assert [u.namespace for u in rawdata.export_units(w, DAY)] == ["ns-a"]
    # a day with no list yet is recorded for both
    assert [q.pool for q in record.epp_info_questions("2026-11-20", w)] == ["alpha", "beta"]
    assert [u.namespace for u in rawdata.export_units(w, date(2026, 11, 20))] == ["ns-a", "ns-b"]


def test_a_reused_list_follows_the_current_pools(tmp_path):
    w = _ws(tmp_path, TWO, pools=("alpha", "beta"))
    _listed(w, "2026-11-19", ONE)
    (w / "snapshots" / "2026-11-19" / "not_collected.json").write_text(json.dumps(
        [{"what": lists.LIST_NOT_BUILT, "why": "reused"}]))
    assert record.listed_pools(w, "2026-11-19") is None
    assert [p["id"] for p in record.day_pools(w, "2026-11-19")] == ["alpha", "beta"]


def test_the_preview_counts_each_namespace_and_says_how(tmp_path):
    w = _ws(tmp_path, TWO, pools=("alpha", "beta"))
    measure = w / "snapshots" / "_measure" / "2026-11-20"
    measure.mkdir(parents=True)
    (measure / "measure.json").write_text(json.dumps({
        "namespace": "ns-a", "series_count": {"vllm:num_requests_running": 64},
        "trials": {"vllm": {"bytes_per_reading": 30.0}}}))
    n, _bytes, rows = rawdata.requests_left(w, DAY)
    by = {r["namespace"]: r for r in rows}
    assert by["ns-a"]["requests"] == 2 and by["ns-a"]["estimate"]["how"].startswith("from")
    # an upper guess: one chunk per metric, the daily checks' inputs included
    checks = len(rawdata.check_metrics())
    assert by["ns-b"]["requests"] == checks + 1 and "upper guess" in by["ns-b"]["estimate"]["how"]
    assert n == 2 + checks + 1


# --------------------------------------------------------------------------- #
# The question list
# --------------------------------------------------------------------------- #


def test_one_pools_failed_dry_run_leaves_the_others_listed(tmp_path, monkeypatch):
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(TWO)
    helpers.write_test_facts(w)
    real_run = lists._run

    def run(cmd, cwd, env):
        if "beta" in cmd:
            raise RuntimeError("dry run failed (exit 2): made up")
        return real_run(cmd, cwd, env)

    monkeypatch.setattr(lists, "_run", run)
    dry = lists.run_dry_runs(lists.DEFAULT_DETECTORS, MOMENT, w)
    assert set(dry["failed"]) == {"beta"}
    for tool in lists.TOOLS:
        assert [r["pool"] for r in dry[tool]["runs"]] == ["alpha"]


def test_every_pool_failing_still_fails_the_list(tmp_path, monkeypatch):
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(TWO)
    helpers.write_test_facts(w)

    def run(cmd, cwd, env):
        raise RuntimeError("dry run failed (exit 2): made up")

    monkeypatch.setattr(lists, "_run", run)
    with pytest.raises(RuntimeError, match="made up"):
        lists.run_dry_runs(lists.DEFAULT_DETECTORS, MOMENT, w)


# --------------------------------------------------------------------------- #
# A new pool, onboarding (step 2)
# --------------------------------------------------------------------------- #


def test_an_onboarding_pool_records_the_librarys_metrics_in_its_own_namespace(tmp_path):
    from ascender import pool_state
    from ascender.rules import library
    w = _ws(tmp_path, TWO, pools=("alpha",), watched=["alpha"])
    assert pool_state.pool_state(w, "alpha").watched
    beta = pool_state.pool_state(w, "beta")
    assert beta.state == "onboarding" and beta.missing == pool_state.FACTS
    units = {u.namespace: u for u in rawdata.export_units(w, DAY)}
    # as before, plus the daily checks' inputs
    assert units["ns-a"].metrics == rawdata.check_metrics()
    assert "vllm:num_requests_running" in units["ns-a"].metrics
    b = units["ns-b"]
    assert b.metrics_from == f"{rawdata.ONBOARDING_METRICS}; {rawdata.CHECK_METRICS}"
    assert set(rawdata.check_metrics()) <= set(b.metrics)
    lib = library.load()
    for rule in lib.rules.values():
        for name in rule.needs + rule.context:
            assert name in b.metrics, name
            older = lib.metrics[name].older_name
            assert older is None or older in b.metrics, older
    assert b.metrics["DCGM_FI_DEV_GPU_UTIL"] == "exported_namespace"
    assert b.metrics["llm_d_epp_request_total"] == "namespace"
    c = Client()
    rawdata.export_day(w, DAY, client=c, pause_s=0, out=quiet)
    [count_b] = [q for q in c.asked if q.label == "series_count" and '"ns-b"' in q.query]
    assert "inference_objective_request_total" in count_b.query      # an older name too
    assert all('"ns-a"' not in q.query for q in c.asked if q.pool == "beta")


def test_an_onboarding_pool_in_a_shared_namespace_adds_to_the_watched_pools_list(tmp_path):
    shared = ONE + "    server_label: {name: g, value: a}\n" \
        "  - id: beta\n    namespace: ns-a\n    server_label: {name: g, value: b}\n"
    w = _ws(tmp_path, shared, pools=("alpha",), watched=["alpha"])
    [u] = rawdata.export_units(w, DAY)
    assert u.pools == ("alpha", "beta") and "vllm:num_requests_running" in u.metrics
    assert "llm_d_epp_request_total" in u.metrics and not u.qualified


# --------------------------------------------------------------------------- #
# The daily checks' own inputs (stalls, routers), for every pool
# --------------------------------------------------------------------------- #


def test_a_watched_pool_records_the_checks_inputs_its_questions_do_not_name(tmp_path):
    w = _ws(tmp_path, ONE)
    # the newest list asks only an EPP metric: no vLLM metric, no `up`
    q = tq('sum(llm_d_epp_request_total{namespace="ns-a"})', "alpha")
    (w / "snapshots" / "2026-11-17" / "questions.jsonl").write_text(to_json(q) + "\n")
    [u] = rawdata.export_units(w, DAY)
    for name in ("vllm:num_requests_running", "up", "vllm:num_requests_waiting",
                 "vllm:request_success_total", "llm_d_epp_request_total"):
        assert u.metrics[name] == "namespace", name
    assert u.metrics["DCGM_FI_DEV_GPU_UTIL"] == "exported_namespace"
    assert u.metrics_from == f"the detectors' questions; {rawdata.CHECK_METRICS}"


def test_a_watched_pool_with_an_empty_question_list_still_records_the_checks_inputs(tmp_path):
    w = _ws(tmp_path, ONE)
    (w / "snapshots" / "2026-11-17" / "questions.jsonl").write_text("")
    [u] = rawdata.export_units(w, DAY)
    assert u.metrics == rawdata.check_metrics()


def test_an_onboarding_pool_records_the_checks_inputs(tmp_path):
    w = _ws(tmp_path, TWO, pools=("alpha",), watched=["alpha"])
    b = {u.namespace: u for u in rawdata.export_units(w, DAY)}["ns-b"]
    assert b.metrics["vllm:num_requests_running"] == "namespace"
    assert b.metrics["up"] == "namespace"
    assert set(rawdata.check_metrics()) <= set(b.metrics)


def test_the_checks_inputs_never_take_a_summed_or_flow_control_metric(tmp_path):
    from ascender import routers, stalls
    from ascender.recorder import summed
    from ascender.sim import metrics as sim_metrics
    got = rawdata.check_metrics()
    assert not set(got) & (set(summed.METRICS) | set(summed.FLOW_METRICS))
    # the router check's TTFT histogram is saved summed over fairness_id, never raw
    assert routers.TTFT + "_bucket" not in got
    # the pool twin's traffic falls back to vLLM's own size histograms (issue #209)
    assert set(got) == set(stalls.RAW_INPUTS) | set(routers.RAW_INPUTS) | set(sim_metrics.RAW_INPUTS)
    assert set(sim_metrics.RAW_INPUTS) == {"vllm:request_prompt_tokens_bucket",
                                           "vllm:request_generation_tokens_bucket"}


def test_a_day_counted_before_the_checks_inputs_is_never_due_for_them(tmp_path, monkeypatch):
    w = _ws(tmp_path, ONE)
    folder = w / "snapshots" / DAY.isoformat()
    folder.mkdir(parents=True)
    (folder / "questions.jsonl").write_text(
        to_json(tq('max(vllm:num_requests_running{namespace="ns-a"})', "alpha")) + "\n")
    with monkeypatch.context() as mp:            # recorded as days were before
        mp.setattr(rawdata, "check_metrics", dict)
        rawdata.export_day(w, DAY, client=Client(), pause_s=0, out=quiet)
    saved = json.loads((folder / "series-count.json").read_text())
    from ascender.recorder import leftout
    assert leftout.counted_names(saved["question"]["query"]) == {"vllm:num_requests_running"}
    assert "up" in rawdata.export_units(w, DAY)[0].metrics
    [row] = rawdata.export_preview(w, DAY)
    assert row["left"] == 0
    c = Client()
    rawdata.export_day(w, DAY, client=c, pause_s=0, out=quiet)
    assert c.asked == []

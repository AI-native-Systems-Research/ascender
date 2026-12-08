"""Fixes from the second review of the peer group's Phase 1 steps.

- A missing stale-endpoints reply is missing, not "telemetry healthy": it
  stays null in every finding and it blocks HEADROOM.
- The forbidden-metric checks also read the evidence_queries group.

All fixtures are the fake Prometheus from conftest. No network.
"""
from __future__ import annotations

import copy

import pytest

from .conftest import (BASE_TS, CLUSTER, IDLE_PREFILL_POD, SCOPE, WINDOW_SECONDS, FakeProm,
                      base_responses, render, run_window)
from detectors.peer_group import peer_group as pg

KV = "vllm:kv_cache_usage_perc"


class StaleFails(FakeProm):
    """The fake Prometheus, but the stale-endpoints question fails."""

    def __init__(self, responses, stale_query, error):
        super().__init__(responses)
        self.stale_query = stale_query
        self.error = error

    def prom_get(self, query, at=None, timeout=None):
        if query == self.stale_query:
            self.calls.append(query)
            raise self.error
        return super().prom_get(query, at, timeout)


def _day_seven_without_stale(config, metrics_doc, state, error):
    responses = base_responses(metrics_doc)
    for i in range(6):
        _doc, code, _a = run_window(metrics_doc, config, state, responses,
                                    BASE_TS + i * WINDOW_SECONDS)
        assert code == pg.EXIT_OK
    stale_q = render(metrics_doc, metrics_doc["classifier_queries"]["stale_endpoints"])
    prom = StaleFails(responses, stale_q, error)
    analyzer = pg.Analyzer(prom=prom, config=config, metrics_doc=metrics_doc,
                           state_path=state, scope=SCOPE,
                           at=BASE_TS + 6 * WINDOW_SECONDS, invoked_by="test",
                           force=False, window_seconds=WINDOW_SECONDS, cluster=CLUSTER)
    doc, code = analyzer.run()
    assert stale_q in prom.calls
    return doc, code


@pytest.mark.parametrize("error", [
    pg.ReplyNotRecordedError("reply not recorded in snapshot test-snap"),
    pg.PromError("HTTP 503"),
], ids=["not-recorded", "http-503"])
def test_a_missing_stale_endpoints_reply_blocks_headroom(config, metrics_doc, state, error):
    doc, code = _day_seven_without_stale(config, metrics_doc, state, error)
    assert code == pg.EXIT_PARTIAL
    assert doc["trust"]["stale_endpoints"] is None
    # We do not know the telemetry is broken, so the run is not DATA_SUSPECT...
    assert doc["trust"]["telemetry_suspect"] is False
    everything = (doc["findings"] + doc["watch_candidates"]
                  + doc["coverage_blocked_candidates"])
    idle = [f for f in everything if f.get("pod") == IDLE_PREFILL_POD and f["metric"] == KV]
    assert idle, "the idle prefill pod is still found"
    for f in everything:
        # ...but the guard was not checked, so it is missing in every finding,
        # never 0.0, and no finding can be HEADROOM.
        assert f["classifier"]["stale_endpoints"] is None
        assert f["verdict"] != "HEADROOM"
    f = idle[0]
    assert f["verdict"] == "WATCH"
    assert "headroom_blocked_stale_endpoints_missing" in f["classifier"]["overrides_applied"]
    report = pg.render_report(doc)
    assert "Telemetry health (stale endpoints): None" not in report
    assert "Telemetry health (stale endpoints): MISSING" in report


def test_a_saved_zero_stale_endpoints_still_allows_headroom(config, metrics_doc, state):
    """The control: the same seven days with the reply present."""
    responses = base_responses(metrics_doc)
    doc = None
    for i in range(7):
        doc, code, _a = run_window(metrics_doc, config, state, responses,
                                   BASE_TS + i * WINDOW_SECONDS)
    f = next(f for f in doc["findings"]
             if f.get("pod") == IDLE_PREFILL_POD and f["metric"] == KV)
    assert f["verdict"] == "HEADROOM"
    assert f["classifier"]["stale_endpoints"] == 0.0


def test_classify_reads_a_missing_stale_value_as_missing():
    kwargs = dict(is_outlier=True, persistence="PERSISTENT", band="LOW",
                  scrape_gap_suspected=False, pod_preemptions=0.0,
                  pod_waiting_capacity=0.0, low_side=True,
                  finding_type="absolute_span")
    assert pg.classify(stale_endpoints=0.0, **kwargs)[0] == "HEADROOM"
    verdict, overrides = pg.classify(stale_endpoints=None, **kwargs)
    assert verdict == "WATCH"
    assert "headroom_blocked_stale_endpoints_missing" in overrides
    assert pg.classify(stale_endpoints=2.0, **kwargs)[0] == "DATA_SUSPECT"


# --------------------------------------------------------------------------- #
# The forbidden-metric checks cover evidence_queries too
# --------------------------------------------------------------------------- #

@pytest.mark.parametrize("text,why", [
    ("sum(increase(vllm:request_success_total{$VLLM_SELECTOR}[$LOOKBACK]))",
     "absent or forbidden"),
    ("max(vllm:gpu_cache_usage_perc{$VLLM_SELECTOR})", "does not exist"),
    ("sum(increase(vllm:prefix_cache_hits{$VLLM_SELECTOR}[$LOOKBACK]))",
     "_total suffix"),
], ids=["counter-double-counts", "renamed-gauge", "counter-without-total"])
def test_a_forbidden_metric_in_evidence_queries_is_refused(metrics_doc, text, why):
    # The same text in classifier_queries is refused (the control).
    bad = copy.deepcopy(metrics_doc)
    bad["classifier_queries"]["bad_one"] = text
    with pytest.raises(pg.ConfigError, match=why):
        pg.validate_metrics_doc(bad)
    # And now in evidence_queries, for the same reason.
    bad = copy.deepcopy(metrics_doc)
    bad.setdefault("evidence_queries", {})["bad_one"] = {"template": text}
    with pytest.raises(pg.ConfigError, match=why):
        pg.validate_metrics_doc(bad)


class StaleAnswers(FakeProm):
    """The fake Prometheus, but the stale-endpoints question gets an ok
    reply with no usable number (no series, or NaN)."""

    def __init__(self, responses, stale_query, body):
        super().__init__(responses)
        self.stale_query = stale_query
        self.body = body

    def prom_get(self, query, at=None, timeout=None):
        if query == self.stale_query:
            self.calls.append(query)
            return self.body
        return super().prom_get(query, at, timeout)


@pytest.mark.parametrize("body", [
    {"status": "success", "data": {"resultType": "vector", "result": []}},
    {"status": "success", "data": {"resultType": "vector",
                                   "result": [{"metric": {}, "value": [BASE_TS, "NaN"]}]}},
], ids=["no-series", "nan"])
def test_an_empty_stale_endpoints_reply_is_missing_not_zero(config, metrics_doc, state, body):
    """An ok reply with no series (the active EPP has no such metric) says
    nothing about telemetry health: missing, never 0.0, and no HEADROOM."""
    responses = base_responses(metrics_doc)
    for i in range(6):
        _doc, code, _a = run_window(metrics_doc, config, state, responses,
                                    BASE_TS + i * WINDOW_SECONDS)
        assert code == pg.EXIT_OK
    stale_q = render(metrics_doc, metrics_doc["classifier_queries"]["stale_endpoints"])
    prom = StaleAnswers(responses, stale_q, body)
    analyzer = pg.Analyzer(prom=prom, config=config, metrics_doc=metrics_doc,
                           state_path=state, scope=SCOPE,
                           at=BASE_TS + 6 * WINDOW_SECONDS, invoked_by="test",
                           force=False, window_seconds=WINDOW_SECONDS, cluster=CLUSTER)
    doc, _code = analyzer.run()
    assert stale_q in prom.calls
    assert doc["trust"]["stale_endpoints"] is None
    everything = (doc["findings"] + doc["watch_candidates"]
                  + doc["coverage_blocked_candidates"])
    idle = [f for f in everything if f.get("pod") == IDLE_PREFILL_POD and f["metric"] == KV]
    assert idle and idle[0]["verdict"] == "WATCH"
    assert "headroom_blocked_stale_endpoints_missing" in idle[0]["classifier"]["overrides_applied"]
    assert all(f["verdict"] != "HEADROOM" for f in everything)


def _wal_state_alone(tmp_path):
    """A WAL-mode state.db copied alone, with no -wal or -shm beside it (as
    a seeded workspace or a what-if scratch folder holds it)."""
    import shutil
    import sqlite3
    made = tmp_path / "made" / "peer_state.db"
    pg.init_db(made)
    con = sqlite3.connect(str(made))
    con.execute("CREATE TABLE IF NOT EXISTS probe_row (x INTEGER)")
    con.execute("INSERT INTO probe_row VALUES (7)")
    con.commit()
    assert con.execute("PRAGMA journal_mode").fetchone()[0] == "wal"
    con.close()
    alone = tmp_path / "alone" / "peer_state.db"
    alone.parent.mkdir()
    shutil.copyfile(made, alone)
    assert not alone.with_name("peer_state.db-wal").exists()
    assert not alone.with_name("peer_state.db-shm").exists()
    return alone


def test_a_whatif_opens_a_wal_state_with_no_wal_or_shm_file(tmp_path):
    alone = _wal_state_alone(tmp_path)
    before = sorted(p.name for p in alone.parent.iterdir())
    mem = pg.open_scratch_copy(alone)
    assert mem.execute("SELECT x FROM probe_row").fetchone()[0] == 7
    mem.close()
    # Nothing was created beside the real state.
    assert sorted(p.name for p in alone.parent.iterdir()) == before


def test_a_whatif_still_reads_rows_only_in_a_pending_wal(tmp_path):
    import sqlite3
    path = tmp_path / "live" / "peer_state.db"
    pg.init_db(path)
    writer = sqlite3.connect(str(path))
    writer.execute("PRAGMA wal_autocheckpoint = 0")
    writer.execute("CREATE TABLE probe_row (x INTEGER)")
    writer.execute("INSERT INTO probe_row VALUES (9)")
    writer.commit()
    assert path.with_name("peer_state.db-wal").stat().st_size > 0
    mem = pg.open_scratch_copy(path)
    assert mem.execute("SELECT x FROM probe_row").fetchone()[0] == 9
    mem.close()
    writer.close()

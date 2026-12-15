"""--record-replies: one raw reply line per query, as each query returns.

All fixtures are the fake Prometheus from conftest. No network.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from .conftest import BASE_TS, CLUSTER_ARGS, SCOPE, FakeProm, base_responses, empty, render
from detectors.peer_group import peer_group as pg
from detectors.core import traffic as core_traffic

TOKEN = "sekrit-token-abc123"
QUESTION_KEYS = {"tool", "label", "query", "kind", "time", "start", "end",
                 "step", "pool"}
REPLY_KEYS = {"question", "captured_at", "ok", "http_status", "body", "error",
              "elapsed_s"}


class TokenProm(FakeProm):
    """A fake that carries a token and echoes it back in replies and errors,
    the worst case for leaking it into the file."""

    token = TOKEN

    def __init__(self, *a, fail_on: str = "", **kw):
        super().__init__(*a, **kw)
        self.fail_on = fail_on

    def prom_get(self, query, at=None, timeout=None):
        if self.fail_on and self.fail_on in query:
            self.calls.append(query)
            raise pg.PromError(f"boom with Bearer {TOKEN}")
        resp = super().prom_get(query, at, timeout)
        resp = json.loads(json.dumps(resp))
        resp["echo"] = f"Authorization: Bearer {TOKEN}"
        return resp


def _run(tmp_path, prom, *extra):
    state = tmp_path / "s.db"
    pg.init_db(state)
    out = tmp_path / "out"
    code = pg.main(["run", "--state", str(state), "--out", str(out),
                    "--at", str(BASE_TS), *CLUSTER_ARGS, *extra],
                   prom_factory=lambda: prom)
    return code, out / pg.output_tag(BASE_TS)     # --out DIR -> DIR/<data time>/


def _lines(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]


def test_one_line_per_query_with_the_reply_shape(tmp_path, metrics_doc):
    rec = tmp_path / "rec" / "replies.jsonl"
    prom = TokenProm(base_responses(metrics_doc))
    code, _ = _run(tmp_path, prom, "--record-replies", str(rec),
                   "--record-pool", "maple-pool")
    assert code in (pg.EXIT_OK, pg.EXIT_PARTIAL)
    lines = _lines(rec)
    assert len(lines) == len(prom.calls)
    assert [l["question"]["query"] for l in lines] == prom.calls
    for l in lines:
        assert set(l) == REPLY_KEYS
        q = l["question"]
        assert set(q) == QUESTION_KEYS
        assert q["tool"] == "peer_group"
        assert q["kind"] == "instant"
        assert q["time"] == pg.iso(BASE_TS)
        assert q["start"] is q["end"] is q["step"] is None
        # The shared traffic questions cover every pool: "_cluster".
        # (A live run asks the pods form; core lists both forms' texts.)
        cluster_wide = q["query"] in set(core_traffic.all_traffic_texts())
        assert q["pool"] == ("_cluster" if cluster_wide else "maple-pool")
        assert q["label"]
        assert l["captured_at"].endswith("Z")
        assert l["ok"] is True and l["error"] is None
        assert isinstance(l["elapsed_s"], float)
        assert l["body"]["status"] == "success"
    labels = [l["question"]["label"] for l in lines]
    assert "discovery.pods" in labels
    assert "trust.scrape_coverage" in labels


def test_body_is_the_raw_reply(tmp_path, metrics_doc):
    rec = tmp_path / "r.jsonl"
    responses = base_responses(metrics_doc)
    prom = FakeProm(responses)
    _run(tmp_path, prom, "--record-replies", str(rec))
    for l in _lines(rec):
        q = l["question"]["query"]
        assert l["body"] == responses.get(q, empty())


def test_token_never_saved(tmp_path, metrics_doc):
    rec = tmp_path / "r.jsonl"
    prom = TokenProm(base_responses(metrics_doc), fail_on="nixl")
    _run(tmp_path, prom, "--record-replies", str(rec))
    text = rec.read_text(encoding="utf-8")
    assert TOKEN not in text
    assert pg.REDACTED in text      # it was there to scrub, and it was scrubbed


def test_errors_are_recorded(tmp_path, metrics_doc):
    rec = tmp_path / "r.jsonl"
    prom = TokenProm(base_responses(metrics_doc), fail_on="nixl")
    code, _ = _run(tmp_path, prom, "--record-replies", str(rec))
    assert code == pg.EXIT_PARTIAL
    lines = _lines(rec)
    assert len(lines) == len(prom.calls)
    bad = [l for l in lines if not l["ok"]]
    assert bad and all("nixl" in l["question"]["query"] for l in bad)
    for l in bad:
        assert l["error"] and "PromError" in l["error"]
        assert l["body"] is None


def test_errors_recorded_when_the_run_stops(tmp_path):
    rec = tmp_path / "r.jsonl"
    prom = FakeProm(fail=True)
    code, _ = _run(tmp_path, prom, "--record-replies", str(rec))
    assert code == pg.EXIT_PROM_DOWN
    lines = _lines(rec)
    assert len(lines) == len(prom.calls) >= 1
    assert all(l["ok"] is False and l["error"] for l in lines)


def test_fallback_always_sent_and_saved(tmp_path, metrics_doc):
    """Since Phase 1 step 12 the scrape-coverage fallback is always sent and
    saved, with or without --record-replies. It is used only when up{} is
    empty, so it changes no verdict."""
    fb_query = render(metrics_doc,
                      metrics_doc["discovery_queries"]["scrape_coverage_fallback"])
    responses = base_responses(metrics_doc)
    assert fb_query not in responses      # the fallback would come back empty

    plain_dir = tmp_path / "plain"
    plain_dir.mkdir()
    plain = FakeProm(responses)
    _, out_plain = _run(plain_dir, plain)
    assert plain.calls.count(fb_query) == 1   # sent even though up{} has data

    rec_dir = tmp_path / "rec"
    rec_dir.mkdir()
    rec = rec_dir / "r.jsonl"
    recorded = FakeProm(responses)
    _, out_rec = _run(rec_dir, recorded, "--record-replies", str(rec))
    assert recorded.calls == plain.calls

    fb = [l for l in _lines(rec) if l["question"]["query"] == fb_query]
    assert len(fb) == 1
    assert fb[0]["question"]["label"] == "trust.scrape_coverage_fallback"

    # Recording changes no output: identical apart from wall-clock fields.
    a = json.loads((out_plain / "findings.json").read_text())
    b = json.loads((out_rec / "findings.json").read_text())
    for d in (a, b):
        for k in ("started_at", "finished_at", "duration_seconds", "run_id"):
            d.get("run", {}).pop(k, None)
    assert a == b
    raw_a = (out_plain / "raw_queries.jsonl").read_text()
    raw_b = (out_rec / "raw_queries.jsonl").read_text()
    assert raw_a == raw_b
    assert "scrape_coverage_fallback" in raw_b    # saved in the run's own record


def test_the_fallback_feeds_nothing_while_up_has_data(tmp_path, metrics_doc):
    """A fallback reply that would exclude pods is ignored while up{} has
    data: the coverage comes from up{} alone."""
    from .conftest import ALL_PODS, vec
    fb_query = render(metrics_doc,
                      metrics_doc["discovery_queries"]["scrape_coverage_fallback"])
    responses = base_responses(metrics_doc)
    responses[fb_query] = vec([({"pod": p}, 1440.0 if i else 10.0)
                               for i, p in enumerate(ALL_PODS)])
    _, out = _run(tmp_path, FakeProm(responses))
    doc = json.loads((out / "findings.json").read_text())
    assert doc["trust"]["pods_excluded_scrape"] == []


def test_fallback_sent_once_when_up_is_empty(tmp_path, metrics_doc):
    responses = base_responses(metrics_doc, scrape=empty())
    fb_query = render(metrics_doc,
                      metrics_doc["discovery_queries"]["scrape_coverage_fallback"])
    rec = tmp_path / "r.jsonl"
    prom = FakeProm(responses)
    _run(tmp_path, prom, "--record-replies", str(rec))
    assert prom.calls.count(fb_query) == 1
    assert [l["question"]["query"] for l in _lines(rec)].count(fb_query) == 1


def test_nothing_recorded_without_the_flag(tmp_path, metrics_doc):
    prom = FakeProm(base_responses(metrics_doc))
    _run(tmp_path, prom)
    assert not list(tmp_path.rglob("*replies*"))


def test_keeps_other_replies_and_one_line_per_question(tmp_path, metrics_doc):
    """Core's ReplyWriter: replies already in the file are kept, and running
    twice gives one line per question, never a duplicate."""
    rec = tmp_path / "r.jsonl"
    other = {"question": {"tool": "rule_pack", "label": "x", "query": "vector(1)",
                          "kind": "instant", "time": pg.iso(BASE_TS), "start": None,
                          "end": None, "step": None, "pool": "_cluster"},
             "captured_at": pg.iso(BASE_TS), "ok": True, "http_status": 200,
             "body": empty(), "error": None, "elapsed_s": 0.1}
    keep = json.dumps(other, sort_keys=True, separators=(",", ":"))
    rec.write_text(keep + "\n", encoding="utf-8")
    prom = FakeProm(base_responses(metrics_doc))
    _run(tmp_path, prom, "--record-replies", str(rec))
    lines = rec.read_text(encoding="utf-8").splitlines()
    assert lines[0] == keep
    assert len(lines) == 1 + len(prom.calls)
    again = tmp_path / "again"
    again.mkdir()
    _run(again, FakeProm(base_responses(metrics_doc)), "--record-replies", str(rec))
    assert len(rec.read_text(encoding="utf-8").splitlines()) == len(lines)


def test_dry_run_records_nothing(tmp_path, capsys):
    rec = tmp_path / "r.jsonl"
    code = pg.main(["run", "--dry-run", "--at", str(BASE_TS), *CLUSTER_ARGS,
                    "--state", str(tmp_path / "s"), "--record-replies", str(rec)])
    assert code == pg.EXIT_OK
    assert not rec.exists()


def test_real_client_status_and_token_scrub(monkeypatch, tmp_path):
    """PromClient keeps the HTTP status and the error body for the recorder."""
    import types

    class Resp:
        def __init__(self, code, body):
            self.status_code, self._body = code, body

        def json(self):
            return self._body

    replies = iter([Resp(200, {"status": "success", "data": {"result": []}}),
                    Resp(503, {"status": "error", "error": f"bad {TOKEN}"})])
    fake_requests = types.SimpleNamespace(get=lambda *a, **k: next(replies))
    monkeypatch.setitem(__import__("sys").modules, "requests", fake_requests)
    client = pg.PromClient("prom.example", token=TOKEN)
    rec_path = tmp_path / "r.jsonl"
    rec = pg.ReplyRecorder(rec_path, secrets=(TOKEN,))
    a = pg.Analyzer(prom=client, config=pg.load_config(),
                    metrics_doc=pg.load_metrics(), state_path=tmp_path / "s.db",
                    scope=SCOPE,
                    at=BASE_TS, recorder=rec)
    a.q("up", "x.ok")
    with pytest.raises(pg.PromError):
        a.q("up2", "x.bad")
    rec.close()
    lines = _lines(rec_path)
    assert [l["http_status"] for l in lines] == [200, 503]
    assert lines[1]["ok"] is False and "HTTP 503" in lines[1]["error"]
    assert lines[1]["body"]["status"] == "error"
    assert TOKEN not in rec_path.read_text(encoding="utf-8")

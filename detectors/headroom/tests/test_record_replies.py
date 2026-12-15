"""`run --record-replies`: one raw reply line per query, as each query returns.

Unlike the golden tests, these leave `promql.instant_query` in place and swap
only the transport (`requests.get`) for one that answers from the recorded
fixture. That way the real HTTP status and the raw body reach the recorder.
No network: the session-wide ban in conftest stays in force underneath.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from .conftest import CLUSTER_FILE, fresh_out, output_doc

AT = "2026-11-12T16:20:00Z"
TOKEN = "sekrit-token-abc123"
PROM_HOST = "prometheus.maple-serving.svc:9090"
QUESTION_KEYS = {"tool", "label", "query", "kind", "time", "start", "end",
                 "step", "pool"}
REPLY_KEYS = {"question", "captured_at", "ok", "http_status", "body", "error",
              "elapsed_s"}


class _Resp:
    def __init__(self, status: int, body) -> None:
        self.status_code = status
        self._body = body
        self.text = json.dumps(body)

    def json(self):
        return self._body


class FakeTransport:
    """requests.get, answered from a PromFixture. Echoes the token back in
    every body, the worst case for leaking it into the file."""

    def __init__(self, fixture, down_on: str = "") -> None:
        self.fixture = fixture
        self.down_on = down_on
        self.queries: list[str] = []
        self.auth: list[str] = []
        self.redirects: list = []

    def get(self, url, params=None, headers=None, timeout=None,
            allow_redirects=True):
        import requests

        assert PROM_HOST in url
        self.redirects.append(allow_redirects)
        q = params["query"]
        self.queries.append(q)
        self.auth.append((headers or {}).get("Authorization", ""))
        if self.down_on and self.down_on in q:
            raise requests.ConnectionError(f"refused (fixture) {TOKEN}")
        if q in self.fixture.http_errors:
            return _Resp(self.fixture.http_errors[q],
                         {"status": "error", "errorType": "internal",
                          "error": f"fixture {TOKEN}"})
        rows = self.fixture.samples(q)
        return _Resp(200, {
            "status": "success",
            "echo": f"Bearer {TOKEN}",
            "data": {"resultType": "vector", "result": [
                {"metric": r["labels"], "value": [1.0, str(r["value"])]}
                for r in rows]}})


@pytest.fixture
def live(golden_fixture, state_dir, monkeypatch):
    from detectors.headroom import promql
    import requests

    transport = FakeTransport(golden_fixture)
    monkeypatch.setattr(requests, "get", transport.get)
    monkeypatch.setenv("PROM_URL", f"https://{PROM_HOST}")
    monkeypatch.setenv("PROM_TOKEN", TOKEN)
    monkeypatch.delenv("PROM_TOKEN_FILE", raising=False)
    yield transport, state_dir
    promql.set_token(None)
    promql.set_reply_recorder(None)


def _run(state_dir: Path, *extra) -> tuple[int, dict]:
    from detectors.headroom import headroom

    out = fresh_out(state_dir)
    code = headroom.main(["--state", str(state_dir), "run", "--at", AT,
                            "--out", str(out),
         "--cluster", str(CLUSTER_FILE),
                            *extra])
    return code, output_doc(out)


def _one_line_per_question(lines: list[dict], transport) -> None:
    keys = [(l["question"]["label"], l["question"]["query"]) for l in lines]
    assert len(keys) == len(set(keys)) > 20
    assert {q for _, q in keys} == set(transport.queries)
    assert len(lines) <= len(transport.queries)


def _lines(path: Path) -> list[dict]:
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines()]


def test_one_line_per_query_with_the_reply_shape(live, tmp_path):
    transport, state_dir = live
    rec = tmp_path / "rec" / "replies.jsonl"
    code, doc = _run(state_dir, "--record-replies", str(rec),
                     "--record-pool", "maple-pool")
    assert code == 0
    assert doc
    assert all(a == f"Bearer {TOKEN}" for a in transport.auth)
    # Redirects are never followed (one refusal list, A11).
    assert transport.redirects and not any(transport.redirects)
    lines = _lines(rec)
    # One line per question (label and text, core ReplyWriter): a question
    # asked twice in a run keeps one line.
    _one_line_per_question(lines, transport)
    for l in lines:
        assert set(l) == REPLY_KEYS
        q = l["question"]
        assert set(q) == QUESTION_KEYS
        assert q["tool"] == "headroom"
        assert q["kind"] == "instant"
        assert q["time"] == AT
        assert q["start"] is q["end"] is q["step"] is None
        assert q["pool"] == "maple-pool"
        assert q["label"]
        assert l["captured_at"].endswith("Z")
        assert l["ok"] is True and l["error"] is None
        assert l["http_status"] == 200
        assert l["body"]["status"] == "success"
        assert isinstance(l["elapsed_s"], float)
    labels = [l["question"]["label"] for l in lines]
    # A live run asks the pods form's traffic question.
    assert labels[:4] == ["traffic_check.requests_by_pod", "epp_pool.std_dev_name",
                          "epp_pool.ready_endpoints", "T0_stale_endpoints"]
    assert "T1_epp_share" not in labels


def test_body_is_the_raw_reply(live, tmp_path):
    transport, state_dir = live
    rec = tmp_path / "r.jsonl"
    _run(state_dir, "--record-replies", str(rec))
    line = _lines(rec)[0]
    expect = transport.get("https://" + PROM_HOST + "/api/v1/query",
                           params={"query": line["question"]["query"]}).json()
    expect["echo"] = "Bearer [REDACTED]"
    assert line["body"] == expect


def test_token_never_saved(live, golden_fixture, tmp_path):
    transport, state_dir = live
    golden_fixture.set_http_error(
        'max(llm_d_epp_flow_control_stale_endpoints{'
        'app_kubernetes_io_name="maple-production-epp-v7"})', 400)
    rec = tmp_path / "r.jsonl"
    _run(state_dir, "--record-replies", str(rec))
    text = rec.read_text(encoding="utf-8")
    assert TOKEN not in text
    assert "[REDACTED]" in text


def test_errors_are_recorded(live, golden_fixture, tmp_path):
    transport, state_dir = live
    stale = ('max(llm_d_epp_flow_control_stale_endpoints{'
             'app_kubernetes_io_name="maple-production-epp-v7"})')
    golden_fixture.set_http_error(stale, 503)
    rec = tmp_path / "r.jsonl"
    code, _ = _run(state_dir, "--record-replies", str(rec))
    assert code == 0          # the trust probe failing is a data gap, not a stop
    lines = _lines(rec)
    bad = [l for l in lines if not l["ok"]]
    assert len(bad) == 1      # one line per query, not per retry attempt
    assert transport.queries.count(stale) == 3
    assert bad[0]["question"]["query"] == stale
    assert bad[0]["http_status"] == 503
    assert bad[0]["body"]["status"] == "error"
    assert "QueryError" in bad[0]["error"] and "503" in bad[0]["error"]


def test_errors_recorded_on_a_run_that_fails_halfway(live, tmp_path):
    from detectors.headroom import headroom

    transport, state_dir = live
    transport.down_on = "vllm:nixl_num_kv_expired_reqs_total"
    rec = tmp_path / "r.jsonl"
    code, doc = _run(state_dir, "--record-replies", str(rec))
    assert code == headroom.EXIT_PROM_UNREACHABLE
    assert doc == {}                       # no ledger JSON on a failed run
    lines = _lines(rec)
    # every query that returned before the failure is there, plus the failure
    assert len(lines) > 10
    assert all(l["ok"] for l in lines[:-1])
    last = lines[-1]
    assert last["ok"] is False
    assert "vllm:nixl_num_kv_expired_reqs_total" in last["question"]["query"]
    assert last["http_status"] is None and last["body"] is None
    assert "PrometheusUnreachable" in last["error"]
    assert TOKEN not in rec.read_text(encoding="utf-8")


def test_flag_does_not_change_the_output(live, tmp_path):
    transport, state_dir = live
    code_a, doc_a = _run(state_dir)
    n_plain = len(transport.queries)
    rec = tmp_path / "r.jsonl"
    code_b, doc_b = _run(state_dir, "--record-replies", str(rec))
    assert code_a == code_b == 0
    assert len(transport.queries) == 2 * n_plain
    assert transport.queries[:n_plain] == transport.queries[n_plain:]

    def strip(node):
        if isinstance(node, dict):
            return {k: strip(v) for k, v in node.items()
                    if k not in {"started_at", "finished_at", "run_id",
                                 "generated_at", "run_count", "diff",
                                 "first_run_in_window", "overwrote"}}
        if isinstance(node, list):
            return [strip(v) for v in node]
        return node

    assert strip(doc_a["entries"]) == strip(doc_b["entries"])
    assert strip(doc_a["dark"]) == strip(doc_b["dark"])
    assert doc_a["totals"] == doc_b["totals"]


def test_without_the_flag_every_reply_is_saved_in_the_state(live, tmp_path):
    """Phase 1 step 10: every raw reply and error is saved as each question
    returns, in the core format, one file per data day in the state."""
    from detectors.headroom import promql

    transport, state_dir = live
    code, _ = _run(state_dir)
    assert code == 0
    assert promql.REPLY_RECORDER is None
    saved = state_dir / "replies" / f"{AT[:10]}.jsonl"
    lines = _lines(saved)
    _one_line_per_question(lines, transport)
    assert all(set(l) == REPLY_KEYS for l in lines)
    assert TOKEN not in saved.read_text(encoding="utf-8")
    # No failure, so the errors file (if written) holds nothing.
    errors = state_dir / "replies" / f"{AT[:10]}.errors.jsonl"
    assert not errors.exists() or errors.read_text(encoding="utf-8") == ""


def test_recorder_is_removed_after_the_run(live, tmp_path):
    from detectors.headroom import promql

    transport, state_dir = live
    _run(state_dir, "--record-replies", str(tmp_path / "r.jsonl"))
    assert promql.REPLY_RECORDER is None


def test_keeps_what_an_existing_file_holds(live, tmp_path):
    """Replies already in the file stay; a second run of the same questions
    replaces their lines instead of adding copies."""
    from detectors.core import replies as core_replies

    transport, state_dir = live
    rec = tmp_path / "r.jsonl"
    other = core_replies.Reply(
        question=core_replies.Question(tool="headroom", label="other",
                                       query="vector(2)", time=AT),
        captured_at=AT, ok=True, http_status=200,
        body={"status": "success", "data": {"resultType": "vector", "result": []}})
    rec.write_text(core_replies.record_line(other) + "\n", encoding="utf-8")
    _run(state_dir, "--record-replies", str(rec))
    lines = rec.read_text(encoding="utf-8").splitlines()
    assert json.loads(lines[0])["question"]["label"] == "other"
    _one_line_per_question([json.loads(l) for l in lines[1:]], transport)
    _run(state_dir, "--record-replies", str(rec))
    assert len(rec.read_text(encoding="utf-8").splitlines()) == len(lines)


def test_dry_run_records_nothing(state_dir, tmp_path, capsys):
    from detectors.headroom import headroom

    rec = tmp_path / "r.jsonl"
    code = headroom.main(["--state", str(state_dir), "run", "--dry-run",
                            "--at", AT, "--record-replies", str(rec),
                            "--cluster", str(CLUSTER_FILE)])
    assert code == 0
    assert not rec.exists()

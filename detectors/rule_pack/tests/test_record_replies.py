"""`run --record-replies PATH`: one JSON line per Prometheus reply.

Offline by construction. The CLI tests use the on-disk fixture cluster
(`--fixtures`), and the live-path tests swap `requests.Session` for a fake
that answers from the same canned bodies, so no socket is ever opened.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from .conftest import (CLUSTER_PATH, CONFIG_PATH, RULES_DIR, TEST_BASELINES, TEST_FITTING,
                      TEST_SCOPE, _norm, run_rules)

from . import cluster_fixture

AT = "2026-11-12T23:59:59Z"
SECRET = "prom-token-recorder-0123456789abcdef"

LINE_KEYS = {"question", "captured_at", "ok", "http_status", "body", "error", "elapsed_s"}
QUESTION_KEYS = {"tool", "label", "query", "kind", "time", "start", "end", "step", "pool"}
RFC3339 = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")

# The three rules the fixture cluster reports `absent` (a guard tripped).
ABSENT_RULES = {"latency-predictor-absent", "request-outcome-waste", "admission-rejections"}


def _run(tmp_path: Path, fixtures_dir: Path, *extra: str, out_name: str = "verdicts.json") -> tuple[int, Path]:
    out = tmp_path / out_name
    code = run_rules.main(
        [
            "run",
            "--rules-dir", str(RULES_DIR), "--cluster", str(CLUSTER_PATH),
            "--config", str(CONFIG_PATH),
            "--fixtures", str(fixtures_dir),
            "--at", AT,
            "--out", str(out),
            "--no-state",
            *extra,
        ]
    )
    return code, out


def _lines(path: Path) -> list[dict[str, Any]]:
    return [json.loads(l) for l in path.read_text(encoding="utf-8").splitlines() if l.strip()]


def _stable(doc: dict[str, Any]) -> dict[str, Any]:
    doc = json.loads(json.dumps(doc))
    for key in ("id", "started_at", "finished_at", "duration_s", "prom_url"):
        doc["run"].pop(key, None)
    return doc


def _dry_run_labels(capsys) -> dict[str, str]:
    """label -> normalized query, parsed from `run --dry-run` the way the
    Ascender recorder's question lists do."""
    assert run_rules.main(["run", "--rules-dir", str(RULES_DIR), "--cluster", str(CLUSTER_PATH), "--dry-run"]) == 0
    text = capsys.readouterr().out
    labels: dict[str, str] = {}
    rule = None
    for line in text.splitlines():
        m = re.match(r"^# (\S+) \(", line)
        if m:
            rule = m.group(1)
            continue
        m = re.match(r"^\s+(guard\[\d+\])\s+\S+:\s(.*)$|^\s+((?:value|corroborate)\[[^\]]+\]):\s(.*)$", line)
        if m:
            name = m.group(1) or m.group(3)
            query = m.group(2) or m.group(4)
            labels.setdefault(f"{rule}/{name}", " ".join(query.split()))
    return labels


def _traffic_labels() -> dict[str, str]:
    """label -> text of the shared traffic check's questions, in both forms
    (a fixture run, like a live one, asks the pods form)."""
    core_traffic = run_rules.core_traffic
    return {core_traffic.question_label(k, form): q
            for form in core_traffic.FORMS for k, q in core_traffic.tool_questions(form)}


# --------------------------------------------------------------------------- #
# Through the CLI, with fixtures
# --------------------------------------------------------------------------- #


def test_one_line_per_query_sent_with_the_shared_shape(tmp_path, clean_env, fixtures_dir, capsys, monkeypatch):
    sent: list[str] = []
    orig = run_rules.FixtureClient.query_reply

    def spy(self, promql, timeout=None):
        sent.append(promql)
        return orig(self, promql, timeout)

    monkeypatch.setattr(run_rules.FixtureClient, "query_reply", spy)
    rec = tmp_path / "rec" / "replies.jsonl"
    _run(tmp_path, fixtures_dir, "--record-replies", str(rec), "--record-pool", "maple")
    lines = _lines(rec)

    assert len(lines) == len(sent) > 0
    assert [l["question"]["query"] for l in lines] == sent
    for line in lines:
        assert set(line) == LINE_KEYS
        q = line["question"]
        assert set(q) == QUESTION_KEYS
        assert q["tool"] == "rule_pack"
        assert q["kind"] == "instant"
        assert q["time"] == AT
        assert q["start"] is None and q["end"] is None and q["step"] is None
        assert q["pool"] == ("_cluster" if q["label"].startswith(("traffic_check.", "epp_pool.")) else "maple")
        assert RFC3339.match(line["captured_at"])
        assert isinstance(line["elapsed_s"], float)
        assert line["http_status"] is None  # fixtures are not HTTP
        if line["ok"]:
            assert line["body"]["status"] == "success"
            assert line["error"] is None
        else:
            assert isinstance(line["error"], str) and line["error"]
    # Each query text once (the cache dedupes) within the run part.
    run_part = [l for l in lines if not l["question"]["label"].endswith("+skipped")]
    keys = [" ".join(l["question"]["query"].split()) for l in run_part]
    assert len(keys) == len(set(keys))


def test_the_body_is_the_raw_reply_untouched(tmp_path, clean_env, fixtures_dir):
    rec = tmp_path / "replies.jsonl"
    _run(tmp_path, fixtures_dir, "--record-replies", str(rec))
    canned = json.loads((fixtures_dir / "queries.json").read_text(encoding="utf-8"))
    checked = 0
    for line in _lines(rec):
        key = " ".join(line["question"]["query"].split())
        if key in canned:
            assert line["body"] == canned[key]
            checked += 1
    assert checked > 20


def test_labels_match_the_dry_run_scheme(tmp_path, clean_env, fixtures_dir, capsys):
    expected = _dry_run_labels(capsys)
    rec = tmp_path / "replies.jsonl"
    _run(tmp_path, fixtures_dir, "--record-replies", str(rec))
    traffic = _traffic_labels()
    for line in _lines(rec):
        label = line["question"]["label"].removesuffix("+skipped")
        if label.endswith("/downgrade_saturation"):
            continue  # not printed by the dry run; Ascender adds it from the rule files
        if label in traffic:
            # The shared traffic check: core's labels and texts, pool _cluster.
            assert line["question"]["query"] == traffic[label]
            assert line["question"]["pool"] == "_cluster"
            continue
        assert label in expected, label
        assert expected[label] == " ".join(line["question"]["query"].split())


def test_default_pool_is_the_runs_pool(tmp_path, clean_env, fixtures_dir):
    """Reply records name the pool the run was for, so a snapshot reader
    restricted to that pool finds them (review fix; was "_cluster")."""
    from .conftest import TEST_SCOPE

    rec = tmp_path / "replies.jsonl"
    _run(tmp_path, fixtures_dir, "--record-replies", str(rec))
    traffic = set(_traffic_labels())
    lines = _lines(rec)
    assert {l["question"]["pool"] for l in lines if l["question"]["label"] not in traffic} == {
        TEST_SCOPE.pool_id
    }
    # The traffic questions cover every namespace: they belong to no one pool.
    assert {l["question"]["pool"] for l in lines if l["question"]["label"] in traffic} == {"_cluster"}


def test_errors_are_recorded_not_hidden(tmp_path, clean_env, fixtures_dir):
    # Drop one fixture so its query fails, and break another with a
    # Prometheus error body.
    canned = json.loads((fixtures_dir / "queries.json").read_text(encoding="utf-8"))
    missing = next(k for k in canned if k.startswith("vector(1)"))
    del canned[missing]
    broken = next(k for k in canned if "absent_over_time(vllm:kv_cache_usage_perc" in k)
    canned[broken] = {"status": "error", "errorType": "bad_data", "error": "parse error"}
    (fixtures_dir / "queries.json").write_text(json.dumps(canned), encoding="utf-8")

    rec = tmp_path / "replies.jsonl"
    _run(tmp_path, fixtures_dir, "--record-replies", str(rec))
    by_query = {" ".join(l["question"]["query"].split()): l for l in _lines(rec)}

    gone = by_query[missing]
    assert gone["ok"] is False and gone["body"] is None
    assert "no fixture" in gone["error"]

    bad = by_query[broken]
    assert bad["ok"] is False
    assert bad["body"] == canned[broken]
    assert "parse error" in bad["error"]


def test_no_recording_without_the_flag(tmp_path, clean_env, fixtures_dir, monkeypatch):
    def forbidden(*a, **k):
        raise AssertionError("ReplyRecorder must not be built without --record-replies")

    monkeypatch.setattr(run_rules, "ReplyRecorder", forbidden)
    code, out = _run(tmp_path, fixtures_dir)
    assert out.is_file()
    assert sorted(p.name for p in tmp_path.iterdir()) == ["fixtures", "verdicts.json"]
    assert code in (run_rules.EXIT_OK, run_rules.EXIT_DEGRADED, run_rules.EXIT_FINDINGS)


def test_dry_run_records_nothing(tmp_path, clean_env, capsys):
    rec = tmp_path / "replies.jsonl"
    code = run_rules.main(
        ["run", "--rules-dir", str(RULES_DIR), "--cluster", str(CLUSTER_PATH), "--dry-run", "--record-replies", str(rec)]
    )
    assert code == 0
    assert not rec.exists()
    assert "0 queries sent" in capsys.readouterr().out


def test_outputs_are_the_same_with_and_without_the_flag(tmp_path, clean_env, fixtures_dir, capsys):
    code_a, out_a = _run(tmp_path, fixtures_dir, out_name="a.json")
    stdout_a = capsys.readouterr().out
    code_b, out_b = _run(
        tmp_path, fixtures_dir, "--record-replies", str(tmp_path / "r.jsonl"), out_name="b.json"
    )
    stdout_b = capsys.readouterr().out
    assert code_a == code_b
    assert _stable(json.loads(out_a.read_text())) == _stable(json.loads(out_b.read_text()))
    assert stdout_a.replace("a.json", "") == stdout_b.replace("b.json", "")


# --------------------------------------------------------------------------- #
# Decision A9: the questions a guard skipped
# --------------------------------------------------------------------------- #


def test_skipped_questions_are_sent_after_outputs_and_change_nothing(
    tmp_path, clean_env, fixtures_dir, monkeypatch
):
    # Give the skipped questions real answers, so a leak into the verdicts
    # would show.
    canned = json.loads((fixtures_dir / "queries.json").read_text(encoding="utf-8"))
    rules = {r.id: r for r in run_rules.load_rules(RULES_DIR, TEST_SCOPE, fitting=TEST_FITTING,
                                                   baselines=TEST_BASELINES)}
    skipped_keys = set()
    for rid in ABSENT_RULES:
        r = rules[rid]
        for q in list(r.value_queries().values()) + list(r.corroborate.values()):
            key = run_rules._normalize_query(run_rules.substitute_lookback(q, r.lookback))
            if key not in canned:
                canned[key] = {"status": "success", "data": {"resultType": "vector",
                               "result": [{"metric": {}, "value": [1763000000, "42"]}]}}
                skipped_keys.add(key)
    assert skipped_keys
    (fixtures_dir / "queries.json").write_text(json.dumps(canned), encoding="utf-8")

    baseline_code, baseline_out = _run(tmp_path, fixtures_dir, out_name="plain.json")
    baseline = _stable(json.loads(baseline_out.read_text()))

    rec = tmp_path / "replies.jsonl"
    state = tmp_path / "state"
    snapshots: list[list[str]] = []
    real_write = run_rules.write_json_atomic

    def watching_write(path, doc):
        real_write(path, doc)
        snapshots.append([l["question"]["label"] for l in _lines(rec)])

    monkeypatch.setattr(run_rules, "write_json_atomic", watching_write)
    out = tmp_path / "recorded.json"
    code = run_rules.main(
        [
            "run", "--rules-dir", str(RULES_DIR), "--cluster", str(CLUSTER_PATH), "--config", str(CONFIG_PATH),
            "--fixtures", str(fixtures_dir), "--at", AT, "--out", str(out),
            "--state", str(state), "--record-replies", str(rec),
        ]
    )
    lines = _lines(rec)
    labels = [l["question"]["label"] for l in lines]
    skipped = [l for l in lines if l["question"]["label"].endswith("+skipped")]

    # At the moment verdicts.json was written, no skipped question was sent.
    assert snapshots and not any(lab.endswith("+skipped") for lab in snapshots[0])
    # They all come after every run line.
    first = labels.index(skipped[0]["question"]["label"])
    assert all(lab.endswith("+skipped") for lab in labels[first:])
    # They are exactly the absent rules' value/corroborate questions.
    assert {l["question"]["label"].split("/")[0] for l in skipped} == ABSENT_RULES
    for line in skipped:
        part = line["question"]["label"].split("/", 1)[1]
        assert part.startswith(("value[", "corroborate[")), part
        assert line["ok"] is True and line["body"]["data"]["result"][0]["value"][1] == "42"
    assert {" ".join(l["question"]["query"].split()) for l in skipped} >= skipped_keys

    # Verdicts, exit code and history are as if nothing was recorded.
    assert code == baseline_code
    assert _stable(json.loads(out.read_text())) == baseline
    history = (state / "history" / "runs.jsonl").read_text(encoding="utf-8")
    assert "+skipped" not in history and "42" not in json.dumps(
        [v for v in json.loads(out.read_text())["verdicts"] if v["id"] in ABSENT_RULES]
    )


def test_skipped_questions_skip_what_the_run_already_sent():
    rules = run_rules.load_rules(RULES_DIR)
    rule = next(r for r in rules if r.id == "request-outcome-waste")
    verdict = run_rules.Verdict(
        id=rule.id, title=rule.title, family=rule.family, verdict="absent",
        raw_verdict="absent", unit=rule.unit, confidence=rule.confidence,
        tripped_guards=[{"kind": "presence"}],
    )
    all_q = run_rules.skipped_questions(rules, [verdict], [], global_lookback=None)
    assert all_q and all(lab.endswith("+skipped") for lab, _ in all_q)
    first_label, first_query = all_q[0]
    fewer = run_rules.skipped_questions(rules, [verdict], [first_query], global_lookback=None)
    assert (first_label, first_query) not in fewer and len(fewer) == len(all_q) - 1
    # Not absent -> nothing to send.
    verdict.verdict = "ok"
    assert run_rules.skipped_questions(rules, [verdict], [], global_lookback=None) == []


# --------------------------------------------------------------------------- #
# The live HTTP path, with a fake requests.Session
# --------------------------------------------------------------------------- #


class _FakeResponse:
    def __init__(self, status: int, body: Any) -> None:
        self.status_code = status
        self._body = body
        self.text = json.dumps(body)

    def json(self) -> Any:
        return self._body


class _FakeSession:
    """Answers like Prometheus from the canned cluster. Echoes the token into
    one body and one error, so scrubbing is tested on a real reply."""

    responses = sorted(
        ((_norm(k), v) for k, v in cluster_fixture.responses().items()),
        key=lambda kv: -len(kv[0]),
    )
    gets: list[str] = []

    def __init__(self) -> None:
        self.headers: dict[str, str] = {}

    def close(self) -> None:
        return None

    def get(self, url, params=None, timeout=None, verify=None, allow_redirects=None):
        # Redirects are never followed (A11, core's default).
        assert allow_redirects is False
        token = self.headers.get("Authorization", "").removeprefix("Bearer ")
        if url.endswith("/api/v1/status/buildinfo"):
            return _FakeResponse(200, {"status": "success", "data": {"version": "2.55.1"}})
        promql = params["query"]
        _FakeSession.gets.append(promql)
        if promql == "vector(1)":
            return _FakeResponse(200, {"status": "success", "data": {"resultType": "vector",
                                 "result": [{"metric": {"echo": token}, "value": [1, "1"]}]}})
        if "absent_over_time(vllm:kv_cache_usage_perc" in promql:
            return _FakeResponse(400, {"status": "error", "errorType": "bad_data",
                                       "error": f"bad query from {token}"})
        if "absent_over_time(llm_d_epp_ready_endpoints" in promql:
            return _FakeResponse(503, {"status": "error"})
        if "absent_over_time(vllm:kv_block_lifetime_seconds_count" in promql:
            return _FakeResponse(302, {"status": "success", "data": {"resultType": "vector",
                                                                     "result": []}})
        normalized = _norm(promql)
        for fragment, body in self.responses:
            if fragment in normalized:
                return _FakeResponse(200, body)
        return _FakeResponse(200, {"status": "success", "data": {"resultType": "vector", "result": []}})


@pytest.fixture
def live(monkeypatch, tmp_path):
    import requests

    _FakeSession.gets = []
    monkeypatch.setattr(requests, "Session", _FakeSession)
    monkeypatch.setattr(run_rules, "_backoff_wait", lambda s: None)
    for name in list(__import__("os").environ):
        if run_rules.find_inference_env_vars({name: "x"}):
            monkeypatch.delenv(name, raising=False)
    monkeypatch.delenv("PROM_TOKEN_FILE", raising=False)
    monkeypatch.setenv("PROM_TOKEN", SECRET)
    monkeypatch.setenv("PROM_URL", "https://prometheus.example.internal:9091")
    return tmp_path


def _live_run(tmp_path: Path, *extra: str) -> tuple[int, Path]:
    out = tmp_path / "verdicts.json"
    code = run_rules.main(
        ["run", "--rules-dir", str(RULES_DIR), "--cluster", str(CLUSTER_PATH), "--config", str(CONFIG_PATH),
         "--at", AT, "--retries", "0", "--out", str(out), "--no-state", *extra]
    )
    return code, out


def test_live_path_records_status_and_never_the_token(live, capsys):
    rec = live / "replies.jsonl"
    _live_run(live, "--record-replies", str(rec))
    text = rec.read_text(encoding="utf-8")
    assert SECRET not in text
    captured = capsys.readouterr()
    assert SECRET not in captured.out and SECRET not in captured.err

    lines = _lines(rec)
    assert len(lines) == len(_FakeSession.gets)
    by_query = {l["question"]["query"]: l for l in lines}

    echo = by_query["vector(1)"]
    assert echo["ok"] is True and echo["http_status"] == 200
    assert echo["body"]["data"]["result"][0]["metric"]["echo"] == "***"

    bad = next(l for q, l in by_query.items() if "absent_over_time(vllm:kv_cache_usage_perc" in q)
    assert bad["ok"] is False and bad["http_status"] == 400
    assert "HTTP 400" in bad["error"] and "***" in bad["error"]
    assert bad["body"]["error"] == "bad query from ***"

    down = next(l for q, l in by_query.items() if "absent_over_time(llm_d_epp_ready_endpoints" in q)
    assert down["ok"] is False and down["http_status"] == 503 and down["body"] is None
    assert "503" in down["error"]

    moved = next(l for q, l in by_query.items() if "absent_over_time(vllm:kv_block_lifetime_seconds_count" in q)
    assert moved["ok"] is False and moved["http_status"] == 302
    assert moved["error"] == "HTTP 302 from Prometheus: redirect not followed"

    assert all(l["http_status"] == 200 for l in lines if l["ok"])


def test_live_path_without_the_flag_writes_no_record(live):
    code, out = _live_run(live)
    assert out.is_file()
    assert sorted(p.name for p in live.iterdir()) == ["verdicts.json"]
    assert SECRET not in out.read_text(encoding="utf-8")

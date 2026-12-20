"""Tests for ascender/recorder/record.py and prom.py. No real network at all:
every request goes to a fake session."""
from __future__ import annotations

import hashlib
import json
from datetime import date
from pathlib import Path

import pytest

from ascender import cli
from ascender.recorder import prom, record
from ascender.recorder.model import Question, to_json

TOKEN = "sha256~FAKE-TEST-TOKEN-do-not-save-0123456789abcdef"
HOST = "prom.example.test"
DAY = "2026-11-17"


class FakeResponse:
    def __init__(self, status: int, body=None, text: str = ""):
        self.status_code = status
        self._body = body
        self.text = text or (json.dumps(body) if body is not None else "")

    def json(self):
        if self._body is None:
            raise ValueError("no json")
        return self._body


def vector(n=1):
    return {"status": "success", "data": {"resultType": "vector",
            "result": [{"metric": {}, "value": [0, str(i)]} for i in range(n)]}}


class FakeSession:
    """Records every call. Only `get` exists as a working verb."""

    def __init__(self, responder=None):
        self.calls = []
        self.responder = responder or (lambda url, params: FakeResponse(200, vector()))

    def get(self, url, params=None, headers=None, timeout=None, verify=None, allow_redirects=None):
        self.calls.append({"method": "GET", "url": url, "params": params, "headers": headers,
                           "timeout": timeout, "verify": verify, "allow_redirects": allow_redirects})
        r = self.responder(url, params or {})
        if isinstance(r, Exception):
            raise r
        return r

    def _forbidden(self, *a, **k):
        raise AssertionError("a non-GET verb was used")

    post = put = patch = delete = request = _forbidden

    def close(self):
        pass


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in prom.WRITE_CREDENTIAL_ENV_NAMES:
        monkeypatch.delenv(name, raising=False)


@pytest.fixture
def ws(tmp_path):
    token = tmp_path / "token"
    token.write_text(TOKEN + "\n")
    w = tmp_path / "ws"
    w.mkdir()
    (w / "cluster.yaml").write_text(
        "cluster_id: testcluster\n"
        f"prometheus:\n  url: https://{HOST}\n  token_file: {token}\n"
        "pools:\n  - id: poolA\n    namespace: ns-a\n")
    snap = w / "snapshots" / DAY
    snap.mkdir(parents=True)
    qs = [
        Question(tool="rule_pack", label="r1.value", query="sum(up)", kind="instant",
                 time=f"{DAY}T23:59:59Z", pool="poolA"),
        Question(tool="peer_group", label="p1", query="max(up)", kind="range",
                 start=f"{DAY}T00:00:00Z", end=f"{DAY}T23:59:59Z", step="300s", pool="poolA"),
        Question(tool="headroom", label="h1", query="bad_query(", kind="instant",
                 time=f"{DAY}T23:59:59Z", pool="poolA"),
    ]
    (snap / "questions.jsonl").write_text("".join(to_json(q) + "\n" for q in qs))
    (snap / "variables.json").write_text(json.dumps({"NS": "ns-a"}))
    return w


def make_client(session):
    return prom.PromClient(prom.PromSettings(url=f"https://{HOST}", token_file=_token_path()),
                           session=session)


_TOKEN_PATH: list[Path] = []


def _token_path():
    return _TOKEN_PATH[0]


@pytest.fixture(autouse=True)
def _token_file(tmp_path):
    p = tmp_path / "token"
    p.write_text(TOKEN + "\n")
    _TOKEN_PATH[:] = [p]


def responder(fail_queries=(), boom_queries=()):
    def r(url, params):
        q = params.get("query", "")
        if url.endswith("/buildinfo"):
            return FakeResponse(200, {"status": "success", "data": {"version": "2.99.0"}})
        if q in boom_queries:
            return ConnectionError(f"connection reset (sent Authorization: Bearer {TOKEN})")
        if q in fail_queries:
            # A hostile server echoing the token back must not get it saved.
            return FakeResponse(400, {"status": "error", "error": f"parse error near {TOKEN}"})
        return FakeResponse(200, vector())
    return r


def run_day(ws, session):
    return record.record_day(DAY, ws, client=make_client(session), pause_s=0,
                             out=lambda s: None, sleep=lambda s: None)


def all_saved_text(folder: Path) -> str:
    return "".join(p.read_text(errors="replace") for p in folder.rglob("*") if p.is_file())


# --------------------------------------------------------------------------- #


def test_get_only(ws):
    s = FakeSession(responder())
    run_day(ws, s)
    assert s.calls and all(c["method"] == "GET" for c in s.calls)
    assert all(c["verify"] is True and c["allow_redirects"] is False and c["timeout"] for c in s.calls)
    assert all(c["headers"]["Authorization"] == f"Bearer {TOKEN}" for c in s.calls)
    client = make_client(s)
    for verb in ("POST", "PUT", "DELETE", "PATCH"):
        with pytest.raises(prom.SafetyError):
            client.send(verb, prom.PATH_QUERY, {"query": "up"})


def test_wrong_host_and_path_refused(tmp_path):
    s = FakeSession()
    client = make_client(s)
    with pytest.raises(prom.SafetyError):
        client.check_url("https://evil.example.test/api/v1/query")
    with pytest.raises(prom.SafetyError):
        client.check_url(f"http://{HOST}/api/v1/query")
    with pytest.raises(prom.SafetyError):
        client.send("GET", "/api/v1/admin/tsdb/delete_series", {})
    for bad in ("http://prom.example.test", "ftp://x", f"https://{HOST}/some/proxy", ""):
        with pytest.raises(prom.SafetyError):
            prom.PromClient(prom.PromSettings(url=bad, token_file=_token_path()), session=s)
    assert s.calls == []


def test_unsafe_env_refused(monkeypatch):
    monkeypatch.setenv("KUBE_TOKEN", "x")
    with pytest.raises(prom.SafetyError):
        make_client(FakeSession())


def test_token_never_saved(ws):
    s = FakeSession(responder(fail_queries={"bad_query("}, boom_queries={"max(up)"}))
    run_day(ws, s)
    text = all_saved_text(ws / "snapshots")
    assert "bad_query" in text  # the files were really written
    assert TOKEN not in text
    assert "FAKE-TEST-TOKEN" not in text


def test_errors_saved_as_replies(ws):
    s = FakeSession(responder(fail_queries={"bad_query("}, boom_queries={"max(up)"}))
    run_day(ws, s)
    replies = record._read_replies(ws / "snapshots" / DAY / "replies" / "replies.jsonl")
    by = {r.question.label: r for r in replies}
    assert by["h1"].ok is False and by["h1"].http_status == 400 and by["h1"].error
    assert by["p1"].ok is False and by["p1"].http_status is None and "ConnectionError" in by["p1"].error
    assert by["r1.value"].ok is True
    errors = record._read_replies(ws / "snapshots" / DAY / "replies" / "errors.jsonl")
    assert {r.question.label for r in errors} == {"h1", "p1"}
    # one try only per question: no hidden retries
    assert sum(1 for c in s.calls if c["params"].get("query") == "bad_query(") == 1


def test_rerun_skips_ok_and_keeps_old_failures(ws):
    s1 = FakeSession(responder(fail_queries={"bad_query("}))
    run_day(ws, s1)
    first = len(s1.calls)
    s2 = FakeSession(responder())  # now everything succeeds
    run_day(ws, s2)
    assert [c["params"].get("query") for c in s2.calls] == ["bad_query("]
    replies = record._read_replies(ws / "snapshots" / DAY / "replies" / "replies.jsonl")
    assert all(r.ok for r in replies) and len(replies) == first
    errors = record._read_replies(ws / "snapshots" / DAY / "replies" / "errors.jsonl")
    assert [r.question.label for r in errors] == ["h1"]
    s3 = FakeSession(responder())
    run_day(ws, s3)
    assert s3.calls == []


def test_order_and_extras(ws):
    s = FakeSession(responder())
    run_day(ws, s)
    queries = [c["params"].get("query") for c in s.calls]
    assert queries[0] is None  # buildinfo first
    assert queries[1:4] == ["sum(up)", "max(up)", "bad_query("]
    assert queries[4:] == [q for _, q in record.EXTRA_QUERIES]
    range_call = s.calls[2]
    assert range_call["url"].endswith("/api/v1/query_range")
    assert range_call["params"]["step"] == "300s"


def test_extra_questions_shape():
    qs = record.extra_questions(DAY, None)
    assert len(qs) == 6
    for q in qs:
        assert q.tool == "extra" and q.pool == "_cluster" and q.kind == "instant"
        assert q.time == record.moment_for(DAY)
        assert "namespace=" not in q.query  # every namespace, on purpose
    text = " ".join(q.query for q in qs)
    for metric in ("llm_d_epp_request_total", "llm_d_epp_disagg_decision_total",
                   "llm_d_epp_std_dev_kv_cache_utilization", "llm_d_epp_ready_endpoints",
                   "llm_d_ai_guide"):
        assert metric in text


def test_moment_fallback(monkeypatch):
    from ascender.recorder import lists
    monkeypatch.delattr(lists, "moment_for", raising=False)
    assert record.moment_for("2026-11-13") == "2026-11-13T23:59:59Z"


def test_manifest(ws):
    s = FakeSession(responder(fail_queries={"bad_query("}))
    m = run_day(ws, s)
    folder = ws / "snapshots" / DAY
    saved = json.loads((folder / "manifest.json").read_text())
    assert "manifest.json" not in saved["files"]
    files = {p.relative_to(folder).as_posix() for p in folder.rglob("*") if p.is_file()} - {"manifest.json"}
    assert set(saved["files"]) == files
    for rel, digest in saved["files"].items():
        assert hashlib.sha256((folder / rel).read_bytes()).hexdigest() == digest
    assert saved["cluster_id"] == "testcluster"
    assert saved["prometheus_version"] == "2.99.0"
    assert saved["variables"] == {"NS": "ns-a"}
    assert saved["pools"] == ["_cluster", "poolA"]
    assert saved["moment"] == f"{DAY}T23:59:59Z"
    assert saved["captured_from"] and saved["captured_to"]
    assert any(n["what"] == "headroom:h1" for n in saved["not_collected"])
    assert saved["partial_7d"] is True  # no probe yet: true to be safe
    assert m.files == saved["files"]


def probe_responder(oldest_held: str):
    """Data held, without a gap, from `oldest_held` on: a window ending at a
    point has data when the point is at or after that edge."""
    def r(url, params):
        if url.endswith("/buildinfo"):
            return FakeResponse(200, {"status": "success", "data": {"version": "2.99.0"}})
        has = params.get("time", "") >= oldest_held
        return FakeResponse(200, vector(64 if has else 0))
    return r


def test_probe_and_partial_7d(ws):
    s = FakeSession(probe_responder("2026-11-07T00:00:00Z"))
    lines = []
    summary = record.probe_retention(ws, client=make_client(s), capture_date=date(2026, 11, 21),
                                     pause_s=0, out=lines.append, sleep=lambda x: None)
    assert len(s.calls) == len(record.probe_questions(date(2026, 11, 21)))
    assert all(c["method"] == "GET" for c in s.calls)
    # Held from Nov 7 00:00. The window ending Nov 9 23:59:59 is the oldest
    # with data, and it proves only that its end is held: held_from is
    # never older than what a window proves.
    assert summary["held_from"] == "2026-11-09T23:59:59Z"
    assert summary["oldest_day_fully_held"] == "2026-11-10"
    days = summary["days"]
    # The five finished days before the capture, not a fixed list.
    assert list(days) == record.probe_target_days(date(2026, 11, 21))
    assert all(d["full_7d"] for d in days.values())   # all read back to Nov 9's end or later
    folder = ws / "snapshots" / "_probe" / "2026-11-21"
    assert (folder / "probe.json").is_file() and (folder / "replies" / "replies.jsonl").is_file()
    assert any("Oldest day fully held: 2026-11-10" in l for l in lines)
    assert TOKEN not in all_saved_text(folder)

    m = run_day(ws, FakeSession(responder()))
    assert m.partial_7d is False  # Nov 17 reads back to Nov 10, which is held


def test_a_day_whose_lookback_starts_before_the_held_data_is_partial(ws):
    """Each target day reads back 7 days. With data held from Nov 12 only,
    the oldest target days reach past that edge, so they are partial."""
    s = FakeSession(probe_responder("2026-11-12T00:00:00Z"))
    summary = record.probe_retention(ws, client=make_client(s), capture_date=date(2026, 11, 21),
                                     pause_s=0, out=lambda _line: None, sleep=lambda x: None)
    days = summary["days"]
    # Nov 18 reads back to Nov 11, a day before the edge, so it is partial too.
    assert [d for d, info in days.items() if not info["full_7d"]] == [
        "2026-11-16", "2026-11-17", "2026-11-18"]
    assert [d for d, info in days.items() if info["full_7d"]] == ["2026-11-19", "2026-11-20"]


def test_refuses_without_confirm(ws, monkeypatch, capsys):
    def boom(*a, **k):
        raise AssertionError("client built without --confirm")
    monkeypatch.setattr(record, "PromClient", boom)
    monkeypatch.setattr(record, "client_from_workspace", boom)
    assert cli.main(["record", "day", "--day", DAY, "--workspace", str(ws)]) == record.REFUSED
    out = capsys.readouterr().out
    assert "Not sending" in out and "would send 10 GET requests" in out and HOST in out
    assert cli.main(["record", "probe", "--workspace", str(ws)]) == record.REFUSED
    n = len(record.probe_questions(date.today(), workspace=ws))
    assert f"would send {n} GET requests" in capsys.readouterr().out
    assert cli.main(["record", "days", "--from", "2026-11-16", "--to", DAY,
                     "--workspace", str(ws)]) == record.REFUSED
    out = capsys.readouterr().out
    assert "2026-11-16: no question list" in out and "would send 10 GET requests" in out
    assert not (ws / "snapshots" / DAY / "replies").exists()


def test_days_runs_oldest_first(ws, monkeypatch):
    seen = []
    monkeypatch.setattr(record, "record_day", lambda d, w, **k: seen.append(d))
    for d in ("2026-11-15", "2026-11-16"):
        (ws / "snapshots" / d).mkdir()
        (ws / "snapshots" / d / "questions.jsonl").write_text("")
    assert cli.main(["record", "days", "--from", "2026-11-15", "--to", DAY,
                     "--workspace", str(ws), "--confirm"]) == 0
    assert seen == ["2026-11-15", "2026-11-16", DAY]


def test_the_manifest_reads_only_the_lists_steps_entries_from_not_collected(tmp_path):
    """The snapshot record writes the full list (tagged by pool) into the same
    file. The recorder must not read those back as its own failures."""
    import json as _json
    ws = tmp_path / "ws"
    folder = ws / "snapshots" / "2026-11-17"
    (folder / "replies").mkdir(parents=True)
    (ws / "cluster.yaml").write_text("cluster_id: c\npools:\n  - id: p\n    namespace: ns1\n")
    (folder / "not_collected.json").write_text(_json.dumps([
        {"what": "question list", "why": "reused"},
        {"what": "rule_pack:a", "why": "HTTP 401: Unauthorized", "pool": "_cluster"}]))
    m = record.build_manifest("2026-11-17", ws, [])
    whats = [e["what"] for e in m.not_collected]
    assert "question list" in whats and "rule_pack:a" not in whats


def test_the_newest_probe_with_data_is_used(tmp_path):
    import json as _json
    ws = tmp_path / "ws"
    for day, held in (("2026-11-20", "2026-10-26T00:00:00Z"), ("2026-11-22", None)):
        p = ws / "snapshots" / "_probe" / day
        p.mkdir(parents=True)
        (p / "probe.json").write_text(_json.dumps({"captured_at": f"{day}T01:00:00Z",
                                                   "held_from": held}))
    assert record.latest_probe(ws)["held_from"] == "2026-10-26T00:00:00Z"


# --------------------------------------------------------------------------- #
# The EPP's build info (decision R7)
# --------------------------------------------------------------------------- #


def _ws_for_epp_info(tmp_path, start=None):
    ws = tmp_path / "ws"
    ws.mkdir(parents=True)
    (ws / "cluster.yaml").write_text(
        "cluster_id: madeup\npools:\n"
        "  - {id: oak, namespace: oak-serving}\n"
        "  - {id: elm, namespace: shared-serving}\n"
        "  - {id: ash, namespace: shared-serving}\n")
    (ws / "recording.yaml").write_text("start: 2026-11-13\n"
                                       + (f"epp_info_from: {start}\n" if start else ""))
    return ws


def test_epp_info_is_asked_only_from_the_day_recording_yaml_names(tmp_path):
    ws = _ws_for_epp_info(tmp_path)
    assert record.extra_questions(DAY, ws) == record.extra_questions(DAY)   # not set: not asked
    ws2 = _ws_for_epp_info(tmp_path / "b", start="2026-11-22")
    assert record.extra_questions("2026-11-21", ws2) == record.extra_questions("2026-11-21")
    qs = [q for q in record.extra_questions("2026-11-22", ws2)
          if q.label == record.EPP_INFO_LABEL]
    # one per watched namespace; a shared namespace once, owned by its first pool
    assert [(q.pool, q.query) for q in qs] == [
        ("oak", 'max by (namespace, pod, commit, build_ref) '
                '(llm_d_epp_info{namespace="oak-serving"})'),
        ("elm", 'max by (namespace, pod, commit, build_ref) '
                '(llm_d_epp_info{namespace="shared-serving"})')]
    assert all(q.tool == "extra" and q.kind == "instant"
               and q.time == record.moment_for("2026-11-22") for q in qs)


# --------------------------------------------------------------------------- #
# Token sources (merge step 3: the investigation's capture tool asks through
# this client, with its token in a named env var, or none for a port-forward)
# --------------------------------------------------------------------------- #


def test_a_token_from_a_named_env_var_is_read_at_request_time(monkeypatch):
    monkeypatch.setenv("CAPTURE_TOKEN_FOR_TEST", TOKEN)
    s = FakeSession()
    c = prom.PromClient(prom.PromSettings(url=f"https://{HOST}", token_file=None,
                                          token_env="CAPTURE_TOKEN_FOR_TEST"), session=s)
    c.send("GET", prom.PATH_RANGE, {"query": "up"})
    assert s.calls[0]["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert TOKEN not in repr(vars(c))
    monkeypatch.setenv("CAPTURE_TOKEN_FOR_TEST", "")
    with pytest.raises(prom.SafetyError, match="unset or empty"):
        c.send("GET", prom.PATH_RANGE, {"query": "up"})
    assert len(s.calls) == 1


def test_no_token_only_for_a_prometheus_on_this_machine():
    s = FakeSession()
    local = prom.PromClient(prom.PromSettings(url="http://127.0.0.1:9090", token_file=None),
                            session=s)
    local.send("GET", prom.PATH_RANGE, {"query": "up"})
    assert "Authorization" not in s.calls[0]["headers"]
    far = prom.PromClient(prom.PromSettings(url=f"https://{HOST}", token_file=None), session=s)
    with pytest.raises(prom.SafetyError, match="no token given"):
        far.send("GET", prom.PATH_RANGE, {"query": "up"})
    assert len(s.calls) == 1


def test_the_recorders_own_settings_still_need_the_token_file(tmp_path):
    s = FakeSession()
    c = prom.PromClient(prom.PromSettings(url="http://127.0.0.1:9090",
                                          token_file=tmp_path / "missing"), session=s)
    with pytest.raises(prom.SafetyError, match="token file not found"):
        c.send("GET", prom.PATH_RANGE, {"query": "up"})
    assert s.calls == []


# --------------------------------------------------------------------------- #
# The recorder's environment check is detectors/core/safety.py's strict one
# (owner decision, merge step 3): a setting NAME refuses, even when empty.
# --------------------------------------------------------------------------- #

#: One setting name per inference pattern of the strict list.
INFERENCE_NAMES = {"*INFERENCE_ENDPOINT*": "MY_INFERENCE_ENDPOINT",
                   "*INFERENCE_URL*": "INFERENCE_URL",
                   "*MODEL_URL*": "MODEL_URL", "*MODEL_ENDPOINT*": "MODEL_ENDPOINT",
                   "*LLM_BASE_URL*": "LLM_BASE_URL", "*VLLM_*_URL*": "VLLM_API_URL"}


def test_the_recorder_has_no_list_of_its_own():
    from detectors.core import safety
    assert prom.INFERENCE_ENV_PATTERNS is safety.INFERENCE_ENV_PATTERNS
    assert prom.WRITE_CREDENTIAL_ENV_NAMES is safety.WRITE_CREDENTIAL_ENV_NAMES
    assert set(INFERENCE_NAMES) == set(safety.INFERENCE_ENV_PATTERNS)


@pytest.mark.parametrize("value", ["", "http://x"])
@pytest.mark.parametrize("name", sorted(INFERENCE_NAMES.values())
                         + list(prom.WRITE_CREDENTIAL_ENV_NAMES))
def test_each_rule_refuses_the_recorder_even_with_an_empty_value(monkeypatch, name, value):
    monkeypatch.setenv(name, value)
    with pytest.raises(prom.SafetyError, match=f"refusing to run: {name} is set"):
        prom.refuse_if_unsafe_env()
    s = FakeSession()
    with pytest.raises(prom.SafetyError):
        make_client(s)
    assert s.calls == []


def test_a_clean_environment_and_the_kube_library_check_are_not_the_recorders():
    prom.refuse_if_unsafe_env({"HOME": "/h", "PROM_TOKEN_FILE": "/t"})
    # The detectors' Kubernetes-library check is not applied to the recorder.
    prom.refuse_if_unsafe_env({})


def _ws_for_endpoints(tmp_path, start=None):
    ws = tmp_path / "ws"
    ws.mkdir(parents=True)
    (ws / "cluster.yaml").write_text(
        "cluster_id: madeup\npools:\n  - {id: oak, namespace: oak-serving}\n")
    (ws / "recording.yaml").write_text("start: 2026-11-13\nepp_info_from: 2026-11-13\n"
                                       + (f"endpoint_lists_from: {start}\n" if start else ""))
    return ws


def test_endpoint_lists_are_asked_only_from_the_day_recording_yaml_names(tmp_path):
    ws = _ws_for_endpoints(tmp_path)
    assert record.ENDPOINT_LISTS_FROM == "endpoint_lists_from"
    assert record.endpoint_lists_from(ws) is None
    assert record.EXTRA_QUERIES_ENDPOINTS[0] not in [q.label for q in record.extra_questions(DAY, ws)]
    ws2 = _ws_for_endpoints(tmp_path / "b", start="2026-11-22")
    assert record.endpoint_lists_from(ws2).isoformat() == "2026-11-22"
    before = [q.label for q in record.extra_questions("2026-11-21", ws2)]
    assert record.EXTRA_QUERIES_ENDPOINTS[0] not in before
    for day in ("2026-11-22", "2026-11-23"):
        qs = record.extra_questions(day, ws2)
        labels = [q.label for q in qs]
        assert labels.count(record.EXTRA_QUERIES_ENDPOINTS[0]) == 1
        i = labels.index(record.EXTRA_QUERIES_ENDPOINTS[0])
        # after the six cluster-wide questions, before each namespace's EPP build info
        assert i == len(record.EXTRA_QUERIES) and labels[i + 1] == record.EPP_INFO_LABEL
        q = qs[i]
        assert (q.tool, q.pool, q.kind, q.time) == ("extra", "_cluster", "instant",
                                                    record.moment_for(day))
        assert q.query == record.EXTRA_QUERIES_ENDPOINTS[1]
        assert "namespace=" not in q.query          # every namespace, like the other extras
    # with no workspace, nothing changes
    assert record.extra_questions(DAY, None) == record.extra_questions(DAY)


def test_the_recorders_endpoint_text_is_the_cores():
    from detectors.core import traffic
    assert record.EXTRA_QUERIES_ENDPOINTS == (traffic.ENDPOINTS_LABEL, traffic.ENDPOINTS_QUERY)

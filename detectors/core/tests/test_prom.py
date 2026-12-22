import json
import threading

import pytest

from detectors.core import prom, replies, safety
from detectors.core.tests.helpers import FakeResp, FakeSession, vector

TOKEN = "sha256~CoreTestTokenAbCdEfGhIjKlMnOpQrStUv0123"
CLEAN_ENV: dict[str, str] = {"PATH": "/bin"}


def client(*responses, **kw):
    session = kw.pop("session", None) or FakeSession(*responses)
    kw.setdefault("environ", CLEAN_ENV)
    kw.setdefault("token", TOKEN)
    c = prom.PromClient("https://prom.example.test", session=session, **kw)
    return c, session


# --- URLs ---------------------------------------------------------------------

@pytest.mark.parametrize("raw,expect", [
    ("https://prom.example.test", "https://prom.example.test"),
    (" https://prom.example.test/ ", "https://prom.example.test"),
    ("https://prom.example.test/api/v1/query", "https://prom.example.test"),
    ("https://prom.example.test/api/v1/query_range", "https://prom.example.test"),
    ("https://prom.example.test/api/v1/status/buildinfo", "https://prom.example.test"),
    ("https://prom.example.test/api/v1", "https://prom.example.test"),
    ("https://prom.example.test:9091/api/v1/query/", "https://prom.example.test:9091"),
    ("", ""), (None, ""),
])
def test_normalize_base_url(raw, expect):
    assert prom.normalize_base_url(raw) == expect


@pytest.mark.parametrize("url", ["https://prom.example.test", "http://localhost:9090",
                                 "http://127.0.0.1:9090", "https://h:9091"])
def test_check_base_url_accepts(url):
    prom.check_base_url(url)


@pytest.mark.parametrize("url,err", [
    ("", safety.ConfigError),
    ("http://prom.example.test", safety.SafetyError),        # https unless localhost
    ("ftp://prom.example.test", safety.SafetyError),
    ("https://prom.example.test/admin", safety.SafetyError),  # no path
    ("https://user:pw@prom.example.test", safety.SafetyError),
    ("https://prom.example.test?x=1", safety.SafetyError),
    ("https://", safety.SafetyError),
])
def test_check_base_url_refuses(url, err):
    with pytest.raises(err):
        prom.check_base_url(url)


def test_client_refuses_unsafe_env_by_default():
    with pytest.raises(safety.SafetyError):
        prom.PromClient("https://prom.example.test", session=FakeSession(),
                        environ={"KUBE_TOKEN": ""})


def test_client_refuses_wider_allowed_paths():
    with pytest.raises(safety.SafetyError):
        client(allowed_paths={"/api/v1/query", "/api/v1/admin/tsdb/delete_series"})


# --- the one outbound call ------------------------------------------------------

def test_send_is_get_only_and_one_host():
    c, s = client()
    for verb in ("PUT", "DELETE", "PATCH", "get"):
        with pytest.raises(safety.SafetyError):
            c.send(verb, prom.PATH_QUERY, {})
    with pytest.raises(safety.SafetyError):
        c.check_url("https://elsewhere.example.test/api/v1/query")
    with pytest.raises(safety.SafetyError):
        c.check_url("http://prom.example.test/api/v1/query")
    with pytest.raises(safety.SafetyError):
        c.send("GET", "/api/v1/admin/tsdb/snapshot", {})
    with pytest.raises(safety.SafetyError):
        c.send("GET", "/v1/chat/completions", {})
    assert s.calls == []


def test_narrowed_paths_refuse_the_rest():
    c, s = client(allowed_paths={prom.PATH_QUERY})
    with pytest.raises(safety.SafetyError):
        c.query_range("up", start=0, end=60, step=30)
    assert s.calls == []


def test_query_request_shape():
    body = vector([({"a": "b"}, 1)])
    c, s = client(FakeResp(200, body), tool="rule_pack", pool="alpha")
    r = c.query("sum(up)", at="2026-11-17T23:59:59Z", label="r/value")
    call = s.calls[0]
    assert call["url"] == "https://prom.example.test/api/v1/query"
    assert call["params"] == {"query": "sum(up)", "time": "2026-11-17T23:59:59Z"}
    assert call["headers"]["Authorization"] == f"Bearer {TOKEN}"
    assert call["allow_redirects"] is False and call["verify"] is True
    assert call["timeout"] == prom.DEFAULT_TIMEOUT_S
    assert r.ok and r.http_status == 200 and r.body == body and r.error is None
    assert r.question == replies.Question(tool="rule_pack", label="r/value", query="sum(up)",
                                          kind="instant", time="2026-11-17T23:59:59Z", pool="alpha")
    assert c.request_count == 1


def test_time_is_sent_exactly_as_given_but_recorded_as_rfc3339():
    c, s = client(FakeResp(200, vector([])))
    r = c.query("up", at=1794959999)
    assert s.calls[0]["params"]["time"] == 1794959999
    assert r.question.time == "2026-11-17T23:59:59Z"


def test_default_at_and_no_at():
    c, s = client(FakeResp(200, vector([])), default_at="2026-11-17T23:59:59Z")
    c.query("up")
    assert s.calls[0]["params"]["time"] == "2026-11-17T23:59:59Z"
    c2, s2 = client(FakeResp(200, vector([])))
    r = c2.query("up")
    assert "time" not in s2.calls[0]["params"]
    assert r.question.time  # the send time


def test_range_and_buildinfo():
    c, s = client(FakeResp(200, {"status": "success", "data": {"resultType": "matrix", "result": []}}),
                  FakeResp(200, {"status": "success", "data": {"version": "2.99"}}))
    r = c.query_range("up", start="2026-11-17T00:00:00Z", end="2026-11-17T23:59:59Z", step=300)
    assert s.calls[0]["url"].endswith(prom.PATH_RANGE)
    assert s.calls[0]["params"]["step"] == "300s"
    assert (r.question.kind, r.question.step) == ("range", "300s")
    b = c.buildinfo()
    assert s.calls[1]["url"].endswith(prom.PATH_BUILDINFO) and s.calls[1]["params"] == {}
    assert b.ok and b.question.label == replies.BUILDINFO_LABEL and b.question.query == ""


def test_no_token_no_header():
    c, s = client(FakeResp(200, vector([])), token=None)
    c.query("up")
    assert "Authorization" not in s.calls[0]["headers"]


def test_token_callable_read_every_call(tmp_path):
    f = tmp_path / "tok"
    f.write_text("first-token-value\n")
    c, s = client(FakeResp(200, vector([])), token=prom.token_file_reader(f))
    c.query("up")
    f.write_text("second-token-value")
    c.query("up")
    assert [x["headers"]["Authorization"] for x in s.calls] == ["Bearer first-token-value",
                                                                 "Bearer second-token-value"]
    f.unlink()
    with pytest.raises(safety.ConfigError):
        c.query("up")


# --- failures come back as replies ---------------------------------------------

def test_http_400_is_a_failed_reply_not_retried():
    c, s = client(FakeResp(400, {"status": "error", "errorType": "bad_data", "error": "parse error"}))
    r = c.query("sum(")
    assert not r.ok and r.http_status == 400 and r.error == "HTTP 400: parse error"
    assert r.failure.kind == "http" and r.failure.attempts == 1 and len(s.calls) == 1
    assert r.body["error"] == "parse error"


def test_retries_on_503_then_ok_with_waits():
    waits = []
    retry = prom.RetryPolicy(attempts=3, backoff_s=(2.0, 6.0), wait=waits.append)
    c, s = client(FakeResp(503, None, "busy"), FakeResp(503, None, "busy"),
                  FakeResp(200, vector([])), retry=retry)
    r = c.query("up")
    assert r.ok and len(s.calls) == 3 and waits == [2.0, 6.0]


def test_retries_exhausted_reports_last_status():
    c, s = client(FakeResp(502, None, "bad gateway"), retry=prom.RetryPolicy(attempts=2))
    r = c.query("up")
    assert not r.ok and r.http_status == 502 and len(s.calls) == 2
    assert r.failure.kind == "not_json" and r.failure.attempts == 2
    assert r.body == {"_raw_text": "bad gateway"}


def test_transport_error_retried_then_reported_and_scrubbed():
    err = ConnectionError(f"boom with {TOKEN}")
    c, s = client(err, err, err)
    r = c.query("up")
    assert not r.ok and r.http_status is None and len(s.calls) == 3
    assert r.failure.kind == "transport" and r.failure.exc_type == "ConnectionError"
    assert TOKEN not in r.error and "***" in r.error


def test_retry_can_be_overridden_for_one_call():
    c, s = client(FakeResp(503, None, "x"))
    assert not c.buildinfo(retry=prom.NO_RETRY).ok and len(s.calls) == 1
    c.query("up")
    assert len(s.calls) == 4                     # the client's own 3 tries


def test_no_retry_policy():
    c, s = client(ConnectionError("x"), retry=prom.NO_RETRY)
    assert not c.query("up").ok and len(s.calls) == 1


def test_redirect_not_followed():
    c, _ = client(FakeResp(302, None, ""))
    r = c.query("up")
    assert not r.ok and r.failure.kind == "redirect" and "redirect not followed" in r.error


def test_prom_error_status_on_200():
    c, _ = client(FakeResp(200, {"status": "error", "error": "too many samples"}))
    r = c.query("up")
    assert not r.ok and r.failure.kind == "prom_error" and "too many samples" in r.error


def test_token_echoed_by_server_is_scrubbed_from_body_and_error():
    def echo(url, kw):
        return FakeResp(400, {"status": "error", "error": f"headers were {kw['headers']}"})
    c, _ = client(session=FakeSession(echo))
    r = c.query("up")
    blob = json.dumps(r.to_record())
    assert TOKEN not in blob and "***" in blob


@pytest.mark.parametrize("cut", [prom.MAX_ERROR_DETAIL, prom.MAX_RAW_TEXT])
def test_token_split_by_the_cut_is_scrubbed_first(cut, tmp_path):
    w = replies.ReplyWriter(tmp_path / "replies.jsonl")
    text = "x" * (cut - 20) + f"{TOKEN} end"      # the cut splits the token
    c, _ = client(FakeResp(502, None, text), retry=prom.NO_RETRY, recorder=w)
    r = c.query("up")
    c.close()
    start = TOKEN[:20]
    assert start not in (r.failure.text or "")
    assert start not in json.dumps(r.to_record())
    assert start not in (tmp_path / "replies.jsonl").read_text()


def test_placeholder_can_be_redacted_form():
    c, _ = client(ConnectionError(f"x {TOKEN}"), retry=prom.NO_RETRY,
                  placeholder=safety.PLACEHOLDER_REDACTED)
    assert "[REDACTED]" in c.query("up").error


def test_repr_never_shows_token():
    c, _ = client()
    assert TOKEN not in repr(c) and TOKEN not in str(vars(c).get("_base"))


# --- budgets ------------------------------------------------------------------

def test_request_budget():
    c, s = client(FakeResp(200, vector([])), budget=prom.Budget(max_requests=2))
    assert c.query("a").ok and c.query("b").ok
    r = c.query("c")
    assert not r.ok and r.failure.kind == "budget" and len(s.calls) == 2


def test_time_budget():
    now = [0.0]
    b = prom.Budget(max_seconds=10, clock=lambda: now[0])
    c, s = client(FakeResp(200, vector([])), budget=b)
    assert c.query("a").ok
    now[0] = 11.0
    r = c.query("b")
    assert r.failure.kind == "budget" and "time budget" in r.error and len(s.calls) == 1


def test_budget_counts_retries():
    c, s = client(FakeResp(503, None, "x"), budget=prom.Budget(max_requests=2))
    r = c.query("a")
    assert r.failure.kind == "budget" and len(s.calls) == 2


# --- recording ------------------------------------------------------------------

def test_recorder_gets_every_reply_scrubbed(tmp_path):
    w = replies.ReplyWriter(tmp_path / "replies.jsonl", errors_path=tmp_path / "errors.jsonl")
    c, _ = client(FakeResp(200, vector([({"x": "1"}, 2)])),
                  FakeResp(400, {"status": "error", "error": f"echo {TOKEN}"}),
                  recorder=w, tool="headroom", pool="alpha")
    c.query("up", at=1794959999, label="ok")
    c.query("bad(", at=1794959999, label="bad")
    c.close()
    text = (tmp_path / "replies.jsonl").read_text()
    assert TOKEN not in text and TOKEN not in (tmp_path / "errors.jsonl").read_text()
    lines = [json.loads(x) for x in text.splitlines()]
    assert [x["question"]["label"] for x in lines] == ["ok", "bad"]
    assert lines[0]["question"]["pool"] == "alpha" and lines[0]["ok"] is True
    assert len((tmp_path / "errors.jsonl").read_text().splitlines()) == 1


def test_thread_safe_request_count():
    c, s = client(FakeResp(200, vector([])))
    threads = [threading.Thread(target=lambda: [c.query("up") for _ in range(20)]) for _ in range(5)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert c.request_count == 100 == len(s.calls)


def test_client_from_settings(tmp_path):
    f = tmp_path / "tok"
    f.write_text("abc-token-value")
    s = FakeSession(FakeResp(200, vector([])))
    c = prom.client_from_settings({"url": "https://prom.example.test/api/v1", "token_file": str(f),
                                   "ca_bundle": "/etc/ca.pem"}, session=s, environ=CLEAN_ENV)
    c.query("up")
    assert s.calls[0]["verify"] == "/etc/ca.pem"
    assert s.calls[0]["headers"]["Authorization"] == "Bearer abc-token-value"


# --- token resolution -----------------------------------------------------------

def test_resolve_token_order(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.write_text(" from-arg \n")
    b.write_text("from-env-file")
    env = {"PROM_TOKEN_FILE": str(b), "PROM_TOKEN": "from-env"}
    assert prom.resolve_token(a, env) == "from-arg"
    assert prom.resolve_token(None, env) == "from-env-file"
    assert prom.resolve_token(None, {"PROM_TOKEN": " from-env "}) == "from-env"
    assert prom.resolve_token(None, {}) == ""
    with pytest.raises(safety.ConfigError):
        prom.resolve_token(None, {"PROM_TOKEN_FILE": str(tmp_path / "missing")})
    with pytest.raises(safety.ConfigError):
        prom.resolve_token(tmp_path / "missing", {})


def test_requests_module_can_be_the_session(monkeypatch):
    import requests
    seen = {}

    def fake_get(url, **kw):
        seen.update(url=url, **kw)
        return FakeResp(200, vector([]))

    monkeypatch.setattr(requests, "get", fake_get)
    c = prom.PromClient("https://prom.example.test", session=requests, environ=CLEAN_ENV)
    assert c.query("up").ok and seen["url"].endswith("/api/v1/query")


# --- options for ports whose test doubles take fewer arguments --------------------

def test_minimal_session_call_for_strict_test_doubles():
    seen = {}

    class Narrow:
        def get(self, url, params=None, headers=None, timeout=None):   # no verify/redirects
            seen.update(url=url, headers=headers)
            return FakeResp(200, vector([]))

    c = prom.PromClient("https://prom.example.test", session=Narrow(), token=TOKEN,
                        environ=CLEAN_ENV, base_headers={}, pass_verify=False,
                        pass_redirects=False)
    assert c.query("up").ok
    assert seen["headers"] == {"Authorization": f"Bearer {TOKEN}"}


def test_headers_on_session_like_the_rule_pack():
    class Sess:
        def __init__(self):
            self.headers = {}

        def get(self, url, params=None, timeout=None, verify=None):
            assert self.headers["Authorization"] == f"Bearer {TOKEN}"
            return FakeResp(200, vector([]))

    c = prom.PromClient("https://prom.example.test", session=Sess(), token=TOKEN, environ=CLEAN_ENV,
                        headers_on_session=True, pass_redirects=False)
    assert c.query("up").ok


def test_failure_keeps_the_raw_exception_message():
    c, _ = client(ConnectionError(f"refused {TOKEN}"), retry=prom.NO_RETRY)
    f = c.query("up").failure
    assert f.exc_message == "refused ***" and f.exc_type == "ConnectionError"
    c2, _ = client(FakeResp(200, None, "<html>login</html>"))
    f2 = c2.query("up").failure
    assert f2.kind == "not_json" and f2.exc_message == "not json" and f2.text == "<html>login</html>"


def test_client_from_settings_expands_home_in_ca_bundle(tmp_path, monkeypatch):
    """requests takes verify= as-is, so `~/ca.pem` must be expanded first."""
    monkeypatch.setenv("HOME", str(tmp_path))
    s = FakeSession(FakeResp(200, vector([])))
    c = prom.client_from_settings({"url": "https://prom.example.test", "ca_bundle": "~/ca.pem"},
                                  session=s, token=TOKEN, environ=CLEAN_ENV)
    c.query("up")
    assert s.calls[0]["verify"] == str(tmp_path / "ca.pem")

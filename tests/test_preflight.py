"""`ascender preflight` (cheap-step rules, phase 1; ascender/preflight.py).

It finds setup problems before a study needs them: for each ability
(capture, log read, code fetch) it says ready or not, and why, and it lists
the kinds of data no tool collects. It never shows or saves a secret: the
metrics key's env var is checked for being set, the key is sent only in one
small read-only test query, and preflight.json names the env var, never its
value.

Made-up workspaces in a temp folder. Fake env vars only (monkeypatch), never
a real key. The Prometheus "reach" check is a fake connect, and the test
query is a fake (FakeQuery), except in the tests that start a fake
Prometheus on 127.0.0.1 (FakeProm: http.server in a thread, stopped by the
test): no other network. The tool lookups are faked, so the machine's own
tools don't matter. Nothing here starts a process.
"""
from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import pytest
import yaml

from ascender import cli, preflight
from ascender.investigation import capture_prom, doctor

KEY_ENV = "MADEUP_METRICS_KEY"
#: A made-up key value, only ever put in a fake env var.
FAKE_KEY = "made-up-key-value-for-a-test-only"
#: A made-up token in a made-up kubeconfig's users part, which is never read.
FAKE_USER_TOKEN = "made-up-user-token-never-read"
SERVER = "https://api.made-up.example.invalid:6443"


def write_ws(root: Path, *, url="https://metrics.made-up.example.invalid",
             ca_bundle=None, kubernetes=True, repos=True) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    prom = {"url": url}
    if ca_bundle:
        prom["ca_bundle"] = ca_bundle
    doc = {"cluster_id": "made-up", "prometheus": prom,
           "pools": [{"id": "oak", "namespace": "made-up-ns"}]}
    if kubernetes:
        doc["kubernetes"] = {"context": "made-up-ctx", "server": SERVER}
    (root / "cluster.yaml").write_text(yaml.safe_dump(doc, sort_keys=False))
    if repos:
        (root / "repos.yaml").write_text(
            "repos:\n  - name: router\n    url: https://code.made-up.example.invalid/r.git\n"
            "    components: [epp]\n")
    return root


def kubeconfig(tmp: Path, server: str = SERVER, name: str = "kubeconfig") -> Path:
    p = tmp / name
    p.write_text(yaml.safe_dump({
        "contexts": [{"name": "made-up-ctx", "context": {"cluster": "made-up-cl",
                                                         "user": "made-up-user"}}],
        "clusters": [{"name": "made-up-cl", "cluster": {"server": server}}],
        "users": [{"name": "made-up-user", "user": {"token": FAKE_USER_TOKEN}}]}))
    return p


class Connects:
    """A fake connect: records each call, and answers or fails."""

    def __init__(self, fail: bool = False):
        self.fail, self.calls = fail, []

    def __call__(self, host, port, timeout):
        self.calls.append((host, port))
        if self.fail:
            raise ConnectionRefusedError("made-up refusal")


class FakeQuery:
    """A fake test query: records each call (base, env var name), and
    answers with `kind`. No network."""

    def __init__(self, kind: str = "ok", status=200):
        self.kind, self.status, self.calls = kind, status, []

    def __call__(self, base, var, timeout):
        self.calls.append((base, var))
        return {"kind": self.kind, "status": self.status, "detail": ""}


class FakeProm:
    """A fake Prometheus on 127.0.0.1, started and stopped by the test. It
    answers every request with `status` (200: a good instant query result),
    and records each request's path, query and Authorization header. With
    `hang`, it holds the request until the test stops it (a timeout)."""

    def __init__(self, status: int = 200, *, hang: bool = False, body=None):
        self.status, self.hang, self.body = status, hang, body
        self.requests: list[dict] = []
        self.release = threading.Event()
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def do_GET(self):
                parts = urlsplit(self.path)
                fake.requests.append({"path": parts.path, "query": parse_qs(parts.query),
                                      "auth": self.headers.get("Authorization")})
                if fake.hang:
                    fake.release.wait(10)
                    return
                body = fake.body
                if body is None:
                    body = ({"status": "success", "data": {"resultType": "scalar",
                                                           "result": [0, "1"]}}
                            if fake.status == 200 else
                            {"status": "error", "errorType": "made-up",
                             "error": "made-up error words"})
                raw = json.dumps(body).encode()
                self.send_response(fake.status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def log_message(self, *a):
                pass

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def __enter__(self):
        self.thread.start()
        return self

    def __exit__(self, *exc):
        self.release.set()
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(5)


@pytest.fixture
def tools(monkeypatch):
    """Every tool found, unless a test says otherwise."""
    found = {"git": "/made-up/bin/git", "kubectl": "/made-up/bin/kubectl"}

    def fake_tool(name, version_args=None):
        return {"path": found.get(name), "version": None}
    monkeypatch.setattr(doctor, "tool", fake_tool)
    return found


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.delenv(KEY_ENV, raising=False)
    monkeypatch.delenv(preflight.DEFAULT_TOKEN_ENV, raising=False)
    return {"KUBECONFIG": str(kubeconfig(tmp_path)), "HOME": str(tmp_path)}


def run(ws, environ, **kw):
    kw.setdefault("token_env", KEY_ENV)
    kw.setdefault("query_", FakeQuery())
    return preflight.run(ws, environ=environ, connect_=kw.pop("connect_", Connects()), **kw)


# --------------------------------------------------------------------------- #
# Capture
# --------------------------------------------------------------------------- #


def test_capture_is_not_ready_without_the_key_and_says_how_to_fix_it(tmp_path, env, tools):
    ws = write_ws(tmp_path / "ws")
    doc = run(ws, env)["doc"]
    cap = doc["abilities"]["capture"]
    assert cap["ready"] is False
    assert f"env var {KEY_ENV} is unset or empty" in cap["why"]
    assert KEY_ENV in cap["fix"] and "Never paste" in cap["fix"]
    assert doc["token_env"] == KEY_ENV
    # The same words as the capture tool's own check.
    assert capture_prom.token_env_problem(KEY_ENV, env) in cap["why"]
    assert capture_prom.token_env_problem(KEY_ENV, {KEY_ENV: ""}) is not None
    assert capture_prom.token_env_problem(KEY_ENV, {KEY_ENV: FAKE_KEY}) is None
    # One check: the capture tool's is the recorder's, which the preflight
    # uses without reaching the capture tool (tests/test_runtime_boundary.py).
    from ascender.recorder import prom as recorder_prom
    assert capture_prom.token_env_problem is recorder_prom.token_env_problem


def test_with_the_key_set_capture_is_ready_and_the_key_is_never_written(tmp_path, env, tools,
                                                                         capsys):
    ws = write_ws(tmp_path / "ws")
    env = dict(env, **{KEY_ENV: FAKE_KEY})
    hits = Connects()
    res = run(ws, env, connect_=hits)
    cap = res["doc"]["abilities"]["capture"]
    assert cap["ready"] is True and cap["fix"] is None
    assert hits.calls == [("metrics.made-up.example.invalid", 443)]
    text = (ws / preflight.FILE).read_text()
    assert FAKE_KEY not in text and KEY_ENV in text
    assert json.loads(text)["schema"] == preflight.SCHEMA
    for line in preflight.lines(res):
        assert FAKE_KEY not in line


def test_the_command_never_prints_the_key(tmp_path, env, tools, monkeypatch, capsys):
    ws = write_ws(tmp_path / "ws")
    monkeypatch.setenv(KEY_ENV, FAKE_KEY)
    monkeypatch.setenv("KUBECONFIG", env["KUBECONFIG"])
    monkeypatch.setattr(preflight, "connect", Connects())
    monkeypatch.setattr(preflight, "query", FakeQuery())
    for argv in ([], ["--json"]):
        assert cli.main(["preflight", "--workspace", str(ws), "--token-env", KEY_ENV,
                         *argv]) == 0
        out = capsys.readouterr().out
        assert FAKE_KEY not in out and FAKE_USER_TOKEN not in out
    assert "capture: ready" in cli_text(ws, capsys)
    assert FAKE_KEY not in (ws / preflight.FILE).read_text()


def cli_text(ws, capsys):
    assert cli.main(["preflight", "--workspace", str(ws), "--no-probe", "--token-env",
                     KEY_ENV]) == 0
    return capsys.readouterr().out


def test_a_prometheus_on_this_machine_needs_no_key(tmp_path, env, tools):
    ws = write_ws(tmp_path / "ws", url="http://127.0.0.1:9090")
    cap = run(ws, env)["doc"]["abilities"]["capture"]
    assert cap["ready"] is True and "no metrics key is needed" in cap["why"]


def test_a_url_the_capture_tools_client_refuses_is_not_ready(tmp_path, env, tools):
    """Plain http to another host: the capture tool's client
    (recorder.prom.check_base_url) refuses it before any request, so the
    preflight says so too."""
    from ascender.recorder import prom as recorder_prom
    url = "http://metrics.made-up.example.invalid"
    with pytest.raises(recorder_prom.SafetyError):
        recorder_prom.check_base_url(url)
    ws = write_ws(tmp_path / "ws", url=url)
    hits = Connects()
    cap = run(ws, dict(env, **{KEY_ENV: FAKE_KEY}), connect_=hits)["doc"]["abilities"]["capture"]
    assert cap["ready"] is False and "would refuse" in cap["why"] and "https" in cap["why"]
    assert "Fix the Prometheus URL" in cap["fix"]
    assert hits.calls == []                                  # nothing is reached


def test_a_setting_the_capture_tools_client_refuses_is_not_ready_by_name_only(tmp_path, env,
                                                                              tools):
    """A write-capable cluster credential in the session, even empty: the
    capture tool's client refuses to run (recorder.prom.refuse_if_unsafe_env).
    The preflight names the setting, never its value."""
    ws = write_ws(tmp_path / "ws")
    secret = "made-up-write-credential-value"
    for value in ("", secret):
        res = run(ws, dict(env, **{KEY_ENV: FAKE_KEY, "KUBE_TOKEN": value}))
        cap = res["doc"]["abilities"]["capture"]
        assert cap["ready"] is False and "KUBE_TOKEN is set" in cap["why"]
        assert "Unset" in cap["fix"]
        text = (ws / preflight.FILE).read_text() + "\n".join(preflight.lines(res))
        assert secret not in text and FAKE_KEY not in text
    cap = run(ws, dict(env, **{KEY_ENV: FAKE_KEY}))["doc"]["abilities"]["capture"]
    assert cap["ready"] is True and "no setting the capture tool refuses" in cap["why"]


def test_a_host_that_does_not_answer_is_not_ready_and_no_probe_skips_it(tmp_path, env, tools):
    ws = write_ws(tmp_path / "ws")
    env = dict(env, **{KEY_ENV: FAKE_KEY})
    cap = run(ws, env, connect_=Connects(fail=True))["doc"]["abilities"]["capture"]
    assert cap["ready"] is False and "does not answer" in cap["why"]
    assert "reach Prometheus" in cap["fix"]
    hits = Connects(fail=True)
    cap = run(ws, env, connect_=hits, probe=False)["doc"]["abilities"]["capture"]
    assert cap["ready"] is True and "not checked" in cap["why"] and hits.calls == []
    assert set(cap["not_checked"]) == {"reach", "access"} and "key was not tried" in cap["why"]
    # A host that does not answer is not sent the test query.
    asked = FakeQuery()
    run(ws, env, connect_=Connects(fail=True), query_=asked)
    assert asked.calls == []


def test_no_url_is_not_ready_and_a_ca_bundle_the_capture_tool_never_uses_is_not_checked(
        tmp_path, env, tools):
    ws = write_ws(tmp_path / "a", url="")
    cap = run(ws, env)["doc"]["abilities"]["capture"]
    assert cap["ready"] is False and "names no Prometheus URL" in cap["why"]
    ws = write_ws(tmp_path / "b", ca_bundle=str(tmp_path / "no-such-ca.pem"))
    cap = run(ws, dict(env, **{KEY_ENV: FAKE_KEY}))["doc"]["abilities"]["capture"]
    assert cap["ready"] is True and "CA bundle" not in cap["why"]
    # The fix says the capture tool reads an env var, not the recording's token file.
    cap = run(ws, env)["doc"]["abilities"]["capture"]
    assert "not from the token file" in cap["fix"]


def test_the_key_name_comes_from_the_flag_else_the_default(tmp_path, env, tools):
    ws = write_ws(tmp_path / "ws")
    assert run(ws, env, token_env=None)["doc"]["token_env"] == preflight.DEFAULT_TOKEN_ENV
    assert run(ws, env, token_env="OTHER_MADE_UP_KEY")["doc"]["token_env"] == \
        "OTHER_MADE_UP_KEY"
    with pytest.raises(preflight.PreflightError):
        run(ws, env, token_env="not a name; echo")


def test_each_env_var_asked_for_is_checked_on_its_own(tmp_path, env, tools):
    ws = write_ws(tmp_path / "ws")
    hits, asked = Connects(), FakeQuery()
    doc = preflight.check(ws, environ=dict(env, **{KEY_ENV: FAKE_KEY}), token_env=None,
                          token_envs=[KEY_ENV, "bad name"], connect_=hits, query_=asked)
    assert set(doc["capture_env"]) == {preflight.DEFAULT_TOKEN_ENV, KEY_ENV}
    assert doc["abilities"]["capture"]["ready"] is False         # the default var is unset
    assert doc["capture_env"][KEY_ENV]["ready"] is True
    assert hits.calls == [("metrics.made-up.example.invalid", 443)]   # one connect per host
    # Each key is tried on its own; the unset default var is not tried.
    assert asked.calls == [("https://metrics.made-up.example.invalid", KEY_ENV)]
    (ws / preflight.FILE).write_text(json.dumps(doc))
    assert preflight.ability(ws, "capture", KEY_ENV)["ready"] is True
    assert preflight.ability(ws, "capture")["ready"] is False
    assert preflight.ability(ws, "capture", "NOT_CHECKED_VAR") is None


# --------------------------------------------------------------------------- #
# Log read and code fetch
# --------------------------------------------------------------------------- #


def test_log_read_needs_the_tool_and_a_login_to_the_named_server(tmp_path, env, tools):
    ws = write_ws(tmp_path / "ws")
    lr = run(ws, env)["doc"]["abilities"]["log-read"]
    assert lr["ready"] is True, lr
    # The kubeconfig's users part (which holds tokens) is never read out.
    assert FAKE_USER_TOKEN not in (ws / preflight.FILE).read_text()
    other = dict(env, KUBECONFIG=str(kubeconfig(tmp_path, server="https://another.example"
                                                ".invalid", name="kubeconfig-2")))
    lr = run(ws, other)["doc"]["abilities"]["log-read"]
    assert lr["ready"] is False and "points at" in lr["why"]
    tools["kubectl"] = None
    lr = run(ws, env)["doc"]["abilities"]["log-read"]
    assert lr["ready"] is False and "on PATH" in lr["why"] and lr["fix"]
    ws2 = write_ws(tmp_path / "ws2", kubernetes=False)
    lr = run(ws2, env)["doc"]["abilities"]["log-read"]
    assert lr["ready"] is False and "kubernetes" in lr["why"]


def test_code_fetch_needs_git_and_a_repo(tmp_path, env, tools):
    ws = write_ws(tmp_path / "ws")
    cf = run(ws, env)["doc"]["abilities"]["code-fetch"]
    assert cf["ready"] is True and "names 1 repo" in cf["why"]
    ws2 = write_ws(tmp_path / "ws2", repos=False)
    cf = run(ws2, env)["doc"]["abilities"]["code-fetch"]
    assert cf["ready"] is False and "no code repo" in cf["why"]
    tools["git"] = None
    cf = run(ws, env)["doc"]["abilities"]["code-fetch"]
    assert cf["ready"] is False and "code-reading method is not there: git not found" in \
        cf["why"]


# --------------------------------------------------------------------------- #
# What preflight.json holds
# --------------------------------------------------------------------------- #


def test_every_ability_is_listed_with_ready_and_why_and_what_no_tool_collects(tmp_path, env,
                                                                             tools):
    ws = write_ws(tmp_path / "ws")
    run(ws, env)
    doc = preflight.read(ws)
    assert set(doc["abilities"]) == set(preflight.ABILITIES)
    for name, ab in doc["abilities"].items():
        assert isinstance(ab["ready"], bool) and ab["why"], name
        assert ab["checks"] and all({"check", "ok", "said"} <= set(c) for c in ab["checks"])
    assert [x["what"] for x in doc["not_collectable"]] == [
        x["what"] for x in preflight.NOT_COLLECTABLE]
    assert preflight.ability(ws, "capture")["at"] == doc["at"]
    assert preflight.ability(ws, "no-such") is None


def test_each_ability_names_a_method_from_doctors_list():
    for name in preflight.ABILITIES:
        m = preflight.DOCTOR_METHOD[name]
        assert m is None or m in doctor.METHODS, name
        assert preflight.ABILITY_WORDS[name]


def test_doctors_own_rule_says_whether_its_method_is_there(tmp_path, env, tools, monkeypatch):
    ws = write_ws(tmp_path / "ws")
    cap = run(ws, dict(env, **{KEY_ENV: FAKE_KEY}))["doc"]["abilities"]["capture"]
    [m] = [c for c in cap["checks"] if c["check"] == "method"]
    assert m["ok"] and "telemetry-snapshot" in m["said"]
    real = doctor.methods
    monkeypatch.setattr(doctor, "methods", lambda *a: dict(real(*a), **{
        "telemetry-snapshot": {"available": False, "reason": "made-up reason"}}))
    cap = run(ws, dict(env, **{KEY_ENV: FAKE_KEY}))["doc"]["abilities"]["capture"]
    assert cap["ready"] is False and "made-up reason" in cap["why"]


def test_a_missing_or_broken_file_reads_as_none(tmp_path):
    assert preflight.read(tmp_path) is None
    (tmp_path / preflight.FILE).write_text("{not json")
    assert preflight.read(tmp_path) is None
    (tmp_path / preflight.FILE).write_text('{"schema": "other/1"}')
    assert preflight.read(tmp_path) is None


def test_no_cluster_yaml_says_so_and_nothing_breaks(tmp_path, env, tools):
    ws = tmp_path / "empty"
    ws.mkdir()
    doc = run(ws, env)["doc"]
    assert doc["abilities"]["capture"]["ready"] is False
    assert "no cluster.yaml" in doc["abilities"]["capture"]["why"]


# --------------------------------------------------------------------------- #
# The test query: one small read-only query sent with the key
# --------------------------------------------------------------------------- #


def query_env(env, monkeypatch, key=FAKE_KEY):
    """The key in this session's env var (the capture tool's client reads it
    from there when it sends the request) and in the env the preflight
    checks."""
    monkeypatch.setenv(KEY_ENV, key)
    return dict(env, **{KEY_ENV: key})


def everything_said(ws, res, capsys=None) -> str:
    text = (ws / preflight.FILE).read_text() + "\n".join(preflight.lines(res))
    text += json.dumps(res["doc"])
    if capsys is not None:
        captured = capsys.readouterr()
        text += captured.out + captured.err
    return text


def test_a_good_answer_to_the_test_query_is_ready(tmp_path, env, tools, monkeypatch, capsys):
    with FakeProm(200) as prom:
        ws = write_ws(tmp_path / "ws", url=prom.url)
        res = run(ws, query_env(env, monkeypatch), query_=None)
        [req] = prom.requests
    cap = res["doc"]["abilities"]["capture"]
    assert cap["ready"] is True, cap
    assert cap["not_checked"] == []
    [access] = [c for c in cap["checks"] if c["check"] == "access"]
    assert access["ok"] and f"the metrics key in {KEY_ENV}" in access["said"]
    # One instant query on the capture tool client's query path, sent with the key.
    assert req["path"] == "/api/v1/query" and req["query"] == {"query": [preflight.QUERY]}
    assert req["auth"] == f"Bearer {FAKE_KEY}"
    assert FAKE_KEY not in everything_said(ws, res, capsys)


@pytest.mark.parametrize("status", [401, 403])
def test_a_refused_key_is_not_ready_and_says_it_may_have_expired(tmp_path, env, tools,
                                                                monkeypatch, capsys, status):
    with FakeProm(status, body={"status": "error", "error": f"bad key {FAKE_KEY}"}) as prom:
        ws = write_ws(tmp_path / "ws", url=prom.url)
        res = run(ws, query_env(env, monkeypatch), query_=None)
        assert len(prom.requests) == 1
    cap = res["doc"]["abilities"]["capture"]
    assert cap["ready"] is False
    assert f"Prometheus refused the metrics key in {KEY_ENV} (HTTP {status})" in cap["why"]
    assert "expired" in cap["why"] and "no read access" in cap["why"]
    assert "fresh read-only metrics key" in cap["fix"] and "Never paste" in cap["fix"]
    # Not even an echo of the key in Prometheus's own error words is kept.
    assert FAKE_KEY not in everything_said(ws, res, capsys)


def test_another_http_error_is_not_ready_with_its_own_reason(tmp_path, env, tools,
                                                             monkeypatch, capsys):
    with FakeProm(500) as prom:
        ws = write_ws(tmp_path / "ws", url=prom.url)
        res = run(ws, query_env(env, monkeypatch), query_=None)
    cap = res["doc"]["abilities"]["capture"]
    assert cap["ready"] is False
    assert "answered a small read-only query with HTTP 500: made-up error words" in cap["why"]
    assert "refused" not in cap["why"] and "Check that Prometheus works" in cap["fix"]
    assert "Put the read-only metrics key" not in cap["fix"]      # the key was not the problem
    assert FAKE_KEY not in everything_said(ws, res, capsys)


def test_a_200_that_is_not_a_query_result_is_not_ready(tmp_path, env, tools, monkeypatch):
    with FakeProm(200, body={"made-up": "a login page, say"}) as prom:
        ws = write_ws(tmp_path / "ws", url=prom.url)
        cap = run(ws, query_env(env, monkeypatch), query_=None)["doc"]["abilities"]["capture"]
    assert cap["ready"] is False and "not with a Prometheus query result" in cap["why"]


def test_a_query_that_times_out_is_not_ready_with_its_own_reason(tmp_path, env, tools,
                                                                monkeypatch, capsys):
    monkeypatch.setattr(preflight, "QUERY_TIMEOUT_S", 0.3)
    with FakeProm(200, hang=True) as prom:
        ws = write_ws(tmp_path / "ws", url=prom.url)
        res = run(ws, query_env(env, monkeypatch), query_=None)
    cap = res["doc"]["abilities"]["capture"]
    assert cap["ready"] is False
    assert "did not answer a small read-only query within 0.3 s" in cap["why"]
    assert "Timeout" in cap["why"] and "try again" in cap["fix"]
    assert FAKE_KEY not in everything_said(ws, res, capsys)


def test_the_command_sends_one_query_and_never_shows_the_key(tmp_path, env, tools,
                                                             monkeypatch, capsys):
    monkeypatch.setenv("KUBECONFIG", env["KUBECONFIG"])
    monkeypatch.setenv(KEY_ENV, FAKE_KEY)
    with FakeProm(401) as prom:
        ws = write_ws(tmp_path / "ws", url=prom.url)
        for argv in ([], ["--json"]):
            assert cli.main(["preflight", "--workspace", str(ws), "--token-env", KEY_ENV,
                             *argv]) == 0
            out = capsys.readouterr()
            assert "refused the metrics key" in out.out
            assert FAKE_KEY not in out.out + out.err
        assert len(prom.requests) == 2
        assert FAKE_KEY not in (ws / preflight.FILE).read_text()


def test_no_probe_sends_nothing_and_says_the_key_was_not_tried(tmp_path, env, tools,
                                                               monkeypatch, capsys):
    monkeypatch.setenv("KUBECONFIG", env["KUBECONFIG"])
    monkeypatch.setenv(KEY_ENV, FAKE_KEY)
    with FakeProm(401) as prom:
        ws = write_ws(tmp_path / "ws", url=prom.url)
        out = cli_text(ws, capsys)
        assert prom.requests == []
    assert "capture: ready" in out and "the metrics key was not tried" in out
    cap = preflight.read(ws)["abilities"]["capture"]
    assert "access" in cap["not_checked"]


def test_a_missing_key_sends_no_query(tmp_path, env, tools):
    """The key's env var is unset: there is no key to try, so no query."""
    asked = FakeQuery()
    ws = write_ws(tmp_path / "ws")
    cap = run(ws, env, query_=asked)["doc"]["abilities"]["capture"]
    assert cap["ready"] is False and asked.calls == []


def test_a_prometheus_on_this_machine_is_asked_without_a_key_when_none_is_set(
        tmp_path, env, tools):
    with FakeProm(200) as prom:
        ws = write_ws(tmp_path / "ws", url=prom.url)
        cap = run(ws, env, query_=None)["doc"]["abilities"]["capture"]
        [req] = prom.requests
    assert cap["ready"] is True and req["auth"] is None
    assert "sent with no key" in cap["why"]


def test_a_prometheus_on_this_machine_that_asks_for_a_key_says_so_plainly(tmp_path, env,
                                                                          tools):
    with FakeProm(401) as prom:
        ws = write_ws(tmp_path / "ws", url=prom.url)
        cap = run(ws, env, query_=None)["doc"]["abilities"]["capture"]
    assert cap["ready"] is False
    assert "refused a small read-only query sent with no key (HTTP 401)" in cap["why"]
    assert "refused no key" not in cap["why"] and "expired" not in cap["why"]
    assert "Get a read-only metrics key" in cap["fix"] and KEY_ENV in cap["fix"]


def test_a_prometheus_on_this_machine_is_asked_once_for_all_unset_env_vars(tmp_path, env,
                                                                          tools):
    with FakeProm(200) as prom:
        ws = write_ws(tmp_path / "ws", url=prom.url)
        doc = preflight.check(ws, environ=env, token_env=KEY_ENV,
                              token_envs=["MADE_UP_KEY_A", "MADE_UP_KEY_B"])
        assert len(prom.requests) == 1
    assert all(ab["ready"] for ab in doc["capture_env"].values())


def test_a_key_only_in_the_given_env_is_said_plainly_and_not_sent(tmp_path, env, tools,
                                                                 capsys):
    """The key checks read the env they are given; the capture tool's client
    reads os.environ. A key in the first but not the second is said so,
    not as a key that is both set and unset."""
    with FakeProm(200) as prom:
        ws = write_ws(tmp_path / "ws", url=prom.url)
        res = run(ws, dict(env, **{KEY_ENV: FAKE_KEY}), query_=None)
        assert prom.requests == []
    cap = res["doc"]["abilities"]["capture"]
    assert cap["ready"] is False
    [access] = [c for c in cap["checks"] if c["check"] == "access"]
    assert "not in this process's own environment" in access["said"]
    assert f"Set {KEY_ENV} in the environment" in cap["fix"]
    assert FAKE_KEY not in everything_said(ws, res, capsys)


def test_ask_setup_works_without_seen_once_the_key_is_refused(tmp_path, monkeypatch):
    """ask-setup refuses while the preflight says ready. A key that is set
    but refused now makes the preflight say not ready, so the wait is
    recorded with no --seen, and the fake key is in none of it."""
    import guide_fakes as gf
    from ascender import inbox
    from ascender.cases import stages, store
    w = gf.Workspace(tmp_path / "ws")
    p = w.root / "cluster.yaml"
    doc = yaml.safe_load(p.read_text())
    doc["prometheus"] = {"url": "https://metrics.made-up.example.invalid"}
    p.write_text(yaml.safe_dump(doc, sort_keys=False))
    w.case("oak-1")
    monkeypatch.setattr(preflight, "connect", Connects())
    environ = {KEY_ENV: FAKE_KEY}
    monkeypatch.setattr(preflight, "query", FakeQuery("ok"))
    with pytest.raises(stages.StageError, match="ready now"):
        stages.ask_setup(w.root, "oak-1", need="capture", why="made-up why", by="t",
                         token_env=KEY_ENV, environ=environ)
    monkeypatch.setattr(preflight, "query", FakeQuery("refused", 401))
    res = stages.ask_setup(w.root, "oak-1", need="capture", why="made-up why", by="t",
                           token_env=KEY_ENV, environ=environ)
    assert res["state"] == "waiting" and "refused the metrics key" in res["found"]["why"]
    case = store.LocalWorkQueue(w.root).get("oak-1")
    assert case["wait_setup"]["need"] == "capture" and not case["wait_setup"]["seen"]
    [it] = [it for it in inbox.walk(w.root) if it["kind"] == "setup"]
    assert "refused the metrics key" in inbox.item_text(it)
    assert FAKE_KEY not in inbox.item_text(it) + (w.root / preflight.FILE).read_text()
    # Once a fresh key is answered well, the next preflight lets the finding go on.
    monkeypatch.setattr(preflight, "query", FakeQuery("ok"))
    assert preflight.run(w.root, environ=environ)["released"] == ["oak-1"]

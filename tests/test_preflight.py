"""`ascender preflight` (cheap-step rules, phase 1; ascender/preflight.py).

It finds setup problems before a study needs them: for each ability
(capture, log read, code fetch) it says ready or not, and why, and it lists
the kinds of data no tool collects. It never reads a secret: the metrics
key's env var is only checked for being set, and preflight.json names the
env var, never its value.

Made-up workspaces in a temp folder. Fake env vars only (monkeypatch), never
a real key. The Prometheus "reach" check is a fake connect: no network. The
tool lookups are faked, so the machine's own tools don't matter. Nothing
here starts a process.
"""
from __future__ import annotations

import json
from pathlib import Path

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
    hits = Connects()
    doc = preflight.check(ws, environ=dict(env, **{KEY_ENV: FAKE_KEY}), token_env=None,
                          token_envs=[KEY_ENV, "bad name"], connect_=hits)
    assert set(doc["capture_env"]) == {preflight.DEFAULT_TOKEN_ENV, KEY_ENV}
    assert doc["abilities"]["capture"]["ready"] is False         # the default var is unset
    assert doc["capture_env"][KEY_ENV]["ready"] is True
    assert hits.calls == [("metrics.made-up.example.invalid", 443)]   # one connect per host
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

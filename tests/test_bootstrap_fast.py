"""The bootstrap fast path: draft-and-approve setup
(ascender/bootstrap/fast.py; owner, 2026-12-15). Two yeses: one for every
read, listed in full, and one for every file. Everything is made up: the
cluster, its names, its replies and the token, as in
test_bootstrap_e2e.py, whose fakes this builds on. The real Prometheus and
the real kubectl are never reached.

The made-up cluster holds a prefill/decode pair (two InferencePools in one
namespace serving the same model), drafted as one pool, and a lone pool in
its own namespace. A variant fake serves only one namespace, so the lone
pool has no data in the last 24 hours and leaves the bundle.
"""
from __future__ import annotations

import json
import os
import re
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml

import made_up_cluster as mu
from ascender import cli, ledger, owner_words, pool_state, skill_links, unattended
from ascender.bootstrap import fast, status as bstatus
from ascender.bootstrap.steps import NAMES
from ascender.collect import kube
from ascender.recorder import prom, record
from detectors.core import safety, timing

from test_bootstrap_status import SKILL_NAMES, fake_repo, not_the_real_home, tree
from test_cluster_discover import FakeKubectl as DiscoverKubectl

#: Commands here run with `--pause 0` (tests/conftest.py).
pytestmark = pytest.mark.usefixtures("no_pause_floor")

CTX = "made-up/api-fast:6443/me"
SERVER = "https://api.fast.example.test:6443"
OTHER_CTX = "made-up/api-other:6443/me"
OTHER_SERVER = "https://api.other.example.test:6443"
PROM_HOST = "thanos-querier.apps.fast.example.test"
CLUSTER_ID = "api.fast.example.test"
FAKE_KUBE_TOKEN = "sha256~FastPathMadeUpKubeTokenIjKl0123"
FAKE_PROM_TOKEN = "sha256~FastPathMadeUpPromTokenMnOp4567"
OWNER = "Quinn Example"
AGENT = "Fast Helper"
NS1 = "serving"
NS2 = "solo-serving"
CODE = re.compile(r"(?:short code|bundle code)?:? ([0-9a-f]{12})")
HELD_DAYS = 10


# --------------------------------------------------------------------------- #
# The made-up cluster, as kubectl shows it
# --------------------------------------------------------------------------- #


def _ipool(ns: str, name: str, guide: str, epp_service: str) -> dict[str, Any]:
    return {"apiVersion": "inference.networking.k8s.io/v1", "kind": "InferencePool",
            "metadata": {"namespace": ns, "name": name},
            "spec": {"selector": {"matchLabels": {"llm-d.ai/inferenceServing": "true",
                                                  "llm-d.ai/guide": guide}},
                     "targetPorts": [{"number": 8000}],
                     "endpointPickerRef": {"name": epp_service, "port": {"number": 9002}}}}


def _server(name: str, guide: str, role: str, replicas: int, model: str) -> dict[str, Any]:
    labels = {"llm-d.ai/inferenceServing": "true", "llm-d.ai/guide": guide,
              "llm-d.ai/role": role}
    return {"metadata": {"name": name},
            "spec": {"replicas": replicas, "template": {
                "metadata": {"labels": labels},
                "spec": {"nodeSelector": {"nvidia.com/gpu.product": "MADE-UP GPU"},
                         "containers": [{"name": "vllm", "args": [
                             "--model", f"made-up/{model}", "--served-model-name", model,
                             "--port", "8000"]}]}}}}


def _epp(name: str, pool_name: str) -> dict[str, Any]:
    return {"metadata": {"name": name},
            "spec": {"replicas": 1, "template": {
                "metadata": {"labels": {"app": name, "app.kubernetes.io/name": name}},
                "spec": {"containers": [{"name": "epp", "args": [
                    "--pool-name", pool_name, "--v", "2"]}]}}}}


def _ns_doc(servers: list, epps: list, services: list) -> dict[str, dict[str, Any]]:
    return {"deployments.apps": {"items": servers + epps},
            "statefulsets.apps": {"items": []},
            "leaderworkersets.leaderworkerset.x-k8s.io": {"items": []},
            "services": {"items": services}}


POOLS = {"items": [_ipool(NS1, "app-prefill", "app-prefill-guide", "app-prefill-epp"),
                   _ipool(NS1, "app-decode", "app-decode-guide", "app-decode-epp"),
                   _ipool(NS2, "solo-pool", "solo-guide", "solo-epp")]}
SERVING = _ns_doc(
    [_server("app-prefill-a", "app-prefill-guide", "prefill", 2, "app-model-8b"),
     _server("app-decode-a", "app-decode-guide", "decode", 2, "app-model-8b")],
    [_epp("app-prefill-epp-v1", "app-prefill"), _epp("app-decode-epp-v1", "app-decode")],
    [{"metadata": {"name": "app-prefill-epp"},
      "spec": {"selector": {"app": "app-prefill-epp-v1"}}},
     {"metadata": {"name": "app-decode-epp"},
      "spec": {"selector": {"app": "app-decode-epp-v1"}}}])
SOLO = _ns_doc(
    [_server("solo-a", "solo-guide", "prefill", 1, "solo-model-3b"),
     _server("solo-b", "solo-guide", "decode", 1, "solo-model-3b")],
    [_epp("solo-epp-v1", "solo-pool")],
    [{"metadata": {"name": "solo-epp"}, "spec": {"selector": {"app": "solo-epp-v1"}}}])
ROUTES = {"items": [{"metadata": {"name": "thanos-querier"}, "spec": {"host": PROM_HOST}}]}

#: One pool only, for "one model found: skip the pick".
SOLO_POOLS = {"items": [_ipool(NS2, "solo-pool", "solo-guide", "solo-epp")]}

#: The real kubectl runner, kept before any test patches it.
_REAL_RUN_KUBECTL = kube.run_kubectl


class FakeKubectl(DiscoverKubectl):
    """Answers the made-up cluster, and the ingress CA ConfigMap read with a
    made-up certificate (fake_certs makes it with openssl)."""

    def __init__(self, pools=POOLS, replies=None, ca=True):
        super().__init__(replies or {NS1: SERVING, NS2: SOLO}, pools=pools, routes=ROUTES)
        self.ca = ca

    def __call__(self, argv, env, timeout):
        if "configmaps" in argv and "default-ingress-cert" in argv:
            import fake_certs
            data = {"ca-bundle.crt": fake_certs.ca_pem()} if self.ca else {}
            doc = {"kind": "ConfigMap", "metadata": {"name": "default-ingress-cert"},
                   "data": data}
            return self._ok(argv, doc)
        return super().__call__(argv, env, timeout)


# --------------------------------------------------------------------------- #
# The made-up Prometheus
# --------------------------------------------------------------------------- #


def _epoch(text: str) -> float:
    return timing.parse_moment(text).timestamp()


_RAW = re.compile(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)\{(namespace|exported_namespace)="([^"]+)"\}$')
_COUNTED = re.compile(r'\{__name__=~"\^\(([^)]*)\)\$", (\w+)="([^"]+)"\}')

#: What each namespace's raw data looks like: guides with role labels, and
#: the EPPs that report there.
_GUIDES = {NS1: ("app-prefill", "app-decode"), NS2: ("solo",)}
_EPPS = {NS1: ("app-prefill-epp-v1", "app-decode-epp-v1"), NS2: ("solo-epp-v1",)}


class FakeResponse:
    def __init__(self, body: dict[str, Any]):
        self.status_code, self._body = 200, body
        self.text = json.dumps(body)

    def json(self):
        return self._body


class FakeProm:
    """Answers the GETs the recorder sends; records each one. `held_from`:
    the oldest moment with data. `namespaces`: the namespaces with raw data
    (a pool outside them has no data in the capture). `drop_epp_ttft`: the
    router serves requests but sends no EPP TTFT histogram."""

    def __init__(self, held_from: str, namespaces=(NS1, NS2), drop_epp_ttft=False):
        self.held_from, self.namespaces = held_from, set(namespaces)
        self.drop_epp_ttft = drop_epp_ttft
        self.calls: list[dict[str, Any]] = []
        self.traffic = mu.traffic_bodies()

    def session(self) -> "FakeSession":
        return FakeSession(self)

    def _raw_series(self, name: str, label: str, ns: str) -> list[dict[str, str]]:
        if name.startswith("llm_d_epp_"):
            if name.startswith("llm_d_epp_request_ttft") and self.drop_epp_ttft:
                return []
            rows = [{"__name__": name, label: ns, "app_kubernetes_io_name": e}
                    for e in _EPPS[ns]]
            if name.endswith("_bucket"):
                rows = [dict(r, le=le) for r in rows for le in ("1", "+Inf")]
            return rows
        if name.startswith("DCGM_"):
            return [{"__name__": name, label: ns, "exported_pod": f"{g}-srv-0",
                     "modelName": "MADE-UP GPU", "gpu": "0"} for g in _GUIDES[ns]]
        return [{"__name__": name, label: ns, "pod": f"{g}-srv-0",
                 "llm_d_ai_guide": f"{g}-guide", "llm_d_ai_role": "decode"}
                for g in _GUIDES[ns]]

    def answer(self, url: str, params: dict[str, str]) -> FakeResponse:
        path = urlsplit(url).path
        if path == prom.PATH_BUILDINFO:
            return FakeResponse({"status": "success", "data": {"version": "2.99.0"}})
        q = params.get("query", "")
        held = _epoch(self.held_from)
        if path == prom.PATH_RANGE:
            start, end = _epoch(params["start"]), _epoch(params["end"])
            step = float(str(params.get("step") or "300").rstrip("s") or 300)
            raw = _RAW.match(q)
            if raw and raw.group(3) not in self.namespaces:
                rows = []
            elif raw:
                rows = [{"metric": m} for m in self._raw_series(raw.group(1), raw.group(2),
                                                                raw.group(3))]
            else:
                rows = mu.answer(q)["data"]["result"]
            points = []
            t = start
            while t <= end and len(points) < 400:
                if t >= held:                  # no data before what is held
                    points.append(t)
                t += step
            return FakeResponse({"status": "success", "data": {"resultType": "matrix", "result": [
                {"metric": r["metric"],
                 "values": [[p, str(float(i))] for i, p in enumerate(points, 1)]}
                for r in rows]}})
        at = params.get("time") or ""
        if at and at < self.held_from:
            return FakeResponse({"status": "success",
                                 "data": {"resultType": "vector", "result": []}})
        counted = _COUNTED.findall(q) if q.startswith("count by (metric)") else []
        if counted:
            body = {"status": "success", "data": {"resultType": "vector", "result": [
                {"metric": {"metric": n.replace("\\", "")}, "value": [0, "2"]}
                for names, _label, ns in counted if ns in self.namespaces
                for n in names.split("|")]}}
        elif q.startswith(record.PROBE_PREFIX):
            body = {"status": "success", "data": {"resultType": "vector", "result": [
                {"metric": {}, "value": [_epoch(at), "64"]}]}}
        elif q.startswith("group without"):            # the probe's server-label check
            body = {"status": "success", "data": {"resultType": "vector", "result": []}}
        elif q in self.traffic:
            body = json.loads(json.dumps(self.traffic[q]))
        else:
            body = mu.answer(q)
        if at:
            for r in body["data"]["result"]:
                r["value"][0] = _epoch(at)
        return FakeResponse(body)


class FakeSession:
    def __init__(self, server: FakeProm):
        self.server = server

    def get(self, url, params=None, headers=None, timeout=None, verify=None,
            allow_redirects=None):
        assert urlsplit(url).hostname == PROM_HOST
        assert headers["Authorization"] == f"Bearer {FAKE_PROM_TOKEN}"
        self.server.calls.append({"url": url, "params": dict(params or {})})
        return self.server.answer(url, dict(params or {}))

    def _forbidden(self, *a, **k):
        raise AssertionError("only GET is ever sent")

    post = put = patch = delete = request = _forbidden

    def close(self):
        pass


# --------------------------------------------------------------------------- #
# The run
# --------------------------------------------------------------------------- #


class Owner:
    """Runs `ascender` the way the skill does, and reads what it prints."""

    def __init__(self, tmp_path: Path, monkeypatch, capsys, kubectl, prom_server,
                 home: Path):
        self.tmp, self.mp, self.capsys = tmp_path, monkeypatch, capsys
        self.home = home
        self.repo = tmp_path / "repo"
        self.ws = tmp_path / "workspaces" / "fast"
        self.kubectl, self.prom = kubectl, prom_server

    def run(self, *argv: str, ws: bool = True) -> tuple[int, str]:
        args = list(argv) + (["--workspace", str(self.ws)] if ws else [])
        self.capsys.readouterr()
        rc = cli.main(args)
        return rc, self.capsys.readouterr().out

    def status(self) -> dict[str, Any]:
        rc, out = self.run("bootstrap", "status", "--json")
        doc = json.loads(out)
        assert rc == (0 if doc["done"] else 1)
        return doc

    def sent(self) -> tuple[int, int]:
        return len(self.kubectl.calls), len(self.prom.calls)

    def token_file(self) -> Path:
        return self.home / ".ascender" / f"{CLUSTER_ID}-prom-token"

    def make_token(self) -> None:
        p = self.token_file()
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(FAKE_PROM_TOKEN + "\n")
        p.chmod(0o600)


def code_in(out: str) -> str:
    found = CODE.findall(out)
    assert found, out
    return found[-1]


def files_in(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes()
            for p in sorted(folder.rglob("*")) if p.is_file()}


@pytest.fixture
def owner(tmp_path, monkeypatch, capsys):
    return _owner(tmp_path, monkeypatch, capsys)


def _owner(tmp_path, monkeypatch, capsys, kubectl=None, prom=None, pools=POOLS,
           fresh=False):
    home = not_the_real_home(tmp_path / ("home2" if fresh else "home"))
    home.mkdir()
    (home / ".claude").mkdir()                 # Claude Code is in use here
    kubeconfig = home / ".kube" / "config"
    kubeconfig.parent.mkdir()
    kubeconfig.write_text(json.dumps({
        "current-context": CTX,
        "contexts": [{"name": CTX, "context": {"cluster": "c1", "user": "u1"}},
                     {"name": OTHER_CTX, "context": {"cluster": "c2", "user": "u1"}}],
        "clusters": [{"name": "c1", "cluster": {"server": SERVER}},
                     {"name": "c2", "cluster": {"server": OTHER_SERVER}}],
        "users": [{"name": "u1", "user": {"token": FAKE_KUBE_TOKEN}}]}))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KUBECONFIG", str(kubeconfig))
    for name in ("ASCENDER_WORKSPACE", unattended.ENV, "INVESTIGATION_UNATTENDED",
                 *safety.WRITE_CREDENTIAL_ENV_NAMES):
        monkeypatch.delenv(name, raising=False)
    repo = fake_repo(tmp_path)
    monkeypatch.setattr(bstatus, "REPO", repo)
    monkeypatch.setattr(skill_links, "REPO", repo)

    kubectl = kubectl or FakeKubectl(pools)
    real_run = _REAL_RUN_KUBECTL        # the unpatched one: a second owner in one
                                        # test must not wrap the first's patch

    def run_kubectl(argv, settings, *, runner=None, timeout=kube.CALL_TIMEOUT_S, environ=None):
        return real_run(argv, settings, runner=kubectl, timeout=timeout, environ=environ)

    monkeypatch.setattr(kube, "run_kubectl", run_kubectl)

    if prom is None:
        now = datetime.now(timezone.utc)
        held = (now.date() - timedelta(days=HELD_DAYS)).isoformat() + "T00:00:00Z"
        prom = FakeProm(held)
    import requests
    monkeypatch.setattr(requests, "Session", prom.session)
    return Owner(tmp_path, monkeypatch, capsys, kubectl, prom, home)


def _yes1(o: Owner) -> str:
    """Yes 1, after the refusals that must read and write nothing."""
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code")
    assert rc == 0 and o.sent() == (0, 0), out
    code = code_in(out)
    assert CLUSTER_ID in out and str(o.token_file()) in out and str(o.ws) in out
    for r in ("every InferencePool, in every namespace", "one Prometheus probe",
              "today's data so far"):
        assert r in out
    before = files_in(o.ws) if o.ws.exists() else {}
    home_before = tree(o.home)
    wrong = "0" * 12 if code != "0" * 12 else "1" * 12
    for digest, quote, who in ((code, " ", OWNER), (wrong, f"yes, {wrong}", OWNER),
                               (code, f"yes, {code}", "agent")):
        rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code",
                        "--digest", digest, "--who", who, "--quote", quote)
        assert rc == 1 and out.startswith("STOPPED"), out
        assert files_in(o.ws) == before and tree(o.home) == home_before
    with o.mp.context() as m:
        m.setenv(unattended.ENV, "1")
        rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code")
        assert rc == 2 and out.startswith("REFUSED:"), out
    # No code in the owner's words (issue #418): --digest names the reads.
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code", "--digest", code,
                    "--who", OWNER, "--quote", "Yes, read it all")
    assert rc == 0, out
    assert owner_words.WARNING in out
    assert FAKE_KUBE_TOKEN not in out and FAKE_PROM_TOKEN not in out
    assert o.ws.is_dir() and (fast.stage(o.ws) / "cluster-discover" / "found.json").is_file()
    [ev] = [e for e in ledger.read(ledger.workspace_events(o.ws))
            if e["kind"] == fast.READS]
    assert ev["who"] == OWNER and ev["detail"]["short_code"] == code
    assert ev["detail"]["reply_has_code"] is False
    assert ev["detail"]["cluster_id"] == CLUSTER_ID
    # The find: one InferencePool get everywhere, one routes read.
    assert len(o.kubectl.calls) == 2
    assert "app-prefill" in out and "solo-pool" in out
    return code


def _draft(o: Owner, *extra: str, by: str = AGENT) -> dict[str, Any]:
    """A draft run: every pool, unless the test passes its own picks."""
    extra = extra if any(x in ("--all", "--pick") for x in extra) else ("--all", *extra)
    rc, out = o.run("bootstrap", "fast", "draft", "--by", by, "--pause", "0", *extra)
    assert rc == 0, out
    return json.loads(json.dumps({"code": code_in(out), "out": out}))


# --------------------------------------------------------------------------- #
# Yes 1
# --------------------------------------------------------------------------- #


def test_the_preview_sends_nothing_and_lists_every_read(owner):
    o = owner
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code")
    assert rc == 0 and o.sent() == (0, 0), out
    # The preview reads the kubeconfig's contexts and clusters only: the
    # tokens it holds never reach the output.
    assert FAKE_KUBE_TOKEN not in out and FAKE_PROM_TOKEN not in out
    assert f"short code: " in out
    code = code_in(out)
    assert f"--digest {code}" in out
    # The workspace folder is not made, nothing is written anywhere.
    assert not o.ws.exists()
    # The cluster id comes from the server's host name; the token file and
    # the workspace folder from it.
    assert CLUSTER_ID in out
    assert str(o.home / ".ascender" / f"{CLUSTER_ID}-prom-token") in out
    # With no --workspace, the folder it would make is the default one.
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code", ws=False)
    assert rc == 0 and "ascender-workspaces" in out and "(the default" in out


def _token_help_in(o: Owner, out: str) -> None:
    """How to make the token, with the real paths filled in (issue #137)."""
    from ascender.recorder.daily import TOKEN_SCRIPT
    tf = o.token_file()
    assert f"oc login {SERVER}" in out
    assert f"{TOKEN_SCRIPT} --token-file {tf} --server {SERVER}" in out
    assert "cluster-monitoring-view" in out and f"chmod 600 {tf}" in out
    assert "from your own terminal" in out


def test_the_preview_says_how_to_make_a_missing_token(owner):
    o = owner
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code")
    assert rc == 0 and o.sent() == (0, 0), out
    assert f"The token file is not ready: the token file {o.token_file()} is not there yet" \
        in out
    _token_help_in(o, out)
    # The folder is not there either: it says how to make it, privately.
    assert f"mkdir -p {o.token_file().parent} && chmod 700 {o.token_file().parent}" in out
    assert not o.token_file().parent.exists()           # the preview makes nothing
    # A token readable by others: it names the fix.
    o.make_token()
    o.token_file().chmod(0o644)
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code")
    assert rc == 0 and f"others can read the token file {o.token_file()}" in out, out
    assert "mkdir -p" not in out
    # A ready token: one short line, and the file is never opened.
    o.token_file().chmod(0o600)
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code")
    assert rc == 0 and "(there, and only you can read it)" in out, out
    assert "not ready" not in out and "refresh-prom-token" not in out
    assert FAKE_PROM_TOKEN not in out


def test_the_yes_says_the_draft_needs_the_token(owner):
    o = owner
    code = code_in(o.run("bootstrap", "fast", "start", "--host", "claude-code")[1])
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code", "--digest", code,
                    "--who", OWNER, "--quote", f"yes: {code}")
    assert rc == 0, out
    assert "The draft reads Prometheus, so it needs the token file first." in out
    _token_help_in(o, out)


def test_the_draft_stops_on_a_token_others_can_read(owner):
    """The draft's gate is the preview's check: not only a missing file."""
    o = owner
    _yes1(o)
    o.make_token()
    o.token_file().chmod(0o644)
    rc, out = o.run("bootstrap", "fast", "draft", "--by", AGENT, "--pause", "0", "--all")
    assert rc == 1 and out.startswith("STOPPED:"), out
    assert f"others can read the token file {o.token_file()}" in out
    _token_help_in(o, out)
    assert o.sent()[1] == 0                   # Prometheus was never asked
    assert not fast.bundle_path(o.ws).exists()
    o.token_file().write_text("")             # an empty one stops too
    o.token_file().chmod(0o600)
    rc, out = o.run("bootstrap", "fast", "draft", "--by", AGENT, "--pause", "0", "--all")
    assert rc == 1 and f"the token file {o.token_file()} is empty" in out, out


def test_yes1_records_the_event_makes_the_folder_and_finds_the_pools(owner):
    o = owner
    code = _yes1(o)
    assert (o.ws / "events.jsonl").is_file()
    st = fast.stage(o.ws)
    found = json.loads((st / "cluster-discover" / "found.json").read_text())
    assert [f"{p['namespace']}/{p['name']}" for p in found["pools"]] == [
        f"{NS1}/app-decode", f"{NS1}/app-prefill", f"{NS2}/solo-pool"]
    assert found["prometheus_url"] == f"https://{PROM_HOST}"


class LoggedOutOnce(FakeKubectl):
    """The first InferencePool find answers as an expired login does."""

    def __init__(self):
        super().__init__()
        self.logged_out = True

    def __call__(self, argv, env, timeout):
        if self.logged_out and argv[3] == "get":
            self.logged_out = False
            self.calls.append(list(argv))
            return kube.Result(tuple(argv), 1, "", "error: You must be logged in to the "
                               "server (Unauthorized)", None)
        return super().__call__(argv, env, timeout)


def test_yes1_with_a_failed_find_stops_cleanly_and_runs_again_on_the_same_yes(
        tmp_path, monkeypatch, capsys):
    o = _owner(tmp_path, monkeypatch, capsys, kubectl=LoggedOutOnce())
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code")
    code = code_in(out)
    argv = ("bootstrap", "fast", "start", "--host", "claude-code", "--digest", code,
            "--who", OWNER, "--quote", f"Yes, read it all: {code}")
    rc, out = o.run(*argv)
    assert rc == 1 and out.startswith("STOPPED:"), out
    assert "Traceback" not in out and "the read yes is recorded" in out.lower(), out
    assert "run the same `ascender bootstrap fast start` command again" in out
    [ev] = [e for e in ledger.read(ledger.workspace_events(o.ws)) if e["kind"] == fast.READS]
    # The owner logs in again; the same command runs the find under the
    # same yes, with no second event (the yes keeps its first time limit).
    rc, out = o.run(*argv)
    assert rc == 0, out
    assert [e["event_id"] for e in ledger.read(ledger.workspace_events(o.ws))
            if e["kind"] == fast.READS] == [ev["event_id"]]
    assert (fast.stage(o.ws) / "cluster-discover" / "found.json").is_file()


def test_yes1_refuses_a_workspace_that_already_has_cluster_yaml(owner):
    o = owner
    _yes1(o)
    (o.ws / "cluster.yaml").write_text("cluster_id: x\n")
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code")
    assert rc == 0, out                      # the preview still shows the reads
    code = code_in(out)
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code", "--digest", code,
                    "--who", OWNER, "--quote", f"yes {code}")
    assert rc == 1 and "already has a cluster.yaml" in out


# --------------------------------------------------------------------------- #
# The read scope
# --------------------------------------------------------------------------- #


def _stage_with_cluster(o: Owner) -> Path:
    """A stage with a drafted cluster.yaml (at the draft path and at the
    stage's root, where the probe and the capture read it)."""
    st = fast.stage(o.ws)
    text = (f"cluster_id: {CLUSTER_ID}\nprometheus:\n  url: https://{PROM_HOST}\n"
            f"  token_file: {o.token_file()}\nkubernetes:\n  context: {CTX}\n"
            f"  server: {SERVER}\npools:\n  - id: app\n    namespace: {NS1}\n")
    (st / "cluster-discover" / "draft").mkdir(parents=True, exist_ok=True)
    (st / "cluster-discover" / "draft" / "cluster.yaml").write_text(text)
    (st / "cluster.yaml").write_text(text)
    return st


def test_a_read_outside_the_scope_is_refused(owner):
    o = owner
    _yes1(o)
    st = _stage_with_cluster(o)
    fast.gate_read(st, "a test read", namespaces=[NS1])          # in scope: passes
    with pytest.raises(fast.FastError, match="namespace"):
        fast.gate_read(st, "a test read", namespaces=["other-ns"])
    with pytest.raises(fast.FastError, match="covers"):
        fast.gate_read(st, "a test read", host="other-prom.example.test")


def test_an_expired_yes_is_refused(owner, tmp_path):
    o = owner
    _yes1(o)
    st = _stage_with_cluster(o)
    _expire(o)                                 # a yes that ran out
    with pytest.raises(fast.FastError, match="ran out"):
        fast.gate_read(st, "a test read", namespaces=[NS1])
    # And through the commands the owner would run, each says STOPPED
    # rather than a traceback.
    rc, out = o.run("record", "so-far", "--workspace", str(st), ws=False)
    assert rc == 0, out                       # the preview reads nothing
    rc, out = o.run("record", "probe", "--workspace", str(st), "--confirm", "--pause", "0",
                    ws=False)
    assert rc == 2 and "ran out" in out, out
    rc, out = o.run("cluster", "discover", "find", "--workspace", str(st), "--confirm",
                    ws=False)
    assert rc == 1 and out.startswith("STOPPED:") and "ran out" in out, out
    assert o.prom.calls == [] or all(
        c["url"].split("/")[-1] == "buildinfo" for c in o.prom.calls)


def test_no_gate_without_a_fast_path(owner):
    o = owner
    st = _stage_with_cluster(o)
    fast.gate_read(st, "a test read", namespaces=["anywhere"])   # no fast yes: no gate
    fast.gate_read(o.ws, "a test read", host="anywhere.example.test")


def test_the_gate_comes_off_once_the_bundle_is_approved(owner):
    o = owner
    _yes1(o)
    st = _stage_with_cluster(o)
    evs = ledger.read(ledger.workspace_events(o.ws))
    reads = [e for e in evs if e["kind"] == fast.READS][-1]
    ap = ledger.make(fast.APPROVED, who=OWNER, source="chat", cluster_id=CLUSTER_ID,
                     pool_id=ledger.CLUSTER, detail={"code": "0" * 12, "parts": []})
    ledger.append(ledger.workspace_events(o.ws), [ap])
    fast.gate_read(st, "a test read", namespaces=["anywhere"])   # approved: no gate
    fast.gate_read(st, "a test read", covered_by=reads, namespaces=[NS1])  # still covered


def test_the_gate_comes_off_once_the_workspace_has_a_cluster_yaml(owner):
    # An owner who gives yes 1 and then abandons the fast path for the
    # interview must not be locked out of the reads their own yeses cover.
    o = owner
    _yes1(o)
    st = _stage_with_cluster(o)
    with pytest.raises(fast.FastError, match="ran out"):
        _expire(o)                        # an abandoned yes, past its 24 hours
        fast.gate_read(st, "a test read", namespaces=[NS1])
    (o.ws / "cluster.yaml").write_text(          # the interview path wrote one
        f"cluster_id: {CLUSTER_ID}\nprometheus:\n  url: https://{PROM_HOST}\n"
        f"  token_file: {o.token_file()}\npools:\n  - id: app\n    namespace: {NS1}\n")
    fast.gate_read(st, "a test read", namespaces=["anywhere"])   # no gate any more


def _expire(o: Owner) -> None:
    """Rewrite the fast-reads event with a time 25 hours past."""
    evs = ledger.read(ledger.workspace_events(o.ws))
    at = (datetime.now(timezone.utc) - timedelta(hours=fast.HOURS + 1)) \
        .strftime("%Y-%m-%dT%H:%M:%SZ")
    p = ledger.workspace_events(o.ws)
    p.unlink()
    for e in evs:
        if e["kind"] == fast.READS:
            e["at"] = at
        ledger.append(p, [e])


def test_a_read_of_another_cluster_is_refused_cleanly(owner):
    o = owner
    _yes1(o)
    st = fast.stage(o.ws)
    sent = o.sent()
    # Another context (another cluster's server) under the same yes: the
    # gate refuses, and the command says STOPPED rather than a traceback.
    rc, out = o.run("cluster", "discover", "find", "--workspace", str(st), "--confirm",
                    "--context", "made-up/api-other:6443/me", ws=False)
    assert rc == 1 and out.startswith("STOPPED:") and "covers" in out, out
    rc, out = o.run("cluster", "discover", "find", "--workspace", str(st), "--confirm",
                    ws=False)
    assert rc == 0, out                       # the yes's own context still reads
    # A found.json from another cluster cannot feed a draft either.
    found = json.loads((st / "cluster-discover" / "found.json").read_text())
    found["server"] = "https://api.other.example.test:6443"
    (st / "cluster-discover" / "found.json").write_text(json.dumps(found))
    o.make_token()
    rc, out = o.run("bootstrap", "fast", "draft", "--by", AGENT, "--pause", "0", "--all")
    assert rc == 1 and "found.json names Kubernetes at" in out, out


# --------------------------------------------------------------------------- #
# The draft
# --------------------------------------------------------------------------- #


def test_several_pools_need_a_pick_and_one_pool_does_not(owner):
    o = owner
    _yes1(o)
    o.make_token()
    rc, out = o.run("bootstrap", "fast", "draft", "--by", AGENT, "--pause", "0")
    assert rc == 1 and "name which pools to watch" in out, out
    # One pool only: no pick to ask for.
    o2 = _owner(o.tmp, o.mp, o.capsys, fresh=True,
                kubectl=FakeKubectl(pools=SOLO_POOLS, replies={NS2: SOLO}),
                prom=FakeProm((datetime.now(timezone.utc) - timedelta(days=HELD_DAYS))
                              .strftime("%Y-%m-%dT00:00:00Z"), namespaces=(NS2,)))
    rc, out = o2.run("bootstrap", "fast", "start", "--host", "claude-code")
    code = code_in(out)
    rc, out = o2.run("bootstrap", "fast", "start", "--host", "claude-code", "--digest", code,
                     "--who", OWNER, "--quote", f"yes, read it: {code}")
    assert rc == 0, out
    o2.make_token()
    rc, out = o2.run("bootstrap", "fast", "draft", "--by", AGENT, "--pause", "0")
    assert rc == 0, out
    cluster = yaml.safe_load((fast.stage(o2.ws) / "cluster.yaml").read_text())
    assert [p["id"] for p in cluster["pools"]] == ["solo"]


def test_a_draft_with_every_part_and_the_bundle(owner):
    o = owner
    _yes1(o)
    rc, out = o.run("bootstrap", "fast", "draft", "--by", AGENT, "--pause", "0", "--all")
    assert rc == 1 and "the Prometheus token file" in out and "is not there yet" in out
    _token_help_in(o, out)                    # the command, ready to copy (#137)
    assert str(fast.stage(o.ws)) not in out   # no stage folder: the flags are enough
    o.make_token()
    got = _draft(o, "--all")
    code = got["code"]
    st = fast.stage(o.ws)

    # The prefill/decode pair is one pool; the lone pool is its own.
    cluster = yaml.safe_load((st / "cluster.yaml").read_text())
    assert [p["id"] for p in cluster["pools"]] == ["app", "solo"]
    app = next(p for p in cluster["pools"] if p["id"] == "app")
    assert app["inference_pool"] == ["app-decode", "app-prefill"]
    assert app["expected_pods"] == {"decode": 2, "prefill": 2}
    assert app["model"] == "app-model-8b"
    assert "one pool" in got["out"] and "split" in got["out"]

    # The bundle: every part, with its own sha256, and one code over it all.
    bundle = json.loads((o.ws / "bootstrap" / "fast" / "bundle.json").read_text())
    assert bundle["code"] == code
    assert [p["name"] for p in bundle["parts"]] == [
        "guard", "skills", "cluster.yaml", "files", "fit:app", "fit:solo",
        "baselines", "goals", "cost:app", "cost:solo"]

    # The stage is a small workspace of its own: the probe, the capture and
    # the three files' draft are all in it, and the real workspace holds no
    # cluster.yaml.
    assert (st / "snapshots" / "_probe").is_dir()
    assert (st / "so-far" / "ws" / "snapshots").is_dir()
    assert (st / "bootstrap" / "files-draft" / "recording.yaml").is_file()
    assert not (o.ws / "cluster.yaml").exists()

    # The fit is on today's data so far; the goals are the starters.
    day = datetime.now(timezone.utc).date().isoformat()
    for pid in ("app", "solo"):
        assert (st / "rules" / "drafts" / f"onboard-{pid}-{day}-so-far" /
                "fitted.yaml").is_file()
        assert (st / "rules" / "drafts" / f"onboard-{pid}-{day}-so-far" /
                "cost-model.yaml").is_file()
    goals = yaml.safe_load((st / "objective.yaml").read_text())
    assert goals["source"] == "fast path" and goals["status"] == "draft"
    assert sorted(goals["pools"]) == ["app", "solo"]
    mine = goals["pools"]["app"]["goals"]
    assert [g["id"] for g in mine] == ["ttft-p95", "tpot-p95", "errors"]
    assert [g["target"] for g in mine] == ["< 2 s", "< 50 ms", "< 0.5 %"]
    assert goals["pools"]["app"]["changes_allowed"] == ["config", "code"]
    # The capture shows the router sends the EPP TTFT, so the EPP goal stays.
    assert mine[0]["metric"].startswith("llm_d_epp_request_ttft_seconds")
    # A goal the pool misses today is flagged in the summary, not moved.
    assert re.search(r"pool app: on today's data so far, errors is [0-9.]+%[^,]*, "
                     r"so this goal would be missed", got["out"]), got["out"]
    assert mine[2]["target"] == "< 0.5 %"
    # Waste is on for every pool, at the lowest priority, and the summary
    # says so, so the owner can drop it (#491).
    for pid in ("app", "solo"):
        assert goals["pools"][pid]["waste"] == {"state": "on", "servers": "may-change",
                                                "keep_spare": 0}
    assert "waste" not in [g["id"] for g in mine]
    assert "Waste is a goal for app, solo: the lowest priority" in got["out"], got["out"]

    # The summary says what was left at a default.
    for words in ("no clones in repos.yaml", "cost values empty", "The guard",
                  "The skill links", "four new checks", "open findings from day one",
                  "The tier and busy-period checks only watch for now",
                  "shape.yaml with the cautious default bands"):
        assert words in got["out"], words

    # Status, before yes 2: the fast path is in progress, with its code.
    doc = o.status()
    assert doc["fast_path"] == {"state": "drafting", "code": code, "at": bundle["at"]}


def test_a_pool_with_no_data_leaves_the_bundle(owner):
    o = _owner(owner.tmp, owner.mp, owner.capsys, fresh=True,
               prom=FakeProm((datetime.now(timezone.utc) - timedelta(days=HELD_DAYS))
                             .strftime("%Y-%m-%dT00:00:00Z"), namespaces=(NS1,)))
    _yes1(o)
    o.make_token()
    got = _draft(o)
    bundle = json.loads((o.ws / "bootstrap" / "fast" / "bundle.json").read_text())
    assert [p["name"] for p in bundle["parts"]] == [
        "guard", "skills", "cluster.yaml", "files", "fit:app", "baselines", "goals",
        "cost:app"]
    assert bundle["no_data"] == ["solo"]
    assert "no data in the last 24 hours" in got["out"]
    assert "solo" in got["out"]
    # A rule-off for that pool is kept, and the owner is told it is not applied.
    off = _draft(o, "--rule-off", "solo:some-rule")
    assert "its rule-offs (solo:some-rule) are not applied" in off["out"], off["out"]
    assert "solo:some-rule" in (fast.stage(o.ws) / "answers.yaml").read_text()


def test_the_vllm_ttft_goal_when_the_router_sends_no_epp_ttft(owner):
    o = _owner(owner.tmp, owner.mp, owner.capsys, fresh=True,
               prom=FakeProm((datetime.now(timezone.utc) - timedelta(days=HELD_DAYS))
                             .strftime("%Y-%m-%dT00:00:00Z"), drop_epp_ttft=True))
    _yes1(o)
    o.make_token()
    got = _draft(o)
    goals = yaml.safe_load((fast.stage(o.ws) / "objective.yaml").read_text())
    assert goals["pools"]["app"]["goals"][0]["metric"] == \
        "vllm:time_to_first_token_seconds (role decode) p95"
    assert "vLLM's own histogram" in got["out"]


def test_a_new_cluster_starts_at_the_first_finished_day(owner):
    now = datetime.now(timezone.utc)
    o = _owner(owner.tmp, owner.mp, owner.capsys, fresh=True,
               prom=FakeProm((now - timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")))
    _yes1(o)
    o.make_token()
    got = _draft(o)
    rec = yaml.safe_load((fast.stage(o.ws) / "bootstrap" / "files-draft" /
                          "recording.yaml").read_text())
    today = now.date().isoformat()
    assert str(rec["start"]) == today       # the first finished day is today
    assert "first finished day" in got["out"]
    # The fit still ran, on the so-far capture.
    assert (fast.stage(o.ws) / "rules" / "drafts" /
            f"onboard-app-{today}-so-far" / "fitted.yaml").is_file()


# --------------------------------------------------------------------------- #
# Tweaks: the owner changes things in plain words, the agent redrafts
# --------------------------------------------------------------------------- #


def test_tweaks_redraft_and_change_the_code(owner):
    o = owner
    _yes1(o)
    o.make_token()
    first = _draft(o)
    sent = o.sent()
    # A redraft with no change reuses the probe and the capture: only the
    # kubectl reads, the offline drafts and the two TTFT questions happen
    # again (one per namespace).
    again = _draft(o)
    assert again["code"] == first["code"]
    assert o.sent()[0] > sent[0] and o.sent()[1] == sent[1] + 2

    # Turn a rule off: it must be one the fit has, and it changes the code.
    day = datetime.now(timezone.utc).date().isoformat()
    fitted = yaml.safe_load((fast.stage(o.ws) / "rules" / "drafts" /
                             f"onboard-app-{day}-so-far" / "fitted.yaml").read_text())
    rid = sorted(fitted["pools"]["app"]["rules"])[0]
    rc, out = o.run("bootstrap", "fast", "draft", "--by", AGENT, "--pause", "0", "--all",
                    "--rule-off", "app:no-such-rule")
    assert rc == 1 and "no rule no-such-rule" in out, out
    # A pool the draft does not have stops too, and is not saved.
    rc, out = o.run("bootstrap", "fast", "draft", "--by", AGENT, "--pause", "0", "--all",
                    "--rule-off", f"nosuchpool:{rid}")
    assert rc == 1 and "the draft has no pool nosuchpool; pools: " in out, out
    assert "nosuchpool" not in (fast.stage(o.ws) / "answers.yaml").read_text()
    # A padded pool part still matches its pool.
    _draft(o, "--rule-off", f" app :{rid}")
    fitted = yaml.safe_load((fast.stage(o.ws) / "rules" / "drafts" /
                             f"onboard-app-{day}-so-far" / "fitted.yaml").read_text())
    assert fitted["pools"]["app"]["rules"][rid]["state"] == "off"
    off = _draft(o, "--rule-off", f"app:{rid}")
    fitted = yaml.safe_load((fast.stage(o.ws) / "rules" / "drafts" /
                             f"onboard-app-{day}-so-far" / "fitted.yaml").read_text())
    assert fitted["pools"]["app"]["rules"][rid]["state"] == "off"
    assert "Turned off by the owner at setup" in \
        fitted["pools"]["app"]["rules"][rid]["why"]
    assert off["code"] != first["code"]

    # A cost value, then a drop: each changes the code again.
    priced = _draft(o, "--set", "cost.usd_per_gpu_hour=2.5", "--pool", "app")
    assert priced["code"] != off["code"]
    from ascender.bootstrap import cost as bcost
    p = bcost.plan(fast.stage(o.ws), "app", ["cost.usd_per_gpu_hour=2.5"])
    assert p["state"] == "todo" and "usd_per_gpu_hour" not in [
        ".".join(x for x in e if x) for e in p["empty"]]
    assert yaml.safe_load(p["text"])["cost"]["usd_per_gpu_hour"] == 2.5
    assert "cost values empty for" in priced["out"]   # the other owner values

    dropped = _draft(o, "--drop", "solo")
    assert dropped["code"] != priced["code"]
    cluster = yaml.safe_load((fast.stage(o.ws) / "cluster.yaml").read_text())
    assert [p["id"] for p in cluster["pools"]] == ["app"]
    goals = yaml.safe_load((fast.stage(o.ws) / "objective.yaml").read_text())
    assert sorted(goals["pools"]) == ["app"]

    # Split the pair: the saved rule-offs name pool app, which the split
    # renames, so the draft stops until they are fixed by hand.
    rc, out = o.run("bootstrap", "fast", "draft", "--by", AGENT, "--pause", "0", "--all",
                    "--split", "app")
    assert rc == 1 and "rule_offs entry ' app :" in out and "Fix it by hand" in out \
        and "pools: app-decode, app-prefill" in out, out
    answers = fast.stage(o.ws) / "answers.yaml"
    doc = yaml.safe_load(answers.read_text())
    doc["rule_offs"] = [f"app-decode:{rid}"]
    answers.write_text(yaml.safe_dump(doc))
    # Split the pair: two pools, a new code.
    split = _draft(o, "--split", "app")
    assert split["code"] != dropped["code"]
    cluster = yaml.safe_load((fast.stage(o.ws) / "cluster.yaml").read_text())
    assert [p["id"] for p in cluster["pools"]] == ["app-decode", "app-prefill"]
    goals = yaml.safe_load((fast.stage(o.ws) / "objective.yaml").read_text())
    assert sorted(goals["pools"]) == ["app-decode", "app-prefill"]


def _cluster_pools(o: Owner) -> dict[str, dict[str, Any]]:
    cluster = yaml.safe_load((fast.stage(o.ws) / "cluster.yaml").read_text())
    return {p["id"]: p for p in cluster["pools"]}


def test_a_pool_picked_alone_beside_an_unpicked_one_gets_a_server_label(owner):
    # app-prefill shares the namespace but is not picked (#352): its servers
    # are there too, so app-decode must still be told apart.
    o = owner
    _yes1(o)
    o.make_token()
    _draft(o, "--pick", f"{NS1}/app-decode")
    pools = _cluster_pools(o)
    assert list(pools) == ["app-decode"]
    assert pools["app-decode"]["server_label"] == {"name": "llm_d_ai_guide",
                                                   "value": "app-decode-guide"}


def test_a_pool_beside_a_dropped_one_gets_a_server_label(owner):
    o = owner
    _yes1(o)
    o.make_token()
    _draft(o, "--split", "app", "--drop", "app-prefill")
    pools = _cluster_pools(o)
    assert sorted(pools) == ["app-decode", "solo"]
    assert pools["app-decode"]["server_label"] == {"name": "llm_d_ai_guide",
                                                   "value": "app-decode-guide"}
    # solo is alone in its namespace.
    assert "server_label" not in pools["solo"]


def test_a_joined_pair_alone_in_its_namespace_gets_no_server_label(owner):
    o = owner
    _yes1(o)
    o.make_token()
    _draft(o, "--pick", f"{NS1}/app-decode", "--pick", f"{NS1}/app-prefill")
    pools = _cluster_pools(o)
    assert list(pools) == ["app"]
    assert pools["app"]["inference_pool"] == ["app-decode", "app-prefill"]
    assert "server_label" not in pools["app"]


def test_the_answers_file_holds_goal_overrides(owner):
    o = owner
    _yes1(o)
    o.make_token()
    _draft(o)
    # The agent edits the stage's answers file (the one file it writes by hand).
    answers = fast.stage(o.ws) / "answers.yaml"
    doc = yaml.safe_load(answers.read_text())
    doc["goals"] = {"app": {"targets": {"ttft-p95": "< 3 s"}, "drop": ["errors"]}}
    answers.write_text(yaml.safe_dump(doc))
    got = _draft(o)
    goals = yaml.safe_load((fast.stage(o.ws) / "objective.yaml").read_text())
    mine = {g["id"]: g for g in goals["pools"]["app"]["goals"]}
    assert mine["ttft-p95"]["target"] == "< 3 s"
    assert "errors" not in mine
    assert "starting points, not targets from your data" in got["out"]


def test_dropping_waste_leaves_the_pool_with_no_waste_key(owner):
    o = owner
    _yes1(o)
    o.make_token()
    first = _draft(o)
    answers = fast.stage(o.ws) / "answers.yaml"
    doc = yaml.safe_load(answers.read_text())
    doc["goals"] = {"app": {"drop": ["waste"]}}
    answers.write_text(yaml.safe_dump(doc))
    got = _draft(o)
    goals = yaml.safe_load((fast.stage(o.ws) / "objective.yaml").read_text())
    # Nobody turned waste off by name, so the key is left out, not "off".
    assert "waste" not in goals["pools"]["app"]
    assert [g["id"] for g in goals["pools"]["app"]["goals"]] == ["ttft-p95", "tpot-p95",
                                                                 "errors"]
    assert goals["pools"]["solo"]["waste"]["state"] == "on"
    assert "pool app: waste is left out, as you said" in got["out"], got["out"]
    assert "Waste is a goal for solo:" in got["out"]
    assert got["code"] != first["code"]


# --------------------------------------------------------------------------- #
# Yes 2
# --------------------------------------------------------------------------- #


def _approve_argv(o: Owner, code: str) -> list[str]:
    return ["bootstrap", "fast", "approve", "--digest", code, "--who", OWNER,
            "--quote", f"Yes, write it all: {code}"]


def test_yes2_refusals_write_nothing(owner):
    o = owner
    _yes1(o)
    o.make_token()
    got = _draft(o)
    code = got["code"]
    argv = ["bootstrap", "fast", "approve"]
    before = files_in(o.ws)
    home_before = tree(o.home)
    wrong = "0" * 12 if code != "0" * 12 else "1" * 12
    for digest, quote in ((code, " "), (wrong, f"yes, {wrong}")):
        rc, out = o.run(*argv, "--digest", digest, "--who", OWNER, "--quote", quote)
        assert rc == 1 and out.startswith("STOPPED"), out
        assert files_in(o.ws) == before and tree(o.home) == home_before
    rc, out = o.run(*argv, "--digest", code, "--who", "agent", "--quote", f"yes {code}")
    assert rc == 1 and "not a person" in out and files_in(o.ws) == before, out
    with o.mp.context() as m:
        m.setenv(unattended.ENV, "1")
        rc, out = o.run(*argv, "--digest", code, "--who", OWNER, "--quote", f"yes {code}")
        assert rc == 2 and out.startswith("REFUSED:"), out
    assert files_in(o.ws) == before and tree(o.home) == home_before
    # A changed part refuses too: the goals draft is edited behind the bundle's back.
    goals_path = fast.stage(o.ws) / "objective.yaml"
    goals_text = goals_path.read_bytes()
    goals_path.write_text("# changed\nstatus: draft\nsource: fast path\npools: {}\n")
    rc, out = o.run(*_approve_argv(o, code))
    assert rc == 1 and "changed since the owner's yes" in out, out
    goals_path.write_bytes(goals_text)


def test_yes2_writes_every_file_with_the_right_events_and_runs_the_rules(owner):
    o = owner
    _yes1(o)
    o.make_token()
    got = _draft(o)
    code = got["code"]
    rc, out = o.run(*_approve_argv(o, code), "--pause", "0")
    assert rc == 0, out
    assert owner_words.WARNING in out
    [ap] = [e for e in ledger.read(ledger.workspace_events(o.ws)) if e["kind"] == fast.APPROVED]
    assert ap["detail"]["reply_has_code"] is True
    # Every file, through today's writers.
    assert (o.ws / "cluster.yaml").is_file()
    for n in ("recording.yaml", "repos.yaml", "collect.yaml"):
        assert (o.ws / n).is_file()
    # Four new checks are on (tiers and busy only watch) and shape.yaml has the
    # default bands (issue #192).
    from ascender import shape, signals
    assert signals.load_turned_on(o.ws) == {"slo", "shape", "stalls", "routers"}
    assert shape.load_config(o.ws)[0][shape.DEFAULTS_KEY]["bands"] == shape.DEFAULT_BANDS
    drafted = yaml.safe_load((fast.stage(o.ws) / "bootstrap" / "files-draft" /
                              "recording.yaml").read_text())
    assert yaml.safe_load((o.ws / "recording.yaml").read_text())["start"] == drafted["start"]
    assert yaml.safe_load((o.ws / "repos.yaml").read_text())["repos"] == []
    assert (o.ws / "rules" / "fitted.yaml").is_file()
    assert (o.ws / "objective.yaml").is_file() and \
        yaml.safe_load((o.ws / "objective.yaml").read_text())["status"] == "confirmed"
    # Waste is a goal of each pool once confirmed, after every service goal.
    from ascender.cases import store
    ranked = store.goal_priorities(o.ws)
    assert sorted(ranked) == ["app", "solo"]
    for pid, ranks in ranked.items():
        assert max(ranks, key=ranks.get) == "waste", (pid, ranks)
    for pid in ("app", "solo"):
        assert (o.ws / "baselines" / pid / "rule-pack.yaml").is_file()
        assert (o.ws / "cost-models" / f"{pid}.yaml").is_file()
        assert pool_state.pool_state(o.ws, pid).watched
    # The guard and the skill links are written.
    assert (o.ws / ".claude" / "settings.json").is_file()
    for folder in (".agents", ".claude"):
        for n in SKILL_NAMES:
            assert os.readlink(o.home / folder / "skills" / n) == str(o.repo / "skills" / n)

    # The events: today's writers, each with the fast path's code, and the
    # two fast events.
    evs = ledger.read(ledger.workspace_events(o.ws))
    kinds = [e["kind"] for e in evs]
    for kind in ("fast-reads", "bootstrap-guard-written", "skills-linked",
                 "cluster-yaml-created", "bootstrap-files-written", "fitted-adopted",
                 "bootstrap-baselines-written", "objective-confirmed",
                 "bootstrap-cost-written", "fast-approved"):
        assert kind in kinds, (kind, kinds)
    assert "so-far-captured" not in kinds         # the capture is its own command (#424)
    for e in evs:
        if e["kind"] in ("bootstrap-guard-written", "skills-linked", "cluster-yaml-created",
                         "bootstrap-files-written", "fitted-adopted",
                         "bootstrap-baselines-written", "objective-confirmed",
                         "bootstrap-cost-written"):
            assert e["detail"].get("source") == f"fast path {code}", e["kind"]
    [ap] = [e for e in evs if e["kind"] == "fast-approved"]
    assert ap["who"] == OWNER and ap["detail"]["code"] == code
    # The standing rule is a separate yes (owner, 2026-12-17): yes 2 says
    # where it stands and how to turn it on, and turns nothing on.
    assert not [e for e in evs if e["kind"].startswith("standing-rule")]
    assert "the standing rule: the standing rule is off" in out, out
    assert "`ascender standing-rule set on --workspace" in out
    assert "--without cluster-change" in out
    assert "phase F of docs/starter/setup.html (the schedule) is yours" in out

    # The second capture runs on the real workspace, and the rules run on it.
    assert "`ascender bootstrap fast capture --workspace" in out, out
    rc, out = o.run("bootstrap", "fast", "capture", "--pause", "0")
    assert rc == 0, out
    assert "the rules ran on it" in out or "rules could not be run" in out, out
    assert "so-far-captured" in [e["kind"] for e in ledger.read(ledger.workspace_events(o.ws))]
    assert (o.ws / "so-far" / "ws" / "snapshots").is_dir()
    for pid in ("app", "solo"):
        assert (o.ws / "so-far" / "ws" / "snapshots" / datetime.now(timezone.utc).date()
                .isoformat() / "verdict" / pid / "rule_pack").is_dir()

    # Status after: setup counts as done, snapshot and pools left to the
    # first daily run.
    doc = o.status()
    assert doc["done"] is True and doc["next"] is None
    assert doc["fast_path"]["state"] == "approved"
    for name in ("probe", "snapshot", "pools"):
        row = doc["steps"][NAMES.index(name)]
        assert row["state"] == bstatus.DONE
        assert "left to the first daily run" in row["why"]
    rc, _ = o.run("bootstrap", "status", "--json")
    assert rc == 0


def test_a_relative_workspace_goes_through_both_yeses(owner):
    """Issue #163: a relative --workspace stopped the draft at the fit part,
    as the fit folder comes back absolute and a relative path cannot hold it."""
    o = owner
    o.ws.parent.mkdir(parents=True)
    o.mp.chdir(o.ws.parent)
    rel = ("--workspace", o.ws.name)
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code", *rel, ws=False)
    assert rc == 0, out
    code = code_in(out)
    assert f"--workspace {o.ws}" in out          # the next command names it in full
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code", "--digest", code,
                    "--who", OWNER, "--quote", f"Yes, read it all: {code}", *rel, ws=False)
    assert rc == 0, out
    o.make_token()
    rc, out = o.run("bootstrap", "fast", "draft", "--by", AGENT, "--pause", "0", "--all",
                    *rel, ws=False)
    assert rc == 0, out
    code = code_in(out)
    assert f"--workspace {o.ws} " in out
    bundle = json.loads((o.ws / fast.ROOT / fast.BUNDLE).read_text())
    fits = [x for x in bundle["parts"] if x["kind"] == "adopt"]
    assert fits and all(not Path(x["draft"]).is_absolute() for x in fits)
    rc, out = o.run(*_approve_argv(o, code), "--pause", "0", *rel, ws=False)
    assert rc == 0, out
    assert (o.ws / "cluster.yaml").is_file()


def test_yes2_resumes_after_a_part_fails_without_rewriting(owner):
    o = owner
    _yes1(o)
    o.make_token()
    got = _draft(o)
    code = got["code"]
    # The baselines part fails part way: the guard, the links, cluster.yaml
    # and the files are written, the rest is not.
    from ascender.bootstrap import baselines as bbaselines
    real = bbaselines.write

    def boom(*a, **k):
        raise bbaselines.BaselinesError("made up failure")

    o.mp.setattr(bbaselines, "write", boom)
    rc, out = o.run(*_approve_argv(o, code), "--pause", "0")
    assert rc == 1 and "the baselines part failed" in out, out
    # What comes before the failing part is written and stays; the rest is not.
    assert (o.ws / "cluster.yaml").is_file()
    assert (o.ws / "rules" / "fitted.yaml").is_file()
    assert not (o.ws / "baselines").exists()
    assert not (o.ws / "objective.yaml").exists()
    assert not (o.ws / "cost-models").exists()
    o.mp.setattr(bbaselines, "write", real)
    created = [e for e in ledger.read(ledger.workspace_events(o.ws))
               if e["kind"] == "cluster-yaml-created"]
    assert len(created) == 1
    # The same code resumes and finishes.
    rc, out = o.run(*_approve_argv(o, code), "--pause", "0")
    assert rc == 0, out
    for pid in ("app", "solo"):
        assert pool_state.pool_state(o.ws, pid).watched
    # Nothing was rewritten: one cluster-yaml-created event, still.
    created = [e for e in ledger.read(ledger.workspace_events(o.ws))
               if e["kind"] == "cluster-yaml-created"]
    assert len(created) == 1
    [ap] = [e for e in ledger.read(ledger.workspace_events(o.ws))
            if e["kind"] == "fast-approved"]


def test_a_written_codex_guard_part_is_done_on_resume(tmp_path, monkeypatch):
    """Codex can't hold some rules, so once Ascender's are written the guard
    check says "owner", not "done". A resume must take the part as written,
    not as changed since the owner's yes."""
    from ascender.bootstrap import guard
    for name in unattended.NAMES:
        monkeypatch.delenv(name, raising=False)
    ws = tmp_path / "ws"
    ws.mkdir()
    plan = guard.plan(ws, "codex")
    part = {"name": "guard", "kind": "guard", "host": "codex", "sha256": plan["sha256"]}
    bundle = {"code": plan["sha256"][:12], "parts": [part]}
    assert fast._part_state(ws, bundle, part, {}) == "todo"
    guard.write(ws, "codex", bundle=bundle, who="Avery", quote="fast path x", environ={})
    assert guard.check(ws, "codex")["state"] == "owner"
    assert fast._part_state(ws, bundle, part, {}) == "done"


def test_yes2_resumes_when_a_part_stops_mid_way(owner):
    """The baselines write makes one file per pool; a failure on the second
    file leaves the first written. The same code must resume and finish,
    not refuse its own progress as a change."""
    o = owner
    _yes1(o)
    o.make_token()
    got = _draft(o)
    code = got["code"]
    from ascender.bootstrap import files as bfiles
    real_create = bfiles._create
    made = []

    def flaky_create(path, data):
        if "baselines" in str(path) and path.suffix == ".yaml":
            made.append(path.name)
            if len(made) == 2:
                raise OSError("made up failure on the second file")
        return real_create(path, data)

    o.mp.setattr(bfiles, "_create", flaky_create)
    rc, out = o.run(*_approve_argv(o, code), "--pause", "0")
    assert rc == 1 and "the baselines part failed" in out, out
    o.mp.setattr(bfiles, "_create", real_create)
    rc, out = o.run(*_approve_argv(o, code), "--pause", "0")
    assert rc == 0, out
    for pid in ("app", "solo"):
        assert pool_state.pool_state(o.ws, pid).watched


def test_a_same_day_split_still_fits_both_pools(owner):
    o = owner
    _yes1(o)
    o.make_token()
    first = _draft(o)
    sent = o.sent()
    split = _draft(o, "--split", "app")
    assert split["code"] != first["code"]
    bundle = json.loads((o.ws / "bootstrap" / "fast" / "bundle.json").read_text())
    # The capture is reused (no new read): only the kubectl reads and the
    # two TTFT questions happen again.
    assert o.sent()[1] == sent[1] + 2
    names = [p["name"] for p in bundle["parts"]]
    assert "fit:app-decode" in names and "fit:app-prefill" in names
    assert bundle["no_data"] == []


def test_answers_of_the_wrong_shape_stop_cleanly(owner):
    o = owner
    _yes1(o)
    o.make_token()
    code = _draft(o)["code"]
    answers = fast.stage(o.ws) / "answers.yaml"
    for text, where in (("goals:\n  app: just drop the errors goal\n", "goals must"),
                        ("goals:\n  app:\n    targets: [1, 2]\n", "goals.app.targets"),
                        ("goals:\n  app:\n    add: [5]\n", "goals.app.add"),
                        ("goals:\n  app:\n    drop: {a: 1}\n", "goals.app.drop"),
                        ("goals:\n  app:\n    priorities: 3\n", "goals.app.priorities"),
                        ("cost_sets: [1, 2]\n", "cost_sets must"),
                        ("cost_sets:\n  app: 7\n", "cost_sets must"),
                        ("rule_offs: [[1]]\n", "rule_offs must"),
                        ("rule_offs: [foo]\n", "rule_offs entry 'foo' must be POOL:RULE"),
                        ("rule_offs: ['app:']\n", "rule_offs entry 'app:' must be POOL:RULE"),
                        ("picks: one/pool\n", "picks must")):
        answers.write_text(text)
        rc, out = o.run("bootstrap", "fast", "draft", "--by", AGENT, "--pause", "0", "--all")
        assert rc == 1 and out.startswith("STOPPED:") and "fix it by hand" in out, out
        assert where in out, out
    # the same word given on the command line stops before it is saved
    answers.write_text("{}\n")
    rc, out = o.run("bootstrap", "fast", "draft", "--by", AGENT, "--pause", "0", "--all",
                    "--rule-off", "foo")
    assert rc == 1 and out.startswith("STOPPED:") and "--rule-off foo: must be POOL:RULE" in out, out
    assert "foo" not in answers.read_text()
    answers.write_text("picks: one/pool\n")
    # yes 2 reads the same file: it stops the same way, and writes nothing
    rc, out = o.run(*_approve_argv(o, code), "--pause", "0")
    assert rc == 1 and out.startswith("STOPPED:") and "cost_sets must" not in out \
        and "picks must" in out, out
    assert not (o.ws / "cluster.yaml").exists()


def test_leave_goals_keeps_the_interview_for_it(owner):
    o = owner
    _yes1(o)
    o.make_token()
    got = _draft(o, "--leave", "goals")
    bundle = json.loads((o.ws / "bootstrap" / "fast" / "bundle.json").read_text())
    assert "goals" not in [p["name"] for p in bundle["parts"]]
    assert bundle["left"] == ["goals"]
    assert "left to the interview" in got["out"]
    rc, out = o.run(*_approve_argv(o, got["code"]), "--pause", "0")
    assert rc == 0, out
    assert not (o.ws / "objective.yaml").exists()
    doc = o.status()
    assert doc["done"] is False
    row = doc["steps"][NAMES.index("goals")]
    assert row["state"] in (bstatus.NEXT, bstatus.WAITING, bstatus.READY)
    # The interview path then asks about the goals as today.
    assert "objective" in row["how"]


# --------------------------------------------------------------------------- #
# The deployments find: no InferencePool read
# --------------------------------------------------------------------------- #


class NoInferencePools(FakeKubectl):
    """An account with no InferencePool read at all: every inferencepools
    read is Forbidden. The deployments find must not send one. Its
    OpenShift projects (the namespaces it can reach) are the two serving
    namespaces and one more."""

    def __call__(self, argv, env, timeout):
        if argv[3] == "get" and argv[4] in kube.NAMESPACE_LIST_TYPES:
            self.calls.append(list(argv))
            return self._ok(argv, {"items": [{"metadata": {"name": n}}
                                             for n in (NS1, "other-team", NS2)]})
        if "inferencepools" in argv:
            self.calls.append(list(argv))
            return kube.Result(tuple(argv), 1, "", "Error from server (Forbidden): "
                               "inferencepools.inference.networking.k8s.io is forbidden",
                               None)
        return super().__call__(argv, env, timeout)


def _yes1_deployments(o: Owner, *nss: str) -> str:
    """Yes 1 through the deployments find, after the preview checks."""
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code",
                    "--from-deployments", *(x for ns in nss for x in ("--namespace", ns)))
    assert rc == 0 and o.sent() == (0, 0), out
    # The preview says what the deployments find reads, and not what it does
    # not: no InferencePool read, only the four types per named namespace.
    assert "no InferencePool is read" in out and "Namespaces it will look in" in out
    assert "every InferencePool, in every namespace" not in out
    # The command to run on the yes keeps the find's flags, so its code matches.
    assert "--from-deployments " + "".join(f"--namespace {ns} " for ns in nss) + "--digest" in out
    for r in ("deployments, statefulsets, leaderworkersets and services", "routes in "
              "openshift-monitoring", "one Prometheus probe", "today's data so far"):
        assert r in out, r
    code = code_in(out)
    # The plain mode's code is a different scope.
    rc, plain = o.run("bootstrap", "fast", "start", "--host", "claude-code")
    assert code_in(plain) != code
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code", "--from-deployments",
                    *(x for ns in nss for x in ("--namespace", ns)), "--digest", code,
                    "--who", OWNER, "--quote", f"Yes, read it all: {code}")
    assert rc == 0, out
    assert (fast.stage(o.ws) / "cluster-discover" / "found.json").is_file()
    found = json.loads((fast.stage(o.ws) / "cluster-discover" / "found.json").read_text())
    assert found["pools_from"] == "deployments"
    assert sorted(f"{p['namespace']}/{p['name']}" for p in found["pools"]) == [
        f"{NS1}/app-decode", f"{NS1}/app-prefill", f"{NS2}/solo-pool"]
    # The same wiring the InferencePool read would have given: the guide
    # label as the selector, the EPP service in front of each pool.
    by_name = {p["name"]: p for p in found["pools"]}
    assert by_name["app-prefill"]["selector"] == {"llm-d.ai/guide": "app-prefill-guide"}
    assert by_name["app-decode"]["selector"] == {"llm-d.ai/guide": "app-decode-guide"}
    assert by_name["solo-pool"]["selector"] == {"llm-d.ai/guide": "solo-guide"}
    for pn, svc in (("app-prefill", "app-prefill-epp"), ("app-decode", "app-decode-epp"),
                    ("solo-pool", "solo-epp")):
        assert by_name[pn]["epp_service"] == svc
    # No InferencePool was read.
    assert not any("inferencepools" in " ".join(c) for c in o.kubectl.calls)
    # The words say where the pools came from.
    assert "pools from the EPP deployments' --pool-name arguments" in out
    [ev] = [e for e in ledger.read(ledger.workspace_events(o.ws)) if e["kind"] == fast.READS]
    assert ev["detail"]["pools_from"] == "deployments"
    assert ev["detail"]["namespaces"] == list(nss)
    return code


def test_the_deployments_find_when_no_inferencepool_read(owner):
    o = _owner(owner.tmp, owner.mp, owner.capsys, fresh=True, kubectl=NoInferencePools())
    _yes1_deployments(o, NS1, NS2)
    # The plain mode with no namespace: the find across every namespace is
    # Forbidden, so it lists the namespaces the account can reach and stops.
    # Running the same command again would fail the same way, so it says to
    # name the namespaces instead.
    rc, plain = o.run("bootstrap", "fast", "start", "--host", "claude-code")
    assert "only if the InferencePool read answers Forbidden: the list of the namespaces " \
           "your account can reach" in plain
    code = code_in(plain)
    sent = len(o.kubectl.calls)
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code", "--digest", code,
                    "--who", OWNER, "--quote", f"Yes, read it all: {code}")
    assert rc == 1 and out.startswith("STOPPED:") and "Forbidden" in out, out
    assert "the same `ascender bootstrap fast start` command again" not in out
    assert "the read yes is recorded" in out
    assert f"The namespaces it can reach: other-team, {NS1}, {NS2}." in out
    assert "--namespace NS" in out and "covers the find from the EPP deployments" in out
    # The InferencePool read, then the project list; no deployments anywhere.
    new = o.kubectl.calls[sent:]
    assert [c[4] for c in new] == ["inferencepools", "projects.project.openshift.io"]
    [ev] = [e for e in ledger.read(ledger.workspace_events(o.ws))
            if e["kind"] == fast.READS and e["detail"]["short_code"] == code]
    assert ev["detail"]["fallback"] == "list-namespaces"


def test_the_deployments_find_flows_to_yes2(owner):
    o = _owner(owner.tmp, owner.mp, owner.capsys, fresh=True, kubectl=NoInferencePools())
    _yes1_deployments(o, NS1, NS2)
    o.make_token()
    got = _draft(o)
    rc, out = o.run(*_approve_argv(o, got["code"]), "--pause", "0")
    assert rc == 0, out
    # The same files as the InferencePool find: cluster.yaml, the fit, the
    # baselines, the goals, the cost models, every pool watched.
    assert (o.ws / "cluster.yaml").is_file()
    doc = yaml.safe_load((o.ws / "cluster.yaml").read_text())
    assert sorted(p["id"] for p in doc["pools"]) == ["app", "solo"]
    for pid in ("app", "solo"):
        assert pool_state.pool_state(o.ws, pid).watched
        assert (o.ws / "baselines" / pid / "rule-pack.yaml").is_file()
        assert (o.ws / "cost-models" / f"{pid}.yaml").is_file()
    assert o.status()["done"] is True
    # Still no InferencePool read, from yes 1 to the end.
    assert not any("inferencepools" in " ".join(c) for c in o.kubectl.calls)


def test_the_deployments_find_needs_a_namespace(owner):
    o = owner
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code",
                    "--from-deployments")
    assert rc == 1 and out.startswith("STOPPED:") and "--namespace" in out, out
    assert not o.ws.exists()


def test_a_find_the_yes_did_not_name_is_refused(owner):
    # Yes 1 names which find, and where. A find by hand under it must be
    # that find, in those namespaces.
    o = _owner(owner.tmp, owner.mp, owner.capsys, fresh=True, kubectl=NoInferencePools())
    _yes1_deployments(o, NS1, NS2)
    st = fast.stage(o.ws)
    sent = o.sent()
    rc, out = o.run("cluster", "discover", "find", "--workspace", str(st), "--confirm",
                    ws=False)
    assert rc == 1 and out.startswith("STOPPED:"), out
    assert "covers the find from the EPP deployments only" in out
    rc, out = o.run("cluster", "discover", "find", "--workspace", str(st), "--confirm",
                    "--from-deployments", "--namespace", "other-ns", ws=False)
    assert rc == 1 and out.startswith("STOPPED:") and "other-ns" in out, out
    assert o.sent() == sent                    # neither sent a read
    rc, out = o.run("cluster", "discover", "find", "--workspace", str(st), "--confirm",
                    "--from-deployments", "--namespace", NS1, ws=False)
    assert rc == 0, out                        # inside the yes: reads


def test_the_inferencepool_find_in_named_namespaces(owner):
    o = owner
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code", "--namespace", NS2)
    assert rc == 0 and o.sent() == (0, 0), out
    assert f"the InferencePools in {NS2} only" in out
    assert "InferencePools are listed only there" in out
    assert "every InferencePool, in every namespace" not in out
    assert "no InferencePool is read" not in out
    assert f"--namespace {NS2} --digest" in out
    code = code_in(out)
    rc, plain = o.run("bootstrap", "fast", "start", "--host", "claude-code")
    assert code_in(plain) != code
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code", "--namespace", NS2,
                    "--digest", code, "--who", OWNER, "--quote", f"Yes, read it all: {code}")
    assert rc == 0, out
    found = json.loads((fast.stage(o.ws) / "cluster-discover" / "found.json").read_text())
    assert found["pools_from"] == "inferencepools"
    assert {p["namespace"] for p in found["pools"]} == {NS2}
    # One InferencePool read, in the named namespace; none across them all.
    reads = [c for c in o.kubectl.calls if "inferencepools" in c]
    assert reads and all(c[4] == NS2 for c in reads)
    [ev] = [e for e in ledger.read(ledger.workspace_events(o.ws)) if e["kind"] == fast.READS]
    assert ev["detail"]["namespaces"] == [NS2]
    assert ev["detail"]["pools_from"] == "inferencepools"
    # The find across every namespace is not covered by this yes.
    st = fast.stage(o.ws)
    rc, out = o.run("cluster", "discover", "find", "--workspace", str(st), "--confirm",
                    ws=False)
    assert rc == 1 and "would read every namespace" in out, out


# --------------------------------------------------------------------------- #
# The fallback: the InferencePool read answers Forbidden
# --------------------------------------------------------------------------- #


def test_a_yes_with_namespaces_covers_the_fallback(owner):
    o = _owner(owner.tmp, owner.mp, owner.capsys, fresh=True, kubectl=NoInferencePools())
    nss = ("--namespace", NS1, "--namespace", NS2)
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code", *nss)
    assert rc == 0 and o.sent() == (0, 0), out
    # The preview lists the fallback with the InferencePool read.
    assert ("only if the InferencePool read answers Forbidden: the deployments, statefulsets, "
            "leaderworkersets and services in those namespaces") in out
    assert "no InferencePool is read" not in out
    code = code_in(out)
    rc, out = o.run("bootstrap", "fast", "start", "--host", "claude-code", *nss,
                    "--digest", code, "--who", OWNER, "--quote", f"Yes, read it all: {code}")
    assert rc == 0, out
    assert (f"Your account may not list InferencePools, so Ascender found the pools from the "
            f"EPP deployments in {NS1}, {NS2} instead.") in out
    found = json.loads((fast.stage(o.ws) / "cluster-discover" / "found.json").read_text())
    assert found["pools_from"] == "deployments"
    assert found["fell_back"]["forbidden_in"] == [NS1, NS2]
    assert sorted(p["name"] for p in found["pools"]) == ["app-decode", "app-prefill",
                                                         "solo-pool"]
    [ev] = [e for e in ledger.read(ledger.workspace_events(o.ws)) if e["kind"] == fast.READS]
    assert ev["detail"]["fallback"] == "deployments"
    assert ev["detail"]["pools_from"] == "inferencepools"
    # The fallback cannot be run by hand under this yes: only the find
    # itself runs it, right after a Forbidden answer.
    st = fast.stage(o.ws)
    sent = o.sent()
    rc, out = o.run("cluster", "discover", "find", "--workspace", str(st), "--confirm",
                    "--from-deployments", "--namespace", NS1, ws=False)
    assert rc == 1 and "covers the InferencePool find only" in out, out
    assert o.sent() == sent
    # And it flows to yes 2 like any other find.
    o.make_token()
    got = _draft(o)
    rc, out = o.run(*_approve_argv(o, got["code"]), "--pause", "0")
    assert rc == 0, out
    doc = yaml.safe_load((o.ws / "cluster.yaml").read_text())
    assert sorted(p["id"] for p in doc["pools"]) == ["app", "solo"]
    assert o.status()["done"] is True


def _old_yes(namespaces: list[str]) -> dict[str, Any]:
    """A read yes recorded before the fallback existed: it names none."""
    return {"kind": fast.READS, "at": ledger.now_text(),
            "detail": {"server": SERVER, "pools_from": "inferencepools",
                       "namespaces": namespaces}}


@pytest.mark.parametrize("nss", [[NS1], []])
def test_an_old_yes_does_not_cover_the_fallback(owner, nss):
    from ascender.bootstrap import fastscope
    o = _owner(owner.tmp, owner.mp, owner.capsys, fresh=True, kubectl=NoInferencePools())
    st = fast.stage(o.ws)
    st.mkdir(parents=True)
    o.mp.setattr(fastscope, "reads_event", lambda ws: _old_yes(nss))
    rc, out = o.run("cluster", "discover", "find", "--workspace", str(st), "--confirm",
                    *(x for ns in nss for x in ("--namespace", ns)), ws=False)
    assert rc == 1 and out.startswith("STOPPED:"), out
    assert "covers the InferencePool find only, not" in out and "reads again" in out
    # The InferencePool read was sent, and nothing after it.
    assert [c for c in o.kubectl.calls if "inferencepools" not in c] == []
    assert len(o.kubectl.calls) == 1


def test_the_fallback_gate_needs_the_forbidden_answer_and_the_named_fallback():
    from ascender.bootstrap import fastscope
    ev = {"at": ledger.now_text(),
          "detail": {"pools_from": "inferencepools", "namespaces": [NS1],
                     "fallback": "deployments"}}
    fastscope.gate_read(Path("/nowhere"), "x", covered_by=ev, find="deployments",
                        find_namespaces=[NS1], find_fallback=True)
    with pytest.raises(fast.FastError, match="covers the InferencePool find only"):
        fastscope.gate_read(Path("/nowhere"), "x", covered_by=ev, find="deployments",
                            find_namespaces=[NS1])
    with pytest.raises(fast.FastError, match="does not cover"):
        fastscope.gate_read(Path("/nowhere"), "x", covered_by=ev, find="deployments",
                            find_namespaces=[NS1, "other-team"], find_fallback=True)
    with pytest.raises(fast.FastError, match="not the list of the namespaces"):
        fastscope.gate_read(Path("/nowhere"), "x", covered_by=ev, find="list-namespaces",
                            find_fallback=True)
    ev["detail"].update(namespaces=[], fallback="list-namespaces")
    fastscope.gate_read(Path("/nowhere"), "x", covered_by=ev, find="list-namespaces",
                        find_fallback=True)

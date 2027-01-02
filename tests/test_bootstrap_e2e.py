"""First-time setup, end to end: from an empty folder to "step E done".

One test drives the commands the `ascender-bootstrap` skill names
(skills/ascender-bootstrap/SKILL.md), in its order, through `ascender.cli.main`:
the skills links, the guard, `cluster discover`, the logins, the probe, the three files, the
first snapshot, the pool check, each pool's fit, the baselines files, the
goals and each pool's cost model. After each step it runs `ascender
bootstrap status --json` and checks that it names the right next step, so a
new session would pick up from there. At the end every pool is watched
(ascender/pool_state.py): its detectors run.

On the way it checks the setup's safety promises:

- Nothing is sent without --confirm: the fake Prometheus and the fake
  kubectl record every call, and each preview adds none.
- Nothing the owner owns is written without the short code: each write is
  tried once with no code in the owner's words, once with a wrong code and
  once with "agent" as the owner's name, and nothing is written.
- With ASCENDER_UNATTENDED set, each write command refuses and writes
  nothing.

Everything is made up: the cluster, its names, its replies and the token.
The clone is a made-up Ascender clone with a few made-up skills, and HOME
is a temp folder, checked not to be the real one: the skills are linked
there, never into the real ~/.agents or ~/.claude.
The real Prometheus and the real kubectl are never reached: `requests.Session`
is a fake that answers GETs only, and kubectl is started only through
`kube.run_kubectl`, kept with its own checks, whose runner is a fake. The
detectors run for real, from the saved replies, as the snapshot runs them.
"""
from __future__ import annotations

import json
import os
import re
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
import yaml

import made_up_cluster as mu
from ascender import cli, pool_state, skill_links, unattended
from ascender.bootstrap import status as bstatus
from ascender.bootstrap.steps import NAMES
from ascender.collect import kube
from ascender.recorder import lists, prom, record
from detectors.core import facts, safety, timing

from test_bootstrap_status import SKILL_NAMES, fake_repo, not_the_real_home, tree
from test_cluster_discover import FakeKubectl as DiscoverKubectl

#: Commands here run with `--pause 0` (tests/conftest.py).
pytestmark = pytest.mark.usefixtures("no_pause_floor")

CTX = "made-up/api-demo:6443/me"
SERVER = "https://api.demo.example.test:6443"
PROM_HOST = "thanos-querier.apps.demo.example.test"
FAKE_KUBE_TOKEN = "sha256~BootstrapE2eMadeUpKubeTokenAbCd0123"
FAKE_PROM_TOKEN = "sha256~BootstrapE2eMadeUpPromTokenEfGh4567"
OWNER = "Pat Example"
AGENT = "Setup Helper"
NS = "shared-serving"
CODE = re.compile(r"short code:? ([0-9a-f]{12})")

#: How far back the made-up Prometheus holds data, in days: less than the
#: files draft's default of 14, so the draft starts later.
HELD_DAYS = 10


# --------------------------------------------------------------------------- #
# The made-up cluster, as kubectl shows it
# --------------------------------------------------------------------------- #


def _ipool(name: str, guide: str, epp_service: str) -> dict[str, Any]:
    return {"apiVersion": "inference.networking.k8s.io/v1", "kind": "InferencePool",
            "metadata": {"namespace": NS, "name": name},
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


def _epp(name: str, pool_name: str, replicas: int = 1) -> dict[str, Any]:
    return {"metadata": {"name": name},
            "spec": {"replicas": replicas, "template": {
                "metadata": {"labels": {"app": name, "app.kubernetes.io/name": name}},
                "spec": {"containers": [{"name": "epp", "args": [
                    "--pool-name", pool_name, "--v", "2"]}]}}}}


POOLS = {"items": [_ipool("alpha-pool", "alpha-guide", "alpha-epp"),
                   _ipool("beta-pool", "beta-guide", "beta-epp"),
                   {**_ipool("gamma-pool", "gamma-guide", "gamma-epp"),
                    "metadata": {"namespace": "gamma-serving", "name": "gamma-pool"}}]}
SHARED = {
    "deployments.apps": {"items": [
        _server("alpha-prefill", "alpha-guide", "prefill", 2, "alpha-model-7b"),
        _server("alpha-decode", "alpha-guide", "decode", 2, "alpha-model-7b"),
        _server("beta-prefill", "beta-guide", "prefill", 2, "beta-model-70b"),
        _server("beta-decode", "beta-guide", "decode", 1, "beta-model-70b"),
        _epp("alpha-epp-v2", "alpha-pool"),
        _epp("alpha-epp-v1", "alpha-pool", replicas=0),
        _epp("beta-epp-v5", "beta-pool"),
    ]},
    "statefulsets.apps": {"items": []},
    "services": {"items": [
        {"metadata": {"name": "alpha-epp"}, "spec": {"selector": {"app": "alpha-epp-v2"}}},
        {"metadata": {"name": "beta-epp"}, "spec": {"selector": {"app": "beta-epp-v5"}}}]},
}
ROUTES = {"items": [{"metadata": {"name": "thanos-querier"}, "spec": {"host": PROM_HOST}}]}


class FakeKubectl(DiscoverKubectl):
    """The `cluster discover` tests' fake, answering from the made-up
    cluster here, plus what the snapshot reads: log tails, and an empty list
    for any other type in the pools' namespace. It records every argv;
    anything it does not know is an error reply."""

    def __init__(self):
        super().__init__({NS: SHARED}, pools=POOLS, routes=ROUTES)

    def __call__(self, argv, env, timeout):
        assert set(env) <= set(kube.ENV_PASSED) and FAKE_PROM_TOKEN not in json.dumps(env)
        if argv[3] != "get" and argv[5] == "logs":
            self.calls.append(list(argv))
            return kube.Result(tuple(argv), 0, "2026-01-01T00:00:00Z INFO started\n", "", None,
                               0.01)
        if argv[3] != "get" and argv[4] == NS and argv[6] not in SHARED:
            self.calls.append(list(argv))
            return self._ok(argv, {"kind": "List", "items": []})
        return super().__call__(argv, env, timeout)


# --------------------------------------------------------------------------- #
# The made-up Prometheus
# --------------------------------------------------------------------------- #


class FakeResponse:
    def __init__(self, body: dict[str, Any]):
        self.status_code = 200
        self._body = body
        self.text = json.dumps(body)

    def json(self):
        return self._body


def _epoch(text: str) -> float:
    return timing.parse_moment(text).timestamp()


#: The raw data's question: one metric's series in one namespace.
_RAW = re.compile(r'^([a-zA-Z_:][a-zA-Z0-9_:]*)\{(namespace|exported_namespace)="([^"]+)"\}$')
#: One part of the series count: the names asked, the scoping label, the namespace.
_COUNTED = re.compile(r'\{__name__=~"\^\(([^)]*)\)\$", (\w+)="([^"]+)"\}')


def _raw_series(name: str, label: str) -> list[dict[str, str]]:
    """The made-up series one metric has in the shared namespace: one per
    pool's server (vLLM, told apart by the server label), per active EPP,
    or per GPU."""
    if name.startswith("llm_d_epp_"):
        return [{"__name__": name, label: NS, "app_kubernetes_io_name": epp}
                for epp in ("alpha-epp-v2", "beta-epp-v5")]
    if name.startswith("DCGM_"):
        return [{"__name__": name, label: NS, "exported_pod": f"{guide}-srv-0",
                 "modelName": "MADE-UP GPU", "gpu": "0"} for guide in ("alpha", "beta")]
    return [{"__name__": name, label: NS, "pod": f"{guide}-srv-0",
             "llm_d_ai_guide": f"{guide}-guide", "llm_d_ai_role": "decode"}
            for guide in ("alpha", "beta")]


class FakeProm:
    """Answers the GETs the recorder sends; records each one. `held_from`:
    the oldest moment with data. The replies are made_up_cluster's: the
    shared traffic questions with its traffic, every other question a small
    vector whose rows carry the labels it groups by. The series count and
    the raw data give each metric a few series in the shared namespace, so
    a pool's fit finds its metrics live."""

    def __init__(self, held_from: str):
        self.held_from = held_from
        self.calls: list[dict[str, Any]] = []
        self.traffic = mu.traffic_bodies()

    def session(self) -> "FakeSession":
        return FakeSession(self)

    def answer(self, url: str, params: dict[str, str]) -> FakeResponse:
        path = urlsplit(url).path
        if path == prom.PATH_BUILDINFO:
            return FakeResponse({"status": "success", "data": {"version": "2.99.0"}})
        q = params.get("query", "")
        if path == prom.PATH_RANGE:
            start, end = _epoch(params["start"]), _epoch(params["end"])
            step = float(str(params.get("step") or "300").rstrip("s") or 300)
            raw = _RAW.match(q)
            if start < _epoch(self.held_from) or (raw and raw.group(3) != NS):
                rows = []
            elif raw:
                rows = [{"metric": m, "value": [0, None]}
                        for m in _raw_series(raw.group(1), raw.group(2))]
            else:
                rows = mu.answer(q)["data"]["result"]
            points = []
            t = start
            while t <= end and len(points) < 400:
                points.append(t)
                t += step
            return FakeResponse({"status": "success", "data": {"resultType": "matrix", "result": [
                {"metric": r["metric"],
                 "values": [[p, str(float(i)) if raw else r["value"][1]]
                            for i, p in enumerate(points, 1)]}
                for r in rows]}})
        at = params.get("time") or ""
        if at and at < self.held_from:
            return FakeResponse({"status": "success",
                                 "data": {"resultType": "vector", "result": []}})
        counted = _COUNTED.findall(q) if q.startswith("count by (metric)") else []
        if counted:
            body = {"status": "success", "data": {"resultType": "vector", "result": [
                {"metric": {"metric": n.replace("\\", "")}, "value": [0, "2"]}
                for names, _label, ns in counted if ns == NS for n in names.split("|")]}}
        elif q.startswith(record.PROBE_PREFIX):
            body = {"status": "success", "data": {"resultType": "vector", "result": [
                {"metric": {}, "value": [_epoch(at), "64"]}]}}
        elif q.startswith("group without"):            # the probe's server-label check
            rows = _raw_series("vllm:kv_cache_usage_perc", "namespace") \
                if f'namespace="{NS}"' in q else []
            body = {"status": "success", "data": {"resultType": "vector", "result": [
                {"metric": {k: v for k, v in m.items() if k not in ("__name__", "pod")},
                 "value": [_epoch(at), "1"]} for m in rows]}}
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

    def __init__(self, tmp_path: Path, monkeypatch, capsys, kubectl: FakeKubectl,
                 prom_server: FakeProm):
        self.tmp, self.mp, self.capsys = tmp_path, monkeypatch, capsys
        self.home = tmp_path / "home"
        self.repo = tmp_path / "repo"
        self.ws = tmp_path / "workspaces" / "demo"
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

    def next_is(self, step: str, state: str = bstatus.NEXT) -> dict[str, Any]:
        doc = self.status()
        nxt = doc["next"]
        assert nxt is not None, doc
        assert (nxt["step"], nxt["state"]) == (step, state), nxt
        names = [r["step"] for r in doc["steps"]]
        before = doc["steps"][:names.index(step)]
        assert all(r["state"] == bstatus.DONE for r in before), before
        assert all(r["state"] != bstatus.DONE for r in doc["steps"][names.index(step) + 1:])
        return nxt

    def sent(self) -> tuple[int, int]:
        return len(self.kubectl.calls), len(self.prom.calls)

    def unattended(self, *argv: str) -> None:
        """The write refuses with ASCENDER_UNATTENDED set; nothing is written."""
        with self.mp.context() as m:
            m.setenv(unattended.ENV, "1")
            rc, out = self.run(*argv)
        assert rc == 2 and out.startswith("REFUSED:"), out


def code_in(out: str) -> str:
    found = CODE.findall(out)
    assert found, out
    return found[-1]


def files_in(folder: Path) -> dict[str, bytes]:
    return {str(p.relative_to(folder)): p.read_bytes()
            for p in sorted(folder.rglob("*")) if p.is_file()}


def yes(owner: Owner, argv: list[str], code: str) -> list[str]:
    """The owner's yes, after four tries that must write nothing: no words
    at all, a wrong code, "agent" as the owner's name, and unattended."""
    wrong = "0" * 12 if code != "0" * 12 else "1" * 12
    before = files_in(owner.ws)
    for digest, quote in ((code, ""), (wrong, f"yes, {wrong}")):
        rc, out = owner.run(*argv, "--digest", digest, "--who", OWNER, "--quote", quote)
        assert rc != 0 and "STOPPED" in out, out
        assert files_in(owner.ws) == before, argv
    rc, out = owner.run(*argv, "--digest", code, "--who", "agent", "--quote", f"yes, {code}")
    assert rc != 0 and "not a person" in out and files_in(owner.ws) == before, out
    owner.unattended(*argv, "--digest", code, "--who", OWNER, "--quote", f"yes, {code}")
    assert files_in(owner.ws) == before, argv
    return ["--digest", code, "--who", OWNER, "--quote", f"Yes, that is right: {code}"]


@pytest.fixture
def owner(tmp_path, monkeypatch, capsys):
    home = not_the_real_home(tmp_path / "home")
    home.mkdir()
    (home / ".claude").mkdir()                 # Claude Code is in use here
    kubeconfig = home / ".kube" / "config"
    kubeconfig.parent.mkdir()
    kubeconfig.write_text(json.dumps({
        "current-context": CTX,
        "contexts": [{"name": CTX, "context": {"cluster": "c1", "user": "u1"}}],
        "clusters": [{"name": "c1", "cluster": {"server": SERVER}}],
        "users": [{"name": "u1", "user": {"token": FAKE_KUBE_TOKEN}}]}))
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("KUBECONFIG", str(kubeconfig))
    for name in ("ASCENDER_WORKSPACE", unattended.ENV, "INVESTIGATION_UNATTENDED",
                 *safety.WRITE_CREDENTIAL_ENV_NAMES):
        monkeypatch.delenv(name, raising=False)
    repo = fake_repo(tmp_path)
    monkeypatch.setattr(bstatus, "REPO", repo)
    monkeypatch.setattr(skill_links, "REPO", repo)

    kubectl = FakeKubectl()
    real_run = kube.run_kubectl

    def run_kubectl(argv, settings, *, runner=None, timeout=kube.CALL_TIMEOUT_S, environ=None):
        return real_run(argv, settings, runner=kubectl, timeout=timeout, environ=environ)

    monkeypatch.setattr(kube, "run_kubectl", run_kubectl)

    now = datetime.now(timezone.utc)
    held = (now.date() - timedelta(days=HELD_DAYS)).isoformat() + "T00:00:00Z"
    server = FakeProm(held)
    import requests
    monkeypatch.setattr(requests, "Session", server.session)
    return Owner(tmp_path, monkeypatch, capsys, kubectl, server)


def test_setup_from_an_empty_folder_to_step_e_done(owner, tmp_path):
    o = owner
    ws = o.ws

    # ---- skills: no workspace yet; the links, on the owner's yes --------- #
    rc, out = o.run("bootstrap", "status", "--json", ws=False)
    doc = json.loads(out)
    assert rc == 1 and doc["next"]["step"] == "skills"
    assert doc["next"]["why"].endswith(" and ~/.claude/skills yet: 6 links are missing")
    assert "`ascender skills link`" in doc["next"]["how"]
    before = tree(o.home)
    rc, out = o.run("skills", "link", ws=False)
    assert rc == 0 and tree(o.home) == before
    assert "~/.agents/skills" in out and "~/.claude/skills" in out
    code = re.search(r"Short code: ([0-9a-f]{12})$", out, re.M).group(1)
    wrong = "0" * 12 if code != "0" * 12 else "1" * 12
    link = ["skills", "link", "approve"]
    for digest, quote, who in ((code, "", OWNER), (wrong, f"yes, {wrong}", OWNER),
                               (code, f"yes, {code}", "agent")):
        rc, out = o.run(*link, "--digest", digest, "--who", who, "--quote", quote, ws=False)
        assert rc != 0 and out.startswith("STOPPED"), out
        assert tree(o.home) == before
    with o.mp.context() as m:
        m.setenv(unattended.ENV, "1")
        rc, out = o.run(*link, "--digest", code, "--who", OWNER, "--quote", f"yes, {code}",
                        ws=False)
    assert rc == 2 and out.startswith("REFUSED:") and tree(o.home) == before
    rc, out = o.run(*link, "--digest", code, "--who", OWNER, "--quote",
                    f"Yes, that is right: {code}", ws=False)
    assert rc == 0, out
    for folder in (".agents", ".claude"):
        for n in SKILL_NAMES:
            assert os.readlink(o.home / folder / "skills" / n) == str(o.repo / "skills" / n)

    # ---- workspace: none named yet, then the folder is made ---------------- #
    rc, out = o.run("bootstrap", "status", "--json", ws=False)
    doc = json.loads(out)
    assert rc == 1 and doc["next"]["step"] == "workspace"
    assert o.next_is("workspace")["how"].startswith("`mkdir -p")
    ws.mkdir(parents=True)

    # ---- guard (C): preview, then the owner's yes -------------------------- #
    o.next_is("guard")
    rc, out = o.run("bootstrap", "guard", "--host", "claude-code")
    assert rc == 0 and files_in(ws) == {}
    code = code_in(out)
    ok = yes(o, ["bootstrap", "guard", "--host", "claude-code", "--write"], code)
    rc, out = o.run("bootstrap", "guard", "--host", "claude-code", "--write", *ok)
    assert rc == 0, out
    assert (ws / ".claude" / "settings.json").is_file()

    # ---- cluster.yaml: find, draft, the owner's yes ------------------------ #
    o.next_is("cluster-yaml")
    rc, out = o.run("cluster", "discover", "find")
    assert rc == 0 and "add --confirm to send" in out and o.sent() == (0, 0)
    rc, out = o.run("cluster", "discover", "find", "--confirm")
    assert rc == 0, out
    assert len(o.kubectl.calls) == 2
    token = tmp_path / "home" / ".config" / "made-up" / "prom-token"
    draft = ["cluster", "discover", "draft", "--pick", f"{NS}/alpha-pool",
             "--pick", f"{NS}/beta-pool", "--cluster-id", "demo", "--token-file", str(token),
             "--by", AGENT]
    sent = o.sent()
    rc, out = o.run(*draft)
    assert rc == 0 and "add --confirm to send" in out and o.sent() == sent
    rc, out = o.run(*draft, "--confirm")
    assert rc == 0, out
    assert {c[4] for c in o.kubectl.calls[2:]} == {NS}
    code = code_in(out)
    sent = o.sent()
    assert o.next_is("cluster-yaml", bstatus.WAITING)["why"].endswith(f"(short code {code})")
    ok = yes(o, ["cluster", "discover", "approve"], code)
    assert not (ws / "cluster.yaml").exists()
    rc, out = o.run("cluster", "discover", "approve", *ok)
    assert rc == 0, out
    cluster = yaml.safe_load((ws / "cluster.yaml").read_text())
    assert [p["id"] for p in cluster["pools"]] == ["alpha", "beta"]
    assert cluster["prometheus"]["url"] == f"https://{PROM_HOST}"
    assert FAKE_KUBE_TOKEN not in (ws / "cluster.yaml").read_text()

    # ---- logins: the owner's own; status only looks ------------------------ #
    assert "is not there yet" in o.next_is("logins", bstatus.WAITING)["why"]
    token.parent.mkdir(parents=True)
    token.write_text(FAKE_PROM_TOKEN + "\n")
    token.chmod(0o644)
    assert "chmod 600" in o.next_is("logins", bstatus.WAITING)["why"]
    token.chmod(0o600)
    # The approve and the logins steps sent nothing.
    assert o.sent() == sent

    # ---- probe: preview, then --confirm ------------------------------------ #
    o.next_is("probe")
    sent = o.sent()
    rc, out = o.run("record", "probe")
    assert rc != 0 and o.sent() == sent, out
    rc, out = o.run("record", "probe", "--confirm", "--pause", "0")
    assert rc == 0, out
    assert "matches its vLLM series" in out and "PROBLEM" not in out, out
    assert len(o.prom.calls) == len(record.probe_questions(datetime.now(timezone.utc).date(),
                                                           workspace=ws))

    # ---- files: draft from the probe, then the owner's yes ----------------- #
    o.next_is("files")
    oldest = re.search(r"the oldest full day is (\d{4}-\d\d-\d\d)",
                       o.status()["steps"][NAMES.index("probe")]["why"]).group(1)
    clones = {}
    for name in ("vllm", "llm-d-router"):
        clones[name] = tmp_path / "clones" / name
        subprocess.run(["git", "init", "-q", str(clones[name])], check=True)
    files_draft = ["bootstrap", "files", "draft", "--by", AGENT,
                   "--clone", f"vllm={clones['vllm']}",
                   "--clone", f"llm-d-router={clones['llm-d-router']}"]
    sent = o.sent()
    # The default (14 days back) starts before the oldest day Prometheus
    # holds, so the draft starts on that day instead.
    rc, out = o.run(*files_draft)
    assert rc == 0 and oldest in out, out
    # The owner picks 2 days, so the first snapshot is short.
    rc, out = o.run(*files_draft, "--days", "2")
    assert rc == 0 and o.sent() == sent, out
    code = code_in(out)
    assert o.next_is("files", bstatus.WAITING)["why"].endswith(f"(short code {code})")
    ok = yes(o, ["bootstrap", "files", "approve"], code)
    for name in ("recording.yaml", "repos.yaml", "collect.yaml"):
        assert not (ws / name).exists()
    rc, out = o.run("bootstrap", "files", "approve", *ok)
    assert rc == 0, out
    today = datetime.now(timezone.utc).date()
    days = [(today - timedelta(days=n)).isoformat() for n in (2, 1)]
    assert str(yaml.safe_load((ws / "recording.yaml").read_text())["start"]) == days[0]
    assert o.sent() == sent

    # ---- snapshot: preview, then --confirm --------------------------------- #
    o.next_is("snapshot")
    rc, out = o.run("snapshot")
    assert rc == 2 and o.sent() == sent, out
    rc, out = o.run("snapshot", "--confirm", "--pause", "0")
    assert rc == 0, out
    for day in days:
        assert f"Verdict {day}: every detector gave its output from the snapshot." in out
        assert (ws / "snapshots" / day / "series").is_dir()
    # kubectl read only the pools' namespace, and only for the newest day.
    assert len(o.kubectl.calls) > sent[0]
    assert {c[4] for c in o.kubectl.calls[sent[0]:]} == {NS}
    assert f"Cluster config for {days[1]}: collecting" in out, out
    assert (ws / "snapshots" / days[1] / "cluster-config").is_dir()
    assert not (ws / "snapshots" / days[0] / "cluster-config").exists()

    # ---- pools: offline, from the stored replies --------------------------- #
    # Status checks it by itself; the skill runs the command to show it.
    nxt = o.next_is("fit")
    assert nxt["why"] == "no fit yet for: alpha, beta"
    pools_row = o.status()["steps"][NAMES.index("pools")]
    assert pools_row["state"] == bstatus.DONE and days[1] in pools_row["why"]
    sent = o.sent()
    rc, out = o.run("rules", "pools", "--day", days[1])
    assert rc == 0, out
    assert f"{NS} / alpha-pool" in out and f"{NS} / beta-pool" in out

    # ---- fit: each pool onboarded, then adopted on the owner's yes ---------- #
    for n, pid in enumerate(("alpha", "beta")):
        assert o.next_is("fit")["how"] == f"`ascender rules onboard --pool {pid}`"
        rc, out = o.run("rules", "onboard", "--pool", pid)
        assert rc == 0, out
        folder = f"rules/drafts/onboard-{pid}-{days[1]}"
        assert (ws / folder / "report.md").is_file()
        nxt = o.next_is("fit", bstatus.NEXT if n == 0 else bstatus.WAITING)
        assert f"{pid} ({folder})" in nxt["why"]
        adopt = ["rules", "adopt", "--pool", pid, "--draft", folder]
        before = files_in(ws)
        rc, out = o.run(*adopt)
        assert rc == 0 and files_in(ws) == before, out
        ok = yes(o, [*adopt, "approve"], code_in(out))
        rc, out = o.run(*adopt, "approve", *ok)
        assert rc == 0 and "rules/fitted.yaml written for pool" in out, out
    fitted = yaml.safe_load((ws / "rules" / "fitted.yaml").read_text())
    assert sorted(fitted["pools"]) == ["alpha", "beta"]
    # Some rules found their metrics live in the made-up raw data.
    assert any(r.get("state") == "on" for r in fitted["pools"]["alpha"]["rules"].values())
    # Fitted, but not watched yet: no baselines file, no cost model.
    assert pool_state.pool_state(ws, "alpha").missing == ("baselines", "cost model")

    # ---- baselines: each pool's "none yet" file, on the owner's yes -------- #
    assert o.next_is("baselines")["why"].startswith("no baselines file yet for: alpha, beta")
    before = files_in(ws)
    rc, out = o.run("bootstrap", "baselines")
    assert rc == 0 and files_in(ws) == before, out
    ok = yes(o, ["bootstrap", "baselines", "approve"], code_in(out))
    rc, out = o.run("bootstrap", "baselines", "approve", *ok)
    assert rc == 0 and "written: the baselines file (none yet) for alpha, beta" in out, out
    for pid in ("alpha", "beta"):
        assert dict(facts.load_baselines(ws, pid).rules) == {}

    # ---- goals: the owner's answers, drafted, checked, confirmed ----------- #
    o.next_is("goals")
    rc, out = o.run("objective", "questions")
    assert rc == 0 and "alpha" in out and "beta" in out, out
    answers = ws / "bootstrap" / "objective-answers.yaml"
    answers.parent.mkdir(exist_ok=True)
    answers.write_text(yaml.safe_dump({"pools": {pid: {
        "priorities": ["latency", "reliability", "cost", "throughput"],
        "goals": [{"id": "errors", "what": "Under 0.5% of requests fail.",
                   "metric": "llm_d_epp_request_error_total / llm_d_epp_request_total",
                   "target": "< 0.5 %", "priority": 1}],
        "constraints": ["the model stays the same"], "changes_allowed": ["config"],
        "notes": "made up for this test"} for pid in ("alpha", "beta")}}))
    rc, out = o.run("objective", "draft", "--answers", str(answers))
    assert rc == 0, out
    rc, out = o.run("objective", "check")
    assert rc == 0, out
    assert o.next_is("goals", bstatus.WAITING)["why"].startswith("the goals pass the check")
    rc, out = o.run("objective", "confirm")
    assert rc == 0, out
    ok = yes(o, ["objective", "confirm", "approve"], code_in(out))
    assert yaml.safe_load((ws / "objective.yaml").read_text())["status"] == "draft"
    rc, out = o.run("objective", "confirm", "approve", *ok)
    assert rc == 0 and "is confirmed" in out, out

    # ---- cost: drafted by the agent, the owner's values, on their yes ------- #
    for pid in ("alpha", "beta"):
        nxt = o.next_is("cost")
        assert nxt["how"] == f"`ascender rules cost-draft --pool {pid}`", nxt
        rc, out = o.run("rules", "cost-draft", "--pool", pid)
        assert rc == 0, out
    assert not (ws / "cost-models").exists()
    for pid, price in (("alpha", "2.5"), ("beta", None)):
        nxt = o.next_is("cost")
        draft = f"rules/drafts/onboard-{pid}-{days[1]}/cost-model.yaml"
        assert nxt["how"].startswith(f"read {draft} with the owner"), nxt
        # The owner gives the price for alpha, and leaves beta's empty.
        sets = ["--set", f"cost.usd_per_gpu_hour={price}"] if price else []
        argv = ["bootstrap", "cost", "--pool", pid, *sets]
        before = files_in(ws)
        rc, out = o.run(*argv)
        assert rc == 0 and files_in(ws) == before, out
        assert "value(s) still empty" in out and f"--workspace {ws}" in out, out
        ok = yes(o, [*argv, "approve"], code_in(out))
        rc, out = o.run(*argv, "approve", *ok)
        assert rc == 0 and f"written: cost-models/{pid}.yaml" in out, out
    alpha = yaml.safe_load((ws / "cost-models" / "alpha.yaml").read_text())
    assert alpha["cost"]["usd_per_gpu_hour"] == 2.5
    notes = o.status()["steps"][NAMES.index("cost")]["notes"]
    assert any(n.startswith("cost-models/beta.yaml still leaves") for n in notes), notes

    # ---- step E done -------------------------------------------------------- #
    doc = o.status()
    assert doc["done"] is True and doc["next"] is None, doc["next"]
    assert all(r["state"] == bstatus.DONE for r in doc["steps"])
    rc, _out = o.run("bootstrap", "status", "--json")
    assert rc == 0
    # Every pool is watched: its detectors run.
    for pid in ("alpha", "beta"):
        assert pool_state.pool_state(ws, pid).watched, pool_state.pool_state(ws, pid).why()
    # Issue #10: every detector's dry run, as the day's list runs them, on the
    # cost models `bootstrap cost` wrote (beta's with only the drafted values,
    # its price and the rest left empty).
    dry = lists.run_dry_runs(lists.DEFAULT_DETECTORS, lists.moment_for(days[1]), ws)
    assert dry["failed"] == {}, dry["failed"]
    for tool in lists.TOOLS:
        assert [r["pool"] for r in dry[tool]["runs"]] == ["alpha", "beta"], tool
    # The pools, fit, baselines, goals and cost steps are offline: nothing
    # more was sent.
    assert o.sent() == sent

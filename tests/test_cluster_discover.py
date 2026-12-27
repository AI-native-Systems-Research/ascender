"""`ascender cluster discover`: draft cluster.yaml from read-only kubectl reads.

A fake kubectl answers from made-up JSON and records every argv, so the
tests prove what is read and that a refused call never reaches it. The real
kubectl is never started, and no real workspace is read.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import fake_certs
import pytest
import yaml

from ascender import cluster_discover as cd
from ascender import ledger, unattended
from ascender.collect import kube
from detectors.core import scope

CTX = "made-up/api-demo:6443/me"
SERVER = "https://api.demo.example.test:6443"
FAKE_TOKEN = "sha256~DiscoverTestTokenAbCdEfGhIjKlMnOp0123"


def _kubeconfig(tmp_path: Path, current: str | None = CTX, name: str = CTX) -> dict[str, str]:
    p = tmp_path / "kubeconfig"
    doc: dict[str, Any] = {
        "contexts": [{"name": name, "context": {"cluster": "c1", "user": "u1"}}],
        "clusters": [{"name": "c1", "cluster": {"server": SERVER}}],
        "users": [{"name": "u1", "user": {"token": FAKE_TOKEN}}]}
    if current:
        doc["current-context"] = current
    p.write_text(json.dumps(doc))
    return {"KUBECONFIG": str(p), "HOME": str(tmp_path), "PATH": "/bin"}


# --------------------------------------------------------------------------- #
# Made-up cluster
# --------------------------------------------------------------------------- #


def ipool(ns: str, name: str, sel: dict[str, str], epp: str, v1: bool = True) -> dict:
    if v1:
        spec = {"selector": {"matchLabels": sel}, "targetPorts": [{"number": 8000}],
                "endpointPickerRef": {"name": epp, "port": {"number": 9002}}}
        api = "inference.networking.k8s.io/v1"
    else:
        spec = {"selector": sel, "targetPortNumber": 8000, "extensionRef": {"name": epp}}
        api = "inference.networking.x-k8s.io/v1alpha2"
    return {"apiVersion": api, "kind": "InferencePool",
            "metadata": {"namespace": ns, "name": name}, "spec": spec}


def vllm_deploy(name: str, labels: dict[str, str], replicas: int, args: list[str],
                gpu: str | None = None) -> dict:
    spec: dict[str, Any] = {"containers": [{"name": "vllm", "args": args}]}
    if gpu:
        spec["nodeSelector"] = {"nvidia.com/gpu.product": gpu}
    return {"metadata": {"name": name},
            "spec": {"replicas": replicas,
                     "template": {"metadata": {"labels": labels}, "spec": spec}}}


def epp_deploy(name: str, app: str | None, pool_name: str, replicas: int = 1) -> dict:
    labels = {"app": name}
    if app:
        labels["app.kubernetes.io/name"] = app
    return {"metadata": {"name": name},
            "spec": {"replicas": replicas,
                     "template": {"metadata": {"labels": labels},
                                  "spec": {"containers": [{"name": "epp", "args": [
                                      "--pool-name", pool_name, "--v", "2"]}]}}}}


def service(name: str, sel: dict[str, str]) -> dict:
    return {"metadata": {"name": name}, "spec": {"selector": sel}}


SEL_A = {"llm-d.ai/inferenceServing": "true", "llm-d.ai/model": "alpha"}
SEL_B = {"llm-d.ai/inferenceServing": "true", "llm-d.ai/model": "beta"}

POOLS = {"items": [
    ipool("shared-serving", "alpha-pool", SEL_A, "alpha-epp"),
    ipool("shared-serving", "beta-pool", SEL_B, "beta-epp", v1=False),
    ipool("solo-serving", "gamma-inference-pool", {"app": "gamma"}, "gamma-epp"),
]}

SHARED = {
    "deployments.apps": {"items": [
        vllm_deploy("alpha-prefill", dict(SEL_A, **{"llm-d.ai/role": "prefill"}), 2,
                    ["--model", "made-up/alpha-7b", "--served-model-name", "alpha-7b", "--port",
                     "8000"], gpu="MADE-UP-GPU"),
        vllm_deploy("alpha-decode", dict(SEL_A, **{"llm-d.ai/role": "decode"}), 3,
                    ["--model=made-up/alpha-7b", "--served-model-name", "alpha-7b"],
                    gpu="MADE-UP-GPU"),
        vllm_deploy("beta-server", dict(SEL_B), 1, ["vllm serve made-up/beta-3b --port 8000"]),
        epp_deploy("alpha-epp-v2", "alpha-epp-v2", "alpha-pool"),
        epp_deploy("alpha-epp-v1", "alpha-epp-v1", "alpha-pool", replicas=0),
        epp_deploy("beta-epp", None, "beta-pool"),
        vllm_deploy("unrelated", {"app": "other"}, 1, ["--model", "x"]),
    ]},
    "statefulsets.apps": {"items": []},
    "services": {"items": [service("alpha-epp", {"app": "alpha-epp-v2"}),
                           service("beta-epp", {"app": "beta-epp"})]},
}


class FakeKubectl:
    def __init__(self, ns_replies: dict[str, dict[str, Any]], pools: Any = POOLS,
                 routes: Any = None):
        self.calls: list[list[str]] = []
        self.ns_replies, self.pools, self.routes = ns_replies, pools, routes

    def __call__(self, argv, env, timeout):
        self.calls.append(list(argv))
        assert "KUBECONFIG" in env and not any("TOKEN" in k for k in env)
        if argv[3] == "get":                       # the all-namespaces read
            return self._ok(argv, self.pools)
        ns, rtype = argv[4], argv[6]
        if rtype == "inferencepools":               # one named namespace
            return self._ok(argv, {"items": [o for o in self.pools["items"]
                                             if o["metadata"]["namespace"] == ns]})
        if rtype == kube.PROM_ROUTE_TYPE and isinstance(self.routes, dict) \
                and "items" not in self.routes:     # routes per namespace
            return self._ok(argv, self.routes.get(ns, {"items": []}))
        if ns == kube.PROM_ROUTE_NAMESPACE and rtype == kube.PROM_ROUTE_TYPE:
            if self.routes is None:
                return kube.Result(tuple(argv), 1, "", "error: the server doesn't have a "
                                   "resource type \"routes\"", None)
            return self._ok(argv, self.routes)
        a = self.ns_replies.get(ns, {}).get(rtype)
        if a is None:
            return kube.Result(tuple(argv), 1, "", "error: the server doesn't have a "
                               f"resource type \"{rtype}\"", None)
        return self._ok(argv, a)

    @staticmethod
    def _ok(argv, doc):
        return kube.Result(tuple(argv), 0, json.dumps(doc), "", None, 0.01)


ROUTES = {"items": [{"metadata": {"name": "alertmanager-main"}, "spec": {"host": "am.x"}},
                    {"metadata": {"name": "thanos-querier"},
                     "spec": {"host": "thanos-querier.apps.demo.example.test"}}]}


@pytest.fixture
def ws(tmp_path):
    w = tmp_path / "ws"
    w.mkdir()
    return w


# --------------------------------------------------------------------------- #
# The kubectl rules
# --------------------------------------------------------------------------- #


def test_the_discovery_reads_need_discovery_settings():
    daily = kube.KubeSettings(context=CTX, server=SERVER, namespaces=("a",))
    disc = kube.discovery_settings(CTX, SERVER)
    all_ns = kube.all_pools_argv(disc)
    route = kube.prom_route_argv(disc)
    for argv in (all_ns, route):
        kube.check_argv(argv, disc)
        with pytest.raises(kube.NotAllowed):
            kube.check_argv(argv, daily)


@pytest.mark.parametrize("argv", [
    ["kubectl", "--context", CTX, "get", "pods", "--all-namespaces", "--output", "json",
     "--request-timeout", "30s"],
    ["kubectl", "--context", CTX, "get", "inferencepools", "-A", "--output", "json",
     "--request-timeout", "30s"],
    ["kubectl", "--context", CTX, "get", "inferencepools", "--all-namespaces", "--output",
     "yaml", "--request-timeout", "30s"],
    ["kubectl", "--context", "admin", "get", "inferencepools", "--all-namespaces",
     "--output", "json", "--request-timeout", "30s"],
    ["kubectl", "--context", CTX, "--namespace", "openshift-monitoring", "get", "secrets",
     "--output", "json", "--request-timeout", "30s"],
    ["kubectl", "--context", CTX, "--namespace", "openshift-monitoring", "get", "pods",
     "--output", "json", "--request-timeout", "30s"],
    ["kubectl", "--context", CTX, "--namespace", "kube-system", "get",
     "routes.route.openshift.io", "--output", "json", "--request-timeout", "30s"],
    ["kubectl", "--context", CTX, "--namespace", "picked", "logs", "p-0", "--container", "c",
     "--tail", "10", "--limit-bytes", "100", "--timestamps", "--request-timeout", "30s"],
])
def test_discovery_widens_nothing_else(argv):
    s = kube.discovery_settings(CTX, SERVER, ["picked"])
    called = []
    with pytest.raises(kube.NotAllowed):
        kube.run_kubectl(argv, s, runner=lambda *a: called.append(a), environ={})
    assert called == []


def test_the_daily_list_is_unchanged():
    assert kube.DISCOVER_ALL_NAMESPACES_TYPE in kube.RESOURCE_TYPES
    assert kube.PROM_ROUTE_TYPE not in kube.RESOURCE_TYPES
    assert kube.KubeSettings(context=CTX, server=SERVER, namespaces=("a",)).discovery is False


# --------------------------------------------------------------------------- #
# Find
# --------------------------------------------------------------------------- #


def test_find_lists_every_pool_and_the_thanos_route(ws, tmp_path):
    env = _kubeconfig(tmp_path)
    fake = FakeKubectl({}, routes=ROUTES)
    out = cd.find(ws, runner=fake, environ=env)
    assert [c[3] if c[3] == "get" else c[5] for c in fake.calls] == ["get", "get"]
    assert len(fake.calls) == 2
    assert out["context"] == CTX and out["server"] == SERVER
    assert [(p["number"], p["namespace"], p["name"]) for p in out["pools"]] == [
        (1, "shared-serving", "alpha-pool"), (2, "shared-serving", "beta-pool"),
        (3, "solo-serving", "gamma-inference-pool")]
    assert out["pools"][1]["selector"] == SEL_B and out["pools"][1]["epp_service"] == "beta-epp"
    assert out["prometheus_url"] == "https://thanos-querier.apps.demo.example.test"
    saved = json.loads((ws / "cluster-discover" / "found.json").read_text())
    assert saved["pools"] == out["pools"]
    assert FAKE_TOKEN not in (ws / "cluster-discover" / "found.json").read_text()


def test_find_in_named_namespaces_reads_only_those(ws, tmp_path):
    env = _kubeconfig(tmp_path)
    fake = FakeKubectl({}, routes=ROUTES)
    out = cd.find(ws, namespaces=["solo-serving", "shared-serving"], runner=fake, environ=env)
    assert not any("--all-namespaces" in c for c in fake.calls)
    assert [(c[4], c[6]) for c in fake.calls] == [
        ("shared-serving", "inferencepools"), ("solo-serving", "inferencepools"),
        ("openshift-monitoring", kube.PROM_ROUTE_TYPE)]
    assert [p["name"] for p in out["pools"]] == ["alpha-pool", "beta-pool",
                                                 "gamma-inference-pool"]
    assert out["namespaces"] == ["shared-serving", "solo-serving"]


def test_find_in_one_namespace_skips_the_others(ws, tmp_path):
    out = cd.find(ws, namespaces=["solo-serving"], runner=FakeKubectl({}, routes=ROUTES),
                  environ=_kubeconfig(tmp_path))
    assert [(p["number"], p["name"]) for p in out["pools"]] == [(1, "gamma-inference-pool")]


def test_find_with_route_namespaces_reads_routes_there(ws, tmp_path):
    routes = {"openshift-monitoring": {"items": []},
              "team-ns": {"items": [
                  {"metadata": {"name": "grafana"}, "spec": {"host": "g.x"}},
                  {"metadata": {"name": "my-prometheus"}, "spec": {"host": "prom.team.x"}},
                  {"metadata": {"name": "thanos-querier"}, "spec": {"host": "tq.team.x"}}]}}
    fake = FakeKubectl({}, routes=routes)
    out = cd.find(ws, namespaces=["solo-serving"],
                  route_namespaces=["openshift-monitoring", "team-ns"], runner=fake,
                  environ=_kubeconfig(tmp_path))
    assert [c[4] for c in fake.calls if c[6] == kube.PROM_ROUTE_TYPE] == [
        "openshift-monitoring", "team-ns"]
    assert out["prometheus_url"] == "https://tq.team.x"
    assert out["prometheus_from"] == "route thanos-querier in team-ns"
    assert [c["name"] for c in out["prometheus_candidates"]] == ["thanos-querier",
                                                                 "my-prometheus"]
    assert any("also: https://prom.team.x" in line for line in cd.found_words(out))


def test_find_with_no_prometheus_route_says_where_it_looked(ws, tmp_path):
    out = cd.find(ws, route_namespaces=["team-ns"],
                  runner=FakeKubectl({}, routes={"team-ns": {"items": []}}),
                  environ=_kubeconfig(tmp_path))
    assert out["prometheus_url"] is None and "in team-ns" in out["prometheus_from"]


def test_route_reads_only_in_the_named_route_namespaces():
    s = kube.discovery_settings(CTX, SERVER, route_namespaces=["team-ns"])
    kube.check_argv(kube.prom_route_argv(s, "team-ns"), s)
    with pytest.raises(kube.NotAllowed):
        kube.check_argv(kube.prom_route_argv(kube.discovery_settings(CTX, SERVER), "team-ns"),
                        kube.discovery_settings(CTX, SERVER))
    with pytest.raises(kube.NotAllowed):
        kube.check_argv(["kubectl", "--context", CTX, "--namespace", "openshift-monitoring",
                         "get", kube.PROM_ROUTE_TYPE, "--output", "json",
                         "--request-timeout", "30s"], s)
    with pytest.raises(kube.KubeSetupError):
        kube.discovery_settings(CTX, SERVER, route_namespaces=["Bad NS"])


def test_find_off_openshift_asks_for_the_url(ws, tmp_path):
    out = cd.find(ws, runner=FakeKubectl({}), environ=_kubeconfig(tmp_path))
    assert out["prometheus_url"] is None and "not OpenShift" in out["prometheus_from"]


def test_find_with_no_context_stops(ws, tmp_path):
    with pytest.raises(cd.DiscoverError, match="current context"):
        cd.find(ws, runner=FakeKubectl({}), environ=_kubeconfig(tmp_path, current=None))


#: The shape an IBM Cloud IAM `oc login` writes (issue #64): it holds '#'.
IAM_CTX = "default/c100-e-region-containers-cloud-example-test:31234/IAM#avery@example.com"


def test_an_iam_login_context_is_found_drafted_and_read_back(ws, tmp_path):
    env = _kubeconfig(tmp_path, current=IAM_CTX, name=IAM_CTX)
    found = FakeKubectl({}, routes=ROUTES)
    out = cd.find(ws, runner=found, environ=env)
    assert out["context"] == IAM_CTX
    assert found.calls and all(c[1:3] == ["--context", IAM_CTX] for c in found.calls)
    fake = FakeKubectl({"shared-serving": SHARED})
    res = cd.draft(ws, picks=["2"], cluster_id="demo", token_file="~/.prom_token",
                   by="agent", runner=fake, environ=env)
    assert fake.calls and all(c[1:3] == ["--context", IAM_CTX] for c in fake.calls)
    doc = yaml.safe_load(res["text"])
    assert doc["kubernetes"] == {"context": IAM_CTX, "server": SERVER}
    assert kube.settings_from(doc, ["shared-serving"]).context == IAM_CTX


def test_find_with_no_inferencepool_type_says_so(ws, tmp_path):
    class NoType(FakeKubectl):
        def __call__(self, argv, env, timeout):
            return kube.Result(tuple(argv), 1, "", "error: the server doesn't have a resource "
                               "type \"inferencepools\"", None)
    with pytest.raises(cd.DiscoverError, match="no InferencePool type"):
        cd.find(ws, runner=NoType({}), environ=_kubeconfig(tmp_path))


# --------------------------------------------------------------------------- #
# Draft
# --------------------------------------------------------------------------- #


def _draft(ws, tmp_path, picks, **kw):
    env = _kubeconfig(tmp_path)
    cd.find(ws, runner=FakeKubectl({}, routes=ROUTES), environ=env)
    fake = FakeKubectl({"shared-serving": SHARED, "solo-serving": {"deployments.apps":
                                                                    {"items": []}}})
    res = cd.draft(ws, picks=picks, cluster_id="demo", token_file="~/.prom_token", by="agent",
                   runner=fake, environ=env, **kw)
    return res, fake


def test_draft_reads_only_the_picked_namespace(ws, tmp_path):
    res, fake = _draft(ws, tmp_path, ["shared-serving/alpha-pool", "2"])
    assert {c[4] for c in fake.calls} == {"shared-serving"}
    assert {c[6] for c in fake.calls} == set(cd.DRAFT_TYPES)
    assert all(c[5] == "get" for c in fake.calls)


def test_draft_fills_the_file_and_it_loads(ws, tmp_path):
    res, _ = _draft(ws, tmp_path, ["shared-serving/alpha-pool", "2"])
    text = (ws / "cluster-discover" / "draft" / "cluster.yaml").read_text()
    assert text == res["text"]
    cl = scope.cluster_from_dict(yaml.safe_load(text))
    assert cl.cluster_id == "demo"
    a, b = cl.pool("alpha"), cl.pool("beta")
    assert a.namespace == "shared-serving" and a.inference_pool == "alpha-pool"
    assert a.model == "alpha-7b"                 # --served-model-name wins over --model
    assert a.gpu_type == "MADE-UP-GPU"
    assert a.expected_servers == 5 and dict(a.expected_pods) == {"decode": 3, "prefill": 2}
    assert a.server_label == scope.ServerLabel("llm_d_ai_model", "alpha")
    assert b.model == "made-up/beta-3b" and b.expected_servers == 1 and b.expected_pods is None
    assert b.server_label == scope.ServerLabel("llm_d_ai_model", "beta")
    assert [(e.name, e.pool, e.role) for e in cl.epps] == [
        ("alpha-epp-v1", "alpha", "spare"), ("alpha-epp-v2", "alpha", "active"),
        ("beta-epp", "beta", "active")]
    doc = yaml.safe_load(text)
    assert doc["prometheus"] == {"url": "https://thanos-querier.apps.demo.example.test",
                                 "token_file": "~/.prom_token"}
    assert doc["kubernetes"] == {"context": CTX, "server": SERVER}
    assert FAKE_TOKEN not in text
    assert any("beta-epp" in n and "app.kubernetes.io/name" in n for n in res["notes"])
    assert any("beta" in n and "GPU" in n for n in res["notes"])
    assert len(res["code"]) == 12 and not res["cluster_yaml_exists"]


def test_one_pool_alone_in_its_namespace_needs_no_server_label(ws, tmp_path):
    res, _ = _draft(ws, tmp_path, ["3"])
    cl = scope.cluster_from_dict(yaml.safe_load(res["text"]))
    assert cl.pool("gamma").server_label is None


def test_a_pool_picked_alone_beside_an_unpicked_one_still_gets_a_server_label(ws, tmp_path):
    # beta-pool shares shared-serving but is not picked (#252): its servers
    # are in the namespace too, so alpha must still be told apart.
    res, _ = _draft(ws, tmp_path, ["shared-serving/alpha-pool"])
    cl = scope.cluster_from_dict(yaml.safe_load(res["text"]))
    assert [p.id for p in cl.pools] == ["alpha"]
    assert cl.pool("alpha").server_label == scope.ServerLabel("llm_d_ai_model", "alpha")
    assert any("server_label llm_d_ai_model=alpha" in n for n in res["notes"])


def test_a_pool_with_no_servers_still_drafts_and_says_why(ws, tmp_path):
    res, _ = _draft(ws, tmp_path, ["3"])
    cl = scope.cluster_from_dict(yaml.safe_load(res["text"]))
    assert cl.pool_ids() == ["gamma"]            # "-inference-pool" taken off the ID
    assert any("no workload" in n for n in res["notes"])
    assert any("gamma-epp" in n and "not found" in n for n in res["notes"])


def test_two_inferencepools_with_one_id_are_one_pool(ws, tmp_path):
    res, _ = _draft(ws, tmp_path, ["1", "2"], ids=["1=duo", "2=duo"])
    cl = scope.cluster_from_dict(yaml.safe_load(res["text"]))
    assert cl.pool_ids() == ["duo"]
    assert cl.pool("duo").inference_pools == ("alpha-pool", "beta-pool")
    assert cl.pool("duo").expected_servers == 6


def test_draft_refuses_an_unknown_pick_and_reads_nothing(ws, tmp_path):
    env = _kubeconfig(tmp_path)
    cd.find(ws, runner=FakeKubectl({}), environ=env)
    fake = FakeKubectl({})
    with pytest.raises(cd.DiscoverError, match="not a pool in the list"):
        cd.draft(ws, picks=["nowhere/x"], cluster_id="demo", token_file="t", by="a",
                 prometheus_url="https://p.example.test", runner=fake, environ=env)
    assert fake.calls == []


def test_draft_without_a_url_asks_for_one(ws, tmp_path):
    env = _kubeconfig(tmp_path)
    cd.find(ws, runner=FakeKubectl({}), environ=env)
    with pytest.raises(cd.DiscoverError, match="--prometheus-url"):
        cd.draft(ws, picks=["1"], cluster_id="demo", token_file="t", by="a",
                 runner=FakeKubectl({}), environ=env)


def test_model_from_a_shell_command():
    tpl = {"spec": {"containers": [{"command": ["/bin/sh", "-c"],
                                    "args": ["exec vllm serve made-up/m-1 --port 8000"]}]}}
    assert cd.model_of(tpl) == "made-up/m-1"


@pytest.mark.parametrize("ref", ["$MODEL_NAME", "${MODEL_NAME}", "$(MODEL_NAME)",
                                 '"$MODEL_NAME"'])
def test_model_from_an_env_reference(ref):
    tpl = {"spec": {"containers": [{"command": ["/bin/sh", "-c"],
                                    "args": [f"exec vllm serve {ref} --port 8000"],
                                    "env": [{"name": "MODEL_NAME", "value": "made-up/m-2"}]}]}}
    assert cd.model_of(tpl) == "made-up/m-2"


@pytest.mark.parametrize("args", [
    ["vllm", "serve", "/models/m-3", "--served_model_name", "made-up/m-3"],
    ["--model", "/models/m-3", "--served_model_name=made-up/m-3"]])
def test_served_model_name_written_with_underscores(args):
    tpl = {"spec": {"containers": [{"args": args}]}}
    assert cd.model_of(tpl) == "made-up/m-3"


def test_model_left_out_when_the_env_reference_cannot_be_filled_in():
    tpl = {"spec": {"containers": [{
        "args": ["--model", "$(MODEL_NAME)"],
        "env": [{"name": "MODEL_NAME",
                 "valueFrom": {"configMapKeyRef": {"name": "cm", "key": "model"}}}]}]}}
    assert cd.model_of(tpl) is None


# --------------------------------------------------------------------------- #
# The owner's yes
# --------------------------------------------------------------------------- #


def test_approve_writes_cluster_yaml_with_the_owners_words(ws, tmp_path):
    res, _ = _draft(ws, tmp_path, ["1"])
    out = cd.approve(ws, digest=res["code"], who="Pat", environ={},
                     quote=f"yes, {res['code']}")
    assert out["state"] == "written"
    assert (ws / "cluster.yaml").read_text() == res["text"]
    ev = [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == cd.CREATED]
    assert len(ev) == 1 and ev[0]["who"] == "Pat" and ev[0]["detail"]["quote"] == \
        f"yes, {res['code']}"
    again = cd.approve(ws, digest=res["code"], who="Pat", environ={}, quote=res["code"])
    assert again["state"] == "already"


@pytest.mark.parametrize("who,quote,why", [
    ("agent", "{code}", "not a person"),
    ("ascender", "{code}", "not a person"),
    ("Pat", " ", "own words"),
])
def test_approve_refuses_without_a_person_and_their_words(ws, tmp_path, who, quote, why):
    res, _ = _draft(ws, tmp_path, ["1"])
    with pytest.raises(cd.DiscoverError, match=why):
        cd.approve(ws, digest=res["code"], who=who, environ={},
                   quote=quote.format(code=res["code"]))
    assert not (ws / "cluster.yaml").exists()


def test_a_plain_yes_writes_cluster_yaml_and_the_event_says_so(ws, tmp_path):
    """Issue #418: --digest names the draft; the owner's words need not hold it."""
    res, _ = _draft(ws, tmp_path, ["1"])
    assert cd.approve(ws, digest=res["code"], who="Pat", environ={},
                      quote="yes, write it")["state"] == "written"
    [ev] = [e for e in ledger.read(ledger.workspace_events(ws)) if e["kind"] == cd.CREATED]
    assert ev["detail"]["reply_has_code"] is False


def test_approve_is_refused_unattended(ws, tmp_path):
    res, _ = _draft(ws, tmp_path, ["1"])
    with pytest.raises(unattended.Refused):
        cd.approve(ws, digest=res["code"], who="Pat", quote=res["code"],
                   environ={unattended.ENV: "1"})
    assert not (ws / "cluster.yaml").exists()


def test_approve_never_overwrites_an_existing_cluster_yaml(ws, tmp_path):
    (ws / "cluster.yaml").write_text("cluster_id: old\n")
    res, _ = _draft(ws, tmp_path, ["1"])
    assert res["cluster_yaml_exists"]
    with pytest.raises(cd.DiscoverError, match="cluster change draft --file"):
        cd.approve(ws, digest=res["code"], who="Pat", quote=res["code"], environ={})
    assert (ws / "cluster.yaml").read_text() == "cluster_id: old\n"


def test_approve_refuses_an_edited_draft(ws, tmp_path):
    res, _ = _draft(ws, tmp_path, ["1"])
    p = ws / "cluster-discover" / "draft" / "cluster.yaml"
    p.write_text(p.read_text() + "# edited\n")
    with pytest.raises(cd.DiscoverError, match="not the file that was drafted"):
        cd.approve(ws, digest=res["code"], who="Pat", quote=res["code"], environ={})


# --------------------------------------------------------------------------- #
# The CA (`discover ca`)
# --------------------------------------------------------------------------- #

CA_ARGV = ["kubectl", "--context", CTX, "--namespace", "openshift-config-managed", "get",
           "configmaps", "default-ingress-cert", "--output", "json", "--request-timeout", "30s"]
OTHER_KEY = "made-up-other-key-never-kept"


class FakeCA:
    """Answers only the CA read, with a ConfigMap holding `pem` and another key."""

    def __init__(self, pem: Any = "<CA>", fail: str | None = None):
        self.calls: list[list[str]] = []
        self.pem = fake_certs.ca_pem() if pem == "<CA>" else pem
        self.fail = fail

    def __call__(self, argv, env, timeout):
        self.calls.append(list(argv))
        assert list(argv) == CA_ARGV
        if self.fail:
            return kube.Result(tuple(argv), 1, "", self.fail, None)
        data = {"other.txt": OTHER_KEY}
        if self.pem is not None:
            data["ca-bundle.crt"] = self.pem
        doc = {"kind": "ConfigMap", "metadata": {"name": "default-ingress-cert"}, "data": data}
        return kube.Result(tuple(argv), 0, json.dumps(doc), "", None, 0.01)


def _never(*a, **k):
    raise AssertionError("nothing may be sent")


def test_the_ca_read_is_the_one_named_get_with_discovery_settings():
    disc = kube.discovery_settings(CTX, SERVER)
    assert kube.ingress_ca_argv(disc) == CA_ARGV
    kube.check_argv(CA_ARGV, disc)
    # The daily settings never have it, even with that namespace declared.
    daily = kube.KubeSettings(context=CTX, server=SERVER, namespaces=("openshift-config-managed",))
    with pytest.raises(kube.NotAllowed):
        kube.check_argv(CA_ARGV, daily)


def _swap(i: int, value: str) -> list[str]:
    a = list(CA_ARGV)
    a[i] = value
    return a


@pytest.mark.parametrize("argv", [
    _swap(7, "other-configmap"),                         # another name
    _swap(4, "openshift-config"),                        # another namespace
    _swap(4, "picked"),                                  # a picked namespace, by name
    _swap(6, "secrets"),                                 # another type
    _swap(6, "configmap"),
    _swap(9, "yaml"),                                    # other output
    _swap(2, "admin"),                                   # another context
    CA_ARGV[:7] + CA_ARGV[8:],                           # every ConfigMap there
    CA_ARGV[:8] + ["other-configmap"] + CA_ARGV[8:],     # two names
    CA_ARGV + ["--show-managed-fields"],
])
def test_the_ca_read_widens_nothing_else(argv):
    s = kube.discovery_settings(CTX, SERVER, ["picked"])
    with pytest.raises(kube.NotAllowed):
        kube.run_kubectl(argv, s, runner=_never, environ={})


def test_ca_preview_prints_the_read_and_sends_nothing(ws, tmp_path, monkeypatch, capsys):
    from ascender import cli
    for k, v in _kubeconfig(tmp_path).items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(kube, "run_kubectl", _never)
    monkeypatch.setattr(kube, "subprocess_runner", _never)
    monkeypatch.setattr(cd, "fetch_ca", _never)
    code = cli.main(["cluster", "discover", "ca", "--workspace", str(ws), "--cluster-id", "c1"])
    out = capsys.readouterr().out
    assert code == 0
    assert " ".join(CA_ARGV) in out
    assert str(tmp_path / ".ascender" / "c1-ingress-ca.pem") in out
    assert not (tmp_path / ".ascender").exists()


def test_ca_writes_only_the_bundle_with_mode_0644(ws, tmp_path):
    env = _kubeconfig(tmp_path)
    out = tmp_path / "new-folder" / "ca.pem"
    fake = FakeCA(fake_certs.ca_pem() + fake_certs.leaf_pem())
    res = cd.ca(ws, out=str(out), runner=fake, environ=env)
    assert fake.calls == [CA_ARGV]
    assert res["state"] == "written" and res["path"] == str(out) and res["count"] == 2
    assert out.read_text() == fake_certs.ca_pem() + fake_certs.leaf_pem()
    assert OTHER_KEY not in out.read_text()
    assert out.stat().st_mode & 0o777 == 0o644
    assert res["names"][0] == {"subject": fake_certs.CA_SUBJECT,
                               "issuer": fake_certs.CA_SUBJECT}
    import ssl
    leaf = res["names"][1]["subject"]
    assert leaf == (fake_certs.LEAF_SUBJECT
                    if hasattr(getattr(ssl, "_ssl", None), "_test_decode_cert") else "not shown")


def test_ca_default_path_from_the_cluster_id(ws, tmp_path, monkeypatch):
    env = _kubeconfig(tmp_path)
    monkeypatch.setenv("HOME", str(tmp_path))
    res = cd.ca(ws, cluster_id="c1", runner=FakeCA(), environ=env)
    assert res["path"] == str(tmp_path / ".ascender" / "c1-ingress-ca.pem")
    # No cluster.yaml and no --cluster-id: it asks, and reads nothing.
    fake = FakeCA()
    with pytest.raises(cd.DiscoverError, match="--cluster-id ID or --out PATH"):
        cd.ca(ws, runner=fake, environ=env)
    assert fake.calls == []


def test_ca_takes_the_cluster_id_from_cluster_yaml(ws, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (ws / "cluster.yaml").write_text("cluster_id: from-file\nprometheus:\n  url: "
                                     "https://prom.example.test\npools:\n  - id: a\n"
                                     "    namespace: ns-a\n")
    res = cd.ca(ws, runner=FakeCA(), environ=_kubeconfig(tmp_path))
    assert res["path"] == str(tmp_path / ".ascender" / "from-file-ingress-ca.pem")
    with pytest.raises(cd.DiscoverError, match="names cluster from-file"):
        cd.ca(ws, cluster_id="other", runner=FakeCA(), environ=_kubeconfig(tmp_path))


def test_ca_never_writes_over_another_file(ws, tmp_path):
    env = _kubeconfig(tmp_path)
    out = tmp_path / "ca.pem"
    out.write_text("the owner's own file\n")
    with pytest.raises(cd.DiscoverError, match="--replace"):
        cd.ca(ws, out=str(out), runner=FakeCA(), environ=env)
    assert out.read_text() == "the owner's own file\n"
    res = cd.ca(ws, out=str(out), replace=True, runner=FakeCA(), environ=env)
    assert res["state"] == "replaced" and out.read_text() == fake_certs.ca_pem()
    assert out.stat().st_mode & 0o777 == 0o644


def test_ca_with_the_same_content_is_already_there(ws, tmp_path):
    env = _kubeconfig(tmp_path)
    out = tmp_path / "ca.pem"
    assert cd.ca(ws, out=str(out), runner=FakeCA(), environ=env)["state"] == "written"
    assert cd.ca(ws, out=str(out), runner=FakeCA(), environ=env)["state"] == "already"


@pytest.mark.parametrize("pem", [
    "not a certificate\n",
    "-----BEGIN CERTIFICATE-----\nnot base64 !!\n-----END CERTIFICATE-----\n",
    "-----BEGIN CERTIFICATE-----\nAAAA\n-----END CERTIFICATE-----\n",   # not DER
    "<CA>" + "-----BEGIN " + "PRIVATE KEY-----\nAAAA\n-----END " + "PRIVATE KEY-----\n",
    "",
    None,
])
def test_ca_refuses_what_is_not_pem_certificates(ws, tmp_path, pem):
    if pem and pem.startswith("<CA>"):
        pem = fake_certs.ca_pem() + pem[len("<CA>"):]
    out = tmp_path / "ca.pem"
    with pytest.raises(cd.DiscoverError) as info:
        cd.ca(ws, out=str(out), runner=FakeCA(pem), environ=_kubeconfig(tmp_path))
    assert not out.exists()
    assert "AAAA" not in str(info.value) and "not base64" not in str(info.value)


def test_ca_says_when_the_configmap_is_not_there(ws, tmp_path):
    fake = FakeCA(fail='Error from server (NotFound): configmaps "default-ingress-cert" not found')
    with pytest.raises(cd.DiscoverError, match="may not be OpenShift"):
        cd.ca(ws, out=str(tmp_path / "ca.pem"), runner=fake, environ=_kubeconfig(tmp_path))


def test_ca_next_step_names_the_full_path(ws, tmp_path, monkeypatch, capsys):
    from ascender import cli
    for k, v in _kubeconfig(tmp_path).items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(cd, "fetch_ca", lambda **k: fake_certs.ca_pem())
    code = cli.main(["cluster", "discover", "ca", "--workspace", str(ws), "--cluster-id", "c1",
                     "--confirm"])
    out = capsys.readouterr().out
    full = str(tmp_path / ".ascender" / "c1-ingress-ca.pem")
    assert code == 0
    assert f"subject {fake_certs.CA_SUBJECT}" in out
    assert f"--ca-bundle {full}" in out and "cluster.yaml does not exist yet" in out
    assert f"ascender record probe --workspace {ws}" in out
    assert OTHER_KEY not in out
    # With cluster.yaml there, the next step is the cluster change.
    (ws / "cluster.yaml").write_text("cluster_id: c1\nprometheus:\n  url: "
                                     "https://prom.example.test\npools:\n  - id: a\n"
                                     "    namespace: ns-a\n")
    lines = cd.ca_next_words(ws, Path(full))
    assert any(f"ascender cluster change draft --workspace {ws} --set-ca-bundle {full} --why"
               in x and "--by" in x for x in lines)


def test_draft_with_ca_bundle_writes_its_full_path(ws, tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    (tmp_path / "ca.pem").write_text(fake_certs.ca_pem())
    res, _ = _draft(ws, tmp_path, ["3"], ca_bundle="~/ca.pem")
    doc = yaml.safe_load(res["text"])
    assert doc["prometheus"]["ca_bundle"] == str(tmp_path / "ca.pem")
    assert scope.cluster_from_dict(doc).prometheus["ca_bundle"] == str(tmp_path / "ca.pem")
    assert any("CA bundle" in x for x in res["lines"])


def test_draft_refuses_a_missing_or_bad_ca_bundle_and_reads_nothing(ws, tmp_path):
    env = _kubeconfig(tmp_path)
    cd.find(ws, runner=FakeKubectl({}, routes=ROUTES), environ=env)
    (tmp_path / "bad.pem").write_text("not a certificate\n")
    for path in (str(tmp_path / "none.pem"), str(tmp_path / "bad.pem")):
        with pytest.raises(cd.DiscoverError):
            cd.draft(ws, picks=["3"], cluster_id="demo", token_file="~/t", by="agent",
                     ca_bundle=path, runner=_never, environ=env)


def test_a_picked_server_label_says_the_probe_checks_it(ws, tmp_path):
    res, _ = _draft(ws, tmp_path, ["shared-serving/alpha-pool", "2"])
    assert any("taken from the pod selector" in n and "ascender record probe" in n
               for n in res["notes"])


def test_ca_refuses_a_context_on_another_cluster_than_cluster_yaml(ws, tmp_path):
    (ws / "cluster.yaml").write_text("cluster_id: c1\nprometheus:\n  url: "
                                     "https://prom.example.test\nkubernetes:\n  context: x\n"
                                     "  server: https://api.other.example.test:6443\n"
                                     "pools:\n  - id: a\n    namespace: ns-a\n")
    fake = FakeCA()
    with pytest.raises(cd.DiscoverError, match="nothing was read"):
        cd.ca(ws, out=str(tmp_path / "ca.pem"), runner=fake, environ=_kubeconfig(tmp_path))
    assert fake.calls == []


def _two_contexts(tmp_path: Path, current: str) -> dict[str, str]:
    """A kubeconfig with the demo context and one on another cluster."""
    env = _kubeconfig(tmp_path, current=current)
    doc = json.loads(Path(env["KUBECONFIG"]).read_text())
    doc["contexts"].append({"name": "other-ctx", "context": {"cluster": "c2", "user": "u1"}})
    doc["clusters"].append({"name": "c2", "cluster": {"server": "https://api.other.example.test"}})
    Path(env["KUBECONFIG"]).write_text(json.dumps(doc))
    return env


def _cluster_yaml_with_context(ws: Path) -> None:
    (ws / "cluster.yaml").write_text("cluster_id: c1\nprometheus:\n  url: "
                                     "https://prom.example.test\nkubernetes:\n"
                                     f"  context: {CTX}\n  server: {SERVER}\n"
                                     "pools:\n  - id: a\n    namespace: ns-a\n")


def test_ca_reads_with_cluster_yaml_context_not_the_current_one(ws, tmp_path):
    """Logged in to another cluster: with no --context, cluster.yaml's
    kubernetes.context is used, so the read goes to the right cluster."""
    _cluster_yaml_with_context(ws)
    env = _two_contexts(tmp_path, current="other-ctx")
    assert cd.ca_context(ws, None, env) == (CTX, SERVER)
    fake = FakeCA()
    res = cd.ca(ws, out=str(tmp_path / "ca.pem"), runner=fake, environ=env)
    assert fake.calls == [CA_ARGV] and res["state"] == "written"


def test_ca_preview_refuses_a_context_on_another_cluster(ws, tmp_path, monkeypatch, capsys):
    from ascender import cli
    _cluster_yaml_with_context(ws)
    for k, v in _two_contexts(tmp_path, current=CTX).items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(kube, "run_kubectl", _never)
    monkeypatch.setattr(kube, "subprocess_runner", _never)
    monkeypatch.setattr(cd, "fetch_ca", _never)
    code = cli.main(["cluster", "discover", "ca", "--workspace", str(ws),
                     "--context", "other-ctx"])
    out = capsys.readouterr().out
    assert code == 1 and "STOPPED" in out and "nothing was read" in out
    assert "would read" not in out
    # With no --context, the preview names cluster.yaml's context.
    code = cli.main(["cluster", "discover", "ca", "--workspace", str(ws)])
    out = capsys.readouterr().out
    assert code == 0 and f"would read, with context {CTX}" in out


def test_ca_next_step_drafts_then_waits_for_one_go(ws, tmp_path):
    _cluster_yaml_with_context(ws)
    text = "\n".join(cd.ca_next_words(ws, tmp_path / "ca.pem"))
    assert text.startswith("Next, draft a cluster change")
    assert "on the owner's go (the agent passes the code)" in text
    assert "ascender cluster change approve" in text


# --------------------------------------------------------------------------- #
# Routers that serve together (backlog item 3)
# --------------------------------------------------------------------------- #


def _router(name: str, ready: int) -> dict:
    """An EPP Deployment behind the shared service (app: alpha-router)."""
    d = epp_deploy(name, name, "alpha-pool")
    d["spec"]["template"]["metadata"]["labels"]["app"] = "alpha-router"
    d["status"] = {"readyReplicas": ready}
    return d


def _aa_replies(ready_b: int) -> dict:
    return {"deployments.apps": {"items": [
        vllm_deploy("alpha-decode", dict(SEL_A), 2, ["--model", "made-up/alpha-7b"]),
        _router("alpha-epp-a", 1), _router("alpha-epp-b", ready_b)]},
        "services": {"items": [service("alpha-epp", {"app": "alpha-router"})]}}


ENTRY = {"id": "alpha", "namespace": "shared-serving",
         "inference_pools": [{"name": "alpha-pool", "selector": SEL_A,
                              "epp_service": "alpha-epp"}]}


def test_two_ready_routers_behind_one_epp_service_draft_active_active():
    pool, epps, notes = cd.build_pool(ENTRY, _aa_replies(ready_b=2), [])
    assert pool["epp_mode"] == "active-active"
    assert sorted(e["name"] for e in epps if e["role"] == "active") == ["alpha-epp-a",
                                                                        "alpha-epp-b"]
    assert any("2 routers with ready pods" in n and "active-active" in n for n in notes)
    text = cd.render(cluster_id="demo", prometheus={"url": "https://p.example",
                                                    "token_file": "~/t"},
                     context=CTX, server=SERVER, pools=[pool], epps=epps, day="2026-11-28")
    cl = scope.cluster_from_dict(yaml.safe_load(text))
    assert cl.epp_mode("alpha") == "active-active"
    lines = cd.explain({"context": CTX, "server": SERVER}, [pool], epps,
                       {"url": "https://p.example", "from": "test", "token_file": "~/t"})
    assert any("serve together" in x for x in lines)


def test_a_router_with_no_ready_pods_drafts_no_mode():
    pool, epps, _ = cd.build_pool(ENTRY, _aa_replies(ready_b=0), [])
    assert "epp_mode" not in pool


def test_one_router_drafts_no_mode(ws, tmp_path):
    res, _ = _draft(ws, tmp_path, ["shared-serving/alpha-pool", "2"])
    assert "epp_mode" not in res["text"]


# --------------------------------------------------------------------------- #
# LeaderWorkerSets: the StatefulSets they make are not counted again
# --------------------------------------------------------------------------- #


def _lws(name: str, role: str, replicas: int, size: int) -> dict:
    tpl = {"metadata": {"labels": dict(SEL_A, **{"llm-d.ai/role": role})},
           "spec": {"containers": [{"name": "vllm", "args": ["--model", "made-up/alpha-7b"]}]}}
    return {"metadata": {"name": name},
            "spec": {"replicas": replicas,
                     "leaderWorkerTemplate": {"size": size, "workerTemplate": tpl}}}


def _lws_sts(name: str, lws: str, role: str, replicas: int, owner_kind: str) -> dict:
    """A StatefulSet a LeaderWorkerSet made: the leader set (owned by the
    LeaderWorkerSet) or a worker set (owned by a leader pod). Both carry
    the LeaderWorkerSet's labels and the role label."""
    return {"metadata": {"name": name, "labels": {cd.LWS_NAME_LABEL: lws},
                         "ownerReferences": [{"kind": owner_kind, "name": lws if owner_kind ==
                                              "LeaderWorkerSet" else lws + "-0"}]},
            "spec": {"replicas": replicas,
                     "template": {"metadata": {"labels": dict(SEL_A, **{"llm-d.ai/role":
                                                                         role})},
                                  "spec": {"containers": [{"name": "vllm", "args": [
                                      "--model", "made-up/alpha-7b"]}]}}}}


def _lws_replies(read_lws: bool = True) -> dict:
    reps: dict = {
        "deployments.apps": {"items": []},
        "statefulsets.apps": {"items": [
            _lws_sts("alpha-decode", "alpha-decode", "decode", 2, "LeaderWorkerSet"),
            _lws_sts("alpha-decode-0", "alpha-decode", "decode", 1, "Pod"),
            _lws_sts("alpha-decode-1", "alpha-decode", "decode", 1, "Pod"),
            _lws_sts("alpha-prefill", "alpha-prefill", "prefill", 3, "LeaderWorkerSet")]},
        "services": {"items": []}}
    if read_lws:
        reps["leaderworkersets.leaderworkerset.x-k8s.io"] = {"items": [
            _lws("alpha-decode", "decode", replicas=2, size=2),
            _lws("alpha-prefill", "prefill", replicas=3, size=1)]}
    return reps


def test_a_leaderworkerset_pool_counts_each_server_once():
    pool, _, _ = cd.build_pool(ENTRY, _lws_replies(), [])
    # 2 decode groups of 2 pods (leader and one worker), 3 prefill groups of 1.
    assert pool["expected_pods"] == {"decode": 4, "prefill": 3}
    assert pool["expected_servers"] == 7


def test_statefulsets_count_when_the_leaderworkersets_could_not_be_read():
    pool, _, _ = cd.build_pool(ENTRY, _lws_replies(read_lws=False), [])
    assert pool["expected_pods"] == {"decode": 4, "prefill": 3}


def test_a_statefulset_of_its_own_is_still_counted():
    reps = _lws_replies()
    reps["statefulsets.apps"]["items"].append(
        _role_sts("alpha-extra", "alpha", "decode"))
    reps["statefulsets.apps"]["items"][-1]["spec"]["template"]["metadata"]["labels"].update(
        SEL_A)
    pool, _, _ = cd.build_pool(ENTRY, reps, [])
    assert pool["expected_pods"] == {"decode": 6, "prefill": 3}


@pytest.mark.parametrize("key", ["pd_role", "pd-role", "example.com/pd-role", "role"])
def test_a_role_in_another_label_is_drafted_as_the_role_label(key):
    """Issue #239: servers that carry the role as, say, `pd_role` instead of
    llm-d.ai/role. Discovery drafts that label as role_label and counts
    the pods per role, so the role-filtered rules read the right series."""
    reps = {"deployments.apps": {"items": [
                vllm_deploy("alpha-prefill", dict(SEL_A, **{key: "prefill"}), 2,
                            ["--model", "made-up/alpha-7b"]),
                vllm_deploy("alpha-decode", dict(SEL_A, **{key: "decode"}), 3,
                            ["--model", "made-up/alpha-7b"])]},
            "statefulsets.apps": {"items": []}, "services": {"items": []}}
    pool, _, _ = cd.build_pool(ENTRY, reps, [])
    assert pool["role_label"] == key.replace("-", "_").replace(".", "_").replace("/", "_")
    assert pool["expected_pods"] == {"decode": 3, "prefill": 2}


def test_a_label_named_like_a_role_with_other_values_is_not_the_role_label():
    reps = {"deployments.apps": {"items": [
                vllm_deploy("alpha", dict(SEL_A, **{"team_role": "serving"}), 2,
                            ["--model", "made-up/alpha-7b"])]},
            "statefulsets.apps": {"items": []}, "services": {"items": []}}
    pool, _, _ = cd.build_pool(ENTRY, reps, [])
    assert "role_label" not in pool and "expected_pods" not in pool


# --------------------------------------------------------------------------- #
# The deployments find: no InferencePool read
# --------------------------------------------------------------------------- #


def _component_epp(name: str, pool: str, component: str) -> dict:
    return {"metadata": {"name": name},
            "spec": {"replicas": 1, "template": {"metadata": {"labels": {
                "app.kubernetes.io/component": component,
                "llm-d-router-gateway": name}},
                "spec": {"containers": [{"name": "epp", "args": [
                    "--pool-name", pool]}]}}}}


def _role_sts(name: str, app: str, role: str) -> dict:
    return {"metadata": {"name": name},
            "spec": {"replicas": 2, "template": {"metadata": {"labels": {
                "app": app, "llm-d.ai/role": role}},
                "spec": {"containers": [{"name": "vllm", "args": [
                    "--model", "made-up/delta-9b"]}]}}}}


DELTA = {
    "deployments.apps": {"items": [
        _component_epp("delta-g1-epp", "delta-g1", "epp-prefill"),
        _component_epp("delta-g1-decode-epp", "delta-g1-decode", "epp-decode")]},
    "statefulsets.apps": {"items": [
        _role_sts("delta-prefill", "delta-prefill", "prefill"),
        _role_sts("delta-decode", "delta-decode", "decode")]},
    "leaderworkersets.leaderworkerset.x-k8s.io": {"items": []},
    "services": {"items": [
        service("delta-g1-epp", {"llm-d-router-gateway": "delta-g1-epp"}),
        service("delta-g1-decode-epp", {"llm-d-router-gateway": "delta-g1-decode-epp"})]}}


def test_find_from_deployments_reads_no_inferencepool(ws, tmp_path):
    env = _kubeconfig(tmp_path)
    fake = FakeKubectl({"delta-serving": DELTA}, routes=ROUTES)
    out = cd.find_from_deployments(ws, namespaces=["delta-serving"], runner=fake, environ=env)
    assert not any("inferencepools" in " ".join(c) for c in fake.calls)
    assert [(p["number"], p["name"]) for p in out["pools"]] == [
        (1, "delta-g1"), (2, "delta-g1-decode")]
    by = {p["name"]: p for p in out["pools"]}
    assert by["delta-g1"]["selector"] == {"app": "delta-prefill"}
    assert by["delta-g1"]["epp_service"] == "delta-g1-epp"
    assert by["delta-g1-decode"]["selector"] == {"app": "delta-decode"}
    assert by["delta-g1-decode"]["epp_service"] == "delta-g1-decode-epp"
    assert out["pools_from"] == "deployments" and out["notes"] == []
    assert out["prometheus_url"] == "https://thanos-querier.apps.demo.example.test"
    # The reads: the draft step's four types in the named namespace, then
    # the routes. No InferencePool anywhere.
    assert [(c[4], c[6]) for c in fake.calls] == [
        ("delta-serving", "deployments.apps"), ("delta-serving", "statefulsets.apps"),
        ("delta-serving", "leaderworkersets.leaderworkerset.x-k8s.io"),
        ("delta-serving", "services"), ("openshift-monitoring", kube.PROM_ROUTE_TYPE)]
    saved = json.loads((ws / "cluster-discover" / "found.json").read_text())
    assert saved["pools"] == out["pools"] and saved["pools_from"] == "deployments"


def test_find_from_deployments_needs_a_namespace(ws, tmp_path):
    with pytest.raises(cd.DiscoverError, match="name at least one namespace"):
        cd.find_from_deployments(ws, runner=FakeKubectl({}, routes=ROUTES),
                                 environ=_kubeconfig(tmp_path))


def test_find_from_deployments_notes_what_it_could_not_derive(ws, tmp_path):
    # A messy namespace: two pools whose EPPs name no role and whose servers
    # share no one label that tells them apart, and no services.
    messy = {
        "deployments.apps": {"items": [
            epp_deploy("one-epp", None, "one-pool"), epp_deploy("two-epp", None, "two-pool"),
            vllm_deploy("one-server", {"llm-d.ai/inferenceServing": "true"}, 1,
                        ["--model", "made-up/one"]),
            vllm_deploy("two-server", {"llm-d.ai/inferenceServing": "true"}, 1,
                        ["--model", "made-up/two"])]},
        "statefulsets.apps": {"items": []},
        "services": {"items": []}}
    out = cd.find_from_deployments(ws, namespaces=["mixed-serving"],
                                   runner=FakeKubectl({"mixed-serving": messy}, routes=ROUTES),
                                   environ=_kubeconfig(tmp_path))
    assert [p["name"] for p in out["pools"]] == ["one-pool", "two-pool"]
    assert all(p["selector"] == {} for p in out["pools"])
    assert sum("another pool here claims the same servers" in n for n in out["notes"]) == 2
    assert sum("no service was found" in n for n in out["notes"]) == 2
    # The words carry the notes, so the owner sees what was derived.
    assert any("note:" in line for line in cd.found_words(out))


def test_find_from_deployments_skips_a_namespace_it_cannot_read(ws, tmp_path):
    # One unreadable namespace (no permission, say) is noted and skipped,
    # not a stop: the others still yield their pools.
    out = cd.find_from_deployments(ws, namespaces=["delta-serving", "locked-serving"],
                                   runner=FakeKubectl({"delta-serving": DELTA}, routes=ROUTES),
                                   environ=_kubeconfig(tmp_path))
    assert [p["name"] for p in out["pools"]] == ["delta-g1", "delta-g1-decode"]
    assert any("locked-serving: nothing could be read" in n and "skipped" in n
               for n in out["notes"])


@pytest.mark.parametrize("plain,named", [("main", "zz-prefill"), ("zz", "aa-prefill")])
def test_a_role_from_a_name_is_noted_for_that_pool_only(ws, tmp_path, plain, named):
    # A pool that serves both roles next to one whose role comes only from
    # its name: the "check it" note goes to that one pool, whichever of the
    # two sorts last.
    items = {
        "deployments.apps": {"items": [
            epp_deploy(f"{plain}-epp", None, plain), epp_deploy(f"{named}-epp", None, named),
            vllm_deploy("p-server", {"llm-d.ai/role": "prefill", "app": "p"}, 1,
                        ["--model", "made-up/m"]),
            vllm_deploy("d-server", {"llm-d.ai/role": "decode", "app": "d"}, 1,
                        ["--model", "made-up/m"])]},
        "statefulsets.apps": {"items": []},
        "services": {"items": []}}
    out = cd.find_from_deployments(ws, namespaces=["mixed-serving"],
                                   runner=FakeKubectl({"mixed-serving": items}, routes=ROUTES),
                                   environ=_kubeconfig(tmp_path))
    role_notes = [n for n in out["notes"] if "was taken from a name" in n]
    assert role_notes == [f"mixed-serving/{named}: its role (prefill) was taken from a name, "
                          "not from the EPPs' component labels; check it"]


def test_plain_pools_are_told_apart_by_name(ws, tmp_path):
    # Two pools that serve both roles in one namespace: each server goes to
    # the pool it names, by its workload name or by a label value.
    items = {
        "deployments.apps": {"items": [
            epp_deploy("one-epp", None, "one-pool"), epp_deploy("two-epp", None, "two-pool"),
            vllm_deploy("one-pool-vllm", {"llm-d.ai/inferenceServing": "true",
                                          "llm-d.ai/model": "m1"}, 1, ["--model", "made-up/one"]),
            vllm_deploy("serving-b", {"llm-d.ai/inferenceServing": "true",
                                      "llm-d.ai/model": "two-pool"}, 1,
                        ["--model", "made-up/two"])]},
        "statefulsets.apps": {"items": []},
        "services": {"items": []}}
    out = cd.find_from_deployments(ws, namespaces=["mixed-serving"],
                                   runner=FakeKubectl({"mixed-serving": items}, routes=ROUTES),
                                   environ=_kubeconfig(tmp_path))
    by = {p["name"]: p for p in out["pools"]}
    assert by["one-pool"]["selector"] == {"llm-d.ai/model": "m1"}
    assert by["two-pool"]["selector"] == {"llm-d.ai/model": "two-pool"}
    assert sum("told apart from the other pools' by a name" in n for n in out["notes"]) == 2
    assert not any("claims the same servers" in n for n in out["notes"])


def test_the_longest_pool_name_a_server_names_wins(ws, tmp_path):
    items = {
        "deployments.apps": {"items": [
            epp_deploy("a-epp", None, "alpha"), epp_deploy("ab-epp", None, "alpha-big"),
            vllm_deploy("alpha-vllm", {"app": "small"}, 1, ["--model", "made-up/a"]),
            vllm_deploy("alpha-big-vllm", {"app": "big"}, 1, ["--model", "made-up/b"])]},
        "statefulsets.apps": {"items": []},
        "services": {"items": []}}
    out = cd.find_from_deployments(ws, namespaces=["mixed-serving"],
                                   runner=FakeKubectl({"mixed-serving": items}, routes=ROUTES),
                                   environ=_kubeconfig(tmp_path))
    by = {p["name"]: p for p in out["pools"]}
    assert by["alpha"]["selector"] == {"app": "small"}
    assert by["alpha-big"]["selector"] == {"app": "big"}


def test_a_service_in_front_of_two_pools_epps_is_neither_pools(ws, tmp_path):
    # A service whose selector takes both pools' EPPs is not either pool's
    # EPP service; each pool keeps the one in front of its own EPPs only.
    items = {
        "deployments.apps": {"items": [
            epp_deploy("one-epp", "router", "one-pool"),
            epp_deploy("two-epp", "router", "two-pool")]},
        "statefulsets.apps": {"items": []},
        "services": {"items": [
            service("all-routers", {"app.kubernetes.io/name": "router"}),
            service("one-epp", {"app": "one-epp"})]}}
    out = cd.find_from_deployments(ws, namespaces=["mixed-serving"],
                                   runner=FakeKubectl({"mixed-serving": items}, routes=ROUTES),
                                   environ=_kubeconfig(tmp_path))
    by = {p["name"]: p for p in out["pools"]}
    assert by["one-pool"]["epp_service"] == "one-epp"
    assert by["two-pool"]["epp_service"] is None
    assert any(n.startswith("mixed-serving/two-pool: no service was found") for n in out["notes"])


def _find_one(ws, tmp_path, items: dict) -> dict:
    """The deployments find over one made-up namespace."""
    return cd.find_from_deployments(ws, namespaces=["mixed-serving"],
                                    runner=FakeKubectl({"mixed-serving": items}, routes=ROUTES),
                                    environ=_kubeconfig(tmp_path))


def test_a_pool_whose_epps_name_both_roles_serves_both(ws, tmp_path):
    # One pool, two EPPs (epp-prefill and epp-decode): it serves both roles,
    # even though its name holds the word prefill.
    items = {
        "deployments.apps": {"items": [
            _component_epp("app-p-epp", "app-prefill", "epp-prefill"),
            _component_epp("app-d-epp", "app-prefill", "epp-decode")]},
        "statefulsets.apps": {"items": [
            vllm_deploy("app-p", {"app": "app-p", "guide": "app", "llm-d.ai/role": "prefill"},
                        2, ["--model", "made-up/m"]),
            vllm_deploy("app-d", {"app": "app-d", "guide": "app", "llm-d.ai/role": "decode"},
                        2, ["--model", "made-up/m"])]},
        "services": {"items": []}}
    out = _find_one(ws, tmp_path, items)
    [pool] = out["pools"]
    # The one label both roles' servers share; a prefill-only pool would
    # have taken app=app-p.
    assert pool["selector"] == {"guide": "app"}
    assert not any("was taken from a name" in n for n in out["notes"])


def test_a_server_with_no_role_is_noted_not_counted(ws, tmp_path):
    # Every pool names a role; a server with a model but no role label is
    # in no pool. The owner is told, and no selector takes it.
    items = {
        "deployments.apps": {"items": [
            _component_epp("p-epp", "p-pool", "epp-prefill"),
            _component_epp("d-epp", "d-pool", "epp-decode"),
            vllm_deploy("plain-server", {"app": "d"}, 1, ["--model", "made-up/m"])]},
        "statefulsets.apps": {"items": [
            _role_sts("prefill-server", "p", "prefill"),
            _role_sts("decode-server", "d", "decode")]},
        "services": {"items": []}}
    out = _find_one(ws, tmp_path, items)
    by = {p["name"]: p for p in out["pools"]}
    assert by["p-pool"]["selector"] == {"app": "p"}
    # app=d would take plain-server too, so the decode pool is told apart by
    # its role instead.
    assert by["d-pool"]["selector"] == {"llm-d.ai/role": "decode"}
    assert ("mixed-serving: plain-server looks like a server, but it has no role label and "
            "every pool here names one, so no pool claims it and no pool's selector takes "
            "it; check it") in out["notes"]


def test_an_orphan_server_is_noted_and_left_out_of_the_selector(ws, tmp_path):
    # A decode server no pool's EPPs point at (left from a removed pool),
    # sharing its app label with the prefill pool's servers.
    items = {
        "deployments.apps": {"items": [
            _component_epp("p-epp", "p-pool", "epp-prefill")]},
        "statefulsets.apps": {"items": [
            _role_sts("prefill-server", "shared", "prefill"),
            _role_sts("old-decode", "shared", "decode")]},
        "services": {"items": []}}
    out = _find_one(ws, tmp_path, items)
    [pool] = out["pools"]
    assert pool["selector"] == {"llm-d.ai/role": "prefill"}
    assert any(n.startswith("mixed-serving: old-decode looks like a server, but its role "
                            "(decode) is no pool's here") for n in out["notes"])


def test_unread_deployments_are_named_as_the_reason(ws, tmp_path):
    # Deployments Forbidden, services fine: the note says the deployments
    # were not read, not that the namespace has no EPP.
    items = {"statefulsets.apps": {"items": []}, "services": {"items": []}}
    out = _find_one(ws, tmp_path, items)
    assert out["pools"] == []
    assert any(n.startswith("deployments.apps in mixed-serving:") for n in out["notes"])
    assert ("mixed-serving: its deployments could not be read, so no EPP and no pool could "
            "be found here") in out["notes"]
    assert not any("no EPP deployment here" in n for n in out["notes"])


# --------------------------------------------------------------------------- #
# The fallback: the InferencePool read answers Forbidden
# --------------------------------------------------------------------------- #

FORBIDDEN_ERR = ("Error from server (Forbidden): inferencepools.inference.networking.k8s.io "
                 "is forbidden: User \"avery\" cannot list resource \"inferencepools\"")
NO_TYPE_ERR = "error: the server doesn't have a resource type \"{}\""
PROJECTS = {"items": [{"metadata": {"name": "team-b"}}, {"metadata": {"name": "team-a"}}]}


class ForbiddenPools(FakeKubectl):
    """The InferencePool read answers Forbidden in `forbidden` (namespace
    names; "*" is the read across every namespace). The namespace lists
    answer from `listing`: type -> a reply, or an error text (default: no
    such type)."""

    def __init__(self, ns_replies, forbidden=("*",), listing=None, **kw):
        super().__init__(ns_replies, **kw)
        self.forbidden, self.listing = set(forbidden), dict(listing or {})

    def __call__(self, argv, env, timeout):
        if argv[3] == "get" and argv[4] in kube.NAMESPACE_LIST_TYPES:
            self.calls.append(list(argv))
            got = self.listing.get(argv[4], NO_TYPE_ERR.format(argv[4]))
            if isinstance(got, str):
                return kube.Result(tuple(argv), 1, "", got, None)
            return self._ok(argv, got)
        if "inferencepools" in argv and ("*" if argv[3] == "get" else argv[4]) in self.forbidden:
            self.calls.append(list(argv))
            return kube.Result(tuple(argv), 1, "", FORBIDDEN_ERR, None)
        return super().__call__(argv, env, timeout)


def _pairs(calls):
    return [(c[4], c[6]) if c[3] == "--namespace" else ("*", c[4]) for c in calls]


def test_forbidden_is_its_own_reason():
    r = kube.Result(("kubectl",), 1, "", FORBIDDEN_ERR, None)
    assert kube.why_failed(r) == kube.FORBIDDEN == "Forbidden"


def test_the_namespace_lists_need_discovery_settings_with_no_namespace():
    disc = kube.discovery_settings(CTX, SERVER)
    for t in kube.NAMESPACE_LIST_TYPES:
        argv = kube.namespace_list_argv(disc, t)
        assert argv == ["kubectl", "--context", CTX, "get", t, "--output", "json",
                        "--request-timeout", "30s"]
        for other in (kube.discovery_settings(CTX, SERVER, ["picked"]),
                      kube.KubeSettings(context=CTX, server=SERVER, namespaces=("a",))):
            with pytest.raises(kube.NotAllowed):
                kube.check_argv(argv, other)
    # No other type is read across every namespace that way.
    for t in ("pods", "deployments.apps", "secrets", "nodes"):
        with pytest.raises(kube.NotAllowed):
            kube.check_argv(["kubectl", "--context", CTX, "get", t, "--output", "json",
                             "--request-timeout", "30s"], disc)


def test_falls_back_when_forbidden_in_the_one_named_namespace(ws, tmp_path):
    fake = ForbiddenPools({"delta-serving": DELTA}, forbidden={"delta-serving"},
                          routes=ROUTES)
    out = cd.find(ws, namespaces=["delta-serving"], runner=fake, environ=_kubeconfig(tmp_path))
    assert _pairs(fake.calls) == [
        ("delta-serving", "inferencepools"),
        ("delta-serving", "deployments.apps"), ("delta-serving", "statefulsets.apps"),
        ("delta-serving", "leaderworkersets.leaderworkerset.x-k8s.io"),
        ("delta-serving", "services"), ("openshift-monitoring", kube.PROM_ROUTE_TYPE)]
    assert out["pools_from"] == "deployments"
    assert [p["name"] for p in out["pools"]] == ["delta-g1", "delta-g1-decode"]
    note = ("Your account may not list InferencePools, so Ascender found the pools from the "
            "EPP deployments in delta-serving instead.")
    assert out["fell_back"] == {"namespaces": ["delta-serving"],
                                "forbidden_in": ["delta-serving"], "why": "Forbidden",
                                "note": note}
    saved = json.loads((ws / "cluster-discover" / "found.json").read_text())
    assert saved["fell_back"] == out["fell_back"] and saved["pools_from"] == "deployments"


def test_forbidden_in_one_of_two_reads_the_deployments_in_both(ws, tmp_path):
    solo = {"deployments.apps": {"items": [
                epp_deploy("gamma-epp-v1", "gamma-epp", "gamma-inference-pool"),
                vllm_deploy("gamma-server", {"app": "gamma"}, 1, ["--model", "made-up/g"])]},
            "statefulsets.apps": {"items": []},
            "services": {"items": [service("gamma-epp", {"app": "gamma-epp-v1"})]}}
    fake = ForbiddenPools({"delta-serving": DELTA, "solo-serving": solo},
                          forbidden={"delta-serving"}, routes=ROUTES)
    out = cd.find(ws, namespaces=["solo-serving", "delta-serving"], runner=fake,
                  environ=_kubeconfig(tmp_path))
    pairs = _pairs(fake.calls)
    # Both InferencePool reads, then the four types in both namespaces.
    assert pairs[:2] == [("delta-serving", "inferencepools"), ("solo-serving", "inferencepools")]
    for ns in ("delta-serving", "solo-serving"):
        assert [t for n, t in pairs[2:] if n == ns] == list(cd.DRAFT_TYPES)
    # One source only: the InferencePool that solo-serving did list is not
    # kept (an InferencePool entry carries its api_version and port).
    assert out["pools_from"] == "deployments"
    assert [p["name"] for p in out["pools"]] == ["delta-g1", "delta-g1-decode",
                                                 "gamma-inference-pool"]
    assert all(p["api_version"] == "" and p["port"] is None for p in out["pools"])
    assert out["fell_back"]["forbidden_in"] == ["delta-serving"]
    assert out["fell_back"]["namespaces"] == ["delta-serving", "solo-serving"]
    assert out["fell_back"]["note"] == (
        "Your account may not list InferencePools in delta-serving, so Ascender found the "
        "pools from the EPP deployments in delta-serving, solo-serving instead.")


@pytest.mark.parametrize("stderr,failed_to,match", [
    (NO_TYPE_ERR.format("inferencepools"), None, "no InferencePool type"),
    ("error: You must be logged in to the server (Unauthorized)", None, "login expired"),
    ("stopped after 60 seconds", "timeout", "timed out"),
    ("kubectl not found on PATH", "start", "could not start"),
    ("error: the connection to the server was refused", None, "kubectl failed"),
])
@pytest.mark.parametrize("namespaces", [[], ["delta-serving"]])
def test_no_fallback_on_any_other_failure(ws, tmp_path, stderr, failed_to, match, namespaces):
    class Fails(FakeKubectl):
        def __call__(self, argv, env, timeout):
            self.calls.append(list(argv))
            return kube.Result(tuple(argv), None if failed_to else 1, "", stderr, failed_to)
    fake = Fails({"delta-serving": DELTA}, routes=ROUTES)
    with pytest.raises(cd.DiscoverError, match=match) as got:
        cd.find(ws, namespaces=namespaces, runner=fake, environ=_kubeconfig(tmp_path))
    assert not isinstance(got.value, cd.NeedNamespaces)
    assert len(fake.calls) == 1 and "inferencepools" in fake.calls[0]
    assert not (ws / "cluster-discover" / "found.json").exists()


def test_forbidden_everywhere_lists_the_projects_and_stops(ws, tmp_path):
    fake = ForbiddenPools({"delta-serving": DELTA}, routes=ROUTES,
                          listing={"projects.project.openshift.io": PROJECTS})
    with pytest.raises(cd.NeedNamespaces) as got:
        cd.find(ws, runner=fake, environ=_kubeconfig(tmp_path))
    assert _pairs(fake.calls) == [("*", "inferencepools"),
                                  ("*", "projects.project.openshift.io")]
    assert got.value.namespaces == ["team-a", "team-b"]
    msg = str(got.value)
    assert "Forbidden" in msg and "team-a, team-b" in msg and "--namespace NS" in msg
    assert not (ws / "cluster-discover" / "found.json").exists()


def test_off_openshift_the_namespaces_are_listed_instead(ws, tmp_path):
    fake = ForbiddenPools({}, listing={"namespaces": {"items": [{"metadata": {"name": "x1"}}]}})
    with pytest.raises(cd.NeedNamespaces, match="x1") as got:
        cd.find(ws, runner=fake, environ=_kubeconfig(tmp_path))
    assert [c[4] for c in fake.calls[1:]] == list(kube.NAMESPACE_LIST_TYPES)
    assert got.value.namespaces == ["x1"]


def test_forbidden_everywhere_and_no_list_asks_the_owner(ws, tmp_path):
    fake = ForbiddenPools({}, listing={"namespaces": "Error from server (Forbidden): "
                                                    "namespaces is forbidden"})
    with pytest.raises(cd.NeedNamespaces, match="could not list the namespaces") as got:
        cd.find(ws, runner=fake, environ=_kubeconfig(tmp_path))
    assert got.value.namespaces is None and "Forbidden" in got.value.why
    # Nothing but the two lists was tried after the InferencePool read.
    assert _pairs(fake.calls) == [("*", "inferencepools"),
                                  ("*", "projects.project.openshift.io"), ("*", "namespaces")]


def test_a_fallback_that_reads_nothing_stops_and_names_both(ws, tmp_path):
    fake = ForbiddenPools({}, forbidden={"locked-serving"}, routes=ROUTES)
    with pytest.raises(cd.DiscoverError) as got:
        cd.find(ws, namespaces=["locked-serving"], runner=fake, environ=_kubeconfig(tmp_path))
    msg = str(got.value)
    assert "InferencePools in locked-serving (Forbidden)" in msg
    assert "nothing could be read from the EPP deployments either" in msg
    assert not (ws / "cluster-discover" / "found.json").exists()


def test_the_words_say_it_fell_back_right_after_the_context(ws, tmp_path):
    fake = ForbiddenPools({"delta-serving": DELTA},
                          forbidden={"delta-serving", "locked-serving"}, routes=ROUTES)
    out = cd.find(ws, namespaces=["delta-serving", "locked-serving"], runner=fake,
                  environ=_kubeconfig(tmp_path))
    words = cd.found_words(out)
    assert words[0].startswith("context ")
    assert words[1] == out["fell_back"]["note"]
    assert words[2].startswith("1. delta-serving/delta-g1:")
    assert words[3].startswith("2. delta-serving/delta-g1-decode:")
    assert words[4].startswith("  note: locked-serving: nothing could be read")
    assert words[-1].startswith("Prometheus: ")
    assert not any("no InferencePool was read" in w for w in words)


def _preview(ws, tmp_path, monkeypatch, capsys, *extra):
    from ascender import cli
    for k, v in _kubeconfig(tmp_path).items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(kube, "run_kubectl", _never)
    monkeypatch.setattr(kube, "subprocess_runner", _never)
    assert cli.main(["cluster", "discover", "find", "--workspace", str(ws), *extra]) == 0
    return capsys.readouterr().out


def test_the_preview_shows_the_fallback_reads_with_namespaces(ws, tmp_path, monkeypatch,
                                                              capsys):
    out = _preview(ws, tmp_path, monkeypatch, capsys, "--namespace", "team-a")
    assert "only if the InferencePool read answers Forbidden: these reads in each named " \
           "namespace instead" in out
    for t in cd.DRAFT_TYPES:
        assert f"--namespace team-a get {t} --output json" in out
    assert not any(t in out for t in kube.NAMESPACE_LIST_TYPES[:1])
    assert " get namespaces " not in out
    assert not (ws / "cluster-discover").exists()


def test_the_preview_shows_the_namespace_lists_without_namespaces(ws, tmp_path, monkeypatch,
                                                                  capsys):
    out = _preview(ws, tmp_path, monkeypatch, capsys)
    assert "to list the namespaces your account can reach (nothing else is read)" in out
    for t in kube.NAMESPACE_LIST_TYPES:
        assert f"--context {CTX} get {t} --output json" in out
    assert not any(t in out for t in cd.DRAFT_TYPES)
    # --from-deployments reads no InferencePool, so it has no fallback.
    out = _preview(ws, tmp_path, monkeypatch, capsys, "--from-deployments",
                   "--namespace", "team-a")
    assert "only if" not in out and "inferencepools" not in out

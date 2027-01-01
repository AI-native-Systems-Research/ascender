"""The kubectl collector (Phase 2): the allow-list, secrets, logs, inferred values.

A fake kubectl answers from canned JSON; it records every argv it gets, so
the tests prove that a refused call never reaches it. No network, and the
real kubectl is never started.
"""
from __future__ import annotations

import json
import shlex
from pathlib import Path
from typing import Any

import pytest

import detect_fakes as fk
from ascender.collect import collect, infer, kube, redact
from detectors.core import scope

CTX = "made-up/api-solo:6443/me"
SERVER = "https://api.solo.example.test:6443"
NS = "main-serving"
SETTINGS = kube.KubeSettings(context=CTX, server=SERVER, namespaces=(NS,))
FAKE_TOKEN = "sha256~CollectTestTokenAbCdEfGhIjKlMnOpQr0123"
HF = "hf_" + "A" * 30


# --------------------------------------------------------------------------- #
# The allow-list
# --------------------------------------------------------------------------- #


def base(verb: str, *rest: str, ns: str = NS, ctx: str = CTX) -> list[str]:
    return ["kubectl", "--context", ctx, "--namespace", ns, verb, *rest]


GOOD_GET = base("get", "pods", "--output", "json", "--request-timeout", "30s")
GOOD_LOGS = base("logs", "p-0", "--container", "vllm", "--tail", "2000", "--limit-bytes",
                 "1000000", "--timestamps", "--request-timeout", "30s")


def test_the_two_shapes_are_allowed():
    kube.check_argv(GOOD_GET, SETTINGS)
    kube.check_argv(GOOD_LOGS, SETTINGS)
    for t in kube.RESOURCE_TYPES:
        kube.get_argv(SETTINGS, NS, t)


BAD = {
    "verb apply": base("apply", "-f", "x.yaml"),
    "verb delete": base("delete", "pods", "--output", "json", "--request-timeout", "30s"),
    "verb edit": base("edit", "deployments.apps", "x"),
    "verb exec": base("exec", "p-0", "--", "sh"),
    "verb patch": base("patch", "pods", "p-0", "-p", "{}"),
    "verb scale": base("scale", "deployments.apps", "--replicas", "0"),
    "verb auth": base("auth", "can-i", "--list"),
    "verb config": base("config", "view", "--raw"),
    "verb port-forward": base("port-forward", "p-0", "8000"),
    "verb cp": base("cp", "p-0:/etc", "/tmp/x"),
    "verb describe": base("describe", "pods"),
    "secrets": base("get", "secrets", "--output", "json", "--request-timeout", "30s"),
    "secret": base("get", "secret", "--output", "json", "--request-timeout", "30s"),
    "Secrets": base("get", "Secrets", "--output", "json", "--request-timeout", "30s"),
    "secrets.v1": base("get", "secrets.v1", "--output", "json", "--request-timeout", "30s"),
    "pods,secrets": base("get", "pods,secrets", "--output", "json", "--request-timeout", "30s"),
    "serviceaccounts": base("get", "serviceaccounts", "--output", "json",
                            "--request-timeout", "30s"),
    "type nodes": base("get", "nodes", "--output", "json", "--request-timeout", "30s"),
    "type roles": base("get", "roles", "--output", "json", "--request-timeout", "30s"),
    "type all": base("get", "all", "--output", "json", "--request-timeout", "30s"),
    "namespace not declared": base("get", "pods", "--output", "json", "--request-timeout",
                                   "30s", ns="other-serving"),
    "another context": base("get", "pods", "--output", "json", "--request-timeout", "30s",
                            ctx="admin"),
    "all namespaces": base("get", "pods", "--output", "json", "--request-timeout", "30s",
                           "--all-namespaces"),
    "-A": base("get", "pods", "-A", "--output", "json", "--request-timeout", "30s"),
    "a selector": base("get", "pods", "-l", "a=b", "--output", "json",
                       "--request-timeout", "30s"),
    "yaml output": base("get", "pods", "--output", "yaml", "--request-timeout", "30s"),
    "a name": base("get", "pods", "p-0", "--output", "json", "--request-timeout", "30s"),
    "another kubeconfig": base("get", "pods", "--output", "json", "--request-timeout", "30s",
                               "--kubeconfig", "/tmp/x"),
    "not kubectl": ["oc", "--context", CTX, "--namespace", NS, "get", "pods", "--output",
                    "json", "--request-timeout", "30s"],
    "a shell": ["sh", "-c", "kubectl get pods"],
    "logs tail too long": base("logs", "p-0", "--container", "vllm", "--tail", "100000",
                               "--limit-bytes", "1000000", "--timestamps",
                               "--request-timeout", "30s"),
    "logs too many bytes": base("logs", "p-0", "--container", "vllm", "--tail", "2000",
                                "--limit-bytes", "99000000", "--timestamps",
                                "--request-timeout", "30s"),
    "logs follow": base("logs", "p-0", "--container", "vllm", "--tail", "2000",
                        "--limit-bytes", "1000000", "--follow", "--request-timeout", "30s"),
    "logs bad pod name": base("logs", "../etc", "--container", "vllm", "--tail", "2000",
                              "--limit-bytes", "1000000", "--timestamps",
                              "--request-timeout", "30s"),
    "logs all containers": base("logs", "p-0", "--all-containers", "--tail", "2000",
                                "--limit-bytes", "1000000", "--timestamps",
                                "--request-timeout", "30s"),
    "logs previous": base("logs", "p-0", "--container", "vllm", "--tail", "2000",
                          "--limit-bytes", "1000000", "--previous", "--request-timeout", "30s"),
}


#: The shape an IBM Cloud IAM `oc login` writes (issue #64): it holds '#'.
IAM_CTX = "default/c100-e-region-containers-cloud-example-test:31234/IAM#avery@example.com"


def test_an_iam_login_context_is_a_plain_context_name():
    s = kube.settings_from({"kubernetes": {"context": IAM_CTX, "server": SERVER}}, [NS])
    assert s.context == IAM_CTX
    assert kube.discovery_settings(IAM_CTX, SERVER).context == IAM_CTX
    argv = kube.get_argv(s, NS, "pods")
    assert argv[1:3] == ["--context", IAM_CTX]


@pytest.mark.parametrize("ctx,why", [
    ("-admin", "it starts with '-'"),
    ("#admin", "it starts with '#'"),
    ("my context", "it holds ' '"),
    ("ctx;rm", "it holds ';'"),
    ("ctx\n", "it holds '\\n'"),          # `$` alone would let a trailing newline in
    ("a" * 254, "254 characters long"),
])
def test_a_refused_context_says_why_and_how_to_rename_it(ctx, why):
    for call, label in ((lambda: kube.discovery_settings(ctx, SERVER), "context"),
                        (lambda: kube.settings_from(
                            {"kubernetes": {"context": ctx, "server": SERVER}}, [NS]),
                         "kubernetes.context")):
        with pytest.raises(kube.KubeSetupError) as e:
            call()
        msg = str(e.value)
        assert msg.startswith(f"{label} {ctx!r} is not a plain context name")
        assert why in msg
        assert "kubectl config rename-context" in msg and "nothing was read" in msg


class FakeKubectl:
    def __init__(self, answers: dict[tuple[str, ...], Any] | None = None):
        self.calls: list[list[str]] = []
        self.envs: list[dict[str, str]] = []
        self.answers = answers or {}

    def __call__(self, argv, env, timeout):
        self.calls.append(list(argv))
        self.envs.append(dict(env))
        verb = argv[5]
        key = (verb, argv[6]) if verb == "get" else (verb, argv[6], argv[8])
        a = self.answers.get(key, self.answers.get((verb, "*"), None))
        if callable(a):
            a = a(argv)
        if a is None:
            return kube.Result(tuple(argv), 1, "", "error: not in the fake", None)
        if isinstance(a, kube.Result):
            return a
        text = a if isinstance(a, str) else json.dumps(a)
        return kube.Result(tuple(argv), 0, text, "", None, 0.01)


@pytest.mark.parametrize("name", sorted(BAD))
def test_anything_else_is_refused_and_never_started(name):
    fake = FakeKubectl({("get", "*"): {"items": [{}]}})
    with pytest.raises(kube.NotAllowed):
        kube.run_kubectl(BAD[name], SETTINGS, runner=fake, environ={})
    assert fake.calls == []


def test_get_and_logs_builders_refuse_too():
    with pytest.raises(kube.NotAllowed):
        kube.get_argv(SETTINGS, NS, "secrets")
    with pytest.raises(kube.NotAllowed):
        kube.get_argv(SETTINGS, "kube-system", "pods")
    with pytest.raises(kube.NotAllowed):
        kube.logs_argv(SETTINGS, NS, "p-0", "vllm", tail=5000)


def test_the_list_never_names_secrets_and_is_the_one_agreed():
    assert not any(kube.NEVER.search(t) for t in kube.RESOURCE_TYPES)
    assert kube.RESOURCE_TYPES == (
        "pods", "deployments.apps", "statefulsets.apps",
        "leaderworkersets.leaderworkerset.x-k8s.io", "configmaps", "services",
        "httproutes.gateway.networking.k8s.io", "events", "inferencepools",
        "inferenceobjectives")
    assert kube.VERBS == ("get", "logs")


def test_the_child_gets_only_home_path_and_kubeconfig():
    fake = FakeKubectl({("get", "pods"): {"items": [{}]}})
    kube.run_kubectl(GOOD_GET, SETTINGS, runner=fake,
                     environ={"HOME": "/h", "PATH": "/bin", "KUBECONFIG": "/k",
                              "PROM_TOKEN": FAKE_TOKEN, "PROM_TOKEN_FILE": "/t"})
    assert fake.envs == [{"HOME": "/h", "PATH": "/bin", "KUBECONFIG": "/k"}]


def test_settings_need_a_kubernetes_block():
    with pytest.raises(kube.KubeSetupError, match="kubernetes"):
        kube.settings_from({"cluster_id": "x"}, [NS])
    s = kube.settings_from({"kubernetes": {"context": CTX, "server": SERVER + "/"}}, [NS, NS])
    assert s == SETTINGS


def _kubeconfig(tmp_path: Path, server: str = SERVER) -> dict[str, str]:
    p = tmp_path / "kubeconfig"
    p.write_text(json.dumps({
        "contexts": [{"name": CTX, "context": {"cluster": "c1", "user": "u1"}}],
        "clusters": [{"name": "c1", "cluster": {"server": server}}],
        "users": [{"name": "u1", "user": {"token": FAKE_TOKEN}}]}))
    return {"KUBECONFIG": str(p), "HOME": str(tmp_path), "PATH": "/bin"}


def test_a_context_pointing_elsewhere_reads_nothing(tmp_path, ws_cluster):
    env = _kubeconfig(tmp_path, server="https://api.other.example.test:6443")
    fake = FakeKubectl({("get", "*"): {"items": [{}]}})
    snap = tmp_path / "snap"
    snap.mkdir()
    out = collect.collect(snap, ws_cluster, SETTINGS, active_epps={}, runner=fake, environ=env)
    assert fake.calls == []
    assert {e["what"] for e in out.not_collected} == {"cluster-config", "logs", "versions"}
    assert all("points at" in e["why"] for e in out.not_collected)
    assert not (snap / "cluster-config").exists()


# --------------------------------------------------------------------------- #
# A full collection against the fake
# --------------------------------------------------------------------------- #


@pytest.fixture
def ws_cluster(tmp_path):
    return scope.load_cluster(fk.write_cluster(tmp_path / "c" / "cluster.yaml", fk.SINGLE))


def pod(name, role=None, epp=None, ready=True, containers=("vllm",), env=None):
    labels = {"llm-d.ai/guide": "main-prod"}
    if role:
        labels["llm-d.ai/role"] = role
    if epp:
        labels = {"app.kubernetes.io/name": epp}
    return {
        "kind": "Pod",
        "metadata": {"name": name, "labels": labels, "managedFields": [{"x": 1}],
                     "annotations": {redact.LAST_APPLIED: json.dumps({"env": FAKE_TOKEN})}},
        "spec": {"containers": [{"name": c, "image": f"reg.example.test/{c}:v1",
                                 "args": ["--hf-token", HF, "--tokenizer", "m",
                                          f"--api-key={FAKE_TOKEN}", "--max-num-batched-tokens",
                                          "8192"],
                                 "env": env or [
                                     {"name": "VLLM_LOGGING_LEVEL", "value": "INFO"},
                                     {"name": "HF_TOKEN", "value": HF},
                                     {"name": "SOME_SETTING", "value": "42"},
                                     {"name": "FROM_SECRET", "valueFrom": {"secretKeyRef": {
                                         "name": "s1", "key": "k1"}}}]}
                                for c in containers]},
        "status": {"phase": "Running",
                   "conditions": [{"type": "Ready", "status": "True" if ready else "False"}],
                   "containerStatuses": [{"name": c, "imageID": f"reg.example.test/{c}@sha256:"
                                          + "ab" * 32} for c in containers]},
    }


PODS = {"kind": "List", "items": [
    pod("main-decode-1", role="decode"), pod("main-decode-0", role="decode", ready=False),
    pod("main-prefill-0", role="prefill", containers=("vllm", "sidecar")),
    pod("main-epp-v4-abc", epp="main-epp-v4", containers=("epp",)),
    pod("main-epp-v3-abc", epp="main-epp-v3", containers=("epp",)),
]}
DEPLOYS = {"kind": "List", "items": [
    {"kind": "Deployment", "metadata": {"name": "main-epp-v4",
                                        "labels": {"app.kubernetes.io/name": "main-epp-v4"}},
     "spec": {"template": {"spec": {"containers": [{"name": "epp", "args": [
         "--pool-name", "main-prod", "--v", "4"]}]}}}},
    {"kind": "Deployment", "metadata": {"name": "main-epp-v99"},
     "spec": {"template": {"spec": {"containers": [{"name": "epp", "args": [
         "--pool-name=main-prod"]}]}}}},
]}
CMS = {"kind": "List", "items": [{"kind": "ConfigMap", "metadata": {"name": "epp-config"},
                                  "data": {"config.yaml": f"plugins: []\napiKey: {HF}\n",
                                           "auth-token": "abc12345"},
                                  "binaryData": {"blob": "AAAA"}}]}


def answers():
    log = (f"2026-11-17T23:00:00Z INFO started\n2026-11-17T23:00:01Z Authorization: Bearer "
           f"{FAKE_TOKEN}\n2026-11-17T23:00:02Z token={HF}\n")
    return {
        ("get", "pods"): PODS,
        ("get", "deployments.apps"): DEPLOYS,
        ("get", "configmaps"): CMS,
        ("get", "services"): {"items": []},                       # empty: not collected
        ("get", "inferencepools"): kube.Result((), 1, "", 'Error from server (Forbidden): '
                                               'inferencepools is forbidden', None),
        ("get", "inferenceobjectives"): kube.Result((), 1, "", "Error from server (Forbidden)",
                                                    None),
        ("get", "leaderworkersets.leaderworkerset.x-k8s.io"): kube.Result(
            (), 1, "", 'error: the server doesn\'t have a resource type "leaderworkersets"', None),
        ("get", "*"): {"kind": "List", "items": [{"kind": "Thing", "metadata": {"name": "t"}}]},
        ("logs", "*"): log,
        **{("logs", p, c): log for p in ("main-decode-1", "main-prefill-0", "main-epp-v4-abc")
           for c in ("vllm", "sidecar", "epp")},
    }


@pytest.fixture
def collected(tmp_path, ws_cluster):
    env = _kubeconfig(tmp_path)
    fake = FakeKubectl(answers())
    snap = tmp_path / "snap"
    (snap / "replies").mkdir(parents=True)
    (snap / "replies" / "replies.jsonl").write_text("")
    out = collect.collect(snap, ws_cluster, SETTINGS, active_epps={"main": ["main-epp-v4"]},
                          reviewed=frozenset({"VLLM_LOGGING_LEVEL"}), runner=fake, environ=env,
                          now=lambda: "2026-11-18T00:10:00Z")
    return snap, out, fake


def test_every_get_on_the_list_is_made_once_then_logs(collected):
    snap, out, fake = collected
    gets = [c[6] for c in fake.calls if c[5] == "get"]
    assert gets == list(kube.RESOURCE_TYPES)
    logs = sorted((c[6], c[8]) for c in fake.calls if c[5] == "logs")
    # one sample per component: the ready decode pod, the prefill pod (both
    # containers), the active EPP. Not the spare EPP, not the unready pod.
    assert logs == [("main-decode-1", "vllm"), ("main-epp-v4-abc", "epp"),
                    ("main-prefill-0", "sidecar"), ("main-prefill-0", "vllm")]
    assert len(fake.calls) == len(kube.RESOURCE_TYPES) + 4


def test_empty_and_forbidden_are_not_collected_never_zero(collected):
    snap, out, _ = collected
    why = {e["what"]: e["why"] for e in out.not_collected}
    assert why[f"cluster-config:{NS}/services"] == "empty reply"
    assert why[f"cluster-config:{NS}/leaderworkersets"] == "no such resource type on this cluster"
    assert out.forbidden == {"inferencepools": "Forbidden", "inferenceobjectives": "Forbidden"}
    assert not (snap / "cluster-config" / NS / "services.json").exists()
    assert (snap / "cluster-config" / NS / "pods.json").is_file()


def test_env_names_kept_values_withheld_unless_reviewed(collected):
    snap, _, _ = collected
    pods = json.loads((snap / "cluster-config" / NS / "pods.json").read_text())
    kept = redact.env_values_kept(pods)
    assert {n for n, _ in kept} == {"VLLM_LOGGING_LEVEL"}
    env = pods["items"][0]["spec"]["containers"][0]["env"]
    assert [e["name"] for e in env] == ["VLLM_LOGGING_LEVEL", "HF_TOKEN", "SOME_SETTING",
                                        "FROM_SECRET"]
    assert env[1]["value"] == env[2]["value"] == redact.WITHHELD
    assert env[3]["valueFrom"] == {"secretKeyRef": {"name": "s1", "key": "k1"}}
    args = pods["items"][0]["spec"]["containers"][0]["args"]
    assert args == ["--hf-token", redact.WITHHELD, "--tokenizer", "m",
                    f"--api-key={redact.WITHHELD}", "--max-num-batched-tokens", "8192"]
    meta = pods["items"][0]["metadata"]
    assert "managedFields" not in meta
    assert meta["annotations"][redact.LAST_APPLIED] == redact.WITHHELD
    cm = json.loads((snap / "cluster-config" / NS / "configmaps.json").read_text())["items"][0]
    assert cm["data"]["auth-token"] == redact.WITHHELD
    assert cm["binaryData"] == {"blob": redact.WITHHELD}
    assert HF not in cm["data"]["config.yaml"]


def test_no_token_pattern_in_any_file_written(collected):
    snap, _, _ = collected
    written = [p for p in snap.rglob("*") if p.is_file()]
    assert len(written) >= 8
    for p in written:
        text = p.read_text(encoding="utf-8", errors="replace")
        assert FAKE_TOKEN not in text and HF not in text, p
        assert redact.find_tokens(text) == [], p


def test_logs_are_capped_scrubbed_and_indexed(collected):
    snap, _, _ = collected
    index = json.loads((snap / "logs" / "index.json").read_text())
    assert {(e["component"], e["pod"], e["container"]) for e in index} == {
        ("decode", "main-decode-1", "vllm"), ("epp", "main-epp-v4-abc", "epp"),
        ("prefill", "main-prefill-0", "vllm"), ("prefill", "main-prefill-0", "sidecar")}
    assert all(e["collected"] and e["sample"] == collect.LOG_SAMPLE for e in index)
    text = (snap / "logs" / "main" / "decode" / "main-decode-1.vllm.log").read_text()
    assert "INFO started" in text and redact.REMOVED in text


def test_inferred_values_and_changes(collected):
    _, out, _ = collected
    by = {(x["what"], x.get("epp") or x.get("pool")): x for x in out.inferred}
    assert by[("epp_pool_name", "main-epp-v4")]["value"] == "main-prod"
    assert by[("pool_pods", "main")]["from"] == "label llm_d_ai_guide=main-prod"
    assert "main-decode-1" in by[("pool_pods", "main")]["value"]
    kinds = {c["kind"]: c for c in out.changes}
    assert "main-epp-v99" in kinds["undeclared_epp"]["message"]


def test_an_epp_name_used_in_two_namespaces_is_checked_against_its_own(tmp_path):
    """cluster.yaml may give two EPPs one name in two namespaces. Each EPP's
    --pool-name is checked against the pool of its own namespace, and the
    name in a third namespace is an EPP cluster.yaml does not declare."""
    c = scope.load_cluster(fk.write_cluster(tmp_path / "cluster.yaml", {
        "cluster_id": "acme",
        "pools": [{"id": "alpha", "namespace": "alpha-serving", "inference_pool": "alpha-pool"},
                  {"id": "beta", "namespace": "beta-serving", "inference_pool": "beta-pool"}],
        "epps": [{"name": "router-epp", "pool": "alpha", "role": "active"},
                 {"name": "router-epp", "pool": "beta", "role": "active"}]}))

    def changes(namespace, pool_name):
        deploy = {"items": [{"metadata": {"name": "router-epp"}, "spec": {"template": {
            "spec": {"containers": [{"name": "epp", "args": ["--pool-name", pool_name]}]}}}}]}
        return infer.changes(c, infer.epp_pool_names(deploy, c, namespace), namespace)

    assert changes("alpha-serving", "alpha-pool") == []
    assert changes("beta-serving", "beta-pool") == []
    assert [(x["kind"], x["pool_id"]) for x in changes("alpha-serving", "other-pool")] == [
        ("epp_pool_name_differs", "alpha")]
    undeclared = changes("gamma-serving", "alpha-pool")
    assert [x["kind"] for x in undeclared] == ["undeclared_epp"]
    assert undeclared[0]["message"].endswith("is not in cluster.yaml for this namespace")


def test_versions_hold_images_and_digests_and_say_what_is_missing(collected):
    snap, _, _ = collected
    v = json.loads((snap / "versions.json").read_text())
    dec = v["pools"]["main"]["decode"]
    assert dec == [{"container": "vllm", "image": "reg.example.test/vllm:v1",
                    "image_id": "reg.example.test/vllm@sha256:" + "ab" * 32}]
    assert "epp-spare" in v["pools"]["main"]
    assert v["epp_info"].startswith("not collected")
    assert v["build_labels"].startswith("not collected")


def test_the_call_log_holds_argv_and_outcome_never_output(collected):
    snap, out, fake = collected
    log = json.loads((snap / "collect.json").read_text())
    assert [c["argv"] for c in log["calls"]] == fake.calls
    assert "PodList" not in json.dumps(log) and "INFO started" not in json.dumps(log)


def test_an_expired_login_stops_every_later_call(tmp_path, ws_cluster):
    env = _kubeconfig(tmp_path)
    a = answers()
    a[("get", "deployments.apps")] = kube.Result((), 1, "", "error: You must be logged in to "
                                                 "the server (Unauthorized)", None)
    fake = FakeKubectl(a)
    snap = tmp_path / "snap"
    snap.mkdir()
    out = collect.collect(snap, ws_cluster, SETTINGS, active_epps={}, runner=fake, environ=env)
    assert [c[6] for c in fake.calls] == ["pods", "deployments.apps"]
    assert out.login_expired
    why = {e["what"]: e["why"] for e in out.not_collected}
    assert why[f"cluster-config:{NS}/configmaps"] == kube.LOGIN_EXPIRED
    assert why[f"cluster-config:{NS}/deployments"] == kube.LOGIN_EXPIRED


def test_a_reviewed_name_that_looks_secret_is_refused(tmp_path):
    (tmp_path / "collect.yaml").write_text("env_values: [VLLM_LOGGING_LEVEL, HF_TOKEN]\n")
    with pytest.raises(redact.ReviewedListError, match="HF_TOKEN"):
        redact.load_reviewed(tmp_path)
    (tmp_path / "collect.yaml").write_text("env_values: [VLLM_LOGGING_LEVEL]\n")
    assert redact.load_reviewed(tmp_path) == {"VLLM_LOGGING_LEVEL"}
    assert redact.load_reviewed(tmp_path / "none") == frozenset()


@pytest.mark.parametrize("name,secret", [
    ("HF_TOKEN", True), ("--hf-token", True), ("API_KEY", True), ("db.password", True),
    ("--tokenizer", False), ("--max-num-batched-tokens", False), ("VLLM_LOGGING_LEVEL", False),
    ("kv-transfer-config", False)])
def test_secret_names(name, secret):
    assert redact.is_secret_name(name) is secret


@pytest.mark.parametrize("script,kept", [
    ("exec vllm serve m --port 8000 --api-key avery-made-up-1 --tokenizer m",
     ["--port", "8000", "--tokenizer", "m"]),
    ("vllm serve m --hf-token=avery-made-up-1 --max-num-batched-tokens 8192",
     ["--max-num-batched-tokens", "8192"]),
    ('vllm serve m --api-key "avery made up 1" --port 1', ["--port", "1"]),
    ("vllm serve m \\\n  --api-key \\\n  avery-made-up-1 \\\n  --port 1", ["--port", "1"]),
    ("vllm serve m --api-key $(AVERY_KEY) && echo avery-done", ["&&", "echo", "avery-done"]),
])
def test_a_secret_flag_inside_a_shell_wrapper_is_withheld(script, kept):
    obj = {"kind": "Pod", "spec": {"containers": [
        {"name": "vllm", "command": ["/bin/sh", "-c"], "args": [script]}]}}
    out = redact.redact_object(obj)["spec"]["containers"][0]
    assert out["command"] == ["/bin/sh", "-c"]
    text = out["args"][0]
    assert "avery-made-up-1" not in text and "avery made up 1" not in text
    assert "AVERY_KEY" not in text
    words = shlex.split(text.replace("\\\n", " "))
    assert words[:3] == ["vllm", "serve", "m"] or words[:4] == ["exec", "vllm", "serve", "m"]
    flag = next(w for w in words if w.startswith(("--api-key", "--hf-token")))
    assert flag.endswith("=" + redact.WITHHELD) or \
        words[words.index(flag) + 1] == redact.WITHHELD
    for w in kept:
        assert w in words
    assert redact.redact_object(redact.redact_object(obj)) == redact.redact_object(obj)


def _inner_script(words: list[str]) -> list[str]:
    """The words of the script after `-c` (one shell deeper)."""
    return shlex.split(words[words.index("-c") + 1])


@pytest.mark.parametrize("script,depth", [
    ("sh -c 'exec vllm serve m --api-key avery-made-up-1 --port 1'", 1),
    ('sh -c "exec vllm serve m --api-key avery-made-up-1 --port 1"', 1),
    ("su vllm -c 'vllm serve m --api-key avery-made-up-1 --port 1'", 1),
    ("sh -c 'su vllm -c \"vllm serve m --api-key avery-made-up-1 --port 1\"'", 2),
    ('sh -c "su vllm -c \\"vllm serve m --api-key avery-made-up-1 --port 1\\" && echo ok"', 2),
])
def test_a_secret_flag_in_a_nested_shell_wrapper_is_withheld(script, depth):
    obj = {"kind": "Pod", "spec": {"containers": [
        {"name": "vllm", "command": ["/bin/sh", "-c"], "args": [script]}]}}
    once = redact.redact_object(obj)
    text = once["spec"]["containers"][0]["args"][0]
    assert "avery-made-up-1" not in text
    words = shlex.split(text)
    for _ in range(depth):
        words = _inner_script(words)
    start = words.index("vllm")
    assert words[start:] == ["vllm", "serve", "m", "--api-key", redact.WITHHELD, "--port", "1"]
    assert redact.redact_object(once) == once


@pytest.mark.parametrize("script", [
    """sh -c 'exec vllm serve m --hf-token '"'"'avery-made-up-1'"'"' --port 1'""",
    """sh -c 'exec vllm serve m --api-key '"'"'avery-made-up-1'"'"' --port 1'""",
    """sh -c 'exec vllm serve m --hf-token '\\''avery-made-up-1'\\'' --port 1'""",
    """sh -c 'exec vllm serve m --hf-token='"'"'avery-made-up-1'"'"' --port 1'""",
])
def test_a_secret_value_quoted_inside_single_quotes_is_withheld(script):
    """A single quote inside single quotes, as `'"'"'` or `'\\''`: the
    quoted parts joined are one word, so the value is still the flag's
    (issue 399)."""
    obj = {"kind": "Pod", "spec": {"containers": [
        {"name": "vllm", "command": ["/bin/sh", "-c"], "args": [script]}]}}
    once = redact.redact_object(obj)
    text = once["spec"]["containers"][0]["args"][0]
    assert "avery-made-up-1" not in text
    words = shlex.split(text)
    assert len(words) == len(shlex.split(script)) == 3
    inner = _inner_script(words)
    assert len(inner) == len(_inner_script(shlex.split(script)))
    flag = next(w for w in inner if w.startswith(("--api-key", "--hf-token")))
    assert flag.endswith("=" + redact.WITHHELD) or inner[inner.index(flag) + 1] == redact.WITHHELD
    assert inner[-2:] == ["--port", "1"]
    assert redact.redact_object(once) == once


def _redacted(script: str) -> str:
    obj = {"kind": "Pod", "spec": {"initContainers": [
        {"name": "init", "command": ["/bin/sh", "-c"], "args": [script]}], "containers": []}}
    once = redact.redact_object(obj)
    assert redact.redact_object(once) == once
    return once["spec"]["initContainers"][0]["args"][0]


@pytest.mark.parametrize("script", [
    "vllm serve m --hf-token '-x9-avery-made-up-1' --port 1",
    'vllm serve m --hf-token "-x9-avery-made-up-1" --port 1',
    "vllm serve m --hf-token '--avery-made-up-1' --port 1",
    "vllm serve m --hf-token -/avery-made-up-1 --port 1",
])
def test_a_secret_value_that_starts_with_a_dash_is_withheld(script):
    assert shlex.split(_redacted(script)) == [
        "vllm", "serve", "m", "--hf-token", redact.WITHHELD, "--port", "1"]


def test_a_quoted_script_that_starts_with_a_secret_flag_is_read_as_a_script():
    out = _redacted("run sh -c '--hf-token avery-made-up-1 --hf-token'")
    assert _inner_script(shlex.split(out)) == ["--hf-token", redact.WITHHELD, "--hf-token"]


def test_a_secret_in_a_probe_or_lifecycle_hook_is_withheld():
    secret = "avery-made-up-key"
    flag = ["/bin/probe", "--api-key", secret]
    script = ["sh", "-c", f"warm --port 1 --token {secret}"]
    headers = [{"name": "X-Api-Key", "value": secret}, {"name": "Authorization", "value": secret},
               {"name": "Accept", "value": "text/plain"}]
    c = {"name": "v",
         "livenessProbe": {"exec": {"command": list(flag)}},
         "readinessProbe": {"httpGet": {"path": "/health", "httpHeaders": headers}},
         "startupProbe": {"exec": {"command": list(script)}},
         "lifecycle": {"postStart": {"exec": {"command": list(script)}},
                       "preStop": {"httpGet": {"httpHeaders": [dict(h) for h in headers]}}}}
    out = redact.redact_object({"spec": {"containers": [c]}})
    assert secret not in json.dumps(out)
    got = out["spec"]["containers"][0]
    assert got["livenessProbe"]["exec"]["command"] == ["/bin/probe", "--api-key", redact.WITHHELD]
    assert got["lifecycle"]["postStart"]["exec"]["command"][2] == \
        f"warm --port 1 --token {shlex.quote(redact.WITHHELD)}"
    kept = got["readinessProbe"]["httpGet"]["httpHeaders"]
    assert [h["value"] for h in kept] == [redact.WITHHELD, redact.WITHHELD, "text/plain"]
    assert got["readinessProbe"]["httpGet"]["path"] == "/health"


def test_a_probe_with_no_secret_is_kept_as_it_is():
    probe = {"exec": {"command": ["sh", "-c", "curl -sf localhost:1/health --max-time 2"]},
             "periodSeconds": 5}
    c = {"name": "v", "readinessProbe": probe, "lifecycle": {"preStop": {"sleep": {"seconds": 1}}}}
    out = redact.redact_object({"spec": {"containers": [c]}})
    assert out["spec"]["containers"][0] == c


@pytest.mark.parametrize("line", [
    "INFO non-default args: {'model': 'm', 'api_key': ['avery-made-up-key', 'avery-key-two']}",
    "INFO args: Namespace(port=8000, api_key='avery-made-up-key', ssl_keyfile=None)",
    '{"api_key": "avery-made-up-key", "port": 8000}',
])
def test_a_quoted_secret_in_a_log_line_is_removed(line):
    out = redact.scrub_text(line)
    assert "avery" not in out and redact.REMOVED in out
    assert redact.scrub_text(out) == out
    assert "8000" in out or "'m'" in out


@pytest.mark.parametrize("line", [
    "VLLM_API_KEY=avery-made-up-key",
    "export HF_TOKEN=avery-made-up-key",
    "OPENAI_API_KEY: avery-made-up-key",
    "ADMIN_PASSWORD='avery-made-up-key'",
])
def test_a_secret_at_the_end_of_a_longer_name_is_removed(line):
    out = redact.scrub_text(line)
    assert "avery" not in out and redact.REMOVED in out
    assert redact.scrub_text(out) == out


@pytest.mark.parametrize("value", ["avery]made-up-tail", "[avery]made-up-tail", "avery-made-up]"])
@pytest.mark.parametrize("line", ["password={}", "ADMIN_PASSWORD='{}'", '{{"api_key": "{}"}}'])
def test_a_secret_with_a_bracket_in_it_is_removed_whole(line, value):
    out = redact.scrub_text(line.format(value))
    assert out == line.format(redact.REMOVED)
    assert redact.scrub_text(out) == out


@pytest.mark.parametrize("line", [
    "{{'model': 'm', 'api_key': {}}}",
    "Namespace(port=8000, api_key={})",
    "{{'args': {{'api_key': {}}}}}",
])
@pytest.mark.parametrize("value", ["['avery-made-up-key', 'avery-key-two']", "[avery]made)up-tail"])
def test_the_brackets_around_a_removed_list_are_kept(line, value):
    out = redact.scrub_text(line.format(value))
    assert out == line.format(redact.REMOVED)
    assert redact.scrub_text(out) == out


@pytest.mark.parametrize("name", ["Authorization", "Proxy-Authorization", "proxy-authorization",
                                  "Cookie", "Set-Cookie"])
def test_a_header_that_carries_a_login_is_withheld(name):
    probe = {"httpGet": {"path": "/health", "httpHeaders": [
        {"name": name, "value": "avery-made-up-key"}, {"name": "X-Session-Limit", "value": "5"}]}}
    out = redact.redact_object({"spec": {"containers": [{"name": "v", "readinessProbe": probe}]}})
    got = out["spec"]["containers"][0]["readinessProbe"]["httpGet"]["httpHeaders"]
    assert [h["value"] for h in got] == [redact.WITHHELD, "5"]


def test_a_secret_in_a_config_map_env_file_is_removed():
    cm = {"kind": "ConfigMap",
          "data": {"server.env": "VLLM_API_KEY=avery-made-up-key\nPORT=8000\n"}}
    out = redact.redact_object(cm)["data"]["server.env"]
    assert "avery" not in out and "PORT=8000" in out


def test_a_log_line_with_no_secret_name_is_kept():
    line = ("INFO args: Namespace(tokenizer='m', max_num_batched_tokens=8192, ssl_keyfile=None,"
            " secret_name=None, HF_TOKEN_FILE)")
    assert redact.scrub_text(line) == line


def test_a_flag_after_a_secret_flag_with_no_value_is_still_a_flag():
    assert _redacted("vllm serve m --hf-token --port 1") == "vllm serve m --hf-token --port 1"
    assert shlex.split(_redacted("vllm serve --hf-token --api-key=avery-made-up-1")) == [
        "vllm", "serve", "--hf-token", f"--api-key={redact.WITHHELD}"]


@pytest.mark.parametrize("script", [
    "cd $(dirname $0) && exec vllm serve m --port 1",
    "PORT=$(kubectl get svc x -o jsonpath={..port}) serve",
    "until curl -sf http://$(cat /etc/podinfo/ip); do sleep 1; done",
    'exec "$(which vllm)" serve "${NAME:-a b}" --port 1',
])
def test_a_command_substitution_with_a_space_is_kept_as_it_is(script):
    """It reads as itself however often it is split, so reading it again
    must stop."""
    assert _redacted(script) == script


@pytest.mark.parametrize("script", [
    "PORT=$(ask --api-key avery-made-up-1) serve m",
    'PORT="$(ask --api-key "avery-made-up-1 avery-made-up-2")" serve m',
])
def test_a_secret_flag_in_a_command_substitution_is_withheld(script):
    out = _redacted(script)
    assert "avery-made-up" not in out
    assert shlex.split(out)[-2:] == ["serve", "m"]


def test_a_quoted_word_beside_a_secret_keeps_the_script_s_words():
    """`'"'"'m'"'"'` is one word of the inner script: the redacted script
    splits into the same words, the value only withheld (issue 399)."""
    script = """sh -c 'exec vllm serve '"'"'m'"'"' --hf-token avery-made-up-1'"""
    text = redact._args([script])[0]
    assert "avery-made-up-1" not in text
    words = shlex.split(text)
    assert len(words) == 3
    assert _inner_script(words) == ["exec", "vllm", "serve", "m", "--hf-token", redact.WITHHELD]
    assert redact._args([text]) == [text]


def test_a_script_that_can_t_be_split_is_withheld_whole_when_it_names_a_secret():
    assert redact._args(["sh -c 'vllm serve m --api-key avery-made-up-1"]) == [redact.WITHHELD]
    kept = "echo 'not closed --port 1"
    assert redact._args([kept]) == [kept]


def test_a_quoted_value_with_no_secret_flag_is_kept_as_it_is():
    script = "sh -c 'exec vllm serve m --port 1 --tokenizer m' --name \"avery 1\""
    assert redact._args([script]) == [script]


def test_inline_secret_in_nested_script_keeps_the_rest():
    out = redact._args(["sh", "-c", "bash -c 'HF_TOKEN=avery-made-up-5 vllm serve m'"])
    assert "avery-made-up-5" not in out[2]
    assert "vllm serve m" in out[2]


def test_inline_secret_redaction_is_idempotent():
    obj = {"kind": "Pod", "spec": {"containers": [{
        "args": ["env", "VLLM_API_KEY=avery-made-up-1", "vllm", "serve", "m"],
        "command": ["sh", "-c", "bash -c 'HF_TOKEN=avery-made-up-2 vllm serve m'"],
    }]}}
    once = redact.redact_object(obj)
    twice = redact.redact_object(once)
    assert "avery-made-up-1" not in str(once)
    assert "avery-made-up-2" not in str(once)
    assert twice == once


def test_quoted_single_word_secret_assignments_are_redacted():
    for cmd in (
        "exec env 'HF_TOKEN=avery-quoted-1' vllm serve m",
        'exec env "HF_TOKEN=avery-quoted-2" vllm serve m',
    ):
        once = redact._args([cmd])[0]
        assert "avery-quoted-" not in once
        assert "vllm serve m" in once
        assert redact._args([once]) == [once]

    kept = "exec env 'CUDA_VISIBLE_DEVICES=0' vllm serve m"
    assert redact._args([kept]) == [kept]


@pytest.mark.parametrize("values,secret", [
    (["sh", "-c", "env 'MY_KEY=avery-first avery-second' vllm serve m"], "avery-second"),
    (["env", "MY_KEY=avery-first avery-second", "vllm", "serve", "m"], "avery-second"),
    (["sh", "-c", "HF_TOKEN=`echo avery-made-up-6` vllm serve m"], "avery-made-up-6"),
    (["sh", "-c", 'HF_TOKEN="`echo avery-made-up-7`" vllm serve m'], "avery-made-up-7"),
    (["sh", "-c", "HF_TOKEN+=avery-made-up-8 vllm serve m"], "avery-made-up-8"),
])
def test_rare_inline_secret_forms_are_withheld_whole(values, secret):
    pod = {"spec": {"containers": [{"name": "vllm", "command": values}]}}
    once = redact.scrub_all(redact.redact_object(pod, frozenset()))
    rendered = json.dumps(once)
    assert secret not in rendered
    assert "avery-first" not in rendered
    assert redact.WITHHELD in rendered
    assert "vllm" in rendered
    assert redact.scrub_all(redact.redact_object(once, frozenset())) == once


def test_a_quoted_assignment_after_dash_c_is_still_a_script():
    out = redact._args(["bash", "-c", "HF_TOKEN=avery-made-up-9 vllm serve m"])
    assert "avery-made-up-9" not in out[2]
    assert out[2].endswith(" vllm serve m")
    out = redact._args(["sh", "-c", "bash -lc 'HF_TOKEN=avery-made-up-9 vllm serve m'"])
    assert "avery-made-up-9" not in out[2]
    assert "vllm serve m" in out[2]


def test_membership_in_a_shared_namespace_uses_the_server_label(tmp_path):
    c = scope.load_cluster(fk.write_cluster(tmp_path / "cluster.yaml", fk.MULTI))
    pods = {"items": [
        {"metadata": {"name": "a0", "labels": {"llm-d.ai/guide": "alpha-prod"}}},
        {"metadata": {"name": "x0", "labels": {}}}]}
    got = infer.pod_pools(pods, c, "shared-serving")
    assert got["alpha"] == ["a0"] and got[""] == ["x0"] and got["beta"] == []


def _lone(tmp_path, server_label=None):
    pool = {"id": "alpha", "namespace": "shared-serving"}
    if server_label:
        pool["server_label"] = server_label
    return scope.load_cluster(fk.write_cluster(tmp_path / "cluster.yaml",
                                               {"cluster_id": "acme", "pools": [pool]}))


_TWO_APPS = {"items": [{"metadata": {"name": "alpha-0", "labels": {"app": "alpha"}}},
                       {"metadata": {"name": "beta-0", "labels": {"app": "beta"}}}]}


def test_a_pool_alone_in_cluster_yaml_with_a_server_label_gets_only_its_pods(tmp_path):
    c = _lone(tmp_path, {"name": "app", "value": "alpha"})
    got = infer.pod_pools(_TWO_APPS, c, "shared-serving")
    assert got["alpha"] == ["alpha-0"] and got[""] == ["beta-0"]
    m = infer.membership(_TWO_APPS, c, "shared-serving")
    assert m[0]["value"] == ["alpha-0"] and m[0]["from"] == "label app=alpha"


def test_a_pool_alone_in_its_namespace_without_a_label_gets_every_pod(tmp_path):
    c = _lone(tmp_path)
    assert infer.pod_pools(_TWO_APPS, c, "shared-serving")["alpha"] == ["alpha-0", "beta-0"]
    assert infer.membership(_TWO_APPS, c, "shared-serving")[0]["from"] == \
        "namespace (one pool in it)"


def test_a_shared_namespace_pool_without_a_label_takes_its_inference_pool_s_pods(tmp_path):
    # Two pools in one namespace, no server_label: each one's own
    # InferencePool says which pods are its. collect samples their logs,
    # lists their images, and does not say "no pods found".
    doc = {"cluster_id": "acme", "pools": [
        {"id": "alpha", "namespace": NS, "inference_pool": "alpha-pool"},
        {"id": "beta", "namespace": NS, "inference_pool": "beta-pool",
         "expected_servers": 1}],
        "epps": [{"name": "alpha-epp", "pool": "alpha", "role": "active"},
                 {"name": "beta-epp", "pool": "beta", "role": "active"}]}
    c = scope.load_cluster(fk.write_cluster(tmp_path / "c" / "cluster.yaml", doc))

    def server(name, app):
        p = pod(name)
        p["metadata"]["labels"] = {"app": app}
        return p
    pods = {"kind": "List", "items": [
        server("alpha-0", "alpha"), server("beta-0", "beta"),
        pod("alpha-epp-abc", epp="alpha-epp", containers=("epp",)),
        pod("beta-epp-abc", epp="beta-epp", containers=("epp",))]}
    ips = {"kind": "List", "items": [
        {"kind": "InferencePool", "metadata": {"name": f"{a}-pool"},
         "spec": {"selector": {"matchLabels": {"app": a}}}} for a in ("alpha", "beta")]}
    fake = FakeKubectl({**answers(), ("get", "pods"): pods, ("get", "inferencepools"): ips})
    snap = tmp_path / "snap"
    out = collect.collect(snap, c, SETTINGS, active_epps={}, runner=fake,
                          environ=_kubeconfig(tmp_path), now=lambda: "2026-11-18T00:10:00Z")
    logs = sorted((x[6], x[8]) for x in fake.calls if x[5] == "logs")
    assert ("alpha-0", "vllm") in logs and ("beta-0", "vllm") in logs
    got = {m["pool"]: m for m in out.inferred if m["what"] == "pool_pods"}
    assert got["alpha"]["value"] == ["alpha-0"] and got["beta"]["value"] == ["beta-0"]
    assert "InferencePool beta-pool: app=beta" in got["beta"]["from"]
    assert not [x for x in out.changes if x["kind"] == "pool_has_no_pods"]
    versions = json.loads((snap / "versions.json").read_text())
    assert sorted(versions["pools"]["beta"]) == ["epp", "other"]


def test_a_shared_namespace_pool_with_no_saved_inference_pool_still_has_no_pods(tmp_path):
    # Without a saved InferencePool nothing says which pods are the
    # pool's: none are taken, and the owner is still asked.
    c = scope.load_cluster(fk.write_cluster(tmp_path / "c" / "cluster.yaml", {
        "cluster_id": "acme", "pools": [
            {"id": "alpha", "namespace": NS, "inference_pool": "alpha-pool"},
            {"id": "beta", "namespace": NS, "inference_pool": "beta-pool",
             "expected_servers": 1}]}))
    out = collect.collect(tmp_path / "snap", c, SETTINGS, active_epps={},
                          runner=FakeKubectl(answers()), environ=_kubeconfig(tmp_path),
                          now=lambda: "2026-11-18T00:10:00Z")
    got = {m["pool"]: m["value"] for m in out.inferred if m["what"] == "pool_pods"}
    assert got == {"alpha": [], "beta": []}
    assert [x["pool_id"] for x in out.changes if x["kind"] == "pool_has_no_pods"] == ["beta"]


def test_the_kubernetes_block_never_reaches_the_snapshot_copy(tmp_path):
    from ascender.recorder import lists
    p = tmp_path / "cluster.yaml"
    p.write_text(json.dumps({"cluster_id": "solo", "prometheus": {"url": "https://p.example.test"},
                             "kubernetes": {"context": CTX, "server": SERVER},
                             "pools": [{"id": "main", "namespace": NS}]}))
    text = lists.cluster_names_text(p)
    assert "kubernetes" not in text and SERVER not in text and CTX not in text
    assert "main-serving" in text


# --------------------------------------------------------------------------- #
# The EPP's build info (decision R7)
# --------------------------------------------------------------------------- #


def _epp_info_reply(rows, ok=True):
    q = {"tool": "extra", "label": "versions.epp_info", "kind": "instant",
         "query": 'max by (namespace, pod, commit, build_ref) '
                  f'(llm_d_epp_info{{namespace="{NS}"}})'}
    body = {"status": "success", "data": {"resultType": "vector", "result": [
        {"metric": m, "value": [0, "1"]} for m in rows]}}
    return json.dumps({"question": q, "ok": ok, "body": body if ok else None,
                       "error": None if ok else "HTTP 503"}) + "\n"


def _collect_with(tmp_path, ws_cluster, replies_text):
    snap = tmp_path / "snap"
    (snap / "replies").mkdir(parents=True)
    (snap / "replies" / "replies.jsonl").write_text(replies_text)
    collect.collect(snap, ws_cluster, SETTINGS, active_epps={"main": ["main-epp-v4"]},
                    runner=FakeKubectl(answers()), environ=_kubeconfig(tmp_path),
                    now=lambda: "2026-11-18T00:10:00Z")
    return json.loads((snap / "versions.json").read_text())


def test_versions_show_each_epp_pods_build_info_beside_its_image(tmp_path, ws_cluster):
    v = _collect_with(tmp_path, ws_cluster, _epp_info_reply([
        {"namespace": NS, "pod": "main-epp-v4-abc", "commit": "c0ffee1", "build_ref": "v0.7.1"},
        {"namespace": NS, "pod": "main-epp-v3-abc", "commit": "0ld0ld0", "build_ref": "v0.6.0"},
        {"namespace": NS, "pod": "stray-epp-xyz", "commit": "1234567", "build_ref": "dev"}]))
    by = {r["pod"]: r for r in v["epp_info"]}
    assert by["main-epp-v4-abc"] == {"namespace": NS, "pod": "main-epp-v4-abc",
                                      "commit": "c0ffee1", "build_ref": "v0.7.1",
                                      "pool": "main", "component": "epp"}
    assert (by["main-epp-v3-abc"]["pool"], by["main-epp-v3-abc"]["component"]) == \
        ("main", "epp-spare")
    assert (by["stray-epp-xyz"]["pool"], by["stray-epp-xyz"]["component"]) == (None, None)
    assert v["pools"]["main"]["epp"][0]["image_id"].endswith("ab" * 32)   # the digest beside it


@pytest.mark.parametrize("text,why", [
    ("", "no saved reply asked"),
    (None, "failed"),
    ("empty", "came back empty"),
])
def test_missing_build_info_says_why_never_empty(tmp_path, ws_cluster, text, why):
    replies = {"": "", None: _epp_info_reply([], ok=False), "empty": _epp_info_reply([])}[text]
    v = _collect_with(tmp_path, ws_cluster, replies)
    assert isinstance(v["epp_info"], str) and v["epp_info"].startswith("not collected")
    assert why in v["epp_info"]


@pytest.mark.parametrize("field,values,secret", [
    ("command", ["sh", "-c", "VLLM_API_KEY=avery-made-up-1 exec vllm serve m --port 1"], "avery-made-up-1"),
    ("command", ["sh", "-c", "export HF_TOKEN=avery-made-up-2; vllm serve m"], "avery-made-up-2"),
    ("command", ["sh", "-c", "exec env OPENAI_API_KEY=avery-made-up-3 vllm serve m"], "avery-made-up-3"),
    ("args", ["env", "VLLM_API_KEY=avery-made-up-4", "vllm", "serve", "m"], "avery-made-up-4"),
])
def test_inline_shell_secret_assignments_are_withheld(field, values, secret):
    pod = {"spec": {"containers": [{"name": "vllm", field: values}]}}
    out = redact.scrub_all(redact.redact_object(pod, frozenset()))
    rendered = json.dumps(out)
    assert secret not in rendered
    assert redact.WITHHELD in rendered


def test_inline_shell_non_secret_assignment_is_kept():
    pod = {"spec": {"containers": [{"name": "vllm", "command": ["sh", "-c", "CUDA_VISIBLE_DEVICES=0 vllm serve m"]}]}}
    out = redact.scrub_all(redact.redact_object(pod, frozenset()))
    assert out["spec"]["containers"][0]["command"][2] == "CUDA_VISIBLE_DEVICES=0 vllm serve m"

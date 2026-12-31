"""The pool twin: the BLIS copy of one pool, built from a saved day
(ascender/sim/twin.py, `ascender sim twin`; issue #209, phase 3).

Everything is made up and lives under tmp_path: a workspace with pool
`pool-a` serving `model-x` on chip `chip-y`, a saved day's pod specs,
Deployments and ConfigMaps, a finding with a study folder, BLIS's field
list (tests/blis_fakes.py) and a fake `blis` that answers `catalog
resolve` and `run --check`. No real binary runs and no workspace is read.
The only processes are the fake's own, each waited for.
"""
from __future__ import annotations

import io
import json
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

import pytest
import yaml

from ascender import cli, inbox, study_tools
from ascender.cases import exits, stages, store
from ascender.sim import twin as T
from blis_fakes import FIELDS, ROUTER_CONFIG, facts_doc, make_fake_blis, pin_fake, write_facts

DAY, CASE = "2026-01-10", "pool-a-20260110-x"
NS = "ns-a"

#: More made-up fields, for the twin: a block and parallel setting, a
#: setting BLIS takes nowhere, one it derives, and a whole JSON setting.
EXTRA = [
    {"name": "block_size", "source": "config", "status": "modelled",
     "write_as": {"in": "engine", "path": "block_size"},
     "evidence": {"traces": ["made/up/six.json"]},
     "value_classes": {"type": "numeric", "covered_classes": [0, 1],
                       "thresholds": [{"closed": "above", "value": 32}]}},
    {"name": "tensor_parallel_size", "source": "config", "status": "modelled",
     "write_as": {"in": "pool.parallel", "path": "tp"},
     "evidence": {"traces": ["made/up/seven.json"]}},
    {"name": "served_model_name", "source": "config", "status": "proven_inert",
     "write_as": {"in": "none"}, "evidence": {"proof": "made/up/proof"}},
    {"name": "kv_transfer_config.kv_role", "source": "config", "status": "modelled",
     "write_as": {"in": "derived", "from": "pool.role"},
     "evidence": {"traces": ["made/up/eight.json"]}},
    {"name": "compilation_config.cudagraph_mode", "source": "config", "status": "modelled",
     "write_as": {"in": "engine", "path": "compilation_config.cudagraph_mode"},
     "evidence": {"traces": ["made/up/nine.json"]}},
]

CLUSTER = {"cluster_id": "c1",
           "pools": [{"id": "pool-a", "namespace": NS, "gpu_type": "chip-y-packed"}],
           "epps": [{"name": "pool-a-epp", "pool": "pool-a", "role": "active",
                     "since": None}]}

SERVE = ["vllm", "serve", "model-x", "--max-num-seqs", "64", "--block-size", "16",
         "--tensor-parallel-size", "2", "--api-server-count", "2", "--made-up-unmodelled", "3",
         "--made-up-new-flag", "1", "--api-key", "made-up-secret", "--served-model-name", "a",
         "--kv-offloading-size", "8", "--compilation-config",
         '{"cudagraph_mode": "PIECEWISE"}']


def _pod(name, role=None, args=None, phase="Running", app=None):
    labels = {"app": "pool-a"}
    if role:
        labels["llm-d.ai/role"] = role
    if app:
        labels["app.kubernetes.io/name"] = app
    c = ({"name": "router", "image": "made-up/router", "args": ["--config-file",
                                                                "/etc/epp/config.yaml"]}
         if app else {"name": "vllm", "image": "made-up/vllm", "command": args[:2],
                      "args": args[2:]})
    return {"metadata": {"name": name, "labels": labels},
            "spec": {"containers": [c], "nodeName": "node-1"}, "status": {"phase": phase}}


def _epp_deployment():
    return {"metadata": {"name": "pool-a-epp"},
            "spec": {"template": {"spec": {
                "containers": [{"name": "epp", "args": ["--config-file",
                                                        "/etc/epp/config.yaml"],
                                "volumeMounts": [{"name": "cfg", "mountPath": "/etc/epp"}]}],
                "volumes": [{"name": "cfg", "configMap": {"name": "epp-config"}}]}}}}


class Ws:
    def __init__(self, tmp: Path, monkeypatch, *, cluster=None, pods=None, day=DAY,
                 router=ROUTER_CONFIG):
        self.tmp = tmp
        self.ws = tmp / "ws"
        self.ws.mkdir()
        (self.ws / "cluster.yaml").write_text(yaml.safe_dump(cluster or CLUSTER))
        self.save_day(day, pods if pods is not None else [
            _pod("pool-a-vllm-5d9f-aaaaa", args=SERVE), _pod("pool-a-vllm-5d9f-bbbbb", args=SERVE),
            _pod("pool-a-vllm-5d9f-ccccc", args=SERVE, phase="Pending"),
            _pod("pool-a-epp-6c8d-ddddd", app="pool-a-epp")], router)
        q = store.LocalWorkQueue(self.ws)
        c = store.new_case(case_id=CASE, cluster_id="c1", pool_id="pool-a", namespace=NS,
                           title="Made-up finding", cause_label="x-cause",
                           baseline={"snapshot_id": DAY, "note": "made up"},
                           goal={"goal_id": "ttft-p95", "priority": 1, "why": None},
                           opened_by="test", opened_from="signals")
        c["studies"] = [{"slug": "s1", "path": "studies/s1"}]
        q.save(c)
        self.study = self.ws / "studies" / "s1"
        self.study.mkdir(parents=True)
        self.facts = facts_doc(fields=FIELDS + EXTRA)
        self.binary = make_fake_blis(tmp / "apparatus")
        pin_fake(monkeypatch, self.binary)
        self.log = tmp / "blis.log"
        monkeypatch.setenv("FAKE_BLIS_LOG", str(self.log))

    def save_day(self, day, pods, router=ROUTER_CONFIG):
        f = self.ws / "snapshots" / day / "cluster-config" / NS
        f.mkdir(parents=True)
        (f / "pods.json").write_text(json.dumps({"items": pods}))
        (f / "deployments.json").write_text(json.dumps({"items": [_epp_deployment()]}))
        (f / "configmaps.json").write_text(json.dumps({"items": [
            {"metadata": {"name": "epp-config"}, "data": {"config.yaml": router}}]}))

    def build(self, day=DAY):
        return T.build(self.ws, CASE, day, binary=self.binary, facts=self.facts, by="test")

    def case(self):
        return store.LocalWorkQueue(self.ws).get(CASE)

    def calls(self):
        if not self.log.exists():
            return []
        return [json.loads(x) for x in self.log.read_text().splitlines()]


@pytest.fixture
def w(tmp_path, monkeypatch):
    return Ws(tmp_path, monkeypatch)


def _scenario(twin):
    docs = list(yaml.safe_load_all((twin / T.SCENARIO).read_text()))
    return docs[0], docs[1]


def test_the_twin_of_a_colocated_pool(w):
    res = w.build()
    assert res["state"] == "built", res
    twin = w.study / "twin"
    sc, dep = _scenario(twin)
    assert sc["model"] == "model-x" and sc["engine"] == {"kind": "vllm"}
    # Two running servers, two GPUs each; the chip's catalog entry fixes 4
    # GPUs per node, so one node, which the scenario does not restate.
    assert sc["cluster"] == {"hardware": "chip-y-packed", "nodes": 1}
    assert "cost-model-fabric" not in sc["coefficients"]
    pool = dep["pools"][0]
    assert pool["role"] == "colocated"
    assert pool["parallel"] == {"tp": 2, "pp": 1, "dp": 1, "enable_expert_parallel": False}
    assert pool["engine"] == {"max_num_seqs": 64, "block_size": 16,
                              "compilation_config": {"cudagraph_mode": "PIECEWISE"}}
    assert dep["router"] == {"endpoint_picker_config": "router.yaml"}
    assert "offload" not in dep and "pd_transfer" not in dep
    assert (twin / T.ROUTER).read_text() == ROUTER_CONFIG
    assert json.loads((twin / T.FLAGS).read_text()) == {"--num-instances": 2,
                                                        "--api-server-count": 2}
    rec = json.loads((twin / T.RECORD).read_text())
    left = {x["arg"]: x["reason"] for x in rec["left_out"]}
    assert left == {"--made-up-unmodelled": T.NOT_MODELLED, "--made-up-new-flag": T.UNKNOWN,
                    "--api-key": T.REDACTED, "--served-model-name": T.NO_PLACE,
                    "--kv-offloading-size": T.OFFLOAD_REASON}
    assert "made-up-secret" not in (twin / T.RECORD).read_text()
    assert "made-up-secret" not in (twin / T.SCENARIO).read_text()
    assert rec["check"]["valid"] is True and rec["config_day"] == DAY
    assert rec["model"]["from"].startswith("the servers' args (positional")
    assert rec["chip"]["from"] == "cluster.yaml (`gpu_type`)"
    assert rec["servers"]["colocated"]["pods"] == ["pool-a-vllm-5d9f-aaaaa",
                                                   "pool-a-vllm-5d9f-bbbbb"]
    assert any("Pending" in n for n in rec["notes"])
    by_what = {v["what"]: v for v in rec["values"]}
    assert by_what["engine.max_num_seqs"]["from"].startswith(
        f"snapshots/{DAY}/cluster-config/{NS}/pods.json: pod pool-a-vllm-5d9f-aaaaa")
    assert by_what["parallel.pp"]["from"].startswith("vLLM's default")
    assert rec["router"]["epps"] == ["pool-a-epp"]
    assert rec["blis"]["binary_sha256"] == w.facts["binary_sha256"]
    # BLIS was asked for the model and chip, then checked the twin.
    calls = w.calls()
    assert calls[0][:4] == ["catalog", "resolve", "--model", "model-x"]
    assert calls[1][:4] == ["catalog", "resolve", "--chip", "chip-y-packed"]
    assert calls[-1][:5] == ["run", "--scenarios", str(twin), "--scenario", "scenario.yaml"]
    assert calls[-1][-1] == "--check"


def test_a_twin_of_more_than_one_node_asks_the_owner_for_the_fabric(tmp_path, monkeypatch):
    # chip-y's catalog entry leaves GPUs per node open: they come from the
    # parallel widths (one 2-GPU server per node), so two nodes, and BLIS
    # needs the fabric, which the saved config does not hold.
    cl = json.loads(json.dumps(CLUSTER))
    cl["pools"][0]["gpu_type"] = "chip-y"
    w = Ws(tmp_path, monkeypatch, cluster=cl)
    res = w.build()
    assert res["state"] == "asked" and res["key"] == "twin:fabric"
    assert "2 nodes" in res["question"]
    stages.supply_value(w.ws, CASE, key="twin:fabric", choice="supply", who="Avery",
                        source="chat", value="made-up-fabric")
    res = w.build()
    assert res["state"] == "built", res
    sc, dep = _scenario(w.study / "twin")
    assert sc["cluster"] == {"hardware": "chip-y", "fabric": "made-up-fabric", "nodes": 2,
                             "gpus_per_node": 2}
    assert sc["coefficients"][-1] == "cost-model-fabric"
    assert dep["pools"][0]["nodes"] == 2
    assert res["record"]["gpus_per_node"]["from"] == "the parallel widths (one server's GPUs)"


def test_a_missing_gpu_type_asks_the_owner_one_question(tmp_path, monkeypatch):
    cl = json.loads(json.dumps(CLUSTER))
    del cl["pools"][0]["gpu_type"]
    w = Ws(tmp_path, monkeypatch, cluster=cl)
    res = w.build()
    assert res["state"] == "asked" and res["key"] == "twin:chip"
    assert "gpu_type" in res["question"]
    assert not (w.study / "twin").exists()
    case = w.case()
    b = [x for x in case["blind_spots"] if x["key"] == "twin:chip"]
    assert len(b) == 1 and b[0]["item_id"] == res["item"]
    item = inbox.find_item(w.ws, res["item"])
    assert item["kind"] == "blind-spot" and item["case_id"] == CASE
    # Asked once: the next run waits on the same question.
    again = w.build()
    assert again["state"] == "waits" and again["item"] == res["item"]
    assert len([x for x in w.case()["blind_spots"] if x["key"] == "twin:chip"]) == 1
    # The owner gives a catalog name; the next run uses it.
    stages.supply_value(w.ws, CASE, key="twin:chip", choice="supply", who="Avery",
                        source="chat", value="chip-y-packed")
    done = w.build()
    assert done["state"] == "built"
    assert done["record"]["chip"]["from"] == "the owner (twin:chip)"
    assert inbox.find_item(w.ws, res["item"])["kind"] == "blind-spot"


def test_the_owner_s_unknown_stops_the_twin(tmp_path, monkeypatch):
    cl = json.loads(json.dumps(CLUSTER))
    del cl["pools"][0]["gpu_type"]
    w = Ws(tmp_path, monkeypatch, cluster=cl)
    assert w.build()["state"] == "asked"
    stages.supply_value(w.ws, CASE, key="twin:chip", choice="unknown", who="Avery",
                        source="chat")
    with pytest.raises(T.TwinError, match="nobody can tell the twin's chip"):
        w.build()


def test_a_model_the_catalog_does_not_have_is_asked_never_guessed(tmp_path, monkeypatch):
    other = [x if x != "model-x" else "example-org/Unknown-Model" for x in SERVE]
    w = Ws(tmp_path, monkeypatch, pods=[_pod("pool-a-vllm-5d9f-aaaaa", args=other)])
    res = w.build()
    assert res["state"] == "asked" and res["key"] == "twin:model"
    assert "example-org/Unknown-Model" in res["question"] and "made-up: no entry" in \
        res["question"]
    # A name the owner gives that BLIS does not have either is refused.
    stages.supply_value(w.ws, CASE, key="twin:model", choice="supply", who="Avery",
                        source="chat", value="not-in-the-catalog")
    with pytest.raises(T.TwinError, match="not in BLIS's catalog"):
        w.build()
    stages.supply_value(w.ws, CASE, key="twin:model", choice="supply", who="Avery",
                        source="chat", value="model-x")
    res = w.build()
    assert res["state"] == "built" and res["record"]["model"]["from"] == \
        "the owner (twin:model)"


def test_a_model_blis_refuses_is_asked(tmp_path, monkeypatch):
    other = [x if x != "model-x" else "made-up-twice" for x in SERVE]
    w = Ws(tmp_path, monkeypatch, pods=[_pod("pool-a-vllm-5d9f-aaaaa", args=other)])
    res = w.build()
    assert res["state"] == "asked" and "2 catalog entries" in res["question"]


def test_model_names_reads_the_repo_from_a_local_path():
    assert T.model_names("/cache/hub/models--example-org--Model-X/snapshots/0a1b") == [
        "/cache/hub/models--example-org--model-x/snapshots/0a1b",
        "example-org/Model-X", "example-org/model-x"]
    assert T.model_names("/mnt/example-org/Model-X") == [
        "/mnt/example-org/model-x", "example-org/Model-X", "example-org/model-x",
        "Model-X", "model-x"]
    # A repo name is only lowercased: its parts are not read as a path.
    assert T.model_names("Example-Org/Model-X") == ["example-org/model-x"]
    assert T.model_names("model-x") == []


@pytest.mark.parametrize("path, name", [
    ("/cache/hub/models--example-org--Model-X/snapshots/0a1b", "example-org/Model-X"),
    ("/mnt/models/Model-X", "model-x"),
])
def test_a_model_loaded_from_a_local_path_is_found_by_its_repo_name(tmp_path, monkeypatch,
                                                                    path, name):
    # #252 item 6: the server loads the model from a path; the catalog knows it
    # by its repo name, so the twin is built without asking the owner.
    other = [x if x != "model-x" else path for x in SERVE]
    w = Ws(tmp_path, monkeypatch, pods=[_pod("pool-a-vllm-5d9f-aaaaa", args=other)])
    res = w.build()
    assert res["state"] == "built"
    rec = res["record"]["model"]
    assert rec["identity"] == "model-x" and rec["name"] == name
    assert rec["from"].startswith("the servers' args (positional")
    assert rec["from"].endswith(f", read as {name}")
    asked = [c[3] for c in w.calls() if c[:3] == ["catalog", "resolve", "--model"]]
    assert asked[0] == path and asked[-1] == name


def test_a_local_path_the_catalog_has_no_name_for_is_asked_with_the_names_tried(
        tmp_path, monkeypatch):
    other = [x if x != "model-x" else "/mnt/example-org/Unknown-Model" for x in SERVE]
    w = Ws(tmp_path, monkeypatch, pods=[_pod("pool-a-vllm-5d9f-aaaaa", args=other)])
    res = w.build()
    assert res["state"] == "asked" and res["key"] == "twin:model"
    assert "It also tried" in res["question"]
    assert "example-org/Unknown-Model, example-org/unknown-model" in res["question"]
    assert "unknown-model, and found none of them" in res["question"]


def test_chip_names_reads_a_gpu_product_name():
    assert T.chip_names("NVIDIA-H100-80GB-HBM3") == [
        "nvidia-h100-80gb-hbm3", "h100-80gb-hbm3", "h100-80gb", "h100"]
    assert T.chip_names("Tesla-T4") == ["tesla-t4", "t4"]
    assert T.chip_names("h100") == []


def test_a_gpu_product_name_is_found_by_its_short_catalog_name(tmp_path, monkeypatch):
    # #252 item 7: cluster.yaml holds the node label's product name; the
    # catalog knows the short name, so the twin is built without asking.
    cl = json.loads(json.dumps(CLUSTER))
    cl["pools"][0]["gpu_type"] = "NVIDIA-chip-y-packed-80GB"
    w = Ws(tmp_path, monkeypatch, cluster=cl)
    res = w.build()
    assert res["state"] == "built"
    rec = res["record"]["chip"]
    assert rec["identity"] == "chip-y-packed" and rec["name"] == "chip-y-packed"
    assert rec["from"] == "cluster.yaml (`gpu_type`), read as chip-y-packed"
    asked = [c[3] for c in w.calls() if c[:3] == ["catalog", "resolve", "--chip"]]
    assert asked == ["NVIDIA-chip-y-packed-80GB", "nvidia-chip-y-packed-80gb",
                     "chip-y-packed-80gb", "chip-y-packed"]


def test_a_gpu_product_name_the_catalog_has_no_name_for_is_asked_with_the_names_tried(
        tmp_path, monkeypatch):
    cl = json.loads(json.dumps(CLUSTER))
    cl["pools"][0]["gpu_type"] = "NVIDIA-Unknown-9"
    w = Ws(tmp_path, monkeypatch, cluster=cl)
    res = w.build()
    assert res["state"] == "asked" and res["key"] == "twin:chip"
    assert "It also tried nvidia-unknown-9, unknown-9, unknown, and found none" in \
        res["question"]


def test_no_model_anywhere_asks(tmp_path, monkeypatch):
    args = ["vllm", "serve", "--max-num-seqs", "8"]
    w = Ws(tmp_path, monkeypatch, pods=[_pod("pool-a-vllm-5d9f-aaaaa", args=args)])
    res = w.build()
    assert res["state"] == "asked" and res["key"] == "twin:model"
    assert "neither the servers' args nor cluster.yaml" in res["question"]


def test_a_prefill_decode_pool(tmp_path, monkeypatch):
    kv = '{"kv_connector": "MadeUpConnector", "kv_role": "kv_both"}'
    base = ["vllm", "serve", "model-x", "--block-size", "16", "--kv-transfer-config", kv]
    pods = [_pod("pool-a-prefill-5d9f-aaaaa", role="prefill", args=base),
            _pod("pool-a-decode-7a1b-aaaaa", role="decode", args=base + ["--max-num-seqs", "8"]),
            _pod("pool-a-decode-7a1b-bbbbb", role="decode", args=base + ["--max-num-seqs", "8"]),
            _pod("pool-a-epp-6c8d-ddddd", app="pool-a-epp")]
    w = Ws(tmp_path, monkeypatch, pods=pods)
    # Each role's pool has its own node, so two nodes: the fabric is asked.
    assert w.build()["key"] == "twin:fabric"
    stages.supply_value(w.ws, CASE, key="twin:fabric", choice="supply", who="Avery",
                        source="chat", value="made-up-fabric")
    res = w.build()
    assert res["state"] == "built", res
    sc, dep = _scenario(w.study / "twin")
    assert sc["cluster"]["nodes"] == 2
    assert [(p["role"], p["nodes"]) for p in dep["pools"]] == [("prefill", 1), ("decode", 1)]
    assert dep["pd_transfer"] == {"connector": "MadeUpConnector"}
    assert dep["pools"][1]["engine"] == {"block_size": 16, "max_num_seqs": 8}
    assert json.loads((w.study / "twin" / T.FLAGS).read_text()) == {
        "--num-instances": 3, "--prefill-instances": 1, "--decode-instances": 2}
    left = {(x["role"], x["field"]): x["reason"] for x in res["record"]["left_out"]}
    assert left[("decode", "kv_transfer_config.kv_role")] == T.NO_PLACE


def test_a_colocated_pool_s_kv_connector_waits_for_question_5(tmp_path, monkeypatch):
    kv = '{"kv_connector": "MadeUpOffloadConnector"}'
    args = ["vllm", "serve", "model-x", "--kv-transfer-config", kv]
    w = Ws(tmp_path, monkeypatch, pods=[_pod("pool-a-vllm-5d9f-aaaaa", args=args)])
    res = w.build()
    left = res["record"]["left_out"]
    assert [(x["field"], x["reason"]) for x in left] == [
        ("kv_transfer_config.kv_connector", T.OFFLOAD_REASON)]
    assert "offload" not in _scenario(w.study / "twin")[1]


def test_a_pool_of_decode_servers_with_one_profile_is_colocated(tmp_path, monkeypatch):
    # llm-d's usual layout: only a decode Deployment, and one scheduling
    # profile in the EPP config (ROUTER_CONFIG has one), so no P/D split.
    pods = [_pod(f"pool-a-decode-7a1b-{x * 5}", role="decode", args=SERVE) for x in "abcd"]
    w = Ws(tmp_path, monkeypatch, pods=pods + [_pod("pool-a-epp-6c8d-ddddd", app="pool-a-epp")])
    stages.supply_value(w.ws, CASE, key="twin:fabric", choice="supply", who="Avery",
                        source="chat", value="made-up-fabric")
    res = w.build()
    assert res["state"] == "built", res
    _sc, dep = _scenario(w.study / "twin")
    assert [p["role"] for p in dep["pools"]] == ["colocated"] and "pd_transfer" not in dep
    assert json.loads((w.study / "twin" / T.FLAGS).read_text())["--num-instances"] == 4
    rec = res["record"]
    assert rec["servers"]["colocated"]["role_label"] == "decode"
    assert any("no prefill/decode split" in n for n in rec["notes"])

def test_decode_servers_with_two_profiles_are_refused(tmp_path, monkeypatch):
    two = ROUTER_CONFIG + "- name: prefill\n  plugins:\n  - pluginRef: picker-a\n"
    pods = [_pod("pool-a-decode-7a1b-aaaaa", role="decode", args=SERVE),
            _pod("pool-a-epp-6c8d-ddddd", app="pool-a-epp")]
    w = Ws(tmp_path, monkeypatch, pods=pods, router=two)
    with pytest.raises(T.TwinError, match="only decode servers"):
        w.build()
    (tmp_path / "two").mkdir()
    w2 = Ws(tmp_path / "two", monkeypatch,
            pods=[_pod("pool-a-prefill-7a1b-aaaaa", role="prefill", args=SERVE)])
    with pytest.raises(T.TwinError, match="only prefill servers"):
        w2.build()

def test_a_pod_that_runs_two_vllm_servers_is_refused(tmp_path, monkeypatch):
    pod = _pod("pool-a-vllm-5d9f-aaaaa", args=SERVE)
    second = dict(pod["spec"]["containers"][0], name="vllm-2")
    pod["spec"]["containers"].append(second)
    w = Ws(tmp_path, monkeypatch, pods=[pod])
    with pytest.raises(T.TwinError, match="runs 2 vLLM servers .*one server per pod"):
        w.build()
    script = {"name": "vllm", "command": ["/bin/sh", "-c"],
              "args": ["vllm serve model-x --port 8000 &\nvllm serve model-x --port 8001\n"]}
    pod2 = {"metadata": {"name": "pool-a-vllm-5d9f-bbbbb", "labels": {"app": "pool-a"}},
            "spec": {"containers": [script]}, "status": {"phase": "Running"}}
    (tmp_path / "two").mkdir()
    w2 = Ws(tmp_path / "two", monkeypatch, pods=[pod2])
    with pytest.raises(T.TwinError, match="runs 2 vLLM servers"):
        w2.build()

def test_a_shell_wrapped_server_s_filled_in_values_are_unknown(tmp_path, monkeypatch):
    def pod(script):
        c = {"name": "vllm", "command": ["/bin/sh", "-c"], "args": [script]}
        return {"metadata": {"name": "pool-a-vllm-5d9f-aaaaa", "labels": {"app": "pool-a"}},
                "spec": {"containers": [c]}, "status": {"phase": "Running"}}

    script = ("exec vllm serve model-x \\\n --max-num-seqs ${MADE_UP_SEQS} \\\n"
              " --block-size 16 \\\n --tensor-parallel-size 2\necho done")
    w = Ws(tmp_path, monkeypatch, pods=[pod(script)])
    res = w.build()
    assert res["state"] == "built", res
    _sc, dep = _scenario(w.study / "twin")
    assert dep["pools"][0]["engine"] == {"block_size": 16}
    assert dep["pools"][0]["parallel"]["tp"] == 2
    left = {x["arg"]: x for x in res["record"]["left_out"]}
    assert set(left) == {"--max-num-seqs"} and left["--max-num-seqs"]["reason"] == T.UNKNOWN
    assert "$NAME" in left["--max-num-seqs"]["why"]
    # A parallel width the shell fills in is never taken as vLLM's default.
    (tmp_path / "two").mkdir()
    w2 = Ws(tmp_path / "two", monkeypatch,
            pods=[pod(script.replace("--tensor-parallel-size 2", "--tensor-parallel-size $TP"))])
    with pytest.raises(T.TwinError, match=r"--tensor-parallel-size is '\$TP'"):
        w2.build()

def test_a_secret_inside_a_json_arg_is_never_kept(tmp_path, monkeypatch):
    kv = ('{"kv_connector": "MadeUpOffloadConnector", '
          '"kv_connector_extra_config": {"api_key": "made-up-secret", "made_up": 1}}')
    args = ["vllm", "serve", "model-x", "--kv-transfer-config", kv]
    w = Ws(tmp_path, monkeypatch, pods=[_pod("pool-a-vllm-5d9f-aaaaa", args=args)])
    res = w.build()
    assert res["state"] == "built", res
    text = (w.study / "twin" / T.RECORD).read_text()
    assert "made-up-secret" not in text
    assert "made-up-secret" not in (w.study / "twin" / T.SCENARIO).read_text()
    left = {x["field"]: x for x in res["record"]["left_out"]}
    assert left["kv_transfer_config.kv_connector_extra_config.api_key"]["reason"] == T.REDACTED
    assert "value" not in left["kv_transfer_config.kv_connector_extra_config.api_key"]
    # Each row holds its own piece's value, not the whole arg.
    assert left["kv_transfer_config.kv_connector"]["value"] == "MadeUpOffloadConnector"
    assert left["kv_transfer_config.kv_connector_extra_config.made_up"]["value"] == 1

def test_servers_of_one_role_that_disagree_are_refused(tmp_path, monkeypatch):
    pods = [_pod("pool-a-vllm-5d9f-aaaaa", args=SERVE),
            _pod("pool-a-vllm-7e2c-bbbbb", args=SERVE[:3] + ["--max-num-seqs", "8"])]
    w = Ws(tmp_path, monkeypatch, pods=pods)
    with pytest.raises(T.Unfit, match="do not all run the same vLLM command line"):
        w.build()
    # A pool that can't be a twin is recorded in the study: the reason is the
    # round's answer (cases/exits.twin_failed), not a step to try again.
    rec = T.read_unfit(w.study)
    assert (rec["box"], rec["day"], rec["case_id"]) == ("twin", DAY, CASE)
    assert "do not all run the same vLLM command line" in rec["why"]
    _facts_env(w, monkeypatch)
    code, _out, err = run_cli(w)
    assert code == 1 and "round's answer" in err and "stuck" not in err
    # Once a twin is built, the record goes.
    (tmp_path / "again").mkdir()
    w2 = Ws(tmp_path / "again", monkeypatch)
    (w2.study / T.UNFIT).write_text((w.study / T.UNFIT).read_text())
    assert w2.build()["state"] == "built" and T.read_unfit(w2.study) is None


#: Two pools in one namespace, neither with a server_label (issue #252).
SHARED = {"cluster_id": "c1",
          "pools": [{"id": "pool-a", "namespace": NS, "gpu_type": "chip-y-packed",
                     "inference_pool": "ip-a"},
                    {"id": "pool-b", "namespace": NS, "inference_pool": "ip-b"}],
          "epps": [{"name": "pool-a-epp", "pool": "pool-a", "role": "active",
                    "since": None}]}


def _ips(b_selector=None):
    def ip(name, sel):
        return {"metadata": {"name": name, "namespace": NS},
                "spec": {"selector": {"matchLabels": sel}}}
    return {"items": [ip("ip-a", {"app": "pool-a"}), ip("ip-b", b_selector or {"app": "pool-b"})]}


def _shared_pods():
    pod_b = _pod("pool-b-vllm-1a2b-eeeee", args=SERVE)
    pod_b["metadata"]["labels"] = {"app": "pool-b"}
    return [_pod("pool-a-vllm-5d9f-aaaaa", args=SERVE), _pod("pool-a-vllm-5d9f-bbbbb", args=SERVE),
            pod_b, _pod("pool-a-epp-6c8d-ddddd", app="pool-a-epp")]


def _shared_cluster(tmp_path):
    from detectors.core import scope
    f = tmp_path / "cluster.yaml"
    f.write_text(yaml.safe_dump(SHARED))
    c = scope.load_cluster(f)
    return c, c.pool("pool-a")


def test_a_shared_pool_without_a_server_label_takes_its_inference_pool_s_pods(tmp_path):
    cluster, pool = _shared_cluster(tmp_path)
    roles, notes = T.servers({"items": _shared_pods()}, cluster, pool, "pods.json",
                             inference_pools=_ips())
    assert list(roles) == ["colocated"]
    assert roles["colocated"]["pods"] == ["pool-a-vllm-5d9f-aaaaa", "pool-a-vllm-5d9f-bbbbb"]
    assert any("declares no server_label" in n and "InferencePool ip-a: app=pool-a" in n
               for n in notes), notes


def test_without_a_saved_inference_pool_the_refusal_says_the_label_is_missing(tmp_path):
    cluster, pool = _shared_cluster(tmp_path)
    with pytest.raises(T.TwinError) as e:
        T.servers({"items": _shared_pods()}, cluster, pool, "pods.json")
    assert "no running vLLM server of pool pool-a" in str(e.value)
    assert "declares no server_label" in str(e.value)


def test_a_pod_two_inference_pools_select_is_left_out(tmp_path):
    cluster, pool = _shared_cluster(tmp_path)
    pods = _shared_pods()
    pods[1]["metadata"]["labels"]["tier"] = "both"
    roles, _notes = T.servers({"items": pods}, cluster, pool, "pods.json",
                              inference_pools=_ips({"tier": "both"}))
    assert roles["colocated"]["pods"] == ["pool-a-vllm-5d9f-aaaaa"]


def _lone_cluster(tmp_path, server_label=None):
    """pool-a alone in cluster.yaml for its namespace, which also holds
    pool-b's pods: an InferencePool the owner did not pick (issue #351)."""
    from detectors.core import scope
    doc = {"cluster_id": "c1", "pools": [dict(SHARED["pools"][0])], "epps": SHARED["epps"]}
    if server_label:
        doc["pools"][0]["server_label"] = server_label
    f = tmp_path / "cluster.yaml"
    f.write_text(yaml.safe_dump(doc))
    c = scope.load_cluster(f)
    return c, c.pool("pool-a")


def test_a_pool_alone_in_cluster_yaml_counts_only_the_pods_its_server_label_picks(tmp_path):
    cluster, pool = _lone_cluster(tmp_path, {"name": "app", "value": "pool-a"})
    roles, _notes = T.servers({"items": _shared_pods()}, cluster, pool, "pods.json",
                              inference_pools=_ips())
    assert roles["colocated"]["pods"] == ["pool-a-vllm-5d9f-aaaaa", "pool-a-vllm-5d9f-bbbbb"]


def test_a_pool_alone_in_its_namespace_without_a_label_still_counts_every_server(tmp_path):
    cluster, pool = _lone_cluster(tmp_path)
    pods = _shared_pods()
    pods[2]["metadata"]["labels"] = {"app": "other-name"}
    roles, _notes = T.servers({"items": pods}, cluster, pool, "pods.json")
    assert roles["colocated"]["pods"] == ["pool-a-vllm-5d9f-aaaaa", "pool-a-vllm-5d9f-bbbbb",
                                          "pool-b-vllm-1a2b-eeeee"]


def test_a_shared_pool_s_twin_is_built_from_its_saved_inference_pool(tmp_path, monkeypatch):
    w = Ws(tmp_path, monkeypatch, cluster=SHARED, pods=_shared_pods())
    (w.ws / "snapshots" / DAY / "cluster-config" / NS / "inferencepools.json").write_text(
        json.dumps(_ips()))
    res = w.build()
    assert res["state"] == "built", res
    rec = json.loads((w.study / "twin" / T.RECORD).read_text())
    assert rec["servers"]["colocated"]["pods"] == ["pool-a-vllm-5d9f-aaaaa",
                                                   "pool-a-vllm-5d9f-bbbbb"]
    assert any("InferencePool ip-a" in n for n in rec["notes"])


def test_the_newest_config_on_or_before_the_day(w):
    with pytest.raises(T.TwinError, match="no saved day on or before 2026-01-09"):
        w.build("2026-01-09")
    res = w.build("2026-01-12")
    assert res["record"]["config_day"] == DAY and res["record"]["day"] == "2026-01-12"
    assert any("saved on 2026-01-10 is used" in n for n in res["record"]["notes"])


def test_blis_s_refusal_stops_with_its_own_message(tmp_path, monkeypatch):
    w = Ws(tmp_path, monkeypatch, router=ROUTER_CONFIG + "# refuse-me\n")
    res = w.build()
    assert res["state"] == "refused" and res["why"] == "made-up refusal: bad router value"
    rec = json.loads((w.study / "twin" / T.RECORD).read_text())
    assert rec["check"]["refusals"] == ["made-up refusal: bad router value"]


@pytest.mark.parametrize("mark,why", [
    ("break-me", "could not run (exit 2): made-up: could not read the router file"),
    ("garble-me", "printed no check document (exit 2)"),
])
def test_a_check_that_could_not_run_is_not_a_refusal(tmp_path, monkeypatch, mark, why):
    w = Ws(tmp_path, monkeypatch, router=ROUTER_CONFIG + f"# {mark}\n")
    res = w.build()
    assert res["state"] == "not-checked" and why in res["why"], res
    assert (w.study / "twin" / T.SCENARIO).is_file()

def test_no_router_config_is_refused(tmp_path, monkeypatch):
    w = Ws(tmp_path, monkeypatch)
    (w.ws / "snapshots" / DAY / "cluster-config" / NS / "configmaps.json").write_text(
        json.dumps({"items": []}))
    with pytest.raises(T.TwinError, match="no EPP config of the pool could be read"):
        w.build()


def test_a_rebuild_keeps_the_same_days_traffic_and_drops_another_days(w):
    from ascender.sim import traffic as TR
    assert w.build()["state"] == "built"
    twin = w.study / "twin"
    (twin / TR.TRAFFIC).write_text("version: '2'\n")
    (twin / TR.RECORD).write_text(json.dumps({"day": DAY}))
    rec = w.build()["record"]
    assert (twin / TR.TRAFFIC).read_text() == "version: '2'\n"
    assert json.loads((twin / TR.RECORD).read_text()) == {"day": DAY}
    assert f"the traffic built for {DAY} (traffic.yaml) is kept" in rec["notes"]
    # A twin for another day drops it, and says so.
    rec = w.build("2026-01-12")["record"]
    assert not (twin / TR.TRAFFIC).exists() and not (twin / TR.RECORD).exists()
    assert any(n.startswith(f"the traffic built for {DAY} was dropped") for n in rec["notes"])
    assert not (w.study / "twin.new").exists()


def test_a_wrong_binary_is_refused(w):
    other = w.tmp / "other-blis"
    other.write_text("#!/bin/sh\nexit 0\n")
    with pytest.raises(T.TwinError, match="sha256"):
        T.build(w.ws, CASE, DAY, binary=other, facts=w.facts)


def test_after_a_pin_move_the_twin_waits_for_the_recheck(w):
    """Building a twin runs the pinned binary, so after the owner moved the
    pin it waits for `ascender sim recheck` and their yes (phase 9)."""
    from ascender.sim import check as CK
    p = CK.log_path(w.ws)
    p.parent.mkdir(parents=True)
    p.write_text(json.dumps({"check_id": "made-up-old", "binary_sha256": "e" * 64}) + "\n")
    with pytest.raises(T.TwinError, match="ascender sim recheck"):
        w.build()
    assert w.calls() == [] and not (w.study / "twin").exists()


# --------------------------------------------------------------------------- #
# The command
# --------------------------------------------------------------------------- #


def run_cli(w, *more):
    out, err = io.StringIO(), io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = cli.main(["sim", "twin", "--case", CASE, "--day", DAY, "--workspace", str(w.ws),
                         "--binary", str(w.binary), *more])
    return code, out.getvalue(), err.getvalue()


@pytest.fixture
def cli_ws(w, monkeypatch):
    monkeypatch.setenv("ASCENDER_BLIS_FACTS", str(write_facts(
        w.tmp / "facts.json", fields=FIELDS + EXTRA)))
    return w


def test_the_command_builds_the_twin(cli_ws):
    code, out, err = run_cli(cli_ws)
    assert code == 0, err
    assert "colocated: 2 servers, 2 GPUs each, 1 nodes" in out
    assert "`blis run --check` accepts it" in out
    code, out, _err = run_cli(cli_ws, "--json")
    assert code == 0 and json.loads(out)["state"] == "built"


def _facts_env(w, monkeypatch):
    monkeypatch.setenv("ASCENDER_BLIS_FACTS", str(write_facts(
        w.tmp / "facts.json", fields=FIELDS + EXTRA)))


def test_the_command_exits_1_on_a_question(tmp_path, monkeypatch):
    cl = json.loads(json.dumps(CLUSTER))
    del cl["pools"][0]["gpu_type"]
    w = Ws(tmp_path, monkeypatch, cluster=cl)
    _facts_env(w, monkeypatch)
    code, out, _err = run_cli(w)
    assert code == 1 and "Ascender asked the owner (twin:chip" in out
    code, out, _err = run_cli(w)
    assert code == 1 and "still waits on the owner" in out


def test_the_command_exits_1_when_blis_refuses(tmp_path, monkeypatch):
    w = Ws(tmp_path, monkeypatch, router=ROUTER_CONFIG + "# refuse-me\n")
    _facts_env(w, monkeypatch)
    code, out, _err = run_cli(w)
    assert code == 1 and "refuses it: made-up refusal: bad router value" in out


def test_the_command_exits_2_when_the_check_could_not_run(tmp_path, monkeypatch):
    w = Ws(tmp_path, monkeypatch, router=ROUTER_CONFIG + "# break-me\n")
    _facts_env(w, monkeypatch)
    code, out, _err = run_cli(w)
    assert code == 2 and "could not run, so the twin is not checked" in out
    assert "refuses" not in out

def test_the_command_exits_2_when_it_can_t_build(cli_ws, monkeypatch):
    stages.supply_value(cli_ws.ws, CASE, key="twin:model", choice="supply", who="Avery",
                        source="chat", value="not-in-the-catalog")
    code, _out, err = run_cli(cli_ws)
    assert code == 2 and "not in BLIS's catalog" in err
    monkeypatch.setenv("ASCENDER_BLIS_FACTS", str(cli_ws.tmp / "missing.json"))
    code, _out, err = run_cli(cli_ws)
    assert code == 2 and "field list can't be used" in err


def test_the_command_is_in_the_parser():
    p = cli.build_parser()
    a = p.parse_args(["sim", "twin", "--case", "F-3", "--day", DAY])
    assert a.case == "F-3" and a.day == DAY
    a = p.parse_args(["sim", "traffic", "--case", "F-3", "--day", DAY])
    assert a.case == "F-3" and a.sim_command == "traffic"


# --------------------------------------------------------------------------- #
# The exits find the twin
# --------------------------------------------------------------------------- #


class FakeTools:
    def __init__(self):
        self.calls = []

    def sim_check(self, setting, value=None, **kw):
        self.calls.append(dict(kw, setting=setting, value=value))
        return {"setting": setting, "answer": "yes", "why": "made up", "warnings": []}


def test_the_exits_pass_the_study_s_twin_to_sim_check(w):
    tools = FakeTools()
    case = w.case()
    exits._sim_check(tools, "epp: a.b", [], {}, ws=w.ws, case=case)
    assert tools.calls[-1] == {"setting": "epp: a.b", "value": None}
    assert w.build()["state"] == "built"
    exits._sim_check(tools, "epp: a.b", [], {"value": "5"}, ws=w.ws, case=case)
    assert tools.calls[-1] == {"setting": "epp: a.b", "value": "5",
                               "twin": w.study / "twin"}


def test_the_rung_2_plan_check_passes_the_twin(w):
    tools = FakeTools()
    doc = {"rung": 2, "rung_why": "x", "predicted_gain": "x", "cost_estimate": "x",
           "side_effects_to_watch": ["x"], "sim_check": [{"setting": "s", "answer": "yes"}]}
    stages.check_plan_fields(doc, tools, twin=w.study / "twin")
    assert tools.calls[-1]["twin"] == w.study / "twin"
    stages.check_plan_fields(doc, tools)
    assert "twin" not in tools.calls[-1]


def test_a_router_setting_gets_blis_s_answer_on_the_built_twin(w, monkeypatch):
    """End to end: the twin built here is the one sim_check reads."""
    assert w.build()["state"] == "built"
    monkeypatch.setenv("ASCENDER_BLIS_FACTS", str(write_facts(w.tmp / "facts.json")))
    monkeypatch.setattr(study_tools, "_blis_binary", lambda: w.binary)
    t = study_tools.StudyTools(workspace=w.ws)
    twin = T.for_case(w.ws, w.case())
    assert twin == w.study / "twin"
    r = t.sim_check("flowControl.priorityBands[0].maxRequests", value="50", twin=twin)
    assert r["answer"] == "yes" and r["router_file"] == "router.yaml"
    r = t.sim_check("flowControl.priorityBands[0].maxRequests", value="refuse-me", twin=twin)
    assert r["answer"] == "no"


def _gpu_pod(name, node, product=None, gpus=None):
    pod = _pod(name, args=SERVE)
    pod["spec"]["nodeName"] = node
    if product:
        pod["spec"]["nodeSelector"] = {"nvidia.com/gpu.product": product}
    if gpus:
        pod["spec"]["containers"][0]["resources"] = {"limits": {"nvidia.com/gpu": gpus}}
    return pod


def test_the_chip_question_shows_what_the_saved_specs_say(tmp_path, monkeypatch):
    # #252 item 7: setup left gpu_type empty, but the saved pod specs name
    # the GPU. The question lists those clues so the owner only confirms;
    # the twin still never takes them as the chip.
    cl = json.loads(json.dumps(CLUSTER))
    del cl["pools"][0]["gpu_type"]
    pods = [_gpu_pod("pool-a-vllm-5d9f-aaaaa", "gpu-node-7", "NVIDIA-chip-y-packed", 2),
            _gpu_pod("pool-a-vllm-5d9f-bbbbb", "gpu-node-7", "NVIDIA-chip-y-packed", 2)]
    w = Ws(tmp_path, monkeypatch, cluster=cl, pods=pods)
    res = w.build()
    assert res["state"] == "asked" and res["key"] == "twin:chip"
    q = res["question"]
    assert "cluster.yaml gives the pool no `gpu_type`" in q
    assert (f"The saved pod specs (snapshots/{DAY}/cluster-config/{NS}/pods.json) may name "
            "it: node selector `nvidia.com/gpu.product` NVIDIA-chip-y-packed (BLIS's catalog "
            "knows it as chip-y-packed); node gpu-node-7; image made-up/vllm; "
            "2 GPUs per server.") in q
    assert not (w.study / "twin").exists()


def test_the_chip_question_names_a_few_clues_of_a_kind(tmp_path, monkeypatch):
    cl = json.loads(json.dumps(CLUSTER))
    cl["pools"][0]["gpu_type"] = "NVIDIA-Unknown-9"
    pods = [_gpu_pod(f"pool-a-vllm-5d9f-{c * 5}", f"gpu-node-{i}", "NVIDIA-Unknown-9")
            for i, c in enumerate("abcde")]
    w = Ws(tmp_path, monkeypatch, cluster=cl, pods=pods)
    res = w.build()
    assert res["state"] == "asked" and res["key"] == "twin:chip"
    q = res["question"]
    assert "It also tried nvidia-unknown-9, unknown-9, unknown, and found none" in q
    # A product the catalog does not know is shown without a catalog name.
    assert "node selector `nvidia.com/gpu.product` NVIDIA-Unknown-9; " in q
    assert "nodes gpu-node-0, gpu-node-1, gpu-node-2 and 2 more; image made-up/vllm." in q
    assert "GPUs per server" not in q


def test_chip_clues_are_empty_when_the_specs_say_nothing(tmp_path, monkeypatch):
    w = Ws(tmp_path, monkeypatch)
    pods = {"items": [{"metadata": {"name": "p1"}, "spec": {"containers": [{"name": "vllm"}]}}]}
    roles = {"colocated": {"pods": ["p1"], "container": "vllm"}}
    assert T.chip_clues(w.binary, pods, roles, "pods.json") == ""
    assert not [c for c in w.calls() if c[:2] == ["catalog", "resolve"]]


def _dcgm(ws, rows, day=DAY, name="0.json.gz"):
    """Saved DCGM GPU-use results: (namespace, pod, modelName) each."""
    import gzip
    folder = ws / "snapshots" / day / "series" / T.DCGM_SERIES
    folder.mkdir(parents=True, exist_ok=True)
    result = [{"metric": {"exported_namespace": ns, "exported_pod": pod, "gpu": "0",
                          "modelName": model}, "values": [[0, "50"]]}
              for ns, pod, model in rows]
    doc = {"body": {"status": "success", "data": {"resultType": "matrix", "result": result}}}
    (folder / name).write_bytes(gzip.compress(json.dumps(doc).encode()))


def test_the_chip_question_shows_the_gpu_model_the_saved_metrics_name(tmp_path, monkeypatch):
    # #252 item 7: the pod specs did not name the GPU and setup left
    # gpu_type empty, but the day's saved DCGM series did. Another pool's
    # pod in the same namespace, and another namespace, add nothing.
    cl = json.loads(json.dumps(CLUSTER))
    del cl["pools"][0]["gpu_type"]
    w = Ws(tmp_path, monkeypatch, cluster=cl)
    _dcgm(w.ws, [(NS, "pool-a-vllm-5d9f-aaaaa", "NVIDIA chip-y packed"),
                 (NS, "pool-a-vllm-5d9f-bbbbb", "NVIDIA chip-y packed"),
                 (NS, "pool-b-vllm-0000-zzzzz", "Other GPU"),
                 ("elsewhere", "pool-a-vllm-5d9f-aaaaa", "Third GPU")])
    res = w.build()
    assert res["state"] == "asked" and res["key"] == "twin:chip"
    q = res["question"]
    assert (f"The GPU metrics saved for the day (snapshots/{DAY}/series/DCGM_FI_DEV_GPU_UTIL) "
            "name its GPU model: NVIDIA chip-y packed (BLIS's catalog knows it as "
            "chip-y-packed). If one of these is the chip, answer with its name in BLIS's "
            "catalog.") in q
    assert "Other GPU" not in q and "Third GPU" not in q
    # Still only a clue: the twin is not built from it.
    assert not (w.study / "twin").exists()


def test_dcgm_models_skips_a_broken_file_and_a_missing_day(tmp_path, monkeypatch):
    import gzip
    w = Ws(tmp_path, monkeypatch)
    assert T.dcgm_models(w.ws, DAY, NS, ["p1"]) == []
    _dcgm(w.ws, [(NS, "p1", "GPU-B"), (NS, "p2", "GPU-C")])
    _dcgm(w.ws, [(NS, "p1", "GPU-A")], name="1.json.gz")
    (w.ws / "snapshots" / DAY / "series" / T.DCGM_SERIES / "2.json.gz").write_bytes(b"not gzip")
    # A good gzip header, then damaged data: zlib.error, not an OSError.
    (w.ws / "snapshots" / DAY / "series" / T.DCGM_SERIES / "3.json.gz").write_bytes(
        gzip.compress(b"{}")[:10] + b"\xff" * 20)
    assert T.dcgm_models(w.ws, DAY, NS, ["p1"]) == ["GPU-A", "GPU-B"]


def test_chip_clues_from_metrics_alone_and_a_few_of_them(tmp_path, monkeypatch):
    w = Ws(tmp_path, monkeypatch)
    pods = {"items": [{"metadata": {"name": "p1"}, "spec": {"containers": [{"name": "vllm"}]}}]}
    roles = {"colocated": {"pods": ["p1"], "container": "vllm"}}
    text = T.chip_clues(w.binary, pods, roles, "pods.json",
                        metrics=["GPU-1", "GPU-2", "GPU-3", "GPU-4", "GPU-5"], metrics_src="m")
    assert "pod specs" not in text
    assert text == (" The GPU metrics saved for the day (m) name its GPU model: GPU-1, GPU-2, "
                    "GPU-3 and 2 more. If one of these is the chip, answer with its name in "
                    "BLIS's catalog.")

"""Reading a vLLM server's container args (ascender/sim/vllm_args.py, #209).

Made-up command lines only: model `model-x`, made-up values.
"""
from __future__ import annotations

import pytest

from ascender.sim import vllm_args as A


def parse(*words):
    return A.parse(list(words))


def arg(res, name):
    return next(a for a in res["args"] if a["name"] == name)


def test_flag_value_flag_equals_and_a_flag_with_no_value():
    r = parse("vllm", "serve", "model-x", "--max-num-seqs", "64", "--block-size=16",
              "--enforce-eager", "--gpu-memory-utilization", "0.9")
    assert r["vllm"] and r["model"] == "model-x" and r["model_from"] == "positional"
    assert arg(r, "max_num_seqs")["value"] == 64
    assert arg(r, "block_size")["value"] == 16
    assert arg(r, "enforce_eager")["value"] is True
    assert arg(r, "gpu_memory_utilization")["value"] == 0.9


def test_no_flag_is_the_flag_set_to_false():
    r = parse("vllm", "serve", "model-x", "--no-enable-prefix-caching")
    a = arg(r, "enable_prefix_caching")
    assert a["value"] is False and a["flag"] == "--no-enable-prefix-caching"


def test_a_repeated_flag_keeps_every_value_and_uses_the_last():
    r = parse("vllm", "serve", "model-x", "--max-num-seqs", "8", "--max-num-seqs", "32")
    a = arg(r, "max_num_seqs")
    assert a["value"] == 32 and a["values"] == [8, 32] and a["times"] == 2


def test_a_json_value_is_read_as_json_and_bad_json_stays_text():
    r = parse("vllm", "serve", "model-x", "--kv-transfer-config",
              '{"kv_connector": "MadeUpConnector", "kv_role": "kv_both"}',
              "--compilation-config", "{not json")
    assert arg(r, "kv_transfer_config")["value"] == {"kv_connector": "MadeUpConnector",
                                                     "kv_role": "kv_both"}
    bad = arg(r, "compilation_config")
    assert bad["value"] == "{not json" and "not JSON" in bad["note"]
    assert A.flatten("kv_transfer_config", {"kv_connector": "C", "x": {"y": 1}}) == [
        ("kv_transfer_config.kv_connector", "C"), ("kv_transfer_config.x.y", 1)]


def test_the_model_from_model_flag_and_args_split_between_command_and_args():
    c = {"command": ["python3", "-m", "vllm.entrypoints.openai.api_server"],
         "args": ["--model", "example-org/Model-X", "--tensor-parallel-size", "2"]}
    r = A.parse(A.argv_of(c))
    assert r["model"] == "example-org/Model-X" and r["model_from"] == "--model"
    assert arg(r, "tensor_parallel_size")["value"] == 2
    assert all(a["name"] != "model" for a in r["args"])
    split = {"command": ["vllm", "serve"], "args": ["model-x", "-tp", "4"]}
    r = A.parse(A.argv_of(split))
    assert r["model"] == "model-x" and arg(r, "tensor_parallel_size")["value"] == 4


def test_a_shell_wrapper_is_read_through_its_script():
    c = {"command": ["/bin/sh", "-c"],
         "args": ["exec vllm serve model-x --max-num-seqs 16 --served-model-name a b"]}
    assert A.is_vllm(c)
    r = A.parse(A.argv_of(c))
    assert r["model"] == "model-x" and arg(r, "max_num_seqs")["value"] == 16
    assert arg(r, "served_model_name")["value"] == ["a", "b"]


def test_a_container_that_is_not_vllm():
    assert not A.is_vllm({"command": ["/app/router"], "args": ["--config-file", "x.yaml"]})
    assert A.parse(["/app/router"])["vllm"] is False


@pytest.mark.parametrize("words", [
    ["--api-key", "made-up-secret"],
    ["--hf-token=made-up-secret"],
    ["--made-up-flag", "REDACTED"],
    ["--made-up-flag", "******"],
])
def test_a_secret_looking_value_is_never_kept(words):
    r = parse("vllm", "serve", "model-x", *words)
    a = r["args"][0]
    assert a["redacted"] is True and "value" not in a and "values" not in a
    assert "made-up-secret" not in repr(r)


def test_a_kubernetes_variable_is_an_unknown_value():
    r = parse("vllm", "serve", "model-x", "--port", "$(MADE_UP_PORT)")
    assert arg(r, "port")["unknown_value"] is True


def test_negative_numbers_are_values_not_flags():
    r = parse("vllm", "serve", "model-x", "--made-up-offset", "-1")
    assert arg(r, "made_up_offset")["value"] == -1


def test_a_dotted_flag_names_a_key_inside_a_setting():
    r = parse("vllm", "serve", "model-x", "--compilation-config.cudagraph_mode", "PIECEWISE")
    assert arg(r, "compilation_config.cudagraph_mode")["value"] == "PIECEWISE"
    assert A.split_dotted("compilation_config.cudagraph_mode") == (
        "compilation_config", "cudagraph_mode")

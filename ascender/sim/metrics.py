"""The vLLM metrics the pool twin's traffic reads raw from a saved day.

A leaf module on purpose: the recorder (ascender/recorder/rawdata.py
check_metrics) exports these for every pool, and the unattended tick
imports the recorder. Kept here, the recorder does not import the twin's
code (ascender/sim/traffic.py, which reaches the case stages), so the
tick's import closure stays as small as tests/test_phase3_tick_safety.py
checks.
"""
from __future__ import annotations

#: vLLM's own prompt and output size histograms: the twin's traffic falls
#: back to these when the router has none.
VLLM_SIZES = {"prompt": "vllm:request_prompt_tokens", "output": "vllm:request_generation_tokens"}

#: What the twin's traffic reads raw from a saved day that no other check
#: asks for: the bucket series of VLLM_SIZES. The recorder exports these
#: for every pool (rawdata.check_metrics).
RAW_INPUTS: dict[str, str] = {f"{VLLM_SIZES[k]}_bucket": "namespace" for k in ("prompt", "output")}

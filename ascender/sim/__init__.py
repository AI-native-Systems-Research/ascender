"""Ascender runs the BLIS simulator itself (issue #209).

facts  what the pinned BLIS binary says about itself: its field list
       (`blis fields`) and its router configs (`blis router-configs`),
       saved next to the lock by `ascender sim facts`.
runcheck  `blis run --check` on a scenario: does BLIS accept it, without
          simulating it? (sim_check's answer for a router setting.)
vllm_args  a vLLM server's container args, read as vLLM's parser reads them.
twin      the pool twin: the BLIS copy of one pool, built from one saved
          day's config (`ascender sim twin`).
traffic   the day's traffic for the twin: a BLIS workload spec rebuilt from
          the saved series (`ascender sim traffic`).
blisrun   run the twin in BLIS with each seed, one process at a time, and
          read the Results' request rows.
check     does the twin match the day it was built from? (`ascender sim
          check`: check.json and sim/checks.jsonl).
"""

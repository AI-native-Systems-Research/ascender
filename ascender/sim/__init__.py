"""Ascender runs the BLIS simulator itself (issue #209).

facts  what the pinned BLIS binary says about itself: its field list
       (`blis fields`) and its router configs (`blis router-configs`),
       saved next to the lock by `ascender sim facts`.
install  build the pinned BLIS binary on this machine from the lock's
         commit and check it against the lock (`ascender sim install`;
         attended only).
runcheck  `blis run --check` on a scenario: does BLIS accept it, without
          simulating it? (sim_check's answer for a router setting.)
vllm_args  a vLLM server's container args, read as vLLM's parser reads them.
twin      the pool twin: the BLIS copy of one pool, built from one saved
          day's config (`ascender sim twin`).
traffic   the day's traffic for the twin: a BLIS workload spec rebuilt from
          the saved series (`ascender sim traffic`).
metrics   the vLLM size metrics the traffic reads, a leaf module the
          recorder can import without the twin's code.
growth    whether a shape flag is traffic growth, a leaf module the tick's
          grouping can import without the twin's code.
blisrun   run the twin in BLIS with each seed, one process at a time, and
          read the Results' request rows.
check     does the twin match the day it was built from? (`ascender sim
          check`: check.json and sim/checks.jsonl).
lock      one BLIS run at a time in a workspace (sim/blis.lock).
change    the after-twin: the twin with one change written in.
cost      a before/after run's cost, computed by Ascender.
compare   every goal of the pool before and after (compare.json), and a
          sweep's best value for the finding's goal.
candidates  the values a sweep tries when a lead names a setting but no
            value, picked from the ranges BLIS tested ("what value is
            best?").
front     `blis front` on a sweep's values (which are on each front).
capacity  capacity questions: load xk (the traffic times k, BLIS's settle
          detector, the first k where a goal breaks), one server fewer or
          more on the day's busiest window, and the leads flags point to.
prediction  the prediction a finding keeps at its verdict, checked against
            the days after the change went live (`ascender sim prediction`;
            the tick runs the check, reading saved data only).
recheck   after the owner moved the BLIS pin: rerun every kept twin's
          check on the new binary, show the change per pool, and hold
          question runs until the owner says yes (`ascender sim recheck`).
run       the before/after run, or a sweep (`python -m ascender.sim.run
          PREP`), started by the investigation runtime's `blis` adapter once
          approved.
"""

"""Ascender runs the BLIS simulator itself (issue #209).

facts  what the pinned BLIS binary says about itself: its field list
       (`blis fields`) and its router configs (`blis router-configs`),
       saved next to the lock by `ascender sim facts`.
runcheck  `blis run --check` on a scenario: does BLIS accept it, without
          simulating it? (sim_check's answer for a router setting.)
"""

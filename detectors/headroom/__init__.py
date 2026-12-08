"""The headroom tool: measures and ranks wasted capacity in one pool.

The command line is in `detectors.headroom.headroom`. Run it as
`python -m detectors.headroom <command> ...` from the repo root, or through
`ascender detect`, which starts it once per pool.

This file imports nothing. `status` must never be able to reach an
opportunity model (see opportunities/__init__.py).
"""

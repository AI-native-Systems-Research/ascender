"""The rule pack: a fixed set of read-only Prometheus rules for one pool.

The code is in `detectors.rule_pack.run_rules`; the rules are in rules/ and
the Prometheus settings in config/. Run it as
`python -m detectors.rule_pack <command> ...` from the repo root, or through
`ascender detect`, which starts it once per pool.
"""

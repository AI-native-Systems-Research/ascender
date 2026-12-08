"""Phase 8, rules: the generic library, onboarding a pool, learned baselines,
replaying a rule on stored days, and rule health.

    library.py    rules/generic/library.yaml: load and check it
    discover.py   what a snapshot says about metrics and pools (offline)
    onboard.py    fit every rule on, off or blind for one pool; a draft only
    baselines.py  baselines learned from stored days; a draft only
    replay.py     a changed rule, from each stored day's saved replies
    promlocal.py  a new rule, through a local Prometheus loaded with stored raw data
    health.py     rules that always fire, never fire, or lead to "nothing to do"
    cli.py        `ascender rules ...`

Nothing here reads the cluster or the real Prometheus. Every output is a
draft in the workspace (rules/drafts/, baselines/<pool>/drafts/) or a scratch
folder. Nothing here edits rules/fitted.yaml, baselines/<pool>/rule-pack.yaml
or rules/watch-only.yaml: the owner approves a draft by copying it in.
"""

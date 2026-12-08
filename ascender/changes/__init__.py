"""Change signals (plan Phase 5, the parts that need only Phase 3).

A change signal says "the cluster is not what it was". It comes from
comparing one snapshot with the last one that holds the same part:

    diff.py      cluster config (kubectl's reply) and code versions
                 (versions.json), per pool and component
    metrics.py   metric names in the daily series count; the seam for
                 re-running metric discovery and rule fitting
    pools.py     pools appearing or going, servers in no pool, a new
                 active EPP (from the verdict's cluster checks)
    recheck.py   closed "nothing to do" and "can't tell" cases that a
                 change touches, how strongly, and reopening them
    watch.py     watching a closed case after a change that names
                 something it depends on; reopening it only if its
                 flags move
    rollout.py   the owner's command to confirm a new active EPP, and the
                 days marked mixed
    run.py       one day through all of the above: `changes/<day>.json`
                 and the inbox items it raises

Missing is never "unchanged". A part that was not collected on either day
is "not known", with why. A value withheld on either day (an env value
not on the reviewed list) is "can't tell", never "changed" or "same".

Nothing here reads the cluster. The one case change made by itself is a
reopen: a closed case whose flags came back or got worse after a change
that names something it depends on is reopened, with a "reopened" event
(source `change`) and an inbox item saying what moved (watch.py; the
owner, 2026-12-02, replacing decision Q7's reopen on any touch). It
launches nothing. Only the owner's command in rollout.py writes
cluster.yaml, and it refuses in an unattended session.
"""

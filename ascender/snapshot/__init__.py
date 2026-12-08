"""Snapshots (plan Phase 2).

One snapshot is one data day's folder, `<workspace>/snapshots/<snap-id>/`.
The recorder (`ascender.recorder`) fills its replies and raw data. This
package adds the rest and the full record of what is in it:

    snapshot.json      the full manifest (see manifest.py). The recorder's
                       manifest.json stays as it is, beside it.
    not_collected.json every part that is not there, and why
    cluster-config/    what `kubectl get` returned (ascender.collect)
    logs/              capped log tails (ascender.collect)
    versions.json      code versions of the cluster's components
    state-after/       each detector's state after the verdict run, per pool

Nothing here reads the network. The collector that runs kubectl lives in
`ascender.collect`; the daily order lives in `daily.py`.
"""

"""The cluster config collector (plan Phase 2, decision A7).

It lives outside detectors/ on purpose (A10): the detectors never start a
program. This package is the only place in Ascender that may start
`kubectl`, and only through `kube.run_kubectl`, which refuses anything but
`get` and `logs` on a named list of resource types, in declared pools'
namespaces, with the one kubeconfig context cluster.yaml names. Never
Secrets.

    kube.py     the allow-list and the one place kubectl is started
    redact.py   secret handling: env names kept, values withheld unless reviewed
    collect.py  what to get, which logs to read, and where to write it
    infer.py    pool membership and pool names worked out from what was read
"""

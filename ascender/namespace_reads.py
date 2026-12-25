"""What a pool in a namespace no pool is in adds to the daily run (A6,
A7), in words. Kept apart from cluster_change so the tick's card text
(changes/run.py) can say it without importing the cluster.yaml change
code."""

PROM_READS = ("Prometheus: the daily snapshot records the namespace's metrics (the recording "
              "list) and its EPP build info")
KUBE_READS = ("kubectl (A7): read-only get of {types} in the namespace, and a few log tails")

"""Shared plumbing for the three detectors.

Modules (see README.md in this folder for the exact API):

    safety   one refusal list and the startup check
    prom     read-only Prometheus client (GET only, one host, three paths)
    replies  the reply record format, writer, SnapshotClient, FixtureClient
    scope    cluster.yaml loading, per-pool variables, substitution, linter
    traffic  per-pool traffic check and server-to-pool inference (pure)
    timing   one fixed moment per run, folder names, run kinds, output header

Rules for everything under detectors/: read requests only, no subprocess, no
scheduling, no agent product names, every write is temp file then rename, and
missing is never zero.
"""

CORE_VERSION = "1.0.0"

__all__ = ["CORE_VERSION"]

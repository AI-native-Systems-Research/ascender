---
title: Run Python through the project .venv, because the detectors refuse a Kubernetes client
type: gotcha
layer: project
state: approved
tags: [repo:AI-native-Systems-Research/ascender, testing, venv, detectors, worktree]
source: CONTRIBUTING.md and corrections.jsonl (use-project-venv)
---

Run tests and tools with `.venv/bin/python`, never the system `python3`.

Why: the detectors only read Prometheus, and they check that at start-up. If
the `kubernetes`, `openshift` or `kubernetes_asyncio` Python package can be
imported, they refuse to run (`KUBE_MODULES` in `detectors/core/safety.py`).
A system `python3` often has the `kubernetes` package, so tests fail for a
reason that has nothing to do with your change.

A new git worktree has no `.venv`. Make one in it before you test:
`python3 -m venv .venv && .venv/bin/pip install -e '.[test]'`.

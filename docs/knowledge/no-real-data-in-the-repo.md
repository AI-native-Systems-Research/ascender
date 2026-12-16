---
title: Nothing from a real workspace or cluster goes into the repo, and tests use made-up data
type: gotcha
layer: project
state: approved
tags: [repo:AI-native-Systems-Research/ascender, testing, privacy, workspace, fixtures]
source: CONTRIBUTING.md, AGENTS.md and corrections.jsonl (no-real-data, tests-never-read-workspace)
---

The repo is public. It must not reveal the cluster that Ascender watches. So
no real cluster, pool, namespace, model or host names, no real numbers, no
dates of real checks, and no personal names, emails or home folder paths. If
an example needs a person, use "Avery".

Tests never read a real workspace, the home folder or the network. A test
builds what it needs under `tmp_path` with made-up names
(`tests/made_up_cluster.py` helps). The root `conftest.py` points every test
at an empty workspace, so a test that forgets this finds nothing rather than
real data. Keep code generic too: don't shape it around one workspace.

`scripts/check_no_real_values.py PATH ...` checks files for real values. It
reads them from a local workspace, so it does not run in CI.

---
title: Code and tests stop only the programs they started, never by name or process id
type: gotcha
layer: project
state: approved
tags: [repo:AI-native-Systems-Research/ascender, testing, safety, processes]
source: CONTRIBUTING.md, corrections.jsonl (no-kill-by-name) and tests/test_safety_scan.py
---

To stop a program, keep the handle you got when you started it and call
`proc.terminate()` or `proc.kill()` on it. Never use `pkill`, `killall`,
`os.kill` or `os.killpg`, and never read the process list with `ps` to pick
what to stop.

Why: a test fake once killed every process whose command line held one
letter. It took down the agent and the owner's apps with it.

`tests/test_safety_scan.py` scans `ascender/`, `tests/`, `detectors/`,
`scripts/` and `skills/` for these patterns and fails on any new one.

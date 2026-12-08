---
name: llm-d-rule-pack
description: >-
  Health and headroom check for one pool of an llm-d 1.0 inference cluster
  (named in cluster.yaml). Runs 39 fixed Prometheus rules (cache, imbalance,
  sanity, waste) in one stateless pass, writes verdicts.json, then you write a
  short markdown note. Use when asked to check the llm-d cluster, run the rule
  pack, look for obvious problems or wasted capacity, or explain a verdicts.json.
  Read-only; never sends inference traffic; does not schedule itself.
compatibility: >-
  Needs the Ascender clone's .venv (Python 3.11+, made by its install
  step), and HTTPS read access to the cluster's Prometheus or Thanos
  querier via PROM_URL.
metadata:
  suite: llm-d-headroom-tools
  conventions: <repo>/detectors/CONVENTIONS.md, sections 1-9
---

# llm-d rule pack

[AGENT.md](../../detectors/rule_pack/AGENT.md) is the full
instruction document: read `<repo>/detectors/rule_pack/AGENT.md`. Read
it before the first run and follow it exactly. Do not restate or summarise its rules here —
read the file. This file only covers getting the tool running.

`<repo>` is the Ascender clone this skill sits in. To find it, run
`cd -P <this skill's folder>/../.. && pwd`, which follows links
and goes up two folders. It must hold a `pyproject.toml` with
`name = "ascender"`. If you can't tell which folder this file was read
from, try `~/git/ascender`. If neither holds that file, this skill is a
copy, not a link into a clone: stop, and tell the owner to run
`ascender skills link` from their clone.

The tool is the Python package `detectors.rule_pack` in `<repo>`. Run
each command from `<repo>`, with the clone's own Python,
`<repo>/.venv/bin/python`: it already has what the tool needs. Do
not use another Python: one with a Kubernetes package makes the tool
refuse to start. Where AGENT.md says `python3`, use
`<repo>/.venv/bin/python`. Paths in commands are relative to
`<repo>`. Links are relative to this skill's folder.

## Setup (once)

1. The user must set `PROM_URL` (full base URL) and `PROM_TOKEN_FILE`
   (path to a read-only token file; `PROM_TOKEN` inline is the fallback).
   There is no default URL. Never guess one.
2. The user must say where `cluster.yaml` is: it names the pool's
   namespace and EPPs. Pass it as `--cluster PATH` (and `--pool ID` when it
   declares more than one pool). Never write one yourself. The pool's
   rule fitting and baselines sit beside it (`rules/fitted.yaml`,
   `baselines/<pool>/rule-pack.yaml`); never write those either.
3. No state setup is needed. Each `run` also adds a line to
   `state/history/` so the rules can be reviewed later (see AGENT.md).

## Commands (each one runs once and exits)

    <repo>/.venv/bin/python -m detectors.rule_pack lint      # check rule files; no network
    <repo>/.venv/bin/python -m detectors.rule_pack status --cluster cluster.yaml   # readiness only; runs no rules
    <repo>/.venv/bin/python -m detectors.rule_pack run --cluster cluster.yaml      # evaluate the pack, write verdicts.json

Useful `run` flags: `--family {cache,imbalance,sanity,waste}`, `--only <ids>`,
`--at <RFC3339>` to pin the time (default: end of yesterday, UTC),
`--from-snapshot <dir>` to answer from a recorded snapshot with no network and
no token, `--run-kind {live,snapshot,whatif}`, `--dry-run`, `--out <dir>`,
`--record-replies <path>` (save every Prometheus reply as one JSON line, then
also ask and save the questions a guard skipped; verdicts are unchanged) and
`--record-pool <name>` (pool name for those lines, default the run's pool).

## If it refuses to start (exit 3)

The tool will not run if model-client API variables or write-capable cluster
credentials are in its environment (a credential counts even when it is
empty), or if a Kubernetes client library for Python is installed. The error
message names each variable or library it found. Many agent hosts set model-client variables for their own use. If a
named variable belongs to your host, unset it for that one command only:

    env -u NAME1 -u NAME2 <repo>/.venv/bin/python -m detectors.rule_pack run --cluster cluster.yaml

Never unset a write-capable cluster credential, or remove a Kubernetes
library, to get past the check. Stop and tell the user instead.

## Everything else

Exit codes, hard rules (read-only, no inference, no scheduling), how to read
the output and how to write the report are all in [AGENT.md](../../detectors/rule_pack/AGENT.md).

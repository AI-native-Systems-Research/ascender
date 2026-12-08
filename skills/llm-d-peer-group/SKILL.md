---
name: llm-d-peer-group
description: >-
  Per-pod anomaly detector for one llm-d 1.0 inference pool (the pool named
  in cluster.yaml). Compares each vLLM pod against its replica peers
  with robust z-scores plus a persistence gate, and writes findings.json. Use
  when asked for a peer-group report, to find per-pod waste, idle or imbalanced
  pods, outlier GPUs, or to explain a findings.json from this detector.
  Read-only; never sends inference traffic; does not schedule itself.
compatibility: >-
  Needs the Ascender clone's .venv (Python 3.11+, made by its install
  step), and HTTPS read access to the cluster's Prometheus or Thanos
  querier via PROM_URL. Keeps SQLite state in a local directory.
metadata:
  suite: llm-d-headroom-tools
  conventions: <repo>/detectors/CONVENTIONS.md, sections 1-9
---

# llm-d peer group

[AGENT.md](../../detectors/peer_group/AGENT.md) is the full
instruction document: read `<repo>/detectors/peer_group/AGENT.md`. Read
it before the first run and follow it exactly. Do not restate or summarise its rules here —
read the file. This file only covers getting the tool running.

`<repo>` is the Ascender clone this skill sits in. To find it, run
`cd -P <this skill's folder>/../.. && pwd`, which follows links
and goes up two folders. It must hold a `pyproject.toml` with
`name = "ascender"`. If you can't tell which folder this file was read
from, try `~/git/ascender`. If neither holds that file, this skill is a
copy, not a link into a clone: stop, and tell the owner to run
`ascender skills link` from their clone.

The tool is the Python package `detectors.peer_group` in `<repo>`. Run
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
2. Create the state directory once:

       <repo>/.venv/bin/python -m detectors.peer_group init-state

   Default location is `~/.local/state/llm-d-peer-group`. Use `--state DIR`
   to put it elsewhere, and pass the same `--state DIR` on every later command.
   A new, empty `--state DIR` is set up by `run` itself; a folder that holds
   other files is refused.

## Commands (each one runs once and exits)

    <repo>/.venv/bin/python -m detectors.peer_group status --cluster <cluster.yaml>            # readiness only; does no work
    <repo>/.venv/bin/python -m detectors.peer_group run --cluster <cluster.yaml> --out <dir>   # collect, score, write findings.json
    <repo>/.venv/bin/python -m detectors.peer_group validate --cluster <cluster.yaml>          # check metrics.yaml and config

`--cluster` is required for these three. The pool's namespace, EPPs and labels
come from it; the tool holds no cluster names. Add `--pool <id>` when
cluster.yaml declares more than one pool.

`run` writes into `<dir>/<data day>/` and prints the path. `--at MOMENT`
(RFC3339 or Unix seconds) picks the one moment asked about; the default is the
end of yesterday (UTC). `--from-snapshot DIR` answers from saved replies with
no network and no token. `--run-kind whatif` writes no state.

`run --record-replies <file>` also saves each raw reply or error, one JSON
line per question, as it returns (token scrubbed). Failed replies also go to
the errors file beside it. Each line carries the run's pool ID.

Give each pool its own `--state DIR`. A state folder belongs to the first
pool that ran in it; a run for another pool is refused.

A finding only counts as persistent after it shows up in 3 of the last 7
daily windows. Several runs on the same day are one observation, not three.
Expect "not yet persistent" for the first few days.

## If it refuses to start (exit 3)

The tool will not run if a model endpoint variable (any name containing
`MODEL_ENDPOINT`, `MODEL_URL`, `INFERENCE_URL`, `INFERENCE_ENDPOINT` or
`LLM_BASE_URL`, or matching `VLLM_*_URL`), or a write-capable cluster
credential, is in its environment, even with an empty value. It also will not
run if a Kubernetes client package for Python is installed. Vendor API keys
are not refused. The error message names each variable it
found. If a named variable belongs to your host, unset it for that one command
only:

    env -u NAME1 -u NAME2 <repo>/.venv/bin/python -m detectors.peer_group run --cluster <cluster.yaml> --out <dir>

Never unset a write-capable cluster credential to get past the check. Stop
and tell the user instead.

## Everything else

Exit codes, hard rules (read-only, no inference, no scheduling), how to read
the output and how to write the report are all in [AGENT.md](../../detectors/peer_group/AGENT.md).

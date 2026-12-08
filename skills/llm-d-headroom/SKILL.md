---
name: llm-d-headroom
description: >-
  Measures and ranks wasted capacity on one production llm-d 1.0 inference
  pool (named in cluster.yaml) in operator units: tokens/day, GPU-hours
  and dollars, each with a confidence tier. Writes a JSON file of ranked
  opportunities, then you write the report. Use when asked for headroom
  numbers (an earlier version called this the headroom ledger),
  capacity-review numbers, how much performance or money the cluster is
  leaving on the floor, or to compare two measured windows. Read-only; never sends inference traffic; does
  not schedule itself.
compatibility: >-
  Needs the Ascender clone's .venv (Python 3.11+, made by its install
  step), and HTTPS read access to the cluster's Prometheus or Thanos
  querier via PROM_URL. Keeps SQLite state in a local directory.
metadata:
  suite: llm-d-headroom-tools
  conventions: <repo>/detectors/CONVENTIONS.md, sections 1-9
---

# llm-d headroom

[AGENT.md](../../detectors/headroom/AGENT.md) is the full
instruction document: read `<repo>/detectors/headroom/AGENT.md`. Read
it before the first run and follow it exactly, especially the tier language and the
"one rule that matters most". Do not restate or summarise its rules here —
read the file. This file only covers getting the tool running.

`<repo>` is the Ascender clone this skill sits in. To find it, run
`cd -P <this skill's folder>/../.. && pwd`, which follows links
and goes up two folders. It must hold a `pyproject.toml` with
`name = "ascender"`. If you can't tell which folder this file was read
from, try `~/git/ascender`. If neither holds that file, this skill is a
copy, not a link into a clone: stop, and tell the owner to run
`ascender skills link` from their clone.

The tool is the Python package `detectors.headroom` in `<repo>`. Run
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

       <repo>/.venv/bin/python -m detectors.headroom init-state

   Default location is `~/.local/state/llm-d-headroom-ledger` (or
   `$HEADROOM_STATE`). Use `--state DIR` to put it elsewhere, and pass the
   same `--state DIR` on every later command. `--state` goes before the
   subcommand: `<repo>/.venv/bin/python -m detectors.headroom --state DIR run`.

## Commands (each one runs once and exits)

    <repo>/.venv/bin/python -m detectors.headroom status --cluster <cluster.yaml>                          # advisory; measures nothing
    <repo>/.venv/bin/python -m detectors.headroom run --cluster <cluster.yaml> --mode tokens_and_dollars   # the measurement
    <repo>/.venv/bin/python -m detectors.headroom run --cluster <cluster.yaml> --mode tokens_only          # no dollar or GPU-second fields
    <repo>/.venv/bin/python -m detectors.headroom show [WINDOW_ID]                # print a stored window
    <repo>/.venv/bin/python -m detectors.headroom diff WINDOW_A WINDOW_B          # compare two stored windows

Useful `run` flags: `--at <ISO-8601 UTC>` to pin the window,
`--invoked-by <who>` for provenance, `--dry-run` to send nothing,
`--cluster <cluster.yaml>` and `--pool <id>` to name the pool to run for
(every name in the queries comes from that file), and `--record-replies
<file>` to save each raw reply or error as it returns
(token scrubbed; each line names the pool). `run`, `run --dry-run` and
`status` all need `--cluster`; each pool needs its own `--state` folder.

## If it refuses to start (exit 3)

The tool will not run if a model endpoint variable (any name with
`MODEL_ENDPOINT`, `MODEL_URL`, `INFERENCE_URL`, `INFERENCE_ENDPOINT` or
`LLM_BASE_URL` in it, or `VLLM_..._URL`) or a write-capable cluster credential
is in its environment, even with an empty value.
Vendor API keys are not refused. The error message names each variable it
found. If a named variable belongs to your host, unset it for that one command
only:

    env -u NAME1 -u NAME2 <repo>/.venv/bin/python -m detectors.headroom run --cluster <cluster.yaml> --mode tokens_and_dollars

Never unset a write-capable cluster credential to get past the check. Stop
and tell the user instead.

## Everything else

Exit codes, hard rules (read-only, no inference, no scheduling), how to read
the output and how to write the report are all in [AGENT.md](../../detectors/headroom/AGENT.md).

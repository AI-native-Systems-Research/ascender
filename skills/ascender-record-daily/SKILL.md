---
name: ascender-record-daily
description: Run the daily snapshot. It records the cluster's metrics for every finished day not saved yet, reads the cluster's config and a few log tails for the newest day (and, once per new vLLM image, the start of one server's log, for the vLLM version), and gives each new day its verdict from the saved data. Use when asked to run the daily recording or snapshot, catch up on missed days, or check which days are due. It sends read-only requests to one Prometheus host, and read-only kubectl get and logs calls to the declared namespaces. Running it is pre-approved (decisions A6, A7); reading any other time window, namespace or resource type is not.
---

# Daily snapshot

The full daily turn of the loop is `<repo>/skills/ascender-tick`: it runs this
same snapshot first, then goals, flags, findings and the inbox. Use this
skill when only the snapshot is wanted.

This skill runs one command. That command does all the work and enforces
its own safety rules. Any agent can follow this skill. How it gets started
(by hand, a timer, or a scheduled agent) is up to whoever runs the agent.

## The command

Use the `ascender` command from this repo's virtual environment:

    <repo>/.venv/bin/ascender snapshot            # step 1: preview
    <repo>/.venv/bin/ascender snapshot --confirm  # step 2: run

`<repo>` is the Ascender clone this skill sits in. To find it, run
`cd -P <this skill's folder>/../.. && pwd`, which follows links
and goes up two folders. It must hold a `pyproject.toml` with
`name = "ascender"`. If you can't tell which folder this file was read
from, try `~/git/ascender`. If neither holds that file, this skill is a
copy, not a link into a clone: stop, and tell the owner to run
`ascender skills link` from their clone. Each `ascender` command below
means `<repo>/.venv/bin/ascender`, run from `<repo>`.

The workspace is the folder given with `--workspace PATH`. Without it, the
command uses `$ASCENDER_WORKSPACE`, or else the current folder if it holds
a `cluster.yaml`. With none of these, it stops with exit code 2 and lists
the workspaces it found: ask the owner which one and pass `--workspace`
(unattended, stop and say so).

## Steps

1. Run the preview (no `--confirm`). It sends nothing. It prints three
   lines: the days to record and how many Prometheus requests that takes,
   the kubectl calls for the newest day (or why there are none), and the
   verdict runs. It exits with code 2; that is expected.
2. If nothing is to be recorded, collected or run, stop and report that.
3. Otherwise run it again with `--confirm`. One run can take several
   minutes per day due. Don't stop it part way; if it is stopped, the next
   run picks up where it left off.
4. Report the result to the user in a few lines (see below). Pass on, word
   for word, every line that starts with "To confirm", "Question for the
   owner" or "TOKEN FOUND".

## Reading the result

| Exit code | Meaning | What to tell the user |
| --- | --- | --- |
| 0 | Every day is recorded and has its verdict. | Which days were recorded and given verdicts. |
| 1 | Something is incomplete. Missed recordings are listed in `snapshots/missed.jsonl` in the workspace. | What, and the reason printed. |
| 2 | Nothing was done (preview, or a refusal). | The message printed. |

If the output says the Prometheus login token looks expired (HTTP 401 or
403), tell the user these steps. They do them, not you:

1. Log in to the cluster with `oc login`.
2. From their own terminal, run
   `<repo>/scripts/refresh-prom-token.sh --workspace <folder>`. It
   saves a new token into the file `token_file` names in the `prometheus`
   block of the workspace's `cluster.yaml`, readable only by them, and
   never prints it. Your `oc` login token works. A read-only
   service-account token (for example with `cluster-monitoring-view`) is
   safer. Put that one in the file by hand instead if you have it.
3. Run the daily recording again. That is the check: it says whether the
   new token works.

If it says the kubectl login looks expired, tell the user to log in again.
Don't try to fix either yourself. The next run catches up on metrics while
Prometheus still holds them; a day's config and logs are lost once the day
is more than a day old.

## Rules

- Run only the two commands above. Other `ascender record` and
  `ascender snapshot` commands read other time windows, or change the
  state, and need the user's go.
- `ascender record left-out` is one of those. It fetches, for days already
  recorded, the questions and raw metrics a day's list left out because
  `cluster.yaml` was wrong then. Those are new reads on past days: not
  pre-approved by A6 or A7, not covered by the standing rule, and refused
  in an unattended session. Its preview (no `--confirm`) only reads files
  and sends nothing; you may run it to show the owner what a day left out.
  Only the owner runs it with `--confirm --who <their name>`.
- Never open, print or copy the token file (`~/.prom_token`) or the
  kubeconfig file.
- Don't run `oc`, `kubectl`, `curl` or any other tool against the cluster
  yourself. The command runs kubectl for you, inside its own limits.
- Don't edit, move or delete anything in the workspace. The command
  writes its own files.
- Don't commit or push anything.

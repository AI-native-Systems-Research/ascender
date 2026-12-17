# llm-d Peer-Group Analyzer

Finds per-pod waste on an llm-d inference cluster by comparing each replica
against its own peers. No historical baseline, so deploys and traffic spikes do
not produce false alarms.

Read-only. It queries Prometheus and nothing else. It never sends an inference
request, never writes to Kubernetes, and never schedules itself.

## What it does

A pod in a group of identical replicas should look like the other replicas. This
tool collects ~12 per-pod metrics, groups pods by role (prefill / decode / EPP),
and scores each pod against its group median using a robust z-score:

```
z = (x - median) / (1.4826 * MAD)
```

MAD is the median absolute deviation. The 1.4826 makes it a consistent estimator
of sigma for normal data. Standard deviation is never used: in a group of a few
dozen pods, two outliers inflate sigma enough to hide themselves.

A second, independent detector looks at the absolute span of a group. If the
largest value is 20x the smallest and the pod sits at a named edge, that is a
finding on its own, even when the z-score does not fire.

A pod must be an outlier in at least 3 of the last 7 **observation windows with
data** before it is reported. Three verdicts, never two:

| verdict | meaning |
|---|---|
| `PERSISTENT` | recurred in >= 3 windows with data |
| `NOT_PERSISTENT` | we looked across enough windows; it did not recur |
| `INSUFFICIENT_COVERAGE` | **we could not look.** Not a clean bill of health. |

A window is a bucket of *data* time, not a run and not a calendar day. Seven runs
in one afternoon are one observation, enforced by a database constraint.

## Install

Python 3.11 or newer.

From the root of the checkout:

```bash
python3 -m venv .venv
.venv/bin/pip install -r detectors/peer_group/requirements.txt
```

Two dependencies: `requests` and `PyYAML`.

## Configure

All three llm-d tools (rule pack, peer group, headroom) read the same
environment variables:

```bash
export PROM_URL=https://thanos-querier.example.com   # full base URL; a trailing /api/v1/query is fine too
export PROM_TOKEN_FILE=~/.prom_token                 # preferred: token in a file (chmod 600)
# export PROM_TOKEN=...                              # fallback: token inline. PROM_TOKEN_FILE wins if both are set
```

`PROM_HOST` (hostname only) was the old name. It is no longer read; the tool
tells you to switch to `PROM_URL`.

Read-only guard. One list for all three llm-d tools; it lives in
`detectors/core/safety.py`. The tool refuses to run (exit `3`) when:

- a write-capable credential name is set, even with an empty value:
  `KUBE_TOKEN`, `KUBECONFIG_WRITE`, `OC_TOKEN_ADMIN`;
- a setting name looks like a model endpoint, even with an empty value (case
  does not matter): any name containing `INFERENCE_ENDPOINT`,
  `INFERENCE_URL`, `MODEL_URL`, `MODEL_ENDPOINT` or `LLM_BASE_URL`, or
  matching `VLLM_*_URL`. Unset them for this process, e.g.
  `env -u MODEL_ENDPOINT python3 -m detectors.peer_group run`;
- a Kubernetes client package for Python (`kubernetes`, `openshift`,
  `kubernetes_asyncio`) is installed.

Vendor API-key settings are not refused. An agent's own shell always has one.
Prometheus redirects are not followed: a redirect is a failed query.
- `PEER_GROUP_READONLY=1` is no longer needed. It is still accepted and does
  nothing.

State lives in a directory, by default `~/.local/state/llm-d-peer-group`
(override with `PEER_GROUP_STATE_DIR` or `XDG_STATE_HOME`, or pass
`--state DIR`). The database inside it is `peer_state.db`. For old commands, a
`--state` path ending in `.db` is still used as the file itself.

A state file is one pool's history. The first run marks it with the cluster
ID and pool ID; a run for another pool is refused (exit 5), because two pools
in one file would share window claims, and `--force` for one would delete the
other's rows. When cluster.yaml declares several pools, the default state
folder and the default report folder get the pool ID as a subfolder. With one
pool they stay where they always were.

Cluster names live in `cluster.yaml`, never in this package. `run`, `status`
and `validate` need `--cluster PATH`; add `--pool ID` when it declares more than
one pool. The pool's namespace, active EPP and role label come from it (through
`detectors/core/scope.py`), as the query variables `$VLLM_SELECTOR`,
`$NAMESPACE_SELECTOR`, `$EPP_SELECTOR`, `$DCGM_SELECTOR`, `$ROLE_LABEL`,
`$NAMESPACE`, `$EPP_ACTIVE` and `$LOOKBACK`. An unknown variable is an error.

The pool's facts come from `cluster.yaml` too (Phase 1 step 8), never from
`config/`: `model`, `gpu_type` (reported as `gpu_model`) and `expected_pods`
(the expected census per role). Each is `null` in the output when cluster.yaml
does not declare it, never another pool's. Without an expected count for
prefill or decode the census cannot be checked: `cluster.census_drift` is
`null`, `cluster.census_unknown` says why, and the z bar is raised as for a
drift (the state's `census_drift` column is then 1). It is never read as 0.

Settings live in `config/`:

- `config/peer_group.toml` — window length, gate, thresholds, retention.
- `config/metrics.yaml` — the 12 metrics, their PromQL, and their liveness probes.
- `config/schema.sql` — the state schema.

## Use

Run these from the root of the checkout (the folder that holds
`detectors/`). The tool is the Python package `detectors.peer_group`.

```bash
# one-time. Not needed for a new,
# empty --state folder: `run` sets that up itself (the per-pool runner gives
# each pool one). A folder that holds other files is refused, never taken over.
python3 -m detectors.peer_group init-state

# check the config without touching the network
python3 -m detectors.peer_group validate --cluster cluster.yaml

# advisory: is there likely new data? one HTTP call, writes nothing
python3 -m detectors.peer_group status --cluster cluster.yaml

# the real thing
python3 -m detectors.peer_group run --cluster cluster.yaml --out reports/

# housekeeping
python3 -m detectors.peer_group prune
```

### The run contract (the same in all three detectors)

`run` takes the flags the per-pool runner (`ascender detect`) passes:

- `--cluster PATH` and `--pool ID`: cluster.yaml, and the declared pool to run
  for (needed when cluster.yaml has more than one pool).
- `--state DIR`: this pool's own state folder.
- `--out DIR`: the output folder. Each run writes into `DIR/<data day>/`
  (`YYYY-MM-DD`), or `DIR/<moment>/` (`YYYY-MM-DDTHHMMSSZ`) for a moment that
  is not the end of a day. Folders are named by DATA time, never clock time.
- `--at MOMENT`: the one moment every question asks about, RFC3339 or Unix
  seconds. Default: 23:59:59Z of the last complete UTC day; with
  `--from-snapshot`, the snapshot's own moment.
- `--from-snapshot DIR`: answer every question from `DIR/replies/*.jsonl`.
  No network, no token, no token check. A saved reply is found by its
  question text (spacing ignored) and the moment.
- `--run-kind live|snapshot|whatif`: default `live`, or `snapshot` with
  `--from-snapshot`. A `whatif` run reads the state but writes none of it
  (it works on an in-memory copy); history never counts it.
- `--traffic-previous PATH`: the previous run's traffic discovery, so a
  change of EPP is reported as a change.
- `--traffic-result FILE`: with `--dry-run` only. The day's traffic check
  result, written by the recorder on a pods day; the pool's router
  questions follow its block, so the dry run lists the texts the snapshot
  run asks. A pool left out of it uses cluster.yaml's active routers.

From a snapshot, a question with no saved reply is its own result, "reply
not recorded", everywhere: `trust.replies_not_recorded` lists each one with
the reason, a metric's data gap and a liveness probe say
`reply_not_recorded`, a classifier input is in `saturation.inputs_not_recorded`
(missing, so the band is UNKNOWN), `raw_queries.jsonl` marks the line, and the
report opens with a REPLIES NOT RECORDED banner. Never 0, never empty, never a
silent skip. The run is partial (exit 6). A missing stale-endpoints reply
(failed, not sent, or not recorded) is `null`, not 0, in `trust` and in every
finding. It does not make the run DATA_SUSPECT, since nothing says the
telemetry is broken, but it was not checked either, so no finding can be
HEADROOM: one that would be is WATCH, with the override
`headroom_blocked_stale_endpoints_missing`.
- `--record-replies PATH`: as below.

`findings.json` starts with `header`: the shared output header
(`detectors/core/timing.py`): cluster ID, pool ID, the moment, the data day,
the run kind, whether history counts it, the snapshot ID, versions, and this
pool's traffic block. The runner reads the traffic block, not the exit code.

Without `--out`, output goes to `reports/<window id>/`. The window id is
`W24-YYYYMMDD` for a 24h window (UTC midnight to midnight), or
`W<hours>-YYYYMMDDTHH` for other lengths. Old state rows with the earlier
`w86400-<n>` ids are still read; they are matched by window index.

`run --out reports/` writes three files into `reports/<data day>/`:

- `findings.json` — every number the tool computed, plus coverage and trust.
- `report.md` — the rendered report: Incidents, Headroom, Watch, Data trust,
  Blind spots.
- `raw_queries.jsonl` — the exact queries issued, for audit only.

`run --record-replies PATH [--record-pool NAME]` also saves one JSON line per
question to `PATH` as each query returns: the label, the exact query text, the
moment asked about, and the raw Prometheus reply or the error. There is one
line per question; a failed reply never replaces a good one, so every failed
reply is also added to the errors file beside it (`errors.jsonl` beside a
`replies.jsonl`, else `<name>.errors.jsonl`). The pool ID on each line is the
pool this run is for (`--record-pool` overrides it). The bearer token is
scrubbed from every line. Recording changes no output. `--dry-run` sends and
records nothing.

The scrape-coverage fallback question (`trust.scrape_coverage_fallback`) is
always sent and saved in `raw_queries.jsonl` (and recorded with
`--record-replies`), even when `up{}` has data, so a replay of a day where
`up{}` came back empty has its reply. It is used only when `up{}` is empty.

### Exit codes

Same table in all three llm-d tools ([CONVENTIONS.md](../CONVENTIONS.md) section 9).

`run`: `0` ok, `1` unexpected crash (never returned on purpose), `2` usage or
config error, `3` safety refusal (bad env), `4` Prometheus unreachable or auth
failed, `5` state error (missing, locked, corrupt), `6` partial (some queries
failed; output written and marked).

`status` looks at the same moment a `run` would (`--at`, default the end of
yesterday, UTC), so "current window" is the window that run would fill.

`status`: `0` a run would probably add data, `20` current window already has
data, `21` Prometheus unreachable, `23` blocked by the safety check, `5` state
missing, unreadable or not writable. Apart from `5`, these are disjoint from the
`run` codes so a wrapper can tell them apart.

### How the verdicts are gated

- Pool saturation (`stage="effective"`): LOW < 0.40 <= MEDIUM < 0.60 <= HIGH
  < 0.85 <= CRITICAL. HIGH or above blocks a HEADROOM verdict.
- Preemptions over the window: 0 healthy, > 0 warn (WATCH), > 100 incident.
- Missing data is UNKNOWN, never LOW or 0. If saturation, capacity waiting or
  preemptions is missing, no HEADROOM verdict is given.
- Which EPPs serve the pool is worked out on every run by the shared traffic
  check (`detectors/core/traffic.py`, the same three questions in all three
  detectors): traffic per EPP over the day, and which pool each EPP reports.
  Shares are counted within the pool's own EPPs. The result is in
  `findings.json` as `traffic`, with `changes`, `to_confirm` and `reasons`.
  - `ok`: the expected EPP carries at least 90%. `adapted`: another EPP of the
    pool does (say a rollout to a new version); the run uses it and reports
    "active EPP changed from X to Y". `mixed`: no EPP reaches 90%; the run uses
    every EPP with traffic.
  - `unknown` or `setup_error`: the check cannot tell which EPP serves the
    pool. The pool's EPP rules stop: no EPP question is sent
    (`trust.skipped_queries` says which and why), pool saturation and stale
    endpoints are missing (not zero), the band is UNKNOWN, and no HEADROOM
    verdict is possible. Each finding carries the `epp_rules_stopped` override.
  - The traffic questions cover every namespace on purpose; every other
    question is scoped to the one pool.
  - The pods form (`traffic.form: "pods"`, from the recording key
    `pod_traffic_from` on, and every live run): traffic is asked per
    router pod. The EPP rules stop only with no router data (`stop_kind`);
    there is no `setup_error` and `to_confirm` is empty. A router with no
    app label is measured by its pods (`namespace="ns", pod=~"..."`).
    `provisional: true` means the pool ran on routers whose InferencePool
    could not be placed; its findings are watch-only. A stored day uses
    the form it recorded, so old days read as before. Details:
    `detectors/core/README.md`, "The pods form".
- In a namespace that holds several pools, the GPU questions are tied to the
  pool's servers by name: the server names come first from the pool's own
  vLLM series (scoped by its server label). On a day scoped by the endpoint
  lists (issue 177 step 2), the vLLM and GPU questions name the pool's
  listed pods, so no server-name question is asked; see "Pool members from
  the endpoint lists" in `detectors/core/README.md`.
- A peer group needs at least 5 servers (`min_score_n`). A pool whose role has
  fewer gets no peer finding for that role, and says so: `peer_scoring.reasons`
  in `findings.json` and a POOL TOO SMALL TO PEER-SCORE banner in the report.
  An empty result from a small pool is never "no outliers".
- Roles come from the pool's role label (`llm_d_ai_role` unless cluster.yaml
  says otherwise), with the pod name as fallback.

## When to run it

That is your decision. There is no scheduler in this package and nowhere to put
one. `--every`, `--interval`, `--schedule`, `--daemon`, and `--watch` are
rejected. If you do not invoke it, the windows you missed are recorded as explicit
gaps rather than as clean days.

## Reading the output

Three things trip people up:

1. **`z_robust: null` is not zero and not infinity.** It means no z-score exists,
   because the group's MAD was 0. The finding was scored by an absolute rule
   instead. Every number is serialized with `allow_nan=False`, so a bare
   `Infinity` can never reach a downstream reader.
2. **A gap is unknown, not healthy.** `windows_gap: 4` means nobody looked on four
   windows.
3. **The headline finding's z-score disagrees with its span, and both are
   right.** In the test replay the idle prefill pod has `z_robust: -2.43`
   (median 0.20, MAD 0.055, sigma 0.0815) against a 3.5 threshold, next to a
   `spread_ratio` of 155. The z does not fire because the group is genuinely
   wide. The span detector and the persistence gate carry that finding. The tool
   prints both numbers and explains the disagreement rather than hiding either.

`AGENT.md` has the full reading guide, written for an automated caller.

## Tests

From the root of the checkout, one run covers every test, this tool's
included:

```
python -m pytest -q
```

No test touches the network. Everything runs against fixtures in
`tests/conftest.py`.

## Layout

```
peer_group.py           all collection, all math, the CLI
__main__.py             `python3 -m detectors.peer_group`
config/                 metrics, thresholds, schema
schemas/                JSON Schema for findings.json and status.json
tests/                  the suite
AGENT.md                instructions for an automated caller
```

# llm-d headroom

Finds performance headroom in an llm-d serving cluster by reading Prometheus,
and keeps a record of what it found so the same questions can be asked again
later and the answers compared.

It is a measurement tool, not a tuning tool. It never changes the cluster,
never sends an inference request, and never decides when to run.

The thing it is most careful about is **not giving you a number it cannot
support.** A missing metric produces a "dark" entry with no number at all,
rather than a confident zero. Every figure carries a confidence tier, and
every figure shows its own work.

## Requirements

- Python 3.11 or newer
- `requests` and `PyYAML`

From the root of the checkout:

```
python3 -m venv .venv
.venv/bin/pip install -r detectors/headroom/requirements.txt
```

Nothing else. No Kubernetes client (the package asserts at startup that one
is not even importable), no database server, no scheduler.

## Setup

All three llm-d tools (rule pack, peer group, headroom) read the same
environment variables:

```bash
export PROM_URL=https://thanos-querier.example.com   # full base URL; a trailing /api/v1/query is fine too, any other path is refused
export PROM_TOKEN_FILE=~/.prom_token                 # preferred: token in a file (chmod 600)
# export PROM_TOKEN=...                              # fallback: token inline. PROM_TOKEN_FILE wins if both are set
```

This tool also reads:

```
export HEADROOM_STATE=~/.local/state/llm-d-headroom-ledger   # this is also the default

python3 -m detectors.headroom init-state
```

`PROM_URL` is the only host the package is permitted to contact. The network
allowlist is derived from it and starts empty, so a request made before
preflight fails closed rather than going somewhere unexpected.

`HEADROOM_STATE` holds a SQLite database (`headroom_state.db`) and the output
files (`runs/opportunities-<window>.json`). You can override
it per-invocation with `--state`. One state folder holds one pool's state:
the first run writes `pool.json` there, and a run for another pool in the
same folder is refused (exit 5). `status --cluster ... --pool ...` is refused
the same way, so one pool's state is never reported under another pool's
name. Give each pool its own `--state`. A missing or empty state folder is
set up by `run`, but only after the environment refusals pass: a refused
run writes nothing.

Old names. An earlier version called this tool the headroom ledger, so a
state folder from before the rename holds `ledger.db` and
`runs/ledger-<window>.json`. In Ascender "ledger" means only the case
ledger, so the files were renamed. A command that writes the state (`run`, `init-state`, `prune --apply`) moves the
old names to the new ones first and says so on stderr; nothing in the files
changes, and running it twice is safe. A command that only reads (`status`,
`show`, `diff`, a dry run, a what-if) reads the old names and moves nothing.
If an old name and its new name are both there as different files, the tool
refuses (exit 5) and changes nothing: compare them, keep one, remove the
other. Outputs already written elsewhere keep their names: a snapshot's
verdict is a record, and Ascender reads either name. In an `--out` day folder,
a rerun of that day replaces `ledger.json` with `opportunities.json`, as a
rerun always replaced the day's output. The code is in `state_names.py`.

## Running it

```
python3 -m detectors.headroom run --cluster cluster.yaml --pool <pool-id> --mode tokens_and_dollars
```

`--cluster` is the cluster file that lists the pools and their EPPs. Every
namespace, EPP name and label in the queries comes from the pool's entry
there; the tool itself holds no cluster name. `--pool` is needed when the
file lists more than one pool. `status` takes the same two flags. A run,
a dry run or `status` without `--cluster` is refused (exit 2). When an
EPP name of the pool also exists in another namespace, every EPP query of
the pool also names the pool's namespace, so two pools' EPPs never mix.

Every output JSON starts with the shared `header` (cluster, pool, the
moment, its data day, the run kind, and this pool's traffic block). The
last line of stdout is the path to the JSON document. Warnings go to
stderr, so that stays true however many warnings there are.

Useful flags:

| | |
|---|---|
| `--mode tokens_only` | Omit every dollar and GPU-second figure. Omitted, not zeroed. |
| `--at MOMENT` | The one moment every question asks about: ISO-8601 UTC or Unix seconds. Default: 23:59:59Z of yesterday (the last complete day), or the snapshot's moment. Pins the observation window and makes the run reproducible. |
| `--state DIR` | This pool's own state folder (also accepted before `run`). |
| `--out DIR` | Output folder. Outputs go to `DIR/<data day>/opportunities.json` and `report.md`, named by the day asked about, never by the clock. A value that looks like the old path template (a `{placeholder}`, or ending in `.json`) is refused. |
| `--from-snapshot DIR` | Answer every question from `DIR/replies/*.jsonl`. A saved reply is found by its question text (spacing ignored) and the moment. Sends nothing, reads no `PROM_URL` and no token. A question with no saved reply is its own result, "reply not recorded": it is listed under `replies_not_recorded` with what needed it, the entry that needed it is listed under `skipped`, and the window is recorded as contaminated. Never an empty reply and never a zero. |
| `--run-kind live\|snapshot\|whatif` | Default `live`, or `snapshot` with `--from-snapshot`. A `whatif` run says so in its header and does not count for history. It works on an in-memory copy of the database: it reads the real history and changes nothing in `--state` (no rows, no `pool.json`, no saved replies, no new folder). It needs `--out`, and refuses any output path inside the state folder. |
| `--traffic-previous PATH` | The previous run's traffic discovery JSON, so a change of EPP is reported as a change. |
| `--traffic-result FILE` | With `--dry-run` only: the day's traffic check result, written by the recorder on a pods day. The pool's router questions follow its block, so the dry run lists the texts the snapshot run asks. A pool left out of it uses cluster.yaml's active routers. |
| `--report '{state}/reports/report-{window_id}.md'` | Also render a human-readable report. |
| `--raw '{state}/raw/{window_id}-{run_id}.json'` | Write a cut-down audit copy of the query results (parsed samples, not the raw reply). Written only after a fully successful run. |
| `--record-replies PATH` | Save one JSON line per question to `PATH` as each question returns, in the shared core reply format: label, exact query, moment asked about, and the raw Prometheus reply or the error. Asking the same question again replaces its line. Errors are recorded too, so a run that fails halfway still leaves every reply it got. The bearer token is scrubbed. Without this flag a live run saves the same lines to `<state>/replies/<data day>.jsonl` (failures also to `<data day>.errors.jsonl`). `--dry-run` records nothing. |
| `--record-pool NAME` | Pool name written on each recorded line. Default: the `--pool` this run is for. |
| `--invoked-by 'alice@laptop'` | Provenance string. Changes no number. |

To ask whether running now would tell you anything new:

```
python3 -m detectors.headroom status --cluster cluster.yaml
```

`status` is advisory. It reads the state, makes at most one light
Prometheus probe, and writes nothing — not a measurement, not a window, not
a row in the run table. Before the probe it checks the same environment
refusals as `run`; if one fails it sends nothing and exits `23`. Its `recommend` field is a hint for a human or a
calling agent to weigh; nothing in this package reads it.

Other subcommands:

```
python3 -m detectors.headroom show W24-20261112          # print a stored window
python3 -m detectors.headroom show --current-window-id   # which window is "now"?
python3 -m detectors.headroom diff W24-20261111 W24-20261112
python3 -m detectors.headroom export-schema              # the output JSON Schema
python3 -m detectors.headroom prune --keep-windows 90    # dry run
python3 -m detectors.headroom prune --keep-windows 90 --apply
```

`prune` reports what it would delete unless you pass `--apply`. Nothing in
this package ever prunes on its own.

## Exit codes

The shared table for the three llm-d tools (see [CONVENTIONS.md](../CONVENTIONS.md) §9).

Run: `0` ok, `1` unexpected crash (never returned on purpose), `2` usage or
config problem, `3` safety refusal (bad env, allowlist, preflight), `4`
Prometheus unreachable or auth failed, `5` state problem (missing, locked,
corrupt), `10` a number disagreed with its own shown work (replay mismatch).

`status`: `0` worth running, `20` no new data, `21` Prometheus unreachable,
`23` blocked (safety, data trust, or thin coverage). If `status` cannot read
its own state it exits `5`, the shared state-error code.

## What it reports

Five opportunity models run behind one interface. On the tests' invented
day they resolve to:

| | |
|---|---|
| Prefill KV imbalance | ~9.29 pods' worth of idle capacity, `modeled` |
| Prefix placement | ~3.6M recoverable prefill tokens/day, `modeled` |
| NIXL transfer expiry | 150 re-prefills/day, `measured` |
| Request waste | **dark** — the metric does not exist here |
| Dark instrumentation | **dark**, three entries |

Two of the five produce no number, and that is the intended result rather
than a failure. "We cannot see this" is a finding, and it is often the most
actionable one, because the fix is usually a single unset flag.

### Confidence tiers

Every value is `measured`, `modeled`, or `speculative`, per unit rather than
per entry. Tiers degrade along a conversion chain: a measured count that is
multiplied by a guessed constant comes out speculative. No dollar figure is
ever `measured`, because the GPU-hour price is a public list price and not
anyone's actual billing rate.

Each entry leads with its best-tiered unit, not its biggest number, so the
headline is the strongest claim available rather than the loudest one.

### Observation windows

State is keyed on fixed-length buckets of **data** time, not run time and
not calendar days. Two consequences:

- Running the tool five times in one afternoon records **one** observation.
  Nothing ages five times and nothing closes because you re-ran it.
- A window with no run is a **gap** — missing coverage, never a window
  where a number was low. A window whose telemetry was broken is
  *contaminated*, tracked separately because the human fix is different.

Good data can overwrite a contaminated window. Contaminated data can never
overwrite good data.

## What it will not do

- No Kubernetes write verbs anywhere, in code or in documentation.
- No code path can reach a model endpoint.
- No scheduler. `--every`, `--interval`, `--schedule`, `--daemon`, and
  `--watch` are rejected with an explanation. When to run is the caller's
  decision, always.
- No arithmetic is left to the consumer. If a number is useful, it is in
  the output already.
- No number is published that disagrees with its own shown work by more than
  0.5% — the run aborts instead.

These are enforced by the test suite, not just documented. See
`tests/test_constraints.py`.

## Tests

From the root of the checkout, one run covers every test, this tool's
included:

```
python -m pytest -q
```

No network access, no cluster access, no clock dependence. Every query is
served from a fixture recorded from the reference cluster.

## Layout

```
headroom.py          CLI and document assembly
__main__.py          `python3 -m detectors.headroom`
opportunities/       the five models, one interface
promql.py            query transport, allowlist, retry seam
guards.py            absent vs scraped-but-flat vs sampled vs present
units.py             confidence tiers and conversions
rank.py              confidence-discounted ranking
windows.py           observation-window keying
state.py             the SQLite state (headroom_state.db)
state_names.py       the state's file names, and the move from the old ones
schema.sql           STRICT tables; bad states are unrepresentable
metrics_manifest.yaml  metric names and their guard rules
report.py            markdown rendering
AGENT.md             instructions for whoever drives the CLI
```

## The cost model is the pool's own

Every cost constant, with its provenance, is in the pool's cost model in
the workspace: `cost-models/<pool>.yaml`, beside cluster.yaml (Phase 1 step
8). Model, price and fleet differ from pool to pool, so this package holds
none, and a pool without its own is refused, naming the file: nothing is
borrowed from another pool. The served model in the output is the pool's
`model` in cluster.yaml (`null` when it declares none). A cost model that
names the namespace it was written for (its `cluster` key, as older cost
models have it) and that is not the pool's namespace is warned about
(`cost_model_other_pool`).
`status`, `show` and `prune` read the window length from the pool's cost
model too, unless `--window-hours` is given.

Headroom's own settings, `windows.window_hours`, `windows.lookback_hours`,
`windows.guard_window_days`, `windows.absent_window_hours` and
`pinned_config.stale_after_days` (`TOOL_SETTINGS` in config.py, with their
standard values), must each be a whole number above 0: a cost model
that leaves one missing or empty, or gives another value, is refused,
naming each one, and none is filled in. The cost draft
gives the standard values. A count read over a lookback other than
24 hours is turned into a count per day (times 24 / `lookback_hours`),
and the shown work has that step, so every `/day` figure is per day
whatever the lookback (issue #370). An empty `fleet.gpus_per_pod` (a CPU-only
pool, or no DCGM) is allowed: HL-002 then stays in effective pods and
shows no GPU-second or dollar figure.

Every other value a cost model may leave empty, and a run never stops on
one (issue #19). What is left out (`empty_value_effect` in config.py):

- `cost.usd_per_gpu_hour` empty (or not a number of 0 or more), or
  `throughput.prefill_tokens_per_gpu_second` empty (or not a number above
  0): headroom shows dollar figures only when both are given, so a
  `tokens_and_dollars` run runs as `tokens_only` and warns
  (`price_not_given`, or `throughput_not_given` when the price is given).
  No dollar total or ranking reads a missing figure as $0. In tokens_only,
  an entry with no throughput keeps its token and request figures and
  says why in a caveat.
- `output.default_mode` empty: `tokens_only`.
- `fleet.gpus_per_pod` not a number above 0: as if empty (above).
- In a `tokens_and_dollars` run, an open entry with no dollar figure
  (HL-002 with no GPUs per pod) is named in a `dollars_missing` warning: it
  ranks last and is not in the dollar total. A run with no dollar figure at
  all has no total (`null`), never $0.
- A per-entry model setting (`ENTRY_SETTINGS` in config.py: the HL-001
  haircut, HL-003's wasted-prefill fraction, HL-004's re-prefills per
  expiry) empty or out of range: that entry is skipped, listed under
  `skipped` with kind `value_not_given` and its reason. An empty HL-002
  gate level leaves its gate unknown, so HL-002 is suppressed. The cost
  draft gives each standard value.
- A number an entry must have that Prometheus answers with nothing or NaN
  (HL-004's average prompt length on a day that counted no prompts): that
  entry is skipped, with kind `no_value` and the question. The other
  entries go on. A query that fails (an HTTP error) still stops the run.
- A pinned value not given, or given with no usable `verified_on` date
  (YYYY-MM-DD): listed in
  `pinned_constants` with `given` or `dated` false, warned about
  (`pinned_constant_not_given`), never stale and never recorded in
  `pinned_constant_check`. HL-004 says when `engine_ttl` is not known.

## Who should read AGENT.md

Anyone driving the CLI, human or automated. It covers what to run, how to
describe each confidence tier without overstating it, why a gap is not a
zero, and the arithmetic you must not do yourself.

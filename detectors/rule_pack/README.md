# llm-d rule pack

A read-only Prometheus checker for one llm-d 1.0 pool. It evaluates 39 fixed
rules and writes a JSON file of verdicts. Nothing else.

The pool's namespace and EPP come from `cluster.yaml` (`--cluster PATH`, plus
`--pool ID` when it declares more than one pool), read by `detectors/core`.
The rule files never name them; they use variables: `$VLLM_SELECTOR`,
`$NAMESPACE_SELECTOR`, `$EPP_SELECTOR`, `$DCGM_SELECTOR`, `$ROLE_LABEL`,
`$NAMESPACE`, `$EPP_ACTIVE` and `$LOOKBACK`. An unknown variable is an error.
`lint` refuses a rule that writes out a namespace or an EPP, a vLLM or GPU
question scoped only by `$NAMESPACE_SELECTOR`, an EPP question without
`$NAMESPACE_SELECTOR` (`$EPP_SELECTOR` carries no namespace), a selector that
names no metric, and a metric-name pattern that hides its family (such as
`{__name__=~"vll.*"}`). Cluster names are compared whole, so a short name
never matches part of a word. No rule may pick a workload by name in any
metric: a written-out matcher on a label such as `pod`, `container`, `app`
or `name`, a written-out value that mentions `epp`, or (with `--cluster`) a
pattern that matches one of the cluster's names is refused.

The names are filled in one question at a time. A question the pool cannot
fill (for example `$EPP_SELECTOR` for a pool with no EPP in use) stops only
its own rule, which asks nothing and says why. The other rules run.

It is built to find **headroom**, not outages. The cluster it targets is
healthy; the interesting question is what is being wasted and what changed.

## What it does and does not do

It reads Prometheus. That is the only thing it talks to.

- No Kubernetes write verbs. No `apply`, `patch`, `scale`, `rollout`, `delete`.
- No inference requests, ever. It refuses to start if any inference-client
  environment variable is set.
- It also refuses to start if a write-capable cluster credential is named in
  its environment (even with an empty value), or if a Kubernetes client
  library for Python is installed. The three lists are shared by all three
  detectors (`detectors/core/safety.py`).
- Redirects are never followed. A redirect could lead to another host.
- No scheduling. It runs once and exits. There is no cron entry, no timer, no
  daemon, and no `--every` flag. When to run is the caller's decision.
- No shelling out. The script never invokes another process.

Each of those is enforced by a test, not just by this paragraph.

## Install

Python 3.11 or newer. Two dependencies, plus the shared plumbing in
`detectors/core` from this repo (no extra install: run from the checkout, or
install the repo).

From the root of the checkout:

```
python3.11 -m venv .venv
.venv/bin/pip install -r detectors/rule_pack/requirements.txt
```

All three llm-d tools (rule pack, peer group, headroom) read the same
environment variables:

```bash
export PROM_URL=https://thanos-querier.example.com   # full base URL; a trailing /api/v1/query is fine too
export PROM_TOKEN_FILE=~/.prom_token                 # preferred: token in a file (chmod 600)
# export PROM_TOKEN=...                              # fallback: token inline. PROM_TOKEN_FILE wins if both are set
```

URL precedence: `--prom-url`, then `PROM_URL`, then `url` in
`config/prometheus.yaml`. Only three URL paths are ever contacted:
`/api/v1/query`, `/api/v1/query_range`, `/api/v1/status/buildinfo`. A URL
carrying anything else is refused at startup.

Supply a **Prometheus-scoped read token** — never a kubeconfig credential with
write verbs. First match wins:

```
--token-file /path/to/token      # explicit
PROM_TOKEN_FILE=/path/to/token   # env, file
PROM_TOKEN=...                   # env, inline
```

The token is never written to the config, never logged, and scrubbed from
error text.

## Invocation

Three one-shot subcommands, plus four for rule history (below). Run them
from the root of the checkout (the folder that holds `detectors/`).

```
.venv/bin/python -m detectors.rule_pack lint      # validate the rule files. no network.
.venv/bin/python -m detectors.rule_pack status --cluster cluster.yaml   # readiness facts. runs NO rules.
.venv/bin/python -m detectors.rule_pack run --cluster cluster.yaml      # evaluate the pack, write verdicts.json
```

`run` writes `reports/<data day>/verdicts.json`. Every run asks about one
fixed moment (`--at`; by default 23:59:59Z of the last complete UTC day), and
the folder is named by that moment's day, not by the clock. Useful flags:

| flag | effect |
|---|---|
| `--cluster PATH` | cluster.yaml: the pools and EPPs. Needed by `run` and `status`; optional for `lint` (then it also refuses the cluster's names written out in a rule) |
| `--pool ID` | the declared pool to run for; needed when cluster.yaml declares more than one |
| `--only id1,id2` | evaluate just these rules |
| `--family sanity` | evaluate one family |
| `--dry-run` | print the queries, send none |
| `--fixtures DIR` | read canned responses instead of Prometheus |
| `--out DIR` | output folder: the report goes in `DIR/<data day>/verdicts.json`. A path ending in `.json` is the file itself (the old form) |
| `--at MOMENT` | the one moment every question asks about (RFC3339 or Unix seconds). Default: the snapshot's moment with `--from-snapshot`, else 23:59:59Z of the last complete UTC day |
| `--from-snapshot DIR` | answer every question from a recorded snapshot (`DIR/replies/*.jsonl`, the shared reply format). No network, no Prometheus URL and no token are used or checked. A saved reply is found by its question text (spacing does not count) and the moment |
| `--run-kind KIND` | `live` (default), `snapshot` (default with `--from-snapshot`) or `whatif`. History counts live and snapshot runs, never what-if runs. A what-if run writes `DIR/<data day>/whatif/verdicts.json`, beside the real report, and refuses an `--out` file that holds a live or snapshot run |
| `--no-state` | do not write the last-run marker or history |
| `--state DIR` | where the last-run marker lives (default `state/` in the package, or `state/<pool>/` when cluster.yaml declares several pools; `reports/` likewise) |
| `--lookback 7d` | override every rule's `$LOOKBACK` |
| `--record-replies PATH` | write one JSON line per question to PATH (raw body, status, errors; the token is scrubbed). The file is rewritten with temp file + rename after each reply; asking the same question again replaces its line, so the file holds what the newest run saw. Every failed reply is also kept in an errors file beside it (`errors.jsonl` next to `replies.jsonl`, else `<name>.errors.jsonl`). After the run's outputs are written, also sends the value and corroborate queries a guard skipped, labelled `<rule>/value[x]+skipped`. Those never change a verdict or an output file. Nothing is recorded without this flag, or with `--dry-run` |
| `--record-pool NAME` | pool name written into each reply line (default: the run's pool; the cluster-wide traffic questions are `_cluster`) |
| `--traffic-previous PATH` | the previous run's traffic discovery (the runner's discovery file, or a previous `verdicts.json`), so a change of active EPP is reported once, as a change. On a pods day `verdicts.json` saves it in the traffic carry's shape, so the next run keeps the history |
| `--traffic-form FORM` | a live run only: ask the traffic check in this form, `legacy` or `pods` (default `pods`). A stored day replayed against a local Prometheus keeps the form it recorded |
| `--traffic-result FILE` | with `--dry-run` only: the day's traffic check result, written by the recorder on a pods day. The pool's router questions follow its block, so the dry run lists the same texts the snapshot run asks. A pool left out of it uses cluster.yaml's active routers |

### Exit codes

Same numbers as the sibling llm-d tools. `status` owns 0 and 20–23, a
separate range, so a wrapper cannot read "status: no new data" as "run: found
warnings".

| code | `run` | code | `status` |
|---|---|---|---|
| 0 | all clear | 0 | ready |
| 1 | unexpected crash (never on purpose) | 20 | no new data |
| 2 | config or usage error | 21 | Prometheus unreachable |
| 3 | startup safety check failed | 22 | lint failed |
| 4 | Prometheus unreachable | 23 | startup safety check failed |
| 5 | history file cannot be read or written (history commands) | | |
| 6 | partial run (some rules absent, errored or stopped) | | |
| 7 | findings | | |
| 8 | lint failed | | |
| 9 | query/time budget exceeded | | |

For `run`, codes 2, 3, 4 and 8 mean there is no usable output.

## Reading the output

`verdicts.json` carries a verdict per rule, each with a formatted value, an
`explain` sentence, the thresholds that were applied, and any baseline drift.
**The package computes every number.** A consumer never needs to do arithmetic.

The one thing to understand: a missing metric produces `value: null` and
`value_fmt: "not collected"`, never `0`. A confident zero on a metric nobody
is collecting is worse than no monitoring at all, so the pack refuses to
produce one.

Division by zero is an `error`, never `0` and never `inf`.

From a snapshot (`--from-snapshot`), a question with no saved reply is its
own result, never `0`, never empty, and never `"not collected"` (that means
the metric is absent): a value or guard question gives the verdict
`not_recorded` (`value_fmt: "reply not recorded"`, error reason
`reply_not_recorded`); a corroborate value reads `"reply not recorded"`; a
missing downgrade reply keeps the warning at full strength and the
`downgrade_blocked_reason` starts with `saturation reply not recorded`.
Each rule lists its missing questions in `replies_not_recorded`, the run
lists every one (with the moment) in the top-level `replies_not_recorded`,
`counts.not_recorded` counts the rules, and the run exits 6 (partial). In
`history`, a day a rule was `stopped` or `not_recorded` is not a day with
data for it (`not_judged_days`).

### The traffic check and the `stopped` verdict

Before any rule, `run` asks the shared traffic check (`detectors/core`,
`traffic/`) two things for the whole cluster: the requests each EPP served
over the day (`llm_d_epp_request_total`), and which pool each EPP reports.
The question texts are core's, the same in all three detectors, so a
snapshot answers them once. Shares are taken inside the pool's own EPPs.
The result is the pool's traffic block, `header.traffic` in `verdicts.json` (status, EPPs in
use, `changes`, `to_confirm`, `reasons`), plus `traffic_discovery`, which the
next run can read with `--traffic-previous PATH` so a change is reported as
a change once.

| status | what the run does |
|---|---|
| `ok` | uses the expected EPP |
| `adapted` | traffic moved to another EPP of the pool (a rollout): uses it, and says what changed |
| `mixed` | several EPPs share the traffic: uses all of them |
| `unknown`, `setup_error` | the check cannot tell which EPP serves the pool: the pool's EPP rules stop (`setup_error` only on a legacy day) |

A stopped rule has verdict `stopped`, `skipped_reason: epp_rules_stopped`,
and asked nothing. Which rules stop is decided by reading each rule's value
and guard questions (does it use `$EPP_SELECTOR`?), never from a hand-kept
list. A rule whose only EPP question is context (a corroborate value) still
runs; that value is `"not asked"`. A downgrade question that cannot be asked
leaves the raw severity standing. `stopped` with `scope_unavailable` means
some other variable cannot be filled for this pool, such as a question
scoped by the namespace only when two pools share the namespace. The run
exits 6 (partial). A runner reads `header.traffic`, not the exit code.

**The pods form.** From the recording key `pod_traffic_from` on, a day
records requests per router pod (with the served name) instead of per app
label, and the check runs in the "pods" form (`header.traffic.form`). A
live run always uses it; a stored day uses the form it recorded, so old
days give the same verdicts as before. In the pods form:

- the EPP rules stop only when there is no router data: no traffic reply,
  no which-pool reply, or no router of the pool carried traffic
  (`stop_kind`). There is no `setup_error`, and `to_confirm` is empty;
- a router with no app label is still measured, by its pods
  (`namespace="ns", pod=~"..."`; in a rule's `{$NAMESPACE_SELECTOR,
  $EPP_SELECTOR}` the namespace is written once); a labelled router keeps
  today's text;
- `provisional: true` means the pool ran on routers whose InferencePool
  could not be placed in a pool (`provisional_why` says why). The verdicts
  are real, but the runner treats that pool-day as watch-only;
- `report` says how each InferencePool was placed that day.

Details: `detectors/core/README.md`, "The pods form".

### The output header

`verdicts.json` starts with `header`, the shared detector header
(`detectors/core`, `timing.py`): `cluster_id`, `pool_id`, `moment`,
`data_day`, `run_kind`, `counts_for_history`, `snapshot_id`, `tool`,
`versions`, and the pool's `traffic` block.

When two pools share a namespace, the GPU questions name the pool's own
servers: the run asks for them first (`group by (pod)` over the pool's vLLM
series, label `servers.pods`). With one pool in a namespace this is never
asked. `--dry-run` lists that question; it cannot list the GPU questions,
because their text names the servers the reply returns. From a snapshot with
no reply to it, the GPU rules are `not_recorded` and name `servers.pods`.
On a day scoped by the endpoint lists (issue 177 step 2), the vLLM and GPU
questions name the pool's listed pods, so no server-name question is asked;
see "Pool members from the endpoint lists" in `detectors/core/README.md`.

`run.cluster.model` is the pool's `model` from cluster.yaml, or `null` when
it declares none, never another pool's.

## Per-pool facts: fitting and baselines (Phase 1 step 8)

A rule file says what a rule asks and how it computes. It holds no alert
level, no threshold source or note, and no baseline: lint refuses a rule file
that sets one. Those are per-pool facts in the workspace, the folder that
holds cluster.yaml, read through `detectors/core/facts.py`:

| File | What it holds |
|---|---|
| `rules/fitted.yaml` | per pool, per rule: `state` (on, off or blind), `why`, `levels` (`warn_above`, `crit_above`, `warn_below`, `crit_below`, `expect_zero`, `expect_nonzero`, `saturation_threshold`, `baseline_drift_warn_pct`), `threshold_source`, `threshold_note` |
| `baselines/<pool>/rule-pack.yaml` | per rule: `baseline`, `baseline_by_label`, `baseline_date` |

- No `rules/fitted.yaml`, no entry for the pool, or no baselines file for the
  pool: `run` and `lint --cluster` stop with a config error that names the
  file. Nothing is borrowed from another pool.
- A rule the pool's fitting does not list: verdict `stopped`,
  `skipped_reason: not_fitted`. Nothing is asked.
- An `on` entry that does not lint (a `threshold_source` with no alert
  levels, levels with no source, an unknown source, a source that needs a
  note without one, warn above crit, or a cluster name in the note): verdict
  `stopped`, `skipped_reason: bad_fit_entry`, with the reason and what to
  write. One bad entry stops only that rule; the pool's other rules still
  run, and `run` and `lint --cluster` say so. Fit entries are written by
  people and by tools, so they are judged per rule. Errors in the pack's own
  rule files still fail `lint` (exit 8), and a fitted.yaml the
  reader cannot parse at all is still a config error. Only `on` entries are
  checked: an `off` or `blind` rule is never judged.
- A rule whose own file fails the lint, in `run` and `run --dry-run` only:
  verdict `stopped`, `skipped_reason: rule_lint`, with the check (L1 to L4)
  and the error. Nothing is asked, and the pool's other rules still run;
  stderr names the rule (`lint skip:`). L2 errors depend on the names in
  cluster.yaml, so CI cannot catch them all, and the workspace's owner cannot
  fix a pack rule. `lint` stays strict (exit 8). Errors that are not about
  one rule (a file that does not parse, a duplicate rule ID, a cycle in
  `requires`) still stop the run, and so does a pool whose every rule fails
  the lint: it is left out of the day's list with that reason. The owner
  hears about it once per rule: the tick writes one `rule-lint` inbox item
  that names the rule, the error and the pools, and closes it by itself on
  the first later day a pool runs the rule (ascender/rule_lint.py).
- State `off` or `blind`: verdict `skipped`, `skipped_reason: fitted_off` or
  `fitted_blind`, with the fitting's `why`. Nothing is asked.
- A rule with no baseline entry has no baseline for the pool (shown as `—`).
- The fitting may name a rule the pack does not have: that is reported
  (`lint note`, a warning in `run`), not fatal.
- A renamed rule lists its old IDs in `old_ids`. An entry in the fitting
  or the baselines under an old ID is still read, and `run` warns: rename
  the entry. The pack and the workspace may change on different days.
- A rule may list corroborate names in `corroborate_empty_means_zero`.
  Such a value reads an empty reply as `0`, not `"not collected"`. It is
  only for a count over a metric the rule's presence guard proves is there,
  such as `count(increase(x[1d]) > 0)`, which has no series when no pod
  passes the filter. It applies only after the rule's own value had a
  sample, and lint refuses it without a presence guard. The NIXL rule uses
  it for its count of affected prefill pods (tool problem #10).
- `rules_dir_sha256` covers the rule files and the pool's fitting and
  baselines. Each rule's `rule_sha` is the hash of the rule with its fitting
  and baselines added, so it moves only when how the rule is judged moves.

The old router rule (its ID was `epp-v<N>-is-the-only-router`, after an EPP version; old metric
`llm_d_epp_disagg_decision_total`) was deleted in Phase 1 step 9. The shared
traffic check does its job, per pool. Its old lines in the run history keep
the old ID. In a by_label rule's baselines `$EPP_ACTIVE` and
`_other_declared_epps` stand for the pool's EPPs in use and its other
declared EPPs, by cluster.yaml's roles (no rule uses them today).

Each verdict also says where its alert levels came from, in
`threshold_source` and `threshold_note`:

| `threshold_source` | Meaning |
|---|---|
| `measured` | The level is a value counted on this cluster, such as a pod count |
| `structural` | A yes/no fact (present or absent, zero or not). Nothing to tune |
| `any_occurrence` | "Above 0": any single event is worth reporting |
| `published` | A standard value from outside this project |
| `hand_picked` | A judgment call with no data behind it |

A rule with several levels is labelled by its weakest one. Most rules are
`hand_picked` today. A `warn` or `crit` from a hand-picked level means "past a
line someone chose", not "past a known limit". Lint fails if a rule with alert
levels (after its fitting is added) has no `threshold_source`.

## Rule history

The rules are a first guess. To tune, remove or add rules you need a record
of how each one behaved, so every `run` adds one line to
`state/history/runs.jsonl`. History never changes a verdict or an exit code.
`--no-state` turns it off. History counts live runs and runs from a snapshot;
a what-if run (`--run-kind whatif`) never writes a history line or the
last-run marker, and a what-if line found in the file is never counted.

```
.venv/bin/python -m detectors.rule_pack history                       # review report, last 30 days
.venv/bin/python -m detectors.rule_pack history --days 90 --json      # same, as JSON
.venv/bin/python -m detectors.rule_pack label kv-utilization-cv acted # what you did about a firing
.venv/bin/python -m detectors.rule_pack miss "TTFT p99 doubled, nothing fired" --source incident
.venv/bin/python -m detectors.rule_pack import-history reports/*/verdicts.json
```

These four read and write local files only. No network, no token.

| File | One line per | Written by |
|---|---|---|
| `runs.jsonl` | run: each rule's verdict, value, levels, and a hash of its definition | `run`, `import-history` |
| `labels.jsonl` | firing (warn, crit or drift) a person judged: `acted`, `already_knew`, `ignored`, `wrong` | `label` |
| `misses.jsonl` | problem found another way, with the rule that should have caught it, if any | `miss` |

Days are data windows (`W24-YYYYMMDD`, UTC), same as the sibling tools. A day
with no run is a gap. An incomplete run is not evidence. If one day has
several runs, the latest counts, but a run that judged a rule beats a later
one that could not (`stopped`, `not_recorded`). Fixture runs are kept but
left out of the report unless you pass `--include-fixtures`.

History is per pool. Every line names its pool. `history`, `label` and
`miss` take the pool from `--pool` (or the one pool of `--cluster`) and read
only that pool's lines (and old lines that name no pool); other pools' lines
are skipped and counted. A history file that holds several pools, with no
pool given, is refused (exit 5): results are never added up across pools.

`history` lists, per rule: days with data, days fired, drift days, blind
(absent or error) days, labels, firings still waiting for a label, value
min/median/p95/max, how close it came to its line, baseline age, and the
days its definition changed. Then it raises review flags:

| Flag | Suggests |
|---|---|
| `noisy` | fires most days; is anyone acting on it? |
| `not_actionable` | most labels are `ignored` or `already_knew`: loosen, demote or remove |
| `wrong` | a person said a firing was wrong |
| `missed` | a miss names this rule: too strict, or the query is wrong |
| `silent` | never fires; too strict, or no longer needed. Not raised for `any_occurrence` or `structural` rules, which are meant to stay quiet |
| `near_line` | never fired but came close |
| `blind` | absent or error on several days |
| `stale_baseline` | baseline is old; re-measure it |
| `changed` | definition changed in the period, so the numbers mix two rules |
| `not_in_pack` | in history, but no longer in `rules/` |

Misses with no rule named are listed as candidates for new rules.

The flag levels are `hand_picked` (2026-11-18), listed in
[CONVENTIONS.md](../CONVENTIONS.md) section 10. They decide what gets looked at, never what is healthy.

## Writing the note

`AGENT.md` is the operating manual for whoever or whatever turns
`verdicts.json` into a markdown note for a human. Read it before writing one.
It is the single copy of those instructions — this README does not restate
them.

## Layout

```
rules/            the 39 rules, four YAML files, read in filename order
run_rules.py      all the code and the CLI
__main__.py       `python3 -m detectors.rule_pack`
requirements.txt  the two dependencies
config/           prometheus.yaml. no secrets.
tests/            pytest suite. no network, by construction.
state/            last-run marker, and history/ (runs, labels, misses)
AGENT.md          instructions for the calling agent
```

## Tests

From the root of the checkout, one run covers every test, this tool's
included:

```
python -m pytest -q
```

No test reaches the network. Fixtures and fakes only.

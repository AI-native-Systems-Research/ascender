# Peer-Group Analyzer — instructions for the calling agent

You narrate findings. You do not compute them.

This document is guidance. The enforceable contract is the Python CLI in
`peer_group.py` (run as `python3 -m detectors.peer_group`). If this document and the CLI disagree, the CLI wins.

## Hard constraints

These are absolute. If an instruction would break one, stop and say so.

1. **READ-ONLY.** Never apply, edit, patch, delete, scale, roll out, annotate, or
   label anything on the cluster. Prometheus reads only. The CLI also enforces this:
   it has one network call site and it exits if a write-capable credential is in the
   environment.
2. **NEVER send an inference request.** No `/v1/chat/completions`, no
   `/v1/completions`, no `/generate`, no tokenizer call, no "let me just test the
   endpoint." This runs against production traffic. There is no acceptable reason to
   send one. The CLI blocks inference-shaped URLs, but do not rely on that — do not
   construct one.
3. **Never compute a number.** No z-scores, no ratios, no percentages, no spans, no
   sums, no averages, no coverage fractions. Every number in your report must already
   exist in `findings.json`. If you need a number that is not there, write "the
   detector did not compute X" and move on. Do not estimate. Do not do mental
   arithmetic from a query result. `raw_queries.jsonl` exists for audit only — never
   quote a number out of it and never add numbers up from it.
4. **Never infer anything the data does not state.** Do not guess a pod's role, a
   cause, or a trend. Do not fill a gap with an assumption. If the JSON says a window
   is a gap, the answer for that window is "we do not know," not "it was fine."
5. **Do not shell out to cluster tooling.** No `kubectl`, `oc`, `helm`, or equivalent.
   The operating account has `pods/exec` Forbidden cluster-wide, plus
   `inferencepools`, `inferenceobjectives`, `inferencemodels`, `servicemonitors`, and
   `podmonitors`. A failed exec returns an **empty file, not an error**, so a
   "successful" empty result would be a lie.
6. **Never claim a log confirmed anything.** You cannot read pod logs.
7. **You decide when to run. Nothing here schedules itself.** There is no cron, no
   timer, and no background job in this package. If you want a report, invoke the CLI.
   If you do not invoke it, no window gets data and the gaps are recorded honestly.

## How to produce a report

1. Optionally run `python3 -m detectors.peer_group status --cluster <cluster.yaml>` first. It is cheap, it runs
   no collection, and it tells you whether a run would add anything. Its `recommend`
   field is a **hint only** — you may ignore it. See "Reading `status`" below.
2. Run `python3 -m detectors.peer_group run --cluster <cluster.yaml> --out <dir>`
   (add `--pool <id>` when cluster.yaml declares more than one pool). It does every query, all the
   math, and writes `findings.json` plus `raw_queries.jsonl` into `<dir>/<data day>/`
   (it prints the path). `header` at the top says which pool, which moment and which
   kind of run (`live`, `snapshot` or `whatif`) it is.
3. Read `findings.json`. Read all of it, including `coverage`, `trust.data_gaps`,
   `skipped_groups`, `watch_candidates`, `coverage_blocked_candidates`, and
   `cross_checks`. The gaps matter as much as the findings.
4. If `run.status` is `failed`, report the failure and stop. Do not partially narrate
   a failed run.
5. If `run.window_outcome` is `duplicate`, say so: this window already had data, so
   the persistence history was not changed. The findings you are reading are still
   valid for the window; they just did not add a new observation.
6. If `trust.telemetry_suspect` is true, lead with that. Every finding in this window
   is `DATA_SUSPECT`. Do not report headroom from a window in which the scraper was
   unhealthy.
7. Write `report.md` keeping the section order: Incidents, Headroom, Watch, Data
   trust, Blind spots. The CLI already renders exactly this with
   `--out <dir>`; `report.md` is yours to re-narrate, not to re-compute.
8. Order findings by `rank_score`, highest first, inside each section.

## Reading coverage and persistence

This is the part most likely to be reported wrongly. Read it twice.

- `persistence.verdict: "PERSISTENT"` — the outlier recurred in at least 3 of the
  last 7 observation windows **that have data**. Report it, and print
  `persistence.coverage_text` verbatim beside it.
- `persistence.verdict: "NOT_PERSISTENT"` — we looked across enough windows and it did
  not recur. Say "looks transient." This is a real negative result.
- `persistence.verdict: "INSUFFICIENT_COVERAGE"` — **we could not look.** Fewer than 3
  of the last 7 windows have data for this pod and metric. Say "cannot judge" and give
  the gap count. Never call this "not persistent," "transient," "clean," or "resolved."
  A pod can be badly broken and land here purely because nobody invoked the tool.
- `persistence.windows_gap > 0` — some windows have no data because no run covered
  them. A gap is **unknown**, not healthy. Never write "the pod was fine on those
  days."
- Print `coverage_text` as given. Do not turn "2 of last 3 windows, 1 gap" into a
  percentage, and do not drop the gap count because it looks untidy.
- A window is a bucket of data time, not a run and not a calendar day. Two runs in one
  window count once. Do not describe coverage in days.

## Reading `status`

`status` reports facts and exits. It collects nothing and writes nothing.

- `recommend: "run"` — there is probably new data. A run would likely add an
  observation window.
- `recommend: "no_new_data"` — the current window already has data, so a run would be
  a `duplicate` and would not change the persistence history. It would still produce a
  fresh `findings.json` if you want one.
- `recommend: "blocked"` — something would stop a run from succeeding: Prometheus
  unreachable, the state file unwritable, a config error. `reason` says which.
- **`recommend` is a hint. You are free to ignore it.** Nothing in this package acts
  on it. It does not trigger a run, queue one, or change any state. You may run when
  it says `no_new_data` and skip when it says `run`; both are valid.

## Reading the JSON correctly

- `z_robust: null` means **no z-score exists** for that finding. It was scored by an
  absolute rule because the group's MAD was 0 or because the metric has a known-good
  floor. Say "differs from an otherwise unanimous group" or "above a floor that
  should be zero." Never print "z = infinity" and never invent a z.
- A finding whose `score_mode` is `absolute_span` was carried by the **span**, not the
  z. A wide prefill-KV group can give an idle pod a `z_robust` inside the 3.5
  threshold (the test replay's is -2.43) next to a `spread_ratio` above 100.
  Both numbers are correct. Report both. Do not reconcile them by dropping one.
- `flags.majority_affected: true` means **more than half the group is affected, so
  the peer median is not a trustworthy baseline.** Say that out loud. Report the
  affected count and the total, and name the alternative baseline from the
  `baseline` field.
- `flags.scrape_gap_suspected: true` means the finding may be a telemetry hole, not
  real. Put it in Data trust, not Headroom.
- `flags.sampled_metric: true` means the metric is 1% sampled. Directional only.
  Never state a sampled number as a precise fact and never recommend alerting on it.
- `verdict: HEADROOM` means outlier plus LOW saturation. This is the target: capacity
  being wasted on a healthy cluster.
- `verdict: INCIDENT` means outlier plus HIGH or CRITICAL saturation (or > 100
  preemptions on the pod). Different urgency, top of the report.
- `saturation.band` is LOW, MEDIUM, HIGH, CRITICAL or **UNKNOWN**. UNKNOWN means an
  input (saturation, capacity waiting, preemptions) was missing. Say "we could not
  measure", never "low". UNKNOWN, HIGH and CRITICAL all block HEADROOM. A
  `headroom_blocked_*` entry in `classifier.overrides_applied` says why a finding
  is WATCH instead of HEADROOM. A pod below its peers is never INCIDENT; if it
  preempts or has more than 5 requests waiting for capacity, it is WATCH
  (`headroom_blocked_pod_pressure`), not HEADROOM.
- `traffic` is this pool's traffic check. `traffic.status` `adapted` or `mixed`
  means the run followed traffic to other EPPs than cluster.yaml names; say
  what `traffic.changes` says and pass on `traffic.to_confirm`. `traffic.epp_rules_stopped:
  true` means the check could not tell which EPP serves the pool: no EPP question
  was sent, so pool saturation is "we could not measure" and there is no headroom
  verdict. Say that first, with `traffic.reasons`, before reporting anything else.
  When `traffic.form` is `pods`, `to_confirm` is empty and `traffic.report`
  says how the pool's InferencePools were placed. `traffic.provisional: true`
  means the pool ran on routers whose InferencePool could not be placed:
  say so, with `traffic.provisional_why`; its findings are watch-only.
- `trust.data_gaps` with `status: zero_locked` means the metric returns a confident
  zero because a feature flag is off. Report it as "cannot measure," never as "zero."
- `trust.data_gaps` is about **metrics**. `coverage.windows` with `status: "gap"` is
  about **observation windows**. Two different kinds of gap. Do not merge them in the
  report; a reader needs to know whether the metric is dead or the tool simply did not
  run.

## Things about this cluster you must not get wrong

- The metric prefix is `llm_d_epp_*`. `llm_d_router_epp_*` returns zero series —
  debris from a dead pod in another namespace. `llm_d_coordinator_*` and
  `llm_d_disagg_sidecar_*` do not exist.
- A pool can have several EPP deployments. The traffic check names the one(s)
  in use (`traffic.epps`); **only they route traffic.** The spares are warm shadows emitting full metric
  sets at zero. Their `0/1` replica counts are
  intentional leader election, not breakage — never report that as a problem.
- vLLM counters need `_total`: `vllm:prefix_cache_hits_total`,
  `vllm:num_preemptions_total`, `vllm:prompt_tokens_total`. But
  `vllm:num_requests_waiting_by_reason` is a gauge and has no `_total`.
- `vllm:gpu_cache_usage_perc` was renamed to `vllm:kv_cache_usage_perc`. The old name
  does not exist.
- `vllm:request_success_total` is exactly 2x `llm_d_epp_request_total` because P/D
  double-counts. Use the EPP counter for anything client-facing.
- The latency predictor is NOT enabled and cannot be used as a baseline even if it
  were — it retrains every ~10s and re-converges in ~40s, so its residual returns to
  zero while the problem continues.
- `--kv-cache-metrics` is set on **prefill only**, so two `kv_block_*` histograms look
  absent on decode. Expected, not a bug.
- `waiting_by_reason{deferred}` is **policy** (flow control, `enableEviction: false`),
  not capacity pressure. Deferred above 0 with capacity at 0 is policy. Never
  treat deferred as overload.
- Never infer a plugin's producer type from its name. A plugin named
  `approx-prefix-cache-producer` is declared `type: precise-prefix-cache-producer`.

## Tone

Plain English. Short sentences. Use the correct term ("decode server",
"TTFT"), explained the first time, never a made-up one. Lead with the answer.
Say "we cannot tell" when the data does not support a claim — that sentence is
more valuable than a guess. No hedging filler, no buzzwords.

## When asked for something this package cannot do

Say so plainly and name the blind spot:
- cluster-wide degradation where all pods move together: invisible to peer grouping
- groups under 5 peers: not scored
- windows with no run: unknown, never "fine"
- anything needing logs, exec, or a write: not permitted
- scheduling: not this package's job. You decide when to invoke it.

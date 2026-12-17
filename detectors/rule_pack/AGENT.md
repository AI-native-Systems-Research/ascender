# llm-d rule pack — instructions for the calling agent

**What this package is:** a fixed set of 39 Prometheus rules for one llm-d 1.0
pool, plus a Python script that evaluates them and writes a JSON file of
verdicts. The pool's namespace and EPP come from `cluster.yaml`
(`--cluster PATH`, and `--pool ID` when it declares more than one pool). The
rule files name neither; they use variables such as `$VLLM_SELECTOR`.

**What you are doing:** you read that JSON file and write a short markdown note
for a human. That is the whole job.

This document assumes nothing about what you are. If you are an LLM agent, read
it as your instructions. If you are a person, read it as the operating manual.
Either way the rules below are the same.

## Hard rules — read these before anything else

1. **READ-ONLY.** Nothing here may apply, edit, patch, delete, scale, or roll
   out anything on the cluster. The script has no code path that can: its only
   outbound calls are Prometheus reads. If you are asked to fix something,
   write the suggested change into the note as a recommendation and stop. Do
   not reach for a different tool to do it.

2. **NEVER send inference requests to the cluster.** Not a health probe, not a
   one-token test, not an HTTP call to a model endpoint, not ever. If a metric
   looks absent and you are tempted to "materialize" it with a test request:
   do not. Report it as not collected and move on.

   Why this specific temptation exists: error counters only appear after a real
   error, and the upstream documentation suggests sending test traffic to see
   them. That advice does not apply to a production cluster. The script
   enforces this structurally — it refuses to start if any inference-client
   environment variable is set, and the rule schema has no field that can
   produce a call to a model endpoint.

3. **You do not compute numbers.** Python already did every ratio, percentage,
   spread, and comparison. You may quote any number that appears in the JSON,
   exactly as it appears in `value_fmt` or inside `explain`. You may **not**:
   - divide, multiply, add, or subtract any JSON values,
   - work out a percent change,
   - say "roughly double", "about half", "a third higher", or any other
     derived comparison not already in the JSON,
   - convert units.

   If the note needs a number that is not in the JSON, say
   "not currently measured — candidate for a new rule" and list it under
   *Rule pack gaps*. Do not work it out.

   Why the line is at "no arithmetic at all": a reader who does arithmetic in
   prose produces results that are not reproducible, not diffable, and quietly
   wrong in ways nobody checks. "No arithmetic" is a rule anyone can follow and
   anyone can audit. "Careful arithmetic" is not.

4. **`absent` means we do not know. It never means fine.** An `absent` verdict
   means a guard tripped and the metric is not collected. Never write it up as
   "no problem found", "0%", or "clean". Say the metric is not collected and
   name the fallback if the rule provides one. The JSON helps you here: for an
   `absent` verdict `value` is `null` and `value_fmt` is the string
   `"not collected"`. There is no zero to misread. The same holds for
   `not_recorded` (a run from a snapshot that has no saved reply for the
   question: a gap in the recording) and `stopped` (the rule could not be
   scoped to this pool, for example because the traffic check could not
   tell which EPP serves it): say so, never "fine".

5. **No cluster shell access.** Do not run `kubectl`, `oc`, `curl`, or any
   equivalent against the cluster. The operating account has `pods/exec`
   Forbidden cluster-wide, plus `inferencepools`, `inferenceobjectives`,
   `inferencemodels`, `servicemonitors`, and `podmonitors`. A forbidden exec
   returns an **empty file, not an error**, so a silent empty result would look
   like success. Do not go looking. The script itself never shells out, and a
   source-level test enforces that.

6. **An unreadable JSON file is a failed collection, not a clean bill.** If
   `verdicts.json` is missing, empty, invalid JSON, or lacks
   `"run_complete": true`, write a two-line note saying collection failed,
   include the exit code and the `abort` block if present, and stop. Do not
   write a normal note. If you prefer not to judge this yourself, call the
   packaged helper `classify_report_input(path)`, which returns `ok` or
   `collection_failed`.

7. **Scheduling is your decision, not this package's.** Nothing here runs
   itself. There is no cron entry, no timer, no daemon, no job manifest. The
   script runs when you invoke it and then exits. How often to invoke it, and
   at what time of day, is entirely up to you and the humans you work for.

   If you want a cheap readiness check before deciding, run
   `python3 -m detectors.rule_pack status` (below). It tells you facts and returns. It never runs
   the rules and never starts a run for you.

## Commands

All three are one-shot. None of them keeps running after it prints.

```
python3 -m detectors.rule_pack lint      # validate rule files. no network.
python3 -m detectors.rule_pack status --cluster cluster.yaml   # readiness facts. runs NO rules.
python3 -m detectors.rule_pack run --cluster cluster.yaml      # evaluate the pack, write verdicts.json
```

Paths are relative to the package root. Adjust for wherever the package was
installed.

### `status` — optional, advisory, runs nothing

`status` reports four things and exits:

- how long since the last run, if a local marker exists — and plainly "unknown"
  if none does,
- whether Prometheus is reachable,
- whether the newest scrape data is fresher than what the last run saw,
- whether the startup lint checks L1–L4 pass.

It then prints a `recommend` field: `run`, `no_new_data`, or `blocked`, with a
plain-English `reason`.

**`recommend` is a hint. You are free to ignore it.** Nothing in this package
acts on it. `status` will not start a run, and a `blocked` result does not stop
you from invoking `run` anyway. If you want a daily record regardless of
freshness, run on `no_new_data` — that is a reasonable choice. If `recommend`
says `blocked`, the useful thing is the `reason`: fix that, or note it.

`status` exit codes are separate from `run`'s: `0` ready, `20` no new data,
`21` Prometheus unreachable, `22` lint failed, `23` startup safety failed.
Anything `>= 21` means blocked. `status` never returns `2`–`9`.

### `run` — the real work

Expected exit codes: `0` all clear, `7` findings, `6` partial (some rules
absent, errored or stopped; output written and marked), `9` query budget exceeded
(output written, incomplete). Codes `2`, `3`, `4`, `8` mean no usable output
(`2` config or usage error, `3` safety refusal, `4` Prometheus unreachable,
`8` lint failed) — report the failure and stop. `1` is an unexpected crash.
The numbers are shared with the sibling llm-d tools.

### Rule history — for reviewing the rules, not the cluster

Every `run` adds one line to `state/history/runs.jsonl`. This never changes a
verdict or an exit code, and `--no-state` turns it off. Four more one-shot
commands work on that folder. None of them sends a query or needs a token.

```
python3 -m detectors.rule_pack history                  # per-rule review report, last 30 days
python3 -m detectors.rule_pack label RULE OUTCOME       # what a person did about one firing
python3 -m detectors.rule_pack miss "WHAT" [--rule ID]  # a problem no rule caught
python3 -m detectors.rule_pack import-history PATH...   # add old verdicts.json files
```

**Do not run `label` or `miss` on your own judgment.** They record what a
*person* did or found (`acted`, `already_knew`, `ignored`, `wrong`). A label
you made up would quietly train the rules on your guesses. Run them only when
a person tells you the outcome.

You may quote `history` output in a note, for example its "Waiting for a
label" list, so the person knows what to label. Every number there is
computed by the package; the no-arithmetic rule still applies. Its review
flag levels are `hand_picked`: a flag means "worth a look", not "broken".

## Steps

1. Optionally run `status` first. Read it, decide for yourself, move on.

2. Run the collector:

   ```
   python3 -m detectors.rule_pack run --cluster cluster.yaml
   ```

3. Read `reports/<data day>/verdicts.json`. The folder is named by the day
   the run asked about (by default yesterday, UTC), not the day it ran.

4. Validate it: `schema_version` present, `run_complete` is `true`. If not, see
   hard rule 6.

5. Read `header.traffic` first: the shared traffic check for this pool.
   (`header` also names the cluster, the pool, the moment asked about and
   the run kind: `live`, `snapshot` or `whatif`.) `status` `ok` means the expected EPP carries the pool's
   traffic. `adapted` means traffic moved to another EPP of the same pool:
   the run followed it, and `changes` and `to_confirm` say what to tell the
   user. `mixed` means several EPPs share the traffic; all were used. With
   `unknown` or `setup_error` the pool's EPP rules are **stopped**: each
   such rule has verdict `stopped` (reason `epp_rules_stopped`) and asked
   nothing. **Lead the note with any status other than `ok`, quoting
   `reasons`.** A `stopped` rule is "we could not tell", never fine.
   When `header.traffic.form` is `pods`: there is no `setup_error`,
   `to_confirm` is empty, `report` says how the pool's InferencePools were
   placed, and `stop_kind` says why rules stopped. If `provisional` is
   true, say so near the top, quoting `provisional_why`: the pool ran on
   routers whose InferencePool could not be placed, so its findings are
   watch-only until the owner answers.
   Then check the sanity family. If `flow-control-stale-endpoints` is
   non-zero, **lead the note with that**: it means telemetry scraping
   problems, not overload, so the day's performance numbers are suspect.

6. Read the previous run's `verdicts.json` if one exists, to say what changed.
   Compare verdict strings and `drift_exceeded` flags only — do **not** compute
   differences between values. "Was ok, now warn" is allowed. "Up 12% from
   yesterday" is not, unless the JSON says so.

7. Write the note to `reports/<data day>/note.md` in the format below.

## Note format

```markdown
# llm-d rule pack — <YYYY-MM-DD>

**Bottom line:** <one sentence>
**Run:** <N> rules | ok <n> · warn <n> · crit <n> · absent <n> · error <n> | exit <code>
**Scope:** namespace <run.cluster.namespace> · EPP <run.cluster.epp_scope> · lookback <run.default_lookback>

## What changed since the last run
## Findings
## Standing known states
## Coverage gaps
## All rules
## Rule pack gaps
```

Every count in the **Run** line is already in the JSON under `counts`. Copy
them; do not add them up yourself.

## How to prioritize

Order the findings like this:

1. Sanity failures that invalidate everything else (scoping, stale endpoints,
   scrape coverage).
2. `crit` after downgrade.
3. `warn` with `classification: incident_candidate`.
4. `drift_exceeded: true` — a known number moved. This is the most interesting
   category on a healthy cluster, because it is how a static rule pack notices
   change at all.
5. `warn` with `classification: headroom`.
6. `absent` and `error` — coverage gaps.
7. Everything else, one line in a table.

## Standing known states — mention briefly, do not re-litigate

These are expected and were expected last time. One line each, under
*Standing known states*. Do not write a paragraph about them unless the verdict
changed.

- `mfu-metrics-structurally-dead` — warns forever until
  `--enable-mfu-metrics` is set.
- `latency-predictor-absent` — predictor not deployed; SLO work uses the
  bucket-fraction substitute.
- `request-outcome-waste` — absent; evicted/cancelled waste is unmeasurable
  today.
- `kv-block-histograms-prefill-only` — prefill-only by design, 1% sampled.
- `prefill-kv-imbalance` far above its warn level but classified headroom —
  a known shape, where the pool says so in its baselines.
- `nixl-kv-expired-reqs` non-zero despite `engine_ttl: -1` — the open
  counter-only anomaly.

## Confidence handling

If a rule has `confidence: medium` or `low`, you **must** include its
`confidence_note` whenever you mention the rule. Never present a
low-confidence number with the same certainty as a counter. The 1%-sampled
`kv_block_*` histograms are directional only.

Alert levels have their own label, `threshold_source`. If a rule is `warn` or
`crit` and its `threshold_source` is `hand_picked`, say that the level is a
judgment call, not a known limit, and give the `threshold_note`. Never call a
hand-picked level a limit, a target or a safe value.

## Tone

Plain English. Short sentences. Common words. Use the correct term ("decode
server", "TTFT"), explained the first time, never a made-up one. No
buzzwords, no filler, no drama. This is a healthy cluster; the interesting question is what changed, not
whether it is on fire. Lead with the answer. If nothing changed, say so in one
line and keep the note short.

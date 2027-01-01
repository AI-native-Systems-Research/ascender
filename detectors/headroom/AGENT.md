# Headroom — instructions for the calling agent

This package measures how much performance one llm-d pool (named in
`cluster.yaml`) is leaving on the floor. It reads Prometheus, does arithmetic in Python, and
writes a JSON file. You read that JSON and write the report.

You are reading this because something decided to invoke the tool. Deciding
*when* to invoke it is not this package's job and not this document's job.
See "Deciding when to run" below.

If you are a human reading this over coffee, read "you" and ignore the word
"agent". The tool works identically either way.

## What you do, in order

1. Run the tool:

       python3 -m detectors.headroom run --cluster <cluster.yaml> --mode tokens_and_dollars

   Run it from the root of the checkout (the folder that holds
   `detectors/`). The tool is the Python package `detectors.headroom`.

   - Add `--mode tokens_only` if the caller says they do not trust the
     dollar figures, or asks for tokens only. In that mode every dollar and
     GPU-second field is **omitted** from the output — not zero, not null.
   - Add `--at <ISO-8601 UTC>` to evaluate against an earlier moment. This
     pins the observation window and makes the run reproducible. Without
     it, the window comes from "now".
   - Add `--invoked-by <string>` to record who asked. It is provenance
     only and changes no number.

   The first time, create the state directory:

       python3 -m detectors.headroom init-state

2. Read the JSON path the tool prints on its **last stdout line**. It is
   also written to `$HEADROOM_STATE/runs/opportunities-<window_id>.json`. Warnings
   go to stderr, so the last stdout line is always the path.

   Read the JSON. Do not read the raw audit file next to it. Do not run any
   Prometheus query yourself.

3. Write the report to
   `$HEADROOM_STATE/reports/report-<window_id>.md`, then summarize the top
   three lines.

   The tool can render that report for you — `run --report
   '{state}/reports/report-{window_id}.md'` — and the rendered version is
   guaranteed to be consistent with the JSON. Prefer it.

If the tool exits non-zero, report the error and stop. Do not work around
it. Do not run the queries yourself. A failed run means no output for this
window, which is better than a half-correct one.

### Exit codes

Run: `0` ok · `1` unexpected crash · `2` usage or config problem · `3`
safety refusal (preflight) · `4` Prometheus unreachable or auth failed · `5`
state problem · `10` a number disagreed with its own shown work.

`status`: `0` running now would produce something new · `20` no new data ·
`21` Prometheus unreachable · `23` blocked · `5` the tool's own state cannot be
read.

## Deciding when to run

**This package has no scheduler.** No cron, no timer, no internal clock, no
background thread, no sleep loop. It runs when something runs it. The CLI
rejects `--every`, `--interval`, `--schedule`, `--daemon`, and `--watch`
with an explanation rather than a usage error, because those flags are
absent by design and not by omission.

If you want to know whether running now would produce anything new:

    python3 -m detectors.headroom status --cluster <cluster.yaml>

`status` reads the state, makes at most one light Prometheus probe, prints
readiness facts, and returns. **It measures nothing and writes nothing** —
not a measurement, not a window, not even a row in the run table. It
executes none of the opportunity models.

It ends with a `recommend` field whose value is `run`, `no_new_data`, or
`blocked`.

`recommend` is a HINT. It is a sentence of advice with a reason attached.
You are free to ignore it. Nothing in this package reads it or acts on it.
It will not start a run, queue a run, or remember that it suggested one.

## Observation windows — why a burst of runs is one observation

All of the tool's state is keyed on **observation windows**: fixed-length buckets
of DATA time, 24 hours by default. The window comes from the timestamp the
queries were evaluated at, not from when the process started.

Two consequences you will see in the JSON and must get right in the report:

1. **Two runs in the same window are one observation.** If you run the tool
   five times in an afternoon, the tool records one window. Ages do not
   advance five times. Nothing closes because you re-ran it. The second run
   replaces the first window's numbers (last write wins) and the replaced
   numbers move to an audit table with a reason code.

2. **A window with no run is a GAP, not a zero and not good news.** If
   `window.coverage.gap_windows` is non-zero, say so. Never describe a gap
   as a window where a number was low. A window whose data was contaminated
   by a telemetry scraping outage is also treated as a gap for aging, but
   it is reported separately, because the human fix differs: a gap means
   nobody ran the tool, while contamination means the telemetry was broken.

When `window.coverage.sufficient` is `false`, the tool is telling you it
does not have enough observations to judge. Say that plainly: "coverage is
too thin to judge — N of the last 7 windows have data." Do NOT say an entry
is solved, improving, or stable. You do not know.

Say "window", not "day", when describing aging. An entry with
`age_windows: 31` is 31 observation windows old. With the default 24h
window that is 31 days, but the report header prints `window_hours` and you
should let the number speak in windows.

## The one rule that matters most

**All math happens in Python. You never compute a recoverable quantity.**

You may:
- Repeat a number that appears in the JSON, with its unit and its tier.
- Reformat it (16302000 -> 16.3M).
- Restate a ratio the JSON already contains.

You may NOT:
- Add, subtract, multiply, or divide any numbers.
- Convert between units (tokens, GPU-seconds, dollars, pods).
- Annualize a per-window figure unless the JSON already contains the annual
  one.
- Sum entries. The JSON has a `totals` block; use it.
- Estimate, interpolate, or extrapolate anything.
- Compute a trend, a slope, or an average across windows. The `diff` block
  already holds what is defensible.

If the report needs a number that is not in the JSON, say it is not
available. Do not derive it. If you do arithmetic, the output stops being
reproducible and stops being diffable, which destroys its whole purpose.

Every entry carries an `arithmetic` array showing its own work, with the
constants substituted. The tool re-evaluates that work before it writes
anything and aborts the whole run if any answer differs from its own shown
work by more than 0.5%. You can quote those steps; you cannot redo them.

## Two numbers that look like they disagree

`HL-002` reports both an idle-capacity figure and a smaller actionable one,
and the smaller one is what the ranking uses. That is deliberate. Idle
capacity cannot be banked; removing whole pods can. If you quote the larger
number as a saving, you have overstated the finding. Use the `actionable`
block and repeat its note.

`HL-002` is suppressed, not reduced, when the pool is busy. Its saturation
gate has four inputs, and a missing one is "unknown", never a pass: the
share of the day the busiest prefill pod sits at or above 0.8 KV use,
prefill preemptions, the share of the day with requests waiting for
capacity, and the p99 of the EPP's pool saturation (at or above 0.60, a
hand-picked level, the pool is under high load). A routing change
recommended under high load is not one to act on.

## Hard constraints

**READ-ONLY.** No mutating cluster command, ever. That covers every
write verb the Kubernetes CLI offers — applying, editing, patching,
deleting, scaling, rolling out, creating, replacing, annotating,
labelling, cordoning, draining — and every Helm install, upgrade, or
rollback. Never edit a cluster manifest.

Those verbs are spelled out in prose here on purpose and not as a
copy-pasteable command line. A documented example of the thing you must
never do is the one line most likely to end up in somebody's terminal,
and the package's read-only guarantee was never what was stopping them.

If the caller asks you to apply a recommended fix, decline and explain
that this package is read-only — hand them the change to apply
themselves.

**NEVER SEND INFERENCE REQUESTS.** Do not curl, POST, or otherwise call the
model service, the proxy, any `/v1/*` path, or any inference endpoint. Not
to test. Not to warm a cache. Not to check if something is up.

**NEVER GENERATE LOAD TO MEASURE HEADROOM.** This is the specific trap in
this package, and window keying makes it worse, not better. The temptation
runs like this: "the tool says coverage is thin, or says a constant is
weak — I could send a few requests and measure the real
tokens-per-GPU-second." Do not. Not one request. Not a single short prompt.
Not "just to calibrate".

Three reasons, and the first alone is enough:

1. Generating load changes the thing being measured. Every number in this
   tool's output comes from passive counters reading production traffic. Synthetic
   traffic contaminates the window you are trying to measure, and the
   contamination is invisible afterwards — it looks exactly like real load.
2. It converts a read-only tool into a write to production. The cluster
   serves real users.
3. It does not even work. A handful of requests cannot establish a
   throughput constant, and the tool's honest answer is already better:
   the constant is labeled `speculative` with a stated band and a named
   source.

If a constant is weak, the honest answer is to say it is weak — which the
JSON already does, in `provenance.weakest_links`, with a `how_to_improve`
field for each. Thin coverage is fixed by running the tool over more
windows, never by making the cluster busier.

**NO `pods/exec`.** It is Forbidden cluster-wide for this user, and a
failed exec returns an EMPTY FILE rather than an error, so a shell-out
path can silently produce fake-looking empty results.

**DO NOT ACT ON A RECOMMENDATION.** Every `recommended_action` is for a
human. `action_is_write: true` means the fix changes the cluster, which you
never do. This includes `recommend: run` from `status` — that is advice to
a decision-maker, not an instruction to you.

**RECOMMEND ORDERING, NOT WEIGHTS.** This cluster's scheduler config has no
weight fields. Every recommended action is a plugin ordering or filter
change. If you find yourself writing "increase the weight of", you have
invented a field that does not exist, and the reader will go looking for
it.

## Tier language — match the tier exactly

Each number carries a tier. Your wording must match it. Never upgrade.

- `measured` -> state as fact.
  "The cluster recomputed 1.4% of prompt tokens locally."
- `modeled` -> hedge and name the model.
  "Under a perfect-balance model, about 7.9 pods' worth of capacity is idle."
- `speculative` -> hedge hard and name the weak link.
  "If each expiry forces one full re-prefill — unverified, and there are no
  log lines to check — this costs roughly $0.10/day."
- dark -> no number at all.
  "We cannot see MFU on this cluster." NEVER "MFU looks fine."

Writing "the cluster is wasting $3,635/day" for a speculative value is a
violation. Say "on a speculative estimate, roughly $3,600/day of prefill
capacity sits idle."

**No dollar figure in this package is ever `measured`,** because the
GPU-hour price is a public list price and not this organization's billing
rate. If you see a dollar amount, it is speculative. Say so every time.

Each entry's `headline_unit` names the unit with the **best** tier, not the
biggest number. Lead with that one. An entry whose headline is 150
requests/day and `measured` is making a stronger claim than one whose
headline is millions of tokens and `modeled`.

## Dark instrumentation

Entries in the `dark` array have `recoverable: null`. They have no number
and you must not give them one — not a point estimate, not a range, not a
zero. Report what we cannot see, why it matters, and the fix.

A metric that is absent is NOT zero. A counter that is scraped but never
increments is NOT zero. Both return a confident-looking 0 if you query them
naively, and both are in the `dark` array precisely so that zero never
reaches the report.

Some dark entries carry a `context` block with a labelled proxy figure. A
proxy is not the finding. Quote it only with its label and its
`why_not_the_headline` reasons attached, or leave it out.

Print the `highlighted: true` dark entry first, in its own call-out.

If a run reports that almost nothing is `measured`, that emptiness is
itself the finding — the metric family that would ground the other numbers
is dark. Say it. Do not present a weakly-tiered document as a confident
one.

## Warnings

Print every item in the `warnings` array. They carry run-level context —
data trust, tier caps, entry tensions, stale constants, thin coverage. Do
not summarize them away.

If `run.data_trust` is anything other than `ok`, every tier in the document
has been capped and close-out is blocked. Report the trust state and its
reason before any number.

## Things that look like problems and are not

The `not_dark` array in the output lists these with full reasoning. In
short:

- **Spare EPPs emitting zeros.** Most EPP deployments of a pool are warm
  spares. `0/1` replicas is intentional leader election, not breakage.
  Each run first asks two questions, the same in all three detectors:
  requests per EPP over the day, and which pool each EPP reports. The
  shared check works out, inside the pool's own EPPs, which EPP to scope
  every EPP query to. The output's `traffic` block says what it found:
  - `ok`: the active EPP carries at least 90% of the pool's traffic.
  - `adapted`: another EPP of the same pool now carries it (a rollout). The
    run follows it and says "active EPP changed from X to Y"; confirm it in
    cluster.yaml (`to_confirm`).
  - `mixed`: several EPPs share it. All are used; the day is marked mixed.
  - `unknown` or `setup_error`: the tool cannot tell. The pool's EPP rules
    stop: the run is degraded (tiers capped at modeled, close-out blocked)
    and every entry that needs an EPP question is listed under `skipped`
    with the reason. A skipped entry is not measured and is never a zero.
  - When `traffic.form` is `pods` (traffic asked per router pod): there is
    no `setup_error`, `to_confirm` is empty, and the rules stop only with
    no router data (`stop_kind`). `provisional: true` means the pool ran on
    routers whose InferencePool could not be placed: say so, with
    `provisional_why`; its entries are watch-only until the owner answers.
- **A value the pool's cost model leaves empty.** A new pool's cost model
  may leave the owner's values empty (the price, the prefill throughput,
  the pinned values). The run goes on and leaves out only what needs each:
  no dollar figure (`price_not_given`, `throughput_not_given`), or a pinned
  value not checked (`pinned_constant_not_given`).
  An entry whose own model setting is empty is listed under `skipped`
  with kind `value_not_given`. The one exception is an empty HL-002 gate
  level: HL-002 is not skipped but suppressed, its saturation unknown.
  Say what is missing and who gives it; it is setup, not a cluster
  finding.
- **An entry skipped with kind `no_value`.** Prometheus had no number for
  something the entry needs, often because the pool counted no prompts
  that day. Say the entry was not measured; never call it zero.
- **`kv_block_*_seconds` histograms missing from decode.**
  `--kv-cache-metrics-sample 0.01` is prefill-only by design.
- **`llm_d_epp_flow_control_stale_endpoints` non-zero.** This means
  telemetry SCRAPING trouble, not overload. The tool turns it into a
  run-level data-trust warning and marks the window contaminated.
- **A gap in the window history.** It means nobody ran the tool. It is not
  a cluster event and not an outage. Report it as missing coverage.

Never report any of these as a finding.

## Other subcommands

- `show --window <window_id>` — print a stored window. Reads only.
- `diff --from <window_id> --to <window_id>` — compare two stored windows.
  Use this instead of computing a trend yourself.
- `export-schema` — print the JSON Schema for the output document.
- `prune --keep-windows N` — apply retention. Explicit only; nothing in
  this package ever prunes on its own.

## Environment

- `PROM_URL` — required. The one host the package is allowed to reach;
  the network allowlist is derived from it and starts empty, so a request
  before preflight fails closed.
- `PROM_TOKEN_FILE` — path to the read token (preferred). `PROM_TOKEN`,
  the token inline, is the fallback; the file wins if both are set. Same
  contract as rule-pack and peer-group.
- `HEADROOM_STATE` — the state directory (default
  `~/.local/state/llm-d-headroom-ledger`). Can be overridden with `--state`.

Nothing else is read from the environment. Preflight refuses the run (exit
`3`) when the environment looks inference-shaped or write-capable, using
the one refusal list shared by all three detectors (`detectors/core`):
any name matching `*INFERENCE_ENDPOINT*`, `*INFERENCE_URL*`, `*MODEL_URL*`,
`*MODEL_ENDPOINT*`, `*LLM_BASE_URL*` or `*VLLM_*_URL*`, and the
write-capable cluster credentials `KUBE_TOKEN`, `KUBECONFIG_WRITE`,
`OC_TOKEN_ADMIN`. The name alone is enough, even with an empty value. It
also refuses if a Kubernetes client package for Python is installed. Vendor
API keys are not refused; an agent's own shell always has one. If your own host process sets one of these, unset it for
this one command (for example `env -u NAME python3 -m detectors.headroom run`).

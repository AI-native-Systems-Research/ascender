# Method plan (steps 0–2)

Read this at preflight, intake and planning. The plan is a **provisional
method outline**, the gate between a question and any spend: nothing that
costs money or touches an external system runs until the owner approves
`plan.md`. Approving it grants no launch. Every launch still gets its own go,
and Nous and Spotlights static launches each get their own approval card
from the runtime, `python -m ascender.investigation.runtime`
(`runtime-protocol.md`).

## Step 0: preflight

```bash
python -m ascender.investigation.doctor --json        # --offline to skip `git ls-remote`
```

Run every tool with `python -m` (SKILL.md, "Where things live"). doctor is read-only and stdlib-only.
It exits 0 unless the session isn't in a git repo. Use these fields:

- `methods.<name>.available` / `.reason`: the only methods the plan may pick,
  and the reasons to quote for the rest.
- `engines.<name>`: found, version/sha, pin (from `references/upstreams/lock.json`,
  the only place upstream versions live — a pin key left in SKILL.md is ignored),
  latest upstream release, and `warnings` (installed differs from the pin or the
  latest release, or the engine sits on an unpushed branch). Tell the owner about
  every warning. A study never pins or cites an unpushed engine commit.
- `repo`: toplevel, remotes, which one is upstream, and the push remote.
  `push_is_upstream: true` means `new_study.py --commit-guard` will refuse.
- `runtime`: the governed-launch runtime's version, the DB schema version it
  reads, and the process start-time method. If `runtime.available` is false,
  `nous-blis` and `spotlights-static` are unavailable too, with the reason.
- `unconfigured`: what the machine config is missing (BLIS apparatus root,
  engine checkouts). Engines fall back to PATH when they aren't configured.

Machine config (`~/.config/investigation/config.yaml`, or
`$INVESTIGATION_CONFIG_HOME/config.yaml`):

```yaml
# runs_dir: only read to find an old study's runs; new output always goes
# to <workspace>/runs (the Ascender workspace)
blis_apparatus_root: /path/to/blis-apparatus
engines:
  nous: /path/to/agentic-strategy-evolution
  spotlights-engine: /path/to/spotlights
  signal-pipeline: /path/to/spotlights     # ships inside spotlights; defaults to spotlights-engine's path
  sim2real: /path/to/sim2real
repos:                                     # for validate_answer.py --check-citations
  vllm: /path/to/vllm
```

Never write this file without the owner; it's theirs.

## Step 1: intake

```bash
python -m ascender.investigation.new_study --slug <slug> --question "<question>" [--tracking fork|untracked]
```

It creates `investigations/<slug>/question.md`, `plan.md` and `hand-score.md`,
with the remote URL, branch, HEAD sha and engine versions pinned in
`question.md`. On the first study in a repo it needs a tracking mode. Ask the
owner, then pass `--tracking`:

- **fork** (default): writes `investigations/config.yaml`, committed on the
  owner's fork only.
- **untracked**: writes `~/.config/investigation/repos/<repo-name>.yaml` and adds
  `investigations/` to `.git/info/exclude`. Studies stay on disk only.

**A study outside the checkout.** When the caller keeps studies somewhere
else (for example an Ascender finding's folder, with the checkout removed later), pass both
`--location DIR` and `--target CHECKOUT`. The study goes to `DIR/<slug>/` with
a `study.json` naming the repo, the checkout, the study's name and its runs
dir; every script reads that file. No tracking mode is asked (the study is
not in the repo). A name can be used once across all checkouts of a repo.
Running the same command again does nothing. The skill never creates or
removes the checkout; `python -m ascender.checkouts --checkout <path>` says
whether it is safe to remove.

Then fill in `question.md`:

- the question in your words, and where it came from (link it);
- **kind**: qualitative ("where / why / how does X work") or quantitative
  ("how much / does X beat Y"). Code citations are allowed as claims for
  qualitative questions only;
- the falsifiable form ("this is wrong if…"), with metric, threshold and
  comparator fixed before anything runs;
- the baseline, usually the shipped default ("B-ship"), named before any run;
- the known limits that must appear in the eventual answer.

Before drafting, check prior learnings: grep earlier `investigations/*/` in
this repo, and the `principles.json` files under the runs dir
(`<workspace>/runs/<repo-name>/*/*/principles.json`). There is no Nous v2
principle-search tool; grep is the tool. If a prior study already answers the
question, that's a pushback (below).

## Step 2: the plan

Fill `plan.md` (scaffolded from `assets/plan.md.tmpl`):

| Section | What goes in it |
|---|---|
| In plain words | Four lines for the owner, in everyday words: what we want to find out, what it affects (in the cluster, or for whom), what it costs, and what Ascender suggests. No method names, raw metric names, IDs or hashes. Use the correct term for each thing ("decode server", "TTFT"), explained the first time, never a made-up one. The go card shows these lines first. Rules and examples: the `ascender-tick` skill's `plain-words.md` |
| Methods chosen | Any of `code-reading`, `telemetry-snapshot`, `spotlights-static`, `spotlights-telemetry`, `nous-blis`, `sim2real-prep`, `sim2real-handoff`, and only ones doctor reports available |
| Why each, why not the others | One line per method, including the rejected and unavailable ones (quote doctor's reason) |
| Likely order | e.g. telemetry → spotlights-static on the module the metrics point at → nous-blis tests a fix. Provisional: each step after the first is decided in the step log |
| Telemetry window | Cluster name, absolute RFC 3339 start/end, step, and why (see `telemetry.md`) |
| Cost and time | Rough $, wall-clock and runs-dir disk per method. Money and time figures are estimates; no engine caps them |
| Launch gates | Which launches go through the runtime (nous-blis, spotlights-static) and which are legacy gates, not runtime-enforced (telemetry-snapshot) |
| Claim kinds | Measured only, or measured + code citations |
| Pushback | If any (below) |

Show it to the owner and wait. Approval of the plan is not a go for any launch.

### Step log (after every result)

The plan ends with a `## Step log`. Everything above it is the plan's scope:
what its go covers. Once the plan is approved, the scope is fixed (for an
Ascender finding, a copy is kept in `plan.approved.md`, and the case ledger
block is fixed too). A step that needs a method the plan did not name is a
new round, with a new plan and its own go. Only the step log grows. After
each method's result, add an entry:

- **Interpretation** of the result, and its outcome classification.
- **Remaining uncertainty.**
- **Next step or stopping reason.** Stop when the answer is good enough or
  nothing affordable would change it; stopping needs no launch. Ask the owner
  when the question itself is unclear. Otherwise propose **one** next step.
- **Leads**, when what is still open is the cause (the study saw what
  happened, not why). Not having a cheap next step is not "nothing
  affordable would change it": first do every free read that bears on it
  (saved data, the code checked out) and log each one. For an Ascender
  finding, the places to look are the finding's leads list
  (`ascender case leads ID --file F`; `leads.md`, section 4): say here how
  it changed.
- **Expected information gain** of that step: what it could change in the
  answer.
- **Limits** that apply (iterations, advisory cost and time).

A proposed next step is a new request whose `next_step` block is copied from
this entry (`interpretation_of_prior`, `remaining_uncertainty`,
`expected_information_gain`, `rationale`), with its own card and its own go.
The runtime checks the block is there; whether the step is worth it is for
you and the owner. A result never starts the next method by itself.

### Method menu

| Method | Good for | Rough cost | Output |
|---|---|---|---|
| `code-reading` | "Where is X / what's the default" | ~free, minutes | code citations, `grounding.md` |
| `telemetry-snapshot` | "What does cluster X actually do" | ~free, minutes | frozen metrics files under `telemetry/<id>/` |
| `spotlights-static` (one or more modules + an objective; runtime-governed) | Mechanism/policy questions in real code; "what would improve X" | ~$3–5, ~1 h per module | candidates + proposals with file:line |
| `spotlights-telemetry` (unavailable: no launch path, A17) | Hot spots that only show up under load | ~$2, ~10 min | candidates tied to observed anomalies |
| `nous-blis` (runtime-governed) | Controlled "does X beat Y" over knobs BLIS represents | hours, tens of GB of runs | measured claims |
| `sim2real-prep` | After a Nous win you might want to validate for real | minutes | transfer bundle (never deployed) |
| `sim2real-handoff` | A config-only finding worth a real test run, with no simulator win (A15) | minutes to write; the test run's cost is stated in `sim2real/rung3-case.json` | rung 3 hand-off files (never deployed) |

Notes:

- **code-reading** is always the floor. Grounding (where the lever lives in the
  real code, plus its shipped default) goes in `grounding.md` for every study,
  even when another method does the measuring.
- **spotlights-static vs code-reading.** Use Spotlights when the question is
  about a mechanism or policy in the real code and a structured search over a
  module is worth ~$3–5. Reuse an existing module output when one covers the
  question. Skip it for a numeric sweep over a documented knob; then grounding
  is a code search plus the shipped default, and `grounding.md` records why
  Spotlights was skipped.
- **spotlights-telemetry is unavailable.** The skill has no launch path for
  it (owner decision A17: its unchecked chat-go path was removed until the
  runtime governs it). Even with one, it can't read metrics-only captures:
  signal-pipeline's stage 01 only takes raw OTel when `traces.jsonl` exists, and
  otherwise needs a pre-cooked `01_signals.json`. Anomaly detection is
  spotlights' job, so this skill doesn't write `01_signals.json` and doesn't
  fake a `traces.jsonl`. It is usable only with an `import` capture that already
  holds one of those. With metrics only, plan static Spotlights on the module the
  metrics point at instead.
- **nous-blis** needs Nous v2, a configured BLIS apparatus, and a question BLIS
  can represent (next section). Details: `nous-blis.md`.
- **sim2real-prep** only follows a Nous win. Details: `sim2real.md`.
- **sim2real-handoff** is for a config-only finding that goes to rung 3
  without a simulator win (A15). Plan it only when the problem is measured on the real
  cluster, the setting is linked to it, the gain matters for a goal, the side
  effects are named and the test run's cost is stated;
  `sim2real_handoff.py check` enforces all five. It needs its own go (kind
  `rung3`), separate from the plan's. Details: `sim2real.md`, "Rung 3
  hand-off for a config-only finding".

### BLIS representability

<!-- generated from references/upstreams/blis.json by ascender/investigation/upstreams.py; edit that file, not this table -->
| Representable | Not representable |
|---|---|
| KV-event delay (`--kv-event-delay`) | EPP scorer weights |
| Speculative indexing and its TTL (`epp:precise-prefix-cache-producer.speculativeIndexing`, `.speculativeTTL`, set in the scenario's EndpointPickerConfig) | batch gateway |
| | WVA autoscaling |
| | RL time-slicing |
| | wide-EP |
| | approximate-prefix LRU, `maxPrefixTokensToMatch` |

If the question turns on something BLIS can't represent, the plan **excludes**
`nous-blis` and says why. That doesn't end the study (other methods may fit),
and BLIS is never quietly approximated. When the repo config says
`blis_applicable: false`, doctor reports `nous-blis` unavailable.

### The `blis` run (an Ascender finding at rung 2)

For an Ascender finding, a rung 2 plan's run is the `blis` run: BLIS runs
the finding's pool twin before and after the plan's one change (the
setting sim_check said yes to, and its value), with the same seeds, and
compares every goal of the pool. Its cost is computed by Ascender when the
run is prepared (CPU minutes from the traffic's requests, the seeds, the
two runs and the speed the twin's check measured; dollars 0), so the
plan's `cost_estimate` may say "computed by Ascender at prepare". The
twin's check is part of the run, not a second one. Name one setting per
plan: the run changes one thing. When the lead names the setting but no
value, leave the value out of its `sim_check` row: Ascender lists up to 5
values to try, from the ranges BLIS tested (the plan's `sim_candidates`),
and one run tries them all against the twin's current value ("what value
is best?"). A capacity question names `load` (today's traffic times k;
with no k the run tries 1.2, 1.5 and 2) or `one server fewer` (or more; in
a pool with prefill and decode servers, say which side). `sim_check` says
yes to both; the twin and its traffic are built before the run.

### Can the simulator model this setting?

Before picking a rung, ask about the exact setting the question turns on:

```
python -m ascender.investigation.sim_check [--value V] [--json] [--] SETTING
```

It prints one of four answers on its first line, then why. It answers from
BLIS's own field list (`blis fields`), which `ascender sim facts` saves
next to the lock once per machine. No list of settings is kept by hand.

- `yes`: a vLLM setting BLIS models (the answer says where BLIS takes it),
  a server count (the instance run flags), or a router setting that
  `blis run --check` accepts on the pool's twin with the change written in.
- `no`: a vLLM setting BLIS does not model (with its BLIS issue), or a
  router change BLIS refuses while it accepts the twin as it is (with
  BLIS's own message).
- `no effect`: a vLLM setting BLIS proves can't change the result. For the
  exits it is like `no`, and the lead can be ruled out with BLIS's proof.
- `not established`: everything else. BLIS thinks the setting has no
  effect but has not proven it; vLLM's own KV offload fields (BLIS models
  KV offload from the scenario's Deployment offload block, and how to use
  it waits for the owner); a router setting that can't be checked yet (no
  pool twin, which `ascender sim twin` builds in the study; no value; a
  path the twin's router config does not have; or a twin BLIS refuses as
  it is); or a name that is none of these. A name nothing matches is
  never `no`.

Give a vLLM setting as a flag (`--max-num-batched-tokens`) or a field name
(`max_num_batched_tokens`). A value outside the ones BLIS was tested on
(`--value V`, or `--flag=V`) still says yes, with a warning that goes
into the draft. In the leads list, a software-settings lead names that
value in `value`, next to its `setting`, so the exits check it too. A
router setting is any path in the EPP's config, such as
`flowControl.priorityBands[0].maxRequests`, a plugin parameter
(`<plugin>.<parameter>`), a scorer's weight (`weight.<plugin>`), or a name
after `epp:`; it needs the value.

When the field list is missing on this machine, or came from another BLIS
binary, there is no answer: the command exits 1, and the reason says to
run `ascender sim facts` (doctor says whether it is there). That is a
setup gap, not BLIS's answer, so the exits refuse until it is fixed.
Nothing is guessed. Exit code 0 for any answer; 1 for no field list; 2
for an empty setting. Put `--` before a setting that starts with a dash.

### Pushback

The plan may conclude that none of the methods fit, and say so instead of
forcing one. A study that ends at step 2 with a pushback has a result. Typical
reasons:

- **Not falsifiable as posed** → propose a re-posing and let the owner choose.
- **Needs data we can't get** (traces when only metrics exist, a cluster we
  can't reach, a knob BLIS can't represent) → say which data, and what would
  unlock it.
- **Already answered** by a prior study → point at it.
- **A pure lookup** → answer with `code-reading` alone and say that's all it
  needed.
- **Cost out of proportion** to the decision it informs → say so with the numbers.

### Cost table (rough, for the plan)

| Method | $ | Wall-clock | Disk |
|---|---|---|---|
| code-reading | ~0 | minutes | ~0 |
| telemetry-snapshot | ~0 | minutes per capture | MB; > 50 MB moves to the runs dir |
| spotlights-static | ~$3–5 per module (`--max-cost` is advisory, not a cap) | ~1 h per module | runs dir, MB |
| spotlights-telemetry | ~$2 | ~10 min | runs dir, MB |
| nous-blis | model tokens for the session + compute | hours (a full A1-scale sweep was ~4 h) | tens of GB (A1 full was ~60 GB) |
| sim2real-prep | ~0 | minutes | KB |
| sim2real-handoff | ~0 to write; the test run itself is the cost stated in `sim2real/rung3-case.json` | minutes to write | KB |

Give the owner the numbers for *this* plan, not the table.

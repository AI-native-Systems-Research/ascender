# The fast path: draft-and-approve setup

For an owner who wants to start watching now and fix things later (owner,
2026-12-15). Two yeses instead of about ten: one up front covers every
read-only read, listed in full; one at the end covers every file. The
interview path (the parent `SKILL.md`) is unchanged and sits beside this.

Every rule of the parent skill holds here too: attended only, never run
kubectl or oc yourself, never open or print the token, never write an
owner file by hand, take a yes only from the owner in this chat (as
`references/yes.md` says: you pass the code, they need not type it),
never run the tick, never commit or push.

## What the owner gives

- Their name (as `--who` on every yes) and the agent host
  (`--host claude-code|codex|other`).
- Which pools to watch — only when the find sees several (all of them is a
  fine answer).
- The Prometheus token (as in the interview path: they run
  `<repo>/scripts/refresh-prom-token.sh` from their own terminal, or put a
  read-only token in the file by hand; step 4).
- Their answer on the standing rule: on, on without cluster-change, or off
  for now. Ask it up front, in the words of `references/standing-rule.md`.

Everything else takes a default, named in the summary: the starter goals
with their targets unchanged, no clones, cost values empty, the usual
guard and skill links, recording from the first finished day on a new
cluster.

## When the account may not list InferencePools

Some accounts may not list InferencePools across every namespace, or at
all. Yes 1 covers that case, and its preview lists the reads under "only
if the InferencePool read answers Forbidden". Read them to the owner with
the rest. Only Forbidden falls back; any other error stops as before.

- **With `--namespace NS`** (repeat it for each):
  `ascender bootstrap fast start --workspace <folder> --host <host>
  --namespace NS`. The find lists InferencePools only there. If that read
  answers Forbidden in any of them, the find falls back by itself, under
  the same yes: the pools come from the EPP deployments in all the named
  namespaces, never from both. It prints one line that says so, right
  after the context. Tell the owner that line.
- **With no namespace:** if the read across every namespace answers
  Forbidden, the find lists the namespaces the account can reach (names
  only) and stops. Ask the owner which ones hold the pools, then show the
  reads again with `--namespace NS` for each. That is a new yes, and it
  also covers the find from the EPP deployments there.
- **`--from-deployments --namespace NS`** skips the InferencePool read on
  purpose, for an owner who knows the account has none. Its preview says
  "no InferencePool is read", and it has its own short code.

How the find from the EPP deployments works:

- The pools come from the EPP deployments' `--pool-name` arguments.
- A pool's servers are those with the role its EPPs name. When two pools
  could take the same servers, each server goes to the pool it names (its
  workload name starts with the pool name, or a label holds it).
- Its pod selector is the one label that separates its servers from the
  rest of the namespace.
- Its EPP service is the service in front of its own EPPs and nothing
  else.

The yes covers only the find it names, in those namespaces: a find by
hand of the other kind, or in another namespace, is refused. The fallback
runs only inside the find, right after a Forbidden answer. The found list
and its notes say what was derived and what a name gave away. Read the
notes to the owner with the pool list. A pool with no derived selector
gets no server count or model in the draft. The owner should check any
role, or any split of servers, that came from a name.

## The flow

1. **Install, if needed.** If `<repo>/.venv` is missing, do `tools` and
   `install` as the parent skill says. Nothing can run before that.
2. **Yes 1, the reads.** Run
   `ascender bootstrap fast start --workspace <folder> --host <host>`.
   It reads the kubeconfig file only and sends nothing. Read the preview
   back to the owner: the cluster, the workspace folder, the token file,
   every read it may make, and how long the yes lasts (until yes 2 is
   done, or 24 hours). The owner may name another folder, cluster ID or
   token file in their reply; show the preview again then, and a new code.
   On their yes (`references/yes.md`), run the same command with
   `--digest <code> --who <owner-name> --quote "<their words>"`. It makes
   the folder and lists the pools: the InferencePools, or the pools the
   EPP deployments name, with notes (with `--from-deployments`, or after
   a Forbidden InferencePool read; see above).
3. **Pick.** One pool: say which, and go on. Several: ask which to watch
   before reading any namespace. "All of them" is fine.
4. **Token.** When the token file is not ready, the preview, the yes and
   the draft each say so and print how to make it, with the real paths
   filled in: `oc login <server>`, then
   `<repo>/scripts/refresh-prom-token.sh --token-file <path> --server <url>`
   (no cluster.yaml needed). Show the owner those lines as printed, and
   the other way: a read-only service-account token (for example with
   `cluster-monitoring-view`) put in the file by hand, then `chmod 600`.
   That one is safer than their `oc` login token. They do it from their
   own terminal, and you wait. Never run it yourself. The read yes holds
   until it runs out.
5. **Draft.** Run
   `ascender bootstrap fast draft --workspace <folder> --by <your-name>
   --pick <ns/name> [--all]`. It probes Prometheus, captures today's data
   so far into the stage, drafts every part (the stage folder
   `bootstrap/fast/stage/` — a small workspace of its own: nothing is in
   use yet), and prints a summary with one short code: the bundle code.
   If two or more InferencePools in one namespace select the same
   servers, the draft shows no code yet. It names each set once: how
   many servers they share, all or part of each, and which was not
   picked. Ask the owner once per set: merge them into one pool, drop
   one, or keep both. None is the default; do not answer for them.
   Keeping both means the same servers are checked twice, and one
   problem may show up as two findings; say so. Draft again with their
   answer (step 6's table). A keep needs their name and words.
   Read the summary to the owner: the pools (any prefill/decode pair
   joined as one pool), the fit (which rules are on, off or blind, and any
   metric stuck at zero), the goals (and any goal the pool already misses
   today — the target does not move; waste is on as the lowest goal, and
   the owner may drop it), what was left at a default, the
   guard and the skill links.
6. **Tweak, in plain words.** The owner may change anything before saying
   yes. Redraft with the matching option and show the new code:

   | The owner says | You run (added to `fast draft`) |
   | --- | --- |
   | "Make the TTFT goal 3 s" / "drop the errors goal" | edit `bootstrap/fast/stage/answers.yaml` (`goals:` under the pool: `targets:`/`drop:`/`add:`), then draft again |
   | "Latency matters most, then cost" | same, `priorities:` in the answers file |
   | "Don't track waste for pool P" | same, `waste` in `drop:` under the pool |
   | "GPUs cost $2.50 an hour" | `--set cost.usd_per_gpu_hour=2.5 --pool <P>` |
   | "Turn off rule X for pool P" | `--rule-off P:X` (level changes wait for the ascender-rule-change skill) |
   | "Don't watch pool P" | `--drop P` |
   | "Split that prefill/decode pair" | `--split P` |
   | "Those two are one pool" (InferencePools that select the same servers) | `--overlap SET=merge` |
   | "Drop that one" (of such a set) | `--overlap SET=drop:NAME`, or `--drop P` |
   | "Keep both" (of such a set) | `--overlap SET=keep --who <owner-name> --quote "<their words>"` |
   | "My vLLM clone is at …" | `--clone vllm=<path>` |
   | "Ask me about goals instead" | `--leave goals` (cost works the same way) |

7. **Yes 2, every file.** Run
   `ascender bootstrap fast approve --workspace <folder> --digest <code>
   --who <owner-name> --quote "<their words>"`. It writes each part
   through today's writers (the guard, the skill links, cluster.yaml, the
   three files, each pool's fit, the baselines files, objective.yaml
   confirmed, the cost models), records the yes, and returns. A part that
   fails stops the write; what was written stays, and the same code
   resumes.
   Then run the second capture it names:
   `ascender bootstrap fast capture --workspace <folder>`. It captures
   today's data again so the rules run, and prints what they found. It is
   a command of its own, so a long capture never hides that yes 2 went
   through. Yes 1 covers it (no new code); it can take a while, and if it
   stops, run it again.
8. **The standing rule, a third yes.** If the owner wanted it on, turn
   it on now, as `references/standing-rule.md` says: the preview
   `ascender standing-rule set on --workspace <folder>`, then `--write`
   on their reply with its own short code. It is a separate yes, not part
   of the bundle (the owner's choice): yes 2 never turns the rule on, and
   its code does not cover it. Off for now: do nothing.
9. **After.** Say what the rules found on today's data so far, per pool;
   what waits (the first finished day if there is none yet, the first
   daily run, the refit offers at the first full day and day 7); what was
   left at a default; where the standing rule stands; and that phase F of
   `<repo>/docs/starter/setup.html` (the schedule) is the owner's. Until
   the daily run is scheduled, Ascender records nothing more by itself.

## What status says

While a draft waits, `ascender bootstrap status` shows the fast path in
progress with its code, so a new session can pick it up: show the draft
again with `fast draft` (no options), and ask for the yes. After yes 2,
`status` counts setup as done; `probe`, `snapshot` and `pools` show "left
to the first daily run". A part left out with `--leave` stays a normal
step: the interview path then asks about it as usual.

## Edges

- A pool with no data in the last 24 hours (scaled to zero) cannot be
  fitted: it leaves the bundle and stays onboarding. Say so.
- A workspace that already has a cluster.yaml: the fast path refuses. Use
  the interview path, or `ascender cluster change`.
- Yes 1 ran out (before yes 2, or before the second capture): the drafts
  stay, yes 2 still writes the files, but the second capture needs a new
  yes (`ascender record so-far`).
- The owner says no at yes 2: nothing is written. The stage folder stays
  for tweaks, or the owner picks the interview.
- On host `other`, the guard stays a step for the owner: after yes 2 they
  set the rules up and say so (`ascender bootstrap guard --host other
  --owner-set-up ...`), as today.

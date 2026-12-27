# The standing rule, at setup

The standing rule is the owner's choice of which routine steps Ascender
may approve by itself. It is off by default. Ask about it once, up front,
and turn it on (or leave it off) as the owner says. The agent may turn it
on or off for the owner, but only with the owner's own yes: a preview with
a short code, and the owner's reply holding that code (owner, 2026-12-17).

## When to ask

On a fresh start, once, before the loop or the fast path, with the other
up-front questions. Not when setup was started in an earlier session and
the owner already answered (`ascender standing-rule show --workspace
<folder>` says where it stands once there is a workspace).

## What to say

Say it in these words, or close to them:

> One choice to make now: the standing rule.
>
> Off (the default): Ascender stops for your go before each test plan,
> each answer and each simulator run.
>
> On: Ascender approves those routine steps by itself (its own test plans
> and answers, read-only data reads for a study, a simulator run under your
> cost limit, the decision fact at a verdict, a rule the sweep drafted once
> its replay is clean, going on with a finding a change paused, early
> baselines, and cluster changes it can see) and records each one; you can
> undo any of them. It still asks you for anything costly or unclear (a run
> over your cost limit, filing an issue, sharing a rule, or a pool in a
> namespace Ascender does not read yet), and it never changes your cluster.
>
> Two catches: simulator runs keep asking you until you set a cost limit.
> And if a pool is often scaled to 0, leave out the `cluster-change` step,
> or a pool with no server for 3 days in a row is taken out of
> cluster.yaml.
>
> If you want it on, I'll show you exactly what turns on, with a short
> code, once cluster.yaml is written, and turn it on only when you reply
> with that code.
>
> You can change it any time: `ascender standing-rule show`,
> `ascender standing-rule on --who <your-name>` or `off --who <your-name>`
> in your own terminal, or the Standing rule tab of the page
> (`ascender ui`).
>
> On, on without cluster-change, or off for now?

## The answers

| The owner says | What you do once cluster.yaml is written |
| --- | --- |
| On | `set on`, every step |
| On without cluster-change | `set on --without cluster-change` |
| Only some steps | `set on --only STEP`, once for each step they name |
| Off for now | Nothing. Don't ask again this session. Nothing is recorded for off |

Remember the answer. The switch waits for cluster.yaml: the rule's event
names the cluster, so `set` stops until the file is there.

## Turning it on

Once cluster.yaml is written (the `cluster-yaml` step, or yes 2 of the
fast path):

1. If the `cluster-change` step is in what they chose, name the pools in
   cluster.yaml and ask once: "Is any of these often scaled to 0?" A yes:
   add `--without cluster-change`.
2. Show the preview. It writes nothing:
   `ascender standing-rule set on --workspace <folder>`
   (with the `--without` or `--only` options from their answer).
3. Read it back in plain words: what turns on, what is left out, what
   always asks, the cost-limit line, any pool at 0 servers, and the short
   code.
4. On the owner's reply holding the code, run:
   `ascender standing-rule set on --workspace <folder> --write --digest <code> --who <owner-name> --by <agent> --quote "<the owner's reply, word for word>"`
   with the same `--without` or `--only` options. `--by` is your own name.
5. Say it is on, and how to change it later: `ascender standing-rule show`,
   `on` or `off` with `--who` in their own terminal, or the Standing rule
   tab of `ascender ui`.

If the owner later asks you to turn it off, do the same with `set off`
(it takes no `--only` or `--without`).

If the code no longer fits (`STOPPED: ... does not fit`), the rule or
cluster.yaml changed since the preview: show the preview again and ask for
a new yes. Never type the code for the owner.

## Never

- Never run the bare `ascender standing-rule on` or `off`. Those are the
  owner's own terminal form, and the guard blocks them for agents.
- Never turn the rule on or off without the owner's reply holding the
  code, and never in a scheduled or unattended session (`set` refuses
  there, and the scheduled sessions' folder blocks it too).

# Leads: where to look when a study can't tell

Use this when a result leaves the cause open: the study saw *what*
happened but not *why*. Don't stop at one idea, and don't hand the owner
an empty question. Look first, then bring leads, then ask.

## 1. Look first: the free, read-only checks

Run every check below that bears on what is open before anyone is asked.
None of them reads anything new from the cluster, so none needs a go.
Write each one, and what it found, in the step log. A check that answers
the question ends the "can't tell".

For an Ascender finding, the saved data is in the workspace:

| Where | What it holds | Good for |
|---|---|---|
| `snapshots/<day>/series/<metric>/` | each metric the snapshot saves, per server, for the day; the list is the folder names (`ls`), and `series-count.<namespace>.json` counts them | load, memory use, running and waiting requests, prompt and reply tokens per sender, router spread, KV transfer counters, GPU use |
| `snapshots/<day>/cluster-config/<namespace>/pods.json` | each pod: its node, image, start time, restarts, container args | restarts, image changes, node moves, which servers sit on which machines |
| `snapshots/<day>/cluster-config/<namespace>/events.json`, `deployments.json`, `statefulsets.json`, `leaderworkersets.json`, `configmaps.json` | events (probes, rescheduling, OOM kills), the deployed settings | a rebuild or rollout near the start of the problem; router and server settings |
| `snapshots/<day>/logs/<pool>/{prefill,decode,epp,other}/` | the tail of each log at snapshot time | error reasons (a prompt too long, a bad request) before asking anyone what failed. Check which hours a tail covers before saying the logs can't tell |
| `snapshots/<day>/versions.json`, `image-versions.json` | the software versions each pool ran | a version change between a good day and a bad one |
| `snapshots/<day>/not_collected.json` | what was not saved, and why | say what is missing instead of guessing |
| `changes/<day>.json` | the change record | what changed. It also lists settings hidden from it: "no change" there means no change *seen*, not no change |
| `knowledge/cluster/decision-*.md`, `ascender memory facts --case ID` | the approved decision facts | what past findings on this pool already settled |
| `cases/*/` on the same pool | past findings, their answers and notes | the same symptom before, and what it turned out to be |
| `worktrees/<case>/<repo>/` | the code the pool runs, checked out | how a setting or a counter really works |

For other studies: an earlier `telemetry/<id>/` capture, earlier
`investigations/`, and the code at the pinned commit.

Some things a snapshot often does not save. Check `series/` before you
say so, then make it a lead with cost `read-only-capture`:

- GPU clocks, power and heat limits, and memory errors (DCGM fields
  other than GPU use);
- how often speculative decoding's guesses were accepted;
- request traces, and log lines older than the saved tail.

## 2. Where to look, by what the study saw

A starting list for llm-d and vLLM pools. Pick the rows that fit what the
study saw; each row is a lead only when something the study saw points
there.

**Reply writing (decode) got slower at the same load**

- How much prompt text each server holds while it writes (memory use per
  server, prompt tokens per sender): longer contexts make each step
  slower. Saved data.
- How many requests each server runs at once, and whether the router
  spreads them evenly (per-server running requests; the router's spread
  metrics). Saved data.
- Whether it is all servers or some machines: split by server and by node
  (`pods.json`). Saved data.
- Restarts, image or setting changes, node moves near the start
  (`pods.json`, `events.json`, the change record and what it hides).
  Saved data.
- Speculative decoding: the share of guessed tokens accepted depends on
  the text, so a new kind of traffic can slow every server. Usually a
  read-only capture.
- GPU clocks, power or heat limits, memory errors on the slow machines.
  Usually a read-only capture.
- On a pool that does not split prompt reading and reply writing: prompt
  reading in the same batch (chunked prefill) slows the replies; look at
  prompt tokens processed per server. Saved data.

**Prompt reading (prefill, time to first token) got slower**

- Prompt length mix by sender; the prefix cache hit share. Saved data.
- Queue time and waiting requests on the prompt-reading servers; the
  router's flow-control queue. Saved data.
- KV transfer between prompt-reading and reply-writing servers: failed or
  late transfers, expiries. Saved data (counters); the log tails.
- Balance across prompt-reading servers. Saved data.

**More errors**

- The error reasons in the saved log tails (a prompt over the limit, a
  bad request, a server error). Saved data.
- Error share by sender, and whether it follows one sender's traffic.
  Saved data.
- Restarts or probe failures in `events.json`. Saved data.

**The router sends work unevenly**

- Its settings and scorer weights (`configmaps.json`, the code); ready and
  stale endpoints; prefix-affinity decisions. Saved data and code.
- Whether one server is slow (so work piles up there) or the router
  chooses badly: compare its load with its speed. Saved data.

**Something happens that no counter names** (late reads, a wrong reply)

- When it happens, hour by hour, next to restarts, scale-ups and load.
  Saved data.
- The code path that can cause it, in the checkout. Code.
- The logs from the moment it happens. Read-only capture, if the tools
  can collect them; else say so, and say who could.

## 3. Write the leads

Write `leads.json` in the study: what was checked, and 3 to 5 leads, the
one to do first at the top. In plain words (the `ascender-tick` skill's
`plain-words.md`): the owner reads them on the question. For an Ascender
finding, pass it with `ascender case ask-try-again ID ... --leads FILE`.

    {"checked": [{"look": "...", "found": "..."}],
     "leads": [{"look": "...", "shows": "...", "uses": "...",
                "cost": "saved-data|code|read-only-capture|simulator-run",
                "likely": "high|medium|low", "saw": "...",
                "not_yet": "..."}],
     "few_why": "..."}

- `checked`: each free check run in step 1, and what it found.
- `look` (where), `shows` (what it would show either way), `uses` (the
  data, metric or code it reads), `cost`, `likely`, `saw` (what the
  study saw that points there): all needed.
- `not_yet`: needed for a free lead (`saved-data`, `code`): why it could
  not run before asking. Run it instead, if it can run.
- `few_why`: only with fewer than 3 leads, and why. At most 5.

A good lead:

- names one place to look, and what it would show either way ("if the
  slow servers share two machines, it is the machines; if every server is
  slower, it is the traffic or the software");
- names the data or code it reads, so someone can check it;
- says what it costs: free (saved data, code), a read-only capture (needs
  the owner's go or the standing rule), or a simulator run (its own go);
- says how likely it seems, and what the study saw that points there.

Rank by what each would change in the answer, then by cost. Cover more
than one kind of cause where the study allows: the traffic, the servers'
hardware, the router, the software and its settings. Five forms of one
idea are one lead.

Ask the owner only for what a person knows: a deploy that was not
recorded, what a sender's team changed, a target. Never ask for data
Ascender saved.

## Made-up example

A study on pool chat-a found replies got slower at the same load from one
evening on, on nearly every server, at night too. Before asking, it
checked the change record (no change seen, but 40 settings hidden), the
sender mix (one sender's share grew a little), and restarts, images and
node moves in `pods.json` and `events.json` (one group of servers was
rebuilt that night, after the slowdown began). Its leads, first one first:

1. Prompt text held per server, the week before and after. Would show
   whether longer contexts explain it. Saved data (memory use per server,
   prompt tokens per sender). Seems likely: the slower servers held more.
   Not run yet: the day after is not saved yet.
2. GPU clocks, power and heat limits on the reply servers. Would show a
   hardware slowdown. A read-only capture. Maybe: it held at night, with
   little load.
3. Speculative decoding's accepted share. Would show whether the new
   traffic is harder to guess. A read-only capture. Maybe: the sender mix
   changed.
4. The router's spread across reply servers. Would show whether work
   piled up on some. Saved data. Less likely: no group stood out. Not run
   yet: needs lead 1's day.

The question to the owner: "Did anything change that evening that the
change record would not show, such as a setting or a sender's new kind of
requests? If nobody knows, Ascender would start by comparing how much
prompt text each server held."

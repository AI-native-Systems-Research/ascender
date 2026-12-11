# Leads: where people usually look

This is advice, not a list to run. It says where people usually look for
each kind of symptom on llm-d and vLLM pools. You write your own plan for
where to look, in the plan's `## Where to look and why`, and say why. Pick
what fits what the study saw. Look past this page when the study points
elsewhere.

Look first, then bring leads, then ask. Don't stop at one idea, and
don't hand the owner an empty question.

## 1. What is always known, and what is free

**The floor.** For an Ascender finding, `ascender case floor ID` runs
before the plan, and the study holds its `floor.json`. It has three
checks, each a list of facts with the file that holds them:

| Check | What it says |
|---|---|
| onset | when it started, which hours, which of the goal's windows missed |
| spread | every server or some, which roles, which nodes |
| change | restarts, pod starts, node moves, warning events, image and setting changes near the start, and what the change record could not see |

These are facts, not causes. "Some servers, on one node, no change" is a
fact; what it means is your call.

**The toolbox.** `ascender case check ID --tool T` does the math on
saved data and writes `checks/<n>-<tool>.json` in the study, a file a
claim can cite as it is:

| Tool | Question it answers |
|---|---|
| `load-and-mix` | Did load, prompt length, reply length, new (uncached) prompt text, or one sender's or tier's share change? Same load before and after? |
| `router` | Did work spread less evenly over the servers? The router's ready and stale servers |
| `measurement` | Did what is counted change: the routers in use, the saved metric names, what was not saved, the goal's windows not read, gaps? |
| `compare` | Any saved series: these servers against those, or these hours or days against those |

`compare` is the general one: use it to test an idea no other tool
covers, and still get a file you can cite.

**Free reads.** You may also read any saved data, record or code
yourself, as before. None of it reads anything new from the cluster, so
none needs a go. Do these reads; never offer them to the owner as a
choice. Write each one, and what it found, in the step log.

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
say so, then make it a lead that needs a read-only capture:

- GPU clocks, power and heat limits, and memory errors (DCGM fields
  other than GPU use);
- how often speculative decoding's guesses were accepted;
- request traces, and log lines older than the saved tail.

## 2. Where people look, by what the study saw

A starting list. Each row is a lead only when something the study saw
points there.

**Reply writing (decode) got slower at the same load**

- How much prompt text each server holds while it writes (memory use per
  server, prompt tokens per sender): longer contexts make each step
  slower. Saved data; `load-and-mix` gives prompt length.
- How many requests each server runs at once, and whether the router
  spreads them evenly (per-server running requests; the router's spread
  series). Saved data; `router`.
- Whether it is all servers or some machines. The floor's spread says
  which servers and nodes; `compare` the slow ones with the others.
- Restarts, image or setting changes, node moves near the start. The
  floor's change check, and what the change record hides.
- Speculative decoding: the share of guessed tokens accepted depends on
  the text, so a new kind of traffic can slow every server. Usually a
  read-only capture.
- GPU clocks, power or heat limits, memory errors on the slow machines.
  Usually a read-only capture.
- On a pool that does not split prompt reading and reply writing: prompt
  reading in the same batch (chunked prefill) slows the replies; look at
  prompt tokens processed per server. Saved data.

**Prompt reading (prefill, time to first token) got slower**

- Prompt length mix by sender; the share of prompt text found in the
  prefix cache. Saved data; `load-and-mix`.
- Queue time and waiting requests on the prompt-reading servers; the
  router's flow-control queue. Saved data.
- KV transfer between prompt-reading and reply-writing servers: failed or
  late transfers, expiries. Saved data (counters); the log tails.
- Balance across prompt-reading servers. Saved data; `router`.

**More errors**

- The error reasons in the saved log tails (a prompt over the limit, a
  bad request, a server error). Saved data.
- Error share by sender, and whether it follows one sender's traffic.
  Saved data; `load-and-mix` for the sender's share.
- Restarts or probe failures. The floor's change check.

**The router sends work unevenly**

- Its settings and scorer weights (`configmaps.json`, the code); ready
  and stale servers; prefix-affinity decisions. Saved data and code;
  `router`.
- Whether one server is slow (so work piles up there) or the router
  chooses badly: compare its load with its speed. Saved data; `compare`.

**The numbers moved, but maybe not the service**

- A new router counted, a router left out, a window that starts on quiet
  days, a gap, a series not saved. `measurement`.

**Something happens that no counter names** (late reads, a wrong reply)

- When it happens, hour by hour, next to restarts, scale-ups and load.
  The floor's onset and change checks; `compare` by hours.
- The code path that can cause it, in the checkout. Code.
- The logs from the moment it happens. Read-only capture, if the tools
  can collect them; else say so, and say who could.

## 3. Write where to look, and why

In the plan's `## Where to look and why`, write each place you will look,
the one to do first at the top. A good lead:

- names one place to look, and what it would show either way ("if the
  slow servers share two machines, it is the machines; if every server is
  slower, it is the traffic or the software");
- names the data or code it reads, so someone can check it;
- says what it costs: free (saved data, records, code), a read-only
  capture (needs the owner's go or the standing rule), a simulator run
  (its own go), or a person;
- says how likely it seems, and what the study saw that points there.

Rank by what each would change in the answer, then by cost. Cover more
than one kind of cause where the study allows: the traffic, the servers'
hardware, the router, the software and its settings, and what is
counted. If the floor or a check already rules a kind out, say which
fact does. Five forms of one idea are one lead.

Ask the owner only for what a person knows: a deploy that was not
recorded, what a sender's team changed, a target. Never ask for data
Ascender saved.

## Made-up example

A study on pool oak found replies got slower from one morning on. The
floor said: it started at 06:00 UTC on the first flagged day; two of the
four reply servers are off, both on one node, and the other two are as
before; no restart, pod start, node move, event, image or setting change
was seen near the start, but some setting values are hidden from the
change record. Its plan, first lead first:

1. The node the slow servers share. Would show whether the machine is the
   cause: if a server moved off that node got fast, it is the machine.
   `compare` those two servers with the others, by hour. Free. Seems
   likely: the slow ones share the node, the others do not.
2. GPU clocks, power and heat limits on that node. Would show a hardware
   slowdown. A read-only capture. Maybe: it fits one node, and nothing
   changed.
3. The load and its mix. Would show whether the slow servers got longer
   prompts. `load-and-mix`, then `compare` prompt tokens per server.
   Free. Less likely: the other servers on the same router are as before.
4. The router's spread. Would show whether work piled up on those two.
   `router`. Free. Less likely: the floor saw no change.

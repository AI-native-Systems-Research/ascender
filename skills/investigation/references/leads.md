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
| change | restarts, pod starts, node moves, warning events, image and setting changes near the start, servers and router pods whose saved series ended or began (a rollout or a replacement, even when pods and events were saved late), the pool's Deployments whose revision stepped (one step per rollout), and what the change record could not see |

These are facts, not causes. "Some servers, on one node, no change" is a
fact; what it means is your call.

**The toolbox.** `ascender case check ID --tool T` does the math on
saved data and writes `checks/<n>-<tool>.json` in the study, a file a
claim can cite as it is:

| Tool | Question it answers |
|---|---|
| `load-and-mix` | Did load, prompt length, output length, new (uncached) prompt text, or one sender's or tier's share change? Same load before and after? |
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
| `snapshots/<day>/series/<metric>/` | each metric the snapshot saves, per server, for the day; the list is the folder names (`ls`), and `series-count.<namespace>.json` counts them | load, memory use, running and waiting requests, prompt and output tokens per sender, router spread, KV transfer counters, GPU use |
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

**Decode (generating the output, time per output token) got slower at the same load**

- How much prompt text each server holds while it decodes (memory use per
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
- On a pool that does not split prefill and decode onto separate servers:
  prefill in the same batch (chunked prefill) slows decode; look at
  prompt tokens processed per server. Saved data.

**Prefill (processing the prompt, time to first token) got slower**

- Prompt length mix by sender; the share of prompt text found in the
  prefix cache. Saved data; `load-and-mix`.
- Queue time and waiting requests on the prefill servers; the
  router's flow-control queue. Saved data.
- KV transfer between prefill and decode servers: failed or
  late transfers, expiries. Saved data (counters); the log tails.
- Balance across prefill servers. Saved data; `router`.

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

**Servers sit idle, or traffic grew** (capacity)

- A headroom flag that servers sit idle: would the pool
  still meet its goals with one server fewer? Only when a whole role has
  spare room at its busiest time: `ascender room --day D` says `room`,
  `no room` or `can't tell` for each role (prefill, decode, or all servers
  in a pool with no split), from saved data, with its numbers. Only `room`
  makes it a lead: a simulator lead, `kind: hardware`, `setting: one
  server fewer` (`one prefill server fewer` or `one decode server fewer`
  in a pool with both), for the role that has room. It runs on the day's
  busiest window only. The idle flag alone is no such lead: uneven load is
  not spare room. The finding's question says when no role has room, and
  why.
- When the pool missed a service goal on the day you test, don't suggest
  removing a server. If you have a good reason to suggest it anyway, say
  which goal was missed and why removing a server is still worth a look.
- A finding whose main goal is waste can sweep a vLLM setting. The run
  picks the value that saves most preemptions among the values that keep
  every judged goal met on every seed. A judged goal is a service goal the
  twin meets on every seed before the change; the others are listed as not
  tested. Say "safe for the goals tested", never "safe". When the run can't
  count the saving, it picks nothing.
- A workload shape flag that the request rate rose above its normal: at
  what load does a goal break? A simulator lead, `kind: traffic`, `setting:
  load` (k = 1.2, 1.5 and 2 unless you name one).
- The finding's question names these when its flags point there. They are
  leads, not runs: a run needs the plan and its go, like any other.
- A traffic change of the pool on the finding's days (a workload shape
  flag; alone it opens no finding): settings tuned for the old traffic may
  no longer fit. The finding's question names it as a traffic lead. If it
  fits, put it on the list, `kind: traffic`, and name the setting to sweep.
- A peer-group flag (one server against its peers) is not "one server
  fewer", above or below its peers: load is uneven, or that server has a
  problem; the others may be carrying its share. Look with `router` (not
  for a pool with no router) and `compare` first. The finding's question
  names them, as suggestions only.

**The numbers moved, but maybe not the service**

- A new router counted, a router left out, a window that starts on quiet
  days, a gap, a series not saved. `measurement`.

**Something happens that no counter names** (late reads, a wrong response)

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

## 4. The leads list

For an Ascender finding, the places to look are also the finding's
leads list, in `cases/ID/leads.json`. It lives with the finding, not
with a study, so it carries over from round to round. Write a new
version with:

    ascender case leads ID --file F

F is a JSON file (write it in the study):

```json
{"after": "step 3: compared the slow servers with the others",
 "leads": [
   {"id": 1, "look": "the node the slow servers share",
    "shows": "if a server moved off it got fast, it is the machine",
    "uses": "checks/2-compare.json", "cost": "saved-data", "likely": "high",
    "saw": "the two slow servers share one node", "kind": "hardware",
    "state": "open"},
   {"id": 2, "look": "the router's spread", "shows": "whether work piled up",
    "uses": "the router check", "cost": "saved-data", "likely": "low",
    "saw": "the floor saw no change", "kind": "router",
    "state": "ruled-out", "why": "work spreads as before",
    "evidence": [{"file": "checks/1-router.json", "value": 0.03}]}
 ],
 "kinds_ruled_out": [],
 "checked": [{"look": "each server's memory use", "found": "even"}]}
```

Each lead:

| Field | What it holds |
|---|---|
| `id` | its number; it keeps it for good. Leave it out for a new lead |
| `look`, `shows`, `uses`, `saw` | where to look, what it would show either way, what it reads, what points there |
| `cost` | `saved-data`, `code`, `capture`, `simulator`, `spotlights` or `person` |
| `likely` | `high`, `medium` or `low` |
| `kind` | the kind of cause: `traffic`, `hardware`, `router`, `software-settings` or `measurement` |
| `state` | `open`, `ruled-in`, `ruled-out`, `set-aside` or `blocked`, with `why` for all but open |
| `evidence` | for ruled in or out: `[{"file", "value"}]`, a file in the study (or a snapshot file by its full path) that holds the value |
| `blocked` | why it can't be checked from here: `day-not-saved` (give `days`), `not-collected-and-not-capturable`, `needs-person`, `needs-go` or `needs-setup` (give `need`: `capture`, `log-read` or `code-fetch`; for capture, `token_env`) |

The list is in the order you would work it, best first. The command
checks each version against the last one, and refuses it when:

- a lead is ruled in or out without a file that holds the value (the
  same check as an answer's claim);
- a ruled-out lead comes back with no evidence it has not cited yet;
- a lead is missing: change its state instead of dropping it;
- the first list covers fewer than two kinds of cause, and
  `kinds_ruled_out` does not say, for each other kind, which fact ruled
  it out (`kind`, `why`, `evidence`);
- a later version does not say in `after` which step it follows.

A lead blocked on `day-not-saved` makes the finding wait until the day
is saved, as `ascender case wait-for` does. One blocked on `needs-setup`
writes the setup item, as `ascender case ask-setup` does. A finding
waits for one setup fix at a time. Once that wait ends, send the list
again (the same list is fine): the update asks for the next fix, and
`ascender move-on` says so. The owner may
pin a lead to the top or veto one (`pin lead N` or `veto lead N` in a
note, or `ascender case leads ID --pin N --who W`). Keep their marks as
they are: the command refuses a change to them. The finding's page shows
the list and how it changed, update by update.

In the cheap loop of a rung 1 study (`SKILL.md`, step 5), add `"ran": N`
to the file: the lead the step ran. That makes the update one step of the
loop. Ascender checks first that the plan's scope is as approved and that
the loop may run that lead now; then it counts the step and adds it to
the plan's step log. Every lead already on the list keeps its `"id"`: a
lead with no id is new, and one that matches an old lead's look is
refused. A step that changes nothing on the list is refused and is not
counted. A step that cites no new fact and settles no lead (none ruled
in, ruled out, set aside or blocked, and no kind of cause ruled out) ends
the loop.

## Made-up example

A study on pool oak found decode got slower (time per output token went
up) from one morning on. The floor said: it started at 06:00 UTC on the first flagged day; two of the
four decode servers are off, both on one node, and the other two are as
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

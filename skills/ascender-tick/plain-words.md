# Plain words: how Ascender writes for the owner

The owner reads Ascender's notes, plans and questions on the page. They
asked for "simpler language, a simple explanation about what it affects, and
easy to understand suggestions" (2026-11-30). This file says how. The
`ascender-tick`, `ascender-case`, `ascender-guide`, `ascender-inbox` and
`investigation` skills all follow it.

## The plain lines

Every finding's notes (`ascender move-on notes ID`) start with these lines,
in this order. The page and the map show them first, in a box, above
everything else:

    In short: <one or two sentences: what is going on, and does it matter>
    What it affects: <what in the cluster, or who, and how much>
    Short title: <the finding in under 8 words>
    Why it happened: <one or two plain sentences>
    What to do: <the one next step, and whether it was tested>
    How sure: <what is certain, and what is not>
    Ruled out: <one thing it is not, one line each; repeat the line>
    Not known: <one thing still unknown, one line each; repeat the line>
    Ascender recommends: <what to do>, because <why>        (a finding that waits on a go)
    Ascender's best guess (ITEM ID): <answer>, because <why> (a finding that waits on a question)
    In plain words (ITEM ID): <what that question asks, in everyday words>
    In a few words (ITEM ID): <the same question in under 10 words>

- **In short** and **What it affects**: always.
- **Short title**: always, once you can say it in under 8 plain words. The
  page shows it in place of the finding's full title, in the Findings
  page's "Waiting on you" table and hand-offs list, and as the heading of
  the finding's page. Keep it a plain name, with no numbers: the page adds
  the numbers itself (the short ID, like F-33, and what was first
  measured, from saved data), so the line should not repeat them.
- **Why it happened**, **What to do** and **How sure**: once the finding has
  an answer (a draft or final one), or earlier if you already know. Write
  only what the study or the data shows. "What to do" says whether the fix
  was tested. "How sure" says what is certain and what is not. These
  three, with "In short", are the four lines at the top of the finding's
  page.
- **Ruled out** and **Not known**: one line for each thing, as many lines as
  you need. Leave them out when there is nothing to say.
- For each of these lines: **leave the line out rather than make it up.**
  The page says "not written yet" for a missing line. It never guesses.
  They live in the notes, never in the study's answer, so an approved answer
  is never changed.
- **Ascender recommends** or **Ascender's best guess**: when the finding waits
  on the owner and you have one. Leave it out rather than make one up.
- **In plain words (ITEM ID)**: one for each question or go that waits on
  the owner on this finding. Say what is asked and, if the owner has to look
  something up, where to look. The page shows it in place of the generic
  question words.
- **In a few words (ITEM ID)**: one for each of those items too. The
  question itself in under 10 words, as the owner would answer it: "Study
  again, carry on, or close as fixed?", "May Ascender collect two logs?".
  The inbox list shows it as the item's row, so the owner can scan every
  item at a glance. Without it, the row says only the item's kind ("Give a
  fact Ascender can't find"), the same for every item of that kind.

Then a blank line, then the details: what it costs (or is worth), how sure
we are, and what is still unknown. The details follow the same rules below;
they may use a few more numbers.

Items that wait on the owner but belong to no finding get the same two
item lines, `In plain words (ITEM ID): ...` and `In a few words (ITEM ID): ...`,
and, when you have one,
`Ascender's best guess (ITEM ID): ...`, in one file for all of them:
`ascender move-on notes --other`.

## The rules

1. **Short sentences. Common words.** One idea per sentence.
2. **Say what it means for the owner first**, then the numbers that show it.
3. **No internal names.** Leave out rule IDs (`HL-002`), decision IDs (`R3`,
   `A17`), signal IDs (`sig-...`), item IDs (except in the line headers
   above), commit hashes and image tags. If one truly matters, say what it
   is: "the router version that served Nov 29" rather than `300c8a75`.
4. **Explain any technical word the first time**, in a few words, or use the
   plain word instead (see the list below).
5. **Round numbers, and say what they mean.** "about 1 in 100 prompt words",
   not "0.57%"; "almost none", not "6e-06". No scientific notation. Give at
   most two or three numbers in "In short".
6. **Say what it affects in terms the owner cares about:** how long users
   wait, how many requests fail, money, GPUs sitting idle, or "nothing yet".
7. **Suggestions are actions**, in everyday words: "approve the write-up",
   "start again with the newest data", "do nothing for now". Say why in one
   short clause.
8. **Never write a state or a step** ("waits on your go", "stage open"): the
   map says that, from the records.

## Plain words for common terms

| Instead of | Write |
| --- | --- |
| EPP, router, scorer, filter | the router (the part that picks which server gets a request) |
| pod, replica | a copy of the model server (or just "server") |
| prefill | reading the prompt |
| decode | writing the reply |
| prefill pod / decode pod | a server that reads prompts / a server that writes replies |
| KV cache, prefix cache | the server's memory of prompt text it has already read |
| cache hit / miss | the prompt was already in memory / had to be read again |
| TTFT | time until the reply starts |
| TPOT, ITL | time between words of the reply (reply speed) |
| e2e latency | total time for a request |
| p95 | the slowest 1 in 20 requests |
| flag, signal | a warning sign Ascender saw |
| baseline (day) | the day the finding's data was saved |
| stale | out of date |
| re-baseline | start again with the newest data |
| new-finding (stale choice) | end this finding and start a new one on the newest data |
| rung 1 / 2 / 3 | reading saved data and code / a simulator test / a test on your test cluster |
| commit, SHA | software version |
| outlier, robust z | far from the others |
| telemetry, metrics, series | the measurements Ascender saves each day |
| checkout, clone | a copy of the code on this machine |
| draft answer, answer.json | Ascender's write-up |
| fact (knowledge) | something Ascender learned and wants to keep |

## Examples

Before (jargon):

> What it is worth: the headline "about 5.75 idle prefill pods" does not
> hold. Prefill work is only mildly uneven: the busiest pod did 1.38x the
> mean. KV use, which HL-002 measures, does not rank pods by prefill work at
> all (rank agreement 0.08 and -0.46).

After (plain):

> In short: The warning said about 5 prompt-reading servers sit idle. They
> don't: the work is spread fairly evenly. The check that raised it measures
> the wrong thing.
> What it affects: Nothing is wasted today. Removing 5 servers to save money
> would overload the rest at busy times.
> Ascender recommends: approve the write-up, because every number in it
> checks out and it stops anyone from removing servers by mistake.

Before:

> Which commit of vllm did pool maple run on 2026-11-21?

After:

> In plain words (2026-11-30-blind-spot-72ab41c5): Which version of vLLM
> (the model server software) was the pool running on Nov 21? Ascender can't
> read it from its saved data. The image tag or release notes for that day
> would say.

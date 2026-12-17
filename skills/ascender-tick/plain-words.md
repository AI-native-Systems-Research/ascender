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
  page shows it in place of the finding's full title, in the rows of the
  "To do" and "Findings" pages, and as the heading of the finding's
  page. Keep it a plain name, with no numbers: the page adds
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
4. **Use the correct term, and explain it the first time.** Plain English
   does not mean a made-up word: write "decode server", never "reply
   server". The first time a term comes up, add a few plain words, such as
   "decode server (a server that generates the output, one token at a
   time)". After that, use the term alone, and keep using the same one.
   Never invent a stand-in for a real term (see the first list below).
5. **Round numbers, and say what they mean.** "about 1 in 100 prompt tokens",
   not "0.57%"; "almost none", not "6e-06". No scientific notation. Give at
   most two or three numbers in "In short".
6. **Say what it affects in terms the owner cares about:** how long users
   wait, how many requests fail, money, GPUs sitting idle, or "nothing yet".
7. **Suggestions are actions**, in everyday words: "approve the write-up",
   "start again with the newest data", "do nothing for now". Say why in one
   short clause.
8. **Never write a state or a step** ("waits on your go", "stage open"): the
   map says that, from the records.

## Correct terms, and how to explain them

These are real terms from llm-d, vLLM and Kubernetes. Always use the term
itself. The first time, add the short explanation in brackets.

| Term | Explain it as |
| --- | --- |
| router (EPP) | the router (the part that picks which server gets each request) |
| scorer, filter | a step the router uses to rank servers / to rule some out |
| InferencePool, pool | a pool (a group of model servers that serve one model) |
| pod, model server | a model server (one running copy of the model) |
| prefill | prefill (processing the prompt, before the first output token) |
| decode | decode (generating the output, one token at a time) |
| prefill pod / decode pod | prefill server / decode server (a server that does only prefill / only decode) |
| token, input tokens, output tokens | tokens (the pieces of text a model reads and writes; a word is often one or two tokens) |
| KV cache | KV cache (the server's GPU memory of text it has already processed) |
| prefix cache, cache hit / miss | prefix cache (reusing the KV cache when prompts start the same way); a hit means the start of the prompt was already there |
| TTFT | TTFT, time to first token (how long until the first output token) |
| TPOT, ITL | TPOT, time per output token (the time between output tokens); ITL is the same idea |
| end-to-end (e2e) latency | end-to-end latency (the total time for a request) |
| p95 | p95 (95 in 100 requests are this fast or faster) |
| metrics | metrics (the measurements Ascender saves each day) |
| outlier | an outlier (far from the others) |
| commit | version (the git commit), only when the version matters |

Never swap these for invented words. Wrong: "reply server", "prompt-reading
server", "reply speed", "prompt words", "a copy of the model server" for a
pod. Leave out method names such as "robust z" instead.

## Plain words for Ascender's own terms

These are Ascender's internal names. The owner does not need them, so say
the plain words instead.

| Instead of | Write |
| --- | --- |
| flag, signal | a warning sign Ascender saw |
| a finding's baseline (day) | the day the finding's data was saved |
| a pool's baselines | what a typical day looks like for the pool |
| stale | out of date |
| re-baseline | start again with the newest data |
| new-finding (stale choice) | end this finding and start a new one on the newest data |
| rung 1 / 2 / 3 | reading saved data and code / a simulator test / a test on your test cluster |
| telemetry, series | the measurements Ascender saves each day |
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

> In short: The warning said about 5 prefill servers (the servers that
> process prompts) sit idle. They don't: the prefill work is spread fairly
> evenly. The check that raised it measures the wrong thing.
> What it affects: Nothing is wasted today. Removing 5 prefill servers to
> save money would overload the rest at busy times.
> Ascender recommends: approve the write-up, because every number in it
> checks out and it stops anyone from removing servers by mistake.

Before:

> Which commit of vllm did pool maple run on 2026-11-21?

After:

> In plain words (2026-11-30-blind-spot-72ab41c5): Which version of vLLM
> (the model server software) was the pool running on Nov 21? Ascender can't
> read it from its saved data. The image tag or release notes for that day
> would say.

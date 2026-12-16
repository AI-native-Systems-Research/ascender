# Reflections

A reflection is a short note written after a piece of work is done. It
says what we set out to do, what happened, and what we would do the same
or differently next time. It ends with one lesson.

These notes are for people, and for any agent that reads the repo before
it starts. Nothing runs on them. Hive reads this folder only if the
owner adds it as a knowledge source.

## How this differs from the other notes

| Where | What goes there |
| --- | --- |
| [corrections.jsonl](../../corrections.jsonl) | One line per mistake an agent made, so it is not made again. |
| [docs/knowledge/](../knowledge/) | Approved facts an agent needs before it touches the code. |
| `docs/reflections/` (here) | A look back at one finished piece of work: a pull request, a batch of issues, a build. |

If a reflection finds a mistake that could happen again, add a line to
`corrections.jsonl` too, in its own pull request. If it finds a fact
every agent needs, propose a file for `docs/knowledge/`.

## When to write one

- After a batch of related issues or pull requests is merged.
- After a build that took more than a day, or went a different way than
  planned.
- After something broke and was fixed, once the fix is merged.

Skip it for small, routine changes.

## How to write one

Name the file `YYYY-MM-DD-short-topic.md`, with the date the work ended.
Copy the shape below. Keep the whole note under one screen.

```
---
title: <one line: the lesson, not the topic>
type: pattern
layer: project
state: draft
tags: [repo:AI-native-Systems-Research/ascender, retro, lesson, <topic>]
source: <issue and pull request numbers>
---

## What we set out to do

## What happened

## Keep

## Change

## Lesson

<one or two sentences, under 500 characters>
```

The header uses the same fields as `docs/knowledge/`, so Hive can read a
note if this folder is ever added as a knowledge source. `type` is
`pattern` (a way of working), `gotcha` (a trap), or `decision` (a choice
and why). `state` is `draft` until the owner agrees with the lesson, then
`approved`.

## Rules

- No real data: no names, hosts, numbers or dates from a cluster
  Ascender watches, and no personal names or home folder paths. If a
  note needs a person, use "Avery".
- Say what happened, including what went wrong. A note that only says
  what went well teaches nothing.
- Point to issues and pull requests by number, so the reader can check.

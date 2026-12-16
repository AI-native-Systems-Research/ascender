---
title: When a check only asks that a file exist, write a true file and say who reads it
type: pattern
layer: project
state: draft
tags: [repo:AI-native-Systems-Research/ascender, retro, lesson, acmm, hive]
source: issues #70 to #87 and #120 to #127; pull requests #95, #97 and #129 to #136
---

## What we set out to do

Hive's ACMM check filed issues for files this repo was missing at levels
1 to 4: templates, a contributing guide, a review rubric, risk tiers, a
labeler, tuning notes, knowledge notes, an AI security policy, a nightly
run. The check only looks for a file at a known path. We wanted each new
file to be worth reading, not just present.

## What happened

- Most issues became one small pull request each (#129 to #134, #136),
  plus one larger first batch (#95). All were merged.
- Before building, we read Hive's own code for which files it really
  reads. Hive reads `AGENTS.md`, the templates and `CONTRIBUTING.md`. It
  does not read most of the other files. That changed what we built: no
  Claude-only settings files, and a plain note in each file that nothing
  reads it.
- Two issues asked for workflows that would feed issue or review text to
  a model holding a token that can push. We waived them in `.acmm.yml`
  instead (#130), since Hive already does that work. A waiver marks the
  row as met, but it does not count toward a level.
- Several issues were closed as not planned, with a reason, where the
  file would have duplicated a real gate or caused merge conflicts.
- A change under `.github/workflows/` cannot be pushed by an agent. The
  nightly run (#136) waited for the owner's yes.

## Keep

- One issue, one small pull request. Each was easy to review alone.
- Check what the tool really reads before deciding what to write.
- Each file says what it is for, who reads it, and what is only a
  convention.

## Change

- Check early how each choice counts toward the level. We learned only
  after #130 that a waiver does not advance a level, so level 4 still
  needed other rows to pass.

## Lesson

When a check only asks that a file exist, find out what really reads
it. Then write the file as a small, true description of what the repo
does, and say who reads it. A file that claims a process the repo does
not run is worse than no file.

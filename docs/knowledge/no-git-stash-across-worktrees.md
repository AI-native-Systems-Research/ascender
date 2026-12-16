---
title: Do not use git stash in this repo when several worktrees are in use
type: gotcha
layer: project
state: approved
tags: [repo:AI-native-Systems-Research/ascender, git, worktree, stash]
source: CONTRIBUTING.md and corrections.jsonl (no-git-stash)
---

All worktrees of one clone share a single stash. Parallel agents here once
popped each other's changes that way.

Make a work-in-progress commit instead. To look at old code, use
`git show` or `git archive` rather than stashing your own work.

# Public metrics

This folder shows, for anyone, how work on this repo is going: how many
pull requests (PRs) get merged, how fast, and how well the code is
tested. It is for people to read. No tool reads it, and no workflow
updates it.

Each snapshot is one file, named by the date it was taken
(`YYYY-MM-DD.md`). The newest file is the latest picture. Old files stay,
so you can see the trend.

How each number is measured is in [../metrics.md](../metrics.md) (PRs)
and [../quality.md](../quality.md) (tests and coverage).

## What a snapshot holds

| Number | What it says | Where it comes from |
| --- | --- | --- |
| PRs merged, closed unmerged, open | How much work was proposed and taken | `gh pr list` |
| Acceptance rate | Share of finished PRs that were merged | merged / (merged + closed unmerged) |
| Median time to merge | How long a PR usually waits | `gh pr list --state merged` |
| Issues open and closed | How much is still to do | `gh issue list` |
| Total coverage and its floor | How much code the tests run | latest green `tests` run on `main` |
| Lowest file coverage and its floor | The weakest file, so the total cannot hide it | same run |
| Tests passed and skipped | Size of the test suite | same run |
| Suite run time | How long CI takes | same run |

## Take a new snapshot

Run these from a clone of the repo, logged in with `gh auth login`.
`R` is the repo the numbers are for.

```
R=AI-native-Systems-Research/ascender

# PRs by state
gh pr list -R $R --state all --limit 1000 --json state \
  --jq 'group_by(.state) | map({key: .[0].state, value: length}) | from_entries'

# Median hours from open to merge
gh pr list -R $R --state merged --limit 1000 --json createdAt,mergedAt \
  --jq 'map((.mergedAt|fromdateiso8601) - (.createdAt|fromdateiso8601))
        | sort | .[length/2|floor] / 3600'

# Issues by state
gh issue list -R $R --state all --limit 1000 --json state \
  --jq 'group_by(.state) | map({key: .[0].state, value: length}) | from_entries'

# Latest green tests run on main
gh run list -R $R --workflow test.yml --branch main --status success \
  --limit 1 --json databaseId,headSha,createdAt,updatedAt

# Coverage and test counts from that run (put its databaseId in ID).
# Each of the four shards prints its own count: add them up.
gh run view -R $R ID --log \
  | grep -E ' TOTAL |Per-file coverage floor| passed'
```

Then copy the newest snapshot to a file named for today, and put in the
new numbers. Keep the same headings, so snapshots are easy to compare.

## Rules for a snapshot

- Only numbers about this repo: PRs, issues, tests, coverage, CI. Never
  a number, name or date from a cluster Ascender watches.
- Write the date, the commit and the run the numbers came from.
- Say what changed since the last snapshot, in a line or two, when you
  know why.

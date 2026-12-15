# Pull request metrics

This page says how to measure whether pull requests (PRs) get accepted.
It is measured by hand, with the `gh` command line tool. No script or
workflow tracks it yet.

Run the commands from a clone of this repo, logged in with `gh auth login`.

## Acceptance rate

The share of finished PRs that were merged, not closed unmerged.

Count PRs by state:

```
gh pr list --state all --limit 1000 --json state \
  --jq 'group_by(.state) | map({key: .[0].state, value: length}) | from_entries'
```

This prints counts for `MERGED`, `CLOSED` (closed without merging) and
`OPEN`. The acceptance rate is `MERGED / (MERGED + CLOSED)`. Open PRs are
not finished, so leave them out.

To look at one stretch of time, add a search, for example
`--search "created:>=YYYY-MM-DD"`.

## Time to merge

The median time from opening a PR to merging it, in hours:

```
gh pr list --state merged --limit 1000 --json createdAt,mergedAt \
  --jq 'map((.mergedAt|fromdateiso8601) - (.createdAt|fromdateiso8601))
        | sort | .[length/2|floor] / 3600 | floor'
```

## Where else to look

- The repo's **Pull requests** tab: filter by `is:merged` or
  `is:closed is:unmerged`.
- **Insights > Pulse** on GitHub: PRs opened and merged over the last
  day, week or month.

## Notes

- `--limit 1000` lists at most 1000 PRs. Raise it if the repo has more.
- A PR closed because another PR replaced it counts as "closed" here.
  Read the closed ones before you judge the rate.

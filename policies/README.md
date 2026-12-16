# Policies

Rules for some of this repo's config files, written as code in Rego, the
language of the Open Policy Agent (OPA). A policy tool such as
[Conftest](https://www.conftest.dev/) reads them and checks the files.

Nothing runs these policies yet. Hive does not read them, and no CI
workflow calls Conftest. To make CI run them, a person adds a step to a
workflow under `.github/workflows/` (agents cannot push workflow
changes). Until then, run them by hand before you change one of the
files below.

## What they check

| Policy | Files | Rules |
| --- | --- | --- |
| [workflows.rego](workflows.rego) | `.github/workflows/*.yml` | Top-level `permissions` are set and give no `write` (and never `write-all`). No `pull_request_target` trigger. Every job with its own steps has `timeout-minutes`. |
| [acmm.rego](acmm.rego) | `.acmm.yml` | There is a `waivers` list. Each waiver has an `id` that starts with `acmm:`, a `satisfied_by` and a `reason`. No id is listed twice. |

Why these files: a workflow decides what CI runs and what its token may
do, and `.acmm.yml` tells Hive which rows are met elsewhere. Both are
"gates" in tier 3 of [docs/risk-tiers.md](../docs/risk-tiers.md), so a
mistake in them matters more than in most files.

These rules are only a first line. The test suite stays the real gate
for the code, and a reviewer still reads every change to a workflow.

## Run them

Install Conftest (see its site), then from the repo root:

```
conftest test --policy policies --namespace workflows .github/workflows/
conftest test --policy policies --namespace acmm .acmm.yml
```

Each prints a line for every rule a file breaks, and exits non-zero if
any rule fails.

The policies have their own tests, in the `*_test.rego` files. Run them
after you change a policy:

```
conftest verify --policy policies
```

## Add a rule

- Put it in the policy for the files it checks, or in a new
  `<name>.rego` with `package <name>`, and add a row to the table above.
- Write each `deny` message as a plain sentence that says what to do.
- Add a test that fails without the rule, and one that a good file
  passes.
- A rule must pass on the files in `main` today. If it would not, fix
  the file in the same pull request, or say why in the pull request.

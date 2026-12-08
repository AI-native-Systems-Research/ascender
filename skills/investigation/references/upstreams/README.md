# Upstreams: the locked versions and what we rely on

Everything this skill knows about another project lives in this folder. Code
doesn't restate any of it, and `<repo>/tests/investigation/test_upstreams.py` enforces that.

| File | Holds |
|---|---|
| `lock.json` | The exact versions used: the Nous, Spotlights, sim2real, vLLM and llm-d-router commits; the BLIS catalog commit; every BLIS binary by sha256, with its source commit, embedded router and patches |
| `nous.json` | Nous facts: campaign keys, task types, effort levels, stop reasons, native files, exit code, env var, worktree dir |
| `spotlights.json` | Spotlights facts: file env vars, model id patterns, module-name rules, dry-run fields, exit codes |
| `blis.json` | BLIS facts: which knobs are representable and which aren't (`method-plan.md`'s table is generated from this) |
| `blis-settings.json` | The simulator setting map, `sim_check.py`'s default: which vLLM and EPP settings BLIS can model, under which BLIS name, with citations. Generic only; no cluster's names |
| `sim2real.json` | sim2real facts: the Python floor, declaration-only packaging, register spec form, subcommands |
| `vllm.json` | vLLM facts (metric-name source only): counter/histogram classes, which counters are scraped with `_total`, the `pod` label caveat |
| `llm-d-router.json` | llm-d-router facts (metric-name source only): which counters declare `_total` themselves, the `decision_type` label and its values |

vLLM and llm-d-router are locked as **metric-name sources only**: nothing of
either is installed or launched, and their lock entries exist so the
Prometheus names in `assets/promql/starter.yaml` and `references/telemetry.md`
can't drift from versions nobody re-checked. sim2real is **checkout-only**:
its `pyproject.toml` is declaration-only, so the pin names the commit a
configured checkout (doctor's `engines.sim2real`) is compared against, not an
installable version. The version banners in `references/*.md` and
`assets/promql/starter.yaml` must cite commits this folder holds —
`<repo>/tests/investigation/test_upstreams.py` `test_banner_shas_are_locked` enforces it — with one
documented exception: an unpushed engine branch is never pinned (the pin
policy: engines are pinned to the latest upstream release; unpushed local
branches never are), and its banner must say so inline, the way
`spotlights.md`'s `e7aff25` does.

Each fact is `{"value": ..., "source": "<path:line at the locked version>"}`.
Each facts file has `verified_against: <name>@<12 hex>`, a digest of its
`lock.json` entry. Edit the entry and the facts file goes stale: the
runtime refuses to load it and the tests fail until it's re-verified.

`blis-settings.json` cites more than one upstream, so its `verified_against`
maps each one it cites to its lock id (`{"blis": "blis@…", "vllm":
"vllm@…"}`). Bump either entry and `sim_check.py` refuses the map (exit 2)
and the tests fail until every entry is re-checked against the new version
and the ids are updated. Its EPP-side names are cited at llm-d/llm-d-router
tag v1.0.0, which no lock entry holds; re-check those by hand when the
router changes.

## Bumping an upstream

Run these commands from `<repo>`, the Ascender clone (`SKILL.md` says how
to find it), with `<repo>/.venv/bin/python` as `python`.

1. Install or build the new version.
2. Edit its entry in `lock.json`. For a new BLIS build, add it under
   `binaries` with its sha256, source commit, router and patches.
3. Run `python -m ascender.investigation.verify_upstreams`. It checks the installed engine
   shas, the binary hashes, every knob flag against each binary's
   `blis run --help`, and the catalog commit.
4. Re-check each fact in that upstream's facts file against its `source`
   at the new version. Update the values and citations.
5. Set `verified_against` to the new id. The failing test prints it, and
   `python -m ascender.investigation.verify_upstreams --json` lists it under `lock_ids`.
6. If `blis.json` changed, run
   `python -m ascender.investigation.verify_upstreams --write-docs`.
   If the blis or vllm entry changed, re-check `blis-settings.json` too and
   update its `verified_against`.
7. Run the tests.

Only steps 2, 4 and 5 are edits, and they all happen in this folder. Code
changes only when an upstream gains something the adapter has to handle
in a new way.

## Adding a fact

Add it to the facts file with a `source`, and read it with
`upstreams.fact(name, key)`. Don't copy it into code or docs.

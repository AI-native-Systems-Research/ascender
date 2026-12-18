# Shared conventions for the three detectors

Applies to the rule pack (RP), the peer group (PG) and headroom (HL). All
three read the same cluster. When they disagree, one of them is wrong, so
they follow one rule set. The code cites these sections by number
("CONVENTIONS §5", "CONVENTIONS.md section 9"), so the numbers stay.

This file holds rules only. Names, levels and counts for a pool are never
here: they come from the workspace (`cluster.yaml`, `rules/fitted.yaml`,
`baselines/`, `cost-models/`; see `core/README.md`).

## 1. Connection (env variables)

| Variable | Meaning |
|---|---|
| `PROM_URL` | Base URL of the Prometheus or Thanos querier. A trailing `/api/v1/query` or `/api/v1` is accepted and dropped. |
| `PROM_TOKEN_FILE` | Path to a file holding the read token. Preferred. |
| `PROM_TOKEN` | The token inline. Fallback only. `PROM_TOKEN_FILE` wins if both are set. |

Every request sends `Authorization: Bearer <token>` when a token is set.
No tool has a built-in or placeholder URL. If `PROM_URL` is unset, the tool
stops with a clear error. The details are in `core/README.md` (`prom.py`).

## 2. Read-only

- HTTP GET only, not even another verb as a probe. A test scans the
  source and fails on any call that would change something.
- Refuse to run when model-client env variables are present. The one
  pattern list is in `core/safety.py`.
- Refuse to run when write-capable cluster credentials are present
  (`core/safety.py`, `WRITE_CREDENTIAL_ENV_NAMES`).
- No extra "I acknowledge read-only" env variable is needed. (PG still
  accepts `PEER_GROUP_READONLY`, but does not need it.)

## 3. Scoping

Every name a question uses comes from the pool's entry in `cluster.yaml`
and is filled in per pool (`core/README.md`, "Per-pool variables").

- The pool's vLLM servers and its EPP are picked by the selectors the pool
  declares, never by a name written in the code.
- GPU (DCGM) series carry the exporter's own namespace in `namespace`. The
  pod's namespace is in `exported_namespace` and the pod in `exported_pod`.
- Prefill or decode comes from the role label on vLLM series
  (`$ROLE_LABEL`, `llm_d_ai_role` unless the pool says otherwise). The
  labels `role` and `llm_d_role` are not read. Series without the role
  label (DCGM) fall back to a pod name that holds `-prefill` or `-decode`.
- Idle EPPs next to the live one are normal. Which EPP serves a pool is
  told by its share of the requests (core's traffic check,
  `core/traffic/check.py`). A run treats the pool as served by one EPP alone
  only when that EPP carries at least 0.9 of the pool's EPP traffic.

## 4. Metric names

Each tool keeps the metric names it reads in its own question files. Names
that must not be used are kept in the code, with the reason:
`FORBIDDEN_METRIC_NAMES` in `rule_pack/run_rules.py` and in
`peer_group/peer_group.py`. Two rules hold everywhere:

- `vllm:request_success_total` is never used: it counts each request on
  both pods under prefill/decode split. Use `llm_d_epp_request_total`.
- The `llm_d_epp_prefix_*` token metrics are histograms: only `_bucket`,
  `_count` and `_sum` exist. Check for `_count`.

## 5. Missing vs zero vs flat

- **Missing data is never "fine".** If an input to a saturation, waiting or
  preemption decision is missing, the answer is UNKNOWN, and it blocks any
  "headroom" or "downgrade" verdict. Never use 0 or LOW in its place.
- **Absent check window: 24h** (`absent_over_time(m[24h])`) in all three.
- **Flat-counter check** (the counter exists but never moves) uses 7d,
  because some counters rightly move rarely.
- **Event counters where 0 is healthy** (preemptions, NIXL expiries and
  failures) never count as dark or broken when flat.

## 6. Thresholds

| Signal | Rule |
|---|---|
| Waiting requests | Only `reason="capacity"` counts as pressure. `deferred` is flow-control policy. |
| Pool saturation (`llm_d_epp_flow_control_pool_saturation`, `stage="effective"`) | LOW < 0.40 ≤ MEDIUM < 0.60 ≤ HIGH < 0.85 ≤ CRITICAL. HIGH or above blocks headroom and downgrade verdicts. |
| Sustained vs spike | A saturation gate trips only if the condition holds for more than a set share of the window, measured with a 1m subquery. One spike does not trip it. Two query forms are used: the **share** form `avg_over_time((x >= bool t)[W:1m]) > share` (HL gates, RP capacity waiting) and the **level** form `quantile_over_time(0.99, x[W:1m])`, then compared with the band edges (RP pool saturation, PG saturation and capacity waiting). Never read a gate input at one instant. The share is the pool's own: the warn level of the rule pack's `capacity-waiting-share-of-day` in `rules/fitted.yaml`. |
| Preemptions (any pod, over the window) | 0 healthy; above 0 warn; above the critical level an incident. |
| NIXL KV expiry (requests per day) | 0 healthy; above 0 warn; above the critical level escalate. HL reads that level from the pool's own rule fitting (`nixl-kv-expired-reqs`). |
| KV spread across pods | Per-pod `avg_over_time(...[window])`, then compare pods. Not values at one instant. |
| Throughput per pod | `increase` or `rate` over the full window, not 30m. |
| GPUs per pod | Measured from DCGM each run. Warn if it differs from the configured value; never put the measured one in its place without saying so. |

## 7. Windows

- A window is 24h of data time, aligned to UTC midnight, unless a pool's
  cost model sets another length.
- Window ID: `W24-YYYYMMDD` (other lengths: `core/README.md`, `timing.py`).
- A finding is **persistent** after it shows in at least 3 data windows of
  the last **7**. Gaps (no run) and contaminated windows are not evidence.
- RP verdicts are single-shot (no persistence) by design: today's verdict
  never depends on an earlier run. RP does keep a **history** of its runs
  (`<state>/history/`) for reviewing the rules themselves. It uses the same
  window ID and the same evidence rule: a gap is no evidence, an
  incomplete run is no evidence, and the latest run in a window wins.
  History never changes a verdict or an exit code.

## 8. CLI and state

- `--state DIR` is a **folder** in all three, one per pool. PG still takes
  a path ending in `.db` as the file itself, for old commands.
- Setup command: `init-state`. RP needs no setup; its history folder is
  made on the first write.
- A state folder holds one pool's memory. HL and PG write a pool mark on
  the first run and refuse another pool's folder.

## 9. Exit codes

| Code | Meaning |
|---|---|
| 0 | OK |
| 1 | Unexpected crash (Python's default; never returned on purpose) |
| 2 | Usage or config error (argparse also uses 2) |
| 3 | Safety refusal (bad env, allowlist, preflight) |
| 4 | Prometheus unreachable or auth failed |
| 5 | State error (missing, locked, corrupt). RP: history file cannot be read or written |
| 6 | Partial run (some questions failed; output written and marked) |
| 7 | RP only: findings present (for CI) |
| 8 | RP only: rule lint failed |
| 9 | RP only: question budget exceeded |
| 10 | HL only: replay mismatch |

`status` subcommand: 0 ready, 20 no new data, 21 Prometheus unreachable,
22 lint failed, 23 blocked by safety (HL: also data trust or thin
coverage). The gap in the numbers is on purpose, so a wrapper can tell
`status` codes from `run` codes.

## 10. Where the fixed numbers come from

Every alert level, cutoff or gate says where it came from, with one of
these five labels. When a check has several levels, it takes the weakest
label.

| Label | Meaning |
|---|---|
| `measured` | A value counted on the cluster (for example, a pod count) |
| `structural` | A yes/no fact: present or absent, zero or not. Nothing to tune |
| `any_occurrence` | "Above 0": any single event is worth reporting |
| `published` | A standard value from outside this project. Cite it |
| `hand_picked` | A judgment call with no data behind it |

How each tool records it:

- **RP:** a rule's fitting in `rules/fitted.yaml` may carry
  `threshold_source` and `threshold_note`; when set, both go into
  `verdicts.json` (`core/README.md`, `facts.py`).
- **HL:** each constant in the pool's cost model carries `tier` and
  `provenance`. The judgment rules in code are listed below.
- **PG:** listed below. Not yet in its output.

Fixed numbers in the code, and their labels:

| Number | Used by | Label | Why |
|---|---|---|---|
| Saturation bands 0.40 / 0.60 / 0.85 | all | `hand_picked` | Picked when the tools disagreed (§6) |
| Persistent = 3 of the last 7 windows | PG, HL | `hand_picked` | "One day can be a fluke" |
| Robust z cutoff 3.5 (n ≥ 10) | PG | `published` | The usual cutoff for MAD-based z-scores (Iglewicz and Hoaglin, 1993) |
| MAD scale factor 1.4826 | PG | `structural` | Math: makes MAD match the standard deviation for normal data |
| z cutoff 4.5 (n 5-9), watch at 2.5 | PG | `hand_picked` | Spec judgment |
| Group sizes 10 / 5 / 3 | PG | `hand_picked` | Spec judgment, from how many outliers MAD can absorb |
| Majority affected = over 50% of the group | PG | `structural` | What "majority" means |
| Group coverage 90%, scrape coverage 98% | PG | `hand_picked` | Spec judgment |
| Close: below 25% for 3 windows; reopen: above 50% for 2 | HL | `hand_picked` | Spec judgment |
| Stale after 3 windows; trend over 14 | HL | `hand_picked` | Spec judgment |
| Replay tolerance 0.5% | HL | `hand_picked` | Allows for rounding |
| Active EPP share at least 0.9 | all | `hand_picked` | Spec judgment (§3) |
| RP `history` review flags (`REVIEW_LEVELS` in `rule_pack/run_rules.py`) | RP | `hand_picked` | They choose which rules get reviewed, never a verdict |

When a number moves from `hand_picked` to `measured`, change its label and
note the date.

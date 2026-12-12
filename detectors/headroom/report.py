"""The §12 markdown report, rendered from the §10 JSON and nothing else.

Every number here is copied out of the JSON. This module does NO arithmetic,
on purpose, and the rule is the same one the calling agent is held to in
AGENT.md: all math happens in the models, where it is replay-checked. A
formatter that computed a percentage would be a second, unchecked source of
numbers.

The one thing this module does decide is presentation: tier markers, the
highlighted DCGM slot, age markers, and the "coverage too thin to judge"
language. Those are formatting choices, not facts.
"""

from __future__ import annotations

from typing import Any

from detectors.headroom import state_names

# §12.3: every tier marker is printed next to its number, so a reader cannot
# absorb a figure without absorbing its confidence.
TIER_MARKER = {
    "measured": "[M]",
    "modeled": "[~]",
    "speculative": "[?]",
}
DARK_MARKER = "[DARK]"

TIER_LEGEND = (
    "`[M]` measured — read directly from a counter.  "
    "`[~]` modeled — a counterfactual or a judgment-call constant.  "
    "`[?]` speculative — rests on a constant nobody measured here.  "
    "`[DARK]` no number exists and none is invented."
)

DOLLAR_FOOTNOTE = (
    "Every dollar figure in this ledger is tier `[?]` speculative, because "
    "`usd_per_gpu_hour` is a declared public rate and not a billing "
    "figure. Do not quote a dollar total without this caveat."
)


def marker(tier: str | None) -> str:
    if tier is None:
        return DARK_MARKER
    return TIER_MARKER.get(tier, "[?]")


def fmt_value(value: Any, unit: str) -> str:
    """Format for reading, not for computing.

    Reformatting 16302000 as 16.3M is explicitly allowed (AGENT.md), because
    it does not change the number. Rounding for display never feeds back into
    anything: the JSON keeps the full precision.
    """
    if value is None:
        return "—"
    if unit == "usd/day":
        return f"${value:,.2f}/day"
    if unit in ("tokens/day", "gpu_seconds/day"):
        if abs(value) >= 1_000_000:
            return f"{value / 1_000_000:,.1f}M {unit.split('/')[0]}/day"
        return f"{value:,.0f} {unit}"
    if unit == "effective_pods":
        return f"{value:,.2f} effective pods"
    if unit == "requests/day":
        return f"{value:,.0f} requests/day"
    return f"{value:,.4g} {unit}"


def _age_marker(entry: dict) -> str:
    bucket = entry.get("age_bucket") or ""
    if bucket in ("", "current"):
        return ""
    if bucket == "new":
        return " `NEW`"
    if bucket == "stale":
        return " `30w+`"
    if bucket == "entrenched":
        return " `90w+ — nobody has acted on this`"
    return f" `{bucket}`"


def _lines_header(doc: dict) -> list[str]:
    run = doc["run"]
    win = doc["window"]
    cov = win["coverage"]
    out = [f"# {state_names.TITLE} — {win['window_id']}", ""]

    n_open = doc["totals"]["open_entries"]
    n_dark = doc["totals"]["dark_entries"]
    out.append(
        f"**{n_open} open {'opportunity' if n_open == 1 else 'opportunities'}, "
        f"{n_dark} blind {'spot' if n_dark == 1 else 'spots'}.**"
    )
    if doc["entries"]:
        top = doc["entries"][0]
        hu = top["headline_unit"]
        rec = top["recoverable"][hu]
        out.append(
            f"The biggest item is {top['title']}: "
            f"{fmt_value(rec['value'], hu)} {marker(rec['tier'])}."
        )
    if not cov["sufficient"]:
        out.append(
            f"**Coverage too thin to judge.** {cov['data_windows']} of the "
            f"last {cov['lookback_windows']} windows have data "
            f"({cov['gap_windows']} gaps, {cov['contaminated_windows']} "
            f"contaminated). No entry below is described as improving, "
            f"stable, or solved, because we do not know."
        )
    out.append("")
    out.append("| | |")
    out.append("|---|---|")
    out.append(
        f"| Observation window | `{win['window_id']}` — "
        f"{win['window_start']} to {win['window_end']} |")
    out.append(
        f"| Window length | {win['window_hours']}h "
        f"(ages below are counted in windows, not days) |")
    out.append(f"| Evaluated at | {run['query_end']} (`query_end`, pinned "
               f"for the whole run) |")
    head = doc.get("header") or {}
    if head.get("run_kind"):
        snap = (f", snapshot `{head['snapshot_id']}`"
                if head.get("snapshot_id") else "")
        out.append(f"| Run kind | `{head['run_kind']}`{snap}; data day "
                   f"{head.get('data_day')} |")
    out.append(f"| Query lookback | {run['lookback_hours']}h ending at "
               f"`query_end` |")
    out.append(f"| Coverage | {cov['data_windows']} of the last "
               f"{cov['lookback_windows']} windows have data; "
               f"{cov['gap_windows']} gaps, "
               f"{cov['contaminated_windows']} contaminated |")
    out.append(f"| This window | state `{win['coverage_state']}`, "
               f"{win['runs_in_this_window']} run(s) landed here |")
    out.append(f"| Mode | `{run['mode']}` |")
    out.append(f"| Data trust | `{run['data_trust']}` — "
               f"{run['data_trust_reason']} |")
    out.append(f"| EPP scope | `{run['epp_scope']}` |")
    t = (doc.get("header") or {}).get("traffic")
    if t:
        used = ", ".join(t.get("epps") or ()) or "none"
        out.append(f"| Traffic check | `{t['status']}` for pool "
                   f"`{t['pool_id']}`; EPPs in use: {used} |")
    out.append("")
    return out


def _lines_warnings(doc: dict) -> list[str]:
    if not doc.get("warnings"):
        return []
    out = ["## Warnings", ""]
    for w in doc["warnings"]:
        # Verbatim. §10.3: every warnings entry must be printed as written.
        out.append(f"- **{w['level']}** — {w['text']}")
    out.append("")
    return out


def _lines_ranked(doc: dict) -> list[str]:
    if not doc["entries"]:
        return ["## Ranked ledger", "",
                "No open headroom entries in this window.", ""]
    out = ["## Ranked ledger", "",
           "| # | Entry | Headline | Tier | $/day* | Age | Action |",
           "|---|---|---|---|---|---|---|"]
    for e in doc["entries"]:
        hu = e["headline_unit"]
        rec = e["recoverable"][hu]
        usd = e["recoverable"].get("usd/day")
        actionable = (e.get("actionable") or {}).get("usd/day")
        usd_cell = "—"
        if actionable is not None:
            usd_cell = (f"{fmt_value(actionable['value'], 'usd/day')} "
                        f"{marker(actionable['tier'])} (actionable)")
        elif usd is not None:
            usd_cell = (f"{fmt_value(usd['value'], 'usd/day')} "
                        f"{marker(usd['tier'])}")
        out.append(
            f"| {e['rank']} | {e['entry_id']} — {e['title']} "
            f"| {fmt_value(rec['value'], hu)} "
            f"| {marker(rec['tier'])} {rec['tier']} "
            f"| {usd_cell} "
            f"| {e['age_windows']}w{_age_marker(e)} "
            f"| `{e['action_kind']}` |"
        )
    out.append("")
    out.append(f"\\* {DOLLAR_FOOTNOTE}")
    out.append("")
    out.append(TIER_LEGEND)
    out.append("")
    return out


def _lines_entry_detail(doc: dict) -> list[str]:
    if not doc["entries"]:
        return []
    out = ["## Entry detail", ""]
    for e in doc["entries"]:
        hu = e["headline_unit"]
        rec = e["recoverable"][hu]
        out.append(f"### {e['entry_id']} — {e['title']}")
        out.append("")
        out.append(
            f"**{fmt_value(rec['value'], hu)}** {marker(rec['tier'])} "
            f"`{rec['tier']}` · rank {e['rank']} · "
            f"{e['age_windows']} windows old · "
            f"{e['observed_windows']} observed · "
            f"judgement `{e['judgement']}`")
        out.append("")
        out.append(f"_{e['tier_reason']}_")
        out.append("")
        if len(e["recoverable"]) > 1:
            out.append("| Unit | Value | Tier |")
            out.append("|---|---|---|")
            for unit, v in e["recoverable"].items():
                out.append(f"| `{unit}` | {fmt_value(v['value'], unit)} "
                           f"| {marker(v['tier'])} {v['tier']} |")
            out.append("")
        if e.get("actionable"):
            a = e["actionable"]
            out.append(f"**Actionable figure.** {a.get('note', '')}")
            if "usd/day" in a:
                out.append("")
                out.append(
                    f"- `usd/day` "
                    f"{fmt_value(a['usd/day']['value'], 'usd/day')} "
                    f"{marker(a['usd/day']['tier'])} — this is what the "
                    f"ranking uses.")
            out.append("")
        if e.get("arithmetic") and rec["tier"] != "measured":
            # §12.3: shown work is REQUIRED for modeled and speculative.
            out.append("Shown work:")
            out.append("")
            out.append("```")
            for step in e["arithmetic"]:
                out.append(f"{step['expr']}")
                out.append(f"  = {step['substituted']}")
                out.append(f"  = {step['result']:,.6g} {step['unit']}")
            out.append("```")
            out.append("")
        if e.get("assumptions"):
            out.append("Assumptions:")
            out.append("")
            for a in e["assumptions"]:
                out.append(
                    f"- `{a['key']}` = {a['value']} {a['unit']} "
                    f"{marker(a['confidence'])} — {a['source']}")
            out.append("")
        if e.get("guards"):
            out.append("Guards:")
            out.append("")
            for g in e["guards"]:
                out.append(f"- `{g['metric']}` — {g['state']}: {g['detail']}")
            out.append("")
        if e.get("caveats"):
            out.append("Caveats:")
            out.append("")
            for c in e["caveats"]:
                out.append(f"- {c}")
            out.append("")
        if e.get("recommended_action"):
            out.append(f"**Recommended action** (`{e['action_kind']}`, "
                       f"applied by a human, never by this tool):")
            out.append("")
            out.append(e["recommended_action"])
            out.append("")
        if e.get("how_to_verify"):
            out.append(f"**How to verify:** {e['how_to_verify']}")
            out.append("")
        if e.get("verify_query"):
            out.append("```promql")
            out.append(e["verify_query"])
            out.append("```")
            out.append("")
    return out


def _lines_dark(doc: dict) -> list[str]:
    if not doc["dark"]:
        return []
    out = ["## Dark instrumentation", "",
           "No entry in this section has a recoverable number, and none ever "
           "will. A ledger that reports \"I cannot see X\" is more honest "
           "than one that silently scores X as fine.", ""]
    # §9.4 / §12.3: the highlighted entry goes FIRST.
    ordered = ([d for d in doc["dark"] if d.get("highlighted")]
               + [d for d in doc["dark"] if not d.get("highlighted")])
    for d in ordered:
        star = " ⭐" if d.get("highlighted") else ""
        out.append(f"### {DARK_MARKER} {d['entry_id']} — {d['title']}{star}")
        out.append("")
        if d.get("highlight_reason"):
            out.append(f"> {d['highlight_reason']}")
            out.append("")
        out.append(f"- **Detection mode:** `{d['detection_mode']}`")
        out.append(f"- **How we know:** {d['detection']}")
        if d.get("series_count") is not None:
            out.append(f"- **Series:** {d['series_count']}")
        if d.get("increase_7d") is not None:
            out.append(f"- **Increase over 7d:** {d['increase_7d']}")
        if d.get("absent_over_7d") is not None:
            # Field name kept for schema compatibility; the check is 24h
            # (CONVENTIONS §5).
            out.append(f"- **absent_over_time (24h):** {d['absent_over_7d']}")
        out.append(f"- **What we cannot see:** {d['what_we_cannot_see']}")
        out.append(f"- **Why it matters:** {d['why_it_matters']}")
        out.append(f"- **Fix:** {d['fix']} (`{d['fix_kind']}`)")
        out.append(f"- **Cost of fix:** {d['cost_of_fix']}")
        if d.get("blocked_entry_id"):
            out.append(f"- **Blocks:** `{d['blocked_entry_id']}` has no "
                       f"number because of this. Fixing this unlocks a "
                       f"measurement.")
        out.append("- **Recoverable:** none. Not a point estimate, not a "
                   "range, not a zero.")
        out.append("")
        for c in d.get("caveats") or []:
            out.append(f"  - {c}")
        if d.get("caveats"):
            out.append("")
        for cm in d.get("context_metrics") or []:
            out.append(f"  - Context: {cm['name']} = {cm['value']} — "
                       f"{cm['label']}")
            out.append("")
    if doc.get("not_dark"):
        out.append("### Things that look dark and are not")
        out.append("")
        for nd in doc["not_dark"]:
            out.append(f"- **{nd['what']}** — {nd['why_not_dark']} "
                       f"Correct response: {nd['correct_response']}")
        out.append("")
    return out


def _lines_suppressed(doc: dict) -> list[str]:
    if not doc.get("suppressed"):
        return []
    out = ["## Suppressed", "",
           "The model's preconditions failed, so no number is valid. This is "
           "not a win and it is not a blind spot.", ""]
    for s in doc["suppressed"]:
        out.append(f"- **{s['entry_id']} — {s['title']}**: "
                   f"{s['suppressed_reason']}")
    out.append("")
    return out


def _lines_skipped(doc: dict) -> list[str]:
    if not doc.get("skipped"):
        return []
    out = ["## Skipped", "",
           "Not built this run, so not measured. Nothing about these entries "
           "changed: they did not age, close or reopen. This is not a zero.",
           ""]
    for s in doc["skipped"]:
        out.append(f"- **{s['entry_id']}** (`{s['kind']}`): {s['reason']}")
    out.append("")
    return out


def _lines_not_recorded(doc: dict) -> list[str]:
    missing = doc.get("replies_not_recorded") or []
    if not missing:
        return []
    out = ["## Replies not recorded", "",
           "This run was answered from a snapshot, and these questions have "
           "no saved reply in it. Each is its own result: not an empty reply "
           "and not a zero. The window is not counted as evidence.", ""]
    for m in missing:
        out.append(f"- `{m['label']}` (needed by {m['needed_by']}) at "
                   f"{m['time']}: `{m['query']}`")
    out.append("")
    return out


def _lines_diff(doc: dict) -> list[str]:
    d = doc.get("diff") or {}
    out = ["## Changes since the previous window with data", ""]
    if not d.get("comparable"):
        reason = d.get("comparable_reason") or (
            "no earlier window with data is available in the retention range.")
        out.append(f"**Not comparable.** {reason} "
                   f"A diff against a gap is not a diff.")
        out.append("")
        return out
    out.append(
        f"Compared against `{d['previous_data_window_id']}` — "
        f"{d['windows_between']} window(s) back, with "
        f"{d['gap_windows_between']} gap(s) and "
        f"{d['contaminated_windows_between']} contaminated window(s) in "
        f"between.")
    out.append("")
    if d.get("changes"):
        out.append("| Entry | Unit | Previous | Current | Delta |")
        out.append("|---|---|---|---|---|")
        for c in d["changes"]:
            out.append(
                f"| {c['entry_id']} | `{c['unit']}` "
                f"| {fmt_value(c['previous'], c['unit'])} "
                f"| {fmt_value(c['current'], c['unit'])} "
                f"| {c['delta_pct']:+.2f}% |")
        out.append("")
    for s in d.get("superseded") or []:
        # §12.3: a same-window supersede gets its own paragraph, because it is
        # OUR change and not the cluster's.
        out.append(
            f"**`{s['entry_id']}` was re-measured in this same window "
            f"(`{s['window_id']}`).** Previous value "
            f"{fmt_value(s['old_value'], s['unit'])}, now "
            f"{fmt_value(s['new_value'], s['unit'])}. Reason: "
            f"`{s['superseded_reason']}`. {s.get('note', '')}")
        out.append("")
    for key, label in (("opened", "Opened"), ("closed", "Closed"),
                       ("reopened", "Reopened"), ("went_dark", "Went dark"),
                       ("came_back_from_dark", "Came back from dark")):
        if d.get(key):
            out.append(f"- **{label}:** " + ", ".join(
                x if isinstance(x, str) else x.get("entry_id", str(x))
                for x in d[key]))
    out.append("")
    return out


def _lines_totals(doc: dict) -> list[str]:
    t = doc["totals"]
    out = ["## Totals", ""]
    out.append(f"- Open entries: {t['open_entries']}")
    out.append(f"- Dark entries: {t['dark_entries']}")
    out.append(f"- Suppressed entries: {t['suppressed_entries']}")
    if t.get("skipped_entries"):
        out.append(f"- Skipped entries: {t['skipped_entries']}")
    out.append(f"- Entries by tier: {t['entries_by_tier']}")
    if t.get("sum_usd_per_day_actionable") is not None:
        out.append(f"- Sum of ACTIONABLE $/day: "
                   f"${t['sum_usd_per_day_actionable']:,.2f} — "
                   f"{t['sum_usd_per_day_note']}")
    elif (doc.get("run") or {}).get("mode") == "tokens_and_dollars":
        # No entry has a dollar figure: say so, so the line's absence is
        # never read as $0.
        out.append(f"- Sum of ACTIONABLE $/day: none — {t['sum_usd_per_day_note']}")
    if t.get("sum_tokens_per_day") is not None:
        out.append(f"- Sum of tokens/day: {t['sum_tokens_per_day']:,.0f} — "
                   f"{t['sum_tokens_per_day_note']}")
    out.append(f"- Fully measured entries: {t['fully_measured_entries']} — "
               f"{t['fully_measured_note']}")
    out.append("")
    return out


HOW_TO_READ = """## How to read this

- **Tiers are per unit, not per entry.** The same entry can be `[~]` modeled in
  tokens and `[?]` speculative in dollars, because the dollar bridge runs
  through two constants nobody measured on the pool. The headline unit is
  always the one with the BEST tier, so the report leads with the strongest
  claim rather than the biggest number.
- **Ages are in observation windows, not days.** The header prints the window
  length. A burst of runs in one afternoon is one window.
- **A gap is not a zero.** A window nobody ran, and a window whose telemetry
  was contaminated, both contribute no evidence. Neither is a window where a
  number was low.
- **Idle is not reclaimable.** Where an entry publishes both an idle figure and
  a smaller scale-down figure, the ranking uses the scale-down one. You can
  only bank the pods you actually remove.
- **Dark entries have no number and never will.** That is the design.
- **Every recommended action is applied by a human.** This package is
  read-only and sends no inference requests.
"""


def render(doc: dict) -> str:
    """The §12 report, as one markdown string."""
    lines: list[str] = []
    lines += _lines_header(doc)
    lines += _lines_warnings(doc)
    lines += _lines_ranked(doc)
    lines += _lines_entry_detail(doc)
    lines += _lines_dark(doc)
    lines += _lines_suppressed(doc)
    lines += _lines_skipped(doc)
    lines += _lines_not_recorded(doc)
    lines += _lines_diff(doc)
    lines += _lines_totals(doc)
    lines.append(HOW_TO_READ)
    return "\n".join(lines).rstrip() + "\n"

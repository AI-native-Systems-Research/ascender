"""report.render on hand-made §10 documents, one quiet branch at a time.

The golden tests render whole runs, so most of the report's optional
sections (a thin coverage window, a snapshot run, the diff's "not
comparable" and superseded paragraphs, dark entries with every optional
field) never appear in them. Each test here builds the smallest document
that reaches one of those sections and checks the words a reader sees.
Every value is made up.
"""

from __future__ import annotations

import copy

from detectors.headroom import report


def _rec(value, tier):
    return {"value": value, "tier": tier}


def _entry(**over):
    e = {
        "entry_id": "HR-1", "title": "Idle decode servers", "rank": 1,
        "headline_unit": "tokens/day",
        "recoverable": {"tokens/day": _rec(2_500_000, "modeled")},
        "age_windows": 3, "observed_windows": 2, "judgement": "open",
        "tier_reason": "A counterfactual.", "action_kind": "scale_down",
    }
    e.update(over)
    return e


def _doc(**over):
    d = {
        "run": {"query_end": "2026-01-02T00:00:00Z", "lookback_hours": 24,
                "mode": "tokens_only", "data_trust": "ok",
                "data_trust_reason": "made up", "epp_scope": "pool"},
        "window": {"window_id": "w-1", "window_start": "a", "window_end": "b",
                   "window_hours": 24, "coverage_state": "data",
                   "runs_in_this_window": 1,
                   "coverage": {"sufficient": True, "data_windows": 4,
                                "lookback_windows": 4, "gap_windows": 0,
                                "contaminated_windows": 0}},
        "totals": {"open_entries": 0, "dark_entries": 0,
                   "suppressed_entries": 0, "entries_by_tier": {},
                   "sum_tokens_per_day": None, "fully_measured_entries": 0,
                   "fully_measured_note": "none"},
        "entries": [], "dark": [],
    }
    for k, v in over.items():
        d[k] = v
    return d


def test_fmt_value_and_marker_cover_every_unit():
    assert report.fmt_value(None, "usd/day") == "—"
    assert report.fmt_value(1234.5, "usd/day") == "$1,234.50/day"
    assert report.fmt_value(16_302_000, "tokens/day") == "16.3M tokens/day"
    assert report.fmt_value(500, "gpu_seconds/day") == "500 gpu_seconds/day"
    assert report.fmt_value(1.5, "effective_pods") == "1.50 effective pods"
    assert report.fmt_value(864000, "requests/day") == "864,000 requests/day"
    assert report.fmt_value(0.98, "ratio") == "0.98 ratio"
    assert report.marker(None) == report.DARK_MARKER
    assert report.marker("unknown") == "[?]"


def test_thin_coverage_snapshot_and_traffic_are_said_in_the_header():
    doc = _doc(header={"run_kind": "replay", "snapshot_id": "s-1",
                       "data_day": "2026-01-01",
                       "traffic": {"status": "ok", "pool_id": "p1",
                                   "epps": []}})
    doc["window"]["coverage"].update(sufficient=False, data_windows=1,
                                     gap_windows=3)
    text = report.render(doc)
    assert "**Coverage too thin to judge.** 1 of the last 4 windows" in text
    assert "| Run kind | `replay`, snapshot `s-1`; data day 2026-01-01 |" in text
    assert "`ok` for pool `p1`; EPPs in use: none |" in text
    assert "No open headroom entries in this window." in text
    assert "## Entry detail" not in text

    doc["header"] = {"run_kind": "live", "data_day": "d"}
    assert "| Run kind | `live`; data day d |" in report.render(doc)


def test_warnings_are_printed_as_written():
    doc = _doc(warnings=[{"level": "WARN", "text": "Exactly this."}])
    assert "- **WARN** — Exactly this." in report.render(doc)


def test_ranked_ledger_dollar_cell_and_age_markers():
    entries = [
        _entry(rank=1, entry_id="A", age_bucket="new",
               recoverable={"tokens/day": _rec(10, "measured"),
                            "usd/day": _rec(9.0, "speculative")},
               actionable={"usd/day": _rec(4.0, "speculative")}),
        _entry(rank=2, entry_id="B", age_bucket="stale",
               recoverable={"tokens/day": _rec(10, "measured"),
                            "usd/day": _rec(7.0, "speculative")}),
        _entry(rank=3, entry_id="C", age_bucket="entrenched"),
        _entry(rank=4, entry_id="D", age_bucket="odd"),
        _entry(rank=5, entry_id="E", age_bucket="current"),
    ]
    text = report._lines_ranked(_doc(entries=entries))
    rows = {r.split("|")[2].strip().split(" ")[0]: r for r in text
            if r.startswith("| ") and "—" in r}
    assert "$4.00/day [?] (actionable)" in rows["A"] and "`NEW`" in rows["A"]
    assert "$7.00/day [?] |" in rows["B"] and "`30w+`" in rows["B"]
    assert "nobody has acted on this" in rows["C"]
    assert "`odd`" in rows["D"]
    assert "| 3w |" in rows["E"]


def test_entry_detail_shows_every_optional_block():
    e = _entry(
        recoverable={"tokens/day": _rec(10, "modeled"),
                     "usd/day": _rec(2.0, "speculative")},
        actionable={"note": "Scale-down only.",
                    "usd/day": _rec(1.0, "speculative")},
        arithmetic=[{"expr": "a*b", "substituted": "2*5", "result": 10,
                     "unit": "tokens/day"}],
        assumptions=[{"key": "k", "value": 1, "unit": "u",
                      "confidence": "modeled", "source": "made up"}],
        guards=[{"metric": "m", "state": "ok", "detail": "fine"}],
        caveats=["One caveat."],
        recommended_action="Remove one decode server.",
        how_to_verify="Watch the queue.", verify_query="up == 1")
    text = "\n".join(report._lines_entry_detail(_doc(entries=[e])))
    assert "| `usd/day` | $2.00/day | [?] speculative |" in text
    assert "**Actionable figure.** Scale-down only." in text
    assert "this is what the ranking uses." in text
    assert "Shown work:" in text and "  = 2*5" in text
    assert "- `k` = 1 u [~] — made up" in text
    assert "- `m` — ok: fine" in text
    assert "- One caveat." in text
    assert "applied by a human, never by this tool" in text
    assert "**How to verify:** Watch the queue." in text
    assert "```promql\nup == 1\n```" in text


def test_measured_entry_hides_shown_work_and_actionable_without_dollars():
    e = _entry(recoverable={"tokens/day": _rec(10, "measured")},
               arithmetic=[{"expr": "x", "substituted": "y", "result": 1,
                            "unit": "u"}],
               actionable={"note": "Tokens only."})
    text = "\n".join(report._lines_entry_detail(_doc(entries=[e])))
    assert "Shown work:" not in text
    assert "**Actionable figure.** Tokens only." in text
    assert "ranking uses" not in text
    assert "| Unit | Value | Tier |" not in text


def _dark(entry_id, **over):
    d = {"entry_id": entry_id, "title": f"Dark {entry_id}",
         "detection_mode": "absent", "detection": "No series.",
         "what_we_cannot_see": "x", "why_it_matters": "y", "fix": "z",
         "fix_kind": "config", "cost_of_fix": "low"}
    d.update(over)
    return d


def test_dark_section_puts_the_highlighted_entry_first_with_every_field():
    doc = _doc(dark=[
        _dark("D1"),
        _dark("D2", highlighted=True, highlight_reason="Start here.",
              series_count=0, increase_7d=0, absent_over_7d=1,
              blocked_entry_id="HR-9", caveats=["c1"],
              context_metrics=[{"name": "n", "value": 3, "label": "l"}]),
    ], not_dark=[{"what": "W", "why_not_dark": "Because.",
                  "correct_response": "Ignore."}])
    text = "\n".join(report._lines_dark(doc))
    assert text.index("D2 — Dark D2 ⭐") < text.index("D1 — Dark D1")
    assert "> Start here." in text
    assert "- **Series:** 0" in text
    assert "- **Increase over 7d:** 0" in text
    assert "- **absent_over_time (24h):** 1" in text
    assert "- **Blocks:** `HR-9` has no number" in text
    assert "  - c1" in text and "  - Context: n = 3 — l" in text
    assert "- **W** — Because. Correct response: Ignore." in text
    assert "Series" not in text.split("D1 — Dark D1")[1]


def test_suppressed_skipped_and_not_recorded_sections():
    doc = _doc(
        suppressed=[{"entry_id": "S1", "title": "T", "suppressed_reason": "r"}],
        skipped=[{"entry_id": "K1", "kind": "off", "reason": "turned off"}],
        replies_not_recorded=[{"label": "q1", "needed_by": "HR-1",
                               "time": "t", "query": "up"}])
    text = report.render(doc)
    assert "- **S1 — T**: r" in text
    assert "- **K1** (`off`): turned off" in text
    assert "- `q1` (needed by HR-1) at t: `up`" in text


def test_diff_not_comparable_says_why():
    text = "\n".join(report._lines_diff(_doc()))
    assert "**Not comparable.** no earlier window with data" in text
    text = "\n".join(report._lines_diff(
        _doc(diff={"comparable": False, "comparable_reason": "Gap only."})))
    assert "**Not comparable.** Gap only. A diff against a gap" in text


def test_diff_comparable_lists_changes_supersedes_and_transitions():
    diff = {"comparable": True, "previous_data_window_id": "w-0",
            "windows_between": 1, "gap_windows_between": 0,
            "contaminated_windows_between": 0,
            "changes": [{"entry_id": "HR-1", "unit": "usd/day",
                         "previous": 2.0, "current": 3.0, "delta_pct": 50}],
            "superseded": [{"entry_id": "HR-2", "window_id": "w-1",
                            "unit": "usd/day", "old_value": 1.0,
                            "new_value": 2.0, "superseded_reason": "fix"}],
            "opened": ["HR-3"], "went_dark": [{"entry_id": "HR-4"}],
            "closed": [], "reopened": [{"other": 1}]}
    text = "\n".join(report._lines_diff(_doc(diff=diff)))
    assert "Compared against `w-0` — 1 window(s) back" in text
    assert "| HR-1 | `usd/day` | $2.00/day | $3.00/day | +50.00% |" in text
    assert "re-measured in this same window (`w-1`)" in text
    assert "Reason: `fix`. " in text
    assert "- **Opened:** HR-3" in text
    assert "- **Went dark:** HR-4" in text
    assert "- **Reopened:** {'other': 1}" in text
    assert "Closed" not in text


def test_totals_print_skipped_and_token_sums():
    doc = _doc()
    doc["totals"] = copy.deepcopy(doc["totals"])
    doc["totals"].update(skipped_entries=2, sum_tokens_per_day=1234.0,
                         sum_tokens_per_day_note="modeled",
                         sum_usd_per_day_actionable=5.5,
                         sum_usd_per_day_note="speculative")
    text = "\n".join(report._lines_totals(doc))
    assert "- Skipped entries: 2" in text
    assert "- Sum of tokens/day: 1,234 — modeled" in text
    assert "- Sum of ACTIONABLE $/day: $5.50 — speculative" in text

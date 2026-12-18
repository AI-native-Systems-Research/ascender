"""The run-cost record and `ascender map --costs` (findings guide design,
owner 2026-11-25, "The cost limit" and "Recording costs").

guide/run-costs.jsonl is the reference for the cost limit, never the limit
itself: these tests hold that the record is read and written as its line
format says, that a missing value is "not known" (never zero), that the
limit check reads a plan's estimate the careful way (a part it cannot read
asks), and that `--costs` writes nothing and sets no limit. Only you set
the limit, in cluster.yaml.

Made-up workspaces in tmp_path only. No map code is called here (build
step 1's map has its own tests).
"""
from __future__ import annotations

import ast
import hashlib
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from ascender import cli, guide

ROOT = Path(__file__).resolve().parents[1]
GUIDE_SRC = ROOT / "ascender" / "guide.py"

T0 = datetime(2026, 11, 1, 10, 0, 0, tzinfo=timezone.utc)
AT = "2026-11-25T00:00:00Z"


def _t(minutes: float) -> str:
    return (T0 + timedelta(minutes=minutes)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _line(inv_id: str = "inv-1", *, case_id: str = "case-a", kind: str = "spotlights-static",
          estimate: object = "30 min", took_min: float | None = 30,
          dollars: object = None, tokens: object = None, state: str = "completed") -> dict:
    return guide.run_cost_line(
        case_id=case_id, kind=kind, inv_id=inv_id, state=state, estimate_text=estimate,
        started_at=_t(0) if took_min is not None else None,
        ended_at=_t(took_min) if took_min is not None else None,
        dollars=dollars, tokens=tokens, recorded_by="test", at=AT)


def _tree(root: Path) -> dict:
    """Every directory, file (with a hash of its bytes) and symlink under
    root, so a test can tell that nothing was written."""
    out: dict = {}
    for dirpath, dirnames, filenames in os.walk(root, followlinks=False):
        d = Path(dirpath)
        out[("d", str(d.relative_to(root)))] = None
        for name in dirnames + filenames:
            p = d / name
            rel = str(p.relative_to(root))
            if p.is_symlink():
                out[("l", rel)] = os.readlink(p)
            elif p.is_file():
                out[("f", rel)] = hashlib.sha256(p.read_bytes()).hexdigest()
    return out


def _run(argv: list[str], capsys) -> tuple[int, str]:
    rc = cli.main(argv)
    return rc, capsys.readouterr().out


# --------------------------------------------------------------------------- #
# 1. parse_estimate
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("text, hours, dollars", [
    ("about 2 h, ~$6", 2.0, 6.0),
    ("1 h 30 min", 1.5, guide.NOT_KNOWN),
    ("40 min", 40 / 60, guide.NOT_KNOWN),
    ("2-3 h, $5-8", 3.0, 8.0),
    ("6 dollars", guide.NOT_KNOWN, 6.0),
    ("$6", guide.NOT_KNOWN, 6.0),
])
def test_parse_estimate_reads_a_figure_given_once(text, hours, dollars):
    est = guide.parse_estimate(text)
    if hours == guide.NOT_KNOWN:
        assert est["hours"] == guide.NOT_KNOWN
    else:
        assert est["hours"] == pytest.approx(hours)
    if dollars == guide.NOT_KNOWN:
        assert est["dollars"] == guide.NOT_KNOWN
    else:
        assert est["dollars"] == pytest.approx(dollars)


def test_parse_estimate_a_range_counts_as_its_top():
    est = guide.parse_estimate("2-3 h, $5-8")
    assert est["hours"] == 3.0 and est["dollars"] == 8.0


@pytest.mark.parametrize("text", [
    "none: rung 1",
    "14 GPU-hours",
    "2 h per launch, 3 launches: 6 h",
    "5 M tokens",
    None,
    "",
])
def test_parse_estimate_not_known_time(text):
    """Anything the check cannot read once is "not known", so the check asks."""
    assert guide.parse_estimate(text)["hours"] == guide.NOT_KNOWN


@pytest.mark.parametrize("text", [
    "none: rung 1", "14 GPU-hours", "$5 for the first, $8 for the second", "5 M tokens",
    None, "",
])
def test_parse_estimate_not_known_cost(text):
    assert guide.parse_estimate(text)["dollars"] == guide.NOT_KNOWN


@pytest.mark.parametrize("text, part", [
    # Part of a bigger number: read alone, it would be far too small.
    ("about 2 h, ~$1,200", "dollars"),
    ("about 2,000 dollars, 1 h", "dollars"),
    ("1,000 minutes, $2", "hours"),
    ("1,000 minutes, 2 h", "hours"),
    ("$5k, about 1 h", "dollars"),
    ("2 h, $1.2 M", "dollars"),
    ("about 2 thousand dollars", "dollars"),
    ("1,5 h", "hours"),
    # A rate or a product is not a total.
    ("30 min per arm, 12 arms", "hours"),
    ("$2 per hour", "dollars"),
    ("12 arms at 5 min each, $3", "hours"),
    ("12 arms at 5 min each, $3", "dollars"),
    ("$6/h, 1 h", "dollars"),
    ("$6/h, 1 h", "hours"),
    ("12 x 30 min", "hours"),
])
def test_parse_estimate_never_reads_a_small_figure_for_a_big_one(text, part):
    """A misread here would let a costly run start with no go under build
    step 2's cost limit, so each is "not known" and the check asks (step 1
    review)."""
    assert guide.parse_estimate(text)[part] == guide.NOT_KNOWN


def test_parse_estimate_still_reads_plain_totals_beside_these():
    assert guide.parse_estimate("about 2 h, ~$1,200")["hours"] == 2.0
    assert guide.parse_estimate("about 2 h / ~$6") == {"text": "about 2 h / ~$6",
                                                       "hours": 2.0, "dollars": 6.0}
    assert guide.parse_estimate("about 1.5 h, $3.50")["dollars"] == 3.5


def test_would_allow_never_lets_a_misread_big_cost_through():
    rows = [_line("K", estimate="about 2,000 dollars, 1 h", took_min=60),
            _line("L", estimate="1,000 minutes, $2", took_min=60),
            _line("M", estimate="$5k, about 1 h", took_min=60)]
    w = guide.would_allow(rows, hours=1, dollars=5)
    assert (w["let_through"], w["asked"], w["no_estimate"]) == (0, 3, 3)


def test_parse_estimate_tokens_are_never_minutes():
    est = guide.parse_estimate("5 M tokens")
    assert est == {"text": "5 M tokens", "hours": guide.NOT_KNOWN,
                   "dollars": guide.NOT_KNOWN}


def test_parse_estimate_keeps_the_text_as_written():
    assert guide.parse_estimate("about 2 h, ~$6")["text"] == "about 2 h, ~$6"
    assert guide.parse_estimate("2 h per launch, 3 launches: 6 h")["text"] == \
        "2 h per launch, 3 launches: 6 h"
    assert guide.parse_estimate("")["text"] is None
    assert guide.parse_estimate(None)["text"] is None
    assert guide.parse_estimate("   ")["text"] is None


# --------------------------------------------------------------------------- #
# 2. run_cost_line
# --------------------------------------------------------------------------- #


def test_run_cost_line_has_every_key():
    row = _line(estimate="about 1 h, $4", took_min=90, dollars=3.5, tokens=120000)
    assert set(row) == set(guide.COST_KEYS)
    assert row["schema"] == guide.COST_SCHEMA == "run-cost/1"
    assert row["case_id"] == "case-a" and row["kind"] == "spotlights-static"
    assert row["inv_id"] == "inv-1" and row["state"] == "completed"
    assert row["recorded_at"] == AT and row["recorded_by"] == "test"
    assert row["estimate"] == {"text": "about 1 h, $4", "hours": 1.0, "dollars": 4.0}
    assert row["took"]["started_at"] == _t(0)
    assert row["took"]["ended_at"] == _t(90)
    assert row["took"]["hours"] == pytest.approx(1.5)
    assert row["took"]["dollars"] == 3.5
    assert row["took"]["tokens"] == 120000
    json.dumps(row, allow_nan=False)     # one plain JSON object


def test_run_cost_line_wall_time_is_from_start_to_end():
    row = guide.run_cost_line(case_id="c", kind="blis", inv_id="i", state="failed",
                              estimate_text=None, started_at="2026-11-01T10:00:00Z",
                              ended_at="2026-11-01T10:40:00Z", recorded_by="test")
    assert row["took"]["hours"] == pytest.approx(40 / 60)
    assert row["recorded_at"]               # set when not given


@pytest.mark.parametrize("start, end", [
    (None, "2026-11-01T10:40:00Z"),
    ("2026-11-01T10:00:00Z", None),
    ("", "2026-11-01T10:40:00Z"),
    ("yesterday", "2026-11-01T10:40:00Z"),
    ("2026-11-01T10:00:00Z", "not a time"),
    ("2026-11-01T10:40:00Z", "2026-11-01T10:00:00Z"),     # the end before the start
])
def test_run_cost_line_wall_time_not_known(start, end):
    row = guide.run_cost_line(case_id="c", kind="spotlights-static", inv_id="i", state="completed",
                              estimate_text="1 h", started_at=start, ended_at=end,
                              recorded_by="test", at=AT)
    assert row["took"]["hours"] == guide.NOT_KNOWN
    assert row["took"]["started_at"] == start and row["took"]["ended_at"] == end


@pytest.mark.parametrize("value", [None, True, False, "5", "$5", [5], {"usd": 5}])
def test_run_cost_line_dollars_and_tokens_only_as_numbers(value):
    row = _line(dollars=value, tokens=value)
    assert row["took"]["dollars"] == guide.NOT_KNOWN
    assert row["took"]["tokens"] == guide.NOT_KNOWN


def test_run_cost_line_zero_is_a_real_number():
    row = _line(dollars=0, tokens=0.0)
    assert row["took"]["dollars"] == 0 and row["took"]["tokens"] == 0.0


@pytest.mark.parametrize("field", ["case_id", "kind", "inv_id", "state", "recorded_by"])
@pytest.mark.parametrize("empty", ["", "   ", None])
def test_run_cost_line_needs_each_name(field, empty):
    kw = dict(case_id="c", kind="spotlights-static", inv_id="i", state="completed", estimate_text="1 h",
              started_at=_t(0), ended_at=_t(60), recorded_by="test", at=AT)
    kw[field] = empty
    with pytest.raises(guide.GuideError, match=field):
        guide.run_cost_line(**kw)


# --------------------------------------------------------------------------- #
# 3. append_run_cost
# --------------------------------------------------------------------------- #


def test_append_run_cost_once_per_run(tmp_path):
    p = guide.run_costs_path(tmp_path)
    assert p == tmp_path / "guide" / "run-costs.jsonl"
    assert guide.append_run_cost(tmp_path, _line("inv-1")) is True
    first = p.read_bytes()
    assert first.endswith(b"\n") and first.count(b"\n") == 1

    # The same run again: not added, the file is byte for byte the same.
    assert guide.append_run_cost(tmp_path, _line("inv-1", took_min=99)) is False
    assert p.read_bytes() == first

    # Another run of the same finding: a second line.
    assert guide.append_run_cost(tmp_path, _line("inv-2")) is True
    rows = guide.read_run_costs(tmp_path)
    assert [r["inv_id"] for r in rows] == ["inv-1", "inv-2"]
    # The same inv_id on another finding is another run.
    assert guide.append_run_cost(tmp_path, _line("inv-1", case_id="case-b")) is True
    assert len(guide.read_run_costs(tmp_path)) == 3


def test_append_run_cost_each_line_is_one_json_object(tmp_path):
    for i in range(3):
        guide.append_run_cost(tmp_path, _line(f"inv-{i}", dollars=i, tokens=i * 10))
    lines = guide.run_costs_path(tmp_path).read_text(encoding="utf-8").split("\n")
    assert lines[-1] == ""                      # ends with a newline
    for text in lines[:-1]:
        row = json.loads(text)
        assert isinstance(row, dict) and set(row) == set(guide.COST_KEYS)


def test_append_run_cost_after_a_last_line_with_no_newline(tmp_path):
    p = guide.run_costs_path(tmp_path)
    p.parent.mkdir(parents=True)
    old = json.dumps(_line("inv-1"), sort_keys=True)
    p.write_text(old, encoding="utf-8")          # no newline at the end
    assert guide.append_run_cost(tmp_path, _line("inv-2")) is True
    text = p.read_text(encoding="utf-8")
    assert text.startswith(old + "\n") and text.endswith("\n")
    assert [r["inv_id"] for r in guide.read_run_costs(tmp_path)] == ["inv-1", "inv-2"]


@pytest.mark.parametrize("bad", [
    {},
    {"schema": "run-cost/2"},
    "not a dict",
    {k: v for k, v in _line().items() if k != "took"},
    {**_line(), "estimate": "30 min"},
    {**_line(), "took": None},
])
def test_append_run_cost_refuses_a_bad_line_and_writes_nothing(tmp_path, bad):
    before = _tree(tmp_path)
    with pytest.raises(guide.GuideError):
        guide.append_run_cost(tmp_path, bad)
    assert _tree(tmp_path) == before
    assert not (tmp_path / "guide").exists()


# --------------------------------------------------------------------------- #
# 4. read_run_costs
# --------------------------------------------------------------------------- #


def test_read_run_costs_with_no_file_creates_nothing(tmp_path):
    before = _tree(tmp_path)
    problems: list[str] = []
    assert guide.read_run_costs(tmp_path, problems) == []
    assert problems == []
    assert not (tmp_path / "guide").exists()
    assert _tree(tmp_path) == before


def test_read_run_costs_leaves_out_bad_lines_and_names_them(tmp_path):
    p = guide.run_costs_path(tmp_path)
    p.parent.mkdir(parents=True)
    good1, good2 = _line("inv-1"), _line("inv-2")
    no_took = {k: v for k, v in _line("inv-3").items() if k != "took"}
    lines = [
        json.dumps(good1),                                   # 1
        "{not json",                                         # 2
        json.dumps({**_line("inv-4"), "schema": "other/1"}),  # 3
        json.dumps(no_took),                                 # 4
        json.dumps({**_line("inv-5"), "estimate": "30 min"}),  # 5
        "",                                                  # 6: blank, skipped quietly
        json.dumps([1, 2]),                                  # 7
        json.dumps(good2),                                   # 8
    ]
    p.write_text("\n".join(lines) + "\n", encoding="utf-8")
    before = _tree(tmp_path)
    problems: list[str] = []
    rows = guide.read_run_costs(tmp_path, problems)
    assert [r["inv_id"] for r in rows] == ["inv-1", "inv-2"]
    assert len(problems) == 5
    for n, word in ((2, "not JSON"), (3, "run-cost/1"), (4, "took"), (5, "object"),
                    (7, "run-cost/1")):
        assert any(f"line {n}:" in x and word in x for x in problems), (n, problems)
    assert not any("line 6:" in x for x in problems)
    # Without `problems`, the same rows, quietly.
    assert guide.read_run_costs(tmp_path) == rows
    assert _tree(tmp_path) == before


def test_read_run_costs_does_not_read_a_symlink(tmp_path):
    elsewhere = tmp_path / "elsewhere.jsonl"
    elsewhere.write_text(json.dumps(_line()) + "\n", encoding="utf-8")
    ws = tmp_path / "ws"
    (ws / "guide").mkdir(parents=True)
    guide.run_costs_path(ws).symlink_to(elsewhere)
    problems: list[str] = []
    assert guide.read_run_costs(ws, problems) == []


def test_append_run_cost_refuses_a_symlinked_file(tmp_path):
    """The reader skips a link, so the writer must not write through one
    (or replace it): it refuses, and the link and its target stay."""
    elsewhere = tmp_path / "elsewhere.jsonl"
    elsewhere.write_text(json.dumps(_line()) + "\n", encoding="utf-8")
    ws = tmp_path / "ws"
    (ws / "guide").mkdir(parents=True)
    guide.run_costs_path(ws).symlink_to(elsewhere)
    before = _tree(tmp_path)
    with pytest.raises(guide.GuideError, match="symlink"):
        guide.append_run_cost(ws, _line("inv-2"))
    assert _tree(tmp_path) == before


# --------------------------------------------------------------------------- #
# 5. cost_summary
# --------------------------------------------------------------------------- #


def test_cost_summary():
    rows = [
        _line("i1", kind="spotlights-static", estimate="1 h", took_min=30, dollars=4),     # ratio 0.5
        _line("i2", kind="spotlights-static", estimate="1 h, $5", took_min=60, dollars=6,
              tokens=1000),                                                 # ratio 1.0
        _line("i3", kind="blis", estimate="none", took_min=120),             # no compare
        _line("i4", kind="spotlights-static", estimate="2 h", took_min=None),             # took not known
    ]
    s = guide.cost_summary(rows)
    assert s["runs"] == 4
    assert s["kinds"] == {"blis": 1, "spotlights-static": 3}
    assert s["typical_hours"] == pytest.approx(1.0)       # median of 0.5, 1, 2
    assert s["hours_known"] == 3
    assert s["typical_dollars"] == pytest.approx(5.0)     # median of 4, 6
    assert s["dollars_known"] == 2
    assert s["typical_tokens"] == 1000 and s["tokens_known"] == 1
    assert s["hours_off"] == pytest.approx(-0.25)         # median(0.5, 1.0) - 1
    assert s["hours_off_runs"] == 2
    assert s["dollars_off"] == pytest.approx(0.2)         # 6 / 5 - 1
    assert s["dollars_off_runs"] == 1


def test_cost_summary_none_when_nothing_compares():
    rows = [_line("i1", estimate="none: rung 1", took_min=30),
            _line("i2", estimate="30 min", took_min=None)]
    s = guide.cost_summary(rows)
    assert s["hours_off"] is None and s["hours_off_runs"] == 0
    assert s["dollars_off"] is None and s["dollars_off_runs"] == 0
    assert s["typical_dollars"] is None and s["dollars_known"] == 0


def test_cost_summary_of_nothing():
    s = guide.cost_summary([])
    assert s["runs"] == 0 and s["kinds"] == {}
    assert s["typical_hours"] is None and s["hours_off"] is None


# --------------------------------------------------------------------------- #
# 6. would_allow
# --------------------------------------------------------------------------- #


def _five_rows() -> list[dict]:
    return [
        _line("A", estimate="about 30 min, $2", took_min=20, dollars=1),
        _line("B", estimate="2 h, $3", took_min=100, dollars=3),
        _line("C", estimate="40 min, $10", took_min=40, dollars=9),
        _line("D", estimate="45 min", took_min=50),
        _line("E", estimate="none: rung 1", took_min=10),
    ]


def test_would_allow_hours_only():
    w = guide.would_allow(_five_rows(), hours=1)
    assert w["limit"] == {"hours": 1, "dollars": None}
    assert (w["runs"], w["let_through"], w["asked"], w["no_estimate"]) == (5, 3, 2, 1)


def test_would_allow_dollars_only():
    w = guide.would_allow(_five_rows(), dollars=5)
    assert (w["runs"], w["let_through"], w["asked"], w["no_estimate"]) == (5, 2, 3, 2)


def test_would_allow_both_and_over_either_part_asks():
    w = guide.would_allow(_five_rows(), hours=1, dollars=5)
    # A passes; B is over on time, C over on cost; D has no cost, E no time.
    assert (w["runs"], w["let_through"], w["asked"], w["no_estimate"]) == (5, 1, 4, 2)


def test_would_allow_a_part_the_estimate_lacks_asks():
    rows = [_line("D", estimate="10 min", took_min=10)]
    w = guide.would_allow(rows, hours=1, dollars=5)
    assert w["let_through"] == 0 and w["asked"] == 1 and w["no_estimate"] == 1
    # The same run with a time limit only goes through.
    assert guide.would_allow(rows, hours=1)["let_through"] == 1


def test_would_allow_a_run_over_on_one_part_is_not_counted_as_no_estimate():
    """A run over on time asks for that; it is not one that "had no
    estimate", even when the estimate gives no cost (lead's fix, step 1)."""
    rows = [_line("D", estimate="about 3 h", took_min=180)]
    w = guide.would_allow(rows, hours=1, dollars=5)
    assert (w["let_through"], w["asked"], w["no_estimate"]) == (0, 1, 0)


def test_would_allow_exactly_at_the_limit_passes():
    rows = [_line("X", estimate="1 h, $5", took_min=60, dollars=5)]
    w = guide.would_allow(rows, hours=1, dollars=5)
    assert w["let_through"] == 1 and w["asked"] == 0 and w["over_in_fact"] == 0


def test_would_allow_counts_runs_let_through_that_really_took_more():
    rows = [
        _line("A", estimate="30 min, $2", took_min=70, dollars=1),   # through, over in time
        _line("B", estimate="30 min, $2", took_min=20, dollars=8),   # through, over in cost
        _line("C", estimate="30 min, $2", took_min=20, dollars=1),   # through, under
        _line("D", estimate="3 h, $2", took_min=500, dollars=1),     # asked: not counted
        _line("E", estimate="30 min, $2", took_min=None),            # took not known
    ]
    w = guide.would_allow(rows, hours=1, dollars=5)
    assert w["let_through"] == 4 and w["over_in_fact"] == 2
    # A dollar-only limit does not count time.
    assert guide.would_allow(rows, dollars=5)["over_in_fact"] == 1


def test_would_allow_needs_a_limit():
    with pytest.raises(guide.GuideError):
        guide.would_allow(_five_rows())
    with pytest.raises(guide.GuideError):
        guide.would_allow([], hours=None, dollars=None)


# --------------------------------------------------------------------------- #
# 7. cost_history_line (the go card's one line)
# --------------------------------------------------------------------------- #


def _six_rows() -> list[dict]:
    # took (min) and estimate (min): ratios 1.2, 1.2, 1.0, 1.6, 1.2, 1.8.
    # Typical time: median(24, 36, 40, 40, 60, 72) = 40 min.
    # Off: median ratio 1.2, so the estimates ran 20% low.
    pairs = [(24, 20), (36, 30), (40, 40), (40, 25), (60, 50), (72, 40)]
    return [_line(f"inv-{i}", estimate=f"{est} min", took_min=took)
            for i, (took, est) in enumerate(pairs)]


def test_cost_history_line_reads_as_the_design_says():
    assert guide.cost_history_line(_six_rows()) == \
        "past 6 runs: typical 40 min; estimates ran 20% low"


def test_cost_history_line_with_no_runs():
    assert guide.cost_history_line([]) == "no past simulator runs recorded yet"


def test_cost_history_line_one_run():
    line = guide.cost_history_line([_line(estimate="1 h", took_min=60)])
    assert line == "past 1 run: typical 1 h; estimates were about right"


def test_cost_history_line_adds_known_dollars():
    rows = [_line("a", estimate="1 h", took_min=60, dollars=4),
            _line("b", estimate="1 h", took_min=60, dollars=6)]
    assert guide.cost_history_line(rows) == \
        "past 2 runs: typical 1 h, $5; estimates were about right"


def test_cost_history_line_within_five_percent_is_about_right():
    rows = [_line("a", estimate="100 min", took_min=104)]
    assert guide.cost_history_line(rows).endswith("; estimates were about right")


def test_cost_history_line_estimates_ran_high():
    rows = [_line("a", estimate="1 h", took_min=45)]
    assert guide.cost_history_line(rows) == "past 1 run: typical 45 min; estimates ran 25% high"


def test_cost_history_line_with_nothing_to_compare():
    rows = [_line("a", estimate="none", took_min=45)]
    assert guide.cost_history_line(rows) == "past 1 run: typical 45 min; no estimate to compare"


# --------------------------------------------------------------------------- #
# 8. duration_text and limit_text
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("hours, text", [
    (40 / 60, "40 min"), (1, "1 h"), (1.0, "1 h"), (2.5, "2.5 h"), (10, "10 h"),
    (0, "0 min"), (guide.NOT_KNOWN, "not known"), (None, "not known"), (True, "not known"),
    ("1", "not known"),
])
def test_duration_text(hours, text):
    assert guide.duration_text(hours) == text


def test_limit_text():
    assert guide.limit_text(1, 5) == "1 h / $5"
    assert guide.limit_text(1.0, 5.0) == "1 h / $5"
    assert guide.limit_text(0.5, None) == "30 min"
    assert guide.limit_text(None, 5) == "$5"
    assert guide.limit_text(None, 2.5) == "$2.50"


# --------------------------------------------------------------------------- #
# 9. The CLI: `ascender map --costs`
# --------------------------------------------------------------------------- #


@pytest.fixture
def ws_with_runs(tmp_path) -> Path:
    ws = tmp_path / "ws"
    ws.mkdir()
    for row in _five_rows():
        guide.append_run_cost(ws, row)
    return ws


def test_cli_costs_prints_the_summary_and_sets_no_limit(ws_with_runs, capsys):
    before = _tree(ws_with_runs)
    rc, out = _run(["map", "--workspace", str(ws_with_runs), "--costs"], capsys)
    assert rc == 0
    assert "Simulator runs recorded (guide/run-costs.jsonl): 5" in out
    assert "Typical time:" in out and "Typical cost:" in out
    assert "Time estimates:" in out and "By kind: spotlights-static 5." in out
    assert "Nothing here sets one." in out
    assert "would have skipped" not in out
    assert _tree(ws_with_runs) == before


def test_cli_costs_with_a_limit_says_what_it_would_let_through(ws_with_runs, capsys):
    before = _tree(ws_with_runs)
    rc, out = _run(["map", "--workspace", str(ws_with_runs), "--costs",
                    "--limit-hours", "1", "--limit-dollars", "5"], capsys)
    assert rc == 0
    assert "A 1 h / $5 limit would have skipped the go on 1 of 5" in out
    assert "2 had no estimate, so they would ask" in out
    assert "This sets no limit. Only you do, in cluster.yaml (by hand, or with your go through `ascender cluster change`)." in out
    assert _tree(ws_with_runs) == before


def test_cli_costs_with_no_runs(tmp_path, capsys):
    ws = tmp_path / "ws"
    ws.mkdir()
    before = _tree(ws)
    rc, out = _run(["map", "--workspace", str(ws), "--costs"], capsys)
    assert rc == 0
    assert "Simulator runs recorded (guide/run-costs.jsonl): 0" in out
    assert "No simulator run is recorded yet." in out
    rc, out = _run(["map", "--workspace", str(ws), "--costs", "--limit-hours", "1"], capsys)
    assert rc == 0
    assert "No run is recorded yet" in out
    assert "This sets no limit. Only you do, in cluster.yaml (by hand, or with your go through `ascender cluster change`)." in out
    assert _tree(ws) == before
    assert not (ws / "guide").exists()


def test_cli_costs_names_bad_lines(ws_with_runs, capsys):
    p = guide.run_costs_path(ws_with_runs)
    p.write_text(p.read_text(encoding="utf-8") + "{oops\n", encoding="utf-8")
    before = _tree(ws_with_runs)
    rc, out = _run(["map", "--workspace", str(ws_with_runs), "--costs"], capsys)
    assert rc == 0
    assert "problem: run-costs.jsonl line 6: not JSON; left out" in out
    assert _tree(ws_with_runs) == before


def test_cli_costs_json(ws_with_runs, capsys):
    before = _tree(ws_with_runs)
    rc, out = _run(["map", "--workspace", str(ws_with_runs), "--costs", "--json"], capsys)
    assert rc == 0
    doc = json.loads(out)
    assert set(doc) == {"summary", "rows", "history_line"}
    assert doc["summary"]["runs"] == 5
    assert [r["inv_id"] for r in doc["rows"]] == ["A", "B", "C", "D", "E"]
    assert doc["history_line"] == guide.cost_history_line(guide.read_run_costs(ws_with_runs))

    rc, out = _run(["map", "--workspace", str(ws_with_runs), "--costs", "--json",
                    "--limit-hours", "1", "--limit-dollars", "5"], capsys)
    assert rc == 0
    doc = json.loads(out)
    assert set(doc) == {"summary", "rows", "history_line", "would_allow"}
    assert doc["would_allow"]["limit"] == {"hours": 1.0, "dollars": 5.0}
    assert doc["would_allow"]["let_through"] == 1 and doc["would_allow"]["runs"] == 5
    assert _tree(ws_with_runs) == before


def test_cli_costs_json_on_an_empty_workspace(tmp_path, capsys):
    before = _tree(tmp_path)
    rc, out = _run(["map", "--workspace", str(tmp_path), "--costs", "--json",
                    "--limit-dollars", "5"], capsys)
    assert rc == 0
    doc = json.loads(out)
    assert doc["summary"]["runs"] == 0 and doc["rows"] == []
    assert doc["history_line"] == "no past simulator runs recorded yet"
    assert doc["would_allow"]["runs"] == 0 and doc["would_allow"]["let_through"] == 0
    assert _tree(tmp_path) == before


@pytest.mark.parametrize("flags", [["--limit-hours", "1"], ["--limit-dollars", "5"],
                                   ["--limit-hours", "1", "--json"]])
def test_cli_limit_flags_need_costs(tmp_path, capsys, flags):
    before = _tree(tmp_path)
    rc, out = _run(["map", "--workspace", str(tmp_path)] + flags, capsys)
    assert rc == 2
    assert out.startswith("STOPPED")
    assert _tree(tmp_path) == before


# --------------------------------------------------------------------------- #
# 10. The cost code never sets a limit
# --------------------------------------------------------------------------- #

_WRITE_CALLS = {"write_text", "write_bytes", "open", "atomic_write_text", "atomic_write_bytes",
                "atomic_write_json", "dump", "safe_dump", "replace", "rename", "mkdir",
                "touch"}


def test_guide_never_sets_the_cost_limit():
    """Only the owner sets the limit, in cluster.yaml (owner, 2026-11-25).
    guide.py may name cluster.yaml in text it shows, but never writes it or
    names the limit's key."""
    src = GUIDE_SRC.read_text(encoding="utf-8")
    assert "free_run_limit" not in src
    tree = ast.parse(src)
    for node in ast.walk(tree):
        # cluster.yaml shows only in prose, never as a path.
        if isinstance(node, ast.Constant) and isinstance(node.value, str) \
                and "cluster.yaml" in node.value:
            assert " " in node.value.strip(), f"line {node.lineno}: {node.value!r}"
        if isinstance(node, ast.Call):
            f = node.func
            name = f.attr if isinstance(f, ast.Attribute) else getattr(f, "id", None)
            if name not in _WRITE_CALLS:
                continue
            for sub in ast.walk(node):
                if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
                    assert "cluster" not in sub.value, f"line {node.lineno}: writes {sub.value!r}"
                if isinstance(sub, ast.Name):
                    assert "cluster" not in sub.id.lower(), f"line {node.lineno}: {sub.id}"

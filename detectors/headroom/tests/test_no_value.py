"""A question answered with no number skips only the entry that needs it (#635).

HL-004 needs the average prompt length, a sum over a count. On a day that
counted no prompts Prometheus answers NaN, which is missing, never a number.
The run's other entries do not need it, so they still go in the report.
"""
from __future__ import annotations

import json
import sqlite3

import pytest

from detectors.headroom import promql
from detectors.headroom.errors import QueryError

from .test_golden import _run, wired  # noqa: F401 - a fixture

HL004 = "HL-004-nixl-expiry"
AVERAGE = "Q5_avg_prompt_tokens"


def _answer(monkeypatch, fixture, name, result):
    """Every question as in the golden day, but `name` gets this reply body."""
    real = fixture.query_fn

    def ask(label, pql, window, at=None):
        if label == name:
            return promql._parse(label, pql, window, {
                "status": "success", "data": {"resultType": "vector", "result": result}})
        return real(label, pql, window, at)

    monkeypatch.setattr(promql, "instant_query", ask)


@pytest.mark.parametrize("result", [[{"metric": {}, "value": [0, "NaN"]}], []],
                         ids=["NaN", "empty"])
def test_a_missing_average_skips_only_its_own_entry(wired, monkeypatch, result):  # noqa: F811
    fixture, state_dir = wired
    _, whole = _run(state_dir)
    others = {e["entry_id"]: e["recoverable"] for e in whole["entries"]
              if e["entry_id"] != HL004}
    assert others

    _answer(monkeypatch, fixture, AVERAGE, result)
    code, doc = _run(state_dir)

    assert code == 0
    assert {e["entry_id"]: e["recoverable"] for e in doc["entries"]} == others
    assert [(s["entry_id"], s["kind"]) for s in doc["skipped"]] == [(HL004, "no_value")]
    assert AVERAGE in doc["skipped"][0]["reason"]
    assert [w["level"] for w in doc["warnings"] if w["code"] == "entry_skipped"] == ["warn"]
    json.dumps(doc, allow_nan=False)


def test_the_skipped_entry_gets_no_row(wired, monkeypatch):  # noqa: F811
    fixture, state_dir = wired
    _answer(monkeypatch, fixture, AVERAGE, [{"metric": {}, "value": [0, "NaN"]}])
    assert _run(state_dir)[0] == 0
    conn = sqlite3.connect(str(state_dir / "headroom_state.db"))
    try:
        rows = [conn.execute(f"SELECT COUNT(*) FROM {t} WHERE entry_id = ?",
                             (HL004,)).fetchone()[0] for t in ("measurement", "entry_state")]
    finally:
        conn.close()
    assert rows == [0, 0]


def test_a_question_that_fails_still_stops_the_run(wired, monkeypatch, capsys):  # noqa: F811
    """Only a reply with no number skips an entry. A query that failed (an
    HTTP error) says nothing about the pool, so no report is written."""
    fixture, state_dir = wired
    real = fixture.query_fn

    def ask(label, pql, window, at=None):
        if label == AVERAGE:
            raise QueryError("made-up HTTP 500")
        return real(label, pql, window, at)

    monkeypatch.setattr(promql, "instant_query", ask)
    code, _doc = _run(state_dir)
    assert code == 4
    assert "QUERY FAILED: made-up HTTP 500" in capsys.readouterr().err

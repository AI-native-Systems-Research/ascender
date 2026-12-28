"""`headroom diff A B` compares two stored windows.

It reads the two run files under the state folder's runs/ and nothing
else: no database, no Prometheus, no writes. It refuses a window whose
coverage is not 'data', and two windows of different lengths. For entries
in both windows it reports the change in the newer window's headline unit,
and it lists the entries opened, closed and dark in each. Made-up windows.
"""
from __future__ import annotations

import json
from pathlib import Path

from detectors.headroom import headroom
from detectors.headroom import state_names as sn

WA = "W24-20261110"
WB = "W24-20261112"


def _entry(eid: str, unit: str, value: float, tier: str = "measured",
           headline: str | None = None) -> dict:
    return {"entry_id": eid, "headline_unit": headline or unit,
            "recoverable": {unit: {"value": value, "tier": tier}}}


def _window(wid: str, index: int, *, hours: int = 24, state: str = "data",
            entries: list | None = None, dark: list | None = None) -> dict:
    return {"window": {"window_id": wid, "window_index": index,
                       "window_hours": hours, "coverage_state": state},
            "entries": entries or [],
            "dark": [{"entry_id": d} for d in (dark or [])]}


def _store(state: Path, wid: str, doc: dict, *, old_name: bool = False) -> None:
    runs = state / sn.RUNS
    runs.mkdir(parents=True, exist_ok=True)
    name = (f"{sn.OLD_RUN_PREFIX}{wid}.json" if old_name
            else sn.run_file_name(wid))
    (runs / name).write_text(json.dumps(doc))


def _files(state: Path) -> dict:
    return {p: p.read_bytes() for p in sorted(state.rglob("*")) if p.is_file()}


def _diff(state: Path, a: str = WA, b: str = WB) -> int:
    return headroom.main(["--state", str(state), "diff", a, b])


def test_diff_reports_changes_opened_closed_and_dark(tmp_path, capsys):
    state = tmp_path / "state"
    _store(state, WA, _window(WA, 100, entries=[
        _entry("HL-001", "gpu", 4.0),
        _entry("HL-002", "gpu", 0.0),
        _entry("HL-003", "gpu", 2.0),            # closed by B
        _entry("HL-005", "req_per_day", 10.0),   # B's headline unit is not in A
    ], dark=["HL-009"]))
    _store(state, WB, _window(WB, 102, entries=[
        _entry("HL-001", "gpu", 3.0, tier="modeled"),
        _entry("HL-002", "gpu", 1.5),
        _entry("HL-004", "gpu", 1.0),            # opened in B
        _entry("HL-005", "gpu", 7.0),
    ], dark=["HL-008"]))
    before = _files(state)

    assert _diff(state) == headroom.EXIT_OK
    out = json.loads(capsys.readouterr().out)

    assert out["window_a"] == WA and out["window_b"] == WB
    assert out["windows_between"] == 2
    assert out["opened"] == ["HL-004"]
    assert out["closed"] == ["HL-003"]
    assert out["dark_a"] == ["HL-009"] and out["dark_b"] == ["HL-008"]
    by_id = {c["entry_id"]: c for c in out["changes"]}
    # HL-005's headline unit in B has no value in A: no change is made up
    assert sorted(by_id) == ["HL-001", "HL-002"]
    assert by_id["HL-001"] == {
        "entry_id": "HL-001", "unit": "gpu", "previous": 4.0, "current": 3.0,
        "delta": -1.0, "delta_pct": -25.0,
        "tier_previous": "measured", "tier_current": "modeled"}
    # no percent change from zero
    assert by_id["HL-002"]["delta"] == 1.5
    assert by_id["HL-002"]["delta_pct"] is None
    # a pure read: no file added, changed or removed
    assert _files(state) == before


def test_diff_reads_a_window_stored_under_its_old_name(tmp_path, capsys):
    state = tmp_path / "state"
    _store(state, WA, _window(WA, 100, entries=[_entry("HL-001", "gpu", 2.0)]),
           old_name=True)
    _store(state, WB, _window(WB, 101, entries=[_entry("HL-001", "gpu", 3.0)]))

    assert _diff(state) == headroom.EXIT_OK
    out = json.loads(capsys.readouterr().out)
    assert out["changes"][0]["previous"] == 2.0
    assert out["changes"][0]["delta_pct"] == 50.0


def test_diff_refuses_a_window_that_is_not_data(tmp_path, capsys):
    for which, state_word in (("a", "gap"), ("b", "contaminated")):
        state = tmp_path / which
        _store(state, WA, _window(WA, 100, state=state_word if which == "a" else "data"))
        _store(state, WB, _window(WB, 101, state=state_word if which == "b" else "data"))
        before = _files(state)

        assert _diff(state) == headroom.EXIT_STATE
        captured = capsys.readouterr()
        named = WA if which == "a" else WB
        assert captured.out == ""
        assert captured.err.startswith(f"REFUSED: {named} has coverage_state "
                                       f"'{state_word}', not 'data'.")
        assert _files(state) == before


def test_diff_refuses_two_windows_of_different_lengths(tmp_path, capsys):
    state = tmp_path / "state"
    wa = "W6-20261110T06"
    _store(state, wa, _window(wa, 400, hours=6))
    _store(state, WB, _window(WB, 101, hours=24))

    assert _diff(state, wa, WB) == headroom.EXIT_STATE
    captured = capsys.readouterr()
    assert captured.out == ""
    assert f"REFUSED: {wa} is a 6h window and {WB} is a 24h window." in captured.err

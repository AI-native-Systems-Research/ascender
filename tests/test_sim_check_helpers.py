"""The twin check's small helpers and refusals (ascender/sim/check.py).

In-process tests on made-up files under tmp_path: reading a JSON file, the
traffic's windows and end, a score whose simulated side is flat, the
owner's answer, whether a check.json is current, the checks log, and the
unfit record. No workspace is read and no BLIS binary runs.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from ascender import windows as wr
from ascender.sim import check as CK, traffic as TR, twin as T

DAY = "2026-01-10"
PIN = "a" * 64


@pytest.fixture
def pinned(monkeypatch):
    monkeypatch.setattr(CK.F, "pinned_sha256", lambda: PIN)


def make_twin(root: Path) -> Path:
    twin = root / "twin"
    twin.mkdir(parents=True)
    for name in (T.SCENARIO, T.ROUTER, T.FLAGS, TR.TRAFFIC):
        (twin / name).write_text(f"made-up {name}\n", encoding="utf-8")
    return twin


def write_check(twin: Path, **over) -> dict:
    doc = {"schema": CK.SCHEMA, "day": DAY, "inputs": CK.input_files(twin),
           "blis": {"binary_sha256": PIN}}
    doc.update(over)
    (twin / CK.CHECK).write_text(json.dumps(doc), encoding="utf-8")
    return doc


# --------------------------------------------------------------------------- #
# _load
# --------------------------------------------------------------------------- #


def test_load_reads_a_json_object(tmp_path):
    p = tmp_path / "x.json"
    p.write_text('{"a": 1}', encoding="utf-8")
    assert CK._load(p, "x.json") == {"a": 1}


def test_load_says_a_missing_file_is_missing(tmp_path):
    with pytest.raises(CK.CheckError, match=r"^x\.json is missing$"):
        CK._load(tmp_path / "x.json", "x.json")


def test_load_says_bad_json_can_not_be_read(tmp_path):
    p = tmp_path / "x.json"
    p.write_text("{not json", encoding="utf-8")
    with pytest.raises(CK.CheckError, match=r"^x\.json can't be read: "):
        CK._load(p, "x.json")


def test_load_refuses_json_that_is_not_an_object(tmp_path):
    p = tmp_path / "x.json"
    p.write_text("[1, 2]", encoding="utf-8")
    with pytest.raises(CK.CheckError, match=r"^x\.json is not a JSON object$"):
        CK._load(p, "x.json")


# --------------------------------------------------------------------------- #
# windows_of and traffic_end_us
# --------------------------------------------------------------------------- #


def test_windows_of_gives_start_end_and_warm_up():
    got = CK.windows_of({"windows": [{"start": "10:00", "warm_up": True},
                                     {"start": "10:05"}]}, DAY)
    t = wr.day_start(DAY) + 10 * 3600
    assert got == [{"start": t, "end": t + TR.WINDOW_S, "hhmm": "10:00", "warm_up": True},
                   {"start": t + 300, "end": t + 300 + TR.WINDOW_S, "hhmm": "10:05",
                    "warm_up": False}]


@pytest.mark.parametrize("win", [{}, {"start": "ten"}])
def test_windows_of_refuses_a_window_it_can_not_read(win):
    with pytest.raises(CK.CheckError, match="has a window Ascender can't read"):
        CK.windows_of({"windows": [win]}, DAY)


@pytest.mark.parametrize("traffic", [{}, {"windows": []}, {"windows": None}])
def test_windows_of_refuses_traffic_with_no_windows(traffic):
    with pytest.raises(CK.CheckError, match="^traffic.json has no windows$"):
        CK.windows_of(traffic, DAY)


def test_traffic_end_us_is_the_end_of_the_latest_part():
    traffic = {"span": {"parts": [{"start_us": 0, "windows": 2},
                                  {"start_us": 5_000_000, "windows": 1}]}}
    assert CK.traffic_end_us(traffic) == 2 * TR.WINDOW_S * 1_000_000


@pytest.mark.parametrize("traffic", [
    {}, {"span": {"parts": []}}, {"span": {"parts": [{"windows": 1}]}},
    {"span": {"parts": [{"start_us": "x", "windows": 1}]}},
    {"span": {"parts": [{"start_us": None, "windows": 1}]}}])
def test_traffic_end_us_refuses_parts_it_can_not_read(traffic):
    with pytest.raises(CK.CheckError, match="does not say where its parts start and end"):
        CK.traffic_end_us(traffic)


# --------------------------------------------------------------------------- #
# score and scores
# --------------------------------------------------------------------------- #


def test_score_says_a_flat_simulated_side_has_no_shape():
    meas = [1.0, 2.0, 3.0, 4.0, 5.0, 6.0]
    got = CK.score(meas, [2.0] * 6)
    assert got["shape"] is None
    assert got["shape_why"].startswith("the simulated value is the same in every window")
    assert got["level"] is not None


def test_score_says_a_flat_measured_side_has_no_shape():
    got = CK.score([2.0] * 6, [1.0, 2.0, 3.0, 4.0, 5.0, 6.0])
    assert got["shape"] is None
    assert got["shape_why"].startswith("the measured value is the same in every window")


def test_score_with_no_measured_value_above_zero_has_no_level():
    got = CK.score([0.0, 0.0], [1.0, 2.0])
    assert got["level"] is None and got["bias"] is None
    assert got["level_why"] == "no window with both values has a measured value above 0"


def test_score_with_no_pairs_says_so():
    got = CK.score([None, 1.0], [1.0, None])
    assert got["windows"] == 0
    assert got["level_why"] == "no window has both a measured and a simulated value"


def test_scores_take_the_worst_measure_and_list_latency_not_compared():
    metrics = {"ttft_p50": {"level": 0.1, "shape": 0.9},
               "throughput": {"level": 0.3, "shape": 0.5},
               "waiting": {"level": None, "shape": None, "why": "no series"}}
    got = CK.scores(metrics)
    assert (got["level"], got["level_measure"]) == (0.3, "throughput")
    assert (got["shape"], got["shape_measure"]) == (0.5, "throughput")
    assert got["not_scored"] == {"waiting": "no series"}
    assert got["latency_not_compared"] == ["time per output token"]


# --------------------------------------------------------------------------- #
# owner_answer and outcome
# --------------------------------------------------------------------------- #


def fact(cid, **kw):
    return {"key": CK.fact_key(cid), **kw}


def test_owner_answer_skips_facts_of_another_check():
    case = {"supplied_facts": [fact("c1", value="pass", who="Avery"),
                               fact("c2", value="fail", who="Avery")]}
    assert CK.owner_answer(case, "c1") == {"answer": "pass", "who": "Avery", "value": "pass"}
    assert CK.owner_answer(case, "c3") is None
    assert CK.owner_answer({}, "c1") is None


def test_owner_answer_takes_the_latest_and_reads_unknown():
    case = {"supplied_facts": [fact("c1", value="pass"), fact("c1", choice="unknown")]}
    assert CK.owner_answer(case, "c1") == {"answer": "unknown", "who": None, "value": None}


def test_owner_answer_that_is_not_pass_or_fail_is_none():
    case = {"supplied_facts": [fact("c1", value="  Maybe ")]}
    assert CK.owner_answer(case, "c1") == {"answer": None, "who": None, "value": "maybe"}


def test_outcome_of_a_check_that_does_not_wait_ignores_the_answer():
    doc = {"outcome": "passed", "decided_by": "tolerance", "why": "within", "check_id": "c1"}
    case = {"supplied_facts": [fact("c1", value="fail")]}
    assert CK.outcome(case, doc) == {"outcome": "passed", "by": "tolerance", "why": "within"}


def test_outcome_of_a_waiting_check_with_no_answer_still_waits():
    doc = {"outcome": "waits", "decided_by": None, "why": "you judge", "check_id": "c1"}
    assert CK.outcome({}, doc) == {"outcome": "waits", "by": None, "why": "you judge"}


@pytest.mark.parametrize("value,choice,want,word", [
    ("pass", None, "passed", "matches"),
    ("fail", None, "failed", "does not match"),
    (None, "unknown", "failed", "could not tell")])
def test_outcome_reads_the_owners_answer(value, choice, want, word):
    doc = {"outcome": "waits", "decided_by": None, "why": "you judge", "check_id": "c1"}
    f = fact("c1", who="Avery", **({"value": value} if value else {}),
             **({"choice": choice} if choice else {}))
    got = CK.outcome({"supplied_facts": [f]}, doc)
    assert got["outcome"] == want and got["by"] == "owner"
    assert got["why"].startswith("Avery ") and word in got["why"]


def test_outcome_with_an_answer_that_is_not_pass_or_fail_still_waits():
    doc = {"outcome": "waits", "decided_by": None, "why": "you judge", "check_id": "c1"}
    got = CK.outcome({"supplied_facts": [fact("c1", value="maybe")]}, doc)
    assert got["outcome"] == "waits" and got["by"] is None
    assert got["why"] == ("you judge; the answer given ('maybe') is not pass or fail, "
                          "so it still waits")


# --------------------------------------------------------------------------- #
# current
# --------------------------------------------------------------------------- #


def test_current_gives_a_check_made_from_the_twin_as_it_is(tmp_path, pinned):
    twin = make_twin(tmp_path)
    doc = write_check(twin)
    assert CK.current(twin, DAY) == (doc, None)
    assert CK.current(twin) == (doc, None)


def test_current_with_no_check_json(tmp_path, pinned):
    twin = make_twin(tmp_path)
    doc, why = CK.current(twin)
    assert doc is None and why.startswith("no check.json in the twin folder")


def test_current_with_an_unreadable_check_json(tmp_path, pinned):
    twin = make_twin(tmp_path)
    (twin / CK.CHECK).write_text("{broken", encoding="utf-8")
    doc, why = CK.current(twin)
    assert doc is None and why.startswith("check.json can't be read: ")


@pytest.mark.parametrize("body", ["[]", json.dumps({"schema": "twin-check/0"})])
def test_current_with_a_check_json_of_another_schema(tmp_path, pinned, body):
    twin = make_twin(tmp_path)
    (twin / CK.CHECK).write_text(body, encoding="utf-8")
    assert CK.current(twin) == (None, f"check.json is not a {CK.SCHEMA} file")


def test_current_of_another_day(tmp_path, pinned):
    twin = make_twin(tmp_path)
    write_check(twin)
    doc, why = CK.current(twin, "2026-01-11")
    assert doc is None
    assert why.startswith(f"check.json is of {DAY}, and the finding's problem day is 2026-01-11")


def test_current_after_the_twin_changed(tmp_path, pinned):
    twin = make_twin(tmp_path)
    write_check(twin)
    (twin / T.ROUTER).write_text("changed\n", encoding="utf-8")
    doc, why = CK.current(twin)
    assert doc is None and why.startswith("the twin or its traffic changed since check.json")


@pytest.mark.parametrize("made,shown", [("b" * 64, "b" * 12), ("", "(not named)")])
def test_current_made_with_another_binary(tmp_path, pinned, made, shown):
    twin = make_twin(tmp_path)
    write_check(twin, blis={"binary_sha256": made})
    doc, why = CK.current(twin)
    assert doc is None
    assert why.startswith(f"check.json was made with BLIS binary {shown}, and the lock now "
                          f"pins {PIN[:12]}")


def test_current_when_the_lock_pins_nothing(tmp_path, monkeypatch):
    monkeypatch.setattr(CK.F, "pinned_sha256", lambda: "")
    twin = make_twin(tmp_path)
    write_check(twin)
    doc, why = CK.current(twin)
    assert doc is None and "the lock now pins (none)" in why


# --------------------------------------------------------------------------- #
# The checks log
# --------------------------------------------------------------------------- #


def test_read_log_with_no_file_is_empty(tmp_path):
    assert CK.read_log(tmp_path) == []


def test_read_log_skips_lines_that_are_not_json_objects(tmp_path):
    p = CK.log_path(tmp_path)
    p.parent.mkdir(parents=True)
    p.write_text('{"check_id": "c1"}\nnot json\n[1]\n\n{"check_id": "c2"}\n',
                 encoding="utf-8")
    assert CK.read_log(tmp_path) == [{"check_id": "c1"}, {"check_id": "c2"}]


def test_read_log_does_not_follow_a_symlink(tmp_path):
    real = tmp_path / "elsewhere.jsonl"
    real.write_text('{"check_id": "c1"}\n', encoding="utf-8")
    p = CK.log_path(tmp_path)
    p.parent.mkdir(parents=True)
    os.symlink(real, p)
    assert CK.read_log(tmp_path) == []


def test_append_log_refuses_a_symlinked_log(tmp_path):
    real = tmp_path / "elsewhere.jsonl"
    real.write_text("", encoding="utf-8")
    p = CK.log_path(tmp_path)
    p.parent.mkdir(parents=True)
    os.symlink(real, p)
    with pytest.raises(CK.CheckError, match=r"^sim/checks\.jsonl is a symlink; not written$"):
        CK.append_log(tmp_path, {"check_id": "c1"})
    assert real.read_text(encoding="utf-8") == ""


def test_append_log_adds_a_line_once_and_ends_an_unended_line(tmp_path):
    p = CK.log_path(tmp_path)
    p.parent.mkdir(parents=True)
    p.write_text('{"check_id": "c0"}', encoding="utf-8")
    assert CK.append_log(tmp_path, {"check_id": "c1", "outcome": "passed"}) is True
    assert CK.append_log(tmp_path, {"check_id": "c1", "outcome": "failed"}) is False
    assert p.read_text(encoding="utf-8") == (
        '{"check_id": "c0"}\n{"check_id": "c1", "outcome": "passed"}\n')


def test_append_log_makes_the_folder(tmp_path):
    assert CK.append_log(tmp_path, {"check_id": "c1"}) is True
    assert CK.read_log(tmp_path) == [{"check_id": "c1"}]


# --------------------------------------------------------------------------- #
# The unfit record and paths
# --------------------------------------------------------------------------- #


def test_unfit_current_matches_the_twin_and_the_pin(tmp_path, pinned):
    twin = make_twin(tmp_path)
    doc = {"inputs": CK.input_files(twin), "binary_sha256": PIN}
    assert CK.unfit_current(twin, doc) is True
    assert CK.unfit_current(None, doc) is False
    assert CK.unfit_current(twin, dict(doc, binary_sha256="b" * 64)) is False
    (twin / T.FLAGS).write_text("changed\n", encoding="utf-8")
    assert CK.unfit_current(twin, doc) is False


def test_unfit_current_is_false_when_the_pin_can_not_be_told(tmp_path, monkeypatch):
    twin = make_twin(tmp_path)
    doc = {"inputs": CK.input_files(twin), "binary_sha256": ""}
    monkeypatch.setattr(CK.F, "pinned_sha256", lambda: "")
    assert CK.unfit_current(twin, doc) is False

    def broken():
        raise RuntimeError("no lock")
    monkeypatch.setattr(CK.F, "pinned_sha256", broken)
    assert CK.unfit_current(twin, dict(doc, binary_sha256=PIN)) is False


def test_note_unfit_records_an_empty_sha_when_the_pin_can_not_be_read(tmp_path, monkeypatch):
    twin = make_twin(tmp_path)
    seen = {}

    def broken():
        raise RuntimeError("no lock")
    monkeypatch.setattr(CK.F, "pinned_sha256", broken)
    monkeypatch.setattr(CK.T, "note_unfit",
                        lambda ws, case, box, day, why, **kw: seen.update(
                            box=box, day=day, why=why, **kw))
    CK.note_unfit(tmp_path, "case-1", twin, DAY, "BLIS refused", by="test")
    assert seen == {"box": "check", "day": DAY, "why": "BLIS refused", "by": "test",
                    "inputs": CK.input_files(twin), "binary_sha256": ""}


def test_input_files_lists_only_the_files_there(tmp_path):
    twin = make_twin(tmp_path)
    (twin / T.FLAGS).unlink()
    assert sorted(CK.input_files(twin)) == sorted([T.SCENARIO, T.ROUTER, TR.TRAFFIC])


def test_rel_outside_the_workspace_is_the_full_path(tmp_path):
    ws = tmp_path / "ws"
    assert CK._rel(ws, ws / "a" / "b.json") == "a/b.json"
    assert CK._rel(ws, tmp_path / "other.json") == str(tmp_path / "other.json")
